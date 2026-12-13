# SPDX-License-Identifier: Apache-2.0
"""The runtime's sessions and rounds, replayed from the test corpus: call for call as the research runtime's v22.

Every recorded model task's session (its watches' polls and answers, the segments' ends, the texts the harness sent)
and every round's verdict, fix message and the task's final adjustments (tests/runtime_replay.py). Git holds the counts
(`tests/expected/runtime-replay-v22.json`); the traces are in the corpus from v4.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import runtime_replay as RR


@pytest.fixture(scope="module")
def sessions() -> RR.Json:
    return RR.load(RR.SESSIONS)


@pytest.fixture(scope="module")
def rounds_doc() -> RR.Json:
    return RR.load(RR.ROUNDS)


def test_sessions_match_the_summary(sessions: RR.Json) -> None:
    assert sessions["scaffold"] == "v22"
    assert RR.session_counts(sessions) == RR.expected()["sessions"]


def test_every_session_replays_call_for_call(sessions: RR.Json, tmp_path: Path) -> None:
    failed: list[str] = []
    for c in sessions["cases"]:
        try:
            RR.replay_session(c, tmp_path / str(c["case"]))
        except RR.Mismatch as e:
            failed.append(str(e))
    assert not failed, f"{len(failed)} of {len(sessions['cases'])} sessions differ:\n" + "\n".join(failed[:5])


def test_rounds_match_the_summary(rounds_doc: RR.Json) -> None:
    assert rounds_doc["scaffold"] == "v22"
    assert RR.rounds_counts(rounds_doc) == RR.expected()["rounds"]


def test_every_round_has_researchs_verdict_and_fix_message(rounds_doc: RR.Json, tmp_path: Path) -> None:
    failed: list[str] = []
    for c in rounds_doc["cases"]:
        rnd: Any
        for rnd in c["rounds"]:
            try:
                RR.replay_round(c, rnd, tmp_path / str(c["case"]))
            except RR.Mismatch as e:
                failed.append(str(e))
        try:
            RR.replay_final(c)
        except RR.Mismatch as e:
            failed.append(str(e))
    assert not failed, f"{len(failed)} differ:\n" + "\n".join(failed[:5])


def test_the_summary_covers_every_role_and_firing() -> None:
    """The summary alone (it runs without the corpus)."""
    want = RR.expected()
    s, r = want["sessions"], want["rounds"]
    assert set(s["tasks"]) == {"outline", "hole", "rest"}
    assert sum(s["tasks"].values()) == r["tasks"] == 100
    assert {"outline_green", "first_edit", "context_drop", "no_progress"} <= set(s["fires"])
    assert r["rounds"] == r["fix_messages"] + r["stops"]
