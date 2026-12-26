# SPDX-License-Identifier: Apache-2.0
"""What follows a task: the holes' stage at the end of a model task (`after_run`), the assembly task (`assemble`),
and a hole task whose step is closed already when it starts (`closed_hole`).

At a model task's end, by its role and outcome (RULES.md, "The leaf's decisions"):

- an accepted outline: its manifest (the round's extraction) with the step pre-check's order goes into the ledger;
  a repair outline keeps the earlier outlines' running tasks on the steps it kept and cancels the others; then the
  first tasks (`decide.first_tasks`);
- an outline or in-place task that proved (or disproved) the leaf: the leaf's result and its explanation (a
  disproof's says so: explain.py); the leaf's other open tasks are cancelled;
- an outline task without an accepted outline: a new outline, told why, unless the lemma budget or the case cap stop
  the leaf (one the gateway consumed is free once; one our check could not judge ends the leaf);
- a hole, in-place or assembly-repair task: its attempt into the ledger, then the leaf's decision (`decide.advance`);
  a decision that ends the leaf or replaces its outline cancels the outline's open tasks.

Every new model task is funded from the leaf's reserve (`fund`), and the tasks are created with fixed ids; a create
the gateway cannot take now (unreachable, 429 or 5xx) is tried again before the task ends (`CREATE_WAITS_S`), and one
that never lands is named in the record (`create_failed`). The record returned is the result's `score.v5`, as the
research runtime writes it.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, assert_never, cast

from prove2me_agent.runtime import budget_label as BL
from prove2me_agent.runtime import meter as M
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.check import scan as S
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import explain as X
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import precheck as P
from prove2me_agent.runtime.holes import record as RC
from prove2me_agent.runtime.holes import resume as RS
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import Ledger, TrialTries

Json = dict[str, Any]
Spec = T.ModelRun  # this module runs after a claimed task's rounds: its spec has the worker's `task` and `date`
Log = Callable[[str], None]
SafeText = Callable[[object, int], str]
# an outline's extraction when its round's manifest is not there: (spec, leaf, text, out folder) -> its manifest,
# uncommitted
Extract = Callable[[Spec, Json, str, Path], Json]

NOTES_MAX = 4000  # characters of the model's NOTES.md read
SAID_CAP = 700  # characters of each message quoted from a session without NOTES.md
INFRA_WHY = "The earlier outline task was cut off by a network or node error before it ended; write the outline again."
REPAIR_UNCHANGED = (
    "The earlier task was to repair an outline and left it unchanged. Write a new outline; the steps that failed "
    "before are listed below."
)
NOT_WRITTEN = (
    "The earlier outline task never wrote its outline into the solution file: it ended with the statement's own "
    "`sorry` only. Write the outline in the file early (lemmas proved by `sorry`, `solution` combining them, then "
    "`p2m-check`) and refine it there; exploring in `Scratch.lean` leaves nothing behind."
)
FALSE_SAID = re.compile(
    r"(statement|step|lemma|claim|hole)[^.\n]{0,40}\b(is|appears|seems|looks)(\s+to\s+be)?\s+(\*\*)?false", re.I
)
CLOSED_BY = re.compile(r"^[\w][\w.:'!?/₀-₉-]{0,199}$")  # the gateway's closed_by
KEY = re.compile(r"^[0-9a-f]{12,64}$")
SPEC_VERSIONS = (2, 3)  # the task spec's versions (3: version 2 with the release that runs the task)
# the waits between the tries of a create the gateway could not take (unreachable, 429, 5xx): about 6.5 minutes in all,
# inside the lease the worker keeps renewing; the created tasks may be the leaf's only ones, so no later decision
# would make them again
CREATE_WAITS_S = (10.0, 30.0, 90.0, 270.0)


@dataclass(frozen=True, kw_only=True)
class World:
    """What the holes' stages need from outside: the ledger, the gateway's queue (None: no gateway), the queue's task
    record, Lean (our check, for an assembly and a reuse), the outline's extraction, the model capacity an outline's
    first tasks would meet (None: unknown), the runtime's release commit, the gateway's text rule, the log, the wait
    between a create's tries, and a leaf's definition modules as its workspace has them (v27's pre-check shows them;
    none: an empty mapping)."""

    led: Ledger
    queue: B.Queue | None
    record: TK.TaskRecord
    ops: E.Ops
    extract: Extract
    capacity: Callable[[Spec], Json | None]
    release: str | None
    safe_text: SafeText
    log: Log
    sleep: Callable[[float], None] = time.sleep
    defs: Callable[[Mapping[str, Any]], Mapping[str, str]] = lambda lf: {}


def step_world(w: World, spec: T.Spec) -> World:
    """The world of one task step (`after_run`, `assemble`, `closed_hole`, `adopt_outline`): its ledger as a snapshot,
    so the step's decisions read each object once (`ledger.Snapshot`). The snapshot lives as long as the step's call,
    no longer; the step drops what it holds (`forget`) after each wait in which other hosts may have written: the
    outline's extraction, a Lean check, a model call, a create's retry. Under `try_scope: trial` (v27) the step
    reads the snapshot as its trial does (`state.tries`): every decision, budget and task of the step counts this
    trial's tries of a step; the outline's extraction keeps the ledger of its own (`World.extract`)."""
    return replace(w, led=ST.tries(w.led.snapshot(), spec))


# ----------------------------------------------------------------------------- the model's files


def read_json(f: Path) -> Json:
    try:
        return ST.obj(json.loads(f.read_text()))
    except (OSError, ValueError):
        return {}


def notes_head(raw: Path) -> str | None:
    """The model's report (NOTES.md, collected from its home after the session), or None."""
    f = raw / "NOTES.md"
    try:
        return f.read_text(errors="replace")[:NOTES_MAX] if f.is_file() and not f.is_symlink() else None
    except OSError:
        return None


def said_from_events(raw: Path, cap: int = SAID_CAP) -> str | None:
    """For a task that left no NOTES.md, the model's own words from its session: the first message where it calls the
    step false (if any) and its last message, each capped; None when it said nothing."""
    texts: list[str] = []
    try:
        with open(raw / "events.jsonl", errors="replace") as fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                ev = ST.obj(e)
                part = ev.get("part") or ST.obj(ev.get("properties")).get("part")
                p = ST.obj(part)
                if p.get("type") == "text" and str(p.get("text") or "").strip():
                    t = str(p["text"]).strip()
                    if not texts or texts[-1] != t:
                        texts.append(t)
    except OSError:
        return None
    if not texts:
        return None
    false = next((t for t in texts if FALSE_SAID.search(t)), None)
    out = ["(The task wrote no NOTES.md; from its session.)"]
    if false and false != texts[-1]:
        out.append("Where it called the step false: " + false[:cap])
    out.append("Its last message: " + texts[-1][:cap])
    return "\n\n".join(out)


def round_files(raw: Path) -> dict[str, str | None]:
    """The model's files our check judged, kept with a check_error for a later re-judge."""
    names = ("solution.lean", "solution_neg.lean")
    return {n: (raw / n).read_text(errors="replace") for n in names if (raw / n).exists()}


def rest_left(raw: Path, text: str | None, lf: Mapping[str, Any]) -> int | None:
    """What an in-place task left at its end: Lean's errors in its final check plus the `sorry`s outside the blocks."""
    log = raw / "check.log"
    errs = RC.error_count(log.read_text(errors="replace")) if log.exists() else None
    blocks = [str(b) for b in ST.items(lf.get("v5_blocks"))]
    holes = A.holes_outside_blocks(text, blocks) if text else None
    if errs is None and holes is None:
        return None
    return int(errs or 0) + int(holes or 0)


def not_written(ck: Mapping[str, Any]) -> bool:
    """An outline task's round refused for `sorry` alone: the file is still the seeded statement."""
    why = (
        set(ST.obj(ck.get("refused_lines")))
        or {str(x) for x in ST.items(ck.get("refused"))}
        or {x.strip() for x in str(ck.get("detail") or "").split(";")}
    )
    return ck.get("outcome") == "refused" and ck.get("file") != "neg" and why == {"sorry"}


def rejected_rows(st: Mapping[str, Any], gen: int, text: str | None) -> list[Json]:
    """What an outline task without an accepted outline adds to the leaf's history: each round's refusal (outcome and
    our check's detail; consecutive rounds with the same reason once), else the one reason given (`text`)."""
    rows: list[Json] = []
    last: tuple[object, str] | None = None
    for r in (ST.obj(x) for x in ST.items(st.get("rounds"))):
        o, d = r.get("outcome"), str(r.get("detail") or "").strip()
        if not o or o == "outline" or (o, d) == last:
            continue
        last = (o, d)
        rows.append({"gen": gen, "round": r.get("round"), "outcome": o, "text": d[:1500] or o})
    if not rows and text:
        rows.append({"gen": gen, "outcome": ST.obj(st.get("final")).get("outcome") or "refused", "text": text[:1500]})
    return rows


def outline_kept(spec: Spec, raw: Path, st: Mapping[str, Any]) -> Json:
    """What an outline task's run record keeps of its end (`record.outline_keep`): its NOTES.md and, for an outline
    that was not accepted, our check's reason and each round's (the rows the trial's next outline is told). Read by no
    decision and shown in no prompt."""
    final = ST.obj(st.get("final"))
    rounds = [ST.obj(r) for r in ST.items(st.get("rounds"))]
    ck = read_json(raw / "check.json")
    hist = rejected_rows(st, int(ST.obj(spec.get("v5")).get("gen") or 1), None)
    ended = final.get("check_outcome") or final.get("outcome")  # under `no-progress`, the check's own verdict
    unwritten = bool(final.get("scored")) and not_written({**ck, "outcome": ended})
    return RC.outline_keep(final, rounds, notes_head(raw), ck, hist, unwritten)


def probe_manifest(raw: Path, sol: Path) -> Json | None:
    """The outline round's manifest of the task's final file (a refused one too), or None."""
    import hashlib

    try:
        m = ST.obj(json.loads((raw / "outline" / "outline.json").read_text()))
        text = sol.read_text()
    except (OSError, ValueError):
        return None
    return m if m.get("outline_sha256") == hashlib.sha256(text.encode()).hexdigest() else None


# ----------------------------------------------------------------------------- the gateway


def _create_one(w: World, q: B.Queue, t: Json) -> bool:
    """One create, tried again after each of CREATE_WAITS_S while the gateway cannot take it now (unreachable, 429,
    5xx); a refusal (another 4xx) is final."""
    waits = list(CREATE_WAITS_S)
    while True:
        try:
            code, body = q.create(t)
        except OSError as e:
            why = f"gateway unreachable ({type(e).__name__})"
        else:
            if code in (200, 201):
                w.log(f"[{t['id']}] {'created' if code == 201 else 'exists'}")
                return True
            why = f"HTTP {code} {w.safe_text(body, 300)}"
            if code != 429 and code < 500:
                w.log(f"[{t['id']}] create: {why}")
                return False
        if not waits:
            w.log(f"[{t['id']}] create: {why}; not created")
            return False
        wait = waits.pop(0)
        w.log(f"[{t['id']}] create: {why}; again in {wait:.0f} s")
        w.sleep(wait)
        w.led.forget()  # what the step reads after this wait comes from the store again


def create_tasks(w: World, tasks: list[Json]) -> list[str]:
    """The tasks created (fixed ids: an existing one answers 200 and stays as it is)."""
    if w.queue is None:
        return []
    q = w.queue
    return [str(t["id"]) for t in tasks if _create_one(w, q, t)]


def created_fields(w: World, tasks: list[Json]) -> Json:
    """The decision's tasks created: {"created": ids} and, when the gateway took some of them in none of its tries,
    {"create_failed": their ids} (with a gateway; without one nothing is created and nothing failed)."""
    made = create_tasks(w, tasks)
    failed = [str(t["id"]) for t in tasks if str(t["id"]) not in made] if w.queue is not None else []
    return {"created": made, **({"create_failed": failed} if failed else {})}


def cancel(q: B.Queue, tid: str, why: str, by: str, log: Log) -> bool:
    """Cancel the open task `tid`, closed by the task `by`; whether the gateway did."""
    try:
        code, _ = q.call("POST", q._t(tid) + "/cancel", {"reason": why, "closed_by": by})  # pyright: ignore[reportPrivateUsage] - the queue client's task path
        if code == 400:  # a gateway without closed_by on cancel
            code, _ = q.cancel(tid, why)
    except OSError as e:
        log(f"[{tid}] cancel: gateway unreachable ({type(e).__name__})")
        return False
    if code == 200:
        log(f"[{tid}] cancelled ({why})")
        return True
    log(f"[{tid}] cancel: HTTP {code}")
    return False


def _cancel(w: World, q: B.Queue, tid: str, why: str, by: str) -> bool:
    return cancel(q, tid, why, by, w.log)


def _listed(w: World, spec: Spec, states: Iterable[str], what: str) -> list[str] | None:
    q = w.queue
    if q is None:
        return None
    found: list[str] = []
    for state in states:
        try:
            code, body = q.list(state=state)
        except OSError as e:
            w.log(f"[{spec['task']}] {what}: gateway unreachable ({type(e).__name__})")
            return None
        if code != 200:
            w.log(f"[{spec['task']}] {what}: list HTTP {code}")
            return None
        found += [str(t["id"]) for t in B.tasks_of(body) if t.get("state", state) in states]
    return found


def cancel_stale(w: World, spec: Spec, gen: int, states: tuple[str, ...] = ("queued", "leased")) -> list[str]:
    """The leaf went to a new outline (or ended): the open tasks of its outlines 1..`gen` (queued: never run; leased:
    the worker loses its lease) are cancelled, closed by this task; the task itself and later outlines are never
    touched. `states`: the queued ones only when a cap or budget stopped a live outline (its running tasks finish)."""
    outlines = [ST.skel_id(spec, g) for g in range(1, gen + 1)]
    found = _listed(w, spec, states, "cancel")
    if not found or w.queue is None:
        return []
    mine = [t for t in found if t != spec["task"] and any(t == o or t.startswith(o + "-") for o in outlines)]
    why = w.safe_text(f"outline refuted or leaf done: {spec['task']}", 200)
    return [t for t in dict.fromkeys(mine) if _cancel(w, w.queue, t, why, str(spec["task"]))]


def siblings_kept(w: World, spec: Spec, m: Mapping[str, Any]) -> tuple[set[str], list[str]]:
    """A repair outline was accepted: the queued and running hole tasks of the earlier outlines on a step the repair
    kept (an open lemma of `m` with the same key) go on, and their keys are returned as busy, so no second task is
    made for them; the others are cancelled. A gateway that cannot be read: no busy keys, nothing cancelled."""
    keep = {
        str(r["key"])
        for r in ST.rows_of(m)
        if r.get("kind") == "lemma" and r.get("status") != "proved" and r.get("key")
    }
    olds = {g: ST.manifest_of(w.led, spec, g) for g in range(1, int(m["gen"]))}
    found = _listed(w, spec, ("queued", "leased"), "siblings")
    if found is None or w.queue is None:
        return set(), []
    busy: set[str] = set()
    stale: list[str] = []
    for tid in dict.fromkeys(found):
        for g, om in olds.items():
            o = ST.skel_id(spec, g)
            if tid == o or not tid.startswith(o + "-"):
                continue
            mt = re.fullmatch(re.escape(o) + r"-h(\d+)(?:-a\d+)?", tid)
            row = next((r for r in ST.rows_of(om or {}) if mt and r["index"] == int(mt.group(1)) - 1), None)
            if row and row.get("key") in keep:
                busy.add(str(row["key"]))
            else:
                stale.append(tid)
    why = w.safe_text(f"step replaced by repair outline {spec['task']}", 200)
    return busy, [t for t in stale if _cancel(w, w.queue, t, why, str(spec["task"]))]


# ----------------------------------------------------------------------------- the reserve


def with_reserve(w: World, spec: Spec) -> tuple[Spec, str]:
    """The spec the leaf's decisions read, with the leaf's live siblings and their caps (`reserve`), and the state:
    "off" (no case budget), "ok", or "unknown" (the gateway could not be read: no model task may be created now)."""
    if B.budget_min(spec) is None:
        return cast(Spec, dict(spec)), "off"
    rv = B.reserve_view(w.queue, spec, w.log, w.led)
    # the gateway was listed after the ledger was read: a sibling that ended in between is in neither. What the
    # decision counts as spent is read from the store again, after the listing (its end is there before it leaves).
    w.led.forget()
    return (cast(Spec, {**spec, "reserve": rv}), "ok") if rv is not None else (cast(Spec, dict(spec)), "unknown")


def fund(
    w: World, spec: Spec, state: str, tasks: list[Json], cancelled: Iterable[str] = ()
) -> tuple[list[Json], Json | None]:
    """The decision's tasks out of the leaf's budget (`budget.allot`): the siblings it cancelled hold no cap any more
    (their minutes go into the ledger first); with the reserve unknown no model task is created. Returns (the tasks
    to create, the record: {"allotted"} or {"unknown", "held"}, and `stranded` when nothing is left to start them).
    A task the reserve cut carries its cut cap in its `budget_tokens` label (`budget_label`)."""
    if state == "off" or not tasks:
        if state == "ok" and ST.scaffold_of(spec).budget_unit is not None:  # v28: an end still records their spend
            B.record_cancelled(spec, w.led, ST.obj(spec.get("reserve")), list(cancelled))
        return tasks, None
    if state == "unknown":
        keep = [t for t in tasks if ST.obj(ST.obj(t.get("spec")).get("v5")).get("role") in B.NO_MODEL_ROLES]
        held = [t["id"] for t in tasks if t not in keep]
        if held:
            w.log(f"[{spec.get('task')}] reserve unknown: {len(held)} model task(s) not created")
        return keep, {"unknown": True, "held": held}
    gone = list(cancelled)
    rv = ST.obj(spec.get("reserve"))
    B.record_cancelled(spec, w.led, rv, gone)
    aspec = cast(Spec, {**spec, "reserve": B.without(rv, gone)})
    tasks, rec = B.allot(aspec, tasks, w.led, ST.ledger_leaf(spec), w.log)
    tasks = [BL.with_label(t) for t in tasks]  # the caps are final here: the label follows the cut
    out: Json = {"allotted": rec} if rec else {}
    if B.stranded(aspec, tasks, rec):
        out["stranded"] = True
    return tasks, out


def first_step_fields(spec: Spec, raw: Path | None = None) -> Json:
    """v26 (`first_step_stop`): a step try keeps its round 1 minutes (`r1_min`), which the first-step rule's
    fair-try guard reads, and an in-place try (`raw`: its files) its NOTES.md's head (`rest_said`; no outline or
    prompt reads it), which the rule reads for a claim that the step is false; {} before v26."""
    cfg = ST.scaffold_of(spec).first_step_stop
    m = ST.obj(spec.get("caps")).get("minutes")
    if cfg is None or not isinstance(m, (int, float)):
        return {}
    said = notes_head(raw) if raw is not None else None
    return {"r1_min": m, **({"rest_said": said[: ST.SAID_MAX]} if said else {})}


def decision_fields(d: Mapping[str, Any] | None) -> Json:
    """Why a leaf ended, for the task's result: the end's outcome and the lemma budget's or the case cap's numbers,
    with the decision they stopped; {} otherwise."""
    x = ST.obj(d)
    out: Json = {k: x[k] for k in ("budget", "cap") if x.get(k) and x.get("outcome") in ("budget_spent", "case_cap")}
    if out:
        out["end"] = x["outcome"]
        if x.get("stopped"):
            out["stopped"] = x["stopped"]
    return out


def _note_end(spec: Spec, d: Mapping[str, Any] | None, out: Json) -> None:
    """v23 (`rule_log`): a decision that ends the leaf leaves its outcome for the leaf's stop line."""
    x = ST.obj(d)
    if x.get("next") == "done" and RL.on(spec):
        out["leaf_outcome"] = x.get("outcome")


def leaf_stop(w: World, spec: Spec, out: Mapping[str, Any]) -> Json | None:
    """v23 (`rule_log`): the leaf's stop line (`leaf_stop`): why it stopped, with the rules that fired on it (the
    extension used, the second tries' arms and how they ended, the rounds the awake ceiling cut)."""
    if out.get("next") != "done" or not RL.on(spec):
        return None
    outcome = out.get("result") or out.get("end") or out.get("leaf_outcome") or out.get("rejected")
    why = RL.stop_why({"outcome": outcome, "cap": out.get("cap")})
    lines = RL.lines(w.led, str(spec["trial"]), ST.ledger_leaf(spec))
    fired = [ln for ln in lines if ln.get("rule") != "leaf_stop" and not RL.shadow(ln)]
    return RL.write(
        w.led,
        spec,
        "leaf_stop",
        task="leaf",
        inputs={
            "by_task": spec.get("task"),
            "outcome": outcome,
            "cap": out.get("cap"),
            "budget": out.get("budget"),
            "extension_used": any(ln.get("rule") == "extension" for ln in fired),
            "ab": [
                {"hole": ln.get("hole"), "arm": ST.obj(ln.get("outcome")).get("arm")}
                for ln in fired
                if ln.get("rule") == "ab_arm"
            ],
            "ab_results": [
                {"hole": ln.get("hole"), **ST.obj(ln.get("outcome"))} for ln in fired if ln.get("rule") == "ab_result"
            ],
            "wall_clock_cut": sum(1 for ln in fired if ln.get("rule") == "active_ceiling"),
            "rules": sorted({str(ln.get("rule")) for ln in fired}),
        },
        outcome={"why": why},
    )


def ceiling_lines(led: Ledger, spec: Spec, rounds: list[Json]) -> int:
    """v23 (`rule_log`): one `active_ceiling` line per round the awake ceiling cut (under `exclude_queue`, the raw
    backstop), with its model and awake minutes. Returns the lines written."""
    if not RL.on(spec):
        return 0
    n = 0
    for i, r in enumerate(rounds):
        if r.get("cap") != "awake ceiling":
            continue
        c = ST.scaffold_of(spec).active_ceiling
        RL.write(
            led,
            spec,
            "active_ceiling",
            hole=f"round{int(r.get('round') or i + 1)}",
            inputs={"model_min": r.get("model_min"), "awake_min": r.get("awake_min"), "exclude_queue": c.exclude_queue},
            outcome={"cut": True, "backstop": c.backstop if c.exclude_queue else None},
        )
        n += 1
    return n


def hyp_lines(led: Ledger, spec: Spec, raw: Path) -> int:
    """v23 (`rule_log`): one `hyp_carry` line per outline text the hypothesis carry sent back, and one per text it
    accepted instead (resubmitted unchanged, or in the task's last round) (the outline gate's record,
    raw/outline/hyp_carry.json). Returns the lines written."""
    f = raw / "outline" / "hyp_carry.json"
    if not RL.on(spec) or not f.exists():
        return 0
    try:
        rec = ST.obj(json.loads(f.read_text()))
    except (OSError, ValueError):
        return 0
    sent, accepted = ST.items(rec.get("sent")), ST.items(rec.get("accepted"))
    for n, x in enumerate(sent, 1):
        RL.write(
            led,
            spec,
            "hyp_carry",
            hole=f"text{n}",
            inputs={"text_sha256": x.get("text_sha256"), "missing": x.get("missing"), "round": x.get("round")},
            outcome={"sent_back": True, "holes": x.get("holes")},
        )
    for n, x in enumerate(accepted, 1):
        RL.write(
            led,
            spec,
            "hyp_carry",
            hole=f"accepted{n}",
            inputs={"text_sha256": x.get("text_sha256"), "missing": x.get("missing"), "round": x.get("round")},
            outcome={
                "sent_back": False,
                "accepted": "resubmitted" if x.get("resubmitted") else "last_round",
                "last_round": bool(x.get("last")),
                "holes": x.get("holes"),
            },
        )
    return len(sent) + len(accepted)


def _decided_stop(w: World, spec: Spec, d: Mapping[str, Any] | None) -> None:
    """v23: the stop line of a leaf a decision outside a model task's end stopped (an assembly, a closed step)."""
    x = ST.obj(d)
    if x.get("next") == "done":
        leaf_stop(w, spec, {"next": "done", "leaf_outcome": x.get("outcome"), **decision_fields(x)})


def _cancel_after(w: World, spec: Spec, d: Mapping[str, Any] | None, out: Json) -> None:
    x = ST.obj(d)
    if x.get("next") in ("reskeleton", "done") and not x.get("repair"):  # a repair keeps them
        gen = int(x.get("gen") or ST.obj(spec.get("v5")).get("gen") or 1)
        out["cancelled"] = cancel_stale(w, spec, gen, ("queued",) if D.keeps_running(x) else ("queued", "leased"))


# ----------------------------------------------------------------------------- the outline's end


def outline_precheck(
    spec: Spec,
    lf: Mapping[str, Any],
    m: Json,
    raw: Path,
    ask: P.Ask,
    log: Log,
    defs: Callable[[Mapping[str, Any]], Mapping[str, str]] = lambda lf: {},
) -> tuple[Json, Json | None]:
    """The step pre-check of an accepted outline, recorded in raw/precheck.json (with the answer) and in the manifest
    (`precheck`, which orders the first tasks). A failed call orders nothing. `defs`: the leaf's definition modules,
    read only when the scaffold's prompt shows them (`precheck_defs`); a module this host cannot read leaves them out
    (the pre-check is never a reason for the outline's end to fail)."""
    sc = ST.scaffold_of(spec)
    shown: Mapping[str, str] | None = None
    if sc.precheck_defs is not None:
        try:
            shown = defs(lf)
        except (OSError, ValueError) as e:
            log(f"[{spec['task']}] pre-check: the leaf's definitions not read ({type(e).__name__}); none shown")
            shown = {}
    got = P.precheck(sc, lf, m, ask, shown)
    if got is None:
        return m, None
    rec, a = got
    (raw / "precheck.json").write_text(
        json.dumps({**rec, "answer": a.get("text")}, ensure_ascii=False, indent=1) + "\n"
    )
    log(
        f"[{spec['task']}] pre-check: {rec['judged']} of {rec['asked']} steps judged, flagged "
        f"{[i + 1 for i in rec['order']]}" + (f" ({rec['error']})" if rec.get("error") else "")
    )
    return {**m, "precheck": rec}, rec


def _outline_rules(w: World, spec: Spec, m: Mapping[str, Any], raw: Path) -> None:
    """v23 (`rule_log`): the accepted outline's rule lines: each step cut out by its source text (`source_extract`)
    and, for a first outline, the depth gate (`depth_gate`: done in under its minutes with at most its lemmas)."""
    if not RL.on(spec):
        return
    for r in ST.rows_of(m):
        src = ST.obj(r.get("source"))
        if src:
            RL.write(
                w.led,
                spec,
                "source_extract",
                hole=str(r.get("key") or "") or None,
                inputs={"gen": m["gen"], "index": r["index"], "why": src.get("why")},
                outcome={"ok": bool(src.get("ok")), "kind": r.get("kind"), "outcome": src.get("outcome")},
            )
    dg = ST.scaffold_of(spec).depth_gate
    v5 = ST.obj(spec.get("v5"))
    if dg is None or int(v5.get("gen") or 1) != 1 or v5.get("repair"):
        return
    runs = w.led.outline_runs(str(spec["trial"]), ST.ledger_leaf(spec))
    none: Json = {}
    run = next((r for r in runs if r.get("task") == spec.get("task")), none)
    minutes = M.spent_min(ST.scaffold_of(spec), run)  # v28: in budget-minutes
    lemmas = int(m.get("lemmas") or 0)
    if minutes < dg.minutes and lemmas <= dg.max_lemmas:
        tokens = ST.scaffold_of(spec).budget_unit is not None
        RL.write(
            w.led,
            spec,
            "depth_gate",
            inputs={
                "model_min": round(M.true_min(run), 1),
                **({"budget_min": round(minutes, 1)} if tokens else {}),
                "lemmas": lemmas,
                "steps": m.get("n"),
            },
            outcome={"logged": True, "limits": {"minutes": dg.minutes, "max_lemmas": dg.max_lemmas}},
        )


def scope_lines(w: World, spec: Spec, m: Mapping[str, Any]) -> int:
    """v27 (`try_scope: trial`): one `try_scope` line per step of the accepted outline that is not proved and has
    tries of other trials set aside (the in-place gaps too, `kind` rest): those tries (task, trial, outcome, failure,
    whether each kept a file and notes), the status the step would have had with them (`env_status`) and the one it
    has (`status`), and the number of its next try. Returns the lines written; none under `try_scope: env`."""
    led = w.led
    if not isinstance(led, TrialTries) or not RL.on(spec):
        return 0
    att = ST.limits(spec)[0]
    keys: list[tuple[str, Json, int | None]] = [
        (str(r["key"]), r, int(r["index"])) for r in ST.rows_of(m) if r.get("kind") == "lemma" and r.get("key")
    ]
    if m.get("inplace") and m.get("base") and m.get("env"):
        keys.append((A.rest_key(dict(m)), {}, None))
    n, seen = 0, set[str]()
    for key, row, index in keys:
        aside = ST.by_time(led.set_aside(key))
        if not aside or led.proof(key) or key in seen:  # two rows of one statement share a key: one line, the first's
            continue
        seen.add(key)
        if index is None:
            now, env = ST.rest_status(led, m), ST.rest_status(led.unscoped(), m)
        else:
            now = ST.hole_status(led, row, att, True)["status"]
            env = ST.hole_status(led.unscoped(), row, att, True)["status"]
        RL.write(
            led,
            spec,
            "try_scope",
            hole=key,
            inputs={
                "gen": m["gen"],
                "kind": "rest" if index is None else "hole",
                "index": index,
                "tries": [
                    {
                        "task": a.get("task"),
                        "trial": a.get("trial"),
                        "outcome": a.get("outcome"),
                        "failure": a.get("failure"),
                        "file": bool(a.get("last_text")),
                        "notes": bool(a.get("notes") or a.get("said") or a.get("said_session")),
                    }
                    for a in aside
                ],
            },
            outcome={"set_aside": len(aside), "env_status": env, "status": now, "try": len(led.attempts(key)) + 1},
        )
        n += 1
    return n


def reused_steps(led: Ledger, m: Mapping[str, Any]) -> list[int]:
    """v24 (`resume`): the outline's lemma steps that start proved by a model's proof (an earlier trial's, reused by
    their statement key), not by the pre-pass."""
    return [int(r["index"]) for r in ST.rows_of(m) if r.get("kind") == "lemma" and ST.model_proved(led, r)]


def resume_line(w: World, spec: Spec, lf: Mapping[str, Any], out: Mapping[str, Any]) -> Json | None:
    """v24 (`resume`): the leaf's first outline's `resume` line: what the leaf took from the earlier trial (the
    leaf's `v24_resume`: the mode, the earlier outline, its proved, failed and false steps, the checks) and what came
    of it (the outline accepted or not, its steps, the steps reused with their proofs, `adopted` without a model)."""
    rs = ST.obj(lf.get("v24_resume"))
    if not rs:
        return None
    return RL.write(
        w.led,
        spec,
        "resume",
        inputs=rs,
        outcome={
            "mode": rs.get("mode"),
            "accepted": ST.manifest_of(w.led, spec, 1) is not None,
            "steps": out.get("holes"),
            "reused": out.get("reused") or [],
            "adopted": bool(out.get("adopted")),
            **({"fallback": rs["fallback"]} if rs.get("fallback") else {}),
        },
    )


def _extract(w: World, spec: Spec, lf: Json, text: str, out: Path) -> Json:
    """The outline's extraction. It runs Lean for minutes and writes to the ledger itself, not through the step's
    snapshot: what the step read before it is dropped."""
    try:
        return w.extract(spec, lf, text, out)
    finally:
        w.led.forget()


def _accepted_outline(
    w: World, spec: Spec, lf: Json, raw: Path, dspec: Spec, ask: P.Ask | None, out: Json
) -> list[Json]:
    v5 = ST.obj(spec.get("v5"))
    order = int(spec.get("order") or 0)
    probe = bool(spec.get("probe"))
    text = (raw / "solution.lean").read_text()
    plan: Json = {"plan": (raw / "PLAN.md").read_text(errors="replace")} if (raw / "PLAN.md").exists() else {}
    m = RC.cached_outline(raw / "outline", text)
    own = RS.manifest_fields(spec, lf)  # v24: the statement hash and the resume record ({} before v24)
    busy: set[str] = set()
    # v23: the second try's arm A (a split repair) has no pre-check, so both arms get the same model minutes
    pre_on = not probe and ask is not None and not ST.obj(v5.get("repair")).get("split")
    pc: Json | None = None
    if v5.get("repair") and not probe:
        if not m:
            m = {**_extract(w, spec, lf, text, raw / "outline"), **plan}
        busy, out["cancelled"] = siblings_kept(w, spec, m)
        if pre_on and ask is not None:
            m, pc = outline_precheck(spec, lf, m, raw, ask, w.log, w.defs)
        rep = ST.obj(v5.get("repair"))
        split: Json = {"split": {"from_gen": rep.get("from_gen"), "steps": rep["split"]}} if rep.get("split") else {}
        m = RC.commit_outline(w.led, {**m, **plan, "kept_running": sorted(busy), **split, **own}, spec)
    elif m:
        if pre_on and ask is not None:
            m, pc = outline_precheck(spec, lf, m, raw, ask, w.log, w.defs)
        m = RC.commit_outline(w.led, {**m, **plan, **own}, spec)
    else:
        m = {**_extract(w, spec, lf, text, raw / "outline"), **plan}
        if not m.get("rejected"):
            if pre_on and ask is not None:
                m, pc = outline_precheck(spec, lf, m, raw, ask, w.log, w.defs)
            m = RC.commit_outline(w.led, {**m, **own}, spec)
    out.update(holes=m["n"], lemmas=m["lemmas"], inplace=m["inplace"])
    if lf.get("v24_resume") and not m.get("rejected"):  # v24: the steps the resumed outline kept with their proofs
        out["reused"] = reused_steps(w.led, m)
    if pc is not None:
        out["precheck"] = {k: pc.get(k) for k in ("order", "judged", "asked", "model_s", "error") if k in pc}
        if spec.get("case_cap"):  # its model time counts in the leaf's budget
            B.record_precheck(spec, w.led, pc)
    w.led.forget()  # the pre-check's model call took its time: the leaf's result is read from the store now
    res = None if probe else w.led.result(str(spec["trial"]), ST.ledger_leaf(spec))
    if res:  # another task proved (or disproved) the leaf while this outline ran: nothing more to start
        out.update(next="done", end=res.get("outcome"), by=res.get("task"))
        return []
    if not probe:
        _outline_rules(w, spec, m, raw)
        scope_lines(w, spec, m)
        patch = D.precheck_patch(dspec, m, w.led)
        if patch is not None:
            g = D.gates(dspec, m, w.led, ST.ledger_leaf(spec), patch)
            RL.write(
                w.led,
                spec,
                "precheck_patch",
                inputs={"gen": m["gen"], "flagged": patch["precheck"]},
                outcome={"patched": g["next"] == "reskeleton", "holes": patch["holes"], "stopped": g.get("outcome")},
            )
            if g["next"] == "reskeleton":
                out.update(next="reskeleton", precheck_patch=patch["holes"])
                return TK.next_tasks(dspec, m, g, w.led, order, w.record)
        elif kept := D.precheck_unpatched(dspec, m, w.led):  # v27: flagged steps of a class that is not patched
            RL.write(
                w.led,
                spec,
                "precheck_patch",
                inputs={"gen": m["gen"], "flagged": kept, "rubric_class": dspec.get("rubric_class")},
                outcome={"patched": False, "holes": sorted(int(i) for i in kept), "by_class": True},
            )
    cap = None if probe else w.capacity(spec)
    tasks = [] if probe else D.first_tasks(dspec, m, w.led, order, w.record, busy=busy, capacity=cap)
    if cap is not None:
        out["capacity"] = cap
    if not tasks and spec.get("case_cap") and not probe:
        c = B.case_cap_hit(dspec, w.led, ST.ledger_leaf(spec), m, {"next": "start"})
        if c:
            out.update(next="done", cap=c)
    return tasks


def write_explanation(
    spec: Spec, lf: Mapping[str, Any], raw: Path, text: str, led: Ledger, log: Log, disproof: bool = False
) -> None:
    """explanation.md beside a proof (or, `disproof`, a disproof) of the leaf by an outline or in-place task: the plan
    is the outline task's own (PLAN.md) or, for an in-place task, its outline's (the manifest's `plan`); the lemmas
    are the outline's. A disproof's is the model's reason from the task's own NOTES.md or the disproof file, never a
    plan (`explain.disproof_reason`); none written, no explanation.md (its submit task is not queued)."""
    if disproof:
        notes = raw / "NOTES.md"
        f = X.write_disproof(
            raw,
            notes.read_text(errors="replace") if notes.exists() else None,
            text,
            ST.obj(lf.get("fp")),
            str(spec["trial"]),
            str(spec["scaffold"]),
        )
        log(f"[{spec['task']}] " + (f"{f.name} written" if f else "no explanation: the model gave no reason"))
        return
    v5 = ST.obj(spec.get("v5"))
    if v5.get("role") == "rest":
        m = ST.manifest_of(led, spec, v5.get("gen")) or {}
        plan, outline = m.get("plan"), m.get("outline")
    else:
        plan = (raw / "PLAN.md").read_text(errors="replace") if (raw / "PLAN.md").exists() else None
        outline = text
    f = X.write(
        raw,
        None if plan is None else str(plan),
        None if outline is None else str(outline),
        text,
        ST.obj(lf.get("fp")),
        str(spec["trial"]),
        str(spec["scaffold"]),
    )
    log(f"[{spec['task']}] {f.name} written ({'from PLAN.md' if plan else 'no PLAN.md'})")


def _outline_refused(
    w: World, spec: Spec, lf: Json, raw: Path, st: Mapping[str, Any], dspec: Spec, out: Json
) -> list[Json]:
    v5 = ST.obj(spec.get("v5"))
    final = ST.obj(st.get("final"))
    outcome = str(final["outcome"])
    ck = read_json(raw / "check.json")
    why = (
        f"The earlier outline ended `{outcome}`"
        + (f": {ck['detail']}" if ck.get("detail") else "")
        + ". Write an outline that compiles with its `sorry`s."
    )
    written = not not_written({**ck, "outcome": outcome})
    if v5.get("repair") and not written:
        why = REPAIR_UNCHANGED
    elif not written:
        why = NOT_WRITTEN
    rej: Json | None = (
        {"text": ck["detail"]} if outcome in ("degenerate_outline", "inline_proof") and ck.get("detail") else None
    )
    refused = ST.obj(ST.obj(ck.get("salvage")).get("refused"))
    if refused.get("rule") == "main_replaced" and refused.get("detail"):
        rej = {"text": refused["detail"]}  # salvage made `solution` one hole; the next outline is told so
    stop = D.outline_retry_stop(dspec, w.led) or D.first_outline_stop(dspec, w.led)
    hist = rejected_rows(st, int(v5.get("gen") or 1), str(ST.obj(rej).get("text") or why))
    tasks = [] if stop else TK.skeleton_retry(spec, int(spec.get("order") or 0), why, w.record, rej, history=hist)
    out.update(rejected=outcome, **({"next": "done", **stop} if stop else {}))
    return tasks


# ----------------------------------------------------------------------------- a model task's end


def after_run(spec: Spec, lf: Json, raw: Path, st: Mapping[str, Any], w: World, ask: P.Ask | None = None) -> Json:
    """The holes' stage at a model task's end (the module's docstring). `st`: the run's state ({"final", "rounds"});
    `ask`: the step pre-check's model call (None: no pre-check). Returns the result's `score.v5` record."""
    v5 = ST.obj(spec.get("v5"))
    role, order = ST.role_of(spec), int(spec.get("order") or 0)
    w = step_world(w, spec)
    led = w.led
    final = ST.obj(st.get("final"))
    rounds = [ST.obj(r) for r in ST.items(st.get("rounds"))]
    outcome = final.get("outcome")
    out: Json = {"role": v5.get("role"), "gen": v5.get("gen")}
    tasks: list[Json] = []
    probe = bool(spec.get("probe"))
    if role == "skeleton" and not probe:
        RC.record_outline_run(led, spec, final, rounds, outline_kept(spec, raw, st))
        split = ST.ints(ST.obj(v5.get("repair")).get("split"))
        for i in split:  # v23: how the second try's arm A (a repair that cuts the step) ended
            RL.write(
                led,
                spec,
                "ab_result",
                hole=f"step{i + 1}",
                inputs={"arm": "A", "index": i, "gen": v5.get("gen"), "model_min": RC.minutes(rounds)},
                outcome={"arm": "A", "outcome": outcome, "accepted": outcome == "outline"},
            )
    if not probe:
        ceiling_lines(led, spec, rounds)
    dspec = cast(Spec, dict(spec))  # the spec the leaf's decisions read
    if not probe:  # the leaf's running tasks' live model minutes count in the budgets
        fl = B.inflight_minutes(w.queue, spec, w.log)
        if fl is not None:
            dspec = cast(Spec, {**spec, "inflight": fl})
            out["inflight"] = fl
    dspec, rstate = with_reserve(w, dspec)
    if rstate == "ok":
        rv = ST.obj(dspec["reserve"])  # pyright: ignore[reportTypedDictNotRequiredAccess] - "ok": with_reserve set it
        out["reserve"] = {"reserved_min": rv["reserved_min"], "live": [ST.obj(r)["id"] for r in ST.items(rv["live"])]}
    match role:
        case "skeleton":
            tasks = _skeleton_end(w, spec, lf, raw, st, dspec, ask, out)
        case "rest" if outcome in ("proved", "disproved"):
            # v28: with its rounds, so the leaf's spend counts the task that proved it (v22 to v27 record none)
            RC.record_rest(led, spec, str(outcome), None, rounds=rounds if M.unit(ST.scaffold_of(spec)) else None)
            _leaf_result(w, spec, lf, raw, str(outcome), out)
        case "rest" if v5.get("asm_repair"):
            ck = read_json(raw / "check.json")
            files = round_files(raw) if outcome == "check_error" else None
            rec = RC.record_asm_repair(led, spec, str(outcome or "not run"), rounds, notes_head(raw), ck, files)
            d, tasks = D.advance(dspec, led, order, w.record)
            _note_end(spec, d, out)
            out.update(next=ST.obj(d).get("next"), asm_repair=v5["asm_repair"], **decision_fields(d))
            if rec.get("restate") is not None:
                out["restate"] = int(rec["restate"]) + 1
        case "rest":
            tasks = _rest_end(w, spec, lf, raw, rounds, final, dspec, order, out)
        case "hole":
            tasks = _hole_end(w, spec, raw, rounds, final, dspec, order, out)
        case "asm" | None:  # no holes stage after a model run
            pass
        case _:
            assert_never(role)
    if role == "skeleton" and not probe:  # after the outline's end: its extraction there may accept a text too
        hyp_lines(led, spec, raw)
        resume_line(w, spec, lf, out)
    tasks, frec = fund(w, dspec, rstate, tasks, ST.strs(out.get("cancelled")))
    if frec:
        out["reserve"] = {**ST.obj(out.get("reserve")), **{k: v for k, v in frec.items() if k != "stranded"}}
        if frec.get("stranded"):
            out.update(next="done", end="case_cap", cap={"rule": "reserve", "cap": spec.get("case_cap")})
    out.update(created_fields(w, tasks))
    leaf_stop(w, spec, out)
    return out


def _leaf_result(w: World, spec: Spec, lf: Json, raw: Path, outcome: str, out: Json) -> None:
    """An outline or in-place task proved (or disproved) the leaf: its result, its explanation, the leaf's open tasks
    cancelled: those of every outline, a newer one than the task's own too (a repair outline queued or running, and
    the outline after the newest manifest, which has none yet)."""
    f = raw / ("solution_neg.lean" if outcome == "disproved" else "solution.lean")
    RC.record_result(w.led, spec, outcome, f.read_text() if f.exists() else None, read_json(raw / "check.json"))
    out.update(result=outcome, next="done")
    if outcome in ("proved", "disproved") and f.exists():  # a disproof's for its submit task (submit_disproofs)
        write_explanation(spec, lf, raw, f.read_text(), w.led, w.log, disproof=outcome == "disproved")
    gens = [int(ST.obj(spec.get("v5")).get("gen") or 1)]
    gens += [int(m["gen"]) for m in w.led.manifests(str(spec["trial"]), ST.ledger_leaf(spec))]
    out["cancelled"] = cancel_stale(w, spec, max(gens) + 1)


def _skeleton_end(
    w: World, spec: Spec, lf: Json, raw: Path, st: Mapping[str, Any], dspec: Spec, ask: P.Ask | None, out: Json
) -> list[Json]:
    final = ST.obj(st.get("final"))
    outcome = final.get("outcome")
    sol = raw / "solution.lean"
    if outcome == "outline" and sol.exists():
        return _accepted_outline(w, spec, lf, raw, dspec, ask, out)
    if outcome in ("proved", "disproved"):
        _leaf_result(w, spec, lf, raw, str(outcome), out)
        return []
    if spec.get("probe"):
        m = probe_manifest(raw, sol)
        if m:
            gen = int(m["gen"])
            w.led.put_manifest(str(spec["trial"]), ST.ledger_leaf(spec), gen, {**m, "spec": RC.manifest_spec(spec)})
            out.update(holes=m["n"], rejected=ST.obj(m.get("rejected")).get("rule"))
        return []
    if not final.get("scored") and outcome == "infra":
        stop = D.outline_retry_stop(dspec, w.led)
        out.update(rejected="infra", **({"next": "done", **stop} if stop else {}))
        return [] if stop else TK.skeleton_retry(spec, int(spec.get("order") or 0), INFRA_WHY, w.record, free=True)
    if final.get("unscored") == "check_error_env":
        out.update(rejected="check_error", next="done", stopped="env_check_error")
        return []
    if final.get("scored") and outcome:
        return _outline_refused(w, spec, lf, raw, st, dspec, out)
    return []  # dispatch: ok (an outline task that ended unscored otherwise waits for the leaf's next decision)


def _hole_end(
    w: World, spec: Spec, raw: Path, rounds: list[Json], final: Json, dspec: Spec, order: int, out: Json
) -> list[Json]:
    v5 = ST.obj(spec.get("v5"))
    outcome = final.get("outcome")
    sol, neg = raw / "solution.lean", raw / "solution_neg.lean"
    ck = read_json(raw / "check.json")
    proof = sol.read_text() if outcome == "proved" and sol.exists() else None
    claim = next((ST.obj(r["false_exit"]) for r in reversed(rounds) if r.get("false_exit")), None)
    notes = notes_head(raw) if outcome == "refused" or claim else None
    extra: Json = {"release": w.release} if spec.get("v") in SPEC_VERSIONS else {}
    if ST.scaffold_of(spec).second_try.mode == "ab":  # v23: a try keeps its file and notes for arm B
        extra.update(RC.hole_keep(spec, outcome, sol.read_text() if sol.exists() else None, notes_head(raw)))
    extra.update(first_step_fields(spec))
    rs = RS.config(spec)
    if rs is not None and rs.errors_max and outcome not in ("proved", "disproved"):  # v24: for the next trial
        log_f = raw / "check.log"
        errs = A.lean_error_text(log_f.read_text(errors="replace"), rs.errors_max) if log_f.exists() else ""
        if errs:
            extra["errors"] = errs
    rec = RC.record_hole(
        w.led,
        spec,
        final,
        proof,
        ck,
        rounds,
        extra=extra or None,
        disproof_text=neg.read_text() if outcome == "disproved" and neg.exists() else None,
        files=round_files(raw) if outcome == "check_error" else None,
        notes_text=notes,
        claim=claim,
        session_text=said_from_events(raw) if outcome == "refused" and notes_head(raw) is None else None,
    )
    out.update(key=str(v5["key"])[:12], failure=rec["failure"])
    claim = ST.obj(rec.get("claimed_false"))
    if claim:  # v23: the task ended on a claim that its step is false
        RL.write(
            w.led,
            spec,
            "false_claim",
            hole=str(v5["key"]),
            inputs={"notes": ST.scaffold_of(spec).false_claim_notes, "model_min": rec.get("model_min")},
            outcome={"claim": claim.get("claim"), "counterexample": bool(claim.get("counterexample"))},
        )
    if v5.get("arm"):  # v23: how the second try's arm B ended
        RL.write(
            w.led,
            spec,
            "ab_result",
            hole=str(v5["key"]),
            inputs={"arm": v5["arm"], "attempt": v5.get("attempt"), "model_min": rec.get("model_min")},
            outcome={"arm": v5["arm"], "outcome": outcome, "proved": outcome == "proved"},
        )
    d, tasks = D.advance(dspec, w.led, order, w.record, rounds)
    _note_end(spec, d, out)
    out["next"] = ST.obj(d).get("next")
    out.update(decision_fields(d))
    _cancel_after(w, spec, d, out)
    return tasks


def _rest_end(
    w: World, spec: Spec, lf: Json, raw: Path, rounds: list[Json], final: Json, dspec: Spec, order: int, out: Json
) -> list[Json]:
    outcome = str(final.get("outcome") or "not run")
    sol, log_f = raw / "solution.lean", raw / "check.log"
    ck = read_json(raw / "check.json")
    text = sol.read_text() if sol.exists() else None
    errors = (
        A.lean_error_text(log_f.read_text(errors="replace")) if outcome == "compile_error" and log_f.exists() else None
    )
    rec = RC.record_rest(
        w.led,
        spec,
        outcome,
        text,
        ck,
        round_files(raw) if outcome == "check_error" else None,
        rounds=rounds,
        left=rest_left(raw, text, lf),
        errors=errors,
        extra=first_step_fields(spec, raw) or None,
    )
    d, tasks = D.advance(dspec, w.led, order, w.record, rounds)
    _note_end(spec, d, out)
    out["next"] = ST.obj(d).get("next")
    out.update(decision_fields(d))
    if rec.get("free_retry") and ST.obj(d).get("next") != "done":  # our check failed: the in-place task runs again
        retry = TK.rest_retry(spec, w.led, order, w.record)  # (once); the decision may have asked for it already
        tasks = retry + [t for t in tasks if t["id"] not in {r["id"] for r in retry}]
        out["next"] = "rest"
    else:
        _cancel_after(w, spec, d, out)
    return tasks


# ----------------------------------------------------------------------------- the assembly task


def assemble(spec: Spec, lf: Json, raw: Path, w: World) -> Json:
    """An assembly task: no model. The steps' proofs in the outline's base, then our full check, recorded in the
    ledger; a proof gets its explanation. {"outcome", "detail", "check_outcome", "fp" (the proof's imports, for its
    leaf.json), "next" (a failed assembly's decision: its repair, or the end; else None)}."""
    v5 = ST.obj(spec.get("v5"))
    w = step_world(w, spec)
    m = ST.manifest_of(w.led, spec, v5.get("gen"))
    asm = raw / "assembly"
    if m is None:
        return {"outcome": "no_manifest", "detail": None, "check_outcome": None, "fp": None, "next": None}
    r = A.assemble_leaf(lf, m, w.led, w.ops.check, asm, int(v5.get("attempt") or 1), E.now)
    w.led.forget()  # Lean ran for minutes: the decision after a failed assembly reads the store as it is now
    fp: Json | None = None
    if r["outcome"] == "proved":
        text = (asm / "assembled.lean").read_text()
        X.write(
            asm,
            None if m.get("plan") is None else str(m["plan"]),
            None if m.get("outline") is None else str(m["outline"]),
            text,
            A.assembly_fp(m, text),
            str(m["trial"]),
            str(ST.obj(m.get("spec")).get("scaffold") or ""),
        )
        sol = asm / "solution.lean"
        fp = A.assembly_fp(m, sol.read_text() if sol.exists() else text)
        _decided_stop(w, spec, {"next": "done", "outcome": "proved"})
    nxt: Json | None = None
    if r["outcome"] == "assembly_failed":
        dspec, rstate = with_reserve(w, spec)
        d, tasks = D.advance(dspec, w.led, int(spec.get("order") or 0), w.record)
        _decided_stop(w, spec, d)
        tasks, frec = fund(w, dspec, rstate, tasks)
        nxt = {
            "next": ST.obj(d).get("next"),
            **created_fields(w, tasks),
            **decision_fields(d),
            **({"reserve": frec} if frec else {}),
        }
    return {
        "outcome": r["outcome"],
        "detail": r.get("detail"),
        "check_outcome": r.get("check_outcome"),
        "fp": fp,
        "next": nxt,
    }


# ----------------------------------------------------------------------------- a hole closed before its task


def closed_by_text(s: str) -> str:
    """The gateway's closed_by shape (a task id or reuse:<by>, no spaces, at most 200 characters)."""
    t = re.sub(r"[^\w.:'!?/₀-₉-]", "_", s.strip())[:200]
    return t if CLOSED_BY.match(t) else "reuse:" + re.sub(r"[^\w.:-]", "_", t)[:190]


def closed_by(led: Ledger, spec: Spec) -> str | None:
    """What closed a hole task's step, when the ledger has its proof (another task's id, or `reuse:<by>`); None when
    it is open, or proved by this very task (a resume)."""
    v5 = ST.obj(spec.get("v5"))
    if v5.get("role") != "hole" or not v5.get("key"):
        return None
    p = led.proof(str(v5["key"]))
    if not p:
        return None
    by = str(p.get("by") or "")
    if by.startswith("formalpedia:"):
        return closed_by_text("reuse:" + by)
    if p.get("reused_from"):
        k = str(p["reused_from"]).lower()
        if not KEY.match(k):
            raise ValueError(f"hole key {p['reused_from']!r} is not hex")
        return closed_by_text("reuse:ledger:h-" + k[:12])
    t = str(p.get("task") or "")
    if t and t == spec.get("task"):
        return None
    if by:  # the pre-pass, run by the outline task t
        return closed_by_text(t or "reuse:" + by)
    return closed_by_text(t) if t else "reuse:ledger"


def reuse_at_start(w: World, spec: Spec, raw: Path) -> str | None:
    """Before a hole task's model run: a proof of the same statement made meanwhile in another context is moved into
    this step's context and checked (`extract.reuse`); on success the step is closed. A failed try never fails the
    task: the model runs instead."""
    v5 = ST.obj(spec.get("v5"))
    hl = ST.obj(spec.get("hole_leaf")) or ST.obj(ST.obj(w.led.statement(str(v5.get("key") or ""))).get("leaf"))
    hole = ST.obj(hl.get("hole"))
    if not hl or not hole.get("sig_key"):
        return None
    if not [k for k in w.led.same_statement(str(hole["sig_key"])) if k != hole.get("key")]:
        return None
    hl = {**hl, "id": spec["task"]}  # the hole task's own check workspace, not its outline's
    try:
        ok = E.reuse(hl, w.led, w.ops, raw / "reuse", str(spec["task"]))
    except Exception as e:  # noqa: BLE001 - a reuse try must never fail the task: the model runs instead
        w.log(f"[{spec['task']}] reuse at start: {type(e).__name__}: {w.safe_text(e, 200)}")
        return None
    finally:
        w.led.forget()  # Lean ran: what follows reads the store as it is now
    if ok:
        w.log(f"[{spec['task']}] reuse at start: the same statement's proof from another context checks here")
    return closed_by(w.led, spec) if ok else None


def closed_hole(spec: Spec, raw: Path, raw_ref: str, w: World) -> Json | None:
    """A hole task whose step the ledger has closed already (another task, the pre-pass, an import, a reuse) ends at
    its start, no model: outcome `closed`; the leaf's next tasks follow from the ledger as after any hole task. The
    result (without provenance), or None when the step is open."""
    w = step_world(w, spec)
    by = closed_by(w.led, spec) or reuse_at_start(w, spec, raw)
    if not by:
        return None
    v5 = ST.obj(spec.get("v5"))
    dspec, rstate = with_reserve(w, spec)
    d, tasks = D.advance(dspec, w.led, int(spec.get("order") or 0), w.record)
    _decided_stop(w, spec, d)
    tasks, frec = fund(w, dspec, rstate, tasks)
    made = created_fields(w, tasks)
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "closed.json").write_text(json.dumps({"closed_by": by, "key": v5["key"], "at": E.now()}, indent=1) + "\n")
    w.log(f"[{spec['task']}] hole closed already ({by}); no model task")
    row: Json = {
        "id": spec["task"],
        "leaf": spec["leaf"],
        "trial": spec["trial"],
        "group": spec["group"],
        "theorem": spec["theorem"],
        "outcome": "closed",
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
        "detail": None,
        "closed_by": by,
        "v5": {
            "role": "hole",
            "gen": v5.get("gen"),
            "key": str(v5["key"])[:12],
            "next": ST.obj(d).get("next"),
            **made,
            **({"reserve": frec} if frec else {}),
        },
    }
    return {
        "outcome": "closed",
        "checks_passed": False,
        "closed_by": by,
        "score": row,
        "steps": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "model_min": 0,
        "awake_min": 0,
        "raw_ref": raw_ref,
    }


# ----------------------------------------------------------------------------- an outline adopted without a model


def outline_refusals(lf: Json, text: str) -> list[str]:
    """What the pre-compile scan refuses in an outline's text, `sorry` (its open steps) aside: the rule a model's
    outline meets before it compiles (`check/outline.py`, `outline_shaped`)."""
    fp = ST.obj(lf.get("fp")) or None
    found = S.scan(text, str(lf.get("preamble") or ""), str(lf.get("formal_statement") or ""), fp)
    return [why for why in found if why != "sorry"]


def adopt_outline(spec: Spec, lf: Json, raw: Path, raw_ref: str, w: World) -> Json | None:
    """v24 (`resume`, mode `adopt`): the leaf's first outline task takes the earlier trial's outline without a model.
    Its text is extracted again here, under this trial (each step compiled alone, the pre-pass, the dry assembly),
    committed as this trial's first outline, and its open steps start as after any accepted outline (no step
    pre-check: it is a model call). The result (without provenance), or None when the model runs instead: the leaf's
    resume is not `adopt`, the task ran its model already (a resume), the pre-compile scan refuses the stored text
    (nothing compiles it then), or the extraction refuses the text or keeps fewer steps proved by a model than
    `resume.min_proved`. Then the leaf's resume becomes `fresh` (`fallback` says why) and the task runs on the fresh
    outline's prompt, which the leaf already has."""
    rs = ST.obj(lf.get("v24_resume"))
    cfg = RS.config(spec)
    if cfg is None or rs.get("mode") != "adopt":
        return None
    done = raw / "adopted.json"
    if done.exists():  # the task ran again after it adopted the outline: the same result, nothing created twice
        return cast(Json, json.loads(done.read_text())["result"])
    if (raw / "rounds.json").exists():  # resumed after its model ran: it goes on as the model's outline
        lf["v24_resume"] = {**rs, "mode": "fresh", "fallback": "model_ran"}
        return None
    w = step_world(w, spec)
    src = ST.obj(rs.get("from"))
    have = w.led.manifests(str(src.get("trial")), ST.ledger_leaf(spec))
    old = next((x for x in have if x.get("gen") == src.get("gen")), None)
    raw.mkdir(parents=True, exist_ok=True)

    def fall_back(why: str, m: Mapping[str, Any] | None = None) -> None:
        lf["v24_resume"] = {**rs, "mode": "fresh", "fallback": why}
        resume_line(w, spec, lf, {"holes": None, "reused": reused_steps(w.led, m) if m else []})
        w.log(f"[{spec['task']}] resume: the earlier outline is not adopted ({why}); the model writes a fresh one")

    if not old or not old.get("outline"):
        fall_back("no_outline")
        return None
    text = str(old["outline"])
    refused = outline_refusals(lf, text)
    if refused:  # the ledger's text is scanned as a model's outline is, before anything compiles it
        w.log(f"[{spec['task']}] resume: the scan refuses the earlier outline: {'; '.join(refused)}")
        fall_back("scan")
        return None
    m = _extract(w, spec, lf, text, raw / "outline")
    reused = reused_steps(w.led, m)
    if m.get("rejected"):
        fall_back("refused", m)
        return None
    if len(reused) < cfg.min_proved:
        fall_back("proofs_lost", m)
        return None
    m = RC.commit_outline(w.led, {**m, **RS.manifest_fields(spec, lf)}, spec)
    RC.record_outline_run(w.led, spec, {"outcome": "outline"}, [])
    _outline_rules(w, spec, m, raw)
    scope_lines(w, spec, m)
    out: Json = {"role": "skeleton", "gen": 1, "adopted": True, "reused": reused}
    out.update(holes=m["n"], lemmas=m["lemmas"], inplace=m["inplace"])
    dspec, rstate = with_reserve(w, spec)
    order = int(spec.get("order") or 0)
    tasks = D.first_tasks(dspec, m, w.led, order, w.record, capacity=w.capacity(spec))
    if not tasks and spec.get("case_cap"):
        c = B.case_cap_hit(dspec, w.led, ST.ledger_leaf(spec), m, {"next": "start"})
        if c:
            out.update(next="done", cap=c)
    tasks, frec = fund(w, dspec, rstate, tasks)
    if frec:
        out["reserve"] = frec
    out.update(created_fields(w, tasks))
    resume_line(w, spec, lf, out)
    leaf_stop(w, spec, out)
    w.log(f"[{spec['task']}] resume: adopted {src.get('task')} ({len(reused)} steps proved); no model task")
    row: Json = {
        "id": spec["task"],
        "leaf": spec["leaf"],
        "trial": spec["trial"],
        "group": spec["group"],
        "theorem": spec["theorem"],
        "outcome": "adopted",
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
        "detail": None,
        "v5": out,
    }
    res: Json = {
        "outcome": "adopted",
        "checks_passed": False,
        "score": row,
        "steps": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "model_min": 0,
        "awake_min": 0,
        "raw_ref": raw_ref,
    }
    done.write_text(json.dumps({"resume": lf["v24_resume"], "result": res, "at": E.now()}, indent=1) + "\n")
    return res
