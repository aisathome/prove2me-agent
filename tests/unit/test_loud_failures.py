# SPDX-License-Identifier: Apache-2.0
"""The steps of `p2m-select` stop loudly where they used to go on quietly: `close` without a proposal, `refresh` that
found a chosen leaf no longer clean, `write` of a short trial or of one whose request budget dropped leaves in hand."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeClient

from prove2me_agent.selection import cli, readers
from prove2me_agent.selection.cache import Cache
from prove2me_agent.selection.lookups import Lookups, NotClean
from prove2me_agent.selection.pipeline import Run
from prove2me_agent.selection.settings import Settings
from prove2me_agent.selection.shapes import Row, Snapshot
from prove2me_agent.selection.state import State
from prove2me_agent.selection.store import read_json, write_json

SETTINGS = Path(__file__).parents[2] / "examples" / "settings.json"
TRIAL: int = json.loads(SETTINGS.read_text())["trial"]
NOW = "2026-12-10T12:00:00"


def leaf(k: int, source: str, cls: str = "easy") -> dict[str, Any]:
    tid = f"{k:06x}00-0000-0000-0000-000000000000"
    signals = {"easy": ["standard", "short_chain"], "moderate": [], "moderate-hard": ["long_chain"]}[cls]
    return {
        "theorem_id": tid,
        "theorem_name": f"{source}.lemma",
        "row": {"theorem_id": tid, "theorem_name": f"{source}.lemma"},
        "source": source,
        "flags": [],
        "parent_checked": True,
        "reuse_likely": False,
        "orphan": False,
        "orphan_parents": [],
        "closure": [],
        "rank": k,
        "notes": [],
        "created_by": "c",
        "reading": {
            "class": cls,
            "signals": signals,
            "trivial": False,
            "false_risk": False,
            "checked_by": "c",
            "uncertain": False,
        },
    }


def result(run: Path, leaves: list[dict[str, Any]], unchecked: list[str] | None = None) -> None:
    rec: dict[str, Any] = {
        "stopped": "catalog",
        "ranking": {"prescreened": {}, "scores": {}, "eligible": 0},
        "ranked": [],
        "lookups": {},
        "requests": 0,
        "items": [],
        "recheck": leaves,
        "assign": {"default": leaves, "reserves": [], "shortfall": 0},
        "moderate_hard": [],
        "usable": [x["theorem_id"] for x in leaves],
        "unreadable": {"first": {}, "check": {}},
    }
    if unchecked is not None:
        rec["unchecked"] = unchecked
    write_json(run / "result.json.gz", rec, indent=None)


def settings(tmp_path: Path, size: int) -> Path:
    d = json.loads(SETTINGS.read_text())
    d["selection"] |= {"leaves": size, "reserves": 0}
    f = tmp_path / "s.json"
    f.write_text(json.dumps(d))
    return f


def select(cmd: str, s: Path, run: Path, state: Path, *extra: str) -> int:
    return cli.main([cmd, "--settings", str(s), "--run", str(run), "--state", str(state), *extra])


# ----------------------------------------------------------------------------- write


def test_write_refuses_a_short_trial_unless_allowed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run, s = tmp_path / "run", settings(tmp_path, 3)
    result(run, [leaf(1, "A"), leaf(2, "B")])
    with pytest.raises(SystemExit) as e:
        select("write", s, run, tmp_path)
    assert e.value.code == cli.EXIT_SHORT
    assert "1 leaves short of 3" in capsys.readouterr().err
    assert not (run / "proposal").exists()
    # with --allow-short the run goes on to the next gate (here the shortlist refresh it never had)
    with pytest.raises(SystemExit, match="write: no plan"):
        select("write", s, run, tmp_path, "--allow-short")
    # a dry run writes the preview and says it is short
    assert select("write", s, run, tmp_path, "--dry-run") == 0
    assert read_json(run / "dry-run" / "selection.json")["shortfall"] == 1
    assert "(a dry run: written)" in capsys.readouterr().err


def test_write_refuses_a_run_whose_budget_left_leaves_in_hand_unchecked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, s = tmp_path / "run", settings(tmp_path, 1)
    result(run, [leaf(1, "A")], unchecked=["t-a", "t-b"])
    with pytest.raises(SystemExit) as e:
        select("write", s, run, tmp_path)
    assert e.value.code == cli.EXIT_SHORT
    assert "left 2 leaves in hand unchecked (t-a, t-b)" in capsys.readouterr().err
    assert not (run / "proposal").exists()
    with pytest.raises(SystemExit, match="write: no plan"):  # past the short gate
        select("write", s, run, tmp_path, "--allow-short")


def test_a_full_run_with_every_leaf_checked_passes_the_short_gate(tmp_path: Path) -> None:
    run, s = tmp_path / "run", settings(tmp_path, 1)
    result(run, [leaf(1, "A")], unchecked=[])
    with pytest.raises(SystemExit, match="write: no plan"):  # the next gate, not the short one
        select("write", s, run, tmp_path)
    result(run, [leaf(1, "A")])  # a result from before `unchecked` was recorded
    with pytest.raises(SystemExit, match="write: no plan"):
        select("write", s, run, tmp_path)


# ----------------------------------------------------------------------------- the recheck's budget


def test_the_recheck_names_the_leaves_in_hand_the_budget_cut() -> None:
    d = json.loads(SETTINGS.read_text())
    ids = [f"{k:08x}-0000-0000-0000-000000000000" for k in range(3)]
    d["selection"] |= {"leaves": 3, "reserves": 0, "in_hand": {t: f"S{t}.lemma" for t in ids}, "mh_in_hand": {}}
    rows: list[Row] = [
        {"theorem_id": t, "theorem_name": f"S{t}.lemma", "status": "Open", "prerank": 0, "preamble": ""} for t in ids
    ]
    st = State(pool=rows, looked={}, taken=set(), readings={}, yields={}, definitions={})

    def run(cap: int | None, snap: Snapshot | None = None) -> Run:
        r = Run(
            Settings.from_dict(d),
            st,
            FakeClient({"x": {}}, [], cap=cap),
            readers.RecordedReader({}),
            Cache("any"),
            now=NOW,
            log=lambda _m: None,
        )
        if snap is not None:
            r.recheck_snap = snap
        r.recheck()
        return r

    full = run(None)
    assert full.result()["unchecked"] == [] and [x["theorem_id"] for x in full.result()["recheck"]] == ids
    # a resumed attempt whose budget is spent: the earlier attempt's snapshot does not bring the leaves back
    again = run(0, full.recheck_snap).result()
    assert again["unchecked"] == ids and again["recheck"] == []
    assert run(0).result()["unchecked"] == ids  # nothing rechecked
    cut = run(7).result()["unchecked"]  # three requests a refresh, then the parent checks
    assert cut and cut == ids[len(ids) - len(cut) :]


# ----------------------------------------------------------------------------- refresh


def test_refresh_exits_non_zero_when_a_chosen_leaf_went_bad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run, s = tmp_path / "run", settings(tmp_path, 1)
    result(run, [leaf(1, "A")])

    def client(_cfg: object, _cap: int | None) -> FakeClient:
        return FakeClient({"x": {}}, [])

    monkeypatch.setattr(cli, "_client", client)
    bad: list[NotClean] = []

    def refresh(_self: Lookups, rows: list[Row], snap: Snapshot) -> list[NotClean]:
        snap["detail"]["x"] = {"status": "Proved" if bad else "Open"}
        return list(bad)

    monkeypatch.setattr(Lookups, "refresh", refresh)
    assert select("refresh", s, run, tmp_path) == 0
    bad.append({"theorem_id": "x", "theorem_name": "A.lemma", "why": ["status Proved"]})
    with pytest.raises(SystemExit) as e:
        select("refresh", s, run, tmp_path)
    assert e.value.code == cli.EXIT_NOT_CLEAN
    out = capsys.readouterr()
    assert "refresh: A.lemma: status Proved" in out.out and "no longer clean" in out.err
    assert read_json(run / "shortlist.json.gz")["detail"]["x"] == {"status": "Proved"}  # saved all the same


# ----------------------------------------------------------------------------- close


def close_run(tmp_path: Path) -> Path:
    run = tmp_path / "run"
    write_json(run / "result.json.gz", {"items": []}, indent=None)
    write_json(run / "snapshot.json.gz", {"subs": {}}, indent=None)
    return run


def state_files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_close_refuses_a_run_without_a_proposal(tmp_path: Path) -> None:
    run, folder = close_run(tmp_path), tmp_path / "state"
    State([], {}, set(), {}, {}, {}, folder).save()
    before = state_files(folder)
    with pytest.raises(SystemExit, match=r"close: no proposal in .*nothing was written") as e:
        select("close", SETTINGS, run, folder)
    assert e.value.code not in (0, None)
    # a dry run's selection does not count, wherever it is
    write_json(run / "dry-run" / "selection.json", {"trial": TRIAL, "mode": "dry run: nothing is posted"})
    with pytest.raises(SystemExit, match="close: no proposal"):
        select("close", SETTINGS, run, folder)
    write_json(run / "proposal" / "selection.json", {"trial": TRIAL, "mode": "dry run: nothing is posted"})
    with pytest.raises(SystemExit, match="is a dry run's"):
        select("close", SETTINGS, run, folder)
    assert state_files(folder) == before and State.load(folder).folded == []


def test_close_refuses_a_proposal_written_from_another_result(tmp_path: Path) -> None:
    run, folder = close_run(tmp_path), tmp_path / "state"
    State([], {}, set(), {}, {}, {}, folder).save()
    write_json(run / "proposal" / "selection.json", {"trial": TRIAL, "mode": "proposal", "result_sha256": "0" * 64})
    with pytest.raises(SystemExit, match="written from another result"):
        select("close", SETTINGS, run, folder)
    assert State.load(folder).folded == []
