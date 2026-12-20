# SPDX-License-Identifier: Apache-2.0
"""Scaffold v28's budget unit (`budget_unit`): a task's caps counted in completion tokens, not in model minutes.

Every cap key of a scaffold keeps its number. Under a scaffold with no `budget_unit` (v22 to v27) a minute is a minute
of the model's own time, as before; under v28 it is a *budget-minute*: `tokens_per_min` completion tokens (output plus
reasoning, as the endpoint reports them per step). The case cap's `gpu_h` is `gpu_h` x 60 budget-minutes. This module
is the one place that converts:

- `spent_min(sc, rec)`: the budget-minutes a round's, a ledger attempt's or an outline run's record spent: its
  `metered_tokens` / `tokens_per_min` under a token scaffold (a record without them, the minutes at the anchor:
  one model minute is one budget-minute); its `model_min` under any other.
- `wall_min(sc, minutes)`: the harness's model-time cap for a round of `minutes` budget-minutes, the time backstop
  (`time_backstop` x the minutes); `token_cap(sc, minutes)`: the round's cap in tokens.
- the budget as a text states it (`{minutes}`, or v28's `{tokens}`) is `prompts.budget_fields`.
- `meter(data, per_s)`: the tokens of a stretch of a session's events: each step_finish's completion tokens; a step
  whose event reports no usage counts its seconds (its last step_start to its step_finish) x `per_s`, the anchor's
  rate (`tokens_per_min` / 60: 3,000 a minute is 50 a second).
- `TokenWatch`: ends a round at its token cap, at the end of the step that reached it (at most one step later).
- `round_fields(sc, raw, rm)`: what a v28 round's record adds (`metered_tokens`, `token_cap`) and `cap_label`: the
  harness's own time cap is the backstop under v28 (`time_backstop`).

RULES.md (part "Scaffold v28") gives the reasons.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from prove2me_agent.runtime import watches
from prove2me_agent.runtime.scaffold import BudgetUnit, Scaffold

Json = dict[str, Any]

RUN = "run.json"  # the harness's run record: where the round's events begin (`events_start`, a retry's `retry_from`)
EVENTS = "events.jsonl"
TOKEN_STATE = "token_watch.json"  # the token watch's count, cap and firing (the evidence folder)
TOKEN_CAP = "tokens"  # the cap a round the token watch ended records
BACKSTOP_CAP = "time_backstop"  # the cap a v28 round the harness's own model-time cap ended records
HARNESS_TIME_CAP = "time"  # what the harness records for its model-time cap
_STEP = re.compile(rb'^\{"type":"(step_start|step_finish)","timestamp":(\d+)')


def unit(sc: Scaffold) -> BudgetUnit | None:
    """The scaffold's budget unit; None: its caps count model minutes."""
    return sc.budget_unit


def _int(x: object) -> int | None:
    return x if isinstance(x, int) and not isinstance(x, bool) else None


def true_min(rec: Mapping[str, Any]) -> float:
    """The model minutes a record spent (the model's own time, whatever the unit)."""
    return float(rec.get("model_min") or 0)


def spent_min(sc: Scaffold, rec: Mapping[str, Any]) -> float:
    """The budget-minutes a record spent: its model minutes, or under a token scaffold its `metered_tokens` /
    `tokens_per_min` (a record without them, e.g. one written before the meter: its minutes at the anchor)."""
    u = sc.budget_unit
    if u is None:
        return true_min(rec)
    t = _int(rec.get("metered_tokens"))
    return t / u.tokens_per_min if t is not None else true_min(rec)


def tokens_of(u: BudgetUnit, minutes: float) -> int:
    """`minutes` budget-minutes in tokens."""
    return round(minutes * u.tokens_per_min)


def per_s(u: BudgetUnit) -> float:
    """The tokens a second of a step without usage counts: the anchor's rate."""
    return u.tokens_per_min / 60


def wall_min(sc: Scaffold, minutes: int) -> int:
    """The harness's model-time cap for a round of `minutes`: the minutes themselves, or under a token scaffold the
    time backstop, `time_backstop` x the budget-minutes."""
    u = sc.budget_unit
    return minutes if u is None else minutes * u.time_backstop


def recorded_minutes(sc: Scaffold, raw: Path, minutes: int) -> int:
    """The budget-minutes of the round a resume or a retry continues: the harness takes that round's caps from its
    record (run.json's `wall_cap_min`, the time backstop under a token scaffold), not from the call, so its token cap
    must be the record's too (a resumed fix round keeps its fix round's cap); `minutes` without a token unit or a
    record."""
    u = sc.budget_unit
    wall = _int(_load(raw / RUN).get("wall_cap_min")) if u is not None else None
    return minutes if u is None or wall is None else wall // u.time_backstop


def token_cap(sc: Scaffold, minutes: float) -> int | None:
    """A round's cap in tokens (None: no token cap)."""
    u = sc.budget_unit
    return None if u is None else tokens_of(u, minutes)


def leaf_ceiling_h(sc: Scaffold, gpu_h: float) -> float | None:
    """A leaf's ceiling on the model's own time under a token scaffold: `time_backstop` x its cap in GPU-hours (the
    extension included); None under any other."""
    u = sc.budget_unit
    return None if u is None else u.time_backstop * gpu_h


def cap_label(sc: Scaffold, cap: object) -> object:
    """A round's cap as its record keeps it: the harness's model-time cap is the backstop under a token scaffold."""
    if sc.budget_unit is not None and cap == HARNESS_TIME_CAP:
        return BACKSTOP_CAP
    return cap


# ----------------------------------------------------------------------------- the meter


@dataclass(frozen=True, kw_only=True)
class Count:
    """The tokens of a stretch of events: `tokens` (reported plus estimated), the steps, the steps without usage and
    the tokens estimated for them."""

    tokens: int
    steps: int
    no_usage: int
    estimated: int


def meter(data: bytes, rate: float) -> Count:
    """`data` (whole event lines) counted: each step_finish's completion tokens (`watches.step_usage`); a step whose
    event reports none counts its seconds, from the last step_start before it, x `rate` (none before it: 0)."""
    tokens = steps = no_usage = estimated = 0
    started: int | None = None
    for line in data.splitlines():
        m = _STEP.match(line)
        if not m:
            continue
        if m.group(1) == b"step_start":
            started = int(m.group(2))
            continue
        steps += 1
        try:
            ev = json.loads(line)
        except ValueError:
            ev = None
        u = watches.step_usage(cast(Json, ev)) if isinstance(ev, dict) else None
        if u is None:
            secs = max(0, int(m.group(2)) - started) / 1000 if started is not None else 0.0
            est = math.ceil(secs * rate)
            no_usage, estimated, tokens = no_usage + 1, estimated + est, tokens + est
        else:
            tokens += u[0]
        started = None
    return Count(tokens=tokens, steps=steps, no_usage=no_usage, estimated=estimated)


def tokens_from(events: Path, offset: int, rate: float) -> int:
    """The tokens (`meter`) of the whole event lines of `events` from byte `offset`; 0 when it cannot be read."""
    try:
        with open(events, "rb") as fh:
            fh.seek(offset)
            data = fh.read()
    except OSError:
        return 0
    return meter(data[: data.rfind(b"\n") + 1], rate).tokens


def _obj(x: object) -> Json:
    return cast(Json, x) if isinstance(x, dict) else {}


def _load(path: Path) -> Json:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return _obj(doc)


def own_start(rm: Mapping[str, Any]) -> int | None:
    """Where a round's own events begin in its run record: a retry's `retry_from`, else `events_start`."""
    rf = _int(_obj(rm.get("retry_from")).get("events_offset"))
    return rf if rf is not None else _int(rm.get("events_start"))


def round_fields(sc: Scaffold, raw: Path, rm: Mapping[str, Any]) -> Json:
    """What a round's record adds under a token scaffold (nothing under any other): `metered_tokens`, the round's own
    tokens as the watch counts them (from its `events_start`, a retried round from its `retry_from`, so the consumed
    attempt and the retry each count theirs once), the tokens estimated for steps without usage, `token_cap`, the
    round's cap (its time backstop / `time_backstop`, in tokens), and `backstop_min`, its time backstop (the harness's
    `wall_cap_min`). Counts None when the events cannot be read."""
    u = sc.budget_unit
    if u is None:
        return {}
    wall = _int(rm.get("wall_cap_min"))
    caps = {"token_cap": tokens_of(u, wall / u.time_backstop) if wall is not None else None, "backstop_min": wall}
    start = own_start(rm)
    try:
        with open(raw / EVENTS, "rb") as fh:
            fh.seek(start or 0)
            data = fh.read()
    except OSError:
        return {"metered_tokens": None, "estimated_tokens": None, **caps}
    c = meter(data[: data.rfind(b"\n") + 1], per_s(u))
    return {"metered_tokens": c.tokens, "estimated_tokens": c.estimated, **caps}


# ----------------------------------------------------------------------------- the token watch


def round_start(raw: Path, retry: bool) -> int | None:
    """Where the running round's events begin, from the harness's run record (`partial` while the round runs): a
    retry's `retry_from`, else its `events_start`. A resume before its first checkpoint finds the round's finished
    record, whose `events_start` is the same round's; a fresh round 1 before its first record starts at 0. In a retry
    call the retry's own start is on record only from its first checkpoint: until then, None (not counted)."""
    rm = _load(raw / RUN)
    if rm.get("partial"):
        rf = _int(_obj(rm.get("retry_from")).get("events_offset"))
        if rf is not None:
            return rf
        return None if retry else _int(rm.get("events_start"))
    return None if retry else (_int(rm.get("events_start")) or 0)


class TokenWatch:
    """A round's token cap (`budget_unit`): the round's completion tokens (`meter`, from where the harness says the
    round began, `round_start`) reach `cap`; `poll` is then True at a step's end: the step that reached the cap, or
    the next one whose end the poll sees when another step had started (so a tool call is not cut). From `NEAR` of the
    cap on, the gate polls often (`near`), so a round normally runs at most one step past its cap; a step that never
    ends is cut `GRACE` steps past it (the time backstop holds as well). The session's segment then ends the round
    as a cap reached (`tokens`). The count is read again from the round's start in each session call (a resumed round
    keeps its tokens); token_watch.json keeps the count and the cap, and the firing."""

    NEAR = 0.9  # of the cap: the gate polls often from here on
    GRACE = 2  # steps past the one that reached the cap: the watch fires even while a step is open

    def __init__(self, raw: Path, events: Path, cap: int, rate: float, *, retry: bool, now: float | None = None):
        self.raw, self.events, self.cap, self.rate, self.retry = raw, events, cap, rate, retry
        self.state = raw / TOKEN_STATE
        self.start: int | None = None
        self.offset = 0
        self.tokens = self.steps = self.no_usage = self.estimated = 0
        self.started: int | None = None  # the open step's step_start (ms)
        self.last: bytes | None = None
        self.due_step: int | None = None
        self.fired: Json | None = None
        self.clock = now

    def _reset(self, start: int) -> None:
        self.start, self.offset = start, start
        self.tokens = self.steps = self.no_usage = self.estimated = 0
        self.started, self.last, self.due_step = None, None, None

    def read(self) -> bool:
        """The events since the last read; True when a step finished."""
        start = round_start(self.raw, self.retry)
        if start is None:
            return False
        try:
            size = self.events.stat().st_size
        except OSError:
            return False
        if start != self.start or size < self.offset:  # a new round's start, or a fresh start emptied the events
            self._reset(start if size >= start else 0)
        try:
            with open(self.events, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
        except OSError:
            return False
        end = data.rfind(b"\n") + 1
        self.offset += end
        finished = False
        for line in data[:end].splitlines():
            m = _STEP.match(line)
            if not m:
                continue
            if m.group(1) == b"step_start":
                self.started, self.last = int(m.group(2)), b"step_start"
                continue
            c = meter((b"" if self.started is None else _start_line(self.started)) + line, self.rate)
            self.tokens, self.steps = self.tokens + c.tokens, self.steps + 1
            self.no_usage, self.estimated = self.no_usage + c.no_usage, self.estimated + c.estimated
            self.started, self.last, finished = None, b"step_finish", True
            if self.due_step is None and self.tokens >= self.cap:
                self.due_step = self.steps
        if finished:
            self.save()
        return finished

    def save(self) -> None:
        self.state.write_text(
            json.dumps(
                {
                    "start": self.start,
                    "tokens": self.tokens,
                    "cap": self.cap,
                    "steps": self.steps,
                    "steps_without_usage": self.no_usage,
                    "estimated_tokens": self.estimated,
                    "fired": self.fired,
                }
            )
            + "\n"
        )

    @property
    def near(self) -> bool:
        return not self.fired and self.tokens >= self.NEAR * self.cap

    def poll(self) -> bool:
        if self.fired:
            return False
        self.read()
        if self.due_step is None:
            return False
        if self.last != b"step_finish" and self.steps < self.due_step + self.GRACE:
            return False  # a step started after the one that reached the cap: it ends first
        now = self.clock if self.clock is not None else time.time()
        self.fired = {
            "tokens": self.tokens,
            "cap": self.cap,
            "step": self.steps,
            "over_steps": self.steps - self.due_step,
            "at": watches.stamp(now),
        }
        self.save()
        return True


def _start_line(ts: int) -> bytes:
    """A step_start line at `ts` (ms), for `meter` to time a step whose start an earlier read saw."""
    return b'{"type":"step_start","timestamp":' + str(ts).encode() + b"}\n"
