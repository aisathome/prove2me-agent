# SPDX-License-Identifier: Apache-2.0
"""Reading Lean 4 source text for the runtime: comments blanked with the offsets kept, the target theorem's name and
namespace, and the definitions a statement's preamble declares itself.

`blank_comments` lexes string and char literals, so a `/-` or `--` inside one is not a comment. It is the same lexer
as the harness's (`aisathome_harness.lean.lexer`), kept here so that rendering a prompt needs no harness.
"""

from __future__ import annotations

import re

_RAW_STR = re.compile(r'r(#*)"')
_CHAR = re.compile(r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|.)|[^\\'\n])'")
_INTERP = re.compile(r"(?<![\w.'])[smf]!\s*$")  # s!, m!, f! and whitespace before the quote

# a theorem or lemma declaration: group 1 its head (attributes, modifiers, keyword), group 2 its name
DECL_RE = re.compile(
    r"^([ \t]*(?:@\[[^\]\n]*\][ \t\n]*)?(?:(?:private|protected|noncomputable|nonrec)[ \t]+)*"
    r"(?:theorem|lemma)[ \t]+)([^\s(:{\[⦃]+)",
    re.M,
)
# any import form (`public import` of the module system too)
_ANY_IMPORT = re.compile(r"^[ \t]*(?:(?:public|meta)[ \t]+)*import[ \t]+(\S+)", re.M)
# a declaration in a preamble: group 1 its keyword, group 2 its name (empty for an unnamed instance)
_PREAMBLE_DECL = re.compile(
    r"^[ \t]*(?:@\[[^\]\n]*\][ \t\n]*)?(?:(?:private|protected|noncomputable|partial|unsafe|nonrec)"
    r"[ \t]+)*(def|abbrev|structure|inductive|class|instance|opaque|theorem|lemma)\b[ \t]*"
    r"([^\s(:{\[⦃]*)",
    re.M,
)
_SCOPE = re.compile(r"\s*(namespace|section|end)\b\s*(\S*)")


def _ident(ch: str) -> bool:
    return ch.isalnum() or ch in "_'!?.₀₁₂₃₄₅₆₇₈₉ₐₑₒₓ"


def code_mask(text: str, *, literals: bool) -> str:
    """`text` with every character of a comment replaced by a space (newlines kept); with `literals`, the text of
    string and char literals too. Offsets stay valid."""
    out = list(text)
    n = len(text)

    def blank(a: int, b: int, *, comment: bool) -> None:
        if not (comment or literals):
            return
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    def string(i: int, interp: bool) -> int:
        """`i` at the opening quote; returns the index after the closing one."""
        j, seg = i + 1, i  # seg: where the current literal piece starts
        while j < n:
            c = text[j]
            if c == "\\":  # dispatch: ok (characters of Lean source, not a closed set of kinds)
                j += 2
            elif c == '"':
                blank(seg, j + 1, comment=False)
                return j + 1
            elif interp and c == "{":
                blank(seg, j + 1, comment=False)
                j = code(j + 1, closing=True)  # after the matching close brace
                seg = j - 1  # the close brace belongs to the literal
            else:
                j += 1
        blank(seg, n, comment=False)
        return n

    def code(i: int, *, closing: bool) -> int:
        """Lex code from `i`; with `closing`, stop after the matching close brace and return the index after it."""
        depth = 0
        while i < n:
            c = text[i]
            if closing and c == "{":
                depth += 1
                i += 1
            elif closing and c == "}":
                if depth == 0:
                    return i + 1
                depth -= 1
                i += 1
            elif c == "-" and text.startswith("--", i):
                j = text.find("\n", i)
                j = n if j < 0 else j
                blank(i, j, comment=True)
                i = j
            elif c == "/" and text.startswith("/-", i):
                d, j = 1, i + 2
                while j < n and d:
                    if text.startswith("/-", j):
                        d, j = d + 1, j + 2
                    elif text.startswith("-/", j):
                        d, j = d - 1, j + 2
                    else:
                        j += 1
                blank(i, j, comment=True)
                i = j
            elif c == "«":
                j = text.find("»", i + 1)
                i = n if j < 0 else j + 1
            elif c == '"':
                i = string(i, bool(_INTERP.search(text[max(0, i - 40) : i])))
            elif c == "r" and (i == 0 or not _ident(text[i - 1])) and (m := _RAW_STR.match(text, i)):
                end = text.find('"' + m.group(1), m.end())
                j = n if end < 0 else end + 1 + len(m.group(1))
                blank(i, j, comment=False)
                i = j
            elif c == "'" and (i == 0 or not _ident(text[i - 1])) and (m := _CHAR.match(text, i)):
                blank(i, m.end(), comment=False)
                i = m.end()
            elif _ident(c):
                j = i
                while j < n and _ident(text[j]) and text[j] != "«":
                    j += 1
                i = max(j, i + 1)
            else:
                i += 1
        return n

    code(0, closing=False)
    return "".join(out)


def blank_comments(text: str) -> str:
    """`text` with every comment character (line comments, nested block comments, docstrings) replaced by a space,
    newlines kept; string and char literals are kept as they are."""
    return code_mask(text, literals=False)


def namespace_at(text: str) -> list[str]:
    """The namespaces open at the end of `text` (comments blanked): `namespace`, `section` and `end` lines."""
    stack: list[tuple[str, str]] = []
    for line in blank_comments(text).splitlines():
        m = _SCOPE.match(line)
        if not m:
            continue
        kw, name = m.group(1), m.group(2)
        if kw == "namespace":
            stack.append(("ns", name))
        elif kw == "section":
            stack.append(("sec", name))
        elif stack:
            stack.pop()
    return [name for kind, name in stack if kind == "ns"]


def target_name(preamble: str, formal: str) -> str:
    """The full name of the theorem the formal statement declares: its own name inside the namespaces open at its
    declaration (`_root_.` names as given). Raises ValueError when the statement declares no theorem."""
    m = DECL_RE.search(blank_comments(formal))
    if not m:
        raise ValueError("no theorem declaration in the formal statement")
    name = formal[m.start(2) : m.end(2)]
    if name.startswith("_root_."):
        return name[len("_root_.") :]
    return ".".join([*namespace_at(preamble + "\n" + formal[: m.start(2)]), name])


def inline_definitions(preamble: str) -> list[str]:
    """The names a statement's preamble declares itself (an unnamed instance as `instance`), in order, when it imports
    no `Definitions.*` module: its definitions are then only in the preamble. Empty for any other preamble."""
    code = blank_comments(preamble)
    if any(m.group(1).startswith("Definitions.") for m in _ANY_IMPORT.finditer(code)):
        return []
    return [m.group(2) or m.group(1) for m in _PREAMBLE_DECL.finditer(code)]
