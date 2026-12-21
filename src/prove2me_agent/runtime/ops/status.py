# SPDX-License-Identifier: Apache-2.0
"""The project's runner status for the gateway's operations page (`POST /v1/projects/<id>/status`, schema 1), built
from the gateway's own view of the queue.

The runners are autoscaled and each runs `p2m-runtime worker`; none of them sees the others' tasks. The gateway does:
its keyed task list holds every task, the lease of each running one and the gateway's live count of its model calls
(`live`). So one status covers the whole project, built from that list by one poster anywhere with the queue key, and
the runners need nothing new. The project keeps one status at the gateway: run exactly one poster.

Attempts, in this order, at most `MAX_ATTEMPTS`:

- every running task (leased), oldest first; each one's record is read once (`get`) for its spec and its events;
- every task waiting to continue an interrupted try (queued, `interrupted`), read the same way: `interrupted`;
- the next `MAX_QUEUED` queued tasks in claim order (higher campaign priority, then lower order, then creation), from
  the list only: `queued`.

One attempt per task: `attempt` is the gateway's task id (the status's own `task` field takes only short capitalised
ids, which prove2me's are not, so it is left out); `task_type` the role in capitals; `steps` the model calls the
gateway counted (`live.requests`); `used_min` their model minutes (`live.model_ms`); `used_tokens` their completion
tokens (`live.completion_tokens`, sent only with a token budget); `awake_min` the minutes since the task's first claim
(an interrupted try's gap included); `last_activity` the last counted call's end, or the status's time while a call is
in flight (a submit task, which calls no model: its lease's last heartbeat).

The budget, from the spec (`budget_of`): the task's model minutes as it runs them, round 1 plus the fix rounds it may
get (`rounds.funded_plan`: a funded task's fitted whole to its `reserve_min`) plus an outline's pre-check, whose model
call counts under the task too; at most `holes.budget.full_cap_min` (a v24 continuation's: that). `step_cap` is round
1's steps plus those fix rounds' (none with a continuation). Under a scaffold with a `budget_unit` (v28 on)
`budget_tokens` is those budget-minutes in completion tokens and `budget_min` the time backstop beside it
(`meter.wall_min`); under any other `budget_min` is the minutes and there are no token fields. `budget_kind` is
`model`: `used_min` is the model's own time. A submit or assembly task runs no model and gets no budget, nor does a
spec whose scaffold this package does not know.

`runner`: the gateway shows one runner block; here it says what the queue shows. `service` is `active` while a worker
holds a lease, else `unknown` (an idle fleet and a stopped one look the same from the queue); `paused` false, as no
project-wide pause exists; `free_gb` 0 (no one disk); `instance` the number of workers holding leases (never their
names). `interruptions`: the leases that ended without their try (the events `expired` and `requeued`) of the tasks
read, in the last `INTERRUPT_WINDOW`.

The body stays under `MAX_BODY` bytes (the gateway's cap is 64 KiB): attempts are dropped from the end of the list
(queued first, by the order above) until it fits, and the line printed says how many, and how many queued tasks
past `MAX_QUEUED` were not listed. A task whose own record cannot be read is listed from the list's record (no
budget); a tick that fails (the list, the post, an answer that is not JSON) is reported and the next one tries again.

p2m-runtime status [--every S] [--print]   once, or every S seconds (at least `MIN_EVERY`); --print: the body, no post
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

from aisathome_harness import queue as HQ

from prove2me_agent.runtime import meter, rounds
from prove2me_agent.runtime import scaffold as SC
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import state as HS
from prove2me_agent.runtime.ops import tasks as TK
from prove2me_agent.runtime.prompts import Role
from prove2me_agent.runtime.spec import TASK_ROLES, Caps, TaskRole

Json = dict[str, Any]
Out = Callable[[str], None]

SCHEMA = 1
PATH = "/status"
MAX_BODY = 60_000  # bytes, as sent (json.dumps); the gateway refuses more than 65,536
MAX_ATTEMPTS = 200  # the gateway's limit
MAX_READ = 150  # running and interrupted tasks read one by one, at most
MAX_QUEUED = 40  # queued tasks listed, the next to be claimed
MAX_INTERRUPTIONS = 100  # the gateway's limit
INTERRUPT_WINDOW = dt.timedelta(hours=2)  # what the gateway's warning looks at
MIN_EVERY = 15  # seconds; the gateway takes one status every 10 s at most
MAX_TOKENS = 1_000_000_000  # the gateway's bound of used_tokens and budget_tokens
MAX_MIN = 1e5  # ... of the minute fields
MAX_COUNT = 100_000  # ... of steps
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")  # the gateway's id rule (fieldcheck.ID)

AttemptState = Literal["running", "interrupted", "queued"]  # the states this status gives an attempt
TASK_TYPE: dict[TaskRole, str] = {
    "outline": "OUTLINE",
    "hole": "HOLE",
    "rest": "REST",
    "assembly": "ASM",
    "submit": "SUBMIT",
}  # the role in capitals: the status's task_type is 1-8 capital letters
INTERRUPTED_BY = {"expired": "lease expired", "requeued": "given back"}  # the queue's events that interrupt a try


class Poster(Protocol):
    """The project's keyed endpoints outside its tasks (`results.Results` is one)."""

    def call(self, method: str, path: str, body: Json | None = None, auth: bool = True) -> tuple[int, Json]: ...


@dataclass(frozen=True, kw_only=True)
class Budget:
    budget_min: float  # the time limit: the model minutes, or the time backstop under a token scaffold
    budget_tokens: int | None  # None: the caps count model minutes
    step_cap: int | None  # None: not known before the task runs (a continuation's caps come after round 1)


@dataclass(frozen=True, kw_only=True)
class Built:
    body: Json
    dropped: int  # attempts left out to keep the body under MAX_BODY
    unlisted: int  # queued tasks past MAX_QUEUED
    read_errors: int  # running tasks whose own record could not be read (listed from the list's record)


def z(t: dt.datetime) -> str:
    return t.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(v: object) -> dt.datetime | None:
    """An RFC 3339 time of the gateway (nanoseconds, `Z`), or None."""
    if not isinstance(v, str) or not v or v.startswith("0001-"):
        return None
    try:
        t = dt.datetime.fromisoformat(v)
    except ValueError:
        return None
    return t if t.tzinfo is not None else None


def _num(v: object) -> float:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) else 0.0


def _count(v: object, hi: int) -> int:
    return min(max(int(_num(v)), 0), hi)


def _min(v: float) -> float:
    return round(min(max(v, 0.0), MAX_MIN), 2)


# ----------------------------------------------------------------------------- the budget


def model_role(v5_role: object) -> Role | None:
    """The round plan's role of a spec's `v5.role`; None for an assembly (no model) or anything else."""
    match v5_role:
        case "skeleton":
            return "outline"
        case "hole":
            return "hole"
        case "rest":
            return "rest"
        case _:  # dispatch: ok (an assembly runs no model; an unknown role gets no budget)
            return None


def budget_of(sp: Mapping[str, Any]) -> Budget | None:
    """The task's budget from its spec (see the module docstring); None for a task that runs no model, a spec whose
    scaffold or caps this package cannot read, or one with no minutes."""
    spec = cast(T.Spec, dict(sp))
    role = None if sp.get("role") == "submit" else model_role(TK.obj_of(sp.get("v5")).get("role"))
    if role is None:
        return None
    c = TK.obj_of(sp.get("caps"))
    try:
        sc = HS.scaffold_of(spec)
        caps = Caps(**{k: int(c[k]) for k in ("steps", "minutes", "fix_rounds", "fix_steps", "fix_minutes")})
    except (SC.ScaffoldError, KeyError, TypeError, ValueError):
        return None
    rp = rounds.funded_plan(sc, caps, role, sp.get("reserve_min"))  # optional by design: only a funded task has one
    full = B.full_cap_min(spec)
    step_cap: int | None = None
    if rp.continuation:
        minutes = full
    else:
        minutes = min(full, caps.minutes + rp.fix_rounds * rp.fix_minutes + B.precheck_min(spec))
        step_cap = min(caps.steps + rp.fix_rounds * rp.fix_steps, MAX_COUNT)
    if minutes <= 0:
        return None
    u = meter.unit(sc)
    if u is None:
        return Budget(budget_min=_min(minutes), budget_tokens=None, step_cap=step_cap)
    whole = math.floor(minutes)  # every cap, reserve and pre-check is whole minutes
    return Budget(
        budget_min=_min(float(meter.wall_min(sc, whole))),
        budget_tokens=min(meter.tokens_of(u, minutes), MAX_TOKENS),
        step_cap=step_cap,
    )


# ----------------------------------------------------------------------------- one attempt


def state_of(t: Mapping[str, Any]) -> AttemptState | None:
    st = t.get("state")
    if st == "leased":
        return "running"
    if st == "queued":
        return "interrupted" if t.get("interrupted") else "queued"
    return None  # dispatch: ok (finished or cancelled: not an attempt of this status)


def task_type(t: Mapping[str, Any], sp: Mapping[str, Any] | None) -> str | None:
    role = t.get("role") or (TK.role_of(sp) if sp is not None else None)
    for r in TASK_ROLES:
        if role == r:
            return TASK_TYPE[r]
    return None


def attempt(t: Mapping[str, Any], sp: Mapping[str, Any] | None, now: dt.datetime) -> Json | None:
    """The status's attempt of a task record (the list's, or its own with `sp` its spec); None for a task that is no
    attempt, or whose id the gateway would refuse."""
    tid = str(t.get("id") or "")
    state = state_of(t)
    if state is None or not ID_RE.fullmatch(tid):
        return None
    live = TK.obj_of(t.get("live"))
    a: Json = {
        "attempt": tid,
        "state": state,
        "steps": _count(live.get("requests"), MAX_COUNT),
        "used_min": _min(_num(live.get("model_ms")) / 60_000),
        "awake_min": 0.0,
        "interruptions": _count(t.get("interruptions"), 10_000),
    }
    tt = task_type(t, sp)
    if tt is not None:
        a["task_type"] = tt
    prompt, cached = _num(live.get("prompt_tokens")), _num(live.get("cached_tokens"))
    if prompt > 0:
        a["cache_hit"] = round(min(max(cached / prompt, 0.0), 1.0), 3)
    if (added := parse_time(t.get("created_at"))) is not None:
        a["added_at"] = z(added)
    started = parse_time(t.get("started_at"))
    if started is not None and state != "queued":
        a["started_at"] = z(started)
        if state == "running":
            a["awake_min"] = _min((now - started).total_seconds() / 60)
    beat = parse_time(TK.obj_of(t.get("lease")).get("heartbeat_at"))
    if state == "running" and _num(live.get("in_flight")) > 0:
        a["last_activity"] = z(now)  # a call is under way: the model is working
    elif (last := parse_time(live.get("updated_at"))) is not None:
        a["last_activity"] = z(last)
    elif state == "running" and tt == "SUBMIT" and beat is not None:
        a["last_activity"] = z(beat)  # no model calls: its worker's heartbeat says it is alive
    b = budget_of(sp) if sp is not None else None
    if b is not None:
        a["budget_min"], a["budget_kind"] = b.budget_min, "model"
        if b.step_cap is not None:
            a["step_cap"] = b.step_cap
        if b.budget_tokens is not None:
            a["budget_tokens"] = b.budget_tokens
            # sent only with a token budget: a gateway without token fields refuses neither for a minute scaffold
            if (used := _count(live.get("completion_tokens"), MAX_TOKENS)) > 0:
                a["used_tokens"] = used
    return a


def interruptions(t: Mapping[str, Any], now: dt.datetime) -> list[Json]:
    """The task's leases that ended without their try, in the last INTERRUPT_WINDOW (from its own record's events)."""
    tid = str(t.get("id") or "")
    out: list[Json] = []
    for e in TK.objs_of(t.get("events")):
        by = INTERRUPTED_BY.get(str(e.get("what")))  # dispatch: ok (other events interrupt nothing)
        at = parse_time(e.get("at"))
        if by is None or at is None or not dt.timedelta(0) <= now - at <= INTERRUPT_WINDOW:
            continue
        out.append({"at": z(at), "by": by, **({"attempt": tid} if ID_RE.fullmatch(tid) else {})})
    return out


# ----------------------------------------------------------------------------- the status


def _claim_order(t: Mapping[str, Any]) -> tuple[float, float, float]:
    return (-_num(t.get("priority")), _num(t.get("order")), _num(t.get("seq")))


def _started(t: Mapping[str, Any]) -> tuple[str, str]:
    s = parse_time(t.get("started_at"))
    return (z(s) if s is not None else "~", str(t.get("id") or ""))


def size(body: Json) -> int:
    """The body's bytes as `results.Results.call` sends it."""
    return len(json.dumps(body).encode())


def build(src: TK.Reader, now: dt.datetime) -> Built:
    """The status now, from the project's keyed task list (OpsError when the list cannot be read)."""
    listed = TK.objs_of(TK.checked(src.list(state="leased,queued"), "list").get("tasks"))
    running = sorted((t for t in listed if state_of(t) == "running"), key=_started)
    waiting = sorted((t for t in listed if state_of(t) == "interrupted"), key=_started)
    queued_all = sorted((t for t in listed if state_of(t) == "queued"), key=_claim_order)
    queued = queued_all[:MAX_QUEUED]
    attempts: list[Json] = []
    gaps: list[Json] = []
    errors = 0
    workers: set[str] = set()
    for i, t in enumerate([*running, *waiting]):
        if (w := TK.obj_of(t.get("lease")).get("worker")) and state_of(t) == "running":
            workers.add(str(w))
        full: Json | None = None
        if i < MAX_READ:
            try:
                r = src.get(str(t.get("id") or ""))
                full = TK.obj_of(TK.obj_of(r.body).get("task")) if r.status == 200 else None
            except (OSError, ValueError):  # a timeout or an answer that is not JSON: the list's record
                full = None
            if not full:
                errors += 1
        rec = full or t
        a = attempt(rec, TK.obj_of(rec.get("spec")) or None, now)
        if a is not None:
            attempts.append(a)
        gaps += interruptions(rec, now)
    attempts += [a for t in queued if (a := attempt(t, None, now)) is not None]
    gaps.sort(key=lambda x: str(x["at"]), reverse=True)
    n = len(workers)
    body: Json = {
        "schema": SCHEMA,
        "generated_at": z(now),
        "runner": {
            "paused": False,
            "service": "active" if workers else "unknown",
            "free_gb": 0,
            **({"instance": f"{n} worker{'s' if n != 1 else ''} holding leases"} if n else {}),
        },
        "attempts": attempts[:MAX_ATTEMPTS],
        "candidates": [],
        "interruptions": gaps[:MAX_INTERRUPTIONS],
    }
    dropped = max(len(attempts) - MAX_ATTEMPTS, 0)
    while size(body) > MAX_BODY and body["attempts"]:
        body["attempts"].pop()
        dropped += 1
    return Built(body=body, dropped=dropped, unlisted=len(queued_all) - len(queued), read_errors=errors)


def summary(b: Built) -> str:
    st = [a["state"] for a in b.body["attempts"]]
    parts = [f"{st.count(s)} {s}" for s in ("running", "interrupted", "queued") if st.count(s)]
    more = (
        (f"; {b.dropped} left out (size)" if b.dropped else "")
        + (f"; {b.unlisted} more queued not listed" if b.unlisted else "")
        + (f"; {b.read_errors} task(s) not readable" if b.read_errors else "")
    )
    return f"status {b.body['generated_at']}: {', '.join(parts) or 'no attempts'}, {size(b.body):,} bytes{more}"


def post_once(src: TK.Reader, gw: Poster, now: dt.datetime, out: Out, err: Out) -> bool:
    """Build and post one status; True when the gateway stored it."""
    try:
        b = build(src, now)
    except (TK.OpsError, OSError, ValueError) as e:
        err(f"status: {e}")
        return False
    try:
        code, reply = gw.call("POST", PATH, b.body)
    except (OSError, ValueError) as e:
        err(f"status: post: {e}")
        return False
    if code == 200:
        out(summary(b) + f"; stored (warnings {reply.get('warnings', 0)})")  # dispatch: ok (a count to show)
        return True
    if code == 429:
        out(summary(b) + "; not stored: the gateway took a status less than 10 s ago")
        return False
    err(f"status: post: HTTP {code} {HQ.error_text(reply)}")
    return False


def run(
    src: TK.Reader,
    gw: Poster,
    every: int | None,
    out: Out,
    err: Out,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    sleep: Callable[[float], None] = time.sleep,
    ticks: int | None = None,
) -> int:
    """Post once (exit 1 when it was not stored), or every `every` seconds until stopped (`ticks`: that many, for the
    tests); a failed tick is reported and the next one tries again."""
    if every is None:
        return 0 if post_once(src, gw, clock(), out, err) else 1
    if every < MIN_EVERY:
        err(f"status: --every is at least {MIN_EVERY} seconds")
        return 2
    n = 0
    while ticks is None or n < ticks:
        start = time.monotonic()
        post_once(src, gw, clock(), out, err)
        n += 1
        if ticks is None or n < ticks:
            sleep(max(every - (time.monotonic() - start), 0.0))
    return 0


def show(src: TK.Reader, now: dt.datetime, out: Out) -> int:
    """The body it would post, and its summary (nothing posted)."""
    b = build(src, now)
    out(json.dumps(b.body, ensure_ascii=False, indent=1))
    out(summary(b))
    return 0
