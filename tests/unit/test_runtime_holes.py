# SPDX-License-Identifier: Apache-2.0
"""The check's text rules on small invented inputs: the lexer, the scan, the holes' text (commands, scopes, context,
the dry assembly and the assembly), the pre-pass's files and tactics, the gate's comparisons, salvage, the index
helpers and the symlink-safe file access."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.runtime import index as PI
from prove2me_agent.runtime import lean_text, safefs
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.check import outline as O
from prove2me_agent.runtime.check import scan as S
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger

Json = dict[str, Any]
REL = "Solutions/Sol_ex.lean"

# ----------------------------------------------------------------------------- the lexer


def test_the_lexer_sees_strings_chars_comments_and_interpolation() -> None:
    text = (
        'def a := "x -- y" -- c\n/- outer /- inner -/ still -/ def b := \'"\'\n'
        'def c := r#"raw "q""#\ndef d := s!"{x}"\n'
    )
    lx = lean_text.lex(text, literals=True)
    assert "-- y" not in lx.mask and "inner" not in lx.mask and "raw" not in lx.mask
    assert lean_text.comments(text)[0] == (text.index("-- c"), text.index("\n"))
    assert [a for a, _, _ in lean_text.strings(text)] == [text.index('"x'), text.index('"{x}"')]
    assert lean_text.braced_strings(text) == [4]  # the line of the interpolated string
    assert lean_text.literal_spans(text)
    assert "x -- y" in lean_text.code_mask(text, literals=False)


def test_the_target_and_skeleton_helpers() -> None:
    pre = "import Mathlib\nimport Theorems.Foo\n\nnamespace N\ndef f (n : ℕ) : ℕ := n\nend N\n"
    mods, rest = lean_text.split_preamble(pre)
    assert mods == ["Mathlib", "Theorems.Foo"] and rest.strip().startswith("namespace N")
    stmt = "namespace N\ntheorem t (n : ℕ) : f n = n := by\n  sorry\nend N\n"
    renamed, _, target = lean_text.rename_target(pre, stmt)
    assert "theorem _root_.p2m_check_target" in renamed or "p2m_check_target" in renamed
    assert target.endswith("p2m_check_target")
    sk = lean_text.skeleton(pre, stmt, "open")
    assert sk is not None and "theorem solution (n : ℕ) : f n = n" in sk
    assert lean_text.skeleton(pre, "def g : ℕ := 1\n", "root") is None
    assert lean_text.code_of("theorem a : 1 = 1 := rfl -- c\n") == lean_text.code_of("theorem a : 1 = 1 := rfl\n")


def test_a_theorems_statement_as_written() -> None:
    stmt = "(n : ℕ) (h : 0 < n) :\n    (⟨n - 1, by have := h; omega⟩ : Fin n).val = let m := n; m - 1"
    formal = f"namespace N\n/-- theorem doc := by -/\ntheorem t {stmt} := by\n  sorry\n\nend N\n"
    assert lean_text.target_statement(formal) == f" {stmt} "
    assert lean_text.target_statement(f"theorem t {stmt} := sorry") == f" {stmt} "
    assert (
        lean_text.target_statement("theorem t.{u} (α : Type u) : α = α := by sorry\n") == ".{u} (α : Type u) : α = α "
    )
    # a proof that is not `sorry`, text after it, or a `:=` the scan takes for the proof's: no statement
    assert lean_text.target_statement(f"theorem t {stmt} := by\n  simp\n") is None
    assert lean_text.target_statement(f"theorem t {stmt} := by sorry\ntheorem u : True := trivial\n") is None
    assert lean_text.target_statement("theorem t : letI x := 1; x = 1 := by sorry\n") == " : letI x := 1; x = 1 "
    assert lean_text.target_statement("theorem t : True ∧ show 1 = 1 from (by rfl : 1 = 1) := by sorry\n") is not None
    assert lean_text.target_statement("def t : ℕ := sorry\n") is None
    sol = f"namespace H\ntheorem solution : True := trivial\nend H\ntheorem solution {stmt} :=\n  fun x => x\n"
    assert lean_text.solution_statement(sol) == f" {stmt} "
    assert lean_text.solution_statement(f"set_option maxHeartbeats 400000 in theorem solution {stmt} := by\n") == (
        f" {stmt} "
    )
    assert lean_text.solution_statement(f"theorem solution.{{u}} {stmt} := rfl") == f".{{u}} {stmt} "
    assert lean_text.solution_statement(sol, "t") is None
    assert lean_text.solution_statement("theorem solution (n : ℕ) : n = n\n") is None  # no proof
    assert lean_text.solution_statement("theorem solution_neg : True := trivial\ndef solution : ℕ := 1\n") is None


def test_explicit_universes_stay_after_the_renamed_target() -> None:
    stmt = "namespace N\ntheorem t.{u} (α : Type u) : α = α := by\n  sorry\nend N\n"
    renamed, full, target = lean_text.rename_target("", stmt)
    assert "theorem p2m_check_target.{u} (α : Type u)" in renamed
    assert (full, target) == ("N.t", "N.p2m_check_target")
    assert lean_text.target_name("", stmt) == "N.t"
    renamed, full, target = lean_text.rename_target("", "theorem A.t.{u, v} : True := by\n  sorry\n")
    assert renamed.startswith("theorem A.p2m_check_target.{u, v} : True") and full == "A.t"
    sk = lean_text.skeleton("", "theorem t.{u} (α : Type u) : α = α := by\n  sorry\n", "root")
    assert sk is not None and "theorem _root_.solution.{u} (α : Type u) : α = α := by\n  sorry" in sk


# ----------------------------------------------------------------------------- the scan


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("@[simp] theorem x : True := trivial", S.ATTRIBUTE),
        ('macro "x" : tactic => `(tactic| rfl)', S.SYNTAX),
        ("instance : Inhabited ℕ := ⟨0⟩", S.INSTANCE),
        ("#eval 1", S.META),
        ("unsafe def x : ℕ := 1", S.LOWLEVEL),
        ("open Lean in theorem x : True := trivial", S.LEAN_NAME),
        ("set_option debug.skipKernelTC true in theorem x : True := trivial", S.OPTION),
        ("import Lean", S.IMPORT),
    ],
)
def test_each_reason_of_the_allow_list(line: str, reason: str) -> None:
    text = f"import Mathlib\n\n{line}\n\ntheorem solution : True := trivial\n"
    found = S.allow_lines(text, "import Mathlib\n", "theorem t : True := by\n  sorry\n")
    assert reason in found


def test_the_scan_takes_the_given_lines_and_formalpedia_imports() -> None:
    pre = "import Mathlib\n\nnoncomputable def f : ℕ := 1\n"
    text = "import Mathlib\nimport Theorems.Foo\n\nnoncomputable def f : ℕ := 1\n\ntheorem solution : f = 1 := rfl\n"
    fp: Json = {"imports": [{"module": "Theorems.Foo", "name": "Foo.x"}]}
    assert S.scan(text, pre, "theorem t : f = 1 := by\n  sorry\n", fp) == []
    assert S.scan(text, pre, "theorem t : f = 1 := by\n  sorry\n", None)[0].startswith("imports a platform theorem")
    assert S.scan("theorem solution : 1 = 1 := by\n  sorry\n", "", "", None) == ["sorry"]
    assert "axiom" in S.scan("axiom x : False\ntheorem solution : False := x\n", "", "", None)[0]
    assert S.deny_lines("theorem x : True := by\n  native_decide\n")


# ----------------------------------------------------------------------------- the holes' text

FILE = """import Mathlib

universe u
namespace Foo
open Nat
variable (k : ℕ)

def double (n : ℕ) : ℕ := 2 * n

theorem solution (n : ℕ) : double n = n + n := by
  have h : double n = 2 * n := sorry
  omega
end Foo
"""


def test_commands_scopes_and_context() -> None:
    cmds = H.commands(FILE)
    kinds = [c.kind for c in cmds]
    assert "theorem" in kinds and "def" in kinds
    i = H.enclosing(cmds, FILE.index("sorry"))
    assert i is not None and cmds[i].name == "solution"
    assert H.namespaces(cmds, i) == ["Foo"]
    assert H.universes_declared(cmds, i) == ["u"]
    assert H.scope_lines(FILE, i, cmds) == ["open Foo", "open Nat", "universe u"]
    ctx = H.context_text(FILE, i, cmds)
    assert ctx is not None and "def double" in ctx
    assert H.enclosing(cmds, 0) is None or cmds[0].start == 0


def test_signatures_keys_and_statements() -> None:
    assert H.split_signature("{α : Type} (x : α) [inst : Inhabited α] : x = x") == (
        ["{α : Type}", "(x : α)", "[inst : Inhabited α]"],
        "x = x",
    )
    assert H.explicit_names("(a b : ℕ) (h : a < b) : a ≤ b") == ["a", "b", "h"]
    assert H.statement_key("(n : ℕ) : n = n", "ctx", "e") != H.statement_key("(n : ℕ) : n = n", "ctx2", "e")
    assert H.signature_key("(n : ℕ) :  n = n") == H.signature_key("(n : ℕ) : n = n")
    assert H.parse_statement("theorem aisathome_extracted.{u} (x : Sort u) : x = x := sorry") == {
        "cmd": "theorem",
        "levels": ["u"],
        "sig": "(x : Sort u) : x = x",
    }
    assert H.parse_statement("not a statement") is None


def test_extraction_judges_each_hole() -> None:
    text = "import Mathlib\n\ntheorem solution (n : ℕ) : n = n := by\n  sorry\n\ndef d : ℕ := sorry\n"
    copy = H.standin_copy(text)
    (l1, c1), (l2, c2) = copy.copy_pos
    out = "\n".join(
        [
            f"info: {REL}:{l1}:{c1}: aisathome_hole:tactic",
            f"info: {REL}:{l1}:{c1}: theorem aisathome_extracted (n : ℕ) : n = ?m := sorry",
            f"info: {REL}:{l2}:{c2}: aisathome_hole:term",
            f"info: {REL}:{l2}:{c2}: def aisathome_extracted : ℕ := sorry",
        ]
    )
    h1, h2 = H.extracted(out, REL, copy)
    assert h1.why == "the statement holds a `sorry`, a metavariable or an inaccessible name"
    assert h2.why == "the hole is data (a `def`), not a proposition" and h2.position == "term"
    assert (H.extracted("", REL, copy)[0].why or "").startswith("not reached")
    twice = out + f"\ninfo: {REL}:{l1}:{c1}: aisathome_hole:tactic"
    assert H.extracted(twice, REL, copy)[0].why == "elaborated 2 times (one `sorry` for several goals)"
    goal = f"info: {REL}:{l1}:{c1}: aisathome_hole:tactic\ninfo: {REL}:{l1}:{c1}: n : ℕ\n⊢ n = n"
    assert H.extracted(goal, REL, copy)[0].why == "extract_goal gave no statement (goal printed)"


def test_the_dry_assembly_and_the_assembly() -> None:
    text = "import Mathlib\n\ntheorem solution (n : ℕ) : n = n := by\n  sorry\n"
    hole: H.DryHole = {
        "offset": text.index("sorry"),
        "block": "B01",
        "sig": "(n : ℕ) : n = n",
        "levels": ["v"],
        "position": "tactic",
    }
    dry = H.dry_assembly(text, [hole])
    assert "namespace B01\nuniverse v\ntheorem solution (n : ℕ) : n = n := sorry\nend B01" in dry
    assert "(first | exact B01.solution n | (apply B01.solution <;> assumption))" in dry
    with pytest.raises(ValueError, match="no `sorry`"):
        H.dry_assembly(text, [{**hole, "offset": 0}])
    proof = "import Mathlib\nimport Aesop\nopen Nat\n\ntheorem solution (n : ℕ) : n = n := rfl\n"
    done = H.assemble(dry, {"B01": {"text": proof, "drop": ["open Nat"]}})
    assert "import Aesop" in done and ":= rfl" in done and "open Nat" not in done
    with pytest.raises(ValueError, match="not in the base"):
        H.assemble(text, {"B01": {"text": proof, "drop": []}})
    err = f"error: {REL}:{dry.splitlines().index('theorem solution (n : ℕ) : n = n := sorry') + 1}:0: bad"
    assert H.failed_blocks(err, REL, dry, ["B01"]) == {"B01"}


# ----------------------------------------------------------------------------- the pre-pass and plausible

SK = "import Mathlib\n\n/-- doc -/\ntheorem solution (n : ℕ) : 2 ^ n / 2 ^ n = 1 := by\n  sorry\n"


def test_the_pre_pass_file_and_its_results() -> None:
    f = X.prepass_file(SK, ("rfl", ("formalpedia:Foo.x", "exact Foo.x")))
    assert f is not None
    text, rows = f
    assert "/- doc -/" in text and text.count("example") == 2 and rows[1]["text"] == "exact Foo.x"
    assert X.prepass_file("theorem other : True := trivial\n") is None
    small = "theorem solution : True := by\n  sorry\n"
    f2 = X.prepass_file(small, ("exact?", "try?"))
    assert f2 is not None and f2[0].startswith("import Mathlib.Tactic.NormNum")
    _, rows2 = f2
    out = (
        f"info: {REL}:{rows2[0]['lines'][0] + 1}:0: Try this: [apply] exact trivial\n"
        f"info: {REL}:{rows2[1]['lines'][0] + 1}:0: Try these:\n  [apply] simp\n  [apply] trivial"
    )
    assert X.prepass_closed(out, REL, rows2) == [
        {"tactic": "exact?", "body": "exact trivial"},
        {"tactic": "try?", "body": "simp"},
    ]
    assert X.try_suggestion("nothing") is None
    assert X.by_of("formalpedia:Foo.x") == "formalpedia:Foo.x" and X.by_of("simp") == "prepass:simp"


def test_the_pre_pass_tactics_for_arithmetic_and_definitions() -> None:
    tacs = X.prepass_tactics("(n : ℕ) : (2 : ℕ) ^ n / (2 : ℕ) ^ n = 1")
    assert PI.tactic_name(tacs[-2]) == "generalize" and PI.tactic_name(tacs[-1]) == "exact?"
    assert X.prepass_tactics("(x : ℝ) : x ^ n = x ^ n") == X.PREPASS
    more = X.with_more(X.PREPASS)
    assert more.index("nlinarith") == more.index("linarith") + 1 and more.index("try?") == more.index("exact?") - 1
    unf = X.unfold_tactics("(n : ℕ) : double n = n + n")
    assert ("unfold double", "(unfold double) <;> simp") in unf
    assert X.unfold_tactics("(n : ℕ) : n < n + 1") == ()
    assert X.with_unfold(("rfl", "exact?"), "(n : ℕ) : double n = n + n")[1] == (
        "unfold double",
        "(unfold double) <;> simp",
    )
    assert X.untestable("(α : Type) (x : α) : x = x") and not X.untestable("(n : ℕ) : n = n")


def test_the_gate_compares_the_claim() -> None:
    fs = "theorem t (a b : ℕ) : a + b = b + a ∧ a ≤ a + b := by\n  sorry\n"
    part = [{"index": 0, "line": 3, "sig": "(a b : ℕ) : a ≤ a + b"}, {"index": 1, "line": 5, "sig": "(x : ℕ) : x = x"}]
    g = X.gate(fs, part, 1)
    assert g is not None and g["rule"] == "main_claim" and g["holes"] == [0]
    swapped = [{"index": 0, "line": 3, "sig": "(a b : ℕ) : b + a = a + b"}]
    assert (X.gate(fs, swapped, 1) or {}).get("rule") == "main_claim"
    eq = "theorem t (a b : ℕ) : a + b = b + a := by\n  sorry\n"
    half = [
        {"index": 0, "line": 3, "sig": "(a b : ℕ) : a + b ≤ b + a"},
        {"index": 1, "line": 4, "sig": "(m : ℕ) : m = m"},
    ]
    g = X.gate(eq, half, 1)
    assert g is not None and "is one direction of" in g["text"]
    near = [
        {"index": 0, "line": 3, "sig": "(a b : ℕ) : a + b = Nat.add b a"},
        {"index": 1, "line": 4, "sig": "(m : ℕ) : m = m"},
    ]
    assert (X.gate(eq, near, 1) or {}).get("rule") == "main_claim"
    near[0]["by"] = "prepass:simp"
    assert X.gate(eq, near, 1) is None
    few = X.gate(eq, [{"index": 0, "line": 3, "sig": "(m : ℕ) : m = m", "reused": "prepass:rfl"}], 1)
    assert few is not None and few["rule"] == "too_few" and "at least one step" in few["text"]
    assert X.leaf_claim("def x := 1") is None


def test_known_false_and_unfaithful(tmp_path: Path) -> None:
    led = Ledger(DirStore(tmp_path), "e")
    rows = [{"index": 0, "kind": "lemma", "key": "k1", "line": 3}, {"index": 1, "kind": "inplace"}]
    assert X.known_false(led, rows, "task") is None
    led.add_attempt("k1", "other", {"task": "other", "at": "1", "claimed_false": {"claim": "n = 0 fails"}})
    g = X.known_false(led, rows, "task")
    assert g is not None and "claimed false by its task (not verified): n = 0 fails" in g["text"]
    led.add_attempt("k1", "other2", {"task": "other2", "at": "2", "failure": "false", "disproof_text": "x"})
    g = X.known_false(led, rows, "task")
    assert g is not None and "its negation was proved" in g["text"]
    row: Json = {"status": "proved", "by": "prepass:rfl", "reused": "prepass:rfl"}
    X.unfaithful(row)
    assert row == {"status": "open", "unfaithful": {"status": "proved", "reused": "prepass:rfl", "by": "prepass:rfl"}}
    open_row: Json = {"status": "open"}
    X.unfaithful(open_row)
    assert open_row == {"status": "open"}


def test_reuse_texts_move_and_paste_the_context() -> None:
    other = {"extra_defs": {"o_ctx": "def helper : ℕ := 1\n"}}
    hl = {"extra_defs": {"m_ctx": "def mine : ℕ := 2\n"}}
    text = "import Mathlib\nimport Definitions.Def_o_ctx\n\ntheorem solution : helper = 1 := rfl\n"
    got = X.reuse_texts(text, other, hl)
    assert [how for _, how in got] == ["moved", "pasted"]
    assert "import Definitions.Def_m_ctx" in got[0][0] and "Def_o_ctx" not in got[0][0]
    assert "def helper : ℕ := 1" in got[1][0]


# ----------------------------------------------------------------------------- salvage


def test_salvage_passes_choose_the_block_around_each_error() -> None:
    text = (
        "theorem helper : True := by\n  exact BAD\n\n"
        "def broken : ℕ := BAD\n\n"
        "theorem solution (n : ℕ) : n = n := by\n"
        "  have h : n = n := by\n    exact BAD\n"
        "  · exact BAD\n"
        "  rfl\n"
    )
    lines = text.splitlines()
    errs = "\n".join(
        f"error: {REL}:{i + 1}:{ln.index('BAD')}: unknown identifier 'BAD'" for i, ln in enumerate(lines) if "BAD" in ln
    )
    out, acts, why = O.salvage_pass(text, errs, REL)
    assert why is None
    assert [(a["action"], a["decl"]) for a in acts] == [
        ("sorry", "helper"),
        ("removed", "broken"),
        ("sorry_block", "solution"),
        ("sorry_block", "solution"),
    ]
    assert "def broken" not in out and "· sorry" in out
    assert O.salvage_pass(text, "", REL)[2] == "Lean's output has no error in the file"
    assert "outside a declaration" in (O.salvage_pass("#check BAD\n", f"error: {REL}:1:7: x", REL)[2] or "")


def test_salvage_stops_and_says_why() -> None:
    text = "theorem helper : True := by\n  exact BAD\n\ntheorem solution : True := helper\n"
    err = f"error: {REL}:2:8: unknown identifier 'BAD'"

    def fails(t: str, k: int) -> Json:
        return {"ok": False, "outcome": "compile_error", "output": err, "rel": REL}

    sv = O.salvage(text, err, REL, fails, 2)
    assert not sv["ok"] and sv["reason"] == "it still does not compile after 2 passes"

    def other(t: str, k: int) -> Json:
        return {"ok": False, "outcome": "type_mismatch", "detail": "changed", "output": "", "rel": REL}

    sv = O.salvage(text, err, REL, other, 3)
    assert sv["reason"] == "after pass 1: type_mismatch (changed)"
    eqns = "def f : ℕ → ℕ\n  | 0 => BAD\n  | n + 1 => n\n\ntheorem g : ∀ n, f n = f n\n  | 0 => BAD\n  | _ => rfl\n"
    out, acts, _ = O.salvage_pass(eqns, f"error: {REL}:2:9: x\nerror: {REL}:6:9: y", REL)
    assert [a["action"] for a in acts] == ["removed", "sorry"] and "theorem g : ∀ n, f n = f n := by\n  sorry" in out


def test_the_shape_and_size_records() -> None:
    assert O.too_long("x\n" * 301, 300) is not None and O.too_long("x\n", 300) is None
    main = "theorem solution : True := by\n" + "  skip\n" * 3 + "  trivial\n"
    sh = O.shape(main, 2)
    assert sh is not None and sh["decls"][0]["main"] and "more than 2" in sh["text"]
    assert O.sorry_def_text([{"decl": "k", "keyword": "def", "line": 3}]).startswith("The outline was refused: `k`")


# ----------------------------------------------------------------------------- the assembly and the index


def test_the_assembly_text_and_its_imports(tmp_path: Path) -> None:
    led = Ledger(DirStore(tmp_path), "e")
    base = "import Mathlib\nimport Theorems.Unlisted\n\nnamespace B01\ntheorem solution : True := sorry\nend B01\n"
    hl: Json = {"hole": {"drop": []}, "extra_defs": {"c": "def c := 1"}, "fp": None}
    m: Json = {
        "env": "e",
        "base": base,
        "holes": [{"kind": "lemma", "key": "k", "index": 0, "block": "B01", "leaf": hl}],
    }
    with pytest.raises(ValueError, match="hole 1 is not proved"):
        A.assembly_text(m, led)
    led.put_proof("k", {"text": "import Mathlib\nimport Definitions.Def_c\n\ntheorem solution : True := trivial\n"})
    out = A.assembly_text(m, led)
    assert "trivial" in out and "Theorems.Unlisted" not in out and "Def_c" not in out
    with pytest.raises(ValueError, match="in-place holes are not proved"):
        A.assembly_text({**m, "inplace": 1}, led)
    led.put_proof(A.rest_key(m), {"text": base})
    assert "trivial" in A.assembly_text({**m, "inplace": 1}, led)
    assert A.blocks_intact(base, base, ["B01"]) and not A.blocks_intact(base, "x", ["B01"])
    assert A.holes_outside_blocks(base + "theorem z : True := sorry\n", ["B01"]) == 1


def test_the_index_helpers() -> None:
    fp: Json = {
        "commit": "c",
        "imports": [{"module": "Theorems.A", "name": "A.a"}, {"module": "Theorems.B", "name": "B.b"}],
        "defs": [{"slug": "d"}],
        "exact": ["A.a"],
        "candidates": ["A.a", "B.b"],
        "hits": {"exact": 1},
    }
    text = PI.with_imports("import Mathlib\n\ntheorem x : True := A.a\n", ["Theorems.A", "Theorems.B"])
    assert "import Theorems.A\nimport Theorems.B" in text
    assert "Theorems.B" not in PI.prune_imports(text, fp) and "Theorems.A" in PI.prune_imports(text, fp)
    u = PI.union_fp([fp, None, {**fp, "commit": "z"}], "import Theorems.B\n")
    assert (
        u is not None and [i["module"] for i in u["imports"]] == ["Theorems.B"] and u["env_dir"] == PI.DEFAULT_ENV_DIR
    )
    assert PI.union_fp([None]) is None and PI.union_fp([fp], "import Mathlib\n") is None
    first, rest = PI.candidate_tactics(fp)
    assert [PI.tactic_name(t) for t in first] == ["formalpedia:A.a"] and len(rest) == 1
    tacs = PI.with_candidates(("rfl", "exact?"), fp)
    assert [PI.tactic_name(t) for t in tacs] == ["formalpedia:A.a", "rfl", "formalpedia:B.b", "exact?"]
    assert PI.with_candidates(("rfl",), None) == ("rfl",)
    hl = {"preamble": "import Mathlib\nimport Theorems.A\n", "fp": fp}
    assert PI.without_fp(hl, "why")["preamble"] == "import Mathlib\n"
    assert PI.inherit_fp({"preamble": "import Theorems.B\n"}, {"fp": fp})["fp"]["imports"] == [fp["imports"][1]]
    assert PI.inherit_fp({"preamble": "import Mathlib\n"}, {"fp": fp}) == {"preamble": "import Mathlib\n"}
    assert PI.stub_path("Theorems.A_b") == "Theorems/A_b.lean" and PI.hole_stats(None) is None


# ----------------------------------------------------------------------------- Lean's answers


def test_reading_lean_answers(tmp_path: Path) -> None:
    mk = "P2M_0123456789abcdef"
    assert L.parse_check(f"{mk}_OK same_expr=false axioms=[propext]", mk, 0).axioms == ("propext",)
    assert not L.parse_check(f"{mk}_OK same_expr=true axioms=[]\n{mk}_OK same_expr=true axioms=[]", mk, 0).ok
    assert L.parse_check("nothing", mk, 1).reason is None
    wrapped = f"{mk}_OK same_expr=true axioms=[propext,\n  Foo.bar]"
    assert L.unwrap_ok(wrapped, mk) == f"{mk}_OK same_expr=true axioms=[propext, Foo.bar]"
    assert L.cpu_limited("lake build X", 30) == "ulimit -t 30; lake build X" and L.cpu_limited("x", None) == "x"
    assert L.cpu_exceeded("CPU time limit exceeded") and L.cpu_exceeded("", 137) and not L.cpu_exceeded("ok", 1)
    ws = tmp_path / "ws"
    log = f"$ lake build\ntrace: x\n✔ [1/2] Built A\nerror: {ws}/Solutions/S.lean:1:0: bad\n  more\n[exit 1, 3s]\n"
    assert L.lean_errors(log, ws) == ["error: Solutions/S.lean:1:0: bad", "  more"]
    assert L.errors_from("a error\nb\n_FAIL x", fail=True) == "a error | _FAIL x"
    assert L.new_mark().startswith("P2M_") and len(L.new_mark()) == 20
    (ws / "Definitions").mkdir(parents=True)
    (ws / "Definitions" / "Def_a.lean").write_text("")
    (ws / "Targets").mkdir()
    (ws / "Targets" / "Sol_x.lean").write_text("")
    assert L.trusted_modules(ws) == ["Definitions.Def_a", "Targets.Sol_x"]
    assert L.read_log(tmp_path / "none.log") == ""


# ----------------------------------------------------------------------------- symlink-safe file access


def test_safefs_never_follows_a_symlink(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    root.mkdir()
    host = tmp_path / "host"
    host.mkdir()
    (host / "secret").write_text("x")
    os.symlink(host, root / "link")
    with pytest.raises(safefs.UnsafePath):
        safefs.read_text(root, "link/secret")
    os.symlink(host / "secret", root / "file")
    with pytest.raises(safefs.UnsafePath):
        safefs.read_text(root, "file")
    (root / "dir").mkdir()
    with pytest.raises(safefs.UnsafePath):
        safefs.read_text(root, "dir")
    (root / "big").write_text("abc")
    with pytest.raises(safefs.UnsafePath):
        safefs.read_text(root, "big", limit=2)
    with pytest.raises(ValueError):
        safefs.read_text(root, "../host/secret")
    with pytest.raises(FileNotFoundError):
        safefs.read_text(root, "missing")
    safefs.write_text(root, "file", "new")  # replaces the link, never writes through it
    assert (host / "secret").read_text() == "x" and safefs.read_text(root, "file") == "new"
    safefs.write_text(root, "a/b/c.lean", "deep")
    assert safefs.read_text(root, "a/b/c.lean") == "deep"


CONTEXT = """import Mathlib

theorem aux : 1 = 1 := sorry

theorem uses_aux (n : ℕ) : n = n := by
  have := aux
  rfl

def shadow (aux : ℕ) : ℕ := aux + 1

def bound : ℕ → ℕ := fun aux => aux

theorem by_intro : ∀ aux : ℕ, aux = aux := by
  intro aux
  rfl

example : True := trivial

section S
theorem solution (n : ℕ) : shadow n = n + 1 := by
  sorry
"""


def test_the_context_leaves_out_what_uses_an_unproved_theorem() -> None:
    cmds = H.commands(CONTEXT)
    i = H.enclosing(cmds, CONTEXT.rindex("sorry"))
    assert i is not None
    ctx = H.context_text(CONTEXT, i, cmds)
    assert ctx is not None
    assert "theorem aux" not in ctx and "uses_aux" not in ctx and "example" not in ctx
    assert "def shadow (aux : ℕ)" in ctx and "def bound" in ctx and "by_intro" in ctx
    assert ctx.rstrip().endswith("end S")
    assert H.context_text("theorem solution : True := by\n  sorry\n", 0) is None
