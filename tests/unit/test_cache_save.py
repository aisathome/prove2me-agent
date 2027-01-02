# SPDX-License-Identifier: Apache-2.0
"""Saving the lookup cache (selection/cache.py): the file is read a second time only when another process wrote it,
and a save with a time drops the entries that expired and are not sticky (never a siblings query)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.selection import cache as cache_mod
from prove2me_agent.selection.cache import FILE, Cache

RULE = "accepted_or_pending"
OLD = "2000-01-01T00:00:00"
NOW = "2000-03-01T00:00:00"  # 60 days later: past every age limit
FAILED = [{"status": "FAILED"}]
PENDING = [{"status": "PENDING"}]
ACCEPTED = [{"status": "ACCEPTED"}]


def on_disk(folder: Path) -> dict[str, Any]:
    with gzip.open(folder / FILE, "rt") as f:
        return json.load(f)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every read of a cache file, by its path."""
    seen: list[Path] = []
    real = cache_mod._read  # pyright: ignore[reportPrivateUsage]

    def counted(path: Path) -> Any:
        seen.append(path)
        return real(path)

    monkeypatch.setattr(cache_mod, "_read", counted)
    return seen


def test_an_unchanged_file_is_not_read_again_at_save(tmp_path: Path, reads: list[Path]) -> None:
    first = Cache.load(tmp_path, RULE)  # no file yet
    first.put("t", "status", "Proved", OLD)
    first.save()
    assert len(reads) == 2  # the load, and the save's look for a file another process wrote meanwhile
    c = Cache.load(tmp_path, RULE)
    c.put("u", "subs", FAILED, OLD)
    c.save()
    assert len(reads) == 3  # the load only: the file was still the one loaded
    c.put("v", "subs", FAILED, OLD)
    c.save()
    assert len(reads) == 3  # nor after its own save: the file is the one it wrote
    assert sorted(on_disk(tmp_path)["theorems"]) == ["t", "u", "v"]
    assert not list(tmp_path.glob(".*.tmp"))


def test_a_file_another_process_wrote_is_read_and_merged(tmp_path: Path, reads: list[Path]) -> None:
    Cache.load(tmp_path, RULE).save()
    mine, other = Cache.load(tmp_path, RULE), Cache.load(tmp_path, RULE)
    other.put("theirs", "status", "Proved", OLD)
    other.put_key("ns", "Paper", {"rows": []}, OLD)
    other.save()
    mine.put("mine", "subs", ACCEPTED, OLD)
    n = len(reads)
    mine.save()
    assert len(reads) == n + 1  # the file changed since this process loaded it
    got = on_disk(tmp_path)
    assert sorted(got["theorems"]) == ["mine", "theirs"] and list(got["ns"]) == ["Paper"]
    assert mine.get("theirs", "status") is not None  # and this process now holds the merged data
    mine.save()
    assert len(reads) == n + 1


def test_a_file_replaced_by_one_of_the_same_size_is_still_read(tmp_path: Path, reads: list[Path]) -> None:
    a = Cache.load(tmp_path, RULE)
    a.put("t", "status", "Proved", OLD)
    a.save()
    mine = Cache.load(tmp_path, RULE)
    copy = tmp_path / "copy"
    copy.write_bytes((tmp_path / FILE).read_bytes())  # the same bytes in another file, put in its place
    copy.replace(tmp_path / FILE)
    n = len(reads)
    mine.save()
    assert len(reads) == n + 1


def test_a_save_without_a_time_drops_nothing(tmp_path: Path) -> None:
    c = Cache.load(tmp_path, RULE)
    c.put("t", "subs", FAILED, OLD)
    c.put_key("defs", "A", None, OLD)
    c.save()
    got = on_disk(tmp_path)
    assert list(got["theorems"]) == ["t"] and list(got["defs"]) == ["A"]


def test_a_save_with_a_time_drops_what_expired_and_is_not_sticky(tmp_path: Path) -> None:
    c = Cache.load(tmp_path, RULE)
    c.put("clean", "subs", [], OLD)  # every part expired and clean under every rule: the theorem goes
    c.put("clean", "decomp", {"decompositions": []}, OLD)
    c.put("clean", "status", "Open", OLD)
    c.put("pending", "subs", PENDING, OLD)  # ages like a clean fact here, but sticky under the rule "any": kept
    c.put("failed", "subs", FAILED, OLD)  # clean here, sticky under "any" (another selection may share the file)
    c.put("proved", "status", "Proved", OLD)  # sticky: kept whatever its age
    c.put("proved", "decomp", {"decompositions": []}, OLD)  # the clean part beside it goes
    c.put("taken", "subs", ACCEPTED, OLD)
    c.put("fresh", "subs", [], "2000-02-25T00:00:00")  # 5 days: still fresh
    c.put_key("defs", "Old", {"definition": "def x := 1"}, OLD)
    c.put_key("defs", "Gone", None, "2000-02-20T00:00:00")  # an unresolved name expires after 2 days
    c.put_key("defs", "New", {"definition": "def y := 2"}, "2000-02-20T00:00:00")  # a resolved one after 30
    c.put_key("ns", "Paper", {"rows": []}, OLD)  # a siblings query is never dropped (the ranking reads it)
    before = {tid: c.out_reason(tid, NOW) for tid in ("clean", "pending", "failed", "proved", "taken", "fresh")}
    c.save(prune_at=NOW)
    got = on_disk(tmp_path)
    assert got["theorems"] == {
        "pending": {"subs": {"v": PENDING, "at": OLD}},
        "failed": {"subs": {"v": FAILED, "at": OLD}},
        "proved": {"status": {"v": "Proved", "at": OLD}},
        "taken": {"subs": {"v": ACCEPTED, "at": OLD}},
        "fresh": {"subs": {"v": [], "at": "2000-02-25T00:00:00"}},
    }
    assert list(got["defs"]) == ["New"] and list(got["ns"]) == ["Paper"]
    again = Cache.load(tmp_path, RULE)
    assert {tid: again.out_reason(tid, NOW) for tid in before} == before  # what a reader is told is the same
    for tid, part in (("clean", "subs"), ("clean", "status"), ("pending", "subs"), ("proved", "decomp")):
        assert not again.fresh(again.get(tid, part), part, NOW)  # as it was before: not fresh, asked again
    assert Cache.load(tmp_path, "any").out_reason("failed", NOW) == "submitted"  # the other rule's fact is still there


def test_pruning_keeps_what_another_process_wrote_fresh(tmp_path: Path) -> None:
    Cache.load(tmp_path, RULE).save()
    mine, other = Cache.load(tmp_path, RULE), Cache.load(tmp_path, RULE)
    other.put("theirs", "subs", [], "2000-02-28T00:00:00")
    other.put("stale", "subs", [], OLD)
    other.save()
    mine.put("mine", "subs", [], OLD)
    mine.save(prune_at=NOW)
    assert list(on_disk(tmp_path)["theorems"]) == ["theirs"]
