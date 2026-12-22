# SPDX-License-Identifier: Apache-2.0
"""A finished task's records for its result: the leaf's line of the results table and an outline task's cost.

`leaf_row(lf, raw)` reads the task's evidence (rounds.json, the round-numbered solution files, run.json) and gives the
result's score row and the final outcome's name. A round our check refused only because a `sorry` is still in the file
is named `unfinished` there (the normal "step not closed" verdict, which would otherwise read as the model, the gateway
or prove2me refusing); every other refusal stays `refused`. Inside the task (check.json, rounds.json, the ledger) the
name is unchanged. Each round record carries its own measures (`behaviour`, the endpoint's classification), so this
module only reads records.

`outline_cost(raw, is_edit)` is the outline task's round-1 cost record: when the solution file was first written, the
model minutes in long turns before that, the first green `p2m-check`, the minutes after it, and the watches' nudges.
It is a record, not a setting, read the same way for every outline task.

Both keep the research runtime's rules and field names, so results from either runtime compare.
"""

from __future__ import annotations

import gzip
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from aisathome_harness import evidence as HE

from prove2me_agent.runtime import watches as W
from prove2me_agent.runtime.check.verdict import hole_lines
from prove2me_agent.runtime.records import arr, obj

Json = dict[str, Any]
IsEdit = Callable[[str], bool]  # a shell command that writes files (the harness's loop guard's rule)

UNFINISHED = "unfinished"
NOT_RUN = "not run"
LONG_TURN = 8000  # completion tokens of a long turn (the harness's behaviour.LONG_TURN)
SOL_BY = 12  # `sol_by_12`: the solution file written within this many steps
CAP = "outline_green"  # the run record's cap when the green finish ended round 1
NUDGES = ("plan", "first_edit", "write_again", "churn")
_FILE_PREFIX = re.compile(r"^Solutions/(?:Sol|Neg)_[^\s:]*\.lean: ")
_SHELL_WRITE = (
    r"(?:>>?\s*|\btee\s+(?:-a\s+)?|\bsed\s+-i\S*\s+(?:'[^']*'|\"[^\"]*\"|\S+)\s+|"
    r"\b(?:cp|mv|install)\s+(?:\S+\s+)+)['\"]?(?:\S*/)?{name}"
)


# ----------------------------------------------------------------------------- the results table's line


def leaf_rounds(raw: Path) -> tuple[list[Json], Json | None]:
    """(rounds, final) of the task, from rounds.json."""
    st = HE.load_rounds(raw)
    return arr(st, "rounds"), st.get("final")


def round_holes(raw: Path, rounds: list[Json]) -> list[int | None]:
    """`sorry`s left per round in code (not comments or strings) of the round's solution file,
    solution.round<N>.lean (a single round's may be solution.lean). None when the round had no solution file. A
    disproof round counts the solution file beside it."""
    out: list[int | None] = []
    for r in rounds:
        n = r.get("round")
        sol = obj(r, "solution") if r.get("file") == "neg" else r
        f = raw / f"solution.round{n}.lean"
        if not f.exists() and n == 1 and len(rounds) == 1:
            f = raw / "solution.lean"
        if sol.get("outcome") == "no_solution" or not f.exists():
            out.append(None)
            continue
        out.append(len(hole_lines(f.read_text(errors="replace"))))
    return out


def sorry_only(rec: Json | None) -> bool:
    """Whether a refused verdict (a round record, check.json) refused the file only because a `sorry` is still in it:
    its detail is the scan's reasons joined ("sorry"; a disproof's with its file name before it), else its
    refused_lines."""
    rec = rec or {}
    d = rec.get("detail")
    if d:
        return _FILE_PREFIX.sub("", str(d)).strip() == "sorry"
    lines = rec.get("refused_lines")
    return isinstance(lines, dict) and set(cast(Json, lines)) == {"sorry"}


def outcome_name(outcome: str | None, rec: Json | None = None) -> str | None:
    """The name a result gives `outcome`: UNFINISHED for a "refused" verdict whose record is sorry_only."""
    return UNFINISHED if outcome == "refused" and sorry_only(rec) else outcome


def final_name(final: Json | None, rounds: list[Json]) -> str:
    """The task's final outcome as a result names it (outcome_name over the last round with that outcome)."""
    out: str | None = (final or {}).get("outcome", NOT_RUN)
    name = outcome_name(out, next((r for r in reversed(rounds) if r.get("outcome") == out), None))
    return NOT_RUN if name is None else name


def _sum(rows: list[Json], key: str) -> Any:
    return sum(r.get(key) or 0 for r in rows)


def round_tokens(rounds: list[Json]) -> Json | None:
    """The rounds' own token counts summed (`rounds.round_tokens`: every step_finish of the rounds, output plus
    reasoning as `completion`, input plus cache as `prompt`), which a trial's summary sets against the rounds' model
    minutes. Like run.json's `tokens_out` (the harness's sum of the same step events) they leave out opencode's
    compaction requests, which no step event reports; the session export's usage (run.json's
    `session_usage.completion`) counts those too, and so does v29's `metered_tokens`. None when a round has no count
    (a record from before the count, events that could not be read)."""
    if not rounds or not all(isinstance(r.get("completion_tokens"), int) for r in rounds):
        return None
    return {
        "completion": _sum(rounds, "completion_tokens"),
        "prompt": _sum(rounds, "prompt_tokens"),
        "steps_without_usage": _sum(rounds, "steps_without_usage"),
    }


def leaf_row(lf: Json, raw: Path) -> tuple[Json, str]:
    """The leaf's line of the results table from its evidence in `raw`, and the final outcome's name."""
    rounds, final = leaf_rounds(raw)
    usage: Json = {}
    if (raw / "run.json").exists():
        u = obj(json.loads((raw / "run.json").read_text()), "session_usage")
        usage = u if u.get("assistant_messages") else {}
    b = [obj(r, "behaviour") for r in rounds]
    calls = _sum(b, "tool_calls")
    fin = final or {}
    name = final_name(final, rounds)
    row: Json = {
        "id": lf["id"],
        "group": lf.get("group"),
        "theorem": lf["theorem_name"],
        "outcome": name,
        "scored": fin.get("scored"),
        "proved_in_round": fin.get("proved_in_round"),
        "rounds": len(rounds),
        "round_outcomes": [
            str(outcome_name(r["outcome"], r)) + (f" ({r['unscored']})" if r.get("unscored") else "") for r in rounds
        ],
        "holes_by_round": round_holes(raw, rounds),
        "steps": _sum(rounds, "steps"),
        "model_min": round(_sum(rounds, "model_min"), 1),
        "awake_min": round(_sum(rounds, "awake_min"), 1),
        "caps": [r.get("cap") for r in rounds],
        "first_write_step": b[0].get("first_write_step") if b else None,
        "first_edit_nudge": rounds[0].get("first_edit_nudge") if rounds else None,
        "builds": _sum(b, "builds"),
        "lean_queries": _sum(b, "lean_queries"),
        # None when a round's behaviour has no such measure (records older than the measure)
        "lean_runs": sum(x["lean_runs"] for x in b) if b and all("lean_runs" in x for x in b) else None,
        "checks": sum(x["checks"] for x in b) if b and all("checks" in x for x in b) else None,
        "library_search_share": round(_sum(b, "library_search_calls") / calls, 2) if calls else None,
        "long_turns": _sum(b, "long_turns"),
        "gateway_errors": _sum(rounds, "gateway_errors"),
        # tokens_in: the prompt tokens the model computed (not from the cache); tokens_cached: those it re-read from
        # the cache; everything read is the sum of the two
        "tokens_in": usage.get("prompt"),
        "tokens_cached": usage.get("cached_read"),
        "tokens_out": usage.get("completion"),
        "round_tokens": round_tokens(rounds),
        "detail": rounds[-1].get("detail") if rounds else None,
    }
    return row, name


# ----------------------------------------------------------------------------- an outline task's cost


def _json(p: Path) -> Json:
    try:
        doc = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}
    return cast(Json, doc) if isinstance(doc, dict) else {}


def _lines(data: bytes) -> list[Json]:
    out: list[Json] = []
    for line in data.splitlines():
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict):
            out.append(cast(Json, doc))
    return out


def _rows(raw: Path) -> list[Json]:
    """steps.jsonl's rows (one per model step)."""
    try:
        return _lines((raw / "steps.jsonl").read_bytes())
    except OSError:
        return []


def _events(raw: Path) -> list[Json]:
    """The session's events (events.jsonl, or its compressed copy)."""
    for name in ("events.jsonl", "events.jsonl.gz"):
        p = raw / name
        if not p.exists():
            continue
        try:
            if name.endswith(".gz"):
                with gzip.open(p, "rb") as fh:
                    data = fh.read()
            else:
                data = p.read_bytes()
        except OSError:
            return []
        return _lines(data)
    return []


def shell_writes(cmd: str, name: str, is_edit: IsEdit) -> bool:
    """A shell command that writes the file `name` (a path's tail, e.g. `Solutions/Sol_`, `NOTES.md`): a redirect, tee,
    sed -i, cp/mv/install onto it, or any edit naming it (`is_edit`) that runs no Lean. A command that runs
    `p2m-check` and writes the file in one call counts."""
    if not cmd or name not in cmd:
        return False
    if re.search(_SHELL_WRITE.format(name=re.escape(name)), cmd):
        return True
    return is_edit(cmd) and not W.runs_lean(cmd)


def build_ok(out: str) -> bool:
    """A p2m-check result with `build: ok` on the solution file."""
    return bool(out and W._BUILD_OK.search(out) and W._CHECK_HEAD.search(out))  # pyright: ignore[reportPrivateUsage] - the watches' p2m-check patterns


def _sol_of(out: str) -> str | None:
    heads: list[str] = W._CHECK_HEAD.findall(out or "")  # pyright: ignore[reportPrivateUsage] - the watches' p2m-check pattern
    return heads[-1] if heads else None


def outline_cost(raw: Path, is_edit: IsEdit) -> Json | None:
    """An outline task's round-1 cost, from raw/events.jsonl and raw/steps.jsonl (each tool call joined to its step by
    message id): `sol_write_step` (the round's 1-based step of the solution file's first write; None: never),
    `sol_by_12`, `long_min_before_write` (model minutes of turns of LONG_TURN+ completion tokens before that step, the
    whole round when it never wrote), `first_green_step` (the first p2m-check with `build: ok` at or after the write),
    `first_outline_green_step` (the first check that passed as an outline), `after_green_min` (model minutes after the
    first green, steps that write NOTES.md left out; None when never green), `round1_min`, `round1_steps`,
    `long_turns`, and from the watches' records `nudges`, `churn_nudges`, `nudge_to_write_steps` (from the first nudge
    to the write, when it came after one), `green_stop` (the green finish ended the round), `green_holes`,
    `green_check_step`, `green_skipped`. None without round-1 steps."""
    rows = [r for r in _rows(raw) if r.get("round") in (1, None)]
    if not rows:
        return None
    by_msg: dict[str, list[Json]] = {}
    for ev in _events(raw):
        if ev.get("type") == "tool_use":
            mid = obj(ev, "part").get("messageID")
            if mid:
                by_msg.setdefault(str(mid), []).append(ev)
    write_i: int | None = None
    green_i: int | None = None
    outline_i: int | None = None
    notes: list[bool] = []
    long_flags: list[bool] = []
    mins: list[float] = []
    for i, r in enumerate(rows):
        evs = by_msg.get(str(r.get("message_id") or ""), [])
        mins.append(float(r.get("model_s") or 0) / 60)
        long_flags.append(int(r.get("completion_tokens") or 0) >= LONG_TURN)
        notes.append(any(_writes_notes(e, is_edit) for e in evs))
        for e in evs:
            out = W._tool(e)[2]  # pyright: ignore[reportPrivateUsage] - the watches' event reader
            if write_i is None and _writes_sol(e, is_edit):
                write_i = i
            if write_i is not None and green_i is None and i >= write_i and build_ok(out):
                green_i = i
            if outline_i is None and W.green_of(out, _sol_of(out)) is not None:
                outline_i = i
    before = range(write_i if write_i is not None else len(rows))
    w = _json(raw / W.OUTLINE_STATE)
    wlog: list[Json] = arr(w, "log")
    log = [x for x in wlog if x.get("reason") in NUDGES]
    if w:
        nudges = len(log)
        first_nudge = log[0]["at_step"] if log else None
    else:  # an older scaffold's plan watch record
        pw = _json(raw / W.PLAN_STATE)
        nudges = int(bool(pw.get("plan_fired"))) + int(bool(pw.get("first_edit_fired")))
        if pw.get("plan_fired"):
            first_nudge = pw.get("plan_at")
        elif pw.get("first_edit_fired"):
            first_nudge = obj(_json(raw / "run.json"), "first_edit_nudge").get("at_step")
        else:
            first_nudge = None
    g = _json(raw / W.GREEN)
    # the finish ended the round only if round 1's run record says so: a checkpoint can carry outline_green.json into
    # a restored round that then ran out of steps without the cap; no run record: the marker
    rj = _json(raw / "run.round1.json") or _json(raw / "run.json")
    green_stop = bool(g.get("fired")) and (not rj or rj.get("cap") == CAP)
    sws = write_i + 1 if write_i is not None else None
    return {
        "round1_steps": len(rows),
        "round1_min": round(sum(mins), 2),
        "sol_write_step": sws,
        "sol_by_12": bool(sws is not None and sws <= SOL_BY),
        "long_turns": sum(long_flags),
        "long_min_before_write": round(sum(mins[i] for i in before if long_flags[i]), 2),
        "first_green_step": green_i + 1 if green_i is not None else None,
        "first_outline_green_step": outline_i + 1 if outline_i is not None else None,
        "after_green_min": (
            round(sum(mins[i] for i in range(green_i + 1, len(rows)) if not notes[i]), 2)
            if green_i is not None
            else None
        ),
        "nudges": nudges,
        "churn_nudges": sum(1 for x in log if x["reason"] == "churn"),
        "nudge_to_write_steps": (
            sws - first_nudge if sws is not None and first_nudge is not None and sws > first_nudge else None
        ),
        "green_stop": green_stop,
        "green_holes": g.get("holes"),
        "green_check_step": g.get("check_step"),
        "green_skipped": sum(1 for x in wlog if x.get("reason") == "green_not_taken"),
    }


def _writes_sol(ev: Json, is_edit: IsEdit) -> bool:
    """A tool call that writes the solution file: an edit tool on it, or a shell command that writes it."""
    tool, inp, _ = W._tool(ev)  # pyright: ignore[reportPrivateUsage] - the watches' event reader
    if tool in W.WRITE_TOOLS and W.SOL in W._path(inp):  # pyright: ignore[reportPrivateUsage] - the same
        return True
    return tool in ("bash", "shell") and shell_writes(str(inp.get("command") or ""), W.SOL, is_edit)


def _writes_notes(ev: Json, is_edit: IsEdit) -> bool:
    """A tool call that writes NOTES.md: an edit tool on it, or any call whose command writes it."""
    tool, inp, _ = W._tool(ev)  # pyright: ignore[reportPrivateUsage] - the watches' event reader
    if tool in W.WRITE_TOOLS and W._path(inp).endswith(W.NOTES):  # pyright: ignore[reportPrivateUsage] - the same
        return True
    return shell_writes(str(inp.get("command") or ""), W.NOTES, is_edit)
