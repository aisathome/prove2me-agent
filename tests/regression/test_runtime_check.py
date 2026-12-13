# SPDX-License-Identifier: Apache-2.0
"""The check, replayed from the test corpus: the research runtime's verdicts for scaffold v22 on its recorded rounds.

Each case is a recorded outline, hole or in-place task (tests/runtime_check_corpus.py): the package judges every round
again from the round's model files, with Lean answered from the run's own recorded answers in order. Its verdicts and
the files its last round keeps (the check files, the outline's extraction, pre-pass, plausible and gate records, the
manifest, salvage) must be what the run recorded. Git holds the summary, `tests/expected/runtime-check-v22.json`.

The part is in the corpus from corpus-v4 on; with an older locked corpus these tests skip and say so.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import runtime_check_corpus as RCC


@pytest.fixture(scope="module")
def doc() -> RCC.Json:
    return RCC.load()


def test_every_recorded_round_is_judged_as_research_v22_judged_it(doc: RCC.Json, tmp_path: Path) -> None:
    res = RCC.results(doc, tmp_path)
    want = RCC.expected()
    got = RCC.summary(doc, res)
    if got != want:
        pytest.fail(RCC.explain(doc, res) + f"\nsummary: {got}\nexpected: {want}")


def test_the_cases_cover_each_role_and_the_check_outcomes(doc: RCC.Json) -> None:
    roles = {str(c["role"]) for c in doc["cases"]}
    assert roles == {"skeleton", "hole", "rest"}
    outcomes = set(RCC.expected()["counts"]["outcomes"])
    assert {"proved", "outline", "refused", "compile_error", "rest_done", "disproved"} <= outcomes


def test_the_summary_says_every_case_is_research_v22s() -> None:
    """The summary alone (it runs without the corpus)."""
    want = RCC.expected()
    assert want["scaffold"] == "v22" and want["same_as_research"] == want["counts"]["cases"]
    assert want["counts"]["rounds"] == sum(want["counts"]["outcomes"].values())
