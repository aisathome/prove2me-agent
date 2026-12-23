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

# A scaffold written against the root is no pair's later half. One running scaffold is unpaired, with its reason; a new
# scaffold is paired with its base and is listed nowhere.
UNPAIRED = {
    "v27": "v22 with the features of four retired scaffolds and its own: each retired pair was replayed when it ran "
    "(proofs funded, no new stop on a proved leaf), and v27's own decisions are pinned by digest",
}
# each running scaffold with its base: the budget report (committed), the recorded proofs and the stops compare them
PAIRS = tuple((b, n) for n in scaffold.SCAFFOLDS if (b := scaffold.base_of(n)) is not None and n not in UNPAIRED)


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


def test_the_pairs_are_the_bases() -> None:
    assert set(UNPAIRED) <= set(scaffold.SCAFFOLDS)
    assert {n for _, n in PAIRS} | set(UNPAIRED) == {n for n in scaffold.SCAFFOLDS if scaffold.base_of(n) is not None}


@pytest.mark.parametrize(("base", "name"), [p for p in PAIRS if OR.record_only(*p)])
def test_a_scaffold_that_changes_only_records_decides_as_its_base(
    decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    """A scaffold whose changes from its base are all of `OR.RECORDED` (a text, a message id, a rule line's number,
    its caps counted in tokens) decides every recorded case as its base, record for record, but for what those
    features add to their records; in a case one of them explains (a pre-check answer that reports its tokens) only
    what it moves may differ (`OR.SPEND`: the leaf's spend, the reserve and the minutes a task gets; the budget report
    lists them, `proof_losses` and `new_stops` hold the recorded proofs)."""
    ra, rb = decisions(base), decisions(name)
    assert not [k for k, v in rb.items() if "error" in v]
    assert OR.unexplained(base, name, ra, rb) == []


def test_an_explained_case_may_move_only_its_spend() -> None:
    """A case whose pre-check answer the two scaffolds count otherwise (minutes, then tokens) passes where only its
    spend moved, and fails on anything else; one they count alike explains nothing."""

    def case(minutes: int, thinking: int, tokens: bool = True) -> RAC.Json:
        task = {"id": "t1", "spec": {"reserve_min": 100 - minutes, "caps": {"minutes": minutes}, "thinking": thinking}}
        pre = {"key": "leaf/s1-precheck.json", "rec": {"metered_tokens": 500} if tokens else {}}
        return {"tasks": [task], "next": [], "cancelled": [], "writes": [pre]}

    base = {"c": case(30, 1, tokens=False)}
    assert OR.unexplained("v27", "v28", base, {"c": case(25, 1)}) == []
    assert OR.unexplained("v27", "v28", base, {"c": case(30, 2)}) == ["c"]
    assert OR.unexplained("v27", "v28", base, {"c": case(25, 2)}) == ["c"]
    assert OR.unexplained("v28", "v29", {"c": case(30, 1)}, {"c": case(25, 1)}) == ["c"]


def test_counting_tokens_reads_the_recorded_precheck_answers(decisions: Callable[[str], dict[str, RAC.Json]]) -> None:
    """The corpus's pre-check answers carry their completion tokens, and a scaffold that counts tokens counts them; a
    proving in-place task's attempt keeps its spend."""
    for n in [n for n in scaffold.SCAFFOLDS if scaffold.load(n).budget_unit is not None]:
        got = decisions(n)
        counted = [r for v in got.values() for r in OR.precheck_tokens(v)]
        assert counted and all(0 < int(r["metered_tokens"]) < 10**6 for r in counted)
        rests = [
            cast(RAC.Json, w["rec"])
            for v in got.values()
            if "error" not in v
            for w in v["writes"]
            if "/attempts/" in str(w["key"])
            and str(cast(RAC.Json, w["rec"]).get("task") or "").endswith("-rest")
            and cast(RAC.Json, w["rec"]).get("outcome") in ("proved", "disproved")
        ]
        assert rests and all(isinstance(r.get("model_min"), float) for r in rests)


# ----------------------------------------------------------------------------- the budget and the recorded proofs


@pytest.mark.parametrize(("base", "name"), PAIRS)
def test_the_budget_delta_is_the_committed_report(
    decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    """Every recorded task a later scaffold funds otherwise than the scaffold before it is in the committed report:
    a budget change is a reviewed diff (`python tests/runtime_scaffold_oracle.py budget <from> <to>` makes it)."""
    got = OR.budget_report(base, name, decisions(base), decisions(name))
    want = OR.budget_file(base, name).read_text(encoding="utf-8")
    assert got == want, f"the {base} -> {name} budget moved; read the diff and commit the report again"


@pytest.mark.parametrize(("base", "name"), PAIRS)
def test_no_recorded_proof_is_funded_short(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    """A recorded proving task, created again under a later scaffold, gets at least the minutes and the rounds its
    proof used."""
    assert not OR.proof_losses(every, base, decisions(base))  # the scaffold compared with funds them all
    lost = OR.proof_losses(every, name, decisions(name), decisions(base))
    assert not lost, "\n".join(lost)


@pytest.mark.parametrize(("base", "name"), PAIRS)
def test_no_new_stop_ends_a_recorded_proved_leaf(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    stops = OR.new_stops(every, decisions(base), decisions(name))
    assert not stops, "\n".join(stops)
