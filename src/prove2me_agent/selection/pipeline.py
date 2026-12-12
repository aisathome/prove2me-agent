# SPDX-License-Identifier: Apache-2.0
"""One selection run: recheck the leaves in hand, rank the pool, look up and read in chunks until the lane is full or
the rows or the budget run out, then choose the lane and the moderate-hard leaves.

Per chunk of CHUNK rows in lookup order: the cheap lookups; a first reading of every readable unread candidate; a
check reading of every easy/moderate first reading; the parent check of every readable confirmed easy/moderate
candidate. It stops looking up once the usable sources reach the target (lane + reserves), or when fewer than
MIN_LEFT requests of the budget are left.

A reader may leave a candidate unread when its output could not be read (`readers`): the run records it in
`unreadable` and does not ask again. `stats` holds the seconds spent per stage and the reader calls per stage;
`checkpoint`, when given, is called after every chunk and every reading batch, so a run can be resumed from what it
saved (the snapshot, the definitions and the readings it seeds a new run with).
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import assert_never

from . import api, checks, choose, ranking, readers, rubric
from .cache import Cache
from .lookups import Lookups, empty_snapshot
from .settings import Settings
from .state import State
from .store import utcnow

CHUNK = 50
READ_BATCH = 12
MIN_LEFT = 3


@dataclass
class Run:
    settings: Settings
    state: State
    client: api.Client
    reader: readers.ReaderBackend
    cache: Cache
    now: str | None = None
    budget: int | None = None
    log: object = print
    readings: dict = field(default_factory=dict)  # this run's readings (new, or checked now)
    events: list = field(default_factory=list)
    snap: dict = field(default_factory=empty_snapshot)  # a resumed run starts from the saved snapshots
    recheck_snap: dict = field(default_factory=empty_snapshot)
    unreadable: dict = field(default_factory=lambda: {"first": {}, "check": {}})  # kind -> {name: why}
    checkpoint: Callable[[], None] | None = None

    def __post_init__(self):
        self.now = self.now or utcnow()
        self.defs = dict(self.state.definitions)
        self.stats = {"seconds": Counter(), "reader_calls": Counter(), "reader_batches": Counter()}
        self.lk = Lookups(self.client, self.cache, self.defs, self.settings.rev, now=self.now)
        self.budget = self.settings.budget() if self.budget is None else self.budget
        self.rows = {r["theorem_id"]: r for r in self.state.pool}
        self.ranked: list[dict] = []
        self.rank_info: dict = {}
        self.looked: list[str] = []

    # ------------------------------------------------------------------ readings

    def all_readings(self) -> dict:
        return {**self.state.readings, **self.readings}

    @contextmanager
    def _timed(self, stage: str):
        t0 = time.monotonic()
        try:
            yield
        finally:
            self.stats["seconds"][stage] += time.monotonic() - t0

    def _save(self) -> None:
        if self.checkpoint is not None:
            self.checkpoint()

    def _read(self, kind: readers.Kind, xs: list[dict]) -> None:
        xs = [x for x in xs if x["theorem_name"] not in self.unreadable[kind]]
        stage = f"{kind} readings"
        for k in range(0, len(xs), READ_BATCH):
            part = xs[k : k + READ_BATCH]
            names = [x["theorem_name"] for x in part]
            calls = getattr(self.reader, "requests", None)
            before = calls.get(kind, 0) if calls is not None else 0
            with self._timed(stage):
                out = self.reader.read(kind, readers.batch_text(part, self.defs, kind), names)
            self.stats["reader_calls"][stage] += (calls.get(kind, 0) - before) if calls is not None else 1
            self.stats["reader_batches"][stage] += 1
            why = getattr(self.reader, "unreadable", None) or {}
            for n in names:
                if n not in out:
                    self.unreadable[kind][n] = why.get(n, "no reading in the answer")
            out = {n: v for n, v in out.items() if n in names}
            match kind:
                case "first":
                    readers.merge_first(
                        self.readings,
                        {n: v for n, v in out.items() if n not in self.state.readings},
                        readers.label(self.reader, "first"),
                    )
                case "check":
                    for n in out:
                        if n not in self.readings and n in self.state.readings:
                            self.readings[n] = dict(self.state.readings[n])
                    readers.merge_check(self.readings, out, readers.label(self.reader, "check"))
                case _:
                    assert_never(kind)
            self.events.append(
                {"what": kind, "n": len(part), **({"unread": len(part) - len(out)} if len(out) < len(part) else {})}
            )
            self._save()

    # ------------------------------------------------------------------ candidates

    def _item(self, r: dict, snap: dict, rank: int | None) -> dict:
        return checks.candidate(
            r,
            snap,
            self.defs,
            self.all_readings(),
            self.settings.rule,
            rank=rank,
            origin="window" if r.get("window") == self.settings.trial else "pool",
            broken=self.settings.platform_broken,
        )

    def items(self) -> list[dict]:
        """The candidate records of every row this run looked up, in lookup order. A row stopped at its closure is
        one (too many modules, a platform theorem); a row stopped because a definition it imports does not exist, or
        could not be fetched, is not: it is not counted as a lookup of its creator either."""
        resolved = {k: v for k, v in self.defs.items() if v}
        out = []
        for k, tid in enumerate(self.looked, 1):
            r = self.rows[tid]
            if (
                tid in self.snap["subs"]
                or tid in self.snap["detail"]
                or (r.get("preamble") is not None and _closure_out(r, resolved))
            ):
                out.append(self._item(r, self.snap, k))
        return out

    def recheck_items(self, ids) -> list[dict]:
        return [self._item(self.rows[t], self.recheck_snap, None) for t in ids if t in self.rows]

    # ------------------------------------------------------------------ steps

    def recheck(self) -> None:
        """The leaves in hand (default lane and moderate-hard), fetched live again with their parent check."""
        ids = list(self.settings.in_hand) + [t for t in self.settings.mh_in_hand if t not in self.settings.in_hand]
        rows = [self.rows[t] for t in ids if t in self.rows]
        with self._timed("recheck"):
            self.lk.refresh(rows, self.recheck_snap)
            for r in rows:
                self.lk.parent(r, self.recheck_snap)
        self._save()

    def rank(self) -> list[dict]:
        rows = self.state.eligible(self.settings.per_ns, self.settings.per_ns_proven, self.settings.in_hand)
        young = {r["theorem_id"] for r in rows if r.get("window") == self.settings.trial}
        with self._timed("rank"):
            self.ranked, self.rank_info = ranking.rank(
                rows, self.state.yields, self.defs, self.state.readings, self.cache, self.now, young
            )
        self.rank_info["eligible"] = len(rows)
        return self.ranked

    def _usable_sources(self) -> int:
        return len({x["source"] for x in self.items() if checks.usable(x)})

    def lookups(self) -> str:
        """Look up and read the ranked rows chunk by chunk. Returns why it stopped: target, budget or rows."""
        self.lk.lookahead(self.ranked)
        parented: set[str] = set()
        for k in range(0, len(self.ranked), CHUNK):
            with self._timed("lookups"):
                for r in self.ranked[k : k + CHUNK]:
                    if self.client.requests + MIN_LEFT > self.budget:
                        return "budget"
                    try:
                        self.lk.lookup(r, self.snap)
                    except api.BudgetSpent:
                        return "budget"
                    self.looked.append(r["theorem_id"])
            self._save()
            its = self.items()
            self._read("first", [x for x in its if checks.readable(x) and x["reading"] is None])
            its = self.items()
            self._read("check", [x for x in its if checks.readable(x) and _em(x) and not x["reading"]["checked_by"]])
            with self._timed("parent checks"):
                for x in self.items():
                    if checks.readable(x) and _em(x) and x["reading"]["checked_by"] and x["theorem_id"] not in parented:
                        self.lk.parent(x["row"], self.snap)
                        parented.add(x["theorem_id"])
            self._save()
            if self._usable_sources() >= self.settings.target:
                return "target"
        return "rows"

    def mh_parent(self, k: int) -> None:
        """The parent check of the best `k` moderate-hard candidates from the lookups that do not have one yet (the
        lookups check parents only for easy/moderate candidates). An optional step: the moderate-hard leaves in hand
        are parent-checked by the recheck."""
        xs = [x for x in choose.mh_candidates(self.items()) if not x["parent_checked"]][:k]
        with self._timed("parent checks"):
            for x in xs:
                self.lk.parent(x["row"], self.snap)
        self._save()

    def run(self, mh_parent: int = 0) -> dict:
        self.recheck()
        self.rank()
        why = self.lookups()
        if mh_parent:
            self.mh_parent(mh_parent)
        return self.result(why)

    def result(self, stopped: str = "rows") -> dict:
        its = self.items()
        rc = self.recheck_items(self.settings.in_hand)
        mh_rc = self.recheck_items(t for t in self.settings.mh_in_hand if t not in self.settings.in_hand)
        a = choose.assign(choose.ordered(rc, its), self.settings.lane, self.settings.reserves)
        lane_sources = {x["source"] for x in a["default"] + a["reserves"]}
        picks = choose.mh_picks(its + mh_rc, self.settings.mh_leaves, lane_sources)
        return {
            "stopped": stopped,
            "ranking": self.rank_info,
            "ranked": [r["theorem_id"] for r in self.ranked],
            "lookups": dict(self.lk.counts),
            "requests": self.client.requests,
            "items": its,
            "recheck": rc + mh_rc,
            "assign": a,
            "moderate_hard": picks,
            "readings": self.readings,
            "usable": [x for x in its if checks.usable(x)],
            "unreadable": {k: dict(v) for k, v in self.unreadable.items()},
        }


def _em(x: dict) -> bool:
    return bool(x["reading"]) and x["reading"]["class"] in rubric.DEFAULT_CLASSES


def _closure_out(r: dict, defs: dict) -> bool:
    from .lean import closure_out

    return bool(closure_out(r, defs))


def skip_counts(counts: dict) -> dict:
    return dict(Counter({k.split(":", 1)[1]: v for k, v in counts.items() if k.startswith("skip:")}))
