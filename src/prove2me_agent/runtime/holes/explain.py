# SPDX-License-Identifier: Apache-2.0
"""The submission's explanation (`explanation.md`), written beside a proof of the leaf by the task that proved it (the
assembly, or an outline or in-place task), never by hand. It is made of three things only:

1. the Goal and Method sections of the model's PLAN.md, verbatim (a section is a Markdown heading, a paragraph that
   opens with a bold lead such as `**Goal.**`, or a `Target:`-style label), less the sentences (or `;` clauses) that
   speak to our prompt rather than to the mathematics: budgets and line limits, holes and `sorry`, the check, later
   rounds (DROP);
2. the names of the outline's lemmas;
3. a fixed footer: the model, the trial and the scaffold, and each Formalpedia import of the solution credited
   ("Uses `<name>` by <author>", from the leaf's `fp`; prove2me's rule, which the submit task checks).

A disproof's (the leaf disproved: prove2me's `proof_type=disprove`) is made of the model's reason only, never the
proof plan's Goal and Method (a plan to prove the statement): a fixed line that says the statement as formalised is
false and the file proves its negation; what the model wrote about why (`disproof_reason`: its NOTES.md's
`FALSE:` and `COUNTEREXAMPLE:` lines, else a NOTES.md section about the counterexample, else the whole NOTES.md, where
the prompt asks the model to say why, else the disproof file's own comments at and after its declaration), cleaned as
the plan is; and the footer, "Disproof by". No reason written, no explanation: the disproof is not submitted.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from prove2me_agent.runtime import lean_text as LT
from prove2me_agent.runtime.check import outline as O
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import text as H

Json = dict[str, Any]
Kind = Literal["goal", "method"]

FILE = "explanation.md"
MODEL_CREDIT = "Qwen3.8 27B via opencode on a volunteer GPU"
GOAL = ("goal", "target", "statement", "claim")
METHOD = ("method", "approach", "strategy", "idea", "argument", "sketch")
LEMMAS_TEXT = "Lemmas, each proved in Lean: {names}."
FOOTER = "Proof by {model}, in AIs@home's prove2me trial {trial} (scaffold {scaffold})."
DISPROOF_FOOTER = "Disproof by {model}, in AIs@home's prove2me trial {trial} (scaffold {scaffold})."
DISPROOF_LEAD = (
    "The statement as formalised in Lean is false: `solution` proves its negation (all of the statement's binders "
    "under one `∀`, negated). It disproves the Lean statement as written."
)
REASON_WORDS = ("counterexample", "counter", "disproof", "disproved", "false", "negation", "why", "witness")
REASON_MIN = 10  # characters of a reason: less is no reason
REASON_MAX = 3000  # characters of the reason the explanation keeps (cut at a paragraph's end)
CREDIT = "Uses `{name}` by {author}."
CREDIT_NO_AUTHOR = "Uses `{name}`."

# prompt-specific, not mathematics: what our prompt, check and scaffold asked for or said
DROP = re.compile(
    r"previously failed|failed step|\b(?:earlier|previous|last|first) (?:outline|attempt|plan|try|task)\b"
    r"|\bbudget\b|≤\s*\d+\s*lines?\b|\bat most \d+ lines?\b|\b\d+\s*lines?\b"
    r"|p2m-check|\bthis task\b|\blater (?:round|task)s?\b|\bnext round\b|\bfix round\b|\b(?:our|the) check\b"
    r"|\bthe gate\b|\bpre-?pass\b|\bholes?\b|\bsorry\b|\boutline\b|\bsimple tactics\b|\bsmaller than the theorem\b",
    re.I,
)
_HEAD = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_BOLD = re.compile(r"^\*\*(.+?)\*\*")
_LABEL = re.compile(r"^([A-Z][A-Za-z ]{1,30}):\s")
_ITEM = re.compile(r"^(\s*(?:\d+[.)]|[-*+])\s+)")
_CODE = re.compile(r"`[^`\n]*`|\$\$.*?\$\$|\$[^$\n]*\$", re.S)
_SPLIT = re.compile(r"(?<=[.!?])\)?\s+(?=[A-Z(*`$\[])")
_END = re.compile(r"[.!?]\)?\s*$")


def _kind(name: str) -> Kind | None:
    w = re.sub(r"[^a-z ]", " ", name.lower()).split()
    if not w:
        return None
    if w[0] in GOAL:
        return "goal"
    return "method" if w[0] in METHOD else None


def titled(text: str) -> list[tuple[str | None, list[str]]]:
    """A note as (title, lines) in order: a section's title is its heading's or bold lead's or label's text; None for
    the text before the first section. Sections with nothing in them are left out."""
    out: list[tuple[str | None, list[str]]] = [(None, [])]
    prev_blank = True
    for ln in text.splitlines():
        h = _HEAD.match(ln)
        lead = None if h else (_BOLD.match(ln) or _LABEL.match(ln)) if prev_blank else None
        if h:
            out.append((h.group(2), [ln]))
        elif lead:
            out.append((lead.group(1), [ln]))
        else:
            out[-1][1].append(ln)
        prev_blank = not ln.strip()
    return [s for s in out if any(x.strip() for x in s[1])]


def sections(plan: str) -> list[tuple[Kind | None, list[str]]]:
    """PLAN.md as (kind, lines) in order; kind is goal, method or None (anything else, the text before the first
    section included)."""
    return [(None if t is None else _kind(t), ls) for t, ls in titled(plan)]


def _blocks(lines: list[str]) -> list[list[str]]:
    """Paragraphs and list items (a list item's indented lines with it), blank lines as blocks of their own."""
    out: list[list[str]] = []
    for ln in lines:
        if not ln.strip() or _ITEM.match(ln) or not out or not out[-1][0].strip():
            out.append([ln])
        else:
            out[-1].append(ln)
    return out


def _mask(text: str) -> str:
    return _CODE.sub(lambda m: "x" * len(m.group(0)), text)


def _sentences(text: str) -> list[str]:
    """`text` split into sentences, never inside a code span or math."""
    cuts = [0, *(m.end() for m in _SPLIT.finditer(_mask(text))), len(text)]
    return [text[a:b] for a, b in itertools.pairwise(cuts) if text[a:b].strip()]


def _clean(sentence: str) -> str | None:
    """The sentence without its prompt-specific `;` clauses, its end punctuation kept; None when nothing is left."""
    mask = _mask(sentence)
    if not DROP.search(mask):
        return sentence
    cuts = [0, *(m.end() for m in re.finditer(r";\s+", mask)), len(sentence)]
    parts = [(sentence[a:b], mask[a:b]) for a, b in itertools.pairwise(cuts)]
    keep = [p for p, m in parts if not DROP.search(m)]
    if not keep:
        return None
    end = _END.search(sentence.rstrip())
    text = re.sub(r";\s*$", "", "".join(keep).rstrip())
    if end and not _END.search(text):
        text = text.rstrip() + end.group(0).strip()
    return text + (" " if sentence.endswith((" ", "\n")) else "")


def _strip_lead(s: str) -> str:
    """What a sentence says beyond a bold lead (`**Goal.**`) alone."""
    return _BOLD.sub("", s.strip()).strip()


def clean_lines(lines: list[str]) -> list[str]:
    """A section's lines with the prompt-specific sentences dropped; a block that loses nothing stays as it was."""
    out: list[str] = []
    for b in _blocks(lines):
        if not b[0].strip():
            out += b
            continue
        m = _ITEM.match(b[0])
        lead = re.match(r"^\s*", b[0])
        prefix = m.group(1) if m else (lead.group(0) if lead else "")
        body = " ".join([b[0][len(prefix) :].strip()] + [x.strip() for x in b[1:]])
        sents = _sentences(body)
        kept = [c for c in (_clean(s) for s in sents) if c]
        if kept == sents:
            out += b
        elif any(_strip_lead(c) for c in kept):
            out.append(prefix + " ".join(c.strip() for c in kept))
    while out and not out[-1].strip():
        out.pop()
    return out


def plan_text(plan: str | None) -> str:
    """The Goal and Method sections of PLAN.md, cleaned, in their order; "" without a plan or such sections."""
    if not plan:
        return ""
    keep: list[str] = []
    for kind, lines in sections(plan):
        if kind is not None:
            cl = clean_lines(lines)
            if cl:
                keep.append("\n".join(cl).strip("\n"))
    return "\n\n".join(keep)


def lemma_names(outline: str | None) -> list[str]:
    """The outline's lemmas (its theorems other than `solution`), in order."""
    if not outline:
        return []
    return list(dict.fromkeys(d.name for d in O.decls(outline) if d.kind == "theorem" and not d.main and d.name))


def imports_of(text: str, fp: Mapping[str, Any] | None) -> list[Json]:
    """The solution's Formalpedia imports (`import Theorems.*`, read with its comments blanked, as the submit step
    reads them) with their records from `fp` (name, author)."""
    mods = [m for m in dict.fromkeys(H.imports_of(text or "")) if m.startswith("Theorems.")]
    by = {str(ST.obj(i).get("module")): ST.obj(i) for i in ST.items(ST.obj(fp).get("imports"))}
    return [by[m] for m in mods if m in by]


def footer(trial: str, scaffold: str, imports: list[Json], disproof: bool = False) -> str:
    lines = [(DISPROOF_FOOTER if disproof else FOOTER).format(model=MODEL_CREDIT, trial=trial, scaffold=scaffold)]
    for i in imports:
        lines.append((CREDIT if i.get("author") else CREDIT_NO_AUTHOR).format(name=i["name"], author=i.get("author")))
    return "\n\n".join(lines)


def explanation(
    plan: str | None, outline: str | None, text: str, fp: Mapping[str, Any] | None, trial: str, scaffold: str
) -> str:
    """explanation.md's text: the plan's Goal and Method, the outline's lemmas, the footer."""
    parts: list[str] = []
    pt = plan_text(plan)
    if pt:
        parts.append(pt)
    names = lemma_names(outline)
    if names:
        parts.append(LEMMAS_TEXT.format(names=", ".join(f"`{n}`" for n in names)))
    parts.append("---\n\n" + footer(trial, scaffold, imports_of(text, fp)))
    return "\n\n".join(parts) + "\n"


# ----------------------------------------------------------------------------- a disproof's reason

_CLAIM_LINE = re.compile(r"^\s*(?:[-*+]\s+)?(?:\*\*)?(FALSE|COUNTEREXAMPLE)(?:\*\*)?\s*:(?:\*\*)?\s*(.*?)\s*$")
_NEG_DECL = re.compile(r"\btheorem\s+(?:_root_\.)?solution_neg\b")
_COMMENT_MARKS = re.compile(r"^/--?|-/$|^--")


def _enough(text: str) -> bool:
    return len(re.sub(r"\W", "", text)) >= REASON_MIN


def _capped(text: str) -> str:
    """At most REASON_MAX characters, cut at the end of a paragraph (else of a line) inside it."""
    if len(text) <= REASON_MAX:
        return text
    head = text[:REASON_MAX]
    cut = max(head.rfind("\n\n"), head.rfind("\n"))
    return (head[:cut] if cut > REASON_MAX // 2 else head).rstrip()


def _cleaned(lines: list[str]) -> str:
    return "\n".join(clean_lines(lines)).strip("\n")


def _structured(notes: str) -> str:
    """NOTES.md's `FALSE: <why>` and `COUNTEREXAMPLE: <values>` lines (the first of each), as written."""
    got: dict[str, str] = {}
    for ln in notes.splitlines():
        m = _CLAIM_LINE.match(ln)
        if m and re.search(r"\w", m.group(2)):  # a counterexample may be short (`n = 0`)
            got.setdefault(m.group(1), m.group(2))
    parts = [
        f"{'Why' if k == 'FALSE' else 'Counterexample'}: {got[k]}" for k in ("FALSE", "COUNTEREXAMPLE") if k in got
    ]
    return "\n\n".join(parts)


def _reason_sections(notes: str) -> str:
    """NOTES.md's sections whose title speaks of the counterexample or why the statement is false, cleaned."""
    keep: list[str] = []
    for t, ls in titled(notes):
        words = re.sub(r"[^a-z ]", " ", (t or "").lower()).split()
        if any(w.startswith(r) for w in words for r in REASON_WORDS):
            cl = _cleaned(ls)
            if _enough(cl):
                keep.append(cl)
    return "\n\n".join(keep)


def neg_comments(neg: str) -> str:
    """The disproof file's comments the model wrote: those at and after its `solution_neg` declaration (the comment
    just above it included; the statement's preamble before it is the platform's), without their comment marks."""
    mask = LT.code_mask(neg, literals=True)
    m = _NEG_DECL.search(mask)
    if m is None:
        return ""
    code_before = mask[: m.start()].rstrip()
    start = len(code_before)
    out: list[str] = []
    for a, b in LT.comments(neg):
        if a < start:
            continue
        body = _COMMENT_MARKS.sub("", neg[a:b].strip()).strip()
        if body:
            out.append(body)
    return _cleaned("\n".join(out).splitlines())


def disproof_reason(notes: str | None, neg: str) -> str | None:
    """What the model wrote about why the statement is false (the module's docstring), capped; None when it wrote
    nothing that says it."""
    n = notes or ""
    for got in (_structured(n), _reason_sections(n), _cleaned(n.splitlines()), neg_comments(neg)):
        if _enough(got):
            return _capped(got)
    return None


def disproof_explanation(reason: str, text: str, fp: Mapping[str, Any] | None, trial: str, scaffold: str) -> str:
    """A disproof's explanation.md: the fixed opening line, the model's reason, the footer."""
    return "\n\n".join([DISPROOF_LEAD, reason, "---\n\n" + footer(trial, scaffold, imports_of(text, fp), True)]) + "\n"


def write_disproof(
    out: Path, notes: str | None, text: str, fp: Mapping[str, Any] | None, trial: str, scaffold: str
) -> Path | None:
    """explanation.md beside a disproof, or None (and no explanation.md) when the model gave no reason."""
    out.mkdir(parents=True, exist_ok=True)
    f = out / FILE
    reason = disproof_reason(notes, text)
    if reason is None:
        f.unlink(missing_ok=True)
        return None
    f.write_text(disproof_explanation(reason, text, fp, trial, scaffold))
    return f


def write(
    out: Path,
    plan: str | None,
    outline: str | None,
    text: str,
    fp: Mapping[str, Any] | None,
    trial: str,
    scaffold: str,
) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    f = out / FILE
    f.write_text(explanation(plan, outline, text, fp, trial, scaffold))
    return f
