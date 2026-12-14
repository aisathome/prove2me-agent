# SPDX-License-Identifier: Apache-2.0
# pyright: strict
"""The named steps of the runtime's long functions, each alone: what one step decides, without the steps around it.
The functions as a whole are held by their own tests (test_runtime_verdicts.py, test_runtime_v23.py,
test_runtime_post.py, test_runtime_worker.py) and by the replays in tests/regression."""

from __future__ import annotations

import dataclasses
import itertools
from pathlib import Path
from typing import Any, get_args

import pytest
from lean_fake import FakeLean

from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime.check import outline as O
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.scaffold import HypCarry, ScaffoldName, SourceExtract

Json = dict[str, Any]

LEAF: Json = {
    "id": "t1-ex-s1",
    "slug": "ex",
    "theorem_name": "add_zero_example",
    "preamble": "import Mathlib\n",
    "formal_statement": "theorem add_zero_example (n : ℕ) (hn : 0 < n) : n + 0 = n := by\n  sorry\n",
    "closure": [],
    "trial": "t1",
}
OUTLINE = """import Mathlib

theorem step1 (n : ℕ) : n ≤ n + 1 := by
  sorry

theorem step2 (m : ℕ) : m = m := by
  sorry

theorem solution (n : ℕ) (hn : 0 < n) : n + 0 = n := by
  have h := step1 n
  have h2 := step2 n
  simpa using h
"""
SIGS = ["(n : ℕ) : n ≤ n + 1", "(m : ℕ) : m = m"]
NO_STATEMENT = "(n✝ : ℕ) : n✝ ≤ n✝ + 1"  # an inaccessible name: Lean printed nothing usable for the hole
NOT_ALONE = "(n : ℕ) : BAD n"  # the fake's compile error: the printed statement does not compile alone


class NoIndex:
    def enrich_hole(self, hl: Json, lf: Json, *, own_paper: bool, plain_only: bool) -> Json:
        return {**hl, "fp": None}


@pytest.fixture(autouse=True)
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(X, "now", lambda: "2000-01-01T00:00:00Z")


def extraction(tmp: Path, lean: FakeLean, sc: ScaffoldName = "v22", **kw: Any) -> X.Outline:
    """An outline's extraction with Lean faked, under scaffold `sc`'s features."""
    tick = itertools.count()
    ck = V.Checker(
        lean=lean,
        work=tmp / "work",
        env_key="env1",
        build_timeout_s=600,
        clock=lambda: float(next(tick)),
        stamp=lambda: "stamp",
    )
    limits = scaffold.load(sc).outline
    (tmp / "outline").mkdir(parents=True, exist_ok=True)
    return X.Outline(
        lf=V.Leaf.from_json({**LEAF, "v5_role": "skeleton"}).json,
        ops=O.checker_ops(ck),
        led=Ledger(DirStore(tmp / "bucket"), "env1"),
        index=NoIndex(),
        out=tmp / "outline",
        trial="t1",
        gen=1,
        task="t1-ex-s1",
        min_holes=kw.pop("min_holes", 2),
        clock=ck.clock,
        source=limits.source_extract,
        hyp_carry=limits.hyp_carry,
        **kw,
    )


def fates(o: X.Outline) -> tuple[list[Json], list[X.Fate]]:
    x = X.cut(o, OUTLINE)
    steps = [X.hole_step(o, x, h) for h in x.found]
    return [row for row, _ in steps], [fate for _, fate in steps]


# ----------------------------------------------------------------------------- extract.outline


def test_each_hole_ends_one_way_and_its_row_says_the_same(tmp_path: Path) -> None:
    rows, got = fates(extraction(tmp_path, FakeLean(sigs=list(SIGS))))
    assert got == ["open", "open"]
    assert [(r["kind"], r["status"]) for r in rows] == [("lemma", "open")] * 2
    assert list(rows[0]) == [
        *("index", "line", "offset", "position", "why", "goal", "kind", "status"),
        *("key", "sig", "levels", "block", "formalpedia", "leaf", "plausible", "prepass"),
    ]
    lean = FakeLean(sigs=list(SIGS), closes={"rfl"})
    o = extraction(tmp_path / "closed", lean)
    rows, got = fates(o)
    assert got == ["closed", "closed"] and rows[0]["reused"] == "prepass:rfl"
    rows, got = fates(o)  # the same statements again: the ledger has their proofs, and nothing is run for them
    assert got == ["ledger", "ledger"]
    assert rows[0]["reused"] == "ledger" and rows[0]["by"] == "prepass:rfl" and "prepass" not in rows[0]
    rows, got = fates(extraction(tmp_path / "false", FakeLean(sigs=list(SIGS), counterexample=True)))
    assert got == ["false", "false"] and rows[0]["status"] == "false" and "prepass" not in rows[0]
    assert set(got) <= set(get_args(X.Fate))


def test_a_step_proved_in_another_context_ends_there(tmp_path: Path) -> None:
    o = extraction(tmp_path, FakeLean(sigs=list(SIGS)))
    rows, _ = fates(o)
    other = "0" * 64
    o.led.put_statement(other, {"key": other, "sig_key": rows[1]["leaf"]["hole"]["sig_key"], "leaf": {}})
    o.led.put_proof(other, {"text": "import Mathlib\n\ntheorem solution (m : ℕ) : m = m := rfl\n", "by": "model"})
    rows, got = fates(o)
    assert got == ["open", "elsewhere"]
    assert rows[1]["reused"] == "same statement elsewhere" and rows[1]["by"] == "model" and "plausible" not in rows[1]


@pytest.mark.parametrize(
    ("printed", "why"),
    [
        (NOT_ALONE, "the statement does not compile alone (compile_error)"),
        (NO_STATEMENT, "the statement holds a `sorry`, a metavariable or an inaccessible name"),
    ],
)
def test_a_step_without_a_printed_statement_is_in_place_or_cut_by_its_source(
    tmp_path: Path, printed: str, why: str
) -> None:
    """The one point where the scaffolds differ in a hole's steps: v22 leaves the step in place, v23 tries its
    source text there, and from then on the step runs like any other."""
    rows, got = fates(extraction(tmp_path / "v22", FakeLean(sigs=[printed, SIGS[1]]), "v22"))
    assert got == ["inplace", "open"]
    assert (rows[0]["kind"], rows[0]["why"]) == ("inplace", why) and "source" not in rows[0] and "leaf" not in rows[0]
    o = extraction(tmp_path / "v23", FakeLean(sigs=[printed, SIGS[1]], closes={"rfl"}), "v23")
    rows, got = fates(o)
    assert got == ["closed", "closed"]
    assert rows[0]["why"] is None and rows[0]["sig"] == SIGS[0]
    assert rows[0]["source"] == {"why": why, "sig": SIGS[0], "ok": True, "outcome": "axioms"}
    assert o.led.statement(rows[0]["key"]) is not None
    rows, got = fates(o)  # the source statement's proof is in the ledger now
    assert got == ["ledger", "ledger"] and rows[0]["why"] is None and rows[0]["source"]["ok"]


def test_a_hole_in_a_definition_stays_in_place(tmp_path: Path) -> None:
    text = OUTLINE.replace("theorem step2 (m : ℕ) : m = m", "instance step2 (m : ℕ) : Inhabited ℕ")
    for sc in get_args(ScaffoldName):
        o = extraction(tmp_path / sc, FakeLean(sigs=list(SIGS)), sc)
        x = X.cut(o, text)
        row, fate = X.hole_step(o, x, x.found[1])
        assert fate == "inplace" and row["why"] == "in a definition, not a theorem" and "key" not in row


def test_the_dry_assembly_has_one_more_compile_for_switched_steps() -> None:
    assert X.dry_tries(None) == X.DRY_TRIES == 3
    assert X.dry_tries(SourceExtract(strip_private=True)) == 4


def test_the_dry_assembly_keeps_the_steps_that_fit(tmp_path: Path) -> None:
    o = extraction(tmp_path, FakeLean(sigs=list(SIGS)))
    x = X.cut(o, OUTLINE)
    rows = [X.hole_step(o, x, h)[0] for h in x.found]
    base, lemmas = X.dry_assemble(o, x, rows)
    assert lemmas == 2 and base != OUTLINE and all(r["block"] in base for r in rows)
    assert X.dry_assemble(o, x, []) == (OUTLINE, 0)  # no lemma step: nothing is compiled
    assert not (o.out / "dry2").exists()

    tried: list[Path] = []

    def never(lf: Json, text: str, out: Path) -> Json:
        tried.append(out)
        return {"ok": False, "outcome": "compile_error", "output": "", "rel": ""}

    failing = dataclasses.replace(o, ops=dataclasses.replace(o.ops, verify=never))
    rows[1].update(status="proved", reused="prepass:rfl")
    assert X.dry_assemble(failing, x, rows) == (OUTLINE, 0)
    assert [p.name for p in tried] == ["dry1"]  # Lean pointed at no block: every step leaves at once
    assert [r["kind"] for r in rows] == ["inplace", "inplace"]
    assert rows[0]["why"] == "its application does not elaborate in the outline (compile_error)"
    assert rows[1]["status"] == "open" and rows[1]["unfaithful"] == {"status": "proved", "reused": "prepass:rfl"}


def test_the_manifest_counts_its_rows(tmp_path: Path) -> None:
    o = extraction(tmp_path, FakeLean(sigs=list(SIGS)))
    o = dataclasses.replace(o, lf={**o.lf, "platform_imports": ["Theorems.Foo"]})
    x = X.cut(o, OUTLINE)
    rows: list[Json] = [
        {"kind": "lemma", "prepass": {"by": "rfl", "s": 1.26}, "plausible": {"false": False, "s": 2.0}},
        {"kind": "lemma", "prepass": {"by": None, "s": 1.0}, "plausible": {"false": True, "s": 0.5}},
        {"kind": "inplace", "prepass": {"by": "simp", "s": 9.0}, "unfaithful": {"status": "proved"}},
        {"kind": "inplace"},
    ]
    m = X.manifest(o, x, rows, "base text", 2)
    assert (m["n"], m["lemmas"], m["inplace"], m["base"], m["outline"]) == (2, 2, 2, "base text", OUTLINE)
    assert m["prepass"] == {"tried": 2, "closed": 1, "s": 2.3, "by": {"rfl": 1}, "unfaithful": 1}
    assert m["plausible"] == {"tried": 2, "false": 1, "s": 2.5}
    assert m["platform_imports"] == ["Theorems.Foo"] and "rejected" not in m and "fp" not in m
    assert list(m)[:17] == [
        *("v", "trial", "leaf", "task", "gen", "env", "slug", "outline_sha256", "outline", "base", "holes", "n"),
        *("lemmas", "inplace", "at", "prepass", "spec"),
    ]


def test_the_hypothesis_carry_is_asked_last_and_only_by_a_scaffold_that_declares_it(tmp_path: Path) -> None:
    rows: list[Json] = [{"index": 0, "kind": "lemma", "status": "open", "sig": "(n : ℕ) : n ≤ n + 1"}]
    v22 = extraction(tmp_path / "v22", FakeLean(), "v22")
    assert v22.hyp_carry is None and X.hyp_refusal(v22, OUTLINE, rows, None) is None
    v23 = extraction(tmp_path / "v23", FakeLean(), "v23", round_at=X.RoundAt(round=1, last=False))
    assert isinstance(v23.hyp_carry, HypCarry)
    gate: Json = {"rule": "too_few"}
    assert X.hyp_refusal(v23, OUTLINE, rows, gate) is gate  # refused already: the carry is not asked
    assert not (v23.out / X.HYP_CARRY_JSON).exists()
    sent = X.hyp_refusal(v23, OUTLINE, rows, None)
    assert sent is not None and sent["rule"] == "hyp_carry" and (v23.out / X.HYP_CARRY_JSON).exists()


def test_the_decision_asks_each_rule_until_one_refuses(tmp_path: Path) -> None:
    def decided(o: X.Outline) -> Json:
        x = X.cut(o, OUTLINE)
        rows = [X.hole_step(o, x, h)[0] for h in x.found]
        m = X.manifest(o, x, rows, OUTLINE, 2)
        X.decide(o, x, m)
        return m

    m = decided(extraction(tmp_path / "ok", FakeLean(sigs=list(SIGS))))
    assert m["rejected"] is None and "all_closed" not in m
    m = decided(extraction(tmp_path / "few", FakeLean(sigs=list(SIGS)), min_holes=3))
    assert m["rejected"]["rule"] == "too_few"
    m = decided(extraction(tmp_path / "off", FakeLean(sigs=list(SIGS)), min_holes=0))
    assert m["rejected"] is None  # no gate for a task without `outline_min_holes`; a known-false step still refuses
    last = X.RoundAt(round=1, last=False)
    m = decided(extraction(tmp_path / "carry", FakeLean(sigs=list(SIGS)), "v23", round_at=last))
    assert m["rejected"]["rule"] == "hyp_carry" and m["rejected"]["holes"] == [0]
    m = decided(extraction(tmp_path / "carry-few", FakeLean(sigs=list(SIGS)), "v23", min_holes=3, round_at=last))
    assert m["rejected"]["rule"] == "too_few" and not (tmp_path / "carry-few" / "outline" / X.HYP_CARRY_JSON).exists()
