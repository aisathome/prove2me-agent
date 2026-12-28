# SPDX-License-Identifier: Apache-2.0
"""When to post the next trial: pure functions over the gateway's public task list and `/v1/stats/pressure`.

A leaf is a (campaign, leaf) pair by the tasks' labels (`trial`, else `campaign`; and `leaf`), not by task id: an
outline that is tried again (`-s2`) is the same leaf. A leaf is open while any of its tasks is (queued or leased); it
finished when its last task ended (the latest `finished_at`, else `updated_at`). A submit task (`p2m-submit`) is no
leaf's: it waits on prove2me, not on a GPU. A task the runners' pool does not serve is no leaf either, open or finished
(`outside_pool`): one whose labels name a `model` (the poster labels only a task whose spec names one; the pool's
tasks run on the runners' default model and name none), and a model arm's bench (`bench-t<N>-<arm>`, an arm other
than a scaffold's `v<N>`: posted before tasks carried the label, it may name none). A scaffold arm's bench
(`bench-t<N>-v<N>`) runs on the runners' model and counts.

- unfinished: the open leaves.
- measured rate: the leaves that finished in the last MEASURE_H hours, per hour.
- projected rate: the GPU slots online now (`now.science_slots`, else `now.slots`) times a per-slot rate learned from
  the last LEARN_H hours: the leaves that finished in the hourly buckets with open tasks, over the slot-hours of those
  buckets (`science_slots.avg`, else `slots.avg`). With fewer than MIN_SLOT_HOURS slot-hours or MIN_LEAVES leaves, the
  prior PRIOR_PER_SLOT is used. A jump in slots raises it at once; a measured rate alone would lag by hours.
- rate = max(measured, projected); lead_h = unfinished / rate.

Post when lead_h < the policy's `lead_h`. With no rate at all, post when fewer than `fallback_factor` x max(slots, 1)
leaves are open; with no open leaf, post. Never while `max_open_trials` trials are unfinished (a trial `t<N>` with an
open task, or a replenisher campaign still preparing) or `max_posts_per_day` replenisher campaigns were made in the
last 24 hours. A queue bound by capacity (`now.limit` other than `queue_empty`) is reported, not a reason to post
faster: more queued leaves would not run sooner.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, cast

from prove2me_agent.selection.failed_pool import ENDED

Json = dict[str, Any]
MEASURE_H = 6
LEARN_H = 72
PRIOR_PER_SLOT = 0.2
MIN_SLOT_HOURS = 12.0
MIN_LEAVES = 3
QUEUE_EMPTY = "queue_empty"
TRIAL = re.compile(r"^t(\d+)$")
BENCH_PREFIX = "bench-"
SCAFFOLD_BENCH = re.compile(r"^bench-t\d+-v\d+$")  # a scaffold arm's bench: the runners' model
SUBMIT_KIND = "p2m-submit"  # runtime.submit's (that module needs the harness; a trigger-only run imports none)
SUBMIT_ROLE = "submit"
_FRAC = re.compile(r"(\.\d{1,6})\d*")
Key = tuple[str, str]


def parse_time(s: object) -> dt.datetime | None:
    """A gateway time (RFC 3339, nanoseconds allowed; a bucket's `2000-01-01T10:00Z`), in UTC; None when not one."""
    if not isinstance(s, str) or not s:
        return None
    t = _FRAC.sub(r"\1", s.strip()).replace("Z", "+00:00")
    try:
        v = dt.datetime.fromisoformat(t)
    except ValueError:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=dt.UTC)).astimezone(dt.UTC)


def _labels(t: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = t.get("labels")
    return cast(Mapping[str, Any], raw) if isinstance(raw, Mapping) else {}


def leaf_key(t: Mapping[str, Any]) -> Key | None:
    lb = _labels(t)
    camp, leaf = lb.get("trial") or lb.get("campaign"), lb.get("leaf")
    return (str(camp), str(leaf)) if camp and leaf else None


def is_open(t: Mapping[str, Any]) -> bool:
    return str(t.get("state")) not in ENDED


@dataclass
class Leaf:
    open: bool = False
    end: dt.datetime | None = None


def is_submit(t: Mapping[str, Any]) -> bool:
    """A submit task (`p2m-submit`, role `submit`, id `<trial>-<leaf>-submit-<hex>`): it waits on prove2me's verdict
    and runs on no GPU, so it is no trial leaf, open or finished."""
    return t.get("kind") == SUBMIT_KIND or t.get("role") == SUBMIT_ROLE or "-submit-" in str(t.get("id") or "")


def outside_pool(t: Mapping[str, Any]) -> bool:
    """A task the runners' pool does not serve (see the module text): it names a model, or it is a model arm's bench."""
    lb = _labels(t)
    camp = str(lb.get("trial") or lb.get("campaign") or "")
    return bool(lb.get("model")) or (camp.startswith(BENCH_PREFIX) and not SCAFFOLD_BENCH.match(camp))


def leaves(tasks: Iterable[Mapping[str, Any]]) -> dict[Key, Leaf]:
    out: dict[Key, Leaf] = {}
    for t in tasks:
        k = leaf_key(t)
        if k is None or is_submit(t) or outside_pool(t):
            continue
        lf = out.setdefault(k, Leaf())
        if is_open(t):
            lf.open = True
            continue
        end = parse_time(t.get("finished_at")) or parse_time(t.get("updated_at"))
        if end is not None and (lf.end is None or end > lf.end):
            lf.end = end
    return out


def finished_in(lv: Mapping[Key, Leaf], start: dt.datetime, end: dt.datetime) -> int:
    return sum(1 for x in lv.values() if not x.open and x.end is not None and start <= x.end < end)


def open_trials(tasks: Iterable[Mapping[str, Any]]) -> list[str]:
    s = {str(_labels(t).get("trial")) for t in tasks if is_open(t) and TRIAL.match(str(_labels(t).get("trial") or ""))}
    return sorted(s, key=lambda x: int(x[1:]))


def _num(x: object, key: str = "avg") -> float:
    if isinstance(x, int | float):
        return float(x)
    if isinstance(x, Mapping):
        v = cast(Mapping[str, Any], x).get(key)
        return float(v) if isinstance(v, int | float) else 0.0
    return 0.0


def slots_of(m: Mapping[str, Any]) -> float:
    """A sample's or a bucket's science slots; its slots only when it has no `science_slots` field (an explicit 0 is
    no science capacity, not a reason to count the general slots)."""
    v = m.get("science_slots")
    return _num(v) if v is not None else _num(m.get("slots"))


@dataclass(frozen=True)
class PerSlot:
    rate: float
    source: Literal["learned", "prior"]
    leaves: int
    slot_hours: float


def per_slot_rate(lv: Mapping[Key, Leaf], buckets: Iterable[Mapping[str, Any]], now: dt.datetime) -> PerSlot:
    """Leaves finished per slot-hour in the last LEARN_H hours' complete hourly buckets that had open tasks."""
    n, sh = 0, 0.0
    since = now - dt.timedelta(hours=LEARN_H)
    for b in buckets:
        start = parse_time(b.get("start"))
        if start is None or start < since or start + dt.timedelta(hours=1) > now:
            continue
        if _num(b.get("open_tasks")) <= 0:
            continue
        sh += slots_of(b)
        n += finished_in(lv, start, start + dt.timedelta(hours=1))
    if sh < MIN_SLOT_HOURS or n < MIN_LEAVES:
        return PerSlot(PRIOR_PER_SLOT, "prior", n, round(sh, 2))
    return PerSlot(n / sh, "learned", n, round(sh, 2))


@dataclass(frozen=True)
class Limits:
    lead_h: float
    max_open_trials: int
    max_posts_per_day: int
    fallback_factor: float


@dataclass
class Trigger:
    decision: Literal["post", "wait"]
    reason: str
    unfinished: int
    slots: int
    rate_measured: float
    rate_projected: float
    per_slot: float
    per_slot_source: str
    lead_h: float | None
    open_trials: list[str] = field(default_factory=list[str])
    preparing: list[str] = field(default_factory=list[str])
    posts_24h: int = 0
    limit: str | None = None
    limit_reason: str | None = None
    outside_pool: int = 0  # open leaves left out: a model's or a bench's (`outside_pool`)

    def as_json(self) -> Json:
        return asdict(self)


def compute(
    tasks: list[Json],
    pressure: Mapping[str, Any],
    *,
    now: dt.datetime,
    limits: Limits,
    preparing: Iterable[str] = (),
    posts_24h: int = 0,
) -> Trigger:
    """The decision of step 4 (see the module text). `preparing`: replenisher campaigns still preparing; `posts_24h`:
    replenisher campaigns made in the last 24 hours."""
    lv = leaves(tasks)
    unfinished = sum(1 for x in lv.values() if x.open)
    left_out = {k for t in tasks if is_open(t) and not is_submit(t) and outside_pool(t) and (k := leaf_key(t))}
    measured = finished_in(lv, now - dt.timedelta(hours=MEASURE_H), now + dt.timedelta(seconds=1)) / MEASURE_H
    raw_now = pressure.get("now")
    pnow = cast(Mapping[str, Any], raw_now if isinstance(raw_now, Mapping) else {})
    raw_b = pressure.get("buckets")
    buckets = (
        [cast(Mapping[str, Any], b) for b in cast(list[Any], raw_b) if isinstance(b, Mapping)]
        if isinstance(raw_b, list)
        else []
    )
    slots = round(slots_of(pnow))
    ps = per_slot_rate(lv, buckets, now)
    projected = slots * ps.rate
    rate = max(measured, projected)
    lead = unfinished / rate if rate > 0 else None
    trials = open_trials(tasks)
    prep = sorted(set(preparing) - set(trials))
    limit = str(pnow.get("limit")) if pnow.get("limit") else None
    t = Trigger(
        decision="wait",
        reason="",
        unfinished=unfinished,
        slots=slots,
        rate_measured=round(measured, 3),
        rate_projected=round(projected, 3),
        per_slot=round(ps.rate, 4),
        per_slot_source=f"{ps.source} ({ps.leaves} leaves / {ps.slot_hours} slot-hours)",
        lead_h=round(lead, 2) if lead is not None else None,
        open_trials=trials,
        outside_pool=len(left_out),
        preparing=prep,
        posts_24h=posts_24h,
        limit=limit,
        limit_reason=str(pnow.get("limit_reason")) if pnow.get("limit_reason") else None,
    )
    bound = f"; capacity-bound ({limit}), not a reason to post sooner" if limit and limit != QUEUE_EMPTY else ""
    n_open = len(trials) + len(prep)
    if n_open >= limits.max_open_trials:
        t.reason = f"{n_open} unfinished trials (max {limits.max_open_trials})" + bound
    elif posts_24h >= limits.max_posts_per_day:
        t.reason = f"{posts_24h} replenisher posts in 24 h (max {limits.max_posts_per_day})" + bound
    elif unfinished == 0:
        t.decision, t.reason = "post", "no open leaves"
    elif lead is not None:
        if lead < limits.lead_h:
            t.decision, t.reason = "post", f"lead {lead:.1f} h < {limits.lead_h:g} h" + bound
        else:
            t.reason = f"lead {lead:.1f} h >= {limits.lead_h:g} h" + bound
    else:
        floor = limits.fallback_factor * max(slots, 1)
        if unfinished < floor:
            t.decision, t.reason = "post", f"no rate; {unfinished} open leaves < {floor:g}" + bound
        else:
            t.reason = f"no rate; {unfinished} open leaves >= {floor:g}" + bound
    if left_out:
        t.reason += f"; {len(left_out)} open leaves of a model or a bench left out"
    return t
