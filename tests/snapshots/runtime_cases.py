# SPDX-License-Identifier: Apache-2.0
"""Invented inputs for the runtime's message snapshots: one small made-up theorem about halving a natural number,
seen as an outline task, as a hole of its outline and as the in-place task, and a variant of each for every section
and branch of the first prompt and the fix message (the outline gate's fixes included).

Nothing here is recorded data: the statements, definitions, errors and reports are made up and only as long as the
branch they exercise needs (a cut needs an input past its limit). `tests/regression/` checks the same code on the
recorded corpus.
"""

from __future__ import annotations

import copy
from typing import Any

Json = dict[str, Any]

SLUG = "Toy_halves_add"
HOLE_SLUG = "Toy_halves_add_h1c0ffee"

FORMALPEDIA = """
## Proved results you may import (Formalpedia)

These theorems are proved on prove2me in this environment. You may import exactly these modules and use the theorems \
by name; no other `Theorems.*` import is allowed.

- `Toy.half_le`: `import Theorems.Thm_Toy_half_le`
- `Toy.half_double`: `import Theorems.Thm_Toy_half_double`
"""

STATEMENT: Json = {
    "slug": SLUG,
    "title": "Two halves make a whole",
    "preamble": "import Mathlib\nimport Definitions.Def_Toy_Halves\n\nopen Toy\n\nset_option autoImplicit false",
    "formal_statement": "theorem Toy.halves_add (n : ℕ) : half n + half (n + 1) = n := by\n  sorry",
    "natural_language": "Rounding down, half of n plus half of n + 1 is n.",
    "closure": ["Toy_Halves"],
}

HOLE_STATEMENT: Json = {
    "slug": HOLE_SLUG,
    "title": "hole 1 of 3 of Toy.halves_add",
    "preamble": "import Mathlib\nimport Definitions.Def_Toy_Halves\nimport Definitions.Def_Toy_halves_add_ctx1\n\n"
    "open Toy",
    "formal_statement": "theorem p2m_hole (n : ℕ) : half (2 * n) = n := by\n  sorry",
    "natural_language": "One step of the proof of `Toy.halves_add` (hole 1 of 3): half of twice n is n.",
    "closure": ["Toy_Halves", "Toy_halves_add_ctx1"],
}

# a preamble that defines things itself (the import hint lists them) and mentions an import only in a comment
INLINE_PREAMBLE = """import Mathlib

/-- a comment that mentions import Definitions.Foo -/
namespace Toy

def half (n : ℕ) : ℕ := n / 2
noncomputable def halfR (x : ℝ) : ℝ := x / 2
abbrev Two := Fin 2
structure Pair where
  a : ℕ
  b : ℕ
inductive Side | left | right
class HasHalf (α : Type) where half : α → α
instance : HasHalf ℕ := ⟨half⟩
def one := 1

end Toy
"""
ROOT_FORMAL = "theorem _root_.Toy.half_one : Toy.half 1 = 0 := by\n  sorry"
NESTED_PREAMBLE = (
    "import Mathlib\nimport Definitions.Def_Toy\n\nnamespace A\nsection S\nnamespace B\n-- namespace C\nend B\n"
)
NESTED_FORMAL = "/-- a docstring -/\n@[simp] protected theorem half_zero : Toy.half 0 = 0 := rfl"


def outline_task(**kw: Any) -> Json:
    t: Json = {
        "role": "outline",
        "min_holes": 2,
        "failed": [],
        "rejected": None,
        "rejected_history": [],
        "repair": None,
        "seeded_from_outline": False,
        "offered": None,
        "carry": False,
    }
    return {**t, **kw}


def hole_task(**kw: Any) -> Json:
    t: Json = {
        "role": "hole",
        "parent_theorem": "Toy.halves_add",
        "index": 0,
        "of": 3,
        "sig": "(n : ℕ) : half (2 * n) = n",
        "levels": [],
        "arith": False,
        "extra_defs": {},
        "disproof_try": False,
        "claim_exit": True,
        "restart": None,
    }
    return {**t, **kw}


def rest_task(**kw: Any) -> Json:
    t: Json = {"role": "rest", "lines": [7, 12], "asm_repair": None, "restart": None}
    return {**t, **kw}


def leaf(task: Json, *, seeded: bool = True, formalpedia: str | None = FORMALPEDIA, **statement: Any) -> Json:
    base = HOLE_STATEMENT if task["role"] == "hole" else STATEMENT
    return {
        "statement": {**copy.deepcopy(base), **statement},
        "seeded": seeded,
        "formalpedia": formalpedia,
        "task": task,
    }


def failed(index: int, sig: str | None, why: str | None, **kw: Any) -> Json:
    f: Json = {"index": index, "sig": sig, "why": why, "said": None, "claim": None, "counterexample": None}
    return {**f, "disproof": None, **kw}


# every kind of failed step, and more of them than the prompt lists
FAILED = [
    failed(0, "(n : ℕ) : half n ≤ n", "false", counterexample="  n = 0 and n = 1  ", disproof="theorem no : ¬ True"),
    failed(1, "(n : ℕ) : half (n + 2) = half n + 1", "refused", said="FALSE: no.\nIt needs `2 ≤ n`."),
    failed(2, "(n : ℕ) : half n * 2 ≤ n", "refused"),
    failed(
        3,
        "(n : ℕ) : half n = n / 2",
        "claimed_false",
        said="FALSE: x",
        claim="it drops a case " * 70,
        counterexample="n = 3 " * 200,
    ),
    failed(4, None, "inplace"),
    failed(5, "(n : ℕ) : half n < n", "restate", said="  it needs `0 < n`  "),
    failed(6, "(n : ℕ) : half n + half n ≤ n", None),
    failed(7, "(n : ℕ) : half 1 = 1", "false"),
    failed(8, "(n : ℕ) : half n ≤ half (n + 1)", "restate"),
] + [failed(9 + i, f"(n : ℕ) : half (n + {i}) ≤ n + {i}", "failed") for i in range(5)]

OFFERED_CUT: Json = {
    "proved": [{"where": f"outline {g} step {g + 1}", "sig": f"(n : ℕ) : half (n + {g}) ≤ n + {g}"} for g in range(3)],
    "false": [
        {
            "where": "outline 1 step 2",
            "sig": "(n : ℕ) : 0 < half n " + "∧ half n < n " * 40,
            "counterexample": "n = 0",
            "disproof": None,
        },
        {
            "where": "outline 1 step 3",
            "sig": "(n : ℕ) : half n = 1",
            "counterexample": None,
            "disproof": "  theorem no : ¬ half 0 = 1 := by decide  ",
        },
        {"where": "outline 2 step 1", "sig": "(n : ℕ) : half n = 2", "counterexample": None, "disproof": None},
    ],
    "notes": [
        {
            "where": f"outline 2 step {k}",
            "sig": "(n : ℕ) : half n ≤ n " + "∧ True " * 50,
            "said": "The report says it tried induction and omega. " * 14,
        }
        for k in range(1, 12)
    ],
}

REJECTED = [
    {"gen": 1, "round": 1, "outcome": "degenerate_outline", "text": "  step 1 restates the theorem  "},
    {"gen": 1, "round": None, "outcome": None, "text": None},
    {"gen": None, "round": 2, "outcome": "inline_proof", "text": "a long reason " * 100},
] + [{"gen": 2, "round": r, "outcome": "refused", "text": f"reason {r}"} for r in range(1, 9)]

# the first prompt: one full snapshot per role, and a variant for each section and branch
BASES: dict[str, Json] = {
    "outline": leaf(outline_task()),
    "hole": leaf(hole_task(), formalpedia=None),
    "rest": leaf(rest_task()),
}

PROMPTS: dict[str, tuple[Json, int, int]] = {
    "outline-failed-steps": (leaf(outline_task(min_holes=1, failed=FAILED)), 110, 90),
    "outline-repair": (
        leaf(
            outline_task(
                failed=FAILED,
                seeded_from_outline=True,
                repair={"from_task": "outline-task-g1", "from_gen": 1, "holes": [0, 1, 3, 4, 5, 8], "false": [0]},
            )
        ),
        110,
        90,
    ),
    "outline-repair-in-place-only": (
        leaf(
            outline_task(failed=[FAILED[4]], repair={"from_task": None, "from_gen": 3, "holes": [4], "false": []}),
            seeded=False,
        ),
        110,
        90,
    ),
    "outline-offered-cut": (leaf(outline_task(offered=OFFERED_CUT, carry=True)), 110, 90),
    "outline-offered-short": (
        leaf(outline_task(offered={"proved": OFFERED_CUT["proved"][:1], "false": [], "notes": []})),
        110,
        90,
    ),
    "outline-rejected-history": (
        leaf(
            outline_task(
                offered={"proved": [], "false": [], "notes": []},
                rejected="ignored when there is a history",
                rejected_history=REJECTED,
            )
        ),
        110,
        90,
    ),
    "outline-rejected-once": (leaf(outline_task(rejected="  The outline was refused: too few steps.  ")), 110, 90),
    "outline-inline-defs-unseeded": (
        leaf(
            outline_task(min_holes=1),
            seeded=False,
            formalpedia=None,
            preamble=INLINE_PREAMBLE,
            formal_statement=ROOT_FORMAL,
            closure=[],
            title="",
            natural_language="  " + "half " * 650 + "  ",
        ),
        110,
        90,
    ),
    "outline-nested-namespaces": (
        leaf(
            outline_task(min_holes=3),
            preamble=NESTED_PREAMBLE,
            formal_statement=NESTED_FORMAL,
            closure=["Toy", "Two"],
        ),
        110,
        90,
    ),
    "hole-disproof-arith-ulift-claimed-before": (
        leaf(
            hole_task(
                sig="(t k x : ℕ) (hx : x < 2 ^ t) : x / 2 ^ (k * t) % 2 ^ t = 0 ∧ Toy.weight t = t",
                levels=["u_1"],
                arith=True,
                extra_defs={
                    "Definitions.Def_ctx1": "def Toy.weight (n : ℕ) : ℕ := n\nabbrev other := 1\n",
                    "Definitions.Def_ctx2": "noncomputable def unused (x : ℝ) : ℝ := x\n",
                },
                disproof_try=True,
                claim_exit=False,
            ),
            formalpedia=None,
        ),
        40,
        40,
    ),
    "hole-two-defs-restart": (
        leaf(
            hole_task(
                sig="(a : ℕ) : weight a = other a",
                extra_defs={
                    "Definitions.Def_ctx1": "@[simp] private def My.weight (n : ℕ) : ℕ := n\n"
                    "def other (n : ℕ) : ℕ := n\ndef weight' := 3\n"
                },
                restart={"steps": 40, "notes": "  " + "tried omega on the even case; " * 60 + "\n"},
            ),
            formalpedia=None,
        ),
        110,
        90,
    ),
    "hole-inline-defs-restart-bare": (
        leaf(
            hole_task(parent_theorem="Toy.parent", levels=["v"], restart={"steps": None, "notes": None}),
            seeded=False,
            formalpedia=None,
            preamble=INLINE_PREAMBLE,
            formal_statement="theorem step_one (n : ℕ) : Toy.half (2 * n) = n := by\n  sorry",
        ),
        110,
        90,
    ),
    "rest-asm-repair-cut": (
        leaf(
            rest_task(
                lines=[],
                asm_repair={
                    "errors": "".join(
                        f"error: Solutions/Sol_{SLUG}.lean:{i}:2: unsolved goals " + "n : ℕ ⊢ half n ≤ n; " * 12 + "\n"
                        for i in range(10, 40)
                    ),
                    "from_rest": True,
                },
                restart={"steps": 12, "notes": None},
            )
        ),
        110,
        90,
    ),
    "rest-asm-repair-no-errors": (leaf(rest_task(lines=[], asm_repair={"errors": "   ", "from_rest": False})), 110, 90),
    "rest-one-line": (leaf(rest_task(lines=[7])), 110, 90),
    "rest-no-lines-inline-defs": (
        leaf(rest_task(lines=[]), preamble=INLINE_PREAMBLE, formal_statement=ROOT_FORMAL),
        110,
        90,
    ),
}

# the fix message
LOG_ERRORS = [
    f"error: Solutions/Sol_{SLUG}.lean:5:2: unknown identifier 'half_two'",
    "  more context",
    *(f"error: Solutions/Sol_{SLUG}.lean:{i}:0: e{i}" for i in range(6, 44)),
]
GOAL = "n : ℕ\nh : 0 < n\nhh :\n  a long hypothesis\n⊢ half n + half (n + 1) = n"
LONG = "x" * 250


def check(outcome: str, **kw: Any) -> Json:
    c: Json = {
        "outcome": outcome,
        "detail": None,
        "neg": False,
        "refused_lines": None,
        "refused": None,
        "holes": None,
        "progress": None,
        "solution_outcome": None,
        "disproof": None,
        "salvage_refused": None,
        "shape": None,
        "plan_missing": False,
    }
    return {**c, **kw}


def holes(k: int, errs: int = 0, unreached: list[int] | None = None, timeout: bool = False) -> Json:
    goals = [{"line": 10 + i, "goal": GOAL + ("\n" + LONG if i == 0 else "")} for i in range(k)]
    return {
        "holes": goals,
        "unreached": unreached or [],
        "timeout": timeout,
        "errors": [f"error: e{i}" for i in range(errs)],
    }


def progress(
    left: int | None = None, lines: list[int] | None = None, prev: int | None = None, unchanged: bool = False
) -> Json:
    return {"holes_left": left, "hole_lines": lines or [], "holes_prev": prev, "unchanged": unchanged}


def fix(
    role: str, chk: Json, *, errors: list[str] | None = None, offered: bool = True, repair: bool = False, **kw: Any
) -> Json:
    preamble = HOLE_STATEMENT["preamble"] if role == "hole" else STATEMENT["preamble"]
    f: Json = {
        "role": role,
        "slug": HOLE_SLUG if role == "hole" else SLUG,
        "preamble": preamble,
        "offered_imports": offered,
        "repair": repair,
        "check": chk,
        "errors": errors or [],
        "round": 1,
        "rounds": 2,
        "steps": 20,
        "minutes": 20,
    }
    return {**f, **kw}


FIXES: dict[str, Json] = {
    "compile-error-inline-defs": fix("hole", check("compile_error"), errors=LOG_ERRORS, preamble=INLINE_PREAMBLE),
    "compile-error-progress": fix(
        "hole",
        check("compile_error", detail="x", progress=progress(25, list(range(1, 26)), 20, unchanged=True)),
        errors=LOG_ERRORS,
        round=2,
        rounds=3,
    ),
    "outline-compile-error-salvage-shape-plan": fix(
        "outline",
        check(
            "compile_error",
            salvage_refused="too few steps",
            shape="`solution` has 80 lines (at most 60).",
            plan_missing=True,
        ),
        errors=LOG_ERRORS,
    ),
    "outline-compile-error-shape-same-as-salvage": fix(
        "outline", check("compile_error", salvage_refused="same", shape="same")
    ),
    "refused-lines-offered": fix(
        "hole",
        check(
            "refused", detail="sorry; native_decide", refused_lines={"sorry": [3], "native_decide": list(range(1, 12))}
        ),
    ),
    "refused-lines-not-offered": fix(
        "hole", check("refused", detail="axiom", refused_lines={"axiom": [4, 9]}), offered=False
    ),
    "refused-holes-short-goals": fix(
        "hole",
        check(
            "refused",
            detail="sorry",
            refused_lines={"sorry": [10]},
            holes=holes(9, errs=20, unreached=list(range(30, 45))),
            progress=progress(1, [10]),
        ),
        offered=False,
    ),
    "refused-holes-full-goals": fix(
        "hole",
        check("refused", detail="sorry", refused_lines={"sorry": [10]}, holes=holes(2, unreached=[50])),
        offered=False,
    ),
    "refused-holes-timeout-errors": fix(
        "hole",
        check(
            "refused",
            detail="sorry",
            holes={"holes": [], "unreached": [3, 4], "timeout": True, "errors": [f"error: {i}" for i in range(50)]},
        ),
        offered=False,
    ),
    "refused-holes-many": fix(
        "hole",
        check(
            "refused",
            detail="sorry",
            holes={
                "holes": [{"line": i, "goal": "⊢ True"} for i in range(1, 40)],
                "unreached": [],
                "timeout": False,
                "errors": [],
            },
        ),
        offered=False,
    ),
    "kernel-unsafe-rec": fix(
        "hole",
        check(
            "refused",
            detail=f"Solutions/Sol_{HOLE_SLUG}.lean: `a._unsafe_rec` is not a safe definition; `b._unsafe_rec` is "
            "not a safe definition; `a._unsafe_rec` again; `c._unsafe_rec`, `d._unsafe_rec`",
            refused_lines={"sorry": [1]},
        ),
    ),
    "kernel-import": fix("outline", check("refused", detail="the proof imports Lean.Elab.Tactic.Omega")),
    "outline-not-written": fix("outline", check("refused", detail="sorry", refused_lines={"sorry": [12]})),
    "outline-not-written-from-detail": fix("outline", check("refused", detail=" sorry ")),
    "outline-not-written-from-refused": fix("outline", check("refused", detail="x", refused=["sorry"])),
    "outline-repair-unchanged": fix(
        "outline", check("refused", detail="sorry", refused_lines={"sorry": [12]}), repair=True
    ),
    "outline-refused-other": fix(
        "outline",
        check("refused", detail="sorry; axiom", refused_lines={"sorry": [1, 2], "axiom": [3]}, holes=holes(1)),
    ),
    "neg-type-mismatch": fix(
        "hole",
        check(
            "type_mismatch",
            detail=f"Solutions/Neg_{HOLE_SLUG}.lean: the types differ",
            neg=True,
            solution_outcome="refused",
        ),
    ),
    "neg-compile-error-no-solution-file": fix("hole", check("compile_error", neg=True), errors=LOG_ERRORS),
    "outline-neg-refused": fix(
        "outline",
        check("refused", detail="sorry", neg=True, refused_lines={"sorry": [2]}, solution_outcome="no_solution"),
    ),
    "disproof-beside": fix(
        "hole",
        check(
            "compile_error",
            detail="x",
            disproof={"outcome": "compile_error", "detail": f"Solutions/Neg_{HOLE_SLUG}.lean: unknown identifier"},
        ),
        errors=LOG_ERRORS,
    ),
    "disproof-beside-no-detail": fix(
        "rest", check("axioms", detail="sorryAx", disproof={"outcome": "timeout", "detail": None})
    ),
    "no-solution": fix("hole", check("no_solution", detail=f"no file Solutions/Sol_{HOLE_SLUG}.lean")),
    "not-theorem": fix("rest", check("not_theorem")),
    "axioms": fix("hole", check("axioms", detail="sorryAx")),
    "type-mismatch": fix("hole", check("type_mismatch", detail="binders differ")),
    "timeout": fix("rest", check("timeout"), errors=["error: timeout"]),
    "timeout-progress-none": fix("rest", check("timeout", progress=progress())),
    "degenerate-outline": fix(
        "outline", check("degenerate_outline", detail="step 1 restates the theorem", plan_missing=True)
    ),
    "inline-proof-plan-missing": fix(
        "outline",
        check(
            "inline_proof",
            detail="lemma 2 has 9 lines (at most 3)",
            shape="ignored for inline_proof",
            plan_missing=True,
        ),
    ),
    "inline-proof": fix("outline", check("inline_proof", detail="lemma 2 has 9 lines (at most 3)")),
    "outline-progress-zero": fix("outline", check("compile_error", progress=progress(0, [], 3)), errors=LOG_ERRORS),
}
