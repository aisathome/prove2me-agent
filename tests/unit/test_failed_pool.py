# SPDX-License-Identifier: Apache-2.0
"""`p2m-select failed-pool`: the leaf-runs behind the previously-failed half. A leaf proved by its in-place `rest`
task is proved (it used to count as failed, so it could be picked again for a retry)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any, get_args

import pytest

from prove2me_agent.selection import cli
from prove2me_agent.selection import failed_pool as F

TRIALS = frozenset({"t21", "t22"})


def task(tid: str, outcome: str | None, state: str = "done", minutes: float = 6.0, **labels: str) -> dict[str, Any]:
    return {"id": tid, "state": state, "outcome": outcome, "model_min": minutes, "labels": labels}


def runs_by_leaf(tasks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {x["leaf"]: x for x in F.leaf_runs(tasks, TRIALS)}


def test_a_leaf_proved_by_its_in_place_rest_task_is_proved() -> None:
    r = runs_by_leaf(
        [
            task("t21-p2m-aaaaaa-s1", "outline_ok", alias="A1", lane="default", hole_states="0=task 1=prepass:simp"),
            task("t21-p2m-aaaaaa-s1-h0", "proved"),
            task("t21-p2m-aaaaaa-s1-rest", "proved"),
        ]
    )["p2m-aaaaaa"]
    assert r["proved"] is True
    assert r["proved_by"] == "t21-p2m-aaaaaa-s1-rest"
    assert r["proved_role"] == "rest"
    assert r["gens"][1]["rest"] == ["proved"]
    assert r["gens"][1]["asm"] is None
    assert (r["alias"], r["lane"]) == ("A1", "default")


def test_rest_done_and_hole_proofs_do_not_prove_the_leaf() -> None:
    r = runs_by_leaf(
        [
            task("t21-p2m-bbbbbb-s1", "outline_ok", hole_states="0=task 1=task"),
            task("t21-p2m-bbbbbb-s1-h0", "proved"),
            task("t21-p2m-bbbbbb-s1-h1-a2", "disproved"),
            task("t21-p2m-bbbbbb-s1-rest", "rest_done"),
            task("t21-p2m-bbbbbb-s1-asm", "compile_error"),
        ]
    )["p2m-bbbbbb"]
    assert r["proved"] is False
    assert (r["proved_by"], r["proved_role"]) == (None, None)
    assert r["gens"][1] | {"rest": None} == {
        "outline": "outline_ok",
        "holes": 2,
        "tried": [0, 1],
        "proved": [0],
        "disproved": [1],
        "rest": None,
        "asm": "compile_error",
    }
    assert r["best"] == "1/2 holes proved, 1 disproved, rest rest_done"


@pytest.mark.parametrize(
    ("tid", "role"),
    [("t21-p2m-cccccc", "outline"), ("t21-p2m-cccccc-s2", "outline"), ("t21-p2m-cccccc-s2-asm-a2", "asm")],
)
def test_an_outline_or_assembly_proof_proves_the_leaf(tid: str, role: F.Role) -> None:
    r = runs_by_leaf([task(tid, "proved")])["p2m-cccccc"]
    assert (r["proved"], r["proved_by"], r["proved_role"]) == (True, tid, role)


def test_submits_other_trials_and_open_tasks() -> None:
    rs = F.leaf_runs(
        [
            task("t21-p2m-dddddd-s1", None, state="leased", minutes=0),
            task("t21-p2m-dddddd-s1-submit", "accepted"),
            task("t20-p2m-dddddd-s1-rest", "proved"),
            task("t22-p2m-dddddd-s1", "closed_elsewhere", minutes=30),
            task("t21-p2m-eeeeeeee-s1-rest", "proved"),  # an 8-hex leaf id
            task("not-a-leaf-task", "proved"),
        ],
        TRIALS,
    )
    assert [(x["trial"], x["leaf"]) for x in rs] == [
        ("t21", "p2m-dddddd"),
        ("t21", "p2m-eeeeeeee"),
        ("t22", "p2m-dddddd"),
    ]
    d21, e21, d22 = rs
    assert (d21["proved"], d21["open_tasks"]) == (False, 1)  # the submit and t20's proof are not this run's
    assert e21["proved_role"] == "rest"
    assert (d22["closed_elsewhere"], d22["gpu_h"]) == (True, 0.5)


def test_a_task_cancelled_by_a_closed_elsewhere_finding_marks_the_run() -> None:
    rs = F.leaf_runs(
        [
            task("t22-p2m-abcdef-s1", "closed_elsewhere"),  # another trial found the leaf closed
            task("t21-p2m-abcdef-s1-h0", None, state="cancelled") | {"closed_by": "t22-p2m-abcdef-s1"},
            task("t21-p2m-bcdefa-s1-h1", None, state="cancelled") | {"closed_by": "t21-p2m-bcdefa-s1-h0"},  # a sibling
        ],
        frozenset({"t21"}),
    )
    assert [(x["leaf"], x["closed_elsewhere"]) for x in rs] == [("p2m-abcdef", True), ("p2m-bcdefa", False)]


def test_the_outcome_is_read_from_the_result_too() -> None:
    t = {"id": "t21-p2m-ffffff-s1-rest", "state": "done", "result": {"score": {"outcome": "proved"}, "model_min": 12}}
    r = runs_by_leaf([t])["p2m-ffffff"]
    assert (r["proved"], r["gpu_h"]) == (True, 0.2)


def test_every_role_is_decided() -> None:
    assert {r for r in get_args(F.Role) if F.proves_leaf(r, "proved")} == {"outline", "rest", "asm"}
    assert not any(F.proves_leaf(r, "rest_done") for r in get_args(F.Role))


def test_trials_of() -> None:
    assert F.trials_of("t21-t23, bench-t29-v21") == {"t21", "t22", "t23", "bench-t29-v21"}
    for bad in ("", "t23-t21"):
        with pytest.raises(ValueError):
            F.trials_of(bad)


def test_the_command_writes_leaf_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "tasks.json.gz"
    with gzip.open(src, "wt") as f:
        json.dump({"fetched": "2026-01-01T00:00:00Z", "tasks": [task("t21-p2m-aaaaaa-s1-rest", "proved")]}, f)
    assert cli.main(["failed-pool", "--tasks", str(src), "--trials", "t21-t22", "--run", str(tmp_path / "out")]) == 0
    runs = json.loads((tmp_path / "out" / "leaf-runs.json").read_text())
    assert [(x["leaf"], x["proved"], x["proved_role"]) for x in runs] == [("p2m-aaaaaa", True, "rest")]
    assert "1 proved (1 by an in-place rest task)" in capsys.readouterr().out


def test_the_command_refuses_a_missing_or_wrong_task_list(tmp_path: Path) -> None:
    out = ["--trials", "t21", "--run", str(tmp_path / "out")]
    with pytest.raises(SystemExit, match="no task list"):
        cli.main(["failed-pool", "--tasks", str(tmp_path / "none.json"), *out])
    (tmp_path / "bad.json").write_text('{"tasks": 3}')
    with pytest.raises(SystemExit, match="no list of tasks"):
        cli.main(["failed-pool", "--tasks", str(tmp_path / "bad.json"), *out])
    (tmp_path / "page.json").write_text('{"tasks": [], "next": "cursor-2"}')
    with pytest.raises(SystemExit, match="one page of several"):
        cli.main(["failed-pool", "--tasks", str(tmp_path / "page.json"), *out])
    with pytest.raises(SystemExit, match="give --tasks"):
        cli.main(["failed-pool", *out])
