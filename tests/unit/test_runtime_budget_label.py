# SPDX-License-Identifier: Apache-2.0
"""A model task's public `budget_tokens` label (runtime/budget_label.py): its funded cap in completion tokens under a
token scaffold, written when the task is created and again after the leaf's reserve cuts its caps; none for a minute
scaffold, a submit or an assembly; within the gateway's label limits."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

import gateway_fake as F
import research_v22 as RV
from test_runtime_v24_rules import led as led  # the fixture
from test_runtime_v24_rules import manifest, spec_

from prove2me_agent.runtime import budget_label as BL
from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import meter, scaffold
from prove2me_agent.runtime import submit as SB
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import Ledger

Json = dict[str, Any]
CAPS: Json = {"steps": 80, "minutes": 60, "fix_rounds": 1, "fix_steps": 30, "fix_minutes": 20}
GW = "https://gateway.invalid"
LABELS_MAX = 16  # the gateway's MaxTaskLabels
LABEL_MAX = 200  # the gateway's MaxTaskLabelValue


def spec(sc: str = "v28", role: str = "hole", **caps: int) -> Json:
    return {"v": 2, "scaffold": sc, "caps": {**CAPS, **caps}, "v5": {"role": role}}


def token_scaffolds() -> list[str]:
    return [n for n in scaffold.SCAFFOLDS if scaffold.load(n).budget_unit is not None]


# ----------------------------------------------------------------------------- the value


def test_a_hole_task_gets_round_1_and_its_fix_rounds_in_tokens() -> None:
    sc = scaffold.load("v28")
    assert sc.fix_while_falling_extra == 2 and sc.budget_unit is not None and sc.budget_unit.tokens_per_min == 3000
    # round 1 60 + (1 fix round + 2 while the errors fall) x 20 = 120 budget-minutes x 3,000
    assert BL.value(spec()) == "360000"
    assert BL.value(spec(fix_rounds=0)) == "180000"  # no fix round: no extra ones either


def test_a_funded_task_counts_the_whole_fix_rounds_its_reserve_holds() -> None:
    # 90 funded minutes: round 1's 60 and one fix round of 20 (a second would not fit whole), not 90
    assert BL.value({**spec(), "reserve_min": 90}) == str(80 * 3000)
    # the reserve's cut (`clamp`): round 1 cut to what is left after the fix rounds, all of them kept
    cut = B.clamp(cast(Any, spec()), 100.0, 15.0)
    assert cut["caps"]["minutes"] == 40 and cut["reserve_min"] == 100
    assert BL.value(cut) == str(100 * 3000)
    # a cut too small for the fix rounds: round 1 alone
    small = B.clamp(cast(Any, spec()), 50.0, 15.0)
    assert small["caps"]["fix_rounds"] == 0 and BL.value(small) == str(50 * 3000)


def test_an_outline_counts_its_step_precheck() -> None:
    pre = scaffold.load("v28").step_precheck.timeout_s / 60
    assert pre == 10
    # round 1 60 + its fix round 20 (no extra rounds for an outline) + the pre-check's 10
    assert BL.value(spec(role="skeleton")) == str(90 * 3000)
    assert BL.value(spec(role="skeleton", fix_rounds=0)) == str(70 * 3000)


def test_minute_scaffolds_and_tasks_without_a_model_get_none() -> None:
    for name in scaffold.SCAFFOLDS:
        sc = scaffold.load(name)
        got = BL.value(spec(name))
        if sc.budget_unit is None:
            assert got is None, name
        else:  # every token scaffold, later ones too, through the helpers
            assert got == str(meter.tokens_of(sc.budget_unit, B.full_cap_min(cast(Any, spec(name))))), name
    assert BL.value(spec("v22")) is None and BL.value(spec("v27")) is None
    assert BL.value(spec(role="asm")) is None
    assert BL.value({"role": "submit", "scaffold": "v28"}) is None
    assert BL.value(spec("v99")) is None  # a scaffold this package does not know
    assert BL.value({**spec(), "caps": {"steps": 1}}) is None
    assert BL.value(spec(minutes=0, fix_rounds=0)) is None


def test_the_label_is_a_decimal_string() -> None:
    for name in token_scaffolds():
        for role in ("skeleton", "hole", "rest"):
            v = BL.value(spec(name, role))
            assert isinstance(v, str) and v.isdecimal() and int(v) > 0 and len(v) <= LABEL_MAX


# ----------------------------------------------------------------------------- the records


def full_spec(sc: str = "v28") -> Json:
    """A spec with every field a label is made of."""
    return {
        **spec_(sc=sc),
        "lane": "moderate-hard",
        "rubric_class": "moderate-hard",
        "rubric": "0123456789ab",
        "selection_label": True,
        "bundle": "sha256-" + "ab" * 32,
    }


def test_the_gateway_record_carries_it_for_a_token_scaffold_only() -> None:
    sp = full_spec()
    rec = G.task_record(sp, "t9-x-s1", "outline", 1, "skeleton", gen=1)
    assert rec["labels"][BL.LABEL] == BL.value(sp)
    assert isinstance(rec["labels"][BL.LABEL], str)
    old = G.task_record(full_spec("v27"), "t9-x-s1", "outline", 1, "skeleton", gen=1)
    assert BL.LABEL not in old["labels"]
    asm = G.task_record({**sp, "v5": {"role": "asm", "gen": 1}}, "t9-x-s1-asm", "asm", 1, "asm", gen=1)
    assert BL.LABEL not in asm["labels"]


def test_a_submit_task_gets_none(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "solution.lean").write_text(RV.SOL)
    (raw / "explanation.md").write_text("By rfl.")
    sp = {**RV.load("submit_records")["spec"], "scaffold": "v28"}
    assert BL.LABEL not in SB.task_record(sp, raw, raw)["labels"]


def test_the_largest_task_stays_within_the_gateways_labels(led: Ledger) -> None:
    """Every task an outline's decision creates, with every label a spec can carry (the outline's hole states
    too), stays at or under the gateway's 16 labels with the budget label, each value at most 200 bytes."""
    m = manifest(led)
    sp = cast(Any, full_spec())
    decisions: list[Json] = [
        {"next": "start", "holes": [0, 1, 2]},
        {"next": "rest", "rest_attempt": 1},
        {"next": "assemble"},
        {"next": "asm_repair", "asm_repair": {"try": 1, "from": "x", "n": 1}},
    ]
    tasks = [t for d in decisions for t in TK.next_tasks(sp, m, d, led, 9004, G.task_record)]
    model = [t for t in tasks if t["role"] != "assembly"]
    assert model and all(t["labels"].get(BL.LABEL) for t in model)
    assert all(BL.LABEL not in t["labels"] for t in tasks if t["role"] == "assembly")
    most = max(len(t["labels"]) for t in tasks)
    assert most <= LABELS_MAX
    assert most == 14  # a hole task: the spec's 10, outline, hole, hole_states and budget_tokens
    assert all(len(v.encode()) <= LABEL_MAX for t in tasks for v in t["labels"].values())


def test_a_label_is_left_out_rather_than_pass_the_gateways_limit() -> None:
    full = {f"l{i}": "x" for i in range(LABELS_MAX)}
    t = BL.with_label({"spec": spec(), "labels": full})
    assert t["labels"] == full
    one_short = {f"l{i}": "x" for i in range(LABELS_MAX - 1)}
    assert BL.with_label({"spec": spec(), "labels": one_short})["labels"][BL.LABEL] == "360000"


def test_the_reserve_cut_sets_the_label_again(led: Ledger) -> None:
    m = manifest(led)
    w: Any = type("W", (), {"led": led, "log": staticmethod(print)})()
    sp: Any = {**full_spec(), "case_cap": {"gpu_h": 1.0}, "reserve": {"live": [], "reserved_min": 0.0}}
    (t,) = TK.next_tasks(sp, m, {"next": "start", "holes": [0]}, led, 9004, G.task_record)
    full = B.full_cap_min(t["spec"])
    assert t["labels"][BL.LABEL] == str(round(full * 3000))  # created uncut: round 1 and all its fix rounds
    assert full > 60
    (cut,), frec = PA.fund(w, sp, "ok", [t])
    assert frec is not None and frec["allotted"][0]["min"] == 60
    assert cut["spec"]["reserve_min"] == 60
    assert cut["labels"][BL.LABEL] == str(60 * 3000) == BL.value(cut["spec"])
    assert {k: v for k, v in cut["labels"].items() if k != BL.LABEL} == {
        k: v for k, v in t["labels"].items() if k != BL.LABEL
    }
    # no case budget: the task as created, its label the uncut cap
    off: Any = {k: v for k, v in sp.items() if k not in ("case_cap", "reserve")}
    assert PA.fund(w, off, "off", [t]) == ([t], None)
    assert ST.obj(t["labels"])[BL.LABEL] == str(round(full * 3000))


# ----------------------------------------------------------------------------- a task posted before the label


@pytest.fixture
def queue(tmp_path: Path) -> tuple[G.Queue, F.FakeGateway]:
    fake = F.FakeGateway()
    key = tmp_path / "queue.key"
    key.write_text("test-key\n")
    q = G.Queue(GW, key, "prove2me")
    q._open = fake.open  # pyright: ignore[reportAttributeAccessIssue]
    return q, fake


def test_a_task_created_before_the_label_is_found_again(queue: tuple[G.Queue, F.FakeGateway]) -> None:
    q, fake = queue
    rec = G.task_record(full_spec(), "t90-a", "outline", 1, "skeleton", gen=1)
    assert BL.LABEL in rec["labels"]
    fake.answers["/tasks"] = [(409, {"error": "task t90-a exists with other content"})]
    code, _ = q.create(rec)
    assert code == 201
    sent = [c[2] for c in fake.calls]
    assert BL.LABEL in sent[0]["labels"] and BL.LABEL not in sent[1]["labels"]
    assert sent[1]["labels"] == {k: v for k, v in rec["labels"].items() if k != BL.LABEL}
    forms = G.legacy_forms(rec)
    assert forms and all(BL.LABEL not in f["labels"] for f in forms)
    assert len(forms) == len(G.legacy_forms({**rec, "labels": forms[0]["labels"]})) + 1


def test_a_busy_gateway_during_the_older_form_is_not_a_conflict(queue: tuple[G.Queue, F.FakeGateway]) -> None:
    q, fake = queue
    rec = G.task_record(full_spec(), "t90-a", "outline", 1, "skeleton", gen=1)
    for busy in (429, 503):
        fake.answers["/tasks"] = [(409, {"error": "task t90-a exists with other content"}), (busy, {"error": "busy"})]
        code, _ = q.create(rec)
        assert code == busy  # the caller tries again later instead of taking the 409 as final
