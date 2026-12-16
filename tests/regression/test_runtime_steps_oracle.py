# SPDX-License-Identifier: Apache-2.0
"""v24's step execution on the recorded rounds (tests/runtime_steps_oracle.py): v23's verdicts and fix messages stay
as they were (a digest per round, made before the step execution was written), and v24's differ only where it means
to: the verdict adds the step records, and a hole or in-place task gets the continuation (or no further round) in
place of the fix rounds. Outline tasks' rounds are v23's."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import runtime_replay as RR
import runtime_steps_oracle as O

from prove2me_agent.runtime import rounds, steps

STEP_KEYS = {"step_budget", "box", "stray_nudge"}  # what v24's verdict adds


@pytest.fixture(scope="module")
def decided(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, RR.Json]]:
    doc = RR.load(RR.ROUNDS)
    tmp = tmp_path_factory.mktemp("steps-oracle")
    return {name: O.decided(doc, Path(tmp), name) for name in ("v23", "v24")}


def test_v23s_rounds_are_as_before(decided: dict[str, dict[str, RR.Json]]) -> None:
    want = O.expected_v23()
    assert want["scaffold"] == "v23"
    got = O.digests(decided["v23"])
    moved = sorted(k for k in want["rounds"] if got.get(k) != want["rounds"][k])
    assert set(got) == set(want["rounds"]) and not moved, f"{len(moved)} of v23's rounds moved: {moved[:5]}"
    assert not any(STEP_KEYS & set(v["verdict"]) for v in decided["v23"].values())


def test_v24_differs_only_where_the_step_execution_means_to(decided: dict[str, dict[str, RR.Json]]) -> None:
    v23, v24 = decided["v23"], decided["v24"]
    assert set(v23) == set(v24)
    continued = 0
    for k, a in v23.items():
        b = v24[k]
        vb: dict[str, Any] = dict(b["verdict"])
        if "outcome" in vb:  # a verdict (not a pause): v24 adds its step records
            assert "step_budget" in vb, k
        assert {x: y for x, y in vb.items() if x not in STEP_KEYS} == a["verdict"], k
        if not b["continuation"]:  # an outline task, or a task with no fix rounds: v23's message
            assert b["fix"] == a["fix"], k
            continue
        if b["fix"] is None:
            continue
        assert b["round"] == 1 and b["fix"]["kind"] == "fix", k
        assert "continues from this file, in this session" in b["fix"]["text"], k
        continued += 1
    assert continued > 0  # the corpus holds rounds that end with a compiling file and `sorry`s left


def test_v24s_continuations_are_the_compiling_files_with_sorry_left(decided: dict[str, dict[str, RR.Json]]) -> None:
    doc = RR.load(RR.ROUNDS)
    for c in doc["cases"]:
        for rnd in c["rounds"]:
            k = f"{c['case']} round {rnd['round']}"
            b = decided["v24"][k]
            if not b["continuation"]:
                continue
            rec = rnd["feedback"]["record"]
            due = rnd["round"] == 1 and rec["outcome"] in rounds.FIXABLE and steps.continuation_due(rec)
            assert (b["fix"] is not None) == due, k
