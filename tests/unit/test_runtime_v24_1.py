# SPDX-License-Identifier: Apache-2.0
"""Scaffold v24.1: v24 with the step box, the continuation and the sibling reserve off (`step_continuation: false`,
`sibling_reserve_min: 0`), every other v24 rule on.

The budget tests pin what a step's task runs with under each scaffold, from the allocation functions the decision and
the runner use (`holes.budget.allot`, `clamp`, `fit_rounds`; `rounds.round_plan`; the runner's `round_plan`):

- v24 (kept as it ran): the sibling reserve funds the riskiest step's task at most its round 1's minutes (110); `clamp`
  then keeps 3 x 20 minutes of that for fix rounds, so round 1 runs 50 minutes, the box's size, and the box's extension
  never acts. The continuation replaces the fix rounds and runs only from a compiling file with `sorry`s left, so a
  round 1 that ends with Lean errors ends the task with the fix rounds' minutes unused.
- v24.1: the task is funded from the whole free budget, round 1 gets what is left after its fix rounds, and a failed
  round 1 gets the fix rounds (and the extra ones while the errors fall), as in v23.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness import loop
from aisathome_harness.sandbox import container
from test_runtime_runner import ROUND2, Fake, leaf, opencode
from test_runtime_runner import spec as rspec
from test_runtime_v24_rules import hole_id, manifest, record, row, spec_

from prove2me_agent.runtime import release, rounds, runner, scaffold, spec, steps
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.post import plan as P
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
V23, V24, V241 = scaffold.load("v23"), scaffold.load("v24"), scaffold.load("v24.1")
# the keys v24.1 declares as v23 does
OFF_AGAIN = {"step_continuation", "sibling_reserve_min"}
# v24's posted caps for a step (the scaffold's `post` block, the moderate-hard plans' too): round 1 of 110 minutes,
# one fix round of 20 (and `fix_while_falling.extra` more while the errors fall)
POSTED: Json = {"steps": 110, "minutes": 110, "fix_rounds": 1, "fix_steps": 20, "fix_minutes": 20}
LEAF = "p2m-abc123"
TRIAL = "t9"


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return Ledger(DirStore(tmp_path / "bucket"), "env")


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Fake]:
    """test_runtime_runner's scripted session and check (no Docker, no Lean, no model)."""
    monkeypatch.setattr(container.Sandbox, "opencode_version", opencode("2.4.2"))

    def make(sessions: list[tuple[str, Json]], outcomes: list[str]) -> Fake:
        f = Fake(tmp_path, sessions, outcomes)
        monkeypatch.setattr(loop, "run_session", f.run_session)
        return f

    return make


# ----------------------------------------------------------------------------- the declaration


def test_v24_1_is_v24_with_the_box_and_the_sibling_reserve_off() -> None:
    d23, d24, d241 = (scaffold.declaration(n) for n in ("v23", "v24", "v24.1"))
    assert set(d241) == set(d24)
    assert {k for k in d24 if d24[k] != d241[k]} == {"scaffold"} | OFF_AGAIN
    assert (
        {k: d241[k] for k in OFF_AGAIN}
        == {k: d23[k] for k in OFF_AGAIN}
        == {
            "step_continuation": False,
            "sibling_reserve_min": 0,
        }
    )
    assert V241.scaffold == "v24.1" and V241.claim_kind == V24.claim_kind and V241.post == V24.post
    # v24's other rules stay on
    assert (V241.stop_loss, V241.depth_first, V241.step_order) == (True, True, "shortest")
    assert V241.resume is not None and V241.outline_cap is not None
    assert V241.budget_exit_message and V241.stray_action_watch
    assert steps.switches(V241) == steps.Switches(budget_exit=True, stray_watch=True, continuation=False)
    # v24 itself is unchanged
    assert (V24.step_continuation, V24.sibling_reserve_min) == (True, 20)


def test_a_task_spec_and_a_release_name_v24_1() -> None:
    from test_runtime_units import SPECS

    doc = json.loads(json.dumps(SPECS["hole"]))
    doc["scaffold"] = doc["pins"]["scaffold"] = "v24.1"
    assert spec.check(doc).scaffold == "v24.1"
    assert "v24.1" in release.eligibility()["scaffolds"]
    assert release.make("0" * 40)["scaffolds"]["v24.1"]["kind"] == V24.claim_kind
    assert release.scaffold_of("v24.1") == "v24.1" and release.scaffold_of("v24.2") is None


SCHEMAS = (
    "runtime/data/plan.schema.json",
    "runtime/data/trial-settings.schema.json",
    "selection/data/settings.schema.json",
)


@pytest.mark.parametrize("path", SCHEMAS)
def test_the_plan_and_settings_schemas_take_a_point_release(path: str) -> None:
    raw = resources.files("prove2me_agent").joinpath(*path.split("/")).read_text("utf-8")
    pats = set(re.findall(r'"pattern": "(\^v\[0-9\][^"]*)"', raw))
    assert pats, path
    for pat in (json.loads(f'"{p}"') for p in pats):
        assert [bool(re.fullmatch(pat, s)) for s in ("v24", "v24.1", "v24.", "v24.1.2", "24")] == [
            True,
            True,
            False,
            False,
            False,
        ]


def test_a_plan_posts_v24_1_alone_or_as_one_arm_of_an_ab() -> None:
    plan: Json = {"trial": "t9", "scaffold": "v24.1", "blocks": [], "pins": {"statement_index": "627eb1723e31"}}
    assert P.plan_settings(plan).sc.scaffold == "v24.1"
    ps = P.plan_settings({**plan, "scaffold": "v24", "ab": {"scaffold": "v24.1", "seed": "s"}})
    assert ps.sc.scaffold == "v24" and ps.ab is not None and ps.ab.sc.scaffold == "v24.1"
    with pytest.raises(P.PlanError, match="is the plan's own"):
        P.plan_settings({**plan, "ab": {"scaffold": "v24.1", "seed": "s"}})


# ----------------------------------------------------------------------------- the budget: what the riskiest step gets


def _setup(led: Ledger, gpu_h: float, outline_min: float = 10.0) -> tuple[ModelRun, list[Json]]:
    """A leaf with three untried steps after a 10-minute outline; the decision's three step tasks, the riskiest first,
    at v24's posted caps."""
    manifest(led, n=3)
    led.put_outline_run(TRIAL, LEAF, f"{TRIAL}-{LEAF}-s1", {"model_min": outline_min, "gen": 1, "at": "2000"})
    sp = spec_(case_cap={"gpu_h": gpu_h}, reserve={"live": [], "reserved_min": 0.0})
    hs = [
        record(
            dict(spec_("hole", task=hole_id(i), caps=dict(POSTED), v5={"index": i, "key": row(i)["key"]})),
            hole_id(i),
            "t",
            4,
            "hole",
        )
        for i in (1, 2, 0)  # v24's order: the riskiest (s2), then the shortest statements
    ]
    return sp, hs


def _as(sc: str, sp: ModelRun, hs: list[Json]) -> tuple[ModelRun, list[Json]]:
    return cast(ModelRun, {**sp, "scaffold": sc}), [{**h, "spec": {**h["spec"], "scaffold": sc}} for h in hs]


def test_v24_funds_the_riskiest_step_its_round_1_and_clamp_leaves_50_minutes(led: Ledger) -> None:
    """The interaction v24.1 removes, kept visible: 140 minutes are free, the reserve keeps 2 x 20 for the untried
    siblings, the task is funded its round 1's 110, and `clamp` takes the 3 x 20 fix minutes out of that."""
    sp, hs = _setup(led, gpu_h=2.5)
    out, rec = B.allot(sp, hs[:1], led, LEAF, lambda s: None)
    assert rec == [{"task": hole_id(1), "min": 110, "kept_min": 40.0}]
    caps = out[0]["spec"]["caps"]
    assert (caps["minutes"], caps["fix_rounds"], out[0]["spec"]["reserve_min"]) == (50, 1, 110)
    assert caps["minutes"] == steps.BOX_MIN  # round 1's wall cap is the box: the box's extension cannot act
    # the fix rounds are a continuation, which a round 1 that ends with Lean errors never gets
    rp = rounds.round_plan(V24, runner.caps_of(out[0]["spec"]), "hole")
    assert (rp.continuation, rp.fix_rounds) == (True, 1)
    assert not steps.continuation_due({"outcome": "compile_error"})


def test_v24_1_funds_the_riskiest_step_from_the_free_budget(led: Ledger) -> None:
    sp, hs = _as("v24.1", *_setup(led, gpu_h=2.5))
    out, rec = B.allot(sp, hs[:1], led, LEAF, lambda s: None)
    assert rec == [{"task": hole_id(1), "min": 140}]  # all 140 free minutes, no sibling reserve
    caps = out[0]["spec"]["caps"]
    # round 1: 140 less the 3 x 20 fix minutes it may use; its fix rounds kept
    assert (caps["minutes"], caps["fix_rounds"], caps["fix_minutes"], out[0]["spec"]["reserve_min"]) == (80, 1, 20, 140)
    assert caps["minutes"] > steps.BOX_MIN
    rp = rounds.round_plan(V241, runner.caps_of(out[0]["spec"]), "hole")
    assert (rp.continuation, rp.fix_rounds, rp.base, rp.fix_minutes) == (False, 1 + V241.fix_while_falling_extra, 1, 20)
    # the runner fits the fix rounds to the funded minutes: all three fit after round 1's 80
    assert B.fit_rounds(rp.fix_rounds, rp.base, caps["minutes"], caps["fix_minutes"], 140) == (3, 1, False)


def test_v24_1_runs_the_plans_round_1_whole_when_the_budget_has_room(led: Ledger) -> None:
    sp, hs = _as("v24.1", *_setup(led, gpu_h=3.0))  # 170 free: round 1 and every fix round
    out, rec = B.allot(sp, hs[:1], led, LEAF, lambda s: None)
    assert rec == [{"task": hole_id(1), "min": 170}]
    assert out[0]["spec"]["caps"] == POSTED and "leaf_caps" not in out[0]["spec"]  # not cut


def test_v24_1_s_siblings_wait_for_the_riskiest_step_as_under_v23(led: Ledger) -> None:
    """The cost of turning the reserve off: the first task takes every free minute and its siblings are deferred to the
    next decision (v23's behaviour); v24 started all three at once."""
    sp, hs = _setup(led, gpu_h=2.5)
    _, rec24 = B.allot(sp, hs, led, LEAF, lambda s: None)
    assert [r.get("min") for r in rec24] == [110, 30, None]
    sp1, hs1 = _as("v24.1", sp, hs)
    _, rec241 = B.allot(sp1, hs1, led, LEAF, lambda s: None)
    sp23, hs23 = _as("v23", sp, hs)
    _, rec23 = B.allot(sp23, hs23, led, LEAF, lambda s: None)
    assert (
        rec241
        == rec23
        == [
            {"task": hole_id(1), "min": 140},
            {"task": hole_id(2), "deferred": True},
            {"task": hole_id(0), "deferred": True},
        ]
    )


# ----------------------------------------------------------------------------- the runner: the rounds a task runs


def _funded(f: Fake, sc: scaffold.Scaffold, caps: Json, reserve: int) -> runner.TaskRun:
    sp = rspec(v5={"role": "hole"}, scaffold=sc.scaffold, caps=caps, reserve_min=reserve)
    return dataclasses.replace(f.run(sc=sc, lf=leaf("hole"), spec=sp), log=f.logs.append)


def test_under_v24_a_round_1_with_lean_errors_ends_the_task_at_50_minutes(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {})], ["compile_error"])
    t = _funded(f, V24, {**POSTED, "minutes": 50}, 110)  # v24's funded task, as `allot` makes it
    assert runner.session_plan(t).step.box
    st = runner.run_rounds(t)
    assert st["final"]["outcome"] == "compile_error" and st["final"]["rounds"] == 1
    assert [c[1]["wall_min"] for c in f.calls] == [50]  # 60 of its 110 funded minutes never run


def test_under_v24_1_a_round_1_with_lean_errors_gets_its_fix_rounds(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {}), ("followup", ROUND2)], ["compile_error", "proved"])
    t = _funded(f, V241, {**POSTED, "minutes": 80}, 140)  # v24.1's funded task, as `allot` makes it
    assert not runner.session_plan(t).step.box
    rp = runner.round_plan(t)
    assert (rp.continuation, rp.fix_rounds, rp.base) == (False, 3, 1)
    st = runner.run_rounds(t)
    assert st["final"]["outcome"] == "proved" and st["final"]["rounds"] == 2
    assert [(c[0], c[1]["wall_min"]) for c in f.calls] == [("start", 80), ("followup", 20)]
