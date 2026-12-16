# SPDX-License-Identifier: Apache-2.0
"""The runtime's messages, replayed from the test corpus: byte-identical to the research runtime's for scaffold v22.

The corpus holds 100 recorded tasks (outlines, holes and in-place tasks) with the 148 follow-up messages their
sessions got, and 54 perturbed inputs for the branches those tasks never reached, each with the text research v22
rendered (tests/runtime_corpus.py). Git holds the summary, `tests/expected/runtime-v22.json`: per case set the counts,
how many messages are research's byte for byte, and a sha256 of the package's messages. A difference fails with the
messages that differ and a diff. The words themselves are reviewed in the snapshots (tests/snapshots/).
"""

from __future__ import annotations

import pytest
import runtime_corpus as RC

from prove2me_agent.runtime import prompts, templates


@pytest.fixture(scope="module")
def doc() -> RC.Json:
    return RC.load()


@pytest.mark.parametrize("which", RC.SETS)
def test_messages_match_the_summary(doc: RC.Json, which: str) -> None:
    want = RC.expected()
    msgs = RC.rendered(doc, which)
    got = (RC.counts(doc, which), sum(t == r for _, t, r in msgs), RC.digest(msgs))
    if got != (want["counts"][which], want["same_as_research"][which], want["digests"][which]):
        pytest.fail(RC.explain(doc, which, want))


def test_the_corpus_covers_every_role_and_message_kind(doc: RC.Json) -> None:
    rec = doc["recorded"]
    assert {c["leaf"]["task"]["role"] for c in rec} == set(prompts.ROLES)
    kinds = {kind for which in RC.SETS for _, kind, _, _ in RC.items(doc, which)}
    assert kinds == set(templates.MESSAGE_KINDS) - templates.OPTIONAL_KINDS  # v24 adds the stray nudge
    assert doc["scaffold"] == RC.expected()["scaffold"] == "v22"


def test_the_summary_says_every_message_is_research_v22s() -> None:
    """The summary alone (it runs without the corpus): every message of both sets is research's."""
    want = RC.expected()
    rec, per = want["counts"]["recorded"], want["counts"]["perturbed"]
    assert rec["messages"] == rec["tasks"] + rec["followups"] == 248
    assert rec["tasks"] == sum(rec[r] for r in RC.ROLE_ORDER if r in rec)
    assert per["messages"] == per["prompts"] + per["fixes"] + per["nudges"] == 54
    assert want["same_as_research"] == {"recorded": 248, "perturbed": 54}
    assert set(want["digests"]) == set(RC.SETS)
