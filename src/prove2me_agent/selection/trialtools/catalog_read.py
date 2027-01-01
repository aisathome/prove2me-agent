# SPDX-License-Identifier: Apache-2.0
"""The catalog's reading store and its standard summary: the offline steps of a catalog reading pass.

The store is `<catalog>/readings/<created month>-<part>.jsonl`, one line a theorem (the format `catalog.py` reads as
a contract): {theorem_id, theorem_name, reading, origin, ...}. A file is written only when its text changes, with
sorted keys and lines in creation order, so a store kept in git changes only where a reading did.

    p2m-select catalog-summary                    the catalog's standard summary (Markdown): the one way it is shown,
                                                  the same sections and rows every time, zeros kept
    p2m-select catalog-seed                       the selection state's readings into the store (by theorem id)
    p2m-select catalog-mark tried                 mark each reading whose theorem the leaf register holds (`tried`)
    p2m-select catalog-mark live-check --recheck FILE --by LABEL
                                                  record a selection's live recheck in the store and the statuses
    p2m-select catalog-mark not-read              a reading too wide to check with its full definitions: not read
    p2m-select catalog-mark computational --name-regex RE --label TEXT
                                                  theorems that need a certified computation: never read
    p2m-select catalog-mark fix-shortened         a reading checked with full definitions is no longer shortened

The catalog folder is --catalog or P2M_CATALOG_DIR; the state (`catalog-seed`) is --state or P2M_STATE_DIR. None of
these commands asks prove2me anything. Preparing and collecting the reader batches is not here: those steps ask
prove2me for definitions and change what a reader is shown.
"""

from __future__ import annotations

import collections
import json
import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

from prove2me_agent.common import pii

from .. import catalog, lean, rubric
from ..state import State

Json = dict[str, Any]
Store = dict[str, Json]

PER_FILE = 10_000  # store lines a file
FULL_CAP = 60  # modules: a closure walked this far is "or more" in a not-read reason


# ---------------------------------------------------------------------- the store


def _lines(p: Path) -> list[Json]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def load_store(cat_dir: Path) -> Store:
    """{theorem id: store entry}; a later line for the same theorem replaces an earlier one."""
    out: Store = {}
    for p in sorted((cat_dir / "readings").glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").split("\n"):
            if line.strip():
                x = json.loads(line)
                out[x["theorem_id"]] = x
    return out


def save_store(cat_dir: Path, store: Store, cat: catalog.Catalog) -> None:
    """The store, by the created month of each theorem (from the catalog's statuses), PER_FILE lines a part. A part
    is replaced whole (written beside it and renamed), and a part file this layout no longer has is removed: every
    entry is in the parts just written, and a stale copy would win on the next load."""
    by_month: dict[str, list[Json]] = collections.defaultdict(list)
    for x in store.values():
        created = cat.status[x["theorem_id"]]["created_at"]
        by_month[created[:7]].append({**x, "_c": created})
    d = cat_dir / "readings"
    d.mkdir(exist_ok=True)
    kept: set[str] = set()
    for month, xs in sorted(by_month.items()):
        xs.sort(key=lambda x: (x["_c"], x["theorem_id"]))
        for k in range(0, len(xs), PER_FILE):
            part = [{a: b for a, b in x.items() if a != "_c"} for x in xs[k : k + PER_FILE]]
            text = "".join(json.dumps(x, sort_keys=True, ensure_ascii=False) + "\n" for x in part)
            p = d / f"{month}-{k // PER_FILE + 1}.jsonl"
            kept.add(p.name)
            if not p.exists() or p.read_text(encoding="utf-8") != text:
                tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, p)
    for p in d.glob("*.jsonl"):
        if p.name not in kept:
            p.unlink()


def screened(v: Any) -> tuple[Any, int]:
    """`v` with every text the personal-data screen would stop (`pii.hits`) left out, at any depth (a reader's note,
    a first reading's note), an object's key included (the key and its value go), and how many were left out. The
    store is kept in a public repository."""
    if isinstance(v, str):
        return (None, 1) if pii.hits(v) else (v, 0)
    if isinstance(v, dict):
        out: Json = {}
        n = 0
        for k, x in v.items():  # pyright: ignore[reportUnknownVariableType]
            if isinstance(k, str) and pii.hits(k):
                n += 1
                continue
            y, m = screened(x)
            n += m
            if y is not None or x is None:
                out[k] = y
        return out, n
    if isinstance(v, list):
        items: list[Any] = []
        n = 0
        for x in v:  # pyright: ignore[reportUnknownVariableType]
            y, m = screened(x)
            n += m
            if y is not None or x is None:
                items.append(y)
        return items, n
    return v, 0


def seed(cat_dir: Path, state_dir: Path) -> str:
    """The selection state's readings (by name) into the store (by id), where the name is one catalog theorem's and
    the store has no entry for it yet. A text in a reading that the personal-data screen would stop is left out
    (`screened`); a reading whose signals or checker it would cut is not seeded (the state keeps it, and a run takes it
    from there by name)."""
    cat, st = catalog.Catalog.load(cat_dir), State.load(state_dir)
    store = load_store(cat_dir)
    by_name: dict[str, list[str]] = collections.defaultdict(list)
    for tid, s in cat.status.items():
        by_name[s["theorem_name"]].append(tid)
    added = ambiguous = dropped = 0
    for name, rd in st.readings.items():
        ids = by_name.get(name, [])
        if len(ids) != 1:
            ambiguous += len(ids) > 1
            continue
        if ids[0] not in store and "signals" in rd:
            kept, n = screened(rd)
            dropped += n
            cut = not isinstance(kept.get("signals"), list) or len(kept["signals"]) != len(rd["signals"])
            if cut or kept.get("checked_by") != rd.get("checked_by"):
                continue
            store[ids[0]] = {"theorem_id": ids[0], "theorem_name": name, "reading": kept, "origin": "selection state"}
            added += 1
    save_store(cat_dir, store, cat)
    return (
        f"seed: {added} readings from the state ({len(st.readings)} there; {ambiguous} names on several theorems "
        f"left out); {dropped} texts the personal-data screen would stop left out; the store holds {len(store)} of "
        f"{len(cat.status)} catalog theorems"
    )


# ---------------------------------------------------------------------- marks


def not_read(store: Store) -> int:
    """A theorem too wide to read with its full definitions (`too_wide_to_check`) has no class in the catalog: its
    entry says why (`not_read`) and keeps its reading from shortened definitions as `shortened_reading`, which is no
    hardness reading."""
    n = 0
    for x in store.values():
        w = x.get("too_wide_to_check")
        if not w:
            continue
        if "reading" in x:
            x["shortened_reading"] = x.pop("reading")
        x["not_read"] = (
            f"too wide to read: its definitions are {w['modules']} modules"
            f"{' or more' if w['modules'] >= FULL_CAP else ''}, {w['chars']:,} characters"
        )
        n += 1
    return n


def mark_not_read(cat_dir: Path) -> str:
    cat = catalog.Catalog.load(cat_dir)
    store = load_store(cat_dir)
    n = not_read(store)
    save_store(cat_dir, store, cat)
    return f"mark-not-read: {n} theorems too wide to read"


def mark_computational(cat_dir: Path, name_regex: str, label: str) -> str:
    """Theorems whose name matches `name_regex` need a certified computation, not a proof by hand: an entry with no
    reading and `not_read` "computational: <label>, not read", so they never count as read or as candidates. An
    entry the theorem already has keeps its `tried` mark and its live check."""
    rx = re.compile(name_regex)
    cat = catalog.Catalog.load(cat_dir)
    store = load_store(cat_dir)
    n = 0
    for tid, r in cat.rows.items():
        if rx.match(r.get("theorem_name") or "") and not store.get(tid, {}).get("computational"):
            old = store.get(tid, {})
            store[tid] = {
                **{k: old[k] for k in ("tried", "live_check") if k in old},
                "theorem_id": tid,
                "theorem_name": r["theorem_name"],
                "origin": "mark-computational",
                "computational": True,
                "not_read": f"computational: {label}, not read",
            }
            n += 1
    save_store(cat_dir, store, cat)
    return f"mark-computational: {n} theorems marked"


def mark_tried(cat_dir: Path, registry: Path) -> str:
    """Mark each reading whose theorem a trial took (it is in the leaf register): "tried": {"leaf": its leaf id,
    "first_selection": the selection that first took it}. A mark the register no longer supports is removed."""
    cat = catalog.Catalog.load(cat_dir)
    store = load_store(cat_dir)
    if not registry.exists():
        raise FileNotFoundError(f"no leaf register at {registry}: every tried mark would be removed")
    leaves: dict[str, Json] = {}
    for x in _lines(registry):
        leaves[x["theorem_id"]] = {"leaf": x["id"], "first_selection": x.get("selection")}
    n = 0
    for t, x in store.items():
        if t in leaves:
            x["tried"] = leaves[t]
            n += 1
        else:
            x.pop("tried", None)
    save_store(cat_dir, store, cat)
    return f"mark-tried: {n} readings of theorems we took into a trial"


def clear_shortened(entry: Json) -> bool:
    """A reading checked with the full definitions (`checked_full_defs`) is no longer a shortened reading: the flag
    moves to `first_read_defs_shortened`, so the selection (which skips `defs_shortened`) and the counts see it."""
    if entry.get("checked_full_defs") and entry.pop("defs_shortened", None):
        entry["first_read_defs_shortened"] = True
        return True
    return False


def fix_shortened(cat_dir: Path) -> str:
    cat = catalog.Catalog.load(cat_dir)
    store = load_store(cat_dir)
    n = sum(clear_shortened(x) for x in store.values())
    save_store(cat_dir, store, cat)
    return f"fix-shortened: {n} readings checked with full definitions are no longer marked shortened"


def mark_live_check(cat_dir: Path, recheck: Path, by: str) -> str:
    """Record a selection's live recheck (a recheck file: {"asof", "items": [...]}) in the catalog: each rechecked
    theorem's store entry gets "live_check": {"at", "by", "status", "out" (the flags that put it out, empty when it
    passed), "orphan", "closure_modules", "closure_limit" (the limit a closure-size flag failed against, when there
    is one) and "defs_failed" (when the recheck gives it: definitions whose lookup failed)}; a theorem prove2me no
    longer lists Open is closed in the statuses (closed_seen = the check's time), as the next refresh would do. A
    later check of a theorem replaces the earlier."""
    cat = catalog.Catalog.load(cat_dir)
    store = load_store(cat_dir)
    d = json.loads(recheck.read_text())
    at = d["asof"]
    marked = closed = 0
    items: list[Json] = d["items"]
    for it in items:
        t = it["theorem_id"]
        check = {
            "at": at,
            "by": by,
            "status": it.get("status"),
            "out": list(it.get("flags") or []),
            "orphan": bool(it.get("orphan")),
            "closure_modules": len(it.get("closure_now") or []),
        }
        flags = [str(f) for f in cast(list[object], it.get("flags") or [])]
        parts = [p for f in flags if f.startswith("closure: ") for p in f.removeprefix("closure: ").split("; ")]
        limits = [n[1] for p in parts if (n := lean.closure_need(p)) and n[1] is not None]
        if limits:
            check["closure_limit"] = limits[0]  # the limit a closure-size flag failed against
        if "defs_failed" in it:  # definitions whose lookup failed: their "not resolved" may not be final
            check["defs_failed"] = [str(x) for x in cast(list[object], it["defs_failed"] or [])]
        if t in store:
            store[t]["live_check"] = check
            marked += 1
        s = cat.status.get(t)
        if s is not None and s["open"] and it.get("status") not in (None, "Open"):
            s["open"] = False
            s["closed_seen"] = s["closed_seen"] or at
            closed += 1
    save_store(cat_dir, store, cat)
    cat.save()
    return f"mark-live-check: {marked} readings marked, {closed} theorems closed, from {len(items)} rechecked ({at})"


# ---------------------------------------------------------------------- the summary

# The one way the catalog is shown: fixed sections, fixed rows in this order, zeros kept.
CLASSES = (
    "trivial",
    "easy",
    "moderate",
    "moderate-hard",
    "hard",
    "very hard",
    "extremely hard",
    "research-level",
    "false_risk",
)
NOT_READ = ("not read: too wide", "not read: computational", "unread: new since the last reading pass")
UNREAD_ATTEMPTED = "unread"  # an attempted theorem with no refreshed reading (of any age)
OUTCOMES = ("proved", "closed by reuse", "not proved", "running")


def in_lane(rd: Json) -> bool:
    """A trial candidate's reading: easy or moderate, or moderate-hard with long_chain its only hard signal; not
    trivial or false_risk (`catalog.backlog`'s test)."""
    if rd.get("trivial") or rd.get("false_risk"):
        return False
    cl = rubric.classify(rd["signals"])
    hard = [s for s in rd["signals"] if s in rubric.HARD_SIGNALS]
    return cl in ("easy", "moderate") or (cl == "moderate-hard" and hard == ["long_chain"])


def grade(signals: Iterable[str]) -> str:
    """The rubric's class, with its hard class split for the summary only (the rubric and the selection are
    unchanged): hard = 2 hard signals and an easy marker, very hard = 2 hard signals and no easy marker, extremely
    hard = all 3 hard signals."""
    sig = list(signals)
    cl = rubric.classify(sig)
    if cl != "hard":
        return cl
    s = set(sig)
    if len(s & set(rubric.HARD_SIGNALS)) == len(rubric.HARD_SIGNALS):
        return "extremely hard"
    return "hard" if s & set(rubric.EASY_MARKERS) else "very hard"


def class_of(entry: Json | None) -> str:
    """A store entry's row in the summary: its class, why it has none, or unread (no entry: the theorem arrived in a
    refresh after the last reading pass)."""
    if not entry:
        return NOT_READ[2]
    rd = entry.get("reading")
    if rd and entry.get("defs_shortened") and (entry.get("too_wide_to_reread") or entry.get("too_wide_to_check")):
        return NOT_READ[0]  # a shortened-definition reading whose closure is too wide to read whole has no class
    if rd:
        if rd.get("trivial"):
            return "trivial"
        if rd.get("false_risk"):
            return "false_risk"
        return grade(rd["signals"])
    why = entry.get("not_read") or ""
    return NOT_READ[1] if entry.get("computational") or why.startswith("computational") else NOT_READ[0]


def lane_of(entry: Json | None) -> bool:
    """A trial candidate as the selection sees it: an in-lane reading from the full definitions."""
    return bool(entry and entry.get("reading") and not entry.get("defs_shortened") and in_lane(entry["reading"]))


def _cell(v: object) -> str:
    return f"{v:,}" if isinstance(v, int) else str(v)


def _table(head: tuple[str, ...], rows: Iterable[tuple[object, ...]]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" if i == 0 else "---:" for i in range(len(head))) + "|"]
    out += ["| " + " | ".join(_cell(v) for v in r) + " |" for r in rows]
    return "\n".join(out)


def summary(cat_dir: Path) -> str:
    """The catalog's standard summary, in Markdown: size, the static screen, the readings of the open screen-passing
    theorems, and our results by refreshed class (`attempted/`, when it holds outcomes). Reads the statuses and the
    store only (not the rows)."""
    meta = json.loads((cat_dir / "meta.json").read_text())
    status = {x["theorem_id"]: x for p in sorted((cat_dir / "status").glob("*.jsonl")) for x in _lines(p)}
    store = load_store(cat_dir)
    open_ = [x for x in status.values() if x["open"]]
    passing = [x for x in open_ if not x.get("screen")]
    out = [
        f"## prove2me catalog: refresh {meta['asof']} UTC",
        "",
        _table(
            ("Theorems", "Count"),
            [
                ("Open now", len(open_)),
                ("Closed since the catalog began", len(status) - len(open_)),
                ("New in the last refresh", meta.get("new", 0)),
                ("Closed in the last refresh", meta.get("closed", 0)),
            ],
        ),
        "",
        "### Static screen (open theorems)",
        "",
    ]
    screens: collections.Counter[str] = collections.Counter(x["screen"] for x in open_ if x.get("screen"))
    whole = max(len(open_), 1)
    out += [
        _table(
            ("Screen", "Count", "Share"),
            [("passes", len(passing), f"{len(passing) / whole:.1%}")]
            + [(s, n, f"{n / whole:.1%}") for s, n in sorted(screens.items(), key=lambda kv: (-kv[1], kv[0]))],
        ),
        "",
        "### Readings (open, screen-passing theorems)",
        "",
    ]
    count: collections.Counter[str] = collections.Counter()
    lane: collections.Counter[str] = collections.Counter()
    tried: collections.Counter[str] = collections.Counter()
    for x in passing:
        e = store.get(x["theorem_id"])
        k = class_of(e)
        count[k] += 1
        if e is not None and lane_of(e):
            lane[k] += 1
            if e.get("tried"):
                tried[k] += 1
    rows: list[tuple[object, ...]] = [(k, count[k], lane[k], tried[k], lane[k] - tried[k]) for k in CLASSES + NOT_READ]
    rows.append(
        (
            "**total**",
            len(passing),
            sum(lane.values()),
            sum(tried.values()),
            sum(lane.values()) - sum(tried.values()),
        )
    )
    out += [_table(("Class", "Count", "Lane candidates", "Tried, still open", "Untried lane"), rows), ""]
    att = cat_dir / "attempted"
    outcomes = _lines(att / "outcomes.jsonl")
    if outcomes:
        astore = load_store(att)
        by: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
        for o in outcomes:
            e = astore.get(o["theorem_id"])
            k = class_of(e) if e else UNREAD_ATTEMPTED
            by[k][o["outcome"]] += 1
            by[k]["tried"] += 1
            if o["outcome"] == "not proved" and o.get("platform_status") == "Proved":
                by[k]["others"] += 1
        total: collections.Counter[str] = collections.Counter()
        for c in by.values():
            total.update(c)

        def arow(name: str, c: collections.Counter[str]) -> tuple[object, ...]:
            done = c["tried"] - c["running"]
            ours = c["proved"] + c["closed by reuse"]
            return (name, c["tried"], *(c[o] for o in OUTCOMES), f"{ours / done:.0%}" if done else "–", c["others"])

        meta_a: Json = json.loads((att / "meta.json").read_text()) if (att / "meta.json").exists() else {}
        out += [
            f"### Our results by refreshed class (attempted/, statuses {meta_a.get('asof', '?')} UTC)",
            "",
            _table(
                ("Class", "Tried", *OUTCOMES, "Our rate", "Others proved"),
                [arow(k, by[k]) for k in (*CLASSES, *NOT_READ[:2], UNREAD_ATTEMPTED)] + [arow("**total**", total)],
            ),
            "",
            (
                "Our rate: proved or closed by reuse, of the finished ones. Others proved: not proved by us, Proved "
                "on prove2me now."
            ),
            "",
        ]
    return "\n".join(out)
