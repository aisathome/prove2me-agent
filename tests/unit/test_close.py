# SPDX-License-Identifier: Apache-2.0
"""`p2m-select close`: a trial's run is folded into the state once, and the state records it."""

from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.selection import cli, state
from prove2me_agent.selection.config import Config
from prove2me_agent.selection.settings import Settings
from prove2me_agent.selection.state import AlreadyFolded, State
from prove2me_agent.selection.store import read_json, write_json

SETTINGS = Path(__file__).parents[2] / "examples" / "settings.json"
TRIAL: int = json.loads(SETTINGS.read_text())["trial"]


def gz(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as f:
        json.dump(obj, f)


def item(k: int, creator: str, cls: str = "easy") -> dict[str, Any]:
    return {
        "theorem_id": f"t{k}",
        "theorem_name": f"Paper{k}.lemma",
        "created_by": creator,
        "orphan": False,
        "flags": [],
        "reading": {"class": cls, "checked_by": "check", "trivial": False, "false_risk": False},
    }


def run_folder(path: Path, items: list[dict[str, Any]], trial: int = TRIAL) -> Path:
    """A finished run: two lookups (one usable), a sub-lookup known by id only, one leaf taken."""
    gz(path / "result.json.gz", {"items": items})
    gz(path / "snapshot.json.gz", {"subs": {"t1": [], "t9": []}})
    (path / "readings.json").write_text(json.dumps({"Paper1.lemma": {"signals": ["standard"], "checked_by": "c"}}))
    (path / "proposal").mkdir()
    (path / "proposal" / "selection.json").write_text(
        json.dumps(
            {
                "trial": trial,
                "mode": "proposal",
                "leaves": [{"leaf_id": "p2m-000001", "theorem_id": "t1"}],
                "reserves": [],
                "moderate_hard": [],
            }
        )
    )
    return path


@pytest.fixture
def run(tmp_path: Path) -> Path:
    return run_folder(tmp_path / "run", [item(1, "ann"), item(2, "ann", "hard")])


@pytest.fixture
def old_state(tmp_path: Path) -> Path:
    """A state from before the fold record: `yields.json` holds the counts only."""
    folder = tmp_path / "state"
    State([], {"t0": "Paper0.lemma"}, {"t0"}, {}, {"ann": [1, 4]}, {}, folder).save()
    assert read_json(folder / "yields.json") == {"counts": {"ann": [1, 4]}}
    return folder


def close(run: Path, folder: Path) -> int:
    return cli.main(["close", "--settings", str(SETTINGS), "--run", str(run), "--state", str(folder)])


def files(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def test_a_state_without_a_record_takes_a_fold_and_records_it(
    run: Path, old_state: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert close(run, old_state) == 0
    assert f"trial {TRIAL}" in capsys.readouterr().out
    st = State.load(old_state)
    assert st.yields == {"ann": [2, 6]}  # one usable lookup of two, on top of the earlier counts
    assert st.looked == {"t0": "Paper0.lemma", "t1": "Paper1.lemma", "t2": "Paper2.lemma", "t9": None}
    assert st.taken == {"t0", "t1"} and st.extra["leaf_ids"] == {"p2m-000001": "t1"}
    (rec,) = st.folded
    assert (rec["trial"], rec["lookups"], rec["taken"]) == (TRIAL, 3, 1)
    assert len(rec["result_sha256"]) == 64 and rec["closed_at"]
    assert st.fold_of(TRIAL) == rec and st.fold_of(TRIAL + 1) is None
    assert read_json(old_state / "yields.json")["folded"] == [rec]  # with the counts, in the one file


def test_the_reserves_are_not_taken(run: Path, old_state: Path) -> None:
    f = run / "proposal" / "selection.json"
    sel = json.loads(f.read_text())
    sel["reserves"] = [{"leaf_id": "p2m-000002", "theorem_id": "t2"}]
    sel["moderate_hard"] = [{"leaf_id": "p2m-000003", "theorem_id": "t3"}]
    f.write_text(json.dumps(sel))
    assert close(run, old_state) == 0
    st = State.load(old_state)
    assert st.taken == {"t0", "t1", "t3"} and st.folded[0]["taken"] == 2
    assert st.extra["leaf_ids"] == {"p2m-000001": "t1", "p2m-000003": "t3"}
    assert "t2" in st.looked  # it was looked up, so it comes back only as a leaf in hand


def test_a_second_fold_is_refused_and_changes_nothing(run: Path, old_state: Path, tmp_path: Path) -> None:
    assert close(run, old_state) == 0
    before = files(old_state)
    with pytest.raises(SystemExit, match=rf"close: trial {TRIAL} is already folded.*is the run that was folded") as e:
        close(run, old_state)
    assert e.value.code not in (0, None)
    assert files(old_state) == before
    # another run of the same trial is refused too, and so is one with no result
    other = run_folder(tmp_path / "other", [item(3, "bob")])
    with pytest.raises(SystemExit, match="another run than the one that was folded"):
        close(other, old_state)
    with pytest.raises(SystemExit, match="already folded"):
        close(tmp_path / "empty", old_state)
    assert files(old_state) == before


def test_the_record_survives_a_later_save_and_the_state_refuses_by_itself(run: Path, old_state: Path) -> None:
    assert close(run, old_state) == 0
    st = State.load(old_state)
    st.save()
    st = State.load(old_state)
    assert [r["trial"] for r in st.folded] == [TRIAL]
    with pytest.raises(AlreadyFolded):
        st.close(
            {"t5": None}, {}, [{"creator": "ann", "usable": True}], {}, [], trial=TRIAL, closed_at="", result_sha256=""
        )
    assert st.yields == {"ann": [2, 6]} and "t5" not in st.looked
    st.close(
        {"t5": None},
        {},
        [{"creator": "ann", "usable": True}],
        {},
        [],
        trial=TRIAL + 1,
        closed_at="later",
        result_sha256="x",
    )
    assert [r["trial"] for r in st.folded] == [TRIAL, TRIAL + 1] and st.yields == {"ann": [3, 7]}


def test_an_interrupted_fold_left_no_record_and_runs_again(
    run: Path, old_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(path: Path, obj: Any, indent: int | None = 1) -> None:
        if path.name == "yields.json":
            raise OSError("disk full")
        write_json(path, obj, indent)

    monkeypatch.setattr(state, "write_json", failing)
    with pytest.raises(OSError, match="disk full"):
        close(run, old_state)
    monkeypatch.undo()
    assert "t1" in State.load(old_state).looked  # the other files were written
    assert read_json(old_state / "yields.json") == {"counts": {"ann": [1, 4]}}  # the counts and the record were not
    assert close(run, old_state) == 0
    st = State.load(old_state)
    assert st.yields == {"ann": [2, 6]} and [r["trial"] for r in st.folded] == [TRIAL]


def test_close_without_a_result_stops(old_state: Path, tmp_path: Path) -> None:
    before = files(old_state)
    with pytest.raises(SystemExit, match="no result"):
        close(tmp_path / "empty", old_state)
    assert files(old_state) == before


def test_a_close_that_ran_meanwhile_is_seen_under_the_lock(run: Path, old_state: Path) -> None:
    stale = State.load(old_state)  # read before the other close, as two closes started together would
    assert close(run, old_state) == 0
    before = files(old_state)
    a = argparse.Namespace(run=run, state=old_state)
    with pytest.raises(SystemExit, match="already folded"):
        cli.cmd_close(a, Settings.load(SETTINGS), Config.from_env(), stale)
    assert files(old_state) == before and State.load(old_state).yields == {"ann": [2, 6]}


def test_a_proposal_of_another_trial_is_not_folded(old_state: Path, tmp_path: Path) -> None:
    other = run_folder(tmp_path / "other", [item(1, "ann")], trial=TRIAL + 1)
    with pytest.raises(SystemExit, match=rf"is trial {TRIAL + 1}'s, the settings are trial {TRIAL}'s"):
        close(other, old_state)
    st = State.load(old_state)
    assert st.yields == {"ann": [1, 4]} and st.folded == [] and "t1" not in st.looked
