# SPDX-License-Identifier: Apache-2.0
"""The features scaffold v23 added, under v27 (the oldest running scaffold that has them; v23 is retired), on small
invented ledgers: each one its declaration turns on (extraction by source text, lemma
steps beside the in-place task, the hypothesis carry, the pre-check's patch round, a claim that a step is false
anywhere in the notes, the awake ceiling, the targeted extension, the second try's A/B, the depth gate) and the rule
log every one of them writes. v22 declares each one off; its replays stay as they were (tests/regression)."""

from __future__ import annotations

import copy
import dataclasses
import json
import unittest.mock
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import jsonschema
import pytest

from prove2me_agent.runtime import prompts, rounds, runner, scaffold, session, spec, watches
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import record as RC
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import seed as SD
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.scaffold import HypCarry, SourceExtract
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
LEAF = "p2m-abc123"
TRIAL = "t9"
SKEL1 = f"{TRIAL}-{LEAF}-s1"
SIGS = ("(n : ℕ) : n + 0 = n", "(n : ℕ) : 0 + n = n", "(n : ℕ) : n * 1 = n")
OUTLINE = (
    "import Mathlib\n\ntheorem s1 (n : ℕ) : n + 0 = n := by\n  sorry\n\n"
    "-- riskiest\ntheorem s2 (n : ℕ) : 0 + n = n := by\n  sorry\n\n"
    "theorem solution (n : ℕ) : n + 0 = 0 + n := by\n  rw [s1, s2]\n"
)


def spec_(role: str = "skeleton", gen: int = 1, task: str = SKEL1, sc: str = "v27", **kw: Any) -> ModelRun:
    v5: Json = {"role": role, "gen": gen, "task": task, **kw.pop("v5", {})}
    return cast(
        ModelRun,
        {
            "v": 2,
            "scaffold": sc,
            "trial": TRIAL,
            "leaf": "N01",
            "leaf_id": LEAF,
            "group": "g1",
            "theorem": "Ex.thm",
            "selection": "sel1",
            "order": 4,
            "task": task,
            "date": "2000-01-01",
            "caps": {"steps": 90, "minutes": 60, "fix_rounds": 2, "fix_steps": 40, "fix_minutes": 20},
            "v5": v5,
            **kw,
        },
    )


def row(gen: int, i: int, **kw: Any) -> Json:
    key = f"{gen:x}{i:x}" + "a" * 14
    hl: Json = {"hole": {"drop": [], "sig": SIGS[i], "sig_key": f"sig{i}", "key": key}, "extra_defs": {}}
    return {
        "index": i,
        "kind": "lemma",
        "status": "open",
        "key": key,
        "sig": SIGS[i],
        "goal": f"⊢ {SIGS[i]}",
        "block": f"B0{i + 1}",
        "line": 3 + 4 * i,
        "leaf": hl,
        **kw,
    }


def manifest(led: Ledger, gen: int = 1, n: int = 2, commit: bool = True, **kw: Any) -> Json:
    rows: list[Json] = kw.pop("holes", None) or [row(gen, i) for i in range(n)]
    m: Json = {
        "v": 1,
        "trial": TRIAL,
        "leaf": LEAF,
        "task": f"{TRIAL}-{LEAF}-s{gen}",
        "gen": gen,
        "env": "env",
        "slug": "ex",
        "outline": OUTLINE,
        "base": "import Mathlib\n",
        "holes": rows,
        "n": len(rows),
        "lemmas": sum(r["kind"] == "lemma" for r in rows),
        "inplace": sum(r["kind"] != "lemma" for r in rows),
        "at": "2000-01-01T00:00:00Z",
        "spec": RC.manifest_spec(spec_()),
        **kw,
    }
    if commit:
        led.put_manifest(TRIAL, LEAF, gen, m)
    return m


def record(
    spec: Json, tid: str, title: str, order: int, role: ST.SpecRole, *, gen: int | None = None, **kw: Any
) -> Json:
    outline = gen is not None and tid != ST.skel_id(cast(ModelRun, spec), gen)
    labels: Json = {"trial": spec["trial"], **({"outline": str(gen)} if outline else {})}
    return {"id": tid, "title": title, "order": order, "role": role, "spec": spec, "labels": labels}


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return Ledger(DirStore(tmp_path / "bucket"), "env")


@pytest.fixture(autouse=True)
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(f"2000-01-01T00:{m:02d}:00Z" for m in range(1, 60))
    monkeypatch.setattr(E, "now", lambda: next(clock))


def ids(tasks: list[Json]) -> list[str]:
    return [str(t["id"]) for t in tasks]


def attempt(led: Ledger, key: str, task: str, **kw: Any) -> None:
    led.add_attempt(key, task, {"task": task, "trial": TRIAL, "leaf": "N01", "gen": 1, "model_min": 10.0, **kw})


def prove(led: Ledger, i: int, gen: int = 1, trial: str = TRIAL) -> None:
    """Step i proved by its hole task (the ledger's proof and the task's `proved` attempt)."""
    key, task = row(gen, i)["key"], ST.hole_task_id(f"{trial}-{LEAF}-s{gen}", i)
    led.put_proof(key, {"text": "p", "task": task})
    led.add_attempt(key, task, {"task": task, "trial": trial, "leaf": "N01", "gen": gen, "outcome": "proved"})


def prepass_prove(led: Ledger, i: int, gen: int = 1) -> None:
    """Step i closed by the outline's pre-pass (a proof `by` a pre-pass tactic, no task's attempt)."""
    led.put_proof(row(gen, i)["key"], {"text": "p", "task": f"{TRIAL}-{LEAF}-s{gen}", "by": "prepass:simp"})


def rules(led: Ledger, rule: str | None = None) -> list[Json]:
    return [r for r in RL.lines(led, TRIAL, LEAF) if rule is None or r["rule"] == rule]


# ----------------------------------------------------------------------------- the declaration


def test_v27_is_v22_with_v23s_features_on() -> None:
    v22, v23 = scaffold.load("v22"), scaffold.load("v27")
    assert v22.outline.source_extract is None and v23.outline.source_extract == SourceExtract(strip_private=True)
    assert (v22.lemmas_beside_inplace, v23.lemmas_beside_inplace) == (False, True)
    assert v22.outline.hyp_carry is None and v23.outline.hyp_carry == HypCarry(texts=1, shown=8)
    assert v22.precheck_patch is None and v23.precheck_patch is not None
    assert v23.precheck_patch.verdicts == ("false", "doubtful")
    assert (v22.false_claim_notes, v23.false_claim_notes) == ("first_line", "anywhere")
    assert v22.extension is None and v23.extension is not None and v23.extension.total_gpu_h == 3.5
    assert v22.second_try.mode == "blank" and v22.second_try.minutes is None
    assert (v23.second_try.mode, v23.second_try.minutes) == ("ab", 15)
    assert (v22.rule_log, v23.rule_log) == (False, True)
    assert v22.depth_gate is None and v23.depth_gate is not None and v23.depth_gate.minutes == 13
    d22, d23 = scaffold.declaration("v22"), scaffold.declaration("v27")
    same = {k for k in d22 if d22[k] == d23[k]}
    assert set(d22) - same == {
        "scaffold",
        "messages",
        "texts",
        "source_extract",
        "lemmas_beside_inplace",
        "hyp_carry",
        "precheck_patch",
        "false_claim_notes",
        "active_ceiling",
        "extension",
        "second_try",
        "rule_log",
        "depth_gate",
        "first_step_stop",  # v26's first-step rule
        "resume",  # v24's, with v25's depth-first order
        "depth_first",
        "earlier_outlines",  # v26's
        "first_outline_stop",
        "try_scope",
        "precheck_defs",  # v27's
        "step_floors",
    }


def test_the_second_try_declares_its_cap_and_seed_for_ab_only() -> None:
    d = copy.deepcopy(scaffold.declaration("v27"))
    d["second_try"] = {"mode": "ab", "minutes": 15}
    with pytest.raises(scaffold.ScaffoldError, match="second_try"):
        scaffold.from_dict(d)
    d["second_try"] = {"mode": "blank", "minutes": 15}
    with pytest.raises(scaffold.ScaffoldError, match="second_try"):
        scaffold.from_dict(d)
    del d["second_try"]
    with pytest.raises(scaffold.ScaffoldError, match="second_try"):
        scaffold.from_dict(d)


def test_a_task_spec_may_name_v23_and_its_arm() -> None:
    from test_runtime_units import SPECS

    doc = copy.deepcopy(SPECS["hole"])
    doc["scaffold"] = "v27"
    doc["v5"].update(arm="B", seed_last=True, seed_from="t9-p2m-0a1b2c-s1-h01")
    with pytest.raises(spec.SpecError, match=r"pins\.scaffold"):  # the pin must name the same scaffold
        spec.check(doc)
    doc["pins"]["scaffold"] = "v27"
    assert spec.check(doc).scaffold == "v27"
    doc["v5"]["arm"] = "C"
    with pytest.raises(spec.SpecError, match="arm"):
        spec.check(doc)


def test_the_awake_ceiling_for_the_harness() -> None:
    v22, v23 = scaffold.load("v22"), scaffold.load("v27")
    assert [session.awake_ceiling(v22, m) for m in (10, 30, 60)] == [3, 3, 3]
    assert [session.awake_ceiling(v23, m) for m in (10, 30, 60)] == [8, 8, 8]
    d = copy.deepcopy(scaffold.declaration("v27"))
    d["active_ceiling"] = {"factor": 3, "plus_min": 45, "exclude_queue": False, "backstop": 3}
    sc = scaffold.from_dict(d)
    assert [session.awake_ceiling(sc, m) for m in (10, 15, 30, 60)] == [6, 4, 3, 3]  # max(3 x cap, cap + 45)


# ----------------------------------------------------------------------------- 1. extraction by source text

SRC = """import Mathlib

namespace Foo

variable {G : Type*} [Group G] (H : Subgroup G) {n : ℕ} (hn : 0 < n) [inst : Fact (0 < n)]

section inner
variable (gone : ℕ)
end inner

private def twice (k : ℕ) : ℕ := 2 * k

/-- the step -/
theorem step1 (k : ℕ) (hk : k ≤ n) : ((H.index : ℤ) : ℤ) + twice k ≥ 0 := by sorry

theorem step2 : True := by
  have h : True := trivial
  sorry

theorem solution : True := by
  sorry
end Foo
"""


def test_a_statement_by_its_source_text() -> None:
    cmds = H.commands(SRC)
    off = SRC.index("sorry")
    sig = H.source_signature(SRC, cmds, H.enclosing(cmds, off) or 0, off)
    assert sig == (
        "{G : Type*} [Group G] (H : Subgroup G) {n : ℕ} [inst : Fact (0 < n)] (k : ℕ) (hk : k ≤ n) : "
        "((H.index : ℤ) : ℤ) + twice k ≥ 0"
    )
    inner = SRC.index("sorry", SRC.index("theorem step2"))
    assert H.source_signature(SRC, cmds, H.enclosing(cmds, inner) or 0, inner) is None  # not the whole proof
    defn = H.commands("def x : ℕ := sorry\n")
    assert H.source_signature("def x : ℕ := sorry\n", defn, 0, 13) is None
    assert H.public_context("private def a := 1\n@[simp] private lemma b : a = 1 := rfl\n") == (
        "def a := 1\n@[simp] lemma b : a = 1 := rfl\n"
    )


class Index:
    def enrich_hole(self, hl: Json, lf: Json, *, own_paper: bool, plain_only: bool) -> Json:
        return hl


class Lean:
    """Our compile of a hole leaf alone: ok when its statement holds `ok`."""

    def __init__(self, ok: str) -> None:
        self.ok, self.verified = ok, list[str]()

    def ops(self) -> E.Ops:
        def no(*a: Any, **k: Any) -> Any:
            raise AssertionError("not here")

        def verify(lf: Json, text: str, out: Path) -> Json:
            self.verified.append(text)
            return {"ok": self.ok in text, "outcome": "proved" if self.ok in text else "check_error"}

        return E.Ops(build=no, verify=verify, check=no, skeleton=lambda hl: hl["formal_statement"], try_build=no)


def outline_(led: Ledger, lean: Lean, tmp_path: Path, source: SourceExtract | None) -> E.Outline:
    lf: Json = {"id": LEAF, "slug": "ex", "closure": [], "theorem_name": "Foo.solution", "formal_statement": ""}
    return E.Outline(
        lf=lf,
        ops=lean.ops(),
        led=led,
        index=Index(),
        out=tmp_path,
        trial=TRIAL,
        gen=1,
        task=SKEL1,
        min_holes=1,
        clock=lambda: 0.0,
        source=source,
    )


def test_a_hole_that_does_not_round_trip_is_cut_out_by_its_source_text(led: Ledger, tmp_path: Path) -> None:
    cmds = H.commands(SRC)
    off = SRC.index("sorry")
    i = H.enclosing(cmds, off) or 0
    h = H.Hole(0, off, 14, 52, "tactic")
    lean = Lean("(H.index : ℤ)")
    o = outline_(led, lean, tmp_path, SourceExtract(strip_private=True))
    r: Json = {"index": 0, "sig": "{G : Type u_1} ... : ↑H.index + twice k ≥ 0"}
    got = E.source_leaf(o, SRC, i, h, cmds, 1, r, "the statement does not compile alone (check_error)")
    assert got is not None
    hl, sk, v = got
    assert v["ok"] and sk.startswith("theorem p2m_hole {G : Type*}") and r["source"]["ok"]
    assert "def twice" in hl["extra_defs"][next(iter(hl["extra_defs"]))]
    assert "private" not in next(iter(hl["extra_defs"].values()))
    # the feature off tries nothing
    assert E.source_leaf(outline_(led, lean, tmp_path, None), SRC, i, h, cmds, 1, {}, "x") is None
    # the same text as the extracted statement: nothing new to try
    same: Json = {"sig": r["source"]["sig"]}
    assert E.source_leaf(o, SRC, i, h, cmds, 1, same, "x") is None
    # a source statement that does not compile either
    bad = outline_(led, Lean("never"), tmp_path, SourceExtract(strip_private=False))
    r2: Json = {"index": 0}
    assert E.source_leaf(bad, SRC, i, h, cmds, 1, r2, "x") is None and r2["source"]["ok"] is False


def test_a_lemma_whose_application_fails_switches_to_its_source_text(led: Ledger, tmp_path: Path) -> None:
    cmds = H.commands(SRC)
    off = SRC.index("sorry")
    found = [H.Hole(0, off, 14, 52, "tactic")]
    o = outline_(led, Lean("(H.index : ℤ)"), tmp_path, SourceExtract(strip_private=True))
    r: Json = {"index": 0, "kind": "lemma", "status": "proved", "reused": "prepass:simp", "sig": "↑H.index"}
    assert E.source_switch(o, SRC, cmds, found, 1, r, "its application does not elaborate")
    assert r["kind"] == "lemma" and r["status"] == "open" and r["unfaithful"]["status"] == "proved"
    assert r["sig"].startswith("{G : Type*}") and led.statement(r["key"]) is not None
    assert not E.source_switch(o, SRC, cmds, found, 1, r, "again")  # tried once
    led.put_proof("k" * 16, {"text": "x", "task": "t"})
    r3: Json = {"index": 0, "kind": "lemma", "status": "open", "sig": "↑H.index"}
    o3 = outline_(led, Lean("(H.index : ℤ)"), tmp_path, SourceExtract(strip_private=True))
    assert E.source_switch(o3, SRC, cmds, found, 1, r3, "x") and r3["status"] == "open"
    assert not E.source_switch(outline_(led, Lean(""), tmp_path, None), SRC, cmds, found, 1, {"index": 0}, "x")


# ----------------------------------------------------------------------------- 1. lemma steps beside the in-place task


def test_lemma_steps_start_beside_the_riskiest_in_place_task(led: Ledger) -> None:
    rows = [row(1, 0), {"index": 1, "kind": "inplace", "status": "open"}]
    m = manifest(led, holes=rows)
    assert ST.riskiest(m) == ("rest", None)
    v22 = D.first_tasks(spec_(sc="v22"), m, led, 4, record)
    assert ids(v22) == [f"{SKEL1}-rest"]
    tasks = D.first_tasks(spec_(), m, led, 4, record)
    assert ids(tasks) == [f"{SKEL1}-h01", f"{SKEL1}-rest"]
    assert tasks[0]["labels"][TK.HOLE_STATES] == "1=task 2=inplace"
    assert D.held_back(spec_(), m, [{"status": "open"}, {"status": "inplace"}], "open") == set()
    assert D.held_now(spec_(), m, [{"status": "open"}, {"status": "inplace"}], "proved") == []
    (line,) = rules(led, "beside_inplace")
    assert line["outcome"] == {"started": [0]} and line["scaffold"] == "v27"


# ----------------------------------------------------------------------------- 2a. the hypothesis carry

LEAF_STATEMENT = """namespace Ex

theorem thm (P : Prog) (hP : P.Standing) (p : ℕ → ℝ) (hp : ∀ k, 0 ≤ p k) (Z : Type) (h : Z) :
    P.U p ≤ 1 := by sorry

end Ex
"""


def test_the_leafs_hypotheses_and_the_outlines_set_equations() -> None:
    hyps, ns = E.leaf_hypotheses(LEAF_STATEMENT)
    assert ns == ["Ex"]
    assert [(n, sorted(on)) for n, _, on in hyps] == [("hP", ["P"]), ("hp", ["p"])]  # `h : Z` is a variable
    text = "  set f0 : ℕ → ℕ :=\n    fun n => n + 1 with hf0\n  set g := f0 2\n  exact x\n"
    assert E.set_equations(text) == [("hf0", "f0 = fun n => n + 1", {"f0"})]
    assert E.leaf_hypotheses("no theorem here") == ([], [])


def test_a_lemma_that_drops_a_leaf_hypothesis_on_its_variables() -> None:
    hyps, ns = E.leaf_hypotheses(LEAF_STATEMENT)
    assert E.hyp_missing(hyps, "(P : Prog) (p : ℕ → ℝ) (k : ℕ) : 0 < P.clip p k", ns) == [
        ("hP", "P.Standing"),
        ("hp", "∀ k, 0 ≤ p k"),
    ]
    assert E.hyp_missing(hyps, "(P : Prog) (hP : P.Standing) (p : ℕ → ℝ) (hp' : ∀ k, 0 ≤ p k) : True", ns) == []
    assert E.hyp_missing(hyps, "(Q : Prog) : True", ns) == []  # not on its variables
    assert E.hyp_missing(hyps, "(P : Prog) (hP : P.Standing ∧ True) : True", ns) == []  # the same name
    assert E.hyp_missing(hyps, "(P : Prog) : P.Standing → True", ns) == []  # assumed after the colon


def test_the_hypothesis_carry_sends_one_text_back_once(tmp_path: Path, led: Ledger) -> None:
    cfg = HypCarry(texts=1, shown=1)
    rows: list[Json] = [
        {"index": 0, "kind": "lemma", "status": "open", "sig": "(P : Prog) (p : ℕ → ℝ) : 0 < P.U p"},
        {"index": 1, "kind": "lemma", "status": "proved", "sig": "(P : Prog) : True"},
        {"index": 2, "kind": "inplace", "status": "open"},
    ]
    rej = E.hyp_carry(cfg, LEAF_STATEMENT, "outline", rows, [])
    assert rej is not None and rej["rule"] == "hyp_carry" and rej["holes"] == [0]
    assert "step 1: `hP : P.Standing` (and 1 more)" in rej["text"]
    assert E.hyp_carry(cfg, LEAF_STATEMENT, "another outline", rows, [rej["text_sha256"]]) is None
    assert E.hyp_carry(cfg, LEAF_STATEMENT, "outline", rows, [rej["text_sha256"]]) is not None  # the same text
    assert E.hyp_carry(cfg, "theorem t (n : ℕ) : n = n := by sorry", "o", rows, []) is None
    assert E.hyp_carry(cfg, LEAF_STATEMENT, "o", rows[1:], []) is None
    o = outline_(led, Lean(""), tmp_path, None)
    o = dataclasses.replace(o, hyp_carry=cfg, lf={**o.lf, "formal_statement": LEAF_STATEMENT})
    first = E.hyp_round(o, "outline A", rows)
    assert first is not None and E.hyp_round(o, "outline A", rows) is not None
    assert E.hyp_round(o, "outline B", rows) is None
    assert json.loads((tmp_path / "hyp_carry.json").read_text())["texts"] == [first["text_sha256"]]


def test_the_hypothesis_carry_never_ends_a_task_by_itself(tmp_path: Path, led: Ledger) -> None:
    """A text sent back in round 1 and resubmitted unchanged in round 2 is accepted (the round engine would end the
    task as making no progress), and so is any text in the task's last round; the record notes each."""
    cfg = HypCarry(texts=1, shown=1)
    rows: list[Json] = [{"index": 0, "kind": "lemma", "status": "open", "sig": "(P : Prog) (p : ℕ → ℝ) : 0 < P.U p"}]
    o = outline_(led, Lean(""), tmp_path, None)
    o = dataclasses.replace(o, hyp_carry=cfg, lf={**o.lf, "formal_statement": LEAF_STATEMENT})

    def at(n: int | None, last: bool) -> E.Outline:
        return dataclasses.replace(o, round_at=E.RoundAt(round=n, last=last))

    first = E.hyp_round(at(1, False), "outline A", rows)
    assert first is not None  # round 1 of 3: sent back
    assert E.hyp_round(at(1, False), "outline A", rows) is not None  # the same round checked again: the same answer
    assert E.hyp_round(at(2, False), "outline A", rows) is None  # resubmitted unchanged in round 2: accepted
    rec = json.loads((tmp_path / "hyp_carry.json").read_text())
    assert rec["texts"] == [first["text_sha256"]] and rec["sent"][0]["round"] == 1
    assert rec["accepted"] == [
        {**{k: first[k] for k in ("text_sha256", "holes", "missing")}, "round": 2, "last": False, "resubmitted": True}
    ]
    (tmp_path / "hyp_carry.json").unlink()
    assert E.hyp_round(at(1, True), "outline B", rows) is None  # the only round: no fix round to send it back for
    assert E.hyp_round(at(None, True), "outline C", rows) is None  # the task's end
    rec = json.loads((tmp_path / "hyp_carry.json").read_text())
    assert [(x["round"], x["last"], x["resubmitted"]) for x in rec["accepted"]] == [
        (1, True, False),
        (None, True, False),
    ]
    assert rec["texts"] == [] and "sent" not in rec
    raw = tmp_path / "raw"
    (raw / "outline").mkdir(parents=True)
    (raw / "outline" / "hyp_carry.json").write_text(json.dumps(rec))
    assert PA.hyp_lines(led, spec_(), raw) == 2
    lines = rules(led, "hyp_carry")
    assert [ln["outcome"]["accepted"] for ln in lines] == ["last_round", "last_round"]
    assert all(ln["outcome"]["sent_back"] is False and ln["outcome"]["last_round"] for ln in lines)


@pytest.mark.parametrize("last", [False, True])
def test_an_outline_the_carry_accepted_is_not_relabelled_no_progress(tmp_path: Path, led: Ledger, last: bool) -> None:
    """The text sent back in round 1, resubmitted unchanged in round 2: accepted by the carry, so the task ends on an
    accepted outline, never as `no-progress`, whether round 2 is the last (of 2) or fix rounds remain (of 3)."""
    cfg = HypCarry(texts=1, shown=1)
    rows: list[Json] = [{"index": 0, "kind": "lemma", "status": "open", "sig": "(P : Prog) (p : ℕ → ℝ) : 0 < P.U p"}]
    raw = tmp_path / "raw"
    (raw / "outline").mkdir(parents=True)
    o = outline_(led, Lean(""), raw / "outline", None)
    o = dataclasses.replace(o, hyp_carry=cfg, lf={**o.lf, "formal_statement": LEAF_STATEMENT})
    assert E.hyp_round(dataclasses.replace(o, round_at=E.RoundAt(round=1, last=False)), "outline A", rows)
    assert E.hyp_round(dataclasses.replace(o, round_at=E.RoundAt(round=2, last=last)), "outline A", rows) is None
    caps = spec.Caps(steps=90, minutes=60, fix_rounds=1 if last else 2, fix_steps=40, fix_minutes=20)
    rp = rounds.round_plan(scaffold.load("v27"), caps, "outline")

    def st() -> Json:
        return {
            "final": {"scored": True, "outcome": "outline", "rounds": 2},
            "rounds": [{"round": 1}, {"round": 2, "progress": {"no_progress": True}}],
        }

    done = st()
    assert runner.hyp_carried(raw, done)
    assert not rounds.mark_no_progress(done, rp, carried=runner.hyp_carried(raw, done))
    assert done["final"]["outcome"] == "outline"
    # without the carry's acceptance, an unchanged fix round with rounds left is still no progress (v22's rule)
    assert not runner.hyp_carried(tmp_path / "elsewhere", st())
    assert not runner.hyp_carried(raw, {"rounds": [{"round": 1}]}) and not runner.hyp_carried(raw, {})
    assert rounds.mark_no_progress(plain := st(), rp) is (not last)
    assert plain["final"]["outcome"] == ("outline" if last else "no-progress")


# ----------------------------------------------------------------------------- 2b. the pre-check's patch round


def outline_raw(tmp_path: Path, m: Json) -> Path:
    import hashlib

    raw = tmp_path / "raw-outline"
    (raw / "outline").mkdir(parents=True, exist_ok=True)
    (raw / "solution.lean").write_text(OUTLINE)
    m = {**m, "outline_sha256": hashlib.sha256(OUTLINE.encode()).hexdigest()}
    (raw / "outline" / "outline.json").write_text(json.dumps(m))
    return raw


class Queue:
    def __init__(self) -> None:
        self.created: list[Json] = []

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
        return 200, {"tasks": []}

    def get(self, task: str) -> tuple[int, Any]:
        return 404, {}

    def create(self, task: Json) -> tuple[int, Any]:
        self.created.append(task)
        return 201, {}

    def call(self, method: str, path: str = "", body: Json | None = None) -> tuple[int, Any]:
        return 200, {}

    def cancel(self, task: str, reason: str = "") -> tuple[int, Any]:
        return 200, {}

    @staticmethod
    def _t(task: str) -> str:
        return f"/v1/projects/prove2me/tasks/{task}"


def world(led: Ledger, q: Queue | None = None) -> PA.World:
    def no(*a: Any, **k: Any) -> Any:
        raise AssertionError("not here")

    return PA.World(
        led=led,
        queue=q,
        record=record,
        ops=E.Ops(build=no, verify=no, check=no, skeleton=no, try_build=no),
        extract=no,
        capacity=lambda sp: None,
        release="abc",
        safe_text=lambda x, n: str(x)[:n],
        log=lambda s: None,
        sleep=lambda s: None,
    )


def ask(answer: str) -> Callable[[str], Json]:
    def call(prompt: str) -> Json:
        return {"text": answer, "usage": {}, "seconds": 6.0}

    return call


def test_a_step_the_pre_check_flags_goes_back_to_the_outline(led: Ledger, tmp_path: Path) -> None:
    raw = outline_raw(tmp_path, manifest(led, commit=False))
    st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 20.0}]}
    out = PA.after_run(
        spec_(), {"slug": "ex"}, raw, st, world(led, Queue()), ask("STEP 1: FALSE - n = 0\nSTEP 2: FINE")
    )
    assert out["next"] == "reskeleton" and out["precheck_patch"] == [0]
    (task,) = out["created"]
    assert task == f"{TRIAL}-{LEAF}-s2"
    (line,) = rules(led, "precheck_patch")
    assert line["outcome"]["patched"] and line["inputs"]["flagged"] == {"0": {"verdict": "false", "why": "n = 0"}}


def test_the_patch_round_and_its_limits(led: Ledger) -> None:
    pc: Json = {"steps": {"0": {"verdict": "doubtful", "why": "needs n > 0"}, "1": {"verdict": "fine", "why": ""}}}
    m = manifest(led, precheck=pc)
    d = D.precheck_patch(spec_(), m, led)
    assert d is not None and d["holes"] == [0] and d["repair"]["precheck"]
    t = TK.reskeleton_task(spec_(), m, d, led, 4, record)
    (f,) = t["spec"]["v5"]["failed"]
    assert (f["why"], f["said"]) == ("precheck_doubtful", "needs n > 0")
    assert D.precheck_patch(spec_(sc="v22"), m, led) is None  # off
    patched = spec_(v5={"repair": {"precheck": True}})
    assert D.precheck_patch(patched, m, led) is None  # a patch is never patched
    assert D.precheck_patch(spec_(repair_gens=2), m, led) is None  # no room for a repair
    no_why = manifest(led, gen=2, precheck={"steps": {"0": {"verdict": "false", "why": ""}}})
    assert D.precheck_patch(spec_(), no_why, led) is None
    led.put_proof(row(1, 0)["key"], {"text": "p", "task": "x"})
    assert D.precheck_patch(spec_(), m, led) is None  # proved meanwhile


# ----------------------------------------------------------------------------- 2c. a claim anywhere in the notes

COMPACTED = """# State note (post-compaction)

Tried the quotient lift; it does not descend.

Verdict: **FALSE** -- the map is not constant on cosets.
COUNTEREXAMPLE: xA = e1, a coboundary with nonzero pairing
"""


def test_a_claim_anywhere_in_the_notes() -> None:
    assert watches.parse_claim(COMPACTED) is None  # v22 reads the first line only
    c = watches.parse_claim_anywhere(COMPACTED)
    assert c is not None and c["claim"].startswith("FALSE. the map") and c["counterexample"].startswith("xA")
    later = "# Notes\n\nSome work.\n\n**FALSE**: the step fails for n = 0 since the sum is empty\n"
    c2 = watches.parse_claim_anywhere(later)
    assert c2 == {"claim": "the step fails for n = 0 since the sum is empty", "counterexample": ""}
    nxt = "Verdict: FALSE\n\nthe bound fails at the boundary\n"
    assert (watches.parse_claim_anywhere(nxt) or {})["claim"] == "FALSE. the bound fails at the boundary"
    assert watches.parse_claim_anywhere("FALSE: short\n") is None
    assert watches.parse_claim_anywhere(None) is None and watches.parse_claim_anywhere("all fine") is None
    assert watches.hedges(watches.parse_claim_anywhere("Verdict: FALSE? probably not\n") or {})
    assert watches.claim_reader("first_line") is watches.parse_claim
    assert watches.claim_reader("anywhere") is watches.parse_claim_anywhere


def test_the_session_reads_claims_as_its_scaffold_says() -> None:
    p22 = session.plan(
        scaffold.load("v22"), role="hole", slug="X", claim_exit=True, seed_text=None, thinking_budget=None
    )
    p23 = session.plan(
        scaffold.load("v27"), role="hole", slug="X", claim_exit=True, seed_text=None, thinking_budget=None
    )
    assert p22.false_exit is not None and p22.false_exit.notes == "first_line"
    assert p23.false_exit is not None and p23.false_exit.notes == "anywhere"


# ----------------------------------------------------------------------------- 3. the awake ceiling's lines


def test_a_round_the_awake_ceiling_cut_is_logged(led: Ledger) -> None:
    rounds: list[Json] = [{"round": 1, "cap": "awake ceiling", "model_min": 11.7, "awake_min": 180}, {"round": 2}]
    assert PA.ceiling_lines(led, spec_(), rounds) == 1
    (line,) = rules(led, "active_ceiling")
    assert line["inputs"]["model_min"] == 11.7 and line["outcome"] == {"cut": True, "backstop": 8}
    assert PA.ceiling_lines(led, spec_(sc="v22"), rounds) == 0


# ----------------------------------------------------------------------------- 4. the targeted extension


def test_the_extension_holds_for_the_last_step_or_half_proved(led: Ledger) -> None:
    sp = spec_(case_cap={"gpu_h": 2.5})
    m = manifest(led, n=3)
    assert B.extension(sp, led, LEAF) is None  # nothing proved
    prove(led, 0)
    assert B.extension(sp, led, LEAF) is None  # 1 of 3, and not the riskiest
    prove(led, 2)
    ext = B.extension(sp, led, LEAF)
    assert ext == {"min": 60.0, "why": "last_step", "gen": 1, "left": 1, "proved": 2, "steps": 3}
    assert B.extension(spec_(sc="v22", case_cap={"gpu_h": 2.5}), led, LEAF) is None
    assert B.extension(spec_(case_cap={"gpu_h": 4}), led, LEAF) is None  # the cap is above the extension
    attempt(led, row(1, 1)["key"], "f", outcome="disproved", failure="false")
    assert B.extension(sp, led, LEAF) is None  # a false step
    assert m["n"] == 3


def test_the_extension_for_the_riskiest_or_half(led: Ledger) -> None:
    sp = spec_(case_cap={"gpu_h": 2.5}, extension_probe=True)
    manifest(led, n=3)
    prove(led, 1)  # the riskiest step (`-- riskiest`)
    assert (B.extension(sp, led, LEAF) or {})["why"] == "riskiest_proved"
    d = copy.deepcopy(scaffold.declaration("v27"))
    d["extension"] = {**d["extension"], "proved_frac": 0.3}
    sc = scaffold.from_dict(d)
    ST._scaffold.cache_clear()  # pyright: ignore[reportPrivateUsage]

    def scaffold_of(s: object) -> scaffold.Scaffold:
        return sc

    try:
        with unittest.mock.patch.object(ST, "scaffold_of", scaffold_of):
            assert (B.extension(sp, led, LEAF) or {})["why"] == "proved_frac"
    finally:
        ST._scaffold.cache_clear()  # pyright: ignore[reportPrivateUsage]


def test_a_step_the_pre_pass_closed_never_triggers_the_extension(led: Ledger, tmp_path: Path) -> None:
    """The riskiest step closed by the outline's pre-pass: at the outline's end nothing a task proved, so no
    extension; that step is neither proved nor left. A hole task proving one of the two open steps then leaves one:
    `last_step`."""
    sp = spec_(case_cap={"gpu_h": 2.5})
    m = manifest(led, n=3)
    prepass_prove(led, 1)  # the riskiest step (`-- riskiest`), at the outline's end
    assert B.extension(sp, led, LEAF) is None
    assert B.case_cap_hit(sp, led, LEAF, m, {"next": "start"}) is None and rules(led, "extension") == []
    assert not B.task_proved(sp, led, row(1, 1)["key"])
    prepass_prove(led, 0)
    assert B.extension(sp, led, LEAF) is None  # two steps closed by the pre-pass, one open: still no task's proof
    led2 = Ledger(DirStore(tmp_path / "bucket2"), "env")
    manifest(led2, n=3)
    prepass_prove(led2, 1)
    prove(led2, 0)  # a hole task proved step 1; step 3 is the last one open
    assert B.extension(sp, led2, LEAF) == {
        "min": 60.0,
        "why": "last_step",
        "gen": 1,
        "left": 1,
        "proved": 1,
        "steps": 2,
    }


def test_a_hole_task_proving_the_riskiest_step_triggers_the_extension(led: Ledger) -> None:
    sp = spec_(case_cap={"gpu_h": 2.5})
    manifest(led, n=3)
    led.put_proof(row(1, 1)["key"], {"text": "p", "task": "x"})  # a proof reused at extraction: no task proved it
    assert not B.task_proved(sp, led, row(1, 1)["key"]) and B.extension(sp, led, LEAF) is None
    attempt(led, row(1, 1)["key"], ST.hole_task_id(SKEL1, 1), outcome="proved")  # this trial's hole task
    assert B.task_proved(sp, led, row(1, 1)["key"])
    ext = B.extension(sp, led, LEAF)
    assert ext is not None and (ext["why"], ext["proved"], ext["left"], ext["steps"]) == ("riskiest_proved", 1, 2, 3)


def test_an_arm_a_cut_counts_as_one_step_a_task_proved(led: Ledger) -> None:
    """Arm A cut step 2 of three into two lemmas (gen 2 keeps steps 1 and 3). The cut counts as one step, proved when
    both lemmas are and a task proved one; a cut the pre-pass closed whole is no step at all."""
    sp = spec_(case_cap={"gpu_h": 2.5})
    keep0, keep2 = row(1, 0), {**row(1, 2), "index": 1}
    cut = [{**row(2, 0), "index": 2}, {**row(2, 1), "index": 3}]
    manifest(led, n=3)
    manifest(led, gen=2, holes=[keep0, keep2, *cut], split={"from_gen": 1, "holes": [1]})
    prove(led, 0)  # step 1, by its gen-1 hole task
    assert B.extension(sp, led, LEAF) is None  # steps 1, 3 and the cut: 1 of 3 proved, not the riskiest
    prepass_prove(led, 0, gen=2)
    assert B.extension(sp, led, LEAF) is None  # the cut half closed by the pre-pass: still open
    prove(led, 1, gen=2)
    ext = B.extension(sp, led, LEAF)
    assert ext is not None and (ext["why"], ext["proved"], ext["left"], ext["steps"]) == ("last_step", 2, 1, 3)


def test_the_case_cap_lifts_for_open_steps_only(led: Ledger) -> None:
    sp = spec_(case_cap={"gpu_h": 0.5})
    m = manifest(led, n=2)
    prove(led, 0)
    attempt(led, row(1, 1)["key"], "a", outcome="timeout", model_min=40.0, at="2000-01-01T01:00:00Z")
    assert B.case_cap_hit(sp, led, LEAF, m, {"next": "retry"}) is None  # 0.67 h of 0.5 + 1.0
    (line,) = rules(led, "extension")
    assert line["outcome"]["lifted"] == "gpu_h"
    hit = B.case_cap_hit(sp, led, LEAF, m, {"next": "reskeleton"})  # a new outline never draws on it
    assert hit is not None and hit["rule"] == "gpu_h"
    assert B.extension_task({"next": "reskeleton", "repair": {"split": [1]}})
    v22 = spec_(sc="v22", case_cap={"gpu_h": 0.5})
    assert (B.case_cap_hit(v22, led, LEAF, m, {"next": "retry"}) or {})["rule"] == "gpu_h"


def test_the_reserve_funds_past_the_cap_for_the_open_step_only(led: Ledger) -> None:
    sp = spec_(case_cap={"gpu_h": 1.0}, reserve={"live": [], "reserved_min": 0})
    manifest(led, n=2)
    prove(led, 0)
    attempt(led, row(1, 1)["key"], "a", outcome="timeout", model_min=50.0, at="2000-01-01T01:00:00Z")
    hole = record(
        dict(spec_("hole", task=f"{SKEL1}-h02-a2", v5={"key": row(1, 1)["key"]})), f"{SKEL1}-h02-a2", "t", 4, "hole"
    )
    skel = record(dict(spec_("skeleton", gen=2, task=f"{TRIAL}-{LEAF}-s2")), f"{TRIAL}-{LEAF}-s2", "t", 4, "skeleton")
    out, rec = B.allot(sp, [hole, skel], led, LEAF, lambda s: None)
    assert (
        ids(out) == [hole["id"]]
        and rec[0]["extension"] == "last_step"
        and rec[1] == {"task": skel["id"], "deferred": True}
    )
    full = B.full_cap_min(cast(ModelRun, {**hole["spec"], "reserve_min": None}))
    assert out[0]["spec"]["reserve_min"] == full  # of the 160 free: 1.0 h + 2.5 h of extension - 50 min spent
    (line,) = rules(led, "extension")
    assert line["task"] == hole["id"] and line["outcome"]["past_cap_min"] == full - 10  # 10 min left under the cap


# ----------------------------------------------------------------------------- 5. the second try's A/B


def hole_spec(i: int, att: int = 1, **v5: Any) -> ModelRun:
    tid = ST.hole_task_id(SKEL1, i, att)
    return spec_("hole", 1, tid, v5={"index": i, "attempt": att, "key": row(1, i)["key"], **v5})


def coin_key(arm: str) -> tuple[int, str]:
    """A step index whose statement key the coin sends to `arm`."""
    for i in range(3):
        if D.ab_coin(spec_(), row(1, i)["key"]) == arm:
            return i, row(1, i)["key"]
    raise AssertionError(f"no step goes {arm}")


def test_the_coin_is_seeded_and_recorded() -> None:
    keys = [f"{k:064x}" for k in range(40)]
    arms = [D.ab_coin(spec_(), k) for k in keys]
    assert arms == [D.ab_coin(spec_(), k) for k in keys] and {"A", "B"} == set(arms)
    assert 10 < arms.count("A") < 30


def test_arm_b_starts_from_the_first_tries_file(led: Ledger, tmp_path: Path) -> None:
    i, key = coin_key("B")
    manifest(led, n=3)
    raw = tmp_path / "h"
    raw.mkdir()
    (raw / "solution.lean").write_text("theorem solution : True := by\n  sorry -- half done\n")
    (raw / "NOTES.md").write_text("Reduced it to one case.")
    st: Json = {"final": {"outcome": "compile_error"}, "rounds": [{"model_min": 30.0}]}
    out = PA.after_run(hole_spec(i), {"slug": "ex"}, raw, st, world(led, Queue()))
    (a,) = led.attempts(key)
    assert a["last_text"].endswith("half done\n") and a["notes"] == "Reduced it to one case."
    assert out["created"] == [ST.hole_task_id(SKEL1, i, 2)]
    (line,) = rules(led, "ab_arm")
    assert line["hole"] == key and line["outcome"] == {"arm": "B", "forced": False, "minutes": 15}
    d, tasks = D.advance(spec_(), led, 4, record)
    assert d is not None and d["ab"][str(i)]["arm"] == "B"
    cs = tasks[0]["spec"]
    assert cs["v5"]["arm"] == "B" and cs["v5"]["seed_last"] is True
    assert cs["caps"]["minutes"] == 15 and cs["caps"]["fix_rounds"] == 0 and cs["leaf_caps"]["minutes"] == 60
    fields = SD.hole_fields(cs, led)
    assert fields["seed_text"].endswith("half done\n") and fields["v23_continue"]["notes"] == "Reduced it to one case."
    assert SD.hole_fields(hole_spec(i), led) == {}
    raw2 = tmp_path / "h2"
    raw2.mkdir()
    out2 = PA.after_run(
        hole_spec(i, 2, arm="B", seed_last=True),
        {"slug": "ex"},
        raw2,
        {"final": {"outcome": "timeout"}, "rounds": []},
        world(led),
    )
    assert out2["failure"] is not None
    (res,) = rules(led, "ab_result")
    assert res["outcome"] == {"arm": "B", "outcome": "timeout", "proved": False}


def test_arm_b_needs_a_file(led: Ledger) -> None:
    _, key = coin_key("B")
    with pytest.raises(SD.SeedMissing):
        SD.hole_fields(spec_("hole", v5={"key": key, "seed_last": True, "task": "x"}), led)


def test_arm_a_cuts_the_step_in_a_short_repair_beside_the_other_retries(led: Ledger, tmp_path: Path) -> None:
    ia, ka = coin_key("A")
    ib, kb = coin_key("B")
    manifest(led, n=3)
    attempt(
        led,
        ka,
        ST.hole_task_id(SKEL1, ia),
        outcome="compile_error",
        failure="compile_error",
        stalled=False,
        notes="Odd case open.",
    )
    attempt(
        led,
        kb,
        ST.hole_task_id(SKEL1, ib),
        outcome="compile_error",
        failure="compile_error",
        stalled=False,
        last_text="x",
    )
    m = led.manifests(TRIAL, LEAF)[0]
    d = D.ab_split(spec_(), m, led, {"next": "retry", "holes": sorted([ia, ib])})
    assert d["next"] == "reskeleton" and d["repair"]["split"] == [ia] and d["also_retry"] == [ib]
    tasks = TK.next_tasks(spec_(), m, d, led, 4, record)
    (skel,) = tasks
    assert skel["spec"]["caps"]["minutes"] == 15 and skel["spec"]["caps"]["fix_rounds"] == 0
    (f,) = skel["spec"]["v5"]["failed"]
    assert (f["index"], f["why"], f["said"]) == (ia, "split", "Odd case open.")
    dd, made = D.advance(spec_(), led, 4, record)
    assert dd is not None and dd["next"] == "reskeleton"
    assert ids(made) == [f"{TRIAL}-{LEAF}-s2", ST.hole_task_id(SKEL1, ib, 2)]
    assert made[1]["spec"]["v5"]["arm"] == "B"
    assert {r["outcome"]["arm"] for r in rules(led, "ab_arm")} == {"A", "B"}
    # no room for a repair and no file for arm B: a plain retry, recorded as forced
    forced = D.ab_split(spec_(repair_gens=2), m, led, {"next": "retry", "holes": [ia]})
    assert forced["next"] == "retry" and forced["ab"][str(ia)]["arm"] == "blank" and forced["ab"][str(ia)]["forced"]
    # another step's split repair still pending: arm A goes B (the first try kept a file)
    attempt(led, row(1, 2)["key"], ST.hole_task_id(SKEL1, 2), outcome="compile_error", stalled=False, last_text="y")
    later = D.ab_split(spec_(), m, led, {"next": "retry", "holes": [2]})
    arm2 = later["ab"]["2"]
    assert later["next"] == "retry" and arm2["arm"] in ("A", "B")
    assert D.ab_coin(spec_(), row(1, 2)["key"]) == "A"  # step 1's repair (its coin A, its second try not run) pends
    assert arm2 == {"arm": "B", "coin": "A", "forced": True, "from": ST.hole_task_id(SKEL1, 2)}
    # the arm A outline's end
    sp2 = spec_(task=f"{TRIAL}-{LEAF}-s2", gen=2, v5={"repair": {"split": [ia], "depth": 1, "from_gen": 1}})
    assert D.precheck_patch(sp2, m, led) is None  # a split repair is never patched
    raw = tmp_path / "raw-split"
    raw.mkdir()
    (raw / "check.json").write_text(json.dumps({"outcome": "refused", "refused": ["sorry"]}))
    raw_st: Json = {"final": {"outcome": "refused"}, "rounds": [{"model_min": 12.0}]}
    PA.after_run(sp2, {"slug": "ex"}, raw, raw_st, world(led, Queue()))
    (res,) = rules(led, "ab_result")
    assert res["hole"] == f"step{ia + 1}" and res["outcome"] == {"arm": "A", "outcome": "refused", "accepted": False}
    assert res["inputs"]["model_min"] == 12.0


def test_only_a_failed_first_try_gets_the_coin(led: Ledger) -> None:
    manifest(led, n=2)
    r0, r1 = row(1, 0), row(1, 1)
    assert not D.ab_due(spec_(), led, r0)  # no try yet
    attempt(led, r0["key"], "a", outcome="refused", failure="sorry")
    assert not D.ab_due(spec_(), led, r0)  # a refused try gets the disproof attempt first
    attempt(led, r1["key"], "b", outcome="compile_error", claimed_false={"claim": "x"})
    assert not D.ab_due(spec_(), led, r1)
    assert not D.ab_due(spec_(), led, {"kind": "inplace"})
    m = led.manifests(TRIAL, LEAF)[0]
    d: Json = {"next": "retry", "holes": [0, 1]}
    assert D.ab_split(spec_(), m, led, d) is d
    assert D.ab_split(spec_(sc="v22"), m, led, d) is d
    assert D.ab_split(spec_(), m, led, {"next": "wait"}) == {"next": "wait"}


def test_a_hole_try_keeps_its_file_and_notes_for_arm_b() -> None:
    assert RC.hole_keep(hole_spec(0), "proved", "x", "n") == {}
    kept = RC.hole_keep(hole_spec(0, arm="B"), "timeout", "file", "  notes ")
    assert kept == {"last_text": "file", "notes": "notes", "arm": "B"}
    assert RC.hole_keep(hole_spec(0), "timeout", None, " ") == {}
    assert RC.minutes([{"model_min": 1.5}, {"model_min": 2.0}]) == 3.5


def test_the_continued_section_is_optional_in_a_hole_leaf() -> None:
    task: Json = {
        "role": "hole",
        "parent_theorem": "T",
        "index": 0,
        "of": 1,
        "sig": "(n : ℕ) : n = n",
        "levels": [],
        "arith": False,
        "extra_defs": {},
        "disproof_try": False,
        "claim_exit": True,
        "restart": None,
    }
    st: Json = {
        "slug": "x",
        "title": "t",
        "preamble": "",
        "formal_statement": "",
        "natural_language": "",
        "closure": [],
    }
    lf = prompts.leaf_from_json({"statement": st, "seeded": True, "formalpedia": None, "task": task})
    assert isinstance(lf.task, prompts.HoleTask) and lf.task.continued is None
    lf2 = prompts.leaf_from_json(
        {"statement": st, "seeded": True, "formalpedia": None, "task": {**task, "continued": {"notes": "n"}}}
    )
    assert isinstance(lf2.task, prompts.HoleTask) and lf2.task.continued == prompts.Continued(notes="n")
    with pytest.raises(prompts.InputError, match="unknown"):
        prompts.leaf_from_json(
            {"statement": st, "seeded": True, "formalpedia": None, "task": {**task, "continued": {"x": 1}}}
        )


# ----------------------------------------------------------------------------- 6. the rule log and the leaf's stop


def test_the_rule_log_writes_only_for_a_scaffold_that_declares_it(led: Ledger) -> None:
    assert RL.write(led, spec_(sc="v22"), "depth_gate", inputs={}, outcome="x") is None
    rec = RL.write(led, spec_(), "depth_gate", inputs={"a": 1}, outcome="logged")
    assert rec is not None and rec["outcome"] == "logged" and rec["task"] == SKEL1
    RL.write(led, spec_(), "depth_gate", inputs={"a": 2}, outcome="logged")  # the same firing again
    (line,) = rules(led)
    assert line["inputs"] == {"a": 2} and set(line) == {
        "v",
        "rule",
        "trial",
        "leaf",
        "task",
        "hole",
        "inputs",
        "outcome",
        "scaffold",
        "at",
    }
    assert set(RL.RULES) >= {"source_extract", "hyp_carry", "extension", "ab_arm", "leaf_stop"}


@pytest.mark.parametrize(
    ("d", "why"),
    [
        ({"outcome": "proved"}, "all_proved"),
        ({"outcome": "disproved"}, "false"),
        ({"outcome": "case_cap", "cap": {"rule": "gpu_h"}}, "cap"),
        ({"outcome": "case_cap", "cap": {"rule": "reserve"}}, "give_back"),
        ({"outcome": "budget_spent"}, "budget"),
        ({"outcome": "holes_failed"}, "outlines"),
        ({"outcome": "assembly_failed"}, "assembly"),
        ({"outcome": "refused"}, "refused"),
        ({"outcome": "env_check_error"}, "other"),
    ],
)
def test_why_a_leaf_stopped(d: Json, why: str) -> None:
    assert RL.stop_why(d) == why


def test_the_leaf_stop_line_gathers_what_fired(led: Ledger) -> None:
    i, key = coin_key("B")
    RL.write(led, spec_(), "ab_arm", hole=key, inputs={}, outcome={"arm": "B"})
    RL.write(led, spec_(), "extension", inputs={}, outcome={})
    line = PA.leaf_stop(world(led), spec_(), {"next": "done", "end": "case_cap", "cap": {"rule": "gpu_h"}})
    assert line is not None and line["outcome"] == {"why": "cap"}
    assert line["inputs"]["extension_used"] and line["inputs"]["ab"] == [{"hole": key, "arm": "B"}]
    assert PA.leaf_stop(world(led), spec_(), {"next": "retry"}) is None
    assert i >= 0


# ----------------------------------------------------------------------------- 7. the depth gate


def test_a_fast_shallow_first_outline_is_logged(led: Ledger, tmp_path: Path) -> None:
    raw = outline_raw(tmp_path, manifest(led, commit=False, n=1))
    st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 9.0}]}
    PA.after_run(spec_(), {"slug": "ex"}, raw, st, world(led, Queue()))
    (line,) = rules(led, "depth_gate")
    assert line["inputs"] == {"model_min": 9.0, "lemmas": 1, "steps": 1}


def test_a_step_cut_out_by_its_source_text_is_logged(led: Ledger, tmp_path: Path) -> None:
    rows = [row(1, 0, source={"why": "x", "sig": "s", "ok": True, "outcome": "proved"}), row(1, 1)]
    raw = outline_raw(tmp_path, manifest(led, commit=False, holes=rows))
    st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 30.0}]}
    PA.after_run(spec_(), {"slug": "ex"}, raw, st, world(led, Queue()))
    (line,) = rules(led, "source_extract")
    assert line["hole"] == row(1, 0)["key"] and line["outcome"]["ok"]
    assert rules(led, "depth_gate") == []  # 30 minutes: not fast


def test_schema_refuses_an_unknown_feature_value() -> None:
    d = copy.deepcopy(scaffold.declaration("v27"))
    d["false_claim_notes"] = "everywhere"
    with pytest.raises(scaffold.ScaffoldError, match="false_claim_notes"):
        scaffold.from_dict(d)
    jsonschema.Draft202012Validator.check_schema(scaffold.schema())


# ----------------------------------------------------------------------------- the review's fixes


def test_arm_b_continues_the_try_its_spec_names(led: Ledger) -> None:
    _, key = coin_key("B")
    attempt(led, key, "first", outcome="timeout", last_text="first file", notes="n1", at="2000-01-01T00:01:00Z")
    attempt(led, key, "other", outcome="timeout", last_text="other file", at="2000-01-01T00:02:00Z")
    pinned = spec_("hole", v5={"key": key, "seed_last": True, "seed_from": "first", "task": "x"})
    got = SD.hole_fields(pinned, led)
    assert got["seed_text"] == "first file" and got["v23_continue"] == {"notes": "n1", "from": "first"}
    newest = spec_("hole", v5={"key": key, "seed_last": True, "task": "x"})
    assert SD.hole_fields(newest, led)["seed_text"] == "other file"
    with pytest.raises(SD.SeedMissing, match="gone"):
        SD.hole_fields(spec_("hole", v5={"key": key, "seed_last": True, "seed_from": "gone", "task": "x"}), led)
    assert SD.hole_fields(spec_("rest", v5={"key": key, "seed_last": True}), led) == {}


def test_a_kept_steps_second_try_after_a_repair_goes_by_the_ab(led: Ledger) -> None:
    ib, kb = coin_key("B")
    ia, ka = coin_key("A")
    m = manifest(led, n=3)
    attempt(led, kb, ST.hole_task_id(SKEL1, ib), outcome="compile_error", stalled=False, last_text="file b")
    attempt(led, ka, ST.hole_task_id(SKEL1, ia), outcome="compile_error", stalled=False)
    arms = D.ab_start(spec_(), m, led, [ia, ib, 2])
    assert arms[str(ib)] == {"arm": "B", "coin": "B", "forced": False, "from": ST.hole_task_id(SKEL1, ib)}
    assert arms[str(ia)]["arm"] == "blank" and arms[str(ia)]["forced"]  # no repair right after one, no file
    assert str(2) not in arms and D.ab_start(spec_(sc="v22"), m, led, [ib]) == {}
    assert D.ab_start(spec_(), m, led, [2]) == {}
    tasks = D.first_tasks(
        cast(ModelRun, {**spec_(), "riskiest_released": None}), m, led, 4, record, capacity={"free": 9, "queued": 0}
    )
    b = next(t for t in tasks if t["spec"]["v5"].get("index") == ib)
    assert b["spec"]["v5"]["seed_from"] == ST.hole_task_id(SKEL1, ib) and b["spec"]["caps"]["minutes"] == 15


def test_arm_a_has_no_pre_check() -> None:
    split = spec_(v5={"repair": {"split": [0]}})
    assert B.precheck_min(split) == 0.0 and B.precheck_min(spec_()) > 0


def test_a_withdrawn_or_earlier_verdict_claims_nothing() -> None:
    withdrawn = "Previous verdict: FALSE -- it fails for n = 0\n\nVerdict: TRUE, with the bound fixed\n"
    assert watches.parse_claim_anywhere(withdrawn) is None
    later_true = "FALSE: the step fails for n = 0 since the sum is empty\n\nVerdict: PROVED after all\n"
    assert watches.parse_claim_anywhere(later_true) is None
    stale_only = "Earlier verdict: FALSE -- the old route\n"
    assert watches.parse_claim_anywhere(stale_only) is None
    assert watches.parse_claim_anywhere("Verdict: TRUE\n\nVerdict: FALSE -- n = 0 breaks it\n") is not None


def test_a_hypothesis_in_the_conclusion_is_not_carried() -> None:
    hyps, ns = E.leaf_hypotheses("theorem t (n : ℕ) (hp : 0 < n) : n ≠ 0 := by sorry")
    assert E.hyp_missing(hyps, "(n : ℕ) : 0 < n", ns) == [("hp", "0 < n")]
    assert E.hyp_missing(hyps, "(n : ℕ) : 0 < n → n ≠ 0", ns) == []
    assert E.hyp_missing(hyps, "(n : ℕ) : (0 < n) → n ≠ 0", ns) == []


def test_a_source_statement_keeps_its_literals() -> None:
    text = 'theorem s (n : ℕ) : "foo".length = n + 3 - n := by sorry\n'
    cmds = H.commands(text)
    off = text.index("sorry")
    assert H.source_signature(text, cmds, H.enclosing(cmds, off) or 0, off) == '(n : ℕ) : "foo".length = n + 3 - n'


def test_the_hypothesis_carry_and_a_false_claim_are_logged(led: Ledger, tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    (raw / "outline").mkdir(parents=True)
    sent = [{"text_sha256": "ab", "holes": [0], "missing": [{"index": 0, "name": "hP", "type": "P.Standing"}]}]
    (raw / "outline" / "hyp_carry.json").write_text(json.dumps({"texts": ["ab"], "sent": sent}))
    assert PA.hyp_lines(led, spec_(), raw) == 1 and PA.hyp_lines(led, spec_(sc="v22"), raw) == 0
    (line,) = rules(led, "hyp_carry")
    assert line["outcome"] == {"sent_back": True, "holes": [0]}
    (raw / "outline" / "hyp_carry.json").write_text("{")
    assert PA.hyp_lines(led, spec_(), raw) == 0
    i, key = coin_key("A")
    manifest(led, n=3)
    h = tmp_path / "h"
    h.mkdir()
    (h / "NOTES.md").write_text("# State\n\nVerdict: FALSE -- the sum is empty for n = 0, so the bound fails\n")
    (h / "Neg_ex.lean").write_text("theorem neg : True := trivial\n")
    fe: Json = {"claim": "the sum is empty for n = 0", "counterexample": "n = 0", "step": 12}
    st: Json = {"final": {"outcome": "refused"}, "rounds": [{"round": 1, "false_exit": fe}]}
    PA.after_run(hole_spec(i), {"slug": "ex"}, h, st, world(led, Queue()))
    (claimed,) = rules(led, "false_claim")
    assert claimed["hole"] == key and claimed["outcome"]["counterexample"] is True
    assert claimed["inputs"]["notes"] == "anywhere"


def test_render_takes_a_scaffold(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from prove2me_agent.runtime import cli

    assert cli.main(["render", "nudge", "resume", "--scaffold", "v27"]) == 0
    assert capsys.readouterr().out


def test_the_canary_kind_runs_either_scaffold(capsys: pytest.CaptureFixture[str]) -> None:
    """`p2m-v18` is a model kind of v22 and v23 (opt-in): `release claims` accepts it, a task pinned to it meets its
    pins, its lane is the lane that claims it, and the tasks it creates are queued under it too."""
    from prove2me_agent.runtime import cli
    from prove2me_agent.runtime import gateway as G
    from prove2me_agent.runtime import release as REL
    from prove2me_agent.runtime import worker as W

    assert REL.model_kinds() == ["p2m-v17", "p2m-v18"] and REL.claims(REL.eligibility()) == []
    assert cli.main(["release", "claims", "--claim-kinds", "p2m-v18"]) == 0
    assert json.loads(capsys.readouterr().out) == {"kinds": ["p2m-v18"]}
    for sc in ("v22", "v27"):
        pins = {"harness_min": "0.4.1", "kind": "p2m-v18", "scaffold": sc, "spec": 2}
        sp: Json = {
            "v": 2,
            "scaffold": sc,
            "pins": pins,
            "trial": "t9",
            "leaf": "N01",
            "leaf_id": "p2m-abc123",
            "group": "open",
        }
        assert W.pin_misses(sp, "0.4.2") == []
        assert G.typed_fields(cast(ModelRun, sp), "hole", gen=1)["kind"] == "p2m-v18"
        bad = {**sp, "pins": {**pins, "kind": "p2m-v9"}}
        assert W.pin_misses(bad, "0.4.2") == [
            f"pins name scaffold {sc!r}, kind 'p2m-v9'; this release runs {sc!r} as 'p2m-v17' or 'p2m-v18'"
        ]
        with pytest.raises(ValueError, match="p2m-v9"):
            G.typed_fields(cast(ModelRun, bad), "hole")
    lanes = [W.Lane("main", "img/p2m:1", None, "p2m-v17"), W.Lane("canary", "img/p2m:2", None, "p2m-v18")]
    t = W.LaneTable.of(lanes, "/none")
    assert t.kinds == ["p2m-v17", "p2m-v18"]
    lane = t.lane_of(None, {"scaffold": "v27", "pins": {"kind": "p2m-v18"}})
    assert lane is not None and lane.name == "canary"
