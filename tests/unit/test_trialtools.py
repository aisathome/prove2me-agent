# SPDX-License-Identifier: Apache-2.0
"""p2m-select's offline tools (`selection/trialtools/`): the catalog's standard summary, the reading store's marks,
and `progress`."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.selection import cli, retry
from prove2me_agent.selection.store import write_json
from prove2me_agent.selection.trialtools import catalog_read as C

Json = dict[str, Any]
CREATED = "2025-01-0{d}T00:00:00"


def tid(k: str) -> str:
    return (k * 8)[:8] + "-0000-0000-0000-000000000000"


def reading(*signals: str, **flags: Any) -> Json:
    return {"signals": list(signals), "trivial": False, "false_risk": False, "uncertain": False, "reader": "r", **flags}


def make_catalog(root: Path, entries: dict[str, tuple[bool, str | None, Json | None]], day: int = 1) -> Path:
    """A catalog folder: per key (open, screen, store entry or None), a status line, a row and a store line."""
    cat = root / "catalog"
    (cat / "status").mkdir(parents=True)
    (cat / "rows").mkdir()
    (cat / "readings").mkdir()
    status: list[Json] = []
    rows: list[Json] = []
    store: list[Json] = []
    for k, (is_open, screen, entry) in entries.items():
        t = tid(k)
        status.append(
            {
                "theorem_id": t,
                "theorem_name": f"Src{k}.thm",
                "created_at": CREATED.format(d=day),
                "open": is_open,
                "first_seen": "2025-01-01T00:00:00",
                "closed_seen": None if is_open else "2025-01-02T00:00:00",
                "screen": screen,
            }
        )
        rows.append({"theorem_id": t, "theorem_name": f"Src{k}.thm", "created_at": CREATED.format(d=day)})
        if entry is not None:
            store.append({"theorem_id": t, "theorem_name": f"Src{k}.thm", "origin": "test", **entry})
    (cat / "status" / "2025-01-1.jsonl").write_text("".join(json.dumps(s) + "\n" for s in status))
    with gzip.open(cat / "rows" / "2025-01-01-1.jsonl.gz", "wt") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))
    (cat / "readings" / "2025-01-1.jsonl").write_text("".join(json.dumps(x) + "\n" for x in store))
    meta = {"asof": "2025-01-03T10:00:00", "rev": "r1", "total": len(entries), "rows": len(entries), "pages": 1}
    (cat / "meta.json").write_text(
        json.dumps({**meta, "requests": 1, "reached": None, "complete": True, "new": 2, "closed": 1, "open": 1})
    )
    return cat


SUMMARY_ENTRIES: dict[str, tuple[bool, str | None, Json | None]] = {
    "a": (True, None, {"reading": reading("standard", "short_chain"), "tried": {"leaf": "p2m-aaaaaa"}}),
    "b": (True, None, {"reading": reading()}),  # moderate, in the lane
    "c": (True, None, {"reading": reading("long_chain")}),  # moderate-hard, in the lane
    "d": (True, None, {"reading": reading("analysis")}),  # moderate-hard, out of the lane
    "e": (True, None, {"reading": reading("analysis", "structure")}),  # very hard: 2 hard signals, no easy marker
    "g": (True, None, {"reading": reading("analysis", "long_chain", "finite")}),  # hard: 2 and an easy marker
    "h": (True, None, {"reading": reading("analysis", "structure", "long_chain", "standard")}),  # extremely hard
    "i": (  # too wide to read whole: not read, whatever its shortened reading says
        True,
        None,
        {"reading": reading("standard", "short_chain"), "defs_shortened": True, "too_wide_to_reread": {"modules": 60}},
    ),
    "j": (  # too wide to check: the same
        True,
        None,
        {"reading": reading("standard", "short_chain"), "defs_shortened": True, "too_wide_to_check": {"modules": 60}},
    ),
    "f": (True, None, {"reading": reading("research")}),
    "1": (True, None, {"reading": reading("standard", "short_chain", trivial=True)}),
    "2": (True, None, {"reading": reading(false_risk=True)}),
    "3": (True, None, {"reading": reading("standard", "short_chain"), "defs_shortened": True}),  # easy, not lane
    "4": (True, None, {"not_read": "too wide to read: its definitions are 9 modules, 1,000 characters"}),
    "5": (True, None, {"computational": True, "not_read": "computational: x, not read"}),
    "6": (True, None, None),  # unread
    "7": (True, "research-level word", None),
    "8": (True, "research-level word", None),
    "9": (True, "statement over 600 characters", None),
    "0": (False, None, None),
}

SUMMARY = """## prove2me catalog: refresh 2025-01-03T10:00:00 UTC

| Theorems | Count |
|---|---:|
| Open now | 19 |
| Closed since the catalog began | 1 |
| New in the last refresh | 2 |
| Closed in the last refresh | 1 |

### Static screen (open theorems)

| Screen | Count | Share |
|---|---:|---:|
| passes | 16 | 84.2% |
| research-level word | 2 | 10.5% |
| statement over 600 characters | 1 | 5.3% |

### Readings (open, screen-passing theorems)

| Class | Count | Lane candidates | Tried, still open | Untried lane |
|---|---:|---:|---:|---:|
| trivial | 1 | 0 | 0 | 0 |
| easy | 2 | 1 | 1 | 0 |
| moderate | 1 | 1 | 0 | 1 |
| moderate-hard | 2 | 1 | 0 | 1 |
| hard | 1 | 0 | 0 | 0 |
| very hard | 1 | 0 | 0 | 0 |
| extremely hard | 1 | 0 | 0 | 0 |
| research-level | 1 | 0 | 0 | 0 |
| false_risk | 1 | 0 | 0 | 0 |
| not read: too wide | 3 | 0 | 0 | 0 |
| not read: computational | 1 | 0 | 0 | 0 |
| unread: new since the last reading pass | 1 | 0 | 0 | 0 |
| **total** | 16 | 3 | 1 | 2 |
"""

ATTEMPTED = """### Our results by refreshed class (attempted/, statuses 2025-01-04T00:00:00 UTC)

| Class | Tried | proved | closed by reuse | not proved | running | Our rate | Others proved |
|---|---:|---:|---:|---:|---:|---:|---:|
| trivial | 0 | 0 | 0 | 0 | 0 | – | 0 |
| easy | 2 | 1 | 0 | 1 | 0 | 50% | 1 |
| moderate | 2 | 0 | 1 | 0 | 1 | 100% | 0 |
| moderate-hard | 0 | 0 | 0 | 0 | 0 | – | 0 |
| hard | 0 | 0 | 0 | 0 | 0 | – | 0 |
| very hard | 0 | 0 | 0 | 0 | 0 | – | 0 |
| extremely hard | 0 | 0 | 0 | 0 | 0 | – | 0 |
| research-level | 0 | 0 | 0 | 0 | 0 | – | 0 |
| false_risk | 0 | 0 | 0 | 0 | 0 | – | 0 |
| not read: too wide | 0 | 0 | 0 | 0 | 0 | – | 0 |
| not read: computational | 0 | 0 | 0 | 0 | 0 | – | 0 |
| unread | 1 | 0 | 0 | 1 | 0 | 0% | 0 |
| **total** | 5 | 1 | 1 | 2 | 1 | 50% | 1 |

Our rate: proved or closed by reuse, of the finished ones. Others proved: not proved by us, Proved on prove2me now.
"""


def test_the_summary_has_its_fixed_sections_and_rows(tmp_path: Path) -> None:
    cat = make_catalog(tmp_path, SUMMARY_ENTRIES)
    assert C.summary(cat) == SUMMARY


def test_the_summary_adds_our_results_when_the_attempted_catalog_has_outcomes(tmp_path: Path) -> None:
    cat = make_catalog(tmp_path, SUMMARY_ENTRIES)
    att = cat / "attempted"
    (att / "readings").mkdir(parents=True)
    store = [
        {"theorem_id": "o1", "theorem_name": "O.one", "reading": reading("standard", "short_chain")},
        {"theorem_id": "o2", "theorem_name": "O.two", "reading": reading("standard", "short_chain")},
        {"theorem_id": "o3", "theorem_name": "O.three", "reading": reading()},
        {"theorem_id": "o4", "theorem_name": "O.four", "reading": reading()},
    ]
    (att / "readings" / "2025-01-1.jsonl").write_text("".join(json.dumps(x) + "\n" for x in store))
    outcomes = [
        {"theorem_id": "o1", "outcome": "proved"},
        {"theorem_id": "o2", "outcome": "not proved", "platform_status": "Proved"},
        {"theorem_id": "o3", "outcome": "running"},
        {"theorem_id": "o4", "outcome": "closed by reuse"},
        {"theorem_id": "o5", "outcome": "not proved"},  # no reading: the unread row
    ]
    (att / "outcomes.jsonl").write_text("".join(json.dumps(x) + "\n" for x in outcomes))
    (att / "meta.json").write_text(json.dumps({"asof": "2025-01-04T00:00:00"}))
    assert C.summary(cat) == SUMMARY + "\n" + ATTEMPTED


def test_the_summary_command_prints_it_as_is(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cat = make_catalog(tmp_path, SUMMARY_ENTRIES)
    assert cli.main(["catalog-summary", "--catalog", str(cat)]) == 0
    assert capsys.readouterr().out == SUMMARY + "\n"


def test_a_folder_that_is_no_catalog_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("P2M_CATALOG_DIR", raising=False)
    with pytest.raises(SystemExit, match="give --catalog"):
        cli.main(["catalog-summary"])
    with pytest.raises(SystemExit, match=r"no meta\.json"):
        cli.main(["catalog-mark", "not-read", "--catalog", str(tmp_path)])


def store_of(cat: Path) -> dict[str, Json]:
    return {k[:1]: v for k, v in C.load_store(cat).items()}


def test_mark_tried_follows_the_leaf_register(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cat = make_catalog(
        tmp_path,
        {
            "a": (True, None, {"reading": reading()}),
            "b": (True, None, {"reading": reading(), "tried": {"leaf": "p2m-bbbbbb", "first_selection": "old"}}),
        },
    )
    (tmp_path / "leaves.jsonl").write_text(
        json.dumps({"id": "p2m-aaaaaa", "theorem_id": tid("a"), "selection": "sel-1"}) + "\n"
    )
    assert cli.main(["catalog-mark", "tried", "--catalog", str(cat)]) == 0  # the register beside the catalog
    assert capsys.readouterr().out == "mark-tried: 1 readings of theorems we took into a trial\n"
    s = store_of(cat)
    assert s["a"]["tried"] == {"leaf": "p2m-aaaaaa", "first_selection": "sel-1"}
    assert "tried" not in s["b"]  # the register no longer has it


def test_the_store_is_rewritten_only_when_its_text_changes(tmp_path: Path) -> None:
    cat = make_catalog(tmp_path, {"a": (True, None, {"reading": reading()})})
    C.mark_not_read(cat)  # nothing to mark: the file is written once in the store's own format
    p = cat / "readings" / "2025-01-1.jsonl"
    first = p.read_text()
    assert first == json.dumps(C.load_store(cat)[tid("a")], sort_keys=True) + "\n"
    stamp = p.stat().st_mtime_ns
    C.mark_not_read(cat)
    assert p.stat().st_mtime_ns == stamp


def test_a_reading_too_wide_to_check_becomes_not_read(tmp_path: Path) -> None:
    cat = make_catalog(
        tmp_path,
        {
            "a": (True, None, {"reading": reading(), "too_wide_to_check": {"modules": 60, "chars": 123456}}),
            "b": (True, None, {"reading": reading(), "too_wide_to_check": {"modules": 7, "chars": 999}}),
            "c": (True, None, {"reading": reading()}),
        },
    )
    assert C.mark_not_read(cat) == "mark-not-read: 2 theorems too wide to read"
    s = store_of(cat)
    assert s["a"]["not_read"] == "too wide to read: its definitions are 60 modules or more, 123,456 characters"
    assert s["b"]["not_read"] == "too wide to read: its definitions are 7 modules, 999 characters"
    assert "reading" not in s["a"] and s["a"]["shortened_reading"]["signals"] == []
    assert "not_read" not in s["c"] and "reading" in s["c"]


def test_mark_computational_marks_matching_names_once(tmp_path: Path) -> None:
    cat = make_catalog(tmp_path, {"a": (True, None, None), "b": (True, None, {"reading": reading()})})
    out = C.mark_computational(cat, r"^Srca[.]", "a certified-computation block")
    assert out == "mark-computational: 1 theorems marked"
    s = store_of(cat)
    assert s["a"]["not_read"] == "computational: a certified-computation block, not read"
    assert s["a"]["computational"] is True and "reading" in s["b"]
    assert C.mark_computational(cat, r"^Srca[.]", "x") == "mark-computational: 0 theorems marked"


def test_mark_computational_keeps_a_tried_mark_and_a_live_check(tmp_path: Path) -> None:
    old = {"reading": reading("standard"), "tried": {"leaf": "p2m-x"}, "live_check": {"status": "open"}}
    cat = make_catalog(tmp_path, {"a": (True, None, old)})
    C.mark_computational(cat, r"^Srca[.]", "x")
    a = store_of(cat)["a"]
    assert a["tried"] == {"leaf": "p2m-x"} and a["live_check"] == {"status": "open"}
    assert "reading" not in a and a["not_read"] == "computational: x, not read"


def test_fix_shortened_clears_the_flag_after_a_full_check(tmp_path: Path) -> None:
    cat = make_catalog(
        tmp_path,
        {
            "a": (True, None, {"reading": reading(), "defs_shortened": True, "checked_full_defs": True}),
            "b": (True, None, {"reading": reading(), "defs_shortened": True}),
        },
    )
    assert C.fix_shortened(cat).startswith("fix-shortened: 1 readings")
    s = store_of(cat)
    assert "defs_shortened" not in s["a"] and s["a"]["first_read_defs_shortened"] is True
    assert s["b"]["defs_shortened"] is True


def test_mark_live_check_records_the_limit_a_closure_failed_against(tmp_path: Path) -> None:
    cat = make_catalog(tmp_path, {"a": (True, None, {"reading": reading()})})
    rc = tmp_path / "recheck.json"
    flag = "closure: definition B not resolved; closure of 6 definition modules (max 4)"
    item = {"theorem_id": tid("a"), "status": "Open", "flags": [flag], "defs_failed": ["C"]}
    rc.write_text(json.dumps({"asof": "2025-01-05T00:00:00", "items": [item]}))
    C.mark_live_check(cat, rc, "t9 selection")
    mark = store_of(cat)["a"]["live_check"]
    assert mark["out"] == [flag] and mark["closure_limit"] == 4 and mark["defs_failed"] == ["C"]


def test_mark_live_check_records_the_check_and_closes_what_is_no_longer_open(tmp_path: Path) -> None:
    cat = make_catalog(tmp_path, {"a": (True, None, {"reading": reading()}), "b": (True, None, None)})
    rc = tmp_path / "recheck.json"
    rc.write_text(
        json.dumps(
            {
                "asof": "2025-01-05T00:00:00",
                "items": [
                    {"theorem_id": tid("a"), "status": "Open", "flags": [], "orphan": False, "closure_now": ["X", "Y"]},
                    {"theorem_id": tid("b"), "status": "Proved", "flags": ["not open"], "orphan": True},
                ],
            }
        )
    )
    out = C.mark_live_check(cat, rc, "t9 selection")
    assert out == "mark-live-check: 1 readings marked, 1 theorems closed, from 2 rechecked (2025-01-05T00:00:00)"
    assert store_of(cat)["a"]["live_check"] == {
        "at": "2025-01-05T00:00:00",
        "by": "t9 selection",
        "status": "Open",
        "out": [],
        "orphan": False,
        "closure_modules": 2,
    }
    status = {
        x["theorem_id"][:1]: x
        for x in map(json.loads, (cat / "status" / "2025-01-1.jsonl").read_text().split("\n")[:-1])
    }
    assert status["a"]["open"] is True
    assert status["b"]["open"] is False and status["b"]["closed_seen"] == "2025-01-05T00:00:00"


def test_seed_takes_the_states_readings_by_unique_name(tmp_path: Path) -> None:
    cat = make_catalog(tmp_path, {"a": (True, None, None), "b": (True, None, {"reading": reading("analysis")})})
    state = tmp_path / "state"
    write_json(
        state / "history.json.gz",
        {"readings": {"Srca.thm": reading("standard", "short_chain"), "Srcb.thm": reading(), "Other.thm": reading()}},
        indent=None,
    )
    out = C.seed(cat, state)
    assert out.startswith("seed: 1 readings from the state (3 there; 0 names on several theorems left out)")
    s = store_of(cat)
    assert s["a"]["origin"] == "selection state" and s["a"]["reading"]["signals"] == ["standard", "short_chain"]
    assert s["b"]["reading"]["signals"] == ["analysis"]  # an entry the store has is kept


def test_seed_leaves_out_texts_the_personal_data_screen_would_stop(tmp_path: Path) -> None:
    cat = make_catalog(tmp_path, dict.fromkeys("abcd", (True, None, None)))
    state = tmp_path / "state"
    mail = "ask someone@example.org"
    first = {"signals": ["analysis"], "note": mail, "reader": "r0"}
    write_json(
        state / "history.json.gz",
        {
            "readings": {
                "Srca.thm": reading("standard", note=mail, first_reading=first, reader="r1"),
                "Srcb.thm": reading("standard", mail),  # its signals would be cut: not seeded
                "Srcc.thm": reading("standard", checked_by=mail),  # its checker would be cut: not seeded
                "Srcd.thm": reading("standard", recursive_note={mail: "x", "ok": "y"}),
            }
        },
        indent=None,
    )
    out = C.seed(cat, state)
    assert out.startswith("seed: 2 readings from the state (4 there; 0 names on several theorems left out); 5 texts")
    s = store_of(cat)
    assert "b" not in s and "c" not in s
    assert s["d"]["reading"]["recursive_note"] == {"ok": "y"}
    rd = s["a"]["reading"]
    assert "note" not in rd and "note" not in rd["first_reading"] and rd["first_reading"]["reader"] == "r0"
    assert rd["signals"] == ["standard"] and rd["reader"] == "r1"


# ---------------------------------------------------------------------- progress


def task(tid_: str, outcome: str | None, minutes: float = 6.0, **labels: str) -> Json:
    return {"id": tid_, "state": "done", "outcome": outcome, "model_min": minutes, "labels": labels}


def test_progress_prefers_an_outline_with_steps_on_a_tie() -> None:
    """A run whose outline had steps, none closed, is further than a run with no outline: `best` names it."""
    tasks = [
        task("t1-p2m-aaaaaa", "outline_failed", scaffold="v1"),
        task("t2-p2m-aaaaaa", "outline_ok", hole_states="0=task 1=task 2=task", scaffold="v1"),
        task("t2-p2m-aaaaaa-h0", "failed"),
    ]
    p = retry.progress(tasks, ["p2m-aaaaaa"])["p2m-aaaaaa"]
    assert p["best"] == "0/3 (t2 g1)"
    assert (p["holes"], p["closed"], p["runs"]) == (3, 0, ["t1", "t2"])


def test_the_progress_command_writes_the_records_and_prints_a_line_a_leaf(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks = tmp_path / "tasks.json.gz"
    write_json(
        tasks,
        {
            "fetched": "2025-01-01T00:00:00Z",
            "tasks": [
                task("t1-p2m-aaaaaa", "outline_ok", minutes=30, hole_states="0=task 1=prepass:simp"),
                task("t1-p2m-aaaaaa-h0", "proved", minutes=30),
                task("t1-p2m-bbbbbb", "outline_ok", minutes=60, hole_states="0=task 1=task"),
                task("t1-p2m-bbbbbb-h1", "proved"),
                task("t1-p2m-cccccc", "outline_ok"),  # not asked for
            ],
        },
    )
    leaves = tmp_path / "leaves.json"
    leaves.write_text(json.dumps(["p2m-bbbbbb", "p2m-aaaaaa"]))
    out = tmp_path / "progress.json"
    assert cli.main(["progress", "--tasks", str(tasks), "--leaves", str(leaves), "--out", str(out)]) == 0
    assert capsys.readouterr().out == "p2m-aaaaaa 2/2 (t1 g1) ['t1'] 1.0\np2m-bbbbbb 1/2 (t1 g1) ['t1'] 1.1\n"
    rec = json.loads(out.read_text())
    assert sorted(rec) == ["p2m-aaaaaa", "p2m-bbbbbb"]
    assert rec["p2m-aaaaaa"]["gens"][0]["prepass"] == [1]


def test_the_progress_command_refuses_a_leaves_file_that_is_no_list(tmp_path: Path) -> None:
    (tmp_path / "leaves.json").write_text(json.dumps({"p2m-aaaaaa": 1}))
    write_json(tmp_path / "tasks.json", {"tasks": []})
    with pytest.raises(SystemExit, match="not a JSON list of leaf ids"):
        cli.main(
            [
                "progress",
                "--tasks",
                str(tmp_path / "tasks.json"),
                "--leaves",
                str(tmp_path / "leaves.json"),
                "--out",
                str(tmp_path / "p.json"),
            ]
        )


def test_mark_tried_refuses_a_missing_register(tmp_path: Path) -> None:
    cat = make_catalog(tmp_path, {"a": (True, None, {"reading": reading(), "tried": {"leaf": "p2m-aaaaaa"}})})
    with pytest.raises(SystemExit, match="no leaf register"):
        cli.main(["catalog-mark", "tried", "--catalog", str(cat), "--registry", str(tmp_path / "missing.jsonl")])
    assert store_of(cat)["a"]["tried"] == {"leaf": "p2m-aaaaaa"}  # nothing was cleared


def test_a_part_the_layout_no_longer_has_is_removed(tmp_path: Path) -> None:
    """A stale part holding an older copy of an entry would win on the next load: it goes once its entries are
    written in their own part."""
    cat = make_catalog(tmp_path, {"a": (True, None, {"reading": reading()})})
    stale = cat / "readings" / "2025-01-9.jsonl"
    old = {"theorem_id": tid("a"), "theorem_name": "Srca.thm", "origin": "old", "reading": reading("analysis")}
    stale.write_text(json.dumps(old) + "\n")
    (cat / "readings" / "2025-01-1.jsonl").write_text("")  # the entry is only in the stale part now
    C.mark_not_read(cat)
    assert sorted(p.name for p in (cat / "readings").iterdir()) == ["2025-01-1.jsonl"]
    assert store_of(cat)["a"]["origin"] == "old"  # the entry moved, not lost
