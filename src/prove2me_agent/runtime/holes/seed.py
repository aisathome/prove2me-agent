# SPDX-License-Identifier: Apache-2.0
"""What the holes add to a task's leaf before its run (the leaf stage applies them; each function returns the
fields to set):

- an outline task after the first (`outline_fields`): a repair starts from the outline it repairs (`seed_text`, and
  which steps to replace: `v13_repair`); every such outline gets what the leaf's earlier outlines found
  (`v13_offered`), and so does the first outline of a continuation leaf (`carry`); under v24's `resume` every outline
  carries, and the leaf's first outline resumes an earlier trial's (`holes/resume.py`);
- an in-place task (`rest_fields`): the outline's base file with the lemma blocks it must keep and the lines of its
  own `sorry`s; an assembly repair starts from the assembled file and Lean's errors instead; the in-place task's one
  more try (`seed_last`) from its last file, when that file kept the lemma blocks;
- a hole task (`hole_pins`): its base leaf's pinned platform imports, for a hole the ledger made before the field;
  v23's arm B (`hole_fields`): the step's last try's file and notes.

Under `try_scope: trial` (v27) a seed is this trial's: the in-place task's last file and an unpinned arm B read the
ledger as the trial does (`state.tries`); what earlier trials found (the carry, the resume) is read from every
trial's tries. Under `earlier_outlines` (v27) every outline task also gets what the earlier trials' outline tasks of
the leaf recorded (`earlier_outlines`: `v27_outlines`).

A missing manifest or seed is `SeedMissing`: the task goes back to the queue.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from prove2me_agent.common import pii
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import resume as RS
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.holes.ledger import Ledger
from prove2me_agent.runtime.scaffold import EarlierOutlines

Json = dict[str, Any]
Spec = T.Spec


class SeedMissing(Exception):
    """What the task's leaf needs from the ledger is not there (yet)."""


def outline_fields(spec: Spec, led: Ledger, lf: Mapping[str, Any] | None = None) -> Json:
    """An outline task's leaf fields from the leaf's earlier outlines ({} for a first outline that carries nothing).
    `lf`: the selection's leaf (its statement, for v24's resume)."""
    v5 = ST.obj(spec.get("v5"))
    gen = int(v5.get("gen") or 1)
    led = led.unscoped()  # what earlier trials found is read from their own tries
    carry = bool(spec.get("carry")) or RS.config(spec) is not None  # v24: every outline carries
    earlier = earlier_outlines(spec, led)  # v27: the earlier trials' outline records, for every outline of the trial
    told: Json = {"v27_outlines": earlier} if earlier else {}
    if gen == 1 and not carry:
        return told
    out: Json = {**({"v13_carry": True} if carry else {}), **told}
    out.update(RS.plan(spec, led, lf or {}))
    leaf = ST.ledger_leaf(spec)
    rep = ST.obj(v5.get("repair"))
    if rep:
        m = next((x for x in led.manifests(str(spec["trial"]), leaf) if x["gen"] == rep.get("from_gen")), None)
        if m and m.get("outline"):
            out.update(seed_text=m["outline"], v13_repair={**rep, "from_task": m.get("task")})
    shown = ST.items(v5.get("failed")) + ST.items(out.get("v5_failed"))  # in the prompt's failed steps already
    skip = {str(f["sig"]) for f in (ST.obj(x) for x in shown) if f.get("sig")}
    off = TK.offered(led, spec, leaf, carry=carry, skip_sigs=skip, cap=ST.scaffold_of(spec).offer_proved_max)
    if any(off.values()):
        out["v13_offered"] = off
    return out


def _reasons(run: Mapping[str, Any], cfg: EarlierOutlines) -> list[Json]:
    """The reasons our check gave an outline task that was not accepted, in its stored words, oldest first: the
    last `cfg.reasons` of its rounds' own (`refusal.rounds`), else the one at its end (`refusal.detail`); each
    capped at `cfg.reason_chars`."""
    why = ST.obj(run.get("refusal"))
    rows: list[Json] = [
        {"round": r.get("round"), "outcome": r.get("outcome"), "text": str(r.get("text") or "").strip()}
        for r in (ST.obj(x) for x in ST.items(why.get("rounds")))
        if str(r.get("text") or "").strip()
    ]
    if not rows and str(why.get("detail") or "").strip():
        rows = [{"round": None, "outcome": run.get("outcome"), "text": str(why["detail"]).strip()}]
    keep = rows[-cfg.reasons :] if cfg.reasons else []
    cut = [{**r, "text": _shown(str(r["text"]), cfg.reason_chars)} for r in keep]
    return [r for r in cut if r["text"]]


# a path under a user's home folder, as a checker's diagnostic may print it: the account's name is not shown
HOME_PATH = re.compile(r"(?:/home/|/Users/|[A-Za-z]:\\Users\\)[^/\\\s:'\"`]+")


def _shown(text: str, cap: int) -> str:
    """An earlier task's words as the section shows them: "" when anything in the whole text would be taken for
    personal data (checked before the cut, which could split an address so that no screen sees it), else its first
    `cap` characters with each home folder's path as `~`. The task's screen (`leaf.pii_hits`) reads the whole first
    prompt and skips a task with a hit, so what an earlier trial wrote down never costs this trial its outline."""
    text = text.strip()
    if pii.hits(text):
        return ""
    return HOME_PATH.sub("~", text)[:cap].strip()


def earlier_outlines(spec: Spec, led: Ledger) -> list[Json]:
    """v27 (`earlier_outlines`): what the earlier trials' outline tasks of the leaf recorded, for an outline's first
    prompt, newest first, at most `tasks` of them: [{"trial", "gen", "task", "accepted", "outcome", "reasons",
    "not_written", "time_cap", "notes"}]. Only an outline task whose run record kept notes or a reason is listed
    (`record.OUTLINE_KEPT`): a record from before those fields, a pre-check's and a cancelled sibling's minutes are
    skipped. Notes or a reason the personal-data screen would stop are left out, and a home folder's path is shown
    as `~` (`_shown`). This trial's own outline tasks are not listed: a later outline of the trial is told their
    refusals already (`rejected_history`). [] when the scaffold declares no such section."""
    cfg = ST.scaffold_of(spec).earlier_outlines
    if cfg is None:
        return []
    trial, leaf = str(spec["trial"]), ST.ledger_leaf(spec)
    runs = [
        r
        for t in led.trials()
        if t != trial
        for r in led.outline_runs(t, leaf)
        if int(r.get("gen") or 0) >= 1 and (r.get("notes") or r.get("refusal"))
    ]
    runs.sort(key=lambda r: (str(r.get("at") or ""), str(r.get("task") or "")), reverse=True)
    out: list[Json] = []
    for r in runs[: cfg.tasks]:
        why = ST.obj(r.get("refusal"))
        accepted = bool(r.get("accepted"))
        out.append(
            {
                "trial": str(r.get("trial") or ""),
                "gen": int(r.get("gen") or 1),
                "task": r.get("task"),
                "accepted": accepted,
                "outcome": None if r.get("outcome") is None else str(r["outcome"]),
                "reasons": [] if accepted else _reasons(r, cfg),
                "not_written": bool(why.get("not_written")) and not accepted,
                "time_cap": bool(why.get("time_cap")) and not accepted,
                "notes": _shown(str(r.get("notes") or ""), cfg.notes_chars) or None,
            }
        )
    return out


def _own_lines(text: str, blocks: list[str]) -> list[int]:
    spans = [sp for b in blocks if (sp := H.block_spans(text, b))]
    return [H.line_col(text, o)[0] for o in H.sorry_offsets(text) if not any(a <= o < c for a, c in spans)]


def rest_fields(spec: Spec, led: Ledger) -> Json:
    """An in-place task's (or an assembly repair's) leaf fields."""
    v5 = ST.obj(spec.get("v5"))
    led = ST.tries(led, spec)  # v27: its last file is this trial's
    m = ST.manifest_of(led, spec, v5.get("gen"))
    if not m:
        raise SeedMissing(f"no manifest for {spec['leaf']} gen {v5.get('gen')} in the ledger")
    base = str(m["base"])
    blocks = [str(r["block"]) for r in ST.rows_of(m) if r.get("kind") == "lemma"]
    out: Json = {"seed_text": base, "v5_blocks": blocks, "v5_lines": _own_lines(base, blocks)}
    asm = ST.obj(v5.get("asm_repair"))
    if asm:  # the lemma blocks are proved now, so no line is the task's `sorry`
        try:
            text, errs = A.repair_seed(m, led, str(asm.get("from") or "assembly"))
        except ValueError as e:
            raise SeedMissing(f"assembly repair of {spec['leaf']} gen {v5.get('gen')}: {e}") from None
        out.update(
            seed_text=text, v5_lines=[], v14_asm_repair={**asm, "errors": errs}, v14_asm_fp=A.assembly_fp(m, text)
        )
    elif v5.get("seed_last"):
        tries = sorted(led.attempts(str(v5["key"])), key=lambda a: str(a.get("at") or ""), reverse=True)
        last = next((str(a["last_text"]) for a in tries if a.get("last_text")), None)
        if last and A.blocks_intact(base, last, blocks):
            out.update(seed_text=last, v13_seed_last=True, v5_lines=_own_lines(last, blocks))
    return out


def hole_fields(spec: Spec, led: Ledger) -> Json:
    """v23, the second try's arm B (`seed_last` in a hole task's spec): the leaf starts from the last file of the try
    it continues (`seed_from`, that try's task; the step's newest try for a spec without it) as `seed_text`, and is
    told that try's notes (`v23_continue`: the first prompt's `continued`). {} for any other hole task; `SeedMissing`
    when that try kept no file."""
    v5 = ST.obj(spec.get("v5"))
    if v5.get("role") != "hole" or not v5.get("seed_last"):
        return {}
    pin = v5.get("seed_from")
    # a pinned try is read wherever it is; without a pin, the step's newest try as the leaf's decisions count them
    have = led.all_attempts(str(v5["key"])) if pin else ST.tries(led, spec).attempts(str(v5["key"]))
    tries = ST.by_time([a for a in have if a.get("last_text") and (not pin or a.get("task") == pin)])
    if not tries:
        raise SeedMissing(f"no last file of {v5['key'][:12]} ({pin or 'any try'}) in the ledger for {v5.get('task')}")
    last = tries[-1]
    return {"seed_text": str(last["last_text"]), "v23_continue": {"notes": last.get("notes"), "from": last.get("task")}}


def hole_pins(hl: Mapping[str, Any], base: Mapping[str, Any]) -> Json:
    """A hole leaf without pins gets its base leaf's (a ledger hole made before the field); {} otherwise."""
    if base.get("platform_imports") and not hl.get("platform_imports"):
        return {"platform_imports": base["platform_imports"]}
    return {}
