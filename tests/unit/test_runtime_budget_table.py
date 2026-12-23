# SPDX-License-Identifier: Apache-2.0
"""The budget table's invariants over every scaffold, at the production settings and at the default lane's, and the
command that prints it (`runtime/budget_table.py`; the tables themselves are snapshots, tests/snapshots).

No minutes are funded for rounds the task's round plan can never run (`idle`): every scaffold must keep it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import cli, scaffold

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / "examples" / "settings.json"
LANES = ("moderate_hard", "default")


def regime(lane: str) -> BT.Regime:
    return BT.regime_from_settings(json.loads(SETTINGS.read_text(encoding="utf-8")), lane)


def row(rs: list[BT.Row], task: str, free: int | None) -> BT.Row:
    return next(r for r in rs if r.task == task and r.free == free)


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_every_scaffold_keeps_the_invariants(name: scaffold.ScaffoldName, lane: str) -> None:
    bad = BT.violations(BT.rows(scaffold.load(name), regime(lane)))
    assert not bad, f"{name} at lane {lane}:\n" + "\n".join(bad)


def test_a_repair_the_runtime_stops_is_no_funded_row() -> None:
    """The repair outline passes the leaf's gates: under v27's first-step rule, a first step that failed with nothing
    proved ends the leaf, and the table says so instead of funding a repair."""
    rs = BT.rows(scaffold.load("v27"), regime("moderate_hard"))
    rp = row(rs, "repair outline", 110)
    assert rp.stop == "first_step_failed" and "the leaf ends (first_step_failed)" in rp.text()
    assert row(BT.rows(scaffold.load("v22"), regime("moderate_hard")), "repair outline", 110).stop is None


def test_the_settings_state_every_cap_a_trial_posts() -> None:
    """The table's settings file states round 1's and the fix rounds' caps, as every trial's settings do, and the
    moderate-hard lane's case cap of 2.5 GPU-h. A plan's caps win over a scaffold's own (`post.plan`), so the table
    reads the caps a trial posts whatever its scaffold's `post` block says; that block is what a plan without caps
    gets."""
    rg = regime("moderate_hard")
    assert rg.case_cap_gpu_h == 2.5 and rg.budget_min() == 150
    plan = json.loads(SETTINGS.read_text(encoding="utf-8"))["plan"]
    assert set(BT.CAP_KEYS) <= set(plan) and rg.caps == {k: plan[k] for k in BT.CAP_KEYS}


def test_v22_funds_the_riskiest_steps_first_try_from_the_free_budget() -> None:
    rs = BT.rows(scaffold.load("v22"), regime("moderate_hard"))
    assert [(row(rs, "riskiest step", f).funded, row(rs, "riskiest step", f).r1) for f in (60, 110, 130, 140)] == [
        (60, 60),  # no room for a fix round: round 1 the whole cap
        (110, 50),
        (130, 70),
        (140, 80),
    ]
    assert row(rs, "riskiest step", 130).after == "3 fix x 20 min (2 if falling)"
    assert row(rs, "outline", 150).funded == 140  # 110 + one 20 min fix round + the 10 min pre-check


def test_a_delta_names_each_number_that_moved() -> None:
    rg = regime("moderate_hard")
    v22, v27 = scaffold.load("v22"), scaffold.load("v27")
    d = BT.delta(v22, v27, rg)  # v26's step floors
    assert "in-place @ 90: r1 30 -> 70" in d and "in-place @ 110: r1 50 -> 70" in d
    assert "in-place @ 90: r1 30 -> 70" in BT.first_try_delta(v22, v27, rg)
    assert BT.delta(v27, v27, rg) == []


def test_the_rows_without_a_case_cap_are_the_whole_caps() -> None:
    rg = BT.Regime(caps=regime("moderate_hard").caps, case_cap_gpu_h=None)
    rs = BT.rows(scaffold.load("v27"), rg)
    rk = row(rs, "riskiest step", None)
    assert (rk.funded, rk.r1, rk.usable) == (170, 110, 170)  # round 1 and 1 + 2 fix rounds of 20
    assert not BT.violations(rs)


def test_settings_without_the_lane_are_refused() -> None:
    with pytest.raises(BT.TableError, match="lane"):
        BT.regime_from_settings({"plan": regime("default").caps, "lanes": {}}, "moderate_hard")
    with pytest.raises(BT.TableError, match="plan needs"):
        BT.regime_from_settings({"plan": {"steps": 1}, "lanes": {"x": {"case_cap_gpu_h": 1}}}, "x")


def test_the_command_prints_the_table_and_the_delta(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["budget-table", "--settings", str(SETTINGS), "--scaffold", "v27"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("budget table: scaffold v27\n") and "invariants: ok" in out
    assert cli.main(["budget-table", "--settings", str(SETTINGS), "--scaffold", "v27", "--strict"]) == 0
    capsys.readouterr()
    assert cli.main(["budget-table", "--settings", str(SETTINGS), "--scaffold", "v27", "--against", "v27"]) == 0
    assert capsys.readouterr().out.startswith("budget delta v27 -> v27 (")
    assert cli.main(["budget-table"]) == 2
    assert "--settings" in capsys.readouterr().err


def test_a_plans_regimes_name_each_arm_of_its_ab() -> None:
    plan: dict[str, Any] = {
        "trial": "t9",
        "scaffold": "v27",
        "pins": {"statement_index": "627eb1723e31"},
        "case_cap": {"gpu_h": 2.5},
        "ab": {"scaffold": "v22", "seed": "s"},
        "blocks": [
            {"group": "open", "selection": "2000-01-01", "leaves": ["N01"]},
            {"group": "calibration", "lane": "calibration", "selection": "2000-01-01", "leaves": ["C01"]},
        ],
    }
    pairs = BT.plan_regimes(plan)
    assert [sc.scaffold for sc, _ in pairs] == ["v27", "v22"]
    assert all(rg.case_cap_gpu_h == 2.5 and rg.caps["minutes"] == 110 for _, rg in pairs)
