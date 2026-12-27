# SPDX-License-Identifier: Apache-2.0
"""The catalog: the refresh of every open theorem, its files, and what a selection takes from it."""

from __future__ import annotations

import argparse
import gzip
import json
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.selection import api, catalog, cli, lean
from prove2me_agent.selection.settings import Settings, SettingsError
from prove2me_agent.selection.shapes import Readings, Row
from prove2me_agent.selection.state import State

REV = "1" * 40
T0 = "2030-01-10T00:00:00"
T1 = "2030-01-11T00:00:00"


def row(k: int, day: int = 1, **kw: Any) -> Row:
    r: Row = {
        "theorem_id": f"t{k:04d}",
        "theorem_name": f"P{k % 7}.lemma{k}",
        "theorem_title": "",
        "status": "Open",
        "created_at": f"2030-01-{day:02d}T00:00:{k % 60:02d}",
        "created_by_username": "someone",
        "tags": [],
        "preamble": "import Mathlib",
        "formal_statement": f"theorem P{k % 7}.lemma{k} (n : ℕ) : n + {k} = {k} + n := by sorry",
        "natural_language_statement": "",
        "source": None,
        "deprecated_at": None,
        "mathlib_rev": REV,
        "visibility": "public",
    }
    return {**r, **kw}


class ListClient:
    """prove2me's open list, newest first: `rows` in that order. `before_page(offset)` may change the list between
    two pages; past the end it answers HTTP 500, as prove2me does."""

    def __init__(self, rows: list[Row], before_page: Callable[[int], None] | None = None) -> None:
        self.rows, self.before_page = rows, before_page
        self.requests = 0
        self.cap: int | None = None
        self.offsets: list[int] = []

    def get(self, path: str) -> tuple[int, Any]:
        self.requests += 1
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        off, lim = int(q["offset"][0]), int(q["limit"][0])
        assert q["status"] == ["Open"] and q["env"] == [REV]
        if self.before_page:
            self.before_page(off)
        self.offsets.append(off)
        if off > len(self.rows):
            raise api.StopRun("HTTP 500 twice on /theorems")
        return 200, {"theorems": self.rows[off : off + lim], "total": len(self.rows)}


def newest_first(rows: list[Row]) -> list[Row]:
    return sorted(rows, key=lambda r: r["created_at"], reverse=True)


def test_a_refresh_pages_the_whole_list_with_overlap_and_writes_rows_by_day(tmp_path: Path) -> None:
    rows = newest_first([row(k, day=1 + k % 3) for k in range(450)])
    c = ListClient(rows)
    cat = catalog.Catalog(tmp_path)
    m = cat.refresh(c, REV, T0, frozenset())
    assert c.offsets == [0, 180, 360]  # PAGE - OVERLAP apart; the third page reaches the total
    assert m["complete"] and m["rows"] == 450 and m["new"] == 450 and m["closed"] == 0 and m["open"] == 450
    cat.save()
    assert sorted(p.name for p in (tmp_path / "rows").iterdir()) == [
        "2030-01-01-1.jsonl.gz",
        "2030-01-02-1.jsonl.gz",
        "2030-01-03-1.jsonl.gz",
    ]
    again = catalog.Catalog.load(tmp_path)
    assert set(again.rows) == {r["theorem_id"] for r in rows} and again.meta == m
    assert again.rows["t0001"]["prerank"] is not None and "prerank" not in rows[0]


def test_a_theorem_missing_from_the_list_is_closed_and_unchanged_files_keep_their_bytes(tmp_path: Path) -> None:
    rows = newest_first([row(k) for k in range(30)])
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(rows), REV, T0, frozenset())
    cat.save()
    files = {p: p.read_bytes() for p in tmp_path.rglob("*.jsonl*")}
    popped = rows.pop(3)
    gone = popped["theorem_id"]
    cat = catalog.Catalog.load(tmp_path)
    m = cat.refresh(ListClient(rows), REV, T1, frozenset())
    assert m["closed"] == 1 and m["new"] == 0 and cat.closed() == {gone} and gone not in cat.open_now()
    assert cat.status[gone]["closed_seen"] == T1 and cat.status[gone]["first_seen"] == T0
    cat.save()
    assert all(p.read_bytes() == b for p, b in files.items() if "/rows/" in str(p))  # rows are written once
    status = sorted((tmp_path / "status").iterdir())
    lines = [ln for p in status for ln in p.read_text().splitlines()]
    assert [p.name for p in status] == ["2030-01-1.jsonl"] and len(lines) == 30
    changed = [ln for ln in lines if '"closed_seen": null' not in ln]
    assert len(changed) == 1 and gone in changed[0]  # one line changed: the closed theorem's
    assert catalog.Catalog.load(tmp_path).status[gone]["open"] is False
    rows.append(popped)  # listed again: open again
    cat = catalog.Catalog.load(tmp_path)
    cat.refresh(ListClient(newest_first(rows)), REV, "2030-01-12T00:00:00", frozenset())
    assert cat.status[gone]["open"] and cat.status[gone]["closed_seen"] is None and cat.status[gone]["first_seen"] == T0


def test_a_busy_day_is_split_into_parts_and_a_new_theorem_changes_only_the_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "ROWS_PER_FILE", 10)
    rows = [row(k, created_at=f"2030-01-01T{k // 60:02d}:{k % 60:02d}:00") for k in range(25)]
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())
    cat.save()
    parts = sorted((tmp_path / "rows").iterdir())
    assert [p.name for p in parts] == [f"2030-01-01-{k}.jsonl.gz" for k in (1, 2, 3)]
    before = {p.name: p.read_bytes() for p in parts}
    cat = catalog.Catalog.load(tmp_path)
    assert len(cat.rows) == 25
    late = row(99, created_at="2030-01-01T23:00:00")
    cat.refresh(ListClient(newest_first([*rows, late])), REV, T1, frozenset())
    cat.save()
    after = {p.name: p.read_bytes() for p in sorted((tmp_path / "rows").iterdir())}
    assert [k for k in after if after[k] != before.get(k)] == ["2030-01-01-3.jsonl.gz"]


def test_a_refresh_that_stops_early_closes_nothing_older_than_it_reached(tmp_path: Path) -> None:
    rows = newest_first([row(k, day=1 + k // 200) for k in range(600)])  # days 1..3, newest (day 3) first
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(rows), REV, T0, frozenset())
    old = rows[-1]["theorem_id"]
    busy = ListClient(rows[1:])  # the newest one closed; prove2me is busy after the first page

    def stop(off: int) -> None:
        if off > 0:
            raise api.StopRun("HTTP 503 twice on /theorems")

    busy.before_page = stop
    m = cat.refresh(busy, REV, T1, frozenset())
    assert not m["complete"] and m.get("stopped") == "StopRun: HTTP 503 twice on /theorems" and m["pages"] == 1
    assert cat.status[rows[0]["theorem_id"]]["open"] is False  # newer than the oldest row read: closed
    assert cat.status[old]["open"] and cat.status[old]["closed_seen"] is None  # beyond reach: as it was
    assert old not in cat.open_now()


def test_the_overlap_keeps_a_row_in_sight_when_a_newer_one_closes_between_pages(tmp_path: Path) -> None:
    rows = newest_first([row(k) for k in range(400)])
    c = ListClient(rows)

    def close_some(off: int) -> None:
        if off == 180:
            del c.rows[0:5]  # five theorems above the next page closed: every later row moved up five places

    c.before_page = close_some
    cat = catalog.Catalog(tmp_path)
    m = cat.refresh(c, REV, T0, frozenset())
    assert m["rows"] == 400 and m["complete"]  # the five closed ones were read on the first page


def test_the_static_screen_is_kept_without_the_age_rule(tmp_path: Path) -> None:
    long = row(1, formal_statement="theorem P1.lemma1 (n : ℕ) : " + " + ".join(["n"] * 200) + " = n := by sorry")
    young = row(2, created_at="2030-01-09T23:00:00")
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient([young, long]), REV, T0, frozenset())
    assert cat.status["t0001"]["screen"] == "statement over 600 characters"
    assert cat.status["t0002"]["screen"] is None  # an hour old: the scan's age rule is not the catalog's


def test_the_scan_window_from_the_catalog(tmp_path: Path) -> None:
    rows = newest_first([row(k, day=1 + k % 9) for k in range(90)])
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(rows), REV, T0, frozenset())
    sc = cat.scan("2030-01-03T00:00:00", T0, "2030-01-08T00:00:00")
    days = {r["created_at"][:10] for r in sc["rows"]}
    assert sc["complete"] and days == {f"2030-01-{d:02d}" for d in range(3, 8)}
    assert [r["created_at"] for r in sc["rows"]] == sorted((r["created_at"] for r in sc["rows"]), reverse=True)


def reading(signals: list[str], **kw: Any) -> dict[str, Any]:
    return {"signals": signals, **kw}


def test_the_backlog_takes_read_open_untaken_theorems_best_first(tmp_path: Path) -> None:
    rows = [row(k) for k in range(8)]
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows[1:])), REV, T0, frozenset())  # t0000 is not open
    mh = ["long_chain", "standard"]
    rd: Readings = {
        rows[0]["theorem_name"]: reading(mh, checked_by="c"),  # not open
        rows[1]["theorem_name"]: reading(mh),
        rows[2]["theorem_name"]: reading(mh, checked_by="c"),
        rows[3]["theorem_name"]: reading(["long_chain", "analysis"]),  # hard
        rows[4]["theorem_name"]: reading(mh, false_risk=True),
        rows[5]["theorem_name"]: reading(["standard", "short_chain"]),  # easy, first read only: not a leaf in hand
        rows[6]["theorem_name"]: reading(mh, checked_by="c", uncertain=True),
        rows[7]["theorem_name"]: reading(mh, checked_by="c"),  # taken
    }  # pyright: ignore[reportAssignmentType]
    by_id = {r["theorem_id"]: r for r in rows}
    got = catalog.backlog(cat, rd, by_id, {"t0007"}, 10, max_closure=4)
    assert [e["theorem_id"] for e in got] == ["t0002", "t0006", "t0001"]
    assert catalog.backlog(cat, rd, by_id, {"t0007"}, 2, max_closure=4) == got[:2]
    rd[rows[5]["theorem_name"]]["checked_by"] = "c"
    assert [e["theorem_id"] for e in catalog.backlog(cat, rd, by_id, {"t0007"}, 10, max_closure=4)] == [
        "t0005",
        "t0002",
        "t0006",
        "t0001",
    ]
    cat.status["t0002"]["screen"] = "created by our account"  # a screen it fails now keeps it out
    assert "t0002" not in [e["theorem_id"] for e in catalog.backlog(cat, rd, by_id, {"t0007"}, 10, max_closure=4)]


def test_the_backlog_decides_a_length_screen_of_another_limit_again(tmp_path: Path) -> None:
    mid = "theorem P1.lemma1 (n : ℕ) : " + " + ".join(["n"] * 110) + " = n := by sorry"  # about 470 characters
    rows = [row(1, formal_statement=mid), row(2, formal_statement=mid)]
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())
    assert cat.status["t0001"]["screen"] is None  # under the current limit
    cat.status["t0001"]["screen"] = "statement over 400 characters"  # what a refresh under the old limit recorded
    cat.status["t0002"]["screen"] = "statement over 400 characters"
    rows[1] = {**rows[1], "formal_statement": mid.replace(" = n", " + n" * 60 + " = n")}  # over the current limit too
    rd: Readings = {r["theorem_name"]: reading(["long_chain", "standard"], checked_by="c") for r in rows}  # pyright: ignore[reportAssignmentType]
    by_id = {r["theorem_id"]: r for r in rows}
    assert [e["theorem_id"] for e in catalog.backlog(cat, rd, by_id, set(), 10, max_closure=4)] == ["t0001"]


def test_state_eligible_leaves_out_what_the_catalog_knows_is_closed(tmp_path: Path) -> None:
    pool = [{"theorem_id": f"t{k}", "theorem_name": f"N{k}.l", "prerank": k} for k in range(4)]
    st = State(pool, {}, set(), {}, {}, {}, tmp_path)
    assert [r["theorem_id"] for r in st.eligible(3, 8, closed={"t1", "t3"})] == ["t0", "t2"]


def settings(tmp_path: Path, backlog: int, **sel: Any) -> Settings:
    d = json.loads((Path(__file__).parents[2] / "examples" / "settings.json").read_text())
    d["environment"]["mathlib_rev"] = REV
    d["selection"]["backlog"] = backlog
    d["selection"].update(sel)
    return Settings.from_dict(d)


def test_settings_backlog_defaults_to_none() -> None:
    d = json.loads((Path(__file__).parents[2] / "examples" / "settings.json").read_text())
    d["selection"].pop("backlog", None)
    assert Settings.from_dict(d).backlog == 0


def test_a_run_takes_its_backlog_from_a_fresh_catalog_and_keeps_it_on_a_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [row(k) for k in range(4)]
    cdir, run = tmp_path / "catalog", tmp_path / "run"
    run.mkdir()
    cat = catalog.Catalog(cdir)
    now = "2030-01-10T00:00:00"
    monkeypatch.setattr(cli, "utcnow", lambda: now)
    cat.refresh(ListClient(newest_first(rows[1:])), REV, now, frozenset())
    cat.save()
    rd: Readings = {r["theorem_name"]: reading(["long_chain", "standard"], checked_by="c") for r in rows}  # pyright: ignore[reportAssignmentType]
    st = State([rows[2]], {}, {"t0003"}, rd, {}, {}, tmp_path / "state")
    s = settings(tmp_path, 5)
    a = argparse.Namespace(run=run, catalog=cdir)
    closed, held, extra, _ = cli._from_catalog(a, s, st)  # pyright: ignore[reportPrivateUsage]
    assert closed == frozenset() and held == ["t0001", "t0002"] and set(extra) == {"t0001"}  # t0002 is in the pool
    assert json.loads((run / "backlog.json").read_text())["catalog_asof"] == now
    # a resume holds the same leaves, even with no catalog given and one that changed since
    cat.refresh(ListClient(newest_first(rows[2:])), REV, now, frozenset())
    cat.save()
    _, held2, _, _ = cli._from_catalog(argparse.Namespace(run=run, catalog=None), s, st)  # pyright: ignore[reportPrivateUsage]
    assert held2 == held
    monkeypatch.setattr(cli, "utcnow", lambda: "2030-01-11T00:00:00")  # a day later: a resume still reads it
    closed3, held3, _, _ = cli._from_catalog(a, s, st)  # pyright: ignore[reportPrivateUsage]
    assert held3 == held and closed3 == {"t0001"}


def test_a_stale_or_unfinished_catalog_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cdir = tmp_path / "catalog"
    cat = catalog.Catalog(cdir)
    cat.refresh(ListClient([row(1)]), REV, "2030-01-10T00:00:00", frozenset())
    cat.save()
    s = settings(tmp_path, 1)
    a = argparse.Namespace(run=tmp_path, catalog=cdir)
    monkeypatch.setattr(cli, "utcnow", lambda: "2030-01-10T04:00:00")
    with pytest.raises(SystemExit, match="over 3 h ago"):
        cli._catalog(a, s, "run")  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(cli, "utcnow", lambda: "2030-01-10T01:00:00")
    assert cli._catalog(a, s, "run") is not None  # pyright: ignore[reportPrivateUsage]
    other = settings(tmp_path, 1)
    other.raw["environment"]["mathlib_rev"] = "2" * 40
    with pytest.raises(SystemExit, match="environment"):
        cli._catalog(a, other, "run")  # pyright: ignore[reportPrivateUsage]
    assert cat.meta is not None
    cat.meta = {**cat.meta, "complete": False, "stopped": "StopRun: busy"}
    cat.save()
    with pytest.raises(SystemExit, match="stopped early"):
        cli._catalog(a, s, "run")  # pyright: ignore[reportPrivateUsage]


def test_a_page_with_no_theorem_list_ends_the_refresh_unfinished_and_closes_nothing(tmp_path: Path) -> None:
    rows = newest_first([row(k) for k in range(30)])
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(rows), REV, T0, frozenset())

    class Broken(ListClient):
        def get(self, path: str) -> tuple[int, Any]:
            self.requests += 1
            return 200, {"error": "maintenance"}

    m = cat.refresh(Broken([]), REV, T1, frozenset())
    assert not m["complete"] and m["closed"] == 0 and m.get("stopped") == "no theorem list or total at offset 0"
    assert len(cat.closed()) == 0


def test_a_refresh_that_lists_far_fewer_than_the_total_is_unfinished(tmp_path: Path) -> None:
    class Short(ListClient):
        def get(self, path: str) -> tuple[int, Any]:
            code, d = super().get(path)
            return code, {**d, "total": 1000}

    m = catalog.Catalog(tmp_path).refresh(Short(newest_first([row(k) for k in range(30)])), REV, T0, frozenset())
    assert not m["complete"] and m.get("stopped") == "listed 30 of the 1000 theorems the list gives"


def test_a_gap_between_pages_ends_the_refresh_unfinished(tmp_path: Path) -> None:
    rows = newest_first([row(k) for k in range(400)])
    c = ListClient(rows)

    def close_many(off: int) -> None:
        if off == 180:
            del c.rows[0:25]  # more than the overlap: five open rows would slip between the pages

    c.before_page = close_many
    m = catalog.Catalog(tmp_path).refresh(c, REV, T0, frozenset())
    assert not m["complete"] and "a gap before offset 180" in (m.get("stopped") or "")


def test_personal_data_is_never_kept_and_odd_line_breaks_survive(tmp_path: Path) -> None:
    pii = row(1, natural_language_statement="Ask jane.doe@example.com for the proof.")
    odd = row(2, natural_language_statement="one\u2028two\u2029three")
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient([pii, odd]), REV, T0, frozenset())
    cat.save()
    text = b"".join(__import__("gzip").decompress(p.read_bytes()) for p in (tmp_path / "rows").iterdir())
    assert b"jane.doe" not in text
    again = catalog.Catalog.load(tmp_path)
    assert again.rows["t0001"]["withheld"].startswith("personal-data")
    assert again.status["t0001"]["screen"] == again.rows["t0001"]["withheld"]
    assert again.rows["t0002"]["natural_language_statement"] == "one\u2028two\u2029three"
    assert [r["theorem_id"] for r in again.window("2030-01-01T00:00:00", T0)] == ["t0002"]


def test_an_interrupted_save_leaves_a_catalog_no_run_takes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient([row(1)]), REV, T0, frozenset())
    cat.save()
    cat.refresh(ListClient([row(1), row(2)]), REV, T1, frozenset())

    def boom(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(catalog, "_write_lines", boom)
    with pytest.raises(OSError):
        cat.save()
    meta = catalog.Catalog.load(tmp_path).meta
    assert meta is not None and not meta["complete"] and meta.get("stopped") == "being written"


# ---------------------------------------------------------------------- the catalog's readings


def write_readings(folder: Path, entries: list[dict[str, Any]], name: str = "2030-01-1.jsonl") -> None:
    (folder / "readings").mkdir(parents=True, exist_ok=True)
    (folder / "readings" / name).write_text("".join(json.dumps(e) + "\n" for e in entries))


def entry(r: Row, signals: list[str] | None = None, **kw: Any) -> dict[str, Any]:
    e: dict[str, Any] = {"theorem_id": r["theorem_id"], "theorem_name": r["theorem_name"], "origin": "catalog pass"}
    if signals is not None:
        e["reading"] = {"signals": signals, "trivial": False, "false_risk": False, "uncertain": False, "reader": "r"}
    return {**e, **kw}


EASY = ["few_defs", "short_chain", "standard"]


def test_the_readings_skip_not_read_and_shortened_entries_and_a_later_line_wins(tmp_path: Path) -> None:
    rows = [row(k) for k in range(7)]
    write_readings(
        tmp_path,
        [
            entry(rows[0], EASY),
            entry(rows[1], EASY, defs_shortened=True),  # read from cut definitions: never a leaf
            entry(rows[2], not_read="too wide to read: 30 modules", shortened_reading={"signals": EASY}),
            entry(rows[3]),  # no reading
            entry(rows[4], EASY, tried={"leaf": "p2m-000004", "first_selection": "2030-01-01"}),
            entry(rows[5], EASY),
            entry(rows[5], ["analysis", "long_chain"]),  # read again: the later line wins
            entry(rows[6], EASY),
        ],
    )
    write_readings(tmp_path, [entry(rows[6], EASY, defs_shortened=True)], name="2030-02-1.jsonl")
    got, tried = catalog.load_readings(tmp_path)
    assert set(got) == {"t0000", "t0004", "t0005"} and tried == {"t0004"}
    assert got["t0005"]["signals"] == ["analysis", "long_chain"] and got["t0000"].get("reader") == "r"
    assert catalog.load_readings(tmp_path / "nothing") == ({}, frozenset())
    cat = catalog.Catalog.load(tmp_path)
    assert set(cat.readings) == set(got) and cat.tried == tried
    (tmp_path / "readings" / "2030-03-1.jsonl").write_text("{not json\n")
    with pytest.raises(ValueError, match="not a readings file"):
        catalog.load_readings(tmp_path)


def test_a_loaded_catalog_keeps_one_copy_of_each_field_name_and_short_text(tmp_path: Path) -> None:
    """Rows, statuses and readings are read line by line, and json.loads makes new strings for each line: the catalog
    keeps one object per field name and per short text instead (a selection's peak memory), with equal values."""
    long_nl = "x" * (catalog.SHARE_MAX + 1)
    rows = [row(k, natural_language_statement=long_nl) for k in range(3)]
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())
    cat.save()
    deep: Any = "end"
    for _ in range(2000):  # deeper than the recursion limit: kept as decoded, not refused
        deep = [deep]
    write_readings(
        tmp_path, [entry(r, EASY, reading={**entry(r, EASY)["reading"], "reader": "reader-a"}) for r in rows]
    )
    write_readings(tmp_path, [{"theorem_id": "t0099", "meta": deep}], name="2030-02-1.jsonl")
    files = {
        str(x["theorem_id"]): x
        for p in (tmp_path / "rows").iterdir()
        for x in map(json.loads, gzip.decompress(p.read_bytes()).splitlines())
    }
    for keep in (None, catalog.RowKeep(ids=frozenset(files))):
        got = catalog.Catalog.load(tmp_path, keep)
        a, b = got.rows["t0000"], got.rows["t0001"]
        assert got.rows == files and list(a) == list(files["t0000"])  # the same values, in the same order
        assert all(ka is kb for ka, kb in zip(a, b, strict=True))
        assert a["mathlib_rev"] is b["mathlib_rev"] and a["visibility"] is b["visibility"]
        assert (
            a["natural_language_statement"] == long_nl
            and a["natural_language_statement"] is not b["natural_language_statement"]
        )
    lines = catalog.readings_lines(tmp_path)
    assert [x["theorem_id"] for x in lines] == ["t0000", "t0001", "t0002", "t0099"] and lines[3]["meta"] == deep
    ra, rb = lines[0]["reading"], lines[1]["reading"]
    assert next(iter(lines[0])) is next(iter(lines[1])) and ra["reader"] is rb["reader"]
    assert ra["signals"] == EASY and all(x is y for x, y in zip(ra["signals"], rb["signals"], strict=True))
    whole = catalog.Catalog.load(tmp_path)
    sa, sb = whole.status["t0000"], whole.status["t0001"]
    assert all(ka is kb for ka, kb in zip(sa, sb, strict=True))


def test_the_backlog_takes_the_catalogs_reading_before_the_states(tmp_path: Path) -> None:
    def imp(*ks: int) -> str:
        return "import Mathlib\n" + "".join(f"import Definitions.Def_D{k}\n" for k in ks)

    rows = [row(k) for k in range(6)]
    rows[5] = row(5, preamble=imp(0, 1))  # two definition modules it imports, five in its whole closure
    known: dict[str, Any] = {
        f"D{k}": {"definition": imp(*deps)} for k, deps in ((0, (2,)), (1, (4,)), (2, (3,)), (3, ()), (4, ()))
    }
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())
    cat.save()
    write_readings(
        tmp_path,
        [
            entry(rows[0], EASY, reading={**entry(rows[0], EASY)["reading"], "checked_by": "c"}),
            entry(rows[1], ["analysis", "long_chain"]),  # the catalog says hard: the state's easy is not used
            entry(rows[2], EASY, defs_shortened=True),  # gives no reading: the state's is used
            entry(rows[3], EASY, reading={**entry(rows[3], EASY)["reading"], "checked_by": "c"}, tried={"leaf": "x"}),
            entry(rows[5], EASY, reading={**entry(rows[5], EASY)["reading"], "checked_by": "c"}),
        ],
    )
    cat = catalog.Catalog.load(tmp_path)
    easy = reading(EASY, checked_by="c")
    state: Readings = {rows[1]["theorem_name"]: easy, rows[2]["theorem_name"]: easy}  # pyright: ignore[reportAssignmentType]
    by_id = {r["theorem_id"]: r for r in rows}

    def ids(limit: int, defs: dict[str, Any]) -> list[str]:
        return [e["theorem_id"] for e in catalog.backlog(cat, state, by_id, set(), 10, max_closure=limit, defs=defs)]

    assert ids(4, known) == ["t0000", "t0002"]  # t0003 a trial took; t0005's known closure is over the limit
    assert ids(25, known) == ["t0000", "t0002", "t0005"]
    assert ids(4, {}) == ["t0000", "t0002", "t0005"]  # its closure not known yet: the recheck decides
    assert ids(1, {}) == ["t0000", "t0002"]  # it imports more modules than the limit itself
    assert catalog.reading_of(cat, state, rows[1]) == cat.readings["t0001"]


def test_a_theorem_the_catalog_marks_not_read_takes_no_reading_from_the_state(tmp_path: Path) -> None:
    rows = [row(k) for k in range(3)]
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())
    cat.save()
    write_readings(
        tmp_path,
        [
            entry(rows[0], computational=True, not_read="computational: x, not read"),
            entry(rows[1], EASY, not_read="too wide to read"),
            entry(rows[2], not_read="too wide to read"),
            entry(rows[2], EASY, reading={**entry(rows[2], EASY)["reading"], "checked_by": "c"}),  # replaces the mark
        ],
    )
    cat = catalog.Catalog.load(tmp_path)
    easy = reading(EASY, checked_by="c")
    state: Readings = {r["theorem_name"]: easy for r in rows}  # pyright: ignore[reportAssignmentType]
    by_id = {r["theorem_id"]: r for r in rows}
    assert cat.withheld == {"t0000", "t0001"}
    assert catalog.reading_of(cat, state, rows[0]) is None and catalog.reading_of(cat, state, rows[1]) is None
    assert [e["theorem_id"] for e in catalog.backlog(cat, state, by_id, set(), 10, max_closure=25)] == ["t0002"]


D0 = {"definition_name": "D0", "mathlib_rev": REV, "deprecated_at": None, "definition": "import Mathlib\ndef d0 := 0"}


def run_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **sel: Any
) -> tuple[Path, Path, list[Row], dict[str, Any]]:
    """A catalog refreshed days ago with read theorems, a state whose pool holds other rows, and a settings file;
    prove2me answers the recheck of every catalog row (no other path)."""
    rows = [row(k) for k in range(5)]
    rows[0] = row(0, preamble="import Mathlib\nimport Definitions.Def_D0")  # a definition no state has resolved
    cdir, sdir, run = tmp_path / "catalog", tmp_path / "state", tmp_path / "run"
    cat = catalog.Catalog(cdir)
    cat.refresh(ListClient(newest_first(rows)), REV, "2030-01-03T00:00:00", frozenset())
    cat.save()
    checked = {"signals": EASY, "trivial": False, "false_risk": False, "uncertain": False, "reader": "r"}
    write_readings(
        cdir,
        [
            entry(rows[0], reading={**checked, "checked_by": "c"}),
            entry(rows[1], reading={**checked, "signals": ["standard"], "checked_by": "c"}),  # moderate
            entry(rows[2], EASY),  # no check reading: not in the backlog
            entry(rows[3], reading={**checked, "checked_by": "c"}),  # easy, but made private since the refresh
        ],
    )
    pool = [row(k, prerank=k) for k in range(10, 14)]  # in the pool, never in the catalog: never looked up
    State(pool, {}, set(), {}, {}, {}, sdir).save()
    d = json.loads((Path(__file__).parents[2] / "examples" / "settings.json").read_text())
    d["environment"]["mathlib_rev"] = REV
    d["trial"] = 99
    d["selection"].update({"leaves": 2, "reserves": 0, "per_source": 2, "in_hand": {}, "mh_in_hand": {}, **sel})
    (tmp_path / "s.json").write_text(json.dumps(d))
    answers: dict[str, Any] = {}
    for r in rows:
        t = r["theorem_id"]
        answers[api.theorem_path(t)] = {"status": "Open", "audits": [], "visibility": "public"}
        answers[api.siblings_path(lean.ns_query(lean.namespace(r["theorem_name"])))] = {"theorems": [], "total": 0}
        answers[api.submissions_path(t)] = {"submissions": []}
        answers[api.decompositions_path(t)] = {"decompositions": []}
        answers[api.missions_path(t)] = {"missions": []}
    answers[api.theorem_path("t0003")]["visibility"] = "private"
    monkeypatch.setenv("P2M_STATE_DIR", str(sdir))
    monkeypatch.setenv("P2M_CATALOG_DIR", str(cdir))
    monkeypatch.setenv("P2M_API_KEY", "")
    monkeypatch.setenv("P2M_QWEN_API_KEY", "")  # a run that made a reader would stop for want of a key
    monkeypatch.setattr(cli, "utcnow", lambda: "2030-01-20T00:00:00")  # the catalog is 17 days old
    return run, sdir, rows, answers


def test_a_run_from_the_catalog_reads_nothing_looks_up_nothing_and_takes_an_old_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fakes import FakeClient

    run, sdir, rows, answers = run_setup(tmp_path, monkeypatch, source="catalog", backlog=5)
    clients: list[FakeClient] = []

    def client(_cfg: Any, cap: int | None) -> FakeClient:
        clients.append(FakeClient({"all": answers}, [D0], cap=cap))
        return clients[-1]

    monkeypatch.setattr(cli, "_client", client)
    settings_file = str(tmp_path / "s.json")
    cli.main(["scan", "--settings", settings_file, "--run", str(run)])
    assert not (run / "scan.json.gz").exists()
    cli.main(["run", "--settings", settings_file, "--run", str(run), "--mh-parent", "3"])
    (c,) = clients
    assert c.cap == 2300 and not c.misses  # the settings' cap; only the recheck's paths
    asked = {p.split("/")[2].split("?")[0] for p in c.paths if p.startswith("/theorems/")}
    assert asked == {"t0000", "t0001", "t0003"}  # the backlog's theorems, nothing of the pool
    assert any(p.startswith("/definitions?") for p in c.paths)  # t0000's definition, resolved by the recheck
    sel = json.loads((run / "dry-run" / "selection.json").read_text())
    assert [x["theorem_id"] for x in sel["leaves"]] == ["t0000", "t0001"]  # t0003 is private now
    rc = {
        x["theorem_id"]: x
        for x in json.loads(__import__("gzip").decompress((run / "result.json.gz").read_bytes()))["recheck"]
    }
    assert rc["t0003"]["flags"] == ["visibility now private"] and rc["t0000"]["closure"] == ["D0"]
    assert sel["search"]["stopped"] == "catalog" and sel["search"]["looked_up"] == 0
    assert sel["rules"]["source"] == "catalog" and sel["run"]["reader"]["backend"] == "none"
    assert sel["leaves"][0]["reading"]["checked_by"] == "c"  # the catalog's reading
    saved = json.loads((run / "backlog.json").read_text())
    assert set(saved["readings"]) == {rows[k]["theorem_name"] for k in (0, 1, 3)}
    # the trial's leaves keep the reading they were taken with, so a later trial can retry them
    (run / "proposal").mkdir()
    proposal = {**json.loads((run / "dry-run" / "selection.json").read_text()), "mode": "proposal"}
    (run / "proposal" / "selection.json").write_text(json.dumps(proposal))
    cli.main(["close", "--settings", settings_file, "--run", str(run)])
    st = State.load(sdir)
    assert st.taken == {"t0000", "t0001"} and st.readings[rows[0]["theorem_name"]].get("checked_by") == "c"
    assert not st.looked and {r["theorem_id"] for r in st.pool} >= {"t0000", "t0001"} and len(st.pool) == 6


def test_a_run_from_the_catalog_whose_budget_runs_out_in_the_recheck_still_proposes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fakes import FakeClient

    run, _, _, answers = run_setup(tmp_path, monkeypatch, source="catalog", backlog=5, lookup_budget=4)

    def client(_cfg: Any, cap: int | None) -> FakeClient:
        return FakeClient({"all": answers}, [D0], cap=cap)

    monkeypatch.setattr(cli, "_client", client)
    cli.main(["run", "--settings", str(tmp_path / "s.json"), "--run", str(run)])
    sel = json.loads((run / "dry-run" / "selection.json").read_text())
    assert sel["leaves"] == [] and sel["shortfall"] == 2  # nothing fully rechecked: nothing taken


def test_tried_theorems_are_never_ranked_and_retried_leaves_get_the_catalogs_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held_id = "00000000-0000-0000-0000-000000000001"
    rows = [row(0), row(1, theorem_id=held_id), row(2)]
    cdir = tmp_path / "catalog"
    cat = catalog.Catalog(cdir)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())
    cat.save()
    write_readings(cdir, [entry(rows[2], EASY, tried={"leaf": "x"})])
    monkeypatch.setattr(cli, "utcnow", lambda: T0)
    st = State([], {}, {held_id}, {}, {}, {}, tmp_path / "state")
    s = settings(tmp_path, 1, in_hand={held_id: rows[1]["theorem_name"]}, mh_in_hand={})
    closed, held, extra, _ = cli._from_catalog(argparse.Namespace(run=tmp_path, catalog=cdir), s, st)  # pyright: ignore[reportPrivateUsage]
    assert closed == {"t0002"} and held == [] and set(extra) == {held_id}


def test_the_backlog_leaves_out_our_own_theorems_whatever_the_refresh_recorded(tmp_path: Path) -> None:
    rows = [row(0), row(1, created_by_username="us")]
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())  # refreshed before "us" was ours
    cat.save()
    write_readings(tmp_path, [entry(r, reading={"signals": EASY, "checked_by": "c"}) for r in rows])
    cat = catalog.Catalog.load(tmp_path)
    by_id = {r["theorem_id"]: r for r in rows}
    got = catalog.backlog(cat, {}, by_id, set(), 10, max_closure=4, own_accounts={"us"})
    assert [e["theorem_id"] for e in got] == ["t0000"]


def test_a_selection_from_the_catalog_needs_one_and_a_backlog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, _, _, _ = run_setup(tmp_path, monkeypatch, source="catalog", backlog=5)
    monkeypatch.delenv("P2M_CATALOG_DIR")
    with pytest.raises(SystemExit, match="give --catalog"):
        cli.main(["run", "--settings", str(tmp_path / "s.json"), "--run", str(run)])
    with pytest.raises(SettingsError, match="selection/backlog"):
        settings(tmp_path, 0, source="catalog")
    with pytest.raises(SettingsError, match="source"):
        settings(tmp_path, 1, source="window")
    assert settings(tmp_path, 1).source == "pool"


def test_the_default_source_still_wants_a_fresh_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, _, _, _ = run_setup(tmp_path, monkeypatch, backlog=5)
    with pytest.raises(SystemExit, match="over 3 h ago"):
        cli.main(["run", "--settings", str(tmp_path / "s.json"), "--run", str(run)])
