# SPDX-License-Identifier: Apache-2.0
"""The runtime's Lean lexer is the harness's: the same mask and spans for any text, well formed or not."""

from __future__ import annotations

import importlib
import os
import random
from typing import Any

import pytest

from prove2me_agent.runtime import lean_text

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

# what the lexer looks at, and neighbours that change its meaning (an identifier before a quote or an `r`)
PIECES = (
    *("/-", "-/", "--", "-", "/", "\n", " ", '"', "\\", "{", "}", "«", "»", "#", "'", "r", 'r"', 'r#"', '"#'),
    *("'a'", "'\\n'", "'\"'", "s!", "m! ", "f!", "x", "ar", "h'", "₁", "α", "ʳ", "1", "_", ".", "!", "\r", "\u2028"),
)


def test_a_result_is_kept_for_a_text_of_bounded_length_only() -> None:
    short, long = "a" * lean_text.KEPT_MAX, "a" * (lean_text.KEPT_MAX + 1)
    assert lean_text.lex(short, literals=True) is lean_text.lex(short, literals=True)
    assert lean_text.lex(long, literals=True) is not lean_text.lex(long, literals=True)
    assert lean_text.lex(long, literals=True).mask == long


def test_a_brace_in_a_plain_string_is_literal_text() -> None:
    text = 'def s : String := "a{b" -- c\n'
    assert lean_text.strings(text) == ((text.index('"'), text.index(" -- "), False),)
    assert lean_text.code_mask(text, literals=True) == "def s : String := " + " " * 10 + "\n"


def test_the_lexer_reads_any_text_as_the_harness_does() -> None:
    harness: Any = importlib.import_module("aisathome_harness.lean.lexer")
    rng = random.Random(7)
    for _ in range(5000):
        text = "".join(rng.choices(PIECES, k=rng.randint(0, 24)))
        for literals in (True, False):
            assert lean_text.code_mask(text, literals=literals) == harness.code_mask(text, literals), repr(text)
        assert list(lean_text.strings(text)) == harness.strings(text), repr(text)
        assert list(lean_text.comments(text)) == harness.comments(text), repr(text)
        assert list(lean_text.literal_spans(text)) == harness.literal_spans(text), repr(text)
