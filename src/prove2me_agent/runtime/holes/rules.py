# SPDX-License-Identifier: Apache-2.0
"""The rule log: one machine-readable line per firing of a v23, v24, v26 or v27 rule, in the leaf's ledger folder
(RULES.md, "The rule log").

    holes/leaves/<trial>/<leaf>/rules/<task>-<rule>[-<hole>].json

Each line is {"v", "rule", "trial", "leaf", "task", "hole", "inputs", "outcome", "scaffold", "at"}: which rule, on which
step (`hole`: its statement key, or null for the leaf or the outline), what it read and what it decided. A leaf's end
writes the rule `leaf_stop` with why it stopped. The same firing written again (a decision run twice) replaces its
line, so a trial's lines count firings, not retries of a decision. Only a scaffold that declares `rule_log` writes;
`lines` reads a leaf's lines back for pooling across trials.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Literal, get_args

from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.extract import now
from prove2me_agent.runtime.holes.ledger import Ledger

Json = dict[str, Any]
Spec = T.Spec
FORMAT = 1
Rule = Literal[
    "source_extract",  # a hole cut out by its source text (item 1)
    "beside_inplace",  # lemma steps started beside the riskiest in-place task (item 1)
    "hyp_carry",  # an outline sent back: a lemma drops a leaf hypothesis (item 2a)
    "precheck_patch",  # the pre-check's false/doubtful steps sent back to the outline (item 2b); v27: or kept, by class
    "false_claim",  # a hole task ended on its claim that the step is false (item 2c)
    "active_ceiling",  # a round's awake ceiling, queue wait excluded (item 3)
    "extension",  # a task funded past the plan's case cap (item 4)
    "ab_arm",  # the second try's coin (item 5)
    "ab_result",  # how the arm's task ended (item 5)
    "depth_gate",  # a fast, shallow first outline (item 7)
    "leaf_stop",  # why the leaf stopped (item 6)
    "resume",  # v24: what the leaf's first outline took from an earlier trial's (`resume`)
    "first_step",  # v26's rule E after a failed first step: what it decided (v26) or would have (v23, v25)
    "try_scope",  # v27: a step of an accepted outline whose tries of other trials were set aside (`try_scope: trial`)
]
RULES: tuple[Rule, ...] = get_args(Rule)
# why a leaf stopped, as `leaf_stop` records it
StopWhy = Literal[
    "all_proved",
    "false",
    "cap",
    "give_back",
    "budget",
    "outlines",
    "assembly",
    "refused",
    "first_step_failed",  # v24's stop-loss (`decide.stop_loss`), v26's rule E (`decide.first_step_rule`)
    "unseeded_retry",
    "unseeded_outline",
    "first_outline_cap",  # v26: no accepted outline after `first_outline_stop` model minutes
    "other",
]
STOP_WHYS: tuple[StopWhy, ...] = get_args(StopWhy)
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def on(spec: Spec) -> bool:
    """The task's scaffold writes the rule log."""
    return ST.scaffold_of(spec).rule_log


def _name(task: str, rule: Rule, hole: str | None) -> str:
    return _SAFE.sub("_", f"{task}-{rule}" + (f"-{hole[:12]}" if hole else "")) + ".json"


def write(
    led: Ledger,
    spec: Spec,
    rule: Rule,
    *,
    task: str | None = None,
    hole: str | None = None,
    inputs: Mapping[str, Any],
    outcome: Mapping[str, Any] | str,
) -> Json | None:
    """The rule's line into the leaf's folder; None (nothing written) when the scaffold does not log rules."""
    if not on(spec):
        return None
    trial, leaf = str(spec["trial"]), ST.ledger_leaf(spec)
    tid = str(task or spec.get("task") or ST.obj(spec.get("v5")).get("task") or "leaf")
    rec: Json = {
        "v": FORMAT,
        "rule": rule,
        "trial": trial,
        "leaf": leaf,
        "task": tid,
        "hole": hole,
        "inputs": dict(inputs),
        "outcome": outcome if isinstance(outcome, str) else dict(outcome),
        "scaffold": spec["scaffold"],
        "at": now(),
    }
    led.st.put(led.prefix + "/".join(("leaves", trial, leaf, "rules", _name(tid, rule, hole))), _dumps(rec))
    return rec


def _dumps(rec: Json) -> bytes:
    return (json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n").encode()


def lines(led: Ledger, trial: str, leaf: str) -> list[Json]:
    """The leaf's rule lines, oldest first."""
    pre = led.prefix + "/".join(("leaves", trial, leaf, "rules")) + "/"
    out = [json.loads(led.st.get(k)) for k in led.st.list(pre) if k.endswith(".json")]
    return sorted(out, key=lambda r: (str(r.get("at") or ""), str(r.get("task") or ""), str(r.get("rule") or "")))


def shadow(line: Mapping[str, Any]) -> bool:
    """A line that only says what a rule would have done (v23 and v25's `first_step` lines): no rule fired on the
    leaf, so the leaf's stop line does not count it."""
    return line.get("rule") == "first_step" and ST.obj(line.get("outcome")).get("applied") is False


def stop_why(d: Mapping[str, Any]) -> StopWhy:
    """Why a decision that ends the leaf stopped it (`leaf_stop`'s `why`)."""
    outcome = str(d.get("outcome") or "")
    rule = str(ST.obj(d.get("cap")).get("rule") or "")
    match outcome:
        case "proved":
            return "all_proved"
        case "disproved":
            return "false"
        case "case_cap":
            return "give_back" if rule == "reserve" else "cap"
        case "budget_spent":
            return "budget"
        case "holes_failed":
            return "outlines"
        case "assembly_failed":
            return "assembly"
        case "refused":
            return "refused"
        case "first_step_failed":
            return "first_step_failed"
        case "unseeded_retry":
            return "unseeded_retry"
        case "unseeded_outline":
            return "unseeded_outline"
        case "first_outline_cap":
            return "first_outline_cap"
        case _:  # dispatch: ok (any other end is recorded as it is, in the line's `outcome`)
            return "other"
