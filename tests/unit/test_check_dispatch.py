# SPDX-License-Identifier: Apache-2.0
"""`tools/check_dispatch.py`: what it flags, what it lets through, and that this repository passes it."""

from __future__ import annotations

import ast
import importlib.util
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_dispatch", ROOT / "tools" / "check_dispatch.py")
assert _spec and _spec.loader
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def codes(src: str) -> list[str]:
    tree = ast.parse(textwrap.dedent(src))
    return sorted(msg.split()[0] for _, msg in check.findings(tree, check._closed_types([tree])))


def test_the_incident_pattern_is_flagged():
    # the shape of the bug: newer scaffolds fell through to another project's texts
    assert codes(
        """
        def prompts(scaffold):
            if scaffold == "v2":
                return V2
            elif scaffold in ("v3", "v4"):
                return V3
            elif scaffold == "v8":
                return V8
            return DEFAULT
        """
    ) == ["D1"]
    assert codes(
        """
        def prompts(scaffold):
            if scaffold == "v2":
                return V2
            elif scaffold == "v8":
                return V8
            else:
                return DEFAULT
        """
    ) == ["D1"]
    assert codes('x = A if s == "v2" else B if s == "v8" else DEFAULT') == ["D1"]


def test_a_fallback_on_a_closed_type_is_flagged_even_for_one_comparison():
    src = """
        from typing import Literal
        Kind = Literal["first", "check"]

        def brief(kind: Kind) -> str:
            return "first.md" if kind == "first" else "check.md"

        def cut(kind: Kind, t: str) -> str:
            if kind == "first":
                return t[:10]
            return t
        """
    assert codes(src) == ["D2", "D2"]


def test_a_catch_all_case_and_a_table_get_with_a_default_are_flagged():
    assert codes(
        """
        match kind:
            case "first":
                x = 1
            case _:
                x = 2
        y = PROMPTS.get(kind, DEFAULT)
        """
    ) == ["D3", "D4"]


def test_what_fails_loudly_or_is_not_a_dispatch_passes():
    assert (
        codes(
            """
        from typing import Literal, assert_never
        Kind = Literal["first", "check"]

        def brief(kind: Kind) -> str:
            match kind:
                case "first":
                    return "first.md"
                case "check":
                    return "check.md"
                case _:
                    assert_never(kind)

        def prompts(scaffold):
            if scaffold == "v2":
                return V2
            elif scaffold == "v8":
                return V8
            raise ValueError(scaffold)

        def label(status):
            return "done" if status == "Proved" else "open"

        y = PROMPTS[kind]
        z = row.get("note", "")
        """
        )
        == []
    )


def test_a_reasoned_exception_is_accepted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "m.py"
    f.write_text(
        'def f(s):\n    if s == "a":\n        return 1\n    elif s == "b":  \n        return 2\n    return 0\n'
    )
    assert check.main([str(f)]) == 1
    f.write_text(
        'def f(s):\n    if s == "a":  # dispatch: ok (any other value is a plain answer)\n        return 1\n'
        '    elif s == "b":\n        return 2\n    return 0\n'
    )
    assert check.main([str(f)]) == 0


def test_this_repository_passes():
    assert check.main([str(ROOT / "src"), str(ROOT / "tools"), str(ROOT / "tests")]) == 0
