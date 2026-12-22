# SPDX-License-Identifier: Apache-2.0
"""What followed each recorded task, decided again from the test corpus: the research runtime's v22 decisions and
the package's own recorded moderate-hard runs.

Each case is a recorded outline, hole, in-place or assembly task (tests/runtime_after_corpus.py): the package's holes
end the task again from its files, the ledger as it was, the gateway's live tasks and the recorded pre-check answer,
with an assembly's Lean answered from the run's own answers in order. The ledger objects it writes and the tasks it
creates must be what the run left. Git holds the summaries, `tests/expected/runtime-after-v22.json` (the v22 part)
and `tests/expected/runtime-after-runs.json` (the runs part: each case under the scaffold it ran). The oracle below
(the later scaffolds, the budget and the recorded proofs) decides the cases of both parts.

The v22 part is in the corpus from corpus-v5 on and the runs part from corpus-v6; with an older locked corpus these
tests skip and say so.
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
LATER = (("v23", "v24"), ("v23", "v25"), ("v25", "v26"), ("v26", "v27"), ("v27", "v28"), ("v28", "v29"))
# v24 shipped with recorded proofs it could not have funded and stop-loss stops on recorded proved leaves: its budget
# cut round 1 under what a round-1 proof used, capped a second try that proved in 44 minutes at 15, and ran no
# continuation where a proof needed a fix round; its stop-loss ended three leaves the recording went on to prove. It
# stays registered for its recorded tasks; the tests below show the bug, and every other scaffold must have none.
KNOWN_BAD = frozenset({"v24"})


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
    """Each recorded task of the package's own moderate-hard runs, decided again under the scaffold it ran, writes
    the ledger objects and creates the tasks the run left (the gateway's task list)."""
    res = RAC.results(runs, tmp_path)
    got = RAC.summary(runs, res)
    if got != RAC.expected(RAC.RUNS_SUMMARY):
        pytest.fail(RAC.explain(res) + f"\nsummary: {got}\nexpected: {RAC.expected(RAC.RUNS_SUMMARY)}")
    assert {str(c["role"]) for c in runs["cases"]} == {"skeleton", "hole", "rest", "asm"}


def test_the_runs_summary_says_every_case_is_decided_as_it_ran() -> None:
    """The runs part's summary alone (it runs without the corpus): every case as it ran, under scaffolds from v22 on."""
    want = RAC.expected(RAC.RUNS_SUMMARY)
    assert want["scaffold"] == RAC.RECORDED and want["same_as_research"] == want["counts"]["cases"]
    assert sum(want["counts"]["scaffolds"].values()) == want["counts"]["cases"]
    assert {"v23", "v24"} <= set(want["counts"]["scaffolds"])


# ----------------------------------------------------------------------------- the later scaffolds (the oracle)


def test_v23_decides_every_recorded_task_as_before(doc: RAC.Json, tmp_path: Path) -> None:
    """Under v23, each case's ledger writes, created tasks (their orders and specs) and cancels are what they were
    when v23 was the newest scaffold (tests/expected/runtime-after-v23.json)."""
    got = OR.digests(OR.decided(doc, tmp_path, "v23"))
    want = OR.expected_v23()
    assert want["scaffold"] == "v23"
    moved = sorted(k for k in want["cases"] if got.get(k) != want["cases"][k])
    assert set(got) == set(want["cases"]) and not moved, f"v23 decides {len(moved)} cases otherwise: {moved[:5]}"


def test_v24_decides_every_recorded_task_as_v23_does(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]]
) -> None:
    """Under v24, each case decides as under v23 but where a v24 rule explains the difference
    (`runtime_scaffold_oracle.differences`): the fields v24 adds to its records, a follow-up's order at its trial's
    band, the budget's funding order, the stop-loss's stops and arm B for arm A. The budget's caps are not explained
    here: the committed budget report holds them (below). The recorded tasks carry no resume: their leaves predate
    it."""
    v23, v24 = decisions("v23"), decisions("v24")
    off = OR.unexplained(every, v23, v24)
    assert not off, f"v24 decides {len(off)} cases otherwise: {sorted(off.items())[:3]}"
    assert not [k for k, v in v24.items() if "error" in v]
    moved = [k for k in v23 if OR.without_v24(v24[k]) != OR.without_v24(v23[k])]
    stops = [k for k in moved if OR._v24_stop(v24[k])]  # pyright: ignore[reportPrivateUsage] - the oracle's own test
    assert moved and stops  # v24's rules do decide otherwise: the order, the budget, the stops


def test_v25_decides_every_recorded_task_as_v23_does_but_the_order(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]]
) -> None:
    """v25 is v23 with v24's resume and depth-first order: each case decides as under v23, record for record and
    task for task, but for the fields the resume adds to its records and a follow-up's order, which is its trial's
    band. Two recorded leaves of a v24 run were resumed from an earlier trial: there v25 reads the resume record and
    counts the steps it adopted in its extension line's inputs (v23 reads no resume); the extension and every task
    are the same."""
    v23, v25 = decisions("v23"), decisions("v25")

    def unordered(r: RAC.Json, resumed: bool = False) -> RAC.Json:
        r = OR.without_v24(r)
        tasks = cast(list[RAC.Json], r.get("tasks") or [])
        writes = cast(list[RAC.Json], r.get("writes") or [])
        if resumed:  # the extension's counts, not its grant
            writes = [
                {**w, "rec": {**cast(RAC.Json, w["rec"]), "inputs": None}}
                if OR.rule_name(str(w["key"])) == "extension"
                else w
                for w in writes
            ]
        return {**r, "writes": writes, "tasks": [{**t, "order": None} for t in tasks]}

    assert not [k for k, v in v25.items() if "error" in v]
    moved = [k for k in v23 if unordered(v25[k]) != unordered(v23[k])]
    assert moved == ["hole-172", "hole-191"]
    assert all(unordered(v25[k], True) == unordered(v23[k], True) for k in moved)
    cases = {str(c["case"]): c for c in every["cases"]}
    assert all(any(k.endswith("-resume.json") for k in cast(RAC.Json, cases[k]["ledger"])) for k in moved)
    assert OR.unexplained(every, v23, v25) == {}  # every other order is the trial's band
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
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]]
) -> None:
    """v26 is v25 with its rules for moderate-hard leaves (the sorry stop is off): each case decides as under v25 but
    for the step floors (the budget report below), the first-step rule's stops, waits and lines, the first outline's
    cap and the round 1 minutes a try keeps. Its stops all fall on recorded leaves that failed; the two moderate-hard
    leaves the recording proved after a failed first step get their one falsity repair as under v25."""
    v25, v26 = decisions("v25"), decisions("v26")
    assert not [k for k, v in v26.items() if "error" in v]
    assert OR.v26_unexplained(v25, v26) == {}
    cases = {str(c["case"]): c for c in every["cases"]}
    stops = {k: sorted(OR.v26_stops(v)) for k, v in v26.items() if OR.v26_stops(v) - OR.v26_stops(v25[k])}
    v22_part = ("hole-24", "hole-48", "hole-50", "hole-51", "rest-03", "rest-09")
    runs_part = (
        *("hole-63", "hole-102", "hole-110", "hole-118", "hole-142", "hole-170", "hole-175", "hole-177", "hole-179"),
        *("hole-181", "hole-187", "hole-195", "hole-197", "hole-204", "rest-10", "rest-12", "rest-14", "rest-17"),
    )
    assert stops == {
        **{k: ["first_step_failed"] for k in (*v22_part, *runs_part)},
        **{k: ["first_outline_cap"] for k in ("skeleton-60", "skeleton-90", "skeleton-138")},
    }
    proved = OR.proved_leaves(every)
    assert all((cases[k]["spec"]["trial"], cases[k]["spec"]["leaf_id"]) not in proved for k in stops)
    for k, leaf in (("hole-17", "p2m-000009"), ("hole-08", "p2m-000004")):  # said false, then checked false
        assert cases[k]["spec"]["leaf_id"] == leaf
        assert OR.without_v26(v26[k])["tasks"] == OR.without_v26(v25[k])["tasks"] != []
        (line,) = [w["rec"] for w in v26[k]["writes"] if OR.rule_name(str(w["key"])) == "first_step"]
        assert line["outcome"] == {**line["outcome"], "rule1_would": "falsity_repair", "applied": True}


def test_v27_decides_as_v26_but_where_another_trials_tries_are_set_aside(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]]
) -> None:
    """v27 is v26 with a step's tries scoped to the trial (`try_scope`), a section in the outline's prompt
    (`earlier_outlines`, no decision), no pre-check patch for a moderate leaf (`precheck_patch.verdicts_by_class`) and
    the leaf's definitions in the pre-check's prompt (`precheck_defs`, no decision: the recorded answer is replayed,
    and only the prompt's hash in the pre-check's record differs). A case may decide otherwise only when its ledger
    holds a try of another trial that the scope sets aside, or it is a moderate leaf's outline whose pre-check flagged
    a step. The corpus holds other trials' proofs (reused, as before) and no such try, and one such outline, whose
    patch round v26's gates stopped (the leaf's budget was spent): v27 starts the same first task and writes the rule
    line that kept the outline. The other cases decide as under v26, record for record; the shapes the scope and the
    class rule are for are decided on invented ledgers (`tests/unit/test_runtime_v27.py`,
    `tests/unit/test_runtime_v27_precheck.py`)."""
    v26, v27 = decisions("v26"), decisions("v27")
    assert not [k for k, v in v27.items() if "error" in v]
    assert OR.v27_unexplained(every, v26, v27) == []
    aside = {str(c["case"]): OR.other_trials_tries(c) for c in every["cases"]}
    assert not [k for k, v in aside.items() if v]  # a corpus with such a case: say here what v27 does with it
    cases = {str(c["case"]): c for c in every["cases"]}
    by_class = sorted(k for k in v26 if OR.precheck_by_class(cases[k], v26[k], v27[k]))
    assert by_class == ["skeleton-30"]  # a corpus with another: say here what v27 does with it
    for k in by_class:
        a, b = OR.without_precheck_prompt(v26[k]), OR.without_precheck_prompt(v27[k])
        assert {f: a[f] for f in ("next", "created", "cancelled", "tasks")} == {
            f: b[f] for f in ("next", "created", "cancelled", "tasks")
        }
        (line26,) = [w["rec"] for w in a["writes"] if OR.rule_name(str(w["key"])) == "precheck_patch"]
        (line27,) = [w["rec"] for w in b["writes"] if OR.rule_name(str(w["key"])) == "precheck_patch"]
        assert line26["outcome"] == {"patched": False, "holes": [1], "stopped": "budget_spent"}
        assert line27["outcome"] == {"patched": False, "holes": [1], "by_class": True}
        assert line27["inputs"] == {**line26["inputs"], "rubric_class": "moderate"}
        others = [[w for w in r["writes"] if OR.rule_name(str(w["key"])) != "precheck_patch"] for r in (a, b)]
        assert others[0] == others[1]  # every other record as v26 writes it
    assert {k: OR.without_precheck_prompt(v) for k, v in v27.items() if k not in by_class} == {
        k: OR.without_precheck_prompt(v) for k, v in v26.items() if k not in by_class
    }
    elsewhere = [
        a
        for c in every["cases"]
        for a in OR.attempts_in(c).values()
        if a.get("trial") not in (None, cast(RAC.Json, c["spec"])["trial"])
    ]
    assert elsewhere and {a.get("outcome") for a in elsewhere} == {"proved"}  # other trials' proofs: every trial's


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


def test_the_sorry_stop_check_sees_proofs_after_a_sorry_round(every: RAC.Json) -> None:
    """Why v26 runs without `sorry_fix_stop`: with the rule on, the proof check sees three recorded proofs made in a
    fix round after a round that left only `sorry`. One is an easy leaf's (the rule never applied to it); two are
    moderate-hard leaves' proofs, which the rule would have lost. With the rule off, v26 loses none of them."""
    from prove2me_agent.runtime import scaffold

    v26 = scaffold.load("v26")
    assert not v26.sorry_fix_stop
    on = dataclasses.replace(v26, sorry_fix_stop=True)
    proved = OR.proved_tasks(every)
    hits = {t: p for t, p in proved.items() if OR.sorry_stop_round(on, {**p, "mh": True})}
    assert {t: bool(p["mh"]) for t, p in hits.items()} == {
        "trial-01-p2m-000003-s1-h03": False,
        "trial-10-p2m-000055-s2-h02": True,
        "trial-12-p2m-000054-s2-h07": True,
    }
    assert not [t for t, p in proved.items() if OR.sorry_stop_round(v26, {**p, "mh": True})]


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
    if name in KNOWN_BAD:
        assert lost, f"{name} is listed as known bad but funds every recorded proof: take it out of KNOWN_BAD"
        return
    assert not lost, "\n".join(lost)


@pytest.mark.parametrize(("base", "name"), LATER)
def test_no_new_stop_ends_a_recorded_proved_leaf(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]], base: str, name: str
) -> None:
    stops = OR.new_stops(every, decisions(base), decisions(name))
    if name in KNOWN_BAD:
        assert stops, f"{name} is listed as known bad but stops no proved leaf: take it out of KNOWN_BAD"
        return
    assert not stops, "\n".join(stops)


def test_v24s_known_losses_are_what_the_checks_show(
    every: RAC.Json, decisions: Callable[[str], dict[str, RAC.Json]]
) -> None:
    """v24's losses: in the v22 part the six it shipped with; in the runs part (the trials it and v23 ran) the same
    kinds again, many more of them."""
    lost = OR.proof_losses(every, "v24", decisions("v24"), decisions("v23"))
    v22_part = [x.split(": ", 1)[0] for x in lost if x.split(" ")[1].split("-p2m-")[0] <= "trial-05"]
    assert v22_part == [
        "hole-01 trial-03-p2m-000002-s1-h03",  # two proving steps the sibling reserve does not create
        "hole-01 trial-03-p2m-000002-s1-h06",
        "hole-04 trial-03-p2m-000002-s1-h03",
        "hole-32 trial-04-p2m-000017-s1-h01",  # proved in a fix round after a round 1 that did not compile
        "hole-35 trial-04-p2m-000015-s1-h05-a2",  # a second try of 15 minutes; the proof took 44
        "skeleton-35 trial-05-p2m-000028-s1-h02",  # round 1 cut to 50 minutes; proved in round 3 of at most 2
    ]
    v22_lost = [x for x in lost if x.split(" ")[1].split("-p2m-")[0] <= "trial-05"]
    assert "not created" in v22_lost[0] and "15 usable min < 44.0 the proof used" in v22_lost[4]
    assert "round 1 50 min < 69.0" in v22_lost[5] and "proved in round 3, but the task runs at most 2" in v22_lost[5]
    runs_part = [x for x in lost if x not in v22_lost]
    kinds = {
        "not created": sum("not created" in x for x in runs_part),
        "round 1 cut": sum("round 1 50 min <" in x for x in runs_part),
        "no continuation": sum("round 1 would start no continuation" in x for x in runs_part),
    }
    assert len(runs_part) == 36 and kinds == {"not created": 17, "round 1 cut": 8, "no continuation": 8}
    stops = OR.new_stops(every, decisions("v23"), decisions("v24"))
    assert len(stops) == 6 and {x.rsplit(": ", 1)[1] for x in stops} == {
        "first_step_failed",
        "unseeded_outline",
        "give_back",
    }
