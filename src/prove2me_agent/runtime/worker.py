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
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, TypeVar, cast

from aisathome_harness import aws as HA
from aisathome_harness import queue as HQ
from aisathome_harness import slotgate as SG
from aisathome_harness import worker as HW

from prove2me_agent.runtime import config, release
from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import scaffold as SC
from prove2me_agent.runtime import store as S

SKIP_S = 3600.0  # a task whose pins this release cannot meet is left alone this long
SKIP_SELECTION_S = 12 * 3600.0  # one whose selection this release lacks
SKIP_BUNDLE_S = 600.0  # one whose trial bundle could not be fetched or trusted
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
    all met): the spec version, the scaffold and its kind, the harness minimum. The statement index is the child's
    check (a host's missing index gives it back)."""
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
    if pins.get("spec") not in r.spec_versions:
        out.append(f"spec version {pins.get('spec')!r} in the pins")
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


def runnable_label(t: Mapping[str, Any], root: Path, lanes: LaneTable | None = None) -> str | None:
    """From a task's public labels (the list has no spec): why the release that would run it (its kind's lane's, else
    this one) cannot, or None."""
    lab: Mapping[str, Any] = t.get("labels") or {}
    sc, snap = lab.get("scaffold"), lab.get("selection")
    r = lanes.runs_for(t.get("kind")) if lanes is not None else release.runs()
    if sc and sc not in r.scaffolds:
        return f"scaffold {sc} is not in this release"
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
) -> SG.SlotGate:
    idle = wc.slot_idle_s
    return SG.SlotGate(
        client,
        wc.per_slot,
        stats=client.stats,
        worker=name,
        kinds=kinds,
        runnable=lambda t: runnable_label(t, root, lanes),
        memory=memory,
        idle_s=idle,
        max_per_slot=wc.slot_max_per_slot if idle is not None else 2,
        startup_s=wc.slot_startup_s if idle is not None else SG.STARTUP_S,
        uses_model=G.uses_model,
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
        log: Log = stamped,
        **kw: Any,
    ) -> None:
        self.work, self.store, self.submit = Path(work), store, submit
        self.lanes = None if submit else lanes
        self.harness_version = harness_version
        self.reconcile_cmd = reconcile
        self.reconcile_every_s = reconcile_every_s
        self.reconcile_proc: subprocess.Popen[bytes] | None = None
        self.reconcile_at: float | None = None
        self.bundle_store: S.Store | None = store
        self.backoff_until = 0.0
        self.claimed_kind: dict[str, str | None] = {}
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
            client = SG.Picking(client, gate)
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

    def lane_runs(self, kind: object, spec: Mapping[str, Any]) -> release.Runs:
        """The rules of the release a model task runs on: its lane's (by the kind claimed, else its pins), else ours."""
        if self.lanes is None:
            return release.runs()
        return self.lanes.runs_of(self.lanes.lane_of(kind if isinstance(kind, str) else None, spec))

    def start(self, task: Json, lease: str) -> None:
        spec: Json = task.get("spec") or {}
        model = not (self.submit or spec.get("role") == "submit")
        pins = pin_misses(spec, self.harness_version, self.lane_runs(task.get("kind"), spec)) if model else []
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

    def step(self) -> bool:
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
        known = self.lane_runs(task.get("kind"), spec).spec_versions if not self.submit else release.SPEC_VERSIONS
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
    def task_lane(self, rec: Json) -> Lane | None:
        if self.lanes is None:
            return None
        return self.lanes.lane_of(self.claimed_kind.get(rec["task"]), rec.get("spec"))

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

    def checkpoint(self, rec: Json) -> None:
        with self._lane(self.task_env(rec)):
            super().checkpoint(rec)

    def cleanup(self, rec: Json) -> None:
        try:
            with self._lane(self.task_env(rec)):
                super().cleanup(rec)
        finally:
            if self.lanes is not None:
                self.claimed_kind.pop(rec["task"], None)


def lane_release(lane: Lane) -> str:
    """`, release <commit12> (<tree>)` for a lane on another release; '' for one on the worker's own."""
    if lane.code is None:
        return ""
    commit = (lane.runs.commit if lane.runs is not None else None) or "?"
    return f", release {commit[:12]} ({lane.code})"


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
    host = config.host(env)
    submit = wc.submit
    if submit:
        config.submit(env)  # the submit worker needs its part; checked before it claims anything
    client = G.Queue.from_env(env)
    st: S.Store | None = None
    if wc.s3_dir is not None or env.get("P2M_S3_BUCKET", "").strip():
        st = S.open_store(env)
    lanes = None
    if not submit:  # the submit worker has no lanes (and needs no lane part of the configuration)
        try:
            lanes = read_lane_table(config.lanes(env).lane_table, host.work, log=log)
        except ValueError as e:
            raise config.ConfigError(str(e)) from None
    gate: Callable[[], str | None] | None = None
    if not submit and lanes is not None:
        memory = SG.MemoryGate(wc.session_gb, wc.cache_reserve_gb)
        gate = slot_gate(client, wc, wc.name, list(lanes.kinds), S.raw_root(host.work), memory, lanes)
    spot = wc.spot_watch if wc.spot_watch is not None else bool(env.get("P2M_S3_BUCKET", "").strip())
    name = wc.name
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
        reconcile=[*child_command(), "reconcile"],
        reconcile_every_s=wc.reconcile_every_s,
        poll_s=wc.poll_s,
        min_free_gb=wc.min_free_gb,
        keep_trees=keep_trees,
        hold_s=wc.hold_s,
        spot_watch=spot,
        spot_every_s=wc.spot_every_s,
        busy_file=wc.busy_file,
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
