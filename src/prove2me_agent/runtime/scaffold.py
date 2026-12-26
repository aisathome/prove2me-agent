# SPDX-License-Identifier: Apache-2.0
"""The scaffold: one complete declaration of everything a proving task's settings decide.

A scaffold is a JSON file under `data/scaffolds/` (`vN.json`; the folder is the one list of the scaffolds that run):
its `base` (an earlier running scaffold, or `root`, `data/scaffold-root.json`) and the `changes` it makes to it, deep
merged (an object into an object, anything else replaced), with the keys it takes away (`remove`). `declaration`
resolves it to the complete declaration, which is checked against `data/scaffold.schema.json` when it is loaded: every
key is required and no other key is allowed, so a setting can never come from a default in code. The root gives every
key its value, a feature's off; a new feature key gets its off value there once, and no scaffold's file changes (each
running scaffold's resolved declaration is a committed snapshot, `tests/snapshots/test_scaffold_declarations.py`). Its
`texts` pin every text its messages are rendered from by file and sha256; loading reads them and fails when one is
missing or changed (`templates.load`). The package runs the scaffolds of that folder (`SCAFFOLDS`); each file's
`about` says what it changes, and `p2m-runtime scaffold show NAME` prints its resolved declaration.

A retired scaffold (`RETIRED`) is a name the records of earlier trials carry and no task may name any more: its
declaration, the texts only it pinned and the code of the features only it turned on are deleted (CONTRIBUTING.md,
"Retiring a scaffold"). The records that carry its name still read: nothing loads a scaffold by a name read from a
record. RULES.md (part "Runtime") gives the reason for each setting; the code names the setting.
"""

from __future__ import annotations

import copy
import functools
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Any, Literal, NewType, cast

import jsonschema

from prove2me_agent.runtime import templates
from prove2me_agent.runtime.templates import MESSAGE_KINDS, MessageKind, Texts

# A running scaffold's name: a file of `data/scaffolds/`. Only `name` (and the registry) makes one, so a value of this
# type was checked against the folder; every name read from a spec, a plan or the command line goes through `name`.
ScaffoldName = NewType("ScaffoldName", str)
ROOT = "root"  # the base of a lineage: `data/scaffold-root.json`, not a scaffold
_FILE = re.compile(r"^(v[0-9]+)\.json$")


class ScaffoldError(ValueError):
    """A scaffold declaration that does not load: unknown, retired, not valid against the schema, or a text that is
    missing or does not match its pin."""


def _data() -> Traversable:
    return resources.files("prove2me_agent.runtime").joinpath("data")


def _registry() -> tuple[ScaffoldName, ...]:
    """The scaffolds that run a task: the files of `data/scaffolds/`, by number. A file there that is not `vN.json`
    stops the import: the folder is the registry, and a stray file in it would be a scaffold nobody registered."""
    names: list[str] = []
    for f in _data().joinpath("scaffolds").iterdir():
        m = _FILE.match(f.name)
        if m is None:
            raise ScaffoldError(f"data/scaffolds/{f.name}: not a scaffold declaration (vN.json)")
        names.append(m.group(1))
    return tuple(ScaffoldName(n) for n in sorted(names, key=lambda n: int(n[1:])))


SCAFFOLDS: tuple[ScaffoldName, ...] = _registry()  # the scaffolds that run a task
# the scaffolds this package ran and no task may name any more; earlier trials' records still carry their names
RETIRED: frozenset[str] = frozenset({"v23", "v24", "v25", "v26"})


def unknown(name: object) -> str:
    """Why `name` is no scaffold a task may run: retired (`RETIRED`), or unknown to this package."""
    runs = ", ".join(SCAFFOLDS)
    if isinstance(name, str) and name in RETIRED:
        return f"scaffold {name!r} is retired (this package runs {runs})"
    return f"scaffold {name!r} is not a scaffold of this package (it runs {runs})"


def name(x: object) -> ScaffoldName:
    """`x` as a running scaffold's name; ScaffoldError (`unknown`: retired, or not a scaffold) for anything else."""
    if isinstance(x, str) and x in SCAFFOLDS:
        return ScaffoldName(x)
    raise ScaffoldError(unknown(x))


def known(x: object) -> bool:
    """`x` names a scaffold this package runs or ran (`RETIRED`): a proof's provenance in a submit task."""
    return isinstance(x, str) and (x in SCAFFOLDS or x in RETIRED)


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
class FirstStepStop:
    """v26 (rule E): a moderate-hard leaf whose first step of the trial failed its first try, with no step of the
    trial proved, ends (`holes.decide.first_step_rule`), unless the step was shown or said false and `falsity_min`
    minutes are free (one plan repair), its round 1 had under `fair_min` minutes, or the awake ceiling cut it under
    `ceiling_min` model minutes (v23's second try)."""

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
    runs on, whether a leaf is looked up in it when the plan does not say, round 1's and the fix rounds' caps
    when the plan gives none, and whether a first outline the leaf's case cap cuts keeps the plan's caps in
    `leaf_caps` for its children (`post.plan.within_case_cap`)."""

    statement_index: str
    index: bool
    round1: StepsMinutes
    fix: FixRounds
    cut_keeps_plan_caps: bool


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
    # v24's resume and depth-first order (holes/resume.py, holes/tasks.py; each off in v22)
    resume: Resume | None
    depth_first: bool  # a leaf's follow-up tasks at its trial's band, ahead of every first task
    # v26's rules, for moderate-hard leaves (holes/decide.py, holes/budget.py, holes/after.py, rounds.py)
    first_step_stop: FirstStepStop | None  # after a failed first step: end, one falsity repair, or a fair second try
    step_floors: StepFloors | None  # round 1 at least this when the reserve cuts a step task
    first_outline_stop: int | None  # model minutes after which a leaf with no accepted outline gets no new one
    # v27's features, for every leaf (holes/ledger.py, holes/state.py, holes/seed.py, prompts.py)
    try_scope: TryScope  # whose tries a step's status and try number count: the environment's, or this trial's
    earlier_outlines: EarlierOutlines | None  # the earlier trials' outline records in an outline's prompt
    precheck_defs: PrecheckDefs | None  # the leaf's definitions in the step pre-check's prompt
    # v28's feature (meter.py, session.py, rounds.py, holes/budget.py, prompts.py): what the caps count
    budget_unit: BudgetUnit | None  # None: model minutes; else completion tokens per budget-minute
    post: Post


def schema() -> dict[str, Any]:
    return json.loads(_data().joinpath("scaffold.schema.json").read_text("utf-8"))


def delta_schema() -> dict[str, Any]:
    return json.loads(_data().joinpath("scaffold-delta.schema.json").read_text("utf-8"))


def root() -> dict[str, Any]:
    """The root (`data/scaffold-root.json`): every key of a declaration but `scaffold`, each feature's off."""
    return json.loads(_data().joinpath("scaffold-root.json").read_text("utf-8"))


def written(n: ScaffoldName) -> dict[str, Any]:
    """Scaffold `n`'s file as written: its base, what it changes and why (`about`), checked against
    `data/scaffold-delta.schema.json`."""
    doc = json.loads(_data().joinpath("scaffolds", f"{n}.json").read_text("utf-8"))
    check_delta(doc)
    if doc["scaffold"] != n:
        raise ScaffoldError(f"data/scaffolds/{n}.json: names scaffold {doc['scaffold']!r}")
    return doc


def check_delta(doc: object) -> None:
    """ScaffoldError when `doc` is not a scaffold file's form (`data/scaffold-delta.schema.json`)."""
    try:
        jsonschema.Draft202012Validator(delta_schema()).validate(doc)  # pyright: ignore[reportUnknownMemberType]
    except jsonschema.ValidationError as e:
        where = "/".join(map(str, e.absolute_path)) or "<root>"
        raise ScaffoldError(f"scaffold file, at {where}: {e.message}") from None


def base_of(n: ScaffoldName) -> ScaffoldName | None:
    """The running scaffold `n` is written against; None for one written against the root."""
    b = written(n)["base"]
    return None if b == ROOT else name(b)


def _merge(base: Mapping[str, Any], changes: Mapping[str, Any], at: str) -> dict[str, Any]:
    out = dict(base)
    for k, v in changes.items():
        if k in base and isinstance(base[k], dict) and isinstance(v, dict):
            out[k] = _merge(cast(Mapping[str, Any], base[k]), cast(Mapping[str, Any], v), f"{at}/{k}")
        elif k in base and base[k] == v:
            raise ScaffoldError(f"{at}/{k}: the change is its base's value (a file states only what it changes)")
        else:
            out[k] = copy.deepcopy(v)
    return out


def _remove(doc: dict[str, Any], path: list[str], at: str) -> None:
    node: object = doc
    for k in path[:-1]:
        node = cast(dict[str, object], node).get(k) if isinstance(node, dict) else None
    if not isinstance(node, dict) or path[-1] not in node:
        raise ScaffoldError(f"{at}: removes {'/'.join(path)}, which its base does not have")
    del cast(dict[str, object], node)[path[-1]]


def resolve(doc: Mapping[str, Any]) -> dict[str, Any]:
    """The complete declaration of scaffold file `doc`: its base's (the root's, or a running scaffold's, resolved)
    with its changes merged and its removals made, `scaffold` first. Not yet checked against the full schema
    (`from_dict` does that); raises ScaffoldError for a file that is not of the form, a base that is no earlier
    running scaffold, a change to its base's own value or a removal of a key its base lacks."""
    check_delta(doc)
    n, b = str(doc["scaffold"]), str(doc["base"])
    removed = cast(list[list[str]], doc.get("remove") or [])  # dispatch: ok (most files remove nothing)
    if "scaffold" in cast(Mapping[str, Any], doc["changes"]) or ["scaffold"] in removed:
        raise ScaffoldError(f"scaffold {n}: its name is its file's `scaffold`, not a change")
    if b == ROOT:
        start = root()
    else:
        bn = name(b)
        if int(bn[1:]) >= int(n[1:]):
            raise ScaffoldError(f"scaffold {n}: its base {bn} is no earlier scaffold")
        start = declaration(bn)
        del start["scaffold"]
    out = _merge(start, cast(Mapping[str, Any], doc["changes"]), n)
    for path in removed:
        _remove(out, path, n)
    return {"scaffold": n, **out}


def changes(base: Mapping[str, Any], full: Mapping[str, Any]) -> tuple[dict[str, Any], list[list[str]]]:
    """What turns declaration `base` into `full` (both complete, `scaffold` aside): the changes `resolve` merges and
    the paths it removes. The inverse of `resolve`, for writing a scaffold's file from a complete draft."""
    ch: dict[str, Any] = {}
    rm: list[list[str]] = []

    def walk(a: Mapping[str, Any], b: Mapping[str, Any], at: list[str], out: dict[str, Any]) -> None:
        for k, v in b.items():
            if k == "scaffold" and not at:
                continue
            if k not in a:
                out[k] = copy.deepcopy(v)
            elif isinstance(a[k], dict) and isinstance(v, dict):
                sub: dict[str, Any] = {}
                walk(cast(Mapping[str, Any], a[k]), cast(Mapping[str, Any], v), [*at, k], sub)
                if sub:
                    out[k] = sub
            elif a[k] != v:
                out[k] = copy.deepcopy(v)
        rm.extend([*at, k] for k in a if k not in b and not (k == "scaffold" and not at))

    walk(base, full, [], ch)
    return ch, rm


# The texts the earlier trials' outline records are rendered with (`prompts._earlier_section`): a scaffold that shows
# them pins every one, and one that does not pins none; it also renders the texts of EARLIER_OUTLINE_USES, which
# other sections render too.
EARLIER_OUTLINE_TEXTS = (
    "prompt/earlier-outlines",
    "prompt/earlier-outline-accepted",
    "prompt/earlier-outline-refused",
    "prompt/earlier-outline-not-written",
    "prompt/earlier-outline-time-cap",
    "prompt/earlier-outline-notes",
)
EARLIER_OUTLINE_USES = ("prompt/rejected-row",)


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
    shows = doc["precheck_defs"] is not None
    if ("defs" in templates.fields(texts.text("precheck"))) != shows or ("precheck-defs" in texts.by_name) != shows:
        raise ScaffoldError(
            f"scaffold {doc['scaffold']}: `precheck_defs`, the pre-check text's {{defs}} field and the text "
            f"precheck-defs go together"
        )
    on = doc["earlier_outlines"] is not None
    odd = [t for t in EARLIER_OUTLINE_TEXTS if (t in texts.by_name) != on]
    odd += [t for t in EARLIER_OUTLINE_USES if on and t not in texts.by_name]
    if odd:
        raise ScaffoldError(
            f"scaffold {doc['scaffold']}: `earlier_outlines` and its texts go together: "
            + (f"it shows them, and {', '.join(odd)} is not pinned" if on else f"it is off, and pins {', '.join(odd)}")
        )
    o, w = doc["outline"], doc["write_nudge"]
    return Scaffold(
        scaffold=doc["scaffold"],
        claim_kind=doc["claim_kind"],
        harness_min=doc["harness_min"],
        opencode=Opencode(**doc["opencode"]),
        model_options=dict(doc["model_options"]),
        messages={kind: doc["messages"][kind] for kind in MESSAGE_KINDS},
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
        resume=Resume(**rs) if (rs := doc["resume"]) is not None else None,
        depth_first=doc["depth_first"],
        first_step_stop=FirstStepStop(**fs) if (fs := doc["first_step_stop"]) is not None else None,
        step_floors=StepFloors(**sf) if (sf := doc["step_floors"]) is not None else None,
        first_outline_stop=int(fo["model_min"]) if (fo := doc["first_outline_stop"]) is not None else None,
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
            cut_keeps_plan_caps=doc["post"]["cut_keeps_plan_caps"],
        ),
    )


@functools.cache
def _resolved(n: ScaffoldName) -> str:
    return json.dumps(resolve(written(n)))


def declaration(n: ScaffoldName) -> dict[str, Any]:
    """Scaffold `n`'s complete declaration, resolved from its file (`resolve`): what `scaffold show` prints. A fresh
    copy each call, so a caller may change it (a test's variant)."""
    return json.loads(_resolved(n))


@functools.cache
def load(n: ScaffoldName) -> Scaffold:
    """The scaffold `n`, validated. Read once per process: the package's files do not change under it, and every
    decision asks for its scaffold."""
    return from_dict(declaration(n))
