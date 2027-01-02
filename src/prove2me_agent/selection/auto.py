# SPDX-License-Identifier: Apache-2.0
"""One automatic selection (`p2m-select auto`): a whole trial from the catalog and the gateway's task list, rechecked
live, written as a root `p2m-runtime post` reads. It refreshes nothing, reads nothing new and writes no git.

The trial is `rules.size` leaves: `rules.new` new ones from the catalog and `rules.retries` leaves an earlier trial
failed, plus the calibration leaf on its own scaffold in its own plan.

1. **Taken** (`taken.py`), derived: the leaves of every task on the gateway's list, the catalog's `tried` marks, the
   leaf register, and the old selection state's `taken` (or its frozen export). A theorem named by any of them is
   never a new leaf.
2. **The new half's pool** (`new_pool`): every open theorem of the catalog with a reading, out with the first reason
   that applies: the catalog's static screen, not read, read from shortened definitions, trivial, a false-statement
   risk, taken, in the rules' `platform_broken`, its statement declares its own definitions, a catalog live-check
   mark that failed only for good (`permanent_recheck_out`: unresolved definitions, a closure over the rules'
   `max_closure`). Easy and moderate also
   need a check reading; they are ordered not-uncertain first, then fewer definition modules, then the id.
   Moderate-hard: the catalog's backlog order (`catalog.backlog`: `long_chain` the only hard signal). Hard, the last
   class, only with the rules' `hard_fallback` (`hard_pool`): the summary's grade "hard" (two hard signals and an easy
   marker), check-read, in the backlog's order for moderate-hard.
3. **The retry half's order** (`retry.rank`): the leaf register's leaves, by the chance that a retry proves them.
4. **The live recheck** (`recheck.py`) of the candidates in order: every eligible easy and moderate one, then the
   moderate-hard ones, then the hard ones (the same list, `new_max` counting both), `recheck.new_window` at a time
   while the half or its reserves are short or a chosen leaf is an orphan (a non-orphan may come later), up to
   `recheck.new_max`; the retries `recheck.retry_window` at a time as the picks need them, up to `recheck.retry_max`.
   A candidate that fails is replaced by the next.
5. **The picks**: the new half by the package's fill (`choose.fill`: every usable easy leaf, then moderate, then
   moderate-hard, then hard with `hard_fallback`, non-orphans first within a class, at most `per_source`
   easy/moderate leaves a source and one moderate-hard or hard, only from a source that gives no other), then its
   reserves; the retries in order, passing over one that failed the recheck, has an open task or whose source (the
   name's first part) the trial already has, then their reserves.
6. **Short**: a new half the candidates cannot fill is filled with more retries, in the same order and under the same
   recheck limits, up to the trial's size; a retry half that is short leaves the trial smaller. The trial is written
   all the same when it has a new leaf and at least `min_leaves` leaves (half the size, rounded up), and `auto.json`
   says how short each half is (`shortfall`, `short`). Otherwise nothing is written but `auto.json`, which says why
   and how much supply is left. `auto.json` also counts where the new half's candidates went (`new_half`: the pool,
   the rechecked ones, the failures by cause, the ones never reached and why the recheck stopped).
7. **The root** (`write_root`): the new leaves' selections (`raw/<date>-t<N>` for easy/moderate, `raw/<date>-t<N>mh`
   for moderate-hard, by `post/trialwrite`, which also appends them to `leaves.jsonl`), the earlier selections the
   retries and the calibration leaf come from (copied), `trials/t<N>.json` (the settings the poster checks the plans
   against; its `approved` is the line given, else null) and two plans: `plans/t<N>-mh.json`, every leaf but the
   calibration leaf on the rules' scaffold at the moderate-hard cap, a tighter block cap for the classes whose cap is
   lower, the retries in lane `continuation` (carry); `plans/t<N>.json`, the calibration leaf (campaign part
   "calibration leaf"). And `auto.json`: the picks, the reserves, what was passed over and why, the class source of
   each retry, the supply left, the requests, and the rules file's sha256.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from prove2me_agent.runtime import compute
from prove2me_agent.runtime.post.registry import Registry, leaf_id

from . import catalog, choose, lean, rubric
from .autorules import Rules
from .recheck import Checker, Item, failed, is_new
from .retry import ClassSource, Progress, Ranked, class_of, declares_definitions, rank
from .shapes import Candidate, Readings, Row
from .taken import Taken
from .trialtools.catalog_read import grade

Json = dict[str, Any]
SCHEMA = "p2m-auto/1"
EM = ("easy", "moderate")
TRIAL_OF_SELECTION = re.compile(r"-t(\d+)(?:mh)?$")


class Short(RuntimeError):
    """A trial the candidates cannot make: nothing to post."""


def leaf_of(tid: str) -> str:
    return "p2m-" + tid.replace("-", "")[:6]


COUNTED = re.compile(r"^(?:bench-)?t(\d+)(?:-|$)")


def counted_trials(task_leaves: Mapping[str, Iterable[str]], first: int) -> frozenset[str]:
    """The trials whose runs the retry half reads: t<N> and bench-t<N>-..., N >= `first`."""
    out: set[str] = set()
    for ts in task_leaves.values():
        for t in ts:
            m = COUNTED.match(t)
            if m and int(m[1]) >= first:
                out.add(t)
    return frozenset(out)


def source_of(name: str) -> str:
    """A retry's source, as the trial's one-per-source pass reads it: the name's first part."""
    return name.split(".")[0]


# ---------------------------------------------------------------------- inputs


def read_entries(folder: Path, lines: list[Json] | None = None) -> dict[str, Json]:
    """A catalog folder's `readings/` as entries by theorem id, as written (not_read and shortened ones included: their
    reason is recorded), from `lines` when given (`catalog.readings_lines`, read once for the catalog too). A later
    line for a theorem replaces an earlier one."""
    out: dict[str, Json] = {}
    for x in catalog.readings_lines(folder) if lines is None else lines:
        if isinstance(x, dict) and isinstance(x.get("theorem_id"), str):  # pyright: ignore[reportUnnecessaryIsInstance]
            out[str(x["theorem_id"])] = x
    return out


@dataclass(kw_only=True)
class Inputs:
    rules: Rules
    cat: catalog.Catalog
    entries: dict[str, Json]  # the catalog's readings entries, by theorem id
    attempted: dict[str, Json]  # <catalog>/attempted/readings, by theorem id ({} when there is none)
    attempted_rows: dict[str, Row]
    attempted_closed: frozenset[str]  # the attempted catalog's theorems no longer open
    tasks: list[Json]
    tasks_fetched: str | None
    registry: Registry | None
    selections: Path | None  # a folder of earlier selections: <name>/selection.json (+ mirror/)
    taken: Taken
    trial: int
    now: str
    open_leaves: dict[str, set[str]]  # the leaves of running trials (`tasklist.running_leaves`)
    task_selections: dict[str, str]
    registry_text: str = ""  # the register as read: the file's lines and the campaigns' lines it lacked
    register_from_campaigns: list[str] = field(default_factory=list[str])  # the leaf ids the campaigns added

    @property
    def folder_date(self) -> str:
        return self.now[:10]

    def leaf(self, tid: str) -> str:
        """A new leaf's id, as the register will give it (`registry.leaf_id`)."""
        if self.registry is None:
            return leaf_of(tid)
        return self.registry.id_of(tid) or leaf_id(tid, self.registry.taken)


def readings_by_name(entries: Mapping[str, Json]) -> Readings:
    """The catalog's readings by theorem name (what `checks.candidate` and `catalog.backlog` look a reading up by)."""
    return {
        str(e["theorem_name"]): e["reading"] for e in entries.values() if e.get("reading") and not e.get("not_read")
    }


# ---------------------------------------------------------------------- the new half


@dataclass
class NewPool:
    easy: list[str] = field(default_factory=list[str])
    moderate: list[str] = field(default_factory=list[str])
    moderate_hard: list[str] = field(default_factory=list[str])
    hard: list[str] = field(default_factory=list[str])  # the last class (`hard_pool`; only with `hard_fallback`)
    out: dict[str, str] = field(default_factory=dict[str, str])  # theorem id -> why it is out (an easy/moderate one)
    reasons: Counter[str] = field(default_factory=Counter[str])  # every class: why out, counted
    only_state: list[str] = field(default_factory=list[str])  # refused only because the old state marks them taken

    def order(self) -> list[tuple[str, str]]:
        return (
            [(t, "easy") for t in self.easy]
            + [(t, "moderate") for t in self.moderate]
            + [(t, "moderate-hard") for t in self.moderate_hard]
            + [(t, "hard") for t in self.hard]
        )


def _why_out(inp: Inputs, tid: str, e: Mapping[str, Any]) -> str | None:
    st = inp.cat.status.get(tid)
    if st is not None and st["screen"]:
        return "static screen: " + st["screen"]
    rd: Mapping[str, Any] | None = e.get("reading")
    if e.get("not_read") or not rd:
        return "not read"
    if e.get("defs_shortened"):
        return "read from shortened definitions"
    if rd.get("trivial"):
        return "trivial"
    if rd.get("false_risk"):
        return "false-statement risk"
    w = _why_out_row(inp, tid)
    return w if w is not None else permanent_recheck_out(e.get("live_check"), inp.rules.max_closure)


PERMANENT_UNRESOLVED = "live recheck: unresolved definitions"
PERMANENT_CLOSURE = "live recheck: closure over the module limit"


def permanent_recheck_out(mark: Mapping[str, Any] | None, max_closure: int) -> str | None:
    """Why a catalog `live_check` mark keeps a theorem out for good, or None. Only a mark whose every flag is a
    permanent cause counts: a definition that does not exist (its lookup answered, and the mark's `defs_failed`
    does not name it: a failed lookup may succeed later), or a closure larger than the rules' `max_closure` (the flag
    names the module count, so a limit raised to it or above lets the theorem back in). The live check joins all
    closure problems into one "closure: a; b" flag, cut at 120 characters; every part must be one of the two, and a
    part it cannot read counts as a cause that may change. Any other flag (a status, a submission, a parent) excludes
    nothing; so does a mark that passed, and an unresolved definition in a mark without `defs_failed`."""
    m = mark or {}
    flags = [str(f) for f in cast(list[object], m.get("out") or [])]
    if not flags:
        return None
    lookup_failed = m.get("defs_failed")
    causes: set[str] = set()
    for f in flags:
        if not f.startswith("closure: "):
            return None
        for part in f.removeprefix("closure: ").split("; "):
            u = lean.UNRESOLVED_FLAG_RE.fullmatch(part)
            if u is not None:
                if not isinstance(lookup_failed, list) or u[1] in cast(list[object], lookup_failed):
                    return None
                causes.add(PERMANENT_UNRESOLVED)
                continue
            need = lean.closure_need(part)
            if need is None or need[0] <= max_closure:
                return None
            causes.add(PERMANENT_CLOSURE)
    return PERMANENT_UNRESOLVED if PERMANENT_UNRESOLVED in causes else PERMANENT_CLOSURE


def _why_out_row(inp: Inputs, tid: str) -> str | None:
    """The exclusions that need no reading of the theorem's own (a row without an entry goes through them too)."""
    srcs = inp.taken.sources(tid)
    if srcs:
        return "taken (" + ", ".join(sorted(srcs)) + ")"
    if tid in inp.rules.platform_broken:
        return "platform_broken"
    r = inp.cat.rows.get(tid) or {}
    if (r.get("created_by_username") or "") in inp.rules.own_accounts:
        return "one of our own accounts"
    if declares_definitions(r):
        return "declares its own definitions"
    return None


def new_pool(inp: Inputs) -> NewPool:
    pool = NewPool()
    live = inp.cat.open_now()
    excluded: set[str] = set()
    for tid in sorted(live):
        e = inp.entries.get(tid)
        if e is None:
            # No entry of its own: the backlog may still find it a reading by its name (another theorem's), so it
            # goes through the exclusions that need no reading; a taken theorem is never new.
            w = _why_out_row(inp, tid)
            if w is not None:
                excluded.add(tid)
                if w == "taken (state)":
                    pool.only_state.append(tid)
            continue
        rd: Mapping[str, Any] | None = e.get("reading")
        w = _why_out(inp, tid, e)
        if w is not None:
            excluded.add(tid)
        if w == "taken (state)":
            pool.only_state.append(tid)
        if not rd or not isinstance(rd.get("signals"), list):
            continue
        try:
            cl = rubric.classify(cast(list[str], rd["signals"]))
        except ValueError:
            continue
        if cl in EM and w is None and not rd.get("checked_by"):
            w = "no check reading"
        if w is not None:
            if cl in (*EM, "moderate-hard"):
                pool.reasons[w.split(" (")[0]] += 1
            if cl in EM:
                pool.out[tid] = w
            continue
        if cl in EM:
            (pool.easy if cl == "easy" else pool.moderate).append(tid)
    defs_of = {
        t: sum(m.startswith("Definitions.") for m in lean.imports((inp.cat.rows.get(t) or {}).get("preamble") or ""))
        for t in [*pool.easy, *pool.moderate]
    }
    for xs in (pool.easy, pool.moderate):
        xs.sort(key=lambda t: (bool(cast(Json, inp.entries[t]["reading"]).get("uncertain")), defs_of[t], t))
    bl = catalog.backlog(
        inp.cat,
        readings_by_name(inp.entries),
        inp.cat.rows,
        excluded,
        1_000_000,
        max_closure=inp.rules.max_closure,
        own_accounts=inp.rules.own_accounts,
    )
    pool.moderate_hard = [x["theorem_id"] for x in bl if x["reading_class"] == "moderate-hard"]
    if inp.rules.hard_fallback:
        pool.hard = hard_pool(inp)
    return pool


def hard_ready(e: Mapping[str, Any]) -> bool:
    """A catalog entry of the hard class, by its reading alone: the summary's grade "hard" (two hard signals and an
    easy marker: `catalog_read.grade`), check-read (`checked_by`), not from shortened definitions (as for every class:
    `_why_out`), never too wide to check or re-read, not trivial, no false-statement risk."""
    rd: Mapping[str, Any] | None = e.get("reading")
    if not rd or e.get("not_read") or e.get("too_wide_to_check") or e.get("too_wide_to_reread"):
        return False
    if not rd.get("checked_by") or rd.get("trivial") or rd.get("false_risk"):
        return False
    if e.get("defs_shortened"):
        return False
    signals = rd.get("signals")
    if not isinstance(signals, list):
        return False
    try:
        return grade(cast(list[str], signals)) == "hard"
    except ValueError:
        return False


def hard_pool(inp: Inputs) -> list[str]:
    """The hard class's candidates, in order: the open theorems whose entry is `hard_ready`, through the new
    half's exclusions (`_why_out`: the screen, taken, `platform_broken`, own definitions, our accounts, a live-check
    mark that failed for good) and the backlog's (the screen now, a closure already known to be over `max_closure`);
    ordered as the backlog orders the moderate-hard ones: not uncertain first, then fewer definition modules, then the
    id. The recheck looks a reading up by name (`readings_by_name`): a theorem whose name gives another entry's reading
    is left out, so the reading the fill sees is the one qualified here."""
    r = inp.rules
    by_name = readings_by_name(inp.entries)
    out: list[tuple[bool, int, str]] = []
    for tid in sorted(inp.cat.open_now()):
        e = inp.entries.get(tid)
        row = inp.cat.rows.get(tid)
        if e is None or row is None or not hard_ready(e) or _why_out(inp, tid, e) is not None:
            continue
        if by_name.get(str(e["theorem_name"])) is not e["reading"]:
            continue
        if catalog.current_screen(inp.cat, row, r.own_accounts) or catalog.closure_over(row, {}, r.max_closure):
            continue
        rd = cast(Json, e["reading"])
        defs = sum(m.startswith("Definitions.") for m in lean.imports(row.get("preamble") or ""))
        out.append((bool(rd.get("uncertain")), defs, tid))
    return [t for _, _, t in sorted(out)]


def candidate_row(r: Row) -> Row:
    out = dict(r)
    out.pop("prerank", None)
    out.pop("window", None)
    return out


# ---------------------------------------------------------------------- the retry half


def retry_candidates(inp: Inputs) -> list[Json]:
    """{leaf, theorem_id, name} of every leaf a retry may come from: the register's (first lines), else the task
    list's (theorem ids unknown)."""
    if inp.registry is not None:
        return [
            {"leaf": lid, "theorem_id": x.get("theorem_id"), "name": x.get("theorem")}
            for lid, x in inp.registry.first_lines().items()
        ]
    names: dict[str, str] = {}
    for t in inp.tasks:
        lb: Mapping[str, Any] = t.get("labels") or {}
        lid = lb.get("leaf")
        if isinstance(lid, str):
            names.setdefault(lid, "")
    return [{"leaf": lid, "theorem_id": None, "name": n} for lid, n in sorted(names.items())]


def retry_classes(inp: Inputs) -> dict[str, tuple[str, ClassSource]]:
    out: dict[str, tuple[str, ClassSource]] = {}
    for src, entries in (("catalog", inp.entries), ("attempted", inp.attempted)):
        for tid, e in entries.items():
            rd = e.get("reading")
            if not isinstance(rd, dict) or e.get("not_read"):
                continue
            try:
                out[tid] = (class_of(cast(Json, rd)), cast(ClassSource, src))
            except (ValueError, TypeError):
                continue
    return out


def retry_order(inp: Inputs, runs: list[Json]) -> tuple[list[Ranked], dict[str, str]]:
    cands = retry_candidates(inp)
    closed = inp.cat.closed() | inp.attempted_closed  # either catalog: a theorem the main one never listed open
    rows = {**inp.attempted_rows, **inp.cat.rows}
    rejected = set(inp.rules.platform_broken) | {
        str(c["theorem_id"])
        for c in cands
        if c["theorem_id"] and declares_definitions(rows.get(str(c["theorem_id"])) or {})
    }
    r = rank(
        cands,
        runs,
        classes=retry_classes(inp),
        open_leaves=inp.open_leaves,
        closed=closed,
        rejected=rejected,
        calibration=inp.rules.calibration["leaf"],
        max_trials=inp.rules.retry["max_trials"],
        half_closed=inp.rules.retry["half_closed"],
    )
    return r["order"], r["out"]


def earlier_selection(inp: Inputs, lid: str) -> str | None:
    """The selection a retried leaf runs from: its first register line's, else its earliest task's."""
    if inp.registry is not None:
        x = inp.registry.first_lines().get(lid)
        if x and x.get("selection"):
            return str(x["selection"])
    return inp.task_selections.get(lid)


def earlier_record(inp: Inputs, lid: str, snap: str | None) -> Json | None:
    """The leaf's record in its earlier selection (with its row's texts), else None."""
    if inp.selections is None or snap is None:
        return None
    f = inp.selections / snap / "selection.json"
    if not f.is_file():
        return None
    sel = cast(Json, json.loads(f.read_text(encoding="utf-8")))
    first = inp.registry.first_lines().get(lid) if inp.registry is not None else None
    tid = first.get("theorem_id") if first else None
    for x in [*sel.get("leaves", []), *sel.get("moderate_hard", []), *sel.get("reserves", [])]:
        if not isinstance(x, dict) or "preamble" not in x:
            continue
        y = cast(Json, x)
        if y.get("leaf_id") == lid or (tid is not None and y.get("theorem_id") == tid):
            return y
    return None


def retry_row(inp: Inputs, r: Ranked) -> Row | None:
    """The row a retry is rechecked against: its earlier selection's record, else the catalog's (or the attempted
    catalog's) row."""
    rec = earlier_record(inp, r["leaf"], earlier_selection(inp, r["leaf"]))
    if rec is not None:
        return cast(
            Row,
            {
                "theorem_id": rec["theorem_id"],
                "theorem_name": rec["theorem_name"],
                "theorem_title": rec.get("title"),
                "created_by_username": rec.get("created_by"),
                "created_at": rec.get("created_at"),
                "preamble": rec["preamble"],
                "formal_statement": rec["formal_statement"],
                "natural_language_statement": rec.get("natural_language_statement"),
                "mathlib_rev": rec.get("mathlib_rev"),
                "status": "Open",
            },
        )
    tid = r["theorem_id"]
    row = (inp.cat.rows.get(tid) or inp.attempted_rows.get(tid)) if tid else None
    return candidate_row(row) if row and row.get("preamble") else None


# ---------------------------------------------------------------------- the choice


@dataclass
class Choice:
    """What a run chose and why (the record `auto.json` writes)."""

    new: list[Candidate] = field(default_factory=list[Candidate])
    new_reserves: list[Candidate] = field(default_factory=list[Candidate])
    retries: list[Json] = field(default_factory=list[Json])
    retry_reserves: list[Json] = field(default_factory=list[Json])
    skipped: dict[str, str] = field(default_factory=dict[str, str])  # retries passed over
    recheck_out: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    not_rechecked: list[str] = field(default_factory=list[str])  # candidates the recheck could not check
    items: dict[str, Item] = field(default_factory=dict[str, Item])
    rechecked_mh: int = 0
    rechecked_hard: int = 0
    hard_chosen: int = 0  # hard new leaves taken (the rules' `hard_fallback`)
    rechecked_retries: int = 0
    shortfall: dict[str, int] = field(default_factory=dict[str, int])
    new_stopped: str = ""  # why the new half's recheck stopped (`new_half` in the record)


def _check(ch: Choice, checker: Checker, row: Row, lid: str, half: str) -> Item | None:
    if lid in ch.items:
        return ch.items[lid]
    x = checker.check(row, lid, half)
    if x is None:
        ch.not_rechecked.append(lid)
        return None
    ch.items[lid] = x
    why = failed(x)
    if why:
        ch.recheck_out[lid] = why
    return x


def _passed(ch: Choice) -> list[Candidate]:
    return [
        x["candidate"] for lid, x in ch.items.items() if is_new(x) and lid not in ch.recheck_out and "candidate" in x
    ]


def _fillable(ch: Choice, pool: NewPool) -> list[Candidate]:
    """The passed candidates the fill may take: a hard one only when its theorem is in the hard pool (`hard_pool`
    qualified it by id; the recheck reads a reading by name, and another theorem of the name may have given it)."""
    hard = set(pool.hard)
    return [x for x in _passed(ch) if not ((rd := x["reading"]) and rd["class"] == "hard") or x["theorem_id"] in hard]


def choose_new(inp: Inputs, pool: NewPool, checker: Checker, ch: Choice) -> None:
    r = inp.rules
    want = r.new + r.reserves["new"]
    rows = inp.cat.rows
    for tid, cl in pool.order():
        if cl in EM:
            _check(ch, checker, candidate_row(rows[tid]), inp.leaf(tid), f"new {cl}")
    # the hard candidates (only with `hard_fallback`) continue the moderate-hard ones: the same windows, `new_max`
    # counting both, so a hard one is rechecked only once every moderate-hard one was
    hard = r.hard_fallback
    n_mh = len(pool.moderate_hard)
    mh = [*pool.moderate_hard, *pool.hard]
    what = "moderate-hard and hard" if hard else "moderate-hard"
    k = 0
    while True:
        f = choose.fill(_fillable(ch, pool), r.new, r.reserves["new"], r.per_source, hard=hard)
        chosen = f["default"] + f["moderate_hard"]
        full = len(chosen) + len(f["reserves"]) >= want
        if full and not any(x["orphan"] for x in chosen):
            ch.new_stopped = "the half and its reserves are full, without an orphan"
            break
        if k >= len(mh):
            ch.new_stopped = "every candidate was rechecked"
            break
        if k >= r.recheck["new_max"]:
            ch.new_stopped = f"the recheck's {r.recheck['new_max']} {what} candidates (new_max)"
            break
        stop = min(k + r.recheck["new_window"], len(mh), r.recheck["new_max"])
        for i in range(k, stop):
            cl = "moderate-hard" if i < n_mh else "hard"
            _check(ch, checker, candidate_row(rows[mh[i]]), inp.leaf(mh[i]), f"new {cl}")
        ch.rechecked_mh = min(stop, n_mh)
        ch.rechecked_hard = sum(1 for t in pool.hard if inp.leaf(t) in ch.items)  # answered, not only scheduled
        k = stop
        if getattr(checker, "spent", False):
            ch.new_stopped = "the request budget is spent"
            break
    if getattr(checker, "spent", False):  # also when it ran out in the easy and moderate pass
        ch.new_stopped = "the request budget is spent"
    f = choose.fill(_fillable(ch, pool), r.new, r.reserves["new"], r.per_source, hard=hard)
    ch.new = f["default"] + f["moderate_hard"]
    ch.new_reserves = f["reserves"]
    ch.hard_chosen = sum(1 for x in ch.new if (rd := x["reading"]) and rd["class"] == "hard")
    ch.shortfall["new"] = max(0, r.new - len(ch.new))


def _selection_missing(inp: Inputs, lid: str) -> str | None:
    """The earlier selection a retry would run from when `--selections` is given and does not hold it, else None."""
    snap = earlier_selection(inp, lid)
    if snap is None or inp.selections is None or (inp.selections / snap / "selection.json").is_file():
        return None
    return snap


def choose_retries(
    inp: Inputs, order: list[Ranked], prog: Mapping[str, Progress], checker: Checker, ch: Choice
) -> None:
    """The retries, in order: the retry half, then as many more as the new half is short (the trial's size is the
    limit), then the reserves. The recheck's windows and `retry_max` bound them all."""
    r = inp.rules
    want = r.retries + ch.shortfall.get("new", 0)  # the places a short new half (`choose_new`) left open as well
    used = {source_of(x["theorem_name"]) for x in ch.new}
    win, cap = r.recheck["retry_window"], r.recheck["retry_max"]
    # Passed over before the windows, so they spend no request and no place under `retry_max`: a retry whose earlier
    # selection is not under --selections, and one of class trivial (the poster refuses that class in a plan).
    eligible: list[tuple[int, Ranked]] = []
    for place, o in enumerate(order, 1):
        missing = _selection_missing(inp, o["leaf"])
        if missing:
            ch.skipped[o["leaf"]] = f"earlier selection not found ({missing} is not under --selections)"
        elif o["class_"] == "trivial":
            ch.skipped[o["leaf"]] = "class trivial: the poster refuses it"
        else:
            eligible.append((place, o))
    checked_to = 0
    for i, (place, o) in enumerate(eligible, 1):
        if len(ch.retries) >= want and len(ch.retry_reserves) >= r.reserves["retries"]:
            break
        lid = o["leaf"]
        if i > checked_to:
            if checked_to >= cap:
                ch.skipped[lid] = f"place {place}: past the recheck's {cap} retries"
                break
            stop = min(checked_to + win, cap, len(eligible))
            for _, oo in eligible[checked_to:stop]:
                row = retry_row(inp, oo)
                if row is None:
                    ch.recheck_out[oo["leaf"]] = ["no row for the recheck (no earlier record, not in the catalog)"]
                    continue
                _check(ch, checker, row, oo["leaf"], f"failed {earlier_selection(inp, oo['leaf'])}")
            ch.rechecked_retries = stop
            checked_to = stop
        if lid in ch.recheck_out:
            ch.skipped[lid] = "failed the live recheck: " + "; ".join(ch.recheck_out[lid])
            continue
        item = ch.items.get(lid)
        if item is None:
            ch.skipped[lid] = "not rechecked"
            continue
        if lid in inp.open_leaves:
            ch.skipped[lid] = "a task is open"
            continue
        if source_of(o["name"]) in used:
            ch.skipped[lid] = "its source is in the trial already"
            continue
        snap = earlier_selection(inp, lid)
        if snap is None:
            ch.skipped[lid] = "no earlier selection known (not in the register or the task labels)"
            continue
        used.add(source_of(o["name"]))
        p = prog.get(lid)
        rec: Json = {
            "leaf": lid,
            "place": place,
            "theorem_id": item.get("theorem_id") or o["theorem_id"],
            "name": o["name"],
            "class": o["class_"],
            "class_source": o["class_source"],
            "selection": snap,
            "trials": o["trials"],
            "frac": o["frac"],
            "orphan": bool(item.get("orphan")),
            "orphan_parents": item.get("orphan_parents") or [],
            "closure": item.get("closure_now") or [],
            "best": p["best"] if p else "no run in the task list",
            "gpu_h": p["gpu_h"] if p else 0.0,
        }
        (ch.retries if len(ch.retries) < want else ch.retry_reserves).append(rec)
    ch.shortfall["retries"] = max(0, r.retries - len(ch.retries))
    ch.shortfall["trial"] = max(0, r.size - len(ch.new) - len(ch.retries))


def short(rules: Rules, ch: Choice) -> Json | None:
    """How the choice is short of the rules' trial (None: it is not): the numbers, whether it is written all the same
    (`posts`: a new leaf, and at least `min_leaves` leaves) and the one sentence every record of the run carries."""
    n_new, n_retries = len(ch.new), len(ch.retries)
    n = n_new + n_retries
    k_new, k_all = max(0, rules.new - n_new), max(0, rules.size - n)
    if not k_new and not k_all:
        return None
    floor = rules.min_leaves
    parts: list[str] = []
    if k_new:
        parts.append(f"the new half is {k_new} short ({n_new} of {rules.new})")
        extra = max(0, n_retries - rules.retries)
        if extra:
            more = "1 more retry fills" if extra == 1 else f"{extra} more retries fill"
            parts.append(f"{more} {'it' if extra == k_new else 'part of it'}")
    if n_retries < rules.retries:
        parts.append(f"the retry half is {rules.retries - n_retries} short ({n_retries} of {rules.retries})")
    text = ", ".join(parts) + f": {n} of {rules.size} leaves"
    posts = n_new > 0 and n >= floor
    if not n_new:
        text += "; no new leaf, so there is no selection to write"
    elif n < floor:
        text += f"; under the {floor} a trial is written with"
    return {
        "new": k_new,
        "retries": max(0, rules.retries - n_retries),
        "retries_for_new": max(0, n_retries - rules.retries),
        "leaves": n,
        "size": rules.size,
        "min_leaves": floor,
        "posts": posts,
        "text": text,
    }


# ---------------------------------------------------------------------- where the new half's candidates went

OTHER_CAUSE = "another flag"


def cause(why: Iterable[str]) -> str:
    """One cause for a candidate the live recheck failed (`recheck.failed` gives every reason; the first of these
    that applies), so that the causes add up to the failures."""
    reasons = list(why)
    if "status None" in reasons:  # the theorem's detail was not read (a failed request), not a closed theorem
        return "status not read"
    if any(w.startswith("status ") for w in reasons):
        return "no longer open"
    if any(w.startswith("statement changed") for w in reasons):
        return "statement changed or not read"
    if any(w.startswith("closure:") for w in reasons):
        return "definitions closure"
    if any("submission(s) on prove2me" in w for w in reasons):
        return "a submission on prove2me"
    if any(w.startswith("parent ") for w in reasons):
        return "parent proved or not checked"
    if any(w.startswith("likely proved by reuse") for w in reasons):
        return "likely proved by reuse"
    return OTHER_CAUSE


def new_half(inp: Inputs, pool: NewPool, ch: Choice) -> Json:
    """Where the new half's candidates went, as counts (the record a short run is read by, with no work folder
    left): the pool by class, the ones rechecked, failed (by cause), passed, chosen and kept as reserves, the ones
    that passed and were not taken (by reason), the ones never rechecked, and why the recheck stopped."""
    lids = {inp.leaf(tid): cl for tid, cl in pool.order()}
    checked = [lid for lid in lids if lid in ch.items]
    failed_ = [lid for lid in checked if lid in ch.recheck_out]
    passed = _passed(ch)
    taken = {x["theorem_id"] for x in [*ch.new, *ch.new_reserves]}
    usable = {x["theorem_id"] for x in choose.fill_order(_fillable(ch, pool), hard=inp.rules.hard_fallback)}
    left: Counter[str] = Counter()
    for x in passed:
        if x["theorem_id"] in taken:
            continue
        if x["theorem_id"] not in usable:
            left["not usable by the fill"] += 1
        elif len(ch.new) >= inp.rules.new and len(ch.new_reserves) >= inp.rules.reserves["new"]:
            left["the half and its reserves were full"] += 1
        else:
            left["its source gave its leaves already (per_source)"] += 1
    no_answer = sum(1 for lid in ch.not_rechecked if lid in lids)
    by_class = {"easy": len(pool.easy), "moderate": len(pool.moderate), "moderate-hard": len(pool.moderate_hard)}
    hard: Json = {}
    if inp.rules.hard_fallback:  # a run without the flag writes the record it always wrote
        by_class["hard"] = len(pool.hard)
        hard = {"chosen_hard": ch.hard_chosen}
    return {
        "wanted": inp.rules.new,
        "pool": by_class,
        "rechecked": len(checked),
        "failed": len(failed_),
        "failed_by_cause": dict(sorted(Counter(cause(ch.recheck_out[lid]) for lid in failed_).items())),
        "passed": len(passed),
        "passed_orphans": sum(1 for x in passed if x["orphan"]),
        "chosen": len(ch.new),
        "reserves": len(ch.new_reserves),
        "passed_not_taken": dict(sorted(left.items())),
        "not_rechecked": {
            "no answer (budget spent, or no recorded result)": no_answer,
            "never reached": len(lids) - len(checked) - no_answer,
        },
        "stopped": ch.new_stopped,
        **hard,
    }


# ---------------------------------------------------------------------- supply


def supply(inp: Inputs, pool: NewPool, ch: Choice, order: list[Ranked], *, rechecked: bool = True) -> Json:
    """What is left after this trial: the new candidates not taken and not failed, by class and orphan status (the
    status only the live recheck knows: `unknown` for one not rechecked, and for all of them in a run without a
    recheck), and the eligible retries left (their reserves counted). The static screen is the catalog status' recorded
    one."""
    taken = {x["theorem_id"] for x in ch.new}
    out: Json = {}
    classes = [("easy", pool.easy), ("moderate", pool.moderate), ("moderate-hard", pool.moderate_hard)]
    if inp.rules.hard_fallback:  # a run without the flag writes the record it always wrote
        classes.append(("hard", pool.hard))
    for cl, ids in classes:
        c: Counter[str] = Counter()
        for tid in ids:
            lid = inp.leaf(tid)
            if tid in taken or lid in ch.recheck_out:
                continue
            x = ch.items.get(lid) if rechecked else None
            c["unknown" if x is None else "orphan" if x.get("orphan") else "non_orphan"] += 1
        out[cl] = {"non_orphan": c["non_orphan"], "orphan": c["orphan"], "unknown": c["unknown"]}
    out["new_total"] = sum(cast(Json, out[k])[s] for k, _ in classes for s in ("non_orphan", "orphan", "unknown"))
    picked = {x["leaf"] for x in ch.retries}
    never = ("earlier selection not found", "class trivial")  # passed over before any recheck: not supply
    out["retries"] = sum(
        1
        for o in order
        if o["leaf"] not in picked
        and o["leaf"] not in ch.recheck_out
        and not ch.skipped.get(o["leaf"], "").startswith(never)
    )
    return out


# ---------------------------------------------------------------------- plans and the root


def orphan_main(parents: Iterable[Mapping[str, Any]]) -> str | None:
    for p in parents:
        return cast(str | None, p.get("main_theorem_id"))
    return None


def folders(inp: Inputs) -> tuple[str, str]:
    return f"{inp.folder_date}-t{inp.trial}", f"{inp.folder_date}-t{inp.trial}mh"


def _class_groups(n: Mapping[tuple[str, float], int]) -> list[tuple[str, float, int]]:
    """The leaves by class and cap as the text names them: (label, cap in GPU-h, leaves). Easy and moderate are one
    group when they share a cap, and so are moderate-hard and hard; a class without a leaf is in no group."""
    out: list[tuple[str, float, int]] = []
    for pair in (EM, ("moderate-hard", "hard")):
        held = sorted((k for k in n if k[0] in pair), key=lambda k: (pair.index(k[0]), k[1]))
        caps = {cap for _, cap in held}
        if len(caps) != 1:
            out += [(cls, cap, n[cls, cap]) for cls, cap in held]
            continue
        both = pair == EM or {cls for cls, _ in held} == set(pair)
        out.append((" or ".join(pair) if both else held[0][0], caps.pop(), sum(n[k] for k in held)))
    return out


def caps_text(name: str, plan_cap: float, blocks: Sequence[Mapping[str, Any]]) -> str:
    """The case caps of a plan's leaves in a sentence, read from the plan's own blocks (a block's cap, else the
    plan's) and worded in the unit scaffold `name` counts (`runtime/compute.py`): completion tokens under a token
    scaffold, else GPU-h. One cap for every leaf is said once; caps that differ by class get a clause for each class
    that has a leaf. The scaffold's extension past the cap, when it has one, is named after them."""
    n: Counter[tuple[str, float]] = Counter()
    for b in blocks:
        cap = float(cast(Mapping[str, Any], b.get("case_cap") or {}).get("gpu_h", plan_cap))
        for lid in b["leaves"]:
            cls = str(cast(Mapping[str, Any], b.get("classes") or {}).get(lid))
            # a class outside the four runs at the plan's cap, the moderate-hard one (`Rules.cap`)
            n[cls if cls in (*EM, "hard") else "moderate-hard", cap] += 1
    groups = _class_groups(n)
    if not groups:
        return ""
    caps = {cap: compute.leaf_cap(name, cap) for _, cap, _ in groups}
    tokens = all(c.tokens() is not None for c in caps.values())

    def amount(gpu_h: float, c: compute.LeafCap) -> str:
        return f"{c.tokens(gpu_h):,}" if tokens else compute.gpu_h_text(gpu_h)

    total = sum(k for _, _, k in groups)
    if len(caps) == 1:
        (cap, c), leaves = next(iter(caps.items())), "the leaf" if total == 1 else f"all {total} leaves, each"
        how = f"a hard cap of {amount(cap, c)} completion tokens" if tokens else f"a hard {amount(cap, c)} GPU-h cap"
        text = f"Case cap: {leaves} with {how}."
    else:
        clauses = [
            f"{k} {label} with a hard cap of {amount(cap, caps[cap])}" + ("" if i else " completion tokens a leaf")
            if tokens
            else f"{k} {label} with a hard {amount(cap, caps[cap])} GPU-h" + (" cap" if i else " per-leaf cap")
            for i, (label, cap, k) in enumerate(groups)
        ]
        text = "Case caps: " + " and ".join(clauses) + "."
    ext = sorted({amount(c.ext_gpu_h, c) for c in caps.values() if c.ext_gpu_h is not None})
    if ext:
        unit = "" if tokens else " GPU-h"
        text += f" A leaf close to a full proof may go on past its cap, to {' or '.join(ext)}{unit} in all."
    return text


def plans(inp: Inputs, ch: Choice) -> dict[str, Json]:
    r = inp.rules
    lane_f, mh_f = folders(inp)
    base = dict(r.plan)
    blocks: list[Json] = []

    def cap_of(cls: str) -> Json:
        return {"case_cap": {"gpu_h": r.cap(cls)}} if r.cap(cls) != r.plan_cap else {}

    for x in ch.new:
        rd = x["reading"]
        cls = rd["class"] if rd else "moderate-hard"
        lid = inp.leaf(x["theorem_id"])
        orph = {"orphans": {lid: orphan_main(cast(Any, x["orphan_parents"]))}} if x["orphan"] else {}
        em = cls in EM
        blocks.append(
            {
                "group": "open" if em else "open-hard",
                "lane": "default" if em else "hard",
                "selection": lane_f if em else mh_f,
                "leaves": [lid],
                "classes": {lid: cls},
                **orph,
                "order": 0,
                **cap_of(cls),
            }
        )
    # the easy/moderate blocks first, as the hand path wrote them
    blocks.sort(key=lambda b: b["lane"] != "default")
    for y in ch.retries:
        lid = str(y["leaf"])
        orph = {"orphans": {lid: orphan_main(y["orphan_parents"])}} if y["orphan"] else {}
        blocks.append(
            {
                "group": "open-hard",
                "lane": "continuation",
                "selection": y["selection"],
                "leaves": [lid],
                "classes": {lid: y["class"]},
                **orph,
                "order": 0,
                **cap_of(str(y["class"])),
            }
        )
    n = len(ch.new) + len(ch.retries)
    trial = f"t{inp.trial}"
    sh = short(r, ch)
    main: Json = {
        "trial": trial,
        "scaffold": r.scaffold,
        **base,
        "case_cap": {"gpu_h": r.plan_cap},
        **({"per_source": r.per_source} if any(b["lane"] == "default" for b in blocks) else {}),
        "pins": dict(r.pins),
        "text": (
            f"Trial {inp.trial} runs {n} leaves on scaffold {r.scaffold}: {len(ch.new)} new leaves from the theorem "
            f"catalog, filled easy first, then moderate, then moderate-hard"
            + (f", then hard ({ch.hard_chosen})" if ch.hard_chosen else "")
            + f", and {len(ch.retries)} leaves an earlier "
            f"trial failed, still open, retried with carry in the continuation lane. "
            + caps_text(r.scaffold, r.plan_cap, blocks)
            + (f" Short of the rules' {r.new} new and {r.retries} retries: {sh['text']}." if sh else "")
        ),
        "_notes": [
            f"Selected by p2m-select auto under rules sha256 {r.sha256[:12]} (claim kind {r.kind}).",
            'Campaign: this plan is the trial\'s main part; the calibration plan adds the part "calibration leaf".',
            *(
                f"Retry {y['leaf']} ({y['name']}): place {y['place']} of the retry order, class {y['class']} "
                f"({y['class_source']}), {len(y['trials'])} trials, best {y['best']}, {y['gpu_h']} GPU-h so far."
                for y in ch.retries
            ),
        ],
        "blocks": blocks,
    }
    cal = r.calibration
    calp: Json = {
        "trial": trial,
        "scaffold": cal["scaffold"],
        **base,
        "case_cap": {"gpu_h": cal["lane_cap_gpu_h"]},
        "pins": dict(cal["pins"]),
        "per_source": r.per_source,
        "campaign_part": "calibration leaf",
        "text": (
            f"Trial {inp.trial} also runs the calibration leaf on scaffold {cal['scaffold']} at "
            f"{compute.cap_text(cal['scaffold'], cal['case_cap_gpu_h'])}, the control across trials."
        ),
        "_notes": [f"Selected by p2m-select auto under rules sha256 {r.sha256[:12]}."],
        "blocks": [
            {
                "group": "calibration",
                "lane": "calibration",
                "selection": cal["selection"],
                "leaves": [cal["leaf"]],
                "order": 0,
                "case_cap": {"gpu_h": cal["case_cap_gpu_h"]},
            }
        ],
    }
    return {f"plans/{trial}-mh.json": main, f"plans/{trial}.json": calp}


def settings_file(inp: Inputs, ch: Choice, approved: str | None) -> Json:
    r = inp.rules
    cal = r.calibration
    em = [x for x in ch.new if (rd := x["reading"]) and rd["class"] in EM]
    mh = [x for x in ch.new if x not in em]
    return {
        "schema": "p2m-trial/1",
        "trial": inp.trial,
        "previous": inp.trial - 1,
        "date": inp.folder_date,
        "script": "p2m-select auto",
        "approved": approved,
        "selection": {
            "per_source": r.per_source,
            "leaves": r.size,
            "new": r.new,
            "retries": r.retries,
            "in_hand": {x["theorem_id"]: x["theorem_name"] for x in em},
            "mh_in_hand": {x["theorem_id"]: x["theorem_name"] for x in mh},
            "submissions_out": r.rule,
            "rules_sha256": r.sha256,
            # only a short trial names what it holds: a full one's file is as it always was
            **({"chosen": {"new": len(ch.new), "retries": len(ch.retries)}} if short(r, ch) else {}),
        },
        "lanes": {
            "default": {
                "scaffold": cal["scaffold"],
                "case_cap_gpu_h": cal["lane_cap_gpu_h"],
                "pins": dict(cal["pins"]),
            },
            "calibration": {"case_cap_gpu_h": cal["case_cap_gpu_h"]},
            "moderate_hard": {
                "scaffold": r.scaffold,
                "case_cap_gpu_h": r.plan_cap,
                "pins": dict(r.pins),
                "leaves": len(ch.new) + len(ch.retries) - len(em),
            },
        },
        "plan": dict(r.plan),
        "decisions": [{"on": inp.folder_date, "by": "approval", "text": approved}] if approved else [],
    }


def _leaf_entry(inp: Inputs, x: Candidate, lane: str) -> Json:
    row = {k: v for k, v in candidate_row(x["row"]).items() if v is not None}
    rd = dict(cast(Json, x["reading"]), lane_allowed=lane, rubric=rubric.rubric_id() + " (prove2me-agent)")
    signals = ", ".join(cast(list[str], rd.get("signals") or []))
    note = str(rd.get("note") or "")
    return {
        "row": row,
        "reading": rd,
        "rank": x["rank"],
        "reuse_likely": bool(x["reuse_likely"]),
        "why": f"trial {inp.trial} {lane} lane (theorem catalog, p2m-select auto): {rd['class']} ({signals}): {note}",
        "orphan": bool(x["orphan"]),
        "orphan_parents": [dict(p) for p in x["orphan_parents"]] if x["orphan"] else [],
        **({"notes": list(x["notes"])} if x["notes"] else {}),
        "leaf_id": inp.leaf(x["theorem_id"]),
        "closure": list(x["closure"]),
    }


def write_files(inp: Inputs, ch: Choice, approved: str | None, defs: Mapping[str, Any]) -> list[Json]:
    """The trial-write files (`post/trialwrite`, in memory): the easy/moderate selection, then the moderate-hard one;
    the last carries the trial's documents."""
    from prove2me_agent.runtime.post import trialwrite as TW  # the harness: only a root that is written needs it

    r = inp.rules
    lane_f, mh_f = folders(inp)
    em = [x for x in ch.new if (rd := x["reading"]) and rd["class"] in EM]
    mh = [x for x in ch.new if x not in em]
    cal = r.calibration
    mode = (
        f"trial {inp.trial}'s new leaves from the theorem catalog (p2m-select auto, rules sha256 {r.sha256[:12]}); "
        + ("approved" if approved else "not approved")
    )
    out: list[Json] = []
    for folder, lane, xs in ((lane_f, "default", em), (mh_f, "hard", mh)):
        if not xs:
            continue
        out.append(
            {
                "schema": TW.SCHEMA,
                "approved": approved,
                "selection": {
                    "folder": folder,
                    "asof": inp.now,
                    "mode": mode,
                    "rubric": rubric.rubric_id(),
                    "rules": {
                        "source": "catalog",
                        "fill_order": [*choose.FILL_ORDER, *(["hard"] if r.hard_fallback else [])],
                        "per_source": r.per_source,
                        "max_closure": r.max_closure,
                        "submissions_out": r.rule,
                        "rules_sha256": r.sha256,
                        lane: len(xs),
                    },
                    "lane": lane,
                    "caps": {
                        "default": len(xs) if lane == "default" else 0,
                        "hard": len(xs) if lane == "hard" else 0,
                        "continuation": 0,
                    },
                    "calibration": {"id": cal["alias"], "selection": cal["selection"], "leaf": cal["leaf"]},
                    "leaves": [_leaf_entry(inp, x, lane) for x in xs],
                },
                "definitions": {
                    m: {"definition": cast(Json, defs[m])["definition"]}
                    for x in xs
                    for m in x["closure"]
                    if defs.get(m)
                },
            }
        )
    if not out:
        raise Short("no new leaf: there is no selection to write")
    return out


class SelectionLinkError(ValueError):
    """An earlier selection holds a symbolic link (refused: see `copy_selections`)."""


def copy_selections(inp: Inputs, root: Path, names: Iterable[str]) -> None:
    """The earlier selections the plans name (the retries', the calibration leaf's) into `root/raw/`, as they are."""
    for snap in sorted(set(names)):
        if inp.selections is None:
            raise FileNotFoundError(f"selection {snap}: give the folder of earlier selections (--selections)")
        src = inp.selections / snap
        if not (src / "selection.json").is_file():
            raise FileNotFoundError(f"selection {snap}: no {src / 'selection.json'}")
        dst = root / "raw" / snap
        if dst.exists():
            continue
        # A link would be copied as the file it points at, outside the selection, into a bundle the runners get:
        # the copy refuses any link under the folder rather than follow it (the folder itself may be one).
        base = src.resolve()
        links = sorted(str(p.relative_to(base)) for p in base.rglob("*") if p.is_symlink())
        if links:
            raise SelectionLinkError(f"selection {snap}: symbolic links are not copied: {', '.join(links[:5])}")
        shutil.copytree(src, dst, symlinks=True, ignore=shutil.ignore_patterns("*.tmp", ".*"))


def write_root(
    inp: Inputs,
    ch: Choice,
    root: Path,
    approved: str | None,
    defs: Mapping[str, Any],
    registry_text: str,
    *,
    seal: Callable[[Path, list[str]], None] | None = None,
) -> list[str]:
    """The post-ready root (see the module text); the files written, relative to `root`. All or nothing: the root is
    built in a folder beside it and renamed into place (over an empty `root`) only when every step succeeded, `seal`
    (the record written into the built folder) included."""
    tmp = root.parent / f".{root.name}.partial-{os.getpid()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    try:
        written = _write_root(inp, ch, tmp, approved, defs, registry_text)
        if seal is not None:
            seal(tmp, written)
        if root.exists():
            root.rmdir()  # empty: cmd_auto refuses a root that is not
        tmp.rename(root)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return written


def _write_root(
    inp: Inputs, ch: Choice, root: Path, approved: str | None, defs: Mapping[str, Any], registry_text: str
) -> list[str]:
    from prove2me_agent.runtime.post import trialwrite as TW

    root.mkdir(parents=True)
    (root / "leaves.jsonl").write_text(registry_text, encoding="utf-8")
    copy_selections(inp, root, [inp.rules.calibration["selection"], *(str(y["selection"]) for y in ch.retries)])
    docs = {**plans(inp, ch), f"trials/t{inp.trial}.json": settings_file(inp, ch, approved)}
    wfs = write_files(inp, ch, approved, defs)
    wfs[-1]["files"] = docs
    written: list[str] = []
    for wf in wfs:
        prep, _ = TW.write(root, wf, inp.folder_date)
        written.append(f"raw/{prep.folder}/selection.json")
    return [*written, *docs]


# ---------------------------------------------------------------------- the record


def _cand_record(inp: Inputs, x: Candidate) -> Json:
    rd = x["reading"]
    return {
        "leaf": inp.leaf(x["theorem_id"]),
        "theorem_id": x["theorem_id"],
        "name": x["theorem_name"],
        "class": rd["class"] if rd else None,
        "source": x["source"],
        "orphan": x["orphan"],
        "closure": list(x["closure"]),
    }


def report(
    inp: Inputs,
    pool: NewPool,
    ch: Choice,
    order: list[Ranked],
    out: Mapping[str, str],
    requests: int,
    mode: str,
) -> Json:
    """`auto.json`: what was chosen, from what, and why the rest was not (see the module text)."""
    r = inp.rules
    considered = [*pool.easy, *pool.moderate, *pool.moderate_hard, *pool.hard, *pool.out]
    return {
        "schema": SCHEMA,
        "trial": f"t{inp.trial}",
        "asof": inp.now,
        "rules_sha256": r.sha256,
        "catalog_asof": inp.cat.meta["asof"] if inp.cat.meta else None,
        "screen": "the catalog status' recorded static screen (as of its last refresh)",
        "tasks_fetched": inp.tasks_fetched,
        "recheck": {
            "mode": mode,
            "requests": requests,
            "request_budget": r.recheck["request_budget"],
            "moderate_hard_rechecked": ch.rechecked_mh,
            **({"hard_rechecked": ch.rechecked_hard} if r.hard_fallback else {}),
            "retries_rechecked": ch.rechecked_retries,
            "not_rechecked": ch.not_rechecked,
        },
        "new": [_cand_record(inp, x) for x in ch.new],
        "new_reserves": [_cand_record(inp, x) for x in ch.new_reserves],
        "retries": ch.retries,
        "retry_reserves": ch.retry_reserves,
        "shortfall": ch.shortfall,
        "short": short(r, ch),
        "new_half": new_half(inp, pool, ch),
        "pool": {
            "easy": len(pool.easy),
            "moderate": len(pool.moderate),
            "moderate_hard": len(pool.moderate_hard),
            **({"hard": len(pool.hard), "chosen_hard": ch.hard_chosen} if r.hard_fallback else {}),
            "out_by_reason": dict(sorted(pool.reasons.items())),
            "easy_moderate_out": dict(sorted(pool.out.items())),
        },
        "considered": len(considered),
        "retry_order": [
            {k: v for k, v in o.items() if k in ("leaf", "name", "class_", "class_source", "trials", "frac")}
            for o in order
        ],
        "retry_out": dict(sorted(out.items())),
        "retry_skipped": ch.skipped,
        "register_from_campaigns": inp.register_from_campaigns,
        "recheck_out": ch.recheck_out,
        "class_sources": dict(sorted(Counter(o["class_source"] for o in order).items())),
        "taken": {
            "only_in_old_state": sorted(pool.only_state),
            "note": "open, read theorems that only the old selection state marks taken: refused all the same",
        },
        "supply": supply(inp, pool, ch, order, rechecked=not mode.startswith("dry run")),
    }
