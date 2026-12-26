# SPDX-License-Identifier: Apache-2.0
"""A plan's tasks: each leaf's first (outline) task, as the research runtime's `p2m_queue.py add` makes it.

The plan (`data/plan.schema.json`) names blocks of leaves; a block's settings win over the plan's `lanes` entry for
its lane, which wins over the plan's own (`opt`). Each leaf gets the task `<trial>-<leaf id>-s1`, of the kind its
scaffold is claimed as, with a spec (version 2) that freezes everything its later tasks copy: the caps, the pins, the
plan's limits, the band of a trial t<N> (its tasks are claimed after every earlier trial's). What comes from the
scaffold is its declaration's `post` block (round 1, the fix rounds, the statement index export) and its reserve and
step pre-check settings (a case-capped leaf's first outline is cut to the budget, as the runner's reserve would).

The spec's keys are written in the research runtime's order, so the same plan gives the same bytes from either poster.
The statement index is not looked up here: a leaf's first task is gated by the worker that claims it.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Literal, cast

from jsonschema import Draft202012Validator

from prove2me_agent.runtime import gateway, prompts, scaffold
from prove2me_agent.runtime import leaf as LF
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.post.registry import LEAF_ID_RE, Registry
from prove2me_agent.runtime.spec import SPEC_VERSION

Json = dict[str, Any]
TRIAL_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,15}$")
GROUP_RE = re.compile(r"^[a-z0-9-]{1,32}$")
SELECTION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[a-z0-9-]*$")
RUBRIC_ID_RE = re.compile(r"^[0-9a-f]{12}$")
VERSION_RE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?")
LANES = ("default", "hard", "continuation", "calibration")
RUBRIC_CLASSES = ("easy", "moderate", "moderate-hard", "hard", "research-level")
# the hole limits a plan may set, and each one's least value; they travel in the spec to every child task
V5_LIMITS = {"hole_attempts": 1, "skeletons": 1, "hole_fix_rounds": 0}
# a trial t<N>'s tasks take orders N * BAND + 1 + the block's order, so a new trial's tasks (and their children) come
# after every earlier trial's; the gateway's largest order is 1,000,000
BAND = 1000
MAX_THINKING_BUDGET = 32768  # the gateway's: 0 .. max_tokens, -1 the node's own
PII_STEPS, PII_MINUTES = 30, 30  # the caps the personal-data screen renders the first prompt with (the runner's too)
DEFAULT_CREATOR = "owner"
INDEX_NOTE = "no statement index on this machine: the leaves are gated by the workers at their first task"


class PlanError(ValueError):
    """A plan the poster refuses (nothing is posted)."""


@functools.cache
def _validator() -> Draft202012Validator:
    path = resources.files("prove2me_agent.runtime").joinpath("data", "plan.schema.json")
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def errors(doc: object) -> list[str]:
    """Every way `doc` breaks the plan format, as `path: message` lines."""
    found: list[Any] = list(_validator().iter_errors(cast(Any, doc)))  # pyright: ignore[reportUnknownMemberType]
    return sorted(f"{'/'.join(str(p) for p in e.absolute_path) or '(plan)'}: {e.message}" for e in found)


def load(path: Path) -> Json:
    """A plan file, validated; PlanError naming every error."""
    try:
        doc: object = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise PlanError(f"{path.name}: not JSON ({e})") from None
    errs = errors(doc)
    if errs:
        raise PlanError(f"{path.name} is not a plan:\n" + "\n".join(errs))
    return cast(Json, doc)


def trial_band(trial_id: str) -> int | None:
    m = re.fullmatch(r"t(\d{1,3})", trial_id)
    return int(m.group(1)) * BAND if m else None


def version(v: object) -> tuple[int, int, int]:
    m = VERSION_RE.match(str(v or ""))
    if not m:
        raise PlanError(f"version {v!r}: N.N or N.N.N")
    return int(m[1]), int(m[2]), int(m[3] or 0)


def plan_pins(plan: Json, sc: scaffold.Scaffold, index: bool) -> Json:
    """What a plan freezes into each spec: the scaffold, its kind, the spec version, the least harness release (the
    plan's or the scaffold's, whichever is higher), the statement index export (required when the index is on)."""
    p = cast(Json, plan.get("pins") or {})
    if p.get("scaffold") not in (None, sc.scaffold):
        raise PlanError(f"plan pins: scaffold {p['scaffold']!r} but the plan runs {sc.scaffold!r}")
    hm = max(version(p.get("harness_min") or sc.harness_min), version(sc.harness_min))
    out: Json = {
        "scaffold": sc.scaffold,
        "kind": sc.claim_kind,
        "spec": SPEC_VERSION,
        "harness_min": ".".join(map(str, hm)),
    }
    si = p.get("statement_index")
    own = sc.post.statement_index
    if index:
        if not (isinstance(si, str) and re.fullmatch(r"[0-9a-f]{12,40}", si)):
            raise PlanError('plan pins: the index is on, so pin its export: "statement_index": "<commit, 12-40 hex>"')
        if not (si.startswith(own) or own.startswith(si)):
            raise PlanError(f"plan pins: statement_index {si[:12]}, but scaffold {sc.scaffold} runs on {own[:12]}")
        out["statement_index"] = si
    elif si:
        raise PlanError("plan pins: statement_index pinned but the plan has no index")
    return out


def outline_task(trial: str, lid: str) -> str:
    """A leaf's first outline task: `<trial>-<leaf id>-s1`."""
    if not LEAF_ID_RE.match(lid):
        raise PlanError(f"leaf id {lid!r}: p2m- and 6 or 8 hex")
    return f"{trial}-{lid}-s1"


def selection_leaves(root: Path, snap: str, names: list[str]) -> list[Json]:
    """The leaves `names` (aliases) of selection `snap`, in that order."""
    f = root / "raw" / snap / "selection.json"
    try:
        doc = ST.obj(json.loads(f.read_text(encoding="utf-8")))
    except (OSError, ValueError) as e:
        raise PlanError(f"selection {snap}: raw/{snap}/selection.json does not read ({e})") from None
    known = {str(x["id"]): x for x in map(ST.obj, ST.items(doc.get("leaves"))) if x.get("id")}
    missing = [n for n in names if n not in known]
    if missing:
        raise PlanError(f"unknown leaf id(s) {missing}; known: {sorted(known)}")
    return [dict(known[n]) for n in names]


def pii_hits(sc: scaffold.Scaffold, lf: Json, mirror: Path) -> list[Json]:
    """What in the leaf's first prompt and its definitions the gateway would take for personal data (the runner's
    screen, `stages.RunnerStages.pii_hits`, on the selection leaf)."""
    run = {**lf, "v5_role": "skeleton"}
    text = prompts.first_prompt(sc, LF.prompt_leaf(run, mirror / ".no-evidence"), PII_STEPS, PII_MINUTES).text
    return LF.pii_hits(run, mirror, text)


# ------------------------------------------------------------------------ the reserve: a case-capped first outline


def precheck_min(sc: scaffold.Scaffold) -> float:
    """An outline task's step pre-check, at most: its timeout."""
    return sc.step_precheck.timeout_s / 60


def full_cap_min(spec: Json, sc: scaffold.Scaffold) -> float:
    """An outline task's model minutes at most: round 1, every fix round, the step pre-check; its `reserve_min` when
    lower."""
    c = cast(Json, spec["caps"])
    full = float(c["minutes"] or 0) + int(c["fix_rounds"] or 0) * float(c["fix_minutes"] or 0) + precheck_min(sc)
    r = spec.get("reserve_min")
    return min(full, float(r)) if isinstance(r, int | float) and not isinstance(r, bool) else full


def clamp(spec: Json, cap_min: float, floor_min: float, sc: scaffold.Scaffold) -> Json:
    """The spec with its caps cut to `cap_min` model minutes in all: the fix rounds kept when round 1 still gets
    `floor_min`, else none and round 1 the whole cap; `reserve_min` records the cap."""
    c = dict(cast(Json, spec["caps"]))
    if cap_min < full_cap_min({**spec, "reserve_min": None}, sc):
        fixes = int(c["fix_rounds"] or 0) * float(c["fix_minutes"] or 0)
        room = cap_min - precheck_min(sc)  # the outline's pre-check stays reserved
        if room - fixes >= floor_min:
            c["minutes"] = math.floor(room - fixes)
        else:
            c.update(minutes=max(1, math.floor(room)), fix_rounds=0)
    return {**spec, "caps": c, "reserve_min": math.floor(cap_min)}


# ----------------------------------------------------------------------------- the plan's tasks


@dataclass(frozen=True)
class Tasks:
    tasks: list[Json]  # in claim order
    left: list[str]  # the leaves left out, and why
    pii: list[tuple[str, str]] = field(
        default_factory=list[tuple[str, str]]
    )  # (selection, leaf) left out as personal data


def _int_at_least(v: object, lo: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= lo


def _limits(opt: Callable[[str], Any], i: int) -> Json:
    out: Json = {}
    for k, lo in V5_LIMITS.items():
        v = opt(k)
        if v is None:
            continue
        if not _int_at_least(v, lo):
            raise PlanError(f"plan block {i}: {k} must be a whole number >= {lo}, not {v!r}")
        out[k] = v
    return out


def _scaffold(name: str) -> scaffold.Scaffold:
    try:
        sc = scaffold.load(scaffold.name(name))
    except scaffold.ScaffoldError as e:
        raise PlanError(f"plan: {e}") from None
    if scaffold.unbuilt(sc):
        raise PlanError(f"plan: scaffold {name!r} turns on {', '.join(scaffold.unbuilt(sc))}, not built yet")
    return sc


@dataclass(frozen=True, kw_only=True)
class AbPlan:
    """A plan's A/B (`ab`): its leaves but the calibration lane's split between the plan's scaffold (arm `main`) and
    `sc` (arm `ab`), randomised by `seed` within each stratum (`strata`: leaf id or alias -> stratum)."""

    sc: scaffold.Scaffold
    seed: str
    strata: dict[str, str]


@dataclass(frozen=True, kw_only=True)
class PlanSettings:
    """What a plan says for all its blocks: the trial, its scaffold, the band of a trial t<N> (or of the trial a
    bench is paired with), and what every task's spec and record copy."""

    trial: str
    sc: scaffold.Scaffold
    ab: AbPlan | None = None
    band: int | None
    lanes: Json
    submit_auto: bool
    submit_disproofs: bool  # with submit_auto: a leaf our check disproves is submitted too (proof_type disprove)
    max_tries: Any  # as the plan gives it (None: the default)
    created_by: str


@dataclass(frozen=True, kw_only=True)
class Block:
    """One block of a plan, checked: its own settings over its lane's entry over the plan's, and what the scaffold
    gives where none of them says."""

    group: str
    selection: str
    lane: str | None
    leaves: list[str]  # as the plan names them: ids or aliases
    classes: dict[str, str]
    rubric: object
    order: int
    thinking_budget: Any
    caps: Json  # round 1 and the fix rounds
    index: bool
    outline_min_holes: Any
    limits: Json
    pins: Json
    case_cap: Json | None
    probe: bool
    preserve_thinking: bool  # a bench arm (off unless the plan, the lane or the block says so)


def plan_settings(plan: Json) -> PlanSettings:
    """The plan's own settings; PlanError for a trial id or a scaffold this runtime does not take."""
    trial_id = str(plan["trial"])
    if not TRIAL_RE.match(trial_id):
        raise PlanError(f"plan: trial {trial_id!r} must be 1-16 of a-z, 0-9, '.', '-' (e.g. t4)")
    sc = _scaffold(str(plan["scaffold"]))
    ab = cast(Json | None, plan.get("ab"))
    if ab is not None and ab["scaffold"] == sc.scaffold:
        raise PlanError(f"plan ab: scaffold {sc.scaffold!r} is the plan's own; an A/B needs another")
    return PlanSettings(
        trial=trial_id,
        sc=sc,
        ab=AbPlan(sc=_scaffold(str(ab["scaffold"])), seed=str(ab["seed"]), strata=dict(ab.get("strata") or {}))
        if ab is not None
        else None,
        band=trial_band(trial_id) or trial_band(str(plan.get("paired_with") or "")),
        lanes=cast(Json, plan.get("lanes") or {}),
        submit_auto=plan.get("submit", "off") == "auto",
        submit_disproofs=plan.get("submit_disproofs") is True,
        max_tries=plan.get("max_tries"),
        created_by=plan.get("created_by") or DEFAULT_CREATOR,
    )


def ledger_isolate(plan: Json, trial_id: str) -> bool:
    """Whether the plan's tasks keep a ledger of their own; PlanError for a trial t<N>."""
    iso = plan.get("ledger_isolate")
    if iso and trial_band(trial_id) is not None:
        raise PlanError("plan: ledger_isolate is for benches, not for a trial t<N> (its proofs serve later trials)")
    return bool(iso)


def _order(b: Json, i: int, band: int | None) -> int:
    """The block's order: its own (else its place in the plan), within the trial's band when there is one."""
    order = int(b.get("order", i))
    if band is None:
        return order
    if not 0 <= order < BAND - 1:
        raise PlanError(f"plan block {i}: order {order}: 0-{BAND - 2} within a trial's band")
    return band + 1 + order


def block_settings(plan: Json, ps: PlanSettings, i: int, b: Json) -> Block:
    """Block `i` of the plan, checked without reading a file; PlanError names the first setting that is wrong."""
    sc = ps.sc
    lane_cfg = cast(Json, ps.lanes.get(str(b.get("lane"))) or {})

    def opt(k: str) -> Any:
        return b.get(k, lane_cfg.get(k, plan.get(k)))

    def or_scaffold(k: str, own: int) -> Any:
        return own if opt(k) is None else opt(k)

    group, snap = str(b.get("group") or ""), str(b.get("selection") or "")
    if not GROUP_RE.match(group) or not SELECTION_RE.match(snap):
        raise PlanError(
            f"plan block {i}: group (a-z, 0-9, -) and selection (raw/<selection>/selection.json) are required"
        )
    lane = cast(str | None, b.get("lane"))
    if lane is not None and (lane == "calibration") != (group == "calibration"):
        raise PlanError(
            f"plan block {i}: lane {lane!r} with group {group!r}: the calibration lane is the calibration group"
        )
    classes = cast(dict[str, str], b.get("classes") or {})
    rubric = b.get("rubric")
    leaves = [str(x) for x in cast(list[Any], b["leaves"])]
    if any(c not in RUBRIC_CLASSES for c in classes.values()) or set(classes) - set(leaves):
        raise PlanError(f"plan block {i}: classes must map the block's leaves to one of {RUBRIC_CLASSES}")
    if rubric is not None and not RUBRIC_ID_RE.match(str(rubric)):
        raise PlanError(f"plan block {i}: rubric {rubric!r}: the rubric's 12-hex id")
    order = _order(b, i, ps.band)
    tb = opt("thinking_budget")
    if tb is not None and not (tb == -1 or 0 <= tb <= MAX_THINKING_BUDGET):
        raise PlanError(f"plan block {i}: thinking_budget must be -1 or 0..{MAX_THINKING_BUDGET}")
    index = bool(opt("index")) or sc.post.index  # a plan turns the index on; off is the scaffold's to say
    omh = opt("outline_min_holes")
    if omh is not None and not _int_at_least(omh, 1):
        raise PlanError(f"plan block {i}: outline_min_holes must be a whole number >= 1")
    limits = _limits(opt, i)
    return Block(
        group=group,
        selection=snap,
        lane=lane,
        leaves=leaves,
        classes=classes,
        rubric=rubric,
        order=order,
        thinking_budget=tb,
        caps={
            "steps": or_scaffold("steps", sc.post.round1.steps),
            "minutes": or_scaffold("minutes", sc.post.round1.minutes),
            "fix_rounds": or_scaffold("fix_rounds", sc.post.fix.rounds),
            "fix_steps": or_scaffold("fix_steps", sc.post.fix.steps),
            "fix_minutes": or_scaffold("fix_minutes", sc.post.fix.minutes),
        },
        index=index,
        outline_min_holes=omh,
        limits=limits,
        pins=plan_pins(plan, sc, index),
        case_cap=cast(Json | None, b.get("case_cap", plan.get("case_cap"))),
        probe=bool(opt("probe")),
        preserve_thinking=opt("preserve_thinking") is True,
    )


def block_leaves(root: Path, reg: Registry, blk: Block) -> list[Json]:
    """The block's leaves from its selection, in the plan's order (a leaf named by its id is found by the alias the
    registry gives it there)."""
    names = [reg.alias_in(n, blk.selection) if LEAF_ID_RE.match(n) else n for n in blk.leaves]
    return selection_leaves(root, blk.selection, names)


def pii_note(lf: Json, hits: list[Json]) -> str:
    """Why a leaf with personal data in its first prompt or definitions is left out."""
    return (
        f"{lf['id']}: the gateway would refuse it as personal data ({len(hits)} hits, e.g. "
        f"{hits[0]['kind']} in {hits[0]['in']})"
    )


def _within_case_cap(spec: Json, cap: Json, sc: scaffold.Scaffold) -> Json:
    """The spec with the leaf's case cap, and its first outline cut to the cap's budget when it has one."""
    spec["case_cap"] = {**cap, "from_gen": 1}
    gpu_h = cap.get("gpu_h")
    if gpu_h:
        budget = float(gpu_h) * 60  # the first outline within the leaf's budget
        if budget < full_cap_min(spec, sc):
            return clamp(spec, budget, sc.reserve_min_task_min, sc)
    return spec


# ----------------------------------------------------------------------------- a plan's A/B

ArmName = Literal["main", "ab"]


def ab_arms(leaves: list[tuple[str, str]], seed: str) -> dict[str, ArmName]:
    """Each leaf's arm, from (leaf, stratum) pairs: within each stratum its leaves in the order of a hash of the seed,
    the stratum and the leaf, then main and ab in turn; an odd stratum's extra leaf alternates between the arms from
    one stratum to the next, so the arms differ by at most one leaf in all and in each stratum."""
    by: dict[str, list[str]] = {}
    for lid, stratum in leaves:
        by.setdefault(stratum, []).append(lid)
    out: dict[str, ArmName] = {}
    flip = 0
    for stratum in sorted(by):
        ls = sorted(by[stratum], key=lambda x: hashlib.sha256(f"{seed}\0{stratum}\0{x}".encode()).hexdigest())
        for k, lid in enumerate(ls):
            out[lid] = "main" if (k + flip) % 2 == 0 else "ab"
        flip ^= len(ls) % 2
    return out


def ab_stratum(ab: AbPlan, lid: str, alias: str) -> str:
    """The leaf's stratum in the plan's A/B, by its id or by its alias ("" when the plan names none)."""
    return ab.strata.get(lid, ab.strata.get(alias, ""))


def ab_split(blk: Block) -> bool:
    """A block whose leaves an A/B splits: every block but the calibration lane's (it keeps its own scaffold)."""
    return blk.lane != "calibration" and blk.group != "calibration"


def ab_settings(plan: Json, ps: PlanSettings, ab: AbPlan) -> tuple[Json, PlanSettings]:
    """The plan and its settings as the A/B's other arm runs them: its scaffold, the plan's pins but the scaffold."""
    pins = {k: v for k, v in cast(Json, plan.get("pins") or {}).items() if k != "scaffold"}
    other = {**plan, "scaffold": ab.sc.scaffold, "pins": pins}
    return other, dataclasses.replace(ps, sc=ab.sc, ab=None)


def leaf_spec(
    ps: PlanSettings,
    blk: Block,
    lf: Json,
    lid: str,
    tid: str,
    *,
    allow_pii: bool,
    isolate: bool,
    ab: Json | None = None,
) -> Json:
    """The spec of a leaf's first task, its keys in the research poster's order."""
    spec: Json = {
        "v": SPEC_VERSION,
        "trial": ps.trial,
        "leaf": lf["id"],
        "selection": blk.selection,
        "group": blk.group,
        "leaf_group": lf.get("group"),
        "theorem": lf["theorem_name"],
        "scaffold": ps.sc.scaffold,
        "thinking_budget": blk.thinking_budget,
        "allow_pii": allow_pii,
        "caps": dict(blk.caps),
    }
    if blk.lane is not None:
        spec["lane"] = blk.lane
    # by leaf id or by alias
    cls = blk.classes.get(lid) if lid in blk.classes else blk.classes.get(str(lf["id"]))
    if cls:
        spec["rubric_class"] = cls
    if blk.rubric:
        spec["rubric"] = blk.rubric
    spec.update(order=blk.order, v5={"role": "skeleton", "gen": 1, "task": tid}, **blk.limits)
    if blk.outline_min_holes is not None:
        spec["outline_min_holes"] = blk.outline_min_holes
    if blk.case_cap is not None:
        spec = _within_case_cap(spec, blk.case_cap, ps.sc)
    if isolate:
        spec["ledger_isolate"] = True
    if blk.probe:
        spec["probe"] = True
    if blk.preserve_thinking:
        spec["preserve_thinking"] = True
    if blk.lane == "continuation":  # its outlines are offered the leaf's earlier trials' record
        spec["carry"] = True
    if ab is not None:  # the plan's A/B: the leaf's arm, recorded in every task of the leaf
        spec["ab"] = ab
    if blk.index:
        spec["index"] = True
    spec.update(leaf_id=lid, pins=blk.pins, max_tries=int(ps.max_tries or 2), selection_label=True)
    if ps.band is not None:
        spec["band"] = ps.band
    if ps.submit_auto:
        spec["submit"] = "auto"
    if ps.submit_disproofs:
        spec["submit_disproofs"] = True
    return spec


def first_task(ps: PlanSettings, blk: Block, lf: Json, spec: Json, tid: str) -> Json:
    """The gateway's record of a leaf's first (outline) task."""
    lane = f", {blk.lane} lane" if blk.lane else ""
    title = gateway.safe_text(f"prove2me {ps.trial} {lf['id']} ({blk.group}{lane})", 200)
    t = gateway.task_record(spec, tid, title, blk.order, "skeleton", gen=1)
    return {**t, "created_by": ps.created_by}


def tasks(plan: Json, root: Path, allow_pii: bool = False) -> Tasks:
    """The plan's tasks (validated with `load` first) from the selections and the registry under `root`."""
    ps = plan_settings(plan)
    reg = Registry(root / "leaves.jsonl")
    isolate = ledger_isolate(plan, ps.trial)
    if ps.submit_auto and (ps.trial.startswith("bench") or isolate):
        # a bench's proofs are a measurement in a ledger of its own; its runners never submit them either
        raise PlanError(f"plan: {ps.trial} is a bench (or keeps its own ledger): submit must be off")
    if ps.submit_disproofs and not ps.submit_auto:
        raise PlanError('plan: submit_disproofs submits what our check disproves only with "submit": "auto"')
    out: list[Json] = []
    left: list[str] = []
    pii: list[tuple[str, str]] = []
    seen: set[str] = set()
    todo: list[tuple[int, Json, Block, Json, str, str, bool]] = []
    for i, b in enumerate(cast(list[Json], plan["blocks"])):
        blk = block_settings(plan, ps, i, b)
        for lf in block_leaves(root, reg, blk):
            lid = reg.leaf_ref(lf, blk.selection)
            tid = outline_task(ps.trial, lid)
            if tid in seen:
                raise PlanError(f"plan: leaf {lf['id']} twice")
            seen.add(tid)
            hits = pii_hits(ps.sc, lf, root / "raw" / blk.selection / "mirror")
            if hits and not allow_pii:
                left.append(pii_note(lf, hits))
                pii.append((blk.selection, str(lf["id"])))
                continue
            todo.append((i, b, blk, lf, lid, tid, bool(hits)))
    ab = ps.ab
    strata = (
        {lid: ab_stratum(ab, lid, str(lf["id"])) for _, _, blk, lf, lid, _, _ in todo if ab_split(blk)} if ab else {}
    )
    arms = ab_arms(sorted(strata.items()), ab.seed) if ab else {}
    other = ab_settings(plan, ps, ab) if ab else None
    for i, b, blk, lf, lid, tid, hit in todo:
        arm = arms.get(lid)
        rec: Json | None = None
        lps, lblk = ps, blk
        if ab is not None and arm is not None:
            rec = {"arm": arm, "scaffold": ps.sc.scaffold, "stratum": strata[lid], "seed": ab.seed}
            if arm == "ab" and other is not None:
                lps = other[1]
                lblk = block_settings(other[0], lps, i, b)
                rec["scaffold"] = lps.sc.scaffold
        spec = leaf_spec(lps, lblk, lf, lid, tid, allow_pii=hit, isolate=isolate, ab=rec)
        out.append(first_task(lps, lblk, lf, spec, tid))
    out.sort(key=lambda t: int(t["order"]))  # stable: within an order, the plan's sequence
    return Tasks(out, left, pii)


def order_notes(plan: Json) -> list[str]:
    """Blocks of the continuation or hard lane ordered after a default-lane block: the longest leaves should be claimed
    first, or the trial ends on a tail with idle slots. A note, not a refusal."""
    bs = [
        (int(b.get("order", i)), b.get("lane"), cast(list[Any], b.get("leaves") or []))
        for i, b in enumerate(cast(list[Json], plan.get("blocks") or []))
    ]
    first_default = min((o for o, lane, _ in bs if lane == "default"), default=None)
    if first_default is None:
        return []
    return [
        f"{lane} block {', '.join(map(str, leaves))} (order {o}) comes after the default lane (order {first_default}): "
        "put the long leaves first"
        for o, lane, leaves in bs
        if lane in ("continuation", "hard") and o > first_default
    ]


def line(t: Json) -> str:
    """A task in one line: id, order, group, selection, scaffold, caps, and what the spec adds."""
    sp = cast(Json, t["spec"])
    c = cast(Json, sp["caps"])
    out = (
        f"{t['id']:<12} order {t['order']:>3}  {sp['group']:<12} {sp['selection']}  "
        f"{sp['scaffold']}  r1 {c['steps']}/{c['minutes']}  fix {c['fix_rounds']}x{c['fix_steps']}/{c['fix_minutes']}"
    )
    if sp.get("index"):
        gate = cast(Json | None, sp.get("formalpedia_gate"))
        out += "  index" + (f" ({gate['action']})" if gate else "")
    hfr = sp.get("hole_fix_rounds")

    def lim(k: str) -> object:
        return sp.get(k) or "default"

    out += (
        f"  holes: fix {c['fix_rounds'] if hfr is None else hfr}x, attempts {lim('hole_attempts')}, "
        f"skeletons {lim('skeletons')}"
    )
    if sp.get("submit") == "auto":
        out += "  submit auto" + (" +disproofs" if sp.get("submit_disproofs") else "")
    if sp.get("bundle"):
        out += f"  bundle {str(sp['bundle'])[7:19]}"
    return out
