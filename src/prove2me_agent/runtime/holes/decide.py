# SPDX-License-Identifier: Apache-2.0
"""The leaf's decision after each of its tasks, from the ledger alone, and the tasks it asks for (RULES.md, "The
leaf's decisions").

`advance` runs after a hole, in-place or assembly-repair task (and a failed assembly): the plain decision from the
newest outline (`state.decide`: wait, retry, assemble, a new outline, done), then in this order

1. `adjust`: one more try of an almost finished outline (`almost_done`), the assembly repair (`asm_repair`), a
   repair of the outline instead of a new one (`plan_repair`), and the steps held back behind the riskiest one once
   it is proved;
2. `resume_deferred`: steps the reserve deferred start once nothing of the outline is left to wait for;
3. `gates`: the lemma budget, then the plan's case cap;
4. a leaf with a result (an outline or in-place task proved it) is done.

`first_tasks` runs after an accepted outline: one task per open step (the riskiest alone first while the slots are
full), the in-place task, or the assembly when every step is closed already.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any, cast

from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import Ledger
from prove2me_agent.runtime.holes.state import RestStatus

Json = dict[str, Any]
Spec = T.Spec
LINEAGE = ("repair_gens", "repair_depth", "free_gens")
# what a stopped decision loses: the fields that would have made its tasks
STOP_DROPS = ("repair", "almost", "rest_attempt", "attempt", "gaps_left", "restate", "also_retry", "ab")
Arm = T.Arm


def lineage(spec: Spec, m: Mapping[str, Any]) -> Spec:
    """A task of an earlier outline that ends after a repair outline exists decides with the newest outline's counters
    (its manifest's spec), not its own older ones."""
    ms = ST.obj(m.get("spec"))
    return cast(Spec, {**spec, **{k: ms[k] for k in LINEAGE if k in ms}})


# ----------------------------------------------------------------------------- the riskiest step first


def riskiest_on(spec: Spec) -> bool:
    """Steps are held back behind the riskiest one, unless the outline's start released them (`riskiest_released`)."""
    return not spec.get("riskiest_released")


def _rest_holds(spec: Spec, rk: tuple[str, int | None] | None) -> bool:
    """The riskiest step is the in-place task and the lemma steps wait for it; never under `lemmas_beside_inplace`
    (v23): a lemma step does not wait behind the in-place task."""
    return bool(rk and rk[0] == "rest" and not ST.scaffold_of(spec).lemmas_beside_inplace)


def _beside(spec: Spec, m: Mapping[str, Any]) -> bool:
    """`lemmas_beside_inplace` changed what riskiest-first does to this outline: its riskiest step is the in-place
    task."""
    rk = ST.riskiest(m)
    return bool(riskiest_on(spec) and rk and rk[0] == "rest" and ST.scaffold_of(spec).lemmas_beside_inplace)


def spare_release(capacity: Mapping[str, Any] | None, n_tasks: int) -> Json | None:
    """Riskiest-first only while the slots are full: the release's record (free, queued, tasks) when every first task
    of the outline (held ones included) would start without waiting, queued model tasks + n_tasks <= free model
    slots; None when the capacity is unknown."""
    if not capacity:
        return None
    try:
        free, queued = int(capacity["free"]), int(capacity["queued"])
    except (KeyError, TypeError, ValueError):
        return None
    if free <= 0 or queued + int(n_tasks) > free:
        return None
    return {"free": free, "queued": queued, "tasks": int(n_tasks)}


def first_now(spec: Spec, m: Mapping[str, Any], open_: list[int], rest: RestStatus) -> Json:
    """Which of an outline's first tasks start now: {"holes", "rest", "held"?}. Every open step and the in-place task,
    unless the riskiest step (`state.riskiest`) runs alone first."""
    every: Json = {"holes": list(open_), "rest": bool(m.get("inplace"))}
    if not riskiest_on(spec):
        return every
    rk = ST.riskiest(m)
    rest_open = rest == "open"
    if _rest_holds(spec, rk) and rest_open and open_:
        return {"holes": [], "rest": True, "held": list(open_)}
    if rk and rk[0] == "hole" and rk[1] in open_ and len(open_) > 1:
        return {"holes": [rk[1]], "rest": bool(m.get("inplace")), "held": [i for i in open_ if i != rk[1]]}
    return every


def _riskiest_proved(rk: tuple[str, int | None], st: list[Json], rows: list[Json], rest: RestStatus) -> bool:
    stat = {int(r["index"]): s for r, s in zip(rows, st, strict=False)}
    if rk[0] == "rest":
        return rest == "proved"
    return ST.obj(stat.get(int(rk[1] or 0)) if rk[1] is not None else None).get("status") == "proved"


def held_back(spec: Spec, m: Mapping[str, Any], st: list[Json], rest: RestStatus) -> set[int]:
    """The steps still held back behind the riskiest one (open, never tried) while it is not proved. When it fails
    they are untried, not failed: `almost_done` does not count them as gaps, and `plan_repair` may keep them."""
    if not riskiest_on(spec):
        return set()
    rk = ST.riskiest(m)
    if not rk or (rk[0] == "rest" and not _rest_holds(spec, rk)):
        return set()
    rows = ST.rows_of(m)
    if _riskiest_proved(rk, st, rows, rest):
        return set()
    return {
        int(r["index"])
        for r, s in zip(rows, st, strict=False)
        if r.get("kind") == "lemma"
        and s["status"] == "open"
        and not s.get("attempts")
        and not (rk[0] == "hole" and r["index"] == rk[1])
    }


def held_now(spec: Spec, m: Mapping[str, Any], st: list[Json], rest: RestStatus) -> list[int]:
    """The held steps that start now: the riskiest step is proved. [] while it runs and when it failed."""
    if not riskiest_on(spec):
        return []
    rk = ST.riskiest(m)
    if not rk or (rk[0] == "rest" and not _rest_holds(spec, rk)):
        return []
    rows = ST.rows_of(m)
    if not _riskiest_proved(rk, st, rows, rest):
        return []
    running = set(ST.items(m.get("kept_running")))  # an earlier outline's task works on these
    return [
        int(r["index"])
        for r, s in zip(rows, st, strict=False)
        if r.get("kind") == "lemma" and s["status"] == "open" and not s.get("attempts") and r.get("key") not in running
    ]


# ----------------------------------------------------------------------------- repair, almost done, assembly repair


def _repair_room(spec: Spec) -> int | None:
    """The next repair's depth, or None when `plan_repair`'s depth or per-leaf maximum is reached."""
    cfg = ST.scaffold_of(spec).plan_repair
    depth = int(spec.get("repair_depth") or 0)
    if depth >= cfg.depth or int(spec.get("repair_gens") or 0) >= cfg.max:
        return None
    return depth + 1


def repair_due(
    spec: Spec, m: Mapping[str, Any], st: list[Json], rest: RestStatus, led: Ledger, bad: list[int]
) -> Json | None:
    """The leaf's next outline repairs this one (`plan_repair`) when this outline has a step a model proved (the
    in-place task's file counts; a failed riskiest step with untried siblings too), there is room for a repair and its
    text is in the manifest: {"depth", "from_gen", "holes": the blocking steps, "false": those shown or said false}."""
    if not m.get("outline") or not bad:
        return None
    depth = _repair_room(spec)
    if depth is None:
        return None
    rows = ST.rows_of(m)
    if not (  # dispatch: ok (a test of the in-place status)
        any(ST.model_proved(led, r) for r in rows)
        or (m.get("inplace") and rest == "proved")
        or held_back(spec, m, st, rest)
    ):
        return None
    by = {int(r["index"]): (r, s) for r, s in zip(rows, st, strict=False)}
    false = [
        i
        for i in bad
        if (i in by and by[i][1].get("status") == "false")
        or (i in by and by[i][0].get("kind") == "lemma" and ST.said_false(led, by[i][0], True))
    ]
    return {"depth": depth, "from_gen": m["gen"], "holes": sorted(bad), "false": sorted(false)}


def almost_done(spec: Spec, m: Mapping[str, Any], st: list[Json], rest: RestStatus, led: Ledger) -> Json | None:
    """One more try of the failed step(s) instead of a new or repaired outline, when no step is false (shown or said),
    every failed step had one try, at most `almost_done.gaps` gaps are left (failed and open steps, plus what the
    in-place task left: `left` in its attempt), and the outline has at least as many other steps solved or held back
    as gaps left. The in-place retry starts from its last file (`seed_last`)."""
    gaps = ST.scaffold_of(spec).almost_done_gaps
    rows = ST.rows_of(m)
    lem = [(r, s) for r, s in zip(rows, st, strict=False) if r.get("kind") == "lemma"]
    if any(s["status"] == "false" for _, s in lem):
        return None
    failed = [(r, s) for r, s in lem if s["status"] == "failed"]
    held = held_back(spec, m, st, rest)
    open_ = [r for r, s in lem if s["status"] == "open" and int(r["index"]) not in held]
    if any(len(ST.items(s.get("failures"))) > 1 or ST.said_false(led, r, True) for r, s in failed):
        return None
    left = len(failed) + len(open_)
    rest_try = None
    inplace = int(m.get("inplace") or 0)
    if inplace and rest == "failed":  # dispatch: ok (a test of the in-place status)
        ra = ST.rest_attempts(led, m)
        if len(ra) != 1 or ra[0].get("outcome") == "disproved":
            return None
        last_left = ra[0].get("left")
        left += int(last_left) if isinstance(last_left, int) else inplace
        rest_try = len(led.attempts(A.rest_key(dict(m)))) + 1  # every try counts, a free retry too
    elif inplace and rest == "open":
        left += inplace
    rest_proved = rest == "proved"
    solved = sum(1 for _, s in lem if s["status"] == "proved") + (inplace if rest_proved else 0)
    if not (failed or rest_try) or left > gaps or solved + len(held) < max(1, left):
        return None
    out: Json = {
        "next": "retry" if failed else "rest",
        "holes": sorted(int(r["index"]) for r, _ in failed),
        "almost": True,
        "gaps_left": left,
    }
    if rest_try:
        out.update(rest_attempt=rest_try, attempt=rest_try)
    return out


def precheck_patch(spec: Spec, m: Mapping[str, Any], led: Ledger) -> Json | None:
    """v23 (`precheck_patch`): the accepted outline's open lemma steps the pre-check rated one of the declared verdicts
    go back to the outline as a patch round (a repair seeded with this outline, told each step's verdict and reason)
    before any step is sent out. None: no flagged open step, no `why` to send, no room for a repair, or this outline is
    itself a patch (one patch round per outline line)."""
    cfg = ST.scaffold_of(spec).precheck_patch
    if cfg is None or not m.get("outline"):
        return None
    rep = ST.obj(ST.obj(spec.get("v5")).get("repair"))
    if rep.get("precheck") or rep.get("split"):  # a patch, or the second try's arm A: no patch of it
        return None
    steps = ST.obj(ST.obj(m.get("precheck")).get("steps"))
    st = ST.statuses(led, spec, m)
    open_ = {
        int(r["index"])
        for r, s in zip(ST.rows_of(m), st, strict=False)
        if r.get("kind") == "lemma" and s.get("status") == "open"
    }
    flagged: dict[str, Json] = {}
    for i, v in steps.items():
        verdict, why = ST.obj(v).get("verdict"), str(ST.obj(v).get("why") or "").strip()
        if verdict in cfg.verdicts and int(i) in open_ and why:
            flagged[str(int(i))] = {"verdict": verdict, "why": why}
    if not flagged:
        return None
    depth = _repair_room(spec)
    if depth is None:
        return None
    holes = sorted(int(i) for i in flagged)
    return {
        "next": "reskeleton",
        "outcome": None,
        "holes": holes,
        "repair": {"depth": depth, "from_gen": m["gen"], "holes": holes, "false": [], "precheck": True},
        "precheck": flagged,
    }


def send_back(spec: Spec, m: Mapping[str, Any], index: int, said: object) -> Json | None:
    """The step the assembly repair said must change its statement, sent back alone as a repair outline; None when it
    is no lemma step or there is no room for a repair."""
    row = next((r for r in ST.rows_of(m) if r["index"] == index), None)
    if not row or row.get("kind") != "lemma" or not m.get("outline"):
        return None
    depth = _repair_room(spec)
    if depth is None:
        return None
    return {
        "next": "reskeleton",
        "outcome": None,
        "holes": [index],
        "repair": {"depth": depth, "from_gen": m["gen"], "holes": [index], "false": []},
        "restate": {"index": index, **({"said": said} if said else {})},
    }


def asm_repair_due(spec: Spec, m: Mapping[str, Any], st: list[Json], rest: RestStatus, led: Ledger) -> Json | None:
    """Every step is proved, and the assembly failed on Lean errors, or the in-place task ended `compile_error` with a
    last file that kept the lemma blocks and has no `sorry` outside them: a short glue-only task on the assembled file
    and Lean's errors, up to `asm_repair.tries` (free retries not counted). The newest repair asked for a step's
    statement to change (`restate`): that step goes back as a repair outline. None: no repair."""
    tries_max = ST.scaffold_of(spec).asm_repair.tries
    rows = ST.rows_of(m)
    lem = [s for r, s in zip(rows, st, strict=False) if r.get("kind") == "lemma"]
    if not all(s.get("status") == "proved" for s in lem):
        return None
    asm = led.assembly(str(m["trial"]), str(m["leaf"]), int(m["gen"])) if m.get("trial") and m.get("leaf") else None
    if asm:  # dispatch: ok (a test of the in-place status)
        if asm.get("outcome") != "assembly_failed" or asm.get("check_outcome") != "compile_error":
            return None
        if m.get("inplace") and rest != "proved":  # dispatch: ok (a test of the in-place status)
            return None
        frm = "assembly"
    elif m.get("inplace") and rest == "failed":
        ra = ST.by_time(ST.rest_attempts(led, m))
        last = ra[-1] if ra else {}
        blocks = [str(r["block"]) for r in rows if r.get("kind") == "lemma"]
        txt = last.get("last_text")
        if (
            last.get("outcome") != "compile_error"
            or not txt
            or not A.blocks_intact(str(m["base"]), str(txt), blocks)
            or A.holes_outside_blocks(str(txt), blocks)
        ):
            return None
        frm = "rest"
    else:
        return None
    every = ST.by_time(led.attempts(ST.asm_repair_key(m)))
    tries = [a for a in every if not a.get("free_retry")]
    if tries and tries[-1].get("restate") is not None:
        back = send_back(spec, m, int(tries[-1]["restate"]), tries[-1].get("said"))
        if back:
            return back
    if len(tries) >= tries_max:
        return None
    return {
        "next": "asm_repair",
        "outcome": None,
        "holes": [],
        "asm_repair": {"try": len(tries) + 1, "from": frm, "n": len(every) + 1},
    }


def adjust(spec: Spec, m: Mapping[str, Any], st: list[Json], rest: RestStatus, led: Ledger, d: Json) -> Json:
    """The decision adjusted (the module's step 1)."""
    if d["next"] == "assemble":
        return d
    if d["next"] == "done" and d.get("outcome") == "assembly_failed":
        b = asm_repair_due(spec, m, st, rest, led)
        return {**d, **b} if b else d
    if d["next"] == "reskeleton" or (d["next"] == "done" and d.get("outcome") == "holes_failed"):
        a = almost_done(spec, m, st, rest, led)
        if a:
            return {**a, "progress": d.get("progress")}
        b = asm_repair_due(spec, m, st, rest, led)
        if b:
            return {**d, **b}
        r = repair_due(spec, m, st, rest, led, ST.ints(d.get("holes")))
        if r:
            return {**d, "next": "reskeleton", "outcome": None, "repair": r}
        return d
    if d["next"] in ("wait", "retry"):
        holes = ST.ints(d.get("holes"))
        held = [i for i in held_now(spec, m, st, rest) if i not in holes]
        if held:
            return {**d, "next": "retry" if d["next"] == "retry" else "start", "holes": sorted(holes + held)}
    return d


def resume_deferred(spec: Spec, m: Mapping[str, Any], st: list[Json], led: Ledger, d: Json) -> Json:
    """A decision that waits, or retries failed steps, while some of the outline's steps never got a task (the reserve
    deferred them) and have none live: those steps start now too. Held-back steps, steps an earlier outline's task
    works on (`kept_running`) and steps with a live task stay as they are. Unchanged without a reserve view."""
    if d.get("next") not in ("wait", "retry") or B.free_min(spec, led, ST.ledger_leaf(spec)) is None:
        return d
    live = {str(ST.obj(r).get("id")) for r in ST.items(ST.obj(spec.get("reserve")).get("live"))}
    skel = ST.skel_id(spec, int(m["gen"]))
    rest = ST.rest_status(led, m)
    held = held_back(spec, m, st, rest)
    kept = set(ST.items(m.get("kept_running")))
    holes: list[int] = []
    for r, s in zip(ST.rows_of(m), st, strict=False):
        if r.get("kind") != "lemma" or s["status"] != "open" or s.get("attempts"):
            continue
        hid = ST.hole_task_id(skel, int(r["index"]))
        if int(r["index"]) in held or r.get("key") in kept or any(x == hid or x.startswith(hid + "-") for x in live):
            continue
        holes.append(int(r["index"]))
    in_place = bool(m.get("inplace") and rest == "open" and not any(x.startswith(f"{skel}-rest") for x in live))
    att = len(led.attempts(A.rest_key(dict(m)))) + 1 if in_place else 0
    flag: Json = {"v17_rest": att} if in_place else {}
    if d["next"] == "retry":
        if not holes and not in_place:
            return d
        return {**d, "holes": sorted(set(ST.ints(d.get("holes"))) | set(holes)), "deferred": sorted(holes), **flag}
    if holes:
        return {**d, "next": "start", "holes": sorted(holes), "deferred": sorted(holes), **flag}
    if in_place:
        return {**d, "next": "rest", "holes": [], "deferred": ["rest"], **({"rest_attempt": att} if att > 1 else {})}
    return d


# ----------------------------------------------------------------------------- the second try's A/B (v23)


def ab_coin(spec: Spec, key: str) -> Arm:
    """The second try's arm for a step: a coin seeded by the scaffold's `second_try.seed`, the trial, the leaf and the
    step's statement key, so the same step gets the same arm in every decision (and a replay)."""
    seed = ST.scaffold_of(spec).second_try.seed or ""
    h = hashlib.sha256(f"{seed}\0{spec['trial']}\0{ST.ledger_leaf(spec)}\0{key}".encode()).digest()
    return "A" if h[0] & 1 == 0 else "B"


def _scored(led: Ledger, row: Mapping[str, Any]) -> list[Json]:
    return [a for a in led.attempts(str(row["key"])) if not a.get("free_retry")]


def ab_due(spec: Spec, led: Ledger, row: Mapping[str, Any]) -> bool:
    """The step's next try is the second try the A/B replaces: one scored try that failed (not proved, not shown
    false, not a disproof attempt, not ended on a claim that the step is false), and no disproof attempt due (a refused
    try gets that first)."""
    if row.get("kind") != "lemma" or not row.get("key"):
        return False
    tries = _scored(led, row)
    if len(tries) != 1:
        return False
    a = tries[0]
    if a.get("outcome") in ("proved", "disproved") or a.get("mode") or a.get("claimed_false"):
        return False
    return TK.disproof_due(spec, led, row) is None


def _split_pending(spec: Spec, led: Ledger, rows: Mapping[int, Json], due: list[int]) -> bool:
    """An earlier decision of this outline sent a step to arm A and its repair has not ended yet: another step of
    the outline still waits for its second try and its coin says A (a repair outline has one id per outline, so a
    second repair would never be posted)."""
    return any(
        i not in due and not led.proof(str(r["key"])) and ab_due(spec, led, r) and ab_coin(spec, str(r["key"])) == "A"
        for i, r in rows.items()
        if r.get("kind") == "lemma" and r.get("key")
    )


def ab_split(spec: Spec, m: Mapping[str, Any], led: Ledger, d: Json) -> Json:
    """v23 (`second_try: ab`): a retry's steps whose next try is the second (`ab_due`) go by their coin: arm A, a short
    repair outline that cuts the step into smaller lemmas with its try's notes (one repair for every A step of the
    decision; the decision's other steps retry beside it, `also_retry`), or arm B, a fresh task seeded with its first
    try's last file and notes (`from`: that try's task). The other arm is `forced` when the coin's cannot run: A with
    no room for a repair or with another step's split repair still pending, B when the first try kept no file; with
    neither, the step gets a plain retry (`blank`). Both arms are capped at `second_try.minutes`
    (`tasks.next_tasks`, `tasks.reskeleton_task`). Each choice writes an `ab_arm` line."""
    sc = ST.scaffold_of(spec).second_try
    if sc.mode != "ab" or d.get("next") != "retry":
        return d
    rows = {int(r["index"]): r for r in ST.rows_of(m)}
    holes = ST.ints(d.get("holes"))
    due = [i for i in holes if i in rows and ab_due(spec, led, rows[i])]
    if not due:
        return d
    depth = _repair_room(spec) if m.get("outline") else None
    pending = _split_pending(spec, led, rows, due)
    why: Json = {"repair_room": depth is not None, "split_pending": pending}
    loss = ST.scaffold_of(spec).stop_loss
    if loss:  # v24: no re-cut before the leaf has progress in this trial (the first step's failure ends it)
        why["progress"] = trial_progress(spec, led)
    can_a = depth is not None and not pending and (not loss or bool(why.get("progress")))
    arms = _arms(spec, m, led, rows, due, can_a, why, prefer_b=loss)
    a_steps = [i for i in due if arms[str(i)]["arm"] == "A"]
    if not a_steps:
        return {**d, "ab": arms}
    assert depth is not None
    rest = [i for i in holes if i not in a_steps]
    return {
        **d,
        "next": "reskeleton",
        "outcome": None,
        "holes": sorted(a_steps),
        "repair": {"depth": depth, "from_gen": m["gen"], "holes": sorted(a_steps), "false": [], "split": a_steps},
        "ab": arms,
        **({"also_retry": rest} if rest else {}),
    }


def ab_start(spec: Spec, m: Mapping[str, Any], led: Ledger, holes: list[int]) -> Json:
    """v23 (`second_try: ab`): the arms of an accepted outline's first tasks on steps it kept whose next try is the
    second (`ab_due`): arm B when the first try kept a file (arm A is `forced` to B: the outline was just made), else
    a plain retry (`blank`). {} with nothing due."""
    if ST.scaffold_of(spec).second_try.mode != "ab":
        return {}
    rows = {int(r["index"]): r for r in ST.rows_of(m)}
    due = [i for i in holes if i in rows and ab_due(spec, led, rows[i])]
    return _arms(spec, m, led, rows, due, False, {"at": "outline_start"}) if due else {}


def _arms(
    spec: Spec,
    m: Mapping[str, Any],
    led: Ledger,
    rows: Mapping[int, Json],
    due: list[int],
    can_a: bool,
    why: Json,
    prefer_b: bool = False,
) -> Json:
    """Each due step's arm by its coin, or the other arm when the coin's cannot run (`forced`), or `blank`; one
    `ab_arm` line each. `prefer_b` (v24's `stop_loss`): no coin, arm B (the try's file continued) when the try kept
    a file, else arm A, else `blank` (which v24 never runs: `stop_loss`)."""
    sc = ST.scaffold_of(spec).second_try
    arms: Json = {}
    for i in due:
        coin: Arm = ab_coin(spec, str(rows[i]["key"]))
        first = _scored(led, rows[i])[0]
        can: dict[str, bool] = {"A": can_a, "B": bool(first.get("last_text"))}
        if prefer_b:
            arm = next((x for x in ("B", "A") if can[x]), "blank")
        else:
            arm = coin if can[coin] else next((x for x in ("B", "A") if can[x]), "blank")
        arms[str(i)] = {"arm": arm, "coin": coin, "forced": arm != coin, "from": first.get("task")}
        RL.write(
            led,
            spec,
            "ab_arm",
            hole=str(rows[i]["key"]),
            inputs={
                "gen": m["gen"],
                "index": i,
                "coin": coin,
                **why,
                "first_file": can["B"],
                "first_try": first.get("task"),
            },
            outcome={"arm": arm, "forced": arm != coin, "minutes": sc.minutes},
        )
    return arms


# ----------------------------------------------------------------------------- v24's stop-loss


def trial_progress(spec: Spec, led: Ledger) -> bool:
    """A step of the leaf proved by a task of this trial (any of its outlines; the in-place task too): an earlier
    trial's proof, the pre-pass or a reuse is no progress of this trial's."""
    trial = spec["trial"]
    for m in led.manifests(str(trial), ST.ledger_leaf(spec)):
        keys = [str(r["key"]) for r in ST.rows_of(m) if r.get("kind") == "lemma" and r.get("key")]
        if m.get("inplace") and m.get("base") and m.get("env"):
            keys.append(A.rest_key(dict(m)))
        for k in keys:
            if led.proof(k) and any(a.get("outcome") == "proved" and a.get("trial") == trial for a in led.attempts(k)):
                return True
    return False


def _stopped(d: Json, outcome: str) -> Json:
    kept = {k: v for k, v in d.items() if k not in STOP_DROPS}
    return {**kept, "next": "done", "outcome": outcome, "stopped": d["next"]}


def stop_loss(spec: Spec, led: Ledger, d: Json) -> Json:
    """v24 (`stop_loss`): new model work on a failed step only from something to continue (RULES.md, "Scaffold
    v24"). The decision becomes the leaf's end when
    - its first step run in this trial failed and nothing continues it (`first_step_failed`): no step proved by a task
      of this trial, and the decision is a repair outline or a retry with no file kept;
    - a step's second try would start from an empty file (`unseeded_retry`): its arm is `blank` and nothing else of
      the decision or of the leaf runs (with a live sibling the decision waits; the step gets no second try);
    - a new outline would be written from nothing (`unseeded_outline`): a new outline that is no repair.
    Unchanged before v24."""
    if not ST.scaffold_of(spec).stop_loss or d.get("next") not in ("reskeleton", "retry"):
        return d
    progress = trial_progress(spec, led)
    if d["next"] == "reskeleton":
        rep = ST.obj(d.get("repair"))
        if not rep:
            return _stopped(d, "unseeded_outline")
        return d if progress or rep.get("split") else _stopped(d, "first_step_failed")
    arms = ST.obj(d.get("ab"))
    blank = {int(i) for i, a in arms.items() if ST.obj(a).get("arm") == "blank"}
    if not blank:
        return d
    holes = [i for i in ST.ints(d.get("holes")) if i not in blank]
    if not progress:
        return _stopped(d, "first_step_failed")
    if holes or d.get("v17_rest") or d.get("rest_attempt"):
        return {**d, "holes": holes, "unseeded": sorted(blank)}
    rv = spec.get("reserve")
    if not isinstance(rv, dict) or ST.items(ST.obj(cast(object, rv)).get("live")):  # a sibling runs, or unknown
        return {**d, "next": "wait", "holes": [], "unseeded": sorted(blank)}
    return {**_stopped(d, "unseeded_retry"), "unseeded": sorted(blank)}


# ----------------------------------------------------------------------------- the budget gates


def budget_gate(spec: Spec, led: Ledger, leaf: str, d: Json) -> Json:
    """New model work on a failed step (a new or repair outline, a second or one more try) becomes the leaf's end,
    outcome `budget_spent`, when the lemma budget says so."""
    if not (d.get("next") in B.BUDGET_GATED or d.get("almost") or d.get("rest_attempt")):
        return d
    split = bool(ST.obj(d.get("repair")).get("split"))  # v23's arm A counts as a try, not as a new outline
    b = B.lemma_budget(spec, led, leaf, d["next"] == "reskeleton" and not split)
    if not b:
        return d
    kept = {k: v for k, v in d.items() if k not in STOP_DROPS}
    return {**kept, "next": "done", "outcome": "budget_spent", "budget": b, "stopped": d["next"]}


def gates(spec: Spec, m: Mapping[str, Any], led: Ledger, leaf: str, d: Json) -> Json:
    """The lemma budget, then the plan's case cap."""
    d = budget_gate(spec, led, leaf, d)
    c = B.case_cap_hit(spec, led, leaf, m, d)
    if c:
        kept = {k: v for k, v in d.items() if k not in (*STOP_DROPS, "asm_repair")}
        d = {**kept, "next": "done", "outcome": "case_cap", "cap": c, "stopped": d["next"]}
    return d


def keeps_running(d: Mapping[str, Any] | None) -> bool:
    """A cap or budget stopped a decision that kept the outline alive (a retry, the held steps' start, the in-place
    task; not a new outline): the outline's running tasks finish (only its queued ones are cancelled)."""
    x = ST.obj(d)
    return bool(
        x.get("next") == "done"
        and x.get("outcome") in ("case_cap", "budget_spent")
        and x.get("stopped") not in (None, "reskeleton")
    )


def outline_retry_stop(spec: Spec, led: Ledger) -> Json | None:
    """An outline task that wrote no accepted outline gets no new one when the lemma budget's hours or the case cap
    say so: {"outcome": "budget_spent" | "case_cap", "budget" | "cap": why}; None otherwise."""
    leaf = ST.ledger_leaf(spec)
    b = B.lemma_budget(spec, led, leaf, False)
    if b:
        return {"outcome": "budget_spent", "budget": b}
    c = B.case_cap_hit(spec, led, leaf, None, {"next": "reskeleton"})
    return {"outcome": "case_cap", "cap": c} if c else None


def refused_outline_stop(spec: Spec) -> Json | None:
    """v24 (`stop_loss`): an outline task that wrote no accepted outline gets no new one (it would start from
    nothing): {"outcome", "end": "unseeded_outline"}; None before v24. A gateway's lost outline still gets its free
    one (`after._skeleton_end`)."""
    if not ST.scaffold_of(spec).stop_loss:
        return None
    return {"outcome": "unseeded_outline", "end": "unseeded_outline"}


# ----------------------------------------------------------------------------- the decisions


def asm_retry(m: Mapping[str, Any], led: Ledger, asm: Mapping[str, Any] | None) -> bool:
    """A failed assembly runs again (up to ASM_TRIES) only when the text assembled now differs from the one that
    failed: the same check is never run twice on the same text."""
    if not asm or asm.get("outcome") != "assembly_failed" or int(asm.get("attempt") or 1) >= ST.ASM_TRIES:
        return False
    try:
        text = A.assembly_text(dict(m), led)
    except ValueError:
        return False
    return hashlib.sha256(text.encode()).hexdigest() != asm.get("text_sha256")


def advance(spec: Spec, led: Ledger, order: int, rec: TK.TaskRecord) -> tuple[Json | None, list[Json]]:
    """The leaf's decision from the ledger after a task, and the tasks it asks for (the module's docstring)."""
    leaf = ST.ledger_leaf(spec)
    ms = led.manifests(str(spec["trial"]), leaf)
    if not ms:
        return None, []
    m = ms[-1]
    sp = lineage(spec, m)
    gens = ST.limits(sp)[1]
    st = ST.statuses(led, sp, m)
    rest = ST.rest_status(led, m)
    asm = led.assembly(str(sp["trial"]), str(m["leaf"]), int(m["gen"]))
    d = ST.decide(m, st, rest, asm, gens, asm_retry(m, led, asm))
    d = adjust(sp, m, st, rest, led, d)
    d = resume_deferred(sp, m, st, led, d)
    d = ab_split(sp, m, led, d)
    d = stop_loss(sp, led, d)
    d = gates(sp, m, led, leaf, d)
    res = led.result(str(sp["trial"]), str(m["leaf"]))
    if res:
        return {**d, "next": "done", "outcome": res["outcome"], "by": res.get("task"), "gen": m["gen"]}, []
    tasks = TK.next_tasks(sp, m, d, led, order, rec) if ST.makes_tasks(ST.next_of(d)) else []
    also = ST.ints(d.get("also_retry")) if d["next"] == "reskeleton" else []
    if also:  # v23: the retry's other steps go on beside arm A's repair
        tasks += TK.next_tasks(sp, m, {"next": "retry", "holes": also, "ab": d.get("ab")}, led, order, rec)
    v17_rest = d.get("v17_rest")
    if v17_rest and d["next"] in ("start", "retry"):
        att = int(v17_rest) if not isinstance(v17_rest, bool) else 1
        tasks += TK.next_tasks(sp, m, {"next": "rest", **({"rest_attempt": att} if att > 1 else {})}, led, order, rec)
    return {**d, "gen": m["gen"]}, tasks


def first_tasks(
    spec: Spec,
    m: Mapping[str, Any],
    led: Ledger,
    order: int,
    rec: TK.TaskRecord,
    busy: Iterable[str] = (),
    capacity: Mapping[str, Any] | None = None,
) -> list[Json]:
    """After an accepted outline: one task per step not closed yet (try n+1 when the ledger has n failures of the same
    statement), the in-place task, or the assembly when every step is closed. The riskiest step runs alone first,
    unless `capacity` ({"free", "queued"}, or None when unknown) shows every first task would start at once: then the
    release travels in every child's spec (`riskiest_released`). `busy`: steps an earlier outline's task works on."""
    gens = ST.limits(spec)[1]
    leaf = ST.ledger_leaf(spec)
    st = ST.statuses(led, spec, m)
    rest = ST.rest_status(led, m)
    d = ST.decide(m, st, rest, None, gens)
    d = adjust(spec, m, st, rest, led, d)
    d = gates(spec, m, led, leaf, d)
    if d["next"] in ("reskeleton", "done", "assemble"):
        return TK.next_tasks(spec, m, d, led, order, rec)
    if B.case_cap_hit(spec, led, leaf, m, {"next": "start"}):
        return []
    if d.get("almost"):
        return TK.next_tasks(spec, m, d, led, order, rec)
    rows = ST.rows_of(m)
    keys = {int(r["index"]): r.get("key") for r in rows}
    open_ = [
        int(r["index"]) for r, s in zip(rows, st, strict=False) if r.get("kind") == "lemma" and s["status"] == "open"
    ]
    taken = set(busy)
    sp = cast(Spec, {k: v for k, v in spec.items() if k != "riskiest_released"})  # decided again for each outline
    first = first_now(sp, m, open_, rest)
    if first.get("held"):
        n_all = len([i for i in open_ if keys[i] not in taken]) + int(bool(m.get("inplace")))
        rel = spare_release(capacity, n_all)
        if rel:
            sp = cast(Spec, {**sp, "riskiest_released": rel})
            first = first_now(sp, m, open_, rest)
    holes = [i for i in ST.ints(first["holes"]) if keys[i] not in taken]
    if holes and m.get("inplace") and _beside(sp, m):
        RL.write(
            led,
            spec,
            "beside_inplace",
            inputs={"gen": m["gen"], "riskiest": "inplace", "holes": holes},
            outcome={"started": holes},
        )
    ab = ab_start(sp, m, led, holes)
    out = TK.next_tasks(sp, m, {"next": "start", "holes": holes, **({"ab": ab} if ab else {})}, led, order, rec)
    if m.get("inplace") and first["rest"]:
        out += TK.next_tasks(sp, m, {"next": "rest"}, led, order, rec)
    return out
