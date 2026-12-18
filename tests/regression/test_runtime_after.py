# SPDX-License-Identifier: Apache-2.0
"""What followed each recorded task, decided again from the test corpus: the research runtime's v22 decisions.

Each case is a recorded outline, hole, in-place or assembly task (tests/runtime_after_corpus.py): the package's holes
end the task again from its files, the ledger as it was, the gateway's live tasks and the recorded pre-check answer,
with an assembly's Lean answered from the run's own answers in order. The ledger objects it writes and the tasks it
creates must be what the run left. Git holds the summary, `tests/expected/runtime-after-v22.json`.

The part is in the corpus from corpus-v5 on; with an older locked corpus these tests skip and say so.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
import runtime_after_corpus as RAC
import runtime_scaffold_oracle as OR

# each later scaffold and the scaffold its budget is compared with (its committed delta report)
LATER = (("v23", "v24"), ("v23", "v25"), ("v25", "v26"))
# v24 shipped with recorded proofs it could not have funded and stop-loss stops on recorded proved leaves: its budget
# cut round 1 under what a round-1 proof used, capped a second try that proved in 44 minutes at 15, and ran no
# continuation where a proof needed a fix round; its stop-loss ended three leaves the recording went on to prove. It
# stays registered for its recorded tasks; the tests below show the bug, and every other scaffold must have none.
KNOWN_BAD = frozenset({"v24"})


@pytest.fixture(scope="module")
def doc() -> RAC.Json:
    return RAC.load()


@pytest.fixture(scope="module")
def decisions(doc: RAC.Json, tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], dict[str, RAC.Json]]:
    """Each case decided under a scaffold, once per scaffold for the module."""
    done: dict[str, dict[str, RAC.Json]] = {}

    def get(name: str) -> dict[str, RAC.Json]:
        if name not in done:
            done[name] = OR.decided(doc, tmp_path_factory.mktemp(name), name)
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
    band, the budget's funding order, the stop-loss's stops and arm B for arm A. The budget's caps are not explained
    here: the committed budget report holds them (below). The recorded tasks carry no resume: their leaves predate
    it."""
    v23, v24 = OR.decided(doc, tmp_path, "v23"), OR.decided(doc, tmp_path / "v24", "v24")
    off = OR.unexplained(doc, v23, v24)
    assert not off, f"v24 decides {len(off)} cases otherwise: {sorted(off.items())[:3]}"
    assert not [k for k, v in v24.items() if "error" in v]
    moved = [k for k in v23 if OR.without_v24(v24[k]) != OR.without_v24(v23[k])]
    stops = [k for k in moved if OR._v24_stop(v24[k])]  # pyright: ignore[reportPrivateUsage] - the oracle's own test
    assert moved and stops  # v24's rules do decide otherwise: the order, the budget, the stops


def test_v25_decides_every_recorded_task_as_v23_does_but_the_order(
    doc: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]]
) -> None:
    """v25 is v23 with v24's resume and depth-first order: each case decides as under v23, record for record and
    task for task, but for the fields the resume adds to its records and a follow-up's order, which is its trial's
    band. (The recorded leaves predate the resume, so it adopts nothing here: `test_runtime_resume` runs it.)"""
    v23, v25 = decisions("v23"), decisions("v25")

    def unordered(r: RAC.Json) -> RAC.Json:
        r = OR.without_v24(r)
        tasks = cast(list[RAC.Json], r.get("tasks") or [])
        return {**r, "tasks": [{**t, "order": None} for t in tasks]}

    assert not [k for k, v in v25.items() if "error" in v]
    assert [k for k in v23 if unordered(v25[k]) != unordered(v23[k])] == []
    assert OR.unexplained(doc, v23, v25) == {}  # every other order is the trial's band
    assert [k for k in v23 if OR.without_v24(v25[k]) != OR.without_v24(v23[k])]  # depth-first does move follow-ups


def test_the_shadow_log_changes_no_decision(decisions: Callable[[str], dict[str, RAC.Json]]) -> None:
    """v23 and v25 write v26's first-step line after a moderate-hard leaf's failed first step, saying what rule E
    would have done (`applied` false), and nothing else: without those lines each case's result is what it was before
    the log (v23's digests above are of that), and v23 and v25 write the same lines."""
    v23, v25 = decisions("v23"), decisions("v25")
    shadow = {k: OR.shadow_lines(v) for k, v in v23.items() if OR.shadow_lines(v)}
    assert shadow and shadow == {k: OR.shadow_lines(v) for k, v in v25.items() if OR.shadow_lines(v)}
    lines = [ln for v in shadow.values() for ln in v]
    assert all(ln["rule"] == "first_step" and ln["outcome"]["applied"] is False for ln in lines)
    assert all(ln["outcome"]["next"] == ln["inputs"]["decision"] for ln in lines)  # the decision stayed v23's
    for k in v23:  # the stop line counts no shadow line
        stop = [w["rec"] for w in v23[k]["writes"] if str(w["key"]).endswith("-leaf_stop.json")]
        assert all("first_step" not in s["inputs"]["rules"] for s in stop)


def test_v26_decides_as_v25_but_where_its_rules_say(
    doc: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]]
) -> None:
    """v26 is v25 with three rules for moderate-hard leaves (its fourth, the sorry stop, is off): each case decides as
    under v25 but for the step floors (the budget report below), the first-step rule's stops and lines, and the round
    1 minutes a try keeps. Its stops all fall on recorded leaves that failed; the two moderate-hard leaves the
    recording proved after a failed first step get their one falsity repair as under v25."""
    v25, v26 = decisions("v25"), decisions("v26")
    assert not [k for k, v in v26.items() if "error" in v]
    assert OR.v26_unexplained(v25, v26) == {}
    cases = {str(c["case"]): c for c in doc["cases"]}
    stops = {k: sorted(OR.v26_stops(v)) for k, v in v26.items() if OR.v26_stops(v) - OR.v26_stops(v25[k])}
    assert stops == {
        k: ["first_step_failed"] for k in ("hole-24", "hole-48", "hole-50", "hole-51", "rest-03", "rest-09")
    }
    proved = OR.proved_leaves(doc)
    assert all((cases[k]["spec"]["trial"], cases[k]["spec"]["leaf_id"]) not in proved for k in stops)
    for k, leaf in (("hole-17", "p2m-000009"), ("hole-08", "p2m-000004")):  # said false, then checked false
        assert cases[k]["spec"]["leaf_id"] == leaf
        assert OR.without_v26(v26[k])["tasks"] == OR.without_v26(v25[k])["tasks"] != []
        (line,) = [w["rec"] for w in v26[k]["writes"] if OR.rule_name(str(w["key"])) == "first_step"]
        assert line["outcome"] == {**line["outcome"], "rule1_would": "falsity_repair", "applied": True}


def test_the_sorry_stop_check_sees_a_proof_after_a_sorry_round(doc: RAC.Json) -> None:
    """The proof check for `sorry_fix_stop` is not vacuous: with the stop turned on in a copy of v26, the one recorded
    proof made in a fix round after a round that left only `sorry` is an easy leaf's (the stop keeps its fix rounds),
    and as a moderate-hard leaf's it would be lost. v26 declares the stop off, so it loses none."""
    from prove2me_agent.runtime import scaffold

    v26 = scaffold.load("v26")
    on = dataclasses.replace(v26, sorry_fix_stop=True)
    hits = {t: p for t, p in OR.proved_tasks(doc).items() if OR.sorry_stop_round(on, {**p, "mh": True})}
    assert sorted(hits) == ["trial-01-p2m-000003-s1-h03"] and not hits["trial-01-p2m-000003-s1-h03"]["mh"]
    assert not [t for t, p in OR.proved_tasks(doc).items() if OR.sorry_stop_round(v26, {**p, "mh": True})]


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
    doc: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    """A recorded proving task, created again under a later scaffold, gets at least the minutes and the rounds its
    proof used."""
    assert not OR.proof_losses(doc, base, decisions(base))  # the scaffold compared with funds them all
    lost = OR.proof_losses(doc, name, decisions(name), decisions(base))
    if name in KNOWN_BAD:
        assert lost, f"{name} is listed as known bad but funds every recorded proof: take it out of KNOWN_BAD"
        return
    assert not lost, "\n".join(lost)


@pytest.mark.parametrize(("base", "name"), LATER)
def test_no_new_stop_ends_a_recorded_proved_leaf(
    doc: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    stops = OR.new_stops(doc, decisions(base), decisions(name))
    if name in KNOWN_BAD:
        assert stops, f"{name} is listed as known bad but stops no proved leaf: take it out of KNOWN_BAD"
        return
    assert not stops, "\n".join(stops)


def test_v24s_known_losses_are_what_the_checks_show(
    doc: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]]
) -> None:
    lost = OR.proof_losses(doc, "v24", decisions("v24"), decisions("v23"))
    assert [x.split(": ", 1)[0] for x in lost] == [
        "hole-01 trial-03-p2m-000002-s1-h03",  # two proving steps the sibling reserve does not create
        "hole-01 trial-03-p2m-000002-s1-h06",
        "hole-04 trial-03-p2m-000002-s1-h03",
        "hole-32 trial-04-p2m-000017-s1-h01",  # proved in a fix round after a round 1 that did not compile
        "hole-35 trial-04-p2m-000015-s1-h05-a2",  # a second try of 15 minutes; the proof took 44
        "skeleton-35 trial-05-p2m-000028-s1-h02",  # round 1 cut to 50 minutes; proved in round 3 of at most 2
    ]
    assert "not created" in lost[0] and "15 usable min < 44.0 the proof used" in lost[4]
    assert "round 1 50 min < 69.0" in lost[5] and "proved in round 3, but the task runs at most 2" in lost[5]
    stops = OR.new_stops(doc, decisions("v23"), decisions("v24"))
    assert len(stops) == 3 and {x.rsplit(": ", 1)[1] for x in stops} == {"first_step_failed", "unseeded_outline"}
