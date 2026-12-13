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
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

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


def sections(plan: str) -> list[tuple[Kind | None, list[str]]]:
    """PLAN.md as (kind, lines) in order; kind is goal, method or None (anything else, the text before the first
    section included)."""
    out: list[tuple[Kind | None, list[str]]] = [(None, [])]
    prev_blank = True
    for ln in plan.splitlines():
        h = _HEAD.match(ln)
        lead = None if h else (_BOLD.match(ln) or _LABEL.match(ln)) if prev_blank else None
        if h:
            out.append((_kind(h.group(2)), [ln]))
        elif lead:
            out.append((_kind(lead.group(1)), [ln]))
        else:
            out[-1][1].append(ln)
        prev_blank = not ln.strip()
    return [s for s in out if any(x.strip() for x in s[1])]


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


def footer(trial: str, scaffold: str, imports: list[Json]) -> str:
    lines = [FOOTER.format(model=MODEL_CREDIT, trial=trial, scaffold=scaffold)]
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
