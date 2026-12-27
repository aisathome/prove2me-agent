# SPDX-License-Identifier: Apache-2.0
"""Whether a plan may be posted: the research runtime's rule, applied to the trial's settings file.

A trial t<N> (N >= 21) is posted only under its settings file (the research runtime's trials/tN.json, schema
p2m-trial/1, or the selection's own, p2m-selection/1): the file must be there, carry an approval line (`approved`,
null until the trial is approved), and the plan must be made from it: the plan's settings as the file's `plan`, its
scaffold, case cap and pins those of the default lane (or of a split's arm) or of the moderate-hard leaves, and its A/B
(`ab`, its other scaffold) the lane's (`lanes.<lane>.ab`), none when the lane has none. A block or
a lane entry may not change an approved setting, and a block's own case cap may only be tighter. A plan that
submits what our check disproves (`submit_disproofs` true) needs its settings' `plan` to say `submit_disproofs` true
too: the approval of a trial's proofs is not one of its disproofs.

A paired run's bench `bench-t<N>-<scaffold>` (`paired_with` t<N>) is posted under trial N's settings file when its
default lane names a pairing of benches (`lanes.default.paired`: `control`, the lane's scaffold, its candidate arms,
`candidate` (one scaffold) or `candidates` (a list of one or more, no two the same), at most one of the two, each
another scaffold this runtime runs, and `benches`, exactly bench-t<N>-<control> and bench-t<N>-<each other arm>): the
trial's approval covers every arm. A pairing may name model arms as well or instead, `models` (arm -> model; an arm
is 1-5 of a-z and 0-9, a letter first, not a scaffold's name, and its bench is bench-t<N>-<arm>): a model arm runs the
control's scaffold and the lane's pins on its own model (its plan's `model`, which every task's spec carries; posted
with --release), and the control is the arm on the runners' own model. A pairing needs at least one arm besides the
control (a candidate or a model): a model bench without its control on the same leaves is refused. Each arm's plan is
the trial's `plan` settings but `submit` "off" (and no `submit_disproofs`), its own ledger (`ledger_isolate`), its
arm's scaffold and pins (the lane's for the control and a model arm, the candidate scaffold's own for a candidate),
`model` for a model arm only, the lane's case cap as written (a token-capped scaffold reads it in its budget-minutes),
no setting of its own (a block's neither), no calibration block, and the same blocks as every other arm's plan beside
it (`plans/<other bench>.json`, each of which must be there and pass too), so all arms run the same leaves in the same
orders. The poster refuses every other plan: a trial before 21, any other bench, a trial's plan that names a model.

A model bench may take its control from earlier production results instead of a posted control arm:
`control_results` (leaf -> the earlier trial t<M>, M below N, or a list of them) in place of the control's bench, with
`models` and no candidate (a scaffold's candidate always needs its control posted beside it), and `benches` exactly
the model arms' (`results_errors`). At the post (`baseline_errors`, called by the poster with its tasks and the
gateway's public task list), every leaf of the arm needs an entry and every entry a leaf of the arm, and each named
trial must have run the leaf on the control scaffold on the runners' own model: a plan of that trial beside it
(`plans/t<M>.json` or `plans/t<M>-*.json`, its `trial` t<M>) that runs the leaf and names no model, and on the task
list a finished task (`done`) of the trial and the leaf with the control's `scaffold` label and none of them open.

A refusal states a case cap as the settings write it, in GPU-h; under a scaffold that counts completion tokens
(`budget_unit`) its tokens follow (`compute.token_note`), so the cap reads in the unit the leaves will spend. A
minute scaffold's wording is unchanged.
"""

from __future__ import annotations

import functools
import json
import re
from importlib import resources
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator

from prove2me_agent.replenish.trigger import is_submit
from prove2me_agent.runtime import compute, scaffold
from prove2me_agent.runtime.post.registry import Registry, RegistryError
from prove2me_agent.selection import tasklist

Json = dict[str, Any]
FIRST = 21  # trials before 21 have no settings file


class ApprovalError(ValueError):
    """A settings file that does not read or does not validate."""


SELECTION = "p2m-selection/1"  # the selection's settings file (selection/data/settings.schema.json)


@functools.cache
def _validator(package: str, name: str) -> Draft202012Validator:
    path = resources.files(package).joinpath("data", name)
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def _from_selection(d: Json) -> Json:
    """A p2m-selection/1 file in the p2m-trial/1 shape this module checks: the leaves per source, the lanes'
    scaffold, cap and pins. Earlier settings (two lane sizes) had no such key: they took one leaf per source."""
    sel = cast(Json, d["selection"])
    lanes = cast(Json, d["lanes"])

    def lane(x: Json) -> Json:
        out = {"scaffold": x["scaffold"], "case_cap_gpu_h": x["case_cap_gpu_h"], "pins": dict(x.get("pins") or {})}
        return {**out, **({"ab": x["ab"]} if x.get("ab") else {})}

    return {
        "trial": d["trial"],
        "approved": d.get("approved"),
        "plan": d["plan"],
        "selection": {"per_source": 1 if "lane" in sel else sel["per_source"]},
        "lanes": {"default": lane(lanes["default"]), "moderate_hard": lane(lanes["moderate_hard"])},
    }


PAIRED_BENCH = re.compile(r"bench-t(?P<n>\d+)-(?P<arm>v\d+|[a-z][a-z0-9]{0,4})")
MODEL_ARM = re.compile(r"(?!v\d+$)[a-z][a-z0-9]{0,4}")  # a pairing's model arm (`models`): never a scaffold's name
# what a paired bench's plan may say besides the trial's `plan` settings (and `_` notes): no setting of its own
PAIRED_KEYS = frozenset(
    {"trial", "scaffold", "model", "submit", "case_cap", "ledger_isolate", "paired_with", "pins", "text", "blocks"}
)
# what a paired bench's block may say besides the trial's `plan` settings (and `_` notes): its leaves and their place,
# a tighter case cap; no setting of its own (a probe, the thinking, the hole limits) the approval does not name
PAIRED_BLOCK_KEYS = frozenset(
    {"group", "selection", "leaves", "order", "lane", "classes", "rubric", "orphans", "case_cap"}
)
LAST_BANDED = 999  # a trial's band (post/plan.py: N x 1000) is given to trials up to 999


def trial_number(trial_id: str) -> int | None:
    m = re.fullmatch(r"t(\d+)", trial_id)
    return int(m.group(1)) if m else None


def settings_trial(plan: Json) -> int | None:
    """The trial whose settings file approves `plan`: its own t<N>, or the trial a paired bench names in its id."""
    trial_id = str(plan.get("trial") or "")
    m = PAIRED_BENCH.fullmatch(trial_id)
    return int(m["n"]) if m else trial_number(trial_id)


def load(path: Path, n: int) -> Json:
    """Trial `n`'s settings from `path`; ApprovalError when it is not there or not right."""
    if not path.is_file():
        raise ApprovalError(f"no trial settings file {path.name} (trial {n}'s settings)")
    try:
        d: object = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ApprovalError(f"{path.name}: not JSON ({e})") from None
    selection = isinstance(d, dict) and cast(Json, d).get("schema") == SELECTION
    v = (
        _validator("prove2me_agent.selection", "settings.schema.json")
        if selection
        else _validator("prove2me_agent.runtime", "trial-settings.schema.json")
    )
    found: list[Any] = list(v.iter_errors(cast(Any, d)))  # pyright: ignore[reportUnknownMemberType]
    if found:
        errs = sorted(f"{'/'.join(str(p) for p in e.absolute_path) or '(file)'}: {e.message}" for e in found)
        raise ApprovalError(f"{path.name}: " + "; ".join(errs))
    doc = _from_selection(cast(Json, d)) if selection else cast(Json, d)
    if doc["trial"] != n:
        raise ApprovalError(f"{path.name}: trial {doc['trial']}, the plan's is {n}")
    return doc


def candidate_pins(name: str) -> Json | None:
    """A split's candidate plan's pins: its scaffold's own; None for a scaffold this runtime does not run."""
    if name not in scaffold.SCAFFOLDS:
        return None
    sc = scaffold.load(name)
    return {"scaffold": name, "harness_min": sc.harness_min, "statement_index": sc.post.statement_index}


def plan_mismatch(plan: Json, d: Json) -> list[str]:
    """Where a plan differs from its trial's settings: the plan settings, and the lane's or the moderate-hard leaves'
    scaffold, cap and (the lane's) pins."""
    settings = cast(Json, d["plan"])
    out = [f"{k}: plan {plan.get(k)!r}, settings {v!r}" for k, v in settings.items() if _differs(k, plan.get(k), v)]
    if plan.get("submit_disproofs") is True and settings.get("submit_disproofs") is not True:
        out.append("submit_disproofs: plan True, but the settings do not approve submitting disproofs")
    if plan.get("model") is not None:
        out.append(f"model: plan {plan['model']!r}; a trial runs the runners' model (a model is a paired bench's arm)")
    lanes = cast(Json, d["lanes"])
    lane, mh = cast(Json, lanes["default"]), cast(Json, lanes["moderate_hard"])
    blocks = cast(list[Json], plan.get("blocks") or [])
    ps = cast(Json, d["selection"]).get("per_source", 1)
    if any(b.get("lane") == "default" for b in blocks) and (plan.get("per_source") or 1) != ps:
        # a lane plan made under another source limit; the moderate-hard plan has no default-lane block
        out.append(f"per_source: plan {plan.get('per_source') or 1}, settings {ps}")
    cap = cast(Json, plan.get("case_cap") or {}).get("gpu_h")
    as_lane = (plan.get("scaffold"), cap, plan.get("pins")) == (lane["scaffold"], lane["case_cap_gpu_h"], lane["pins"])
    as_mh = (plan.get("scaffold"), cap) == (mh["scaffold"], mh["case_cap_gpu_h"])
    sp = cast(Json | None, lane.get("split"))
    as_cand = False
    if sp:
        pins = candidate_pins(str(sp["candidate"]))
        as_cand = pins is not None and (plan.get("scaffold"), cap, plan.get("pins")) == (
            sp["candidate"],
            lane["case_cap_gpu_h"],
            pins,
        )
    if sp and (as_lane or as_cand):
        # under a split each arm's plan marks its default-lane blocks with the arm; a plan made before the split would
        # queue the candidate's leaves on the lane's scaffold
        want = "control" if as_lane else "candidate"
        arms = {b.get("arm") for b in blocks if b.get("lane") == "default"}
        if arms != {want} or (as_cand and plan.get("campaign_part") != "candidate arm"):
            out.append(
                f"the split's {want} plan: its default-lane blocks are marked {sorted(map(str, arms))}, not all "
                f"`arm` {want!r}"
                + ("" if as_lane else ' with `campaign_part` "candidate arm"')
                + "; a plan made before the split is refused"
            )
    out += _overrides(plan, settings, cap)
    # an A/B within the plan is the lane's approved one, and a lane with one gets it; a split's candidate arm is a
    # default-lane plan too, so its A/B needs the lane's approval as well
    matched = lane if as_lane or as_cand else mh if as_mh else None
    if matched is not None:
        want_ab = cast(Json, matched.get("ab") or {}).get("scaffold")
        got_ab = cast(Json, plan.get("ab") or {}).get("scaffold")
        if want_ab != got_ab:
            out.append(f"ab: plan {got_ab!r}, settings {want_ab!r} (the A/B's other scaffold)")
    if not (as_lane or as_mh or as_cand):
        tn = compute.token_note
        out.append(
            f"scaffold {plan.get('scaffold')} cap {cap}{tn(plan.get('scaffold'), cap)}: neither the lane's "
            f"({lane['scaffold']}, {lane['case_cap_gpu_h']}{tn(lane['scaffold'], lane['case_cap_gpu_h'])}, its pins) "
            f"nor the moderate-hard leaves' ({mh['scaffold']}, {mh['case_cap_gpu_h']}"
            f"{tn(mh['scaffold'], mh['case_cap_gpu_h'])})"
        )
    return out


def _differs(key: str, got: object, want: object) -> bool:
    """Whether a plan's setting is not the approved one; `submit_disproofs` is off whether absent or false (a writer
    names it only when it is on)."""
    if key == "submit_disproofs":
        return (got is True) != (want is True)
    return got != want


def _overrides(plan: Json, settings: Json, cap: object) -> list[str]:
    """Where a block or a plan's lane entry changes what was approved: a setting (the poster takes a block's, then
    its lane entry's, then the plan's) other than the file's, or a block's case cap looser than the plan's."""
    out: list[str] = []
    lanes = cast(Json, plan.get("lanes") or {})
    for name, entry in lanes.items():
        for k, v in cast(Json, entry).items():
            if k in settings and v != settings[k]:
                out.append(f"lanes.{name}.{k}: {v!r}, settings {settings[k]!r}")
    for i, b in enumerate(cast(list[Json], plan.get("blocks") or [])):
        for k, v in b.items():
            if k in settings and v != settings[k]:
                out.append(f"block {i}: {k} {v!r}, settings {settings[k]!r}")
        if "case_cap" in b:
            own = b["case_cap"]
            gpu_h = cast(Json, own).get("gpu_h") if isinstance(own, dict) else None
            if isinstance(cap, (int, float)) and not (isinstance(gpu_h, (int, float)) and gpu_h <= cap):
                approved = compute.cap_text(plan.get("scaffold"), cap)
                out.append(f"block {i}: case_cap {own!r}, looser than the approved {approved}")
    return out


def pairing(d: Json) -> Json | None:
    """The settings' pairing of benches (`lanes.default.paired` with `benches`), else None."""
    pr = cast(Json, d["lanes"]["default"]).get("paired")
    return cast(Json, pr) if isinstance(pr, dict) and "benches" in pr else None


def paired_candidates(pr: Json) -> list[str]:
    """A pairing's candidate arms, in their order: `candidates`, or the one `candidate`."""
    if "candidates" in pr:
        cs = pr["candidates"]
        return [str(c) for c in cast(list[Any], cs)] if isinstance(cs, list) else []
    return [str(pr["candidate"])] if "candidate" in pr else []


def paired_models(pr: Json) -> dict[str, str]:
    """A pairing's model arms (`models`: arm -> model), in their order; {} when it names none."""
    ms = pr.get("models")
    return {str(k): str(v) for k, v in cast(Json, ms).items()} if isinstance(ms, dict) else {}


def pairing_errors(d: Json) -> list[str]:
    """What is wrong with the settings' pairing of benches: the control must be the lane's scaffold, the candidates
    (`candidate` or `candidates`, not both) other scaffolds this runtime runs, none twice, the model arms (`models`)
    named apart from every scaffold with no model twice, at least one arm besides the control, and `benches` exactly
    the arms' ids."""
    pr = pairing(d)
    if pr is None:
        return ["no pairing of benches (lanes.default.paired with `control`, `candidate` or `candidates`, `benches`)"]
    lane = cast(Json, d["lanes"]["default"])
    ctl, benches = pr.get("control"), pr.get("benches")
    out: list[str] = []
    if ctl != lane["scaffold"]:
        out.append(f"lanes.default.paired.control: {ctl!r}, the lane's scaffold is {lane['scaffold']!r}")
    models = paired_models(pr)
    if "candidate" in pr and "candidates" in pr:
        out.append("lanes.default.paired: at most one of `candidate` (one scaffold) and `candidates` (a list)")
    if "candidate" not in pr and "candidates" not in pr and not models:
        out.append("lanes.default.paired: no arm besides the control (`candidate`, `candidates` or `models`)")
    cands = paired_candidates(pr)
    if "candidates" in pr and not cands:
        out.append(f"lanes.default.paired.candidates: {pr['candidates']!r}, not a list of one or more scaffolds")
    key = "candidates" if "candidates" in pr else "candidate"
    for c in cands:
        if c == ctl or candidate_pins(c) is None:
            out.append(f"lanes.default.paired.{key}: {c!r}, not another scaffold this runtime runs")
    dup = sorted({c for c in cands if cands.count(c) > 1})
    if dup:
        out.append(f"lanes.default.paired.candidates: {dup} named more than once")
    for arm, model in models.items():
        if not MODEL_ARM.fullmatch(arm) or arm in cands:
            out.append(f"lanes.default.paired.models: arm {arm!r}, not 1-5 of a-z and 0-9, a letter first, no scaffold")
        if list(models.values()).count(model) > 1:
            out.append(f"lanes.default.paired.models: model {model!r} on more than one arm")
    results = "control_results" in pr
    if results:
        out += results_errors(pr, int(d["trial"]))
    arms = [*([] if results else [str(ctl)]), *cands, *models]  # control_results: no control bench is posted
    want = sorted(f"bench-t{d['trial']}-{x}" for x in arms)
    if not (
        isinstance(benches, list)
        and sorted(map(str, cast(list[Any], benches))) == want
        and len(set(want)) == len(arms) >= (1 if results else 2)
    ):
        out.append(f"lanes.default.paired.benches: {benches!r}, not the arms {want}")
    return out


def control_results(pr: Json) -> dict[str, list[str]]:
    """A pairing's `control_results`: leaf -> the earlier trials named for it (one becomes a list of one)."""
    raw = pr.get("control_results")
    if not isinstance(raw, dict):
        return {}
    cr = cast(Json, raw)
    return {str(k): [str(x) for x in cast(list[Any], v)] if isinstance(v, list) else [str(v)] for k, v in cr.items()}


def results_errors(pr: Json, trial: int) -> list[str]:
    """What is wrong with a pairing's `control_results`: only a model bench takes its control from earlier trials
    (`models`, no candidate), and each named trial is a trial t<M> before this one."""
    out: list[str] = []
    if "candidate" in pr or "candidates" in pr or not paired_models(pr):
        out.append(
            "lanes.default.paired.control_results: only a model bench (`models`, no `candidate` or `candidates`) takes "
            "its control from earlier trials; a scaffold's candidate needs its control arm posted beside it"
        )
    cr = control_results(pr)
    if not cr:
        out.append("lanes.default.paired.control_results: no leaf named")
    for leaf, trials in cr.items():
        for t in trials:
            m = trial_number(t)
            if m is None or not m < trial:
                out.append(f"lanes.default.paired.control_results.{leaf}: {t!r}, not a trial t<M> before t{trial}")
    return out


def baseline_errors(
    pr: Json, leaves: list[str], listed: list[Json], plans_dir: Path | None, registry: Registry | None = None
) -> list[str]:
    """Where a model arm's leaves (`leaves`, the poster's tasks') lack the earlier control results the pairing's
    `control_results` names: an entry for every leaf and a leaf for every entry, and for each named trial a plan of it
    in `plans_dir` that runs the leaf on no model and a finished task of it on the control scaffold in `listed` (the
    gateway's public task list), none of them open. A plan that names a leaf by its alias in a block's selection runs
    it too (`registry`, the leaf registry beside the plans)."""
    cr, ctl = control_results(pr), str(pr.get("control"))
    out = [f"control_results: no entry for {leaf}, a leaf of the arm" for leaf in leaves if leaf not in cr]
    out += [f"control_results: {leaf} is not a leaf of the arm" for leaf in cr if leaf not in leaves]
    runs: dict[tuple[str, str], list[Json]] = {}
    for t in listed:
        key = tasklist.trial_and_leaf(t)
        if key is not None and not is_submit(t):
            runs.setdefault(key, []).append(t)
    for leaf in (x for x in leaves if x in cr):
        for trial in cr[leaf]:
            out += _baseline_errors(leaf, trial, ctl, runs.get((trial, leaf), []), plans_dir, registry)
    return out


def _baseline_errors(
    leaf: str, trial: str, ctl: str, ts: list[Json], plans_dir: Path | None, registry: Registry | None
) -> list[str]:
    """Why `trial`'s run of `leaf` is not a finished control result on `ctl` and the runners' own model, else []."""
    out: list[str] = []
    plans = _trial_plans(trial, plans_dir)
    runs_it = [p for p in plans if _runs(p, leaf, registry)]
    if not runs_it:
        out.append(
            f"{leaf} in {trial}: no plan of {trial} beside it (plans/{trial}.json, plans/{trial}-*.json) runs it"
        )
    elif any(p.get("model") is not None for p in runs_it):
        out.append(f"{leaf} in {trial}: its plan names a model, not the runners' own")
    if not ts:
        return [*out, f"{leaf} in {trial}: no task of it on the gateway's task list"]
    scaffolds = sorted({str(cast(Json, t.get("labels") or {}).get("scaffold")) for t in ts})
    if scaffolds != [ctl]:
        out.append(f"{leaf} in {trial}: ran on {scaffolds}, not the control {ctl} alone")
    if any(tasklist.is_open(t) for t in ts):
        out.append(f"{leaf} in {trial}: a task of it is still open (not a finished result)")
    elif not any(t.get("state") == "done" for t in ts):
        out.append(f"{leaf} in {trial}: no task of it finished (done)")
    return out


def _trial_plans(trial: str, plans_dir: Path | None) -> list[Json]:
    """The plans of `trial` in `plans_dir`: `<trial>.json` and `<trial>-*.json` whose `trial` is `trial`."""
    if plans_dir is None or trial_number(trial) is None:
        return []
    out: list[Json] = []
    for f in sorted([*plans_dir.glob(f"{trial}.json"), *plans_dir.glob(f"{trial}-*.json")]):
        try:
            p: object = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(p, dict) and cast(Json, p).get("trial") == trial:
            out.append(cast(Json, p))
    return out


def _runs(plan: Json, leaf: str, registry: Registry | None) -> bool:
    """Whether a plan's blocks name `leaf`: by its id, or by the alias the registry gives it in the block's selection
    (a plan may name its leaves either way)."""
    for b in cast(list[Any], plan.get("blocks") or []):
        if not isinstance(b, dict):
            continue
        names = {str(x) for x in cast(list[Any], cast(Json, b).get("leaves") or [])}
        if leaf in names:
            return True
        if registry is not None:
            try:
                if registry.alias_in(leaf, str(cast(Json, b).get("selection"))) in names:
                    return True
            except RegistryError:
                continue
    return False


def paired_mismatch(plan: Json, d: Json, others: dict[str, Json | None]) -> list[str]:
    """Where a paired bench's plan differs from what trial `d` approved for that arm, and from every other arm's plan
    (`others`, by bench id; None when it is not beside it), each of which must be a plan of its arm that would pass
    too."""
    out = _arm_mismatch(plan, d)
    benches = cast(list[str], cast(Json, pairing(d))["benches"])
    for other_id in (b for b in benches if b != plan.get("trial")):
        other = others.get(other_id)
        if other is None:
            out.append(
                f"plans/{other_id}.json, the plan of another arm, is not beside it: all arms are posted together"
            )
            continue
        errs: list[Any] = list(_validator("prove2me_agent.runtime", "plan.schema.json").iter_errors(cast(Any, other)))  # pyright: ignore[reportUnknownMemberType]
        if errs or other.get("trial") != other_id:
            out.append(f"plans/{other_id}.json: not a plan of {other_id}")
            continue
        theirs = _arm_mismatch(other, d)
        if theirs:
            out.append(f"the other arm's plan ({other_id}) differs from the settings: " + "; ".join(theirs))
        if other.get("blocks") != plan.get("blocks"):
            out.append(f"blocks: not those of {other_id} (all arms run the same leaves in the same orders)")
    return out


def _arm_mismatch(plan: Json, d: Json) -> list[str]:
    """Where one arm's plan differs from what trial `d` approved for it."""
    pr = cast(Json, pairing(d))
    lane = cast(Json, d["lanes"]["default"])
    arm = PAIRED_BENCH.fullmatch(str(plan["trial"]))
    sc = arm["arm"] if arm else None
    settings = cast(Json, d["plan"])
    out = [
        f"{k}: plan {plan.get(k)!r}, settings {v!r}"
        for k, v in settings.items()
        if k not in ("submit", "submit_disproofs") and plan.get(k) != v
    ]
    model = paired_models(pr).get(str(sc))
    if model is not None:  # a model arm: the control's scaffold and pins, on its own model
        sc = pr["control"]
    want: Json = {
        "scaffold": sc,
        "model": model,
        "pins": lane["pins"] if sc == pr["control"] else candidate_pins(str(sc)),
        "submit": "off",
        "ledger_isolate": True,
        "paired_with": f"t{d['trial']}",
        "case_cap": {"gpu_h": lane["case_cap_gpu_h"]} if lane["case_cap_gpu_h"] else None,
    }
    cap_note = compute.token_note(sc, lane["case_cap_gpu_h"])  # the arm's cap in tokens, under a token scaffold
    out += [
        f"{k}: plan {plan.get(k)!r}, want {v!r}" + (cap_note if k == "case_cap" and v else "")
        for k, v in want.items()
        if plan.get(k) != v
    ]
    extra = sorted(k for k in plan if k not in PAIRED_KEYS and k not in settings and not k.startswith("_"))
    if extra:
        out.append(f"keys a paired bench may not set: {extra}")
    blocks = cast(list[Json], plan.get("blocks") or [])
    if any(b.get("lane") == "calibration" or b.get("group") == "calibration" for b in blocks):
        out.append("a calibration block: the calibration leaf runs in the trial, not in its benches")
    for i, b in enumerate(blocks):
        own = sorted(k for k in b if k not in PAIRED_BLOCK_KEYS and k not in settings and not k.startswith("_"))
        if own:
            out.append(f"block {i}: keys a paired bench may not set: {own}")
    cap = cast(Json, plan.get("case_cap") or {}).get("gpu_h")
    return out + _overrides(plan, settings, cap)


def _paired_unapproved(plan: Json, settings_file: Path, plans_dir: Path | None) -> str:
    """Why a paired bench's plan may not be posted, else "" (see the module's docstring)."""
    trial_id = str(plan.get("trial") or "")
    m = PAIRED_BENCH.fullmatch(trial_id)
    if m is None:
        pw = plan.get("paired_with")
        return f"{trial_id}: paired_with {pw!r}, but not a paired run's bench id (bench-t<N>-<scaffold>)"
    n = int(m["n"])
    if plan.get("paired_with") != f"t{n}":
        return (
            f"{trial_id}: a paired run's bench names its trial t{n} in `paired_with`, not {plan.get('paired_with')!r}"
        )
    if not FIRST <= n <= LAST_BANDED:
        return f"{trial_id}: a paired run's bench of a trial from {FIRST} to {LAST_BANDED} (its trial's band)"
    try:
        d = load(settings_file, n)
    except ApprovalError as e:
        return f"{trial_id}: a paired run's bench needs its trial's settings: {e}"
    line = d["approved"]
    if not (isinstance(line, str) and line.strip()):
        return f"{settings_file.name} has no approval line (`approved`): trial {n} and its benches are not approved"
    bad = pairing_errors(d)
    if not bad and trial_id not in cast(list[str], cast(Json, pairing(d))["benches"]):
        bad = [f"lanes.default.paired.benches does not name {trial_id}"]
    if bad:
        return f"{trial_id}: a paired run's bench, but {settings_file.name}: " + "; ".join(bad)
    others: dict[str, Json | None] = {}
    for other_id in cast(list[str], cast(Json, pairing(d))["benches"]):
        f = plans_dir / f"{other_id}.json" if plans_dir is not None else None
        if other_id == trial_id or f is None or not f.is_file():
            continue
        try:
            others[other_id] = cast(Json, json.loads(f.read_text(encoding="utf-8")))
        except ValueError:
            others[other_id] = None
    bad = paired_mismatch(plan, d, others)
    return (
        f"the paired bench differs from {settings_file.name} or its other arm (make both again from the approved "
        "settings): " + "; ".join(bad)
        if bad
        else ""
    )


def unapproved(plan: Json, settings_file: Path, plans_dir: Path | None = None) -> str | None:
    """Why `plan` may not be posted, else None. `plans_dir`: the folder of a paired bench's other arm's plan."""
    trial_id = str(plan.get("trial") or "")
    if plan.get("paired_with") or PAIRED_BENCH.fullmatch(trial_id):
        return _paired_unapproved(plan, settings_file, plans_dir) or None
    n = trial_number(trial_id)
    if n is None or n < FIRST:
        return f"{trial_id}: the poster posts trials t<N> (N >= {FIRST}) under their approved settings only"
    try:
        d = load(settings_file, n)
    except ApprovalError as e:
        return str(e)
    line = d["approved"]
    if not (isinstance(line, str) and line.strip()):
        return f"{settings_file.name} has no approval line (`approved`): the trial is not approved"
    bad = plan_mismatch(plan, d)
    return (
        f"the plan differs from {settings_file.name} (make it again from the approved settings): " + "; ".join(bad)
        if bad
        else None
    )


def results_pairing(plan: Json, settings_file: Path) -> Json | None:
    """The pairing that approves `plan`, a paired bench, when it takes its control from earlier trials
    (`control_results`); None for every other plan, and for settings that do not read (`unapproved` says why)."""
    m = PAIRED_BENCH.fullmatch(str(plan.get("trial") or ""))
    if m is None:
        return None
    try:
        pr = pairing(load(settings_file, int(m["n"])))
    except ApprovalError:
        return None
    return pr if pr is not None and "control_results" in pr else None
