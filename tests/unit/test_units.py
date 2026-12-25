# SPDX-License-Identifier: Apache-2.0
"""Focused tests of the rules, one module at a time."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, NotRequired, cast, get_origin, get_type_hints

import jsonschema
import pytest
from fakes import FakeClient

from prove2me_agent.common import pii
from prove2me_agent.common.prove2me import Answer
from prove2me_agent.selection import (
    api,
    checks,
    choose,
    cli,
    facts,
    lean,
    proposal,
    ranking,
    readers,
    rubric,
    screens,
    settings,
)
from prove2me_agent.selection.cache import Cache
from prove2me_agent.selection.lookups import Lookups, empty_snapshot
from prove2me_agent.selection.settings import Settings, SettingsError
from prove2me_agent.selection.shapes import Candidate, Readable, Readings
from prove2me_agent.selection.state import State

REV = "0df444a360eaa60ab8c11dca51a86af692955474"
ASOF = dt.datetime(2026, 12, 10, 12, 0, 0)  # noqa: DTZ001 - the screens compare naive UTC times
NOW = "2026-12-10T12:00:00"


def row(**kw: Any) -> dict[str, Any]:
    r: dict[str, Any] = {
        "theorem_id": "00000000-0000-0000-0000-000000000001",
        "theorem_name": "Paper.lemma_1",
        "theorem_title": "Lemma 1",
        "status": "Open",
        "created_at": "2026-12-01T00:00:00",
        "created_by_username": "someone",
        "tags": [],
        "preamble": "import Mathlib\nimport Definitions.Def_Paper_Graph\n",
        "formal_statement": "theorem Paper.lemma_1 (n : ℕ) (h : 0 < n) : n ≠ 0 := by sorry",
        "natural_language_statement": "If n is positive then n is not zero.",
        "mathlib_rev": REV,
        "visibility": "public",
    }
    r.update(kw)
    return r


def define(name: str, text: str = "def x := 1") -> dict[str, Any]:
    return {"definition_name": name, "definition": text, "mathlib_rev": REV, "deprecated_at": None}


# ----------------------------------------------------------------------------- static screens


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"status": "Proved"}, "not open"),
        ({"deprecated_at": "2026-12-02T00:00:00"}, "deprecated"),
        ({"mathlib_rev": "f" * 40}, "other environment"),
        ({"created_at": "2026-12-09T12:00:00"}, "open < 2 days"),
        ({"created_by_username": "us"}, "created by our account"),
        ({"preamble": "import Theorems.Thm_X\n"}, "preamble imports a platform theorem"),
        (
            {"preamble": "import Definitions.Def_A\nimport Definitions.Def_B\nimport Definitions.Def_C\n"},
            "more than 2 definition modules",
        ),
        ({"formal_statement": "theorem t (h : sorry) : True := by sorry"}, "sorry inside the statement"),
        ({"preamble": "axiom bad : False\n"}, "statement text declares opaque/axiom"),
        ({"formal_statement": "theorem t : " + "a = a ∧ " * 90 + "True := by sorry"}, "statement over 600 characters"),
    ],
)
def test_list_screen(kw: dict[str, Any], why: str) -> None:
    assert screens.list_screen(row(**kw), REV, ASOF, frozenset({"us"})) == why


def test_a_statement_up_to_600_characters_passes() -> None:
    core = "a = a ∧ " * 60 + "True"  # about 480 characters: out under the old 400 limit, in under 600
    assert 400 < len(core) <= screens.MAX_STMT
    assert screens.list_screen(row(formal_statement=f"theorem t : {core} := by sorry"), REV, ASOF, frozenset()) is None


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"natural_language_statement": "A special case of the Collatz conjecture."}, "research-level word"),
        ({"natural_language_statement": "A verified computation table."}, "computational certificate"),
        (
            {"natural_language_statement": "Mail ola.nordmann@example.no for details."},
            "personal-data filter (statement)",
        ),
        ({"theorem_name": "Erdos.lemma_1"}, "research-level word"),
        ({"theorem_name": "PvsNP.lemma_1"}, "challenge or famous-problem namespace"),
        ({"natural_language_statement": "A smoke test of the platform."}, "platform test theorem"),
        (
            {"natural_language_statement": "It remains open whether this holds."},
            "named conjecture, open problem or famous theorem",
        ),
        (
            {"formal_statement": "theorem Paper.lemma_1 : (2 : ℕ) + 2 = 4 := by sorry"},
            "closed statement about fixed objects (no binders)",
        ),
    ],
)
def test_content_screen(kw: dict[str, Any], why: str) -> None:
    assert screens.content_screen(row(**kw), set()) == why


def test_content_screen_passes_and_excludes_taken() -> None:
    assert screens.content_screen(row(), set()) is None
    assert screens.content_screen(row(), {row()["theorem_id"]}) == "chosen in an earlier trial"


# ----------------------------------------------------------------------------- submissions and out facts


def subs(*statuses: Any):
    return [{"username": "u", "status": s} for s in statuses]


def test_submissions_rules() -> None:
    assert facts.subs_keep_out(subs("CE"), "any") == subs("CE")
    assert facts.subs_keep_out(subs("CE", "WA"), "accepted_or_pending") == []
    assert len(facts.subs_keep_out(subs("CE", "PENDING"), "accepted_or_pending")) == 1
    assert len(facts.subs_keep_out(subs("NEWSTATUS"), "accepted_or_pending")) == 1  # unknown keeps it out
    assert len(facts.subs_keep_out(subs(*["CE"] * 50), "accepted_or_pending")) == 50  # a full page: all count
    assert facts.subs_keep_out({"error": 500}, "any") == []
    with pytest.raises(ValueError):
        facts.subs_keep_out([], "some")  # pyright: ignore[reportArgumentType] - an unknown rule is the case


def test_failed_note_and_sticky() -> None:
    assert facts.failed_note(subs("CE")) == "failed CE attempt"
    assert facts.failed_note(subs("CE", "WA")) == "2 failed attempts (CE, WA)"
    assert facts.failed_note(subs("CE", "PENDING")) is None
    assert facts.sticky("subs", subs("PENDING"), "accepted_or_pending") is False
    assert facts.sticky("subs", subs("ACCEPTED"), "accepted_or_pending") is True
    assert facts.sticky("status", "Proved", "any") is True
    assert facts.out_value("decomp", {"decompositions": [{"submission_id": "s"}]}, "any") == "not a leaf"
    assert facts.detail_out({"status": "Open", "audits": [{"decision": "flag"}]}) == "a reviewer flagged the statement"


# ----------------------------------------------------------------------------- the lookup cache


def test_cache_freshness_and_merge(tmp_path: Path) -> None:
    c = Cache("accepted_or_pending", tmp_path / "lookup-cache.json.gz")
    c.put("t", "subs", [], "2026-12-01T00:00:00")
    assert c.fresh(c.get("t", "subs"), "subs", NOW)  # 9.5 days < 14
    assert not c.fresh(c.get("t", "subs"), "subs", "2026-12-20T00:00:00")
    c.put_key("ns", "Paper", {"rows": []}, "2026-12-07T00:00:00")
    assert not c.fresh(c.get_key("ns", "Paper"), "ns", NOW)  # 3.5 days > 2
    c.put("t", "status", "Proved", "2026-11-01T00:00:00")
    c.put("t", "status", "Open", "2026-12-09T00:00:00")  # a sticky out fact beats a later clean one
    status = c.get("t", "status")
    assert status is not None and status["v"] == "Proved"
    assert c.out_reason("t", NOW) == "status Proved"
    c.save()
    other = Cache.load(tmp_path, "accepted_or_pending")
    other.put("u", "decomp", {"decompositions": []}, NOW)
    other.save()
    c.save()  # merges, keeping the other process's part
    assert Cache.load(tmp_path, "accepted_or_pending").get("u", "decomp") is not None


# ----------------------------------------------------------------------------- Lean helpers


def test_closure_rules() -> None:
    r = row(preamble="import Definitions.Def_A\n")
    defs = {"A": define("A", "import Definitions.Def_B"), "B": define("B")}
    m = lean.MAX_CLOSURE
    assert lean.closure(r, defs, max_closure=m) == (["B", "A"], [])
    assert lean.closure_out(r, defs, max_closure=m) is None
    assert lean.closure_out(r, {"A": define("A", "import Definitions.Def_B"), "B": None}, max_closure=m) is not None
    chain = {c: define(c, f"import Definitions.Def_{n}") for c, n in zip("ABCDE", "BCDEF", strict=True)}
    assert "more than 4" in (lean.closure_out(r, {**chain, "F": define("F")}, max_closure=m) or "")
    platform = {"A": define("A", "import Theorems.Thm_X")}
    assert "platform theorem" in (lean.closure_out(r, platform, max_closure=m) or "")


def chain_of(n: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """A row importing D0, and the definitions D0 -> D1 -> ... -> D(n-1): a closure of n modules."""
    defs = {f"D{k}": define(f"D{k}", f"import Definitions.Def_D{k + 1}") for k in range(n - 1)}
    defs[f"D{n - 1}"] = define(f"D{n - 1}")
    return row(preamble="import Mathlib\nimport Definitions.Def_D0\n"), defs


def test_the_closure_limit_is_the_callers() -> None:
    r4, d4 = chain_of(4)
    r5, d5 = chain_of(5)
    assert lean.MAX_CLOSURE == 4 and lean.fetch_cap(lean.MAX_CLOSURE) == 6  # the default keeps the old limits
    assert lean.closure(r4, d4, max_closure=4)[1] == []
    assert lean.closure(r5, d5, max_closure=4)[1] == ["closure of 5 definition modules (max 4)"]
    r10, d10 = chain_of(10)
    r30, d30 = chain_of(30)
    assert lean.closure(r10, d10, max_closure=25)[1] == [] and lean.closure_out(r10, d10, max_closure=25) is None
    assert len(lean.closure(r10, d10, max_closure=25)[0]) == 10
    assert lean.closure(r30, d30, max_closure=25)[1] == ["closure of 30 definition modules (max 25)"]
    assert lean.closure_out(r30, d30, max_closure=25) == "closure of more than 25 definition modules"
    assert lean.fetch_cap(25) == 27


def test_lean_names() -> None:
    assert lean.namespace("A.B.lemma") == "A.B" and lean.namespace("lemma") == ""
    assert lean.ns_query("Foo_bar.Baz") == "Foo bar Baz"
    assert lean.split_parent_id("x__p2m_0123abcd_0123_4567_89ab_0123456789ab") == "0123abcd-0123-4567-89ab-0123456789ab"
    assert lean.is_leaf({"decompositions": [{"submission_id": None}]})


# ----------------------------------------------------------------------------- personal data


def test_pii() -> None:
    assert pii.hits("mail ola@example.no")[0]["kind"] == "email"
    assert pii.hits("card 4111 1111 1111 1111")[0]["masked"].startswith("4111")
    assert pii.hits("card 4111 1111 1111 1112") == []
    assert pii.hits("x = 12345678901234 / 98765432109876") == []  # arithmetic, not a number to protect
    assert pii.hits("IBAN NO93 8601 1117 947")[0]["kind"] == "iban"
    assert pii.hits("in 2026 and 42") == []


# ----------------------------------------------------------------------------- readings


def test_classify() -> None:
    assert rubric.classify(["standard", "short_chain"]) == "easy"
    assert rubric.classify(["finite"]) == "moderate"
    assert rubric.classify(["long_chain", "standard"]) == "moderate-hard"
    assert rubric.classify(["analysis", "structure"]) == "hard"
    assert rubric.classify(["research", "standard"]) == "research-level"
    with pytest.raises(ValueError):
        rubric.classify(["easy"])


def test_validate_and_merge() -> None:
    with pytest.raises(readers.ReadingError):
        readers.validate({"A": {"signals": ["nope"]}}, ["A"])
    with pytest.raises(readers.ReadingError):
        readers.validate({}, ["A"])
    rd: Readings = {"A": {"signals": ["finite"], "note": "old", "reader": "r0"}}
    out = readers.validate({"A": {"signals": ["standard"]}, "B": {"signals": ["finite"], "trivial": True}}, ["A", "B"])
    assert readers.merge_first(rd, out, "r1") == ["B"]  # never over an existing reading
    readers.merge_check(rd, {"A": {"signals": ["long_chain"], "note": "longer"}}, "c1")
    first = rd["A"].get("first_reading")
    assert rd["A"].get("checked_by") == "c1" and first is not None and first["signals"] == ["finite"]
    readers.merge_check(rd, {"B": {"signals": ["finite"], "note": ""}}, "c2")
    assert "first_reading" not in rd["B"] and rd["B"].get("checked_by") == "c2"


def test_batch_text_withholds_a_title_with_personal_data() -> None:
    x: Readable = {"row": row(theorem_title="ask ola@example.no"), "closure": ["A"], "reading": None}
    text = readers.batch_text([x], {"A": define("A", "x" * 7000)}, "first")
    assert readers.WITHHELD in text and "example.no" not in text
    assert "x" * 6000 in text and "x" * 6001 not in text


def test_anthropic_reader_with_a_stub_client() -> None:
    class Msg:
        stop_reason = "end_turn"
        content = (type("B", (), {"type": "text", "text": '{"A": {"signals": ["finite"], "note": "n"}}'})(),)

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a: Any):
            return False

        def get_final_message(self):
            return Msg()

    calls: list[dict[str, Any]] = []

    class Beta:
        class messages:
            @staticmethod
            def stream(**kw: Any):
                calls.append(kw)
                return Stream()

    reader = readers.AnthropicReader(client=type("C", (), {"beta": Beta})())
    assert reader.read("first", "batch", ["A"])["A"]["signals"] == ["finite"]
    assert calls[0]["extra_body"] == {"fallbacks": "default"} and "Rule" in calls[0]["system"]


# ----------------------------------------------------------------------------- ranking


def test_yield_estimate_and_ns_factor() -> None:
    est, m = ranking.yield_estimate({"a": [10, 100], "b": [1, 10], "c": [0, 10]})
    assert m == pytest.approx(1 / 20)
    assert est["a"] == pytest.approx((10 + 50 * m) / 150)
    hist = ranking.ns_history(
        {
            "P.x": {"signals": ["standard", "short_chain"], "checked_by": "c"},
            "Q.a": {"signals": ["analysis"]},
            "Q.b": {"signals": ["analysis"]},
            "Q.c": {"signals": ["analysis"]},
        }
    )
    assert (
        ranking.ns_factor("P", hist) == 2.0
        and ranking.ns_factor("Q", hist) == 0.5
        and ranking.ns_factor("R", hist) == 1
    )


def test_expected_cost() -> None:
    c = Cache("any")
    r = row(preamble="import Definitions.Def_A\nimport Definitions.Def_B\n")
    assert ranking.expected_cost(r, {"A": define("A")}, set(), c, NOW) == pytest.approx(1 + 1 + 1 + 1.3)
    c.put(r["theorem_id"], "subs", [], NOW)
    assert ranking.expected_cost(r, {"A": define("A"), "B": define("B")}, {"Paper"}, c, NOW) == 1


# ----------------------------------------------------------------------------- lookups


def test_lookup_batches_definitions_and_stops_at_the_closure() -> None:
    rows = [
        row(
            theorem_id=f"00000000-0000-0000-0000-00000000000{k}",
            theorem_name=f"P{k}.t",
            preamble=f"import Definitions.Def_D{k}\n",
        )
        for k in range(3)
    ]
    defs = [define(f"D{k}") for k in range(3)]
    client = FakeClient({"lookups": {}}, defs)
    lk = Lookups(client, Cache("any"), {}, REV, now=NOW, max_closure=lean.MAX_CLOSURE)
    lk.lookahead(rows)
    snap = empty_snapshot()
    lk.lookup(rows[0], snap)
    assert client.paths[0].count("q=") == 3  # one request for the three candidates' definitions
    assert set(lk.defs) == {"D0", "D1", "D2"}
    bad = row(theorem_id="00000000-0000-0000-0000-000000000009", preamble="import Theorems.Thm_X\n")
    lk.lookup(bad, snap)
    assert lk.counts["skip:closure"] == 1


def test_failed_definition_is_not_cached() -> None:
    class Failing(FakeClient):
        def get(self, path: str) -> tuple[int, Any]:
            self.requests += 1
            return 503, {}

    lk = Lookups(Failing({"lookups": {}}, []), Cache("any"), {}, REV, now=NOW, def_batch=1, max_closure=4)
    assert lk.walk_defs(row()) == {"Paper_Graph"}
    assert "Paper_Graph" not in lk.defs and lk.cache.get_key("defs", "Paper_Graph") is None


def test_a_candidates_closure_flag_follows_the_limit() -> None:
    r10, d10 = chain_of(10)

    def closure_flags(limit: int) -> list[str]:
        x = checks.candidate(r10, empty_snapshot(), d10, {}, "any", max_closure=limit)
        return [f for f in x["flags"] if f.startswith("closure")]

    assert closure_flags(4) == ["closure: closure of 10 definition modules (max 4)"]
    assert closure_flags(25) == []
    r30, d30 = chain_of(30)
    flags = checks.candidate(r30, empty_snapshot(), d30, {}, "any", max_closure=25)["flags"]
    assert "closure: closure of 30 definition modules (max 25)" in flags


@pytest.mark.parametrize("def_batch", [1, 10])
def test_the_definitions_walk_follows_the_closure_limit(def_batch: int) -> None:
    """A lookup resolves a closure up to the settings' limit plus 2, by single requests or batched ones."""
    r10, d10 = chain_of(10)
    known = list(d10.values())
    narrow = Lookups(FakeClient({"x": {}}, known), Cache("any"), {}, REV, now=NOW, def_batch=def_batch, max_closure=4)
    assert narrow.fetch_cap == 6
    assert narrow.walk_defs(r10) == set()
    assert len(narrow.defs) <= 6 and lean.closure_out(r10, narrow.defs, max_closure=4)
    wide = Lookups(FakeClient({"x": {}}, known), Cache("any"), {}, REV, now=NOW, def_batch=def_batch, max_closure=25)
    assert wide.fetch_cap == 27
    assert wide.walk_defs(r10) == set()
    assert set(wide.defs) == set(d10)
    assert lean.closure(r10, wide.defs, max_closure=25) == ([f"D{k}" for k in range(9, -1, -1)], [])
    r30, d30 = chain_of(30)
    known = list(d30.values())
    capped = Lookups(FakeClient({"x": {}}, known), Cache("any"), {}, REV, now=NOW, def_batch=def_batch, max_closure=25)
    capped.lookup(r30, empty_snapshot())
    assert capped.counts["skip:closure"] == 1 and len(capped.defs) <= 27


def test_the_definitions_walk_ends_on_an_import_cycle() -> None:
    """Eight modules in a cycle stay under a limit of 25: the walk expands each module once and ends."""
    defs = [define(f"C{k}", f"import Definitions.Def_C{(k + 1) % 8}") for k in range(8)]
    r = row(preamble="import Mathlib\nimport Definitions.Def_C0\n")
    lk = Lookups(FakeClient({"x": {}}, defs), Cache("any"), {}, REV, now=NOW, def_batch=1, max_closure=25)
    assert lk.walk_defs(r) == set()
    assert set(lk.defs) == {f"C{k}" for k in range(8)}
    assert any("import cycle" in p for p in lean.closure(r, lk.defs, max_closure=25)[1])


# ----------------------------------------------------------------------------- choosing and the proposal


def cand(name: str, source: str, cls: str = "easy", **kw: Any) -> Candidate:
    signals = {"easy": ["standard", "short_chain"], "moderate": [], "moderate-hard": ["long_chain"], "hard": []}[cls]
    x: dict[str, Any] = {
        "theorem_id": name,
        "theorem_name": name,
        "source": source,
        "flags": [],
        "parent_checked": True,
        "reuse_likely": False,
        "orphan": False,
        "closure": [],
        "rank": 1,
        "notes": [],
        "orphan_parents": [],
        "reading": {
            "class": cls,
            "signals": signals,
            "trivial": False,
            "false_risk": False,
            "checked_by": "c",
            "uncertain": False,
        },
    }
    x.update(kw)
    return cast(Candidate, x)  # only the keys the choice reads


def names(xs: list[Candidate]) -> list[str]:
    return [x["theorem_name"] for x in xs]


def test_fill_takes_one_leaf_per_source() -> None:
    cands = [cand("a1", "A"), cand("a2", "A"), cand("b1", "B"), cand("c1", "C", flags=["x"])]
    f = choose.fill(cands, size=3, reserves=1, per_source=1)
    assert names(f["default"]) == ["a1", "b1"] and f["shortfall"] == 1
    assert f["reserves"] == [] and f["moderate_hard"] == []


def test_fill_prefers_easy_over_moderate() -> None:
    # candidate order (in hand, then lookup order) decides only within a class
    cands = [cand("m1", "M", "moderate"), cand("m2", "N", "moderate"), cand("e1", "E"), cand("e2", "F")]
    f = choose.fill(cands, size=3, reserves=0, per_source=1)
    assert names(f["default"]) == ["e1", "e2", "m1"] and f["shortfall"] == 0
    # a source gives its easiest usable leaf, whichever was looked up first
    both = [cand("am", "A", "moderate"), cand("ae", "A"), cand("bm", "B", "moderate")]
    assert names(choose.fill(both, size=2, reserves=0, per_source=1)["default"]) == ["ae", "bm"]


def test_fill_takes_moderate_hard_only_for_what_easy_and_moderate_leave() -> None:
    hard = [cand(f"h{k}", f"H{k}", "moderate-hard") for k in range(4)]
    em = [cand("m1", "M", "moderate"), cand("e1", "E")]
    f = choose.fill(hard + em, size=4, reserves=0, per_source=1)
    assert names(f["default"]) == ["e1", "m1"] and names(f["moderate_hard"]) == ["h0", "h1"] and f["shortfall"] == 0
    # enough easy and moderate leaves: no moderate-hard leaf, however many there are
    full = [cand(f"e{k}", f"E{k}") for k in range(3)] + [cand("m1", "M", "moderate")]
    f = choose.fill(hard + full, size=4, reserves=0, per_source=1)
    assert names(f["default"]) == ["e0", "e1", "e2", "m1"] and f["moderate_hard"] == []
    # one leaf per source across the classes: a source's moderate-hard leaf is not a second leaf of it
    f = choose.fill([cand("e1", "E"), cand("eh", "E", "moderate-hard"), cand("h", "H", "moderate-hard")], 3, 0, 1)
    assert names(f["default"]) == ["e1"] and names(f["moderate_hard"]) == ["h"] and f["shortfall"] == 1


def test_fill_puts_non_orphans_first_within_each_class_only() -> None:
    cands = [
        cand("eo", "EO", orphan=True),
        cand("e", "E"),
        cand("mo", "MO", "moderate", orphan=True),
        cand("m", "M", "moderate"),
        cand("ho", "HO", "moderate-hard", orphan=True),
        cand("h", "H", "moderate-hard"),
    ]
    assert names(choose.fill_order(cands)) == ["e", "eo", "m", "mo", "h", "ho"]
    f = choose.fill(cands, size=3, reserves=0, per_source=1)
    assert names(f["default"]) == ["e", "eo", "m"]  # an easy orphan before a moderate non-orphan
    f = choose.fill(cands, size=6, reserves=0, per_source=1)
    assert names(f["default"]) == ["e", "eo", "m", "mo"] and names(f["moderate_hard"]) == ["h", "ho"]


def test_fill_reports_the_shortfall_when_the_three_classes_run_out() -> None:
    cands = [
        cand("e", "E"),
        cand("m", "M", "moderate"),
        cand("h", "H", "moderate-hard"),
        cand("x", "X", "hard"),  # no other class fills a place
        cand("u", "U", "moderate-hard", parent_checked=False),
        cand("r", "R", "moderate", reuse_likely=True),
    ]
    f = choose.fill(cands, size=5, reserves=2, per_source=1)
    assert names(f["default"]) == ["e", "m"] and names(f["moderate_hard"]) == ["h"]
    assert f["shortfall"] == 2 and f["reserves"] == []
    assert choose.fill([], size=0, reserves=0, per_source=1)["shortfall"] == 0


def test_fill_reserves_continue_the_fill_order_from_other_sources() -> None:
    cands = [
        cand("e1", "A"),
        cand("e2", "A"),
        cand("m1", "B", "moderate"),
        cand("m2", "C", "moderate"),
        cand("h1", "D", "moderate-hard"),
        cand("h2", "E", "moderate-hard"),
    ]
    f = choose.fill(cands, size=2, reserves=2, per_source=1)
    assert names(f["default"]) == ["e1", "m1"] and f["moderate_hard"] == []
    assert names(f["reserves"]) == ["m2", "h1"] and f["shortfall"] == 0  # never a second leaf of a taken source
    assert choose.fill(cands, size=2, reserves=0, per_source=1)["reserves"] == []


def test_fill_takes_more_easy_and_moderate_leaves_of_a_source_when_the_settings_say_so() -> None:
    cands = [
        cand("a1", "A"),
        cand("a2", "A", "moderate"),
        cand("a3", "A", "moderate"),
        cand("ah", "A", "moderate-hard"),
        cand("b1", "B", "moderate"),
        cand("c1", "C", "moderate-hard"),
        cand("c2", "C", "moderate-hard"),
        cand("d1", "D", "moderate-hard"),
    ]
    one = choose.fill(cands, size=3, reserves=0, per_source=1)
    assert names(one["default"]) == ["a1", "b1"] and names(one["moderate_hard"]) == ["c1"]
    # the second easy or moderate leaf of a source goes before a moderate-hard one; the third does not go
    two = choose.fill(cands, size=3, reserves=0, per_source=2)
    assert names(two["default"]) == ["a1", "a2", "b1"] and two["moderate_hard"] == []
    # a moderate-hard leaf is always its source's only one
    full = choose.fill(cands, size=8, reserves=0, per_source=2)
    assert names(full["moderate_hard"]) == ["c1", "d1"] and full["shortfall"] == 3
    # the trial and its reserves count together
    res = choose.fill(cands, size=1, reserves=3, per_source=2)
    assert names(res["default"]) == ["a1"] and names(res["reserves"]) == ["a2", "b1", "c1"]


def test_fill_takes_a_theorem_once_when_it_is_in_hand_and_looked_up() -> None:
    cands = [cand("a1", "A"), cand("a1", "A"), cand("b1", "B", "moderate")]
    f = choose.fill(cands, size=3, reserves=1, per_source=2)
    assert names(f["default"]) == ["a1", "b1"] and f["shortfall"] == 1 and f["reserves"] == []


def test_over_limit_names_the_sources_a_choice_takes_too_much_from() -> None:
    xs = [cand("a1", "A"), cand("a2", "A"), cand("b1", "B"), cand("c", "C", "moderate-hard")]
    assert choose.over_limit(xs, 2) == [] and choose.over_limit(xs, 1) == ["A"]
    assert choose.over_limit([*xs, cand("ch", "C", "moderate-hard"), cand("bh", "B", "moderate-hard")], 2) == ["B", "C"]


def test_write_refuses_a_choice_made_under_a_looser_limit(tmp_path: Path) -> None:
    from prove2me_agent.selection.store import write_json

    assign = {"default": [cand("a1", "A"), cand("a2", "A")], "reserves": [], "shortfall": 0}
    write_json(tmp_path / "run" / "result.json.gz", {"assign": assign, "moderate_hard": []}, indent=None)
    (tmp_path / "s.json").write_text(json.dumps(settings_dict()))  # per_source 1
    args = ["write", "--settings", str(tmp_path / "s.json"), "--run", str(tmp_path / "run"), "--state", str(tmp_path)]
    with pytest.raises(SystemExit, match=r"more leaves than selection/per_source 1 allows from: A\."):
        cli.main([*args, "--dry-run"])
    assert not (tmp_path / "run" / "dry-run").exists()


@pytest.mark.parametrize(("per_source", "leaves"), [(1, 1), (2, 2), (3, 3), (4, 3)])
def test_the_lookups_count_the_usable_leaves_the_trial_could_take(
    per_source: int, leaves: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = run_of(2, FakeClient({"x": {}}, []))
    run.settings.raw["selection"]["per_source"] = per_source
    found = [cand("a1", "A"), cand("a2", "A"), cand("a3", "A", "moderate"), cand("h", "H", "moderate-hard")]
    monkeypatch.setattr(run, "items", lambda: found)
    assert run._usable_leaves() == leaves


def test_moderate_hard_leaves_keep_their_order_within_the_class() -> None:
    unchecked = cand("unchecked", "U", "moderate-hard")
    cast(dict[str, Any], unchecked["reading"])["checked_by"] = None
    xs = [
        cand("far", "F", "moderate-hard", rank=9),
        unchecked,
        cand("near", "N", "moderate-hard", rank=2),
        cand("flagged", "G", "moderate-hard", flags=["x"]),
    ]
    assert names(choose.fill(xs, size=4, reserves=0, per_source=1)["moderate_hard"]) == ["near", "far", "unchecked"]


def run_of(size: int, client: FakeClient) -> Any:
    from prove2me_agent.selection.pipeline import Run

    d = settings_dict()
    d["selection"] |= {"leaves": size, "reserves": 0, "in_hand": {}, "mh_in_hand": {}}
    ids = [f"t{k}" for k in range(3)]
    rows: list[Any] = [
        {"theorem_id": t, "theorem_name": f"S{t}.lemma", "status": "Open", "prerank": k, "preamble": ""}
        for k, t in enumerate(ids)
    ]
    readings: Any = {f"S{t}.lemma": {"signals": ["long_chain"], "reader": "r", "checked_by": "c"} for t in ids}
    st = State(pool=rows, looked={}, taken=set(), readings=readings, yields={}, definitions={})
    run = Run(Settings.from_dict(d), st, client, readers.RecordedReader({}), Cache("any"), now=NOW, log=lambda _m: None)
    for t in ids:  # as the lookups leave a moderate-hard candidate: looked up clean, no parent check
        run.snap["subs"][t] = []
        run.snap["decomp"][t] = {"decompositions": []}
        run.snap["detail"][t] = {"status": "Open"}
        run.looked.append(t)
    return run


def test_a_short_trial_parent_checks_the_moderate_hard_leaves_it_needs() -> None:
    answers: dict[str, Any] = {f"/theorems/t{k}/missions": {"missions": []} for k in range(3)}
    client = FakeClient({"x": answers}, [])
    run = run_of(2, client)
    assert run.result()["moderate_hard"] == [] and run.result()["assign"]["shortfall"] == 2
    run.mh_fill()
    res = run.result()
    assert names(res["moderate_hard"]) == ["St0.lemma", "St1.lemma"] and res["assign"]["shortfall"] == 0
    assert client.paths == ["/theorems/t0/missions", "/theorems/t1/missions"]  # two places, two checks
    run.mh_fill()
    assert len(client.paths) == 2  # a full trial asks nothing more


def test_the_parent_checks_of_a_short_trial_go_on_past_a_failed_one_and_stop_at_the_budget() -> None:
    answers: dict[str, Any] = {f"/theorems/t{k}/missions": {"missions": []} for k in (1, 2)}  # t0's lookup fails
    client = FakeClient({"x": answers}, [])
    run = run_of(2, client)
    run.mh_fill()
    assert names(run.result()["moderate_hard"]) == ["St1.lemma", "St2.lemma"] and len(client.paths) == 3
    spent = FakeClient({"x": answers}, [], cap=0)
    run = run_of(2, spent)
    run.budget = 0
    run.mh_fill()
    assert spent.paths == [] and run.result()["assign"]["shortfall"] == 2
    # one request left is enough for a check that needs one
    last = FakeClient({"x": {"/theorems/t0/missions": {"missions": []}}}, [])
    run = run_of(1, last)
    run.budget = 1
    run.mh_fill()
    assert last.paths == ["/theorems/t0/missions"] and names(run.result()["moderate_hard"]) == ["St0.lemma"]


def test_writing_the_plans_removes_a_plan_the_proposal_no_longer_has(tmp_path: Path) -> None:
    from prove2me_agent.selection import headless

    headless.write_plans(tmp_path / "plans", {"t9.json": {"a": 1}, "t9-mh.json": {"b": 2}})
    headless.write_plans(tmp_path / "plans", {"t9.json": {"a": 3}})
    assert [p.name for p in (tmp_path / "plans").iterdir()] == ["t9.json"]
    assert json.loads((tmp_path / "plans" / "t9.json").read_text()) == {"a": 3}


def test_the_proposal_is_one_trial_and_a_leafs_lane_follows_its_class() -> None:
    def leaf(k: int, source: str, cls: str, **kw: Any) -> Candidate:
        tid = f"{k:06x}00-0000-0000-0000-000000000000"
        return cand(f"{source}.lemma", source, cls, theorem_id=tid, row={"theorem_id": tid}, created_by="c", **kw)

    cands = [
        leaf(1, "H1", "moderate-hard"),
        leaf(2, "M", "moderate"),
        leaf(3, "E", "easy", orphan=True),
        leaf(4, "H2", "moderate-hard"),
        leaf(5, "H3", "moderate-hard"),
    ]
    d = settings_dict()
    d["selection"] |= {"leaves": 3, "reserves": 1}
    d["lanes"]["default"]["case_cap_gpu_h"], d["lanes"]["moderate_hard"]["case_cap_gpu_h"] = 2.0, 2.5
    s = Settings.from_dict(d)
    f = choose.fill(cands, s.size, s.reserves, s.per_source)
    res: Any = {
        "stopped": "rows",
        "ranking": {"eligible": 5, "prescreened": {}},
        "ranked": [],
        "lookups": {},
        "requests": 0,
        "items": cands,
        "usable": [],
        "assign": {"default": f["default"], "reserves": f["reserves"], "shortfall": f["shortfall"]},
        "moderate_hard": f["moderate_hard"],
    }
    sel = proposal.selection_record(s, res, {}, NOW, dry_run=True)
    assert [x["source"] for x in sel["leaves"]] == ["E", "M"] and [x["source"] for x in sel["moderate_hard"]] == ["H1"]
    assert sel["filled"] == {"easy": 1, "moderate": 1, "moderate-hard": 1} and sel["shortfall"] == 0
    assert sel["rules"]["leaves"] == 3 and sel["rules"]["fill_order"] == ["easy", "moderate", "moderate-hard"]
    assert sel["rules"]["max_closure"] == s.max_closure  # the trial writer checks the leaves against it again
    assert [(x["source"], x["lane"]) for x in sel["reserves"]] == [("H2", "hard-reserve")]
    plans = proposal.plans(s, sel)
    lane, mh = plans[f"t{s.trial}.json"], plans[f"t{s.trial}-mh.json"]
    # the cap is the class's lane's, wherever the leaf stands in the fill; the run order is harder first
    assert lane["case_cap"] == {"gpu_h": 2.0} and mh["case_cap"] == {"gpu_h": 2.5}
    assert list(lane["blocks"][1]["classes"].values()) == ["moderate", "easy"]
    assert list(mh["blocks"][0]["classes"].values()) == ["moderate-hard"]
    assert list(lane["blocks"][1]["orphans"]) == [sel["leaves"][0]["leaf_id"]]
    assert lane["per_source"] == s.per_source == 1 and sel["rules"]["per_source"] == 1
    md = proposal.markdown(sel)
    assert "moderate-hard, one leaf per source: 1 easy" in md
    two = {**sel, "rules": {**sel["rules"], "per_source": 2}}
    assert "moderate-hard, at most 2 easy or moderate leaves per source: 1 easy" in proposal.markdown(two)
    assert "## Leaves (3 of 3, shortfall 0)" in md and "1 easy, 1 moderate, 1 moderate-hard." in md
    rows = [ln for ln in md.splitlines() if ln.startswith("| p2m-")]
    assert [ln.split(" | ")[2] for ln in rows] == ["easy", "moderate", "moderate-hard", "moderate-hard"]
    assert rows[0].endswith("| orphan |") and rows[3].endswith("| reserve |")
    short = proposal.selection_record(
        Settings.from_dict(d | {"selection": d["selection"] | {"leaves": 9}}), res, {}, NOW, True
    )
    assert short["shortfall"] == 6 and "(3 of 9, shortfall 6)" in proposal.markdown(short)
    # the compute: each part at its lane's cap, in GPU-h under a minute scaffold, the plans' texts as they were
    assert [(p["part"], p["leaves"], p["scaffolds"]) for p in sel["compute"]] == [
        ("calibration leaf", 1, ["v21"]),
        ("default lane", 2, ["v21"]),
        ("moderate-hard leaves", 1, ["v21"]),
    ]
    assert "## Compute" in md and "- default lane: 2 leaves on v21, case cap 2.0 GPU-h of model time" in md
    assert "completion tokens expected" not in md and "- total, 4 leaves: about 8.0 GPU-h expected" in md
    assert lane["text"].endswith("(the default lane) and the calibration leaf.")
    assert mh["text"] == f"Trial {s.trial}'s moderate-hard leaves (1) on scaffold v21."
    # a scaffold that counts completion tokens: its caps in tokens in the proposal and in its plans' texts
    td = json.loads(json.dumps(d))
    for ln in ("default", "moderate_hard"):
        td["lanes"][ln]["scaffold"] = "v28"
    t = Settings.from_dict(td)
    tsel = proposal.selection_record(t, res, {}, NOW, dry_run=True)
    tmd = proposal.markdown(tsel)
    assert (
        "- default lane: 2 leaves on v28, case cap 2.0 GPU-h read as 360,000 completion tokens (630,000 with the "
        "extension to 3.5 GPU-h); time backstop 4.0 GPU-h of model time (7.0 with the extension)"
    ) in tmd
    assert "- total, 4 leaves: about 1,440,000 completion tokens expected" in tmd
    assert "- the bench budget, 2,700,000 completion tokens" in tmd
    tplans = proposal.plans(t, tsel)
    assert tplans[f"t{t.trial}.json"]["text"].endswith(
        "Scaffold v28 counts its caps in completion tokens: the default lane's case cap is 2.0 GPU-h (360,000 "
        "completion tokens under v28)."
    )
    assert tplans[f"t{t.trial}-mh.json"]["text"].endswith(
        "a leaf's case cap is 2.5 GPU-h (450,000 completion tokens under v28)."
    )
    only_mh = proposal.plans(t, {**tsel, "leaves": []})[f"t{t.trial}.json"]
    assert only_mh["text"] == (
        f"Trial {t.trial} also runs the calibration leaf on scaffold v28 at 1.5 GPU-h (270,000 completion tokens under "
        "v28), the control across trials."
    )
    assert proposal.plans(s, {**sel, "leaves": []})[f"t{s.trial}.json"]["text"] == (
        f"Trial {s.trial} also runs the calibration leaf on scaffold v21 at 1.5 GPU-h, the control across trials."
    )


def test_leaf_id_and_shortlist() -> None:
    assert proposal.leaf_id("abcdef12-0000", {}) == "p2m-abcdef"
    assert proposal.leaf_id("abcdef12-0000", {"p2m-abcdef": "other"}) == "p2m-abcdef12"
    assert proposal.shortlist_problems(["t"], empty_snapshot(), NOW, "any")
    lk = Lookups(
        FakeClient(
            {
                "x": {
                    "/theorems/t": {"status": "Open"},
                    "/theorems/t/submissions?limit=50": {"submissions": []},
                    "/theorems/t/decompositions": {"decompositions": []},
                }
            },
            [],
        ),
        Cache("any"),
        {},
        REV,
        now=NOW,
        max_closure=lean.MAX_CLOSURE,
    )
    snap = empty_snapshot()
    assert lk.refresh([{"theorem_id": "t", "theorem_name": "T"}], snap) == []
    assert proposal.shortlist_problems(["t"], snap, NOW, "any") == []
    assert proposal.shortlist_problems(["t"], snap, "2026-12-10T15:00:00", "any")


# ----------------------------------------------------------------------------- settings and state


def settings_dict():
    from pathlib import Path

    return json.loads((Path(__file__).parents[2] / "examples" / "settings.json").read_text())


def test_settings_schema() -> None:
    s = Settings.from_dict(settings_dict())
    assert s.size == 20 and s.target == 20 + s.reserves and s.rule == "accepted_or_pending"
    assert s.budget() == min(2300, 5800)
    d = settings_dict()
    d["selection"]["leaves"] = -1
    with pytest.raises(SettingsError, match=r"^selection/leaves: "):
        Settings.from_dict(d)
    d = settings_dict()
    d["selection"]["in_hand"] = dict(list(d["selection"]["mh_in_hand"].items())[:1])
    with pytest.raises(SettingsError, match="both"):
        Settings.from_dict(d)


def test_the_closure_limit_is_a_setting_with_the_old_default() -> None:
    d = settings_dict()
    d["selection"].pop("max_closure", None)
    assert Settings.from_dict(d).max_closure == lean.MAX_CLOSURE == 4
    d["selection"]["max_closure"] = 25
    assert Settings.from_dict(d).max_closure == 25
    d["selection"]["max_closure"] = 25.0  # an integer to the schema
    assert type(Settings.from_dict(d).max_closure) is int
    d["selection"]["max_closure"] = 0
    with pytest.raises(SettingsError, match=r"^selection/max_closure: "):
        Settings.from_dict(d)


def test_the_settings_types_list_the_keys_the_schema_does() -> None:
    # every key of the schema is a key of the type, and required in one exactly when it is in the other
    def keys(td: Any) -> tuple[set[str], set[str]]:
        hints = get_type_hints(td, include_extras=True)
        return set(hints), {k for k, v in hints.items() if get_origin(v) is not NotRequired}

    sch = settings.schema()
    top, lane = sch["properties"], sch["$defs"]["lane"]
    mh = top["lanes"]["properties"]["moderate_hard"]
    for td, part in (
        (settings.SettingsDoc, sch),
        (settings.EnvironmentSettings, top["environment"]),
        (settings.SelectionSettings, top["selection"]),
        (settings.LanesSettings, top["lanes"]),
        (settings.LaneSettings, lane),
        (settings.LaneAb, lane["properties"]["ab"]),
        (settings.CalibrationLaneSettings, top["lanes"]["properties"]["calibration"]),
        (settings.CalibrationSettings, top["calibration"]),
        (settings.PlanSettings, top["plan"]),
    ):
        # the keys of the earlier two-lane settings are in the schema (the runtime still posts such a file) and
        # not in the types: the selection refuses a file that holds one
        props = set(part["properties"]) - ({"lane"} if td is settings.SelectionSettings else set())
        required = set(part["required"]) | set(part.get("else", {}).get("required", []))
        assert keys(td) == (props, required), td.__name__
    assert keys(settings.ModerateHardLaneSettings) == (
        set(lane["properties"]) | (set(mh["properties"]) - {"leaves"}),
        set(lane["required"]) | set(mh["required"]),
    )
    assert top["selection"]["else"] == {"required": ["leaves", "per_source"]} and "leaves" not in mh["required"]


@pytest.mark.parametrize("key", ["leaves", "own_accounts", "per_ns", "per_source", "platform_broken"])
def test_settings_without_a_selection_key_fail_and_name_it(key: str) -> None:
    d = settings_dict()
    del d["selection"][key]
    with pytest.raises(SettingsError) as e:
        Settings.from_dict(d)
    assert str(e.value) == f"selection: '{key}' is a required property"


def test_settings_read_the_keys_as_given() -> None:
    d = settings_dict()
    d["selection"] |= {"own_accounts": ["us", "us-too"], "per_ns": 2, "platform_broken": {}}
    s = Settings.from_dict(d)
    assert s.own_accounts == frozenset({"us", "us-too"}) and s.per_ns == 2 and s.platform_broken == frozenset()
    assert Settings.from_dict(settings_dict()).own_accounts == frozenset()  # an explicit [] is "none"


@pytest.mark.parametrize("lane", ["default", "moderate_hard"])
def test_settings_lanes_reject_unknown_keys(lane: str) -> None:
    d = settings_dict()
    d["lanes"][lane]["leaf_count"] = 3
    with pytest.raises(SettingsError, match=rf"^lanes/{lane}: .*'leaf_count' was unexpected"):
        Settings.from_dict(d)


def two_lane_dict() -> dict[str, Any]:
    """Settings as they were written for two separately sized lanes."""
    d = settings_dict()
    d["selection"]["lane"] = d["selection"].pop("leaves")
    del d["selection"]["per_source"]
    d["lanes"]["moderate_hard"]["leaves"] = 8
    return d


def test_two_lane_settings_are_refused_with_what_to_write_instead() -> None:
    with pytest.raises(SettingsError) as e:
        Settings.from_dict(two_lane_dict())
    assert str(e.value).startswith("selection/lane and lanes/moderate_hard/leaves: settings for two separately sized")
    assert "give selection/leaves" in str(e.value) and "easy first, then moderate, then moderate-hard" in str(e.value)
    d = settings_dict()  # the new size with a left-over lane size is not read as either
    d["lanes"]["moderate_hard"]["leaves"] = 8
    with pytest.raises(SettingsError, match=r"^lanes/moderate_hard/leaves: .* remove it and give selection/leaves"):
        Settings.from_dict(d)
    d = settings_dict()
    d["selection"]["lane"] = 14
    with pytest.raises(SettingsError, match=r"^selection/lane: "):
        Settings.from_dict(d)


def test_two_lane_settings_are_still_a_valid_file_for_the_runtime() -> None:
    # a trial approved under them is posted from that file: the schema takes either shape, never a mix or neither
    v = jsonschema.Draft202012Validator(settings.schema())

    def errors(d: dict[str, Any]) -> list[Any]:
        return list(v.iter_errors(d))  # pyright: ignore[reportUnknownMemberType] - jsonschema's own overloads

    assert errors(two_lane_dict()) == [] and errors(settings_dict()) == []
    mixed = two_lane_dict()
    mixed["selection"]["leaves"] = 20
    assert [list(e.path) for e in errors(mixed)] == [["selection"]]
    neither = settings_dict()
    del neither["selection"]["leaves"]
    assert [e.message for e in errors(neither)] == ["'leaves' is a required property"]


def test_settings_lane_keys() -> None:
    d = settings_dict()
    d["lanes"]["default"]["leaves"] = 3
    with pytest.raises(SettingsError, match=r"^lanes/default: .*'leaves' was unexpected"):
        Settings.from_dict(d)
    d = settings_dict()
    del d["lanes"]["moderate_hard"]["campaign_part"]
    with pytest.raises(SettingsError, match=r"^lanes/moderate_hard: 'campaign_part' is a required property"):
        Settings.from_dict(d)


def test_state_eligible_caps_namespaces(tmp_path: Path) -> None:
    pool = [{"theorem_id": f"t{k}", "theorem_name": f"P.l{k}", "prerank": k} for k in range(6)]
    st = State(pool, {"x": "P.old"}, {"t5"}, {}, {}, {}, tmp_path)
    assert [r["theorem_id"] for r in st.eligible(3, 8)] == ["t0", "t1"]  # 3 a namespace, one looked up before
    st.readings = {"P.old": {"signals": ["standard", "short_chain"], "checked_by": "c"}}  # a proven namespace
    assert [r["theorem_id"] for r in st.eligible(3, 8)] == ["t0", "t1", "t2", "t3", "t4"]
    st.save()
    assert State.load(tmp_path).looked == {"x": "P.old"}


# ----------------------------------------------------------------------------- the prove2me client


def test_client_paces_backs_off_and_caps() -> None:
    sent: list[tuple[str, str]] = []
    slept: list[float] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Answer:
        sent.append((method, url))
        if method == "POST":
            return 200, json.dumps({"access_token": "tok", "expires_at": 10_000}).encode()
        return (429, b"slow down") if len(sent) == 2 else (200, b'{"x": 1, "email": "a@b.c"}')

    c = api.Prove2meClient("https://p.example/api", "key", transport=transport, sleep=slept.append, clock=lambda: 0)
    assert c.get("/x") == (200, {"x": 1, "email": "[REDACTED]"})
    assert c.n429 == 1 and 60 in slept and c.requests == 3
    assert "key" not in repr(c)
    capped = api.Prove2meClient(
        "https://p.example/api", "key", cap=2, transport=transport, sleep=slept.append, clock=lambda: 0
    )
    with pytest.raises(api.BudgetSpent):
        capped.get("/x")
        capped.get("/y")


def test_selection_client_paces_at_a_fifth_of_a_second_and_keeps_retry_after() -> None:
    slept: list[float] = []
    answers: list[Answer] = [(429, b"slow down", "120"), (200, b"{}")]

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Answer:
        if method == "POST":
            return 200, json.dumps({"access_token": "tok", "expires_at": 10_000}).encode()
        return answers.pop(0)

    c = api.Prove2meClient("https://p.example/api", "key", transport=transport, sleep=slept.append, clock=lambda: 0)
    assert c.get("/x") == (200, {})
    assert slept == [0.2, 120.0, 0.2]  # the pace, the 429's Retry-After (over the 60 s wait), the pace


def test_the_type_check_baseline_is_empty() -> None:
    """No type error is tolerated: a baseline file with entries would hide the errors it lists."""
    root = Path(__file__).resolve().parents[2]
    assert json.loads((root / ".basedpyright" / "baseline.json").read_text()) == {"files": {}}
