# SPDX-License-Identifier: Apache-2.0
"""What followed each recorded task, decided again from the test corpus: the research runtime's v22 decisions.

Each case is a recorded outline, hole, in-place or assembly task (tests/runtime_after_corpus.py): the package's holes
end the task again from its files, the ledger as it was, the gateway's live tasks and the recorded pre-check answer,
with an assembly's Lean answered from the run's own answers in order. The ledger objects it writes and the tasks it
creates must be what the run left. Git holds the summary, `tests/expected/runtime-after-v22.json`.

The part is in the corpus from corpus-v5 on; with an older locked corpus these tests skip and say so.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import runtime_after_corpus as RAC
import runtime_scaffold_oracle as OR


@pytest.fixture(scope="module")
def doc() -> RAC.Json:
    return RAC.load()


def test_every_recorded_task_is_decided_as_research_v22_decided_it(doc: RAC.Json, tmp_path: Path) -> None:
    res = RAC.results(doc, tmp_path)
    got = RAC.summary(doc, res)
    if got != RAC.expected():
        pytest.fail(RAC.explain(res) + f"\nsummary: {got}\nexpected: {RAC.expected()}")


def test_the_cases_cover_each_role(doc: RAC.Json) -> None:
    assert {str(c["role"]) for c in doc["cases"]} == {"skeleton", "hole", "rest", "asm"}


def test_the_summary_says_every_case_is_research_v22s() -> None:
    """The summary alone (it runs without the corpus)."""
    want = RAC.expected()
    assert want["scaffold"] == "v22" and want["same_as_research"] == want["counts"]["cases"]
    assert sum(want["counts"]["roles"].values()) == want["counts"]["cases"]


# ----------------------------------------------------------------------------- the later scaffolds (the oracle)


def test_v23_decides_every_recorded_task_as_before(doc: RAC.Json, tmp_path: Path) -> None:
    """Under v23, each case's ledger writes, created tasks (their orders and specs) and cancels are what they were
    when v23 was the newest scaffold (tests/expected/runtime-after-v23.json)."""
    got = OR.digests(OR.decided(doc, tmp_path, "v23"))
    want = OR.expected_v23()
    assert want["scaffold"] == "v23"
    moved = sorted(k for k in want["cases"] if got.get(k) != want["cases"][k])
    assert set(got) == set(want["cases"]) and not moved, f"v23 decides {len(moved)} cases otherwise: {moved[:5]}"


def test_v24_decides_every_recorded_task_as_v23_does(doc: RAC.Json, tmp_path: Path) -> None:
    """Under v24, each case decides as under v23 but where a v24 rule explains the difference
    (`runtime_scaffold_oracle.differences`): the fields v24 adds to its records, a follow-up's order at its trial's
    band, the budget's caps and funding order, the stop-loss's stops and arm B for arm A. The recorded tasks carry no
    resume: their leaves predate it."""
    v23, v24 = OR.decided(doc, tmp_path, "v23"), OR.decided(doc, tmp_path / "v24", "v24")
    off = OR.unexplained(doc, v23, v24)
    assert not off, f"v24 decides {len(off)} cases otherwise: {sorted(off.items())[:3]}"
    assert not [k for k, v in v24.items() if "error" in v]
    moved = [k for k in v23 if OR.without_v24(v24[k]) != OR.without_v24(v23[k])]
    stops = [k for k in moved if OR._v24_stop(v24[k])]  # pyright: ignore[reportPrivateUsage] - the oracle's own test
    assert moved and stops  # v24's rules do decide otherwise: the order, the budget, the stops
