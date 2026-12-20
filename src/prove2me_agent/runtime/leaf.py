# SPDX-License-Identifier: Apache-2.0
"""The leaf a task runs, from its spec to what its first prompt reads.

- `selection_leaf`: the selected leaf (raw/<selection>/selection.json).
- `task_leaf`: the leaf under the task's own name (its id is the task id, so the tree, the sandbox and the evidence
  are the task's), with what its role adds: a hole task runs its hole's leaf (the spec's, else the ledger's), and
  v23's arm B starts from the try it continues (its file as the seed, its notes as `continued`); an outline after the
  first gets the earlier outlines' steps and findings, an in-place task its seed and lines (`holes.seed`); under
  v27's `earlier_outlines` every outline gets what the earlier trials' outline tasks recorded (`v27_outlines`).
  `full=False` is the id and paths only, without the ledger (cleanup, checkpoints).
- `refuse_platform_imports`: a leaf that pins platform imports goes back to the queue (the check cannot stub them).
- `leaf_imports`: the leaf's Formalpedia imports for this run: an assembly repair's imports added, then the imports
  prepare dropped (they do not build here) taken out again, also on a resume.
- `prompt_leaf`: the run leaf as `prompts.first_prompt` reads it (`prompts.Leaf`).
- `pii_hits`: what in the first prompt and the leaf's definitions the gateway would take for personal data; such a
  task is not run, since the gateway would send every request of its session to trusted nodes only.

The run leaf is a JSON object with the research runtime's field names (`v5_role`, `v5_failed`, `v13_offered`, ...):
the check, the holes and the evidence read the same record.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from prove2me_agent.common import pii
from prove2me_agent.runtime import index as I
from prove2me_agent.runtime import prompts as P
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import ledger as L
from prove2me_agent.runtime.holes import seed as SD
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.prepare import DROPPED, drop_fp
from prove2me_agent.runtime.task import GiveBack

Json = dict[str, Any]
MIN_HOLES = 2  # an outline's fewest steps when the spec names none
ROLE: dict[str, P.Role] = {"skeleton": "outline", "hole": "hole", "rest": "rest"}  # spec role -> prompt role


class LeafMissing(ValueError):
    """The selection has no leaf of that id."""


# ----------------------------------------------------------------------------- the task's leaf


def selection_leaf(raw_root: Path, snap: str, leaf_id: str) -> Json:
    """The leaf `leaf_id` of selection `snap` (a copy)."""
    leaves = ST.items(json.loads((raw_root / snap / "selection.json").read_text())["leaves"])
    for x in leaves:
        lf = ST.obj(x)
        if lf.get("id") == leaf_id:
            return dict(lf)
    raise LeafMissing(f"selection {snap} has no leaf {leaf_id!r}")


def _ledger(led: L.Ledger | None) -> L.Ledger:
    if led is None:
        raise ValueError("a task's full leaf needs the hole ledger")
    return led


def task_leaf(spec: T.ModelRun, base: Json, led: L.Ledger | None, full: bool) -> Json:
    """The leaf as the task runs it. `base` is its selection leaf; `led` the hole ledger (read only when `full`).
    GiveBack when what the leaf needs from the ledger is not there (yet)."""
    v5 = ST.obj(spec.get("v5"))
    role = ST.role_of(spec)
    lf = dict(base)
    if role == "hole":
        hl: Json | None = ST.obj(spec.get("hole_leaf")) or None
        if full and not hl:
            hl = ST.obj(ST.obj(_ledger(led).statement(str(v5["key"]))).get("leaf")) or None
            if not hl:
                raise GiveBack(f"hole {str(v5.get('key') or '')[:12]}: no leaf in the spec or the ledger")
        if hl:
            lf = {**hl, **SD.hole_pins(hl, base)}
        lf["hole"] = {**ST.obj(lf.get("hole")), "parent_theorem": base["theorem_name"]}
    lf.update(id=spec["task"], leaf=spec["leaf"], trial=spec["trial"], date=spec["date"], plan_group=spec["group"])
    if role:
        lf["v5_role"] = role
    if role == "hole" and v5.get("mode") == "disproof":
        lf["v9_disproof"] = True  # the short disproof attempt after a refused try
    if role == "hole" and v5.get("claim_exit") is False:
        lf["v15_claim_exit"] = False  # the statement was claimed false before: a claim no longer ends the task
    if spec.get("ledger_isolate"):  # an isolated plan's task: a ledger of its own
        lf["ledger_prefix"] = L.prefix_of(spec)
    # the schema requires the key; a spec without it still gets MIN_HOLES below, as before the key was required
    if spec.get("outline_min_holes") is not None:  # pyright: ignore[reportUnnecessaryComparison] - see above
        lf["outline_min_holes"] = spec["outline_min_holes"]
    try:
        if role == "skeleton":
            lf["v5_failed"] = ST.items(v5.get("failed"))
            lf["v5_gen"] = v5.get("gen") or 1
            if v5.get("rejected"):
                lf["v5_rejected"] = v5["rejected"]
            if v5.get("rejected_history"):
                lf["v16_rejected"] = v5["rejected_history"]
            if full:
                lf.update(SD.outline_fields(spec, _ledger(led), base))
        if role == "rest" and full:
            lf.update(SD.rest_fields(spec, _ledger(led)))
        if role == "hole" and full:  # v23 arm B: the try it continues (its file, and its notes for the prompt)
            hf = SD.hole_fields(spec, _ledger(led))
            if hf:
                lf.update(hf, continued={"notes": ST.obj(hf.get("v23_continue")).get("notes")})
    except SD.SeedMissing as e:
        raise GiveBack(str(e)) from None
    return lf


def refuse_platform_imports(lf: Mapping[str, Any]) -> None:
    """GiveBack for a leaf that pins platform imports: our check cannot stub a pinned import yet."""
    pins = ST.items(lf.get("platform_imports"))
    if pins:
        names = ", ".join(str(ST.obj(p).get("module") or p) for p in pins[:3])
        raise GiveBack(f"the leaf pins {len(pins)} platform import(s) ({names}), which our check cannot stub yet")


# ----------------------------------------------------------------------------- the Formalpedia imports


def apply_dropped(lf: Json, raw: Path) -> Json:
    """The leaf with prepare's recorded drop (raw/formalpedia-dropped.json) applied to its `fp` again (a resumed task
    rebuilds its leaf from the spec and the index); unchanged without a record."""
    try:
        rec = ST.obj(json.loads((raw / DROPPED).read_text()))
    except (OSError, ValueError):
        return lf
    fp = ST.obj(lf.get("fp"))
    if not fp:
        return lf
    why: dict[str, str | None] = {}
    for d in (ST.obj(x) for x in ST.items(rec.get("dropped"))):
        w = d.get("why")
        why[str(d["module"])] = None if w is None else str(w)
    return {**lf, "fp": drop_fp(fp, set(why), set(ST.strs(rec.get("defs"))), why)}


def leaf_imports(lf: Json, raw: Path) -> Json:
    """The leaf's Formalpedia imports for this run: an assembly repair's imports (`v14_asm_fp`) added to the leaf's,
    then prepare's drop applied last, so a stub that does not build cannot come back through the assembly's."""
    out = dict(lf)
    if out.get("v14_asm_fp"):
        out["fp"] = I.union_fp([ST.obj(out.get("fp")) or None, ST.obj(out["v14_asm_fp"])]) or out.get("fp")
    if out.get("fp"):
        out = apply_dropped(out, raw)
    return out


# ----------------------------------------------------------------------------- the leaf as the first prompt reads it


def seeded(raw: Path) -> bool:
    """The solution file starts as the statement proved by `sorry`: prepare's skeleton seed compiled
    (raw/skeleton.json `seeded`)."""
    f = raw / "skeleton.json"
    return f.exists() and bool(ST.obj(json.loads(f.read_text())).get("seeded"))


def _opt_str(x: object) -> str | None:
    return None if x is None else str(x)


def _opt_int(x: object) -> int | None:
    return None if x is None else int(cast(int, x))


def _failed(f: Json) -> P.FailedStep:
    return P.FailedStep(
        index=int(f["index"]),
        sig=_opt_str(f.get("sig")),
        why=_opt_str(f.get("why")),
        said=_opt_str(f.get("said")),
        claim=_opt_str(f.get("claim")),
        counterexample=_opt_str(f.get("counterexample")),
        disproof=_opt_str(f.get("disproof")),
    )


def _restart(x: object) -> P.Restart | None:
    rs = ST.obj(x)
    if not rs:
        return None
    return P.Restart(steps=_opt_int(rs.get("steps")), notes=_opt_str(rs.get("notes")))


def _offered(x: object) -> P.Offered | None:
    off = ST.obj(x)
    if not off:
        return None
    return P.Offered(
        proved=tuple(
            P.OfferedProved(where=str(o["where"]), sig=str(o["sig"]))
            for o in (ST.obj(v) for v in ST.items(off.get("proved")))
        ),
        false=tuple(
            P.OfferedFalse(
                where=str(o["where"]),
                sig=str(o["sig"]),
                counterexample=_opt_str(o.get("counterexample")),
                disproof=_opt_str(o.get("disproof")),
            )
            for o in (ST.obj(v) for v in ST.items(off.get("false")))
        ),
        notes=tuple(
            P.OfferedNote(where=str(o["where"]), sig=str(o["sig"]), said=str(o["said"]))
            for o in (ST.obj(v) for v in ST.items(off.get("notes")))
        ),
    )


def _earlier(x: Json) -> P.EarlierOutline:
    """v27: one earlier trial's outline task as the leaf holds it (`holes.seed.earlier_outlines`)."""
    return P.EarlierOutline(
        trial=str(x.get("trial") or ""),
        gen=int(x.get("gen") or 1),
        accepted=bool(x.get("accepted")),
        outcome=_opt_str(x.get("outcome")),
        reasons=tuple(
            P.EarlierReason(round=_opt_int(r.get("round")), outcome=_opt_str(r.get("outcome")), text=str(r["text"]))
            for r in (ST.obj(v) for v in ST.items(x.get("reasons")))
        ),
        not_written=bool(x.get("not_written")),
        time_cap=bool(x.get("time_cap")),
        notes=_opt_str(x.get("notes") or None),
    )


def _outline_task(lf: Json) -> P.OutlineTask:
    rep = ST.obj(lf.get("v13_repair"))
    history = [ST.obj(r) for r in ST.items(lf.get("v16_rejected"))]
    return P.OutlineTask(
        role="outline",
        min_holes=int(lf.get("outline_min_holes") or MIN_HOLES),
        failed=tuple(_failed(ST.obj(f)) for f in ST.items(lf.get("v5_failed"))),
        rejected=_opt_str(lf.get("v5_rejected") or None),
        rejected_history=tuple(
            P.Refusal(
                gen=_opt_int(r.get("gen")),
                round=_opt_int(r.get("round")),
                outcome=_opt_str(r.get("outcome")),
                text=_opt_str(r.get("text") or None),
            )
            for r in history
        ),
        repair=P.Repair(
            from_task=_opt_str(rep.get("from_task")),
            from_gen=_opt_int(rep.get("from_gen")),
            holes=tuple(ST.ints(rep.get("holes"))),
            false=tuple(ST.ints(rep.get("false"))),
        )
        if rep
        else None,
        seeded_from_outline=bool(lf.get("seed_text")),
        offered=_offered(lf.get("v13_offered")),
        carry=bool(lf.get("v13_carry")),
        earlier=tuple(_earlier(ST.obj(x)) for x in ST.items(lf.get("v27_outlines"))),
    )


def _hole_task(lf: Json) -> P.HoleTask:
    h = ST.obj(lf.get("hole"))
    sig = str(h.get("sig") or "")
    return P.HoleTask(
        role="hole",
        parent_theorem=str(h.get("parent_theorem") or h.get("parent_leaf") or "another theorem"),
        index=int(h.get("index") or 0),
        of=int(h["of"]),
        sig=sig,
        levels=tuple(ST.strs(h.get("levels"))),
        # holes since D12 read their statement without numeral ascriptions; an older hole's statement has none
        arith=E.arith_hole(sig),
        extra_defs={str(k): str(v) for k, v in ST.obj(lf.get("extra_defs")).items()},
        disproof_try=bool(lf.get("v9_disproof")),
        claim_exit=bool(lf["v15_claim_exit"]) if "v15_claim_exit" in lf else True,
        restart=_restart(lf.get("v13_restart")),
        continued=_continued(lf.get("continued")),
    )


def _continued(x: object) -> P.Continued | None:
    """v23 arm B: the second try continues the first try's file with its notes."""
    if x is None:
        return None
    notes = ST.obj(x).get("notes")
    return P.Continued(notes=str(notes) if notes else None)


def _rest_task(lf: Json) -> P.RestTask:
    ar = ST.obj(lf.get("v14_asm_repair"))
    return P.RestTask(
        role="rest",
        lines=tuple(ST.ints(lf.get("v5_lines"))),
        asm_repair=P.AsmRepairInput(errors=str(ar.get("errors") or ""), from_rest=ar.get("from") == "rest")
        if ar
        else None,
        restart=_restart(lf.get("v13_restart")),
    )


def prompt_role(lf: Mapping[str, Any]) -> P.Role:
    """The prompt's role of a run leaf (`v5_role`; a leaf outside the holes is an outline)."""
    r = lf.get("v5_role") or "skeleton"
    if r not in ROLE:
        raise ValueError(f"leaf {lf.get('id')}: no first prompt for role {r!r}")
    return ROLE[str(r)]


def prompt_leaf(lf: Json, raw: Path) -> P.Leaf:
    """The run leaf (leaf.json) as the first prompt reads it; `raw` is the task's evidence folder (prepare's
    skeleton.json says whether the solution file is seeded). A leaf with Formalpedia imports gets their prompt
    section (empty when an assembly's imports replaced it), and the rule that allows them."""
    fp = ST.obj(lf.get("fp"))
    role = prompt_role(lf)
    task: P.OutlineTask | P.HoleTask | P.RestTask
    match role:
        case "outline":
            task = _outline_task(lf)
        case "hole":
            task = _hole_task(lf)
        case "rest":
            task = _rest_task(lf)
    return P.Leaf(
        statement=P.Statement(
            slug=str(lf["slug"]),
            title=str(lf.get("title") or ""),
            preamble=str(lf["preamble"]),
            formal_statement=str(lf["formal_statement"]),
            natural_language=str(lf["natural_language_statement"]),
            closure=tuple(ST.strs(lf.get("closure"))),
        ),
        seeded=seeded(raw),
        formalpedia=str(fp.get("prompt") or "") if fp.get("imports") else None,
        task=task,
    )


# ----------------------------------------------------------------------------- the personal-data screen


def pii_hits(lf: Mapping[str, Any], mirror: Path, prompt_text: str) -> list[Json]:
    """What in the task's first prompt and its definitions (a hole's outline modules, then the selection mirror's
    definition modules) the gateway would take for personal data: [{"kind", "masked", "in"}]."""
    texts = {"prompt": prompt_text, **{f"Definitions/Def_{s}.lean": t for s, t in def_texts(lf, mirror).items()}}
    return [{**h, "in": k} for k, t in texts.items() for h in pii.hits(t)]


def def_texts(lf: Mapping[str, Any], mirror: Path) -> dict[str, str]:
    """The leaf's definition modules as its task's workspace has them, by name (`Def_<name>.lean`): a hole's outline
    modules (`extra_defs`), then the selection mirror's modules of its closure that are on this host."""
    extra = {str(k): str(v) for k, v in ST.obj(lf.get("extra_defs")).items()}
    out = dict(extra)
    for s in ST.strs(lf.get("closure")):
        p = mirror / "Definitions" / f"Def_{s}.lean"
        if s not in extra and p.exists():
            out[s] = p.read_text()
    return out
