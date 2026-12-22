# SPDX-License-Identifier: Apache-2.0
"""The scaffold simulator: a scaffold's expected proofs and GPU-h on moderate-hard leaves, from its own decision and
budget code and the outcome model (`outcome.py`), with no model call and no GPU.

A leaf is run as the runtime runs it. Its first outline task comes from the poster (`budget_table.first_outline`,
`post.plan.leaf_spec`); each task's rounds follow the task's round plan (`rounds.funded_plan`) and end where the
runtime's fix-round rule ends them (`rounds.feedback`, which reads the round's files as the worker writes them), and
v24's step box and continuation run as `steps` sets them; each task's end goes through the holes' own stage
(`holes.after.after_run`, `after.assemble`: the attempt records, the leaf's decision with every scaffold rule and gate,
the reserve's funding, the tasks it creates and cancels) against an in-memory gateway and ledger. Only what a model
would do is drawn from the outcome model: whether a round proves, how a failed one ended, the minutes it used, how an
accepted outline is cut into steps. The leaf's GPU-h are its tasks' model minutes, as the trial records count them.

`run` simulates `leaves` leaves (half new to the lane, half retried, as the moderate-hard lane is drawn) under each
of `draws` posterior draws of the model, every scaffold under the same draws and the same random numbers per leaf
(common random numbers), so two scaffolds differ only where their code makes them differ. `gate` compares a
scaffold with its predecessor (`data/simulate.json`) on proofs per GPU-h and on proofs per leaf: it fails when the
posterior probability of a drop of `margin` or more is above `prob` on either (RULES.md, "Release safety").

What the simulator cannot see: the words a model reads (a prompt change, v24's budget-exit message), a model change,
the step pre-check and its patch round, in-place tasks, resumed or adopted outlines (every leaf starts from nothing),
queue order, waits and preemptions (so v25's `depth_first` and `resume` run as v23 here). A change of those needs a
trial (or a bench) to measure it.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import shutil
import tempfile
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Literal, assert_never, cast

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import meter as M
from prove2me_agent.runtime import outcome as O
from prove2me_agent.runtime import rounds, scaffold, steps
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.ledger import Ledger
from prove2me_agent.runtime.prompts import Role
from prove2me_agent.runtime.spec import Caps

Json = dict[str, Any]
ENV = BT.ENV
DATE = "2000-01-01"
SLUG = "Sim"
MAX_TASKS = 80  # a leaf's tasks at most (a guard: the runtime's own limits end a leaf long before)
TIME_CAP_FRAC = 0.98  # a failed round that used this share of its minutes ran into its cap
LEVEL = 4  # the errors or `sorry`s a failed round 1 leaves (each fix round that makes progress takes one off)
SORRY_ERRORS = 2  # Lean's errors beside the `sorry`s of a `sorry_errors` round
Metric = Literal["proofs_per_gpu_h", "proofs_per_leaf"]
METRICS: tuple[Metric, ...] = ("proofs_per_gpu_h", "proofs_per_leaf")


class SimError(RuntimeError):
    """The runtime's code did something the simulator cannot follow (a role it does not run, a leaf without end)."""


# ----------------------------------------------------------------------------- the in-memory gateway and ledger


class MemStore:
    """The ledger's store as a dict (`ledger.Store`)."""

    def __init__(self) -> None:
        self.d: dict[str, bytes] = {}

    def get(self, key: str) -> bytes:
        return self.d[key]

    def get_or_none(self, key: str) -> bytes | None:
        return self.d.get(key)

    def put(self, key: str, data: bytes) -> None:
        self.d[key] = data

    def put_new(self, key: str, data: bytes) -> bool:
        if key in self.d:
            return False
        self.d[key] = data
        return True

    def list(self, prefix: str) -> list[str]:
        return sorted(k for k in self.d if k.startswith(prefix))


class Gateway:
    """The leaf's tasks on an in-memory queue (`holes.budget.Queue`): created, claimed in order, cancelled."""

    def __init__(self) -> None:
        self.tasks: dict[str, Json] = {}
        self.seq = 0

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
        rows = [t for t in self.tasks.values() if not state or t["state"] == state]
        return 200, {"tasks": [dict(t) for t in rows]}

    def get(self, task: str) -> tuple[int, Any]:
        t = self.tasks.get(task)
        return (200, {"task": dict(t)}) if t else (404, {})

    def create(self, task: Json) -> tuple[int, Any]:
        tid = str(task["id"])
        if tid in self.tasks:
            return 200, {}
        self.seq += 1
        self.tasks[tid] = {**task, "state": "queued", "seq": self.seq}
        return 201, {}

    def call(self, method: str, path: str = "", body: Json | None = None) -> tuple[int, Any]:
        if method == "POST" and path.endswith("/cancel"):
            return self.cancel(path[len("/tasks/") : -len("/cancel")])
        return 404, {}

    def cancel(self, task: str, reason: str = "") -> tuple[int, Any]:
        t = self.tasks.get(task)
        if not t or t["state"] not in ("queued", "leased"):
            return 409, {}
        t["state"] = "cancelled"
        return 200, {}

    @staticmethod
    def _t(task: str) -> str:
        return f"/tasks/{task}"

    def next(self) -> Json | None:
        """The next task to run: the oldest queued one (the leaf's tasks are claimed in the order they were made)."""
        q = [t for t in self.tasks.values() if t["state"] == "queued"]
        return min(q, key=lambda t: (int(t.get("order") or 0), int(t["seq"]))) if q else None


def record(spec: Json, tid: str, title: str, order: int, role: ST.SpecRole, **rel: Any) -> Json:
    """The gateway record of a task the holes create (`holes.tasks.TaskRecord`)."""
    return {"id": tid, "title": title, "order": order, "role": role, "spec": spec, **rel}


class Clock:
    """The ledger's stamps (`extract.now`): one second later at each read, so the records keep their order."""

    def __init__(self) -> None:
        self.t = 946684800  # 2000-01-01

    def __call__(self) -> str:
        self.t += 1
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.t))


@contextmanager
def stamped() -> Generator[Clock]:
    """The holes' clock replaced by the simulation's while it runs (as the replay oracle does)."""
    real = E.now
    c = Clock()
    E.now = c
    try:
        yield c
    finally:
        E.now = real


class Host:
    """The round host as `rounds.feedback` reads it: Lean's errors in a round's check log (one `error` line each)."""

    def error_count(self, log: str) -> int:
        return sum(1 for ln in log.splitlines() if ln.startswith("error"))

    def lean_errors(self, log: str, neg: bool) -> list[str]:
        return [ln for ln in log.splitlines() if ln.startswith("error")]

    def classify(self, raw: Path, rm: Json, outcome: str) -> Json:
        raise SimError("not read by feedback")

    def behaviour(self, raw: Path, rm: Json, n: int) -> Json:
        raise SimError("not read by feedback")

    def scan_lines(self, text: str) -> Json:
        raise SimError("not read by feedback")

    def env_check_error(self, check: Json) -> bool:
        return False

    def model_s_from(self, raw: Path, rm: Json, start: int) -> float:
        raise SimError("not read by feedback")

    def now(self) -> float:
        return 0.0


def _proved_check(lf: Json, text: str, out: Path, timeout: int | None = None, cpu_s: int | None = None) -> Json:
    """Our full check of an assembly: every step's proof is checked already, so the assembly proves (the records
    show assemblies of proved steps failing too rarely to model)."""
    out.mkdir(parents=True, exist_ok=True)
    return {"outcome": "proved", "axioms": [], "same_expr": True}


def _no_lean(*_: Any, **__: Any) -> Json:
    raise SimError("the simulator runs no Lean but the assembly's check")


OPS = E.Ops(build=_no_lean, verify=_no_lean, check=_proved_check, skeleton=lambda lf: None, try_build=_no_lean)


# ----------------------------------------------------------------------------- an outline as the extraction makes it


def _key(leaf: int, gen: int, i: int) -> str:
    return hashlib.sha256(f"simulate\0{leaf}\0{gen}\0{i}".encode()).hexdigest()


def _sig(key: str) -> str:
    return "(n : ℕ) : n = n"  # one statement text for every step: the keys tell them apart


def outline_doc(spec: Json, gen: int, rows: Sequence[tuple[str, bool]], riskiest: int | None) -> tuple[str, Json]:
    """An accepted outline's text and its manifest (the outline round's extraction): one lemma step per `rows` entry
    (its key, and whether a step is kept from the outline before), each in its own block, `-- riskiest` before step
    `riskiest`."""
    head = ["import Mathlib"]
    text_lines = list(head)
    base_lines = list(head)
    out_rows: list[Json] = []
    for i, (key, _kept) in enumerate(rows):
        block = f"B{i + 1:02d}"
        if riskiest == i:
            text_lines.append("-- riskiest")
        text_lines += [f"theorem s{i + 1} {_sig(key)} := by", "  sorry"]
        base_lines += [f"namespace {block}", "  sorry", f"end {block}"]  # short: the holes read it often
        hole: Json = {"drop": [], "sig": _sig(key), "sig_key": f"sig-{key[:12]}", "key": key}
        out_rows.append(
            {
                "index": i,
                "kind": "lemma",
                "status": "open",
                "key": key,
                "sig": _sig(key),
                "goal": f"⊢ {_sig(key)}",
                "block": block,
                "line": len(text_lines) - 1,
                "leaf": {"hole": hole, "extra_defs": {}},
            }
        )
    text_lines += ["theorem solution : True := by", "  trivial"]
    base_lines += ["theorem solution : True := trivial"]
    text = "\n".join(text_lines) + "\n"
    m: Json = {
        "v": 1,
        "trial": spec["trial"],
        "leaf": spec["leaf"],
        "task": spec["task"],
        "gen": gen,
        "env": ENV,
        "slug": SLUG,
        "outline": text,
        "base": "\n".join(base_lines) + "\n",
        "holes": out_rows,
        "n": len(out_rows),
        "lemmas": len(out_rows),
        "inplace": 0,
        "outline_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }
    return text, m


# ----------------------------------------------------------------------------- a leaf


Cls = O.Cls


def _role(spec: Mapping[str, Any]) -> Role:
    role = ST.role_of(cast(T.Spec, spec))
    match role:
        case "skeleton":
            return "outline"
        case "hole" | "rest":
            return role
        case "asm" | None:
            raise SimError(f"no model task: {role}")
        case _:
            assert_never(role)


def caps_of(spec: Mapping[str, Any]) -> Caps:
    c = ST.obj(spec.get("caps"))
    return Caps(
        steps=int(c["steps"]),
        minutes=int(c["minutes"]),
        fix_rounds=int(c["fix_rounds"]),
        fix_steps=int(c["fix_steps"]),
        fix_minutes=int(c["fix_minutes"]),
    )


@dataclass
class LeafResult:
    proved: bool
    gpu_min: float
    tasks: int
    end: str  # how the leaf ended: proved, or the last decision's outcome


@dataclass
class Leaf:
    """One leaf of one scaffold under one draw, run to its end."""

    sc: scaffold.Scaffold
    first: Json  # the poster's spec of the leaf's first outline task
    d: O.Draw
    seed: str  # the leaf's random numbers: each task's draws by its id (`u`), the same under every scaffold
    cls: Cls
    root: Path
    index: int
    led: Ledger = field(init=False)
    gw: Gateway = field(init=False)
    w: PA.World = field(init=False)
    minutes: float = 0.0
    tasks: int = 0
    repairs: dict[int, bool] = field(default_factory=lambda: cast(dict[int, bool], {}))  # repair gen -> after falsity
    last: Json = field(default_factory=lambda: cast(Json, {}))

    def __post_init__(self) -> None:
        self.led = Ledger(MemStore(), ENV)
        self.gw = Gateway()
        self.w = PA.World(
            led=self.led,
            queue=self.gw,
            record=record,
            ops=OPS,
            extract=self._no_extract,
            capacity=lambda sp: None,
            release=None,
            safe_text=lambda x, n: str(x)[:n],
            log=lambda s: None,
            sleep=lambda s: None,
        )

    @staticmethod
    def _no_extract(spec: Any, lf: Json, text: str, out: Path) -> Json:
        raise SimError("every simulated outline leaves its round's manifest")

    def lf(self) -> Json:
        return {"id": self.first["leaf"], "slug": SLUG, "theorem_name": "Sim.leaf", "fp": {}}

    def u(self, spec: Mapping[str, Any], what: str) -> float:
        """A uniform number for one draw of a task (its id and what is drawn): a task the same scaffolds both make
        draws the same numbers under both (common random numbers)."""
        return random.Random(f"{self.seed}/{spec.get('task')}/{what}").random()

    # -------------------------------------------------------------- the run

    def run(self) -> LeafResult:
        tid = str(self.first["task"])
        self.gw.create(record(self.first, tid, "simulated leaf", int(self.first.get("order") or 0), "skeleton"))
        while True:
            t = self.gw.next()
            if t is None:
                break
            self.tasks += 1
            if self.tasks > MAX_TASKS:
                raise SimError(f"leaf {self.index}: more than {MAX_TASKS} tasks")
            t["state"] = "leased"
            spec = {**cast(Json, t["spec"]), "task": t["id"], "date": DATE}
            raw = self.root / f"t{self.tasks:03d}"
            raw.mkdir(parents=True)
            if ST.role_of(cast(T.Spec, spec)) == "asm":
                res = PA.assemble(cast(PA.Spec, spec), self.lf(), raw, self.w)
                self.last = {"next": ST.obj(res.get("next")).get("next"), "end": res.get("outcome")}
            else:
                st = self.metered(self.task(spec, raw))
                self.last = PA.after_run(cast(PA.Spec, spec), self.lf(), raw, st, self.w)
            t["state"] = "done"
            shutil.rmtree(raw, ignore_errors=True)
        proved = self.proved()
        end = "proved" if proved else _end_of(self.last)
        return LeafResult(proved=proved, gpu_min=round(self.minutes, 3), tasks=self.tasks, end=end)

    def proved(self) -> bool:
        trial, leaf = str(self.first["trial"]), ST.ledger_leaf(cast(T.Spec, self.first))
        if self.led.result(trial, leaf):
            return True
        return any(
            ST.obj(self.led.assembly(trial, leaf, int(m["gen"]))).get("outcome") == "proved"
            for m in self.led.manifests(trial, leaf)
        )

    # -------------------------------------------------------------- one model task

    def task(self, spec: Json, raw: Path) -> Json:
        """The task's rounds, as the worker would leave them (rounds.json's content: {"final", "rounds"})."""
        role = _role(spec)
        caps = caps_of(spec)
        rp = rounds.funded_plan(self.sc, caps, role, spec.get("reserve_min"))  # optional by design
        facts = rounds.TaskFacts(  # as `runner.task_facts` makes them
            role=role,
            slug=SLUG,
            preamble="",
            offered_imports=False,
            repair=bool(ST.obj(spec.get("v5")).get("repair")),
            sorry_fix_stop=self.sc.sorry_fix_stop and role in ("hole", "rest") and ST.moderate_hard(cast(T.Spec, spec)),
        )
        match role:
            case "outline":
                return self.outline_task(spec, raw, caps, rp, facts)
            case "hole":
                return self.hole_task(spec, raw, caps, rp, facts)
            case "rest":
                raise SimError("the simulated outlines have no in-place gaps")
            case _:
                assert_never(role)

    def metered(self, st: Json) -> Json:
        """v28 (`budget_unit`): each round's tokens at the anchor (`metered_tokens`, what the leaf's budget reads) and
        its cap as the token watch records it (`tokens`). The outcome model's minutes are read as budget-minutes: the
        anchor is the recorded tokens per model minute, so a recorded minute is a budget-minute."""
        u = self.sc.budget_unit
        if u is None:
            return st
        for r in (ST.obj(x) for x in ST.items(st.get("rounds"))):
            r["metered_tokens"] = round(float(r.get("model_min") or 0) * u.tokens_per_min)
            if r.get("cap") == "time":
                r["cap"] = M.TOKEN_CAP
        return st

    def _spend(self, minutes: float) -> float:
        m = round(max(0.1, minutes), 1)
        self.minutes += m
        return m

    def _end(self, rs: list[Json], outcome: str, rp: rounds.RoundPlan) -> Json:
        fin: Json = {"outcome": outcome, "proved": outcome == "proved", "scored": True, "rounds": len(rs)}
        if outcome == "proved":
            fin["proved_in_round"] = len(rs)
        st: Json = {"final": fin, "rounds": rs}
        rounds.mark_no_progress(st, rp)
        return st

    # -------------------------------------------------------------- an outline task

    def outline_task(self, spec: Json, raw: Path, caps: Caps, rp: rounds.RoundPlan, facts: rounds.TaskFacts) -> Json:
        v5 = ST.obj(spec.get("v5"))
        rep = ST.obj(v5.get("repair"))
        kind: O.OutlineKind = "repair" if rep else "first"
        accept = self.u(spec, "accept") < self.d.outline_accepted[kind]
        need = O.quantile(self.d.m.quantiles("outline", kind, "minutes"), self.u(spec, "need")) if accept else math.inf
        spend = O.quantile(self.d.m.quantiles("outline", kind, "fail_minutes"), self.u(spec, "spend"))
        rs: list[Json] = []
        used = 0.0
        n = 1
        cap = float(caps.minutes)
        host = Host()
        while True:
            if need <= used + cap:
                rec = {"round": n, "outcome": "outline", "model_min": self._spend(need - used), "cap": None}
                rs.append(rec)
                return self.accepted(spec, raw, rs, rp, rep)
            rec = self.failed_outline_round(n, min(cap, max(0.1, spend - used)) if not accept else cap, cap)
            rs.append(rec)
            used += float(rec["model_min"])
            self.round_files(raw, n, rec)
            if n >= rp.total or rounds.feedback(raw, rec, n, self.sc, rp, facts, host) is None:
                break
            n += 1
            cap = float(rp.fix_minutes)
        (raw / "check.json").write_text(json.dumps({"outcome": "compile_error", "detail": "simulated"}))
        return self._end(rs, "compile_error", rp)

    def failed_outline_round(self, n: int, used: float, cap: float) -> Json:
        return {
            "round": n,
            "outcome": "compile_error",
            "detail": "simulated",
            "model_min": self._spend(used),
            "cap": "time" if used >= TIME_CAP_FRAC * cap else None,
            "errors": 2,
            "progress": {"holes_left": 1, "hole_lines": [3], "holes_prev": None, "unchanged": False},
        }

    def accepted(self, spec: Json, raw: Path, rs: list[Json], rp: rounds.RoundPlan, rep: Json) -> Json:
        v5 = ST.obj(spec.get("v5"))
        gen = int(v5.get("gen") or 1)
        rows: list[tuple[str, bool]] = []
        if rep:
            self.repairs[gen] = bool(ST.ints(rep.get("false")))
            prev = ST.manifest_of(self.led, cast(T.Spec, spec), rep.get("from_gen"))
            changed = set(ST.ints(rep.get("holes")))
            for r in ST.rows_of(prev or {}):
                if int(r["index"]) not in changed:
                    rows.append((str(r["key"]), True))
            new = O.steps_of(self.d.m, "repair", self.u(spec, "steps"))
        else:
            new = O.steps_of(self.d.m, "first", self.u(spec, "steps"))
        rows += [(_key(self.index, gen, i), False) for i in range(new)]
        new_at = [i for i, (_, kept) in enumerate(rows) if not kept]
        riskiest = new_at[min(len(new_at) - 1, int(self.u(spec, "riskiest") * len(new_at)))] if new_at else None
        text, m = outline_doc(spec, gen, rows, riskiest)
        (raw / "solution.lean").write_text(text)
        (raw / "outline").mkdir(exist_ok=True)
        (raw / "outline" / "outline.json").write_text(json.dumps(m))
        (raw / "check.json").write_text(json.dumps({"outcome": "outline"}))
        return self._end(rs, "outline", rp)

    # -------------------------------------------------------------- a step's task

    def step_rate(self, spec: Json, cap1: float) -> tuple[float, O.Pos, bool]:
        """The chance that the step's round 1 proves it, at the minutes it has (`O.Draw.p_step`), the step's position
        (the leaf's first step try of the trial, as the first-step rule reads it, or a later one), and whether the
        rate is the whole task's (a second try's, a repair step's: recorded as the task's outcome, its fix rounds
        included, so no fix round adds to it)."""
        v5 = ST.obj(spec.get("v5"))
        first = not B.step_tries(cast(T.Spec, spec), self.led, ST.ledger_leaf(cast(T.Spec, spec)))
        pos: O.Pos = "first" if first else "later"
        fit = self.d.fits_r1(cap1)
        if int(v5.get("attempt") or 1) > 1 or v5.get("arm") or v5.get("mode"):
            return self.d.second_try * fit, pos, True
        gen = int(v5.get("gen") or 1)
        if gen in self.repairs:
            return self.d.repair_step[self.repairs[gen]] * fit, pos, True
        return self.d.p_step(cap1, pos, self.cls), pos, False

    def hole_task(self, spec: Json, raw: Path, caps: Caps, rp: rounds.RoundPlan, facts: rounds.TaskFacts) -> Json:
        cap1 = float(caps.minutes)
        box: Json | None = None
        if steps.switches(self.sc).continuation:  # v24: round 1 boxed, extended while the `sorry`s fall
            bm = float(steps.BOX_MIN)
            ext: list[Json] = []
            while bm < cap1 and self.u(spec, f"box{len(ext)}") < self.d.box_extend:
                ext.append({"at_min": bm, "box_min": bm + steps.EXTEND_MIN})
                bm += steps.EXTEND_MIN
            box = {"box_min": bm, "extensions": ext}
            cap1 = min(cap1, bm)
        p, pos, whole = self.step_rate(spec, cap1)
        host = Host()
        rs: list[Json] = []
        n, cap = 1, cap1
        fail: O.Fail | None = None
        level = LEVEL  # what the failed rounds leave (errors, or `sorry`s): it falls while a fix round makes progress
        while True:
            x = self.u(spec, f"round{n}")
            if n == 1:
                ok = x < p
            elif whole:
                ok = False
            elif rp.continuation:
                ok = x < self.d.continuation_rescue * self.d.fits_fix(cap)
            else:
                ok = x < self.d.fix_rescue[_fixed(fail)] * self.d.fits_fix(cap)
            if ok:
                q = self.d.m.quantiles("minutes", "proof_r1", self.d.m.bucket(cap)) if n == 1 else None
                used = O.below(q or self.d.m.quantiles("minutes", "fix_proof"), cap, self.u(spec, f"min{n}"))
                rec: Json = {"round": n, "outcome": "proved", "model_min": self._spend(used), "cap": None}
                if box is not None and n == 1:
                    rec["box"] = box
                rs.append(rec)
                (raw / "solution.lean").write_text(f"theorem s {_sig('p')} := by\n  simp\n")
                (raw / "check.json").write_text(json.dumps({"outcome": "proved", "axioms": [], "same_expr": True}))
                return self._end(rs, "proved", rp)
            if fail is None:
                fail = O.fail_of(self.d.fail_type[pos], self.u(spec, "fail"))
            fq = (
                self.d.m.quantiles("minutes", "fail_frac", fail)
                if n == 1
                else self.d.m.quantiles("minutes", "fix_fail_frac")
            )
            frac = O.quantile(fq, self.u(spec, f"min{n}"))
            if n > 1 and self.u(spec, f"falling{n}") < self.d.fix_falling:
                level = max(1, level - 1)
            rec = self.failed_round(n, fail, cap * min(1.0, frac), cap, box if n == 1 else None, level)
            rs.append(rec)
            self.round_files(raw, n, rec)
            if fail == "said_false":
                (raw / "NOTES.md").write_text("FALSE: the step's statement does not hold as stated (simulated).\n")
            if n >= rp.total or rounds.feedback(raw, rec, n, self.sc, rp, facts, host) is None:
                break
            if rp.continuation:
                cc = steps.continuation_caps(
                    B.full_cap_min(cast(T.ModelSpec, spec)),
                    float(rec["model_min"]),
                    caps.steps,
                    caps.minutes,
                    float(self.sc.reserve_min_task_min),
                )
                if cc is None:
                    break
                cap = float(cc.minutes)
            else:
                cap = float(rp.fix_minutes)
            n += 1
        return self.failed_end(raw, rs, rp, fail)

    def failed_round(self, n: int, fail: O.Fail, used: float, cap: float, box: Json | None, level: int) -> Json:
        """A failed round's record as our check writes it; `level`: the errors (a compile error) or the `sorry`s (a
        refusal) it left, so the record, its log and its file agree on whether the round made progress."""
        lines = [3 + 2 * k for k in range(level)]
        capped = used >= TIME_CAP_FRAC * cap
        rec: Json = {
            "round": n,
            "model_min": self._spend(used),
            "cap": ("box" if box is not None else "time") if capped else None,
            "detail": "simulated",
        }
        if box is not None:
            rec["box"] = box
        match fail:
            case "compile_error":
                rec.update(outcome="compile_error", errors=level)
            case "sorry_only" | "said_false":
                rec.update(
                    outcome="refused",
                    refused_lines={"sorry": lines},
                    holes={"holes": [{"line": ln, "goal": "⊢ True"} for ln in lines], "errors": []},
                    errors=0,
                )
            case "sorry_errors":
                rec.update(
                    outcome="refused",
                    refused_lines={"sorry": lines},
                    holes={"holes": [{"line": ln, "goal": "⊢ True"} for ln in lines], "errors": ["error: simulated"]},
                    errors=SORRY_ERRORS,
                )
            case "disproved":
                rec.update(outcome="disproved", file="neg", errors=0)
            case _:
                assert_never(fail)
        left = level if rec["outcome"] == "refused" else 0
        rec["progress"] = {"holes_left": left, "hole_lines": lines[:left], "holes_prev": None}
        return rec

    def failed_end(self, raw: Path, rs: list[Json], rp: rounds.RoundPlan, fail: O.Fail | None) -> Json:
        last = rs[-1]
        out = str(last["outcome"])
        (raw / "solution.lean").write_text(f"theorem s {_sig('f')} := by\n  sorry\n")
        if out == "disproved":
            (raw / "solution_neg.lean").write_text(f"theorem s_neg : ¬ ({_sig('f')}) := by\n  simp\n")
        (raw / "check.json").write_text(json.dumps({"outcome": out, "detail": "simulated"}))
        return self._end(rs, out, rp)

    def round_files(self, raw: Path, n: int, rec: Json) -> None:
        """Round n's copies as the worker keeps them (`rounds.ROUND_FILES`): our check's verdict, its log (Lean's
        errors, as the record counts them), the solution file (its `sorry`s, as the record counts them)."""
        out = str(rec["outcome"])
        errors = int(rec.get("errors") or 0)
        sorry = int(ST.obj(rec.get("progress")).get("holes_left") or 0)
        (raw / f"check.round{n}.json").write_text(json.dumps({"outcome": out}))
        (raw / f"check.round{n}.log").write_text("".join(f"error: simulated {k}\n" for k in range(errors)))
        body = "".join(f"theorem t{k} : True := by\n  sorry\n" for k in range(sorry)) or "theorem t : True := trivial\n"
        (raw / f"solution.round{n}.lean").write_text(body + f"-- round {n}\n")


def _end_of(out: Mapping[str, Any]) -> str:
    """How a leaf's last task left it (its stage's record): the end's outcome, the case cap at an outline's end, or
    an outline refused with nothing after it."""
    for k in ("leaf_outcome", "end"):
        if out.get(k):
            return str(out[k])
    if out.get("cap"):
        return "case_cap"
    if out.get("rejected"):
        return f"outline_{out['rejected']}"
    return str(out.get("next") or "no_task")


def _fixed(f: O.Fail | None) -> O.Fail:
    """The failure type whose fix-round rate a fix round after `f` takes (a note that the step is false: as `sorry`
    alone, the file it left)."""
    if f is None or f == "said_false":
        return "sorry_only"
    if f == "disproved":
        raise SimError("no fix round follows a disproof")
    return f


# ----------------------------------------------------------------------------- a scaffold's run


@dataclass(frozen=True, kw_only=True)
class Settings:
    """The simulator's settings (`data/simulate.json`): the trial's caps and case cap it runs at, the leaves and draws
    per run, the seed, the gate's rule, and each scaffold's predecessor with its override."""

    regime: BT.Regime
    leaves: int
    draws: int
    seed: int
    margin: float
    prob: float
    against: dict[str, str]
    overrides: dict[str, str]  # scaffold -> why its gate verdict is overridden


def settings_doc() -> Json:
    raw = resources.files("prove2me_agent.runtime").joinpath("data", "simulate.json").read_text("utf-8")
    return cast(Json, json.loads(raw))


def _why(x: object) -> str | None:
    """A reason given in the registry (`{"why": ...}`, a sentence or more), or None."""
    why = str(ST.obj(x).get("why") or "").strip()
    return why if len(why) >= 40 else None


def load_settings(doc: Mapping[str, Any] | None = None) -> Settings:
    d = dict(doc) if doc is not None else settings_doc()
    known = set(scaffold.SCAFFOLDS)
    reg = ST.obj(d.get("scaffolds"))
    against: dict[str, str] = {}
    overrides: dict[str, str] = {}
    order = list(scaffold.SCAFFOLDS)
    for name, x in reg.items():
        e = ST.obj(x)
        a = e.get("against")
        if name not in known or (a is not None and a not in known):
            raise SimError(f"simulate.json: {name} against {a}: not a registered scaffold")
        if a is not None:
            if order.index(a) >= order.index(name):
                raise SimError(f"simulate.json: {name} against {a}: the predecessor is an earlier scaffold")
            against[str(name)] = str(a)
        elif not _why(e.get("baseline")):
            raise SimError(f"simulate.json: {name} has no predecessor, so it needs its reason (`baseline.why`)")
        ov = e.get("override")
        if ov is not None:
            why = _why(ov)
            if not why:
                raise SimError(f"simulate.json: {name}'s override needs its reason (`why`, a sentence or more)")
            overrides[str(name)] = why
    if set(reg) != known:
        raise SimError(f"simulate.json: every scaffold is registered, these are not: {sorted(known - set(reg))}")
    r = ST.obj(d.get("regime"))
    caps = {k: int(ST.obj(r.get("caps"))[k]) for k in BT.CAP_KEYS}
    g = ST.obj(d.get("gate"))
    return Settings(
        regime=BT.Regime(
            caps=caps,
            case_cap_gpu_h=float(r["case_cap_gpu_h"]),
            source="simulate.json",
            rubric_class=ST.MODERATE_HARD,
        ),
        leaves=int(d["leaves"]),
        draws=int(d["draws"]),
        seed=int(d["seed"]),
        margin=float(g["margin"]),
        prob=float(g["prob"]),
        against=against,
        overrides=overrides,
    )


@dataclass(frozen=True, kw_only=True)
class Run:
    """A scaffold's simulated leaves: for each draw, the proofs and the GPU-h of its `leaves` leaves; and how its
    leaves ended."""

    scaffold: str
    leaves: int
    proofs: tuple[float, ...]  # per draw
    gpu_h: tuple[float, ...]  # per draw
    ends: dict[str, int]
    tasks: int

    def per_20(self, xs: Sequence[float]) -> list[float]:
        return [x * 20 / self.leaves for x in xs]

    def efficiency(self) -> list[float]:
        return [p / g if g > 0 else 0.0 for p, g in zip(self.proofs, self.gpu_h, strict=True)]


def leaf_class(i: int) -> Cls:
    """The lane's mix: half the leaves new, half retried (alternating)."""
    return "new" if i % 2 == 0 else "retried"


@contextmanager
def as_declared(sc: scaffold.Scaffold) -> Generator[None]:
    """The runtime reads scaffold `sc` wherever it reads its name (`holes.state.scaffold_of`, `scaffold.load`): a
    variant of a registered scaffold (a draft declaration, or one with a feature turned off) runs as written. A
    registered scaffold is itself."""
    real_of, real_load = ST.scaffold_of, scaffold.load

    def of(spec: T.Spec) -> scaffold.Scaffold:
        return sc if spec.get("scaffold") == sc.scaffold else real_of(spec)

    def load(name: scaffold.ScaffoldName) -> scaffold.Scaffold:
        return sc if name == sc.scaffold else real_load(name)

    ST.scaffold_of, scaffold.load = of, load
    try:
        yield
    finally:
        ST.scaffold_of, scaffold.load = real_of, real_load


def run(sc: scaffold.Scaffold, st: Settings, model: O.Model | None = None, regime: BT.Regime | None = None) -> Run:
    """Every draw's leaves under scaffold `sc`, seeded: the same settings give the same numbers."""
    m = model or O.load()
    rg = regime or st.regime
    proofs: list[float] = []
    gpu: list[float] = []
    ends: dict[str, int] = {}
    tasks = 0
    with tempfile.TemporaryDirectory(prefix="p2m-sim-") as td, stamped(), as_declared(sc):
        first = BT.first_outline(sc, rg)
        root = Path(td)
        for j in range(st.draws):
            dr = O.draw(m, random.Random(f"{st.seed}/draw/{j}"))
            p = g = 0.0
            for i in range(st.leaves):
                lf = Leaf(
                    sc=sc,
                    first=first,
                    d=dr,
                    seed=f"{st.seed}/{j}/{i}",
                    cls=leaf_class(i),
                    root=root / f"d{j}-l{i}",
                    index=i,
                )
                r = lf.run()
                p += r.proved
                g += r.gpu_min / 60
                ends[r.end] = ends.get(r.end, 0) + 1
                tasks += r.tasks
            proofs.append(p)
            gpu.append(g)
    return Run(scaffold=sc.scaffold, leaves=st.leaves, proofs=tuple(proofs), gpu_h=tuple(gpu), ends=ends, tasks=tasks)


def _job(decl: Json, st: Settings) -> Run:
    return run(scaffold.from_dict(decl), st)


def runs(decls: Mapping[str, Json], st: Settings, workers: int = 1) -> dict[str, Run]:
    """Each scaffold's run (by label: its declaration), in `workers` processes (1: in this one). The runs are
    seeded, so the workers change nothing but the time."""
    if workers <= 1 or len(decls) <= 1:
        return {k: _job(d, st) for k, d in decls.items()}
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=min(workers, len(decls)), mp_context=ctx) as ex:
        fut = {k: ex.submit(_job, d, st) for k, d in decls.items()}
        return {k: f.result() for k, f in fut.items()}


# ----------------------------------------------------------------------------- the summary and the gate


def interval(
    xs: Sequence[float], lo: float = 0.05, hi: float = 0.95, median: bool = False
) -> tuple[float, float, float]:
    """(the mean, or the median, and the lo and hi quantiles) of the draws. A ratio's draws take the median: one draw
    without a proof makes its ratio infinite."""
    s = sorted(xs)
    n = len(s)

    def q(p: float) -> float:
        x = p * (n - 1)
        i = min(int(x), n - 2) if n > 1 else 0
        a, b = s[i], s[min(i + 1, n - 1)]
        return a if a == b or x == i else a + (b - a) * (x - i)

    return (q(0.5) if median else sum(s) / n), q(lo), q(hi)


@dataclass(frozen=True, kw_only=True)
class Verdict:
    scaffold: str
    against: str
    p_drop: dict[Metric, float]  # the posterior probability of a drop of `margin` or more, per metric
    ratio: dict[Metric, tuple[float, float, float]]  # the new over the old, mean and 90 % interval
    failed: bool  # the rule's verdict
    override: str | None

    @property
    def passes(self) -> bool:
        return not self.failed or self.override is not None


def _metric(r: Run, k: Metric) -> list[float]:
    match k:
        case "proofs_per_gpu_h":
            return r.efficiency()
        case "proofs_per_leaf":
            return [p / r.leaves for p in r.proofs]
        case _:
            assert_never(k)


def gate(new: Run, old: Run, st: Settings) -> Verdict:
    """`new` against its predecessor `old`, draw by draw (the same draws and leaves): the posterior probability that
    `new` is worse by `margin` or more on a metric is the share of draws whose ratio is at or below 1 - margin; `new`
    fails when that is above `prob` on either metric. Its override counts only against its registered predecessor."""
    if len(new.proofs) != len(old.proofs):
        raise SimError("the two runs have different draws")
    p_drop: dict[Metric, float] = {}
    ratio: dict[Metric, tuple[float, float, float]] = {}
    for k in METRICS:
        a, b = _metric(old, k), _metric(new, k)
        rs = [(y / x) if x > 0 else (1.0 if y == 0 else math.inf) for x, y in zip(a, b, strict=True)]
        p_drop[k] = sum(1 for r in rs if r <= 1 - st.margin + 1e-9) / len(rs)
        ratio[k] = interval(rs, median=True)
    failed = any(p > st.prob for p in p_drop.values())
    return Verdict(
        scaffold=new.scaffold,
        against=old.scaffold,
        p_drop=p_drop,
        ratio=ratio,
        failed=failed,
        override=st.overrides.get(new.scaffold) if st.against.get(new.scaffold) == old.scaffold else None,
    )


def table(runs: Sequence[Run]) -> str:
    """Per scaffold: proofs per 20 leaves, GPU-h per 20 (their means) and GPU-h per proof (every draw's GPU-h over
    every draw's proofs), each with its 90 % interval over the draws."""
    head = f"{'scaffold':<9}{'proofs/20':>22}{'GPU-h/20':>24}{'GPU-h/proof':>24}  leaves ended"
    lines = [head]
    for r in runs:
        p = interval(r.per_20(r.proofs))
        g = interval(r.per_20(r.gpu_h))
        e = interval([1 / x if x > 0 else math.inf for x in r.efficiency()], median=True)
        e = (sum(r.gpu_h) / sum(r.proofs) if sum(r.proofs) else math.inf, e[1], e[2])  # pooled over the draws
        ends = ", ".join(f"{k} {v}" for k, v in sorted(r.ends.items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append(
            f"{r.scaffold:<9}{_iv(p):>22}{_iv(g):>24}{_iv(e):>24}  {ends}",
        )
    return "\n".join(lines) + "\n"


def _iv(x: tuple[float, float, float]) -> str:
    return f"{x[0]:.2f} [{x[1]:.2f}, {x[2]:.2f}]"


def verdict_text(v: Verdict, st: Settings) -> str:
    parts = [
        f"{k} x{v.ratio[k][0]:.2f} [{v.ratio[k][1]:.2f}, {v.ratio[k][2]:.2f}], "
        f"P(drop >= {st.margin:.0%}) = {v.p_drop[k]:.2f}"
        for k in METRICS
    ]
    word = "FAIL" if v.failed else "pass"
    if v.failed and v.override:
        word = "FAIL, overridden"
    return f"{v.scaffold} against {v.against}: {word} ({'; '.join(parts)})" + (
        f"\n  override: {v.override}" if v.failed and v.override else ""
    )


# ----------------------------------------------------------------------------- the calibration


@dataclass(frozen=True, kw_only=True)
class Calibration:
    scaffold: str
    recorded: O.Recorded
    sim_proofs_per_leaf: tuple[float, float, float]
    sim_gpu_h_per_leaf: tuple[float, float, float]
    rec_proofs_per_leaf: tuple[float, float, float]
    rec_gpu_h_per_leaf: tuple[float, float, float]
    sim_gpu_h_per_proof: float  # pooled: every draw's GPU-h over every draw's proofs
    rec_gpu_h_per_proof: float

    def inside(self) -> bool:
        """The simulated means fall inside the recorded intervals (proofs: Jeffreys 90 %; GPU-h: mean +- 1.645 SE)."""
        p, g = self.sim_proofs_per_leaf[0], self.sim_gpu_h_per_leaf[0]
        return self.rec_proofs_per_leaf[1] <= p <= self.rec_proofs_per_leaf[2] and (
            self.rec_gpu_h_per_leaf[1] <= g <= self.rec_gpu_h_per_leaf[2]
        )


def calibration(r: Run, rec: O.Recorded, rng: random.Random | None = None) -> Calibration:
    """The simulated scaffold's proofs and GPU-h per leaf against its recorded leaf-runs."""
    g = rng or random.Random(0)
    n = rec.leaves
    beta = sorted(g.betavariate(rec.proved + 0.5, n - rec.proved + 0.5) for _ in range(4000))
    mean_g = rec.gpu_h / n
    var = max(0.0, rec.gpu_h_sq / n - mean_g**2) * n / max(1, n - 1)
    se = math.sqrt(var / n)
    return Calibration(
        scaffold=r.scaffold,
        recorded=rec,
        sim_proofs_per_leaf=interval([p / r.leaves for p in r.proofs]),
        sim_gpu_h_per_leaf=interval([x / r.leaves for x in r.gpu_h]),
        rec_proofs_per_leaf=((rec.proved + 0.5) / (n + 1), beta[200], beta[3799]),
        rec_gpu_h_per_leaf=(mean_g, mean_g - 1.645 * se, mean_g + 1.645 * se),
        sim_gpu_h_per_proof=sum(r.gpu_h) / sum(r.proofs) if sum(r.proofs) else math.inf,
        rec_gpu_h_per_proof=rec.gpu_h / rec.proved if rec.proved else math.inf,
    )


def calibration_text(c: Calibration) -> str:
    return (
        f"calibration {c.scaffold}: simulated proofs/leaf {_iv(c.sim_proofs_per_leaf)}, GPU-h/leaf "
        f"{_iv(c.sim_gpu_h_per_leaf)}; recorded ({c.recorded.leaves} leaf-runs, {c.recorded.proved} proved) "
        f"{_iv(c.rec_proofs_per_leaf)}, {_iv(c.rec_gpu_h_per_leaf)}: "
        + ("inside" if c.inside() else "OUTSIDE")
        + " the recorded intervals"
        + f"; GPU-h per proof {c.sim_gpu_h_per_proof:.2f} simulated, {c.rec_gpu_h_per_proof:.2f} recorded"
    )
