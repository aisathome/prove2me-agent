# SPDX-License-Identifier: Apache-2.0
"""Reading Lean source text: comments, imports, the statement proper, and a theorem's definition closure.

prove2me stores each theorem's statement with a preamble of imports. Custom definitions live in modules named
`Definitions.Def_<slug>` (fetched from /definitions by name), and a statement that imports `Theorems.*` leans on
another platform theorem. The closure is every definition module reached from the preamble, in dependency order.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .shapes import Definition, Row

MAX_CLOSURE = 4  # the default of `selection.max_closure`: definition modules in a leaf's whole import closure
FETCH_MARGIN = 2  # definition modules a lookup resolves past the limit (4 -> 6), so a closure just over it shows

# Plain `import X` and the module system's forms (`public import X`, `private import X`, `meta import X`,
# `import all X`): a statement written as a Lean `module` file imports its definitions with `public import`.
IMPORT_RE = re.compile(r"^[ \t]*(?:(?:public|private|meta)[ \t]+)*import[ \t]+(?:all[ \t]+)?(\S+)", re.M)
# An opaque constant has no usable definition, and an axiom fails the runners' axiom check whatever the proof does.
OPAQUE_RE = re.compile(
    r"^\s*(?:@\[[^\]]*\]\s*)?(?:noncomputable\s+|private\s+|protected\s+)*(opaque|axiom)\s+(\S+)", re.M
)
MODULE_RE = re.compile(r"^[ \t]*module[ \t]*$", re.M)
DEF_PREFIX = "Definitions.Def_"

_COMMENT_OUT = re.compile(r"/-|--")  # outside a comment: a block comment or a line comment starts
_COMMENT_IN = re.compile(r"/-|-/")  # inside a block comment: one more level, or one less


def strip_comments(s: str) -> str:
    """Lean text without `--` line comments and (nested) `/- -/` block comments, docstrings included."""
    out: list[str] = []
    i, depth, n = 0, 0, len(s)
    while i < n:
        if depth:
            m = _COMMENT_IN.search(s, i)
            if not m:
                break
            depth += 1 if m.group() == "/-" else -1
            i = m.end()
            continue
        m = _COMMENT_OUT.search(s, i)
        if not m:
            out.append(s[i:])
            break
        out.append(s[i : m.start()])
        if m.group() == "/-":
            depth, i = 1, m.end()
        else:
            j = s.find("\n", m.start())
            i = n if j < 0 else j
    return "".join(out)


def imports(text: str) -> list[str]:
    return IMPORT_RE.findall(strip_comments(text))


def def_imports(text: str) -> list[str]:
    """The definition slugs `text` imports directly, in order."""
    return [m[len(DEF_PREFIX) :] for m in imports(text) if m.startswith(DEF_PREFIX)]


def statement_core(formal: str) -> str:
    """The statement proper: no comments, no namespace/section/end/open lines, no `:= by sorry`."""
    t = strip_comments(formal)
    t = re.sub(r"^\s*(namespace|section|end|open)\b.*$", "", t, flags=re.M)
    t = re.sub(r":=\s*(by\s+)?sorry\s*$", "", t.strip())
    return re.sub(r"\s+", " ", t).strip()


def slug(name: str) -> str:
    return name.replace(".", "_")


def is_module_file(preamble: str) -> bool:
    return bool(MODULE_RE.search(strip_comments(preamble or "")))


def fetch_cap(max_closure: int) -> int:
    """The most definition modules a lookup resolves for a closure limit of `max_closure`."""
    return max_closure + FETCH_MARGIN


def closure(row: Row, defs: Mapping[str, Definition | None], *, max_closure: int) -> tuple[list[str], list[str]]:
    """(definition slugs in dependency order, problems) for a theorem row's preamble. `defs` maps slug -> definition
    record ({"definition": text, ...}); a slug missing from it, or mapped to None, is "not resolved". More than
    `max_closure` modules (the selection's `selection.max_closure`) is a problem."""
    order: list[str] = []
    problems: list[str] = []
    seen: set[str] = set()
    texts: dict[str, str] = {}

    def visit(mod: str, stack: tuple[str, ...]) -> None:
        if mod.startswith("Theorems."):
            problems.append(f"imports platform theorem {mod}")
            return
        if not mod.startswith(DEF_PREFIX):
            return
        s = mod[len(DEF_PREFIX) :]
        if s in seen:
            return
        if s in stack:
            problems.append(f"import cycle at {s}")
            return
        d = defs.get(s)
        if d is None:
            problems.append(f"definition {s} not resolved")
            return
        texts[s] = d["definition"]
        for m in imports(texts[s]):
            visit(m, (*stack, s))
        seen.add(s)
        order.append(s)

    for m in imports(row.get("preamble") or ""):
        visit(m, ())
    for s in order:
        body = strip_comments(texts[s])
        if "sorry" in body:
            problems.append(f"definition {s} contains sorry")
        m = OPAQUE_RE.search(body)
        if m:
            problems.append(f"definition {s} declares {m.group(1)} {m.group(2)}")
    if len(order) > max_closure:
        problems.append(f"closure of {len(order)} definition modules (max {max_closure})")
    return order, problems


CLOSURE_FLAG_RE = re.compile(r"closure of (more than )?(\d+) definition modules(?: \(max (\d+)\))?")
UNRESOLVED_FLAG_RE = re.compile(r"definition (\S+) not resolved")


def closure_need(problem: str) -> tuple[int, int | None] | None:
    """(the fewest modules the closure needs, the limit it failed against) for a closure-size problem (either form:
    `closure`'s "closure of N definition modules (max M)" or `closure_out`'s "closure of more than M definition
    modules"), else None."""
    m = CLOSURE_FLAG_RE.fullmatch(problem)
    if m is None:
        return None
    if m[1]:
        return int(m[2]) + 1, int(m[2])
    return int(m[2]), int(m[3]) if m[3] else None


def closure_out(row: Row, defs: Mapping[str, Definition | None], *, max_closure: int) -> str | None:
    """Why the definitions known so far already put a row out, whatever further lookups find: more than `max_closure`
    modules, a definition that was asked for and does not exist (`defs[slug] is None`), a platform-theorem import.
    None while the row may still pass (a definition not asked yet is simply unknown)."""
    known = {k: v for k, v in defs.items() if v}
    order, problems = closure(row, known, max_closure=max_closure)
    if len(order) > max_closure:
        return f"closure of more than {max_closure} definition modules"
    for p in problems:
        if "platform theorem" in p:
            return p
        if "not resolved" in p and p.split()[1] in defs and defs[p.split()[1]] is None:
            return p
    return None


def is_leaf(decompositions: dict[str, Any] | None) -> bool:
    """No accepted reduction: no decomposition carries a submission."""
    return not any(d.get("submission_id") for d in (decompositions or {}).get("decompositions", []))


def namespace(name: str) -> str:
    """The theorem's namespace: its name up to the last dot ("" without one)."""
    return name.rsplit(".", 1)[0] if "." in name else ""


def ns_query(ns: str) -> str:
    """The search words prove2me's siblings query uses for a namespace: its first 8 words."""
    return " ".join([w for w in re.split(r"[._]", ns) if w][:8])


_SPLIT_RE = re.compile(r"__p2m_([0-9a-f]{8})_([0-9a-f]{4})_([0-9a-f]{4})_([0-9a-f]{4})_([0-9a-f]{12})")


def split_parent_id(name: str) -> str | None:
    """The parent theorem id a split theorem's name encodes (`..__p2m_<uuid with underscores>`), or None."""
    m = _SPLIT_RE.search(name or "")
    return "-".join(m.groups()) if m else None
