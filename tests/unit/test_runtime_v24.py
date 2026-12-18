# SPDX-License-Identifier: Apache-2.0
"""Scaffold v24 on small invented ledgers: its declaration (v23 plus the features it turns on, each one a key that v22
and v23 declare off) and each rule it adds. v23's replays stay as they were (tests/regression/test_runtime_after.py
holds v23's decisions on the recorded tasks)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from prove2me_agent.runtime import scaffold, spec

Json = dict[str, Any]

# v24's own keys: each one declared off (false, null, 0 or the earlier order) by v22 and v23; and the extension's
# values v24 changes
V24_KEYS = {"budget_exit_message", "stray_action_watch", "step_continuation", "resume"} | {
    *("stop_loss", "depth_first", "sibling_reserve_min", "step_order", "outline_cap")
}
CHANGED = {"extension"}
# the step execution's own texts
V24_TEXTS = {
    "budget-exit",
    "stray-nudge",
    "stray-goal-outline",
    "stray-goal-hole",
    "stray-goal-rest",
    "fix/continue-head",
    "fix/todo-continue",
}
# the step execution's switches (session, rounds, watches): booleans, read as `Scaffold.<name>`
STEP_SWITCHES = ("budget_exit_message", "stray_action_watch", "step_continuation")
# the scaffolds that turn each switch on (v24.1 turns the continuation off again: tests/unit/test_runtime_v24_1.py)
SWITCHED_ON = {
    "budget_exit_message": {"v24", "v24.1"},
    "stray_action_watch": {"v24", "v24.1"},
    "step_continuation": {"v24"},
}


# ----------------------------------------------------------------------------- the declaration


def test_v24_is_v23_with_its_features_on() -> None:
    d23, d24 = scaffold.declaration("v23"), scaffold.declaration("v24")
    assert set(d23) == set(d24)
    # the step execution's texts and their message ids (the continuation is a `fix` message: a new id)
    assert {k for k in d23 if d23[k] != d24[k]} == {"scaffold", "texts", "messages"} | V24_KEYS | CHANGED
    assert set(d24["texts"]) - set(d23["texts"]) == V24_TEXTS
    assert {k: v for k, v in d24["texts"].items() if k in d23["texts"]} == d23["texts"]
    assert {k for k in d24["messages"] if d24["messages"][k] != d23["messages"].get(k)} == {"fix", "stray-nudge"}
    assert scaffold.load("v24").scaffold == "v24"


@pytest.mark.parametrize("name", STEP_SWITCHES)
def test_the_step_execution_switches_are_off_before_v24(name: str) -> None:
    assert {s for s in scaffold.SCAFFOLDS if getattr(scaffold.load(s), name)} == SWITCHED_ON[name]


def test_every_scaffold_declares_v24s_keys() -> None:
    for name in scaffold.SCAFFOLDS:
        d = copy.deepcopy(scaffold.declaration(name))
        for k in V24_KEYS:
            assert k in d, (name, k)
        del d["step_continuation"]
        with pytest.raises(scaffold.ScaffoldError, match="step_continuation"):
            scaffold.from_dict(d)


def test_a_task_spec_may_name_v24() -> None:
    from test_runtime_units import SPECS

    doc = copy.deepcopy(SPECS["hole"])
    doc["scaffold"] = "v24"
    with pytest.raises(spec.SpecError, match=r"pins\.scaffold"):  # the pin must name the same scaffold
        spec.check(doc)
    doc["pins"]["scaffold"] = "v24"
    assert spec.check(doc).scaffold == "v24"


def test_a_plan_of_a_scaffold_with_an_unbuilt_switch_is_not_posted(monkeypatch: pytest.MonkeyPatch) -> None:
    from prove2me_agent.runtime.post import plan as PP

    # every switch v24 turns on is built: its plans are posted
    assert not scaffold.UNBUILT
    assert scaffold.unbuilt(scaffold.load("v23")) == scaffold.unbuilt(scaffold.load("v24")) == []
    assert PP._scaffold("v24").scaffold == "v24"  # pyright: ignore[reportPrivateUsage] - the plan's scaffold check
    # the guard still refuses a scaffold that turns on a switch listed as unbuilt (and only that one)
    monkeypatch.setattr(scaffold, "UNBUILT", frozenset({"step_continuation"}))
    assert scaffold.unbuilt(scaffold.load("v24")) == ["step_continuation"]
    assert scaffold.unbuilt(scaffold.load("v23")) == []
    assert PP._scaffold("v23").scaffold == "v23"  # pyright: ignore[reportPrivateUsage] - the plan's scaffold check
    with pytest.raises(PP.PlanError, match="step_continuation, not built yet"):
        PP._scaffold("v24")  # pyright: ignore[reportPrivateUsage] - the plan's scaffold check
