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

import functools
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, cast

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
    match name:
        case "v22" | "v23":
            return scaffold.load(name)
        case _:
            raise PlanError(f"plan: scaffold {name!r}; this runtime runs {', '.join(scaffold.SCAFFOLDS)}")


def tasks(plan: Json, root: Path, allow_pii: bool = False) -> Tasks:
    """The plan's tasks (validated with `load` first) from the selections and the registry under `root`."""
    trial_id = str(plan["trial"])
    if not TRIAL_RE.match(trial_id):
        raise PlanError(f"plan: trial {trial_id!r} must be 1-16 of a-z, 0-9, '.', '-' (e.g. t4)")
    sc = _scaffold(str(plan["scaffold"]))
    submit = plan.get("submit", "off")
    reg = Registry(root / "leaves.jsonl")
    band = trial_band(trial_id) or trial_band(str(plan.get("paired_with") or ""))
    iso = plan.get("ledger_isolate")
    if iso and trial_band(trial_id) is not None:
        raise PlanError("plan: ledger_isolate is for benches, not for a trial t<N> (its proofs serve later trials)")
    lanes = cast(Json, plan.get("lanes") or {})
    out: list[Json] = []
    left: list[str] = []
    pii: list[tuple[str, str]] = []
    seen: set[str] = set()
    plan_cap = plan.get("case_cap")
    for i, b in enumerate(cast(list[Json], plan["blocks"])):
        cap = cast(Json | None, b.get("case_cap", plan_cap))
        lane_cfg = cast(Json, lanes.get(str(b.get("lane"))) or {})

        def opt(k: str, b: Json = b, lane_cfg: Json = lane_cfg) -> Any:
            return b.get(k, lane_cfg.get(k, plan.get(k)))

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
        order = int(b.get("order", i))
        if band is not None:
            if not 0 <= order < BAND - 1:
                raise PlanError(f"plan block {i}: order {order}: 0-{BAND - 2} within a trial's band")
            order = band + 1 + order
        tb = opt("thinking_budget")
        if tb is not None and not (tb == -1 or 0 <= tb <= MAX_THINKING_BUDGET):
            raise PlanError(f"plan block {i}: thinking_budget must be -1 or 0..{MAX_THINKING_BUDGET}")
        fix_rounds = sc.post.fix.rounds if opt("fix_rounds") is None else opt("fix_rounds")
        fix_steps = sc.post.fix.steps if opt("fix_steps") is None else opt("fix_steps")
        fix_minutes = sc.post.fix.minutes if opt("fix_minutes") is None else opt("fix_minutes")
        index = bool(opt("index")) or sc.post.index  # a plan turns the index on; off is the scaffold's to say
        omh = opt("outline_min_holes")
        if omh is not None and not _int_at_least(omh, 1):
            raise PlanError(f"plan block {i}: outline_min_holes must be a whole number >= 1")
        limits = _limits(opt, i)
        pins = plan_pins(plan, sc, index)
        names = [reg.alias_in(n, snap) if LEAF_ID_RE.match(n) else n for n in leaves]
        for lf in selection_leaves(root, snap, names):
            lid = reg.leaf_ref(lf, snap)
            tid = outline_task(trial_id, lid)
            if tid in seen:
                raise PlanError(f"plan: leaf {lf['id']} twice")
            seen.add(tid)
            hits = pii_hits(sc, lf, root / "raw" / snap / "mirror")
            if hits and not allow_pii:
                left.append(
                    f"{lf['id']}: the gateway would refuse it as personal data ({len(hits)} hits, e.g. "
                    f"{hits[0]['kind']} in {hits[0]['in']})"
                )
                pii.append((snap, str(lf["id"])))
                continue
            steps = sc.post.round1.steps if opt("steps") is None else opt("steps")
            minutes = sc.post.round1.minutes if opt("minutes") is None else opt("minutes")
            spec: Json = {
                "v": SPEC_VERSION,
                "trial": trial_id,
                "leaf": lf["id"],
                "selection": snap,
                "group": group,
                "leaf_group": lf.get("group"),
                "theorem": lf["theorem_name"],
                "scaffold": sc.scaffold,
                "thinking_budget": tb,
                "allow_pii": bool(hits),
                "caps": {
                    "steps": steps,
                    "minutes": minutes,
                    "fix_rounds": fix_rounds,
                    "fix_steps": fix_steps,
                    "fix_minutes": fix_minutes,
                },
            }
            if lane is not None:
                spec["lane"] = lane
            cls = classes.get(lid) if lid in classes else classes.get(str(lf["id"]))  # by leaf id or by alias
            if cls:
                spec["rubric_class"] = cls
            if rubric:
                spec["rubric"] = rubric
            spec.update(order=order, v5={"role": "skeleton", "gen": 1, "task": tid}, **limits)
            if omh is not None:
                spec["outline_min_holes"] = omh
            if cap is not None:
                spec["case_cap"] = {**cap, "from_gen": 1}
                gpu_h = cap.get("gpu_h")
                if gpu_h:
                    budget = float(gpu_h) * 60  # the first outline within the leaf's budget
                    if budget < full_cap_min(spec, sc):
                        spec = clamp(spec, budget, sc.reserve_min_task_min, sc)
            if iso:
                spec["ledger_isolate"] = True
            if opt("probe"):
                spec["probe"] = True
            if lane == "continuation":  # its outlines are offered the leaf's earlier trials' record
                spec["carry"] = True
            if index:
                spec["index"] = True
            title = gateway.safe_text(
                f"prove2me {trial_id} {lf['id']} ({group}{', ' + lane + ' lane' if lane else ''})", 200
            )
            spec.update(
                leaf_id=lid,
                pins=pins,
                max_tries=int(plan.get("max_tries") or 2),
                selection_label=True,
            )
            if band is not None:
                spec["band"] = band
            if submit == "auto":
                spec["submit"] = "auto"
            t = gateway.task_record(spec, tid, title, order, "skeleton", gen=1)
            out.append({**t, "created_by": plan.get("created_by") or DEFAULT_CREATOR})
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
        out += "  submit auto"
    if sp.get("bundle"):
        out += f"  bundle {str(sp['bundle'])[7:19]}"
    return out
