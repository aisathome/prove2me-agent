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
P2M_MODEL              the model name sent with each call

The object store (checkpoints, evidence, bundles, the hole ledger):
P2M_S3_BUCKET          the bucket
P2M_S3_REGION          its region

Submitting to prove2me (the submit task only):
P2M_API_BASE           prove2me's API base URL (default: the public prove2.me API)
P2M_SUBMIT_KEY_SSM     the SSM parameter that holds the prove2me API key
P2M_PROJECT_MD         the project file whose agreement the submit lock checks

The host (written by the runner's bootstrap):
P2M_WORK               the work folder (workspaces, checks, the task's files)
P2M_IMAGE              the sandbox image
P2M_ELAN_HOME          the Lean toolchain folder
P2M_STATEMENT_INDEX    the statement index export
P2M_LANE_TABLE         the lane table file
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Literal, assert_never

DEFAULT_API_BASE = "https://prove2.me/api/v1"

Part = Literal["gateway", "store", "submit", "host"]
PARTS: tuple[Part, ...] = ("gateway", "store", "submit", "host")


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
    project_md: Path


@dataclass(frozen=True, kw_only=True)
class HostConfig:
    work: Path
    image: str
    elan_home: Path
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
    "submit": {"api_base": "P2M_API_BASE", "submit_key_ssm": "P2M_SUBMIT_KEY_SSM", "project_md": "P2M_PROJECT_MD"},
    "host": {
        "work": "P2M_WORK",
        "image": "P2M_IMAGE",
        "elan_home": "P2M_ELAN_HOME",
        "statement_index": "P2M_STATEMENT_INDEX",
        "lane_table": "P2M_LANE_TABLE",
    },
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


def store(env: Mapping[str, str]) -> StoreConfig:
    v = _values("store", env)
    return StoreConfig(bucket=v["bucket"], region=v["region"])


def submit(env: Mapping[str, str]) -> SubmitConfig:
    v = _values("submit", env)
    return SubmitConfig(api_base=v["api_base"], submit_key_ssm=v["submit_key_ssm"], project_md=Path(v["project_md"]))


def host(env: Mapping[str, str]) -> HostConfig:
    v = _values("host", env)
    return HostConfig(
        work=Path(v["work"]),
        image=v["image"],
        elan_home=Path(v["elan_home"]),
        statement_index=Path(v["statement_index"]),
        lane_table=Path(v["lane_table"]),
    )


def dataclass_of(part: Part) -> type[GatewayConfig | StoreConfig | SubmitConfig | HostConfig]:
    match part:
        case "gateway":
            return GatewayConfig
        case "store":
            return StoreConfig
        case "submit":
            return SubmitConfig
        case "host":
            return HostConfig
        case _:
            assert_never(part)


def field_names(part: Part) -> tuple[str, ...]:
    return tuple(f.name for f in fields(dataclass_of(part)))


def status(env: Mapping[str, str]) -> dict[Part, dict[str, bool]]:
    """Which variables each part has (set or defaulted), without their values: what `p2m-runtime env` prints."""
    return {p: {var: bool(env.get(var, "").strip() or var in DEFAULTS) for var in VARIABLES[p].values()} for p in PARTS}
