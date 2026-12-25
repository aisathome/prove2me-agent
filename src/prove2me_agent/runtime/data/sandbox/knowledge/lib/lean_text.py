# SPDX-License-Identifier: Apache-2.0
"""Reading Lean 4 source text for the runtime: comments and literals blanked with the offsets kept (and their spans),
the target theorem's name and namespace, the preamble's imports, and the definitions a preamble declares itself.

`blank_comments` lexes string and char literals, so a `/-` or `--` inside one is not a comment. It is the same lexer
as the harness's (`aisathome_harness.lean.lexer`), kept here so that the runtime's text work needs no harness.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass

_RAW_STR = re.compile(r'r(#*)"')
_CHAR = re.compile(r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|.)|[^\\'\n])'")
_INTERP = re.compile(r"(?<![\w.'])[smf]!\s*$")  # s!, m!, f! and whitespace before the quote
# the lexer's jumps over characters that start nothing: to the next one `code` looks at, the next end or nested start
# of a block comment, the next escape, quote or brace of a string
_PLAIN = re.compile(r"[^-/«\"r'{}]+")
_BLOCK = re.compile(r"/-|-/")
_IN_STRING = re.compile(r'[\\"{]')
_NOT_NEWLINE = re.compile(r"[^\n]")
# the longest text (characters) whose lexed result is kept: a scan of a workspace's large files must not fill memory
KEPT_MAX = 1 << 16

# a theorem or lemma declaration: group 1 its head (attributes, modifiers, keyword), group 2 its name (without the
# `.{u}` of explicit universes, which stays after it)
DECL_RE = re.compile(
    r"^([ \t]*(?:@\[[^\]\n]*\][ \t\n]*)?(?:(?:private|protected|noncomputable|nonrec)[ \t]+)*"
    r"(?:theorem|lemma)[ \t]+)([^\s(:{\[⦃]+?)(?=\.\{|[\s(:{\[⦃]|$)",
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


@dataclass(frozen=True)
class Lexed:
    """A lexed text: the mask, and the spans of its string literals, comments and literal text."""

    mask: str
    strings: tuple[tuple[int, int, bool], ...]  # (start, end, interpolated) of every ordinary string literal
    comments: tuple[tuple[int, int], ...]  # every comment (a nested block comment as one)
    literals: tuple[tuple[int, int], ...]  # the literal text of every string, raw string and char literal


def code_mask(text: str, *, literals: bool) -> str:
    """`text` with every character of a comment replaced by a space (newlines kept); with `literals`, the text of
    string and char literals too. Offsets stay valid."""
    return lex(text, literals=literals).mask


def strings(text: str) -> tuple[tuple[int, int, bool], ...]:
    """(start, end, interpolated) of every ordinary string literal (not raw strings, not chars), in order."""
    return lex(text, literals=True).strings


def comments(text: str) -> tuple[tuple[int, int], ...]:
    """(start, end) of every comment (line and block comments, a nested block comment as one), in order."""
    return lex(text, literals=True).comments


def literal_spans(text: str) -> tuple[tuple[int, int], ...]:
    """(start, end) of the literal text of every string, raw string and char literal, in order (an interpolated
    string's code in braces is not part of it)."""
    return lex(text, literals=True).literals


def braced_strings(text: str) -> list[int]:
    """Lines (1-based) of string literals with a `{` in them: whether their braces hold code depends on the syntax
    that takes them, which a lexer cannot always know, so a check that must not miss code refuses them."""
    return [text.count("\n", 0, a) + 1 for a, b, _ in strings(text) if "{" in text[a:b]]


def lex(text: str, *, literals: bool) -> Lexed:
    """Lean's lexer for comments and literals (the harness's `lean.lexer`): the mask (comments blanked, and with
    `literals` the literal text too) and the spans. The last results of texts up to `KEPT_MAX` are kept (they cannot
    be changed): a decision reads the same few texts many times."""
    return _kept(text, literals) if len(text) <= KEPT_MAX else _lex(text, literals)


@functools.lru_cache(maxsize=256)
def _kept(text: str, literals: bool) -> Lexed:
    return _lex(text, literals)


def _lex(text: str, literals: bool) -> Lexed:
    out = list(text)
    n = len(text)
    spans: list[tuple[int, int, bool]] = []
    comment_spans: list[tuple[int, int]] = []
    literal_ranges: list[tuple[int, int]] = []

    def blank(a: int, b: int, *, comment: bool) -> None:
        if b > a:
            (comment_spans if comment else literal_ranges).append((a, b))
        if not (comment or literals):
            return
        out[a:b] = _NOT_NEWLINE.sub(" ", text[a:b])

    def string(i: int, interp: bool) -> int:
        """`i` at the opening quote; returns the index after the closing one."""
        j, seg = i + 1, i  # seg: where the current literal piece starts
        while m := _IN_STRING.search(text, j):
            j, c = m.start(), m.group()
            if c == "\\":  # dispatch: ok (characters of Lean source, not a closed set of kinds)
                j += 2
            elif c == '"':
                blank(seg, j + 1, comment=False)
                spans.append((i, j + 1, interp))
                return j + 1
            elif interp:  # an open brace
                blank(seg, j + 1, comment=False)
                j = code(j + 1, closing=True)  # after the matching close brace
                seg = j - 1  # the close brace belongs to the literal
            else:
                j += 1
        blank(seg, n, comment=False)
        spans.append((i, n, interp))
        return n

    def code(i: int, *, closing: bool) -> int:
        """Lex code from `i`; with `closing`, stop after the matching close brace and return the index after it."""
        depth = 0
        while i < n:
            if plain := _PLAIN.match(text, i):
                i = plain.end()
                continue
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
                while d:
                    m = _BLOCK.search(text, j)
                    if m is None:
                        j = n
                        break
                    d, j = d + (1 if m.group() == "/-" else -1), m.end()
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
            elif _ident(c):  # an `r` or a quote inside or at the start of an identifier
                while i < n and _ident(text[i]):
                    i += 1
            else:
                i += 1
        return n

    code(0, closing=False)
    return Lexed("".join(out), tuple(sorted(spans)), tuple(sorted(comment_spans)), tuple(sorted(literal_ranges)))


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


def declares(preamble: str) -> bool:
    """The preamble declares something itself (a definition, a structure, an instance, ...), whatever it imports."""
    return _PREAMBLE_DECL.search(blank_comments(preamble)) is not None


# a plain `import M` line (what the check files and the outline's helpers read and write)
IMPORT_LINE = re.compile(r"^[ \t]*import[ \t]+(\S+)[ \t]*$", re.M)


def split_preamble(preamble: str) -> tuple[list[str], str]:
    """(imported modules, the rest of the preamble): imports must come first in a Lean file."""
    code = blank_comments(preamble)
    mods = [m.group(1) for m in IMPORT_LINE.finditer(code)]
    rest = "".join(
        line
        for line, c in zip(preamble.splitlines(True), code.splitlines(True), strict=False)
        if not IMPORT_LINE.match(c.rstrip("\n"))
    )
    return mods, rest


def rename_target(preamble: str, formal: str, new: str = "p2m_check_target") -> tuple[str, str, str]:
    """(the statement with its theorem renamed, the original full name, the renamed full name). The renamed
    declaration keeps its namespace prefix (`A.B.c` -> `A.B.<new>`): Lean opens a dotted declaration's namespaces
    while elaborating its signature. Raises ValueError when the statement declares no theorem."""
    m = DECL_RE.search(blank_comments(formal))
    if not m:
        raise ValueError("no theorem declaration in the formal statement")
    name = formal[m.start(2) : m.end(2)]
    prefix = name.rsplit(".", 1)[0] + "." if "." in name else ""
    renamed = prefix + new
    ns = namespace_at(preamble + "\n" + formal[: m.start(2)])

    def full(n: str) -> str:
        return n[len("_root_.") :] if n.startswith("_root_.") else ".".join([*ns, n])

    return formal[: m.start(2)] + renamed + formal[m.end(2) :], full(name), full(renamed)


_OPEN, _CLOSE = "([{⟨⦃", ")]}⟩⦄"
_BINDS = re.compile(r"(?<![\w.'])(?:let|have|set)(?![\w'])")
_SCOPE_LINE = re.compile(r"^\s*(?:namespace|section|end)\b")
SKELETON_FORMS = ("open", "root")


def _assign_at(code: str, start: int) -> int:
    """The offset of the first `:=` after `start` outside brackets (the start of the proof), or -1. A `:=` that
    belongs to a `let`/`have` inside the statement is skipped."""
    depth, i, binds = 0, start, 0
    while i < len(code) - 1:
        c = code[i]
        if c in _OPEN:
            depth += 1
        elif c in _CLOSE:
            depth -= 1
        elif _BINDS.match(code, i) and (i == 0 or not (code[i - 1].isalnum() or code[i - 1] in "_.'")):
            binds += 1
            i += 3
            continue
        elif depth == 0 and code.startswith(":=", i):
            if binds:
                binds -= 1
            else:
                return i
        i += 1
    return -1


def skeleton(preamble: str, formal: str, form: str) -> str | None:
    """The solution file a task starts from: the preamble's imports and its other lines, then `theorem solution` with
    the statement's own binders and conclusion, proved by `sorry`. `form` "open": `solution` at the top level, the
    target's namespaces opened and the statement's own lines before it kept; "root": the statement's text verbatim
    with the theorem renamed `_root_.solution` (only for a name without dots). None when the form does not apply."""
    mods, rest = split_preamble(preamble)
    code = blank_comments(formal)
    m = DECL_RE.search(code)
    if not m or namespace_at(rest):
        return None  # no theorem, or the preamble leaves a namespace open
    name = formal[m.start(2) : m.end(2)]
    assign = _assign_at(code_mask(formal, literals=True), m.end(2))
    if assign < 0:
        return None
    head = "".join(f"import {x}\n" for x in mods) + "\n" + (rest.strip("\n") + "\n\n" if rest.strip() else "")
    proof = " := by\n  sorry\n"
    if form == "root":
        if "." in name.removeprefix("_root_."):
            return None
        hole = re.compile(r"\bsorry\b").search(code, assign)
        if not hole:
            return None
        tail = formal[hole.end() :] or "\n"  # the namespace's `end` lines
        return (
            head + formal[: m.start(2)] + "_root_.solution" + formal[m.end(2) : assign].rstrip() + proof.rstrip("\n")
        ) + tail
    _, full, _ = rename_target(preamble, formal)
    ns = full.split(".")[:-1]
    opens = "open " + " ".join(".".join(ns[:k]) for k in range(1, len(ns) + 1)) + "\n" if ns else ""
    before = "".join(
        line
        for line, c in zip(formal[: m.start()].splitlines(True), code[: m.start()].splitlines(True), strict=False)
        if not _SCOPE_LINE.match(c)
    ).strip("\n")
    return (
        head
        + opens
        + (before + "\n" if before else "")
        + "theorem solution"
        + formal[m.end(2) : assign].rstrip()
        + proof
    )


# what takes a `:=` of its own inside a statement, and a declaration of a given name anywhere on a line (after
# `set_option ... in` too)
_BINDS_PROOF = re.compile(r"(?<![\w.'])(?:let|have|set|letI|haveI)(?![\w'])")
_NAMED_DECL = r"(?<![\w.'])(?:theorem|lemma)[ \t\n]+(_root_\.)?{name}(?=\.\{{|[\s(:{{\[⦃]|$)"
_SORRY_PROOF = re.compile(r":=\s*(?:by\s+)?sorry\s*(?:end\b[^\n]*\s*)*")


def _proof_at(code: str, start: int) -> int:
    """The offset of the `:=` that starts the proof of the declaration at `start`, or -1: the first one outside
    brackets that no `let`/`have`/`set` (`letI`, `haveI`) of its own bracket level takes. Unlike `_assign_at` (which
    the skeleton keeps as it is), a `have :=` inside brackets (`⟨k, by have := h; omega⟩`) takes the `:=` beside it,
    not the proof's."""
    binds, i = [0], start
    while i < len(code) - 1:
        c = code[i]
        m = _BINDS_PROOF.match(code, i)
        if c in _OPEN:
            binds.append(0)
        elif c in _CLOSE:
            if len(binds) > 1:
                binds.pop()
        elif m:
            binds[-1] += 1
            i = m.end()
            continue
        elif code.startswith(":=", i):
            if binds[-1]:
                binds[-1] -= 1
            elif len(binds) == 1:
                return i
        i += 1
    return -1


def target_statement(formal: str) -> str | None:
    """The binders and type of the theorem a formal statement declares, as written (comments blanked), from its name
    to its proof. None unless that proof is `sorry` and ends the statement (only `end` lines after it): the cut is
    then the statement's end for certain, whatever `:=` the statement has inside."""
    code = blank_comments(formal)
    m = DECL_RE.search(code)
    if not m:
        return None
    assign = _proof_at(code_mask(formal, literals=True), m.end(2))
    if assign < 0 or not _SORRY_PROOF.fullmatch(code, assign):
        return None
    return code[m.end(2) : assign]


def solution_statement(text: str, name: str = "solution") -> str | None:
    """The binders and type of a solution file's theorem `name` as written (comments blanked), from its name to its
    proof's `:=`: the one declaration of that name outside every namespace, or written `_root_.<name>`. None when
    there is none, more than one, or no proof after it."""
    code = blank_comments(text)
    found = [
        m
        for m in re.finditer(_NAMED_DECL.format(name=re.escape(name)), code)
        if m.group(1) or not namespace_at(code[: m.start()])
    ]
    if len(found) != 1:
        return None
    start = found[0].end()
    assign = _proof_at(code_mask(text, literals=True), start)
    return code[start:assign] if assign >= 0 else None


def code_of(text: str) -> str:
    """A Lean file's code for comparison: comments blanked, whitespace runs collapsed."""
    return " ".join(blank_comments(text).split())
