# SPDX-License-Identifier: Apache-2.0
"""A task's model session: what the harness's session is set up with, and the hooks it calls while it runs.

The harness (`aisathome_harness.loop`) drives opencode in the sandbox: it starts the session, runs it in segments,
polls the first-edit watch and the loop watch, resumes after interruptions and sends the messages. This module decides
everything about the session that is the task's:

- `plan(...)` -> `SessionPlan`: the targets, the texts, the first-edit step, the model options, opencode's version and
  compaction setting, the preemption pause, and the sandbox's parts (the knowledge mount's PATH entry, the shell
  timeout, the hosts the sandbox cannot reach, the forwarder holding requests after a preemption).
- `TaskSession`: one call of the harness's session (a round's start, a resume, a fix round). `first_edit_watcher` is
  the round-1 watch for the task's role (`watches.OutlineWatch` or `watches.DropWatch`), `segment(run)` wraps the
  harness's segment runner with the claimed-false exit, the re-read nudge, v28's token cap (`meter.TokenWatch`) and the
  outline's finish, and `prompts` holds the texts the harness sends (a watch swaps them).

The harness itself is not imported here: the caller (the task's runner) builds the harness's `Session` from a
`SessionPlan` and delegates the two hooks and the prompts to a `TaskSession` per call; the model's files and the
harness's helpers reach the watches through `watches.Host`. RULES.md (part "Runtime", "Every model session") gives the
reasons.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, assert_never

from prove2me_agent.runtime import compactions, meter, prompts, steps, watches
from prove2me_agent.runtime.prompts import Message, Role
from prove2me_agent.runtime.scaffold import ClaimNotes, Scaffold
from prove2me_agent.runtime.watches import Host, OutlineRules

PLAYBOOK = "prove2me-proof"  # the playbook in the knowledge mount, recorded in run.json
COLLECT = ("NOTES.md",)  # copied out of the sandbox HOME after a session (the model's report)
KNOWLEDGE_BIN = "knowledge/bin"  # p2m-check and its helpers, under the sandbox HOME, on the model's PATH
# opencode's shell tool cuts a command after 120 s unless told otherwise; the prompt asks for `timeout: 900000` too
SHELL_TIMEOUT_ENV = {"OPENCODE_EXPERIMENTAL_BASH_DEFAULT_TIMEOUT_MS": "900000"}
# hosts the sandbox resolves to nothing: code hosting and prove2me's own site (the model must not look answers up).
# The platform is prove2.me; research v22's list named only prove2me.com, kept here (RULES.md, "Every model session").
SINKHOLE = (
    "github.com",
    "api.github.com",
    "raw.githubusercontent.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
    "gist.github.com",
    "gitlab.com",
    "prove2.me",
    "www.prove2.me",
    "prove2me.com",
    "www.prove2me.com",
)
# ~/NOTES.md when the outline round ended at the green check before the model wrote its report: the task's report for
# the next tasks and the summaries, never sent to the model (so not a pinned text)
OUTLINE_REPORT = (
    "Outline (report written by the scaffold, v21): the round ended at the first `p2m-check` that passed as an "
    "outline, at step {step}: `build: ok`, `would be: refused (sorry ×{holes})`. The model wrote no report before "
    "that check. The plan is in PLAN.md, the outline in {sol}.\n"
)
HOLD_PREEMPTED = True  # the egress forwarder holds the model's requests after a preemption instead of failing them
MAX_THINKING_BUDGET = 32768  # the gateway's limit for `thinking_budget_tokens` (-1: the node's own)
OPENCODE_SERIES = "2.4."

LoopKind = Literal["loop", "reread-nudge", "stray-nudge"]


class SessionError(ValueError):
    """A session that cannot be set up as the scaffold says (an opencode version or a thinking budget it refuses)."""


def require_opencode(version: str | None) -> None:
    """The sandbox's opencode must be the scaffold's series (2.4.x): its context handling is part of the experiment."""
    if version is None or not version.startswith(OPENCODE_SERIES):
        raise SessionError(f"opencode {version} in the sandbox; scaffold v22 runs {OPENCODE_SERIES}x only")


@dataclass(frozen=True, kw_only=True)
class Recipe:
    """The task's parts of the sandbox: PATH entries under the sandbox HOME, environment, unreachable hosts, and
    whether the forwarder holds requests after a preemption. The image, the toolchain and opencode's own environment
    are the host's (the harness's recipe and `OPENCODE24_ENV`)."""

    path_in_home: tuple[str, ...]
    env: dict[str, str]
    sinkhole: tuple[str, ...]
    hold_preempted: bool


@dataclass(frozen=True, kw_only=True)
class OutlinePlan:
    plan_step: int
    every: int
    churn_turns: int
    churn_tokens: int
    churn_max: int
    max_holes: int
    seed_code: str | None  # the seeded file's code: a file still equal to it is no outline


@dataclass(frozen=True, kw_only=True)
class HolePlan:
    progress_steps: int
    drop_min_tokens: int
    drop_fall: float


@dataclass(frozen=True, kw_only=True)
class FalseExit:
    steps: int
    minutes: float
    notes: ClaimNotes  # where NOTES.md's claim may stand (`false_claim_notes`)
    tokens: int | None  # v28: the minutes as completion tokens after the claim (None: model minutes)


@dataclass(frozen=True, kw_only=True)
class StepPlan:
    """v24's step execution in this session (`steps`): the stray-action watch with the request's thinking budget (a
    step whose completion reaches it was cut; None: thinking off, no cut), and round 1's box (a hole or in-place
    task)."""

    stray_watch: bool
    budget: int | None
    box: bool


@dataclass(frozen=True, kw_only=True)
class SessionPlan:
    """Everything the harness's session for one task is set up with (one value per run; nothing here changes)."""

    sc: Scaffold
    role: Role
    slug: str
    targets: tuple[str, str]  # the solution file, then the disproof file (the first-edit watch's targets)
    first_edit_step: int
    first_edit_again: bool  # the round-1 watch may fire more than once
    loop_guard: bool
    resume: Message
    first_edit: Message
    model_options: dict[str, Any]
    opencode_version: str
    keep_tokens: int  # opencode's compaction keeps this many tokens
    preempt_wait_cap_s: float
    collect: tuple[str, ...]
    meta: dict[str, str | None]
    recipe: Recipe
    outline: OutlinePlan | None  # the outline task's watch
    hole: HolePlan | None  # the hole and in-place tasks' watch
    false_exit: FalseExit | None  # a hole task whose statement was not claimed false before
    reread_repeats: int
    step: StepPlan


def awake_ceiling(sc: Scaffold, minutes: float) -> int:
    """The harness's awake ceiling (`Timing.awake_ceiling`, a whole multiple of the round's time cap) for a round
    capped at `minutes` model minutes (`active_ceiling`). Without `exclude_queue`: max(`factor` x cap, cap +
    `plus_min`) of awake time, rounded up to a multiple of the cap (v22: 3). With it (v23): the ceiling counts
    model-active time only, the queue wait before each step's first chunk left out; the harness's time cap counts that
    time already and binds first (at 1 x cap, below max(3 x cap, cap + 45 min)), so the harness's own ceiling is only
    the backstop on raw awake time, `backstop` x cap, against a session that hangs."""
    c = sc.active_ceiling
    if c.exclude_queue:
        return math.ceil(c.backstop)
    cap = max(float(minutes), 1.0)
    return math.ceil(max(c.factor * cap, cap + c.plus_min) / cap - 1e-9)


def model_options(sc: Scaffold, thinking_budget: int | None, preserve_thinking: bool = False) -> dict[str, Any]:
    """The scaffold's model options, with the spec's thinking budget when it sets one (-1: the node's own); v24's exit
    message at the budget (`steps.budget_message`); and the chat template's `preserve_thinking` when the spec asks for
    it (a bench arm: the earlier turns' thinking stays in the prompt across the harness's messages)."""
    opts = dict(sc.model_options)
    if thinking_budget is not None:
        if not (thinking_budget == -1 or 0 <= thinking_budget <= MAX_THINKING_BUDGET):
            raise SessionError(f"thinking_budget must be -1 or 0..{MAX_THINKING_BUDGET}, not {thinking_budget}")
        opts["thinking_budget_tokens"] = thinking_budget
    try:
        msg = steps.budget_message(sc)
    except steps.StepError as e:
        raise SessionError(str(e)) from None
    if msg is not None:
        opts["reasoning_budget_message"] = msg
    if preserve_thinking:
        opts["chat_template_kwargs"] = {"preserve_thinking": True}
    return opts


def plan(
    sc: Scaffold,
    *,
    role: Role,
    slug: str,
    claim_exit: bool,
    seed_text: str | None,
    thinking_budget: int | None,
    preserve_thinking: bool = False,
) -> SessionPlan:
    """The session of a task of `role` on the statement `slug`. `claim_exit`: the hole's statement was not claimed
    false before (the claimed-false exit is once per statement); `seed_text`: the file the task starts from;
    `preserve_thinking`: the spec's bench arm (off unless it says so)."""
    sol, neg = prompts.solution_path(slug), prompts.disproof_path(slug)
    sw = steps.switches(sc)
    outline: OutlinePlan | None = None
    hole: HolePlan | None = None
    false_exit: FalseExit | None = None
    claim = FalseExit(
        steps=sc.false_exit.steps,
        minutes=float(sc.false_exit.minutes),
        notes=sc.false_claim_notes,
        tokens=meter.token_cap(sc, sc.false_exit.minutes),
    )
    match role:
        case "outline":
            wn = sc.write_nudge
            outline = OutlinePlan(
                plan_step=sc.outline.plan_step,
                every=wn.every,
                churn_turns=wn.churn.turns,
                churn_tokens=wn.churn.tokens,
                churn_max=wn.churn.max,
                max_holes=sc.outline.max_holes,
                seed_code=watches.code_of(seed_text) if seed_text else None,
            )
            first = prompts.outline_first_edit(sc, slug)
        case "hole":
            hole = HolePlan(
                progress_steps=sc.session.progress_steps,
                drop_min_tokens=sc.drop_switch.min_tokens,
                drop_fall=sc.drop_switch.fall,
            )
            first = prompts.first_edit(sc, slug)
            if claim_exit:  # the claimed-false exit is a hole task's, once per statement
                false_exit = claim
        case "rest":
            hole = HolePlan(
                progress_steps=sc.session.progress_steps,
                drop_min_tokens=sc.drop_switch.min_tokens,
                drop_fall=sc.drop_switch.fall,
            )
            first = prompts.first_edit(sc, slug)
        case _:
            assert_never(role)
    return SessionPlan(
        sc=sc,
        role=role,
        slug=slug,
        targets=(sol, neg),
        first_edit_step=sc.session.first_edit_step,
        first_edit_again=True,
        loop_guard=True,
        resume=prompts.resume(sc, "machine_stop"),
        first_edit=first,
        model_options=model_options(sc, thinking_budget, preserve_thinking),
        opencode_version=sc.opencode.version,
        keep_tokens=sc.opencode.keep_tokens,
        preempt_wait_cap_s=float(sc.preempt_wait_cap_min) * 60,
        collect=COLLECT,
        meta={"scaffold": sc.scaffold, "playbook": PLAYBOOK},
        recipe=Recipe(
            path_in_home=(KNOWLEDGE_BIN,), env=dict(SHELL_TIMEOUT_ENV), sinkhole=SINKHOLE, hold_preempted=HOLD_PREEMPTED
        ),
        outline=outline,
        hole=hole,
        false_exit=false_exit,
        reread_repeats=sc.reread_repeats,
        step=StepPlan(
            stray_watch=sw.stray_watch,
            budget=steps.budget_tokens(thinking_budget),
            box=sw.continuation and role in ("hole", "rest"),
        ),
    )


# ----------------------------------------------------------------------------- one call of the session


class LoopWatch(Protocol):
    """The harness's loop watch, as the re-read nudge takes over its slot."""

    signature: str | None
    hit_at: int
    repeats: int
    steps: int


class Segment(Protocol):
    """The harness's segment runner (`loop.run_segment` with the session's timing): one opencode invocation, polled
    with `nudge` and `loop`; returns the segment's record."""

    def __call__(self, cmd: list[str], raw: Path, left: float, /, **kw: Any) -> dict[str, Any]: ...


@dataclass
class TaskSession:
    """One call of the harness's session for a task (a fresh one per call, as the harness makes it): the prompts it
    sends, the round-1 watch, and the segment wrapper. The watches' state lives in the task's evidence folder `raw`,
    so a later call goes on where this one stopped."""

    plan: SessionPlan
    raw: Path
    host: Host
    rules: OutlineRules | None = None  # the outline check's rules (the outline task's finish needs them)
    log: Callable[[str], None] = print
    token_cap: int | None = None  # v28: this call's round's cap in completion tokens (None: no token cap)
    retry: bool = False  # this call runs a round again that the endpoint consumed (its tokens count from the retry)
    # v29: the session's compactions by its id (`compactions.from_db`), which the token cap counts too
    compactions: Callable[[str], list[compactions.Compaction] | None] | None = None
    prompts: watches.Prompts = field(init=False)
    loop_kind: LoopKind = field(init=False, default="loop")
    false_watch: watches.FalseClaimWatch | None = field(init=False, default=None)
    reread_watch: watches.RereadWatch | None = field(init=False, default=None)
    stray_watch: steps.StrayWatch | None = field(init=False, default=None)
    box_watch: steps.BoxWatch | None = field(init=False, default=None)
    token_watch: meter.TokenWatch | None = field(init=False, default=None)
    _box_checked: bool = field(init=False, default=False)
    _stray_text: Message | None = field(init=False, default=None)
    _loop_saved: tuple[str, LoopKind] | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        p = self.plan
        self.prompts = watches.Prompts(resume=p.resume, first_edit=p.first_edit, loop=p.sc.texts.text("loop"))
        events = self.events
        if p.false_exit is not None:
            self.false_watch = watches.FalseClaimWatch(
                self.raw,
                events,
                p.targets[1],
                p.false_exit.steps,
                p.false_exit.minutes,
                self.host,
                watches.claim_reader(p.false_exit.notes),
                tokens=p.false_exit.tokens,
                count=self._tokens_from if p.false_exit.tokens is not None else None,
            )
        size = events.stat().st_size if events.exists() else 0
        self.reread_watch = watches.RereadWatch(events, p.reread_repeats, size, self.host)
        if self.token_cap is not None:  # v28
            if p.sc.budget_unit is None:
                raise SessionError(f"scaffold {p.sc.scaffold} counts no tokens: its rounds have no token cap")
            u = p.sc.budget_unit
            if u.compactions and self.compactions is None:
                raise SessionError(f"scaffold {p.sc.scaffold} counts compactions: its token cap needs their reader")
            reader = self.compactions if u.compactions else None
            self.token_watch = meter.TokenWatch(
                self.raw, events, self.token_cap, meter.per_s(u), retry=self.retry, reader=reader
            )
        if p.step.stray_watch:  # v24
            self.stray_watch = steps.StrayWatch(self.raw, events, size, p.step.budget, send=True, now=self.host.now())

    @property
    def events(self) -> Path:
        return self.raw / "events.jsonl"

    def _tokens_from(self, offset: int) -> int:
        """v28: the completion tokens of this session's events from byte `offset` (`meter.tokens_from`)."""
        u = self.plan.sc.budget_unit
        assert u is not None
        return meter.tokens_from(self.events, offset, meter.per_s(u))

    @property
    def texts(self) -> watches.Texts:
        return watches.Texts(sc=self.plan.sc, slug=self.plan.slug)

    def loop_message(self, signature: str, count: int) -> Message:
        """The loop message the harness sends now: `prompts.loop` filled (the harness fills it with `str.format`)."""
        match self.loop_kind:
            case "loop":
                return prompts.loop(self.plan.sc, signature, count)
            case "reread-nudge":
                return prompts.reread(self.plan.sc, signature, count)
            case "stray-nudge":
                if self._stray_text is None:
                    raise SessionError("the stray-action message is sent only after the stray watch fired")
                return self._stray_text
            case _:
                assert_never(self.loop_kind)

    def first_edit_watcher(self, events: Path, step: int) -> watches.FirstEditWatch:
        """The round-1 watch the harness polls (from the first-edit step on)."""
        p = self.plan
        common: dict[str, Any] = {
            "raw": self.raw,
            "host": self.host,
            "prompts_": self.prompts,
            "texts": self.texts,
            "targets": p.targets,
        }
        match p.role:
            case "outline":
                o = p.outline
                assert o is not None
                if self.rules is None:
                    raise SessionError("an outline task's session needs the outline check's rules")
                finish = watches.Finish(max_holes=o.max_holes, rules=self.rules, seed_code=o.seed_code)
                return watches.OutlineWatch(
                    events,
                    step,
                    o.plan_step,
                    every=o.every,
                    churn_turns=o.churn_turns,
                    churn_tokens=o.churn_tokens,
                    churn_max=o.churn_max,
                    finish=finish,
                    **common,
                )
            case "hole" | "rest":
                h = p.hole
                assert h is not None
                return watches.DropWatch(
                    events, step, h.progress_steps, min_tokens=h.drop_min_tokens, fall=h.drop_fall, **common
                )
            case _:
                assert_never(p.role)

    def segment(self, run: Segment) -> Segment:
        """The harness's segment runner wrapped with the task's watches (the outline's finish outermost, so it sees
        its own watch's firing)."""
        inner = self._watched(run)
        match self.plan.role:
            case "outline":
                return self._finishing(inner)
            case "hole" | "rest":
                return inner
            case _:
                assert_never(self.plan.role)

    def _watched(self, run: Segment) -> Segment:
        """The claimed-false exit ends the session (the segment comes back as a cap reached, `false_exit`, so the
        harness neither resumes nor nudges), and so does v28's token cap (`tokens`); the re-read nudge becomes the
        round's loop message (the harness's loop watch is handed the signature, its text swapped for one message)."""

        def segment(cmd: list[str], raw: Path, left: float, /, **kw: Any) -> dict[str, Any]:
            if self._loop_saved is not None:  # the re-read text was for one message only
                self.prompts.loop, self.loop_kind = self._loop_saved
                self._loop_saved = None
            loopw: LoopWatch | None = kw.get("loop")
            loop_free = loopw is not None and loopw.signature is None
            rr = self.reread_watch if (self.reread_watch is not None and loop_free) else None
            sw = self.stray_watch
            if sw is not None:
                sw.send = loop_free and sw.hit is None  # the loop message's slot; else the watch only records
            tw = self.token_watch
            ws: list[watches.Watch] = [w for w in (self.false_watch, self.step_box(), tw, sw, rr) if w is not None]
            if not ws:
                return run(cmd, raw, left, **kw)
            gate = watches.Gate(kw.get("nudge"), ws)
            kw["nudge"] = gate
            seg = run(cmd, raw, left, **kw)
            if gate.fired is not None and gate.fired is self.false_watch:
                seg.pop("first_edit_nudge", None)
                seg.update(timed_out=True, cap="false_exit", false_exit=True)
                self.log("the step was claimed false and its disproof did not check in time; ending the session")
            elif gate.fired is not None and gate.fired is tw and tw is not None:
                seg.pop("first_edit_nudge", None)
                seg.update(timed_out=True, cap=meter.TOKEN_CAP, token_cap=tw.fired)
                self.log(f"the round reached its token cap ({tw.total:,} of {tw.cap:,} completion tokens); ending it")
            elif gate.fired is not None and gate.fired is self.box_watch and self.box_watch is not None:
                seg.pop("first_edit_nudge", None)
                seg.update(timed_out=True, cap="box", box=self.box_watch.fired)
                self.log(f"round 1 reached its box ({self.box_watch.box_min:g} model minutes); ending it for our check")
            elif gate.fired is not None and gate.fired is sw and sw is not None and seg.get("first_edit_nudge"):
                assert loopw is not None and sw.hit is not None
                seg.pop("first_edit_nudge", None)
                loopw.signature, loopw.hit_at, loopw.repeats = f"stray {sw.hit['pattern']}", loopw.steps, 1
                self._stray_text = prompts.stray_nudge(self.plan.sc, self.plan.role, self.plan.slug, sw.hit["action"])
                self._loop_saved = (self.prompts.loop, self.loop_kind)
                # the harness fills the loop text with `str.format`: the message's own braces are kept as they are
                self.prompts.loop = self._stray_text.text.replace("{", "{{").replace("}", "}}")
                self.loop_kind = "stray-nudge"
                seg.update(loop_nudge=True, stray_nudge=sw.record())
                self.log(f"the thinking was cut and the next call was off the task ({sw.hit['pattern']}): goal sent")
            elif gate.fired is not None and gate.fired is rr and rr is not None and seg.get("first_edit_nudge"):
                assert loopw is not None and rr.signature is not None
                seg.pop("first_edit_nudge", None)
                loopw.signature, loopw.hit_at, loopw.repeats = rr.signature, loopw.steps, rr.repeats
                self._loop_saved = (self.prompts.loop, self.loop_kind)
                self.prompts.loop, self.loop_kind = self.plan.sc.texts.text("reread-nudge"), "reread-nudge"
                seg.update(loop_nudge=True, reread_nudge=rr.record())
                self.reread_watch = None  # once per session call (the loop message: once a round)
            return seg

        return segment

    def step_box(self) -> steps.BoxWatch | None:
        """v24: round 1's box (a hole or in-place task), made at this call's first segment, when the harness has put
        the round on record (a follow-up round's run.json names it, so none is made for one)."""
        if not self._box_checked:
            self._box_checked = True
            if self.plan.step.box and steps.round_of(self.raw) == 1:
                self.box_watch = steps.BoxWatch(self.raw, self.events, self.plan.targets[0], self.host)
        return self.box_watch

    def _finishing(self, inner: Segment) -> Segment:
        """The outline's finish: when the outline watch stopped the segment for the green outline, the segment comes
        back as a cap reached (`outline_green`), so the harness neither resumes nor nudges and the round is checked;
        ~/NOTES.md is written when the model wrote none."""

        def segment(cmd: list[str], raw: Path, left: float, /, **kw: Any) -> dict[str, Any]:
            w = kw.get("nudge")
            seg = inner(cmd, raw, left, **kw)
            if not isinstance(w, watches.OutlineWatch):
                return seg
            if seg.get("first_edit_nudge") and w.reason == "outline_green" and w.green_record and not w.still_green():
                # the file moved between the watch's check and the stop: no cap; the session goes on
                self.prompts.first_edit = prompts.go_on(self.plan.sc, self.plan.slug)
                return seg
            if (
                not seg.get("first_edit_nudge")
                and not seg.get("timed_out")
                and seg.get("exit") == 0
                and not seg.get("suspend_interrupted")
                and not seg.get("gateway_interrupted")
                and w.final_green()
            ):
                seg["first_edit_nudge"] = True  # the model ended right after the green check
            if seg.get("first_edit_nudge") and w.reason == "outline_green" and w.green_record:
                rec = dict(w.green_record)
                seg.pop("first_edit_nudge", None)
                seg.update(timed_out=True, cap="outline_green", outline_green=rec)
                self.log(
                    f"the outline passed p2m-check at step {rec['check_step']} ({rec['holes']} `sorry`); "
                    "ending round 1 for our check"
                )
                self.write_report(rec, w.sol)
            return seg

        return segment

    def write_report(self, rec: dict[str, Any], sol: str) -> bool:
        """~/NOTES.md from the scaffold when the model wrote none (never over the model's own)."""
        try:
            if self.host.exists("home", watches.NOTES):
                return False
            self.host.write(
                "home",
                watches.NOTES,
                OUTLINE_REPORT.format(step=rec.get("check_step"), holes=rec.get("holes"), sol=sol),
            )
            return True
        except (OSError, ValueError) as e:  # a report never costs the round
            self.log(f"NOTES.md not written ({type(e).__name__})")
            return False
