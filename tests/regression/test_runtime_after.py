# SPDX-License-Identifier: Apache-2.0
"""What followed each recorded task, decided again from the test corpus: the research runtime's v22 decisions and
the package's own recorded moderate-hard runs.

Each case is a recorded outline, hole, in-place or assembly task (tests/runtime_after_corpus.py): the package's holes
end the task again from its files, the ledger as it was, the gateway's live tasks and the recorded pre-check answer,
with an assembly's Lean answered from the run's own answers in order. The ledger objects it writes and the tasks it
creates must be what the run left. Git holds the summaries, `tests/expected/runtime-after-v22.json` (the v22 part)
and `tests/expected/runtime-after-runs.json` (the runs part: each case recorded under a running scaffold, under that
scaffold; the cases of retired ones are the oracle's only). The oracle below (each running scaffold's decisions, the
budget and the recorded proofs) decides the cases of both parts.

The v22 part is in the corpus from corpus-v5 on and the runs part from corpus-v6; with an older locked corpus these
tests skip and say so.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
import runtime_after_corpus as RAC
import runtime_scaffold_oracle as OR

from prove2me_agent.runtime import scaffold

# each scaffold after v22 and the scaffold its budget is compared with (its committed delta report)
LATER = (("v27", "v28"), ("v28", "v29"))


@pytest.fixture(scope="module")
def doc() -> RAC.Json:
    """The v22 part: research's v22 decisions."""
    return RAC.load()


@pytest.fixture(scope="module")
def runs() -> RAC.Json:
    """The runs part: the package's recorded moderate-hard tasks, each under the scaffold it ran."""
    return RAC.load_runs()


@pytest.fixture(scope="module")
def every(doc: RAC.Json, runs: RAC.Json) -> RAC.Json:
    """Both parts' cases, which the oracle decides."""
    return RAC.combined(doc, runs)


@pytest.fixture(scope="module")
def decisions(every: RAC.Json, tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], dict[str, RAC.Json]]:
    """Each case of both parts decided under a scaffold, once per scaffold for the module."""
    done: dict[str, dict[str, RAC.Json]] = {}

    def get(name: str) -> dict[str, RAC.Json]:
        if name not in done:
            done[name] = OR.decided(every, tmp_path_factory.mktemp(name), name)
        return done[name]

    return get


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


def test_every_recorded_run_is_decided_as_it_ran(runs: RAC.Json, tmp_path: Path) -> None:
    """Each recorded task of the package's own moderate-hard runs whose scaffold still runs, decided again under that
    scaffold, writes the ledger objects and creates the tasks the run left (the gateway's task list)."""
    ran = RAC.running(runs)
    res = RAC.results(ran, tmp_path)
    got = RAC.summary(ran, res)
    if got != RAC.expected(RAC.RUNS_SUMMARY):
        pytest.fail(RAC.explain(res) + f"\nsummary: {got}\nexpected: {RAC.expected(RAC.RUNS_SUMMARY)}")
    assert {str(c["role"]) for c in ran["cases"]} == {"skeleton", "hole", "rest", "asm"}
    retired = sorted(
        {str(c["spec"]["scaffold"]) for c in runs["cases"]} - {str(c["spec"]["scaffold"]) for c in ran["cases"]}
    )
    assert retired == ["v23", "v24"]  # decided by the oracle, under each running scaffold


def test_the_runs_summary_says_every_case_is_decided_as_it_ran() -> None:
    """The runs part's summary alone (it runs without the corpus): every case of a running scaffold as it ran."""
    want = RAC.expected(RAC.RUNS_SUMMARY)
    assert want["scaffold"] == RAC.RECORDED and want["same_as_research"] == want["counts"]["cases"]
    assert sum(want["counts"]["scaffolds"].values()) == want["counts"]["cases"]
    assert set(want["counts"]["scaffolds"]) <= set(RAC.SAME_AS)


# ----------------------------------------------------------------------------- the later scaffolds (the oracle)


def test_the_expected_digests_are_the_running_scaffolds() -> None:
    assert sorted(OR.expected()["scaffolds"]) == sorted(scaffold.SCAFFOLDS)


@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_each_running_scaffold_decides_every_recorded_task_as_before(
    decisions: Callable[[str], dict[str, RAC.Json]], name: str
) -> None:
    """Under each running scaffold, each case's ledger writes, created tasks (their orders and specs) and cancels are
    what they were when the digests were made (tests/expected/runtime-after-decisions.json)."""
    got = OR.digests(decisions(name))
    want = OR.expected()["scaffolds"][name]
    moved = sorted(k for k in want if got.get(k) != want[k])
    assert set(got) == set(want) and not moved, f"{name} decides {len(moved)} cases otherwise: {moved[:5]}"


def test_v28_decides_as_v27_where_no_token_count_is_recorded(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]]
) -> None:
    """v28 is v27 with its caps counted in completion tokens (`budget_unit`). The corpus's recorded rounds carry no
    token count (the rounds record one from a later release on), so v28 reads each recorded round, attempt and run at
    the anchor (a model minute is a budget-minute) and decides as v27, record for record, but for what v28 adds to its
    records (`without_v28`): tokens, a rule line's budget-minutes, the awake ceiling's backstop (8 -> 4) and the
    spend of an in-place task that proved its leaf. The pre-check answers do carry their completion tokens: a case
    whose end writes such a pre-check run counts its tokens, and only there may the leaf's spend, and with it the
    reserve and the caps a task gets, move (the committed budget report lists them; `proof_losses` and `new_stops`
    hold the recorded proofs)."""
    v27, v28 = decisions("v27"), decisions("v28")
    assert not [k for k, v in v28.items() if "error" in v]
    assert OR.v28_unexplained(v27, v28) == []
    counted = {k: OR.precheck_tokens(v) for k, v in v28.items() if OR.precheck_tokens(v)}
    assert counted  # the corpus's pre-check answers report their tokens
    for recs in counted.values():
        assert all(0 < int(r["metered_tokens"]) < 10**6 for r in recs)
    moved = sorted(k for k in counted if OR.without_v28(v28[k]) != OR.without_v28(v27[k]))
    for k in moved:  # where the leaf's spend moved: the tasks made are v27's, their minutes from the reserve
        a, b = OR.without_v28(v27[k]), OR.without_v28(v28[k])
        assert [t["id"] for t in a["tasks"]] == [t["id"] for t in b["tasks"]]
        assert a["cancelled"] == b["cancelled"]
    rests = [
        cast(RAC.Json, w["rec"])
        for v in v28.values()
        if "error" not in v
        for w in v["writes"]
        if "/attempts/" in str(w["key"])
        and str(cast(RAC.Json, w["rec"]).get("task") or "").endswith("-rest")
        and cast(RAC.Json, w["rec"]).get("outcome") in ("proved", "disproved")
    ]
    assert rests and all(isinstance(r.get("model_min"), float) for r in rests)  # the proving task's spend is kept


# ----------------------------------------------------------------------------- the budget and the recorded proofs


@pytest.mark.parametrize(("base", "name"), LATER)
def test_the_budget_delta_is_the_committed_report(
    decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    """Every recorded task a later scaffold funds otherwise than the scaffold before it is in the committed report:
    a budget change is a reviewed diff (`python tests/runtime_scaffold_oracle.py budget <from> <to>` makes it)."""
    got = OR.budget_report(base, name, decisions(base), decisions(name))
    want = OR.budget_file(base, name).read_text(encoding="utf-8")
    assert got == want, f"the {base} -> {name} budget moved; read the diff and commit the report again"


@pytest.mark.parametrize(("base", "name"), LATER)
def test_no_recorded_proof_is_funded_short(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    """A recorded proving task, created again under a later scaffold, gets at least the minutes and the rounds its
    proof used."""
    assert not OR.proof_losses(every, base, decisions(base))  # the scaffold compared with funds them all
    lost = OR.proof_losses(every, name, decisions(name), decisions(base))
    assert not lost, "\n".join(lost)


@pytest.mark.parametrize(("base", "name"), LATER)
def test_no_new_stop_ends_a_recorded_proved_leaf(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    stops = OR.new_stops(every, decisions(base), decisions(name))
    assert not stops, "\n".join(stops)
