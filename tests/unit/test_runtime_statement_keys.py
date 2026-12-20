# SPDX-License-Identifier: Apache-2.0
"""The statement index's keys, pinned. The values were computed by the reader before the key functions moved into
`statement_keys`, and a published index holds keys computed the same way: a change that moves one of them makes
every published index miss the statements it holds. A deliberate change is a new `STRUCT_V` (or key environment) and
a rebuilt index, with new pins."""

from __future__ import annotations

from typing import Any

import pytest

from prove2me_agent.runtime import statement_index as SI
from prove2me_agent.runtime import statement_keys as SK

HEADER = "-- export: provenance\n-- of this file\n"
PLAIN = (
    HEADER + "import Mathlib\nimport Definitions.Def_P\n\nnamespace P\n\n"
    "theorem main (x y : ℕ) : dbl x + y = y + dbl x := by\n  sorry\n\nend P\n"
)
OPEN_UNIVERSE = (
    "import Mathlib\n\nopen Finset Real\n\nuniverse u\n\nnamespace Q.R\n\n/-- doc -/\n"
    "@[simp] theorem card_le.{v} {α : Type u} [Fintype α] (s : Finset α) (h : s.Nonempty) :\n"
    "    ∀ t ⊆ s, t.card ≤ s.card → (0 : ℝ) < Real.sqrt (s.card + 1) := by\n  sorry\n\nend Q.R\n"
)
IFF_GE = (
    "import Mathlib\nimport Definitions.Def_P\n\nopen P in\ndef helper (n : ℕ) : ℕ := n + 1\n\n"
    "lemma iff_ge (a b : ℤ) (hb : b ≠ 0) : a ≥ b ↔ ¬ a < b := by\n  sorry\n"
)
SET_BUILDER = (
    "import Mathlib\n\nnamespace S\n\nvariable {n : ℕ}\n\n"
    "theorem sum_mem (f : ℕ → ℝ) (hf : ∀ i, 0 ≤ f i) : ∑ i ∈ Finset.range n, f i ∈ {x : ℝ | 0 ≤ x} := by\n"
    "  sorry\n\nend S\n"
)
FULLS = {"dbl": {"P.dbl"}}

# (text, name, exact, sig, struct, iff halves, constants, full-text body, struct form without a resolver)
PINS: list[tuple[str, str, str, str, str, list[str], list[str], str, str]] = [
    (
        PLAIN,
        "P.main",
        "a0cb97df01c27497e271b7bac463d2c31be06249c487c06a62b91c37888f40fa",
        "539210cce80711eefbeb0f66ed8fdbae9b59094c408ad39f1d407a33ac10b7b1",
        "e9e7f5d29143823a3ad92ffad1630d087a8e6d10dffaa3455e2bf9d4d25b0636",
        [],
        ["Nat", "dbl"],
        "Nat dbl dbl",
        "e #0 : Nat ; e #1 : Nat ⊢ #0 + dbl #1 = dbl #1 + #0",
    ),
    (
        OPEN_UNIVERSE,
        "Q.R.card_le",
        "3a86913bf875b3324f3fbcea348cca9b013aa01a54c31e8c0760a857d4adf1d1",
        "6ec913d8fe2f60fcac68b3c393f0da55e2e89c0512cb758849496c2a810c3460",
        "08999693fe9dda2db931c90b9da62a5fc94e4a1cd99f6df42010038b54da4bf4",
        [],
        ["Finset", "Fintype", "Nonempty", "Real", "card", "sqrt"],
        "Fintype Finset Real Real.sqrt",
        (
            "e #0 : Finset #1 ; e #1 : Type u ; e _ : #0.Nonempty ; i _ : Fintype #1 ⊢ "
            "∀ t ⊆ #0 , t.card ≤ #0.card → ( 0 : Real ) < Real.sqrt ( #0.card + 1 )"
        ),
    ),
    (
        IFF_GE,
        "iff_ge",
        "f89f72575c82af7d0feb06bfb289ed962cae1345f1d6244544f20c1f920ebc9e",
        "4a4d3a546b5b488de9b1ae970871683dacb0d083ccaab33b3ff82a7fd2547fa5",
        "9e0958f3501855b7efb4bccf9a41de60f07b54f80475354915ed2bbbf0fde781",
        [
            "66f570713544d3b6de71e983253f95b9a4e077bd150c6379aa6cd720573c9b93",
            "354d2fba3e619b011ab280b5d87a043849b66d44d925bc1875b911cfbab36185",
        ],
        ["Int"],
        "Int",
        "e #0 : Int ; e #1 : Int ; e _ : 0 ≠ #1 ⊢ #0 ≥ #1 ↔ ¬ #0 < #1",
    ),
    (
        SET_BUILDER,
        "S.sum_mem",
        "52d1f9a521a2e06dcc70dd155c7bc2a6bffa79b81701f82ea78ad728d262c06d",
        "4f61e02cb9822f7d447ea771e26c70ba25c6119369bb90519b6a03a5243ae683",
        "a04ae895cda93841a371d2299051b5dc3192d754072147bfeb212aa8c8f04390",
        [],
        ["Nat", "Real", "range"],
        "Nat Real Finset.range Real",
        "e #0 : Nat → Real ; e _ : ∀ i , 0 ≤ #0 i ⊢ ∑ i ∈ Finset.range n , #0 i ∈ { x : Real | 0 ≤ x }",
    ),
]


@pytest.mark.parametrize("pin", PINS, ids=[p[1] for p in PINS])
def test_the_keys_of_known_statements_do_not_move(pin: tuple[Any, ...]) -> None:
    text, name, exact, sig, struct, halves, consts, body, form = pin
    st = SK.statement_of_text(text, name, SK.KEY_ENV, FULLS.get)
    assert st is not None
    assert st["name"] == name
    assert st["keys"] == {"exact": exact, "sig": sig, "struct": struct}
    assert st["iff_halves"] == halves
    assert st["consts"] == consts
    assert SK.fts_body(st["sig"]) == body
    assert SK.struct_form(st["sig"]) == form


def test_the_constants_the_keys_hang_on() -> None:
    assert SK.KEY_ENV == "0df444a360ea-1638f8c7"
    assert SK.STRUCT_V == "struct-v2"
    assert SK.KINDS == {"exact": 1, "sig": 2, "struct": 3, "iff_half": 4}
    assert SI.KEY_ENV == SK.KEY_ENV and SI.KINDS is SK.KINDS  # the reader has no key constants of its own
