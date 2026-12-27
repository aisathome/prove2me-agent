# SPDX-License-Identifier: Apache-2.0
"""Releases and provenance: RELEASE.json (what a runner of this package claims), the runner package, a run's record.

RELEASE.json has the research runtime's schema (format 1), so the runner's bootstrap and its scale-in read it as they
do: the commit and its date, the kinds the release claims (`p2m-v17`, the claim kind of scaffolds v22 and v23, and
`p2m-v18`, the canary kind a trial may queue either scaffold's tasks under so that only the runners whose lane names it
take them; both opt-in; and `p2m-submit`), its scaffolds, the task spec versions it reads, the minimum harness, the
features (below), and `eligibility`, the worker's own claim rules
as data for whoever cannot import them. `claims` is what a model worker claims with a lane's P2M_CLAIM_KINDS
(`claim_rule`).

`package` makes the runner package of a commit's tree (as `git archive` gives it, never a checkout): the tree's `src/`
and its licence and rule files, DEPLOYED (the commit), RELEASE-FILES (`sha256  path` per file) and RELEASE.json with
`layout: package`, the Lean environment's key (`env_key`, the harness's pkgsets.key of the tree's own
`data/lean-env/lake-manifest.json`, the environment its code uses) and the file list's hash. A lake manifest given
from outside must give the same key: the runner fetches the environment RELEASE.json names and its code looks for its
own. The package's RELEASE.json is the contract `data/release.schema.json` describes (contracts.py): `package` checks
what it is about to write against it and writes no RELEASE.json that breaks it.

Features (RELEASE.json `features`): `lane_table` (a model worker reads the runner's lane table), `submit_switch` (the
submit lock reads the operator's switch, submit.py `ssm_switch`, at each submission; no project file) and `lane_code`
(a lane of the table may name another release's tree, `code`: the worker checks that lane's tasks against the tree's
RELEASE.json, `runs_at`, and runs their children from it, so two releases serve a runner side by side) and
`task_release` (a task's spec may name the release that runs it, `release`, spec version 3: the worker reads the
runner's list of unpacked releases and runs the task's children from the tree it gives that id, worker.py) and
`boot_switch` (an idle worker with no task held restarts on the runner's boot release when the runner's set-up switched
it, P2M_BOOT_RELEASE: it exits with status 75 for the unit to start it again, worker.py) and `task_model` (a task's
spec may name the model its calls use, `model`, config.task_model: a worker gives such a task back from a release
without the feature, worker.pin_misses, which a release from before the field would otherwise run on P2M_MODEL).

Every run record carries `provenance()`: the release (RELEASE.json beside the code, else the git checkout's commit),
the harness (version and, from an archive, its commit), the engine build the node reported, and the worker settings
that change results. It goes into the task's result (`score.provenance`) and the evidence (provenance.json). Its
`research` key holds this package's release: the name is the record's, kept so that readers of older records read
these too.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, cast

from prove2me_agent.runtime import contracts
from prove2me_agent.runtime import scaffold as SC

FORMAT = 1
PACKAGE_FORMAT = 1
LAYOUT = "package"
SPEC_VERSION = 2  # what a task is posted with
RELEASE_SPEC_VERSION = 3  # version 2 with `release`, the release that runs the task: an older worker gives it back
SPEC_VERSIONS = (SPEC_VERSION, RELEASE_SPEC_VERSION)
FEATURES = ("lane_table", "submit_switch", "lane_code", "task_release", "boot_switch", "task_model")
# A spec's `release`: an opaque id, never parsed here. The runner's set-up decides what an id names (its list of
# unpacked releases gives each id a tree).
RELEASE_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{2,62}")
SCAFFOLDS: tuple[SC.ScaffoldName, ...] = SC.SCAFFOLDS  # the scaffolds a task may name (its spec and its pins)
SUBMIT_KIND = "p2m-submit"
CANARY_KIND = "p2m-v18"  # a model kind of every scaffold: a task queued under it goes to the canary lanes only
OPT_IN_KINDS = ("p2m-v17", CANARY_KIND)  # claimed only by a runner whose lane names them
NO_MODEL_ROLES = ("assembly",)  # the gateway roles whose task runs no model (eligibility; gateway.uses_model)
RUNNER_HARNESS_MIN = "0.4.0"  # what the worker itself needs (the harness's slot gate), whatever the scaffold pins
BUNDLE_FORMAT = 1
MANIFEST_KEYS = ("manifest", "commit", "ref", "date", "env_key", "harness_min", "kinds", "files", "eligibility")
FILE_LIST = "RELEASE-FILES"
WRITTEN = ("RELEASE.json", FILE_LIST, "DEPLOYED")
SHIPS_TOP = ("LICENSE", "NOTICE", "README.md", "RULES.md", "pyproject.toml")
VERSION_RE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
CODE_ROOT = Path(__file__).resolve().parents[3]  # <code>/src/prove2me_agent/runtime/release.py -> <code>
ENV_MANIFEST = "src/prove2me_agent/runtime/data/lean-env/lake-manifest.json"  # in a tree: the environment its code uses

Json = dict[str, Any]


def version(v: object) -> tuple[int, int, int]:
    m = VERSION_RE.match(str(v or ""))
    if not m:
        raise ValueError(f"version {v!r}: N.N or N.N.N")
    return int(m[1]), int(m[2]), int(m[3] or 0)


def harness_min() -> str:
    pins = [version(SC.load(name).harness_min) for name in SCAFFOLDS]
    return ".".join(map(str, max(version(RUNNER_HARNESS_MIN), *pins)))


def scaffold_kind(name: SC.ScaffoldName) -> str:
    """The kind a task of scaffold `name` is claimed as by default (its declaration's `claim_kind`)."""
    return SC.load(name).claim_kind


def scaffold_kinds(name: SC.ScaffoldName) -> list[str]:
    """The kinds a task of scaffold `name` may be queued and claimed as: its claim kind, and the canary kind."""
    return list(dict.fromkeys([scaffold_kind(name), CANARY_KIND]))


def scaffold_of(name: object) -> SC.ScaffoldName | None:
    """A task's scaffold name when this release runs it, else None."""
    return next((s for s in SCAFFOLDS if s == name), None)


def model_kinds() -> list[str]:
    return list(dict.fromkeys(k for name in SCAFFOLDS for k in scaffold_kinds(name)))


def kinds() -> list[str]:
    return [*model_kinds(), SUBMIT_KIND]


def claim_rule(have: Sequence[str], opt_in: Sequence[str], claim_kinds: str | Sequence[str] | None) -> list[str]:
    """The kinds a model worker claims, of `have` (the release's model kinds) with `opt_in`, given a lane's
    P2M_CLAIM_KINDS (comma-separated or a list; each token stripped): unset, every kind but the opt-in ones; set, those
    of `have` it names. ValueError when it names none."""
    raw = claim_kinds.split(",") if isinstance(claim_kinds, str) else list(claim_kinds or [])
    want = [str(k).strip() for k in raw if str(k).strip()]
    if not want:
        return [k for k in have if k not in opt_in]
    got = [k for k in have if k in want]
    if not got:
        raise ValueError(f"P2M_CLAIM_KINDS {want}: none of them is in this release ({', '.join(have)})")
    return got


def eligibility() -> Json:
    """What a runner of this release takes, as data (RELEASE.json `eligibility`). No selection ships with the package
    (`selections` is empty): a task's selection comes in its trial bundle."""
    return {
        "model_kinds": model_kinds(),
        "opt_in_kinds": sorted(OPT_IN_KINDS),
        "submit_kinds": [SUBMIT_KIND],
        "scaffolds": list(SCAFFOLDS),
        "spec_versions": list(SPEC_VERSIONS),
        "no_model_roles": list(NO_MODEL_ROLES),
        "selections": [],
        "bundles": BUNDLE_FORMAT,
    }


def claims(e: Mapping[str, Any], claim: str | Sequence[str] | None = None) -> list[str]:
    return claim_rule(e["model_kinds"], e["opt_in_kinds"], claim)


def eligible(
    e: Mapping[str, Any],
    t: Mapping[str, Any],
    claim: str | Sequence[str] | None = None,
    model_workers: bool = True,
    submit_worker: bool = True,
) -> str | None:
    """Why a runner of the release with eligibility `e` would not take task `t` (a gateway list entry), or None."""
    kind = t.get("kind")
    if kind in e["submit_kinds"]:
        return None if submit_worker else "no submit worker"
    if not model_workers:
        return "no model worker"
    try:
        have = claims(e, claim)
    except ValueError as err:
        return f"the model workers do not start: {err}"
    if kind not in have:
        return f"kind {kind} is not claimed (claims {', '.join(have)})"
    lab: Mapping[str, Any] = t.get("labels") or {}
    sc, snap = lab.get("scaffold"), lab.get("selection")
    if sc and sc not in e["scaffolds"]:
        return f"scaffold {sc} is not in this release"
    bundles = e.get("bundles")
    if lab.get("bundle") and isinstance(bundles, int) and not isinstance(bundles, bool) and bundles > 0:
        return None
    if snap and isinstance(e.get("selections"), list) and snap not in e["selections"]:
        return f"selection {snap} is not in this release"
    return None


def make(commit: str, ref: str | None = None, date: str | None = None, made_at: str | None = None) -> Json:
    return {
        "format": FORMAT,
        "project": "prove2me",
        "commit": commit,
        "ref": ref,
        "date": date,
        "harness_min": harness_min(),
        "kinds": kinds(),
        "opt_in_kinds": sorted(OPT_IN_KINDS),
        "spec_versions": list(SPEC_VERSIONS),
        "features": list(FEATURES),
        "scaffolds": {
            name: {
                "kind": sc.claim_kind,
                "kinds": scaffold_kinds(name),
                "frozen": True,
                "spec": SPEC_VERSION,
                "harness_min": sc.harness_min,
            }
            for name in SCAFFOLDS
            for sc in (SC.load(name),)
        },
        "eligibility": eligibility(),
        "made_at": made_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


# ----------------------------------------------------------------------------- what a release runs


@dataclass(frozen=True)
class Runs:
    """What a release runs, as a worker's claim rule and pin check read it: this release's (`runs`) or, for a lane on
    another release, that tree's RELEASE.json (`runs_at`). `scaffolds`: each scaffold and the kinds its tasks may be
    queued and claimed as (its claim kind first). `env_key` and `bundles` are a tree's RELEASE.json's (the Lean
    environment its code uses, the bundle format it reads); None when it names none (and for this release, whose own
    are `own_env_key` and BUNDLE_FORMAT)."""

    commit: str | None
    spec_versions: tuple[int, ...]
    scaffolds: Mapping[str, tuple[str, ...]]
    model_kinds: tuple[str, ...]
    opt_in_kinds: tuple[str, ...]
    harness_min: str
    env_key: str | None = None
    bundles: int | None = None
    features: tuple[str, ...] = ()  # RELEASE.json `features` (this release's: FEATURES)


@cache
def runs() -> Runs:
    """This release's."""
    return Runs(
        commit=None,
        spec_versions=SPEC_VERSIONS,
        scaffolds={name: tuple(scaffold_kinds(name)) for name in SCAFFOLDS},
        model_kinds=tuple(model_kinds()),
        opt_in_kinds=tuple(sorted(OPT_IN_KINDS)),
        harness_min=harness_min(),
        features=FEATURES,
    )


def _strs(v: object, what: str) -> tuple[str, ...]:
    xs: list[object] = cast(list[object], v) if isinstance(v, list) else []
    if not (isinstance(v, list) and all(isinstance(x, str) and x for x in xs)):
        raise ValueError(f"RELEASE.json {what} is not a list of names")
    return tuple(cast(list[str], xs))


def runs_at(tree: Path) -> Runs:
    """The release of the package tree `tree` (a runner package: RELEASE.json with layout `package`, its src/), read
    from its RELEASE.json; ValueError (why) when it is not one. A scaffold's kinds are its entry's `kinds`, else (a
    release from before they were listed) its claim kind and the model kinds no scaffold claims as its own (the canary
    kind)."""
    tree = Path(tree)
    try:
        r: object = json.loads((tree / "RELEASE.json").read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"no readable RELEASE.json ({type(e).__name__})") from None
    if not isinstance(r, dict):
        raise ValueError("RELEASE.json is not an object")
    rel = cast(Json, r)
    if rel.get("layout") != LAYOUT:
        raise ValueError(f"layout {rel.get('layout')!r}, not {LAYOUT}")
    if not (tree / "src" / "prove2me_agent" / "runtime" / "__main__.py").is_file():
        raise ValueError("no src/prove2me_agent/runtime/__main__.py")
    e: object = rel.get("eligibility")
    if not isinstance(e, dict):
        raise ValueError("RELEASE.json has no eligibility")
    el = cast(Json, e)
    have = _strs(el.get("model_kinds"), "eligibility.model_kinds")
    opt_in = _strs(el.get("opt_in_kinds"), "eligibility.opt_in_kinds")
    specs: object = el.get("spec_versions")
    vs: list[object] = cast(list[object], specs) if isinstance(specs, list) else []
    if not (vs and all(type(v) is int for v in vs)):
        raise ValueError("RELEASE.json eligibility.spec_versions is not a list of versions")
    entries: object = rel.get("scaffolds")
    if not (isinstance(entries, dict) and entries):
        raise ValueError("RELEASE.json lists no scaffolds")
    ents = cast(Json, entries)
    own: set[object] = {cast(Json, x).get("kind") for x in ents.values() if isinstance(x, dict)}
    shared = tuple(k for k in have if k not in own)
    scaffolds: dict[str, tuple[str, ...]] = {}
    for name, x in ents.items():
        ent: Json = cast(Json, x) if isinstance(x, dict) else {}
        kind = ent.get("kind")
        if not (isinstance(kind, str) and kind in have):
            raise ValueError(f"RELEASE.json scaffold {str(name)[:20]}: kind {str(kind)[:20]!r} is not a model kind")
        kinds = _strs(ent["kinds"], f"scaffold {name} kinds") if "kinds" in ent else (kind, *shared)
        scaffolds[name] = tuple(dict.fromkeys(kinds))
    hm = str(rel.get("harness_min") or "0.0.0")
    version(hm)
    commit, key, bundles = rel.get("commit"), rel.get("env_key"), el.get("bundles")
    fs: object = rel.get("features")
    feats = tuple(str(f) for f in cast(list[object], fs) if isinstance(f, str)) if isinstance(fs, list) else ()
    return Runs(
        commit=commit if isinstance(commit, str) else None,
        spec_versions=tuple(cast(list[int], vs)),
        scaffolds=scaffolds,
        model_kinds=have,
        opt_in_kinds=opt_in,
        harness_min=hm,
        env_key=key if isinstance(key, str) and key else None,
        bundles=bundles if type(bundles) is int else None,
        features=feats,
    )


# ----------------------------------------------------------------------------- the runner package


def ships(rel: str) -> bool:
    """Whether a path of the tree ships: src/ (not __pycache__, not compiled files) and the top-level licence, notice,
    README, RULES and pyproject."""
    parts = rel.split("/")
    if len(parts) == 1:
        return parts[0] in SHIPS_TOP
    if parts[0] != "src":
        return False
    return "__pycache__" not in parts[:-1] and not parts[-1].endswith((".pyc", ".pyo"))


def may_ship(rel: str) -> bool:
    """`rel` ships or could hold something that ships, were it a folder: a symlink there is refused."""
    return ships(rel) or ships(rel + "/x")


def env_key(lake_manifest: Path) -> str:
    """The Lean environment's key (the env/<key>/ archive a runner fetches): the harness's pkgsets.key."""
    from aisathome_harness.lean import pkgsets

    return pkgsets.key(Path(lake_manifest).read_text())


@cache
def own_env_key() -> str | None:
    """The key of the Lean environment this release's code uses (its own lake manifest's); None when it cannot be
    told (no manifest beside the code, a harness without the key)."""
    try:
        return env_key(CODE_ROOT / ENV_MANIFEST)
    except (OSError, ImportError, ValueError):
        return None


def _sha256(f: Path) -> str:
    h = hashlib.sha256()
    with open(f, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def in_checkout(tree: Path, timeout: float = 10) -> str | None:
    """Why `tree` may be a git checkout (a refusal), or None when git says it is not in a repository."""
    env = {**os.environ, "LC_ALL": "C", "LANGUAGE": "C"}
    for k in ("GIT_DIR", "GIT_WORK_TREE"):
        env.pop(k, None)
    try:
        p = subprocess.run(
            ["git", "-C", str(tree), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"git did not answer within {timeout:g} s whether {tree} is a checkout"
    except OSError as e:
        return f"cannot ask git whether {tree} is a checkout ({e.strerror or e})"
    if p.returncode != 0 and "not a git repository" in p.stderr:
        return None
    if p.returncode == 0:
        return f"{tree} is in a git checkout; give it the commit's tree (git archive)"
    return f"git could not say whether {tree} is a checkout (exit {p.returncode}: {p.stderr.strip()[:200]})"


def _unreadable(e: OSError) -> None:
    raise ValueError(f"package: cannot read {e.filename}: {e.strerror}")


def package(
    tree: Path,
    out: Path,
    commit: str,
    lake_manifest: Path | None = None,
    ref: str | None = None,
    date: str | None = None,
    checkout: Callable[[Path], str | None] = in_checkout,
) -> Json:
    """The runner package of `tree` in `out` (see the top); RELEASE.json. ValueError on a tree it will not package."""
    tree, out = Path(tree).resolve(), Path(out)
    if not COMMIT_RE.fullmatch(commit):
        raise ValueError("package: the commit is 40 hex")
    why = checkout(tree)
    if why:
        raise ValueError(f"package: {why}")
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"package: {out} is not empty")
    files: list[str] = []
    for d, dirs, names in os.walk(tree, onerror=_unreadable):
        for n in sorted(dirs + names):
            p = Path(d) / n
            rel = p.relative_to(tree).as_posix()
            if p.is_symlink() and may_ship(rel):
                raise ValueError(f"package: {rel} is a symlink; a release ships plain files and folders")
            if n in names and p.is_file() and ships(rel):
                files.append(rel)
    if not any(f.startswith("src/prove2me_agent/runtime/") for f in files):
        raise ValueError(f"package: {tree} has no src/prove2me_agent/runtime")
    if ENV_MANIFEST not in files:
        raise ValueError(f"package: {tree} has no {ENV_MANIFEST} (the Lean environment its code uses)")
    key = env_key(tree / ENV_MANIFEST)
    if lake_manifest is not None and (given := env_key(lake_manifest)) != key:
        raise ValueError(
            f"package: the given lake manifest's environment {given} is not the tree's own {key} ({ENV_MANIFEST}): "
            "a runner would fetch an environment its code does not use"
        )
    out.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for rel in sorted(files):
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tree / rel, out / rel)
        lines.append(f"{_sha256(out / rel)}  {rel}\n")
    (out / "DEPLOYED").write_text(commit + "\n")
    lines.append(f"{_sha256(out / 'DEPLOYED')}  DEPLOYED\n")
    listing = "".join(sorted(lines, key=lambda s: s.split("  ", 1)[1]))
    (out / FILE_LIST).write_text(listing)
    r = make(commit, ref, date)
    r.update(
        manifest=PACKAGE_FORMAT,
        layout=LAYOUT,
        env_key=key,
        files={"list": FILE_LIST, "count": len(lines), "sha256": hashlib.sha256(listing.encode()).hexdigest()},
    )
    if bad := contracts.release_errors(r):  # the writer's own check: a release that breaks its contract is not written
        raise ValueError(f"package: RELEASE.json would break its schema (data/release.schema.json): {'; '.join(bad)}")
    (out / "RELEASE.json").write_text(json.dumps(r, indent=1) + "\n")
    return r


# ----------------------------------------------------------------------------- provenance


def _git(here: Path, *args: str) -> str | None:
    try:
        p = subprocess.run(["git", "-C", str(here), *args], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def release(here: Path = CODE_ROOT) -> Json:
    """This code's release: RELEASE.json beside it, else DEPLOYED, else the git checkout's commit (+dirty)."""
    f = Path(here) / "RELEASE.json"
    if f.exists():
        try:
            r = json.loads(f.read_text())
            return {
                "commit": r.get("commit"),
                "date": r.get("date"),
                "source": "RELEASE.json",
                "harness_min": r.get("harness_min"),
            }
        except ValueError:
            return {"commit": None, "source": "RELEASE.json unreadable"}
    d = Path(here) / "DEPLOYED"
    if d.exists():
        return {"commit": d.read_text().strip() or None, "source": "DEPLOYED"}
    c = _git(here, "rev-parse", "HEAD")
    if c:
        dirty = _git(here, "status", "--porcelain", "--", ".")
        return {
            "commit": c + ("+dirty" if dirty else ""),
            "date": _git(here, "show", "-s", "--format=%cI", "HEAD"),
            "source": "git",
        }
    return {"commit": None, "source": "unknown"}


def harness() -> Json:
    """The harness in use: its version and, from an archive (COMMIT beside harness/), its commit."""
    import aisathome_harness as H

    root = Path(H.__file__).resolve().parent.parent
    commit = None
    for c in (root / "COMMIT", root.parent / "COMMIT"):
        if c.exists():
            commit = c.read_text().strip() or None
            break
    return {"version": H.__version__, "commit": commit}


def harness_version() -> str:
    try:
        return str(harness()["version"])
    except ImportError:
        return "0.0.0"


def engine_build(
    base_url: str,
    key_file: Path | None,
    model: str,
    timeout: float = 120,
    opener: Callable[[urllib.request.Request, float], bytes] | None = None,
) -> Json:
    """One tiny request (max_tokens 1): the node's engine build as its answer names it, and the model; {} when there is
    no answer. The key goes in a header only, never on a redirect, and is never printed."""
    body = {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "ping"}]}
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        if key_file:
            req.add_unredirected_header("Authorization", "Bearer " + Path(key_file).read_text().strip())
        raw = opener(req, timeout) if opener is not None else _open(req, timeout)
        d: Json = json.loads(raw)
    except (urllib.error.URLError, OSError, ValueError):
        return {}
    fp = d.get("system_fingerprint")
    return {"system_fingerprint": str(fp)[:80] if fp else None, "model": str(d.get("model") or "")[:80] or None}


def _open(req: urllib.request.Request, timeout: float) -> bytes:  # pragma: no cover - the network
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def pinned_release(env: Mapping[str, str]) -> Json:
    """A task that named its release (the worker's P2M_RELEASE_ID for its children): the id and the sha256 of the
    archive the runner's list gives it, for the record beside the commit; {} for any other task."""
    rid = env.get("P2M_RELEASE_ID", "").strip()
    return {"release_id": rid, "archive_sha256": env.get("P2M_RELEASE_SHA256", "").strip() or None} if rid else {}


def provenance(env: Mapping[str, str], engine: Json | None = None, rel: Json | None = None) -> Json:
    """The run record's provenance (see the top)."""
    try:
        h = harness()
    except ImportError:
        h = {"version": None, "commit": None}
    idle = env.get("P2M_SLOT_IDLE_S")
    index = env.get("P2M_STATEMENT_INDEX")
    return {
        "research": {**(rel or release()), **pinned_release(env)},
        "harness": h,
        "engine": engine or {},
        "worker": {
            "workers_per_slot": env.get("P2M_WORKERS_PER_SLOT") or None,
            "hold_s": env.get("P2M_HOLD_S") or None,
            "slot_idle_s": idle or None,
            "slot_max_per_slot": (env.get("P2M_SLOT_MAX_PER_SLOT") or None) if idle else None,
            "statement_index": index and Path(index).parent.name,
        },
    }
