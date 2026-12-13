# SPDX-License-Identifier: Apache-2.0
"""The file scan: why a model's Lean file is refused before anything of ours compiles it.

Two readings of the text, both on code only (comments blanked; literal text blanked for the allow-list):

- **The denylist** (`deny_lines`): what a proof must not use: `sorry`, `admit`, `native_decide`, a declared axiom,
  `implemented_by`/`extern`, skipping the kernel's check, meta-level commands, elaborator extensions, `unsafe`, an
  import of a platform theorem (`Theorems.*`, unless the task's Formalpedia list allows that module) or of another
  solution or check, and a string literal with a `{`. The sandbox's `p2m-check` mirrors it.
- **The allow-list** (`allow_lines`): every line at column 0 starts with an allowed command; no attribute, syntax
  extension, instance or new type, code run at compile time, low-level declaration, `Lean`/`IO`/`System` name or
  option outside a short list; imports only in the header, from the allowed roots. Lines the task gave (its preamble
  and statement) are allowed as they are.

`scan` is the full scan (both; a round's file). `security_refusals` is the allow-list's reasons only: what refuses a
text even when the completeness scan is off (an outline's verification, a skeleton). The rules are the harness's
`lean.axioms` and `lean.proofscan` (release 0.4.2) with the trial's import rules; RULES.md (part "Runtime", "The
check") says why each is there.
"""

from __future__ import annotations

import re
from typing import Any

from prove2me_agent.runtime import lean_text
from prove2me_agent.runtime import records as R

# ----------------------------------------------------------------------------- the denylist

_KW = r"(?<![\w.'])"
BRACED = "a string literal with `{` (possible interpolation, whose code the scan cannot be sure to see)"
FORBIDDEN: list[tuple[str, str]] = [
    (r"\bsorry\b", "sorry"),
    (r"\badmit\b", "admit"),
    (r"\bnative_decide\b", "native_decide"),
    (_KW + r"axiom\b", "declares an axiom"),
    (r"\bimplemented_by\b|@\[\s*extern\b", "implemented_by/extern"),
    (r"\bskipKernelTC\b", "debug.skipKernelTC"),
    (_KW + r"(?:run_cmd|run_elab|run_meta|run_tac|#eval|#exit)\b", "meta-level command"),
    (_KW + r"(?:elab|elab_rules|macro|macro_rules|initialize|builtin_initialize)\b", "elaborator extension"),
    (r"\bunsafe\b", "unsafe"),
    (
        r"(?:@|" + _KW + r"attribute\s*)\[[^\]]*(?<![\w.'])(?:init|builtin_init|command_elab|term_elab|tactic|macro|"
        r"delab|app_unexpander|command_parser|term_parser|tactic_parser|code_action|command_code_action|"
        r"hole_code_action|env_linter|simproc|sevalproc|builtin_\w+)(?![\w'])",
        "elaborator extension",
    ),
    (
        _KW + r"(?:by_elab|simproc|dsimproc|simproc_decl|dsimproc_decl|test_extern|#guard_msgs|#guard)\b",
        "meta-level command",
    ),
    (r"\bdecide\s*\+\s*native\b|\bnative\s*:=\s*true\b", "native_decide"),
    (_KW + r"import\s+Theorems\.", "imports a platform theorem (a sketch, not a proof)"),
    (_KW + r"import\s+(?:Solutions|Checks)\.", "imports another solution or check"),
]
# with a Formalpedia list: the `Theorems.*` rule is per module (FP_REFUSED)
FORBIDDEN_FP = [f for f in FORBIDDEN if "Theorems" not in f[0]]
FP_REFUSED = "imports a platform theorem that is not one of the task's proved Formalpedia imports"


def _deny(text: str, forbidden: list[tuple[str, str]]) -> dict[str, list[int]]:
    code = lean_text.code_mask(text, literals=False)
    out: dict[str, list[int]] = {}
    for pat, why in forbidden:
        for m in re.finditer(pat, code, re.M):
            out.setdefault(why, []).append(code.count("\n", 0, m.start()) + 1)
    lines = lean_text.braced_strings(text)
    if lines:
        out[BRACED] = lines
    return out


def fp_modules(fp: dict[str, Any] | None) -> set[str]:
    """The Formalpedia modules a task may import."""
    return {str(i["module"]) for i in R.arr(fp, "imports")}


def deny_lines(text: str, fp: dict[str, Any] | None = None) -> dict[str, list[int]]:
    """The denylist's reasons with their lines (1-based)."""
    allowed = fp_modules(fp)
    if not allowed:
        return _deny(text, FORBIDDEN)
    out = _deny(text, FORBIDDEN_FP)
    code = lean_text.blank_comments(text)
    bad = [
        code.count("\n", 0, m.start()) + 1
        for m in re.finditer(_KW + r"import\s+(Theorems\.\S*)", code)
        if m.group(1) not in allowed
    ]
    if bad:
        out = {**out, FP_REFUSED: bad}
    return out


# ----------------------------------------------------------------------------- the allow-list

COMMANDS = (
    "import",
    "open",
    "namespace",
    "section",
    "end",
    "universe",
    "variable",
    "omit",
    "include",
    "set_option",
    "theorem",
    "lemma",
    "def",
    "abbrev",
    "example",
    "private",
    "protected",
    "noncomputable",
    "nonrec",
    "where",
    "termination_by",
    "decreasing_by",
    "axiom",
)
IMPORT_ROOTS = ("Mathlib", "Definitions", "Theorems", "Batteries", "Aesop", "Qq", "Plausible")
# options that change messages, limits and linters, never what the kernel checks or what code runs
OPTIONS = re.compile(
    r"(?:maxHeartbeats|maxRecDepth|maxSynthPendingDepth|synthInstance\.\w+|linter(?:\.[\w.]+)?|"
    r"autoImplicit|relaxedAutoImplicit|pp\.[\w.]+|trace\.[\w.]+|push_neg\.\w+|simprocs|"
    r"exponentiation\.threshold|backward\.[\w.]+|diagnostics(?:\.threshold)?|warningAsError|"
    r"profiler(?:\.threshold)?|tactic\.hygienic)$"
)

STRUCTURE = (
    "a line at column 0 that is not an allowed command (only imports, open, namespace, section, end, "
    "universe, variable, set_option, and theorem, lemma, def, abbrev or example declarations; indent "
    "continuation lines)"
)
ATTRIBUTE = "an attribute (`@[...]` or `attribute [...]`)"
SYNTAX = "a syntax extension (syntax, notation, macro, elab and their kin)"
INSTANCE = "an instance or a new type (instance, class, structure, inductive, deriving, unif_hint)"
META = (
    "code that runs while the file compiles (a `#` command, run_cmd, run_tac, by_elab, initialize, simproc, "
    "a syntax quotation)"
)
LOWLEVEL = "unsafe, partial, opaque, implemented_by or extern"
LEAN_NAME = "a name under `Lean`, `IO` or `System`"
OPTION = "a `set_option` outside the allowed ones (limits, linters, pretty-printing, autoImplicit)"
IMPORT = (
    "an import outside the allowed modules (or not a plain name), an import after the first command, or a "
    "`module`/`prelude` header"
)
# the allow-list's reasons: they refuse a text before any compile of ours, with the completeness scan off too
SECURITY = frozenset({STRUCTURE, ATTRIBUTE, SYNTAX, INSTANCE, META, LOWLEVEL, LEAN_NAME, OPTION, IMPORT})

_B = r"(?<![\w.'!?«])"  # a token starts here: not inside a longer name
_E = r"(?![\w'!?»])"  # and ends here
TOKENS: list[tuple[str, str]] = [
    (r"@\[", ATTRIBUTE),
    (_B + r"attribute" + _E, ATTRIBUTE),
    (
        _B + r"(?:syntax|macro|macro_rules|elab|elab_rules|notation\d?|infix[lr]?|prefix|postfix|declare_syntax_cat|"
        r"binder_predicate|declare_simp_like_tactic|syntax_cat|scoped\[)" + _E,
        SYNTAX,
    ),
    (
        _B
        + r"(?:instance|class|structure|inductive|coinductive|mutual|deriving|unif_hint|export|irreducible_def)"
        + _E,
        INSTANCE,
    ),
    (
        (
            r"(?<![\w.'!?])#(?:adaptation_note|aesop_\w+|allow_unused_tactic|browse|check\w*|clear_deprecations|"
            r"click_suggestions|computability|conv|count_heartbeats!?|create_deprecated_module|defeq_abuse|discr_tree_\w+|"
            r"dump_\w+|ensure_defeq|eval!?|exit|explode|expr_graph|find\w*|grind_lint|guard\w*|help|html|import_\w+|"
            r"info_trees|instances|lint|list_linters|leansearch|loogle|moogle|log_keys|long_\w+|minimize_imports|"
            r"min_imports|norm_num|parse|print\w*|pull|push\w*|reduce|redundant_imports|reexport|reset_min_imports|"
            r"rw\?\?|sample|search|show_\w+|simp|\w+_tags|statesearch|string_diagram|synth|test|time|trans_imports|"
            r"unfold\?|unused_transitive_imports|version|whats_new|where|whnfR?|widget|with_exporting)(?![\w'!?])"
        ),
        META,
    ),
    (
        _B + r"(?:run_cmd|run_elab|run_meta|run_tac|by_elab|initialize|builtin_initialize|\w*simproc\w*|"
        r"register_\w+|declare_\w+|test_extern|add_aesop_rules|erase_aesop_rules|grind_pattern|"
        r"initialize_simps_projections|eval%|elab%)" + _E,
        META,
    ),
    (r"`\(|`\[|`\{|``\(", META),
    (_B + r"(?:unsafe\w*|partial|opaque|implemented_by|extern|csimp)" + _E, LOWLEVEL),
    (_B + r"(?:Lean|IO|System|EIO|BaseIO)(?:\.|" + _E + r")", LEAN_NAME),
]
_FIRST_WORD = re.compile(r"[^\s(\[{:]+")
_HEADER_IMPORT = re.compile(r"\s*import(?![\w'!?»])\s*(\S*)")
_ANY_IMPORT = re.compile(_B + r"import" + _E)
_MODULE = re.compile(r"\s*(module|prelude)(?![\w'!?»])")
_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_']*(?:\.[A-Za-z_][A-Za-z0-9_']*)*")
_SET_OPTION = re.compile(_B + r"set_option\s+([^\s]+)")
_CLASSICAL = re.compile(r"attribute \[local instance(?: \d+)?\](?: Classical\.\w+)+")


def _norm(line: str) -> str:
    return " ".join(line.split())


def given_lines(*texts: str) -> set[str]:
    """The code lines (comments and literals blanked, whitespace collapsed) of the task's own text: its preamble and
    the lines of its statement. A proof may repeat them as they are."""
    out: set[str] = set()
    for t in texts:
        for line in lean_text.code_mask(t or "", literals=True).splitlines():
            if line.strip():
                out.add(_norm(line))
    return out


def refusals(text: str, given: set[str] | frozenset[str] = frozenset()) -> dict[str, list[int]]:
    """The allow-list's reasons with their lines; empty when the text passes."""
    code = lean_text.code_mask(text, literals=True)
    lines = code.splitlines()
    out: dict[str, list[int]] = {}

    def hit(why: str, n: int) -> None:
        if n not in out.setdefault(why, []):
            out[why].append(n)

    def line_of(pos: int) -> int:
        return code.count("\n", 0, pos) + 1

    exempt = {
        i
        for i, line in enumerate(lines, 1)
        if line.strip() and (_norm(line) in given or _CLASSICAL.fullmatch(_norm(line)))
    }
    for i, line in enumerate(lines, 1):
        if not line.strip() or i in exempt:
            continue
        if not line[0].isspace():
            word = _FIRST_WORD.match(line)
            w = word.group(0) if word else line[0]
            if w != "|" and w not in COMMANDS:
                hit(STRUCTURE, i)
    if mod := _MODULE.match(code):
        hit(IMPORT, line_of(mod.start(1)))
    pos = 0
    while m := _HEADER_IMPORT.match(code, pos):
        name, pos = m.group(1), m.end()
        if line_of(m.start(1)) not in exempt and not (_PLAIN.fullmatch(name) and name.split(".")[0] in IMPORT_ROOTS):
            hit(IMPORT, line_of(m.start(1)))
    for m in _ANY_IMPORT.finditer(code, pos):
        hit(IMPORT, line_of(m.start()))
    for pat, why in TOKENS:
        for m in re.finditer(pat, code):
            n = line_of(m.start())
            if n not in exempt:
                hit(why, n)
    for m in _SET_OPTION.finditer(code):
        n = line_of(m.start())
        if n not in exempt and not OPTIONS.match(m.group(1)):
            hit(OPTION, n)
    braced = [n for n in lean_text.braced_strings(text) if n not in exempt]
    if braced:
        out[BRACED] = braced
    return {k: sorted(v) for k, v in out.items()}


def allow_lines(text: str, preamble: str, formal_statement: str) -> dict[str, list[int]]:
    """The allow-list with the task's preamble and statement lines given."""
    return refusals(text, given_lines(preamble, formal_statement))


# ----------------------------------------------------------------------------- both


def scan_lines(text: str, preamble: str, formal_statement: str, fp: dict[str, Any] | None) -> dict[str, list[int]]:
    """Why the text is refused, with the lines of each reason: the denylist, then the allow-list's reasons."""
    out = deny_lines(text, fp)
    for why, lines in allow_lines(text, preamble, formal_statement).items():
        out[why] = sorted(set(out.get(why, [])) | set(lines))
    return out


def scan(text: str, preamble: str, formal_statement: str, fp: dict[str, Any] | None) -> list[str]:
    """Why the text is refused (the full scan), in order."""
    return list(scan_lines(text, preamble, formal_statement, fp))


def security_refusals(text: str, preamble: str, formal_statement: str) -> list[str]:
    """The allow-list's reasons only (not braced strings, not the completeness scan)."""
    return [why for why in allow_lines(text, preamble, formal_statement) if why in SECURITY]
