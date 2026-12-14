# SPDX-License-Identifier: Apache-2.0
"""The window scan: the open theorems created since the previous scan's bound, read newest first, screened, and
added to the pool. Theorems younger than two days are left for the next trial's window (their bound moves with it).
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Collection
from typing import TypedDict

from . import api, screens
from .shapes import Row

MAX_PAGES = 60
SCAN_HI = 40_000  # the offset bound of the bisection for the first page of the window


class Scan(TypedDict):
    """A window scan as `scan_window` returns it and scan.json.gz keeps it."""

    asof: str
    floor: str
    young: str
    first_offset: int
    rows: list[Row]
    complete: bool


class Scanned(TypedDict):
    """What the screens need of a scan (a migrated scan has no more)."""

    asof: str
    floor: str
    rows: list[Row]


def _t(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s[:19])


def created_at(c: api.Client, rev: str, offset: int) -> dt.datetime:
    code, d = c.get(api.open_theorems_path(rev, offset, limit=1))
    rows = d.get("theorems") if code == 200 else None
    if not rows:
        raise RuntimeError(f"scan: no row at offset {offset} (HTTP {code})")
    return _t(rows[0]["created_at"])


def scan_window(c: api.Client, rev: str, floor: str, now: str, max_pages: int = MAX_PAGES, hi: int = SCAN_HI) -> Scan:
    """Pages of open theorems from the first one older than two days down to `floor`. `complete` is False when it
    stopped early (page limit, an error): such a scan must not move the bound."""
    young = _t(now) - dt.timedelta(days=screens.MIN_AGE_DAYS)
    lo = 0
    if created_at(c, rev, hi - 1) >= young:
        raise RuntimeError(f"scan: the newest {hi} rows are all younger than two days; raise the bound")
    while hi - lo > api.PAGE:
        mid = (lo + hi) // 2
        if created_at(c, rev, mid) < young:
            hi = mid
        else:
            lo = mid
    rows: list[Row] = []
    off, done = lo, False
    for _ in range(max_pages):
        code, d = c.get(api.open_theorems_path(rev, off))
        if code != 200:
            break
        page: list[Row] = d.get("theorems") or []
        if not page:
            done = True
            break
        rows += page
        if min(_t(r["created_at"]) for r in page) < _t(floor):
            done = True
            break
        off += api.PAGE
    return {"asof": now, "floor": floor, "young": young.isoformat(), "first_offset": lo, "rows": rows, "complete": done}


def screen_window(
    scan: Scanned, rev: str, excluded: Collection[str], own_accounts: frozenset[str]
) -> tuple[list[Row], dict[str, int]]:
    """The window's rows (created since the floor) through the static screens: (passed rows, {reason: n})."""
    asof = _t(scan["asof"])
    seen: set[str] = set()
    passed: list[Row] = []
    dropped: Counter[str] = Counter()
    for r in scan["rows"]:
        if r["theorem_id"] in seen or _t(r["created_at"]) < _t(scan["floor"]):
            continue
        seen.add(r["theorem_id"])
        why = screens.screen(r, rev, asof, excluded, own_accounts)
        if why:
            dropped[why] += 1
        else:
            passed.append(pool_row(r))
    return passed, dict(dropped)


POOL_KEYS = (
    "theorem_id",
    "theorem_name",
    "theorem_title",
    "status",
    "created_at",
    "created_by_username",
    "tags",
    "preamble",
    "formal_statement",
    "natural_language_statement",
    "source",
    "deprecated_at",
    "mathlib_rev",
    "visibility",
)


def pool_row(r: Row) -> Row:
    return {**{k: r.get(k) for k in POOL_KEYS}, "prerank": screens.prerank(r)}
