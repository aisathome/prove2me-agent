# SPDX-License-Identifier: Apache-2.0
"""A task's rounds: round 1, then fix rounds in the same session while our check's verdict is fixable.

The harness's round engine (`aisathome_harness.rounds`) runs them: it starts the session, asks for the verdict on each
round (`check`), asks for the next round's message (`feedback`), runs a round the endpoint consumed again once
(`infra_retry`), and gives the task back when a round waited for the endpoint as long as it may. This module supplies
the task's side of that loop:

- `round_plan`: the fix rounds and their caps (a hole or in-place task gets extra rounds while it improves).
- `verdict`: the round's record from our check's result and the session's run record: the round's measures (its
  completion and prompt tokens among them, `round_tokens`, a record no decision reads), its
  preemptions (a pause, not a failure), the `sorry`s left against the round before, Lean's error count, the
  claimed-false exit and the re-read nudge, and whether the round was the model's at all (`not_the_models`).
- `feedback`: the fix message for the next round, or None when the task stops there (not fixable, claimed false, a
  fix round that changed nothing, no more extra rounds because the errors stopped falling; with `sorry_fix_stop` on,
  a moderate-hard step's round that left only `sorry`, `sorry_stop`).
- `mark_no_progress`, `unscore_check_error`: the final outcome's adjustments once the engine is done.

The records keep the research runtime's format (rounds.json is part of a task's checkpoint, which either runtime can
resume). Our check (`check/`) supplies the round's result; the harness's measures and the check's helpers come through
`RoundHost`. RULES.md (part "Runtime", "Rounds") gives the reasons.
"""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, assert_never, cast, get_args

from prove2me_agent.runtime import meter, prompts, steps, watches
from prove2me_agent.runtime.holes import budget
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.prompts import Fixable, Message, Role
from prove2me_agent.runtime.scaffold import Scaffold
from prove2me_agent.runtime.spec import Caps

Json = dict[str, Any]

FIXABLE: tuple[Fixable, ...] = get_args(Fixable)
SUCCESS = ("proved", "disproved", "outline", "rest_done")  # a round that reached one of these is the model's
CONTEXT_OVERFLOW = "longer than the context"  # the endpoint's error when the session outgrew the model's context
PREEMPTED = "preempted for a person"  # the gateway's preemption text
STAMP = watches.STAMP
EVENTS = "events.jsonl"
RESTART = "context_restart.json"  # the marker that starts round 1 again from its file after a context overflow
# what a round's record keeps of our check's files, as round-numbered copies
ROUND_FILES = (
    ("check.json", "check.round{n}.json"),
    ("check.log", "check.round{n}.log"),
    ("solution.lean", "solution.round{n}.lean"),
    ("holes.log", "holes.round{n}.log"),
    ("solution_neg.lean", "solution_neg.round{n}.lean"),
    ("check_neg.log", "check_neg.round{n}.log"),
    ("salvage.json", "salvage.round{n}.json"),
    ("solution.presalvage.lean", "solution.presalvage.round{n}.lean"),
)
CHECK_KEYS = ("shape", "salvage", "plan", "scratch_rescue", "neg")  # our check's fields a record keeps when set
_EVENT = re.compile(r'\{"type":"(step_start|error|retry)","timestamp":(\d+)')
TOKEN_KEYS = ("completion_tokens", "prompt_tokens", "steps_without_usage")  # a round's token counts (`round_tokens`)


class Pause(Exception):
    """The round waited for the endpoint as long as it may after preemptions: not the model's round and not judged.
    The task is checkpointed and given back, and resumes its session when it runs again."""


class RoundHost(Protocol):
    """The harness's measures of a round and our check's helpers that a record needs."""

    def classify(self, raw: Path, rm: Json, outcome: str) -> Json:
        """{"unscored", "gateway_errors", "pii_refusals", "round_steps"}: whether the endpoint consumed or refused the
        round (the harness's rule, with the gateway's personal-data refusal counted apart)."""
        ...

    def behaviour(self, raw: Path, rm: Json, n: int) -> Json:
        """Round n's tool calls, searches, builds, long turns and Lean runs (the harness's measures)."""
        ...

    def scan_lines(self, text: str) -> Json:
        """Why the scan refuses the file, with the lines (our check's scan, with the task's offered imports)."""
        ...

    def error_count(self, log: str) -> int:
        """Lean's errors for the solution file in a check log."""
        ...

    def lean_errors(self, log: str, neg: bool) -> list[str]:
        """Lean's output from the first error, the check tree's path taken off (for the fix message)."""
        ...

    def env_check_error(self, check: Json) -> bool:
        """A `check_error` before the model's file was built: the statement or its definitions do not compile here."""
        ...

    def model_s_from(self, raw: Path, rm: Json, start: int) -> float:
        """The model seconds of the round's events from byte `start` (the harness's rule for `model_s`, with the
        stopped segments' open steps from there on)."""
        ...

    def now(self) -> float: ...


@dataclass(frozen=True, kw_only=True)
class RoundPlan:
    """The task's fix rounds: how many at most, the plan's own number (`base`: the rounds beyond it run only while the
    file improves; None: no extra rounds), each one's caps, and whether a round the endpoint consumed runs again.
    `continuation` (v24's `step_continuation`): the one round after round 1 is the continuation from round 1's file,
    sent only when that file compiles with `sorry`s left; its caps are set from the task's budget after round 1."""

    fix_rounds: int
    base: int | None
    fix_steps: int
    fix_minutes: int
    infra_retry: bool
    continuation: bool = False  # optional by design: only v24's hole and in-place tasks have one

    @property
    def total(self) -> int:
        return 1 + self.fix_rounds


def round_plan(sc: Scaffold, caps: Caps, role: Role) -> RoundPlan:
    """The spec's fix rounds; a hole or in-place task with any gets `fix_while_falling.extra` more, each only while
    Lean's errors plus the `sorry`s left fell in the round before. v24 (`step_continuation`): a hole or in-place task
    with any gets one round instead, the continuation (at most `steps.CONTINUE_MAX_MIN` minutes)."""
    extra = 0
    base: int | None = None
    match role:
        case "hole" | "rest":
            if caps.fix_rounds >= 1 and steps.switches(sc).continuation:
                return RoundPlan(
                    fix_rounds=1,
                    base=None,
                    fix_steps=caps.fix_steps,
                    fix_minutes=steps.CONTINUE_MAX_MIN,
                    infra_retry=True,
                    continuation=True,
                )
            if caps.fix_rounds >= 1:
                base, extra = caps.fix_rounds, sc.fix_while_falling_extra
        case "outline":
            pass
        case _:
            assert_never(role)
    return RoundPlan(
        fix_rounds=caps.fix_rounds + extra,
        base=base,
        fix_steps=caps.fix_steps,
        fix_minutes=caps.fix_minutes,
        infra_retry=True,
    )


def funded_plan(sc: Scaffold, caps: Caps, role: Role, reserve_min: object) -> RoundPlan:
    """The task's rounds as it runs them (`round_plan`); a funded task's (the spec's `reserve_min`) fitted to its
    reserve, with no retry of a round the endpoint consumed (`holes.budget.fit_rounds`). v24's continuation keeps its
    one round: its caps come from the budget after round 1 (`steps.continuation_caps`)."""
    rp = round_plan(sc, caps, role)
    if reserve_min is None:
        return rp
    if rp.continuation:
        return dataclasses.replace(rp, infra_retry=False)
    n, base, retry = budget.fit_rounds(rp.fix_rounds, rp.base, caps.minutes, caps.fix_minutes, reserve_min)
    return RoundPlan(fix_rounds=n, base=base, fix_steps=rp.fix_steps, fix_minutes=rp.fix_minutes, infra_retry=retry)


# ----------------------------------------------------------------------------- reading a round's files


def obj(x: object) -> Json:
    """A JSON object of a record, or {} for anything else."""
    return cast(Json, x) if isinstance(x, dict) else {}


def _json(path: Path) -> Json | None:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return cast(Json, doc) if isinstance(doc, dict) else None


def _text(path: Path) -> str | None:
    return path.read_text(errors="replace") if path.exists() else None


def round_events(raw: Path, rm: Json) -> list[str]:
    """The round's event lines (from its `events_start`)."""
    try:
        with open(raw / EVENTS, "rb") as fh:
            fh.seek(int(rm.get("events_start") or 0))
            return fh.read().decode(errors="replace").splitlines()
    except OSError:
        return []


def round_preemptions(raw: Path, rm: Json, end_s: float | None = None) -> Json:
    """The round's preemptions (error or retry events with the gateway's preemption text) and the minutes the session
    waited after them (to the next step's start, or `end_s`): {"preempted", "preempt_wait_min"}, and `preempt_errors`
    when some were opencode's retries, which are no gateway error events."""
    n, errs, wait, since = 0, 0, 0.0, None
    for ln in round_events(raw, rm):
        if not ln.startswith('{"type":'):
            continue
        m = _EVENT.match(ln)
        if not m:
            continue
        ts = int(m.group(2)) / 1000.0
        if m.group(1) in ("error", "retry") and PREEMPTED in ln:
            n += 1
            errs += m.group(1) == "error"
            since = ts if since is None else since
        elif m.group(1) == "step_start" and since is not None:
            wait += max(0.0, ts - since)
            since = None
    if since is not None and end_s is not None:
        wait += max(0.0, end_s - since)
    out: Json = {"preempted": n, "preempt_wait_min": round(wait / 60, 1)}
    if errs != n:
        out["preempt_errors"] = errs
    return out


def round_tokens(raw: Path, rm: Json) -> Json:
    """The round's token usage, a record only (no decision reads it): the sum over the step_finish events of the
    round's own attempt, from its `events_start`, or for a round the endpoint consumed and the harness ran again from
    where the retry began (`retry_from`): the consumed attempt keeps its own record, so the two records sum to the
    session's usage once. `completion_tokens`: output plus reasoning; `prompt_tokens`: input plus cache read and
    write (`watches.step_usage`); `steps_without_usage`: the steps whose event reports no usage, which add nothing
    (never estimated). A request that failed or was preempted ends in no step_finish of its own and adds nothing, nor
    does a step a stop left open; a step opencode retried adds what its answering attempt reported. Every count None
    when the round's events cannot be read."""
    retry = obj(rm.get("retry_from")).get("events_offset")
    start = retry if isinstance(retry, int) and not isinstance(retry, bool) else rm.get("events_start")
    try:
        with open(raw / EVENTS, "rb") as fh:
            fh.seek(int(start or 0))
            lines = fh.read().decode(errors="replace").splitlines()
    except (OSError, TypeError, ValueError):
        return dict.fromkeys(TOKEN_KEYS)
    out = prompt = missing = 0
    for ln in lines:
        if not ln.startswith('{"type":"step_finish"'):
            continue
        try:
            ev = json.loads(ln)
        except ValueError:
            ev = None
        u = watches.step_usage(cast(Json, ev)) if isinstance(ev, dict) else None
        if u is None:
            missing += 1
            continue
        out, prompt = out + u[0], prompt + u[1]
    return {"completion_tokens": out, "prompt_tokens": prompt, "steps_without_usage": missing}


def code_of(text: str) -> str:
    return watches.code_of(text)


def round_progress(raw: Path, n: int) -> Json:
    """The `sorry`s left in round n's solution file and their lines, the count after round n-1, whether the code of
    the solution and of a disproof file is the same as after round n-1, and `no_progress`: a fix round that left
    `sorry`s, closed none and changed nothing."""

    def read(name: str, k: int) -> str | None:
        return _text(raw / f"{name}.round{k}.lean")

    cur = read("solution", n)
    lines = watches.sorry_lines(cur) if cur is not None else None
    prev = read("solution", n - 1) if n > 1 else None
    out: Json = {
        "holes_left": len(lines) if lines is not None else None,
        "hole_lines": lines,
        "holes_prev": len(watches.sorry_lines(prev)) if prev is not None else None,
        "unchanged": None,
        "no_progress": False,
    }
    if n > 1 and cur is not None and prev is not None:
        negs = [read("solution_neg", k) for k in (n, n - 1)]
        out["unchanged"] = code_of(cur) == code_of(prev) and (
            (None if negs[0] is None else code_of(negs[0])) == (None if negs[1] is None else code_of(negs[1]))
        )
        left, before = out["holes_left"], out["holes_prev"]
        out["no_progress"] = bool(out["unchanged"] and left and left >= before)
    return out


def lean_error_count(raw: Path, n: int, host: RoundHost) -> int | None:
    """Lean's errors for the solution file in round n's check log, when that round's check built the file
    (compile_error, timeout); 0 for a round refused before the build; None without a verdict."""
    ck = _json(raw / f"check.round{n}.json")
    if ck is None:
        return None
    if ck.get("outcome") not in ("compile_error", "timeout"):
        return 0
    log = _text(raw / f"check.round{n}.log")
    return host.error_count(log) if log is not None else None


def badness(raw: Path, n: int, host: RoundHost) -> int | None:
    """What is left after round n: Lean's errors plus the `sorry`s in its solution file."""
    errs = lean_error_count(raw, n, host)
    text = _text(raw / f"solution.round{n}.lean")
    holes = len(watches.sorry_lines(text)) if text is not None else None
    if errs is None and holes is None:
        return None
    return int(errs or 0) + int(holes or 0)


def falling(raw: Path, n: int, host: RoundHost) -> bool:
    """Round n left less than round n-1 (errors plus `sorry`s)."""
    if n < 2:
        return False
    a, b = badness(raw, n - 1, host), badness(raw, n, host)
    return a is not None and b is not None and b < a


def not_the_models(raw: Path, rm: Json, rec: Json, n: int, sc: Scaffold) -> str | None:
    """Why a scored, failed round is not the model's result, or None. `context_overflow`: round 1 ended on the
    endpoint's context-overflow error (its last event, no cap reached); the task starts again from its file.
    `short_round`: the round ended by an error exit below `short_round_unscored.frac` of its step cap and of its
    minute cap (v28: of its token cap), with at least `short_round_unscored.errors` gateway errors that were not
    preemptions."""
    if rec.get("outcome") in SUCCESS:
        return None
    ev = round_events(raw, rm)
    last = next((ln for ln in reversed(ev) if ln.strip()), "")
    last_err = last.startswith('{"type":"error"')
    if n == 1 and last_err and CONTEXT_OVERFLOW in last and not rm.get("cap") and not rm.get("timed_out"):
        return "context_overflow"
    if rec.get("unscored") or rm.get("cap") or rm.get("timed_out"):
        return None
    cfg = sc.short_round_unscored
    steps, cap = int(rec.get("steps") or 0), int(rm.get("step_cap") or 0)
    mins, mcap = float(rec.get("model_min") or 0), float(rm.get("wall_cap_min") or 0)
    if sc.budget_unit is not None:  # v28: the round's budget is its token cap
        mins, mcap = float(rec.get("metered_tokens") or 0), float(rec.get("token_cap") or 0)
    errs = int(rec.get("gateway_errors") or 0)
    pre = rec if rec.get("preempted") is not None else round_preemptions(raw, rm)
    errs -= int(pre.get("preempt_errors", pre.get("preempted")) or 0)
    if (
        cap
        and steps < cfg.frac * cap
        and (not mcap or mins < cfg.frac * mcap)
        and errs >= cfg.errors
        and ((rm.get("exit") not in (0, None) and not rm.get("background_wait_stopped")) or last_err)
    ):
        return "short_round"
    return None


# ----------------------------------------------------------------------------- the round's record


def retry_minutes(sc: Scaffold, raw: Path, rm: Json, host: RoundHost) -> Json:
    """v29 (`budget_unit.retry_own_min`): a round the harness ran again after the endpoint consumed it records the
    model minutes of its retry (`model_min`, from `retry_from`) and the harness's own count from the round's first
    start (`model_min_from_start`): the consumed attempt keeps its own record, so the two records sum to the
    session's minutes once. Nothing for any other round or scaffold (v28's retried round counts the consumed
    attempt's minutes again)."""
    u = sc.budget_unit
    off = obj(rm.get("retry_from")).get("events_offset")
    if u is None or not u.retry_own_min or not isinstance(off, int) or isinstance(off, bool):
        return {}
    whole = round(rm["model_s"] / 60, 1) if rm.get("model_s") is not None else None
    return {"model_min": round(host.model_s_from(raw, rm, off) / 60, 1), "model_min_from_start": whole}


def record_round(raw: Path, rm: Json, res: Json, n: int, host: RoundHost) -> Json:
    """Round n's record from our check's result `res` and the session's run record `rm`; our check's files are kept
    as round-numbered copies."""
    for name, to in ROUND_FILES:
        if (raw / name).exists():
            shutil.copy(raw / name, raw / to.format(n=n))
    src = raw / ("solution_neg.lean" if res.get("file") == "neg" else "solution.lean")
    sol_text = src.read_text() if src.exists() and res["outcome"] != "no_solution" else ""
    cls = host.classify(raw, rm, res["outcome"])
    pn = _json(raw / watches.PROGRESS_FIRED) if (raw / watches.PROGRESS_FIRED).exists() else None
    pw = _json(raw / watches.PROGRESS_STATE) or {}
    fe: object = (
        pw["first_edit_fired"]
        if "first_edit_fired" in pw
        else (obj(rm.get("first_edit_nudge")).get("fired") and not pn)
    )
    return {
        "round": n,
        "run_finished_at": rm.get("finished_at"),
        "outcome": res["outcome"],
        "detail": res.get("detail"),
        "refused_lines": host.scan_lines(sol_text) if res["outcome"] == "refused" else None,
        **cls,
        "steps": cls["round_steps"],
        "step_cap": rm.get("step_cap"),
        "model_min": round(rm["model_s"] / 60, 1) if rm.get("model_s") is not None else None,
        **round_tokens(raw, rm),
        "awake_min": round((rm.get("active_s") or 0) / 60, 1),
        "cap": rm.get("cap"),
        "first_edit_nudge": fe if n == 1 else None,
        **({"progress_nudge": pn} if pn and n == 1 else {}),
        "loop_nudge": bool(rm.get("loop_nudge")),
        "no_tool_calls": bool(rm.get("followup_no_tool_calls")),
        "behaviour": host.behaviour(raw, rm, n),
        "build_s": res.get("build_s"),
        **({"holes": res["holes"]} if res.get("holes") else {}),
        **({"file": res["file"], "solution": res.get("solution")} if res.get("file") else {}),
        **{k: res[k] for k in CHECK_KEYS if res.get(k) is not None},
    }


@dataclass(frozen=True, kw_only=True)
class Verdict:
    """Our verdict on a round, as the harness's round engine keeps it: the outcome, its detail, why the round is not
    the model's (None: it is), and the rest of the record."""

    outcome: str
    detail: str | None
    unscored: str | None
    data: Json

    def record(self) -> Json:
        return {"outcome": self.outcome, "detail": self.detail, "unscored": self.unscored, **self.data}


def step_records(raw: Path, rm: Json, n: int) -> Json:
    """v24: round n's step records counted (`steps.write_step_records`, with the exit message and thinking budget the
    requests carried, from the run record's model options), its stray-watch firing, and round 1's box."""
    mo = obj(rm.get("model_options"))
    tb = mo.get("thinking_budget_tokens")
    ours = mo.get("reasoning_budget_message")
    out: Json = {
        "step_budget": steps.write_step_records(
            raw,
            ours if isinstance(ours, str) else None,
            steps.budget_tokens(tb if isinstance(tb, int) and not isinstance(tb, bool) else None),
            n,
        )
    }
    segs: list[object] = list(rm.get("segments") or [])
    sn = next((obj(s)["stray_nudge"] for s in segs if obj(s).get("stray_nudge")), None)
    if sn:
        out["stray_nudge"] = sn
    box = steps.box_record(raw) if n == 1 else None
    if box:
        out["box"] = box
    return out


def verdict(raw: Path, rm: Json, res: Json, n: int, sc: Scaffold, host: RoundHost) -> Verdict:
    """The verdict on round n (`rm`: its run record; `res`: our check's result on its files). Raises Pause when the
    round waited for the endpoint as long as it may."""
    if rm.get("preempt_wait_exhausted"):
        waited = int(float(rm.get("preempt_wait_s") or 0) / 60 + 0.5)
        raise Pause(f"preempted: waited {waited} min for the endpoint in round {n}")
    rec = record_round(raw, rm, res, n, host)
    if sc.budget_unit is not None:  # v28: the round's tokens and token cap; the harness's time cap is the backstop
        rec.update(meter.round_fields(sc, raw, rm), cap=meter.cap_label(sc, rec.get("cap")))
        rec.update(retry_minutes(sc, raw, rm, host))
    rec.update(round_preemptions(raw, rm))
    if (
        rec.get("unscored") == "infra"
        and rec.get("gateway_errors")
        and rec["gateway_errors"] <= rec.get("preempt_errors", rec["preempted"])
    ):
        rec["unscored"] = None  # only preempted: a pause, not the endpoint failing
    rec["progress"] = round_progress(raw, n)
    if rm.get("followup_no_tool_calls"):
        # not the model's round: never judged unchanged (the harness runs it again once)
        rec["progress"].update(no_progress=False, judged=False)
    rec["errors"] = lean_error_count(raw, n, host)
    if rm.get("cap") == "false_exit":
        rec["false_exit"] = watches.false_exit_record(raw) or {"verified": False}
    segs: list[object] = list(rm.get("segments") or [])
    rr = next((obj(s)["reread_nudge"] for s in segs if obj(s).get("reread_nudge")), None)
    if rr:
        rec["reread_nudge"] = rr
    if steps.switches(sc).any:  # v24: what the measurement plan reads, per step and per round
        rec.update(step_records(raw, rm, n))
    why = not_the_models(raw, rm, rec, n, sc)
    if why:  # not the model's result: unscored, and the harness runs the round once more
        rec.update(unscored="infra", unscored_why=why)
        if why == "context_overflow":
            (raw / RESTART).write_text(
                json.dumps(
                    {"round": n, "steps": rec.get("steps"), "at": time.strftime(STAMP, time.localtime(host.now()))}
                )
                + "\n"
            )
    rest = {k: v for k, v in rec.items() if k not in ("outcome", "detail", "unscored", "round")}
    return Verdict(outcome=rec["outcome"], detail=rec.get("detail"), unscored=rec.get("unscored"), data=rest)


# ----------------------------------------------------------------------------- the next round's message


@dataclass(frozen=True, kw_only=True)
class TaskFacts:
    """What the fix message says about the task itself."""

    role: Role
    slug: str
    preamble: str
    offered_imports: bool  # the task may import proved Formalpedia results
    repair: bool  # an outline that repairs an earlier one
    sorry_fix_stop: bool = False  # a moderate-hard leaf's step task gets no fix round after `sorry` alone (off)


def _detail(x: object) -> str:
    d = obj(x).get("detail")
    if not isinstance(d, str):
        raise ValueError(f"a salvage refusal without a detail: {x!r}")
    return d


def round_check(rec: Json) -> Json:
    """The round's record as the fix message reads it (the JSON form of `prompts.RoundCheck`)."""
    if rec["outcome"] not in FIXABLE:
        raise ValueError(f"round outcome {rec['outcome']!r} gets no fix message")
    hg, pg, sv, ng = obj(rec.get("holes")), obj(rec.get("progress")), obj(rec.get("salvage")), obj(rec.get("neg"))
    neg = rec.get("file") == "neg"
    goals: list[object] = list(hg.get("holes") or [])
    return {
        "outcome": rec["outcome"],
        "detail": rec.get("detail"),
        "neg": neg,
        "refused_lines": rec.get("refused_lines") or None,
        "refused": list(rec.get("refused") or []) or None,
        "holes": None
        if not hg
        else {
            "holes": [{"line": obj(h).get("line"), "goal": obj(h).get("goal")} for h in goals],
            "unreached": list(hg.get("unreached") or []),
            "timeout": bool(hg.get("timeout")),
            "errors": list(hg.get("errors") or []),
        },
        "progress": None
        if not pg
        else {
            "holes_left": pg.get("holes_left"),
            "hole_lines": list(pg.get("hole_lines") or []),
            "holes_prev": pg.get("holes_prev"),
            "unchanged": bool(pg.get("unchanged")),
        },
        "solution_outcome": obj(rec.get("solution")).get("outcome") if neg else None,
        "disproof": None if not ng.get("outcome") else {"outcome": ng["outcome"], "detail": ng.get("detail")},
        "salvage_refused": _detail(sv["refused"]) if sv.get("refused") else None,
        "shape": obj(rec.get("shape")).get("text") or None,
        "plan_missing": obj(rec.get("plan") or {"exists": True}).get("exists") is False,
    }


def fix_input(rec: Json, n: int, rp: RoundPlan, task: TaskFacts, errors: Sequence[str]) -> prompts.FixInput:
    """The fix message's input after round n (checked as the corpus's recorded inputs are)."""
    return prompts.fix_from_json(
        {
            "role": task.role,
            "slug": task.slug,
            "preamble": task.preamble,
            "offered_imports": task.offered_imports,
            "repair": task.repair,
            "check": round_check(rec),
            "errors": list(errors),
            "round": n,
            "rounds": rp.total,
            "steps": rp.fix_steps,
            "minutes": rp.fix_minutes,
        }
    )


def sorry_only(rec: Json) -> bool:
    """The round was refused for `sorry` alone (our scan found nothing else), with no claimed-false exit, and the hole
    check (the file built with its gaps) reports no Lean error: nothing is left for a fix round to fix. A refused
    round is not built by our check, so its own error count says nothing; the hole check's errors do."""
    return (
        rec.get("outcome") == "refused"
        and set(obj(rec.get("refused_lines"))) == {"sorry"}
        and not rec.get("false_exit")
        and rec.get("file") != "neg"
        and not obj(rec.get("holes")).get("errors")
    )


def notes_say_false(raw: Path, sc: Scaffold) -> bool:
    """The task's NOTES.md (collected after the round) says its step is false: its head as the next outline reads it
    (`holes.state.says_false`), or a claim where the scaffold's claim watch reads one (`false_claim_notes`: a
    `FALSE:` line below a heading too)."""
    text = _text(raw / watches.NOTES)
    if not text:
        return False
    return ST.says_false(text[: ST.SAID_MAX]) or watches.claim_reader(sc.false_claim_notes)(text) is not None


def sorry_stop(raw: Path, rec: Json, task: TaskFacts, sc: Scaffold) -> bool:
    """`sorry_fix_stop` (declared off in every scaffold): the task stops after a round refused for `sorry` alone that
    claims nothing false (not in its exit, not in its NOTES.md): fix rounds follow Lean's errors only. False for any
    task the scaffold does not stop (`TaskFacts.sorry_fix_stop`)."""
    return task.sorry_fix_stop and sorry_only(rec) and not notes_say_false(raw, sc)


def feedback(
    raw: Path, rec: Json, n: int, sc: Scaffold, rp: RoundPlan, task: TaskFacts, host: RoundHost
) -> Message | None:
    """The message that starts the fix round after round n (`rec`: its record as the engine passes it), or None when
    the task stops there."""
    if rec["outcome"] not in FIXABLE:
        return None
    if rp.continuation:  # v24: one continuation from a compiling file with `sorry`s left, else the task ends
        if n != 1 or not steps.continuation_due(rec):
            return None
        return prompts.continuation_message(sc, fix_input(rec, n, rp, task, ()))
    if rec.get("false_exit"):
        return None  # the claimed-false exit ends the task (the claim goes to the next outline)
    if sorry_stop(raw, rec, task, sc):
        return None  # `sorry_fix_stop`: a round left only `sorry`, with no claim that the step is false: no fix round
    if obj(rec.get("progress")).get("no_progress"):
        return None  # a fix round that left the file and its `sorry`s unchanged
    if rp.base is not None and n >= 1 + rp.base and not falling(raw, n, host):
        return None  # a round beyond the plan's runs only while the errors and `sorry`s fall
    neg = rec.get("file") == "neg"
    log = _text(raw / f"check{'_neg' if neg else ''}.round{n}.log") or ""
    errors = host.lean_errors(log, neg) if rec["outcome"] in ("compile_error", "timeout") else []
    return prompts.fix_message(sc, fix_input(rec, n, rp, task, errors))


# ----------------------------------------------------------------------------- the task's end


def mark_no_progress(st: Json, rp: RoundPlan, *, carried: bool = False) -> bool:
    """A task whose last round was a fix round that changed nothing, with fix rounds of the plan's left, ended because
    of it: its final outcome becomes `no-progress`, the check's own kept as `check_outcome`. A `check_error` stays
    one, for `unscore_check_error` (research v22 relabelled it, scoring a checker failure against the model). An
    outline the hypothesis carry accepted in that round (`carried`, v23: the text it sent back, resubmitted unchanged)
    stays accepted: the unchanged file is what the carry accepts. True when it changed `st` (the caller saves it).
    Idempotent."""
    fin = obj(st.get("final"))
    rounds: list[object] = list(st.get("rounds") or [{}])
    last = obj(rounds[-1])
    fix = rp.base if rp.base is not None else rp.fix_rounds
    if (
        fin
        and fin.get("scored")
        and fin.get("outcome") not in ("proved", "disproved", "no-progress", "check_error")
        and obj(last.get("progress")).get("no_progress")
        and int(fin.get("rounds") or 0) < 1 + fix
        and not (carried and fin.get("outcome") == "outline")
    ):
        fin.update(outcome="no-progress", check_outcome=fin["outcome"], stopped_after_round=fin["rounds"])
        return True
    return False


def unscore_check_error(st: Json, role: Role, check: Json | None, host: RoundHost) -> str | None:
    """A task whose final verdict is `check_error` failed on our check, not on the model: a hole or in-place task is
    then not scored (`check_error`), nor is an outline whose check failed for the environment's reason
    (`check_error_env`: no repair outline follows). Returns the unscored kind it set (the caller saves `st`)."""
    fin = obj(st.get("final"))
    if fin.get("outcome") != "check_error" or not fin.get("scored"):
        return None
    match role:
        case "hole" | "rest":
            fin.update(scored=False, unscored="check_error")
            return "check_error"
        case "outline":
            if host.env_check_error(check or {}):
                fin.update(scored=False, unscored="check_error_env")
                return "check_error_env"
            return None
        case _:
            assert_never(role)
