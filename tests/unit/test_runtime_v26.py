# SPDX-License-Identifier: Apache-2.0
"""Scaffold v26: v25 with three rules for moderate-hard leaves and a fourth declared off, each its own key, at a
trial's production values (the moderate-hard lane's 2.5 GPU-h case cap, round 1 110 steps/110 min, one fix round of
20/20: examples/settings.json).

- rule E, the first-step stop (`first_step_stop`, `holes.decide.first_step_rule`): a leaf whose first step of the
  trial failed its first try, with nothing of the trial proved, ends, but for one plan repair of a step shown or said
  false with 30 minutes free, a second try after a round 1 under 45 minutes or an awake-ceiling cut under 5 model
  minutes, and a wait while another task of the leaf runs; never a repair outline's own steps or a later step, never
  an easy or moderate leaf; v23 and v25 log what it would do and decide as before;
- the step floors (`step_floors`, `holes.budget.clamp`): round 1 at least 60 minutes for the first step, 30 for a
  later one, when the plan's fix rounds would leave it less;
- the first-outline stop (`first_outline_stop`): no new outline after 60 model minutes without an accepted one;
- the sorry stop (`sorry_fix_stop`, `rounds.sorry_stop`), declared off: when on, no fix round after a round that
  left only `sorry`; its tests turn it on in a copy of v26.

The replay of the recorded tasks (tests/regression/test_runtime_after.py) holds the recorded proofs and lists the
stops."""

from __future__ import annotations

import copy
import dataclasses
import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import release, rounds, runner, scaffold, spec
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import assemble as AS
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.post import approval as A
from prove2me_agent.runtime.post import command as PC
from prove2me_agent.runtime.post import plan as P
from prove2me_agent.runtime.spec import Caps

Json = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "post"
SETTINGS: Json = json.loads((ROOT / "examples" / "settings.json").read_text())
V26_KEYS = {"first_step_stop", "step_floors", "first_outline_stop", "sorry_fix_stop"}
STEP = BT.RISKIEST  # the invented outline's riskiest step: the leaf's first step
LATER = "2000-01-01T01:00:00Z"


def regime(lane: str = "moderate_hard") -> BT.Regime:
    """The production regime of a lane (examples/settings.json)."""
    return BT.regime_from_settings(SETTINGS, lane)


def test_production_values() -> None:
    rg = regime()
    assert rg.caps == {"steps": 110, "minutes": 110, "fix_rounds": 1, "fix_steps": 20, "fix_minutes": 20}
    assert rg.case_cap_gpu_h == 2.5 and rg.rubric_class == "moderate-hard"
    assert regime("default").rubric_class is None


# ----------------------------------------------------------------------------- the declaration


def test_v26_is_v25_with_its_three_rules_and_the_sorry_stop_off() -> None:
    d23, d25, d26 = (scaffold.declaration(n) for n in ("v23", "v25", "v26"))
    assert set(d26) == set(d25)
    assert {k for k in d25 if d25[k] != d26[k]} == {"scaffold"} | V26_KEYS - {"sorry_fix_stop"}
    v23, v25, v26 = scaffold.load("v23"), scaffold.load("v25"), scaffold.load("v26")
    assert v26.first_step_stop == scaffold.FirstStepStop(apply=True, falsity_min=30, fair_min=45, ceiling_min=5)
    assert v26.step_floors == scaffold.StepFloors(first_min=60, later_min=30)
    assert (v26.first_outline_stop, v26.sorry_fix_stop) == (60, False)
    # v23 and v25 log rule E with v26's numbers and apply nothing; v22 and v24 neither
    for s in (v23, v25):
        assert s.first_step_stop is not None and s.first_step_stop.apply is False
        assert {**d23["first_step_stop"], "apply": True} == d26["first_step_stop"]
        assert (s.step_floors, s.first_outline_stop, s.sorry_fix_stop) == (None, None, False)
    assert scaffold.load("v22").first_step_stop is None and scaffold.load("v24").first_step_stop is None
    # everything else is v25's: v23's texts, messages, caps, extension and second try; v24's resume and order
    assert v26.texts.by_name == v23.texts.by_name and v26.messages == v23.messages
    assert (v26.resume, v26.depth_first, v26.stop_loss, v26.outline_cap) == (v25.resume, True, False, None)
    assert v26.extension == v23.extension and v26.post == v23.post and v26.second_try == v23.second_try


def test_each_rule_is_a_key_a_declaration_may_turn_off() -> None:
    d = copy.deepcopy(scaffold.declaration("v26"))
    d.update(first_step_stop=None, step_floors=None, first_outline_stop=None, sorry_fix_stop=False)
    off = scaffold.from_dict(d)
    assert (off.first_step_stop, off.step_floors, off.first_outline_stop, off.sorry_fix_stop) == (
        None,
        None,
        None,
        False,
    )
    for k in V26_KEYS:
        d = copy.deepcopy(scaffold.declaration("v26"))
        del d[k]
        with pytest.raises(scaffold.ScaffoldError, match=k):
            scaffold.from_dict(d)


def test_v26_is_claimed_and_specified_as_v25() -> None:
    from test_runtime_units import SPECS

    assert release.scaffold_kinds("v26") == release.scaffold_kinds("v25") == ["p2m-v17", release.CANARY_KIND]
    assert "v26" in release.eligibility()["scaffolds"]
    doc = copy.deepcopy(SPECS["hole"])
    doc["scaffold"] = "v26"
    doc["pins"]["scaffold"] = "v26"
    assert spec.check(doc).scaffold == "v26"


# ----------------------------------------------------------------------------- the budget: the step floors


def test_the_floors_only_raise_round_1_and_leave_no_minute_idle() -> None:
    rg = regime()
    v25, v26 = scaffold.load("v25"), scaffold.load("v26")
    assert BT.violations(BT.rows(v26, rg)) == []
    first = {(r.task, r.free): r for r in BT.rows(v25, rg) if r.task in ("riskiest step", "in-place")}
    now = {(r.task, r.free): r for r in BT.rows(v26, rg) if r.task in ("riskiest step", "in-place")}
    assert set(first) == set(now)
    assert all(now[k].r1 >= first[k].r1 and now[k].usable == first[k].usable for k in first)
    raised = {k: (first[k].r1, now[k].r1, now[k].rounds) for k in first if now[k].r1 != first[k].r1}
    # 90 free: 30 + 3 fix -> 70 + 1 fix; 110 free: 50 + 3 fix -> 70 + 2 fix; 130 free keeps v23's 70 + 3
    assert raised == {
        ("riskiest step", 90): (30, 70, 2),
        ("riskiest step", 110): (50, 70, 3),
        ("in-place", 90): (30, 70, 2),
        ("in-place", 110): (50, 70, 3),
    }
    # an easy or moderate leaf, a later step and the outline get v25's budget
    assert BT.delta(v25, v26, regime("default")) == []
    assert not [x for x in BT.delta(v25, v26, rg) if x.startswith(("other step", "outline", "assembly"))]


def _step_spec(free: float, role: str = "hole", cls: str = "moderate-hard") -> T.Spec:
    caps = {"steps": 110, "minutes": 110, "fix_rounds": 1, "fix_steps": 20, "fix_minutes": 20}
    sp = {"scaffold": "v26", "trial": "t1", "leaf": "B01", "caps": caps, "rubric_class": cls, "v5": {"role": role}}
    return cast(T.Spec, sp)


@pytest.mark.parametrize(
    ("free", "floor", "r1", "fix_rounds"),
    [
        (76, 60, 76, 0),  # v23: 16 + 3 fix of 20; the floor: all of it in round 1
        (74, 60, 74, 0),  # v23 already gives round 1 the whole cap
        (90, 60, 70, 1),
        (110, 60, 70, 1),  # two fix rounds fit: the plan's one, and one more while the errors fall
        (130, 60, 70, 1),  # v23's 70 is past the floor: unchanged
        (50, 30, 50, 0),  # a later step: v23's whole cap
        (60, 30, 60, 0),
        (80, 30, 40, 1),  # 20 + 3 fix -> 40 + 2 fix
        (100, 30, 40, 1),  # v23's 40 is past the later floor
    ],
)
def test_the_floor_cut_at_production_caps(free: float, floor: float, r1: int, fix_rounds: int) -> None:
    sp = _step_spec(free)
    got = B.clamp(sp, free, 15, floor)
    old = B.clamp(sp, free, 15)
    assert (got["caps"]["minutes"], got["caps"]["fix_rounds"]) == (r1, fix_rounds)
    assert got["caps"]["minutes"] >= old["caps"]["minutes"] and got["reserve_min"] == old["reserve_min"]
    c = got["caps"]
    caps = Caps(**{k: int(c[k]) for k in ("steps", "minutes", "fix_rounds", "fix_steps", "fix_minutes")})
    rp = rounds.funded_plan(scaffold.load("v26"), caps, "hole", got["reserve_min"])
    assert c["minutes"] + rp.fix_rounds * rp.fix_minutes == got["reserve_min"]  # no idle minute


def test_no_floor_for_other_classes_roles_and_scaffolds() -> None:
    def floor(role: str = "hole", cls: str = "moderate-hard", sc: str = "v26", **v5: Any) -> float:
        sp = cast(Json, _step_spec(90, role, cls))
        return B.step_floor({"spec": {**sp, "scaffold": sc, "v5": {"role": role, **v5}}}, False)

    assert floor() == 60 and floor("rest") == 60
    assert floor(cls="moderate") == floor(cls="easy") == floor(sc="v25") == floor("skeleton") == 0
    assert floor("rest", asm_repair={"try": 1}) == 0


# ----------------------------------------------------------------------------- rule E: the first-step stop


@pytest.fixture(autouse=True)
def frozen(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from prove2me_agent.runtime.holes import extract as E

    monkeypatch.setattr(E, "now", lambda: LATER)
    yield


def world(
    tmp: Path, name: str = "v26", *, spent: float = 30, lane: str = "moderate_hard", shape: BT.Shape = "steps"
) -> BT.World:
    """The invented leaf (4 steps, the second riskiest; `shape`: with in-place gaps) at production values: the
    outline accepted after `spent` minutes, nothing tried."""
    w = BT.World.make(scaffold.load(cast(scaffold.ScaffoldName, name)), regime(lane), tmp / name, shape)
    w.spend(spent)
    return w


def fail(w: BT.World, i: int = STEP, outcome: str = "compile_error", minutes: float = 60, **rec: Any) -> Json:
    """Step i's try failed (`rec`: its record's other fields); the spec of its task's end."""
    r = ST.rows_of(w.m)[i]
    sp = w.attempt(i, "proved" if outcome == "proved" else "compile_error", minutes)
    a = w.led.attempts(str(r["key"]))[-1]
    if outcome != "proved":
        a.update(outcome=outcome, **rec)
        w.led.add_attempt(str(r["key"]), str(a["task"]), a)
    return sp


def _unnamed(x: Any) -> Any:
    """A decision or task without the scaffold's name (each arm's tasks carry their own)."""
    if isinstance(x, dict):
        return {k: _unnamed(v) for k, v in cast(Json, x).items() if k not in ("scaffold", "pins")}
    if isinstance(x, list):
        return [_unnamed(v) for v in cast(list[Any], x)]
    return x


def decide(w: BT.World, sp: Json) -> tuple[Json, list[Json]]:
    d, tasks = D.advance(cast(T.Spec, sp), w.led, 1, BT.record)
    assert d is not None
    return d, _unnamed(tasks)


def lines(w: BT.World) -> list[Json]:
    return [ln for ln in RL.lines(w.led, BT.TRIAL, BT.LEAF) if ln["rule"] == "first_step"]


def both(tmp: Path, make: Callable[[BT.World], Json]) -> dict[str, tuple[Json, list[Json], list[Json]]]:
    """The same leaf decided under v25 and v26: (decision, tasks, first-step lines) each."""
    out: dict[str, tuple[Json, list[Json], list[Json]]] = {}
    for name in ("v25", "v26"):
        w = world(tmp, name)
        d, tasks = decide(w, make(w))
        out[name] = (d, tasks, lines(w))
    return out


def test_a_plain_first_step_failure_ends_the_leaf(tmp_path: Path) -> None:
    """No second try, no A/B arm, no repair: v25 sends the step back once more (`almost_done`); v26 ends the leaf,
    and v25 logs that v26 would have."""
    got = both(tmp_path, lambda w: fail(w, r1_min=70))
    d25, t25, l25 = got["v25"]
    d26, t26, l26 = got["v26"]
    assert d25["next"] == "retry" and t25
    assert (d26["next"], d26["outcome"], d26["stopped"], t26) == ("done", "first_step_failed", "retry", [])
    assert [ln["outcome"] for ln in l25] == [
        {"rule1_would": "stop", "why": "first_step_failed", "applied": False, "next": "retry"}
    ]
    assert [ln["outcome"] for ln in l26] == [
        {"rule1_would": "stop", "why": "first_step_failed", "applied": True, "next": "done"}
    ]
    (ln,) = l26
    assert ln["inputs"] == {**ln["inputs"], "r1_min": 70, "model_min": 60.0, "falsity": None, "kind": "hole"}
    assert ln["inputs"]["decision"] == "retry" and ln["inputs"]["free_min"] == 60.0


def test_a_plain_failure_with_held_steps_is_never_rerouted_into_a_repair(tmp_path: Path) -> None:
    """With the riskiest step's siblings held behind it, v23's `repair_due` makes any failure a repair outline; the
    rule ends the leaf instead (the table's repair row, and any decision that would start new work)."""
    w = world(tmp_path)
    sp = fail(w, r1_min=70)
    lin = D.lineage(cast(T.Spec, sp), w.m)
    st = ST.statuses(w.led, lin, w.m)
    assert D.held_back(lin, w.m, st, "none") == {0, 2, 3}
    rep = D.repair_due(lin, w.m, st, "none", w.led, [STEP])
    assert rep is not None and rep["false"] == []
    d = D.first_step_rule(lin, w.m, st, w.led, {"next": "reskeleton", "holes": [STEP], "repair": rep})
    assert (d["next"], d["outcome"]) == ("done", "first_step_failed") and "repair" not in d
    starts: list[Json] = [
        {"next": "rest", "holes": []},
        {"next": "start", "holes": [0, 2]},
        {"next": "retry", "almost": True},
    ]
    for start in starts:
        assert D.first_step_rule(lin, w.m, st, w.led, start)["next"] == "done"
    idles: list[Json] = [{"next": "wait", "holes": []}, {"next": "done", "outcome": "holes_failed", "holes": [STEP]}]
    for idle in idles:
        assert D.first_step_rule(lin, w.m, st, w.led, idle) == idle


@pytest.mark.parametrize(
    ("rec", "falsity"),
    [
        (
            {"outcome": "refused", "failure": "sorry", "ends_hole": True, "said": "FALSE: n = 0 is a counterexample"},
            "said",
        ),
        ({"outcome": "disproved", "failure": "false"}, "checked"),
        (
            {"outcome": "refused", "failure": "claimed_false", "ends_hole": True, "claimed_false": {"claim": "x"}},
            "claimed",
        ),
    ],
)
def test_a_false_first_step_gets_one_plan_repair(tmp_path: Path, rec: Json, falsity: str) -> None:
    """Shown false, said false in its notes, or claimed false at its session's end, with 30 minutes free: v23's one
    plan repair with the step in `false` (p2m-000009 and p2m-000004 in the recording)."""
    got = both(tmp_path, lambda w: fail(w, r1_min=70, **rec))
    d25, t25, _ = got["v25"]
    d26, t26, (ln,) = got["v26"]
    assert d26 == d25 and d26["next"] == "reskeleton" and d26["repair"]["false"] == [STEP]
    assert [t["spec"]["v5"]["role"] for t in t26] == ["skeleton"] and t26 == t25
    assert (ln["outcome"]["rule1_would"], ln["outcome"]["why"], ln["inputs"]["falsity"]) == (
        "falsity_repair",
        falsity,
        falsity,
    )


def test_a_false_first_step_without_30_free_minutes_ends_the_leaf(tmp_path: Path) -> None:
    said: Json = {"outcome": "refused", "failure": "sorry", "ends_hole": True, "said": "FALSE: n = 0"}
    w = world(tmp_path, spent=70)  # 150 - 70 - 60: 20 minutes free
    d, tasks = decide(w, fail(w, r1_min=70, **said))
    assert (d["next"], d["outcome"], tasks) == ("done", "first_step_failed", [])
    assert lines(w)[0]["inputs"]["falsity"] == "said" and lines(w)[0]["inputs"]["free_min"] == 20.0


def test_the_falsity_repair_is_made_when_v23_would_write_a_new_outline(tmp_path: Path) -> None:
    """A false first step with no held sibling (the slots released every step at once): v23 writes a new outline
    from nothing; the rule makes it the one plan repair of the false step."""
    w = world(tmp_path)
    sp = cast(T.Spec, {**fail(w, outcome="disproved", failure="false", r1_min=70), "riskiest_released": {"free": 6}})
    lin = D.lineage(sp, w.m)
    st = ST.statuses(w.led, lin, w.m)
    d = D.first_step_rule(lin, w.m, st, w.led, {"next": "reskeleton", "holes": [STEP], "outcome": None})
    assert d["next"] == "reskeleton" and d["repair"] == {"depth": 1, "from_gen": 1, "holes": [STEP], "false": [STEP]}


@pytest.mark.parametrize(("r1", "guarded"), [(44, True), (45, False)])
def test_the_fair_try_guard(tmp_path: Path, r1: int, guarded: bool) -> None:
    """A first try whose round 1 had under 45 minutes gets v23's second try (the line says so)."""
    got = both(tmp_path, lambda w: fail(w, r1_min=r1))
    d25, t25, _ = got["v25"]
    d26, t26, (ln,) = got["v26"]
    assert (d26 == d25 and t26 == t25) is guarded
    assert ln["outcome"]["rule1_would"] == ("retry" if guarded else "stop")
    assert ln["outcome"]["why"] == ("fair_try" if guarded else "first_step_failed")


def test_the_fair_try_guard_reads_the_tasks_caps_when_the_try_kept_no_round_1(tmp_path: Path) -> None:
    w = world(tmp_path)
    sp = fail(w)  # a record without `r1_min` (made before v26): the ending task's own caps say
    d, _ = decide(w, {**sp, "caps": {**sp["caps"], "minutes": 40}})
    assert d["next"] == "retry" and lines(w)[0]["outcome"]["why"] == "fair_try"


@pytest.mark.parametrize(("minutes", "retried"), [(4.9, True), (5.0, False)])
def test_an_awake_ceiling_cut_under_5_minutes_is_a_free_retry(tmp_path: Path, minutes: float, retried: bool) -> None:
    w = world(tmp_path)
    sp = fail(w, minutes=minutes, outcome="refused", failure="sorry", ends_hole=True, r1_min=70)
    RL.write(w.led, cast(T.Spec, sp), "active_ceiling", hole="round1", inputs={"model_min": minutes}, outcome={})
    d, _ = decide(w, sp)
    assert (d["next"] != "done") is retried
    assert lines(w)[0]["outcome"]["why"] == ("ceiling" if retried else "first_step_failed")


def test_a_live_sibling_makes_the_rule_wait(tmp_path: Path) -> None:
    """Another task of the leaf runs (the slots released every step at once): nothing new starts and nothing is
    cancelled; the decision after it ends decides again."""
    w = world(tmp_path)
    sib = ST.hole_task_id(ST.skel_id(cast(T.Spec, w.spec), 1), 0)
    sp = {**fail(w, r1_min=70), "reserve": {"live": [{"id": sib, "cap_min": 60, "live_min": 5}], "reserved_min": 60}}
    d, tasks = decide(w, sp)
    assert (d["next"], tasks) == ("wait", []) and lines(w)[0]["outcome"]["why"] == "live"
    unknown = {k: v for k, v in sp.items() if k != "reserve"}  # the gateway could not be read
    assert decide(w, unknown)[0]["next"] == "wait"


def test_only_the_first_step_and_never_after_progress(tmp_path: Path) -> None:
    """A later step that fails after the first one was proved, and the first step's second try (after a fair-try
    guard), decide as v25 does, with no line."""

    def later(w: BT.World) -> Json:
        fail(w, outcome="proved", minutes=20)
        return fail(w, 0, r1_min=70)

    got = both(tmp_path / "later", later)
    assert got["v26"][:2] == got["v25"][:2] and got["v26"][2] == got["v25"][2] == []

    def second(w: BT.World) -> Json:
        fail(w, r1_min=40)
        r = ST.rows_of(w.m)[STEP]
        tid = ST.hole_task_id(ST.skel_id(cast(T.Spec, w.spec), 1), STEP, 2)
        rec = {"task": tid, "trial": BT.TRIAL, "leaf": BT.ALIAS, "gen": 1, "attempt": 2, "outcome": "compile_error"}
        w.led.add_attempt(str(r["key"]), tid, {**rec, "failure": "compile_error", "model_min": 15.0, "at": LATER})
        return {**w.spec, "task": tid, "v5": {"role": "hole", "task": tid, "gen": 1, "index": STEP, "key": r["key"]}}

    got = both(tmp_path / "second", second)
    assert got["v26"][:2] == got["v25"][:2] and got["v26"][2] == got["v25"][2] == []


def test_a_repair_outlines_own_steps_are_exempt(tmp_path: Path) -> None:
    """After the falsity repair, a step of the repair outline that fails with nothing proved decides as under v25:
    the rule holds for the leaf's first step only (p2m-000009's repair lost a step and still proved the leaf)."""
    said: Json = {"outcome": "refused", "failure": "sorry", "ends_hole": True, "said": "FALSE: n = 0", "r1_min": 70}
    out: dict[str, tuple[Json, list[Json], int]] = {}
    for name in ("v25", "v26"):
        w = world(tmp_path, name)
        d, _ = decide(w, fail(w, **said))
        assert d["repair"]["false"] == [STEP]
        m2 = {**BT.manifest(), "gen": 2, "task": f"{BT.TRIAL}-{BT.LEAF}-s2", "holes": BT.manifest()["holes"][2:]}
        m2.update(n=2, lemmas=2, spec={"repair_gens": 1, "repair_depth": 1})
        w.led.put_manifest(BT.TRIAL, BT.LEAF, 2, m2)
        w.m = m2
        r = ST.rows_of(m2)[0]
        tid = ST.hole_task_id(ST.skel_id(cast(T.Spec, w.spec), 2), 0)
        rec = {"task": tid, "trial": BT.TRIAL, "leaf": BT.ALIAS, "gen": 2, "attempt": 1, "outcome": "compile_error"}
        w.led.add_attempt(str(r["key"]), tid, {**rec, "failure": "compile_error", "model_min": 10.0, "at": LATER})
        sp = {**w.spec, "task": tid, "v5": {"role": "hole", "task": tid, "gen": 2, "index": 2, "key": r["key"]}}
        out[name] = (*decide(w, sp), len(lines(w)))
    assert out["v26"] == out["v25"] and out["v26"][2] == 1  # the first failure's line only


def _rest(w: BT.World, outcome: str, **rec: Any) -> Json:
    """The in-place task's try ended `outcome` (`rec`: its record's other fields); the spec of its end."""
    key = AS.rest_key(w.m)
    tid = f"{ST.skel_id(cast(T.Spec, w.spec), 1)}-rest"
    a: Json = {"task": tid, "trial": BT.TRIAL, "leaf": BT.ALIAS, "outcome": outcome, "model_min": 30.0, "at": LATER}
    w.led.add_attempt(key, tid, {**a, **rec})
    if outcome == "rest_done":
        w.led.put_proof(key, {"text": "p", "task": tid})
    return {**w.spec, "task": tid, "v5": {"role": "rest", "task": tid, "gen": 1, "key": key}}


def test_an_in_place_task_that_closed_its_gaps_is_progress(tmp_path: Path) -> None:
    """The first step failed, then the in-place task beside it closed its gaps (`rest_done`): the trial proved a
    step, so the leaf decides as under v25."""

    def closed(w: BT.World) -> Json:
        sp = fail(w, r1_min=70)
        _rest(w, "rest_done")
        return sp

    out = {}
    for name in ("v25", "v26"):
        w = world(tmp_path, name, shape="beside")
        out[name] = (*decide(w, closed(w)), lines(w))
    assert out["v26"][:2] == out["v25"][:2] and out["v26"][0]["next"] != "done" and out["v26"][2] == []


@pytest.mark.parametrize("said", ["FALSE: n = 0 makes the gap's claim 1 ≤ 0", None])
def test_an_in_place_first_step_said_false_gets_v23s_new_outline(tmp_path: Path, said: str | None) -> None:
    """The in-place task's notes say its step is false (v26 keeps their head in its try): v23's new outline, which
    reads them, stays; without the claim the leaf ends."""
    w = world(tmp_path, shape="in-place")
    rec: Json = {"failure": "compile_error", "r1_min": 70, **({"rest_said": said} if said else {})}
    lin = D.lineage(cast(T.Spec, _rest(w, "compile_error", **rec)), w.m)
    st = ST.statuses(w.led, lin, w.m)
    new_outline: Json = {"next": "reskeleton", "holes": [], "outcome": None}
    d = D.first_step_rule(lin, w.m, st, w.led, new_outline)
    (ln,) = lines(w)
    assert ln["inputs"]["kind"] == "rest"
    if said:
        assert d == new_outline and (ln["outcome"]["rule1_would"], ln["inputs"]["falsity"]) == (
            "falsity_repair",
            "said",
        )
    else:
        assert (d["next"], d["outcome"], ln["outcome"]["why"]) == ("done", "first_step_failed", "first_step_failed")
    retry: Json = {"next": "rest", "holes": [], "rest_attempt": 2}  # a falsity is no reason for one more in-place try
    assert D.first_step_rule(lin, w.m, st, w.led, retry)["next"] == "done"


def test_a_try_our_check_failed_is_no_first_step_failure(tmp_path: Path) -> None:
    """A try that ended on our check's or the infrastructure's failure is unscored (after its free retry too): the
    rule reads the model's first scored try, not that one."""
    got = both(
        tmp_path,
        lambda w: fail(w, outcome="check_error", failure="infra", unscored="check_error", free_retry=False, r1_min=70),
    )
    assert got["v26"][:2] == got["v25"][:2] and got["v26"][2] == []


def test_a_sibling_whose_end_is_recorded_is_not_waited_for(tmp_path: Path) -> None:
    """The reserve was listed before this task recorded its end; a sibling that ended meanwhile is still in it. Its
    try is in the ledger, so the rule does not wait on it (two siblings that end together never both wait)."""
    w = world(tmp_path)
    sib = ST.hole_task_id(ST.skel_id(cast(T.Spec, w.spec), 1), 0)
    sp = fail(w, r1_min=70)
    r0 = ST.rows_of(w.m)[0]
    rec = {"task": sib, "trial": BT.TRIAL, "leaf": BT.ALIAS, "gen": 1, "attempt": 1, "outcome": "compile_error"}
    w.led.add_attempt(
        str(r0["key"]), sib, {**rec, "failure": "compile_error", "model_min": 40.0, "at": "2000-01-01T02:00:00Z"}
    )
    sp = {**sp, "reserve": {"live": [{"id": sib, "cap_min": 60, "live_min": 40}], "reserved_min": 60}}
    d, _ = decide(w, sp)
    assert (d["next"], d["outcome"]) == ("done", "first_step_failed")


def test_only_the_batchs_first_step_gets_the_first_floor(tmp_path: Path) -> None:
    """With a case budget that funds two step tasks at once, the first is the leaf's first step (floor 60) and the
    second a later one (floor 30): the second keeps v25's cut, 40 minutes and its fix rounds."""
    rg = dataclasses.replace(regime(), case_cap_gpu_h=5.0)
    got = {}
    for name in ("v25", "v26"):
        w = BT.World.make(scaffold.load(cast(scaffold.ScaffoldName, name)), rg, tmp_path / name, "steps")
        w.spend(30)
        tasks = D.first_tasks(cast(T.Spec, w.spec), w.m, w.led, 1, BT.record, capacity={"free": 8, "queued": 0})
        assert len(tasks) == 4
        got[name] = [(f or {}).get("caps") for _t, f in w.fund(w.spec, tasks)][:2]
    assert got["v26"] == got["v25"] and got["v26"][1]["minutes"] == 40


@pytest.mark.parametrize("cls", ["easy", "moderate", None])
def test_easy_and_moderate_leaves_are_untouched(tmp_path: Path, cls: str | None) -> None:
    def other(w: BT.World) -> Json:
        w.spec = {k: v for k, v in w.spec.items() if k != "rubric_class"} | ({"rubric_class": cls} if cls else {})
        return fail(w, r1_min=70)

    got = both(tmp_path, other)
    assert got["v26"] == got["v25"] and got["v26"][2] == []


def test_the_shadow_log_leaves_v25s_decision_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """v25 with the log decides as v25 without it would, on each of the rule's cases."""
    import dataclasses

    plain = dataclasses.replace(scaffold.load("v25"), first_step_stop=None)
    cases: list[Json] = [
        {"r1_min": 70},
        {"r1_min": 40},
        {"r1_min": 70, "outcome": "disproved", "failure": "false"},
        {"r1_min": 70, "outcome": "refused", "failure": "sorry", "ends_hole": True, "said": "FALSE: x"},
    ]
    for k, rec in enumerate(cases):
        w = world(tmp_path / f"log{k}", "v25")
        logged = decide(w, fail(w, **rec))
        assert lines(w) and lines(w)[0]["outcome"]["applied"] is False
        w2 = world(tmp_path / f"plain{k}", "v25")
        sp = fail(w2, **rec)
        with monkeypatch.context() as mp:
            mp.setattr(ST, "scaffold_of", lambda _s: plain)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
            assert decide(w2, sp) == logged and lines(w2) == []


def test_the_leafs_stop_line_names_the_rule_and_counts_no_shadow_line(tmp_path: Path) -> None:
    w = world(tmp_path)
    fail(w, r1_min=70)
    shadow: Json = {"rule": "first_step", "outcome": {"applied": False}}
    assert RL.shadow(shadow) and not RL.shadow({**shadow, "outcome": {"applied": True}})
    assert RL.stop_why({"outcome": "first_step_failed"}) == "first_step_failed"
    assert RL.stop_why({"outcome": "first_outline_cap"}) == "first_outline_cap"


# ----------------------------------------------------------------------------- the first-outline stop


def _outline_run(w: BT.World, task: str, minutes: float, accepted: bool = False) -> None:
    rec = {"task": task, "gen": 1, "trial": BT.TRIAL, "leaf": BT.ALIAS, "outcome": "compile_error"}
    w.led.put_outline_run(BT.TRIAL, BT.LEAF, task, {**rec, "accepted": accepted, "model_min": minutes, "at": LATER})


def _no_outline(tmp: Path, name: str = "v26", lane: str = "moderate_hard") -> BT.World:
    """The invented leaf with no accepted outline yet."""
    sc = scaffold.load(cast(scaffold.ScaffoldName, name))
    led = Ledger(DirStore(tmp / name), BT.ENV)
    spec: Json = {**BT.first_outline(sc, regime(lane)), "reserve": {"live": [], "reserved_min": 0.0}}
    return BT.World(sc=sc, rg=regime(lane), spec=spec, led=led, m=BT.manifest())


@pytest.mark.parametrize(("minutes", "stops"), [(51.0, False), (59.9, False), (60.0, True), (95.0, True)])
def test_no_new_outline_after_60_minutes_without_one(tmp_path: Path, minutes: float, stops: bool) -> None:
    """A recorded leaf's first outline ended `compile_error` at 51 minutes, and the second, started then, was accepted
    at 108: the stop is read at an outline's end, from the minutes used so far."""
    w = _no_outline(tmp_path)
    assert w.led.manifests(BT.TRIAL, BT.LEAF) == []
    _outline_run(w, str(w.spec["task"]), minutes)
    got = D.first_outline_stop(cast(T.Spec, w.spec), w.led)
    assert (got is not None) is stops
    if got:
        assert got == {"outcome": "first_outline_cap", "end": "first_outline_cap", "used_min": minutes}


def test_the_outline_stop_is_v26s_and_for_moderate_hard_leaves_only(tmp_path: Path) -> None:
    for name, lane in (("v25", "moderate_hard"), ("v26", "default")):
        w = _no_outline(tmp_path / f"{name}-{lane}", name, lane)
        _outline_run(w, str(w.spec["task"]), 90)
        assert D.first_outline_stop(cast(T.Spec, w.spec), w.led) is None
    w = world(tmp_path / "accepted", spent=90)  # an accepted outline: the stop is the first outline's only
    assert D.first_outline_stop(cast(T.Spec, w.spec), w.led) is None


# ----------------------------------------------------------------------------- the sorry stop


def _facts(stop: bool) -> rounds.TaskFacts:
    return rounds.TaskFacts(
        role="hole", slug="ex", preamble="", offered_imports=False, repair=False, sorry_fix_stop=stop
    )


SORRY: Json = {"outcome": "refused", "refused_lines": {"sorry": [29]}, "false_exit": None}
V26 = scaffold.load("v26")
V26_SORRY_STOP = dataclasses.replace(V26, sorry_fix_stop=True)  # the stop's code path, turned on for its tests


def test_no_fix_round_after_a_round_that_left_only_sorry(tmp_path: Path) -> None:
    assert rounds.sorry_only(SORRY)
    assert not rounds.sorry_only({**SORRY, "refused_lines": {"sorry": [3], "axiom": [4]}})
    assert not rounds.sorry_only({**SORRY, "false_exit": {"verified": True}})
    assert not rounds.sorry_only({"outcome": "compile_error"})
    assert rounds.sorry_stop(tmp_path, SORRY, _facts(True), V26) and not rounds.sorry_stop(
        tmp_path, SORRY, _facts(False), V26
    )
    sc = V26_SORRY_STOP
    rp = rounds.round_plan(sc, Caps(steps=110, minutes=110, fix_rounds=1, fix_steps=20, fix_minutes=20), "hole")
    assert rounds.feedback(tmp_path, SORRY, 1, sc, rp, _facts(True), cast(Any, None)) is None


def test_v26_keeps_the_fix_round_after_a_round_that_left_only_sorry(tmp_path: Path) -> None:
    """v26 declares the sorry stop off: a moderate-hard step's round 1 that hit its cap with one `sorry` left gets
    its fix round, at production values (a recorded moderate-hard step was proved in that fix round)."""
    t = SimpleNamespace(lf={"slug": "ex"}, sc=V26, role="hole", spec={"rubric_class": "moderate-hard"})
    facts = runner.task_facts(cast(Any, t))
    assert facts.sorry_fix_stop is False and not rounds.sorry_stop(tmp_path, SORRY, facts, V26)
    rp = rounds.round_plan(V26, Caps(steps=110, minutes=110, fix_rounds=1, fix_steps=20, fix_minutes=20), "hole")
    assert rounds.feedback(tmp_path, SORRY, 1, V26, rp, facts, cast(Any, None)) is not None


def test_a_round_whose_notes_say_the_step_is_false_keeps_its_fix_round(tmp_path: Path) -> None:
    """p2m-000009's first step wrote `FALSE:` in round 1 and its fix round went on; a claim keeps the round."""
    (tmp_path / "NOTES.md").write_text("FALSE: the statement drops 0 < δ\n")
    assert not rounds.sorry_stop(tmp_path, SORRY, _facts(True), V26)
    (tmp_path / "NOTES.md").write_text("Tried induction; the base case needs a lemma.\n")
    assert rounds.sorry_stop(tmp_path, SORRY, _facts(True), V26)
    # a claim below a heading, as the claim watch reads it (`false_claim_notes: anywhere`), before it ends the session
    (tmp_path / "NOTES.md").write_text("# Step 2\n\nWorking notes.\n\nFALSE: n = 0 gives 1 ≤ 0, so the step fails\n")
    assert not rounds.sorry_stop(tmp_path, SORRY, _facts(True), V26)


def test_a_sorry_round_with_lean_errors_keeps_its_fix_round(tmp_path: Path) -> None:
    """A refused round is not built by our check, but its hole check builds the file with its gaps: Lean errors
    there are something a fix round fixes (the recorded failed first steps had up to 40)."""
    errs = {**SORRY, "holes": {"holes": [{"line": 29}], "errors": ["error: S.lean:47:8: Tactic `rewrite` failed"]}}
    assert not rounds.sorry_only(errs) and rounds.sorry_only({**SORRY, "holes": {"holes": [{"line": 29}]}})
    assert not rounds.sorry_stop(tmp_path, errs, _facts(True), V26)


@pytest.mark.parametrize(
    ("sc", "role", "cls", "stop"),
    [
        ("v26+stop", "hole", "moderate-hard", True),
        ("v26+stop", "rest", "moderate-hard", True),
        ("v26+stop", "outline", "moderate-hard", False),
        ("v26+stop", "hole", "moderate", False),
        ("v26+stop", "hole", "easy", False),
        ("v26", "hole", "moderate-hard", False),
        ("v26", "rest", "moderate-hard", False),
        ("v25", "hole", "moderate-hard", False),
    ],
)
def test_the_sorry_stop_when_on_is_for_a_moderate_hard_leafs_steps(sc: str, role: str, cls: str, stop: bool) -> None:
    t = SimpleNamespace(
        lf={"slug": "ex"},
        sc=V26_SORRY_STOP if sc == "v26+stop" else scaffold.load(cast(scaffold.ScaffoldName, sc)),
        role=role,
        spec={"rubric_class": cls},
    )
    assert runner.task_facts(cast(Any, t)).sorry_fix_stop is stop


# ----------------------------------------------------------------------------- posting


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "trial"
    shutil.copytree(FIXTURE / "root", root)
    return root


def _edit(path: Path, change: Callable[[Json], object]) -> None:
    doc: Json = json.loads(path.read_text())
    change(doc)
    path.write_text(json.dumps(doc, indent=1) + "\n")


def _opts(plan: Path, **kw: Any) -> PC.Options:
    base: Json = {"trial_file": None, "root": None, "allow_pii": False, "no_bundle": True, "show_spec": False}
    return PC.Options(plan=plan, dry_run=True, json_out=None, **{**base, **kw})


def _services() -> PC.Services:
    def no() -> Any:
        raise AssertionError("a dry run reaches no service")

    return PC.Services(queue=no, store=no, campaigns=no)


def test_v26_is_posted_alone(tmp_path: Path) -> None:
    root = _root(tmp_path)
    plan, settings = root / "plans" / "t35-mh.json", root / "trials" / "t35.json"
    _edit(plan, lambda d: d.update(scaffold="v26", pins={**d["pins"], "scaffold": "v26"}))
    _edit(settings, lambda d: d["lanes"]["moderate_hard"].update(scaffold="v26", pins={"scaffold": "v26"}))
    lines_: list[str] = []
    assert PC.run(_opts(plan, kind=release.CANARY_KIND), _services(), lines_.append) == 0
    adds = [x for x in lines_ if x.startswith("would add ")]
    assert len(adds) == 20 and all("  v26  " in x for x in adds)
    table = next(x for x in lines_ if x.startswith("budget table: scaffold v26"))
    assert "riskiest step      90    0     90   70  1 fix x 20 min" in table  # the plan's leaves are moderate-hard
    tasks = P.tasks(P.load(plan), root).tasks
    assert {t["spec"]["scaffold"] for t in tasks} == {"v26"}
    assert {t["spec"].get("rubric_class") for t in tasks} == {"moderate-hard"}


@pytest.mark.parametrize("main", ["v25", "v23"])
def test_v26_is_an_ab_arm(tmp_path: Path, main: str) -> None:
    root = _root(tmp_path)
    plan, settings = root / "plans" / "t35-mh.json", root / "trials" / "t35.json"
    ids = [str(b["leaves"][0]) for b in P.load(plan)["blocks"]]
    strata = {lid: ("failed-before" if k < 10 else "new") for k, lid in enumerate(ids)}
    _edit(plan, lambda d: d.update(scaffold=main, pins={**d["pins"], "scaffold": main}))
    _edit(plan, lambda d: d.update(ab={"scaffold": "v26", "seed": "ab-1", "strata": strata}))
    _edit(settings, lambda d: d["lanes"]["moderate_hard"].update(scaffold=main, pins={"scaffold": main}))
    _edit(settings, lambda d: d["lanes"]["moderate_hard"].update(ab={"scaffold": "v26"}))
    assert A.unapproved(P.load(plan), settings) is None
    out = P.tasks(P.load(plan), root).tasks
    arms = [t["spec"]["ab"] for t in out]
    for stratum in ("failed-before", "new"):
        mine = [a for a in arms if a["stratum"] == stratum]
        assert len(mine) == 10 and sum(a["arm"] == "ab" for a in mine) == 5
    for t in out:
        sp, a = t["spec"], t["spec"]["ab"]
        assert sp["scaffold"] == sp["pins"]["scaffold"] == ("v26" if a["arm"] == "ab" else main)
        assert sp["caps"]["minutes"] == 110 and sp["case_cap"]["gpu_h"] == 2.5
    lines_: list[str] = []
    assert PC.run(_opts(plan, kind=release.CANARY_KIND), _services(), lines_.append) == 0
    tables = [x.splitlines()[0] for x in lines_ if x.startswith("budget table: ")]
    assert tables == [f"budget table: scaffold {main}", "budget table: scaffold v26"]
