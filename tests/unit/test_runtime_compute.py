# SPDX-License-Identifier: Apache-2.0
"""A case cap and a trial's compute in the unit the scaffold counts (`runtime/compute.py`): completion tokens for a
scaffold with a budget unit, GPU-h as before for one without."""

from __future__ import annotations

import pytest

from prove2me_agent.runtime import compute as C
from prove2me_agent.runtime import scaffold


@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_every_scaffold_with_a_budget_unit_gets_the_token_wording(name: scaffold.ScaffoldName) -> None:
    u = scaffold.load(name).budget_unit
    note = C.token_note(name, 2.0)
    if u is None:  # a minute scaffold: the wording as it was
        assert note == "" and C.cap_text(name, 2.0) == "2.0 GPU-h" and C.leaf_cap(name, 2.0).tokens() is None
        assert "completion tokens" not in C.leaf_text(C.leaf_cap(name, 2.0))
    else:
        assert note == f" ({round(2.0 * 60 * u.tokens_per_min):,} completion tokens under {name})"
        assert "completion tokens" in C.leaf_text(C.leaf_cap(name, 2.0))


def test_v28_reads_the_lane_caps_in_tokens_with_the_extension_and_the_time_backstop() -> None:
    c = C.leaf_cap("v28", 2.0)
    assert (c.tokens(), c.tokens(c.most_gpu_h), c.time_h(c.gpu_h), c.time_h(c.most_gpu_h)) == (
        360_000,
        630_000,
        4.0,
        7.0,
    )
    assert C.cap_text("v28", 2.0) == "2.0 GPU-h (360,000 completion tokens under v28)"
    assert C.leaf_text(c) == (
        "case cap 2.0 GPU-h read as 360,000 completion tokens (630,000 with the extension to 3.5 GPU-h); time "
        "backstop 4.0 GPU-h of model time (7.0 with the extension)"
    )
    assert C.leaf_cap("v28", 2.5).tokens() == 450_000 and C.leaf_cap("v28", 1.5).tokens() == 270_000


def test_minute_scaffolds_keep_their_gpu_h_wording() -> None:
    assert C.cap_text("v22", 1.5) == "1.5 GPU-h" and C.token_note("v27", 2.5) == ""
    assert C.leaf_text(C.leaf_cap("v22", 1.5)) == "case cap 1.5 GPU-h of model time"
    assert C.leaf_text(C.leaf_cap("v27", 2.0)) == "case cap 2.0 GPU-h of model time (3.5 with the extension)"
    # a scaffold this runtime does not run, or a cap that is not a number: no token note
    assert C.cap_text("v99", 2.0) == "2.0 GPU-h" and C.token_note("v28", None) == "" and C.token_note(None, 2.0) == ""


def test_a_token_trials_compute_is_in_tokens_against_the_bench_budget() -> None:
    out = C.lines([C.Part(label="default lane", leaves=10, caps=(C.leaf_cap("v28", 2.0),))])
    assert out[1] == (
        "- total, 10 leaves: about 3,600,000 completion tokens expected (every leaf at its case cap), at most "
        "6,300,000 completion tokens (every leaf at its extension; a round may end a step past its token cap); model "
        "time at most 70.0 GPU-h (the time backstop)"
    )
    assert out[2] == (
        "- the bench budget, 2,700,000 completion tokens (15 GPU-h at 3,000 a model-minute): 1.33x expected, 2.33x "
        "at most (above it)"
    )
    small = C.lines([C.Part(label="bench", leaves=6, caps=(C.leaf_cap("v28", 2.0),))])
    assert small[-1].endswith("(within it as expected, above it at most)")
    assert C.lines([C.Part(label="bench", leaves=1, caps=(C.leaf_cap("v28", 2.0),))])[-1].endswith("(within it)")


def test_a_minute_trials_compute_stays_in_gpu_h() -> None:
    out = C.lines([C.Part(label="default lane", leaves=10, caps=(C.leaf_cap("v22", 2.0),))])
    assert out == [
        "- default lane: 10 leaves on v22, case cap 2.0 GPU-h of model time",
        (
            "- total, 10 leaves: about 20.0 GPU-h expected (every leaf at its case cap), at most 20.0 GPU-h "
            "(every leaf at its extension)"
        ),
        (
            "- the bench budget, 15 GPU-h (2,700,000 completion tokens at 3,000 a model-minute): 1.33x expected, 1.33x "
            "at most (above it)"
        ),
    ]


def test_a_mixed_trial_counts_minute_leaves_at_the_bench_rate_and_an_ab_leaf_at_its_dearer_arm() -> None:
    parts = [
        C.Part(label="calibration leaf", leaves=1, caps=(C.leaf_cap("v22", 1.5),)),
        C.Part(label="moderate-hard leaves", leaves=2, caps=(C.leaf_cap("v28", 2.5),)),
        C.Part(label="default lane", leaves=2, caps=(C.leaf_cap("v22", 2.0), C.leaf_cap("v27", 2.0))),
        C.Part(label="empty", leaves=0, caps=(C.leaf_cap("v28", 2.0),)),
        C.Part(label="uncapped", leaves=1, caps=()),
    ]
    t = C.totals(parts)
    # 270,000 for the v22 leaf, 2 x 450,000, the A/B's 2 x 360,000 at v22/v27's 2.0 GPU-h (v27's 3.5 at most)
    assert (t.tokens, t.leaves, t.uncapped) == (True, 5, 1)
    assert t.expected == 270_000 + 900_000 + 720_000
    assert t.most == 270_000 + 2 * 630_000 + 2 * 630_000
    assert t.time_h == 1.5 + 2 * 7.0 + 2 * 3.5
    out = C.lines(parts)
    assert "empty" not in "\n".join(out)
    assert "- uncapped: 1 leaf, no case cap (not in the totals)" in out
    assert out[2].startswith("- default lane: 2 leaves split between v22 and v27 (A/B): v22: case cap 2.0 GPU-h")
    assert "a minute-capped leaf's GPU-h counted at 3,000 tokens a model-minute" in out[-2]
    assert out[-1].endswith("(1 leaf with no case cap not counted: no bound)")
    assert C.lines([]) == ["- no leaves"]


def test_a_plans_parts_come_from_its_tasks() -> None:
    def task(group: str, sc: str, cap: object) -> dict[str, object]:
        return {"spec": {"group": group, "scaffold": sc, "case_cap": cap}}

    parts = C.plan_parts(
        [
            task("calibration", "v22", {"gpu_h": 1.5, "from_gen": 1}),
            task("open", "v28", {"gpu_h": 2.0, "from_gen": 1}),
            task("open", "v28", {"gpu_h": 2.0, "from_gen": 1}),
            task("open", "v28", {"outlines": 3}),
            task("open", "v28", None),
        ]
    )
    # a probe gets no extension
    probe = C.plan_parts([{"spec": {"group": "probe", "scaffold": "v28", "case_cap": {"gpu_h": 2.0}, "probe": True}}])
    assert probe[0].caps[0].ext_gpu_h is None and C.leaf_cap("v28", 2.0).ext_gpu_h == 3.5
    assert [(p.label, p.leaves, [c.scaffold for c in p.caps]) for p in parts] == [
        ("calibration", 1, ["v22"]),
        ("open", 2, ["v28"]),
        ("open", 2, []),
    ]
