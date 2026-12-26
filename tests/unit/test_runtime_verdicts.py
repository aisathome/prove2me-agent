# SPDX-License-Identifier: Apache-2.0
"""The check's verdicts, end to end, on invented leaves and files, with Lean faked (tests/lean_fake.py): the plain
check, the disproof file, the holes' goals, the scratch rescue, the outline round (extraction, plausible, the
pre-pass, the gate, salvage) and the in-place round. The real check's equivalence with the research runtime is shown
on recorded runs (tests/regression/test_runtime_check.py)."""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
from typing import Any

import pytest
from lean_fake import FakeLean

from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime.check import outline as O
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger

Json = dict[str, Any]

LEAF: Json = {
    "id": "t1-ex-s1",
    "slug": "ex",
    "theorem_name": "add_zero_example",
    "preamble": "import Mathlib\n",
    "formal_statement": "theorem add_zero_example (n : ℕ) : n + 0 = n := by\n  sorry\n",
    "closure": [],
    "trial": "t1",
    "natural_language_statement": "Adding zero to a natural number changes nothing.",
}
PROOF = "import Mathlib\n\ntheorem solution (n : ℕ) : n + 0 = n := by\n  simp\n"
HOLEY = "import Mathlib\n\ntheorem solution (n : ℕ) : n + 0 = n := by\n  sorry\n"
NEG_PROOF = "import Mathlib\n\ntheorem solution_neg : ¬ (∀ n : ℕ, n + 0 = n) := by\n  simp\n"
OUTLINE = """import Mathlib

theorem step1 (n : ℕ) : n ≤ n + 1 := by
  sorry

theorem step2 (m : ℕ) : m = m := by
  sorry

theorem solution (n : ℕ) : n + 0 = n := by
  have h := step1 n
  have h2 := step2 n
  simpa using h
"""
SIGS = ["(n : ℕ) : n ≤ n + 1", "(m : ℕ) : m = m"]


class Index:
    """The statement index: no Formalpedia answer, or the given one."""

    def __init__(self, fp: Json | None = None) -> None:
        self.fp = fp

    def enrich_hole(self, hl: Json, lf: Json, *, own_paper: bool, plain_only: bool) -> Json:
        if not self.fp:
            return {**hl, "fp": None}
        mods = [str(i["module"]) for i in self.fp["imports"]]
        return {**hl, "fp": self.fp, "preamble": "".join(f"import {m}\n" for m in mods) + str(hl["preamble"])}


class Env:
    def __init__(self, tmp: Path, lean: FakeLean) -> None:
        tick = itertools.count()
        self.tmp, self.lean = tmp, lean
        self.ck = V.Checker(
            lean=lean,
            work=tmp / "work",
            env_key="env1",
            build_timeout_s=600,
            clock=lambda: float(next(tick)),
            stamp=lambda: "stamp",
        )
        self.tree = tmp / "tree"
        (self.tree / "Solutions").mkdir(parents=True)
        self.raw = tmp / "raw"
        self.raw.mkdir()
        self.led = Ledger(DirStore(tmp / "bucket"), "env1")

    def write(self, rel: str, text: str) -> None:
        (self.tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.tree / rel).write_text(text)

    def round(self, role: V.Role | None, *, min_holes: int = 2, leaf: Json | None = None, index: Index | None = None):
        lf = V.Leaf.from_json({**(leaf or LEAF), "v5_role": role})
        return O.Round(
            ck=self.ck,
            lf=lf,
            tree=self.tree,
            raw=self.raw,
            limits=scaffold.load("v22").outline,
            min_holes=min_holes,
            led=self.led,
            index=index or Index(),
            trial="t1",
            task=lf.id,
            gen=1,
            at=X.RoundAt(round=1, last=False),
        )


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path, FakeLean(sigs=list(SIGS)))


def leaf(**kw: Any) -> V.Leaf:
    return V.Leaf.from_json({**LEAF, **kw})


# ----------------------------------------------------------------------------- the plain check


def test_a_proof_is_proved_against_the_target(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", PROOF)
    r = V.check(env.ck, leaf(), env.tree, env.raw)
    assert r["outcome"] == "proved" and r["proved"] and r["verified"] == "kernel-replay-v1"
    assert r["axioms"] == ["propext", "Classical.choice"] and r["same_expr"]
    assert list(r)[:7] == ["leaf", "theorem", "checked_at", "env", "allowed_axioms", "outcome", "proved"]
    assert json.loads((env.raw / "check.json").read_text()) == r
    check_file = (env.raw / "check_file.lean").read_text()
    assert "theorem p2m_check_target (n : ℕ) : n + 0 = n := by\n  sorry" in check_file and "mark P2M_" in check_file
    assert env.lean.calls[0] == "lake build Targets.Sol_ex"


@pytest.mark.parametrize(
    ("text", "outcome", "detail"),
    [
        (None, "no_solution", "no Solutions/Sol_ex.lean"),
        ("import Mathlib\n\ntheorem other : True := trivial\n", "no_solution", "no declaration named `solution`"),
        (PROOF.replace("simp", "exact BAD"), "compile_error", "unknown identifier 'BAD'"),
        (PROOF.replace("simp", "SLOW"), "timeout", "did not compile in 600 s"),
        (PROOF.replace("simp", "exact WRONG"), "type_mismatch", "solution : False"),
        (PROOF.replace("simp", "exact NOTALLOWED"), "refused", "Lean.ofReduceBool"),
        (PROOF.replace("simp", "exact ODD"), "check_error", "_FAIL something_new"),
        (PROOF.replace("simp", "exact UNREADABLE"), "check_error", "cannot be read: OSError"),
        (PROOF.replace("simp", "exact KTIMEOUT"), "timeout", "the check did not run in 600 s"),
        (PROOF.replace("simp", "exact absurd sorry"), "refused", "sorry"),
    ],
)
def test_each_way_a_file_fails(env: Env, text: str | None, outcome: str, detail: str) -> None:
    if text is not None:
        env.write("Solutions/Sol_ex.lean", text)
    r = V.check(env.ck, leaf(), env.tree, env.raw)
    assert r["outcome"] == outcome and not r["proved"]
    assert detail in r["detail"]


def test_a_cpu_limit_over_is_a_timeout(env: Env) -> None:
    r = V.check(env.ck, leaf(), None, env.raw, text=PROOF.replace("simp", "exact CPU"), cpu_s=30)
    assert r["outcome"] == "timeout" and "used over 30 s of CPU" in r["detail"]
    assert any(c.startswith("lake build Solutions") for c in env.lean.calls)


def test_our_own_failures_are_check_errors(env: Env) -> None:
    env.lean.trusted_fails = True
    r = V.check(env.ck, leaf(), None, env.raw, text=PROOF)
    assert r["outcome"] == "check_error" and "do not compile here" in r["detail"]
    env.lean.trusted_fails = False

    class Broken(FakeLean):
        def snapshot(self, ws: Path) -> None:
            raise OSError("a symlink")

    ck = V.Checker(
        lean=Broken(), work=env.tmp / "w2", env_key="e", build_timeout_s=60, clock=lambda: 0.0, stamp=lambda: "s"
    )
    r = V.check(ck, leaf(), None, env.raw, text=PROOF)
    assert r["outcome"] == "check_error" and "build outputs cannot be read" in r["detail"]


def test_the_allow_list_refuses_before_any_compile_and_without_the_scan_too(env: Env) -> None:
    text = PROOF.replace("theorem solution", "@[simp] theorem solution")
    r = V.check(env.ck, leaf(), None, env.raw, text=text, do_scan=False)
    assert r["outcome"] == "refused" and "attribute" in r["detail"] and "refused" not in r
    assert env.lean.calls == []


def test_a_symlinked_solution_is_never_read(env: Env, tmp_path: Path) -> None:
    secret = tmp_path / "host-file"
    secret.write_text(PROOF)
    os.symlink(secret, env.tree / "Solutions" / "Sol_ex.lean")
    r = V.check(env.ck, leaf(), env.tree, env.raw)
    assert r["outcome"] == "refused" and r["detail"] == "the solution file is not a regular file (UnsafePath)"


def test_a_leaf_the_check_cannot_judge_raises() -> None:
    with pytest.raises(V.CheckError, match="no check for role"):
        V.Leaf.from_json({**LEAF, "v5_role": "probe"})
    # an assembly's leaf (the assembly task's own) gets the plain check of the whole proof
    assert V.Leaf.from_json({**LEAF, "v5_role": "asm"}).role is None
    lf = leaf(formal_statement="def f : ℕ := 1\n")
    with pytest.raises(V.CheckError, match="t1-ex-s1"):
        V.target_module(lf, "Sol", None)


def test_the_holes_goals_of_a_file_refused_for_sorry(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", HOLEY)
    r = V.check(env.ck, leaf(), env.tree, env.raw, holes=True)
    assert r["outcome"] == "refused" and r["detail"] == "sorry"
    hs = r["holes"]
    assert hs["rc"] == 0 and hs["holes"] == [{"line": 4, "goal": "x : ℕ\n⊢ x = x"}] and hs["unreached"] == []
    assert "p2m_hole" in (env.raw / "holes_copy.lean").read_text()
    # an earlier round's holes files go before the next check
    env.write("Solutions/Sol_ex.lean", PROOF)
    V.check(env.ck, leaf(), env.tree, env.raw, holes=True)
    assert not (env.raw / "holes_copy.lean").exists()


def test_the_holes_goals_when_the_copy_fails_or_times_out(env: Env) -> None:
    hg = V.hole_goals(env.ck, leaf(), HOLEY.replace("simp", "x") + "theorem t : BAD := sorry\n", env.raw)
    assert (hg["rc"] == 1 and hg["errors"] and hg["unreached"] == []) or hg["holes"]
    slow = V.hole_goals(env.ck, leaf(), HOLEY + "-- SLOW\n", env.raw)
    assert slow == {"rc": None, "timeout": True, "holes": [], "unreached": [4], "errors": []}


def test_a_disproof_is_judged_when_the_solution_is_not_proved(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", HOLEY)
    env.write("Solutions/Neg_ex.lean", NEG_PROOF)
    r = V.check(env.ck, leaf(), env.tree, env.raw, neg=True)
    assert r["outcome"] == "disproved" and r["file"] == "neg" and not r["proved"]
    assert r["solution"] == {"outcome": "refused", "detail": "sorry"} and r["target"] == V.NEG_TARGET
    assert (env.raw / "check_file_neg.lean").exists()


def test_the_posted_disproof_is_judged_against_the_negation_with_no_platform_theorem(env: Env) -> None:
    posted = NEG_PROOF.replace("solution_neg", "solution")  # prove2me's name: the submit task's copy
    r = V.check_posted_disproof(env.ck, leaf(), env.raw, text=posted)
    assert (r["outcome"], r["decl"], r["target"], r["file"], r["proved"]) == (
        "disproved",
        "solution",
        V.NEG_TARGET,
        "neg",
        False,
    )
    assert r["verified"] == "kernel-replay-v1" and json.loads((env.raw / "check.json").read_text()) == r
    assert env.lean.calls[-1].startswith(f"lean --run replay.lean {V.NEG_TARGET} solution ")
    assert V.check_posted_disproof(env.ck, leaf(), env.raw, text=NEG_PROOF)["outcome"] == "no_solution"
    # a platform theorem, even one the leaf's Formalpedia list lets a proof import
    fp = {"imports": [{"module": "Theorems.Thm_Foo_baz", "name": "Foo.baz", "author": "someone"}]}
    imported = "import Theorems.Thm_Foo_baz\n" + posted
    r = V.check_posted_disproof(env.ck, leaf(fp=fp), env.raw, text=imported)
    assert r["outcome"] == "refused" and "platform theorem" in r["detail"], r


def test_an_unfinished_disproof_is_the_verdict_or_kept_aside(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", HOLEY)
    env.write("Solutions/Neg_ex.lean", NEG_PROOF.replace("simp", "exact BAD"))
    r = V.check(env.ck, leaf(), env.tree, env.raw, neg=True)
    assert r["outcome"] == "compile_error" and r["detail"].startswith("Solutions/Neg_ex.lean: ")
    r = V.check(env.ck, leaf(), env.tree, env.raw, neg=True, neg_aside=True)
    assert r["outcome"] == "refused" and r["neg"]["outcome"] == "compile_error"
    # no disproof file: the solution's verdict
    (env.tree / "Solutions" / "Neg_ex.lean").unlink()
    assert V.check(env.ck, leaf(), env.tree, env.raw, neg=True)["outcome"] == "refused"


def test_formalpedia_imports_are_allowed_axioms(env: Env) -> None:
    fp = {"commit": "c", "imports": [{"module": "Theorems.Foo", "name": "Foo.bar"}], "defs": []}
    text = "import Mathlib\nimport Theorems.Foo\n\ntheorem solution (n : ℕ) : n + 0 = n := by\n  simp\n"
    r = V.check(env.ck, leaf(fp=fp), None, env.raw, text=text)
    assert r["outcome"] == "proved" and "Foo.bar" in r["axioms"]
    assert "Foo.bar" in (env.raw / "check_file.lean").read_text()
    # a platform theorem the task was not given is refused by the scan
    r = V.check(env.ck, leaf(), None, env.raw, text=text)
    assert r["outcome"] == "refused"


# ----------------------------------------------------------------------------- the scratch rescue


def test_a_scratch_file_that_proves_the_statement_rescues_the_round(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", HOLEY)
    env.write("Scratch.lean", PROOF)
    env.write("Scratch2.lean", "-- no solution here\n")
    res = O.check_round(env.round(None))
    assert res["outcome"] == "proved" and res["scratch_rescue"]["file"] == "Scratch.lean"
    assert res["scratch_rescue"]["was"]["outcome"] == "refused"
    assert (env.raw / "solution.lean").read_text() == PROOF


def test_a_refused_scratch_file_is_not_checked_again(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", HOLEY)
    env.write("Scratch.lean", PROOF.replace("simp", "exact WRONG"))
    res = O.check_round(env.round(None))
    assert res["outcome"] == "refused"
    assert (env.raw / "scratch-rescue" / "Scratch" / "tried.sha").exists()
    scratch_ws = env.ck.ws(f"{LEAF['id']}-scratch")  # a scratch file is compiled as the solution, in this workspace
    assert scratch_ws in env.lean.workspaces
    n = len(env.lean.workspaces)
    O.check_round(env.round(None))
    assert scratch_ws not in env.lean.workspaces[n:]
    assert V.scratch_rescue(env.ck, leaf(), env.tree, env.raw, {"outcome": "proved"}) == {"outcome": "proved"}
    assert V.scratch_files(env.tmp / "missing") == []


# ----------------------------------------------------------------------------- the hidden `sorry`


def test_a_sorry_the_text_does_not_show() -> None:
    text = "import Mathlib\n\ntheorem a : 1 = 1 := by\n  apply?\n\ntheorem b : 2 = 2 := by\n  sorry\n"
    log = "warning: Solutions/Sol_ex.lean:3:8: declaration uses 'sorry'\n"
    hits = V.hidden_sorries(text, log, "Solutions/Sol_ex.lean")
    assert hits == [
        {
            "line": 3,
            "decl": "a",
            "why": "uses `sorry` without one in its text (`apply?` admits its goal when it finds no complete proof)",
        }
    ]
    assert V.hidden_sorries(text, "", "Solutions/Sol_ex.lean")[0]["why"].startswith("`apply?` left in it")
    assert "`a` (line 3)" in V.hidden_text(hits)


# ----------------------------------------------------------------------------- the outline round


def test_an_outline_that_compiles_with_its_holes_is_an_outline(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", OUTLINE)
    env.write("PLAN.md", "1. step one\n2. step two\n")
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "outline" and res["detail"] == "compiles with 2 `sorry`"
    assert res["plan"] == {"exists": True, "bytes": 24, "lines": 2}
    m = json.loads((env.raw / "outline" / "outline.json").read_text())
    assert m["n"] == 2 and m["lemmas"] == 2 and m["rejected"] is None and m["plausible"]["tried"] == 2
    assert [r["status"] for r in m["holes"]] == ["open", "open"]
    key = m["holes"][0]["key"]
    assert env.led.statement(key) is not None and env.led.proof(key) is None


def test_the_unchanged_skeleton_is_no_outline(env: Env) -> None:
    sk = "import Mathlib\n\ntheorem solution (n : ℕ) : n + 0 = n := by\n  sorry\n"
    (env.raw / "skeleton.json").write_text(json.dumps({"seeded": True, "form": "open"}))
    env.write("Solutions/Sol_ex.lean", sk)
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "refused" and res["plan"] == {"exists": False}


def test_the_gate_refuses_too_few_real_steps_and_the_claim_restated(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", OUTLINE)
    res = O.check_round(env.round("skeleton", min_holes=3))
    assert res["outcome"] == "degenerate_outline" and res["gate"] == {"rule": "too_few", "holes": [0, 1]}
    assert "at least 3 steps" in res["detail"]
    env.lean.sigs = ["(n : ℕ) : n + 0 = n", "(m : ℕ) : m = m"]
    env.write("Solutions/Sol_ex.lean", OUTLINE.replace("n ≤ n + 1", "n + 0 = n"))
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "degenerate_outline" and res["gate"]["rule"] == "main_claim"
    assert "hole 1 (line 4)" in res["detail"]


def test_steps_the_pre_pass_closes_are_proved_and_an_all_closed_outline_is_checked_whole(env: Env) -> None:
    env.lean.closes = {"rfl"}
    env.write("Solutions/Sol_ex.lean", OUTLINE)
    res = O.check_round(env.round("skeleton"))
    m = json.loads((env.raw / "outline" / "outline.json").read_text())
    assert [r["reused"] for r in m["holes"]] == ["prepass:rfl", "prepass:rfl"]
    assert m["prepass"]["closed"] == 2 and m["all_closed"]["waived"] == "too_few"
    assert res["outcome"] == "outline"
    assert env.led.proof(m["holes"][0]["key"])["by"] == "prepass:rfl"  # type: ignore[index]
    # the next round finds the proofs in the ledger
    O.check_round(env.round("skeleton"))
    m = json.loads((env.raw / "outline" / "outline.json").read_text())
    assert [r["reused"] for r in m["holes"]] == ["ledger", "ledger"]


def test_exact_suggestions_close_a_step(env: Env) -> None:
    env.lean.closes = {"exact?"}
    env.write("Solutions/Sol_ex.lean", OUTLINE)
    O.check_round(env.round("skeleton", min_holes=1))
    m = json.loads((env.raw / "outline" / "outline.json").read_text())
    assert m["holes"][0]["prepass"]["by"] == "exact?"
    proof = env.led.proof(m["holes"][0]["key"])
    assert proof is not None and "exact Nat.le_refl _" in proof["text"]


def test_a_counterexample_marks_a_step_false_and_a_known_false_step_refuses(env: Env) -> None:
    env.lean.counterexample = True
    env.write("Solutions/Sol_ex.lean", OUTLINE)
    res = O.check_round(env.round("skeleton", min_holes=1))
    m = json.loads((env.raw / "outline" / "outline.json").read_text())
    assert [r["status"] for r in m["holes"]] == ["false", "false"] and m["plausible"]["false"] == 2
    assert res["outcome"] == "outline"  # this outline's own plausible run does not refuse it
    key = m["holes"][0]["key"]
    env.led.add_attempt(
        key, "t1-other-h01", {"task": "t1-other-h01", "failure": "false", "at": "x", "counterexample": "n := 3"}
    )
    env.lean.counterexample = False
    res = O.check_round(env.round("skeleton", min_holes=1))
    assert res["outcome"] == "degenerate_outline" and res["gate"]["rule"] == "known_false"
    assert "counterexample: n := 3" in res["detail"]


def test_a_step_proved_in_another_context_is_reused(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", OUTLINE)
    O.check_round(env.round("skeleton"))
    m = json.loads((env.raw / "outline" / "outline.json").read_text())
    row = m["holes"][1]
    other = "0" * 64
    env.led.put_statement(other, {"key": other, "sig_key": row["leaf"]["hole"]["sig_key"], "leaf": {}})
    env.led.put_proof(other, {"text": "import Mathlib\n\ntheorem solution (m : ℕ) : m = m := rfl\n", "by": "model"})
    O.check_round(env.round("skeleton"))
    m = json.loads((env.raw / "outline" / "outline.json").read_text())
    assert m["holes"][1]["reused"] == "same statement elsewhere" and m["holes"][1]["by"] == "model"


def test_a_step_whose_imports_do_not_compile_drops_them(env: Env) -> None:
    fp = {
        "commit": "c",
        "imports": [{"module": "Theorems.BAD", "name": "BAD.x"}],
        "defs": [],
        "exact": [],
        "candidates": [],
        "hits": {"exact": 0},
    }
    env.write("Solutions/Sol_ex.lean", OUTLINE)
    O.check_round(env.round("skeleton", index=Index(fp)))
    m = json.loads((env.raw / "outline" / "outline.json").read_text())
    assert m["holes"][0]["formalpedia"]["dropped"].startswith("the statement with its imports did not compile")
    assert m["holes"][0]["kind"] == "lemma"


def test_the_size_limits_data_as_sorry_and_hidden_sorry_refuse(env: Env) -> None:
    many = "import Mathlib\n\n" + "".join(f"theorem s{i} : {i} = {i} := by\n  sorry\n\n" for i in range(13))
    env.write("Solutions/Sol_ex.lean", many + "theorem solution (n : ℕ) : n + 0 = n := by\n  simp\n")
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "inline_proof" and res["shape"]["rule"] == "too_many_holes"
    env.write("Solutions/Sol_ex.lean", OUTLINE.replace("theorem step2 (m : ℕ) : m = m", "def k : ℕ"))
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "degenerate_outline" and res["gate"]["rule"] == "sorry_def"
    env.write("Solutions/Sol_ex.lean", OUTLINE.replace("  have h2 := step2 n\n", "  have h2 : True := by apply?\n"))
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "axioms" and res["hidden_sorry"][0]["decl"] == "solution"


def test_a_long_inline_proof_is_feedback_only(env: Env) -> None:
    long = "theorem helper (n : ℕ) : n = n := by\n" + "  skip\n" * 5 + "  rfl\n\n"
    env.write("Solutions/Sol_ex.lean", OUTLINE.replace("theorem solution", long + "theorem solution"))
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "outline" and res["shape"]["decls"][0]["decl"] == "helper"
    assert "; inline proofs over the limits: `helper` (6 lines)" in res["detail"]


def test_an_outline_that_does_not_compile_is_salvaged(env: Env) -> None:
    broken = OUTLINE.replace(
        "theorem step2 (m : ℕ) : m = m := by\n  sorry", "theorem step2 (m : ℕ) : m = m := by\n  exact BAD"
    )
    env.write("Solutions/Sol_ex.lean", broken)
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "outline" and res["salvaged"]
    assert res["detail"].endswith("after salvage (1 block replaced by `sorry`)")
    assert (env.raw / "solution.presalvage.lean").read_text() == broken
    assert "exact BAD" not in (env.tree / "Solutions" / "Sol_ex.lean").read_text()
    sv = json.loads((env.raw / "salvage.json").read_text())
    assert sv["ok"] and sv["passes"][0]["actions"][0]["decl"] == "step2"


def test_salvage_that_replaces_the_whole_main_proof_is_refused(env: Env) -> None:
    broken = OUTLINE.replace("  simpa using h\n", "  exact BAD\n").replace(
        "  have h := step1 n\n  have h2 := step2 n\n", ""
    )
    env.write("Solutions/Sol_ex.lean", broken)
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "compile_error" and res["salvage"]["refused"]["rule"] == "main_replaced"
    env.write("Solutions/Sol_ex.lean", OUTLINE.replace("theorem solution (n : ℕ)", "theorem solution (n : BAD)"))
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "compile_error" and "statement of `solution` does not compile" in res["salvage"]["reason"]


def test_a_changed_statement_is_not_salvaged(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", OUTLINE.replace("simpa using h", "exact WRONG"))
    res = O.check_round(env.round("skeleton"))
    assert res["outcome"] == "type_mismatch" and "salvage" not in res


# ----------------------------------------------------------------------------- the in-place round

SEED = """import Mathlib

namespace P2MHole01_abcd
theorem solution (n : ℕ) : n = n := sorry
end P2MHole01_abcd

theorem solution (n : ℕ) : n + 0 = n := by
  sorry
"""


def test_the_in_place_round(env: Env) -> None:
    lf = {**LEAF, "seed_text": SEED, "v5_blocks": ["P2MHole01_abcd"]}
    env.write("Solutions/Sol_ex.lean", SEED.replace("  sorry\n", "  have := P2MHole01_abcd.solution n\n  simp\n"))
    res = O.check_round(env.round("rest", leaf=lf))
    assert res["outcome"] == "rest_done" and res["detail"] == "compiles with 1 `sorry` (all in the lemma blocks)"
    env.write("Solutions/Sol_ex.lean", SEED)
    res = O.check_round(env.round("rest", leaf=lf))
    assert (
        res["outcome"] == "refused" and res["detail"] == "the lemma blocks changed, or a `sorry` is left outside them"
    )
    env.write("Solutions/Sol_ex.lean", SEED.replace("  sorry\n", "  exact WRONG\n"))
    res = O.check_round(env.round("rest", leaf=lf))
    assert res["outcome"] == "type_mismatch" and res["detail"] == "solution : False"
    env.write("Solutions/Sol_ex.lean", SEED.replace("  sorry\n", "  exact BAD\n"))
    assert O.check_round(env.round("rest", leaf=lf))["outcome"] == "compile_error"


def test_a_hole_round_gets_goals_and_its_disproof(env: Env) -> None:
    env.write("Solutions/Sol_ex.lean", HOLEY)
    res = O.check_round(env.round("hole"))
    assert res["outcome"] == "refused" and res["holes"]["holes"]
