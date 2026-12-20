# SPDX-License-Identifier: Apache-2.0
"""The budget table: the model minutes and rounds each kind of task gets under a scaffold, at a trial's own settings.

A scaffold decides what a task's text says (the prompt snapshots show that) and what time and rounds it gets. This
table shows the second, made by the runtime's own code and nothing else: the poster's first outline (`post.plan`),
the outline-end and later decisions (`holes.decide`), the tasks they ask for (`holes.tasks`), the leaf's reserve
(`holes.budget.allot`, `clamp`), the rounds a task runs (`rounds.funded_plan`, `holes.budget.fit_rounds`), the
continuation (`steps.continuation_caps`) and the step box (`session.plan`, `steps.BOX_MIN`).

The leaf is invented: an outline of `STEPS` lemma steps, the second marked riskiest (or, for the in-place row, the
same steps beside in-place gaps). Each row is funded at a level of the leaf's free budget: the case cap's minutes not
yet spent (`FREE_LEVELS`, those the cap allows). A row says:

- `funded`: the minutes the reserve sets aside for the task (its `reserve_min`; its whole cap when there is no reserve);
- `r1`: round 1's minutes, the harness's wall cap for that round;
- `after r1`: the rounds the task may run after round 1 (fix rounds, or v24's continuation and when it runs);
- `box`: v24's step box and its extension (`-`: none);
- `usable`: the most minutes those rounds can use (an outline's step pre-check included);
- `idle`: minutes funded for rounds the task's round plan can never run (`funded - usable`).

Two invariants hold for every scaffold but the known bad one (`violations`): no idle minutes, and no in-round watch at
or past the round's wall cap (the box, and the first extension, must end inside round 1). RULES.md ("Release safety")
gives the reasons. `p2m-runtime budget-table` prints the table; `post --dry-run` prints it for the plan's scaffolds.
"""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, assert_never, cast

from prove2me_agent.runtime import rounds, scaffold, session, steps
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.prompts import Role
from prove2me_agent.runtime.spec import Caps

Json = dict[str, Any]

STEPS = 4  # the invented outline's lemma steps
RISKIEST = 1  # the step after the outline's `-- riskiest` line
FREE_LEVELS = (30, 60, 90, 110, 130, 140)  # the leaf's free minutes when a task is funded
STEP_MIN = 20  # the first try's model minutes, in the rows that follow one (the other steps, the second try)
TRIAL = "t1"
LEAF = "p2m-0b0d9e"
ALIAS = "B01"
ENV = "env"
STAMP = "2000-01-01T00:00:00Z"
LATER = "2000-01-01T01:00:00Z"

Task = Literal[
    "outline",
    "riskiest step",
    "continuation",
    "other step",
    "in-place",
    "in-place beside",
    "second try",
    "repair outline",
    "assembly repair",
    "assembly",
]


@dataclass(frozen=True, kw_only=True)
class Regime:
    """A trial's settings, as far as the budget reads them: the plan's round 1 and fix rounds, its hole limits, and
    the lane's case cap (None: no cap, so no reserve)."""

    caps: Json
    case_cap_gpu_h: float | None
    limits: Json = field(default_factory=lambda: cast(Json, {}))
    source: str = ""
    rubric_class: T.RubricClass | None = None  # the leaf's class (v26's rules hold for moderate-hard leaves only)

    def line(self) -> str:
        c = self.caps
        cap = (
            f"case cap {self.case_cap_gpu_h:g} GPU-h ({self.budget_min():g} min)"
            if self.case_cap_gpu_h
            else "no case cap"
        )
        lim = "".join(f", {k} {v}" for k, v in sorted(self.limits.items()))
        return (
            f"round 1 {c['steps']} steps/{c['minutes']} min, fix {c['fix_rounds']} x {c['fix_steps']} steps/"
            f"{c['fix_minutes']} min, {cap}{lim}" + (f" ({self.source})" if self.source else "")
        )

    def budget_min(self) -> float:
        return float(self.case_cap_gpu_h or 0) * 60


class TableError(ValueError):
    """Settings the table cannot be made from."""


CAP_KEYS = ("steps", "minutes", "fix_rounds", "fix_steps", "fix_minutes")
MH_LANE = "moderate_hard"  # the settings' lane whose leaves are moderate-hard


def regime_from_settings(doc: Mapping[str, Any], lane: str, source: str = "") -> Regime:
    """The regime of a trial settings file (p2m-trial/1 or the selection's p2m-selection/1): its plan's caps and the
    lane's case cap."""
    plan = ST.obj(doc.get("plan"))
    ln = ST.obj(ST.obj(doc.get("lanes")).get(lane))
    if not plan or not ln:
        raise TableError(f"settings: no plan or no lane {lane!r}")
    try:
        caps = {k: int(plan[k]) for k in CAP_KEYS}
    except (KeyError, TypeError, ValueError):
        raise TableError(f"settings: the plan needs {', '.join(CAP_KEYS)}") from None
    gpu_h = ln.get("case_cap_gpu_h")
    return Regime(
        caps=caps,
        case_cap_gpu_h=float(gpu_h) if gpu_h else None,
        source=source or f"lane {lane}",
        rubric_class=ST.MODERATE_HARD if lane == MH_LANE else None,
    )


def regime_of_block(
    caps: Mapping[str, Any],
    case_cap: Mapping[str, Any] | None,
    limits: Mapping[str, Any],
    classes: Mapping[str, str] | None = None,
) -> Regime:
    """The regime of a plan's block (`post.plan.Block`): its caps, its case cap, its hole limits, and its leaves'
    class when every leaf of the block is moderate-hard."""
    gpu_h = ST.obj(case_cap).get("gpu_h")
    mh = bool(classes) and set((classes or {}).values()) == {ST.MODERATE_HARD}
    return Regime(
        caps={k: int(caps[k]) for k in CAP_KEYS},
        case_cap_gpu_h=float(gpu_h) if gpu_h else None,
        limits=dict(limits),
        source="the plan",
        rubric_class=ST.MODERATE_HARD if mh else None,
    )


def plan_regimes(plan: Json) -> list[tuple[scaffold.Scaffold, Regime]]:
    """Each scaffold a plan runs with each regime its blocks give it (an A/B's other arm included), in the plan's
    order, each pair once (`post --dry-run` prints their tables)."""
    from prove2me_agent.runtime.post import plan as P  # the poster's module reads the gateway's (the harness)

    ps = P.plan_settings(plan)
    out: dict[str, tuple[scaffold.Scaffold, Regime]] = {}
    for i, b in enumerate(cast(list[Json], plan["blocks"])):
        arms: list[tuple[Json, P.PlanSettings]] = [(plan, ps)]
        blk = P.block_settings(plan, ps, i, b)
        if ps.ab is not None and P.ab_split(blk):
            arms.append(P.ab_settings(plan, ps, ps.ab))
        for p, s in arms:
            bk = P.block_settings(p, s, i, b)
            rg = regime_of_block(bk.caps, bk.case_cap, bk.limits, bk.classes)
            key = json.dumps([s.sc.scaffold, rg.caps, rg.case_cap_gpu_h, rg.limits, rg.rubric_class], sort_keys=True)
            out.setdefault(key, (s.sc, rg))
    return list(out.values())


# ----------------------------------------------------------------------------- one row


@dataclass(frozen=True, kw_only=True)
class Row:
    task: Task
    free: int | None  # the leaf's free minutes when the task is funded (None: no reserve)
    ext: int  # the extension's minutes past the case cap the task may draw on
    funded: int | None  # None: the reserve defers it
    r1: int
    after: str
    box: str
    usable: int
    idle: int
    box_min: float | None = None  # v24's box, when the task has one
    cont_min: int | None = None  # v24's continuation after a round 1 that used its whole cap, when it can run
    stop: str | None = None  # the decision ends the leaf instead (its outcome): no task
    rounds: int = 1  # the most rounds the task can run (round 1, its fix rounds or its continuation)

    def text(self) -> str:
        free = "-" if self.free is None else str(self.free)
        if self.stop is not None:
            return f"{self.task:<16}{free:>5}{self.ext:>5}  none: the leaf ends ({self.stop})"
        if self.funded is None:
            return f"{self.task:<16}{free:>5}{self.ext:>5}  deferred: the reserve gives it less than a task's minimum"
        return (
            f"{self.task:<16}{free:>5}{self.ext:>5}{self.funded:>7}{self.r1:>5}  {self.after:<38}{self.box:<10}"
            f"{self.usable:>6}{self.idle:>5}"
        )


HEAD = f"{'task':<16}{'free':>5}{'ext':>5}{'funded':>7}{'r1':>5}  {'after r1':<38}{'box':<10}{'usable':>6}{'idle':>5}"


def _role(spec: Mapping[str, Any]) -> Role:
    role = cast(T.SpecRole, ST.obj(spec.get("v5")).get("role"))
    match role:
        case "skeleton":
            return "outline"
        case "hole" | "rest":
            return role
        case "asm":
            raise TableError("an assembly runs no model")
        case _:
            assert_never(role)


def _caps(spec: Mapping[str, Any]) -> Caps:
    c = ST.obj(spec.get("caps"))
    return Caps(
        steps=int(c["steps"]),
        minutes=int(c["minutes"]),
        fix_rounds=int(c["fix_rounds"]),
        fix_steps=int(c["fix_steps"]),
        fix_minutes=int(c["fix_minutes"]),
    )


def row_of(sc: scaffold.Scaffold, task: Task, spec: Json, free: int | None, ext: float) -> Row:
    """A funded task's row, from its spec as the runtime would run it."""
    role = _role(spec)
    caps = _caps(spec)
    reserve = spec.get("reserve_min")  # optional by design: only a funded task has a reserve
    sp = cast(T.ModelSpec, spec)
    rp = rounds.funded_plan(sc, caps, role, reserve)
    funded = int(reserve) if isinstance(reserve, int | float) else math.floor(B.full_cap_min(sp))
    pre = B.precheck_min(sp)
    cont: int | None = None
    usable: int | None = None
    if rp.continuation:
        full, floor_min = B.full_cap_min(sp), float(sc.reserve_min_task_min)

        def cont_after(used: int) -> int:  # the continuation's minutes after round 1 used `used` (0: none)
            cc = steps.continuation_caps(full, float(used), caps.steps, caps.minutes, floor_min)
            return cc.minutes if cc is not None else 0

        cont = cont_after(caps.minutes) or None
        # the most the task can use: round 1 may end early with a compiling file, and the continuation gets what is
        # left then (`steps.continuation_caps` with round 1's minutes used, not its cap)
        best = max(range(caps.minutes + 1), key=lambda u: (u + cont_after(u), u))
        usable = best + cont_after(best)
        if cont is not None:
            after = f"cont {cont} min if r1 compiles w/ sorry"
        elif cont_after(best):
            after = f"cont {cont_after(best)} min if r1 ends by {best} min"
        else:
            after = "no continuation: no room"
        later = cont or 0
    elif rp.fix_rounds:
        extra = "" if rp.base is None or rp.base >= rp.fix_rounds else f" ({rp.fix_rounds - rp.base} if falling)"
        after = f"{rp.fix_rounds} fix x {rp.fix_minutes} min{extra}"
        later = rp.fix_rounds * rp.fix_minutes
    else:
        after = "-"
        later = 0
    if pre:
        after += f" + pre-check {pre:g}"
    plan = session.plan(sc, role=role, slug="Budget", claim_exit=True, seed_text=None, thinking_budget=None)
    box_min = float(steps.BOX_MIN) if plan.step.box else None
    box = f"{steps.BOX_MIN}+{steps.EXTEND_MIN}" if box_min is not None else "-"
    usable = (usable if usable is not None else caps.minutes + later) + math.floor(pre)
    most = 1 + ((1 if usable > caps.minutes + math.floor(pre) else 0) if rp.continuation else rp.fix_rounds)
    return Row(
        task=task,
        free=free,
        ext=math.floor(ext),
        funded=funded,
        r1=caps.minutes,
        after=after,
        box=box,
        usable=usable,
        idle=max(0, funded - usable),
        box_min=box_min,
        cont_min=cont,
        rounds=most,
    )


def continuation_row(r: Row) -> Row | None:
    """v24: the riskiest step's continuation as a row of its own, after round 1 used its whole cap."""
    if r.cont_min is None or r.funded is None:
        return None
    return Row(
        task="continuation",
        free=r.free,
        ext=r.ext,
        funded=r.funded - r.r1,
        r1=r.cont_min,
        after="only if r1 compiles with sorry",
        box="-",
        usable=r.cont_min,
        idle=0,
    )


# ----------------------------------------------------------------------------- the invented leaf


def _sig(i: int) -> str:
    return f"(n : ℕ) : n * {i + 1} = {i + 1} * n" + " ∧ True" * i  # each step's statement a little longer


def _outline() -> tuple[str, list[int]]:
    """The outline's text and each step's line."""
    lines = ["import Mathlib", ""]
    at: list[int] = []
    for i in range(STEPS):
        if i == RISKIEST:
            lines.append("-- riskiest")
        lines += [f"theorem s{i + 1} {_sig(i)} := by", "  sorry", ""]
        at.append(len(lines) - 2)
    lines += ["theorem solution : True := by", "  trivial"]
    return "\n".join(lines) + "\n", at


def _key(i: int | str) -> str:
    return hashlib.sha256(f"budget-table\0{i}".encode()).hexdigest()


def manifest(inplace: bool = False, lemmas: int = STEPS) -> Json:
    """The invented outline's manifest: its first `lemmas` lemma steps, and in-place gaps when `inplace`."""
    text, at = _outline()
    rows: list[Json] = []
    for i in range(lemmas):
        hole: Json = {"drop": [], "sig": _sig(i), "sig_key": f"sig{i}", "key": _key(i)}
        rows.append(
            {
                "index": i,
                "kind": "lemma",
                "status": "open",
                "key": _key(i),
                "sig": _sig(i),
                "goal": f"⊢ {_sig(i)}",
                "block": f"B0{i + 1}",
                "line": at[i],
                "leaf": {"hole": hole, "extra_defs": {}},
            }
        )
    return {
        "v": 1,
        "trial": TRIAL,
        "leaf": ALIAS,
        "task": f"{TRIAL}-{LEAF}-s1",
        "gen": 1,
        "env": ENV,
        "slug": "Budget",
        "outline": text,
        "base": text,
        "holes": rows,
        "n": lemmas,
        "lemmas": lemmas,
        "inplace": 1 if inplace else 0,
        "at": STAMP,
        "spec": {},
    }


def record(spec: Json, tid: str, title: str, order: int, role: ST.SpecRole, **_: Any) -> Json:
    """The gateway record as the budget reads it (`holes.tasks.TaskRecord`)."""
    return {"id": tid, "title": title, "order": order, "role": role, "spec": spec}


def first_outline(sc: scaffold.Scaffold, rg: Regime) -> Json:
    """The leaf's first (outline) task's spec as the poster makes it (`post.plan.leaf_spec`)."""
    from prove2me_agent.runtime.post import plan as P  # the poster's module reads the gateway's (the harness)

    plan: Json = {
        "trial": TRIAL,
        "scaffold": sc.scaffold,
        **rg.caps,
        **rg.limits,
        "pins": {"statement_index": sc.post.statement_index},
        "blocks": [],
    }
    if rg.case_cap_gpu_h:
        plan["case_cap"] = {"gpu_h": rg.case_cap_gpu_h}
    ps = P.plan_settings(plan)
    blk = P.block_settings(plan, ps, 0, {"group": "budget", "selection": "2000-01-01", "leaves": [ALIAS]})
    lf: Json = {"id": ALIAS, "group": "open", "theorem_name": "Budget.table"}
    tid = P.outline_task(TRIAL, LEAF)
    spec = {**P.leaf_spec(ps, blk, lf, LEAF, tid, allow_pii=False, isolate=False), "task": tid, "date": "2000-01-01"}
    return {**spec, "rubric_class": rg.rubric_class} if rg.rubric_class else spec


Shape = Literal["steps", "in-place", "beside"]


def spent(sc: scaffold.Scaffold, minutes: float) -> Json:
    """A record's spend of `minutes` of the leaf's budget: its model minutes, and under v28 its tokens at the anchor
    (`metered_tokens`, what the budget reads), so the table funds a v28 leaf through its token reading."""
    u = sc.budget_unit
    return {"model_min": float(minutes), **({"metered_tokens": round(minutes * u.tokens_per_min)} if u else {})}


def unit_line(sc: scaffold.Scaffold, rg: Regime) -> str | None:
    """v28: what the table's minutes are (`budget_unit`): budget-minutes of completion tokens, the case cap in tokens,
    and the time backstop on a round and on the leaf; None for a scaffold whose minutes are model minutes."""
    u = sc.budget_unit
    if u is None:
        return None
    b = u.time_backstop
    cap, leaf = "", ""
    if rg.case_cap_gpu_h:
        x = sc.extension
        ext = x.total_gpu_h if x is not None and x.total_gpu_h > rg.case_cap_gpu_h else 0
        cap = f" (the case cap {rg.case_cap_gpu_h:g} GPU-h: {round(rg.budget_min() * u.tokens_per_min):,} tokens)"
        leaf = f" and the leaf at {b * rg.case_cap_gpu_h:g} GPU-h" + (
            f" ({b * ext:g} with the extension)" if ext else ""
        )
    return (
        f"unit: a minute below is a budget-minute of {u.tokens_per_min:,} completion tokens{cap}; time backstop: the "
        f"model's own time ends a round at {b} x its minutes{leaf}"
    )


@dataclass
class World:
    """A leaf's ledger at one free-budget level: the outline accepted, `spent` minutes of the cap used."""

    sc: scaffold.Scaffold
    rg: Regime
    spec: Json
    led: Ledger
    m: Json

    @classmethod
    def make(cls, sc: scaffold.Scaffold, rg: Regime, root: Path, shape: Shape) -> World:
        led = Ledger(DirStore(root), ENV)
        match shape:
            case "steps":
                m = manifest()
            case "in-place":
                m = manifest(inplace=True, lemmas=0)
            case "beside":
                m = manifest(inplace=True)
            case _:
                assert_never(shape)
        led.put_manifest(TRIAL, LEAF, 1, m)
        reserve: Json = {"live": [], "reserved_min": 0.0}
        spec: Json = {**first_outline(sc, rg), "reserve": reserve}
        return cls(sc=sc, rg=rg, spec=spec, led=led, m=m)

    def spend(self, minutes: float) -> None:
        """The outline's own run: `minutes` of the leaf's budget."""
        tid = str(self.spec["task"])
        rec: Json = {"task": tid, "gen": 1, "trial": TRIAL, "leaf": ALIAS, "outcome": "outline", "accepted": True}
        self.led.put_outline_run(TRIAL, LEAF, tid, {**rec, **spent(self.sc, minutes), "at": STAMP})

    def attempt(self, i: int, outcome: str, minutes: float) -> Json:
        """Step i's first try, `outcome` (proved: its proof in the ledger; else a failure that kept its file)."""
        r = ST.rows_of(self.m)[i]
        tid = ST.hole_task_id(ST.skel_id(cast(T.Spec, self.spec), 1), i)
        rec: Json = {"task": tid, "trial": TRIAL, "leaf": ALIAS, "gen": 1, "attempt": 1, "outcome": outcome}
        rec.update(**spent(self.sc, minutes), at=LATER)
        if outcome == "proved":
            self.led.put_proof(str(r["key"]), {"text": "p", "task": tid})
        else:
            rec.update(failure=outcome, last_text=f"theorem s{i + 1} {_sig(i)} := by\n  sorry\n")
        self.led.add_attempt(str(r["key"]), tid, rec)
        return {**self.spec, "task": tid, "v5": {"role": "hole", "task": tid, "gen": 1, "index": i, "key": r["key"]}}

    def fund(self, spec: Json, tasks: list[Json]) -> list[tuple[Json, Json | None]]:
        """Each task with its funded spec (None: deferred), as `allot` funds them in the decision's order."""
        out, rec = B.allot(cast(T.Spec, spec), tasks, self.led, LEAF, lambda s: None)
        funded = {str(t["id"]): cast(Json, t["spec"]) for t in out}
        if not rec:  # no reserve: every task as it was made
            return [(t, cast(Json, t["spec"])) for t in tasks]
        return [(t, funded.get(str(t["id"]))) for t in tasks]

    def ext(self, spec: Json) -> float:
        e = B.extension(cast(T.Spec, spec), self.led, LEAF)
        return float(e["min"]) if e else 0.0


def _row(w: World, task: Task, spec: Json, t: Json, funded: Json | None, free: int | None) -> Row:
    ext = w.ext(spec) if B.task_on_extension(t) else 0.0
    if funded is None:
        return Row(task=task, free=free, ext=math.floor(ext), funded=None, r1=0, after="", box="", usable=0, idle=0)
    return row_of(w.sc, task, funded, free, ext)


def _pick(pairs: list[tuple[Json, Json | None]], role: ST.SpecRole) -> tuple[Json, Json | None]:
    for t, f in pairs:
        if ST.obj(ST.obj(t.get("spec")).get("v5")).get("role") == role:
            return t, f
    raise TableError(f"the decision made no {role} task")


Scenario = Callable[[World, int | None], list[Row]]


def _spent(w: World, free: int | None, used: float) -> bool:
    """The outline's run, so that `free` minutes of the cap are left after `used` minutes of later tasks; False when
    that cannot be (the cap is smaller)."""
    if free is None:
        w.spend(10)
        return True
    left = w.rg.budget_min() - free - used
    if left < 0:
        return False
    w.spend(left)
    return True


def _riskiest(w: World, free: int | None) -> list[Row]:
    if not _spent(w, free, 0):
        return []
    tasks = D.first_tasks(cast(T.Spec, w.spec), w.m, w.led, 1, record)
    t, f = _pick(w.fund(w.spec, tasks), "hole")
    r = _row(w, "riskiest step", w.spec, t, f, free)
    c = continuation_row(r)
    return [r, c] if c else [r]


def _other(w: World, free: int | None) -> list[Row]:
    if not _spent(w, free, STEP_MIN):
        return []
    sp = w.attempt(RISKIEST, "proved", STEP_MIN)
    _d, tasks = D.advance(cast(T.Spec, sp), w.led, 1, record)
    t, f = _pick(w.fund(sp, tasks), "hole")
    return [_row(w, "other step", sp, t, f, free)]


def _inplace(w: World, free: int | None) -> list[Row]:
    if not _spent(w, free, 0):
        return []
    tasks = D.first_tasks(cast(T.Spec, w.spec), w.m, w.led, 1, record)
    t, f = _pick(w.fund(w.spec, tasks), "rest")
    return [_row(w, "in-place beside" if w.m["lemmas"] else "in-place", w.spec, t, f, free)]


def _stopped(task: Task, free: int | None, d: Mapping[str, Any] | None) -> list[Row]:
    """The decision ends the leaf: a row that says so (no decision at all: no row)."""
    if not d or d.get("next") != "done":
        return []
    return [Row(task=task, free=free, ext=0, funded=None, r1=0, after="", box="", usable=0, idle=0, stop=d["outcome"])]


def _second(w: World, free: int | None) -> list[Row]:
    if not _spent(w, free, STEP_MIN):
        return []
    sp = w.attempt(RISKIEST, "compile_error", STEP_MIN)
    d, tasks = D.advance(cast(T.Spec, sp), w.led, 1, record)
    pairs = w.fund(sp, tasks)
    if not pairs:
        return _stopped("second try", free, d)
    t, f = pairs[0]
    return [_row(w, "second try", sp, t, f, free)]


def _repair(w: World, free: int | None) -> list[Row]:
    """A repair outline after the riskiest step failed with nothing proved, through the gates the leaf's decision
    passes (v26's first-step rule, `decide.stop_loss`, the lemma budget, the case cap): the table never funds a
    repair the runtime stops."""
    if not _spent(w, free, STEP_MIN):
        return []
    sp = w.attempt(RISKIEST, "compile_error", STEP_MIN)
    rep: Json = {"depth": 1, "from_gen": 1, "holes": [RISKIEST], "false": []}
    d: Json = {"next": "reskeleton", "holes": [RISKIEST], "repair": rep}
    lin = D.lineage(cast(T.Spec, sp), w.m)
    d = D.first_step_rule(lin, w.m, ST.statuses(w.led, lin, w.m), w.led, d)
    d = D.gates(lin, w.m, w.led, LEAF, D.stop_loss(lin, w.led, d))
    if d.get("next") != "reskeleton":
        return _stopped("repair outline", free, d)
    t = TK.reskeleton_task(lin, w.m, d, w.led, 1, record)
    ((t, f),) = w.fund(sp, [t])
    return [_row(w, "repair outline", sp, t, f, free)]


def _asm_repair(w: World, free: int | None) -> list[Row]:
    if not _spent(w, free, 0):
        return []
    skel = ST.skel_id(cast(T.Spec, w.spec), 1)
    t = TK.asm_repair_task(cast(T.Spec, w.spec), w.m, {"try": 1, "from": "x", "n": 1}, w.led, skel, 1, record)
    ((t, f),) = w.fund(w.spec, [t])
    return [_row(w, "assembly repair", w.spec, t, f, free)]


# each scenario with the outline it starts from: lemma steps, in-place gaps only, or in-place gaps beside the steps
SCENARIOS: tuple[tuple[Scenario, Shape], ...] = (
    (_riskiest, "steps"),
    (_other, "steps"),
    (_inplace, "in-place"),
    (_inplace, "beside"),
    (_second, "steps"),
    (_repair, "steps"),
    (_asm_repair, "steps"),
)


def rows(sc: scaffold.Scaffold, rg: Regime) -> list[Row]:
    """The table's rows: the first outline, then each task at each free level, then the assembly."""
    first = first_outline(sc, rg)
    out = [row_of(sc, "outline", first, math.floor(rg.budget_min()) if rg.case_cap_gpu_h else None, 0.0)]
    levels: list[int | None] = [x for x in FREE_LEVELS if x <= rg.budget_min()] if rg.case_cap_gpu_h else [None]
    for scenario, shape in SCENARIOS:
        for free in levels:
            with tempfile.TemporaryDirectory() as td:
                out += scenario(World.make(sc, rg, Path(td), shape), free)
    out.append(Row(task="assembly", free=None, ext=0, funded=0, r1=0, after="no model", box="-", usable=0, idle=0))
    return out


# ----------------------------------------------------------------------------- the invariants


def violations(rs: list[Row]) -> list[str]:
    """What the table breaks: minutes funded for rounds the round plan never runs (`idle`), and an in-round watch at
    or past its round's wall cap (v24's box at round 1's minutes or more, or a box whose first extension does not fit
    in round 1)."""
    out: list[str] = []
    for r in rs:
        at = f"{r.task} at free {r.free if r.free is not None else '-'}"
        if r.stop is not None:
            continue
        if r.idle > 0:
            out.append(f"{at}: {r.idle} of {r.funded} funded minutes are for rounds the task never runs")
        if r.box_min is not None and r.funded is not None:
            if r.box_min >= r.r1:
                out.append(f"{at}: the box ({r.box_min:g} min) is at or past round 1's wall cap ({r.r1} min)")
            elif r.box_min + steps.EXTEND_MIN > r.r1:
                out.append(
                    f"{at}: the box's extension ({r.box_min:g}+{steps.EXTEND_MIN} min) ends past round 1's wall cap "
                    f"({r.r1} min)"
                )
    return out


def render(sc: scaffold.Scaffold, rg: Regime) -> str:
    """The scaffold's table as text: a header, the rows, the invariants' verdict."""
    rs = rows(sc, rg)
    bad = violations(rs)
    lines = [
        f"budget table: scaffold {sc.scaffold}",
        f"settings: {rg.line()}",
        *([u] if (u := unit_line(sc, rg)) else []),
        (
            f"leaf: an outline of {STEPS} lemma steps, step {RISKIEST + 1} riskiest; a first try takes {STEP_MIN} min "
            "where a row follows one"
        ),
        "",
        HEAD,
        *(r.text() for r in rs),
        "",
        "invariants: " + ("ok" if not bad else f"{len(bad)} broken"),
        *(f"  {x}" for x in bad),
    ]
    return "\n".join(lines) + "\n"


def summary(rs: list[Row]) -> dict[str, Json]:
    """Each row's numbers by `<task> @ <free>`, for a delta between two scaffolds."""
    return {
        f"{r.task} @ {r.free if r.free is not None else '-'}": {
            "funded": r.funded,
            "r1": r.r1,
            "after": r.after,
            "box": r.box,
            "usable": r.usable,
            "idle": r.idle,
            "ext": r.ext,
            "stop": r.stop,
        }
        for r in rs
    }


def delta(a: scaffold.Scaffold, b: scaffold.Scaffold, rg: Regime) -> list[str]:
    """Where `b`'s table differs from `a`'s, one line per number: `<row>: <field> <a's> -> <b's>`."""
    sa, sb = summary(rows(a, rg)), summary(rows(b, rg))
    out: list[str] = []
    for k in sorted(set(sa) | set(sb), key=lambda x: (x not in sa, x)):
        ra, rb = sa.get(k), sb.get(k)
        if ra is None or rb is None:
            out.append(f"{k}: {'added' if ra is None else 'gone'}")
            continue
        out += [f"{k}: {f} {ra[f]} -> {rb[f]}" for f in ra if ra[f] != rb[f]]
    return out


def first_try_delta(a: scaffold.Scaffold, b: scaffold.Scaffold, rg: Regime) -> list[str]:
    """`delta` for the first tries only (round 1's minutes and the minutes funded of the outline, the riskiest step,
    the other steps and the in-place task)."""
    first = ("outline @", "riskiest step @", "other step @", "in-place @")
    return [x for x in delta(a, b, rg) if x.startswith(first) and (": r1 " in x or ": funded " in x)]


def dumps(rs: list[Row]) -> str:
    return json.dumps(summary(rs), indent=1, ensure_ascii=False)
