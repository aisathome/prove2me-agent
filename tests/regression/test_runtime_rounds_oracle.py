# SPDX-License-Identifier: Apache-2.0
"""The recorded rounds under each running scaffold (tests/runtime_rounds_oracle.py): every round's verdict and fix
message is what it was when the expected digests were made."""

from __future__ import annotations

from pathlib import Path

import pytest
import runtime_replay as RR
import runtime_rounds_oracle as O

from prove2me_agent.runtime import scaffold


def test_the_expected_digests_are_the_running_scaffolds() -> None:
    assert sorted(O.expected()["scaffolds"]) == sorted(scaffold.SCAFFOLDS)


@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_each_round_is_decided_as_before(tmp_path: Path, name: str) -> None:
    want = O.expected()["scaffolds"][name]
    got = O.digests(O.decided(RR.load(RR.ROUNDS), tmp_path, name))
    moved = sorted(k for k in want if got.get(k) != want[k])
    assert set(got) == set(want) and not moved, f"{len(moved)} of {name}'s rounds moved: {moved[:5]}"
