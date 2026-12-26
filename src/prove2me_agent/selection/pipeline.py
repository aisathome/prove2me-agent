# SPDX-License-Identifier: Apache-2.0
"""One selection run: recheck the leaves in hand, rank the pool, look up and read in chunks until easy and moderate
leaves fill the trial or the rows or the budget run out, then choose the trial's leaves in fill order (easy, then
moderate, then moderate-hard: `choose`).

Per chunk of CHUNK rows in lookup order: the cheap lookups; a first reading of every readable unread candidate; a
check reading of every easy/moderate first reading; the parent check of every readable confirmed easy/moderate
candidate. It stops looking up once the usable easy/moderate leaves reach the target (the trial's size + reserves),
or when fewer than MIN_LEFT requests of the budget are left. When the trial is still short then, the moderate-hard
candidates that would fill it get their parent check (`mh_fill`).

A selection from the catalog (`selection.source` "catalog") takes its new leaves only from the backlog it holds as
leaves in hand: the run ranks nothing and looks up and reads nothing (it stops on "catalog"); the recheck, the
parent checks of the leaves in hand and the choice are as above. A disproof selection (`selection.disproof_lane`,
always from the catalog) holds the disproof shortlist as its backlog and chooses with `choose.disproof_fill`.

A reader may leave a candidate unread when its output could not be read (`readers`): the run records it in
`unreadable` and does not ask again. `stats` holds the seconds spent per stage and the reader calls per stage;
`checkpoint`, when given, is called after every chunk and every reading batch, so a run can be resumed from what it
saved (the snapshot, the definitions and the readings it seeds a new run with).
"""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, NotRequired, TypedDict, assert_never, cast

from . import api, checks, choose, lean, ranking, readers, rubric
from .cache import Cache
from .lookups import Lookups, empty_snapshot
from .settings import Settings
from .shapes import Candidate, Definition, Defs, FalseRiskCheck, Reading, ReadingRecord, Readings, Row, Snapshot
from .state import State
from .store import utcnow

CHUNK = 50
READ_BATCH = 12
MIN_LEFT = 3


class Stats(TypedDict):
    """Seconds, reader calls and reader batches, each per stage."""

    seconds: defaultdict[str, float]
    reader_calls: Counter[str]
    reader_batches: Counter[str]


class Assignment(TypedDict):
    """The trial's easy and moderate leaves, the reserves in fill order (any class), and how many leaves the whole
    trial is short after its moderate-hard leaves (`Result.moderate_hard`)."""

    default: list[Candidate]
    reserves: list[Candidate]
    shortfall: int


class Result(TypedDict):
    """What a run found and chose (`Run.result`)."""

    stopped: str
    ranking: ranking.RankInfo
    ranked: list[str]
    lookups: dict[str, int]
    requests: int
    items: list[Candidate]
    recheck: list[Candidate]
    assign: Assignment
    moderate_hard: list[Candidate]
    readings: Readings
    usable: list[Candidate]
    unreadable: dict[str, dict[str, str]]
    unchecked: list[str]  # leaves in hand the request budget left without a complete recheck (they stay out)
    disproof_lane: NotRequired[bool]  # true only: chosen by the disproof lane (`choose.disproof_fill`)


def _unreadable() -> dict[str, dict[str, str]]:
    return {"first": {}, "check": {}}


@dataclass
class Run:
    settings: Settings
    state: State
    client: api.Client
    reader: readers.ReaderBackend
    cache: Cache
    now: str | None = None
    budget: int | None = None
    log: Callable[[str], None] = print
    readings: Readings = field(default_factory=lambda: Readings())  # this run's readings (new, or checked now)
    events: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())
    snap: Snapshot = field(default_factory=empty_snapshot)  # a resumed run starts from the saved snapshots
    recheck_snap: Snapshot = field(default_factory=empty_snapshot)
    unreadable: dict[str, dict[str, str]] = field(default_factory=_unreadable)  # kind -> {name: why}
    checkpoint: Callable[[], None] | None = None
    closed: frozenset[str] = frozenset()  # what the catalog knows is no longer open: never ranked
    backlog: list[str] = field(default_factory=lambda: list[str]())  # read theorems from the catalog, held as in hand
    extra_rows: Mapping[str, Row] = field(default_factory=lambda: dict[str, Row]())  # their rows, when not in the pool
    # the backlog's readings (the catalog's, by name): they take precedence over the state's
    extra_readings: Mapping[str, ReadingRecord] = field(default_factory=lambda: dict[str, ReadingRecord]())
    # a disproof backlog's checks, by theorem id: each joins its own theorem's reading (`_item`), whatever its name
    false_checks: Mapping[str, FalseRiskCheck] = field(default_factory=lambda: dict[str, FalseRiskCheck]())

    def __post_init__(self) -> None:
        self._at: str = self.now or utcnow()  # the run's clock and its cap, as the fields give them or their defaults
        self.now = self._at
        self.defs: Defs = dict(self.state.definitions)
        self.stats: Stats = {"seconds": defaultdict(float), "reader_calls": Counter(), "reader_batches": Counter()}
        self.lk = Lookups(
            self.client, self.cache, self.defs, self.settings.rev, now=self._at, max_closure=self.settings.max_closure
        )
        self._cap: int = self.settings.budget() if self.budget is None else self.budget
        self.budget = self._cap
        self.rows = {**self.extra_rows, **{r["theorem_id"]: r for r in self.state.pool}}
        self.ranked: list[Row] = []
        # empty until `rank` (or a resumed run's saved ranking) fills it
        self.rank_info: ranking.RankInfo = cast(ranking.RankInfo, {})
        self.looked: list[str] = []
        self.unchecked: list[str] = []  # the leaves in hand whose recheck the budget cut (`recheck`)

    # ------------------------------------------------------------------ readings

    def all_readings(self) -> Readings:
        return {**self.state.readings, **self.extra_readings, **self.readings}

    @property
    def from_catalog(self) -> bool:
        """A selection from the catalog only: no ranking, no lookups, no readings."""
        return self.settings.source == "catalog"

    @contextmanager
    def timed(self, stage: str) -> Generator[None, None, None]:
        t0 = time.monotonic()
        try:
            yield
        finally:
            self.stats["seconds"][stage] += time.monotonic() - t0

    def _save(self) -> None:
        if self.checkpoint is not None:
            self.checkpoint()

    def _read(self, kind: readers.Kind, xs: list[Candidate]) -> None:
        xs = [x for x in xs if x["theorem_name"] not in self.unreadable[kind]]
        stage = f"{kind} readings"
        for k in range(0, len(xs), READ_BATCH):
            part = xs[k : k + READ_BATCH]
            names = [x["theorem_name"] for x in part]
            calls = getattr(self.reader, "requests", None)
            before = calls.get(kind, 0) if calls is not None else 0
            with self.timed(stage):
                out = self.reader.read(kind, readers.batch_text(part, self.defs, kind), names)
            self.stats["reader_calls"][stage] += (calls.get(kind, 0) - before) if calls is not None else 1
            self.stats["reader_batches"][stage] += 1
            why: dict[str, str] = getattr(self.reader, "unreadable", None) or {}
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
                            self.readings[n] = {**self.state.readings[n]}
                    readers.merge_check(self.readings, out, readers.label(self.reader, "check"))
                case _:
                    assert_never(kind)
            self.events.append(
                {"what": kind, "n": len(part), **({"unread": len(part) - len(out)} if len(out) < len(part) else {})}
            )
            self._save()

    # ------------------------------------------------------------------ candidates

    def _item(self, r: Row, snap: Snapshot, rank: int | None) -> Candidate:
        x = checks.candidate(
            r,
            snap,
            self.defs,
            self.all_readings(),
            self.settings.rule,
            rank=rank,
            origin="window" if r.get("window") == self.settings.trial else "pool",
            broken=self.settings.platform_broken,
            max_closure=self.settings.max_closure,
        )
        check = self.false_checks.get(r["theorem_id"])
        if check is not None and x["reading"] is not None:
            x["reading"] = {**x["reading"], "false_risk_check": check}
        return x

    def items(self) -> list[Candidate]:
        """The candidate records of every row this run looked up, in lookup order. A row stopped at its closure is
        one (too many modules, a platform theorem); a row stopped because a definition it imports does not exist, or
        could not be fetched, is not: it is not counted as a lookup of its creator either."""
        resolved = {k: v for k, v in self.defs.items() if v}
        out: list[Candidate] = []
        for k, tid in enumerate(self.looked, 1):
            r = self.rows[tid]
            if (
                tid in self.snap["subs"]
                or tid in self.snap["detail"]
                or (r.get("preamble") is not None and _closure_out(r, resolved, self.settings.max_closure))
            ):
                out.append(self._item(r, self.snap, k))
        return out

    def recheck_items(self, ids: Iterable[str]) -> list[Candidate]:
        return [self._item(self.rows[t], self.recheck_snap, None) for t in ids if t in self.rows]

    def held(self) -> list[str]:
        """The leaves in hand, each once: the settings' (default lane, then moderate-hard), then the catalog's
        backlog."""
        out: list[str] = []
        for t in [*self.settings.in_hand, *self.settings.mh_in_hand, *self.backlog]:
            if t not in out:
                out.append(t)
        return out

    def candidates(self) -> list[Candidate]:
        """Every candidate of the run in candidate order: the leaves in hand as rechecked, then the lookups."""
        return self.recheck_items(self.held()) + self.items()

    def _budget_left(self, need: int = MIN_LEFT) -> bool:
        # the cap as it is now: a caller may lower `budget` after the run was made
        return self.client.requests + need <= (self._cap if self.budget is None else self.budget)

    # ------------------------------------------------------------------ steps

    def recheck(self) -> None:
        """The leaves in hand (default lane, moderate-hard, the backlog), fetched live again with their parent
        check. A backlog theorem may never have been looked up by a selection (one read for the catalog only): its
        definitions are resolved and its namespace's siblings fetched first, as a lookup would. When the budget runs
        out, the leaves not yet rechecked stay out (their checks are incomplete), are named in `unchecked`, and the
        run goes on (`p2m-select write` refuses such a run unless told to allow it)."""
        ids = self.held()
        rows = [self.rows[t] for t in ids if t in self.rows]
        held = set(self.backlog)
        done: set[str] = set()
        with self.timed("recheck"):
            try:
                for r in rows:
                    if r["theorem_id"] in held:
                        self.lk.walk_defs(r)
                        self.lk.ns(lean.namespace(r["theorem_name"]), self.recheck_snap)
                self.lk.refresh(rows, self.recheck_snap)
                for r in rows:
                    self.lk.parent(r, self.recheck_snap)
                    done.add(r["theorem_id"])
            except api.BudgetSpent:
                self.log("recheck: the request budget is spent; the leaves in hand not rechecked yet stay out")
        self.unchecked = [r["theorem_id"] for r in rows if r["theorem_id"] not in done]
        self._save()

    def rank(self) -> list[Row]:
        if self.from_catalog:
            self.ranked, self.rank_info = [], {"prescreened": {}, "scores": {}, "eligible": 0}
            return self.ranked
        rows = self.state.eligible(
            self.settings.per_ns, self.settings.per_ns_proven, [*self.settings.in_hand, *self.backlog], self.closed
        )
        young = {r["theorem_id"] for r in rows if r.get("window") == self.settings.trial}
        with self.timed("rank"):
            self.ranked, self.rank_info = ranking.rank(
                rows,
                self.state.yields,
                self.defs,
                self.state.readings,
                self.cache,
                self.now or self._at,
                young,
                max_closure=self.settings.max_closure,
            )
        self.rank_info["eligible"] = len(rows)
        return self.ranked

    def _usable_leaves(self) -> int:
        """The usable easy and moderate leaves a trial could take: at most `per_source` of each source."""
        n = Counter(x["source"] for x in self.items() if checks.usable(x))
        return sum(min(k, self.settings.per_source) for k in n.values())

    def lookups(self) -> str:
        """Look up and read the ranked rows chunk by chunk. Returns why it stopped: target, budget or rows (catalog:
        a selection from the catalog, which looks up nothing)."""
        if self.from_catalog:
            return "catalog"
        self.lk.lookahead(self.ranked)
        parented: set[str] = set()
        for k in range(0, len(self.ranked), CHUNK):
            with self.timed("lookups"):
                for r in self.ranked[k : k + CHUNK]:
                    if not self._budget_left():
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
            self._read("check", [x for x in its if checks.readable(x) and (rd := _em(x)) and not rd["checked_by"]])
            with self.timed("parent checks"):
                for x in self.items():
                    if checks.readable(x) and (rd := _em(x)) and rd["checked_by"] and x["theorem_id"] not in parented:
                        self.lk.parent(x["row"], self.snap)
                        parented.add(x["theorem_id"])
            self._save()
            if self._usable_leaves() >= self.settings.target:
                return "target"
        return "rows"

    def mh_fill(self) -> None:
        """The parent checks the fill still needs. The lookups check parents only for easy/moderate candidates, and
        a moderate-hard leaf is chosen only with a complete one. So while the trial and its reserves are short: the
        best moderate-hard candidates of the lookups without a parent check, one per source not yet taken, as many
        as leaves are missing, get theirs; then the fill is made again (a check may find a proved parent or an
        orphan). It ends when nothing is missing, no such candidate is left, or the budget is spent: a parent check
        may take as few as two requests, so it goes on to the last request, not to the lookups' margin."""
        if self.settings.disproof_lane:
            return  # its leaves are the shortlist's, rechecked with their parent check: no lookups to fill from
        tried: set[str] = set()
        while True:
            cands = self.candidates()
            f = choose.fill(cands, self.settings.size, self.settings.reserves, self.settings.per_source)
            taken = f["default"] + f["moderate_hard"] + f["reserves"]
            srcs = {x["source"] for x in taken}
            todo: list[Candidate] = []
            for x in choose.mh_candidates(self.items()):
                if len(taken) + len(todo) >= self.settings.target:
                    break
                if not x["parent_checked"] and x["theorem_id"] not in tried and x["source"] not in srcs:
                    todo.append(x)
                    srcs.add(x["source"])
            if not todo:
                return
            try:
                with self.timed("parent checks"):
                    for x in todo:
                        if not self._budget_left(1):
                            return
                        tried.add(x["theorem_id"])
                        self.lk.parent(x["row"], self.snap)
            except api.BudgetSpent:
                return
            finally:
                self._save()

    def mh_parent(self, k: int) -> None:
        """The parent check of the best `k` moderate-hard candidates from the lookups that do not have one yet, beyond
        those `mh_fill` checks. An optional step: the moderate-hard leaves in hand are parent-checked by the
        recheck."""
        xs = [x for x in choose.mh_candidates(self.items()) if not x["parent_checked"]][:k]
        with self.timed("parent checks"):
            for x in xs:
                self.lk.parent(x["row"], self.snap)
        self._save()

    def run(self, mh_parent: int = 0) -> Result:
        self.recheck()
        self.rank()
        why = self.lookups()
        self.mh_fill()
        if mh_parent:
            self.mh_parent(mh_parent)
        return self.result(why)

    def result(self, stopped: str = "rows") -> Result:
        its = self.items()
        # a leaf in hand this attempt's budget left unchecked stays out, whatever an earlier attempt's snapshot holds
        cut = set(self.unchecked)
        rc = self.recheck_items([t for t in self.held() if t not in cut])
        pick = choose.disproof_fill if self.settings.disproof_lane else choose.fill
        f = pick(rc + its, self.settings.size, self.settings.reserves, self.settings.per_source)
        out: Result = {
            "stopped": stopped,
            "ranking": self.rank_info,
            "ranked": [r["theorem_id"] for r in self.ranked],
            "lookups": dict(self.lk.counts),
            "requests": self.client.requests,
            "items": its,
            "recheck": rc,
            "assign": {"default": f["default"], "reserves": f["reserves"], "shortfall": f["shortfall"]},
            "moderate_hard": f["moderate_hard"],
            "readings": self.readings,
            "usable": [x for x in its if checks.usable(x)],
            "unreadable": {k: dict(v) for k, v in self.unreadable.items()},
            "unchecked": list(self.unchecked),
        }
        if self.settings.disproof_lane:
            out["disproof_lane"] = True
        return out


def _em(x: Candidate) -> Reading | None:
    """The candidate's reading when it is an easy or moderate one, else None."""
    rd = x["reading"]
    return rd if rd and rd["class"] in rubric.DEFAULT_CLASSES else None


def _closure_out(r: Row, defs: Mapping[str, Definition | None], max_closure: int) -> bool:
    from .lean import closure_out

    return bool(closure_out(r, defs, max_closure=max_closure))


def skip_counts(counts: Mapping[str, int]) -> dict[str, int]:
    return dict(Counter({k.split(":", 1)[1]: v for k, v in counts.items() if k.startswith("skip:")}))
