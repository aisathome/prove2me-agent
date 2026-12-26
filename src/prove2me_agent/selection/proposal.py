# SPDX-License-Identifier: Apache-2.0
"""The proposal: selection.json (the record of the choice), proposal.md (for the person who approves it) and the
plan files the runtime reads.

A trial is one list of leaves, filled easy first, then moderate, then moderate-hard (`choose`). The record keeps them
by class, because scaffold, pins and case cap are a lane's and follow a leaf's class, not its place in the list:
`leaves` are the easy and moderate ones (the plan of the default lane, with the calibration leaf) and `moderate_hard`
the moderate-hard ones (the plan of the moderate-hard lane). `filled` counts each class and `shortfall` is what the
whole trial lacks.

A plan is written only for leaves whose status, submissions and decompositions were fetched live in one shortlist
refresh within the last SHORTLIST_MAX_AGE_MIN minutes and show them still open, unsubmitted and unreduced. A dry run
writes everything marked as a dry run and needs no refresh.

A disproof selection (`selection.disproof_lane`) records `rules.disproof_lane` true and its fill order as the
shortlist's (`["shortlist"]`), counts every class it can take in `filled`, keeps each leaf's check with its reading
(`reading.false_risk_check`), lists the counterexamples in proposal.md and says in its plans' texts that the leaves'
statements were judged false. Its leaves go into the same two plans by class (easy and moderate: the default lane;
moderate-hard and hard: the hard lane). Every other selection's record, text and plans are as they were.

A trial with no default-lane leaf (any selection) gets a main plan with only the calibration block: no default-lane
selection is written for it, and the poster reads the selection file of every block, an empty one included.

The record's `compute` is the trial's leaves by part (the calibration leaf, the default lane, the moderate-hard
leaves), each with its scaffolds and case cap; proposal.md states it in the unit each scaffold counts
(`runtime/compute.py`): GPU-h for a minute scaffold, completion tokens (and the time backstop) for a token scaffold,
with the totals against the bench budget. A plan's text states a token scaffold's case cap in tokens too; a minute
scaffold's text is unchanged.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any, TypedDict

from prove2me_agent.runtime import compute

from . import choose, rubric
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


def reserve_lane(x: Candidate) -> str:
    """A reserve's lane: the one its class would run in."""
    return "hard-reserve" if choose.runs_hard(x) else "default-reserve"


def selection_record(s: Settings, result: Result, existing: dict[str, str], asof: str, dry_run: bool) -> dict[str, Any]:
    its = result["items"]
    a = result["assign"]
    chosen = a["default"] + result["moderate_hard"]
    by_class = Counter(rd["class"] for x in chosen if (rd := x["reading"]))
    disproof = s.disproof_lane
    classes = rubric.DISPROOF_CLASSES if disproof else choose.FILL_ORDER
    rec: dict[str, Any] = {
        "schema": "p2m-proposal/1",
        "trial": s.trial,
        "date": s.date,
        "asof": asof,
        "mode": "dry run: nothing is posted" if dry_run else "proposal",
        "approved": s.raw.get("approved"),
        "rubric": rubric.rubric_id(),
        "rules": {
            "submissions_out": s.rule,
            "leaves": s.size,
            "per_source": s.per_source,
            "fill_order": ["shortlist"] if disproof else list(choose.FILL_ORDER),
            "reserves": s.reserves,
            "per_ns": s.per_ns,
            "per_ns_proven": s.per_ns_proven,
            "max_closure": s.max_closure,
            "source": "catalog" if result["stopped"] == "catalog" else "pool",  # how the run chose, not the settings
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
        "reserves": [leaf_record(x, reserve_lane(x), existing) for x in a["reserves"]],
        "filled": {c: by_class[c] for c in classes},
        "shortfall": max(0, s.size - len(chosen)),
        "moderate_hard": [leaf_record(x, "hard", existing) for x in result["moderate_hard"]],
        "compute": compute_parts(s, len(a["default"]), len(result["moderate_hard"])),
    }
    if disproof:
        rec["rules"]["disproof_lane"] = True
    return rec


def compute_parts(s: Settings, lane_leaves: int, mh_leaves: int) -> list[dict[str, Any]]:
    """The trial's leaves by part, as the plans run them: the calibration leaf on the default lane's scaffold at its
    own cap, the default lane's leaves and the moderate-hard leaves on their lanes' scaffolds and caps (the plans this
    module writes name no A/B, so neither does the compute)."""
    lanes = s.raw["lanes"]
    d, mh = lanes["default"], lanes["moderate_hard"]
    return [
        {
            "part": "calibration leaf",
            "leaves": 1,
            "scaffolds": [d["scaffold"]],
            "case_cap_gpu_h": lanes["calibration"]["case_cap_gpu_h"],
        },
        {
            "part": "default lane",
            "leaves": lane_leaves,
            "scaffolds": [d["scaffold"]],
            "case_cap_gpu_h": d["case_cap_gpu_h"],
        },
        {
            "part": "moderate-hard leaves",
            "leaves": mh_leaves,
            "scaffolds": [mh["scaffold"]],
            "case_cap_gpu_h": mh["case_cap_gpu_h"],
        },
    ]


def compute_lines(parts: list[dict[str, Any]]) -> list[str]:
    """The record's `compute` in the words of `runtime/compute.py`."""
    return compute.lines(
        compute.Part(
            label=str(p["part"]),
            leaves=int(p["leaves"]),
            caps=tuple(compute.leaf_cap(str(sc), float(p["case_cap_gpu_h"])) for sc in p["scaffolds"]),
        )
        for p in parts
    )


def _token_caps(lane: LaneSettings, whose: str) -> str:
    """A sentence for a plan's text when the lane's scaffold counts tokens: `whose` case cap in tokens; "" otherwise."""
    sc, cap = lane["scaffold"], lane["case_cap_gpu_h"]
    if not compute.token_note(sc, cap):
        return ""
    return f" Scaffold {sc} counts its caps in completion tokens: {whose} case cap is {compute.cap_text(sc, cap)}."


def _plan_head(s: Settings, lane: LaneSettings) -> dict[str, Any]:
    plan: Mapping[str, object] = s.raw["plan"]
    return {
        "trial": f"t{s.trial}",
        "scaffold": lane["scaffold"],
        **{k: plan[k] for k in PLAN_KEYS},
        # submitting what our check disproves: named in a plan only when the settings turn it on
        **({"submit_disproofs": True} if plan.get("submit_disproofs") is True else {}),
        "pins": dict(lane.get("pins") or {}),
    }


def _orphan_main(x: Any) -> Any:
    """The main theorem of the first mission that makes a leaf an orphan (None when the record names none)."""
    parents: list[dict[str, Any]] = x["orphan_parents"] or [{}]
    return parents[0].get("main_theorem_id")


def plans(s: Settings, sel: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """{file name: plan}: the easy and moderate leaves after the calibration leaf (harder class first, non-orphans
    before orphans), and the moderate-hard leaves, in the poster's plan format (runtime/data/plan.schema.json): each
    under its own lane's scaffold, pins and case cap, the calibration leaf's cap on its block."""
    folder = f"{s.date}-t{s.trial}"
    disproof = bool(sel["rules"].get("disproof_lane"))
    xs: list[Any] = sorted(sel["leaves"], key=lambda x: (-CLASS_RANK[x["reading"]["class"]], x["orphan"]))
    lanes = s.raw["lanes"]
    cal = s.raw["calibration"]
    out: dict[str, dict[str, Any]] = {
        f"t{s.trial}.json": {
            **_plan_head(s, lanes["default"]),
            "case_cap": {"gpu_h": lanes["default"]["case_cap_gpu_h"]},
            "per_source": s.per_source,
            "text": f"Trial {s.trial} runs scaffold {lanes['default']['scaffold']} on {len(xs)} "
            + (DISPROOF_WHAT if disproof else "easy or moderate open leaves (the default lane)")
            + " and the calibration leaf."
            + _token_caps(lanes["default"], "the default lane's"),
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
    if not xs:
        # no default-lane leaf: no block for one. A trial with no such leaf writes no default-lane selection, and the
        # poster reads a block's selection file even when the block names no leaf
        blocks: list[Any] = out[f"t{s.trial}.json"]["blocks"]
        del blocks[1:]
    mh: list[Any] = sel["moderate_hard"]
    # The campaign's label names the main plan's scaffold first and a part's in parentheses, whichever is posted
    # first. With no default-lane leaf, the moderate-hard leaves are the trial and the calibration leaf is the part.
    mh_main = bool(mh) and not xs
    if mh_main:
        cal_plan = out[f"t{s.trial}.json"]
        cal_plan["campaign_part"] = "calibration leaf"
        cal_plan["text"] = (
            f"Trial {s.trial} also runs the calibration leaf on scaffold {lanes['default']['scaffold']} at "
            f"{compute.cap_text(lanes['default']['scaffold'], lanes['calibration']['case_cap_gpu_h'])}, the control "
            "across trials."
        )
    if mh:
        mh_scaffold = lanes["moderate_hard"]["scaffold"]
        mh_what = DISPROOF_HARD_WHAT if disproof else "moderate-hard leaves"
        out[f"t{s.trial}-mh.json"] = {
            **_plan_head(s, lanes["moderate_hard"]),
            "case_cap": {"gpu_h": lanes["moderate_hard"]["case_cap_gpu_h"]},
            **({} if mh_main else {"campaign_part": lanes["moderate_hard"]["campaign_part"]}),
            "text": (
                f"Trial {s.trial} runs scaffold {mh_scaffold} on {len(mh)} {mh_what} (the main lane)."
                if mh_main
                else f"Trial {s.trial}'s {mh_what} ({len(mh)}) on scaffold {mh_scaffold}."
            )
            + _token_caps(lanes["moderate_hard"], "a leaf's"),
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


DISPROOF_WHAT = "open leaves whose statements, as written, a check judged false (the disproof lane)"
DISPROOF_HARD_WHAT = "disproof-lane leaves with a moderate-hard or hard reading"


def per_source_text(n: int) -> str:
    return "one leaf per source" if n == 1 else f"at most {n} easy or moderate leaves per source"


def markdown(sel: dict[str, Any]) -> str:
    """proposal.md: what was searched, what was chosen and why, for the person who approves it."""
    s = sel["search"]
    disproof = bool(sel["rules"].get("disproof_lane"))
    per = sel["rules"]["per_source"]
    chosen: list[dict[str, Any]] = sel["leaves"] + sel["moderate_hard"]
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
        f"## Leaves ({len(chosen)} of {sel['rules']['leaves']}, shortfall {sel['shortfall']})",
        "",
        (
            "Disproof lane: only the catalog's shortlist of statements a check judged false with a counterexample, "
            f"the shortest disproof first, then not uncertain first, at most {per} per source: "
            if disproof
            else f"Filled easy first, then moderate, then moderate-hard, {per_source_text(per)}: "
        )
        + ", ".join(f"{n} {c}" for c, n in sel["filled"].items())
        + ".",
        "",
        "| leaf | theorem | class | creator | source | notes |",
        "|---|---|---|---|---|---|",
    ]
    for x in chosen + sel["reserves"]:
        note = "; ".join(
            x["notes"] + (["orphan"] if x["orphan"] else []) + (["reserve"] if x["lane"].endswith("-reserve") else [])
        )
        lines.append(
            f"| {x['leaf_id']} | {x['theorem_name']} | {x['reading']['class']} | {x['created_by']} | "
            f"{x['source']} | {note} |"
        )
    if disproof:
        lines += [
            "",
            "## Counterexamples",
            "",
            "| leaf | effort | uncertain | slip | counterexample |",
            "|---|---|---|---|---|",
        ]
        for x in chosen + sel["reserves"]:
            c: dict[str, Any] = x["reading"].get("false_risk_check") or {}
            ce = " ".join(str(c.get("counterexample", "")).split()).replace("|", "\\|")
            lines.append(f"| {x['leaf_id']} | {c.get('effort')} | {c.get('uncertain')} | {c.get('slip')} | {ce} |")
    if sel.get("compute"):  # a record written before it has none
        lines += [
            "",
            "## Compute",
            "",
            "Each leaf at its lane's case cap; a token scaffold's caps in completion tokens.",
            "",
            *compute_lines(sel["compute"]),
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
