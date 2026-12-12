# SPDX-License-Identifier: Apache-2.0
"""The scaffold: one complete declaration of everything a proving task's settings decide.

A scaffold is a JSON file under `data/scaffolds/`, checked against `data/scaffold.schema.json` when it is loaded:
every key is required and no other key is allowed, so a setting can never come from a default in code. Its `texts`
pin every text its messages are rendered from by file and sha256; loading reads them and fails when one is missing or
changed (`templates.load`). The package knows one scaffold, v22. RULES.md (part "Runtime") gives the reason for each
setting; the code names the setting.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from typing import Any, Literal, assert_never, get_args

import jsonschema

from prove2me_agent.runtime import templates
from prove2me_agent.runtime.templates import MESSAGE_KINDS, MessageKind, Texts

ScaffoldName = Literal["v22"]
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
class Outline:
    plan_step: int
    main_max_lines: int
    helper_max_lines: int
    max_lines: int
    max_holes: int
    salvage_tries: int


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


@dataclass(frozen=True, kw_only=True)
class Scaffold:
    scaffold: ScaffoldName
    claim_kind: str
    harness_min: str
    opencode: Opencode
    model_options: dict[str, Any]
    messages: dict[MessageKind, str]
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


def schema() -> dict[str, Any]:
    raw = resources.files("prove2me_agent.runtime").joinpath("data", "scaffold.schema.json").read_text("utf-8")
    return json.loads(raw)


def _file(name: ScaffoldName) -> str:
    match name:
        case "v22":
            return "v22.json"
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
        outline=Outline(**o),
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
    )


def declaration(name: ScaffoldName) -> dict[str, Any]:
    """The scaffold's declaration as written (data/scaffolds/<name>.json)."""
    raw = resources.files("prove2me_agent.runtime").joinpath("data", "scaffolds", _file(name)).read_text("utf-8")
    return json.loads(raw)


def load(name: ScaffoldName) -> Scaffold:
    """The scaffold `name`, validated."""
    return from_dict(declaration(name))
