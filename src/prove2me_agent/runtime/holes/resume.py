# SPDX-License-Identifier: Apache-2.0
"""v24 (`resume`): a leaf an earlier trial ran starts from that trial's record, never from nothing (RULES.md,
"Scaffold v24").

At the leaf's first outline (`plan`, in the leaf stage, from the ledger alone; no Lean):

- **the earlier run**: of every earlier trial's outlines of the leaf in the ledger, the one with the most steps a model
  proved (ties: the newest), read in the ledger of its own environment;
- **its checks**: the statement (the leaf's statement hash against the one the manifest recorded; a manifest from
  before v24 recorded none: `unrecorded`), the environment (the manifest's against this ledger's: proofs are reused by
  statement key within one environment only);
- **the mode**:
  - `adopt`: at least `resume.min_proved` steps a model proved, no false step and no failed one: no model outline.
    The stored outline is extracted again at the task's start (`after.adopt_outline`: each step compiled alone, the
    pre-pass, the dry assembly) and its open steps start; a refusal falls back to `fresh`;
  - `repair`: the same with failed steps: the outline task repairs the earlier outline (its text the seed, the failed
    steps the ones to replace), so a proved step left as it is keeps its statement key and its proof;
  - `fresh`: anything else (no step a model proved, a false step, another statement or environment): a new outline,
    told which steps of the earlier outline failed and why (the failed steps' notes and Lean's first errors, or the
    evidence a step is false).

The leaf records the choice (`v24_resume` in leaf.json), the outline's manifest keeps it (`resume`), and the outline's
end writes the rule line `resume` with what was adopted (`after._resume_line`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import Ledger
from prove2me_agent.runtime.scaffold import Resume

Json = dict[str, Any]
Spec = T.Spec
Mode = Literal["adopt", "repair", "fresh"]
NOTES_MAX = ST.SAID_MAX  # a failed step's notes shown to the next outline


def config(spec: Spec) -> Resume | None:
    """The task's scaffold's `resume` (None: off)."""
    return ST.scaffold_of(spec).resume


def statement_sha256(lf: Mapping[str, Any]) -> str | None:
    """The leaf's statement as a hash: its formal statement, its preamble and the definition modules it imports; None
    for a leaf without a formal statement."""
    fs = lf.get("formal_statement")
    if not fs:
        return None
    parts = (str(fs), str(lf.get("preamble") or ""), "\n".join(ST.strs(lf.get("closure"))))
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def env_ledger(led: Ledger, env: str) -> Ledger:
    """The ledger of environment `env` in the same store (this one for its own), with every trial's tries whatever
    the task's `try_scope`: a resume classifies the earlier trial's outline by that trial's own tries."""
    led = led.unscoped()
    return led if env == led.env else Ledger(led.st, env, led.prefix, led.legacy)


@dataclass(frozen=True, kw_only=True)
class Earlier:
    """One earlier trial's outline of the leaf, as its environment's ledger reads it."""

    trial: str
    m: Json
    led: Ledger
    proved: list[int]  # steps a model proved (the in-place gaps too, when the in-place task proved them)
    failed: list[int]  # steps tried and not proved, nor false
    false: list[int]  # steps shown or said false


def _scored(led: Ledger, row: Mapping[str, Any]) -> list[Json]:
    return [a for a in led.attempts(str(row["key"])) if a.get("outcome") != "proved" and not a.get("free_retry")]


def earlier(trial: str, m: Json, led: Ledger) -> Earlier:
    el = env_ledger(led, str(m.get("env") or led.env))
    proved: list[int] = []
    failed: list[int] = []
    false: list[int] = []
    rows = ST.rows_of(m)
    for r in rows:
        if r.get("kind") != "lemma" or not r.get("key"):
            continue
        i = int(r["index"])
        if ST.model_proved(el, r):
            proved.append(i)
        elif ST.hole_status(el, r, 99)["status"] == "false" or ST.said_false(el, r, True):
            false.append(i)
        elif _scored(el, r):
            failed.append(i)
    inplace = [int(r["index"]) for r in rows if r.get("kind") != "lemma"]
    if inplace and m.get("base") and m.get("env"):
        match ST.rest_status(el, m):
            case "proved":
                proved += inplace
            case "failed":
                failed += inplace
            case "open" | "none":
                pass
    return Earlier(trial=trial, m=m, led=el, proved=sorted(proved), failed=sorted(failed), false=sorted(false))


def earlier_runs(spec: Spec, led: Ledger) -> list[Earlier]:
    """Every earlier trial's outline of the leaf (this trial's left out), oldest trial first."""
    trial, leaf = str(spec["trial"]), ST.ledger_leaf(spec)
    return [earlier(t, m, led) for t in led.trials() if t != trial for m in led.manifests(t, leaf)]


def best(runs: list[Earlier]) -> Earlier | None:
    """The earlier outline to resume: the most steps a model proved, then the newest."""
    if not runs:
        return None
    return max(runs, key=lambda e: (len(e.proved), str(e.m.get("at") or ""), e.trial, int(e.m.get("gen") or 0)))


def _failed_info(spec: Spec, e: Earlier) -> list[Json]:
    """The earlier outline's failed and false steps as the next outline is told them (`tasks.failed_steps`, read in
    the earlier environment's ledger): a failed step with its newest try's notes and Lean's first errors as its task's
    report (`refused`), a false step with its evidence."""
    holes = sorted(e.failed + e.false)
    if not holes:
        return []
    out = TK.failed_steps(spec, e.m, {"holes": holes}, e.led)
    by_index = {int(r["index"]): r for r in ST.rows_of(e.m)}
    for f in out:
        r = by_index[int(f["index"])]
        if f.get("why") not in ("failed", "open") or r.get("kind") != "lemma":
            continue
        said = _report(e.led, r)
        if said:
            f.update(why="refused", said=said)
        else:
            f["why"] = "failed"
    return out


def _report(led: Ledger, row: Mapping[str, Any]) -> str | None:
    """A failed step's newest try's notes and Lean's first errors, capped; None when it kept neither."""
    tries = ST.by_time(_scored(led, row))
    if not tries:
        return None
    a = tries[-1]
    notes = str(a.get("notes") or a.get("said") or a.get("said_session") or "").strip()[:NOTES_MAX]
    errors = str(a.get("errors") or "").strip()
    parts = [notes] if notes else []
    if errors:
        parts.append("Lean's first errors at its end:\n" + errors)
    return "\n\n".join(parts) or None


def checks(lf: Mapping[str, Any], e: Earlier, led: Ledger) -> Json:
    """The stale-seed checks that need no Lean: {"statement": same | other | unrecorded, "env": same | other}."""
    have, want = statement_sha256(lf), e.m.get("statement_sha256")
    statement = "unrecorded" if not (have and want) else "same" if have == want else "other"
    return {"statement": statement, "env": "same" if e.m.get("env") == led.env else "other"}


def mode_of(cfg: Resume, e: Earlier, ck: Mapping[str, Any]) -> tuple[Mode, str | None]:
    """The mode and, for `fresh`, why the earlier outline is not adopted."""
    why = (
        "no_proved_step"
        if len(e.proved) < cfg.min_proved
        else "false_step"
        if e.false
        else "statement"
        if ck["statement"] == "other"
        else "env"
        if ck["env"] == "other"
        else None
    )
    if why is not None:
        return "fresh", why
    return ("repair" if e.failed else "adopt"), None


def plan(spec: Spec, led: Ledger, lf: Mapping[str, Any]) -> Json:
    """The leaf fields of a leaf's first outline task under `resume` (the module's docstring); {} when it is off, for
    any other outline (a later one, a repair, a probe) and for a leaf no earlier trial outlined."""
    cfg = config(spec)
    v5 = ST.obj(spec.get("v5"))
    if cfg is None or int(v5.get("gen") or 1) != 1 or v5.get("repair") or spec.get("probe"):
        return {}
    e = best(earlier_runs(spec, led))
    if e is None:
        return {}
    ck = checks(lf, e, led)
    mode, why = mode_of(cfg, e, ck)
    failed = _failed_info(spec, e)
    rec: Json = {
        "mode": mode,
        "from": {"trial": e.trial, "gen": e.m.get("gen"), "task": e.m.get("task"), "env": e.m.get("env")},
        "proved": e.proved,
        "failed": e.failed,
        "false": e.false,
        "checks": ck,
        **({"why": why} if why else {}),
    }
    out: Json = {"v24_resume": rec}
    if failed:
        out["v5_failed"] = failed
    match mode:
        case "repair":
            out.update(
                seed_text=e.m["outline"],
                v13_repair={
                    "from_task": e.m.get("task"),
                    "from_gen": e.m.get("gen"),
                    "from_trial": e.trial,
                    "holes": e.failed,
                    "false": [],
                },
            )
        case "adopt" | "fresh":
            pass
    return out


def manifest_fields(spec: Spec, lf: Mapping[str, Any]) -> Json:
    """What a v24 outline's manifest keeps for the next trial's resume: the leaf's statement hash and, for the
    leaf's first outline, its resume record. {} when `resume` is off."""
    if config(spec) is None:
        return {}
    sha = statement_sha256(lf)
    rs = ST.obj(lf.get("v24_resume"))
    return {**({"statement_sha256": sha} if sha else {}), **({"resume": rs} if rs else {})}
