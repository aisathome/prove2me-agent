# SPDX-License-Identifier: Apache-2.0
"""The lookup order: which candidates are worth a lookup, and in what order.

1. Pre-screen, before any request, from what is known already: an out fact in the lookup cache, a namespace whose
   cached siblings query shows so many Proved siblings that a proof by reuse is likely, or a closure the known
   definitions already put out.
2. Rank the rest by expected usable leaves per expected request: p / sqrt(cost), where p is the creator's yield
   estimate times a namespace factor (times 3 for rows of this trial's own scan window), and cost the requests the
   lookup is expected to make now. The square root keeps the yield first: cost reorders only within a factor of two.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Collection, Mapping
from typing import NotRequired, TypedDict

from . import lean, rubric
from .cache import Cache
from .checks import ns_key, siblings
from .shapes import Defs, ReadingRecord, Row, or_empty


class RankInfo(TypedDict):
    """What the ranking records: the pre-screen counts, each row's (p, cost), and the size of the eligible pool."""

    prescreened: dict[str, int]
    scores: dict[str, tuple[float, float]]
    eligible: NotRequired[int]  # the run adds it


YOUNG_FACTOR = 3.0  # rows of the trial's own scan window yielded about four times the pool's rate
YIELD_PRIOR_STRENGTH = 50  # pseudo-lookups of the prior in a creator's yield estimate
YIELD_MIN_N = 50  # creators with fewer lookups pool into the prior's mean
UNKNOWN_DEF_COST = 1.3  # requests per definition not known yet (an absent name costs two tries)


def prescreen(r: Row, defs: Defs, cache: Cache, now: str, *, max_closure: int) -> str | None:
    """Why a row is out before any request, or None: look it up. `max_closure` is the settings' closure limit."""
    why = cache.out_reason(r["theorem_id"], now)
    if why:
        return f"cache: {why}"
    ns = lean.namespace(r["theorem_name"])
    rec = cache.get_key("ns", ns) if ns else None
    if rec and "rows" in or_empty(rec.get("v")):
        proved = or_empty(siblings(r, rec["v"]).get("by_status")).get("Proved") or 0
        if proved >= rubric.REUSE_SIBLINGS:  # Proved siblings only grow: a cached count this high stays true
            return f"cache: reuse-likely ({proved} Proved siblings)"
    why = lean.closure_out(r, defs, max_closure=max_closure)
    return f"closure: {why}" if why else None


def reason_key(why: str) -> str:
    """A pre-screen reason without its particulars, for counting (`closure: imports platform theorem Theorems.X`)."""
    kind, rest = why.split(": ", 1)
    return kind + ": " + rest.split(" (")[0].split(" of ")[0][:40]


def expected_cost(r: Row, defs: Defs, ns_known: Collection[str], cache: Cache, now: str) -> float:
    """Requests a lookup of `r` is expected to make now: submissions and decompositions unless fresh in the cache,
    the siblings query unless its namespace is known, and UNKNOWN_DEF_COST per definition not known yet."""
    tid, ns = r["theorem_id"], lean.namespace(r["theorem_name"])
    cost = 0.0
    for part in ("subs", "decomp"):
        cost += 0 if cache.fresh(cache.get(tid, part), part, now) else 1
    if ns and ns not in ns_known:
        cost += 1
    todo = list(lean.imports(r.get("preamble") or ""))
    seen: set[str] = set()
    while todo:
        m = todo.pop()
        if not m.startswith(lean.DEF_PREFIX):
            continue
        sl = m[len(lean.DEF_PREFIX) :]
        if sl in seen:
            continue
        seen.add(sl)
        d = defs.get(sl)
        if d:
            todo += lean.imports(d.get("definition") or "")
        elif sl not in defs:
            cost += UNKNOWN_DEF_COST
    return max(cost, 0.5)


def ns_history(readings: Mapping[str, ReadingRecord]) -> dict[str, Counter[str]]:
    """{namespace: {read, em_first, em_checked}} from every earlier reading."""
    out: dict[str, Counter[str]] = {}
    for name, x in readings.items():
        if "signals" not in x:
            continue
        h = out.setdefault(ns_key(name), Counter())
        h["read"] += 1
        first = (x.get("first_reading") or {}).get("signals") or x["signals"]
        if rubric.classify(first) in rubric.DEFAULT_CLASSES:
            h["em_first"] += 1
        if rubric.confirmed(x):
            h["em_checked"] += 1
    return out


def ns_factor(ns: str, history: Mapping[str, Mapping[str, int]]) -> float:
    """x2 when an earlier reading in the namespace was a confirmed easy/moderate one; x0.5 when three or more were
    read and none was easy/moderate at the first reading; else 1."""
    h = history.get(ns)
    if not h:
        return 1.0
    if h.get("em_checked"):
        return 2.0
    if h.get("read", 0) >= 3 and not h.get("em_first"):
        return 0.5
    return 1.0


def yield_estimate(counts: Mapping[str, list[int]]) -> tuple[dict[str, float], float]:
    """Usable leaves per lookup by creator from {creator: [usable, looked_up]}: (k + S*m) / (n + S), where the prior
    mean m is the pooled yield of the creators with fewer than YIELD_MIN_N lookups (or of all when there are none).
    Returns ({creator: estimate}, m); m is the estimate for a creator never looked up."""
    small = [(k, n) for k, n in counts.values() if n < YIELD_MIN_N]
    pool = small or list(counts.values())
    k0, n0 = sum(k for k, _ in pool), sum(n for _, n in pool)
    m = k0 / n0 if n0 else 0.0
    return {c: (k + YIELD_PRIOR_STRENGTH * m) / (n + YIELD_PRIOR_STRENGTH) for c, (k, n) in counts.items()}, m


def rank(
    rows: list[Row],
    counts: Mapping[str, list[int]],
    defs: Defs,
    readings: Mapping[str, ReadingRecord],
    cache: Cache,
    now: str,
    young: Collection[str] = frozenset(),
    *,
    max_closure: int,
) -> tuple[list[Row], RankInfo]:
    """(rows in lookup order, {"prescreened": {reason: n}, "scores": {theorem_id: (p, cost)}}); `max_closure` is the
    settings' closure limit."""
    est, mean = yield_estimate(counts)
    history = ns_history(readings)
    kept: list[Row] = []
    why: Counter[str] = Counter()
    for r in rows:
        w = prescreen(r, defs, cache, now, max_closure=max_closure)
        if w:
            why[reason_key(w)] += 1
        else:
            kept.append(r)
    ps: dict[str, float] = {}
    costs: dict[str, float] = {}
    known_ns = set(cache.data["ns"])
    for r in kept:
        tid = r["theorem_id"]
        p = est.get(r.get("created_by_username") or "?", mean) * ns_factor(lean.namespace(r["theorem_name"]), history)
        ps[tid] = p * (YOUNG_FACTOR if tid in young else 1.0)
        costs[tid] = expected_cost(r, defs, known_ns, cache, now)
    order = sorted(kept, key=lambda r: (-ps[r["theorem_id"]] / math.sqrt(costs[r["theorem_id"]]), r["theorem_id"]))
    scores = {r["theorem_id"]: (round(ps[r["theorem_id"]], 5), round(costs[r["theorem_id"]], 1)) for r in order}
    return order, {"prescreened": dict(why), "scores": scores}
