# SPDX-License-Identifier: Apache-2.0
"""The queue worker: the harness's loop (`aisathome_harness.worker.Worker`) with prove2me's claim rules.

Held tasks first (this worker's, after a stop), then new claims, one task at a time, each in a child (`p2m-runtime
run-task`). A model worker claims the kinds of the runner's lane table (P2M_LANE_TABLE, format 1: each lane's name,
image, statement index and P2M_CLAIM_KINDS, and, optionally, `code`: the tree of the release that lane runs) and runs
each task's children with its lane's image and index; the submit worker (instance `submit`) claims `p2m-submit` only.
A model worker refuses a submit task and the submit worker every other.

A lane on another release (`code`, the RELEASE.json feature `lane_code`): the lane claims what that release claims,
its tasks' pins are checked against that release's RELEASE.json (`release.runs_at`), and their children run with that
tree's src/ and locked dependencies (deploy/site) first on PYTHONPATH, in place of the worker's own (`lane_path`); the
harness stays the runner's. A lane whose release does not load, or needs a newer harness, is left out (logged), the
others stay. The claim, gates, checkpoints and give-backs stay the worker's own: the worker-to-child contract is the
harness's (`run-task`, `checkpoint-task`, `cleanup-task` with the spec file) and the spec's version.

A task on a release of its own (its spec's `release`, an opaque id the runner's set-up gives meaning to; spec version
3; the RELEASE.json feature `task_release`; the same id is the task's public label `release`): the set-up keeps a list
of the releases unpacked on the host (P2M_RELEASES, format 1: `{"v": 1, "releases": {"<id>": {"dir": "<the unpacked
tree>", "commit": "<40 hex>", "sha256": "<64 hex of its archive>"} | {"refused": "<why>"}}}`); the worker only reads it
(`Releases`: again whenever the file changed) and fetches nothing. Such a task runs as on a lane of that release
(`pinned_lane`: the tree's RELEASE.json checked as a lane's `code` is, and its commit, spec versions, Lean environment,
bundle format and the interpreter its libraries were built for) with the image, index and name of its kind's lane,
for as long as this worker has it (its checkpoint, cleanup and a resume after a give-back or a restart included); the
lane's release never stands in. Two cases are kept apart. A release that is not listed (yet) heals when the set-up
lists it. One that is listed but fails the worker's check, or that the list marks `refused`, needs a new runner: it
is remembered as unusable until the worker restarts, said once in the log, and never tried again. Either way the slot
gate passes the release's tasks over from their label, without a claim (a give-back counts against the task at the
gateway); a claim is given back for its release only when the list changed between the gate's look and the claim. A
claimed task whose label and spec name different releases is a bad task: given back and passed over for 12 hours.
Each child is told the release the worker resolved (P2M_RELEASE_ID) and refuses a task that names another
(runtime/task.py `release_miss`); with a list configured a new claim is only ever the gate's pick (`Picked`).
The submit task stays on the worker's own release. A worker from before spec version 3 gives such a task back at its
pin check.

At a claim (`start`): a task whose pins its lane's release cannot meet (its spec version, scaffold, kind or harness
minimum)
or whose selection's files it lacks is given back at once and passed over for an hour (12 hours for a selection that
never arrives here); a task with a trial bundle gets its selection fetched and checked first (store.ensure_bundle),
and one whose bundle cannot be fetched is given back and passed over for ten minutes. The child's spec gets the task
id and its evidence date (the checkpoint's, else this host's first claim's).

Gates (model workers): the slot gate (P2M_WORKERS_PER_SLOT tasks per model slot online, the idle release, assemblies
and submit tasks take no slot), the memory gate (P2M_SESSION_GB, P2M_CACHE_RESERVE_GB) and one claim at a time per
host (queue/claim.lock). Pause files: queue/pause (model workers), queue/pause-submit. With an S3 store a given-back
task's checkpoint goes up first and spot notices are watched. The idle submit worker reconciles the results hourly.

The boot release (the RELEASE.json feature `boot_switch`): the runner's set-up may switch the release its workers start
from and say so in a file (P2M_BOOT_RELEASE, format 1: `{"v": 1, "desired", "commit", "dir", "state": "current" |
"refused", "reason", "at"}`). A worker (the submit worker too) looks at it in its step, before the harness's, only when
it holds no task and no child of its own runs; it reads the file again only when the file changed (`BootRelease`). When
the file says `current` with a commit other than this worker's release's, the worker logs it, claims nothing more and
exits with BOOT_EXIT (75), which the unit restarts on the release now current. A missing or unreadable file, `refused`,
the same commit, or a worker that does not run from a packaged release (RELEASE.json; a checkout's HEAD is never
switched): it carries on. It exits at most once per target commit: it notes the exit in queue/<name>/boot-exit.json
first, and a worker that comes back on the same commit for the same target logs BOOT RELEASE NOT TAKEN and carries
on instead of looping. It never exits with a task held: a held task
resumes on the tree that claimed it. At start the worker writes its status, queue/<name>/release.json (`{"v": 1,
"commit", "pid", "started", "submit"}`), for the operator's view of which worker runs which release.
"""

from __future__ import annotations

import json
import os
import platform
import re
import socket
import subprocess
import sys
import sysconfig
import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, TypeVar, cast

from aisathome_harness import aws as HA
from aisathome_harness import queue as HQ
from aisathome_harness import slotgate as SG
from aisathome_harness import worker as HW

from prove2me_agent.runtime import config, release
from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import model_pick as MP
from prove2me_agent.runtime import scaffold as SC
from prove2me_agent.runtime import store as S

SKIP_S = 3600.0  # a task whose pins this release cannot meet is left alone this long
SKIP_SELECTION_S = 12 * 3600.0  # one whose selection this release lacks
SKIP_BUNDLE_S = 600.0  # one whose trial bundle could not be fetched or trusted
SKIP_RELEASE_S = 600.0  # one whose release (its spec's `release`) is not in this runner's list yet
RELEASES_FORMAT = 1
NEW_RUNNER = "needs a new runner"  # a release a per-task tree cannot bring: the reason says what differs
LEASE_S = 600
HEARTBEAT_S = 60.0
STOP_WAIT_S = 45.0  # a stopped child's time to exit before it is killed (the unit gives 90)
CKPT_WAIT_S = 50.0  # the checkpoint child after a stop (a spot notice gives 120 s in all)
REPORT_TRIES = 5
REPORT_WAIT_S = 30.0
MAX_CRASHES_IN_A_ROW = 3
LANE_TABLE_FORMAT = 1
LANE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
LANE_IMAGE_RE = re.compile(r"[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
LANE_KINDS_RE = re.compile(r"[a-z0-9-]+(,[a-z0-9-]+)*")
LANE_PATH_MAX = 400
SHA256_RE = re.compile(r"[0-9a-f]{64}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
BOOT_MARK = "boot-exit.json"  # queue/<name>/: the last exit for a boot release ({"target", "from"}), against a loop
BOOT_EXIT = 75  # the worker's exit status after the boot release changed: the unit starts it again (on the new tree)
BOOT_FORMAT = 1
BOOT_MAX_BYTES = 64 * 1024  # the boot release file is a few hundred bytes; a bigger one is not read
STATUS_FORMAT = 1
SLOT_FILE = re.compile(r"slot\.(\d+)")

Json = dict[str, Any]
Log = Callable[[str], None]
T = TypeVar("T")


def _stderr(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def stamped(msg: str) -> None:
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()) + msg, flush=True)


# ----------------------------------------------------------------------------- the lane table


@dataclass(frozen=True)
class Lane:
    """A lane: `code` is the tree of the release it runs when that is not the worker's own, `runs` that release's
    rules (None: the worker's own release)."""

    name: str
    image: str
    statement_index: str | None
    claim_kinds: str
    kinds: tuple[str, ...] = ()
    code: Path | None = None
    runs: release.Runs | None = None
    release_id: str | None = None  # a task's own release (its spec's `release`): the id and its archive's sha256
    sha256: str | None = None


def same_tree(a: Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


@dataclass
class LaneTable:
    """The runner's lanes as a kind -> (image, statement index, release) table. `lanes`: the usable ones, in the file's
    order; `by_kind`: kind -> the first lane that claims it; `kinds`: what the worker claims, in the worker's release's
    order, then a lane release's own kinds."""

    lanes: list[Lane] = field(default_factory=list[Lane])
    by_kind: dict[str, Lane] = field(default_factory=dict[str, Lane])
    kinds: list[str] = field(default_factory=list[str])
    no_index: str = ""

    @classmethod
    def of(cls, lanes: list[Lane], no_index: str, log: Log = _stderr, harness_version: str | None = None) -> LaneTable:
        t = cls(no_index=no_index)
        mine = release.runs()
        hv = harness_version if harness_version is not None else release.harness_version()
        for ln in lanes:
            code, r = ln.code, mine
            if code is not None and same_tree(code, release.CODE_ROOT):
                code = None  # the worker's own tree: its own release
            if code is not None:
                why = None
                try:
                    r = release.runs_at(code)
                    if release.version(hv) < release.version(r.harness_min):
                        why = f"it needs harness {r.harness_min}, this runner has {hv}"
                except ValueError as e:
                    why = str(e)
                if why:
                    log(f"lane table: lane {ln.name}: the release at {code} does not load ({why}); left out")
                    continue
            try:
                got = release.claim_rule(r.model_kinds, r.opt_in_kinds, ln.claim_kinds)
            except ValueError as e:
                log(f"lane table: lane {ln.name} claims nothing in {'its' if code else 'this'} release ({e}); left out")
                continue
            for k in got:
                if k in t.by_kind:
                    log(f"lane table: kind {k} of lane {ln.name} is lane {t.by_kind[k].name}'s")
            own = replace(
                ln, kinds=tuple(k for k in got if k not in t.by_kind), code=code, runs=r if code is not None else None
            )
            t.by_kind.update(dict.fromkeys(own.kinds, own))
            t.lanes.append(own)
        if not t.by_kind:
            raise ValueError("no lane of the table claims a kind of this release")
        order = dict.fromkeys([*mine.model_kinds, *(k for ln in t.lanes for k in ln.kinds)])
        t.kinds = [k for k in order if k in t.by_kind]
        return t

    def runs_of(self, lane: Lane | None) -> release.Runs:
        """The rules of the release a lane runs (no lane: the worker's own)."""
        return lane.runs if lane is not None and lane.runs is not None else release.runs()

    def runs_for(self, kind: object) -> release.Runs:
        """The rules of the release that runs tasks of `kind` here (a kind no lane claims: the worker's own)."""
        return self.runs_of(self.by_kind.get(kind) if isinstance(kind, str) else None)

    def lane_of(self, kind: str | None, spec: Mapping[str, Any] | None = None) -> Lane | None:
        """The lane of a task: by the kind it was claimed as, else by its spec's pinned kind; its scaffold's kind only
        when the spec pins none. A task pinned to a kind no lane here claims has no lane (a held task resumed after a
        restart whose table lost that kind's lane must not run on another lane's release)."""
        spec = spec or {}
        pins: Mapping[str, Any] = spec.get("pins") or {}
        cands: list[str | None] = [kind, pins.get("kind")]
        sc = release.scaffold_of(spec.get("scaffold"))
        if sc is not None and not pins.get("kind"):
            cands.append(release.scaffold_kind(sc))
        for k in cands:
            if k and k in self.by_kind:
                return self.by_kind[k]
        return None

    def env(self, lane: Lane, inherited: str | None = None) -> dict[str, str]:
        """The child's environment over the worker's: the lane's image and index, its name and kinds, and for a lane on
        another release its tree on the path (`lane_path` over `inherited`, the worker's PYTHONPATH)."""
        out = {
            "P2M_LANE": lane.name,
            "P2M_IMAGE": lane.image,
            "P2M_STATEMENT_INDEX": lane.statement_index or self.no_index,
            "P2M_CLAIM_KINDS": lane.claim_kinds,
        }
        if lane.code is not None:
            out["PYTHONPATH"] = lane_path(lane.code, inherited)
        if lane.release_id is not None:  # for the run's record (release.provenance)
            out.update(P2M_RELEASE_ID=lane.release_id, P2M_RELEASE_SHA256=lane.sha256 or "")
        return out


def lane_path(code: Path, inherited: str | None, own: Path = release.CODE_ROOT) -> str:
    """The PYTHONPATH of a child on the release at `code`: its src/ and its locked dependencies (deploy/site, when it
    has them), then the worker's own path (`inherited`) without the worker's tree's src/ and deploy/site (the runner's
    package.env puts them there), so the child imports the lane's code and the runner's harness."""
    mine = {(Path(own) / "src").resolve(), (Path(own) / "deploy" / "site").resolve()}
    keep = [p for p in (inherited or "").split(os.pathsep) if p and Path(p).resolve() not in mine]
    code = Path(code)
    site = code / "deploy" / "site"
    first = [str(code / "src"), *([str(site)] if site.is_dir() else [])]
    return os.pathsep.join(dict.fromkeys([*first, *keep]))


# ----------------------------------------------------------------------------- a task's own release


@dataclass(frozen=True)
class Unpacked:
    """A release unpacked on this host, as the runner's list names it."""

    dir: Path
    commit: str
    sha256: str


@dataclass(frozen=True)
class Refused:
    """A release the runner's set-up lists as one it could not accept, and why."""

    why: str


class NotListed(ValueError):
    """A release that is not in the runner's list (yet): it heals when the set-up lists it."""


class Unusable(ValueError):
    """A release that is listed but cannot run a task on this runner: it needs a new runner."""


def read_releases(path: str | Path | None) -> dict[str, Unpacked | Refused]:
    """The runner's list of releases (the file at `path`, P2M_RELEASES; see the top), by id; NotListed (why) when
    there is no file to read. An entry that is malformed is left out."""
    if not path or not str(path).strip():
        raise NotListed("this runner has no list of unpacked releases (P2M_RELEASES)")
    try:
        d: object = json.loads(Path(str(path).strip()).read_text())
    except (OSError, ValueError) as e:
        raise NotListed(f"the list of unpacked releases is unreadable ({type(e).__name__})") from None
    doc = cast(Json, d) if isinstance(d, dict) else {}
    rels: object = doc.get("releases")
    if type(doc.get("v")) is not int or doc.get("v") != RELEASES_FORMAT or not isinstance(rels, dict):
        raise NotListed(f"the list of unpacked releases is not format {RELEASES_FORMAT}")
    out: dict[str, Unpacked | Refused] = {}
    for key, x in cast(dict[object, object], rels).items():
        ent = cast(Json, x) if isinstance(x, dict) else {}
        if not (isinstance(key, str) and release.RELEASE_ID_RE.fullmatch(key)):
            continue
        tree, commit, sha, refused = ent.get("dir"), ent.get("commit"), ent.get("sha256"), ent.get("refused")
        if isinstance(refused, str) and refused.strip():
            out[key] = Refused(" ".join(refused.split())[:300])
        elif (
            isinstance(tree, str)
            and tree.startswith("/")
            and "\n" not in tree
            and len(tree) < LANE_PATH_MAX
            and isinstance(commit, str)
            and release.COMMIT_RE.fullmatch(commit)
            and isinstance(sha, str)
            and SHA256_RE.fullmatch(sha)
        ):
            out[key] = Unpacked(Path(tree), commit, sha)
    return out


@dataclass(frozen=True)
class Interpreter:
    """What a library must fit: the running Python, its ABI, the machine and the C library."""

    major: int
    minor: int
    cpython: bool
    abi: str  # the ABI tag of an extension built for exactly this Python
    linux: bool
    machine: str
    glibc: tuple[int, int] | None  # None: not the GNU C library (or not told)

    def __str__(self) -> str:
        libc = f"glibc {self.glibc[0]}.{self.glibc[1]}" if self.glibc else "no glibc"
        system = "linux" if self.linux else sys.platform
        return f"Python {self.major}.{self.minor} ({self.abi}) on {system} {self.machine}, {libc}"


def glibc_version() -> tuple[int, int] | None:
    """The running GNU C library's version; None on another C library."""
    try:
        name, _, ver = (os.confstr("CS_GNU_LIBC_VERSION") or "").partition(" ")
        nums = ver.split(".")
        return (int(nums[0]), int(nums[1])) if name == "glibc" else None
    except (AttributeError, OSError, ValueError, IndexError):
        return None


def interpreter() -> Interpreter:
    major, minor = sys.version_info[0], sys.version_info[1]
    free = "t" if sysconfig.get_config_var("Py_GIL_DISABLED") else ""
    linux = sys.platform.startswith("linux")
    return Interpreter(
        major=major,
        minor=minor,
        cpython=sys.implementation.name == "cpython",
        abi=f"cp{major}{minor}{free}",
        linux=linux,
        machine=platform.machine().lower(),
        glibc=glibc_version() if linux else None,
    )


MANYLINUX_OLD = {"manylinux1": (2, 5), "manylinux2010": (2, 12), "manylinux2014": (2, 17)}
_MANYLINUX = re.compile(r"manylinux_(\d+)_(\d+)_(\w+)")
_MANYLINUX_OLD = re.compile(r"(manylinux(?:1|2010|2014))_(\w+)")
_MUSLLINUX = re.compile(r"musllinux_\d+_\d+_(\w+)")


def _python_fits(py: str, abi: str, me: Interpreter) -> bool:
    """A wheel's Python and ABI tags against the interpreter, as an installer pairs them: `py3`/`py3N` (N not newer)
    with no ABI; `cp3N` with this interpreter's own ABI or none (N the same), or with the stable ABI (N not newer)."""
    for pre in ("py", "cp"):
        rest = py.removeprefix(pre + str(me.major))
        if not py.startswith(pre + str(me.major)) or (rest and not rest.isdigit()):
            continue
        if pre == "py":
            return abi == "none" and (not rest or int(rest) <= me.minor)
        if not (me.cpython and rest):
            return False
        if abi == "abi3":
            return int(rest) <= me.minor and not me.abi.endswith("t")
        return int(rest) == me.minor and abi in ("none", me.abi)
    return False


def _platform_fits(plat: str, me: Interpreter) -> bool:
    """A wheel's platform tag against the host: `any`; on Linux `linux_<machine>`, or a manylinux tag of this machine
    (exactly) whose GNU C library is not newer than the running one (a musllinux one never fits it; on another C
    library its version is not judged). On another system only a Linux tag is refused."""
    if plat == "any":
        return True
    if not me.linux:
        return "linux" not in plat
    if plat == f"linux_{me.machine}":
        return True
    m = _MANYLINUX.fullmatch(plat)
    old = _MANYLINUX_OLD.fullmatch(plat)
    if m or old:
        need = (int(m[1]), int(m[2])) if m else MANYLINUX_OLD[old[1]] if old else (0, 0)
        machine = m[3] if m else old[2] if old else ""
        return machine == me.machine and me.glibc is not None and me.glibc >= need
    musl = _MUSLLINUX.fullmatch(plat)
    return musl is not None and musl[1] == me.machine and me.glibc is None


def _tag_fits(tag: str, me: Interpreter) -> bool:
    parts = tag.split("-")
    if len(parts) != 3:
        return True  # not a tag this reads: no reason to refuse
    pys, abis, plats = (x.split(".") for x in parts)
    return any(_python_fits(p, a, me) for p in pys for a in abis) and any(_platform_fits(p, me) for p in plats)


def site_misfit(site: Path, me: Interpreter | None = None) -> str | None:
    """Why a release's own libraries (its deploy/site) do not fit the running interpreter, or None: read from what the
    libraries themselves record (each `*.dist-info/WHEEL`'s `Tag:` lines: the Python, ABI and platform it was built
    for; `_python_fits`, `_platform_fits`). A release records nothing else about the interpreter; a library without
    the record is not judged."""
    me = me or interpreter()
    for w in sorted(site.glob("*.dist-info/WHEEL")) if site.is_dir() else []:
        try:
            lines = w.read_text(errors="replace").splitlines()
        except OSError:
            continue
        tags = [ln.split(":", 1)[1].strip() for ln in lines if ln.startswith("Tag:")]
        if tags and not any(_tag_fits(t, me) for t in tags):
            return f"its library {w.parent.name.removesuffix('.dist-info')[:60]} is built for {tags[0][:60]}, not {me}"
    return None


def pinned_lane(base: Lane, key: str, got: Unpacked, harness_version: str) -> Lane:
    """The lane a task that names release `key` runs on: `base` (its kind's lane: the image, the index, the name)
    with the tree and rules of the listed release `got`; Unusable (why) when that release cannot run a task on this
    runner. The tree's RELEASE.json is checked as a lane's `code` is (`LaneTable.of`), and against what a tree cannot
    bring with it: the runner's harness, the Lean environment of the lane, the bundle format the worker fetches, the
    interpreter, and that it reads a spec that names its release."""
    have = base.runs.env_key if base.runs is not None else release.own_env_key()
    if same_tree(got.dir, release.CODE_ROOT):  # the worker's own tree: its own release, when the entry is that one
        mine = release.release().get("commit")
        if mine != got.commit:
            raise Unusable(f"the tree at {got.dir} is commit {str(mine)[:12]}, the list says {got.commit[:12]}")
        if have != release.own_env_key():
            raise Unusable(f"its Lean environment is this worker's, lane {base.name}'s is {str(have)[:16]}")
        return replace(base, code=None, runs=None, release_id=key, sha256=got.sha256)
    try:
        r = release.runs_at(got.dir)
        if release.version(harness_version) < release.version(r.harness_min):
            raise ValueError(f"it needs harness {r.harness_min}, this runner has {harness_version}")
    except ValueError as e:
        raise Unusable(f"the release at {got.dir} does not load ({e})") from None
    if r.commit != got.commit:
        raise Unusable(f"the tree at {got.dir} is commit {str(r.commit)[:12]}, the list says {got.commit[:12]}")
    if release.RELEASE_SPEC_VERSION not in r.spec_versions:
        raise Unusable(f"it reads spec versions {list(r.spec_versions)}, not {release.RELEASE_SPEC_VERSION}")
    if r.env_key is None or r.env_key != have:
        raise Unusable(f"its Lean environment is {str(r.env_key)[:16]}, lane {base.name}'s is {str(have)[:16]}")
    if r.bundles != release.BUNDLE_FORMAT:
        raise Unusable(f"it reads bundle format {r.bundles}, this worker fetches {release.BUNDLE_FORMAT}")
    why = site_misfit(got.dir / "deploy" / "site")
    if why:
        raise Unusable(why)
    return replace(base, code=got.dir, runs=r, release_id=key, sha256=got.sha256)


class Releases:
    """The runner's list of unpacked releases as a worker uses it. The file is read again only when it changed (its
    stat), so the slot gate may ask for every listed task. A release found unusable (`Unusable`: its tree fails the
    worker's check, or the list marks it refused) is remembered per lane until the worker restarts, said once in the
    log and never checked again; a usable one's lane is kept while its entry stays the same."""

    def __init__(self, path: str | Path | None, harness_version: str, log: Log = _stderr) -> None:
        self.path = str(path).strip() if path is not None and str(path).strip() else None
        self.harness_version, self.log = harness_version, log
        self.unusable: dict[tuple[str, str], str] = {}  # (id, lane) -> why
        self._stat: tuple[int, int, int] | None = None
        self._listed: dict[str, Unpacked | Refused] = {}
        self._why: str | None = None
        self._lanes: dict[tuple[str, str], tuple[Unpacked, Lane]] = {}

    def listed(self) -> dict[str, Unpacked | Refused]:
        """The list now; NotListed (why) when there is none to read."""
        if self.path is None:
            raise NotListed("this runner has no list of unpacked releases (P2M_RELEASES)")
        try:
            st = os.stat(self.path)
            stat = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError as e:
            self._stat = None
            raise NotListed(f"the list of unpacked releases is unreadable ({type(e).__name__})") from None
        if stat != self._stat:
            self._listed, self._why = {}, None
            try:
                self._listed = read_releases(self.path)
            except NotListed as e:
                self._why = str(e)
            self._stat = stat
        if self._why is not None:
            raise NotListed(self._why)
        return self._listed

    def lane(self, base: Lane, key: object) -> Lane:
        """The lane of a task that names release `key`, on its kind's lane `base` (`pinned_lane`); NotListed or
        Unusable (why) when the release cannot run it here now."""
        if not (isinstance(key, str) and release.RELEASE_ID_RE.fullmatch(key)):
            raise Unusable("not a release id")
        k = (key, base.name)
        if k in self.unusable:
            raise Unusable(self.unusable[k])
        got = self.listed().get(key)
        if got is None:
            raise NotListed("it is not in this runner's list of unpacked releases")
        if isinstance(got, Refused):
            why = f"the runner's set-up refused it: {got.why}"
        else:
            hit = self._lanes.get(k)
            if hit is not None and hit[0] == got:
                return hit[1]
            try:
                lane = pinned_lane(base, key, got, self.harness_version)
            except Unusable as e:
                why = str(e)
            else:
                self._lanes[k] = (got, lane)
                return lane
        self.unusable[k] = why
        self.log(
            f"RELEASE UNUSABLE: release {key} cannot run tasks on lane {base.name} of this runner ({NEW_RUNNER}): "
            f"{why}. Its tasks are passed over until this worker restarts."
        )
        raise Unusable(why)


class Picked(SG.Picking):
    """The slot gate's pick, and with a list of unpacked releases nothing else: a new claim the gate picked no task
    for (it saw nothing queued, or could not read the list of tasks) is not sent, where the harness would claim by
    kind and could be handed a task posted since, whose release the gate never judged (a task given back counts
    against it at the gateway). The worker asks again at its next poll. Without a list, as the harness has it."""

    def __init__(self, client: Any, gate: SG.SlotGate, releases: Releases) -> None:
        super().__init__(client, gate)
        self._releases = releases

    def claim(
        self,
        worker: str,
        lease_seconds: int = HQ.DEFAULT_LEASE_S,
        kinds: list[str] | None = None,
        task: str | None = None,
        **kw: Any,
    ) -> Any:
        if task is None and not self._gate.pick and self._releases.path is not None:
            return 204, {}
        return super().claim(worker, lease_seconds, kinds=kinds, task=task, **kw)


def release_name(key: object, full: bool = False) -> str:
    """A spec's `release` for a line: the id (`full`, the worker's log), or for a reason sent to the gateway, whose
    text rule takes a long id for a secret, its last 12 characters; a value that is not an id, shortened."""
    if isinstance(key, str) and release.RELEASE_ID_RE.fullmatch(key):
        return key if full or len(key) < 32 else "…" + key[-12:]
    return HQ.safe_text(repr(key), 40)


def label_misses(task: Mapping[str, Any]) -> list[str]:
    """Why a claimed model task is a bad task ([]: it is not): its public label `release` and its spec's `release`
    are set together, to the same id (the slot gate reads the label, the worker runs by the spec); a `model` label
    names its spec's `model`. A spec's model without the label is a task from a release before the label (the leaf's
    later tasks are made by the release its first task named), not a bad one."""
    spec: Mapping[str, Any] = task.get("spec") or {}
    labels: Mapping[str, Any] = task.get("labels") or {}
    out: list[str] = []
    lab, named = labels.get("release"), spec.get("release")
    if lab != named:
        out.append(f"a bad task: its label names release {release_name(lab)}, its spec {release_name(named)}")
    lab_m, named_m = labels.get("model"), spec.get("model")
    if lab_m is not None and lab_m != named_m:  # no values in the reason: they are the task's, not checked text
        out.append(f"a bad task: its label names a model, its spec {'another' if named_m is not None else 'none'}")
    return out


def release_misses(spec: Mapping[str, Any]) -> list[str]:
    """What of a task's spec version and its `release` do not go together, or that this worker's own release could
    not follow up ([]: nothing): version 3 is a spec that names its release, and no other does (a worker from before
    version 3 gives it back; it would run the task on its lane's release). The task's submit task runs on the worker's
    own release, which reads a submit spec of the versions it knows and never its scaffold's declaration; so the
    task's version must be one of this release's."""
    v, named = spec.get("v"), spec.get("release") is not None
    if named != (v == release.RELEASE_SPEC_VERSION):
        which = "names a release" if named else "names no release"
        return [f"spec version {v!r} {which}: version {release.RELEASE_SPEC_VERSION} is the one that names one"]
    if named and v not in release.SPEC_VERSIONS:  # pragma: no cover - a later version that names a release
        return [f"{NEW_RUNNER}: this worker's release could not read the submit task of spec version {v!r}"]
    return []


def no_index(work: Path) -> str:
    """A lane without an index: a path that is never there, so the child never finds another lane's index."""
    return str(Path(work) / "statement-index" / "none" / "index.sqlite")


def read_lane_table(path: Path, work: Path, log: Log = _stderr, harness_version: str | None = None) -> LaneTable:
    """The table at `path`; ValueError (why) when it cannot be used. A lane whose release does not load is left out."""
    try:
        d: object = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"lane table {path}: unreadable ({type(e).__name__})") from None
    if not isinstance(d, dict) or d.get("format") != LANE_TABLE_FORMAT or not isinstance(d.get("lanes"), list):  # pyright: ignore[reportUnknownMemberType] - JSON
        raise ValueError(f"lane table {path}: not format {LANE_TABLE_FORMAT} with a list of lanes")
    lanes: list[Lane] = []
    for ln in d["lanes"]:  # pyright: ignore[reportUnknownVariableType] - JSON
        if not isinstance(ln, dict):
            raise ValueError(f"lane table {path}: a lane that is not an object")
        name, image, idx, kinds = ln.get("name"), ln.get("image"), ln.get("statement_index"), ln.get("claim_kinds")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType] - JSON
        code = cast(object, ln.get("code"))  # pyright: ignore[reportUnknownMemberType] - JSON
        if not (isinstance(name, str) and LANE_NAME_RE.fullmatch(name)):
            raise ValueError(f"lane table {path}: lane name {str(name)[:40]!r}")  # pyright: ignore[reportUnknownArgumentType]
        if not (isinstance(image, str) and LANE_IMAGE_RE.fullmatch(image)):
            raise ValueError(f"lane table {path}: lane {name}: image {str(image)[:80]!r}")  # pyright: ignore[reportUnknownArgumentType]
        if idx is not None and not (
            isinstance(idx, str) and idx.startswith("/") and "\n" not in idx and len(idx) < 400
        ):
            raise ValueError(f"lane table {path}: lane {name}: statement_index {str(idx)[:80]!r}")  # pyright: ignore[reportUnknownArgumentType]
        if not (isinstance(kinds, str) and LANE_KINDS_RE.fullmatch(kinds) and len(kinds) <= 200):
            raise ValueError(f"lane table {path}: lane {name}: claim_kinds {str(kinds)[:80]!r}")  # pyright: ignore[reportUnknownArgumentType]
        if code is not None and not (
            isinstance(code, str) and code.startswith("/") and "\n" not in code and len(code) < LANE_PATH_MAX
        ):
            raise ValueError(f"lane table {path}: lane {name}: code {str(code)[:80]!r}")
        lanes.append(Lane(name, image, idx, kinds, code=Path(code) if isinstance(code, str) else None))
    return LaneTable.of(lanes, no_index(work), log=log, harness_version=harness_version)


# ----------------------------------------------------------------------------- what a claimed task needs here


def pin_misses(spec: Mapping[str, Any], harness_version: str, runs: release.Runs | None = None) -> list[str]:
    """What of a claimed task's pins the release that runs it (`runs`: its lane's; default this one) cannot meet ([]:
    all met): the spec version (the pins' is the spec's own), the scaffold and its kind, the harness minimum, and for
    a spec that names its model (`model`) the release's feature `task_model`, without which its child would run the
    runner's model. The statement index is the child's check (a host's missing index gives it back)."""
    r = runs or release.runs()
    if spec.get("v") not in r.spec_versions:
        return [f"spec version {spec.get('v')!r} unknown to this release"]
    pins: Mapping[str, Any] = spec.get("pins") or {}
    name = spec.get("scaffold")
    kinds = r.scaffolds.get(name) if isinstance(name, str) else None
    if kinds is None:
        why = "is retired" if isinstance(name, str) and name in SC.RETIRED else "is not registered"
        return [f"scaffold {name!r} {why} (this release runs {', '.join(r.scaffolds)})"]
    out: list[str] = []
    if pins.get("scaffold") != name or pins.get("kind") not in kinds:
        out.append(
            f"pins name scaffold {pins.get('scaffold')!r}, kind {pins.get('kind')!r}; this release runs "
            f"{name!r} as {' or '.join(map(repr, kinds))}"
        )
    if pins.get("spec") not in r.spec_versions or pins.get("spec") != spec.get("v"):
        out.append(f"spec version {pins.get('spec')!r} in the pins")
    if spec.get("model") and "task_model" not in r.features:
        out.append("the spec names its model; this release does not read it (no feature task_model)")
    try:
        if release.version(harness_version) < release.version(pins.get("harness_min")):
            out.append(f"harness {harness_version} is below the pinned {pins.get('harness_min')}")
    except ValueError as e:
        out.append(str(e))
    return out


def has_selection(snap: object, root: Path) -> bool:
    return S.selection_ok(snap) and (root / str(snap) / "selection.json").is_file()


def selection_misses(spec: Mapping[str, Any], root: Path) -> list[str]:
    """The trial files a claimed model task's leaf needs that this host lacks: raw/<selection>/selection.json, the
    leaf in it, the definitions of its closure in raw/<selection>/mirror/Definitions. [] when all are here (or the spec
    names no selection or leaf: the child fails that)."""
    snap, leaf = spec.get("selection"), spec.get("leaf")
    if not (S.selection_ok(snap) and isinstance(leaf, str) and leaf):
        return []
    f = root / str(snap) / "selection.json"
    if not f.is_file():
        return [f"selection {snap} is not in this release (no raw/{snap}/selection.json)"]
    try:
        ls: list[Any] = json.loads(f.read_text())["leaves"]
        lf: Json | None = next(
            (cast(Json, x) for x in ls if isinstance(x, dict) and cast(Json, x).get("id") == leaf), None
        )
    except (OSError, ValueError, KeyError, TypeError) as e:
        return [f"selection {snap}: raw/{snap}/selection.json unreadable here ({type(e).__name__})"]
    if lf is None:
        return [f"leaf {leaf} is not in this release's selection {snap}"]
    closure: object = lf.get("closure") or []
    if not isinstance(closure, list):
        return [f"selection {snap}: leaf {leaf}'s closure unreadable here"]
    defs = root / str(snap) / "mirror" / "Definitions"
    gone: list[object] = [
        s
        for s in closure  # pyright: ignore[reportUnknownVariableType] - JSON
        if not (isinstance(s, str) and "/" not in s and s not in ("", ".", "..") and (defs / f"Def_{s}.lean").is_file())
    ]
    if gone:
        more = ", ..." if len(gone) > 1 else ""
        what = f"{len(gone)} definition(s) of leaf {leaf} not in raw/{snap}/mirror (Def_{gone[0]}.lean{more})"
        return [f"selection {snap}: {what}"]
    return []


def runnable_label(
    t: Mapping[str, Any], root: Path, lanes: LaneTable | None = None, releases: Releases | None = None
) -> str | None:
    """From a task's public labels (the list has no spec): why the release that would run it cannot, or None. That
    release is the one its `release` label names, when it has one: the task is runnable only when that release is in
    the runner's list now and usable on the lane of the task's kind (`Releases.lane`), and its scaffold and kind are
    checked against that release; so a task whose release is not here is passed over without a claim. Else it is its
    kind's lane's release, else this one."""
    lab: Mapping[str, Any] = t.get("labels") or {}
    sc, snap, key, kind = lab.get("scaffold"), lab.get("selection"), lab.get("release"), t.get("kind")
    r = lanes.runs_for(kind) if lanes is not None else release.runs()
    what = "this release"
    if key:
        base = lanes.by_kind.get(kind) if lanes is not None and isinstance(kind, str) else None
        if base is None or lanes is None or releases is None:
            return f"release {release_name(key, full=True)}: this worker takes no task that names its release"
        try:
            r = lanes.runs_of(releases.lane(base, key))
        except ValueError as e:
            return f"release {release_name(key, full=True)}: {e}"
        what = f"release {key}"
        if sc and sc in r.scaffolds and kind not in r.scaffolds[sc]:
            return f"{what} does not run scaffold {sc} as kind {kind}"
    if sc and sc not in r.scaffolds:
        return f"scaffold {sc} is not in {what}"
    if snap and not has_selection(snap, root) and not lab.get("bundle"):
        return f"selection {snap} is not in this release"
    return None


# ----------------------------------------------------------------------------- the evidence date


def task_date(tid: str, work: Path, clock: Callable[[], float] = time.time) -> str:
    """The day a task's evidence is filed under on this host, fixed by the first worker here that claims it."""
    d = Path(work) / "queue" / "dates"
    d.mkdir(parents=True, exist_ok=True)
    f = d / tid
    try:
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return f.read_text().strip()
    with os.fdopen(fd, "w") as fh:
        fh.write(time.strftime("%Y-%m-%d", time.gmtime(clock())) + "\n")
    return f.read_text().strip()


def set_task_date(tid: str, date: str, work: Path) -> None:
    """The task's date from its checkpoint (the first claim anywhere), over this host's."""
    d = Path(work) / "queue" / "dates"
    d.mkdir(parents=True, exist_ok=True)
    (d / tid).write_text(date + "\n")


# ----------------------------------------------------------------------------- the gates


class BackingOff:
    """The submit worker's client: its claims answer 204 while the worker backs off after a trial bundle it could not
    fetch; every other call goes to the client."""

    def __init__(self, client: Any, worker: Worker) -> None:
        self._c, self._w = client, worker

    def __getattr__(self, name: str) -> Any:
        return getattr(self._c, name)

    def claim(self, *a: Any, **k: Any) -> tuple[int, Any]:
        if self._w.backoff_until > self._w.clock.time():
            return 204, None
        return self._c.claim(*a, **k)


def slot_gate(
    client: G.Queue,
    wc: config.WorkerConfig,
    name: str,
    kinds: list[str],
    root: Path,
    memory: Callable[[], str | None] | None,
    lanes: LaneTable | None = None,
    releases: Releases | None = None,
    default_model: str | None = None,
    any_models: tuple[str, ...] = (),
) -> SG.SlotGate:
    """The harness's slot gate as this worker uses it; `default_model` (the role a task without a `model` label runs
    on, `gateway.default_model`) and `any_models` (P2M_MODEL_EITHER: such a task may run on any of them, model_pick)
    only to a harness whose gate takes them."""
    idle = wc.slot_idle_s
    return SG.SlotGate(
        client,
        wc.per_slot,
        stats=client.stats,
        worker=name,
        kinds=kinds,
        runnable=lambda t: runnable_label(t, root, lanes, releases),
        memory=memory,
        idle_s=idle,
        max_per_slot=wc.slot_max_per_slot if idle is not None else 2,
        startup_s=wc.slot_startup_s if idle is not None else SG.STARTUP_S,
        uses_model=G.uses_model,
        **G.harness_kwargs(
            SG.SlotGate, default_model=default_model, **({"any_models": list(any_models)} if any_models else {})
        ),
    )


def prune_slots(state: Path, build_slots: int | None, log: Log = stamped) -> list[str]:
    """With P2M_BUILD_SLOTS set, slot files above it (made before the setting) are removed: the sandboxes' build slot
    script counts the files it sees. A slot held right now keeps its lock (an open file)."""
    if build_slots is None:
        return []
    d = Path(state) / "slots"
    gone: list[str] = []
    for f in sorted(d.glob("slot.*")) if d.is_dir() else []:
        m = SLOT_FILE.fullmatch(f.name)
        if m and int(m.group(1)) > build_slots:
            try:
                f.unlink()
                gone.append(f.name)
            except OSError as e:
                log(f"build slots: {f.name}: {HQ.safe_text(e, 200)}")
    if gone:
        log(f"build slots: P2M_BUILD_SLOTS={build_slots}, removed {', '.join(gone)}")
    return gone


def warm_loop(stop: threading.Event, every_s: float, warm: Callable[[], object], log: Log = stamped) -> None:
    """`warm()` every `every_s` seconds until `stop` is set; errors logged."""
    while not stop.wait(every_s):
        try:
            warm()
        except Exception as e:  # noqa: BLE001 - a speed-up never stops the worker
            log(f"Mathlib pre-warm: {type(e).__name__}: {HQ.safe_text(e, 200)}")


# ----------------------------------------------------------------------------- the boot release


class BootRelease:
    """The runner's boot release file (P2M_BOOT_RELEASE) as this worker reads it: `due()` is the commit the worker
    should restart on, or None (carry on). Each look is one small read (the file is a few hundred bytes); it is parsed,
    and a refusal logged, only when its bytes changed. `own` is this worker's release commit; without a 40-hex one the
    switch is off (said once)."""

    def __init__(self, path: str | Path | None, own: object, log: Log = stamped) -> None:
        self.path = Path(path) if path else None
        self.own = own if isinstance(own, str) and COMMIT_RE.fullmatch(own) else None
        self.log = log
        self.seen: bytes | None = None
        self.want: str | None = None
        if self.path is not None and self.own is None:
            self.log(f"boot release: off (this worker's own release commit is not known: {str(own)[:60]!r})")
            self.path = None

    def due(self) -> str | None:
        """The commit of a boot release other than ours that the file says is current, else None. Never raises."""
        if self.path is None:
            return None
        try:
            with open(self.path, "rb") as fh:
                raw = fh.read(BOOT_MAX_BYTES + 1)
        except OSError:
            self.seen, self.want = None, None  # missing or unreadable: carry on, and read it again next time
            return None
        if raw != self.seen:
            self.seen = raw
            self.want = self._read(raw)
        return self.want

    def _read(self, raw: bytes) -> str | None:
        """The file's bytes, parsed once per change: the other commit when it says current, else None (logged)."""
        if len(raw) > BOOT_MAX_BYTES:
            self.log(f"boot release: {self.path} is over {BOOT_MAX_BYTES} bytes; not read, carrying on")
            return None
        try:
            doc = json.loads(raw)
        except ValueError as e:
            self.log(f"boot release: {self.path} unreadable ({type(e).__name__}); carrying on")
            return None
        if not isinstance(doc, dict):
            self.log(f"boot release: {self.path} is not an object; carrying on")
            return None
        doc = cast(Json, doc)
        if doc.get("v") != BOOT_FORMAT:
            self.log(f"boot release: format {str(doc.get('v'))[:20]!r} unknown; carrying on")
            return None
        state, commit = doc.get("state"), doc.get("commit")
        if state == "refused":
            self.log(
                f"boot release: {str(doc.get('desired'))[:64]} refused by the runner"
                f" ({HQ.safe_text(doc.get('reason') or '', 300)}); carrying on"
            )
            return None
        if state != "current" or not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
            self.log(f"boot release: state {str(state)[:20]!r}, commit {str(commit)[:44]!r} not usable; carrying on")
            return None
        return None if commit == self.own else commit


def packaged_commit(here: Path | None = None) -> str | None:
    """This code's commit when it runs from a packaged release (RELEASE.json beside it), else None: a checkout's
    HEAD is never the boot release the runner switches, so the switch stays off there."""
    r = release.release(here) if here is not None else release.release()
    c = r.get("commit")
    return c if r.get("source") == "RELEASE.json" and isinstance(c, str) else None


def write_status(state: Path, commit: object, submit: bool, log: Log = stamped, clock: Any = time) -> bool:
    """queue/<name>/release.json, moved into place whole: which release this worker runs. Never raises."""
    doc = {
        "v": STATUS_FORMAT,
        "commit": commit if isinstance(commit, str) else None,
        "pid": os.getpid(),
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock.time())),
        "submit": bool(submit),
    }
    f = Path(state) / "release.json"
    tmp = f.with_name(f".release.json.{os.getpid()}.tmp")
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(doc) + "\n")
        tmp.replace(f)
        return True
    except OSError as e:
        log(f"status: {f} not written ({type(e).__name__}: {HQ.safe_text(e, 200)})")
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        return False


# ----------------------------------------------------------------------------- the worker


class Worker(HW.Worker):
    """See the module docstring. The child command, the clock and the store are parameters for the tests."""

    def __init__(
        self,
        client: Any,
        name: str,
        state: Path,
        *,
        work: Path,
        child: list[str],
        submit: bool,
        lanes: LaneTable | None,
        store: S.Store | None,
        gate: Callable[[], str | None] | None = None,
        harness_version: str = "0.0.0",
        releases: Releases | str | Path | None = None,
        reconcile: list[str] | None = None,
        reconcile_every_s: float = 3600.0,
        lease_s: int = LEASE_S,
        heartbeat_s: float = HEARTBEAT_S,
        poll_s: float = 60.0,
        stop_wait_s: float = STOP_WAIT_S,
        report_wait_s: float = REPORT_WAIT_S,
        min_free_gb: float = 8.0,
        keep_trees: bool = False,
        hold_s: int | None = None,
        spot_watch: bool = False,
        spot_every_s: float = 5.0,
        busy_file: Path | None = None,
        boot_release: str | Path | None = None,
        commit: object = None,
        log: Log = stamped,
        **kw: Any,
    ) -> None:
        self.work, self.store, self.submit = Path(work), store, submit
        # this worker's release commit (RELEASE.json beside the code) and the runner's boot release file
        self.commit = commit if commit is not None or not boot_release else packaged_commit()
        self.boot = BootRelease(boot_release, self.commit, log) if boot_release else None
        self.exit_status: int | None = None
        self.boot_stuck: str | None = None
        self.lanes = None if submit else lanes
        self.harness_version = harness_version
        self.reconcile_cmd = reconcile
        self.reconcile_every_s = reconcile_every_s
        self.reconcile_proc: subprocess.Popen[bytes] | None = None
        self.reconcile_at: float | None = None
        self.bundle_store: S.Store | None = store
        self.backoff_until = 0.0
        self.claimed_kind: dict[str, str | None] = {}
        # the list of unpacked releases (P2M_RELEASES), for the tasks that name their release; the slot gate's too
        self.releases = releases if isinstance(releases, Releases) else Releases(releases, harness_version, log)
        self.pinned: dict[str, Lane] = {}  # a task on a release of its own: its lane, for as long as it is here
        if submit:
            kinds = [release.SUBMIT_KIND]
            gate = None  # no model, so no model slots to wait for
        elif self.lanes is not None:
            kinds = list(self.lanes.kinds)
        else:
            raise ValueError("a model worker needs the lane table (P2M_LANE_TABLE)")
        watchers: tuple[Callable[[Log], Any], ...] = (
            (lambda on: HA.NoticeWatch(on, every_s=spot_every_s, log=log),) if spot_watch else ()
        )
        describe = (
            (f"; checkpoints in {S.where(store)}" if store is not None else "")
            + (f"; hold {hold_s} s" if hold_s is not None else "")
            + ("; spot notices watched" if spot_watch else "")
            + (f"; submit worker ({release.SUBMIT_KIND} only)" if submit else "")
            + (f"; boot release {boot_release}" if self.boot is not None and self.boot.path is not None else "")
            + (
                "; lanes " + ", ".join(f"{ln.name} ({','.join(ln.kinds)}{lane_release(ln)})" for ln in self.lanes.lanes)
                if self.lanes is not None
                else ""
            )
        )
        limit: Json = {"gate": gate, "claim_lock": self.work / "queue" / "claim.lock"} if gate is not None else {}
        if submit:
            client = BackingOff(client, self)
        if isinstance(gate, SG.SlotGate):
            client = Picked(client, gate, self.releases)
            session = getattr(gate.memory, "session", 0)
            describe += f"; memory gate {session:g} GB per session" if session else ""
        super().__init__(
            client,
            name,
            state,
            child,
            on_claim=self.spec_of,
            kinds=kinds,
            lease_s=lease_s,
            heartbeat_s=heartbeat_s,
            poll_s=poll_s,
            stop_wait_s=stop_wait_s,
            checkpoint_wait_s=CKPT_WAIT_S,
            report_tries=REPORT_TRIES,
            report_wait_s=report_wait_s,
            max_crashes=MAX_CRASHES_IN_A_ROW,
            min_free_gb=min_free_gb,
            disk_path=self.work,
            pause_file=self.work / "queue" / ("pause-submit" if submit else "pause"),
            keep_trees=keep_trees,
            checkpoints=store is not None,
            hold_s=hold_s,
            watchers=watchers,
            busy_file=None if submit else busy_file,
            describe=describe,
            log=log,
            **limit,
            **kw,
        )

    @property
    def raw(self) -> Path:
        return S.raw_root(self.work)

    def lane_runs(self, kind: object, spec: Mapping[str, Any], tid: str | None = None) -> release.Runs:
        """The rules of the release a model task runs on: its own release's when its spec names one (resolved at the
        claim), else its lane's (by the kind claimed, else its pins), else ours."""
        if self.lanes is None:
            return release.runs()
        if tid is not None and tid in self.pinned:
            return self.lanes.runs_of(self.pinned[tid])
        return self.lanes.runs_of(self.lanes.lane_of(kind if isinstance(kind, str) else None, spec))

    def pin(self, tid: str, kind: object, spec: Mapping[str, Any]) -> Lane:
        """The lane of a task whose spec names its release, kept for as long as the task is here; ValueError (why)
        (NotListed, Unusable) when that release cannot run it on this host now (`Releases.lane`)."""
        if tid in self.pinned:
            return self.pinned[tid]
        if self.lanes is None:
            raise Unusable("this worker has no lanes")
        base = self.lanes.lane_of(kind if isinstance(kind, str) else None, spec)
        if base is None:
            raise Unusable("no lane of the table owns its kind")
        lane = self.releases.lane(base, spec.get("release"))
        self.pinned[tid] = lane
        return lane

    def start(self, task: Json, lease: str) -> None:
        spec: Json = task.get("spec") or {}
        model = not (self.submit or spec.get("role") == "submit")
        tid = str(task.get("id"))
        if model and (bad := label_misses(task) or release_misses(spec)):
            self.log(f"[{tid}] {'; '.join(bad)}")
            self.skip_task(task, lease, "; ".join(bad), SKIP_SELECTION_S)
            return
        if model and spec.get("release") is not None:
            # before the pins: they are checked against the release that will run the task, never the lane's. The slot
            # gate passed the task from its label, so a miss here is the list changed since (or a worker without the
            # gate): a release not listed is passed over shortly, an unusable one for long.
            key = release_name(spec.get("release"), full=True)
            try:
                lane = self.pin(tid, task.get("kind"), spec)
            except ValueError as e:
                self.log(f"[{tid}] release {key}: not usable here ({str(e)[:400]})")
                soon = isinstance(e, NotListed)
                why = f"release {release_name(spec.get('release'))}: {'' if soon else NEW_RUNNER + ': '}{e}"
                self.skip_task(task, lease, why, SKIP_RELEASE_S if soon else SKIP_SELECTION_S)
                return
            commit = (lane.runs.commit if lane.runs is not None else release.release().get("commit")) or "?"
            where = lane.code if lane.code is not None else "the worker's own tree"
            self.log(f"[{tid}] release {key}: commit {commit}, sha256 {lane.sha256}, {where}, on lane {lane.name}")
        pins = pin_misses(spec, self.harness_version, self.lane_runs(task.get("kind"), spec, tid)) if model else []
        if not pins and spec.get("bundle"):
            why = self.ensure_bundle(spec)
            if why:
                if not isinstance(self.gate, SG.SlotGate):
                    self.backoff_until = self.clock.time() + SKIP_BUNDLE_S
                self.skip_task(task, lease, why, SKIP_BUNDLE_S)
                return
        sel = selection_misses(spec, self.raw) if model and not pins else []
        if pins or sel:
            self.skip_task(task, lease, "; ".join(pins or sel), SKIP_SELECTION_S if sel else SKIP_S)
            return
        super().start(task, lease)
        if not self.held_file(tid).exists():  # refused or done: nothing of the task stays
            self.pinned.pop(tid, None)

    def run_forever(self, once: bool = False) -> int:
        """The harness's loop, after the status file; BOOT_EXIT when it stopped for a new boot release."""
        if self.commit is None:
            self.commit = release.release().get("commit")
        write_status(self.state, self.commit, self.submit, self.log, self.clock)
        code = super().run_forever(once=once)
        return self.exit_status if self.exit_status is not None else code

    def idle(self) -> bool:
        """No task held (held/ empty: the harness's step would resume one first) and no child of ours running."""
        if next((self.state / "held").glob("*.json"), None) is not None:
            return False
        return all(p is None or p.poll() is not None for p in (self.proc, self.reconcile_proc))

    def boot_switch(self) -> bool:
        """Stop for the boot release when it changed and this worker is idle (the same thread as the claim, before
        it, so no claim can race it): one log line, no more claims, BOOT_EXIT. False: carry on."""
        if self.boot is None or self.stopping.is_set() or not self.idle():
            return False
        want = self.boot.due()
        if want is None or self.boot_exited_before(want):
            return False
        self.mark_boot_exit(want)
        self.log(
            f"BOOT RELEASE CHANGED: the runner's boot release is now commit {want}, this worker runs"
            f" {self.commit}; idle with no task held, so it stops claiming and exits {BOOT_EXIT} to restart on it"
        )
        self.exit_status = BOOT_EXIT
        self.stopping.set()
        return True

    def boot_exited_before(self, want: str) -> bool:
        """True when this worker already exited for `want` from the commit it still runs: the restart did not start
        the new tree (the unit's path, a failed switch), so a second exit would only loop. Logged loudly once per
        target; it then carries on, claiming, on its own release."""
        try:
            m = json.loads((self.state / BOOT_MARK).read_text())
        except (OSError, ValueError):
            return False
        if not isinstance(m, dict):
            return False
        m = cast(Json, m)
        if m.get("target") != want or m.get("from") != self.commit:
            return False
        if self.boot_stuck != want:
            self.boot_stuck = want
            self.log(
                f"BOOT RELEASE NOT TAKEN: this worker exited once to restart on commit {want} and came back on"
                f" {self.commit}; not exiting again, carrying on on its own release (check the runner's boot switch)"
            )
        return True

    def mark_boot_exit(self, want: str) -> None:
        """Remember the exit (queue/<name>/boot-exit.json, moved into place whole) before it happens. Never raises."""
        f = self.state / BOOT_MARK
        tmp = f.with_name(f".{BOOT_MARK}.{os.getpid()}.tmp")
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"target": want, "from": self.commit}) + "\n")
            tmp.replace(f)
        except OSError as e:
            self.log(f"boot release: could not write {f} ({type(e).__name__}); exiting anyway")

    def step(self) -> bool:
        if self.boot_switch():
            return True  # stopped: the loop ends without a waiting line
        did = super().step()
        # never while paused or short of disk: the guards stop all work, a reconcile too
        if not did and self.submit and not self.stopping.is_set() and not self.paused():
            self.maybe_reconcile()
        return did

    def maybe_reconcile(self) -> bool:
        """The idle submit worker starts the results reconcile at its first idle moment and then at most every
        `reconcile_every_s`, in a child it does not wait for (never two at once). Never raises."""
        if self.reconcile_every_s <= 0 or not self.reconcile_cmd:
            return False
        p = self.reconcile_proc
        if p is not None and p.poll() is None:
            return False
        now = self.clock.monotonic()
        if self.reconcile_at is not None and now - self.reconcile_at < self.reconcile_every_s:
            return False
        self.reconcile_at = now
        try:
            self.reconcile_proc = self.popen(self.reconcile_cmd, stdin=subprocess.DEVNULL)
            self.log("results: reconcile started (the last week's submit tasks)")
            return True
        except Exception as e:  # noqa: BLE001 - the worker goes on; the next hour tries again
            self.reconcile_proc = None
            self.log(f"results: reconcile not started ({type(e).__name__}: {HQ.safe_text(e, 200)})")
            return False

    def ensure_bundle(self, spec: Json) -> str | None:
        """store.ensure_bundle into this host's raw/; why not, or None. Never raises."""
        try:
            return S.ensure_bundle(spec, self.raw, self.bundle_store, log=self.log)
        except Exception as e:  # noqa: BLE001 - a bad bundle never crashes the worker: the task goes back
            return f"bundle {spec.get('bundle')}: {type(e).__name__}: {HQ.safe_text(e, 200)}"

    def skip_task(self, task: Json, lease: str, why: str, skip_s: float = SKIP_S) -> None:
        tid = task["id"]
        self.pinned.pop(tid, None)
        if isinstance(self.gate, SG.SlotGate):
            self.gate.skip[tid] = self.clock.time() + skip_s
        try:
            reason = HQ.safe_text(f"skipped: this release cannot run it ({why})", 300)
            code, body = self.c.fail(tid, self.name, lease, reason, requeue=True)
            st = body.get("state") if isinstance(body, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType] - JSON
            if st and st != "queued":
                self.log(
                    f"[{tid}] skipped; the gateway has it {st} after the give-back (HTTP {code}): "
                    f"{HQ.safe_text(why, 300)}"
                )
            else:
                self.log(f"[{tid}] skipped, given back (HTTP {code}): {HQ.safe_text(why, 300)}")
        except OSError:
            self.log(f"[{tid}] skipped; could not give it back (gateway unreachable): its lease expires")

    def spec_of(self, task: Json) -> Json:
        """The child's spec: the task's, checked, with its id and evidence date (the checkpoint's, else this host's)."""
        spec: Json = dict(task.get("spec") or {})
        runs = self.lane_runs(task.get("kind"), spec, task.get("id"))
        known = runs.spec_versions if not self.submit else release.SPEC_VERSIONS
        if spec.get("v") not in known or not spec.get("leaf"):
            raise HW.Refuse(f"spec version {spec.get('v')} unknown to this worker")
        is_submit = spec.get("role") == "submit"
        if is_submit != self.submit:
            raise HW.Refuse("a submit task for a model worker" if is_submit else "a model task for the submit worker")
        if self.store is not None and not self.submit:
            try:
                m = S.remote_manifest(self.store, str(spec.get("trial") or ""), task["id"])
            except (S.StoreError, OSError, ValueError) as e:
                m = None
                self.log(f"[{task['id']}] checkpoint store: {HQ.safe_text(e, 200)}")
            if m and m.get("date"):
                set_task_date(task["id"], str(m["date"]), self.work)
        spec.update(task=task["id"], date=task_date(task["id"], self.work, self.clock.time))
        if self.lanes is not None:
            self.claimed_kind[task["id"]] = task.get("kind")
        return spec

    # Each child of a task runs with its lane's image and index: the harness starts the children through self.popen
    # (run-task) and self.run (checkpoint-task, cleanup-task) with the worker's environment; for the length of one call
    # below they get the lane's on top. A worker runs one task at a time.
    #
    # A task whose spec names its release runs on that release's lane (`pin`), resolved at its claim and again for a
    # task held over a restart; when it cannot be resolved the task is never run or checkpointed on another release
    # (`release_gone`), and only its cleanup falls back to its kind's lane.
    def task_lane(self, rec: Json) -> Lane | None:
        if self.lanes is None:
            return None
        return self.lane_or_why(rec)[0]

    def lane_or_why(self, rec: Json) -> tuple[Lane | None, str | None]:
        """A held task's lane, and why its own release (when its spec names one) cannot be used here now: then the
        lane is its kind's, for the cleanup only."""
        assert self.lanes is not None
        tid, spec = rec["task"], cast(Mapping[str, Any], rec.get("spec") or {})
        kind = self.claimed_kind.get(tid)
        if spec.get("release") is None or spec.get("role") == "submit":
            return self.lanes.lane_of(kind, spec), None
        try:
            return self.pin(tid, kind, spec), None
        except ValueError as e:
            return self.lanes.lane_of(kind, spec), f"release {release_name(spec.get('release'), full=True)}: {e}"

    def task_env(self, rec: Json) -> dict[str, str] | None:
        if self.lanes is None:
            return None
        lane = self.task_lane(rec)
        if lane is None:
            tid = rec["task"]
            self.log(f"[{tid}] no lane of the table owns its kind; it runs with the worker's own image and index")
            return None
        return self.lanes.env(lane, os.environ.get("PYTHONPATH"))

    @contextmanager
    def _lane(self, env: dict[str, str] | None) -> Generator[None]:
        if env is None:
            yield
            return
        full = {**os.environ, **env}
        popen, run = self.popen, self.run

        def with_env(f: Callable[..., T]) -> Callable[..., T]:
            def call(*a: Any, **kw: Any) -> T:
                kw.setdefault("env", full)  # nested (a checkpoint inside execute): the inner call's, the same
                return f(*a, **kw)

            return call

        self.popen, self.run = with_env(popen), with_env(run)
        try:
            yield
        finally:
            self.popen, self.run = popen, run

    def execute(self, rec: Json) -> None:
        spec: Json = rec.get("spec") or {}
        pins: Mapping[str, Any] = spec.get("pins") or {}
        pinned = pins.get("kind")
        if self.lanes is not None and pinned and spec.get("role") != "submit" and self.task_lane(rec) is None:
            self.lane_gone(rec, str(pinned))
            return
        if self.lanes is not None and (why := self.lane_or_why(rec)[1]):
            self.release_gone(rec, why)
            return
        env = self.task_env(rec)
        if env:
            lane = self.task_lane(rec)
            self.log(
                f"[{rec['task']}] lane {env['P2M_LANE']}: image {env['P2M_IMAGE']}, index "
                f"{Path(env['P2M_STATEMENT_INDEX']).parent.name}{lane_release(lane) if lane else ''}"
            )
        with self._lane(env):
            super().execute(rec)

    def lane_gone(self, rec: Json, kind: str) -> None:
        """A held task (resumed after a restart) pinned to a kind no lane of this table claims any more: back to the
        queue as it is (its last checkpoint stands; none is taken on another release), and no longer held here, so a
        runner whose table has that kind's lane resumes it."""
        tid = rec["task"]
        self.log(f"[{tid}] its kind {kind} has no lane here any more; given back without running it")
        if isinstance(self.gate, SG.SlotGate):
            self.gate.skip[tid] = self.clock.time() + SKIP_S
        self.give_back(rec, save=False)
        self.release(tid)
        self.cleanup(rec)

    def release_gone(self, rec: Json, why: str) -> None:
        """A held task (resumed after a restart) whose own release is not usable here any more: back to the queue as
        it is, as `lane_gone` does, and passed over for a while. Its record and folders go only once the gateway took
        the give-back: when it refused it or could not be reached the task stays held as it is, and the next step
        asks again (`resume`: by then its release may be listed, and the task runs on from what is here)."""
        tid = rec["task"]
        self.log(f"[{tid}] {why[:400]}; given back without running it")
        if isinstance(self.gate, SG.SlotGate):
            self.gate.skip[tid] = self.clock.time() + SKIP_RELEASE_S
        rec["phase"] = "interrupted"
        self.hold(rec)
        try:
            code, body = self.c.fail(tid, self.name, rec["lease"], HW.GIVE_BACK_REASON, requeue=True)
        except OSError:
            self.log(f"[{tid}] could not give it back (gateway unreachable); it stays held and is tried again")
            self.stopping.wait(self.poll_s)
            return
        if code != 200:
            self.log(f"[{tid}] give-back refused (HTTP {code} {HQ.error_text(body)}); it stays held and is tried again")
            self.stopping.wait(self.poll_s)
            return
        self.log(f"[{tid}] given back (HTTP {code})")
        self.release(tid)
        self.cleanup(rec)

    def checkpoint(self, rec: Json) -> None:
        if self.lanes is not None and (why := self.lane_or_why(rec)[1]):
            self.log(f"[{rec['task']}] {why[:400]}; no checkpoint is taken on another release")
            return
        with self._lane(self.task_env(rec)):
            super().checkpoint(rec)

    def cleanup(self, rec: Json) -> None:
        try:
            with self._lane(self.task_env(rec)):
                super().cleanup(rec)
        finally:
            if self.lanes is not None:
                self.claimed_kind.pop(rec["task"], None)
                self.pinned.pop(rec["task"], None)


def lane_release(lane: Lane) -> str:
    """`, release <commit12> (<tree>)` for a lane on another release; '' for one on the worker's own."""
    if lane.code is None:
        return ""
    commit = (lane.runs.commit if lane.runs is not None else None) or "?"
    return f", release {commit[:12]} ({lane.code})"


def releases_file(env: Mapping[str, str]) -> str | None:
    """The runner's list of unpacked releases (P2M_RELEASES), when it names one."""
    return config.tuning(env, "P2M_RELEASES") or None


def boot_file(env: Mapping[str, str]) -> str | None:
    """The runner's boot release file (P2M_BOOT_RELEASE), when it names one."""
    return config.tuning(env, "P2M_BOOT_RELEASE") or None


def child_command() -> list[str]:
    """The worker's child: this package's CLI under the same interpreter."""
    return [sys.executable, "-u", "-m", "prove2me_agent.runtime"]


def build(
    env: Mapping[str, str],
    *,
    submit: bool,
    once: bool = False,
    keep_trees: bool = False,
    log: Log = stamped,
    warm: Callable[[], object] | None = None,
) -> Worker:
    """The worker of this runner's configuration (ConfigError when a part is missing or malformed)."""
    wc = config.worker(env, socket.gethostname(), submit=submit)
    either = MP.roles(env)  # checked before the first claim: a malformed list never reaches a task's child
    host = config.host(env)
    submit = wc.submit
    if submit:
        config.submit(env)  # the submit worker needs its part; checked before it claims anything
    client = G.Queue.from_env(env)
    st: S.Store | None = None
    if wc.s3_dir is not None or env.get("P2M_S3_BUCKET", "").strip():
        st = S.open_store(env)
    releases = Releases(releases_file(env), release.harness_version(), log)
    lanes = None
    if not submit:  # the submit worker has no lanes (and needs no lane part of the configuration)
        try:
            lanes = read_lane_table(config.lanes(env).lane_table, host.work, log=log)
        except ValueError as e:
            raise config.ConfigError(str(e)) from None
    gate: Callable[[], str | None] | None = None
    if not submit and lanes is not None:
        memory = SG.MemoryGate(wc.session_gb, wc.cache_reserve_gb)
        root = S.raw_root(host.work)
        gate = slot_gate(
            client, wc, wc.name, list(lanes.kinds), root, memory, lanes, releases, G.default_model(env), either
        )
    spot = wc.spot_watch if wc.spot_watch is not None else bool(env.get("P2M_S3_BUCKET", "").strip())
    name = wc.name
    if either and not submit:
        log(f"either-model: a task whose spec names no model runs on one of {', '.join(either)} ({MP.VAR})")
    w = Worker(
        client,
        name,
        host.work / "queue" / re.sub(r"[^A-Za-z0-9._-]", "_", name),
        work=host.work,
        child=child_command(),
        submit=submit,
        lanes=lanes,
        store=st,
        gate=gate,
        harness_version=release.harness_version(),
        releases=releases,
        reconcile=[*child_command(), "reconcile"],
        reconcile_every_s=wc.reconcile_every_s,
        poll_s=wc.poll_s,
        min_free_gb=wc.min_free_gb,
        keep_trees=keep_trees,
        hold_s=wc.hold_s,
        spot_watch=spot,
        spot_every_s=wc.spot_every_s,
        busy_file=wc.busy_file,
        boot_release=boot_file(env),
        log=log,
    )
    from aisathome_harness.host import default_state

    prune_slots(default_state(), wc.build_slots, log=w.log)
    instance = config.tuning(env, "P2M_WORKER_INSTANCE")
    if not submit and instance == "1" and wc.warm_every_s > 0 and not once and warm is not None:
        stop = threading.Event()
        threading.Thread(
            target=warm_loop, args=(stop, wc.warm_every_s, warm, w.log), daemon=True, name="mathlib-warm"
        ).start()
    return w
