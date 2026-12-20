# SPDX-License-Identifier: Apache-2.0
"""The task's leaf (`runtime/leaf.py`) on invented leaves: the selection leaf, the task's leaf by role (with a fake
ledger), the pinned-imports refusal, the Formalpedia imports for a run, the personal-data screen, and the leaf as the
first prompt reads it, field by field.

`RUN_LEAVES` are invented run leaves (the research runtime's leaf.json form) that cover every field the first prompt
reads; `RESEARCH_SHA256` is the sha256 of the first prompt the research runtime's v22 builder rendered from each of
them (run once, outside this repository). The package must render the same text from `prompt_leaf`.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.runtime import leaf as LF
from prove2me_agent.runtime import prepare as PR
from prove2me_agent.runtime import prompts as P
from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime.holes import seed as SD
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.spec_types import ModelRun
from prove2me_agent.runtime.task import GiveBack

Json = dict[str, Any]
SC = scaffold.load("v22")
TRIAL, LEAF_ID, ALIAS = "t9", "p2m-abc123", "N01"

PREAMBLE = "import Mathlib\nimport Definitions.Def_Toy_Halves\n\nopen Toy\n\nset_option autoImplicit false"
FORMAL = "theorem Toy.halves_add (n : ℕ) : half n + half (n + 1) = n := by\n  sorry"
INLINE_PREAMBLE = "import Mathlib\n\nnamespace Toy\n\ndef half (n : ℕ) : ℕ := n / 2\nabbrev Two := Fin 2\n\nend Toy"
HOLE_PREAMBLE = "import Mathlib\nimport Definitions.Def_Toy_Halves\nimport Definitions.Def_Toy_ctx1\n\nopen Toy"
FP_PROMPT = (
    "\n## Proved results you may import (Formalpedia)\n\nYou may import exactly these modules.\n\n"
    "- `Toy.half_le`: `import Theorems.Thm_Toy_half_le`\n- `Toy.half_two`: `import Theorems.Thm_Toy_half_two`\n"
    "\nHow `Toy.half_two` was proved (`import Theorems.Thm_Toy_half_two`):\n\n```lean\nexample : True := trivial\n```\n"
)
FP: Json = {
    "commit": "c0ffee",
    "env_dir": "0df444a",
    "imports": [
        {"name": "Toy.half_le", "module": "Theorems.Thm_Toy_half_le"},
        {"name": "Toy.half_two", "module": "Theorems.Thm_Toy_half_two"},
    ],
    "defs": [{"slug": "Toy_Two"}],
    "candidates": ["Toy.half_le", "Toy.half_two", "Toy.other"],
    "prompt": FP_PROMPT,
}


def base_leaf(**kw: Any) -> Json:
    lf: Json = {
        "id": "t9-p2m-abc123-s1",
        "slug": "Toy_halves_add",
        "theorem_name": "Toy.halves_add",
        "title": "Two halves make a whole",
        "preamble": PREAMBLE,
        "formal_statement": FORMAL,
        "natural_language_statement": "Rounding down, half of n plus half of n + 1 is n.",
        "closure": ["Toy_Halves"],
    }
    return {**lf, **kw}


def hole_leaf(**hole: Any) -> Json:
    h: Json = {
        "key": "k" * 64,
        "sig": "(n : ℕ) : half (2 * n) = n",
        "levels": [],
        "parent_leaf": "N01",
        "index": 0,
        "of": 3,
        "key_v": "d12",
    }
    return base_leaf(
        id="t9-p2m-abc123-s1-h01",
        slug="Toy_halves_add_h1c0ffee",
        theorem_name="p2m_hole",
        title="hole 1 of 3 of Toy.halves_add",
        preamble=HOLE_PREAMBLE,
        formal_statement="theorem p2m_hole (n : ℕ) : half (2 * n) = n := by\n  sorry\n",
        natural_language_statement="One step of the proof of `Toy.halves_add`: half of twice n is n.",
        closure=["Toy_Halves", "Toy_ctx1"],
        extra_defs={"Toy_ctx1": "namespace Toy\n\ndef twice (n : ℕ) : ℕ := 2 * n\n\nend Toy\n"},
        hole={**h, **hole},
    )


# ----------------------------------------------------------------------------- invented run leaves (differential)

FAILED: list[Json] = [
    {
        "index": 0,
        "sig": "(n : ℕ) : half n ≤ n / 3",
        "why": "false",
        "counterexample": "n = 3: half 3 = 1 > 1 / 1",
        "disproof": "theorem neg : ¬ ∀ n : ℕ, half n ≤ n / 3 := by\n  decide",
    },
    {"index": 1, "sig": "(n : ℕ) : half (n + 2) = half n + 1", "why": "refused", "said": "FALSE: no, true; ran out"},
    {
        "index": 2,
        "sig": "(n : ℕ) : half n * 2 = n",
        "why": "claimed_false",
        "claim": "fails for odd n",
        "counterexample": "n = 1",
    },
    {"index": 3, "sig": "(n : ℕ) : half n + half n ≤ n", "why": "restate", "said": "needs `n ≠ 0`"},
    {"index": 4, "sig": None, "why": None},
    {"index": 5, "sig": "(n : ℕ) : half 0 = 0", "why": "false"},
    {"index": 6, "sig": "(n : ℕ) : 0 ≤ half n", "why": "refused"},
]
OFFERED: Json = {
    "proved": [{"where": "outline 1, step 2", "sig": "(n : ℕ) : half (2 * n) = n"}],
    "false": [
        {"where": "outline 1, step 1", "sig": "(n : ℕ) : half n = n", "counterexample": "n = 1", "disproof": None},
        {"where": "outline 2, step 3", "sig": "(n : ℕ) : n = 0", "counterexample": None, "disproof": "by decide"},
        {"where": "outline 2, step 4", "sig": "(n : ℕ) : n < 0", "counterexample": None, "disproof": None},
    ],
    "notes": [{"where": "outline 2, step 1", "sig": "(n : ℕ) : half n ≤ n", "said": "Tried omega.\nNeeds Nat.div_le."}],
}
BIG_OFFERED: Json = {
    "proved": [{"where": f"outline 1, step {i}", "sig": f"(n : ℕ) : half n ≤ n + {i} * {'1' * 80}"} for i in range(60)],
    "false": [],
    "notes": [],
}
REJECTED_HISTORY: list[Json] = [
    {"task": f"t9-p2m-abc123-s{i}", "gen": i, "round": i % 3 or None, "outcome": "refused", "text": f"reason {i}"}
    for i in range(1, 11)
] + [{"gen": None, "round": None, "outcome": None, "text": None}]

# name -> (run leaf, prepare's skeleton seeded, round 1's steps, minutes)
RUN_LEAVES: dict[str, tuple[Json, bool, int, int]] = {
    "outline-first": (base_leaf(v5_role="skeleton", v5_failed=[], v5_gen=1), False, 110, 60),
    "outline-no-role": (base_leaf(title=None, natural_language_statement="x" * 3100), True, 30, 30),
    "outline-failed": (
        base_leaf(
            v5_role="skeleton",
            v5_gen=2,
            v5_failed=FAILED,
            v5_rejected="  the outline had 9 inline proofs  ",
            outline_min_holes=1,
            v13_offered=OFFERED,
            v13_carry=True,
            fp=FP,
        ),
        True,
        110,
        60,
    ),
    "outline-repair-seeded": (
        base_leaf(
            v5_role="skeleton",
            v5_gen=3,
            v5_failed=FAILED,
            v5_rejected="ignored beside the history",
            v16_rejected=REJECTED_HISTORY,
            outline_min_holes=3,
            seed_text="import Mathlib\n\ntheorem solution : True := sorry\n",
            v13_repair={"from_gen": 2, "from_task": "t9-p2m-abc123-s2", "holes": [0, 2, 3, 4], "false": [0]},
            v13_offered=BIG_OFFERED,
        ),
        False,
        80,
        45,
    ),
    "outline-repair-unseeded": (
        base_leaf(
            v5_role="skeleton",
            v5_gen=2,
            v5_failed=[FAILED[4], FAILED[5], FAILED[6]],
            v13_repair={"from_gen": 1, "holes": [4], "false": []},
            v13_offered={"proved": [], "false": [], "notes": []},
            preamble=INLINE_PREAMBLE,
            formal_statement="theorem Toy.half_one : Toy.half 1 = 0 := by\n  sorry",
            closure=[],
        ),
        False,
        110,
        60,
    ),
    "outline-inline-seeded-text": (
        base_leaf(
            v5_role="skeleton",
            v5_gen=1,
            v5_failed=[],
            preamble=INLINE_PREAMBLE,
            formal_statement="theorem Toy.half_one : Toy.half 1 = 0 := by\n  sorry",
            closure=[],
            seed_text="import Mathlib\n",
        ),
        False,
        110,
        60,
    ),
    "hole-full": (
        {
            **hole_leaf(
                sig="(n k : ℕ) : twice n / 2 ^ k ≤ twice n",
                levels=["u", "v"],
                parent_theorem="Toy.halves_add",
                index=1,
                of=4,
            ),
            "v5_role": "hole",
            "v9_disproof": True,
            "v13_restart": {"steps": 41, "notes": "  tried induction on k\n" + "y" * 1600},
            "fp": {**FP, "prompt": ""},
            "formal_statement": "theorem Toy.p2m_hole (n k : ℕ) : twice n / 2 ^ k ≤ twice n := by\n  sorry\n",
        },
        True,
        90,
        90,
    ),
    "hole-claimed-before": (
        {
            **hole_leaf(parent_theorem=None, index=2, of=3),
            "v5_role": "hole",
            "v15_claim_exit": False,
            "v13_restart": {"steps": None, "notes": None},
            "extra_defs": {},
        },
        True,
        90,
        90,
    ),
    "hole-parent-two-defs": (
        {
            **hole_leaf(parent_theorem="Toy.halves_add", sig="(n : ℕ) : twice (thrice n) = 6 * n"),
            "v5_role": "hole",
            "extra_defs": {
                "Toy_ctx1": "namespace Toy\n\ndef twice (n : ℕ) : ℕ := 2 * n\n\nend Toy\n",
                "Toy_ctx2": "namespace Toy\n\nnoncomputable def thrice (n : ℕ) : ℕ := 3 * n\n\nend Toy\n",
            },
        },
        True,
        90,
        90,
    ),
    "hole-before-d12": (
        {**hole_leaf(key_v=None, sig="(n k : ℕ) : n % 2 ^ k < 2 ^ k"), "v5_role": "hole"},
        False,
        90,
        90,
    ),
    "rest-lines": (
        base_leaf(v5_role="rest", v5_lines=[7, 12], v5_blocks=["P2MHole1"], seed_text="x", fp=FP),
        True,
        60,
        30,
    ),
    "rest-one-line-inline": (
        base_leaf(
            v5_role="rest",
            v5_lines=[9],
            preamble=INLINE_PREAMBLE,
            formal_statement="theorem Toy.half_one : Toy.half 1 = 0 := by\n  sorry",
            closure=[],
            v13_restart={"steps": 12, "notes": ""},
        ),
        False,
        60,
        30,
    ),
    "rest-no-lines": (base_leaf(v5_role="rest"), False, 60, 30),
    "rest-asm-repair": (
        base_leaf(
            v5_role="rest",
            v5_lines=[],
            v14_asm_repair={
                "try": 1,
                "from": "rest",
                "errors": "\n".join(f"error {i}: " + "e" * 70 for i in range(90)),
            },
        ),
        True,
        30,
        30,
    ),
    "rest-asm-repair-no-errors": (
        base_leaf(v5_role="rest", v5_lines=[], v14_asm_repair={"from": "assembly", "errors": ""}),
        True,
        30,
        30,
    ),
}

# sha256 of the research runtime's v22 first prompt for each run leaf above (trial.prompt_v21, steps and minutes as
# given, skeleton_seeded as given)
RESEARCH_SHA256: dict[str, str] = {
    "outline-first": "efa049b57da99327de304fb4fd5a5ea2ccf6a412210be20d3f2bc3780a3bf629",
    "outline-no-role": "bc3dc382889f6c940bc2a314366903ff344a84d02b8d2a9e2a171ead71c40e41",
    "outline-failed": "b341941ee469f5e76f138c709deac96471da851d86d191813aac26c5cba56fbe",
    "outline-repair-seeded": "e86a560e251de45b642a9f3c068f97d43dcd36727e03dc36995da1c78fdd0ef6",
    "outline-repair-unseeded": "7cb716dc9be3cd03926f2572391b98901cd12f59253de9851dda931baffe8ca8",
    "outline-inline-seeded-text": "01522b85e372e5426f20f4101bdf6e13a6e5631592388d28bceb56aaca6d8627",
    "hole-full": "b2f8daf1235a75f9351bec851f33cbb9168af543e0bd4b36a1648f23bbbf9edc",
    "hole-claimed-before": "92ccc887af14963bee0b4a5d322ddc9eeb4aee0849ad4caf3995f7fd31c8f39a",
    "hole-parent-two-defs": "58260bb45db2238c36dd3eec17a20aca906af820f7fa0a7fb759aa8bccbde869",
    "hole-before-d12": "f8faba28f05af96f1936cc251d2f15015d88a8ae9f8a0c5a6f890be546452d9b",
    "rest-lines": "7f3dd045e3f38662c162a86699c39e0db17d347bc58f405aae38ead707d7d273",
    "rest-one-line-inline": "1ac6bb39f039fc03cdd24f0574385c287716375cd7d6c7bcbbca97ea65946125",
    "rest-no-lines": "43d92cd85d98e7ba1a90f7bd846b79d9ace0232ed9abb29b49486ee4e1fe18cd",
    "rest-asm-repair": "d5a1bd98896b115a0a8c8a03b9da27099e0221006fd2a0815c05d1d3e2f7ea63",
    "rest-asm-repair-no-errors": "474dfba2d05a956fcaeaadbeb11827778f418b93098aa1ce6ca5962d4beaaa73",
}


def _raw(tmp_path: Path, seeded: bool | None) -> Path:
    raw = tmp_path / "raw"
    raw.mkdir(exist_ok=True)
    if seeded is not None:
        (raw / "skeleton.json").write_text(json.dumps({"seeded": seeded, "form": "open"}))
    return raw


def render(lf: Json, raw: Path, steps: int, minutes: int) -> str:
    return P.first_prompt(SC, LF.prompt_leaf(lf, raw), steps, minutes).text


@pytest.mark.parametrize("name", sorted(RUN_LEAVES))
def test_first_prompt_from_the_run_leaf_is_research_v22s(name: str, tmp_path: Path) -> None:
    lf, seeded, steps, minutes = RUN_LEAVES[name]
    text = render(copy.deepcopy(lf), _raw(tmp_path, seeded), steps, minutes)
    assert hashlib.sha256(text.encode()).hexdigest() == RESEARCH_SHA256[name], text


def test_every_run_leaf_has_a_research_text() -> None:
    assert set(RESEARCH_SHA256) == set(RUN_LEAVES)


# ----------------------------------------------------------------------------- the leaf as the first prompt reads it


def test_prompt_leaf_reads_the_statement_and_the_seed(tmp_path: Path) -> None:
    lf = base_leaf(title=None, fp={**FP, "imports": []})
    got = LF.prompt_leaf(lf, _raw(tmp_path, None))
    assert got.statement == P.Statement(
        slug="Toy_halves_add",
        title="",
        preamble=PREAMBLE,
        formal_statement=FORMAL,
        natural_language="Rounding down, half of n plus half of n + 1 is n.",
        closure=("Toy_Halves",),
    )
    assert (got.seeded, got.formalpedia, got.role) == (False, None, "outline")
    assert LF.prompt_leaf(lf, _raw(tmp_path, True)).seeded
    assert not LF.prompt_leaf(lf, _raw(tmp_path, False)).seeded


def test_prompt_leaf_formalpedia_is_the_section_or_empty_with_imports(tmp_path: Path) -> None:
    raw = _raw(tmp_path, None)
    assert LF.prompt_leaf(base_leaf(fp=FP), raw).formalpedia == FP_PROMPT
    assert LF.prompt_leaf(base_leaf(fp={**FP, "prompt": None}), raw).formalpedia == ""
    assert LF.prompt_leaf(base_leaf(fp=None), raw).formalpedia is None


def test_prompt_leaf_outline_task(tmp_path: Path) -> None:
    lf, _, _, _ = RUN_LEAVES["outline-repair-seeded"]
    t = LF.prompt_leaf(lf, _raw(tmp_path, None)).task
    assert isinstance(t, P.OutlineTask)
    assert t.min_holes == 3
    assert t.failed[0] == P.FailedStep(
        index=0,
        sig="(n : ℕ) : half n ≤ n / 3",
        why="false",
        said=None,
        claim=None,
        counterexample="n = 3: half 3 = 1 > 1 / 1",
        disproof="theorem neg : ¬ ∀ n : ℕ, half n ≤ n / 3 := by\n  decide",
    )
    assert t.failed[4] == P.FailedStep(
        index=4, sig=None, why=None, said=None, claim=None, counterexample=None, disproof=None
    )
    assert t.rejected == "ignored beside the history"
    assert t.rejected_history[0] == P.Refusal(gen=1, round=1, outcome="refused", text="reason 1")
    assert t.rejected_history[-1] == P.Refusal(gen=None, round=None, outcome=None, text=None)
    assert t.repair == P.Repair(from_task="t9-p2m-abc123-s2", from_gen=2, holes=(0, 2, 3, 4), false=(0,))
    assert t.seeded_from_outline and not t.carry
    assert t.offered is not None and len(t.offered.proved) == 60
    first = LF.prompt_leaf(RUN_LEAVES["outline-first"][0], tmp_path).task
    assert first == P.OutlineTask(
        role="outline",
        min_holes=2,
        failed=(),
        rejected=None,
        rejected_history=(),
        repair=None,
        seeded_from_outline=False,
        offered=None,
        carry=False,
        earlier=(),
    )
    failed = LF.prompt_leaf(RUN_LEAVES["outline-failed"][0], tmp_path).task
    assert isinstance(failed, P.OutlineTask)
    assert (failed.min_holes, failed.carry, failed.rejected) == (1, True, "  the outline had 9 inline proofs  ")
    assert failed.offered == P.Offered(
        proved=(P.OfferedProved(where="outline 1, step 2", sig="(n : ℕ) : half (2 * n) = n"),),
        false=(
            P.OfferedFalse(
                where="outline 1, step 1", sig="(n : ℕ) : half n = n", counterexample="n = 1", disproof=None
            ),
            P.OfferedFalse(where="outline 2, step 3", sig="(n : ℕ) : n = 0", counterexample=None, disproof="by decide"),
            P.OfferedFalse(where="outline 2, step 4", sig="(n : ℕ) : n < 0", counterexample=None, disproof=None),
        ),
        notes=(
            P.OfferedNote(
                where="outline 2, step 1", sig="(n : ℕ) : half n ≤ n", said="Tried omega.\nNeeds Nat.div_le."
            ),
        ),
    )
    assert failed.failed[2].claim == "fails for odd n" and failed.failed[1].said == "FALSE: no, true; ran out"


def test_prompt_leaf_hole_task(tmp_path: Path) -> None:
    t = LF.prompt_leaf(RUN_LEAVES["hole-full"][0], tmp_path).task
    assert t == P.HoleTask(
        role="hole",
        parent_theorem="Toy.halves_add",
        index=1,
        of=4,
        sig="(n k : ℕ) : twice n / 2 ^ k ≤ twice n",
        levels=("u", "v"),
        arith=True,
        extra_defs={"Toy_ctx1": "namespace Toy\n\ndef twice (n : ℕ) : ℕ := 2 * n\n\nend Toy\n"},
        disproof_try=True,
        claim_exit=True,
        restart=P.Restart(steps=41, notes="  tried induction on k\n" + "y" * 1600),
        continued=None,
    )
    before = LF.prompt_leaf(RUN_LEAVES["hole-claimed-before"][0], tmp_path).task
    assert isinstance(before, P.HoleTask)
    assert (before.parent_theorem, before.index, before.claim_exit, before.disproof_try) == ("N01", 2, False, False)
    assert before.restart == P.Restart(steps=None, notes=None) and not before.arith and before.extra_defs == {}
    bare = LF.prompt_leaf({**hole_leaf(parent_leaf=None, index=None), "v5_role": "hole"}, tmp_path).task
    assert isinstance(bare, P.HoleTask)
    assert (bare.parent_theorem, bare.index, bare.restart) == ("another theorem", 0, None)


def test_prompt_leaf_rest_task(tmp_path: Path) -> None:
    lines = LF.prompt_leaf(RUN_LEAVES["rest-lines"][0], tmp_path).task
    assert lines == P.RestTask(role="rest", lines=(7, 12), asm_repair=None, restart=None)
    asm = LF.prompt_leaf(RUN_LEAVES["rest-asm-repair"][0], tmp_path).task
    assert isinstance(asm, P.RestTask) and asm.asm_repair is not None
    assert asm.asm_repair.from_rest and asm.asm_repair.errors.startswith("error 0: ") and asm.lines == ()
    other = LF.prompt_leaf(RUN_LEAVES["rest-asm-repair-no-errors"][0], tmp_path).task
    assert isinstance(other, P.RestTask)
    assert other.asm_repair == P.AsmRepairInput(errors="", from_rest=False)
    restart = LF.prompt_leaf(RUN_LEAVES["rest-one-line-inline"][0], tmp_path).task
    assert isinstance(restart, P.RestTask) and restart.restart == P.Restart(steps=12, notes="")


@pytest.mark.parametrize(
    ("role", "want"), [(None, "outline"), ("skeleton", "outline"), ("hole", "hole"), ("rest", "rest")]
)
def test_prompt_role(role: str | None, want: P.Role) -> None:
    assert LF.prompt_role({"v5_role": role}) == want


def test_prompt_role_refuses_a_role_with_no_first_prompt() -> None:
    assert set(LF.ROLE.values()) == set(P.ROLES)
    with pytest.raises(ValueError, match="asm"):
        LF.prompt_role({"id": "x", "v5_role": "asm"})


# ----------------------------------------------------------------------------- the selection leaf and the task's leaf


def test_selection_leaf(tmp_path: Path) -> None:
    (tmp_path / "2026-01-01").mkdir()
    sel = {"leaves": [{"id": "N00"}, base_leaf(id=ALIAS), "junk"]}
    (tmp_path / "2026-01-01" / "selection.json").write_text(json.dumps(sel))
    got = LF.selection_leaf(tmp_path, "2026-01-01", ALIAS)
    assert got == base_leaf(id=ALIAS)
    got["slug"] = "changed"
    assert LF.selection_leaf(tmp_path, "2026-01-01", ALIAS)["slug"] == "Toy_halves_add"
    with pytest.raises(LF.LeafMissing, match="N99"):
        LF.selection_leaf(tmp_path, "2026-01-01", "N99")


def spec(role: str | None, **kw: Any) -> ModelRun:
    s: Json = {
        "trial": TRIAL,
        "leaf": ALIAS,
        "leaf_id": LEAF_ID,
        "selection": "2026-01-01",
        "group": "open",
        "scaffold": "v22",
        "task": f"{TRIAL}-{LEAF_ID}-s1",
        "date": "2026-01-02",
    }
    if role:
        s["v5"] = {"role": role, "gen": 1}
    return cast(ModelRun, {**s, **kw})


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return Ledger(DirStore(tmp_path / "bucket"), "env")


def test_task_leaf_names_the_leaf_for_the_task(led: Ledger) -> None:
    base = base_leaf(id=ALIAS)
    lf = LF.task_leaf(spec(None, outline_min_holes=0), base, led, True)
    assert lf == {
        **base,
        "id": f"{TRIAL}-{LEAF_ID}-s1",
        "leaf": ALIAS,
        "trial": TRIAL,
        "date": "2026-01-02",
        "plan_group": "open",
        "outline_min_holes": 0,
    }
    assert base["id"] == ALIAS  # the selection leaf is not changed
    asm = LF.task_leaf(spec("asm"), base, None, True)
    assert asm["v5_role"] == "asm" and "ledger_prefix" not in asm


def test_task_leaf_outline(led: Ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    v5 = {
        "role": "skeleton",
        "gen": 2,
        "failed": FAILED[:1],
        "rejected": "too long",
        "rejected_history": REJECTED_HISTORY[:1],
    }
    s = spec("skeleton", v5=v5, ledger_isolate=True)
    seen: list[tuple[Any, Ledger]] = []

    def fields(sp: Any, lg: Ledger, lf: Json) -> Json:
        seen.append((sp, lg))
        assert lf["theorem_name"]  # the selection's leaf, for v24's resume
        return {"seed_text": "outline", "v13_repair": {"from_gen": 1}}

    monkeypatch.setattr(SD, "outline_fields", fields)
    lf = LF.task_leaf(s, base_leaf(id=ALIAS), led, True)
    assert seen == [(s, led)]
    assert lf["v5_role"] == "skeleton" and lf["v5_gen"] == 2 and lf["v5_failed"] == FAILED[:1]
    assert lf["v5_rejected"] == "too long" and lf["v16_rejected"] == REJECTED_HISTORY[:1]
    assert lf["seed_text"] == "outline" and lf["v13_repair"] == {"from_gen": 1}
    assert lf["ledger_prefix"] == f"holes/bench/{TRIAL}/"
    lite = LF.task_leaf(s, base_leaf(id=ALIAS), None, False)  # no ledger read
    assert len(seen) == 1 and "seed_text" not in lite and lite["v5_gen"] == 2


def test_task_leaf_first_outline_reads_nothing_more(led: Ledger) -> None:
    lf = LF.task_leaf(spec("skeleton", v5={"role": "skeleton"}), base_leaf(id=ALIAS), led, True)
    assert (lf["v5_failed"], lf["v5_gen"]) == ([], 1)
    assert not {"v5_rejected", "v16_rejected", "seed_text", "v13_offered", "v13_carry"} & set(lf)


def test_task_leaf_full_needs_the_ledger() -> None:
    with pytest.raises(ValueError, match="ledger"):
        LF.task_leaf(spec("skeleton"), base_leaf(id=ALIAS), None, True)


def test_task_leaf_hole_from_the_spec(led: Ledger) -> None:
    pins = [{"module": "Theorems.Thm_Toy_half_le"}]
    hl = hole_leaf()
    v5 = {"role": "hole", "gen": 1, "key": "k" * 64, "mode": "disproof", "claim_exit": False}
    s = spec("hole", v5=v5, hole_leaf=hl, task=f"{TRIAL}-{LEAF_ID}-s1-h01")
    lf = LF.task_leaf(s, base_leaf(id=ALIAS, platform_imports=pins), led, True)
    assert lf["slug"] == hl["slug"] and lf["id"] == f"{TRIAL}-{LEAF_ID}-s1-h01" and lf["leaf"] == ALIAS
    assert lf["hole"] == {**hl["hole"], "parent_theorem": "Toy.halves_add"}
    assert lf["platform_imports"] == pins
    assert lf["v5_role"] == "hole" and lf["v9_disproof"] is True and lf["v15_claim_exit"] is False
    assert "parent_theorem" not in hl["hole"]  # the spec's hole leaf is not changed
    lite = LF.task_leaf(s, base_leaf(id=ALIAS), None, False)
    assert lite["slug"] == hl["slug"] and "platform_imports" not in lite


def test_task_leaf_hole_from_the_ledger(led: Ledger) -> None:
    key = "a" * 64
    led.put_statement(key, {"leaf": hole_leaf(key=key)})
    s = spec("hole", v5={"role": "hole", "gen": 1, "key": key, "claim_exit": True})
    lf = LF.task_leaf(s, base_leaf(id=ALIAS), led, True)
    assert lf["hole"]["key"] == key and lf["hole"]["parent_theorem"] == "Toy.halves_add"
    assert "v9_disproof" not in lf and "v15_claim_exit" not in lf
    lite = LF.task_leaf(s, base_leaf(id=ALIAS), None, False)  # the base leaf, named for the task
    assert lite["slug"] == "Toy_halves_add" and lite["hole"] == {"parent_theorem": "Toy.halves_add"}
    with pytest.raises(GiveBack, match="bbbbbbbbbbbb: no leaf"):
        LF.task_leaf(spec("hole", v5={"role": "hole", "key": "b" * 64}), base_leaf(id=ALIAS), led, True)


def test_task_leaf_rest(led: Ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    s = spec("rest", v5={"role": "rest", "gen": 3, "key": "k"})
    with pytest.raises(GiveBack, match="no manifest"):
        LF.task_leaf(s, base_leaf(id=ALIAS), led, True)

    def fields(sp: Any, lg: Ledger) -> Json:
        return {"seed_text": "base", "v5_blocks": ["B"], "v5_lines": [4]}

    monkeypatch.setattr(SD, "rest_fields", fields)
    lf = LF.task_leaf(s, base_leaf(id=ALIAS), led, True)
    assert (lf["seed_text"], lf["v5_blocks"], lf["v5_lines"], lf["v5_role"]) == ("base", ["B"], [4], "rest")
    assert "seed_text" not in LF.task_leaf(s, base_leaf(id=ALIAS), None, False)


def test_refuse_platform_imports() -> None:
    LF.refuse_platform_imports(base_leaf())
    LF.refuse_platform_imports(base_leaf(platform_imports=[]))
    pins = [{"module": f"Theorems.Thm_{i}"} for i in range(4)]
    with pytest.raises(GiveBack, match=r"4 platform import\(s\) \(Theorems.Thm_0, Theorems.Thm_1, Theorems.Thm_2\)"):
        LF.refuse_platform_imports(base_leaf(platform_imports=pins))


# ----------------------------------------------------------------------------- the Formalpedia imports


def test_drop_fp() -> None:
    assert PR.drop_fp(FP, {"Theorems.Thm_Other"}, set(), {}) == FP
    one = PR.drop_fp(FP, {"Theorems.Thm_Toy_half_two"}, set(), {"Theorems.Thm_Toy_half_two": "no olean"})
    assert [i["name"] for i in one["imports"]] == ["Toy.half_le"]
    assert one["candidates"] == ["Toy.half_le", "Toy.other"]
    assert "- `Toy.half_two`" not in one["prompt"] and "- `Toy.half_le`" in one["prompt"]
    assert "How `Toy.half_two` was proved (not importable here: for its method only)" in one["prompt"]
    assert one["dropped_imports"] == [
        {"name": "Toy.half_two", "module": "Theorems.Thm_Toy_half_two", "why": "no olean"}
    ]
    assert one["defs"] == FP["defs"] and "dropped_defs" not in one
    both = PR.drop_fp(
        {**one, "candidates": []}, {"Theorems.Thm_Toy_half_le"}, {"Toy_Two"}, {"Theorems.Thm_Toy_half_le": None}
    )
    assert both["imports"] == [] and both["prompt"] == "" and both["defs"] == [] and both["candidates"] == []
    assert both["dropped_imports"][-1]["why"] == "it does not build here" and len(both["dropped_imports"]) == 2
    assert both["dropped_defs"] == ["Toy_Two"]
    assert PR.drop_fp({"imports": [], "dropped_defs": ["A"]}, set(), {"B"}, {})["dropped_defs"] == ["A", "B"]


def test_apply_dropped(tmp_path: Path) -> None:
    lf = base_leaf(fp=FP)
    assert LF.apply_dropped(lf, tmp_path) is lf  # no record
    (tmp_path / PR.DROPPED).write_text("{not json")
    assert LF.apply_dropped(lf, tmp_path) is lf
    rec = {"dropped": [{"module": "Theorems.Thm_Toy_half_le", "why": "does not build"}], "defs": ["Toy_Two"]}
    (tmp_path / PR.DROPPED).write_text(json.dumps(rec))
    nofp = base_leaf()
    assert LF.apply_dropped(nofp, tmp_path) is nofp
    got = LF.apply_dropped(lf, tmp_path)["fp"]
    assert [i["module"] for i in got["imports"]] == ["Theorems.Thm_Toy_half_two"] and got["defs"] == []
    assert got["dropped_imports"][0]["why"] == "does not build" and lf["fp"] is FP
    (tmp_path / PR.DROPPED).write_text(json.dumps({"dropped": [{"module": "Theorems.Thm_Toy_half_le"}]}))
    assert LF.apply_dropped(lf, tmp_path)["fp"]["dropped_imports"][0]["why"] == "it does not build here"


def test_leaf_imports(tmp_path: Path) -> None:
    asm = {"commit": "c0ffee", "imports": [{"name": "Toy.extra", "module": "Theorems.Thm_Toy_extra"}], "defs": []}
    lf = base_leaf(fp=FP, v14_asm_fp=asm)
    got = LF.leaf_imports(lf, tmp_path)
    assert [i["module"] for i in got["fp"]["imports"]] == [
        "Theorems.Thm_Toy_half_le",
        "Theorems.Thm_Toy_half_two",
        "Theorems.Thm_Toy_extra",
    ]
    assert "prompt" not in got["fp"] and lf["fp"] is FP  # the union has no prompt section; the leaf is not changed
    # prepare's drop is applied last: a dropped stub does not come back through the assembly's imports
    rec = {"dropped": [{"module": "Theorems.Thm_Toy_extra", "why": "x"}]}
    (tmp_path / PR.DROPPED).write_text(json.dumps(rec))
    again = LF.leaf_imports(base_leaf(fp=FP, v14_asm_fp=asm), tmp_path)
    assert [i["module"] for i in again["fp"]["imports"]] == ["Theorems.Thm_Toy_half_le", "Theorems.Thm_Toy_half_two"]
    only_asm = LF.leaf_imports(base_leaf(v14_asm_fp={**asm, "imports": []}, fp=None), tmp_path)
    assert only_asm["fp"] is None
    assert LF.leaf_imports(base_leaf(), tmp_path) == base_leaf()


# ----------------------------------------------------------------------------- the personal-data screen


def test_pii_hits(tmp_path: Path) -> None:
    mirror = tmp_path / "mirror"
    (mirror / "Definitions").mkdir(parents=True)
    (mirror / "Definitions" / "Def_Toy_Halves.lean").write_text("-- by ola@example.no\n")
    (mirror / "Definitions" / "Def_Toy_ctx1.lean").write_text("-- card 4111 1111 1111 1111\n")
    lf = hole_leaf()
    lf["extra_defs"] = {"Toy_ctx1": "-- clean\n"}
    lf["closure"] = ["Toy_Halves", "Toy_ctx1", "Toy_missing"]
    got = LF.pii_hits(lf, mirror, "write to someone@example.com")
    assert got == [
        {"kind": "email", "masked": "…@example.com", "in": "prompt"},
        {"kind": "email", "masked": "…@example.no", "in": "Definitions/Def_Toy_Halves.lean"},
    ]
    lf["extra_defs"] = {"Toy_x": "IBAN NO93 8601 1117 947"}
    assert [h["in"] for h in LF.pii_hits(lf, mirror, "clean")] == [
        "Definitions/Def_Toy_x.lean",
        "Definitions/Def_Toy_Halves.lean",
        "Definitions/Def_Toy_ctx1.lean",
    ]
    assert LF.pii_hits(base_leaf(closure=[]), mirror, "clean") == []
