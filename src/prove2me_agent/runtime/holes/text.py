# SPDX-License-Identifier: Apache-2.0
"""One proof, many holes: the `sorry`s of a Lean outline as stand-alone lemmas, and the outline put back together
from their proofs. Text only; the check compiles what this module writes. The same rules as the harness's
`aisathome_harness.lean.holes` (release 0.4.2), kept here so the runtime's text work needs no harness.

1. `standin_copy(text)`: a copy of the outline in which every `sorry` in code becomes a stand-in that, where Lean
   elaborates it, marks its position (tactic or term) and runs Mathlib's `extract_goal *`, then closes the goal with
   `sorry` as before.
2. `extracted(output, rel, copy)`: per hole, its position and the extracted statement, or why there is none.
3. `scope_lines` and `context_text` give a statement's context as a lemma file of its own; `dry_assembly(text,
   holes)` puts each hole's lemma above the declaration that holds it and applies it in the hole's place.
4. `assemble(base, proofs)`: each block's body replaced by its proof file (imports hoisted).

`statement_key` identifies a hole across attempts and outlines: a hash of the environment's key, the normalised
context and the normalised statement.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal, TypedDict

from prove2me_agent.runtime import lean_text

STANDIN = "aisathome_hole"
EXTRACTED = "aisathome_extracted"
MARK = "aisathome_hole:"  # + "tactic" / "term"
STANDIN_IMPORTS = ("Mathlib.Tactic.ExtractGoal", "Mathlib.Tactic.Trace")
# All holes of one declaration share its heartbeat budget, and `extract_goal *` prints the whole context at each.
STANDIN_HEARTBEATS = 2_000_000
STANDIN_HEADER = (
    "-- each `sorry` became `" + STANDIN + "`: it marks its position and extracts its goal\n"
    f"set_option maxHeartbeats {STANDIN_HEARTBEATS}\n"
    f'syntax (name := aisathomeHoleTactic) "{STANDIN}" : tactic\n'
    f'syntax (name := aisathomeHoleTerm) "{STANDIN}" : term\n'
    "set_option hygiene false in\n"
    f'macro_rules | `(tactic| {STANDIN}) => `(tactic| focus (trace "{MARK}tactic"; '
    f"(first | extract_goal * using {EXTRACTED} | trace_state); sorry))\n"
    "set_option hygiene false in\n"
    f'macro_rules | `(term| {STANDIN}) => `(term| by trace "{MARK}term"; '
    f"(first | extract_goal * using {EXTRACTED} | trace_state); sorry)\n"
)

SORRY = re.compile(r"(?<![\w.'])sorry(?![\w'])")
IMPORT = lean_text.IMPORT_LINE
_MSG = re.compile(r"^(info|warning|error|trace): (?:\./)*(\S+?):(\d+):(\d+): ?(.*)$")
_NOT_MSG = (
    "info:",
    "warning:",
    "error:",
    "trace:",
    "✔",
    "⚠",
    "✖",
    "Build completed",
    "Some required targets",
    "[exit ",
    "$ ",
)

Severity = Literal["info", "warning", "error", "trace"]


def blank(text: str) -> str:
    """Comments and literal text blanked (offsets and lines kept)."""
    return lean_text.code_mask(text, literals=True)


def sorry_offsets(text: str) -> list[int]:
    """Offsets of the `sorry`s in code (not in comments or strings), in order."""
    return [m.start() for m in SORRY.finditer(blank(text))]


def line_col(text: str, off: int) -> tuple[int, int]:
    """(1-based line, 0-based column in characters) of an offset, as Lean reports positions."""
    line = text.count("\n", 0, off) + 1
    return line, off - (text.rfind("\n", 0, off) + 1)


# ----------------------------------------------------------------------------- 1. the stand-in copy


@dataclass(frozen=True)
class Copy:
    """The stand-in copy of an outline and how its positions map back."""

    text: str
    holes: list[tuple[int, int, int]]  # per hole: (offset, line, column) in the outline
    copy_pos: list[tuple[int, int]]  # per hole: (line, column) in the copy
    inserted: int  # lines inserted after the outline's imports
    after: int  # the outline's line after which they were inserted


def standin_copy(text: str, extra_imports: tuple[str, ...] = STANDIN_IMPORTS) -> Copy:
    """The outline with every code `sorry` replaced by the stand-in, `extra_imports` added after its imports and the
    stand-in's definition after them."""
    offs = sorry_offsets(text)
    holes = [(o, *line_col(text, o)) for o in offs]
    s = text
    for o in reversed(offs):
        s = s[:o] + STANDIN + s[o + len("sorry") :]
    imps = list(IMPORT.finditer(blank(s)))
    after = s.count("\n", 0, imps[-1].end()) + 1 if imps else 0
    lines = s.splitlines(True)
    if after and not lines[after - 1].endswith("\n"):
        lines[after - 1] += "\n"
    have = {m.group(1) for m in imps}
    add = "".join(f"import {m}\n" for m in extra_imports if m not in have)
    head = add + STANDIN_HEADER
    inserted = head.count("\n")
    grow = len(STANDIN) - len("sorry")
    pos: list[tuple[int, int]] = []
    seen: dict[int, int] = {}
    for _, ln, col in holes:
        k = seen.get(ln, 0)
        seen[ln] = k + 1
        pos.append((ln + inserted if ln > after else ln, col + k * grow))
    return Copy("".join(lines[:after]) + head + "".join(lines[after:]), holes, pos, inserted, after)


# ----------------------------------------------------------------------------- 2. Lean's messages


@dataclass
class Message:
    """One of Lake's messages about a file (its further lines joined to its text)."""

    sev: Severity
    line: int
    col: int
    text: str


def messages(output: str, rel: str) -> list[Message]:
    """Lake's messages about the file `rel`, in output order."""
    out: list[tuple[Severity, int, int, list[str]]] = []
    cur: list[str] | None = None
    for line in output.splitlines():
        m = _MSG.match(line)
        if m or line.startswith(_NOT_MSG):
            cur = None
            if m and m.group(2) == rel:
                cur = [m.group(5)]
                out.append((_severity(m.group(1)), int(m.group(3)), int(m.group(4)), cur))
            continue
        if cur is not None:
            cur.append(line)
    return [Message(sev, ln, col, "\n".join(t).strip("\n")) for sev, ln, col, t in out]


def _severity(s: str) -> Severity:
    match s:
        case "info" | "warning" | "error" | "trace":
            return s
        case _:
            raise AssertionError(f"not a severity: {s}")


_HEAD = re.compile(r"^(theorem|def)\s+" + EXTRACTED + r"(?:\.\{([^}]*)\})?(?=[\s:({\[⦃]|$)")
_TAIL = re.compile(r":=\s*sorry\s*$")


class Statement(TypedDict):
    cmd: str  # "theorem" or "def"
    levels: list[str]
    sig: str


def parse_statement(msg: str) -> Statement | None:
    """`theorem <EXTRACTED>.{u, v} <sig> := sorry` -> {"cmd", "levels", "sig"}; None for any other text."""
    s = msg.strip()
    m = _HEAD.match(s)
    if not m or not _TAIL.search(s):
        return None
    sig = _TAIL.sub("", s[m.end() :]).strip()
    levels = [x.strip() for x in (m.group(2) or "").split(",") if x.strip()]
    return {"cmd": m.group(1), "levels": levels, "sig": sig}


@dataclass
class Hole:
    """One `sorry` of the outline, as the stand-in copy's compile saw it."""

    index: int
    offset: int
    line: int
    col: int
    position: str | None = None  # "tactic" / "term" (None: Lean never reached it)
    statement: Statement | None = None  # when exactly one was extracted
    goal: str | None = None  # trace_state's goal when extract_goal failed
    why: str | None = None  # why the hole is not extracted (None: it is)

    @property
    def extracted(self) -> bool:
        return self.why is None


def extracted(output: str, rel: str, copy: Copy) -> list[Hole]:
    """Per hole of the outline: its position and its one extracted statement, or `why` not. Messages are matched to
    holes by line, then by column; the marker opens each elaboration of a stand-in, so a hole that Lean elaborated
    twice shows two and is not extracted."""
    by_line: dict[int, list[Message]] = {}
    for m in messages(output, rel):
        if m.sev == "info":
            by_line.setdefault(m.line, []).append(m)
    holes = [Hole(i, o, ln, col) for i, (o, ln, col) in enumerate(copy.holes)]
    on_line: dict[int, list[int]] = {}
    for i, (ln, _) in enumerate(copy.copy_pos):
        on_line.setdefault(ln, []).append(i)
    for ln, idx in on_line.items():
        groups: list[list[Message]] = []
        for m in sorted(by_line.get(ln, []), key=lambda m: m.col):
            if m.text.startswith(MARK):
                groups.append([m])
            elif groups and groups[-1][0].col == m.col:
                groups[-1].append(m)
        cols = {copy.copy_pos[i][1]: i for i in idx}
        per: dict[int, list[list[Message]]] = {i: [] for i in idx}
        rest: list[list[Message]] = []
        for g in groups:
            i = cols.get(g[0].col)
            if i is not None:
                per[i].append(g)
            else:
                rest.append(g)
        if rest and len(idx) == 1:  # one hole on the line: its column need not match exactly
            per[idx[0]] += rest
        for i in idx:
            _judge(holes[i], per[i])
    return holes


def _judge(h: Hole, groups: list[list[Message]]) -> None:
    if not groups:
        h.why = "not reached (an error before it, or code that does not run)"
        return
    h.position = groups[0][0].text[len(MARK) :].strip() or None
    stmts: list[Statement] = []
    goals: list[str] = []
    for g in groups:
        for m in g[1:]:
            st = parse_statement(m.text)
            if st:
                stmts.append(st)
            elif "⊢" in m.text:
                goals.append(m.text)
    h.goal = goals[0] if goals else None
    if len({g[0].text for g in groups}) > 1:
        h.why = "elaborated in tactic and term position"
    elif len(groups) > 1:
        h.why = f"elaborated {len(groups)} times (one `sorry` for several goals)"
    elif not stmts:
        h.why = "extract_goal gave no statement" + (" (goal printed)" if goals else "")
    elif stmts[0]["cmd"] != "theorem":
        h.why = "the hole is data (a `def`), not a proposition"
    elif re.search(r"\bsorry(Ax)?\b|\?[\w.]+|✝", stmts[0]["sig"]):
        h.why = "the statement holds a `sorry`, a metavariable or an inaccessible name"
    else:
        h.statement = stmts[0]


# ----------------------------------------------------------------------------- statements: binders, key

_OPEN, _CLOSE = "([{⦃⟨", ")]}⦄⟩"


def split_signature(sig: str) -> tuple[list[str], str]:
    """(binder groups, type) of `<binders> : <type>`; a signature that starts with `:` has no binders."""
    i, depth, start = 0, 0, None
    groups: list[str] = []
    while i < len(sig):
        c = sig[i]
        if c in _OPEN:
            if depth == 0:
                start = i
            depth += 1
        elif c in _CLOSE:
            depth -= 1
            if depth == 0 and start is not None:
                groups.append(sig[start : i + 1])
                start = None
        elif depth == 0 and c == ":" and not sig.startswith(":=", i):
            return groups, sig[i + 1 :].strip()
        i += 1
    return groups, ""


def explicit_names(sig: str) -> list[str] | None:
    """The names of the explicit binders, in order (what an application passes); None when the signature puts its
    hypotheses in a `∀` after the colon."""
    groups, ty = split_signature(sig)
    if not groups and ty.startswith(("∀", "forall")):
        return None
    out: list[str] = []
    for g in groups:
        if g[0] != "(":
            continue
        inner = g[1:-1]
        k = _top_colon(inner)
        if k < 0:
            return None
        out += inner[:k].split()
    return out


def _top_colon(s: str) -> int:
    depth = 0
    for i, c in enumerate(s):
        if c in _OPEN:
            depth += 1
        elif c in _CLOSE:
            depth -= 1
        elif c == ":" and depth == 0 and not s.startswith(":=", i):
            return i
    return -1


def normalise(text: str) -> str:
    """Lean text for comparison: comments blanked, whitespace runs collapsed outside string and char literals."""
    s = lean_text.code_mask(text, literals=False)
    out: list[str] = []
    pos = 0
    for a, b in lean_text.literal_spans(text):
        out += [re.sub(r"\s+", " ", s[pos:a]), s[a:b]]
        pos = b
    out.append(re.sub(r"\s+", " ", s[pos:]))
    return "".join(out).strip()


def statement_key(sig: str, context: str = "", env: str = "") -> str:
    """The hole's identity: sha256 of the environment key, the normalised context and the normalised signature."""
    h = hashlib.sha256()
    for part in ("holes-v1", env, normalise(context), normalise(sig)):
        h.update(part.encode())
        h.update(b"\0")
    return h.hexdigest()


def signature_key(sig: str) -> str:
    """The statement alone (any context): finds a proof made elsewhere, to be checked again here."""
    return hashlib.sha256(("holes-sig-v1\0" + normalise(sig)).encode()).hexdigest()


# ----------------------------------------------------------------------------- commands, scope, context

_DECL = r"(?:theorem|lemma|def|abbrev|instance|example|structure|class|inductive|opaque|axiom|irreducible_def)"
_MOD = r"(?:(?:private|protected|noncomputable|nonrec|partial|unsafe|scoped|local)\s+)*"
_ATTR = r"(?:@\[[^\]]*\]\s*)*"
_CMD = re.compile(
    r"^" + _ATTR + _MOD + r"(" + _DECL + r"|namespace|section|end|open|universe|variable|set_option|"
    r"noncomputable\s+section|attribute|notation|infixl?|infixr|prefix|postfix|macro|syntax|elab|"
    r"macro_rules|elab_rules|mutual|import|export|alias|#\w+)\b"
)
_ATTR_LINE = re.compile(r"^@\[[^\]]*\]\s*$")
_NAME = re.compile(_ATTR + _MOD + _DECL + r"\s+([^\s(:{\[⦃]+)")
_SCOPES = ("namespace", "section", "end", "open", "universe", "variable", "set_option", "noncomputable section")

CommandKind = Literal["theorem", "example", "def", "scope", "import", "other"]


@dataclass(frozen=True)
class Command:
    start: int  # offset of the command (its doc comment and attributes included)
    end: int  # offset after it (the next command's start)
    kind: CommandKind
    keyword: str
    name: str | None = None
    head: str = ""  # the command's first code line


def _kind(kw: str) -> CommandKind:
    if kw in ("theorem", "lemma"):
        return "theorem"
    if kw == "example":
        return "example"
    if re.fullmatch(_DECL, kw):
        return "def"
    if kw == "import":
        return "import"
    return "scope" if kw in _SCOPES else "other"


def commands(text: str) -> list[Command]:
    """The file's top-level commands: a command starts at column 0 with a command keyword; the comment lines right
    above it belong to it; `open ... in` and `set_option ... in` lines belong to the command after them."""
    code = blank(text)
    lines = code.splitlines(True)
    raw = text.splitlines(True)
    line_at = [0]
    for ln in lines:
        line_at.append(line_at[-1] + len(ln))
    spans = [(a, b) for a, b in lean_text.comments(text) if "\n" in text[a:b]]

    def in_comment(k: int) -> bool:
        """Line k lies inside a comment that started on an earlier line (a blank line in a doc comment)."""
        return any(a < line_at[k] < b for a, b in spans)

    starts: list[tuple[int, str, int]] = []
    off = 0
    pending: int | None = None
    for i, ln in enumerate(lines):
        m = _CMD.match(ln) if ln[:1] not in (" ", "\t", "\n") else None
        if m:
            s = off
            k = i
            while (
                k > 0
                and (raw[k - 1].strip() or in_comment(k - 1))
                and (not lines[k - 1].strip() or _ATTR_LINE.match(lines[k - 1]))
            ):
                # the comment and attribute lines right above (a blank line inside a comment does not end them)
                k -= 1
                s -= len(lines[k])
            if pending is not None:
                s = pending
            kw = re.sub(r"\s+", " ", m.group(1))
            if kw in ("open", "set_option") and re.search(r"\bin\s*$", ln):
                pending = s if pending is None else pending
            else:
                starts.append((s, kw, i))
                pending = None
        off += len(ln)
    out: list[Command] = []
    for j, (s, kw, i) in enumerate(starts):
        e = starts[j + 1][0] if j + 1 < len(starts) else len(text)
        kind = _kind(kw)
        nm = _NAME.search(code[s : min(e, s + 400)]) if kind in ("theorem", "def") else None
        out.append(Command(s, e, kind, kw, nm.group(1) if nm else None, lines[i].strip()))
    return out


def enclosing(cmds: list[Command], offset: int) -> int | None:
    """The index of the command that holds `offset`."""
    for i, c in enumerate(cmds):
        if c.start <= offset < c.end:
            return i
    return None


Scope = tuple[str, str, list[str]]  # (kind: file/namespace/section, name, the open and set_option lines in force)


def _scope_walk(cmds: list[Command], upto: int) -> tuple[list[Scope], list[str]]:
    """(the stack of open scopes, universes declared) before command `upto`."""
    stack: list[Scope] = [("file", "", [])]
    universes: list[str] = []
    for c in cmds[:upto]:
        if c.kind != "scope":
            continue
        h = " ".join(c.head.split())
        match c.keyword:
            case "namespace":
                stack.append(("namespace", h.split()[1] if len(h.split()) > 1 else "", []))
            case "section" | "noncomputable section":
                parts = h.split()
                stack.append(("section", parts[-1] if parts[-1] != "section" else "", []))
            case "end":
                if len(stack) > 1:
                    stack.pop()
            case "open" | "set_option":
                stack[-1][2].append(h)
            case "universe":
                universes += h.split()[1:]
            # `variable` and the others: not carried to a lemma file
            case _:  # dispatch: ok (the scope keywords a lemma file does not need)
                pass
    return stack, universes


def namespaces(cmds: list[Command], upto: int) -> list[str]:
    """The namespaces open at command `upto`, outermost first, as full names (`A`, `A.B`)."""
    stack, _ = _scope_walk(cmds, upto)
    out: list[str] = []
    cur: list[str] = []
    for k, name, _ in stack:
        if k == "namespace" and name:
            cur = cur + name.split(".")
            out.append(".".join(cur))
    return out


def universes_declared(cmds: list[Command], upto: int) -> list[str]:
    return _scope_walk(cmds, upto)[1]


def scope_lines(text: str, upto: int, cmds: list[Command] | None = None) -> list[str]:
    """The lines a lemma file needs to read a statement made at command `upto` of `text`: `open` for each open
    namespace, then the `open` and `set_option` lines in force, then the universes declared."""
    cmds = cmds if cmds is not None else commands(text)
    stack, universes = _scope_walk(cmds, upto)
    ns = namespaces(cmds, upto)
    out = ([f"open {' '.join(ns)}"] if ns else []) + [line for _, _, ls in stack for line in ls]
    if universes:
        out.append("universe " + " ".join(dict.fromkeys(universes)))
    return out


def context_text(text: str, upto: int, cmds: list[Command] | None = None) -> str | None:
    """The definitions a hole at command `upto` may use, as a module of their own: the text before that command
    without its theorems that still hold a `sorry` and without examples, the open namespaces and sections closed at
    the end. None when that leaves no declaration."""
    cmds = cmds if cmds is not None else commands(text)
    keep: list[str] = []
    decls = 0
    code = blank(text)
    dropped: set[str] = set()  # names of the theorems left out, and of what uses them
    for c in cmds[:upto]:
        body = text[c.start : c.end]
        if (
            c.kind == "example"
            or (c.kind == "theorem" and SORRY.search(code[c.start : c.end]))
            or (c.kind in ("theorem", "def", "other") and _uses(code[c.start : c.end], dropped, c.name))
        ):
            # a declaration that uses a theorem left out would not compile without it, so it goes too
            if c.name:
                dropped.add(c.name)
            continue
        if c.kind in ("theorem", "def", "other") and c.keyword not in (
            "macro",
            "syntax",
            "elab",
            "macro_rules",
            "elab_rules",
        ):
            decls += 1
        keep.append(body)
    if not decls:
        return None
    pre = text[: cmds[0].start] if cmds else ""
    out = pre + "".join(keep)
    stack, _ = _scope_walk(cmds, upto)
    for _, name, _ in reversed(stack[1:]):
        out = out.rstrip("\n") + f"\n\nend{(' ' + name) if name else ''}\n"
    return out


# ----------------------------------------------------------------------------- a statement by its source text (v23)

_THM_HEAD = re.compile(_ATTR + _MOD + r"(?:theorem|lemma)\s+[^\s(:{\[⦃]+")
_BODY_SORRY = re.compile(r"^:=\s*(?:by\s+)?sorry\s*$")
_TOKEN = re.compile(r"[^\W\d][\w'!?₀-₉]*(?:\.[^\W\d][\w'!?₀-₉]*)*")
_PRIVATE = re.compile(r"(?m)^((?:@\[[^\]]*\]\s*)*)private\s+")


def _variable_groups(cmds: list[Command], upto: int, code: str) -> list[str]:
    """The binder groups of the `variable` commands in force at command `upto` (a closed section's are gone)."""
    stack: list[list[str]] = [[]]
    for c in cmds[:upto]:
        if c.kind != "scope":
            continue
        match c.keyword:
            case "namespace" | "section" | "noncomputable section":
                stack.append([])
            case "end":
                if len(stack) > 1:
                    stack.pop()
            case "variable":
                body = re.sub(r"\s+", " ", code[c.start : c.end]).strip()
                body = re.sub(r"^.*?\bvariable\b", "", body).strip()
                groups, _ = split_signature(body + " :")
                stack[-1] += groups
            case _:  # dispatch: ok (the other scope commands bind no variable)
                pass
    return [g for level in stack for g in level]


def _group_parts(g: str) -> tuple[str, list[str], str] | None:
    """(the opening bracket, the names, the type) of a binder group `(a b : T)`; None without a type."""
    inner = g[1:-1]
    k = _top_colon(inner)
    if k < 0:
        return (g[0], [], inner.strip()) if g[0] == "[" else None
    names = inner[:k].split()
    return g[0], names, inner[k + 1 :].strip()


def _tokens(s: str) -> set[str]:
    out: set[str] = set()
    for t in _TOKEN.findall(s):
        out.add(t)
        out.add(t.split(".")[0])
    return out


def source_signature(text: str, cmds: list[Command], i: int, offset: int) -> str | None:
    """The statement of the `theorem`/`lemma` at command `i` by its source text, when its whole proof is the `sorry` at
    `offset`: the section `variable`s it uses (a variable its binders or type mention, the variables those mention,
    and the instance binders on them only), then its own binders, ` : `, its type. None for any other hole: a proof
    with more than this `sorry`, a statement that is not a theorem, a header that does not split."""
    c = cmds[i]
    if c.kind != "theorem":
        return None
    code = blank(text)
    seg = code[c.start : c.end]
    m = _THM_HEAD.search(seg)
    if not m:
        return None
    k = seg.find(":=", m.end())
    if k < 0 or not _BODY_SORRY.match(seg[k:].strip()) or len(SORRY.findall(seg)) != 1:
        return None
    at = SORRY.search(code, offset)
    if c.start + k > offset or at is None or at.start() != offset:
        return None
    src = lean_text.code_mask(text, literals=False)  # the statement keeps its string and char literals
    head = re.sub(r"\s+", " ", src[c.start + m.end() : c.start + k]).strip()
    own, typ = split_signature(head)
    if not typ:
        return None
    bound = {n for g in own if (p := _group_parts(g)) for n in p[1]}
    used = _tokens(" ".join(own) + " " + typ) - bound
    picked: list[tuple[str, list[str], str]] = []
    groups = [p for g in _variable_groups(cmds, i, src) if (p := _group_parts(g)) is not None]
    names: set[str] = set()
    changed = True
    while changed:  # a variable a picked one mentions is used too
        changed = False
        for _, ns, ty in groups:
            for n in ns:
                if n in used and n not in names:
                    names.add(n)
                    used |= _tokens(ty) - bound
                    changed = True
    for br, ns, ty in groups:
        if br == "[":
            mentions = _tokens(ty) & {n for _, vs, _ in groups for n in vs}
            if mentions and mentions <= names:
                picked.append((br, ns, ty))
            continue
        keep = [n for n in ns if n in names]
        if keep:
            picked.append((br, keep, ty))
    close = {"(": ")", "{": "}", "[": "]", "⦃": "⦄"}
    vs = [f"{br}{' '.join(ns) + ' : ' if ns else ''}{ty}{close.get(br, ')')}" for br, ns, ty in picked]
    return re.sub(r"\s+", " ", " ".join([*vs, *own]) + " : " + typ).strip()


def public_context(ctx: str) -> str:
    """A context module whose `private` declarations the hole can see: `private` dropped (a private definition is
    invisible from another module)."""
    return _PRIVATE.sub(r"\1", ctx)


_IDENT = re.compile(r"[^\s()\[\]{}⟨⟩,;:=@|`]+")
_LEAN_ID = re.compile(r"[^\W\d][\w'!?]*")
_HEADER_BINDER = re.compile(r"[(\[{⦃]([^()\[\]{}⦃⦄:]*):(?!=)")
_BINDS_TO_ARROW = re.compile(r"(?:(?<![\w.'])(?:fun|λ)|[∀∃ΣΠ]!?)([^\n]*?)(?:=>|↦|,)")
_BINDS_TO_EOL = re.compile(
    r"(?<![\w.'])(?:intro|intros|rintro|obtain|with|let|have|set|suffices)(?![\w'])([^\n;]*?)(?=:=|=>|<;>|;|$)",
    re.M,
)
_ALTERNATIVE = re.compile(r"^\s*\|([^\n]*?)=>", re.M)


def _drop_types(seg: str) -> str:
    """`seg` with each type ascription blanked: from a `:` (not `:=`) to the bracket that closes the group holding it
    (or the end), nested brackets included."""
    out: list[str] = []
    depth = 0
    skip: int | None = None
    for i, ch in enumerate(seg):
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth -= 1
            if skip is not None and depth < skip:
                skip = None
        elif skip is None and ch == ":" and seg[i + 1 : i + 2] != "=":
            skip = depth
        out.append(" " if skip is not None else ch)
    return "".join(out)


def _binder_names(seg: str) -> list[str]:
    """The identifiers in binder position at the start of `seg`: type ascriptions dropped, stopping at the first
    token that is not an identifier."""
    seg = _drop_types(seg)
    out: list[str] = []
    for tok in re.findall(r"[^\s()\[\]{}⦃⦄⟨⟩,|]+", seg):
        if tok in ("-", "_", "rfl", "with"):
            continue
        if not _LEAN_ID.fullmatch(tok):
            break
        out.append(tok)
    return out


def _binders_part(head: str) -> str:
    """The header up to its top-level `:` (the declaration's type follows)."""
    depth = 0
    for i, ch in enumerate(head):
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth = max(depth - 1, 0)
        elif ch == ":" and depth == 0 and head[i + 1 : i + 2] not in ("=", ":"):
            return head[:i]
    return head


_GROUP_NAMES = re.compile(r"\s*([^()\[\]{}⦃⦄:]*):(?!=)")


def _close(s: str, i: int) -> int:
    """The index of the bracket that closes the one at `i` (len(s) when it is not closed)."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] in _OPEN:
            depth += 1
        elif s[j] in _CLOSE:
            depth -= 1
            if depth == 0:
                return j
    return len(s)


# What may precede a term (so a group there can open a dependent arrow).
_TERM_START = re.compile(r"(?:^|→|->|[(\[{⦃⟨,:]|:=|=>|↦|<\||\$|(?<![\w.'])(?:then|else))$")


def _arrow_binders(typ: str) -> set[str]:
    """The names of a type's dependent arrows: a group `(h : T)` where a term starts, followed, after any more such
    groups, by `→` or `->`."""
    out: set[str] = set()
    for i, ch in enumerate(typ):
        if ch not in "([{⦃":
            continue
        b = i
        while b > 0 and typ[b - 1].isspace():
            b -= 1
        if not _TERM_START.search(typ, max(b - 6, 0), b):
            continue
        names: list[str] = []
        k = i
        while True:
            while k < len(typ) and typ[k].isspace():
                k += 1
            m = _GROUP_NAMES.match(typ, k + 1) if k < len(typ) and typ[k] in "([{⦃" else None
            j = _close(typ, k) if m else len(typ)
            if not m or j >= len(typ) or m.end() > j:
                break
            names.extend(t for t in m.group(1).split() if _LEAN_ID.fullmatch(t))
            k = j + 1
        if names and (typ.startswith("→", k) or typ.startswith("->", k)):
            out.update(names)
    return out


def _locals(code: str) -> set[str]:
    """The names a declaration binds locally (best effort): binder groups, dependent arrows, `fun`/`∀`/`∃` binders,
    the names of `intro`, `obtain`, `let`, `have`, ..., and the patterns of `| ctor a b =>` alternatives."""
    head = re.split(r":=|(?<![\w'])where(?![\w'])|^\|", code, maxsplit=1, flags=re.M)[0]
    out: set[str] = set()
    binders = _binders_part(head)
    depth = 0
    for i, ch in enumerate(binders):  # top-level groups only: `(p : P (h : T))` binds `p`
        if ch in _OPEN:
            m = _HEADER_BINDER.match(binders, i) if depth == 0 else None
            if m:
                out.update(t for t in m.group(1).split() if _LEAN_ID.fullmatch(t))
            depth += 1
        elif ch in _CLOSE:
            depth = max(depth - 1, 0)
    out.update(_arrow_binders(code))
    for rx in (_BINDS_TO_ARROW, _BINDS_TO_EOL):
        pos = 0
        while m := rx.search(code, pos):  # overlapping: `∀ (p : ∀ (h : T), …), …` binds both
            out.update(_binder_names(m.group(1)))
            pos = m.start(1)
    for m in _ALTERNATIVE.finditer(code):
        out.update(_binder_names(m.group(1))[1:])  # the first is the constructor
    return out


def _uses(code: str, names: set[str], own: str | None = None) -> bool:
    """`code` mentions one of the declaration names (by its full name or its last component), other than its own
    name and other than a local of the same name."""
    if not names:
        return False
    last = {n.rsplit(".", 1)[-1] for n in names}
    local: set[str] | None = None
    for tok in _IDENT.findall(code):
        if tok == own:
            continue
        if tok in names or tok in last or any(tok.endswith("." + n) for n in last):
            if "." not in tok:
                local = _locals(code) if local is None else local
                if tok in local:
                    continue
            return True
    return False


def imports_of(text: str) -> list[str]:
    return [m.group(1) for m in IMPORT.finditer(blank(text))]


# ----------------------------------------------------------------------------- 3. the dry assembly


class DryHole(TypedDict):
    offset: int
    block: str
    sig: str
    levels: list[str]
    position: str | None


def application(block: str, sig: str, position: str | None) -> str:
    """The text that replaces a hole: the block's lemma applied to the hypotheses by name, else `apply` and
    `assumption`."""
    names = explicit_names(sig)
    alts = ([f"exact {block}.solution" + "".join(f" {n}" for n in names)] if names is not None else []) + [
        f"(apply {block}.solution <;> assumption)"
    ]
    tac = "first | " + " | ".join(alts)
    return f"({tac})" if position == "tactic" else f"(by {tac})"


def block_text(block: str, sig: str, levels: list[str], declared: list[str], body: str | None = None) -> str:
    """`namespace <block>` with the universes the outer file has not declared, the lemma (or a proof file's body),
    `end <block>`."""
    new = [u for u in levels if u not in declared]
    inner = body if body is not None else f"theorem solution {sig} := sorry\n"
    return (
        f"namespace {block}\n"
        + (f"universe {' '.join(new)}\n" if new else "")
        + inner.rstrip("\n")
        + "\n"
        + f"end {block}\n\n"
    )


def dry_assembly(text: str, holes: list[DryHole]) -> str:
    """The outline with each given hole replaced by its lemma's application and its block inserted above the command
    that holds it."""
    cmds = commands(text)
    by_cmd: dict[int, list[DryHole]] = {}
    for h in holes:
        i = enclosing(cmds, h["offset"])
        if i is None:
            raise ValueError(f"hole at offset {h['offset']} is in no command")
        by_cmd.setdefault(i, []).append(h)
    out = text
    edits: list[tuple[int, int, str]] = []  # (offset, length, new text), applied from the end
    for i, hs in by_cmd.items():
        declared = universes_declared(cmds, i)
        blocks = "".join(
            block_text(h["block"], h["sig"], h["levels"], declared) for h in {h["block"]: h for h in hs}.values()
        )
        edits.append((cmds[i].start, 0, blocks))
        for h in hs:
            if text[h["offset"] : h["offset"] + 5] != "sorry":
                raise ValueError(f"no `sorry` at offset {h['offset']}")
            edits.append((h["offset"], 5, application(h["block"], h["sig"], h["position"])))
    for off, n, new in sorted(edits, key=lambda e: (e[0], -e[1]), reverse=True):
        out = out[:off] + new + out[off + n :]
    return out


def block_spans(text: str, block: str) -> tuple[int, int] | None:
    """(start of the block's first inner line, start of its `end` line) of `namespace <block>`, or None."""
    code = blank(text)
    a = re.search(rf"(?m)^namespace {re.escape(block)}[ \t]*\n", code)
    if not a:
        return None
    b = re.compile(rf"(?m)^end {re.escape(block)}[ \t]*$").search(code, a.end())
    return (a.end(), b.start()) if b else None


# ----------------------------------------------------------------------------- 4. the assembly


def proof_body(proof: str, drop: list[str] | tuple[str, ...] = ()) -> str:
    """A lemma file's text without its imports and without the scope lines its file was given."""
    code = blank(proof)
    want = {" ".join(d.split()) for d in drop}
    out: list[str] = []
    for raw, c in zip(proof.splitlines(True), code.splitlines(True), strict=False):
        if IMPORT.match(c.rstrip("\n")) or (" ".join(raw.split()) in want and raw.strip()):
            continue
        out.append(raw)
    return "".join(out).strip("\n") + "\n"


class BlockProof(TypedDict):
    text: str
    drop: list[str]


def assemble(base: str, proofs: dict[str, BlockProof]) -> str:
    """`base` (a dry assembly) with each proved block's body replaced. The proof files' imports join the base's,
    after its last import. Blocks not in `proofs` stay as they are."""
    out = base
    imports: list[str] = []
    for block, p in proofs.items():
        sp = block_spans(out, block)
        if sp is None:
            raise ValueError(f"block {block} is not in the base")
        inner = out[sp[0] : sp[1]]
        keep = "".join(line for line in inner.splitlines(True) if re.match(r"\s*universe\b", line))
        out = out[: sp[0]] + keep + proof_body(p["text"], p["drop"]) + out[sp[1] :]
        imports += imports_of(p["text"])
    have = set(imports_of(out))
    add = [m for m in dict.fromkeys(imports) if m not in have]
    if add:
        imps = list(IMPORT.finditer(blank(out)))
        at = imps[-1].end() if imps else 0
        ins = "".join(f"\nimport {m}" for m in add) if imps else "".join(f"import {m}\n" for m in add)
        out = out[:at] + ins + out[at:]
    return out


def failed_blocks(output: str, rel: str, text: str, blocks: list[str]) -> set[str]:
    """The blocks of a dry assembly that Lean's errors point at: an error inside a block, or at the line of a hole's
    application of it."""
    errs = [m for m in messages(output, rel) if m.sev == "error"]
    bad: set[str] = set()
    lines = text.splitlines()
    for b in blocks:
        sp = block_spans(text, b)
        rng = (text.count("\n", 0, sp[0]) + 1, text.count("\n", 0, sp[1]) + 1) if sp else None
        app_lines = {i + 1 for i, line in enumerate(lines) if f"{b}.solution" in line}
        for e in errs:
            if (rng and rng[0] <= e.line <= rng[1]) or e.line in app_lines:
                bad.add(b)
    return bad
