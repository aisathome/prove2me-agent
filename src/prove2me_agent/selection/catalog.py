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
no reading. `tried` marks a theorem some trial already took: it is a retry, never a new leaf. Other keys are the
tool's own records and are not read. A later line for the same theorem replaces an earlier one.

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
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from . import api, lean, rubric, screens
from .lean import imports
from .scan import Scan, pool_row
from .shapes import Definition, ReadingRecord, Readings, Row, is_obj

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


@dataclass
class Catalog:
    folder: Path
    rows: dict[str, Row] = field(default_factory=dict[str, Row])
    status: dict[str, Status] = field(default_factory=dict[str, Status])
    meta: Meta | None = None
    readings: dict[str, ReadingRecord] = field(default_factory=dict[str, ReadingRecord])  # by theorem id
    tried: frozenset[str] = frozenset()  # theorem ids a trial already took (`tried` in `readings/`)
    _new_days: set[str] = field(default_factory=set[str])

    # ------------------------------------------------------------------ files

    @classmethod
    def load(cls, folder: str | Path) -> Catalog:
        f = Path(folder)
        cat = cls(f)
        for p in sorted((f / "rows").glob("*.jsonl.gz")):
            for r in _read_lines(p):
                cat.rows[r["theorem_id"]] = r
        for p in sorted((f / "status").glob("*.jsonl")):
            for s in _read_lines(p):
                cat.status[s["theorem_id"]] = s  # pyright: ignore[reportArgumentType]
        m = f / "meta.json"
        cat.meta = json.loads(m.read_text()) if m.exists() else None
        cat.readings, cat.tried = load_readings(f)
        return cat

    def save(self) -> None:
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
    out: dict[str, ReadingRecord] = {}
    tried: set[str] = set()
    for p in sorted(Path(folder, "readings").glob("*.jsonl")):
        try:
            entries = list(_read_lines(p))
        except ValueError as e:
            raise ValueError(f"{p}: not a readings file: {e}") from None
        for x in entries:
            tid = x.get("theorem_id")
            if not isinstance(tid, str):
                continue
            if x.get("tried"):
                tried.add(tid)
            rd = x.get("reading")
            if (
                x.get("not_read")
                or x.get("defs_shortened")
                or not is_obj(rd)
                or not isinstance(rd.get("signals"), list)
            ):
                out.pop(tid, None)
                continue
            out[tid] = rd  # pyright: ignore[reportArgumentType]  a reading record, as the format says
    return out, frozenset(tried)


# ---------------------------------------------------------------------- the read backlog


class BacklogEntry(TypedDict):
    theorem_id: str
    theorem_name: str
    reading_class: str
    checked: bool
    uncertain: bool
    defs: int


class SavedBacklog(TypedDict):
    """A run's backlog as `backlog.json` keeps it: the catalog refresh it came from, the entries in order, the rows
    of those not in the pool, and the readings the entries were taken with, by name (a backlog saved before the
    catalog had readings has none: its readings are the state's)."""

    catalog_asof: str | None
    entries: list[BacklogEntry]
    rows: dict[str, Row]
    readings: NotRequired[Readings]


def reading_of(cat: Catalog, readings: Readings, r: Row) -> ReadingRecord | None:
    """A theorem's reading for the backlog: the catalog's (by id), else `readings`' (the state's, by name)."""
    return cat.readings.get(r["theorem_id"]) or readings.get(r["theorem_name"])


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
        if r is None or tid in excluded or tid in cat.tried or current_screen(cat, r, own_accounts):
            continue
        if (r.get("created_by_username") or "") in own_accounts:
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
        imps = imports(r.get("preamble") or "")
        if sum(m.startswith(lean.DEF_PREFIX) for m in imps) > max_closure or lean.closure_out(
            r, known, max_closure=max_closure
        ):
            continue  # its recheck would flag the closure: the place goes to a theorem that can be a leaf
        out.append(
            {
                "theorem_id": tid,
                "theorem_name": r["theorem_name"],
                "reading_class": cl,
                "checked": bool(x.get("checked_by")),
                "uncertain": bool(x.get("uncertain")),
                "defs": sum(m.startswith("Definitions.") for m in imps),
            }
        )
    order = {c: k for k, c in enumerate((*rubric.DEFAULT_CLASSES, "moderate-hard"))}
    out.sort(key=lambda e: (not e["checked"], e["uncertain"], order[e["reading_class"]], e["defs"], e["theorem_id"]))
    return out[:limit]


# ---------------------------------------------------------------------- helpers


def _day(created_at: str) -> str:
    return created_at[:10]


def _read_lines(p: Path) -> Iterable[dict[str, Any]]:
    data = p.read_bytes()
    text = (gzip.decompress(data) if p.suffix == ".gz" else data).decode("utf-8")
    for line in text.split("\n"):  # not splitlines: a statement may hold U+2028, which json.dumps keeps as it is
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
