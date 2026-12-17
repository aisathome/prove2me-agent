# SPDX-License-Identifier: Apache-2.0
"""The proposal: selection.json (the record of the choice), proposal.md (for the person who approves it) and the
plan files the runtime reads (one for the default lane with the calibration leaf, one for the moderate-hard leaves).

A plan is written only for leaves whose status, submissions and decompositions were fetched live in one shortlist
refresh within the last SHORTLIST_MAX_AGE_MIN minutes and show them still open, unsubmitted and unreduced. A dry run
writes everything marked as a dry run and needs no refresh.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any, TypedDict

from . import rubric
from .cache import hours_between
from .facts import SubmissionsRule, detail_out, out_value
from .pipeline import Result
from .settings import LaneSettings, Settings
from .shapes import Candidate, Looked, OrphanParent, Reading, Snapshot, is_obj


class LeafRecord(TypedDict):
    """One chosen leaf in selection.json."""

    lane: str
    theorem_id: str
    leaf_id: str
    theorem_name: str
    title: str | None
    created_by: str | None
    created_at: str | None
    source: str
    rank: int | None
    reading: Reading | None
    reuse_likely: bool
    orphan: bool
    orphan_parents: list[OrphanParent]
    notes: list[str]


SHORTLIST_MAX_AGE_MIN = 120
SHORTLIST_PARTS = ("detail", "subs", "decomp")
CLASS_RANK = {c: k for k, c in enumerate(rubric.CLASSES)}
PLAN_KEYS = (
    "submit",
    "index",
    "outline_min_holes",
    "max_tries",
    "steps",
    "minutes",
    "fix_rounds",
    "fix_steps",
    "fix_minutes",
)


def leaf_id(theorem_id: str, existing: dict[str, str]) -> str:
    """`p2m-` and the first 6 hex digits of the theorem id, 8 when 6 would collide with another theorem's leaf."""
    h = theorem_id.replace("-", "")
    lid = "p2m-" + h[:6]
    if existing.get(lid, theorem_id) != theorem_id:
        lid = "p2m-" + h[:8]
    return lid


def shortlist_problems(ids: list[str], snap: Snapshot, now: str, rule: SubmissionsRule) -> list[str]:
    """Why a plan with these leaves must not be written ([] when it may)."""
    out: list[str] = []
    for tid in ids:
        fs: list[dict[str, Any]] = [snap.get("fetched", {}).get(p, {}).get(tid) or {} for p in SHORTLIST_PARTS]
        runs = {f.get("run") for f in fs}
        if all(f.get("from") == "shortlist" for f in fs) and (len(runs) != 1 or None in runs):
            out.append(f"{tid}: status, submissions and decompositions not from one shortlist refresh")
        for part in SHORTLIST_PARTS:
            f: dict[str, Any] | None = snap.get("fetched", {}).get(part, {}).get(tid)
            v: Looked = snap.get(part, {}).get(tid)
            why = detail_out(v) if part == "detail" else out_value(part, v, rule)
            if not f or f["from"] != "shortlist":
                out.append(f"{tid}: {part} not re-fetched live for the shortlist")
            elif hours_between(f["at"], now) * 60 > SHORTLIST_MAX_AGE_MIN:
                out.append(f"{tid}: {part} re-fetched {hours_between(f['at'], now) * 60:.0f} min ago")
            elif is_obj(v) and "error" in v:
                out.append(f"{tid}: {part} lookup failed at the shortlist refresh (HTTP {v['error']})")
            elif why:
                out.append(f"{tid}: {why} at the shortlist refresh")
    return out


def leaf_record(x: Candidate, lane: str, existing: dict[str, str]) -> LeafRecord:
    r = x["row"]
    return {
        "lane": lane,
        "theorem_id": x["theorem_id"],
        "leaf_id": leaf_id(x["theorem_id"], existing),
        "theorem_name": x["theorem_name"],
        "title": r.get("theorem_title"),
        "created_by": r.get("created_by_username"),
        "created_at": r.get("created_at"),
        "source": x["source"],
        "rank": x["rank"],
        "reading": x["reading"],
        "reuse_likely": x["reuse_likely"],
        "orphan": x["orphan"],
        "orphan_parents": x["orphan_parents"],
        "notes": x["notes"],
    }


def selection_record(s: Settings, result: Result, existing: dict[str, str], asof: str, dry_run: bool) -> dict[str, Any]:
    its = result["items"]
    a = result["assign"]
    return {
        "schema": "p2m-proposal/1",
        "trial": s.trial,
        "date": s.date,
        "asof": asof,
        "mode": "dry run: nothing is posted" if dry_run else "proposal",
        "approved": s.raw.get("approved"),
        "rubric": rubric.rubric_id(),
        "rules": {
            "submissions_out": s.rule,
            "lane": s.lane,
            "reserves": s.reserves,
            "per_ns": s.per_ns,
            "per_ns_proven": s.per_ns_proven,
            "moderate_hard": s.mh_leaves,
        },
        "search": {
            "eligible": result["ranking"].get("eligible"),
            "prescreened": result["ranking"]["prescreened"],
            "ranked": len(result["ranked"]),
            "looked_up": len(its),
            "read": sum(1 for x in its if x["reading"]),
            "classes_read": dict(Counter(x["reading"]["class"] for x in its if x["reading"])),
            "usable": len(result["usable"]),
            "lookups": result["lookups"],
            "requests": result["requests"],
            "stopped": result["stopped"],
        },
        "leaves": [leaf_record(x, "default", existing) for x in a["default"]],
        "reserves": [leaf_record(x, "default-reserve", existing) for x in a["reserves"]],
        "shortfall": a["shortfall"],
        "moderate_hard": [leaf_record(x, "hard", existing) for x in result["moderate_hard"]],
    }


def _plan_head(s: Settings, lane: LaneSettings) -> dict[str, Any]:
    plan: Mapping[str, object] = s.raw["plan"]
    return {
        "trial": f"t{s.trial}",
        "scaffold": lane["scaffold"],
        **{k: plan[k] for k in PLAN_KEYS},
        "pins": dict(lane.get("pins") or {}),
    }


def _orphan_main(x: Any) -> Any:
    """The main theorem of the first mission that makes a leaf an orphan (None when the record names none)."""
    parents: list[dict[str, Any]] = x["orphan_parents"] or [{}]
    return parents[0].get("main_theorem_id")


def plans(s: Settings, sel: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """{file name: plan}: the default lane after the calibration leaf (harder class first, non-orphans before
    orphans), and the moderate-hard leaves, in the poster's plan format (runtime/data/plan.schema.json): the lane's
    case cap on the plan, the calibration leaf's on its block."""
    folder = f"{s.date}-t{s.trial}"
    xs: list[Any] = sorted(sel["leaves"], key=lambda x: (-CLASS_RANK[x["reading"]["class"]], x["orphan"]))
    lanes = s.raw["lanes"]
    cal = s.raw["calibration"]
    out: dict[str, dict[str, Any]] = {
        f"t{s.trial}.json": {
            **_plan_head(s, lanes["default"]),
            "case_cap": {"gpu_h": lanes["default"]["case_cap_gpu_h"]},
            "text": f"Trial {s.trial} runs scaffold {lanes['default']['scaffold']} on {len(xs)} easy or moderate open "
            "leaves (the default lane) and the calibration leaf.",
            "blocks": [
                {
                    "group": "calibration",
                    "lane": "calibration",
                    "selection": cal["selection"],
                    "leaves": [cal["leaf_id"]],
                    "order": 0,
                    "case_cap": {"gpu_h": lanes["calibration"]["case_cap_gpu_h"]},
                },
                {
                    "group": "open",
                    "lane": "default",
                    "selection": folder,
                    "leaves": [x["leaf_id"] for x in xs],
                    "classes": {x["leaf_id"]: x["reading"]["class"] for x in xs},
                    "orphans": {x["leaf_id"]: _orphan_main(x) for x in xs if x["orphan"]},
                    "rubric": sel["rubric"],
                    "order": 1,
                },
            ],
        }
    }
    mh: list[Any] = sel["moderate_hard"]
    # The campaign's label names the main plan's scaffold first and a part's in parentheses, whichever is posted
    # first. With no default-lane leaf, the moderate-hard leaves are the trial and the calibration leaf is the part.
    mh_main = bool(mh) and not xs
    if mh_main:
        cal_plan = out[f"t{s.trial}.json"]
        cal_plan["campaign_part"] = "calibration leaf"
        cal_plan["text"] = (
            f"Trial {s.trial} also runs the calibration leaf on scaffold {lanes['default']['scaffold']} at "
            f"{lanes['calibration']['case_cap_gpu_h']} GPU-h, the control across trials."
        )
    if mh:
        mh_scaffold = lanes["moderate_hard"]["scaffold"]
        out[f"t{s.trial}-mh.json"] = {
            **_plan_head(s, lanes["moderate_hard"]),
            "case_cap": {"gpu_h": lanes["moderate_hard"]["case_cap_gpu_h"]},
            **({} if mh_main else {"campaign_part": lanes["moderate_hard"]["campaign_part"]}),
            "text": (
                f"Trial {s.trial} runs scaffold {mh_scaffold} on {len(mh)} moderate-hard leaves (the main lane)."
                if mh_main
                else f"Trial {s.trial}'s moderate-hard leaves ({len(mh)}) on scaffold {mh_scaffold}."
            ),
            "blocks": [
                {
                    "group": "open-hard",
                    "lane": "hard",
                    "selection": folder + "mh",
                    "leaves": [x["leaf_id"] for x in mh],
                    "classes": {x["leaf_id"]: x["reading"]["class"] for x in mh},
                    "orphans": {x["leaf_id"]: _orphan_main(x) for x in mh if x["orphan"]},
                    "rubric": sel["rubric"],
                    "order": 0,
                },
            ],
        }
    return out


def markdown(sel: dict[str, Any]) -> str:
    """proposal.md: what was searched, what was chosen and why, for the person who approves it."""
    s = sel["search"]
    lines = [
        f"# Trial {sel['trial']} selection ({sel['mode']})",
        "",
        f"As of {sel['asof']}. Rubric {sel['rubric']}; a submission drops a leaf: {sel['rules']['submissions_out']}.",
        "",
        "## Search",
        "",
        f"- eligible pool: {s['eligible']}; pre-screened out: {sum(s['prescreened'].values())}; ranked: {s['ranked']}",
        (
            f"- looked up: {s['looked_up']} ({s['requests']} requests, stopped: {s['stopped']}); read: {s['read']}; "
            f"usable: {s['usable']}"
        ),
        "- pre-screen: " + ", ".join(f"{k} {v}" for k, v in sorted(s["prescreened"].items(), key=lambda kv: -kv[1])),
        "",
        f"## Default lane ({len(sel['leaves'])} of {sel['rules']['lane']}, shortfall {sel['shortfall']})",
        "",
        "| leaf | theorem | class | creator | source | notes |",
        "|---|---|---|---|---|---|",
    ]
    for x in sel["leaves"] + sel["reserves"]:
        note = "; ".join(
            x["notes"] + (["orphan"] if x["orphan"] else []) + (["reserve"] if x["lane"] != "default" else [])
        )
        lines.append(
            f"| {x['leaf_id']} | {x['theorem_name']} | {x['reading']['class']} | {x['created_by']} | "
            f"{x['source']} | {note} |"
        )
    lines += ["", f"## Moderate-hard leaves ({len(sel['moderate_hard'])} of {sel['rules']['moderate_hard']})", ""]
    lines += [
        f"- {x['leaf_id']} {x['theorem_name']} ({x['source']}{', orphan' if x['orphan'] else ''})"
        for x in sel["moderate_hard"]
    ]
    if sel.get("run"):
        lines += ["", *run_lines(sel["run"])]
    return "\n".join(lines) + "\n"


def run_lines(run: dict[str, Any]) -> list[str]:
    """The run's cost: wall time and reader calls per stage (a headless run records them)."""
    rd = run["reader"]
    calls = rd.get("calls", {})
    lines = [
        "## Run",
        "",
        f"- wall time: {run['wall_s']:.0f} s over {run['attempts']} attempt(s); prove2me requests: {run['requests']}",
        (
            f"- reader: {rd['backend']}; unreadable: {run['unreadable'].get('first', 0)} first, "
            f"{run['unreadable'].get('check', 0)} check"
        ),
        "",
        "| stage | seconds | reader calls |",
        "|---|---|---|",
    ]
    for stage, sec in run["seconds"].items():
        lines.append(f"| {stage} | {sec:.0f} | {calls.get(stage, '')} |")
    return lines
