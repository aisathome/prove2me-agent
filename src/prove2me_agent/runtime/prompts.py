# SPDX-License-Identifier: Apache-2.0
"""Every message a proving session sends the model, rendered from templates (`templates.py`, `data/prompts/`).

- `first_prompt`: the task's first message, by role (outline, hole, in-place).
- `fix_message`: the message that starts a fix round, from our check of the round before.
- `first_edit`, `resume`, `loop`, `progress_nudge`, `outline_first_edit`, `plan_nudge`, `drop_switch`, `reread`,
  `write_again`, `churn`, `go_on`: the nudges and notes a session sends between rounds.

Each returns a `Message` with the template id the scaffold names for its kind. The inputs are the leaf as prepared
for its task (`Leaf`) and the round's check (`FixInput`); nothing else reaches a message. RULES.md (part "Runtime",
"What the model is told") says why each section is there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, assert_never, cast, get_args

from prove2me_agent.runtime import lean_text
from prove2me_agent.runtime.scaffold import Scaffold
from prove2me_agent.runtime.templates import MessageKind, Texts, fields, fill

Role = Literal["outline", "hole", "rest"]
ROLES: tuple[Role, ...] = get_args(Role)
Interruption = Literal["machine_stop", "gateway_error"]
# The outcomes of a round that get a fix round (any other outcome ends the task or is not the model's).
Fixable = Literal[
    "compile_error",
    "refused",
    "no_solution",
    "not_theorem",
    "axioms",
    "type_mismatch",
    "timeout",
    "degenerate_outline",
    "inline_proof",
]

# The harness sends the resume text after an interruption and swaps this phrase for the gateway's after a model-gateway
# error (aisathome_harness.loop.Prompts.resume_after); the resume template must contain it exactly once.
MACHINE_STOP = "by a machine stop"
GATEWAY_ERROR = "by a model-gateway error"

PROMPT_NL_MAX = 3000  # characters of the informal statement in the first prompt
FAILED_SHOWN = 12  # failed steps listed in an outline's prompt
CLAIM_MAX = 1000  # characters of a claimed-false step's claim and counterexample
RESTATE_MAX = 1000  # characters of the reason a step must change its statement
PRECHECK_WHY = "precheck_"  # v23: a failed step's `why` when the pre-check flagged it: precheck_<verdict>
SPLIT_WHY = "split"  # v23: a failed step's `why` when the second try's arm A cuts it
OFFERED_MAX = 7000  # characters of the "what earlier outlines found" section
OFFERED_SIG_FALSE, OFFERED_SIG_NOTES, OFFERED_EVIDENCE, OFFERED_SAID = 400, 300, 500, 500
REJECTED_ROWS, REJECTED_ROW_MAX = 8, 1200  # earlier refusals listed, and characters of each
RESTART_NOTES_MAX = 1500  # characters of an overflowed session's notes
ASM_ERRORS_MAX = 6000  # characters of Lean's errors in an assembly repair's prompt
DEFS_SHOWN = 8  # inline definition names listed
FIX_LINE_MAX = 200  # characters of a goal line in a fix message
FIX_ERRORS_WITH_GOALS = 15  # error lines kept beside the goals
FIX_REFUSED_LINES, FIX_UNREACHED_LINES, FIX_PROGRESS_LINES = 8, 12, 20

_PROMPT = "prompt/"  # the first prompt's parts
_FIX = "fix/"  # the fix message's parts
_DEF_NAME = re.compile(
    r"(?m)^\s*(?:@\[[^\]]*\]\s*)?(?:private\s+|protected\s+)?(?:noncomputable\s+)?(?:def|abbrev)\s+([^\s(:{\[]+)"
)
_KERNEL = re.compile(
    r"is not a safe definition|is not a theorem or a definition|is declared already|"
    r"resolves outside the trusted modules|^the proof imports |^the proof is a `module` file"
)
_FILE_PREFIX = re.compile(r"^Solutions/(?:Sol|Neg)_[^:]+\.lean: ")
_UNSAFE_REC = re.compile(r"`([^`\s]+)\._unsafe_rec`")


@dataclass(frozen=True, kw_only=True)
class Message:
    """One message to the model: its kind, the id its scaffold gives that kind (`messages`), and its text."""

    kind: MessageKind
    template: str
    text: str


# ----------------------------------------------------------------------------- the leaf as a prompt reads it


@dataclass(frozen=True, kw_only=True)
class Statement:
    """The prove2me statement a task works on (for a hole task, the step's own statement)."""

    slug: str
    title: str
    preamble: str
    formal_statement: str
    natural_language: str
    closure: tuple[str, ...]  # the definition modules it imports (Definitions/Def_<name>.lean)


@dataclass(frozen=True, kw_only=True)
class FailedStep:
    """A step of an earlier outline that was not proved, and what is known about it."""

    index: int  # 0-based
    sig: str | None  # its statement as a lemma signature (None for an in-place step)
    why: str | None  # the ledger's status: "false", "refused", "claimed_false", "restate", ...
    said: str | None  # the head of its task's report, or the assembly repair's reason
    claim: str | None  # a claimed-false step's claim
    counterexample: str | None
    disproof: str | None  # an accepted disproof's Lean text


@dataclass(frozen=True, kw_only=True)
class Refusal:
    """One earlier outline try's refusal."""

    gen: int | None
    round: int | None
    outcome: str | None
    text: str | None


@dataclass(frozen=True, kw_only=True)
class Repair:
    """An outline that repairs the earlier one: which of its steps blocked it."""

    from_task: str | None
    from_gen: int | None
    holes: tuple[int, ...]  # the blocking steps' indices
    false: tuple[int, ...]  # those shown false


@dataclass(frozen=True, kw_only=True)
class OfferedProved:
    where: str
    sig: str


@dataclass(frozen=True, kw_only=True)
class OfferedFalse:
    where: str
    sig: str
    counterexample: str | None
    disproof: str | None


@dataclass(frozen=True, kw_only=True)
class OfferedNote:
    where: str
    sig: str
    said: str


@dataclass(frozen=True, kw_only=True)
class Offered:
    """What the leaf's earlier outlines found: offered to a new outline, never required."""

    proved: tuple[OfferedProved, ...]
    false: tuple[OfferedFalse, ...]
    notes: tuple[OfferedNote, ...]


@dataclass(frozen=True, kw_only=True)
class EarlierReason:
    """One answer of our check to an earlier trial's outline task, in the words the task's record kept."""

    round: int | None  # None: the answer at the task's end
    outcome: str | None
    text: str


@dataclass(frozen=True, kw_only=True)
class EarlierOutline:
    """v27 (`earlier_outlines`): what one outline task of an earlier trial recorded."""

    trial: str
    gen: int
    accepted: bool
    outcome: str | None  # how the task ended
    reasons: tuple[EarlierReason, ...]  # oldest first; none for an accepted outline
    not_written: bool  # its file was still the seeded statement at its end
    time_cap: bool  # it reached its time cap
    notes: str | None  # its NOTES.md's beginning


@dataclass(frozen=True, kw_only=True)
class Restart:
    """An earlier session of the task that ran out of context: where it stopped and its notes."""

    steps: int | None
    notes: str | None


@dataclass(frozen=True, kw_only=True)
class Continued:
    """v23, the second try's arm B: the step's earlier try did not finish; the task starts from its last file."""

    notes: str | None  # that try's NOTES.md


@dataclass(frozen=True, kw_only=True)
class OutlineTask:
    role: Literal["outline"]
    min_holes: int
    failed: tuple[FailedStep, ...]
    rejected: str | None  # why the outline before this one was refused (when there is no history)
    rejected_history: tuple[Refusal, ...]
    repair: Repair | None
    seeded_from_outline: bool  # the solution file starts as the outline being repaired
    offered: Offered | None
    carry: bool  # the offered results include earlier trials'
    earlier: tuple[EarlierOutline, ...]  # v27: the earlier trials' outline tasks, newest first (optional in JSON)


@dataclass(frozen=True, kw_only=True)
class HoleTask:
    role: Literal["hole"]
    parent_theorem: str
    index: int  # 0-based step of the outline
    of: int  # the outline's steps
    sig: str
    levels: tuple[str, ...]  # universe variables of the statement
    arith: bool  # div/mod/pow with a variable exponent (holes: the pre-pass's arithmetic class)
    extra_defs: dict[str, str]  # the outline's own definition modules: name -> Lean text
    disproof_try: bool  # this task is the short disproof attempt after a refused try
    claim_exit: bool  # a claim that the step is false ends the task (not after an earlier claim)
    restart: Restart | None
    continued: Continued | None  # v23: the second try's arm B (an optional key in the JSON form)


@dataclass(frozen=True, kw_only=True)
class AsmRepairInput:
    errors: str  # Lean's errors from our check of the assembled file
    from_rest: bool  # the file is the in-place task's last one, not the assembly's


@dataclass(frozen=True, kw_only=True)
class RestTask:
    role: Literal["rest"]
    lines: tuple[int, ...]  # the lines of the `sorry`s this task closes
    asm_repair: AsmRepairInput | None
    restart: Restart | None


@dataclass(frozen=True, kw_only=True)
class Leaf:
    """The leaf as prepared for one task: everything its first prompt says."""

    statement: Statement
    seeded: bool  # the solution file starts as the statement proved by `sorry`
    formalpedia: str | None  # the proved results the task may import (their prompt section), None if none
    task: OutlineTask | HoleTask | RestTask

    @property
    def role(self) -> Role:
        return self.task.role


def solution_path(slug: str) -> str:
    return f"Solutions/Sol_{slug}.lean"


def disproof_path(slug: str) -> str:
    return f"Solutions/Neg_{slug}.lean"


def _plural(n: int) -> str:
    return "s" if n != 1 else ""


def _lines(xs: tuple[int, ...] | list[int]) -> str:
    return ", ".join(map(str, xs))


def _message(sc: Scaffold, kind: MessageKind, body: str) -> Message:
    try:
        template = sc.messages[kind]
    except KeyError:
        raise ValueError(f"scaffold {sc.scaffold} declares no message {kind} (it never sends one)") from None
    return Message(kind=kind, template=template, text=body)


# ----------------------------------------------------------------------------- the first prompt


def _step_items(tx: Texts, steps: list[tuple[int, str, str]]) -> str:
    return "\n".join(tx.render(_PROMPT + "step-item", n=n, why=why, sig=sig) for n, why, sig in steps)


def _false_steps(tx: Texts, failed: tuple[FailedStep, ...]) -> str:
    out: list[str] = []
    for f in failed:
        if f.why != "false" or not (f.counterexample or f.disproof):
            continue
        out.append(tx.render(_PROMPT + "false-step", n=f.index + 1))
        if f.counterexample:
            out.append(tx.render(_PROMPT + "false-step-counterexample", counterexample=f.counterexample.strip()))
        if f.disproof:
            out.append(tx.render(_PROMPT + "false-step-disproof", disproof=f.disproof.strip()))
    return "".join(out)


def _refused_steps(tx: Texts, failed: tuple[FailedStep, ...]) -> str:
    out: list[str] = []
    for f in failed:
        if f.why != "refused":
            continue
        out.append(tx.render(_PROMPT + "refused-step", n=f.index + 1))
        if f.said:
            out.append(tx.render(_PROMPT + "refused-step-report", said=f.said.strip()))
    return "".join(out)


def _claimed_steps(tx: Texts, failed: tuple[FailedStep, ...]) -> str:
    return "".join(
        tx.render(
            _PROMPT + "claimed-step",
            n=f.index + 1,
            claim=(f.claim or "").strip()[:CLAIM_MAX],
            cex=(f.counterexample or "").strip()[:CLAIM_MAX],
        )
        for f in failed
        if f.why == "claimed_false"
    )


def _failed_section(tx: Texts, failed: tuple[FailedStep, ...]) -> str:
    items = _step_items(tx, [(f.index + 1, f.why or "failed", f.sig or "") for f in failed[:FAILED_SHOWN]])
    return tx.render(_PROMPT + "failed-steps", steps=items)


def _repair_section(tx: Texts, t: OutlineTask, rep: Repair, sol: str) -> str:
    holes = set(rep.holes)
    failed = tuple(f for f in t.failed if f.index in holes)
    lemmas = [f for f in failed if f.sig]

    def why(f: FailedStep) -> str:
        if f.why == "claimed_false":
            return "claimed false"
        if f.index in rep.false:
            return "false"
        return f.why or "failed"

    steps = _step_items(tx, [(f.index + 1, why(f), f.sig or "") for f in lemmas[:FAILED_SHOWN]]) or tx.render(
        _PROMPT + "repair-no-lemma"
    )
    out = tx.render(
        _PROMPT + "repair",
        sol=sol,
        from_task=rep.from_task or f"outline {rep.from_gen}",
        steps=steps,
    )
    if len(lemmas) < len(failed):
        out += tx.render(_PROMPT + "repair-in-place")
    out += _false_steps(tx, failed) + _refused_steps(tx, failed) + _claimed_steps(tx, failed)
    restate = "".join(
        tx.render(_PROMPT + "restate-step", n=f.index + 1, said=(f.said or "(no reason given)").strip()[:RESTATE_MAX])
        for f in t.failed
        if f.why == "restate" and f.index in holes
    )
    return out + restate + _v23_steps(tx, t.failed, holes)


def _v23_steps(tx: Texts, failed: tuple[FailedStep, ...], holes: set[int]) -> str:
    """v23: the steps the pre-check flagged (`precheck_patch`, why `precheck_<verdict>`) and the step the second try's
    arm A cuts into smaller lemmas (why `split`), each with what is known about it."""
    out: list[str] = []
    for f in failed:
        if f.index not in holes or not f.why:
            continue
        if f.why.startswith(PRECHECK_WHY):
            verdict = f.why[len(PRECHECK_WHY) :]
            why = (f.said or "(no reason given)").strip()[:RESTATE_MAX]
            out.append(tx.render(_PROMPT + "precheck-step", n=f.index + 1, verdict=verdict, why=why))
        elif f.why == SPLIT_WHY:
            notes = (f.said or "(no notes)").strip()[:RESTART_NOTES_MAX]
            out.append(tx.render(_PROMPT + "split-step", n=f.index + 1, notes=notes))
    return "".join(out)


def _offered_section(tx: Texts, off: Offered | None, carry: bool) -> str:
    if off is None or not (off.proved or off.false or off.notes):
        return ""
    out = tx.render(_PROMPT + "offered-head", carry=tx.render(_PROMPT + "offered-carry") if carry else "")
    if off.proved:
        items = "\n".join(tx.render(_PROMPT + "offered-proved-item", where=x.where, sig=x.sig) for x in off.proved)
        out += tx.render(_PROMPT + "offered-proved", items=items)
    if off.false:
        rows: list[str] = []
        for x in off.false:
            ev = x.counterexample or x.disproof or ""
            row = tx.render(_PROMPT + "offered-false-item", where=x.where, sig=x.sig[:OFFERED_SIG_FALSE])
            if ev:
                row += tx.render(_PROMPT + "offered-false-evidence", evidence=ev.strip()[:OFFERED_EVIDENCE])
            rows.append(row)
        out += tx.render(_PROMPT + "offered-false", items="\n".join(rows))
    if off.notes:
        items = "\n".join(
            tx.render(
                _PROMPT + "offered-notes-item",
                where=x.where,
                sig=x.sig[:OFFERED_SIG_NOTES],
                said=x.said.strip()[:OFFERED_SAID].replace("\n", "\n  "),
            )
            for x in off.notes
        )
        out += tx.render(_PROMPT + "offered-notes", items=items)
    if len(out) <= OFFERED_MAX:
        return out
    return out[:OFFERED_MAX].rsplit("\n", 1)[0] + tx.render(_PROMPT + "offered-cut")


def _rejected_history(tx: Texts, rows: tuple[Refusal, ...]) -> str:
    out: list[str] = []
    for r in rows[-REJECTED_ROWS:]:
        where = f"outline {r.gen or '?'}" + (f", round {r.round}" if r.round else "")
        out.append(
            tx.render(
                _PROMPT + "rejected-row",
                where=where,
                outcome=r.outcome or "refused",
                text=(r.text or "").strip()[:REJECTED_ROW_MAX],
            )
        )
    return tx.render(_PROMPT + "rejected-history", rows="\n".join(out)) if out else ""


def _earlier_item(tx: Texts, x: EarlierOutline) -> str:
    """One earlier outline task: its heading, then what its record kept, each as a list item (a text of several
    lines indented under its item, as the carried step notes are)."""
    if x.accepted:
        out = tx.render(_PROMPT + "earlier-outline-accepted", trial=x.trial, gen=x.gen)
    else:
        out = tx.render(_PROMPT + "earlier-outline-refused", trial=x.trial, gen=x.gen, outcome=x.outcome or "refused")
    rows: list[str] = []
    if x.not_written:
        rows.append(tx.render(_PROMPT + "earlier-outline-not-written"))
    if x.time_cap:
        rows.append(tx.render(_PROMPT + "earlier-outline-time-cap"))
    for r in x.reasons:
        rows.append(
            tx.render(
                _PROMPT + "rejected-row",
                where="Our check, " + (f"round {r.round}" if r.round else "at its end"),
                outcome=r.outcome or "refused",
                text=r.text.strip().replace("\n", "\n  "),
            )
        )
    if x.notes and x.notes.strip():
        rows.append(tx.render(_PROMPT + "earlier-outline-notes", notes=x.notes.strip().replace("\n", "\n  ")))
    return out + "\n".join(rows) + ("\n" if rows else "")


def _earlier_section(sc: Scaffold, earlier: tuple[EarlierOutline, ...]) -> str:
    """v27 (`earlier_outlines`): what the earlier trials' outline tasks recorded, newest first. The section holds at
    most `chars` characters: a task that no longer fits is left out with every older one (never cut inside). "" for
    a scaffold without the section and when no task fits."""
    cfg, tx = sc.earlier_outlines, sc.texts
    if cfg is None or not earlier:
        return ""
    room = cfg.chars - len(tx.render(_PROMPT + "earlier-outlines", items=""))
    items: list[str] = []
    for x in earlier[: cfg.tasks]:
        item = _earlier_item(tx, x)
        if len(item) > room:
            break
        items.append(item)
        room -= len(item)
    return tx.render(_PROMPT + "earlier-outlines", items="".join(items).rstrip("\n")) if items else ""


def outline_defs_used(t: HoleTask) -> list[str]:
    """The names the outline's own definition modules define (`def`/`abbrev`) that the step's statement uses."""
    names: list[str] = []
    for body in t.extra_defs.values():
        for n in _DEF_NAME.findall(body):
            short = re.escape(n.split(".")[-1])
            if re.search(rf"(?<![\w'.]){short}(?![\w'])", t.sig) and n not in names:
                names.append(n)
    return names


def _work_sections(tx: Texts, sol: str, restart: Restart | None, continued: Continued | None = None) -> str:
    out = tx.render(_PROMPT + "work-loop", sol=sol)
    if continued is not None:  # v23: the second try's arm B
        notes = (
            tx.render(_PROMPT + "continue-notes", notes=continued.notes.strip()[:RESTART_NOTES_MAX])
            if continued.notes
            else ""
        )
        out += tx.render(_PROMPT + "continue", sol=sol, notes=notes)
    if restart is not None:
        notes = (
            tx.render(_PROMPT + "restart-notes", notes=restart.notes.strip()[:RESTART_NOTES_MAX])
            if restart.notes
            else ""
        )
        out += tx.render(_PROMPT + "restart", steps=restart.steps or "?", sol=sol, notes=notes)
    return out


def _defs_shown(names: list[str]) -> str:
    return ", ".join(f"`{n}`" for n in names[:DEFS_SHOWN]) + (", ..." if len(names) > DEFS_SHOWN else "")


def _import_hint(tx: Texts, preamble: str, *, in_file: bool) -> str:
    names = lean_text.inline_definitions(preamble)
    if not names:
        return tx.render(_PROMPT + "import-hint")
    where = tx.render(_PROMPT + ("defs-here" if in_file else "defs-copy"), names=_defs_shown(names))
    return tx.render(_PROMPT + "import-hint-inline", where=where, first=f"`{names[0]}`")


def _outline_parts(sc: Scaffold, leaf: Leaf, t: OutlineTask, sol: str) -> tuple[str, str]:
    """(items 2-3 of "How to work", the sections after "If the statement is false") of an outline task."""
    o, tx = sc.outline, sc.texts
    few = (
        tx.render(_PROMPT + "outline-few-one")
        if t.min_holes == 1
        else tx.render(_PROMPT + "outline-few", min_holes=t.min_holes)
    )
    how = tx.render(
        _PROMPT + "outline-how",
        plan_step=o.plan_step,
        sol=sol,
        k=o.main_max_lines,
        h=o.helper_max_lines,
        m=o.max_lines,
        mh=o.max_holes,
        few=few,
    )
    how += tx.render(_PROMPT + "outline-glue") + tx.render(_PROMPT + "riskiest")
    extra = ""
    if t.repair is not None:
        extra = _repair_section(tx, t, t.repair, sol)
    elif t.failed:
        failed = t.failed
        extra = _failed_section(tx, failed) + _false_steps(tx, failed) + _refused_steps(tx, failed)
        extra += _claimed_steps(tx, failed)
    extra += _offered_section(tx, t.offered, t.carry)
    extra += _earlier_section(sc, t.earlier)
    if t.rejected_history:
        extra += _rejected_history(tx, t.rejected_history)
    elif t.rejected:
        extra += tx.render(_PROMPT + "rejected-once", text=t.rejected.strip())
    extra += tx.render(_PROMPT + "outline-traps") + tx.render(_PROMPT + "outline-defs")
    return how, extra


def _hole_extra(sc: Scaffold, t: HoleTask, sol: str, neg: str, steps: int) -> str:
    tx = sc.texts
    out = tx.render(_PROMPT + "hole-step", parent=t.parent_theorem, n=t.index + 1, of=t.of)
    if t.arith:
        out += tx.render(_PROMPT + "arith-hints")
    if t.disproof_try:
        out += tx.render(_PROMPT + "disproof-try", neg=neg, steps=steps)
    out += tx.render(_PROMPT + "lean-traps") + tx.render(_PROMPT + "lean-traps-more")
    names = outline_defs_used(t)
    if names:
        one = len(names) == 1
        out += tx.render(
            _PROMPT + "def-flag",
            names=", ".join(f"`{n}`" for n in names),
            verb="is" if one else "are",
            pron="it" if one else "they",
            s="s" if one else "",
        )
    if t.claim_exit:
        out += tx.render(
            _PROMPT + "false-exit", neg=neg, steps=sc.false_exit.steps, **budget_fields(sc, sc.false_exit.minutes)
        )
        out += tx.render(_PROMPT + "false-exit-hedge")
    else:
        out += tx.render(_PROMPT + "false-stop", neg=neg, after=tx.render(_PROMPT + "false-stop-after-hole"))
    if t.levels:
        out += tx.render(_PROMPT + "ulift-hint", u=t.levels[0])
    return out + _work_sections(tx, sol, t.restart, t.continued)


def _rest_extra(tx: Texts, t: RestTask, sol: str, neg: str) -> str:
    if t.asm_repair is not None:
        errs = t.asm_repair.errors.strip() or tx.render(_PROMPT + "asm-repair-no-errors")
        if len(errs) > ASM_ERRORS_MAX:
            errs = errs[:ASM_ERRORS_MAX].rsplit("\n", 1)[0] + tx.render(_PROMPT + "asm-repair-cut")
        rest = tx.render(_PROMPT + "asm-repair-rest") if t.asm_repair.from_rest else ""
        out = tx.render(_PROMPT + "asm-repair", sol=sol, errors=errs, rest=rest)
    else:
        n = len(t.lines)
        out = tx.render(_PROMPT + "rest-step", sol=sol, s=_plural(n), lines=_lines(t.lines) or "?")
        out += tx.render(_PROMPT + "lean-traps") + tx.render(_PROMPT + "lean-traps-more")
        out += tx.render(_PROMPT + "false-stop", neg=neg, after=tx.render(_PROMPT + "false-stop-after-rest"))
    return out + _work_sections(tx, sol, t.restart)


def first_prompt(sc: Scaffold, leaf: Leaf, steps: int, minutes: int) -> Message:
    """The task's first message: the target, what to hand in, how to work, and the role's own sections, within
    round 1's `steps` and `minutes`."""
    st = leaf.statement
    sol, neg = solution_path(st.slug), disproof_path(st.slug)
    full = lean_text.target_name(st.preamble, st.formal_statement)
    ns = full.rsplit(".", 1)[0] if "." in full else None
    stmt = (st.preamble.rstrip() + "\n\n" + st.formal_statement.strip()).strip()
    nl = st.natural_language.strip()
    if len(nl) > PROMPT_NL_MAX:
        nl = nl[:PROMPT_NL_MAX] + " [...]"
    defs = ", ".join(f"`Definitions/Def_{s}.lean`" for s in st.closure) or "none"
    t, tx = leaf.task, sc.texts
    start = tx.render(_PROMPT + ("start-seeded" if leaf.seeded else "start-unseeded"), sol=sol)
    finish = tx.render(_PROMPT + "finish")
    match t:
        case OutlineTask():
            how, extra = _outline_parts(sc, leaf, t, sol)
            progress = tx.render(_PROMPT + "outline-progress")
            if t.repair is not None and t.seeded_from_outline:
                start = tx.render(_PROMPT + "start-repair", sol=sol)
            finish = tx.render(_PROMPT + "outline-finish")
            in_file = leaf.seeded or t.seeded_from_outline
        case HoleTask():
            how = tx.render(_PROMPT + "work-how", sol=sol)
            progress = tx.render(_PROMPT + "work-progress", sol=sol)
            extra = _hole_extra(sc, t, sol, neg, steps)
            if t.continued is not None:  # v23 arm B: the file is the first try's, to continue, not a fresh skeleton
                start = tx.render(_PROMPT + "start-continue", sol=sol)
            in_file = True
        case RestTask():
            how = tx.render(_PROMPT + "work-how", sol=sol)
            progress = tx.render(_PROMPT + "work-progress", sol=sol)
            extra = _rest_extra(tx, t, sol, neg)
            start = tx.render(_PROMPT + "start-rest", sol=sol)
            in_file = True
        case _:
            assert_never(t)
    extra += tx.render(_PROMPT + "noncomputable-hint")
    extra += _import_hint(tx, st.preamble, in_file=in_file)
    if leaf.formalpedia is not None:
        extra += leaf.formalpedia
    body = tx.render(
        _PROMPT + "frame",
        full=full,
        title=st.title,
        nl=nl,
        stmt=stmt,
        defs=defs,
        sol=sol,
        open_ns=tx.render(_PROMPT + "open-namespace", ns=ns) if ns else "",
        fp_rule=tx.render(_PROMPT + "formalpedia-rule") if leaf.formalpedia is not None else "",
        start=start,
        how=how,
        finish=finish,
        neg=neg,
        extra=extra,
        steps=steps,
        progress=progress,
        **budget_fields(sc, minutes),
    )
    return _message(sc, "prompt", body)


def budget_fields(sc: Scaffold, minutes: int) -> dict[str, str | int]:
    """The fields a text states a budget of `minutes` with: `minutes`, or under v28's token budget (`budget_unit`)
    `tokens`, the minutes in completion tokens, thousands separated (`meter`)."""
    u = sc.budget_unit
    if u is None:
        return {"minutes": minutes}
    return {"tokens": f"{round(minutes * u.tokens_per_min):,}"}


# ----------------------------------------------------------------------------- the fix message


@dataclass(frozen=True, kw_only=True)
class HoleGoal:
    line: int
    goal: str


@dataclass(frozen=True, kw_only=True)
class HoleGoals:
    """Our compile of a copy of the file with each `sorry` replaced by a stand-in that prints its goal."""

    holes: tuple[HoleGoal, ...]
    unreached: tuple[int, ...]  # `sorry` lines that printed no goal
    timeout: bool
    errors: tuple[str, ...]  # Lean's lines from the first error, when the copy does not compile


@dataclass(frozen=True, kw_only=True)
class Progress:
    """The `sorry`s left after the round, against the round before."""

    holes_left: int | None
    hole_lines: tuple[int, ...]
    holes_prev: int | None
    unchanged: bool  # the file's code is the same as after the round before


@dataclass(frozen=True, kw_only=True)
class DisproofCheck:
    outcome: str
    detail: str | None


@dataclass(frozen=True, kw_only=True)
class RoundCheck:
    """Our check of the round's file (the solution, or the disproof when `neg`)."""

    outcome: Fixable
    detail: str | None
    neg: bool  # the verdict is the disproof file's
    refused_lines: dict[str, tuple[int, ...]] | None  # why the scan refused it, with the lines
    refused: tuple[str, ...] | None  # the scan's reasons without lines
    holes: HoleGoals | None
    progress: Progress | None
    solution_outcome: str | None  # with `neg`: the solution file's own outcome
    disproof: DisproofCheck | None  # an unfinished disproof beside the solution file
    salvage_refused: str | None  # an outline that would compile with its failing proofs as `sorry`, and still refused
    shape: str | None  # the outline's shape check (inline proofs over the limits)
    plan_missing: bool  # an outline task with no PLAN.md


@dataclass(frozen=True, kw_only=True)
class FixInput:
    role: Role
    slug: str
    preamble: str  # for the definitions a preamble declares itself
    offered_imports: bool  # the task may import proved Formalpedia results
    repair: bool  # an outline that repairs an earlier one
    check: RoundCheck
    errors: tuple[str, ...]  # Lean's output from the first error (our check's log, the check tree's path removed)
    round: int  # the round just checked
    rounds: int  # the task's rounds at most
    steps: int  # the fix round's caps
    minutes: int


def kernel_refusal(check: RoundCheck) -> str | None:
    """The kernel replay's reason when it refused the round's file (not the scan), else None."""
    if check.outcome != "refused":
        return None
    d = _FILE_PREFIX.sub("", check.detail or "", count=1)
    return d if _KERNEL.search(d) else None


def outline_not_written(role: Role, check: RoundCheck) -> bool:
    """An outline task's round refused for `sorry` alone: the file is still the seeded statement."""
    if check.refused_lines:
        why = set(check.refused_lines)
    elif check.refused:
        why = set(check.refused)
    else:
        why = {x.strip() for x in (check.detail or "").split(";")}
    return role == "outline" and check.outcome == "refused" and not check.neg and why == {"sorry"}


def _verdict_path(key: Fixable, neg: bool, offered: bool) -> str:
    match key:
        case "compile_error":
            return "verdict-compile-error"
        case "refused":
            return "verdict-refused-offered" if offered else "verdict-refused"
        case "no_solution":
            return "verdict-no-solution"
        case "not_theorem":
            return "verdict-not-theorem"
        case "axioms":
            return "verdict-axioms"
        case "type_mismatch":
            return "verdict-type-mismatch-neg" if neg else "verdict-type-mismatch"
        case "timeout":
            return "verdict-timeout"
        case "degenerate_outline":
            return "verdict-degenerate-outline"
        case "inline_proof":
            return "verdict-inline-proof"
        case _:
            assert_never(key)


def _fill_verdict(template: str, **values: str | int) -> str:
    """A verdict template names some of the values every verdict may use (detail, where, sol, timeout, decl)."""
    return fill(template, **{k: v for k, v in values.items() if k in fields(template)})


def _replace(body: str, old: str, new: str) -> str:
    if old not in body:
        raise ValueError(f"the text to replace is not in the message: {old!r}")
    return body.replace(old, new)


def progress_lines(tx: Texts, sol: str, n: int, pg: Progress) -> list[str]:
    """The `sorry`s left by line, against the round before, and the no-progress rule."""
    if pg.holes_left is None:
        return []
    k, ln = pg.holes_left, pg.hole_lines
    was = tx.render(_FIX + "progress-was", prev_round=n - 1, prev=pg.holes_prev) if pg.holes_prev is not None else ""
    at = (
        tx.render(
            _FIX + "progress-at",
            s="s" if k > 1 else "",
            lines=_lines(ln[:FIX_PROGRESS_LINES]),
            more=" ..." if len(ln) > FIX_PROGRESS_LINES else "",
        )
        if k
        else "."
    )
    out = [tx.render(_FIX + "progress-left", sol=sol, k=k, was=was, at=at)]
    if pg.unchanged:
        out.append(tx.render(_FIX + "progress-unchanged", n=n))
    if k:
        out.append(tx.render(_FIX + "progress-rule"))
    return out


def _cut(line: str) -> str:
    return line if len(line) <= FIX_LINE_MAX else line[: FIX_LINE_MAX - 3] + "..."


def holes_block(tx: Texts, hg: HoleGoals, budget: int, timeout_s: int) -> list[str]:
    """The goals at the holes and the copy's errors, at most `budget` lines: each hole with its hypotheses when all
    fit, else the goals only (from `⊢`), else the first holes and a count of the rest."""
    holes, errs = hg.holes, hg.errors
    hb = budget - min(len(errs), FIX_ERRORS_WITH_GOALS) if errs else budget

    def full(h: HoleGoal) -> list[str]:
        return [tx.render(_FIX + "holes-line", line=h.line), *(_cut(x) for x in h.goal.splitlines())]

    def short(h: HoleGoal) -> list[str]:
        g = h.goal.splitlines()
        k = next((i for i, x in enumerate(g) if x.lstrip().startswith("⊢")), 0)
        hyp = sum(1 for x in g[:k] if " : " in x or x.rstrip().endswith(":"))
        head = tx.render(_FIX + "holes-line", line=h.line) + (tx.render(_FIX + "holes-hidden", k=hyp) if k else "")
        return [head, *(_cut(x) for x in g[k:])]

    body = [x for h in holes for x in full(h)]
    if len(body) > hb:
        out: list[str] = []
        shown = 0
        for h in holes:
            b = short(h)
            if len(out) + len(b) > hb - 1:
                break
            out += b
            shown += 1
        rest = [h.line for h in holes[shown:]]
        body = [*out, tx.render(_FIX + "holes-more", k=len(rest), s="s" if len(rest) > 1 else "", lines=_lines(rest))]
    res: list[str] = []
    if holes:
        res += [tx.render(_FIX + "holes-goals", k=len(holes), s="s" if len(holes) > 1 else ""), "", "```", *body, "```"]
    if hg.unreached:
        u = hg.unreached
        res += [
            "",
            tx.render(_FIX + "holes-unreached", s="s" if len(u) > 1 else "", lines=_lines(u[:FIX_UNREACHED_LINES])),
        ]
    if hg.timeout:
        res += ["", tx.render(_FIX + "holes-timeout", timeout=timeout_s)]
    if errs:
        e = errs[: budget - len(body)] if holes else errs[:budget]
        res += ["", tx.render(_FIX + "holes-errors", k=len(e)), "", "```", *e, "```"]
    return res


def _defs_line(tx: Texts, preamble: str) -> str | None:
    names = lean_text.inline_definitions(preamble)
    if not names:
        return None
    return tx.render(_FIX + "defs-line", names=_defs_shown(names), first=names[0])


def fix_message(sc: Scaffold, fx: FixInput) -> Message:
    """The message that starts fix round `fx.round + 1`: our verdict on the round's file and Lean's first lines, the
    goals at its holes, what to do next and the round's caps; no proof and no hint from anywhere else."""
    ck, slug, tx = fx.check, fx.slug, sc.texts
    neg = ck.neg
    kr = kernel_refusal(ck)
    outline = fx.role == "outline" and not neg
    sol = disproof_path(slug) if neg else solution_path(slug)
    where = ""
    if ck.outcome == "refused" and ck.refused_lines and not kr:
        where = (
            " ("
            + "; ".join(
                f"{k}: line{'s' if len(v) > 1 else ''} {_lines(v[:FIX_REFUSED_LINES])}"
                for k, v in ck.refused_lines.items()
            )
            + ")"
        )
    detail = ck.detail or ck.outcome
    if neg:
        detail = detail.removeprefix(f"{sol}: ")
    verdict = _fill_verdict(
        tx.text(_FIX + _verdict_path(ck.outcome, neg, fx.offered_imports)),
        detail=detail,
        where=where,
        sol=sol,
        timeout=sc.check.build_timeout_s,
        decl="solution_neg" if neg else "solution",
    )
    unwritten = outline and not kr and outline_not_written(fx.role, ck)
    if kr:
        fs = list(dict.fromkeys(_UNSAFE_REC.findall(kr)))
        verdict = tx.render(_FIX + "verdict-kernel", detail=kr) + "".join(
            tx.render(_FIX + "unsafe-rec", f=f) for f in fs[:3]
        )
    elif unwritten and fx.repair:
        verdict = tx.render(_FIX + "repair-unchanged", sol=sol)
    elif unwritten:
        verdict = tx.render(_FIX + "outline-not-written", sol=sol, where=where.replace("sorry: ", ""), slug=slug)
    elif outline and ck.outcome == "refused":
        verdict = _replace(verdict, "must not contain `sorry`, ", "must not contain ") + tx.render(
            _FIX + "outline-sorry-ok"
        )
    errs = list(fx.errors) if ck.outcome in ("compile_error", "timeout") else []
    yours = tx.render(_FIX + "head-disproof") if neg else ""
    out = [
        tx.render(_FIX + "head", sol=sol, yours=yours, n=fx.round, total=fx.rounds, outcome=ck.outcome, verdict=verdict)
    ]
    if errs:
        out += ["", tx.render(_FIX + "errors", k=len(errs)), "", "```", *errs, "```"]
    dl = _defs_line(tx, fx.preamble) if ck.outcome == "compile_error" else None
    if dl:
        out += ["", dl]
    if ck.progress is not None:
        out += ["", *progress_lines(tx, sol, fx.round, ck.progress)]
    if ck.holes is not None:
        out += ["", *holes_block(tx, ck.holes, sc.check.hole_lines, sc.check.build_timeout_s)]
    if neg:
        out += ["", tx.render(_FIX + "neg-note", outcome=ck.solution_outcome or "no file", sol=sol, slug=slug)]
    elif ck.disproof is not None:
        nd = (ck.disproof.detail or ck.disproof.outcome).removeprefix(f"{disproof_path(slug)}: ")
        out += ["", tx.render(_FIX + "disproof-note", slug=slug, outcome=ck.disproof.outcome, detail=nd, sol=sol)]
    notes: list[str] = []
    if ck.outcome == "compile_error" and ck.salvage_refused:
        notes.append(tx.render(_FIX + "salvage", detail=ck.salvage_refused))
    if ck.outcome != "inline_proof" and ck.shape and ck.shape != ck.salvage_refused:
        notes.append(tx.render(_FIX + "shape", text=ck.shape))
    if (notes or ck.outcome == "inline_proof") and ck.plan_missing:
        notes.append(tx.render(_FIX + "plan-missing"))
    if notes:
        out += ["", *notes]
    tail = ""
    match ck.outcome:
        case "degenerate_outline":
            todo = tx.render(_FIX + "todo-outline-degenerate", sol=sol)
        case "inline_proof":
            todo = tx.render(_FIX + "todo-outline-inline", sol=sol)
        case "refused" if ck.holes is not None:
            todo, tail = tx.render(_FIX + "todo-holes", sol=sol), tx.render(_FIX + "todo-holes-tail")
        case "refused" | "compile_error" | "no_solution" | "not_theorem" | "axioms" | "type_mismatch" | "timeout":
            todo = tx.render(_FIX + "todo-fix", sol=sol, which="that" if neg else "the solution")
            tail = tx.render(_FIX + "todo-fix-tail")
        case _:
            assert_never(ck.outcome)
    if outline:
        todo = (
            tx.render(_FIX + "todo-unwritten", sol=sol) if unwritten else todo + " " + tx.render(_FIX + "outline-todo")
        )
    else:
        todo += tail
    out += [
        "",
        tx.render(
            _FIX + "run-check",
            todo=todo,
            target=" " + sol if neg else "",
            ask="`#check`" if outline else "`#check`, `exact?`",
        ),
        "",
        tx.render(_FIX + "budget", steps=fx.steps, **budget_fields(sc, fx.minutes)),
    ]
    return _message(sc, "fix", "\n".join(out) + "\n")


def continuation_message(sc: Scaffold, fx: FixInput) -> Message:
    """v24 (`step_continuation`): the message that starts the continuation round after round `fx.round` ended with a
    compiling file and `sorry`s left: the holes by line, Lean's goal at each, the instruction to state each gap as its
    own lemma and close them one at a time, and the round's caps. A `fix` message in a scaffold's records."""
    ck, tx = fx.check, sc.texts
    sol = solution_path(fx.slug)
    if ck.outcome != "refused" or ck.neg or ck.holes is None or ck.progress is None or not ck.progress.holes_left:
        raise ValueError("a continuation starts from a solution file refused for its `sorry`s, with their goals")
    pg = ck.progress
    k, ln = pg.holes_left or 0, pg.hole_lines
    at = tx.render(
        _FIX + "progress-at",
        s="s" if len(ln) > 1 else "",
        lines=_lines(ln[:FIX_PROGRESS_LINES]),
        more=" ..." if len(ln) > FIX_PROGRESS_LINES else "",
    )
    out = [
        tx.render(_FIX + "continue-head", sol=sol, n=fx.round, k=k, at=at),
        "",
        *holes_block(tx, ck.holes, sc.check.hole_lines, sc.check.build_timeout_s),
        "",
        tx.render(_FIX + "todo-continue", sol=sol),
        "",
        tx.render(_FIX + "budget", steps=fx.steps, **budget_fields(sc, fx.minutes)),
    ]
    return _message(sc, "fix", "\n".join(out) + "\n")


# ----------------------------------------------------------------------------- the nudges and notes


def first_edit(sc: Scaffold, slug: str) -> Message:
    """Round 1 of a hole or in-place task, at the first-edit step with the solution file unchanged."""
    return _message(sc, "first-edit", sc.texts.render("first-edit", sol=solution_path(slug)))


def resume(sc: Scaffold, interruption: Interruption) -> Message:
    """The session resumed after an interruption that was not the model's: a machine stop or a model-gateway error."""
    body = sc.texts.render("resume")
    if body.count(MACHINE_STOP) != 1:
        raise ValueError(
            f"the resume text must contain {MACHINE_STOP!r} once: the harness swaps it after a gateway error"
        )
    match interruption:
        case "machine_stop":
            return _message(sc, "resume", body)
        case "gateway_error":
            return _message(sc, "resume", body.replace(MACHINE_STOP, GATEWAY_ERROR))
        case _:
            assert_never(interruption)


def loop(sc: Scaffold, signature: str, count: int) -> Message:
    """The same command run `count` times with the same empty or failing result."""
    return _message(sc, "loop", sc.texts.render("loop", signature=signature, count=count))


def progress_nudge(sc: Scaffold, slug: str, steps: int, holes: int) -> Message:
    """Round 1: no `sorry` closed in the last `steps` steps, `holes` left."""
    sol = solution_path(slug)
    return _message(
        sc,
        "progress-nudge",
        sc.texts.render("progress-nudge", sol=sol, n=steps, k=holes, are="is" if holes == 1 else "are"),
    )


def outline_first_edit(sc: Scaffold, slug: str) -> Message:
    """An outline task's round 1, at the first-edit step with the outline not written."""
    return _message(sc, "outline-first-edit", sc.texts.render("outline-first-edit", sol=solution_path(slug)))


def plan_nudge(sc: Scaffold, slug: str) -> Message:
    """An outline task's round 1, at the plan step with no PLAN.md."""
    return _message(sc, "plan-nudge", sc.texts.render("plan-nudge", sol=solution_path(slug)))


def drop_switch(sc: Scaffold, slug: str) -> Message:
    """Round 1, at the first context drop (the session was compacted)."""
    return _message(sc, "drop-switch", sc.texts.render("drop-switch", sol=solution_path(slug)))


def reread(sc: Scaffold, signature: str, count: int) -> Message:
    """The same file read `count` times since the last edit, unchanged."""
    return _message(sc, "reread-nudge", sc.texts.render("reread-nudge", signature=signature, count=count))


def write_again(sc: Scaffold, slug: str, steps: int) -> Message:
    """An outline task with no outline in its file after `steps` steps (the write nudge again)."""
    return _message(sc, "write-again", sc.texts.render("write-again", sol=solution_path(slug), n=steps))


def churn(sc: Scaffold, slug: str, turns: int) -> Message:
    """An outline task whose last `turns` turns each ran to the thinking limit and only read."""
    return _message(sc, "churn-nudge", sc.texts.render("churn-nudge", sol=solution_path(slug), k=turns))


def stray_nudge(sc: Scaffold, role: Role, slug: str, action: str) -> Message:
    """v24 (`stray_action_watch`): a step whose thinking was cut made the off-task tool call `action`; back to the
    task's goal, by role."""
    sol = solution_path(slug)
    match role:
        case "outline":
            goal = sc.texts.render("stray-goal-outline", sol=sol)
        case "hole":
            goal = sc.texts.render("stray-goal-hole", sol=sol)
        case "rest":
            goal = sc.texts.render("stray-goal-rest", sol=sol)
        case _:
            assert_never(role)
    return _message(sc, "stray-nudge", sc.texts.render("stray-nudge", action=action, goal=goal))


def go_on(sc: Scaffold, slug: str) -> Message:
    """An outline task that stopped with its outline changed after its last check."""
    return _message(sc, "go-on", sc.texts.render("go-on", sol=solution_path(slug)))


# ----------------------------------------------------------------------------- the inputs as JSON


class InputError(ValueError):
    """A prompt input that is not in the expected form (a missing, unknown or mistyped key)."""


def _keys(d: object, keys: tuple[str, ...], where: str, optional: tuple[str, ...] = ()) -> dict[str, Any]:
    """`d` as an object with exactly `keys`, plus any of `optional` (a later scaffold's key an earlier input lacks)."""
    if not isinstance(d, dict):
        raise InputError(f"{where}: an object is expected")
    obj = cast(dict[str, Any], d)
    missing, extra = set(keys) - obj.keys(), obj.keys() - set(keys) - set(optional)
    if missing or extra:
        raise InputError(f"{where}: missing {sorted(missing)}, unknown {sorted(extra)}")
    return obj


def _opt_str(x: object, where: str) -> str | None:
    if x is None or isinstance(x, str):
        return x
    raise InputError(f"{where}: a string or null is expected")


def _str(x: object, where: str) -> str:
    if isinstance(x, str):
        return x
    raise InputError(f"{where}: a string is expected")


def _int(x: object, where: str) -> int:
    if isinstance(x, int) and not isinstance(x, bool):
        return x
    raise InputError(f"{where}: a whole number is expected")


def _opt_int(x: object, where: str) -> int | None:
    return None if x is None else _int(x, where)


def _bool(x: object, where: str) -> bool:
    if isinstance(x, bool):
        return x
    raise InputError(f"{where}: true or false is expected")


def _list(x: object, where: str) -> list[Any]:
    if isinstance(x, list):
        return cast(list[Any], x)
    raise InputError(f"{where}: a list is expected")


def _ints(x: object, where: str) -> tuple[int, ...]:
    return tuple(_int(v, where) for v in _list(x, where))


def _strs(x: object, where: str) -> tuple[str, ...]:
    return tuple(_str(v, where) for v in _list(x, where))


def _restart(x: object, where: str) -> Restart | None:
    if x is None:
        return None
    d = _keys(x, ("steps", "notes"), where)
    return Restart(steps=_opt_int(d["steps"], where), notes=_opt_str(d["notes"], where))


def _continued(x: object, where: str) -> Continued | None:
    if x is None:
        return None
    d = _keys(x, ("notes",), where)
    return Continued(notes=_opt_str(d["notes"], where))


def _failed(x: object, where: str) -> FailedStep:
    d = _keys(x, ("index", "sig", "why", "said", "claim", "counterexample", "disproof"), where)
    return FailedStep(
        index=_int(d["index"], where),
        sig=_opt_str(d["sig"], where),
        why=_opt_str(d["why"], where),
        said=_opt_str(d["said"], where),
        claim=_opt_str(d["claim"], where),
        counterexample=_opt_str(d["counterexample"], where),
        disproof=_opt_str(d["disproof"], where),
    )


def _earlier(x: object, where: str) -> EarlierOutline:
    d = _keys(x, ("trial", "gen", "accepted", "outcome", "reasons", "not_written", "time_cap", "notes"), where)
    reasons = [_keys(v, ("round", "outcome", "text"), where + ".reasons[]") for v in _list(d["reasons"], where)]
    return EarlierOutline(
        trial=_str(d["trial"], where),
        gen=_int(d["gen"], where),
        accepted=_bool(d["accepted"], where),
        outcome=_opt_str(d["outcome"], where),
        reasons=tuple(
            EarlierReason(
                round=_opt_int(r["round"], where),
                outcome=_opt_str(r["outcome"], where),
                text=_str(r["text"], where),
            )
            for r in reasons
        ),
        not_written=_bool(d["not_written"], where),
        time_cap=_bool(d["time_cap"], where),
        notes=_opt_str(d["notes"], where),
    )


def _offered(x: object, where: str) -> Offered | None:
    if x is None:
        return None
    d = _keys(x, ("proved", "false", "notes"), where)
    proved = [_keys(v, ("where", "sig"), where) for v in _list(d["proved"], where)]
    false = [_keys(v, ("where", "sig", "counterexample", "disproof"), where) for v in _list(d["false"], where)]
    notes = [_keys(v, ("where", "sig", "said"), where) for v in _list(d["notes"], where)]
    return Offered(
        proved=tuple(OfferedProved(where=_str(v["where"], where), sig=_str(v["sig"], where)) for v in proved),
        false=tuple(
            OfferedFalse(
                where=_str(v["where"], where),
                sig=_str(v["sig"], where),
                counterexample=_opt_str(v["counterexample"], where),
                disproof=_opt_str(v["disproof"], where),
            )
            for v in false
        ),
        notes=tuple(
            OfferedNote(where=_str(v["where"], where), sig=_str(v["sig"], where), said=_str(v["said"], where))
            for v in notes
        ),
    )


def _task(x: object) -> OutlineTask | HoleTask | RestTask:
    if not isinstance(x, dict):
        raise InputError("task: an object is expected")
    x = cast(dict[str, Any], x)
    role = x.get("role")  # dispatch: ok (a missing role is refused by the match below)
    match role:
        case "outline":
            d = _keys(
                x,
                (
                    "role",
                    "min_holes",
                    "failed",
                    "rejected",
                    "rejected_history",
                    "repair",
                    "seeded_from_outline",
                    "offered",
                    "carry",
                ),
                "task",
                optional=("earlier_outlines",),
            )
            rep = None
            if d["repair"] is not None:
                r = _keys(d["repair"], ("from_task", "from_gen", "holes", "false"), "task.repair")
                rep = Repair(
                    from_task=_opt_str(r["from_task"], "task.repair.from_task"),
                    from_gen=_opt_int(r["from_gen"], "task.repair.from_gen"),
                    holes=_ints(r["holes"], "task.repair.holes"),
                    false=_ints(r["false"], "task.repair.false"),
                )
            history: list[Refusal] = []
            for v in _list(d["rejected_history"], "task.rejected_history"):
                r = _keys(v, ("gen", "round", "outcome", "text"), "task.rejected_history[]")
                history.append(
                    Refusal(
                        gen=_opt_int(r["gen"], "gen"),
                        round=_opt_int(r["round"], "round"),
                        outcome=_opt_str(r["outcome"], "outcome"),
                        text=_opt_str(r["text"], "text"),
                    )
                )
            return OutlineTask(
                role="outline",
                min_holes=_int(d["min_holes"], "task.min_holes"),
                failed=tuple(_failed(v, "task.failed[]") for v in _list(d["failed"], "task.failed")),
                rejected=_opt_str(d["rejected"], "task.rejected"),
                rejected_history=tuple(history),
                repair=rep,
                seeded_from_outline=_bool(d["seeded_from_outline"], "task.seeded_from_outline"),
                offered=_offered(d["offered"], "task.offered"),
                carry=_bool(d["carry"], "task.carry"),
                earlier=tuple(
                    _earlier(v, "task.earlier_outlines[]")
                    for v in _list(
                        d.get("earlier_outlines") or [], "task.earlier_outlines"
                    )  # dispatch: ok (optional: v27 only)
                ),
            )
        case "hole":
            d = _keys(
                x,
                (
                    "role",
                    "parent_theorem",
                    "index",
                    "of",
                    "sig",
                    "levels",
                    "arith",
                    "extra_defs",
                    "disproof_try",
                    "claim_exit",
                    "restart",
                ),
                "task",
                optional=("continued",),
            )
            defs = d["extra_defs"]
            if not isinstance(defs, dict):
                raise InputError("task.extra_defs: an object is expected")
            return HoleTask(
                role="hole",
                parent_theorem=_str(d["parent_theorem"], "task.parent_theorem"),
                index=_int(d["index"], "task.index"),
                of=_int(d["of"], "task.of"),
                sig=_str(d["sig"], "task.sig"),
                levels=_strs(d["levels"], "task.levels"),
                arith=_bool(d["arith"], "task.arith"),
                extra_defs={
                    _str(k, "task.extra_defs"): _str(v, "task.extra_defs")
                    for k, v in cast(dict[str, Any], defs).items()
                },
                disproof_try=_bool(d["disproof_try"], "task.disproof_try"),
                claim_exit=_bool(d["claim_exit"], "task.claim_exit"),
                restart=_restart(d["restart"], "task.restart"),
                continued=_continued(d.get("continued"), "task.continued"),  # dispatch: ok (optional: v23 only)
            )
        case "rest":
            d = _keys(x, ("role", "lines", "asm_repair", "restart"), "task")
            ar = None
            if d["asm_repair"] is not None:
                a = _keys(d["asm_repair"], ("errors", "from_rest"), "task.asm_repair")
                ar = AsmRepairInput(errors=_str(a["errors"], "errors"), from_rest=_bool(a["from_rest"], "from_rest"))
            return RestTask(
                role="rest",
                lines=_ints(d["lines"], "task.lines"),
                asm_repair=ar,
                restart=_restart(d["restart"], "task.restart"),
            )
        case _:
            raise InputError(f"task.role: one of outline, hole, rest; not {role!r}")


def leaf_from_json(x: object) -> Leaf:
    """A `Leaf` from its JSON form (every key required, no other allowed)."""
    d = _keys(x, ("statement", "seeded", "formalpedia", "task"), "leaf")
    s = _keys(
        d["statement"], ("slug", "title", "preamble", "formal_statement", "natural_language", "closure"), "statement"
    )
    return Leaf(
        statement=Statement(
            slug=_str(s["slug"], "statement.slug"),
            title=_str(s["title"], "statement.title"),
            preamble=_str(s["preamble"], "statement.preamble"),
            formal_statement=_str(s["formal_statement"], "statement.formal_statement"),
            natural_language=_str(s["natural_language"], "statement.natural_language"),
            closure=_strs(s["closure"], "statement.closure"),
        ),
        seeded=_bool(d["seeded"], "seeded"),
        formalpedia=_opt_str(d["formalpedia"], "formalpedia"),
        task=_task(d["task"]),
    )


def _fixable(x: object) -> Fixable:
    match x:
        case "compile_error":
            return "compile_error"
        case "refused":
            return "refused"
        case "no_solution":
            return "no_solution"
        case "not_theorem":
            return "not_theorem"
        case "axioms":
            return "axioms"
        case "type_mismatch":
            return "type_mismatch"
        case "timeout":
            return "timeout"
        case "degenerate_outline":
            return "degenerate_outline"
        case "inline_proof":
            return "inline_proof"
        case _:
            raise InputError(f"check.outcome: {x!r} does not get a fix round")


def _role(x: object) -> Role:
    match x:
        case "outline":
            return "outline"
        case "hole":
            return "hole"
        case "rest":
            return "rest"
        case _:
            raise InputError(f"role: one of outline, hole, rest; not {x!r}")


def fix_from_json(x: object) -> FixInput:
    """A `FixInput` from its JSON form (every key required, no other allowed)."""
    d = _keys(
        x,
        (
            "role",
            "slug",
            "preamble",
            "offered_imports",
            "repair",
            "check",
            "errors",
            "round",
            "rounds",
            "steps",
            "minutes",
        ),
        "fix",
    )
    c = _keys(
        d["check"],
        (
            "outcome",
            "detail",
            "neg",
            "refused_lines",
            "refused",
            "holes",
            "progress",
            "solution_outcome",
            "disproof",
            "salvage_refused",
            "shape",
            "plan_missing",
        ),
        "check",
    )
    rl = c["refused_lines"]
    if rl is not None and not isinstance(rl, dict):
        raise InputError("check.refused_lines: an object or null is expected")
    holes = None
    if c["holes"] is not None:
        h = _keys(c["holes"], ("holes", "unreached", "timeout", "errors"), "check.holes")
        goals = [_keys(g, ("line", "goal"), "check.holes.holes[]") for g in _list(h["holes"], "check.holes.holes")]
        holes = HoleGoals(
            holes=tuple(HoleGoal(line=_int(g["line"], "line"), goal=_str(g["goal"], "goal")) for g in goals),
            unreached=_ints(h["unreached"], "check.holes.unreached"),
            timeout=_bool(h["timeout"], "check.holes.timeout"),
            errors=_strs(h["errors"], "check.holes.errors"),
        )
    progress = None
    if c["progress"] is not None:
        p = _keys(c["progress"], ("holes_left", "hole_lines", "holes_prev", "unchanged"), "check.progress")
        progress = Progress(
            holes_left=_opt_int(p["holes_left"], "check.progress.holes_left"),
            hole_lines=_ints(p["hole_lines"], "check.progress.hole_lines"),
            holes_prev=_opt_int(p["holes_prev"], "check.progress.holes_prev"),
            unchanged=_bool(p["unchanged"], "check.progress.unchanged"),
        )
    disproof = None
    if c["disproof"] is not None:
        n = _keys(c["disproof"], ("outcome", "detail"), "check.disproof")
        disproof = DisproofCheck(outcome=_str(n["outcome"], "outcome"), detail=_opt_str(n["detail"], "detail"))
    check = RoundCheck(
        outcome=_fixable(c["outcome"]),
        detail=_opt_str(c["detail"], "check.detail"),
        neg=_bool(c["neg"], "check.neg"),
        refused_lines=None
        if rl is None
        else {
            _str(k, "check.refused_lines"): _ints(v, "check.refused_lines") for k, v in cast(dict[str, Any], rl).items()
        },
        refused=None if c["refused"] is None else _strs(c["refused"], "check.refused"),
        holes=holes,
        progress=progress,
        solution_outcome=_opt_str(c["solution_outcome"], "check.solution_outcome"),
        disproof=disproof,
        salvage_refused=_opt_str(c["salvage_refused"], "check.salvage_refused"),
        shape=_opt_str(c["shape"], "check.shape"),
        plan_missing=_bool(c["plan_missing"], "check.plan_missing"),
    )
    return FixInput(
        role=_role(d["role"]),
        slug=_str(d["slug"], "slug"),
        preamble=_str(d["preamble"], "preamble"),
        offered_imports=_bool(d["offered_imports"], "offered_imports"),
        repair=_bool(d["repair"], "repair"),
        check=check,
        errors=_strs(d["errors"], "errors"),
        round=_int(d["round"], "round"),
        rounds=_int(d["rounds"], "rounds"),
        steps=_int(d["steps"], "steps"),
        minutes=_int(d["minutes"], "minutes"),
    )
