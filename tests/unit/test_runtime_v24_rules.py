# SPDX-License-Identifier: Apache-2.0
"""v24's leaf rules on small invented ledgers: the stop-loss (a failed first step, a second try from an empty file, an
outline written again from nothing; each with its stop line), the tighter extension, the sibling reserve, the step
order, the first and repair outlines' caps and the follow-up tasks' order at the trial's band. v23 declares each one
off; its replays stay as they were (tests/regression)."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.runtime import rounds, scaffold, steps
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.post import plan as P
from prove2me_agent.runtime.spec import Caps
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
LEAF = "p2m-abc123"
TRIAL = "t9"
SKEL1 = f"{TRIAL}-{LEAF}-s1"
SIGS = ("(n m : ℕ) : n + 0 + m = m + n", "(n : ℕ) : 0 + n = n", "(n : ℕ) : n * 1 = n")
OUTLINE = (
    "import Mathlib\n\ntheorem s1 (n : ℕ) : n + 0 = n := by\n  sorry\n\n"
    "-- riskiest\ntheorem s2 (n : ℕ) : 0 + n = n := by\n  sorry\n\n"
    "theorem s3 (n : ℕ) : n * 1 = n := by\n  sorry\n\n"
    "theorem solution (n : ℕ) : n + 0 = 0 + n := by\n  rw [s1, s2]\n"
)
CAPS: Json = {"steps": 90, "minutes": 60, "fix_rounds": 2, "fix_steps": 40, "fix_minutes": 20}
# the production values a moderate-hard trial runs with (examples/settings.json: the plan and the lane's 2.5 GPU-h)
PROD_CAPS: Json = {"steps": 110, "minutes": 110, "fix_rounds": 1, "fix_steps": 20, "fix_minutes": 20}
PROD_CAP: Json = {"gpu_h": 2.5}


def spec_(role: str = "skeleton", gen: int = 1, task: str = SKEL1, sc: str = "v24", **kw: Any) -> ModelRun:
    v5: Json = {"role": role, "gen": gen, "task": task, **kw.pop("v5", {})}
    return cast(
        ModelRun,
        {
            "v": 2,
            "scaffold": sc,
            "trial": TRIAL,
            "leaf": "N01",
            "leaf_id": LEAF,
            "group": "g1",
            "theorem": "Ex.thm",
            "selection": "sel1",
            "order": 9004,
            "band": 9000,
            "task": task,
            "date": "2000-01-01",
            "caps": dict(CAPS),
            "v5": v5,
            **kw,
        },
    )


def row(i: int, gen: int = 1) -> Json:
    key = f"{gen:x}{i:x}" + "a" * 14
    hl: Json = {"hole": {"drop": [], "sig": SIGS[i], "sig_key": f"sig{i}", "key": key}, "extra_defs": {}}
    return {
        "index": i,
        "kind": "lemma",
        "status": "open",
        "key": key,
        "sig": SIGS[i],
        "goal": f"⊢ {SIGS[i]}",
        "block": f"B0{i + 1}",
        "line": 3 + 4 * i,
        "leaf": hl,
    }


def manifest(led: Ledger, gen: int = 1, n: int = 3) -> Json:
    rows = [row(i, gen) for i in range(n)]
    m: Json = {
        "v": 1,
        "trial": TRIAL,
        "leaf": LEAF,
        "task": f"{TRIAL}-{LEAF}-s{gen}",
        "gen": gen,
        "env": "env",
        "slug": "ex",
        "outline": OUTLINE,
        "base": "import Mathlib\n",
        "holes": rows,
        "n": n,
        "lemmas": n,
        "inplace": 0,
        "at": "2000-01-01T00:00:00Z",
        "spec": {},
    }
    led.put_manifest(TRIAL, LEAF, gen, m)
    return m


def hole_id(i: int, att: int = 1, gen: int = 1) -> str:
    return ST.hole_task_id(f"{TRIAL}-{LEAF}-s{gen}", i, att)


def prove(led: Ledger, i: int, model_min: float = 30.0, trial: str = TRIAL) -> None:
    key, task = row(i)["key"], hole_id(i)
    led.put_proof(key, {"text": "p", "task": task})
    rec: Json = {"task": task, "trial": trial, "leaf": "N01", "gen": 1, "outcome": "proved", "model_min": model_min}
    led.add_attempt(key, task, rec)


def fail(led: Ledger, i: int, file: bool = False) -> None:
    key, task = row(i)["key"], hole_id(i)
    rec: Json = {"task": task, "trial": TRIAL, "leaf": "N01", "gen": 1, "attempt": 1, "model_min": 30.0}
    rec.update(outcome="compile_error", failure="compile_error", at="2000-01-01T00:30:00Z")
    if file:
        rec["last_text"] = "theorem s : True := by\n  sorry\n"
    led.add_attempt(key, task, rec)


def record(
    spec: Json, tid: str, title: str, order: int, role: ST.SpecRole, *, gen: int | None = None, **kw: Any
) -> Json:
    return {"id": tid, "title": title, "order": order, "role": role, "spec": spec, "labels": {"trial": spec["trial"]}}


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return Ledger(DirStore(tmp_path / "bucket"), "env")


@pytest.fixture(autouse=True)
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(f"2000-01-01T02:{m:02d}:00Z" for m in range(1, 60))
    monkeypatch.setattr(E, "now", lambda: next(clock))


def live(*ids: str) -> Json:
    return {"live": [{"id": i, "cap_min": 60} for i in ids], "reserved_min": 60.0 * len(ids)}


# ----------------------------------------------------------------------------- the declaration


def test_v24_turns_its_leaf_rules_on_and_v23_off() -> None:
    v23, v24 = scaffold.load("v23"), scaffold.load("v24")
    assert (v23.stop_loss, v23.depth_first, v23.sibling_reserve_min, v23.step_order) == (False, False, 0, "outline")
    assert (v24.stop_loss, v24.depth_first, v24.sibling_reserve_min, v24.step_order) == (True, True, 20, "shortest")
    assert v23.outline_cap is None and v24.outline_cap == scaffold.OutlineCap(
        first_min=45, fix_rounds=1, fix_min=15, repair_min=20
    )
    assert v23.extension is not None and (v23.extension.riskiest_min, v23.extension.max_left) == (0, None)
    assert v24.extension == scaffold.Extension(total_gpu_h=3.0, proved_frac=0.5, riskiest_min=15, max_left=2)


# ----------------------------------------------------------------------------- the stop-loss


def test_a_failed_first_step_without_a_file_ends_the_leaf(led: Ledger) -> None:
    manifest(led)
    fail(led, 1)
    d, tasks = D.advance(spec_(reserve=live()), led, 9004, record)
    assert d is not None and (d["next"], d["outcome"], d["stopped"]) == ("done", "first_step_failed", "retry")
    assert tasks == [] and RL.stop_why(d) == "first_step_failed"
    d23, tasks23 = D.advance(spec_(sc="v23", reserve=live()), led, 9004, record)
    assert d23 is not None and d23["next"] in ("retry", "reskeleton") and tasks23  # v23: a second try


def test_a_failed_step_with_a_file_is_continued(led: Ledger) -> None:
    manifest(led)
    fail(led, 1, file=True)
    d, tasks = D.advance(spec_(reserve=live()), led, 9004, record)
    assert d is not None and d["next"] == "retry" and d["ab"]["1"]["arm"] == "B"
    (t,) = tasks
    assert t["id"] == hole_id(1, 2) and t["spec"]["v5"]["seed_last"] is True and t["order"] == 9000


def test_after_progress_a_step_without_a_file_is_cut_not_retried_blank(led: Ledger) -> None:
    manifest(led)
    prove(led, 0)
    fail(led, 1)
    d, tasks = D.advance(spec_(reserve=live()), led, 9004, record)
    assert d is not None and d["next"] == "reskeleton" and d["repair"]["split"] == [1]  # arm A: a seeded re-cut
    assert [t["id"] for t in tasks] == [f"{TRIAL}-{LEAF}-s2"]


def test_a_blank_retry_waits_for_its_siblings_then_ends_the_leaf(led: Ledger) -> None:
    manifest(led)
    prove(led, 0)
    fail(led, 1)
    d = D.stop_loss(spec_(reserve=live()), led, {"next": "retry", "holes": [1], "ab": {"1": {"arm": "blank"}}})
    assert (d["next"], d["outcome"], d["unseeded"]) == ("done", "unseeded_retry", [1])
    d = D.stop_loss(
        spec_(reserve=live(hole_id(2))), led, {"next": "retry", "holes": [1], "ab": {"1": {"arm": "blank"}}}
    )
    assert (d["next"], d["holes"]) == ("wait", [])
    d = D.stop_loss(spec_(), led, {"next": "retry", "holes": [1], "ab": {"1": {"arm": "blank"}}})
    assert d["next"] == "wait"  # no reserve view: nothing is cancelled on a guess
    both = {"next": "retry", "holes": [1, 2], "ab": {"1": {"arm": "blank"}, "2": {"arm": "B"}}}
    assert D.stop_loss(spec_(reserve=live()), led, both)["holes"] == [2]
    d = {"next": "retry", "holes": [1], "ab": {"1": {"arm": "blank"}}}
    assert D.stop_loss(spec_(sc="v23"), led, d) is d


def test_no_outline_is_written_again_from_nothing(led: Ledger) -> None:
    manifest(led)
    prove(led, 0)
    fresh = D.stop_loss(spec_(), led, {"next": "reskeleton", "holes": [1]})
    assert (fresh["next"], fresh["outcome"]) == ("done", "unseeded_outline")
    rep = {"next": "reskeleton", "holes": [1], "repair": {"depth": 1, "from_gen": 1, "holes": [1], "false": []}}
    assert D.stop_loss(spec_(), led, rep) is rep  # a repair starts from the outline
    assert D.refused_outline_stop(spec_()) == {"outcome": "unseeded_outline", "end": "unseeded_outline"}
    assert D.refused_outline_stop(spec_(sc="v23")) is None


def test_a_repair_before_any_progress_is_the_first_steps_end(led: Ledger) -> None:
    manifest(led)
    rep = {"next": "reskeleton", "holes": [1], "repair": {"depth": 1, "from_gen": 1, "holes": [1], "false": []}}
    assert D.stop_loss(spec_(), led, rep)["outcome"] == "first_step_failed"
    prove(led, 0, trial="t8")  # an earlier trial's proof is no progress of this trial
    assert not D.trial_progress(spec_(), led)


def test_a_refused_outline_ends_the_leaf_with_its_stop_line(led: Ledger, tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "solution.lean").write_text("theorem solution : True := by\n  sorry\n")
    st: Json = {"final": {"outcome": "compile_error", "scored": True}, "rounds": [{"model_min": 30.0}]}

    def no(*a: Any, **k: Any) -> Any:
        raise AssertionError("not here")

    w = PA.World(
        led=led,
        queue=None,
        record=record,
        ops=E.Ops(build=no, verify=no, check=no, skeleton=no, try_build=no),
        extract=no,
        capacity=lambda sp: None,
        release="abc",
        safe_text=lambda x, n: str(x)[:n],
        log=lambda s: None,
        sleep=lambda s: None,
    )
    out = PA.after_run(spec_(), {"slug": "ex"}, raw, st, w)
    assert (out["next"], out["end"]) == ("done", "unseeded_outline") and out.get("created") in (None, [])
    (line,) = [x for x in RL.lines(led, TRIAL, LEAF) if x["rule"] == "leaf_stop"]
    assert line["outcome"] == {"why": "unseeded_outline"}


# ----------------------------------------------------------------------------- the extension


def test_the_extension_needs_real_progress(led: Ledger) -> None:
    m = manifest(led, n=3)
    prove(led, 1, model_min=6.0)  # the riskiest step, in 6 minutes
    assert B.extension(spec_(case_cap={"gpu_h": 2.0}), led, LEAF) is None  # v24: not 15 minutes
    assert (B.extension(spec_(sc="v23", case_cap={"gpu_h": 2.5}), led, LEAF) or {})["why"] == "riskiest_proved"
    prove(led, 0)
    ext = B.extension(spec_(case_cap={"gpu_h": 2.0}), led, LEAF)
    assert ext is not None and ext["why"] == "last_step" and ext["min"] == 60.0  # 3.0 - 2.0 GPU-h
    sp = spec_(case_cap={"gpu_h": 2.0})
    assert B.proof_min(sp, led, row(1)["key"]) == 6.0 and B.proof_min(sp, led, row(2)["key"]) == 0
    assert m["n"] == 3


def test_half_proved_counts_only_with_few_steps_left(led: Ledger) -> None:
    rows = [{**row(i % 3), "index": i, "key": f"{i:02x}" + "c" * 14} for i in range(6)]
    m = manifest(led, n=3)
    m.update(holes=rows, n=6, lemmas=6, outline="import Mathlib\n")  # no riskiest mark
    led.put_manifest(TRIAL, LEAF, 2, {**m, "gen": 2, "task": f"{TRIAL}-{LEAF}-s2"})
    for i in range(3):
        k = str(rows[i]["key"])
        led.put_proof(k, {"text": "p", "task": "x"})
        led.add_attempt(k, "x", {"task": "x", "trial": TRIAL, "outcome": "proved", "model_min": 20.0})
    assert B.extension(spec_(case_cap={"gpu_h": 2.0}), led, LEAF) is None  # 3 of 6 proved, 3 left: more than 2
    assert (B.extension(spec_(sc="v23", case_cap={"gpu_h": 2.5}), led, LEAF) or {})["why"] == "proved_frac"


# ----------------------------------------------------------------------------- the sibling reserve, the order


def test_a_step_is_funded_past_its_box_only_from_what_its_siblings_leave(led: Ledger) -> None:
    manifest(led, n=3)
    sp = spec_(case_cap={"gpu_h": 2.0}, reserve=live())
    hole = record(
        dict(spec_("hole", task=hole_id(1), v5={"index": 1, "key": row(1)["key"]})), hole_id(1), "t", 4, "hole"
    )
    assert B.untried(sp, led, LEAF, []) == {"0", "1", "2"}
    assert B.untried(sp, led, LEAF, [hole_id(0)]) == {"1", "2"}
    led.add_attempt(row(2)["key"], "x", {"task": "x", "trial": TRIAL, "outcome": "timeout", "model_min": 90.0})
    out, rec = B.allot(sp, [hole], led, LEAF, lambda s: None)
    # 120 - 90 spent = 30 free; two siblings would keep 40: the box (60 min, cut to the 30 free) still runs
    assert rec == [{"task": hole_id(1), "min": 30, "kept_min": 20.0}] and out[0]["spec"]["caps"]["minutes"] <= 30
    v23 = spec_(sc="v23", case_cap={"gpu_h": 2.0}, reserve=live())
    _, rec23 = B.allot(v23, [{**hole, "spec": {**hole["spec"], "scaffold": "v23"}}], led, LEAF, lambda s: None)
    assert "kept_min" not in rec23[0]
    assert B.sibling_keep(sp, {"spec": {"v5": {"role": "skeleton"}}}, {"0"}) == 0.0


def test_the_box_runs_whole_and_the_fix_rounds_wait_for_the_siblings(led: Ledger) -> None:
    manifest(led, n=3)
    sp = spec_(case_cap={"gpu_h": 2.0}, reserve=live())
    hs = [
        record(dict(spec_("hole", task=hole_id(i), v5={"index": i, "key": row(i)["key"]})), hole_id(i), "t", 4, "hole")
        for i in range(3)
    ]
    out, rec = B.allot(sp, hs, led, LEAF, lambda s: None)
    # 120 free: the first keeps 2 x 20 for its siblings (80 of its 100), the second's box runs whole (the 40 left),
    # the third waits for the budget
    assert rec[0] == {"task": hole_id(0), "min": 80, "kept_min": 40.0}
    assert rec[1] == {"task": hole_id(1), "min": 40, "kept_min": 20.0} and rec[2] == {
        "task": hole_id(2),
        "deferred": True,
    }
    assert [o["spec"]["caps"]["minutes"] for o in out] == [80, 40]  # no room for fix rounds: round 1 alone (`clamp`)


def test_steps_start_riskiest_first_then_shortest(led: Ledger) -> None:
    m = manifest(led, n=3)
    rows = TK.step_rows(spec_(), m, ST.rows_of(m))
    assert [r["index"] for r in rows] == [1, 2, 0]  # s2 is the riskiest; then n * 1 = n, n + 0 = n by length
    assert [r["index"] for r in TK.step_rows(spec_(sc="v23"), m, ST.rows_of(m))] == [0, 1, 2]


def test_a_leafs_follow_ups_are_claimed_at_its_trials_band(led: Ledger) -> None:
    m = manifest(led)
    assert TK.child_order(spec_(), 9004) == 9000 and TK.child_order(spec_(sc="v23"), 9004) == 9004
    assert TK.child_order(cast(ModelRun, {**spec_(), "band": None}), 9004) == 9004  # no band: the parent's order
    tasks = TK.next_tasks(spec_(), m, {"next": "start", "holes": [0, 2]}, led, 9004, record)
    assert [t["order"] for t in tasks] == [9000, 9000] and [t["id"] for t in tasks] == [hole_id(2), hole_id(0)]
    rs = TK.reskeleton_task(spec_(), m, {"next": "reskeleton", "holes": [1]}, led, 9004, record)
    assert rs["order"] == 9000
    (retry,) = TK.skeleton_retry(spec_(), 9004, "why", record)
    assert retry["order"] == 9000 and retry["spec"]["caps"]["minutes"] == 45


# ----------------------------------------------------------------------------- the outline caps


def test_a_repair_outline_gets_twenty_minutes(led: Ledger) -> None:
    m = manifest(led)
    rep = {"next": "reskeleton", "holes": [1], "repair": {"depth": 1, "from_gen": 1, "holes": [1], "false": []}}
    t = TK.reskeleton_task(spec_(), m, rep, led, 9004, record)
    assert t["spec"]["caps"]["minutes"] == 20 and t["spec"]["caps"]["fix_rounds"] == 1
    assert t["spec"]["caps"]["fix_minutes"] == 15 and t["spec"]["leaf_caps"] == CAPS
    t23 = TK.reskeleton_task(spec_(sc="v23"), m, rep, led, 9004, record)
    assert t23["spec"]["caps"] == CAPS and "leaf_caps" not in t23["spec"]


def test_the_first_outline_is_posted_with_its_own_caps() -> None:
    plan: Json = {"trial": "t35", "scaffold": "v23", "minutes": 90, "fix_rounds": 2, "fix_minutes": 20, "blocks": []}
    plan["pins"] = {"statement_index": "627eb1723e31"}
    blk = P.block_settings(
        plan, P.plan_settings(plan), 0, {"group": "open", "selection": "2000-01-05-t35", "leaves": ["N01"]}
    )
    ps = dataclasses.replace(P.plan_settings(plan), sc=scaffold.load("v24"))  # v24 is not posted until it is built
    lf: Json = {"id": "N01", "group": "g", "theorem_name": "Foo.bar"}
    spec = P.leaf_spec(ps, blk, lf, "p2m-35ed0b", "t35-p2m-35ed0b-s1", allow_pii=False, isolate=False)
    assert spec["caps"] == {**blk.caps, "minutes": 45, "fix_rounds": 1, "fix_minutes": 15}
    assert spec["leaf_caps"] == blk.caps
    v23 = P.leaf_spec(P.plan_settings(plan), blk, lf, "p2m-35ed0b", "t35-p2m-35ed0b-s1", allow_pii=False, isolate=False)
    assert v23["caps"] == blk.caps and "leaf_caps" not in v23


# ----------------------------------------------------------------------------- at the production values


def spent(led: Ledger, minutes: float) -> None:
    """The first outline's own run: `minutes` of the leaf's budget."""
    rec: Json = {"task": SKEL1, "gen": 1, "trial": TRIAL, "leaf": "N01", "outcome": "outline", "accepted": True}
    led.put_outline_run(TRIAL, LEAF, SKEL1, {**rec, "model_min": minutes, "at": "2000-01-01T00:20:00Z"})


def test_at_production_values_the_riskiest_steps_round_1_is_cut_to_the_box(led: Ledger) -> None:
    """v24's known regression, at the caps and case cap a trial runs (110 min, 2.5 GPU-h): with 130 minutes free, the
    sibling reserve funds the riskiest step at round 1's cap (110), the reserve's cut keeps 3 x 20 of them for fix
    rounds, so round 1 gets 50, the box's own size; the continuation that replaced those rounds gets at most 45, so 15
    funded minutes never run. v23 funds the same step 130 minutes, round 1 70 (tests/unit/test_runtime_budget_table.py
    holds the invariants this breaks)."""
    manifest(led, n=3)
    spent(led, 20.0)
    hole: Json = dict(spec_("hole", task=hole_id(1), v5={"index": 1, "key": row(1)["key"]}, caps=dict(PROD_CAPS)))
    for sc, funded, r1 in (("v24", 110, 50), ("v23", 130, 70)):
        sp = spec_(sc=sc, case_cap=PROD_CAP, reserve=live(), caps=dict(PROD_CAPS))
        t = record({**hole, "scaffold": sc}, hole_id(1), "t", 4, "hole")
        out, rec = B.allot(sp, [t], led, LEAF, lambda s: None)
        assert rec[0]["min"] == funded and out[0]["spec"]["caps"]["minutes"] == r1, sc
    caps = Caps(**{**PROD_CAPS, "minutes": 50})
    rp = rounds.funded_plan(scaffold.load("v24"), caps, "hole", 110)
    assert rp.continuation and rp.fix_rounds == 1  # the 3 fix rounds the cut kept minutes for never run
    funded = cast(ModelRun, {**hole, "caps": {**PROD_CAPS, "minutes": 50}, "reserve_min": 110})
    cont = steps.continuation_caps(B.full_cap_min(funded), 50, 110, 50, 15)
    assert cont is not None and cont.minutes == 45 and 50 + cont.minutes == 95  # of 110 funded
    assert caps.minutes == steps.BOX_MIN  # the box is round 1's wall cap: its extension can never act


def test_at_production_values_the_extension_is_half_v23s(led: Ledger) -> None:
    manifest(led, n=3)
    prove(led, 1, model_min=20.0)  # the riskiest step, by a task of 20 minutes
    ext = B.extension(spec_(case_cap=PROD_CAP), led, LEAF)
    assert ext is not None and (ext["why"], ext["min"]) == ("riskiest_proved", 30.0)  # 3.0 - 2.5 GPU-h
    ext23 = B.extension(spec_(sc="v23", case_cap=PROD_CAP), led, LEAF)
    assert ext23 is not None and ext23["min"] == 60.0  # 3.5 - 2.5 GPU-h
