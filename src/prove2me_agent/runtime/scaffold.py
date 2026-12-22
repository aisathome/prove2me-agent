# SPDX-License-Identifier: Apache-2.0
"""The scaffold: one complete declaration of everything a proving task's settings decide.

A scaffold is a JSON file under `data/scaffolds/`, checked against `data/scaffold.schema.json` when it is loaded:
every key is required and no other key is allowed, so a setting can never come from a default in code. Its `texts`
pin every text its messages are rendered from by file and sha256; loading reads them and fails when one is missing or
changed (`templates.load`). The package knows eight scaffolds, v22 to v29; v23 and v24 are each the one before plus
the features its declaration turns on (each one a key that the earlier ones declare off), v25 is v23 with two of
v24's features on (`resume` and `depth_first`) and every other key v23's, and v26 is v25 with three rules of its own
for moderate-hard leaves (`first_step_stop` applied, `step_floors`, `first_outline_stop`) and a fourth it declares
off (`sorry_fix_stop`, kept for an A/B); v27 is v26 with a step's tries scoped to the trial (`try_scope`), the
earlier trials' outline records in the outline's prompt (`earlier_outlines`), no pre-check patch for a moderate leaf
(`precheck_patch.verdicts_by_class`) and the leaf's definitions in the pre-check's prompt (`precheck_defs`); v28 is v27
with its caps counted in completion tokens (`budget_unit`, `runtime/meter.py`) and the texts that state them; v29 is
v28 with a compaction's completion tokens counted too and a retried round's minutes counted once (`budget_unit`'s
`compactions` and `retry_own_min`). RULES.md
(part "Runtime") gives the reason for each setting; the code names the setting.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from typing import Any, Literal, assert_never, get_args

import jsonschema

from prove2me_agent.runtime import templates
from prove2me_agent.runtime.templates import MESSAGE_KINDS, OPTIONAL_KINDS, MessageKind, Texts

ScaffoldName = Literal["v22", "v23", "v24", "v25", "v26", "v27", "v28", "v29"]
SCAFFOLDS: tuple[ScaffoldName, ...] = get_args(ScaffoldName)


class ScaffoldError(ValueError):
    """A scaffold declaration that does not load: unknown, not valid against the schema, or a text that is missing
    or does not match its pin."""


@dataclass(frozen=True, kw_only=True)
class Opencode:
    version: str
    keep_tokens: int


@dataclass(frozen=True, kw_only=True)
class Session:
    first_edit_step: int
    progress_steps: int


@dataclass(frozen=True, kw_only=True)
class Check:
    build_timeout_s: int
    error_lines: int
    hole_lines: int


@dataclass(frozen=True, kw_only=True)
class SourceExtract:
    """A lemma hole whose extracted statement does not round-trip is cut out by its source text (v23)."""

    strip_private: bool  # the hole's context module drops `private` from the outline's definitions


@dataclass(frozen=True, kw_only=True)
class HypCarry:
    """Each extracted lemma restates every leaf hypothesis (and local `set ... with` equation) on its variables (v23).
    An outline text that does not is sent back as a fix round, for at most `texts` distinct texts per task."""

    texts: int
    shown: int  # missing hypotheses named in the fix message


@dataclass(frozen=True, kw_only=True)
class Outline:
    plan_step: int
    main_max_lines: int
    helper_max_lines: int
    max_lines: int
    max_holes: int
    salvage_tries: int
    # extraction's own features (declared at the top level of the scaffold; carried here for the outline check)
    source_extract: SourceExtract | None
    hyp_carry: HypCarry | None


@dataclass(frozen=True, kw_only=True)
class Churn:
    turns: int
    tokens: int
    max: int


@dataclass(frozen=True, kw_only=True)
class WriteNudge:
    every: int
    churn: Churn


@dataclass(frozen=True, kw_only=True)
class DropSwitch:
    min_tokens: int
    fall: float


@dataclass(frozen=True, kw_only=True)
class StepsMinutes:
    steps: int
    minutes: int


@dataclass(frozen=True, kw_only=True)
class PlanRepair:
    depth: int
    max: int


@dataclass(frozen=True, kw_only=True)
class ShortRound:
    frac: float
    errors: int


@dataclass(frozen=True, kw_only=True)
class LemmaBudget:
    outlines: int
    hours: float


@dataclass(frozen=True, kw_only=True)
class AsmRepair:
    steps: int
    minutes: int
    tries: int


@dataclass(frozen=True, kw_only=True)
class StepPrecheck:
    max_tokens: int
    thinking: int
    timeout_s: int
    max_steps: int


PrecheckVerdict = Literal["false", "doubtful"]
ClaimNotes = Literal["first_line", "anywhere"]


@dataclass(frozen=True, kw_only=True)
class PrecheckPatch:
    """A step the pre-check rates one of `verdicts` sends its reason back to the outline as a patch round (v23).
    `by_class` (v27): the verdicts for a leaf of that rubric class instead; an empty tuple patches nothing (the
    pre-check then orders the first tasks only, as in v22)."""

    verdicts: tuple[PrecheckVerdict, ...]
    by_class: Mapping[str, tuple[PrecheckVerdict, ...]]  # rubric class -> its verdicts (the schema names the classes)

    def verdicts_of(self, rubric_class: object) -> tuple[PrecheckVerdict, ...]:
        """The verdicts that patch a leaf of `rubric_class` (none or a class not listed: `verdicts`)."""
        if isinstance(rubric_class, str) and rubric_class in self.by_class:
            return self.by_class[rubric_class]
        return self.verdicts


@dataclass(frozen=True, kw_only=True)
class PrecheckDefs:
    """v27: the step pre-check's prompt shows the leaf's definitions, at most `chars` characters (`holes.precheck`)."""

    chars: int


@dataclass(frozen=True, kw_only=True)
class ActiveCeiling:
    """A round's ceiling on awake time: max(`factor` x the time cap, the cap + `plus_min`). `exclude_queue`: the time a
    step waits for the model's first chunk (the gateway's queue) is not counted, with raw awake time still bounded at
    `backstop` x the cap."""

    factor: float
    plus_min: int
    exclude_queue: bool
    backstop: float


@dataclass(frozen=True, kw_only=True)
class Extension:
    """Past the plan's case cap, up to `total_gpu_h` in all, for the newest outline's open steps when exactly one step
    is left open, at least `proved_frac` of its steps are proved, or its riskiest step is (v23). Proved: by a hole or
    in-place task, never by the outline's pre-pass."""

    total_gpu_h: float
    proved_frac: float
    riskiest_min: float  # v24: the riskiest step's proof counts only when its task took this many model minutes
    max_left: int | None  # v24: `proved_frac` counts only with at most this many steps left (None: any)


@dataclass(frozen=True, kw_only=True)
class SecondTry:
    """A failed step's second try: `blank` (a fresh task on an empty file, v22) or `ab`, a seeded coin per step between
    a short re-decomposition (arm A) and a fresh session seeded with the first try's file and notes (arm B), both
    capped at `minutes`."""

    mode: Literal["blank", "ab"]
    minutes: int | None
    seed: str | None


@dataclass(frozen=True, kw_only=True)
class DepthGate:
    """A first outline that finished in under `minutes` model minutes with at most `max_lemmas` lemma steps is logged
    (measurement only)."""

    minutes: float
    max_lemmas: int


@dataclass(frozen=True, kw_only=True)
class FixRounds:
    rounds: int
    steps: int
    minutes: int


# A switch a declaration may turn on before the module that runs it is built: a plan of a scaffold that turns one on
# is not posted (`post.plan`), so no trial records one scaffold's name over another's behaviour. The change that
# builds a switch takes its name out.
UNBUILT: frozenset[str] = frozenset()  # every switch a shipped scaffold declares is built


def unbuilt(s: Scaffold) -> list[str]:
    """The switches `s` turns on that no module runs yet (`UNBUILT`), sorted."""
    return sorted(k for k in UNBUILT if getattr(s, k))


@dataclass(frozen=True, kw_only=True)
class OutlineCap:
    """v24: the leaf's first outline's caps at most (`first_min` model minutes in round 1, `fix_rounds` fix rounds of
    `fix_min`), set when its task is posted; its children keep the plan's caps (`leaf_caps`). A repair outline's
    round 1 at most `repair_min`."""

    first_min: int
    fix_rounds: int
    fix_min: int
    repair_min: int

    def cut(self, caps: Mapping[str, Any], minutes: int) -> dict[str, Any]:
        """`caps` with round 1 at most `minutes`, the fix rounds at most `fix_rounds` of at most `fix_min`."""
        return {
            **caps,
            "minutes": min(int(caps.get("minutes") or minutes), minutes),
            "fix_rounds": min(int(caps.get("fix_rounds") or 0), self.fix_rounds),
            "fix_minutes": min(int(caps.get("fix_minutes") or self.fix_min), self.fix_min),
        }


StepOrder = Literal["outline", "shortest"]


@dataclass(frozen=True, kw_only=True)
class FirstStepStop:
    """v26 (rule E): a moderate-hard leaf whose first step of the trial failed its first try, with no step of the
    trial proved, ends (`holes.decide.first_step_rule`), unless the step was shown or said false and `falsity_min`
    minutes are free (one plan repair), its round 1 had under `fair_min` minutes, or the awake ceiling cut it under
    `ceiling_min` model minutes (v23's second try). `apply` false (v23, v25): the decision is v23's and the rule line
    only says what the rule would have done."""

    apply: bool
    falsity_min: int
    fair_min: int
    ceiling_min: float


@dataclass(frozen=True, kw_only=True)
class StepFloors:
    """v26: round 1's minutes at least, for a moderate-hard leaf's step task the reserve cuts: `first_min` for the
    leaf's first step of the trial, `later_min` for any later one (`holes.budget.clamp`)."""

    first_min: int
    later_min: int


TryScope = Literal["env", "trial"]


@dataclass(frozen=True, kw_only=True)
class EarlierOutlines:
    """v27: an outline's first prompt says what the earlier trials' outline tasks of the leaf recorded
    (`holes.seed.earlier_outlines`, `prompts`): the newest `tasks` of them that kept notes or a reason; of each, the
    last `reasons` reasons our check gave (`reason_chars` characters each) and its notes (`notes_chars`); the whole
    section at most `chars` characters, the oldest task dropped first."""

    tasks: int
    reasons: int
    reason_chars: int
    notes_chars: int
    chars: int


BudgetCount = Literal["completion_tokens"]


@dataclass(frozen=True, kw_only=True)
class BudgetUnit:
    """v28: a task's caps count `count` (completion tokens: output plus reasoning), `tokens_per_min` of them per
    budget-minute; every cap key keeps its number, read in budget-minutes. The model's own time still ends a round at
    `time_backstop` x its budget-minutes, and a leaf at `time_backstop` x its case cap in GPU-hours (`meter.py`).
    v29 turns on `compactions` (opencode's compaction requests count, which no step event reports) and `retry_own_min`
    (a retried round's model minutes are its retry's, not the round's from its first start); v28 declares both off."""

    count: BudgetCount
    tokens_per_min: int
    time_backstop: int  # a whole multiple (the schema's `multipleOf`), so a round's time cap is whole minutes
    compactions: bool  # v29: a compaction request's completion tokens count too (`meter.compaction_tokens`)
    retry_own_min: bool  # v29: a retried round records its retry's model minutes only (`rounds.verdict`)


@dataclass(frozen=True, kw_only=True)
class Resume:
    """v24: a leaf an earlier trial ran starts from that trial's record (`holes/resume.py`): the earlier outline with
    the most steps a model proved is adopted when it has at least `min_proved` of them and no false step; else a
    fresh outline is told which steps failed and why. A failed step's try keeps Lean's first errors (`errors_max`
    characters) for it."""

    min_proved: int
    errors_max: int


@dataclass(frozen=True, kw_only=True)
class Post:
    """What a poster reads to make a leaf's first (outline) task (`post/`): the statement index export the scaffold
    runs on, whether a leaf is looked up in it when the plan does not say, and round 1's and the fix rounds' caps
    when the plan gives none."""

    statement_index: str
    index: bool
    round1: StepsMinutes
    fix: FixRounds


@dataclass(frozen=True, kw_only=True)
class Scaffold:
    scaffold: ScaffoldName
    claim_kind: str
    harness_min: str
    opencode: Opencode
    model_options: Mapping[str, Any]
    messages: Mapping[MessageKind, str]
    texts: Texts
    session: Session
    check: Check
    outline: Outline
    write_nudge: WriteNudge
    drop_switch: DropSwitch
    reread_repeats: int
    false_exit: StepsMinutes
    disproof_after_refusal: StepsMinutes
    plan_repair: PlanRepair
    offer_proved_max: int
    fix_while_falling_extra: int
    short_round_unscored: ShortRound
    almost_done_gaps: int
    lemma_budget: LemmaBudget
    asm_repair: AsmRepair
    preempt_wait_cap_min: int
    step_precheck: StepPrecheck
    reserve_min_task_min: int
    lemmas_beside_inplace: bool  # lemma steps start beside the in-place task even when it is the riskiest step
    precheck_patch: PrecheckPatch | None
    false_claim_notes: ClaimNotes  # where NOTES.md's claim that the step is false may stand
    active_ceiling: ActiveCeiling
    extension: Extension | None
    second_try: SecondTry
    rule_log: bool  # every v23 rule that fires writes a line to the leaf's ledger (`holes/rules.py`)
    depth_gate: DepthGate | None
    # v24's step execution (session, rounds, watches; each off before v24)
    budget_exit_message: bool  # the thinking budget's exit message in the model's own voice
    stray_action_watch: bool  # steps in a row off the workspace, Lean and the check get the goal back
    step_continuation: bool  # a step that ends its box with a compiling file is continued from it, not restarted
    resume: Resume | None
    # v24's leaf rules (holes/decide.py, holes/budget.py, holes/tasks.py, post/plan.py; each off before v24)
    stop_loss: bool  # a failed first step with no file to continue from ends the leaf; no unseeded retry or outline
    depth_first: bool  # a leaf's follow-up tasks at its trial's band, ahead of every first task
    sibling_reserve_min: int  # kept for each untried sibling before a task is funded past its round 1
    step_order: StepOrder  # after the riskiest: the outline's order, or the shortest statement first
    outline_cap: OutlineCap | None
    # v26's rules, for moderate-hard leaves (holes/decide.py, holes/budget.py, holes/after.py, rounds.py)
    first_step_stop: FirstStepStop | None  # after a failed first step: end, one falsity repair, or a fair second try
    step_floors: StepFloors | None  # round 1 at least this when the reserve cuts a step task
    first_outline_stop: int | None  # model minutes after which a leaf with no accepted outline gets no new one
    sorry_fix_stop: bool  # no fix round after a round refused for `sorry` alone (fix rounds follow Lean's errors)
    # v27's features, for every leaf (holes/ledger.py, holes/state.py, holes/seed.py, prompts.py)
    try_scope: TryScope  # whose tries a step's status and try number count: the environment's, or this trial's
    earlier_outlines: EarlierOutlines | None  # the earlier trials' outline records in an outline's prompt
    precheck_defs: PrecheckDefs | None  # the leaf's definitions in the step pre-check's prompt
    # v28's feature (meter.py, session.py, rounds.py, holes/budget.py, prompts.py): what the caps count
    budget_unit: BudgetUnit | None  # None: model minutes; else completion tokens per budget-minute
    post: Post


def schema() -> dict[str, Any]:
    raw = resources.files("prove2me_agent.runtime").joinpath("data", "scaffold.schema.json").read_text("utf-8")
    return json.loads(raw)


def _file(name: ScaffoldName) -> str:
    match name:
        case "v22":
            return "v22.json"
        case "v23":
            return "v23.json"
        case "v24":
            return "v24.json"
        case "v25":
            return "v25.json"
        case "v26":
            return "v26.json"
        case "v27":
            return "v27.json"
        case "v28":
            return "v28.json"
        case "v29":
            return "v29.json"
        case _:
            assert_never(name)


def from_dict(doc: dict[str, Any]) -> Scaffold:
    """A scaffold from its declaration, with its texts read; raises ScaffoldError when it is not valid against the
    schema, or a text's file is missing or does not match its sha256."""
    try:
        jsonschema.Draft202012Validator(schema()).validate(doc)  # pyright: ignore[reportUnknownMemberType]
    except jsonschema.ValidationError as e:
        where = "/".join(map(str, e.absolute_path)) or "<root>"
        raise ScaffoldError(f"scaffold declaration, at {where}: {e.message}") from None
    try:
        texts = templates.load(doc["scaffold"], doc["texts"])
    except templates.TemplateError as e:
        raise ScaffoldError(str(e)) from None
    if doc["budget_unit"] is not None and doc["step_continuation"]:
        raise ScaffoldError(
            f"scaffold {doc['scaffold']}: a token budget (`budget_unit`) with v24's step box and continuation "
            f"(`step_continuation`) is not built: the box counts model minutes"
        )
    shows = doc["precheck_defs"] is not None
    if ("defs" in templates.fields(texts.text("precheck"))) != shows or ("precheck-defs" in texts.by_name) != shows:
        raise ScaffoldError(
            f"scaffold {doc['scaffold']}: `precheck_defs`, the pre-check text's {{defs}} field and the text "
            f"precheck-defs go together"
        )
    o, w = doc["outline"], doc["write_nudge"]
    return Scaffold(
        scaffold=doc["scaffold"],
        claim_kind=doc["claim_kind"],
        harness_min=doc["harness_min"],
        opencode=Opencode(**doc["opencode"]),
        model_options=dict(doc["model_options"]),
        messages={
            kind: doc["messages"][kind]
            for kind in MESSAGE_KINDS
            if kind in doc["messages"] or kind not in OPTIONAL_KINDS  # the schema requires every other kind
        },
        texts=texts,
        session=Session(**doc["session"]),
        check=Check(**doc["check"]),
        outline=Outline(
            **o,
            source_extract=SourceExtract(**se) if (se := doc["source_extract"]) is not None else None,
            hyp_carry=HypCarry(**hc) if (hc := doc["hyp_carry"]) is not None else None,
        ),
        write_nudge=WriteNudge(every=w["every"], churn=Churn(**w["churn"])),
        drop_switch=DropSwitch(**doc["drop_switch"]),
        reread_repeats=doc["reread_nudge"]["repeats"],
        false_exit=StepsMinutes(**doc["false_exit"]),
        disproof_after_refusal=StepsMinutes(**doc["disproof_after_refusal"]),
        plan_repair=PlanRepair(**doc["plan_repair"]),
        offer_proved_max=doc["offer_proved"]["max"],
        fix_while_falling_extra=doc["fix_while_falling"]["extra"],
        short_round_unscored=ShortRound(**doc["short_round_unscored"]),
        almost_done_gaps=doc["almost_done"]["gaps"],
        lemma_budget=LemmaBudget(**doc["lemma_budget"]),
        asm_repair=AsmRepair(**doc["asm_repair"]),
        preempt_wait_cap_min=doc["preempt_pause"]["wait_cap_min"],
        step_precheck=StepPrecheck(**doc["step_precheck"]),
        reserve_min_task_min=doc["reserve_caps"]["min_task_min"],
        lemmas_beside_inplace=doc["lemmas_beside_inplace"],
        precheck_patch=PrecheckPatch(
            verdicts=tuple(pp["verdicts"]),
            by_class={str(k): tuple(v) for k, v in pp["verdicts_by_class"].items()},
        )
        if (pp := doc["precheck_patch"]) is not None
        else None,
        false_claim_notes=doc["false_claim_notes"],
        active_ceiling=ActiveCeiling(**doc["active_ceiling"]),
        extension=Extension(**ex) if (ex := doc["extension"]) is not None else None,
        second_try=SecondTry(
            mode=doc["second_try"]["mode"],
            minutes=doc["second_try"].get("minutes"),  # dispatch: ok (the schema requires it for `ab` only)
            seed=doc["second_try"].get("seed"),  # dispatch: ok (the schema requires it for `ab` only)
        ),
        rule_log=doc["rule_log"],
        depth_gate=DepthGate(**dg) if (dg := doc["depth_gate"]) is not None else None,
        budget_exit_message=doc["budget_exit_message"],
        stray_action_watch=doc["stray_action_watch"],
        step_continuation=doc["step_continuation"],
        resume=Resume(**rs) if (rs := doc["resume"]) is not None else None,
        stop_loss=doc["stop_loss"],
        depth_first=doc["depth_first"],
        sibling_reserve_min=doc["sibling_reserve_min"],
        step_order=doc["step_order"],
        outline_cap=OutlineCap(**oc) if (oc := doc["outline_cap"]) is not None else None,
        first_step_stop=FirstStepStop(**fs) if (fs := doc["first_step_stop"]) is not None else None,
        step_floors=StepFloors(**sf) if (sf := doc["step_floors"]) is not None else None,
        first_outline_stop=int(fo["model_min"]) if (fo := doc["first_outline_stop"]) is not None else None,
        sorry_fix_stop=doc["sorry_fix_stop"],
        try_scope=doc["try_scope"],
        earlier_outlines=EarlierOutlines(**eo) if (eo := doc["earlier_outlines"]) is not None else None,
        precheck_defs=PrecheckDefs(**pd) if (pd := doc["precheck_defs"]) is not None else None,
        budget_unit=BudgetUnit(
            count=bu["count"],
            tokens_per_min=int(bu["tokens_per_min"]),
            time_backstop=int(bu["time_backstop"]),
            compactions=bool(bu["compactions"]),
            retry_own_min=bool(bu["retry_own_min"]),
        )
        if (bu := doc["budget_unit"]) is not None
        else None,
        post=Post(
            statement_index=doc["post"]["statement_index"],
            index=doc["post"]["index"],
            round1=StepsMinutes(**doc["post"]["round1"]),
            fix=FixRounds(**doc["post"]["fix"]),
        ),
    )


def declaration(name: ScaffoldName) -> dict[str, Any]:
    """The scaffold's declaration as written (data/scaffolds/<name>.json)."""
    raw = resources.files("prove2me_agent.runtime").joinpath("data", "scaffolds", _file(name)).read_text("utf-8")
    return json.loads(raw)


@functools.cache
def load(name: ScaffoldName) -> Scaffold:
    """The scaffold `name`, validated. Read once per process: the package's files do not change under it, and every
    decision asks for its scaffold."""
    return from_dict(declaration(name))
