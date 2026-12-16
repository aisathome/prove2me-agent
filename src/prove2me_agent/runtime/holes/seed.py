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

A missing manifest or seed is `SeedMissing`: the task goes back to the queue.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import resume as RS
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.holes.ledger import Ledger

Json = dict[str, Any]
Spec = T.Spec


class SeedMissing(Exception):
    """What the task's leaf needs from the ledger is not there (yet)."""


def outline_fields(spec: Spec, led: Ledger, lf: Mapping[str, Any] | None = None) -> Json:
    """An outline task's leaf fields from the leaf's earlier outlines ({} for a first outline that carries nothing).
    `lf`: the selection's leaf (its statement, for v24's resume)."""
    v5 = ST.obj(spec.get("v5"))
    gen = int(v5.get("gen") or 1)
    carry = bool(spec.get("carry")) or RS.config(spec) is not None  # v24: every outline carries
    if gen == 1 and not carry:
        return {}
    out: Json = {"v13_carry": True} if carry else {}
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


def _own_lines(text: str, blocks: list[str]) -> list[int]:
    spans = [sp for b in blocks if (sp := H.block_spans(text, b))]
    return [H.line_col(text, o)[0] for o in H.sorry_offsets(text) if not any(a <= o < c for a, c in spans)]


def rest_fields(spec: Spec, led: Ledger) -> Json:
    """An in-place task's (or an assembly repair's) leaf fields."""
    v5 = ST.obj(spec.get("v5"))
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
    tries = ST.by_time(
        [a for a in led.attempts(str(v5["key"])) if a.get("last_text") and (not pin or a.get("task") == pin)]
    )
    if not tries:
        raise SeedMissing(f"no last file of {v5['key'][:12]} ({pin or 'any try'}) in the ledger for {v5.get('task')}")
    last = tries[-1]
    return {"seed_text": str(last["last_text"]), "v23_continue": {"notes": last.get("notes"), "from": last.get("task")}}


def hole_pins(hl: Mapping[str, Any], base: Mapping[str, Any]) -> Json:
    """A hole leaf without pins gets its base leaf's (a ledger hole made before the field); {} otherwise."""
    if base.get("platform_imports") and not hl.get("platform_imports"):
        return {"platform_imports": base["platform_imports"]}
    return {}
