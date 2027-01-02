# SPDX-License-Identifier: Apache-2.0
"""One task to its end, in the worker's child: route by role, checkpoints, the result and its provenance.

`p2m-runtime run-task SPEC OUT ERR` (and `cleanup-task SPEC`, `checkpoint-task SPEC`) is the harness's child protocol
(`aisathome_harness.worker.child_main`): exit 0 with the result in OUT, 4 to give the task back (GiveBack: a reason of
the host, not the task's), else 3 with the error in ERR, which names where in this package it was raised (the
gateway's fail reason is all a stateless runner keeps). Each child holds the task's lock on this host
(queue/locks/<task>.lock), so a cleanup never removes the folders of a run under way.

The route (research v22's):

- a submit task: submit.run (no model, no Lean);
- an assembly: the holes' newest proofs in the outline, then our full check (`Stages.assemble`); a proof gets its
  leaf.json and its submit task, a failed assembly its repair;
- every model task (an assembly too) whose leaf is no longer open on prove2me (Proved by anyone, deprecated, or a submit
  task of ours queued or running; `leaf_open`) ends `closed_elsewhere` at its start, and the leaf's other queued tasks
  are cancelled; a calibration leaf, a probe, a bench and a resumed task (its model ran already) are not checked, and
  a status that cannot be read lets the task run;
- a hole: closed already (by another task, or by a proof the index reuses) ends it at once;
- every model task: the checkpoint restored when the store's is newer; the leaf; its round caps; the PII screen; the
  index (outline and rest tasks); the gateway's engine build; the rounds (a checkpoint after each); the holes' next
  tasks; the slot log at start and end; the final checkpoint; the result, with the outline's cost, the slot log, the
  holes' record and, for a proved leaf, its submit task (for a disproved one too, when the plan says
  `submit_disproofs`: submit.after_disproved).

The Lean check, the session and its rounds, the holes and the leaf are other modules' (`Stages`): this module calls
them through that interface and owns only the route, the store and the result.
"""

from __future__ import annotations

import fcntl
import json
import shutil
import time
import traceback
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Literal, Protocol, TypeGuard, cast

from aisathome_harness import queue as HQ
from aisathome_harness import worker as HW

from prove2me_agent.runtime import config, release
from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import leaf_open as LO
from prove2me_agent.runtime import model_pick as MP
from prove2me_agent.runtime import results as R
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime import store as S
from prove2me_agent.runtime import submit as SU
from prove2me_agent.runtime.check.lean import Kind
from prove2me_agent.runtime.holes.state import role_of

PACKAGE = Path(__file__).resolve().parents[1]  # src/prove2me_agent: the frames `raised_at` names
FAIL_REASON_BYTES = 480  # the gateway's fail reason is 500 bytes (safe_text); `(at ...)` fits inside
CHECK_DIRS = ("", "_neg", "-skeleton", "-scratch", "-extract", "-verify", "-asm", "-outline", "-holes")

Json = dict[str, Any]
Log = Callable[[str], None]
Stage = Literal["leaf", "rounds", "holes", "check", "sandbox"]


def say(msg: str) -> None:
    print(msg, flush=True)


class GiveBack(HW.GiveBack):
    """The task cannot run here for a reason of the host, not the task's: the worker gives it back."""


class StageMissing(GiveBack):
    """A stage this build does not have yet: the task goes back to the queue, never failed or run half."""

    def __init__(self, stage: Stage) -> None:
        super().__init__(f"this build has no {stage} stage")


# ----------------------------------------------------------------------------- the other modules' stages


@dataclass(frozen=True)
class Endpoint:
    """Where the model calls go (config part "gateway"), and the model they name (`config.task_model`)."""

    base_url: str
    key_file: Path
    model: str


class Stages(Protocol):
    """What the route calls in the modules that run Lean, the session and the holes. Every method may raise GiveBack
    (a host problem); anything else fails the task. `lf` is the leaf as run (a JSON object); `raw` its evidence
    folder."""

    def leaf(self, spec: T.ModelRun, full: bool) -> Json:
        """The leaf of a task (`full`: with what the session needs; else its id and paths only)."""
        ...

    def index_commit(self) -> str | None:
        """The statement index export on this host (its commit), or None."""
        ...

    def warm(self, log: Log) -> None:
        """Mathlib resident before the sandbox starts; never raises."""
        ...

    def relink(self, tree: Path) -> None:
        """A restored tree's .lake/packages, linked again to this host's environment."""
        ...

    def remove(self, path: Path) -> None:
        """A folder the sandbox may have left root-owned."""
        ...

    def pii_hits(self, spec: T.ModelRun, lf: Json) -> int:
        """The leaf's PII screen: the number of hits (0: clean)."""
        ...

    def closed_hole(self, spec: T.ModelRun, client: G.Queue | None, log: Log) -> Json | None:
        """A hole task closed already (another task's proof, a proof the index reuses): its result, else None."""
        ...

    def index_leaf(self, spec: T.ModelRun, lf: Json, raw: Path, raw_ref: str, log: Log) -> tuple[Json | None, Json]:
        """The index's word on an outline or rest task's leaf: (a result that ends the task, or None; the leaf)."""
        ...

    def adopt_outline(self, spec: T.ModelRun, lf: Json, client: G.Queue | None, log: Log) -> Json | None:
        """v24: the leaf's first outline adopted from an earlier trial without a model (its result), else None."""
        ...

    def leaf_imports(self, lf: Json, raw: Path) -> Json:
        """The leaf's platform imports for this run (a dropped import stays dropped, the assembly's are added)."""
        ...

    def wait_for_gateway(self, ep: Endpoint) -> None:
        """Until the model answers (a probe)."""
        ...

    def run_rounds(
        self, spec: T.ModelRun, lf: Json, raw: Path, ep: Endpoint, room: Callable[[], object], log: Log
    ) -> Json:
        """The session's rounds (round 1 and the fix rounds, within the task's caps and reserve) to their end, `room()`
        after each; the run's state ({"final", "rounds", ...})."""
        ...

    def after_run(
        self, spec: T.ModelRun, lf: Json, raw: Path, state: Json, client: G.Queue | None, ep: Endpoint, log: Log
    ) -> Json | None:
        """The holes' step after a model run: the leaf's decision and its next tasks; their record, or None."""
        ...

    def leaf_row(self, spec: T.ModelRun, lf: Json, raw: Path, state: Json) -> tuple[Json, str]:
        """The run's record (the result's score) and its final outcome."""
        ...

    def outline_cost(self, raw: Path) -> Json | None:
        """An outline task's cost record, or None."""
        ...

    def assemble(self, spec: T.ModelRun, lf: Json, raw: Path, client: G.Queue | None, log: Log) -> Json:
        """An assembly: {"outcome", "detail", "check_outcome", "fp" (the proof's imports, for its leaf.json),
        "next" (a failed assembly's repair record, or None)}."""
        ...

    def drop_sandbox(self, spec: T.ModelRun, lf: Json) -> None:
        """The task's container, network and volumes removed (cleanup)."""
        ...

    def stop_sandbox(self, spec: T.ModelRun, lf: Json) -> None:
        """The task's container stopped, so the tree no longer changes (before a checkpoint)."""
        ...

    def recheck(self, leaf: Mapping[str, Any], solution: Path, out: Path, kind: Kind) -> Mapping[str, Any]:
        """Our full check on a solution file again (the submit task, before its POST): see submit.Recheck."""
        ...


class NoStages:
    """The stages of a build that has none yet: a model task goes back to the queue; a submit task's check too."""

    def leaf(self, spec: T.ModelRun, full: bool) -> Json:
        raise StageMissing("leaf")

    def index_commit(self) -> str | None:
        return None

    def warm(self, log: Log) -> None:
        return None

    def relink(self, tree: Path) -> None:
        raise StageMissing("leaf")

    def remove(self, path: Path) -> None:
        shutil.rmtree(path, ignore_errors=True)

    def pii_hits(self, spec: T.ModelRun, lf: Json) -> int:
        raise StageMissing("leaf")

    def closed_hole(self, spec: T.ModelRun, client: G.Queue | None, log: Log) -> Json | None:
        raise StageMissing("holes")

    def index_leaf(self, spec: T.ModelRun, lf: Json, raw: Path, raw_ref: str, log: Log) -> tuple[Json | None, Json]:
        raise StageMissing("leaf")

    def adopt_outline(self, spec: T.ModelRun, lf: Json, client: G.Queue | None, log: Log) -> Json | None:
        raise StageMissing("holes")

    def leaf_imports(self, lf: Json, raw: Path) -> Json:
        raise StageMissing("leaf")

    def wait_for_gateway(self, ep: Endpoint) -> None:
        raise StageMissing("rounds")

    def run_rounds(
        self, spec: T.ModelRun, lf: Json, raw: Path, ep: Endpoint, room: Callable[[], object], log: Log
    ) -> Json:
        raise StageMissing("rounds")

    def after_run(
        self, spec: T.ModelRun, lf: Json, raw: Path, state: Json, client: G.Queue | None, ep: Endpoint, log: Log
    ) -> Json | None:
        raise StageMissing("holes")

    def leaf_row(self, spec: T.ModelRun, lf: Json, raw: Path, state: Json) -> tuple[Json, str]:
        raise StageMissing("rounds")

    def outline_cost(self, raw: Path) -> Json | None:
        return None

    def assemble(self, spec: T.ModelRun, lf: Json, raw: Path, client: G.Queue | None, log: Log) -> Json:
        raise StageMissing("holes")

    def drop_sandbox(self, spec: T.ModelRun, lf: Json) -> None:
        raise StageMissing("sandbox")

    def stop_sandbox(self, spec: T.ModelRun, lf: Json) -> None:
        raise StageMissing("sandbox")

    def recheck(self, leaf: Mapping[str, Any], solution: Path, out: Path, kind: Kind) -> Mapping[str, Any]:
        return SU.no_recheck(leaf, solution, out, kind)


# ----------------------------------------------------------------------------- what a child has


@dataclass
class Child:
    """A child's world: the configuration's paths and clients, the stages, the log."""

    env: Mapping[str, str]
    work: Path
    store: S.Store | None
    stages: Stages
    log: Log = say
    queue: G.Queue | None = None
    open_check: LO.OpenCheck | None = None

    def paths(self, spec: T.RunSpec) -> S.Paths:
        return S.Paths.of(self.work, str(spec["task"]), str(spec["date"]))

    def raw_ref(self, raw: Path) -> str:
        return str(raw.relative_to(self.work)) if raw.is_relative_to(self.work) else str(raw)

    def endpoint(self, spec: Mapping[str, Any] | None = None) -> Endpoint:
        """The gateway's endpoint, naming the model of `spec` when it names one (else the runner's P2M_MODEL)."""
        g = config.gateway(self.env)
        return Endpoint(g.base_url, g.model_key_file, config.task_model(spec, g.model))


def is_submit(spec: T.RunSpec) -> TypeGuard[T.SubmitRun]:
    return spec.get("role") == "submit"


# ----------------------------------------------------------------------------- the store


def save_task(c: Child, spec: T.ModelRun, why: str) -> Json | None:
    """The task's checkpoint and evidence to the store; a failure is logged, never raised (it must not stop a run)."""
    if c.store is None:
        return None
    p = c.paths(spec)
    m = None
    try:
        m = S.save(c.store, p, spec["trial"], spec["date"], why, worker=spec.get("worker") or "", log=c.log)
    except (S.StoreError, OSError) as e:
        c.log(f"[{spec['task']}] checkpoint ({why}) failed: {HQ.safe_text(e, 300)}")
    sync_evidence(c, spec, why)
    return m


def sync_evidence(c: Child, spec: T.ModelRun, why: str = "evidence") -> None:
    if c.store is None:
        return
    try:
        S.sync_evidence(c.store, c.paths(spec), spec["date"], log=c.log)
    except (S.StoreError, OSError) as e:
        c.log(f"[{spec['task']}] evidence sync ({why}) failed: {HQ.safe_text(e, 300)}")


def restore_task(c: Child, spec: T.ModelRun) -> Json | None:
    """The store's checkpoint when it is newer than this host's copy; GiveBack when it exists but cannot be read."""
    if c.store is None:
        return None
    try:
        return S.restore(
            c.store, c.paths(spec), spec["trial"], relink=c.stages.relink, remove=c.stages.remove, log=c.log
        )
    except (S.StoreError, OSError) as e:
        raise GiveBack(f"restore: {e}") from None


# ----------------------------------------------------------------------------- provenance and results


def stamp(res: Json, prov: Json, raw: Path | None = None) -> Json:
    """The run record's provenance in the result's score; with `raw`, also the evidence's provenance.json."""
    res.setdefault("score", {})["provenance"] = prov
    if raw is not None and not (raw / "provenance.json").exists():
        write_provenance(raw, prov)
    return res


def write_provenance(raw: Path, prov: Json) -> None:
    try:
        raw.mkdir(parents=True, exist_ok=True)
        (raw / "provenance.json").write_text(json.dumps(prov, ensure_ascii=False, indent=1) + "\n")
    except OSError as e:
        say(f"provenance.json: {HQ.safe_text(e, 200)}")


def result_of(spec: T.ModelRun, raw_ref: str, row: Json, final: str, state: Json) -> Json:
    """A model task's result for `complete`, from its run record."""
    row.update(
        leaf=spec["leaf"],
        trial=spec["trial"],
        group=spec["group"],
        leaf_group=spec.get("leaf_group"),
        selection=spec["selection"],
        scaffold=spec["scaffold"],
        caps=spec["caps"],
        raw_ref=raw_ref,
        detail=(row.get("detail") or "")[:300] or None,
    )
    fin: Mapping[str, Any] = state.get("final") or {}
    return {
        "outcome": final,
        "checks_passed": fin.get("outcome") in ("proved", "disproved"),
        "score": row,
        "steps": int(row["steps"] or 0),
        "prompt_tokens": int(row.get("tokens_in") or 0),
        "cached_tokens": int(row.get("tokens_cached") or 0),
        "completion_tokens": int(row.get("tokens_out") or 0),
        "model_min": float(row["model_min"] or 0),
        "awake_min": float(row["awake_min"] or 0),
        "raw_ref": raw_ref,
    }


def pii_result(spec: T.ModelRun, raw_ref: str, hits: int) -> Json:
    return {
        "outcome": "skipped_pii",
        "checks_passed": False,
        "steps": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "model_min": 0,
        "awake_min": 0,
        "raw_ref": raw_ref,
        "score": {
            "id": spec["task"],
            "leaf": spec["leaf"],
            "trial": spec["trial"],
            "group": spec["group"],
            "outcome": "skipped_pii",
            "pii_hits": hits,
        },
    }


def closed_row(spec: T.ModelRun, st: LO.Standing, why: str, cancelled: list[str]) -> Json:
    """The run record of a task that ended at its start because its leaf is no longer open (not scored)."""
    v5: Mapping[str, Any] = spec.get("v5") or {}
    return {
        "id": spec["task"],
        "leaf": spec["leaf"],
        "trial": spec["trial"],
        "group": spec["group"],
        "theorem": spec["theorem"],
        "outcome": "closed_elsewhere",
        "scored": False,
        "proved_in_round": None,
        "rounds": 0,
        "round_outcomes": [],
        "holes_by_round": [],
        "steps": 0,
        "model_min": 0,
        "awake_min": 0,
        "first_write_step": None,
        "builds": 0,
        "lean_queries": 0,
        "library_search_share": None,
        "long_turns": 0,
        "gateway_errors": 0,
        "detail": why[:300],
        "race": st.record(),
        "v5": {
            "role": v5.get("role"),
            "gen": v5.get("gen"),
            "next": "done",
            "end": "closed_elsewhere",
            "created": [],
            "cancelled": cancelled,
        },
    }


def closed_at_start(c: Child, spec: T.ModelRun, prov: Json) -> Json | None:
    """The result of a task whose leaf is no longer open on prove2me (`leaf_open`), after the leaf's other queued
    tasks are cancelled; None when the task runs: no check here, the task exempt or resumed, the leaf open, or its
    status not read."""
    if c.open_check is None:
        return None
    p = c.paths(spec)
    if (p.raw / "rounds.json").exists():  # a resumed task: its model ran already
        return None
    try:
        st = c.open_check.check(spec)
    except Exception as e:  # noqa: BLE001 - the check is a saving, never a reason for the task to fail
        c.log(f"[{spec['task']}] open check failed ({type(e).__name__}: {HQ.safe_text(e, 200)}); the task runs")
        return None
    if st is None or st.verdict == "open":
        return None
    why = HQ.safe_text(st.why(spec["theorem"]), 300)
    c.log(f"[{spec['task']}] {why}: the task ends without the model")
    cancelled = LO.cancel_queued(c.queue, spec, why, c.log) if c.queue is not None else []
    p.raw.mkdir(parents=True, exist_ok=True)
    (p.raw / "closed_elsewhere.json").write_text(json.dumps({**st.record(), "cancelled": cancelled}, indent=1) + "\n")
    raw_ref = c.raw_ref(p.raw)
    res: Json = {
        "outcome": "closed_elsewhere",
        "checks_passed": False,
        "score": closed_row(spec, st, why, cancelled),
        "steps": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "model_min": 0,
        "awake_min": 0,
        "raw_ref": raw_ref,
    }
    res = stamp(res, prov, p.raw)
    sync_evidence(c, spec, "closed_elsewhere")  # the evidence the result's raw_ref names
    return res


def assembly_row(spec: T.ModelRun, r: Mapping[str, Any]) -> Json:
    v5: Mapping[str, Any] = spec["v5"]
    return {
        "id": spec["task"],
        "leaf": spec["leaf"],
        "trial": spec["trial"],
        "group": spec["group"],
        "theorem": spec["theorem"],
        "outcome": r["outcome"],
        "scored": r["outcome"] in ("proved", "assembly_failed"),
        "proved_in_round": None,
        "rounds": 0,
        "round_outcomes": [],
        "holes_by_round": [],
        "steps": 0,
        "model_min": 0,
        "awake_min": 0,
        "first_write_step": None,
        "builds": 0,
        "lean_queries": 0,
        "library_search_share": None,
        "long_turns": 0,
        "gateway_errors": 0,
        "detail": (r.get("detail") or "")[:300] or None,
        "v5": {"role": "asm", "gen": v5["gen"], "check_outcome": r.get("check_outcome")},
    }


def need_pins(c: Child, spec: T.ModelRun) -> None:
    """GiveBack when this runner cannot meet one of the spec's pins (the statement index included)."""
    from prove2me_agent.runtime import worker as W

    bad = W.pin_misses(spec, release.harness_version())
    pins: Mapping[str, Any] = spec.get("pins") or {}
    want = pins.get("statement_index")
    if not bad and want:
        have = c.stages.index_commit()
        if not have:
            bad = [f"statement index {str(want)[:12]} pinned; none here"]
        elif not str(have).startswith(str(want)):
            bad = [f"statement index {str(want)[:12]} pinned; this runner has {str(have)[:12]}"]
    if bad:
        raise GiveBack("pins not met on this runner: " + "; ".join(bad))


def release_miss(env: Mapping[str, str], spec: Mapping[str, Any]) -> str | None:
    """Why this child must not run a model task whose spec names its release, or None: the worker says which release
    it resolved the task to (P2M_RELEASE_ID, set with the child's import path), and it must be the spec's. A worker
    from before a spec could name its release says nothing, and would run the task on its lane's release."""
    named = spec.get("release")
    if named is None or env.get("P2M_RELEASE_ID") == named:
        return None
    got = env.get("P2M_RELEASE_ID")
    told = f"resolved it to {got[:63]!r}" if got else "did not resolve its release (a worker from before it could)"
    return f"the task names release {str(named)[:63]!r}; the worker {told}"


def need_release(c: Child, spec: T.ModelRun) -> None:
    """GiveBack when the worker did not start this child on the release the spec names (`release_miss`)."""
    why = release_miss(c.env, spec)
    if why:
        raise GiveBack(f"needs a new runner: {why}")


# ----------------------------------------------------------------------------- the route


def run_task(c: Child, spec: T.RunSpec, submit: Callable[[Json], Json] | None = None) -> Json:
    """One task to its end (idempotent: it resumes from its checkpoint); the result for `complete`."""
    if is_submit(spec):
        if submit is None:
            raise StageMissing("check")
        return stamp(submit(cast(Json, spec)), release.provenance(c.env))
    spec = cast(T.ModelRun, spec)  # every other task is a model task
    need_release(c, spec)  # before anything of the task is read, restored or started
    need_pins(c, spec)
    prov = release.provenance(c.env)
    closed = closed_at_start(c, spec, prov)
    if closed is not None:
        return closed
    role = role_of(spec)
    if role == "asm":
        return stamp(run_assembly(c, spec), prov)
    c.stages.warm(c.log)
    if role == "hole":
        closed = c.stages.closed_hole(spec, c.queue, c.log)
        if closed:
            res = stamp(closed, prov, c.paths(spec).raw)
            sync_evidence(c, spec, "closed")  # the evidence the result's raw_ref names
            return res
    restore_task(c, spec)
    spec, chosen = pick_model(c, spec)  # after the restore (its evidence holds the choice), before any model call
    lf = c.stages.leaf(spec, True)
    raw = c.paths(spec).raw
    raw.mkdir(parents=True, exist_ok=True)
    G.log_slots(raw, "start", c.queue, _stats(c))
    raw_ref = c.raw_ref(raw)
    hits = 0 if spec.get("allow_pii") else c.stages.pii_hits(spec, lf)
    if hits:
        return pii_result(spec, raw_ref, hits)
    if role in ("skeleton", "rest"):
        write_provenance(raw, prov)  # before the index's evidence sync
        gated, lf = c.stages.index_leaf(spec, lf, raw, raw_ref, c.log)
        if gated:
            res = stamp(gated, prov, raw)
            sync_evidence(c, spec, "index")  # the evidence the result's raw_ref names
            return res
    lf = c.stages.leaf_imports(lf, raw)
    resume: Mapping[str, Any] = lf.get("v24_resume") or {}
    if role == "skeleton" and resume.get("mode") == "adopt":  # v24: the earlier trial's outline, without a model
        adopted = c.stages.adopt_outline(spec, lf, c.queue, c.log)
        if adopted:
            res = stamp(adopted, prov, raw)
            sync_evidence(c, spec, "adopted")  # the evidence the result's raw_ref names
            return res
    ep = c.endpoint(spec)
    c.stages.wait_for_gateway(ep)
    prov["engine"] = release.engine_build(ep.base_url, ep.key_file, ep.model)
    prov["model"] = ep.model  # the model the task asked for (the engine's `model` is the node's own name for it)
    if spec.get("model_chosen"):
        prov["model_chosen"] = True  # a role of P2M_MODEL_EITHER, chosen at the leaf's first start (model_pick)
        MP.note(raw, "runs", {"task": spec["task"], "role": ep.model, "served": (prov["engine"] or {}).get("model")})
    write_provenance(raw, prov)  # before the run: every checkpoint and evidence sync carries it

    def room() -> Json | None:
        if chosen:  # the round's line before its checkpoint, which carries it
            MP.note(raw, "rounds", {"round": S.progress(raw)[0], "role": ep.model})
        return save_task(c, spec, "round")

    state = c.stages.run_rounds(spec, lf, raw, ep, room, c.log)
    if chosen:  # the last round: `room` runs only between rounds
        MP.note(raw, "rounds", {"round": S.progress(raw)[0], "role": ep.model, "last": True})
    v5 = c.stages.after_run(spec, lf, raw, state, c.queue, ep, c.log)
    G.log_slots(raw, "end", c.queue, _stats(c))
    save_task(c, spec, "final")
    row, final = c.stages.leaf_row(spec, lf, raw, state)
    res = result_of(spec, raw_ref, row, final, state)
    if role == "skeleton":
        try:
            oc = c.stages.outline_cost(raw)
            if oc is not None:
                res["score"]["outline_cost"] = oc
        except Exception as e:  # noqa: BLE001 - a record never costs the task its result
            c.log(f"[{spec['task']}] outline_cost: {HQ.safe_text(e, 200)}")
    if (raw / "slots.json").exists():
        res["score"]["slots"] = json.loads((raw / "slots.json").read_text())
    if v5:
        res["score"]["v5"] = v5
        pre: Mapping[str, Any] = v5.get("precheck") or {}
        if pre.get("model_s"):  # the step pre-check's model time is the outline task's GPU time too
            res["model_min"] = round(res["model_min"] + pre["model_s"] / 60, 1)
        if v5.get("result") == "proved" and c.queue is not None:  # the leaf proved by this task; its evidence is up
            res["score"]["submit"] = SU.after_proved(spec, raw, raw, c.queue, agent="", log=c.log)
        elif v5.get("result") == "disproved" and c.queue is not None:  # disproved: submitted only when the plan says
            res["score"]["submit"] = SU.after_disproved(spec, raw, raw, c.queue, agent="", log=c.log)
    fp: Mapping[str, Any] = lf.get("fp") or {}
    if fp.get("hits") is not None:
        res["score"]["formalpedia_leaf"] = {"hits": fp["hits"], "imports": len(fp.get("imports") or [])}
    return stamp(res, prov, raw)


def pick_model(c: Child, spec: T.ModelRun) -> tuple[T.ModelRun, bool]:
    """The run's spec, naming the role chosen for it when the runner lists interchangeable roles (P2M_MODEL_EITHER)
    and the spec names no model (`model_pick`: chosen at the task's first start, read back at every later one); and
    whether its role is such a choice (this task's or its leaf's first task's)."""
    if spec.get("model"):
        return spec, bool(spec.get("model_chosen"))
    raw, trial, tid = c.paths(spec).raw, str(spec["trial"]), str(spec["task"])
    listed = MP.roles(c.env)
    try:
        role = (
            MP.pick(listed, raw, trial, tid, _stats(c), c.store, c.log)
            if listed
            else MP.recall(raw, trial, tid, c.store)
        )
    except MP.PickError as e:
        raise GiveBack(str(e)) from None
    if role is None:  # no setting here and never chosen: as before
        return spec, False
    return cast(T.ModelRun, MP.with_role(spec, role)), True


def _stats(c: Child) -> Callable[[], Json]:
    if c.queue is None:
        return dict
    return c.queue.stats


def run_assembly(c: Child, spec: T.ModelRun) -> Json:
    """An assembly task: no model. The holes' newest proofs in the outline, then our full check."""
    lf = c.stages.leaf(spec, False)
    raw = c.paths(spec).raw
    raw_ref = c.raw_ref(raw)
    r = c.stages.assemble(spec, lf, raw, c.queue, c.log)
    asm = raw / "assembly"
    proved = r["outcome"] == "proved" and ((asm / "solution.lean").exists() or (asm / "assembled.lean").exists())
    if proved:  # the leaf record beside the proof, for its submit task (the assembly folder has none)
        try:
            if not (asm / "solution.lean").exists():  # our check writes it; the assembled text is what it checked
                shutil.copyfile(asm / "assembled.lean", asm / "solution.lean")
            SU.write_leaf(asm, lf, str(spec["selection"]), r.get("fp"))
        except (OSError, ValueError) as e:
            c.log(f"[{spec['task']}] assembly/leaf.json not written: {HQ.safe_text(e, 200)}")
    sync_evidence(c, spec)
    row = assembly_row(spec, r)
    if proved and c.queue is not None:  # after the evidence sync, so the submit task finds the proof in the store
        row["submit"] = SU.after_proved(spec, asm, raw, c.queue, agent="", log=c.log)
    elif r.get("next"):
        row["v5"].update(r["next"])
    return {
        "outcome": r["outcome"],
        "checks_passed": r["outcome"] == "proved",
        "score": row,
        "steps": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "model_min": 0,
        "awake_min": 0,
        "raw_ref": raw_ref,
    }


# ----------------------------------------------------------------------------- cleanup and checkpoint


def cleanup_task(c: Child, spec: T.RunSpec) -> None:
    """The task's sandbox (container, network, volumes) and its work folders: the tree, the sandbox HOME, the session
    state and its check folders. The evidence in raw/ stays."""
    if is_submit(spec):  # a submit task has no sandbox and no tree: its evidence index only
        S.forget_evidence(c.work, spec["task"])
        return
    spec = cast(T.ModelRun, spec)  # every other task is a model task
    lf = c.stages.leaf(spec, False)
    p = c.paths(spec)
    S.forget(c.work, spec["task"])
    S.forget_evidence(c.work, spec["task"])
    try:
        c.stages.drop_sandbox(spec, lf)
    finally:
        home, state = p.run / "home", p.run / "state"
        if home.exists():
            shutil.rmtree(home, ignore_errors=True)
        if state.exists():
            c.stages.remove(state)
        checks = c.work / "checks"
        for d in (p.run, p.tree.parent, *(checks / f"{spec['task']}{x}" for x in CHECK_DIRS)):
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)


def checkpoint_task(c: Child, spec: T.RunSpec) -> int:
    """After a stop: the task's container stops, then its checkpoint and evidence go to the store. 0 when it went up
    (or there was nothing to send)."""
    if c.store is None:
        return 0
    p = c.paths(spec)
    if is_submit(spec):  # its state is its evidence folder (submit-intent.json, submit.json)
        # the child may have resumed another host's folder under that host's day (submit.folder), not this claim's
        dirs = [p.raw] if p.raw.is_dir() else sorted(S.raw_root(c.work).glob(f"*/{spec['task']}"))
        ok = [SU.sync(c.store, d, c.work, spec["task"], d.parent.name, log=c.log) for d in dirs if d.is_dir()]
        return 0 if all(ok) else 3
    spec = cast(T.ModelRun, spec)  # every other task is a model task
    why = release_miss(c.env, spec)
    if why:  # never a checkpoint written by another release than the task's (its run was refused the same way)
        c.log(f"[{spec['task']}] no checkpoint: {why}")
        return 3
    lf = c.stages.leaf(spec, False)
    try:
        c.stages.stop_sandbox(spec, lf)
    except Exception as e:  # noqa: BLE001 - pack anyway: better than nothing
        c.log(f"[{spec['task']}] the container may still run: {type(e).__name__}: {e}")
    if not p.complete():
        c.log(f"[{spec['task']}] nothing to checkpoint on this host")
        return 0
    return 0 if save_task(c, spec, spec.get("why") or "give-back") else 3


# ----------------------------------------------------------------------------- the child


class TaskLock(AbstractContextManager["TaskLock"]):
    def __init__(self, fh: IO[str]) -> None:
        self.fh = fh

    def __exit__(self, t: type[BaseException] | None, e: BaseException | None, tb: TracebackType | None) -> None:
        self.fh.close()


def task_lock(work: Path, tid: str, wait_s: float, sleep: Callable[[float], None] = time.sleep) -> TaskLock | None:
    """The task's lock on this host (queue/locks/<task>.lock, flock), held by run-task for its whole run and taken by
    cleanup-task before it removes anything. None when not taken within `wait_s`."""
    d = Path(work) / "queue" / "locks"
    d.mkdir(parents=True, exist_ok=True)
    fh = open(d / f"{tid}.lock", "w")  # noqa: SIM115 - held for the task's run; closed by the lock's exit
    t0 = time.monotonic()
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return TaskLock(fh)
        except BlockingIOError:
            if time.monotonic() - t0 >= wait_s:
                fh.close()
                return None
            sleep(1)


def raised_at(tb: TracebackType | None, n: int = 4) -> str:
    """The last `n` frames of a traceback in this package's files, outermost first (`runtime/task.py:120 run_task`),
    joined by ` > `; "" when none is ours."""
    out: list[str] = []
    for f in traceback.extract_tb(tb):
        p = Path(f.filename).resolve()
        if p.is_relative_to(PACKAGE):
            out.append(f"{p.relative_to(PACKAGE).as_posix()}:{f.lineno} {f.name}")
    return " > ".join(out[-n:])


def at_error(errf: Path, at: str, limit: int = FAIL_REASON_BYTES) -> None:
    """ERR's error with `(at ...)` after it, within the gateway's fail reason."""
    if not at:
        return
    try:
        e: Json = json.loads(errf.read_text())
        msg = str(e.get("error") or "")
        room = max(limit - len(at.encode()) - 6, 80)
        if len(msg.encode()) > room:
            msg = msg.encode()[: room - 3].decode(errors="ignore") + "…"
        errf.write_text(json.dumps({**e, "error": f"{msg} (at {at})"}) + "\n")
    except (OSError, ValueError):
        pass


ChildCmd = Literal["run-task", "cleanup-task", "checkpoint-task"]


def child_main(argv: list[str], c: Child, submit: Callable[[Json], Json] | None) -> int:
    """`run-task SPEC OUT ERR` / `cleanup-task SPEC` / `checkpoint-task SPEC` (see the module docstring)."""
    at: list[str] = []

    def run(spec: Json) -> Json:
        try:
            return run_task(c, cast(T.RunSpec, spec), submit)
        except BaseException as e:
            at.append(raised_at(e.__traceback__))
            raise

    def lock(tid: str, wait_s: float) -> TaskLock | None:
        return task_lock(c.work, tid, wait_s)

    rc = HW.child_main(
        argv,
        run=run,
        cleanup=lambda spec: cleanup_task(c, cast(T.RunSpec, spec)),
        checkpoint=lambda spec: checkpoint_task(c, cast(T.RunSpec, spec)),
        lock=lock,
    )
    if rc == HW.CRASH and at and argv[:1] == ["run-task"] and len(argv) >= 4:
        at_error(Path(argv[3]), at[-1])
    return rc


def child(env: Mapping[str, str], stages: Stages | None = None, log: Log = say) -> Child:
    """The child of this runner's configuration."""
    host = config.host(env)
    st = S.open_store(env) if (config.tuning(env, "P2M_S3_DIR") or env.get("P2M_S3_BUCKET", "").strip()) else None
    queue = G.Queue.from_env(env)
    oc = config.open_check(env)
    check = LO.OpenCheck(host.work, oc.api_base, queue, oc.cache_s, log=log) if oc is not None else None
    return Child(env, host.work, st, stages or NoStages(), log=log, queue=queue, open_check=check)


def submit_runner(c: Child, switch: SU.Switch, api_base: str, key: Callable[[], str]) -> Callable[[Json], Json]:
    """The submit task's run with this child's store, queue and stages, behind the submit switch `switch`."""
    if c.queue is None:
        raise ValueError("a submit child needs the queue")
    queue = c.queue

    def run(spec: Json) -> Json:
        return SU.run(
            spec,
            work=c.work,
            st=c.store,
            project=SU.SubmitProject(switch),
            client_factory=SU.client_factory(api_base, key, log=c.log),
            gw=R.Results.from_env(c.env),
            queue=queue,
            recheck=c.stages.recheck,
            log=c.log,
        )

    return run
