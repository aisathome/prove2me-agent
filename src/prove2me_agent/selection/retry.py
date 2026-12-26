# SPDX-License-Identifier: Apache-2.0
"""The retry half: leaves an earlier trial failed, ranked by the chance that a retry proves them.

The candidates are the leaf register's leaves (or, without a register, every leaf of the task list) but the
calibration leaf. Out, with the reason, in this order:

- `proved`: a trial's run proved it (an outline, rest or assembly task ended `proved` in a trial `t<N>`; a bench
  submits nothing, so a leaf only a bench proved stays a candidate);
- `running`: it ran in a trial that has an open task (a running trial's failures are not final);
- `not open`: the catalog lists it closed (the live recheck asks again for the rest);
- `prove2me rejects proofs`: in the rules' `platform_broken`, or its statement declares its own definitions
  (`declares_definitions`; prove2me's check refuses every proof of those);
- `research-level`: its class;
- `run in <cap>+ trials`: run (with model time) in at least `max_trials` trials, benches included.

The rest is ranked: an earlier run closed at least `half_closed` of an outline's steps first, then the class (easy,
moderate, moderate-hard, hard), then the closed fraction (higher first), then fewer trials, then the leaf id. The closed
fraction of a run is its best outline's steps proved by a hole task over its steps (`failed_pool.leaf_runs`). Evidence
for the order: in t21-t50, retries proved 38% (9/24) after half the steps had closed, 8% (10/130) otherwise, none
after a fourth attempt.

The class comes from `<catalog>/attempted/readings/` (a blind re-reading of attempted theorems) when it has the
theorem, else the catalog's own reading, else `moderate-hard`; each leaf records which (`class_source`).

`progress` is how far each earlier run got, per outline, from the tasks' `hole_states` labels and outcomes: a step is
closed when the pre-pass closed it or a hole task proved it. It is the record the plan's notes and `auto.json` carry;
the ranking reads `leaf_runs`.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, Literal, TypedDict

from . import rubric
from .failed_pool import TASK_ID, minutes_of, outcome_of

Json = dict[str, Any]
CLASS_ORDER = ("trivial", "easy", "moderate", "moderate-hard", "hard")
ClassSource = Literal["attempted", "catalog", "default"]
DEFAULT_CLASS = "moderate-hard"
INLINE = re.compile(
    r"^\s*(?:@\[[^\]]*\]\s*)?(?:(?:noncomputable|private|protected|partial|unsafe)\s+)*"
    r"(def|structure|abbrev|inductive|class)\b",
    re.M,
)
HOLE = re.compile(r"^-h(\d+)")
TRIAL = re.compile(r"^t\d+$")


def declares_definitions(row: Mapping[str, Any]) -> bool:
    """The statement's own text declares a definition (prove2me's check refuses every proof of such a theorem)."""
    return bool(INLINE.search(str(row.get("preamble") or "") + "\n" + str(row.get("formal_statement") or "")))


def class_of(reading: Mapping[str, Any]) -> str:
    """A reading's class as the ranking reads it: `trivial` when marked so, else the rubric's class."""
    if reading.get("trivial"):
        return "trivial"
    signals: list[str] = list(reading.get("signals") or [])
    return rubric.classify(signals)


class Ranked(TypedDict):
    leaf: str
    theorem_id: str | None
    name: str
    class_: str
    class_source: ClassSource
    trials: list[str]
    frac: float


class Ranking(TypedDict):
    order: list[Ranked]
    out: dict[str, str]  # leaf id -> why it is out


def frac(run: Mapping[str, Any]) -> float:
    """A leaf-run's best outline: steps a hole task proved over its steps (0 with no outline with steps)."""
    gens: Mapping[Any, Mapping[str, Any]] = run["gens"]
    return max((len(g["proved"]) / g["holes"] for g in gens.values() if g.get("holes")), default=0.0)


def rank(
    candidates: Iterable[Mapping[str, Any]],
    runs: Iterable[Mapping[str, Any]],
    *,
    classes: Mapping[str, tuple[str, ClassSource]],
    open_leaves: Mapping[str, Any],
    closed: Iterable[str],
    rejected: Iterable[str],
    calibration: str,
    max_trials: int,
    half_closed: float,
) -> Ranking:
    """The retry order (see the module text). `candidates`: {leaf, theorem_id, name}, each leaf once; `runs`: the
    leaf-runs; `classes`: theorem id -> (class, its source); `closed`, `rejected`: theorem ids."""
    by: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    proved: set[str] = set()
    for r in runs:
        if r["leaf"] == calibration:
            continue
        if r["proved"] and TRIAL.match(str(r["trial"])):
            proved.add(str(r["leaf"]))
        if r["gpu_h"]:
            by[str(r["leaf"])].append(r)
    shut, bad = set(closed), set(rejected)
    rows: list[Ranked] = []
    out: dict[str, str] = {}
    for c in candidates:
        lid = str(c["leaf"])
        tid = c.get("theorem_id")
        if lid == calibration:
            continue
        k, src = classes.get(str(tid), (DEFAULT_CLASS, "default"))
        trials = sorted({str(r["trial"]) for r in by[lid]}, key=lambda t: (len(t), t))
        why = (
            "proved"
            if lid in proved
            else "running"
            if lid in open_leaves
            else "not open"
            if tid in shut
            else "prove2me rejects proofs"
            if tid in bad
            else "research-level"
            if k == "research-level"
            else f"run in {max_trials}+ trials"
            if len(trials) >= max_trials
            else ""
        )
        if why:
            out[lid] = why
            continue
        f = max((frac(r) for r in by[lid]), default=0.0)
        rows.append(
            {
                "leaf": lid,
                "theorem_id": None if tid is None else str(tid),
                "name": str(c.get("name") or ""),
                "class_": k,
                "class_source": src,
                "trials": trials,
                "frac": round(f, 2),
            }
        )
    rows.sort(
        key=lambda r: (
            r["frac"] < half_closed,
            CLASS_ORDER.index(r["class_"]) if r["class_"] in CLASS_ORDER else len(CLASS_ORDER),
            -r["frac"],
            len(r["trials"]),
            r["leaf"],
        )
    )
    return {"order": rows, "out": out}


# ---------------------------------------------------------------------- progress (the records)


class Gen(TypedDict):
    trial: str
    gen: int
    scaffold: str | None
    lane: str | None
    outline: list[str]
    holes: int
    closed: int
    prepass: list[int]
    task_proved: list[int]
    attempts: list[tuple[int, str, int]]
    gpu_h: float


class Progress(TypedDict):
    best: str
    frac: float
    closed: int
    holes: int
    runs: list[str]
    gpu_h: float
    gens: list[Gen]


def progress(tasks: Iterable[Mapping[str, Any]], want: Iterable[str]) -> dict[str, Progress]:
    """{leaf id: how far its runs got} for the leaves `want` (see the module text)."""
    wanted = set(want)
    acc: dict[tuple[str, str, int], dict[str, Any]] = {}
    for t in tasks:
        m = TASK_ID.match(str(t.get("id") or ""))
        if not m or m["leaf"] not in wanted or "submit" in m["rest"]:
            continue
        if t.get("state") == "cancelled" and not t.get("result"):
            continue
        g = acc.setdefault(
            (m["leaf"], m["trial"], int(m["gen"] or 1)),
            {"outline": [], "holes": 0, "prepass": set(), "proved": set(), "attempts": [], "min": 0.0, "sc": None},
        )
        lb: Mapping[str, Any] = t.get("labels") or {}
        g["sc"] = g["sc"] or lb.get("scaffold")
        g["lane"] = g.get("lane") or lb.get("lane")
        g["min"] += minutes_of(t)
        hs = lb.get("hole_states")
        if hs:
            parts = dict(p.split("=", 1) for p in str(hs).split() if "=" in p)
            g["holes"] = max(g["holes"], len(parts))
            g["prepass"] |= {int(k) for k, v in parts.items() if v.startswith("prepass") and k.isdigit()}
        rest, o = m["rest"], outcome_of(t)
        if rest == "":
            g["outline"].append(o or str(t.get("state")))
        elif mh := HOLE.match(rest):
            h = int(mh[1])
            g["attempts"].append((h, o or str(t.get("state")), round(minutes_of(t))))
            if o == "proved":
                g["proved"].add(h)
    per: dict[str, list[Gen]] = defaultdict(list)
    for (leaf, trial, gen), g in sorted(acc.items()):
        closed = g["prepass"] | g["proved"]
        per[leaf].append(
            {
                "trial": trial,
                "gen": gen,
                "scaffold": g["sc"],
                "lane": g.get("lane"),
                "outline": g["outline"],
                "holes": g["holes"],
                "closed": len(closed),
                "prepass": sorted(g["prepass"]),
                "task_proved": sorted(g["proved"]),
                "attempts": g["attempts"],
                "gpu_h": round(g["min"] / 60, 2),
            }
        )
    out: dict[str, Progress] = {}
    for leaf, gs in per.items():
        # on a tie an outline with steps beats one without, so `best` names the outline that got furthest
        best = max(
            gs, key=lambda x: (x["closed"] / x["holes"] if x["holes"] else 0, x["closed"], x["holes"] > 0, -x["holes"])
        )
        out[leaf] = {
            "best": f"{best['closed']}/{best['holes']} ({best['trial']} g{best['gen']})"
            if best["holes"]
            else "no outline with holes",
            "frac": round(best["closed"] / best["holes"], 2) if best["holes"] else 0.0,
            "closed": best["closed"],
            "holes": best["holes"],
            "runs": sorted({x["trial"] for x in gs}),
            "gpu_h": round(sum(x["gpu_h"] for x in gs), 2),
            "gens": gs,
        }
    return out
