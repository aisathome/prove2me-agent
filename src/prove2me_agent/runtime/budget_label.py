# SPDX-License-Identifier: Apache-2.0
"""A model task's public `budget_tokens` label: its funded cap in completion tokens, so that a public view can set
the task's live completion tokens (the gateway's `live.completion_tokens`) against it.

Only under a scaffold whose caps count tokens (`budget_unit`). The cap is round 1, plus the fix rounds the task may run
(`rounds.funded_plan`: for a funded task, the whole fix rounds that fit in its `reserve_min`), plus an outline's step
pre-check (`holes.budget.precheck_min`; its model call counts under the task), never more than
`holes.budget.full_cap_min`; those budget-minutes times the unit's `tokens_per_min`, as a decimal integer string. A
scaffold that counts minutes, a task that runs no model (a submit, an assembly) and a spec whose scaffold or caps
cannot be read get no label.

It is written when the task is created, from the spec it is created with: by `gateway.labels` for every model task,
and again once the leaf's reserve has cut a child's caps (`holes.after.fund`). The value depends on the spec alone,
so a create posted again carries the same labels.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from prove2me_agent.runtime import meter, rounds
from prove2me_agent.runtime import scaffold as SC
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.tasks import LABELS_MAX
from prove2me_agent.runtime.prompts import Role
from prove2me_agent.runtime.spec import Caps

Json = dict[str, Any]

LABEL = "budget_tokens"
CAP_KEYS = ("steps", "minutes", "fix_rounds", "fix_steps", "fix_minutes")


def model_role(v5_role: object) -> Role | None:
    """The round plan's role of a spec's `v5.role`; None for an assembly (no model) or anything else."""
    match v5_role:
        case "skeleton":
            return "outline"
        case "hole":
            return "hole"
        case "rest":
            return "rest"
        case _:  # dispatch: ok (an assembly runs no model; an unknown role gets no label)
            return None


def funded_tokens(spec: Mapping[str, Any]) -> int | None:
    """The task's funded cap in completion tokens (see the module docstring), or None: no label."""
    if spec.get("role") == "submit":
        return None
    role = model_role(ST.obj(spec.get("v5")).get("role"))
    if role is None:
        return None
    sp = cast(T.Spec, dict(spec))
    c = ST.obj(spec.get("caps"))
    try:
        sc = ST.scaffold_of(sp)
        caps = Caps(**{k: int(c[k]) for k in CAP_KEYS})
    except (SC.ScaffoldError, KeyError, TypeError, ValueError):
        return None
    u = meter.unit(sc)
    if u is None:
        return None
    rp = rounds.funded_plan(sc, caps, role, spec.get("reserve_min"))  # optional by design: only a funded task has one
    full = B.full_cap_min(sp)
    # a continuation's one round gets its caps from the budget after round 1: the budget rule's whole cap
    funded = caps.minutes + rp.fix_rounds * rp.fix_minutes + B.precheck_min(sp)
    minutes = full if rp.continuation else min(full, funded)
    return meter.tokens_of(u, minutes) if minutes > 0 else None


def value(spec: Mapping[str, Any]) -> str | None:
    """The label's value for a task of this spec, or None."""
    n = funded_tokens(spec)
    return None if n is None else str(n)


def with_label(task: Mapping[str, Any]) -> Json:
    """A gateway task record with its `budget_tokens` label set again from its spec (taken away when the spec gets
    none); the label is left out rather than pass the gateway's LABELS_MAX."""
    lab = {k: v for k, v in ST.obj(task.get("labels")).items() if k != LABEL}
    v = value(ST.obj(task.get("spec")))
    if v is not None and len(lab) < LABELS_MAX:
        lab[LABEL] = v
    return {**task, "labels": lab}
