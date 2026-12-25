# SPDX-License-Identifier: Apache-2.0
"""The state migration on a small research folder built here (the real one is not part of the tests)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.selection import cli, migrate
from prove2me_agent.selection.cache import Cache
from prove2me_agent.selection.state import State
from prove2me_agent.selection.store import read_json

REV = "0df444a360eaa60ab8c11dca51a86af692955474"


def tid(k: int) -> str:
    return f"00000000-0000-0000-0000-{k:012d}"


def row(k: int, created: str = "2026-01-01T00:00:00", **kw: Any) -> dict[str, Any]:
    r: dict[str, Any] = {
        "theorem_id": tid(k),
        "theorem_name": f"Paper{k}.lemma_{k}",
        "theorem_title": f"Lemma {k}",
        "status": "Open",
        "created_at": created,
        "created_by_username": "someone",
        "tags": [],
        "preamble": "import Mathlib\n",
        "formal_statement": f"theorem Paper{k}.lemma_{k} (n : ℕ) (h : 0 < n) : n ≠ 0 := by sorry",
        "natural_language_statement": "If n is positive then n is not zero.",
        "mathlib_rev": REV,
        "visibility": "public",
        "deprecated_at": None,
    }
    r.update(kw)
    return r


def gz(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as f:
        json.dump(obj, f)


def js(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


@pytest.fixture
def research(tmp_path: Path) -> Path:
    root = tmp_path / "research"
    t1 = root / "raw" / "2026-01-10" / "t1-selection"
    # a full scan split in two parts: rows 1-4 (row 3 is too long, row 4 is taken)
    gz(t1 / "api_t6_pages.part1.json.gz", {"asof": "2026-01-10T00:00:00", "pages": [{"theorems": [row(1), row(2)]}]})
    gz(
        t1 / "api_t6_pages.part2.json.gz",
        {"asof": "2026-01-10T00:00:00", "pages": [{"theorems": [row(3, formal_statement="x" * 700), row(4)]}]},
    )
    gz(t1 / "api_t6_related.json.gz", {"subs": {tid(1): [], tid(9): []}})
    gz(t1 / "api_t6_definitions.json.gz", {"by_slug": {"Paper1_Graph": {"definition": "def g := 1"}, "Gone": None}})
    js(
        t1 / "readings.json",
        {
            "Paper1.lemma_1": {"signals": ["finite"], "note": "old"},
            "Paper2.lemma_2": {"signals": ["easy"]},  # not a rubric signal: left out
        },
    )
    js(t1 / "creator-yields.json", {"counts": {"someone": [0, 1]}})
    t2 = root / "raw" / "2026-01-12" / "t2-selection"
    window = {"floor": "2026-01-05T00:00:00", "young": "2026-01-10T00:00:00", "complete": True}
    gz(
        t2 / "api_new_pages.json.gz",
        {
            "asof": "2026-01-12T00:00:00",
            "window": window,
            "pages": [{"theorems": [row(5, "2026-01-08T00:00:00"), row(6, "2026-01-11T12:00:00"), row(2)]}],
        },
    )
    gz(t2 / "api_recheck.json.gz", {"subs": {tid(5): []}})
    js(t2 / "readings.json", {"Paper1.lemma_1": {"signals": ["standard", "short_chain"], "checked_by": "c"}})
    js(t2 / "creator-yields.json", {"counts": {"someone": [1, 3]}})
    js(root / "raw" / "2026-01-12-t2" / "selection.json", {"leaves": [{"theorem_id": tid(7)}], "reserves": []})
    (root / "leaves.jsonl").write_text(json.dumps({"id": "p2m-000000", "theorem_id": tid(4), "selection": "x"}) + "\n")
    gz(root / "cache.json.gz", {"version": 1, "theorems": {tid(1): {}}, "ns": {}, "defs": {}, "meta": {"x": 1}})
    return root


def test_migrate_builds_the_state(research: Path, tmp_path: Path) -> None:
    out = tmp_path / "state"
    counts = migrate.migrate(
        research, out, rev=REV, own_accounts=frozenset(), lookup_cache=research / "cache.json.gz", log=lambda _m: None
    )
    st = State.load(out)
    pool = {r["theorem_id"]: r for r in st.pool}
    assert set(pool) == {tid(1), tid(2), tid(5)}  # 3 too long, 4 taken, 6 too young
    assert "window" not in pool[tid(2)] and pool[tid(5)]["window"] == 2  # the first scan of a row wins
    assert st.looked == {tid(1): "Paper1.lemma_1", tid(9): None, tid(5): "Paper5.lemma_5"}
    assert st.taken == {tid(4), tid(7)}
    assert st.readings == {"Paper1.lemma_1": {"signals": ["standard", "short_chain"], "checked_by": "c"}}
    assert st.yields == {"someone": [1, 3]} and set(st.definitions) == {"Paper1_Graph"}
    assert st.extra == {"leaf_ids": {"p2m-000000": tid(4)}, "scan_floor": "2026-01-10T00:00:00"}
    assert counts["readings_left_out"] == {"unknown signals": 1} and counts["lookup_cache"]["theorems"] == 1
    cache = Cache.load(out, "accepted_or_pending")
    assert "meta" not in read_json(out / "lookup-cache.json.gz") and tid(1) in cache.data["theorems"]
    assert read_json(out / "migration.json")["counts"]["pool"] == 3
    with pytest.raises(migrate.MigrationError, match="already holds a state"):
        migrate.migrate(research, out, rev=REV, own_accounts=frozenset(), log=lambda _m: None)
    migrate.migrate(research, out, rev=REV, own_accounts=frozenset(), force=True, log=lambda _m: None)


def test_migrate_refuses_what_is_not_a_research_folder(tmp_path: Path) -> None:
    with pytest.raises(migrate.MigrationError, match="no raw/"):
        migrate.migrate(tmp_path, tmp_path / "s", rev=REV, own_accounts=frozenset(), log=lambda _m: None)


def test_cli_migrate_state(research: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "state"
    assert cli.main(["migrate-state", "--from", str(research), "--state", str(out), "--rev", REV]) == 0
    assert "no lookup cache" in capsys.readouterr().err  # the research folder has none at the usual place
    assert len(State.load(out).pool) == 3
    with pytest.raises(SystemExit, match="--rev"):
        cli.main(["migrate-state", "--from", str(research), "--state", str(tmp_path / "s2")])
