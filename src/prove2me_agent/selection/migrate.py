# SPDX-License-Identifier: Apache-2.0
"""Build a state folder (`state.py`) from the files of the research code that ran the earlier selections. It only
reads there.

What it reads, under the research folder:

- `raw/<date>/t<N>-selection/` (also `-proposal`, `-selection-v<K>`): one folder per trial's selection, in trial order:
  - `api_t6_pages*.json.gz` (a full scan of the open theorems) or `api_new_pages*.json.gz` (a trial's window scan;
    large ones split into `.part<K>` files);
  - `api_t6_related.json.gz` (the lookups' snapshot) and `api_recheck.json.gz` (the leaves in hand, rechecked);
  - `api_t6_definitions.json.gz` (definitions resolved by that selection);
  - `readings.json` (that selection's readings; a later folder's reading of a name wins);
  - `creator-yields.json` (the creator counts after that selection);
- `raw/*/selection.json`: every selection's leaves, reserves and moderate-hard leaves;
- `leaves.jsonl`: every registered leaf (leaf id -> theorem id);
- the lookup cache file (gzipped JSON, version 1, the same format as this package's).

What it builds:

- the pool: every scanned row that passes this package's static screens (`screens.screen`) as of its scan, the rows
  of a trial's window marked with that trial; the first scan of a row wins;
- `looked`: every theorem whose submissions any selection fetched (its lookups and its rechecks), with its name when
  a scan saw it;
- `taken`: every registered leaf and every leaf, reserve and moderate-hard leaf of any selection;
- the readings, the creator counts of the latest selection that wrote them, the definitions;
- `scan_floor`: the latest window scan's young bound (where the next window scan stops); `leaf_ids`.

A reading whose signals the rubric does not know is left out and counted. `migration.json` records the counts.
"""

from __future__ import annotations

import gzip
import json
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from . import cache as cache_mod
from . import rubric, scan
from .shapes import Definition, ReadingRecord, Readings, Row, is_list, is_obj, or_empty, or_list
from .state import State
from .store import utcnow, write_json

SELECTION_DIR = re.compile(r"t(\d+)-(selection|proposal)(-v\d+)?")
STATE_FILES = ("pool.json.gz", "history.json.gz", "yields.json", "definitions.json.gz", cache_mod.FILE)


class MigrationError(RuntimeError):
    pass


def _load(path: Path) -> Any:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    return json.loads(path.read_text())


def _part(p: Path) -> int:
    """K of a `<stem>.part<K>.json.gz` file."""
    m = re.search(r"\.part(\d+)\.", p.name)
    if m is None:
        raise TypeError(f"{p.name}: no part number in the name")
    return int(m[1])


def load_split(folder: Path, stem: str) -> Any:
    """`<stem>.json`, `<stem>.json.gz`, or its `<stem>.part<K>.json.gz` parts with their pages joined; None when
    there is none."""
    for name in (stem + ".json", stem + ".json.gz"):
        if (folder / name).exists():
            return _load(folder / name)
    parts = sorted(folder.glob(stem + ".part*.json.gz"), key=_part)
    obj = None
    for p in parts:
        d = _load(p)
        if obj is None:
            obj = d
        else:
            obj["pages"] += d["pages"]
    return obj


def selection_folders(root: Path) -> list[tuple[int, Path]]:
    """[(trial, folder)] of every selection folder under raw/, in trial order."""
    out: list[tuple[int, Path]] = []
    for p in (root / "raw").glob("*/*"):
        m = SELECTION_DIR.fullmatch(p.name)
        if m and p.is_dir():
            out.append((int(m[1]), p))
    return sorted(out, key=lambda x: (x[0], x[1].name))


def registered(root: Path) -> dict[str, str]:
    """leaf id -> theorem id, from leaves.jsonl."""
    f = root / "leaves.jsonl"
    if not f.exists():
        raise MigrationError(f"{f}: no leaf registry")
    out: dict[str, str] = {}
    for line in f.read_text().splitlines():
        if line.strip():
            x = json.loads(line)
            out[x["id"]] = x["theorem_id"]
    return out


def taken_ids(root: Path, leaf_ids: dict[str, str]) -> set[str]:
    out = set(leaf_ids.values())
    for f in (root / "raw").glob("*/selection.json"):
        sel = _load(f)
        for key in ("leaves", "reserves", "moderate_hard"):
            out |= {x["theorem_id"] for x in or_list(sel.get(key)) if is_obj(x) and x.get("theorem_id")}
    return out


def _rows(pages: dict[str, Any]) -> list[Row]:
    return [r for p in pages.get("pages", []) for r in p.get("theorems", [])]


def migrate(
    root: Path,
    out: Path,
    *,
    rev: str,
    own_accounts: frozenset[str],
    lookup_cache: Path | None = None,
    force: bool = False,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Write the state folder `out` from the research folder `root`. Returns the counts (also in migration.json)."""
    root, out = Path(root), Path(out)
    if not (root / "raw").is_dir():
        raise MigrationError(f"{root}: no raw/ folder (not a research folder)")
    have = [f for f in STATE_FILES if (out / f).exists()]
    if have and not force:
        raise MigrationError(f"{out} already holds a state ({', '.join(have)}); give --force to replace it")
    folders = selection_folders(root)
    if not folders:
        raise MigrationError(f"{root}: no selection folders under raw/")
    leaf_ids = registered(root)
    taken = taken_ids(root, leaf_ids)

    pool: dict[str, Row] = {}
    names: dict[str, str] = {}
    looked: set[str] = set()
    readings: dict[str, Any] = {}  # as the files hold them; checked below
    definitions: dict[str, Definition] = {}
    yields: dict[str, list[int]] | None = None
    scan_floor: str | None = None
    scans: dict[str, dict[str, Any]] = {}
    skipped: Counter[str] = Counter()
    for n, f in folders:
        full = load_split(f, "api_t6_pages")
        window = load_split(f, "api_new_pages")
        for kind, pg in (("full", full), ("window", window)):
            if pg is None:
                continue
            rows = _rows(pg)
            names.update({r["theorem_id"]: r["theorem_name"] for r in rows if r.get("theorem_name")})
            w = or_empty(pg.get("window"))
            if kind == "window" and w.get("complete") is False:
                skipped["incomplete scan"] += 1
                continue
            floor = w.get("floor") if kind == "window" else None
            res: scan.Scanned = {"asof": pg["asof"], "floor": floor or "1970-01-01T00:00:00", "rows": rows}
            passed, dropped = scan.screen_window(res, rev, taken, own_accounts)
            new = 0
            for r in passed:
                if r["theorem_id"] not in pool:
                    pool[r["theorem_id"]] = {**r, **({"window": n} if kind == "window" else {})}
                    new += 1
            scans[f"{f.parent.name}/{f.name}:{kind}"] = {
                "rows": len(rows),
                "passed": len(passed),
                "new": new,
                "dropped": dropped,
            }
            if kind == "window" and w.get("young") and (scan_floor is None or w["young"] > scan_floor):
                scan_floor = w["young"]
        for name in ("api_t6_related", "api_recheck"):
            snap = load_split(f, name)
            if snap:
                looked |= set(or_empty(snap.get("subs")))
        d = load_split(f, "api_t6_definitions")
        if d:
            definitions.update({k: v for k, v in or_empty(d.get("by_slug")).items() if v})
        if (f / "readings.json").exists():
            readings.update(_load(f / "readings.json"))
        if (f / "creator-yields.json").exists():
            yields = _load(f / "creator-yields.json").get("counts")

    kept: Readings = {}
    dropped_readings: Counter[str] = Counter()
    for name, x in readings.items():
        if not is_obj(x) or not is_list(x.get("signals")):
            dropped_readings["no signals"] += 1
            continue
        try:
            rubric.classify(x["signals"])
        except ValueError:
            dropped_readings["unknown signals"] += 1
            continue
        kept[name] = cast(ReadingRecord, x)  # an object whose signals the rubric knows
    if yields is None:
        raise MigrationError(f"{root}: no creator-yields.json in any selection folder")

    st = State(
        pool=list(pool.values()),
        looked={t: names.get(t) for t in looked},
        taken=taken,
        readings=kept,
        yields=yields,
        definitions=definitions,
        folder=out,
        extra={"leaf_ids": dict(sorted(leaf_ids.items())), **({"scan_floor": scan_floor} if scan_floor else {})},
    )
    out.mkdir(parents=True, exist_ok=True)
    st.save()

    cache_counts = None
    if lookup_cache is not None:
        data: dict[str, Any] = _load(Path(lookup_cache))
        if data.get("version") != cache_mod.VERSION:
            raise MigrationError(
                f"{lookup_cache}: lookup cache version {data.get('version')} ({cache_mod.VERSION} read)"
            )
        data = {k: data.get(k, {}) for k in ("theorems", "ns", "defs")} | {"version": cache_mod.VERSION}
        write_json(out / cache_mod.FILE, data, indent=None)
        cache_counts = {k: len(data[k]) for k in ("theorems", "ns", "defs")}

    counts = {
        "pool": len(pool),
        "pool_window_rows": dict(sorted(Counter(r.get("window") for r in pool.values() if r.get("window")).items())),
        "looked": len(looked),
        "looked_named": sum(1 for t in looked if names.get(t)),
        "taken": len(taken),
        "readings": len(kept),
        "readings_checked": sum(1 for x in kept.values() if x.get("checked_by")),
        "readings_left_out": dict(dropped_readings),
        "yields_creators": len(yields),
        "definitions": len(definitions),
        "leaf_ids": len(leaf_ids),
        "scan_floor": scan_floor,
        "selection_folders": len(folders),
        "last_trial": folders[-1][0],
        "lookup_cache": cache_counts,
        "skipped": dict(skipped),
    }
    write_json(
        out / "migration.json",
        {
            "asof": utcnow(),
            "from": str(root),
            "lookup_cache": str(lookup_cache) if lookup_cache else None,
            "rev": rev,
            "counts": counts,
            "scans": scans,
        },
    )
    State.load(out)  # it must load back
    log(json.dumps(counts, indent=1))
    return counts
