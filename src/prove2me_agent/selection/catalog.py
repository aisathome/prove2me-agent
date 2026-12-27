# SPDX-License-Identifier: Apache-2.0
"""The catalog: every open theorem of the environment, as prove2me lists them, kept from one selection to the next.

A refresh pages the whole open list (newest first, `PAGE` rows a page, each page overlapping the one before by
`OVERLAP` rows so a theorem that closes while the pages are read moves no other one out of sight) and records:

- every theorem it has not seen before, as a row (the pool's fields), in `rows/<created day>-<part>.jsonl.gz`, in
  creation order, at most `ROWS_PER_FILE` a part (a busy day's rows are over 4 MB compressed): a row is written once
  and never changes, and a new theorem is the newest of its day, so only a day's last part changes;
- every theorem's status in `status/<created month>-<part>.jsonl` (plain text, `STATUS_PER_FILE` lines a part, in
  creation order, so git keeps only the lines that changed): `open` (listed open by the last refresh that reached
  it), `first_seen`, `closed_seen` (the first refresh that no longer listed it), and the static screen it fails under
  the current rules (`screen`, null when it passes; the age and earlier-trial screens are left out, they are the
  selection's). A line changes only when its theorem's status or screen does;
- `meta.json`: the last refresh (when, the environment, the total prove2me gave, the rows and pages read, how far
  back it reached, and whether it reached the end).

The folder may also hold `readings/<created month>-<part>.jsonl`, the theorems' difficulty readings, written by a
reading tool outside this package (a refresh never writes or removes them). This package reads them as a contract:
one JSON object a line, one line a theorem,

    {"theorem_id": str, "theorem_name": str, "origin": str,
     "reading": {"signals": [str], "trivial": bool, "false_risk": bool, "uncertain": bool,
                 "reader": str, "checked_by"?: str, "note"?: str, "first_reading"?: {...}, ...},
     "defs_shortened"?: true, "not_read"?: str, "tried"?: {...}, ...}

`reading` is a reading record as the selection keeps one (`shapes.ReadingRecord`). An entry without a `reading`, with
`not_read` (the theorem counts as not read) or with `defs_shortened` (read from cut definitions: never a leaf) gives
no reading; with `not_read`, the selection state's reading for the theorem's name is not taken instead either.
`tried` marks a theorem some trial already took: it is a retry, never a new leaf. An entry may also hold a check of a
`false_risk` reading,

    "false_risk_check": {"reader": str, "at": str, "false": bool, "uncertain": bool, "counterexample": str,
                         "slip": bool, "note": str, "effort"?: "short" | "medium" | "long", "effort_note"?: str}

which leaves the reading as it is; only the disproof lane reads it (`disproof_backlog`). Other keys are the tool's own
records and are not read. A later line for the same theorem replaces an earlier one, its check included.

prove2me answers an offset past the end of the list with HTTP 500, not an empty page, so a refresh ends at the
page that reaches the total the list gives. A refresh that stops early (prove2me busy, the request cap spent)
reaches back only to the oldest row it read (`reached`): a theorem older than that keeps the status the last refresh
that reached it gave.
A theorem missing from the list is closed (proved, disproved, deprecated or made private: the list does not say
which); one closed by mistake (a page boundary moved more than `OVERLAP` rows between two pages) is open again at the
next refresh that lists it. The catalog never decides that a theorem is open now: every chosen leaf is still fetched
live before a plan is written (`proposal`).

The files are written byte for byte the same when nothing in them changed (sorted lines, gzip without a time stamp),
so a catalog kept in git changes only where the platform did.
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import re
import sys
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast

from prove2me_agent.common import pii

from . import api, lean, rubric, screens
from .lean import imports
from .scan import Scan, pool_row
from .shapes import EFFORT_ORDER, Definition, FalseRiskCheck, ReadingRecord, Readings, Row, effort_rank, is_obj

PAGE = api.PAGE
OVERLAP = 20
ROWS_PER_FILE = 2_000  # about 2.2 MB compressed at most: under the 5 MB a file a git repository should hold
STATUS_PER_FILE = 10_000  # about 2 MB of text
MIN_LISTED = 0.95  # a refresh that reached the end but listed fewer than this share of the total did not finish
PERSONAL_DATA = "personal-data"  # the start of the screens' personal-data reasons: such a row's texts are not kept
FAR = dt.datetime(9999, 1, 1)  # noqa: DTZ001  the screens' clock (naive, as theirs): no row is too young


class Status(TypedDict):
    theorem_id: str
    theorem_name: str
    created_at: str
    open: bool
    first_seen: str
    closed_seen: str | None
    screen: str | None


class Meta(TypedDict):
    asof: str
    rev: str
    total: int | None
    rows: int
    pages: int
    requests: int
    reached: str | None
    complete: bool
    stopped: NotRequired[str]
    new: int
    closed: int
    open: int


@dataclass(frozen=True)
class RowKeep:
    """The rows a selection can use: those of `ids` (a retry's: the register's theorems, the attempted catalog's), and
    of the theorems the last refresh listed open (`open_now`) those with a reading, by id (the catalog's) or by name
    (`names`, a reading looked up by name). A new leaf is an open theorem with a reading; any other row a selection
    reads only to leave it out again (no reading, or no longer open), and leaving it out without its row is the same.
    Every status is kept all the same."""

    ids: frozenset[str] = frozenset()
    names: frozenset[str] = frozenset()

    def wants(self, tid: str, name: object, cat: Catalog) -> bool:
        """An open theorem's row: it has a reading (the catalog's, by id or by name) or a false-statement check."""
        return tid in cat.readings or tid in cat.false_checks or name in self.names


@dataclass
class Catalog:
    folder: Path
    rows: dict[str, Row] = field(default_factory=dict[str, Row])
    status: dict[str, Status] = field(default_factory=dict[str, Status])
    meta: Meta | None = None
    readings: dict[str, ReadingRecord] = field(default_factory=dict[str, ReadingRecord])  # by theorem id
    tried: frozenset[str] = frozenset()  # theorem ids a trial already took (`tried` in `readings/`)
    false_checks: dict[str, FalseRiskCheck] = field(default_factory=dict[str, FalseRiskCheck])  # by theorem id
    withheld: frozenset[str] = frozenset()  # theorem ids marked `not_read` in `readings/` (`withheld_ids`)
    _new_days: set[str] = field(default_factory=set[str])
    slim: bool = False  # loaded with a RowKeep: not every row is here, so it is never saved

    # ------------------------------------------------------------------ files

    @classmethod
    def load(
        cls, folder: str | Path, keep: RowKeep | None = None, readings: list[dict[str, Any]] | None = None
    ) -> Catalog:
        """The catalog in `folder`. With `keep`, a slim catalog for a selection, never saved: only the rows a selection
        can use (`RowKeep`; the rows' texts are most of a catalog's memory), and of every status only what a selection
        reads (`open`, `created_at`, `screen`: `open_now`, `closed` and the screens)."""
        f = Path(folder)
        cat = cls(f, slim=keep is not None)
        lines = readings_lines(f) if readings is None else readings
        cat.readings, cat.tried, cat.false_checks = read_readings(f, lines)
        cat.withheld = withheld_ids(lines)
        memo: dict[str, str] = {}
        for p in sorted((f / "status").glob("*.jsonl")):
            for s in _read_lines(p):
                tid = s["theorem_id"]
                if keep is not None:
                    screen = s["screen"]
                    s = {"open": s["open"], "created_at": s["created_at"], "screen": screen and sys.intern(screen)}
                else:
                    s = _shared(s, memo)
                cat.status[tid] = s  # pyright: ignore[reportArgumentType]
        m = f / "meta.json"
        cat.meta = json.loads(m.read_text()) if m.exists() else None  # for `open_now`: read again below
        live = cat.open_now() if keep is not None else frozenset[str]()
        for p in sorted((f / "rows").glob("*.jsonl.gz")):
            for r in _read_lines(p):
                tid = r["theorem_id"]
                if keep is None or tid in keep.ids or (tid in live and keep.wants(tid, r.get("theorem_name"), cat)):
                    cat.rows[tid] = _shared(r, memo)
        # The meta last, as a save writes it first (`_mark_writing`): a refresh begun while the files were read leaves
        # a meta no run takes, never an old finished one beside new files
        cat.meta = json.loads(m.read_text()) if m.exists() else None
        return cat

    def save(self) -> None:
        if self.slim:
            raise ValueError(f"{self.folder}: a slim catalog (loaded for a selection) is never saved")
        self._mark_writing()
        by_day: dict[str, list[Row]] = {}
        for r in self.rows.values():
            by_day.setdefault(_day(r["created_at"]), []).append(r)
        for day in sorted(self._new_days):
            xs = sorted(by_day[day], key=lambda r: (r["created_at"], r["theorem_id"]))
            for k in range(0, len(xs), ROWS_PER_FILE):
                _write_lines(
                    self.folder / "rows" / f"{day}-{k // ROWS_PER_FILE + 1}.jsonl.gz", xs[k : k + ROWS_PER_FILE]
                )
        by_month: dict[str, list[Status]] = {}
        for s in self.status.values():
            by_month.setdefault(_day(s["created_at"])[:7], []).append(s)
        for month, xs in sorted(by_month.items()):
            xs.sort(key=lambda x: (x["created_at"], x["theorem_id"]))
            for k in range(0, len(xs), STATUS_PER_FILE):
                part = xs[k : k + STATUS_PER_FILE]
                _write_lines(self.folder / "status" / f"{month}-{k // STATUS_PER_FILE + 1}.jsonl", part, zipped=False)
        if self.meta is not None:
            (self.folder / "meta.json").write_text(json.dumps(self.meta, indent=1, sort_keys=True) + "\n")
        self._new_days.clear()

    def _mark_writing(self) -> None:
        """Before the files change: a meta that no scan or run accepts, so a save that is cut off, or a reader that
        loads the folder while it is written, never takes old rows with new statuses for a finished refresh."""
        m = self.folder / "meta.json"
        if m.exists():
            old = json.loads(m.read_text())
            m.write_text(json.dumps({**old, "complete": False, "stopped": "being written"}, indent=1) + "\n")

    # ------------------------------------------------------------------ the refresh

    def refresh(self, c: api.Client, rev: str, now: str, own_accounts: frozenset[str]) -> Meta:
        """Page the open list and fold it in (see the module text). Returns the refresh's record (`meta`)."""
        before = c.requests
        listed: dict[str, Row] = {}
        off, pages, total, complete, stopped = 0, 0, None, False, None
        last: str | None = None  # the previous page's last theorem: the next page must still hold it
        while True:
            try:
                code, d = c.get(api.open_theorems_path(rev, off))
            except (api.StopRun, api.BudgetSpent) as e:
                stopped = f"{type(e).__name__}: {e}"
                break
            if code != 200:
                stopped = f"HTTP {code} at offset {off}"
                break
            page, t = d.get("theorems"), d.get("total")
            if not isinstance(page, list) or not isinstance(t, int):
                stopped = f"no theorem list or total at offset {off}"
                break
            rows_: list[Row] = page  # pyright: ignore[reportUnknownVariableType]
            pages, total = pages + 1, t
            ids = [r["theorem_id"] for r in rows_]
            if last is not None and rows_ and last not in ids:
                stopped = f"a gap before offset {off}: more than {OVERLAP} rows moved between two pages"
                break
            for r in rows_:
                listed.setdefault(r["theorem_id"], r)
            if len(rows_) < PAGE or off + PAGE >= total:
                complete = True
                break
            last, off = ids[-1], off + PAGE - OVERLAP
        if complete and total is not None and len(listed) < MIN_LISTED * total:
            complete, stopped = False, f"listed {len(listed)} of the {total} theorems the list gives"
        reached = min((r["created_at"] for r in listed.values()), default=None)
        new = closed = 0
        for tid, r in listed.items():
            if tid not in self.rows:
                self.rows[tid] = kept_row(r, rev, own_accounts)
                self._new_days.add(_day(r["created_at"]))
                new += 1
            s = self.status.get(tid)
            self.status[tid] = {
                "theorem_id": tid,
                "theorem_name": r["theorem_name"],
                "created_at": r["created_at"],
                "open": True,
                "first_seen": s["first_seen"] if s else now,
                "closed_seen": None,
                "screen": self.rows[tid].get("withheld") or static_screen(self.rows[tid], rev, own_accounts),
            }
        for tid, s in self.status.items():
            if tid in listed or not s["open"]:
                continue
            if complete or (reached is not None and s["created_at"] >= reached):
                self.status[tid] = {**s, "open": False, "closed_seen": now}
                closed += 1
        meta: Meta = {
            "asof": now,
            "rev": rev,
            "total": total,
            "rows": len(listed),
            "pages": pages,
            "requests": c.requests - before,
            "reached": reached,
            "complete": complete,
            "new": new,
            "closed": closed,
            "open": sum(1 for s in self.status.values() if s["open"]),
        }
        if stopped and not complete:
            meta["stopped"] = stopped
        self.meta = meta
        return meta

    # ------------------------------------------------------------------ what a selection reads

    def closed(self) -> frozenset[str]:
        """The theorems the catalog knows are no longer open."""
        return frozenset(t for t, s in self.status.items() if not s["open"])

    def open_now(self) -> frozenset[str]:
        """The theorems the last refresh listed open: open, and not older than it reached."""
        m = self.meta
        if m is None:
            return frozenset()
        reached = "" if m["complete"] else (m["reached"] or "\uffff")
        return frozenset(t for t, s in self.status.items() if s["open"] and s["created_at"] >= reached)

    def window(self, floor: str, young: str) -> list[Row]:
        """The rows created in [floor, young) that the last refresh listed open, newest first (a scan's rows)."""
        live = self.open_now()
        xs = [
            r
            for t, r in self.rows.items()
            if t in live and not r.get("withheld") and floor <= r["created_at"][:19] < young[:19]
        ]
        return sorted(xs, key=lambda r: r["created_at"], reverse=True)

    def scan(self, floor: str, now: str, young: str) -> Scan:
        """The window scan as `scan.scan_window` gives it, from the catalog: complete when the last refresh reached
        back to the floor."""
        reached = self.meta["reached"] if self.meta else None
        done = bool(self.meta) and (bool(self.meta and self.meta["complete"]) or (reached or "") <= floor)
        return {
            "asof": now,
            "floor": floor,
            "young": young,
            "first_offset": 0,
            "rows": self.window(floor, young),
            "complete": done,
        }


def kept_row(r: Row, rev: str, own_accounts: frozenset[str]) -> Row:
    """The row the catalog keeps of a listed theorem: the pool's fields, or, when its texts fail the personal-data
    screen, only its id, name and creation time, with the reason (`withheld`): the catalog may be kept in a
    repository, and no text with personal data is kept anywhere."""
    why = static_screen(pool_row(r), rev, own_accounts)
    if why and why.startswith(PERSONAL_DATA):
        return {"theorem_id": r["theorem_id"], "theorem_name": "", "created_at": r["created_at"], "withheld": why}
    return pool_row(r)


def static_screen(r: Row, rev: str, own_accounts: frozenset[str]) -> str | None:
    """The screen a catalog row fails under the current rules, without the age rule and the earlier trials' leaves
    (both change with the selection, not with the row)."""
    return screens.screen({**r, "status": "Open"}, rev, FAR, (), own_accounts)


# ---------------------------------------------------------------------- the readings


def load_readings(folder: str | Path) -> tuple[dict[str, ReadingRecord], frozenset[str]]:
    """The readings in `folder/readings/` (the format is in the module text): ({theorem id: reading}, the theorem ids
    marked `tried`). An entry with no reading, with `not_read` or with `defs_shortened` gives none."""
    out, tried, _ = read_readings(folder)
    return out, tried


def false_check(v: object) -> FalseRiskCheck | None:
    """An entry's `false_risk_check` as the selection keeps it, or None when it lacks the fields the disproof lane
    reads (`false`, `uncertain`, `counterexample`) with their types. Only the fields of `shapes.FalseRiskCheck` are
    kept, each with its type (an `effort` only when it is one of `shapes.EFFORT_ORDER`), and a text that fails the
    personal-data screen (`pii.hits`) is dropped: a counterexample so dropped is "", which makes no disproof-lane leaf.
    The check goes into the proposal and the selection, which every runner gets."""
    if not is_obj(v):
        return None
    false, uncertain, ce = v.get("false"), v.get("uncertain"), v.get("counterexample")
    if not (isinstance(false, bool) and isinstance(uncertain, bool) and isinstance(ce, str)):
        return None
    out: FalseRiskCheck = {"false": false, "uncertain": uncertain, "counterexample": _clean(ce) or ""}
    if (reader := _clean(v.get("reader"))) is not None:
        out["reader"] = reader
    if (at := _clean(v.get("at"))) is not None:
        out["at"] = at
    if isinstance(slip := v.get("slip"), bool):
        out["slip"] = slip
    if (note := _clean(v.get("note"))) is not None:
        out["note"] = note
    effort = v.get("effort")
    if effort in EFFORT_ORDER:
        out["effort"] = effort
    if (effort_note := _clean(v.get("effort_note"))) is not None:
        out["effort_note"] = effort_note
    return out


def _clean(v: object) -> str | None:
    """`v` when it is a text with no personal data, else None."""
    return v if isinstance(v, str) and not pii.hits(v) else None


def readings_lines(folder: str | Path) -> list[dict[str, Any]]:
    """The lines of `folder/readings/`, file by file in order (a later line for a theorem replaces an earlier one).
    Read once, they give both the catalog's readings (`read_readings`) and a selection's entries, so the two agree."""
    out: list[dict[str, Any]] = []
    memo: dict[str, str] = {}
    for p in sorted(Path(folder, "readings").glob("*.jsonl")):
        try:
            out += (_shared(x, memo) for x in _read_lines(p))
        except ValueError as e:
            raise ValueError(f"{p}: not a readings file: {e}") from None
    return out


def read_readings(
    folder: str | Path, lines: list[dict[str, Any]] | None = None
) -> tuple[dict[str, ReadingRecord], frozenset[str], dict[str, FalseRiskCheck]]:
    """`load_readings`, and the checks of `false_risk` readings by theorem id (an entry's `false_risk_check`, kept
    only beside a reading the entry gives). From `lines` when given (`readings_lines`), else the folder's."""
    out: dict[str, ReadingRecord] = {}
    tried: set[str] = set()
    checks: dict[str, FalseRiskCheck] = {}
    for x in readings_lines(folder) if lines is None else lines:
        tid = x.get("theorem_id")
        if not isinstance(tid, str):
            continue
        if x.get("tried"):
            tried.add(tid)
        rd = x.get("reading")
        if x.get("not_read") or x.get("defs_shortened") or not is_obj(rd) or not isinstance(rd.get("signals"), list):
            out.pop(tid, None)
            checks.pop(tid, None)
            continue
        out[tid] = rd  # pyright: ignore[reportArgumentType]  a reading record, as the format says
        check = false_check(x.get("false_risk_check"))
        if check is None:
            checks.pop(tid, None)
        else:
            checks[tid] = check
    return out, frozenset(tried), checks


def withheld_ids(lines: list[dict[str, Any]]) -> frozenset[str]:
    """The theorem ids whose entry (the last line for the theorem) says the theorem is not read (`not_read`: too wide
    to read, or a computation). A reading the selection state holds for such a theorem's name is not taken in its
    place (`reading_of`). An entry with only `defs_shortened` withholds nothing: the state may have read it whole."""
    out: set[str] = set()
    for x in lines:
        tid = x.get("theorem_id")
        if not isinstance(tid, str):
            continue
        if x.get("not_read"):
            out.add(tid)
        else:
            out.discard(tid)
    return frozenset(out)


# ---------------------------------------------------------------------- the read backlog


class BacklogEntry(TypedDict):
    theorem_id: str
    theorem_name: str
    reading_class: str
    checked: bool
    uncertain: bool  # the reading's; a disproof-lane entry's: its check's
    defs: int
    false_risk_check: NotRequired[FalseRiskCheck]  # a disproof-lane entry's check


class SavedBacklog(TypedDict):
    """A run's backlog as `backlog.json` keeps it: the catalog refresh it came from, the entries in order, the rows
    of those not in the pool, and the readings the entries were taken with, by name (a backlog saved before the
    catalog had readings has none: its readings are the state's). `disproof_lane` (true only) marks a backlog taken
    from the disproof shortlist (`disproof_backlog`)."""

    catalog_asof: str | None
    entries: list[BacklogEntry]
    rows: dict[str, Row]
    readings: NotRequired[Readings]
    disproof_lane: NotRequired[bool]


def reading_of(cat: Catalog, readings: Readings, r: Row) -> ReadingRecord | None:
    """A theorem's reading for the backlog: the catalog's (by id), else `readings`' (the state's, by name), except for
    a theorem the catalog marks not read (`withheld`): no reading in the state stands in for the catalog's "not read"
    (a computation, or a theorem too wide to read)."""
    tid = r["theorem_id"]
    if tid in cat.withheld:
        return None
    return cat.readings.get(tid) or readings.get(r["theorem_name"])


LENGTH_SCREEN = re.compile(r"statement over \d+ characters")


def current_screen(cat: Catalog, r: Row, own_accounts: Collection[str] = ()) -> str | None:
    """The screen a catalog theorem fails now: the one the last refresh recorded, except a statement-length screen
    recorded under another limit than `screens.MAX_STMT`, which is decided again from the row (a catalog-only run takes
    a catalog of any age, and the limit has changed). A row kept without its texts keeps what the refresh recorded."""
    saved = cat.status[r["theorem_id"]]["screen"]
    if (
        saved
        and LENGTH_SCREEN.fullmatch(saved)
        and saved != f"statement over {screens.MAX_STMT} characters"
        and not r.get("withheld")
        and r.get("formal_statement")
    ):
        return static_screen(r, cat.meta["rev"] if cat.meta else r.get("mathlib_rev") or "", frozenset(own_accounts))
    return saved


def backlog(
    cat: Catalog,
    readings: Readings,
    rows: Mapping[str, Row],
    excluded: Collection[str],
    limit: int,
    *,
    max_closure: int,
    defs: Mapping[str, Definition | None] | None = None,
    own_accounts: Collection[str] = (),
) -> list[BacklogEntry]:
    """The read theorems the last refresh listed open that no trial took (`excluded`: the taken and the leaves in
    hand; and the catalog's `tried`), that pass the static screens now, whose closure is not already known to be over
    `max_closure` modules (its direct definition imports, or `defs`, the definitions known so far), whose reading a
    trial could take (a check-read easy or moderate one, or moderate-hard with `long_chain` its only hard signal; not
    trivial, no false-statement risk), best first: check-read, not uncertain, the class, few definition modules, then
    the id. At most `limit`. `rows`: the theorem rows by id (the pool's, then the catalog's). The reading is the
    catalog's when it has one (`reading_of`). A theorem of `own_accounts` is left out whatever screen the refresh
    recorded (the settings' accounts may have changed since)."""
    live = cat.open_now()
    known = defs or {}
    out: list[BacklogEntry] = []
    for tid in live:
        r = rows.get(tid)
        if r is None or not _may_hold(cat, tid, r, excluded, own_accounts):
            continue
        x = reading_of(cat, readings, r)
        if not x or "signals" not in x or x.get("trivial") or x.get("false_risk"):
            continue
        try:
            cl = rubric.classify(x["signals"])
        except ValueError:
            continue
        if cl == "moderate-hard":
            if set(x["signals"]) & set(rubric.HARD_SIGNALS) != {"long_chain"}:
                continue
        elif cl not in rubric.DEFAULT_CLASSES or not x.get("checked_by"):
            continue  # an easy or moderate leaf needs a check reading, and a leaf in hand is not read again
        if _closure_over(r, known, max_closure):
            continue  # its recheck would flag the closure: the place goes to a theorem that can be a leaf
        out.append(
            {
                "theorem_id": tid,
                "theorem_name": r["theorem_name"],
                "reading_class": cl,
                "checked": bool(x.get("checked_by")),
                "uncertain": bool(x.get("uncertain")),
                "defs": _def_modules(r),
            }
        )
    order = {c: k for k, c in enumerate((*rubric.DEFAULT_CLASSES, "moderate-hard"))}
    out.sort(key=lambda e: (not e["checked"], e["uncertain"], order[e["reading_class"]], e["defs"], e["theorem_id"]))
    return out[:limit]


def disproof_ready(check: FalseRiskCheck | None) -> bool:
    """A check that makes a `false_risk` theorem a disproof-lane leaf: it judged the statement false and wrote out a
    counterexample (an uncertain one too: it is ranked last)."""
    return check is not None and check["false"] and bool(check["counterexample"].strip())


def disproof_backlog(
    cat: Catalog,
    rows: Mapping[str, Row],
    excluded: Collection[str],
    limit: int,
    *,
    max_closure: int,
    defs: Mapping[str, Definition | None] | None = None,
    own_accounts: Collection[str] = (),
) -> list[BacklogEntry]:
    """The disproof lane's shortlist: the theorems `backlog` would hold but for their reading, whose catalog reading
    has false-statement risk and whose check (`false_risk_check`) judged the statement false with a counterexample
    (`disproof_ready`), with a class a plan has a lane for (`rubric.DISPROOF_CLASSES`: research-level has none). The
    reading is the catalog's, the one the check is beside; the state's is not read. Best first: the check's effort
    (short, medium, long, then none: `shapes.effort_rank`), a check that is not uncertain, then as the backlog orders
    (the class, few definition modules, the id). At most `limit`."""
    live = cat.open_now()
    known = defs or {}
    out: list[BacklogEntry] = []
    for tid in live:
        r = rows.get(tid)
        if r is None or not _may_hold(cat, tid, r, excluded, own_accounts):
            continue
        x, check = cat.readings.get(tid), cat.false_checks.get(tid)
        if not x or "signals" not in x or not x.get("false_risk") or check is None or not disproof_ready(check):
            continue
        try:
            cl = rubric.classify(x["signals"])
        except ValueError:
            continue
        if cl not in rubric.DISPROOF_CLASSES or _closure_over(r, known, max_closure):
            continue
        out.append(
            {
                "theorem_id": tid,
                "theorem_name": r["theorem_name"],
                "reading_class": cl,
                "checked": bool(x.get("checked_by")),
                "uncertain": check["uncertain"],
                "defs": _def_modules(r),
                "false_risk_check": check,
            }
        )
    order = {c: k for k, c in enumerate(rubric.DISPROOF_CLASSES)}
    out.sort(
        key=lambda e: (
            effort_rank(e.get("false_risk_check")),
            e["uncertain"],
            order[e["reading_class"]],
            e["defs"],
            e["theorem_id"],
        )
    )
    return out[:limit]


def _may_hold(cat: Catalog, tid: str, r: Row, excluded: Collection[str], own_accounts: Collection[str]) -> bool:
    """Whether a backlog may hold the theorem, whatever its reading: not taken or in hand (`excluded`), not `tried`,
    passing the static screens now, not one of `own_accounts`."""
    if tid in excluded or tid in cat.tried or current_screen(cat, r, own_accounts):
        return False
    return (r.get("created_by_username") or "") not in own_accounts


def _closure_over(r: Row, known: Mapping[str, Definition | None], max_closure: int) -> bool:
    """Its direct definition imports, or its closure as far as `known` resolves it, are over `max_closure`."""
    imps = imports(r.get("preamble") or "")
    over = sum(m.startswith(lean.DEF_PREFIX) for m in imps) > max_closure
    return over or bool(lean.closure_out(r, known, max_closure=max_closure))


def _def_modules(r: Row) -> int:
    return sum(m.startswith("Definitions.") for m in imports(r.get("preamble") or ""))


# ---------------------------------------------------------------------- helpers


def _day(created_at: str) -> str:
    return created_at[:10]


SHARE_MAX = 64  # texts up to this long are shared (field names, revisions, user names, signals); longer ones are not
SHARE_DEPTH = 16  # nesting deeper than this is kept as decoded (a line json.loads accepts never fails here)


def _shared(x: Any, memo: dict[str, str], depth: int = 0) -> Any:
    """`x` (decoded JSON) with every dict key, and every text up to SHARE_MAX characters, taken from `memo`: one object
    for each distinct text. `json.loads` makes new strings for every line it decodes, so a catalog read line by line
    holds a copy of every field name per line it keeps. Equal values, the same order: only the memory differs. Below
    SHARE_DEPTH levels a value is kept as it is, so no line is too deep for it."""
    if depth > SHARE_DEPTH:
        return x
    if isinstance(x, dict):
        return {memo.setdefault(k, k): _shared(v, memo, depth + 1) for k, v in cast(dict[str, Any], x).items()}
    if isinstance(x, list):
        return [_shared(v, memo, depth + 1) for v in cast(list[Any], x)]
    if isinstance(x, str) and len(x) <= SHARE_MAX:
        return memo.setdefault(x, x)
    return x


def _read_lines(p: Path) -> Iterable[dict[str, Any]]:
    # Line by line (a file whole would be a transient copy of it): binary lines end at b"\n" only, never at U+2028,
    # which a statement may hold and json.dumps keeps as it is.
    with gzip.open(p, "rb") if p.suffix == ".gz" else p.open("rb") as f:
        for raw in f:
            line = raw.decode("utf-8")
            if line.strip():
                yield json.loads(line)


def _write_lines(p: Path, xs: Iterable[Mapping[str, Any]], zipped: bool = True) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(x, sort_keys=True, ensure_ascii=False) + "\n" for x in xs).encode()
    blob = gzip.compress(data, compresslevel=9, mtime=0) if zipped else data
    if p.exists() and p.read_bytes() == blob:
        return
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_bytes(blob)
    tmp.replace(p)
