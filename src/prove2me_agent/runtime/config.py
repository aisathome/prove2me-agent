# SPDX-License-Identifier: Apache-2.0
"""The runtime's configuration, from the environment. Every address and path is the operator's; nothing here holds one.

The only default is prove2me's public API base. Each part is read where it is needed, and reading it fails with every
missing variable named: a runner that lacks one stops before it claims a task, rather than falling back to an address
that is not its own.

The queue and the model (the gateway):
P2M_GATEWAY            the gateway's base URL (the queue API)
P2M_QUEUE_PROJECT      the gateway project the tasks are queued in
P2M_QUEUE_KEY          the file that holds the project's queue key
P2M_MODEL_KEY          the file that holds the key the model calls use (read by the egress forwarder only)
P2M_BASE_URL           the OpenAI-compatible base URL the model calls go to
P2M_MODEL              the model name sent with each call, unless the task's spec names its own (`task_model`)

The object store (checkpoints, evidence, bundles, the hole ledger):
P2M_S3_BUCKET          the bucket
P2M_S3_REGION          its region

Submitting to prove2me (the submit task only):
P2M_API_BASE           prove2me's API base URL (default: the public prove2.me API)
P2M_SUBMIT_KEY_SSM     the SSM parameter that holds the prove2me API key
P2M_SUBMIT_STATUS_SSM  the SSM parameter of the submit switch: `active` lets the submit task post (submit.ssm_switch)
P2M_SUBMIT_AGREEMENT_SSM  the SSM parameter that records the maintainers' agreement (empty: nothing is posted)

The host (written by the runner's bootstrap):
P2M_WORK               the work folder (workspaces, checks, the task's files)
P2M_IMAGE              the sandbox image
P2M_ELAN_HOME          the Lean toolchain folder

The model worker's lanes (written by the runner's bootstrap; a model worker and its children only, so the submit
worker, whose check before a POST reads no index, starts without them):
P2M_STATEMENT_INDEX    the statement index export
P2M_LANE_TABLE         the lane table file

The worker's and the Lean host's tuning (`TUNING`: build slots, the jail Lean runs in, the definitions cache, the
Mathlib warm-up, ...) is optional: each variable has its default there, and the README lists them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Literal, assert_never

DEFAULT_API_BASE = "https://prove2.me/api/v1"

Part = Literal["gateway", "store", "submit", "host", "lanes"]
PARTS: tuple[Part, ...] = ("gateway", "store", "submit", "host", "lanes")


class ConfigError(RuntimeError):
    """A configuration part with missing or malformed variables."""


@dataclass(frozen=True, kw_only=True)
class GatewayConfig:
    gateway: str
    queue_project: str
    queue_key_file: Path
    model_key_file: Path
    base_url: str
    model: str


@dataclass(frozen=True, kw_only=True)
class StoreConfig:
    bucket: str
    region: str


@dataclass(frozen=True, kw_only=True)
class SubmitConfig:
    api_base: str
    submit_key_ssm: str
    status_ssm: str
    agreement_ssm: str


@dataclass(frozen=True, kw_only=True)
class HostConfig:
    work: Path
    image: str
    elan_home: Path


@dataclass(frozen=True, kw_only=True)
class LanesConfig:
    statement_index: Path
    lane_table: Path


# each part's fields and the variable each comes from; `variables` and the key-set test keep them complete
VARIABLES: dict[Part, dict[str, str]] = {
    "gateway": {
        "gateway": "P2M_GATEWAY",
        "queue_project": "P2M_QUEUE_PROJECT",
        "queue_key_file": "P2M_QUEUE_KEY",
        "model_key_file": "P2M_MODEL_KEY",
        "base_url": "P2M_BASE_URL",
        "model": "P2M_MODEL",
    },
    "store": {"bucket": "P2M_S3_BUCKET", "region": "P2M_S3_REGION"},
    "submit": {
        "api_base": "P2M_API_BASE",
        "submit_key_ssm": "P2M_SUBMIT_KEY_SSM",
        "status_ssm": "P2M_SUBMIT_STATUS_SSM",
        "agreement_ssm": "P2M_SUBMIT_AGREEMENT_SSM",
    },
    "host": {
        "work": "P2M_WORK",
        "image": "P2M_IMAGE",
        "elan_home": "P2M_ELAN_HOME",
    },
    "lanes": {"statement_index": "P2M_STATEMENT_INDEX", "lane_table": "P2M_LANE_TABLE"},
}
# the variables with a default, and the default (one place; the module docstring and the README list it)
DEFAULTS: dict[str, str] = {"P2M_API_BASE": DEFAULT_API_BASE}
URLS = frozenset({"P2M_GATEWAY", "P2M_BASE_URL", "P2M_API_BASE"})


def _values(part: Part, env: Mapping[str, str]) -> dict[str, str]:
    names = VARIABLES[part]
    out: dict[str, str] = {}
    missing: list[str] = []
    bad: list[str] = []
    for field_name, var in names.items():
        value = env.get(var, "").strip() or DEFAULTS.get(var, "")  # dispatch: ok (a missing variable is reported)
        if not value:
            missing.append(var)
        elif var in URLS and not value.startswith(("https://", "http://")):
            bad.append(f"{var} is not a URL")
        else:
            out[field_name] = value.rstrip("/") if var in URLS else value
    if missing or bad:
        what = ([f"not set: {', '.join(missing)}"] if missing else []) + bad
        raise ConfigError(f"{part} configuration: {'; '.join(what)}")
    return out


def gateway(env: Mapping[str, str]) -> GatewayConfig:
    v = _values("gateway", env)
    return GatewayConfig(
        gateway=v["gateway"],
        queue_project=v["queue_project"],
        queue_key_file=Path(v["queue_key_file"]),
        model_key_file=Path(v["model_key_file"]),
        base_url=v["base_url"],
        model=v["model"],
    )


def task_model(spec: Mapping[str, object] | None, default: str) -> str:
    """The model a task's calls name: its spec's `model` when it names one, else `default` (the runner's P2M_MODEL).
    Every model call of a task (the probe, the context lookup, the session, the step pre-check) and every record of
    which model ran goes through this one choice."""
    m = spec.get("model") if spec is not None else None
    return m if isinstance(m, str) and m else default


def store(env: Mapping[str, str]) -> StoreConfig:
    v = _values("store", env)
    return StoreConfig(bucket=v["bucket"], region=v["region"])


def submit(env: Mapping[str, str]) -> SubmitConfig:
    v = _values("submit", env)
    return SubmitConfig(
        api_base=v["api_base"],
        submit_key_ssm=v["submit_key_ssm"],
        status_ssm=v["status_ssm"],
        agreement_ssm=v["agreement_ssm"],
    )


def host(env: Mapping[str, str]) -> HostConfig:
    v = _values("host", env)
    return HostConfig(work=Path(v["work"]), image=v["image"], elan_home=Path(v["elan_home"]))


def lanes(env: Mapping[str, str]) -> LanesConfig:
    v = _values("lanes", env)
    return LanesConfig(statement_index=Path(v["statement_index"]), lane_table=Path(v["lane_table"]))


def dataclass_of(part: Part) -> type[GatewayConfig | StoreConfig | SubmitConfig | HostConfig | LanesConfig]:
    match part:
        case "gateway":
            return GatewayConfig
        case "store":
            return StoreConfig
        case "submit":
            return SubmitConfig
        case "host":
            return HostConfig
        case "lanes":
            return LanesConfig
        case _:
            assert_never(part)


def field_names(part: Part) -> tuple[str, ...]:
    return tuple(f.name for f in fields(dataclass_of(part)))


def status(env: Mapping[str, str]) -> dict[Part, dict[str, bool]]:
    """Which variables each part has (set or defaulted), without their values: what `p2m-runtime env` prints."""
    return {p: {var: bool(env.get(var, "").strip() or var in DEFAULTS) for var in VARIABLES[p].values()} for p in PARTS}


# ----------------------------------------------------------------------------- the worker's tuning
# Optional settings of the queue worker (worker.py), each with its default in TUNING (the one place; the README lists
# them). Unlike the parts above they are not addresses: a runner without them runs with the defaults. An empty value
# in TUNING means "unset": the setting is off.

TUNING: dict[str, str] = {
    "P2M_WORKER": "",  # the worker's name; unset: <host>-<P2M_WORKER_INSTANCE> (a submit worker: <host>-submit)
    "P2M_WORKER_INSTANCE": "1",  # the unit's instance; `submit` is the submit worker
    "P2M_MIN_FREE_GB": "8",  # no new claim below this much free disk under P2M_WORK
    "P2M_HOLD_S": "",  # how long the gateway holds a given-back task for this worker; unset: the gateway's
    "P2M_BUSY_FILE": "",  # a file holding the task id while a child runs (the scale-in reads it)
    "P2M_RELEASES": "",  # the runner's list of unpacked releases, for tasks that name their release; unset: none
    "P2M_BOOT_RELEASE": "",  # the runner's boot release file: an idle worker restarts on a new one; unset: off
    "P2M_MODEL_EITHER": "",  # model roles a task whose spec names no model may run on, chosen at its start; unset: off
    "P2M_WORKERS_PER_SLOT": "",  # model tasks per model slot online; unset: no slot gate limit
    "P2M_SLOT_IDLE_S": "",  # idle release: seconds after its last model request that a task still holds a slot
    "P2M_SLOT_STARTUP_S": "300",  # idle release: how long a task without a model request holds its slot at its start
    "P2M_SLOT_MAX_PER_SLOT": "2",  # idle release: the ceiling of leased model tasks per slot
    "P2M_SESSION_GB": "0",  # the memory gate: free memory one more session needs; 0: off
    "P2M_CACHE_RESERVE_GB": "6",  # the memory gate: page cache kept for the Lean toolchain
    "P2M_RECONCILE_EVERY_S": "3600",  # the idle submit worker's result reconcile; 0: never
    "P2M_SPOT_WATCH": "",  # 1/0: watch for spot notices; unset: on with an S3 store
    "P2M_SPOT_EVERY_S": "5",  # how often the spot notice is polled
    "P2M_QUEUE_POLL_S": "60",  # how long an idle worker waits before it asks again
    "P2M_BUILD_SLOTS": "",  # the host's Lean build slots (1-8); slot files above it are removed at start
    "P2M_BUILD_MIN_FREE_GB": "",  # a Lean build waits for this much available memory; unset: the harness's
    "P2M_WARM_EVERY_S": "300",  # the first model worker's periodic Mathlib warm-up; 0: off
    "P2M_OPEN_CHECK_S": "1800",  # a model task's check that its leaf is open on prove2me: the cache per leaf; 0: off
    "P2M_WARM": "1",  # the Mathlib warm-up (before a session, and the periodic one): 1 or 0
    "P2M_JAIL_IMAGE": "",  # the image of the jail every Lean run on a model's text uses; unset: P2M_IMAGE
    "P2M_JAIL_USER": "",  # the jail's uid:gid (never root, never the worker's); unset: the harness's
    "P2M_JAIL_MEMORY_GB": "",  # the jail's memory limit; unset or 0: 3/4 of the machine's memory, at least 8
    "P2M_DEFS_CACHE": "1",  # the check workspaces' definitions cache: 1 (in P2M_WORK/defs-cache), 0 (off) or a folder
    "P2M_LEAN_DIRECT": "0",  # the check's builds without Lake's walk over Mathlib (lean_env, the direct build): 1, 0
    "P2M_CHECK_DIRECT": "",  # the same for the model's own `p2m-check` in its sandbox: 1, 0; unset: as P2M_LEAN_DIRECT
    "P2M_S3_ENDPOINT": "",  # the S3 endpoint; unset: the region's
    "P2M_S3_DIR": "",  # a directory that stands in for the bucket (dry runs); wins over P2M_S3_BUCKET
}


@dataclass(frozen=True, kw_only=True)
class WorkerConfig:
    name: str
    submit: bool
    min_free_gb: float
    hold_s: int | None
    busy_file: Path | None
    per_slot: int | None
    slot_idle_s: float | None
    slot_startup_s: float
    slot_max_per_slot: int
    session_gb: float
    cache_reserve_gb: float
    reconcile_every_s: float
    spot_watch: bool | None  # None: on with an S3 store
    spot_every_s: float
    poll_s: float
    build_slots: int | None
    warm_every_s: float
    s3_endpoint: str | None
    s3_dir: Path | None


def tuning(env: Mapping[str, str], var: str) -> str:
    """The value of a tuning variable, or its default (TUNING)."""
    return env.get(var, "").strip() or TUNING[var]


def _number(
    env: Mapping[str, str], bad: list[str], var: str, lo: float, whole: bool = False, hi: float | None = None
) -> float | None:
    """A numeric tuning variable, None when unset; a malformed or out-of-range value is added to `bad`."""
    raw = tuning(env, var)
    if not raw:
        return None
    try:
        x = int(raw) if whole else float(raw)
    except ValueError:
        bad.append(f"{var} is not a {'whole ' if whole else ''}number")
        return None
    if not x >= lo or (hi is not None and x > hi):
        bad.append(f"{var} must be {lo:g}{f' to {hi:g}' if hi is not None else ' or more'}")
        return None
    return x


def worker(env: Mapping[str, str], hostname: str, *, submit: bool = False) -> WorkerConfig:
    """The worker's tuning, checked: ConfigError naming every malformed value. `submit`: the worker was asked to be
    the submit worker (`worker --submit`) whatever its instance; without P2M_WORKER it is named <host>-submit then, so
    it never shares a model worker's name, state folder, leases or held tasks."""
    bad: list[str] = []

    def num(var: str, lo: float, whole: bool = False, hi: float | None = None) -> float | None:
        return _number(env, bad, var, lo, whole, hi)

    def must(x: float | None) -> float:
        return 0.0 if x is None else x

    instance = tuning(env, "P2M_WORKER_INSTANCE")
    is_submit = submit or instance == "submit"
    spot = tuning(env, "P2M_SPOT_WATCH")
    if spot not in ("", "0", "1"):
        bad.append("P2M_SPOT_WATCH must be 0 or 1")
    per_slot, hold, slots = (
        num("P2M_WORKERS_PER_SLOT", 1, True),
        num("P2M_HOLD_S", 0, True),
        num("P2M_BUILD_SLOTS", 1, True, 8),
    )
    min_free_gb = must(num("P2M_MIN_FREE_GB", 0))
    slot_idle_s = num("P2M_SLOT_IDLE_S", 0)
    slot_startup_s = must(num("P2M_SLOT_STARTUP_S", 0))
    slot_max = int(must(num("P2M_SLOT_MAX_PER_SLOT", 1, True)))
    session_gb = must(num("P2M_SESSION_GB", 0))
    cache_reserve_gb = must(num("P2M_CACHE_RESERVE_GB", 0))
    reconcile_every_s = must(num("P2M_RECONCILE_EVERY_S", 0))
    spot_every_s = must(num("P2M_SPOT_EVERY_S", 0.1))
    poll_s = must(num("P2M_QUEUE_POLL_S", 0))
    warm_every_s = must(num("P2M_WARM_EVERY_S", 0))
    if bad:
        raise ConfigError("worker configuration: " + "; ".join(bad))
    busy, s3_dir, endpoint = tuning(env, "P2M_BUSY_FILE"), tuning(env, "P2M_S3_DIR"), tuning(env, "P2M_S3_ENDPOINT")
    if endpoint and not endpoint.startswith(("https://", "http://")):
        raise ConfigError("worker configuration: P2M_S3_ENDPOINT is not a URL")
    return WorkerConfig(
        name=tuning(env, "P2M_WORKER") or f"{hostname.split('.')[0]}-{'submit' if is_submit else instance}",
        submit=is_submit,
        min_free_gb=min_free_gb,
        hold_s=None if hold is None else int(hold),
        busy_file=Path(busy) if busy else None,
        per_slot=None if per_slot is None else int(per_slot),
        slot_idle_s=slot_idle_s,
        slot_startup_s=slot_startup_s,
        slot_max_per_slot=slot_max,
        session_gb=session_gb,
        cache_reserve_gb=cache_reserve_gb,
        reconcile_every_s=reconcile_every_s,
        spot_watch=None if not spot else spot == "1",
        spot_every_s=spot_every_s,
        poll_s=poll_s,
        build_slots=None if slots is None else int(slots),
        warm_every_s=warm_every_s,
        s3_endpoint=endpoint.rstrip("/") or None,
        s3_dir=Path(s3_dir) if s3_dir else None,
    )


# ----------------------------------------------------------------------------- the Lean host's tuning

ON = ("1", "on", "true", "yes")
OFF = ("0", "off", "false", "no")
_JAIL_USER = re.compile(r"[0-9]+(:[0-9]+)?")


@dataclass(frozen=True, kw_only=True)
class LeanConfig:
    """The Lean host's tuning (lean_env.LeanHost.from_env completes it with the harness's defaults)."""

    jail_image: str | None  # None: the host's image (P2M_IMAGE)
    jail_user: str | None  # None: the harness's jail user
    jail_memory_gb: float | None  # None: 3/4 of the machine's memory, at least 8
    build_slots: int | None  # None: the harness's
    build_min_free_gb: float | None  # None: the harness's
    defs_cache: Path | None  # the definitions cache's folder; None: off
    warm: bool
    direct: bool  # the direct build
    check_direct: bool  # the direct build in the sandbox's `p2m-check`


def lean(env: Mapping[str, str], work: Path) -> LeanConfig:
    """The Lean host's tuning, checked: ConfigError naming every malformed value. `work`: P2M_WORK (the definitions
    cache's default folder is under it)."""
    bad: list[str] = []
    slots = _number(env, bad, "P2M_BUILD_SLOTS", 1, True, 8)
    min_free = _number(env, bad, "P2M_BUILD_MIN_FREE_GB", 0)
    memory = _number(env, bad, "P2M_JAIL_MEMORY_GB", 0)
    user = tuning(env, "P2M_JAIL_USER")
    if user and (not _JAIL_USER.fullmatch(user) or int(user.split(":")[0]) == 0):
        bad.append("P2M_JAIL_USER must be a numeric uid or uid:gid other than root")
    warm = tuning(env, "P2M_WARM").lower()
    if warm not in ON + OFF:
        bad.append("P2M_WARM must be 1 or 0")
    direct = tuning(env, "P2M_LEAN_DIRECT").lower()
    if direct not in ON + OFF:
        bad.append("P2M_LEAN_DIRECT must be 1 or 0")
    check_direct = tuning(env, "P2M_CHECK_DIRECT").lower()
    if check_direct and check_direct not in ON + OFF:
        bad.append("P2M_CHECK_DIRECT must be 1 or 0 (unset: as P2M_LEAN_DIRECT)")
    cache = tuning(env, "P2M_DEFS_CACHE")
    if bad:
        raise ConfigError("Lean configuration: " + "; ".join(bad))
    defs_cache = None if cache.lower() in OFF else work / "defs-cache" if cache.lower() in ON else Path(cache)
    return LeanConfig(
        jail_image=tuning(env, "P2M_JAIL_IMAGE") or None,
        jail_user=user or None,
        jail_memory_gb=memory or None,
        build_slots=None if slots is None else int(slots),
        build_min_free_gb=min_free,
        defs_cache=defs_cache,
        warm=warm in ON,
        direct=direct in ON,
        check_direct=(check_direct or direct) in ON,
    )


# ----------------------------------------------------------------------------- the open check (leaf_open.py)


@dataclass(frozen=True, kw_only=True)
class OpenCheckConfig:
    api_base: str  # prove2me's API base (P2M_API_BASE, with its default): the public search is under it
    cache_s: float  # P2M_OPEN_CHECK_S


def open_check(env: Mapping[str, str]) -> OpenCheckConfig | None:
    """The open check's settings, None when P2M_OPEN_CHECK_S is 0 (off). ConfigError for a malformed value. It reads
    no key: the public search needs none."""
    bad: list[str] = []
    cache_s = _number(env, bad, "P2M_OPEN_CHECK_S", 0)
    base = env.get("P2M_API_BASE", "").strip() or DEFAULTS["P2M_API_BASE"]
    if not base.startswith(("https://", "http://")):
        bad.append("P2M_API_BASE is not a URL")
    if bad:
        raise ConfigError("open check configuration: " + "; ".join(bad))
    if not cache_s:
        return None
    return OpenCheckConfig(api_base=base.rstrip("/"), cache_s=cache_s)
