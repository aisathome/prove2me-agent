# SPDX-License-Identifier: Apache-2.0
"""The budget table's invariants over every scaffold, at the production settings and at the default lane's, and the
command that prints it (`runtime/budget_table.py`; the tables themselves are snapshots, tests/snapshots).

- No minutes are funded for rounds the task's round plan can never run (`idle`).
- No in-round watch is at or past its round's wall cap: v24's step box, and its first extension, must end inside
  round 1, or the watch can never act.

Every scaffold must pass both, but one known bad scaffold (`KNOWN_BAD`), whose test shows the bug instead."""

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

# v24 shipped with both invariants broken: its sibling reserve funds the riskiest step at round 1's cap (110 min),
# the reserve's cut (`holes.budget.clamp`) then keeps 3 x 20 minutes for fix rounds that v24's continuation replaced,
# so round 1 gets 50; the one continuation runs only when round 1's file compiles with `sorry`s left and gets at most
# 45, so 15 funded minutes can never be used; and the step box (50 min) equals round 1's wall cap, so its extension
# can never act. A trial on v24 lost most of its first tries. It stays registered for its recorded tasks, never as a
# new arm.
KNOWN_BAD = frozenset({"v24"})


def regime(lane: str) -> BT.Regime:
    return BT.regime_from_settings(json.loads(SETTINGS.read_text(encoding="utf-8")), lane)


def row(rs: list[BT.Row], task: str, free: int | None) -> BT.Row:
    return next(r for r in rs if r.task == task and r.free == free)


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_every_scaffold_keeps_the_invariants(name: scaffold.ScaffoldName, lane: str) -> None:
    bad = BT.violations(BT.rows(scaffold.load(name), regime(lane)))
    if name in KNOWN_BAD:
        assert bad, f"{name} is listed as known bad but keeps the invariants: take it out of KNOWN_BAD"
        return
    assert not bad, f"{name} at lane {lane}:\n" + "\n".join(bad)


def test_v24s_known_bug_is_what_the_table_shows() -> None:
    rs = BT.rows(scaffold.load("v24"), regime("moderate_hard"))
    rk = row(rs, "riskiest step", 130)
    assert (rk.funded, rk.r1, rk.cont_min, rk.usable, rk.idle) == (110, 50, 45, 95, 15)
    assert rk.box_min == 50 and rk.box_min >= rk.r1  # the box is the wall: its extension can never act
    bad = BT.violations(rs)
    assert "riskiest step at free 130: 15 of 110 funded minutes are for rounds the task never runs" in bad
    assert "riskiest step at free 130: the box (50 min) is at or past round 1's wall cap (50 min)" in bad


def test_a_repair_the_runtime_stops_is_no_funded_row() -> None:
    """The repair outline passes the leaf's gates: under v24's stop-loss, a first step that failed with nothing proved
    ends the leaf, and the table says so instead of funding a repair."""
    rs = BT.rows(scaffold.load("v24"), regime("moderate_hard"))
    rp = row(rs, "repair outline", 110)
    assert rp.stop == "first_step_failed" and "the leaf ends (first_step_failed)" in rp.text()
    assert row(BT.rows(scaffold.load("v23"), regime("moderate_hard")), "repair outline", 110).stop is None


def test_a_continuation_may_follow_a_round_1_that_ends_early() -> None:
    """The continuation gets what the task has left after the minutes round 1 used, not after its cap: with 3
    minutes left after a full round 1 there is none then, but a round 1 that ends by 95 minutes leaves at least 15 (the
    reserve's smallest task), and the task can use all 110."""
    v24 = scaffold.load("v24")
    caps = {"steps": 107, "minutes": 107, "fix_rounds": 3, "fix_steps": 20, "fix_minutes": 20}
    spec: dict[str, Any] = {"scaffold": "v24", "v5": {"role": "hole"}, "caps": caps, "reserve_min": 110}
    r = BT.row_of(v24, "riskiest step", spec, None, 0.0)
    assert (r.funded, r.r1, r.cont_min, r.usable, r.idle, r.rounds) == (110, 107, None, 110, 0, 2)
    assert r.after == "cont 15 min if r1 ends by 95 min"


def test_the_settings_are_the_scaffolds_production_values() -> None:
    """The table's settings file gives round 1 and the fix rounds each scaffold posts with (its `post` block), and the
    moderate-hard lane's case cap of 2.5 GPU-h."""
    rg = regime("moderate_hard")
    assert rg.case_cap_gpu_h == 2.5 and rg.budget_min() == 150
    for name in scaffold.SCAFFOLDS:
        p = scaffold.load(name).post
        assert rg.caps == {
            "steps": p.round1.steps,
            "minutes": p.round1.minutes,
            "fix_rounds": p.fix.rounds,
            "fix_steps": p.fix.steps,
            "fix_minutes": p.fix.minutes,
        }


def test_v23_funds_the_riskiest_steps_first_try_from_the_free_budget() -> None:
    rs = BT.rows(scaffold.load("v23"), regime("moderate_hard"))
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
    v23, v24 = scaffold.load("v23"), scaffold.load("v24")
    d = BT.delta(v23, v24, rg)
    assert "riskiest step @ 130: r1 70 -> 50" in d and "outline @ 150: r1 110 -> 45" in d
    assert "riskiest step @ 130: r1 70 -> 50" in BT.first_try_delta(v23, v24, rg)
    assert BT.delta(v23, v23, rg) == []


def test_the_rows_without_a_case_cap_are_the_whole_caps() -> None:
    rg = BT.Regime(caps=regime("moderate_hard").caps, case_cap_gpu_h=None)
    rs = BT.rows(scaffold.load("v23"), rg)
    rk = row(rs, "riskiest step", None)
    assert (rk.funded, rk.r1, rk.usable) == (170, 110, 170)  # round 1 and 1 + 2 fix rounds of 20
    assert not BT.violations(rs)


def test_settings_without_the_lane_are_refused() -> None:
    with pytest.raises(BT.TableError, match="lane"):
        BT.regime_from_settings({"plan": regime("default").caps, "lanes": {}}, "moderate_hard")
    with pytest.raises(BT.TableError, match="plan needs"):
        BT.regime_from_settings({"plan": {"steps": 1}, "lanes": {"x": {"case_cap_gpu_h": 1}}}, "x")


def test_the_command_prints_the_table_and_the_delta(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["budget-table", "--settings", str(SETTINGS), "--scaffold", "v23"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("budget table: scaffold v23\n") and "invariants: ok" in out
    assert cli.main(["budget-table", "--settings", str(SETTINGS), "--scaffold", "v24", "--strict"]) == 1
    capsys.readouterr()
    assert cli.main(["budget-table", "--settings", str(SETTINGS), "--scaffold", "v23", "--against", "v23"]) == 0
    assert capsys.readouterr().out.startswith("budget delta v23 -> v23 (")
    assert cli.main(["budget-table"]) == 2
    assert "--settings" in capsys.readouterr().err


def test_a_plans_regimes_name_each_arm_of_its_ab() -> None:
    plan: dict[str, Any] = {
        "trial": "t9",
        "scaffold": "v23",
        "pins": {"statement_index": "627eb1723e31"},
        "case_cap": {"gpu_h": 2.5},
        "ab": {"scaffold": "v22", "seed": "s"},
        "blocks": [
            {"group": "open", "selection": "2000-01-01", "leaves": ["N01"]},
            {"group": "calibration", "lane": "calibration", "selection": "2000-01-01", "leaves": ["C01"]},
        ],
    }
    pairs = BT.plan_regimes(plan)
    assert [sc.scaffold for sc, _ in pairs] == ["v23", "v22"]
    assert all(rg.case_cap_gpu_h == 2.5 and rg.caps["minutes"] == 110 for _, rg in pairs)
