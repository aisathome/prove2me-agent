# SPDX-License-Identifier: Apache-2.0
"""Whether a plan may be posted: the research runtime's rule, applied to the trial's settings file.

A trial t<N> (N >= 21) is posted only under its settings file (the research runtime's trials/tN.json, schema
p2m-trial/1, or the selection's own, p2m-selection/1): the file must be there, carry an approval line (`approved`,
null until the trial is approved), and the plan must be made from it: the plan's settings as the file's `plan`, its
scaffold, case cap and pins those of the default lane (or of a split's arm) or of the moderate-hard leaves, and its A/B
(`ab`, its other scaffold) the lane's (`lanes.<lane>.ab`), none when the lane has none. A block or
a lane entry may not change an approved setting, and a block's own case cap may only be tighter. The poster refuses
every other plan: a trial before 21, a bench, a paired run's bench (this runtime does not post those).
"""

from __future__ import annotations

import functools
import json
import re
from importlib import resources
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator

from prove2me_agent.runtime import scaffold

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


def trial_number(trial_id: str) -> int | None:
    m = re.fullmatch(r"t(\d+)", trial_id)
    return int(m.group(1)) if m else None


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
    out = [f"{k}: plan {plan.get(k)!r}, settings {v!r}" for k, v in settings.items() if plan.get(k) != v]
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
        out.append(
            f"scaffold {plan.get('scaffold')} cap {cap}: neither the lane's ({lane['scaffold']}, "
            f"{lane['case_cap_gpu_h']}, its pins) nor the moderate-hard leaves' ({mh['scaffold']}, "
            f"{mh['case_cap_gpu_h']})"
        )
    return out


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
                out.append(f"block {i}: case_cap {own!r}, looser than the approved {cap} GPU-h")
    return out


def unapproved(plan: Json, settings_file: Path) -> str | None:
    """Why `plan` may not be posted, else None."""
    trial_id = str(plan.get("trial") or "")
    if plan.get("paired_with") or re.fullmatch(r"bench-t\d+-v\d+", trial_id):
        return f"{trial_id}: a paired run's bench, which this runtime does not post (the in-trial A/B replaces benches)"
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
