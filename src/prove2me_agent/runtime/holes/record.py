# SPDX-License-Identifier: Apache-2.0
"""A task's end into the ledger: an accepted outline's manifest, a hole, in-place or assembly-repair try (its attempt,
and its proof when our check proved it), an outline task's model minutes (with its notes and why its outline was not
accepted, kept for a later outline and read by no decision), the leaf's own result.

Every record keeps the research runtime's fields, so the decisions of either runtime read the other's. A `check_error`
(our check failed) or an `infra` end (the gateway consumed the round) is no failure of the model's: the first one on
a step is a free retry, and the files our check judged are kept with it so it can be judged again.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime import steps as STEPS
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.ledger import Ledger

Json = dict[str, Any]
Spec = T.Spec

# a hole try's outcome -> its failure kind (an outcome not listed is its own kind)
FAILURE = {
    "refused": "sorry",
    "compile_error": "compile_error",
    "no-progress": "no_progress",
    "timeout": "timeout",
    "no_solution": "no_solution",
    "type_mismatch": "type_mismatch",
    "axioms": "axioms",
    "not_theorem": "not_theorem",
    "disproved": "false",
}
KEPT_MAX = 20000  # a check_error attempt's files kept for a re-judge, in characters each
LAST_TEXT_MAX = 60000  # an in-place task's last file, kept for its one more try
REFUSAL_TEXT_MAX = 1500  # an unaccepted outline's reason kept in its run record (and each of its rounds' reasons)
REFUSAL_ROUNDS_KEEP = 6  # that record's rounds with a reason of their own, the last ones
REFUSAL_RULE_MAX = 80  # the outline rule's name, a round's cap, why a round was not scored
OUTLINE_KEPT = ("notes", "refusal")  # what an outline's run record keeps for a later outline; no decision reads them
MANIFEST_DROPS = ("task", "date", "worker", "v5", "hole_leaf", "why", "task_fields", "reserve", "reserve_min")
CHECK_FIELDS = ("outcome", "axioms", "same_expr", "build_s", "env")
RESTATE = re.compile(r"^\s*RESTATE:\s*step\s+(\d+)\s*:?\s*(.*)$", re.I | re.M)
# a round's cap that is its budget's: the time cap, v24's box (round 1's time cap), v28's token cap and its backstop
CAPS_REACHED = ("time", "box", "tokens", "time_backstop")
ERROR_LINE = re.compile(r"^error: (?:\./)*Solutions/\S+?:\d+:\d+:", re.M)


def _minutes(rounds: list[Json] | None) -> float:
    return round(sum(float(r.get("model_min") or 0) for r in rounds or []), 1)


def tokens(rounds: list[Json] | None) -> Json:
    """The rounds' completion tokens (`rounds.round_tokens`): `completion_tokens`, and `steps_without_usage` when a
    step reported none, a record no decision reads; {} when a round has no count (a record from before the count,
    events that could not be read): a reader takes a record without it as not counted. v28 (`meter.round_fields`):
    `metered_tokens`, what the leaf's budget reads (`meter.spent_min`), when every round has its count."""
    rs = rounds or []
    metered: Json = {}
    if rs and all(isinstance(r.get("metered_tokens"), int) for r in rs):
        metered["metered_tokens"] = sum(int(r["metered_tokens"]) for r in rs)
    if not rs or not all(isinstance(r.get("completion_tokens"), int) for r in rs):
        return metered
    missing = sum(int(r.get("steps_without_usage") or 0) for r in rs)
    return {
        "completion_tokens": sum(int(r["completion_tokens"]) for r in rs),
        **({"steps_without_usage": missing} if missing else {}),
        **metered,
    }


# ----------------------------------------------------------------------------- the outline's manifest


def manifest_spec(spec: Spec | None) -> Json:
    """The task spec as a manifest keeps it (the plan's limits for later decisions), without the task's own fields."""
    return {k: v for k, v in (spec or {}).items() if k not in MANIFEST_DROPS}


def cached_outline(out: Path, text: str) -> Json | None:
    """The manifest the outline's round made (its gate extracts the steps), when it is of this very text and was not
    refused; None otherwise."""
    try:
        m = json.loads((out / "outline.json").read_text())
    except (OSError, ValueError):
        return None
    m = ST.obj(m)
    if m.get("outline_sha256") != hashlib.sha256(text.encode()).hexdigest() or m.get("rejected"):
        return None
    return m


def commit_outline(led: Ledger, m: Json, spec: Spec | None) -> Json:
    """A manifest into the ledger (written once), with the task's spec and the leaf's ledger folder. Returns the
    manifest the ledger holds: when the generation is there already (a resumed task whose first end wrote it), that
    one, so the first tasks follow the manifest every other decision reads (its pre-check's order too)."""
    m = {**m, "spec": manifest_spec(spec), **({"leaf": ST.ledger_leaf(spec)} if spec and spec.get("leaf") else {})}
    trial, leaf, gen = str(m["trial"]), str(m["leaf"]), int(m["gen"])
    if led.put_manifest(trial, leaf, gen, m):
        return m
    have = next((x for x in led.manifests_under(trial, leaf) if int(x["gen"]) == gen), None)
    return have if have is not None else m


def outline_refusal(
    final: Mapping[str, Any] | None,
    rounds: list[Json] | None,
    check: Mapping[str, Any] | None,
    history: Sequence[Mapping[str, Any]] = (),
) -> Json:
    """Why an outline task ended without an accepted outline, in the words the runtime has at its end: our check's
    reason (`detail`; the outline rule that refused it as `rule`), what the task's end made of the verdict
    (`check_outcome` under a `no-progress` end, `unscored` for an end that is not the model's), a time cap
    (`time_cap`), what cut the last round (`cap`) and why that round was not the model's (`round_unscored`), a file
    that is still the seeded statement (`not_written`) and each round's own reason as the next outline of the trial
    is told it (`rounds`: the last `REFUSAL_ROUNDS_KEEP`). Every text is capped at `REFUSAL_TEXT_MAX`. The check's
    fields are read only when the check is the one the task ended on."""
    fin, ck = ST.obj(final), ST.obj(check)
    out: Json = {}
    for k in ("check_outcome", "unscored"):
        if fin.get(k):
            out[k] = fin[k]
    if ck.get("outcome") and ck.get("outcome") in (fin.get("outcome"), fin.get("check_outcome")):
        if str(ck.get("detail") or "").strip():
            out["detail"] = str(ck["detail"]).strip()[:REFUSAL_TEXT_MAX]
        refused = ST.obj(ST.obj(ck.get("salvage")).get("refused"))
        size = ST.obj(ck.get("shape")) if ck.get("outcome") == "inline_proof" else {}  # else feedback, no refusal
        rule = ST.obj(ck.get("gate")).get("rule") or size.get("rule") or refused.get("rule")
        if rule:
            out["rule"] = str(rule)[:REFUSAL_RULE_MAX]
        if str(refused.get("detail") or "").strip():  # why the salvaged text was no outline either
            out["salvage_detail"] = str(refused["detail"]).strip()[:REFUSAL_TEXT_MAX]
        if ck.get("file") == "neg":
            out["file"] = "neg"
    if any(r.get("cap") in CAPS_REACHED for r in rounds or []):
        out["time_cap"] = True
    last = ST.obj((rounds or [{}])[-1])
    if last.get("cap"):  # what cut the last round: the time cap, the awake ceiling, a watch
        out["cap"] = str(last["cap"])[:REFUSAL_RULE_MAX]
    if last.get("unscored"):  # the last round was not the model's: why (a context overflow, the gateway)
        out["round_unscored"] = str(last.get("unscored_why") or last["unscored"])[:REFUSAL_RULE_MAX]
    rows = [
        {
            k: (str(v)[:REFUSAL_TEXT_MAX] if k == "text" else v)
            for k in ("round", "outcome", "text")
            if (v := r.get(k)) is not None
        }
        for r in history
    ]
    if rows:
        out["rounds"] = rows[-REFUSAL_ROUNDS_KEEP:]
    return out


def outline_keep(
    final: Mapping[str, Any] | None,
    rounds: list[Json] | None,
    notes: str | None,
    check: Mapping[str, Any] | None = None,
    history: Sequence[Mapping[str, Any]] = (),
    not_written: bool = False,
) -> Json:
    """What an outline task's run record keeps beside its minutes, for a later outline of the leaf (nothing reads it
    yet: no decision and no prompt): its NOTES.md (`notes`, stripped and capped like a step try's), whether its
    outline was accepted or not (an accepted outline's steps may all fail, and its notes say why it was cut that
    way), and for an outline that was not accepted why (`refusal`, `outline_refusal`). {} for a task that proved or
    disproved the leaf itself: nothing follows it."""
    out = ST.obj(final).get("outcome")
    if out in ("proved", "disproved"):
        return {}
    keep: Json = {}
    if notes and notes.strip():
        keep["notes"] = notes.strip()[: ST.SAID_MAX]
    if out != "outline":
        why = outline_refusal(final, rounds, check, history)
        if not_written:
            why["not_written"] = True
        if why:
            keep["refusal"] = why
    return keep


def record_outline_run(
    led: Ledger, spec: Spec, final: Mapping[str, Any] | None, rounds: list[Json] | None, keep: Json | None = None
) -> Json:
    """An outline task's end into the leaf's folder (`runs/`): its model minutes count against the budgets whether or
    not its outline was accepted. `keep` (`outline_keep`): its notes and why it was not accepted; no decision reads
    them."""
    v5 = ST.obj(spec.get("v5"))
    out = ST.obj(final).get("outcome")
    rec: Json = {
        "task": v5.get("task") or spec.get("task"),
        "gen": int(v5.get("gen") or 1),
        "trial": spec["trial"],
        "leaf": spec["leaf"],
        "outcome": out,
        "accepted": out == "outline",
        "model_min": _minutes(rounds),
        **tokens(rounds),
        "at": E.now(),
        **{k: v for k, v in (keep or {}).items() if k in OUTLINE_KEPT},
    }
    led.put_outline_run(str(spec["trial"]), ST.ledger_leaf(spec), str(rec["task"]), rec)
    return rec


# ----------------------------------------------------------------------------- tries


def check_error_infra(
    led: Ledger,
    key: str,
    spec: Spec,
    outcome: str,
    check: Mapping[str, Any] | None,
    files: Mapping[str, str | None] | None,
) -> Json:
    """A `check_error` or `infra` end as unscored infrastructure: failure `infra`, `unscored`, `free_retry` when it is
    the first of its kind on this step from another task, and `kept`: our check's verdict and the files it judged.
    {} for any other outcome. The free retry is granted once per statement in the environment, whatever the scope
    of tries (`all_attempts`): a statement our check cannot judge gets one free task, not one in every trial."""
    if outcome not in ("check_error", "infra"):
        return {}
    task = ST.obj(spec.get("v5")).get("task")  # the same task recorded again (a resume) keeps its own retry
    first = not any(
        a.get("free_retry") and a.get("task") != task and a.get("unscored", "check_error") == outcome
        for a in led.all_attempts(key)
    )
    ck = check or {}
    fs = {n: t for n, t in (files or {}).items() if t is not None}
    kept = {
        "check": {k: ck.get(k) for k in ("outcome", "detail", "target", "file", "env")},
        "files": {n: t[:KEPT_MAX] for n, t in fs.items()},
        "truncated": sorted(n for n, t in fs.items() if len(t) > KEPT_MAX),
    }
    return {"failure": "infra", "unscored": outcome, "free_retry": first, "kept": kept}


def stall_fields(rounds: list[Json]) -> Json:
    """Lean's error count per scored round and `stalled`: the last round did not lower it (or there is nothing to
    compare: one round, or a round without a count)."""
    errs: list[Any] = []
    for r in rounds:
        if r.get("unscored"):
            continue
        c: object = r.get("errors")
        errs.append(
            cast(Sequence[Any], c)[0] if isinstance(c, (list, tuple)) else c
        )  # a recorded [errors, sorrys] pair
    stalled = len(errs) < 2 or errs[-1] is None or errs[-2] is None or errs[-1] >= errs[-2]
    return {"errors_by_round": errs, "stalled": bool(stalled)}


def hole_keep(spec: Spec, outcome: object, text: str | None, notes: str | None) -> Json:
    """v23 (`second_try: ab`): what a hole try that did not prove its step keeps for the second try's arm B: its last
    file (`last_text`) and its NOTES.md (`notes`). {} for a proved or disproved try."""
    if outcome in ("proved", "disproved"):
        return {}
    out: Json = {}
    if text:
        out["last_text"] = text[:LAST_TEXT_MAX]
    if notes and notes.strip():
        out["notes"] = notes.strip()[: ST.SAID_MAX]
    if ST.obj(spec.get("v5")).get("arm"):
        out["arm"] = ST.obj(spec.get("v5"))["arm"]
    return out


def continuation_fields(spec: Spec, rounds: list[Json], outcome: str) -> Json | None:
    """v24 (`step_continuation`): whether the try's round 1 hit its box and whether it was continued from its file, how
    the continuation ended and its minutes (the leaf's stop rules read it); None for an earlier scaffold."""
    if not STEPS.switches(ST.scaffold_of(spec)).continuation:
        return None
    first = rounds[0] if rounds else {}
    cont = [r for r in rounds if r.get("continuation")]
    return {
        "box": first.get("cap") == "box",
        "used": bool(cont),
        **({"outcome": outcome, "proved": outcome == "proved", "model_min": cont[-1].get("model_min")} if cont else {}),
    }


def minutes(rounds: list[Json]) -> float:
    """The rounds' model minutes."""
    return _minutes(rounds)


def record_hole(
    led: Ledger,
    spec: Spec,
    final: Mapping[str, Any] | None,
    proof_text: str | None,
    check: Mapping[str, Any] | None,
    rounds: list[Json],
    *,
    extra: Json | None = None,
    disproof_text: str | None = None,
    files: Mapping[str, str | None] | None = None,
    notes_text: str | None = None,
    session_text: str | None = None,
    claim: Mapping[str, Any] | None = None,
) -> Json:
    """A hole task's end: its attempt (plus `extra`: the release), and its proof when our check proved it. A disproved
    step keeps the disproof; a refused try ends the step and keeps what its task said (NOTES.md, else its session's
    words); a session that ended on the model's claim keeps the claim (the step is failed, never false)."""
    v5 = ST.obj(spec.get("v5"))
    key, task = str(v5["key"]), str(v5["task"])
    out = str(ST.obj(final).get("outcome") or "not run")
    rec: Json = {
        "task": task,
        "trial": spec["trial"],
        "leaf": spec["leaf"],
        "gen": v5.get("gen"),
        "attempt": v5.get("attempt", 1),
        "outcome": out,
        "failure": None
        if out == "proved"
        else FAILURE.get(out, out),  # dispatch: ok (any other outcome is its own kind)
        "time_cap": any(r.get("cap") in CAPS_REACHED for r in rounds),  # v24's box is round 1's time cap
        "rounds": len(rounds),
        "steps": sum(int(r.get("steps") or 0) for r in rounds),
        "model_min": _minutes(rounds),
        **tokens(rounds),
        "model": spec.get("model") or "agent",
        "scaffold": spec["scaffold"],
        "at": E.now(),
    }
    if v5.get("mode"):
        rec["mode"] = v5["mode"]
    if out == "refused" and rec["time_cap"]:
        rec["failure"] = "time_cap"
    rec["key_v"] = "d12"
    if out == "disproved" and disproof_text:
        rec["disproof_text"] = disproof_text[: ST.DISPROOF_MAX]
    if out == "refused" and not v5.get("mode"):
        rec["ends_hole"] = True
        if notes_text and notes_text.strip():
            rec["said"] = notes_text.strip()[: ST.SAID_MAX]
        elif session_text and session_text.strip():
            rec["said_session"] = session_text.strip()[: ST.SAID_MAX]
    if out == "compile_error":
        rec.update(stall_fields(rounds))
    cont = continuation_fields(spec, rounds, out)
    if cont is not None:
        rec["continuation"] = cont
    if claim and out not in ("proved", "disproved"):
        keys = (
            "claim",
            "counterexample",
            "claimed_at_step",
            "step",
            "steps_after_claim",
            "model_min_after_claim",
            "limits",
        )
        kept = {k: claim.get(k) for k in keys}
        if "tokens_after_claim" in claim:  # v28: the claim's budget counted in tokens
            kept["tokens_after_claim"] = claim["tokens_after_claim"]
        rec.update(claimed_false=kept, failure="claimed_false", ends_hole=True)
        if notes_text and notes_text.strip():
            rec["said"] = notes_text.strip()[: ST.SAID_MAX]
    rec.update(check_error_infra(led, key, spec, out, check, files))
    rec.update(extra or {})
    led.add_attempt(key, task, rec)
    if out == "proved" and proof_text:
        ck = check or {}
        led.put_proof(
            key, {"text": proof_text, "task": task, "at": E.now(), "check": {k: ck.get(k) for k in CHECK_FIELDS}}
        )
    return rec


def record_rest(
    led: Ledger,
    spec: Spec,
    outcome: str,
    text: str | None,
    check: Mapping[str, Any] | None = None,
    files: Mapping[str, str | None] | None = None,
    rounds: list[Json] | None = None,
    left: int | None = None,
    errors: str | None = None,
    extra: Json | None = None,
) -> Json:
    """The in-place task's attempt (and its file when it closed the in-place gaps): its model minutes; when it did not
    finish, what it left (Lean's errors plus `sorry`s outside the blocks), its last file and Lean's errors, for one
    more try or the assembly repair; plus `extra` (v26: its round 1 minutes)."""
    v5 = ST.obj(spec.get("v5"))
    key, task = str(v5["key"]), str(v5["task"])
    rec: Json = {
        "task": task,
        "outcome": outcome,
        "at": E.now(),
        **check_error_infra(led, key, spec, outcome, check, files),
    }
    if rounds is not None:
        rec.update(trial=spec["trial"], leaf=spec["leaf"], model_min=_minutes(rounds), **tokens(rounds))
    if outcome not in ("rest_done", "proved", "disproved"):
        if left is not None:
            rec["left"] = int(left)
        if text:
            rec["last_text"] = text[:LAST_TEXT_MAX]
        if errors:
            rec["errors"] = errors[: A.ERRORS_MAX]
    rec.update(extra or {})
    led.add_attempt(key, task, rec)
    if outcome == "rest_done" and text:
        led.put_proof(key, {"text": text, "task": task, "at": E.now()})
    return rec


def restate_of(notes: str | None) -> tuple[int, str] | None:
    """The assembly repair's `RESTATE: step <n>: why` (NOTES.md's first such line): (the step's index, why)."""
    mt = RESTATE.search(notes or "")
    if not mt or int(mt.group(1)) < 1:
        return None
    return int(mt.group(1)) - 1, mt.group(2).strip()[: ST.SAID_MAX]


def record_asm_repair(
    led: Ledger,
    spec: Spec,
    outcome: str,
    rounds: list[Json] | None = None,
    notes: str | None = None,
    check: Mapping[str, Any] | None = None,
    files: Mapping[str, str | None] | None = None,
) -> Json:
    """An assembly repair's attempt (its proof is the leaf's result): outcome, model minutes, and a `restate` the task
    asked for in its NOTES.md."""
    v5 = ST.obj(spec.get("v5"))
    key, task = str(v5["key"]), str(v5["task"])
    rec: Json = {
        "task": task,
        "outcome": outcome,
        "at": E.now(),
        "trial": spec["trial"],
        "leaf": spec["leaf"],
        "gen": v5.get("gen"),
        "asm_repair": v5.get("asm_repair"),
        "model_min": _minutes(rounds),
        **tokens(rounds),
        **check_error_infra(led, key, spec, outcome, check, files),
    }
    rs = restate_of(notes) if outcome not in ("proved", "disproved") else None
    if rs:
        rec.update(restate=rs[0], said=rs[1])
    led.add_attempt(key, task, rec)
    return rec


def record_result(led: Ledger, spec: Spec, outcome: str, text: str | None, check: Mapping[str, Any] | None) -> Json:
    """An outline or in-place task proved (or disproved) the leaf's own statement: the leaf's result, its file and our
    check, written once. Nothing follows it. Returns the result the ledger holds: another task's when it wrote first."""
    v5 = ST.obj(spec.get("v5"))
    ck = check or {}
    rec: Json = {
        "outcome": outcome,
        "task": v5.get("task") or spec.get("task"),
        "role": v5.get("role"),
        "gen": v5.get("gen"),
        "trial": spec["trial"],
        "leaf": spec["leaf"],
        "leaf_id": spec.get("leaf_id"),
        "scaffold": spec["scaffold"],
        "text": text,
        "at": E.now(),
        "check": {k: ck.get(k) for k in (*CHECK_FIELDS, "target", "file")},
    }
    if led.put_result(str(spec["trial"]), ST.ledger_leaf(spec), rec):
        return rec
    return led.result(str(spec["trial"]), ST.ledger_leaf(spec)) or rec


# ----------------------------------------------------------------------------- Lean's errors


def error_count(log_text: str | None) -> int | None:
    """Lean's error messages for a solution file in a check log; None without a log."""
    return None if log_text is None else len(ERROR_LINE.findall(log_text))
