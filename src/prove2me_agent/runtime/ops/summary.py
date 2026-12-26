# SPDX-License-Identifier: Apache-2.0
"""`tasks summary`: a trial's results table from its tasks on the gateway, as the research runtime's queue summary
made it (the same rows, field names and tables, so summaries from either compare), with the rounds' completion tokens
added (below).

From the keyed list each task's whole record is read: a finished model task's row is its result's score (the leaf's
row, `leafrow.leaf_row`); a submit task's row carries its reason and prove2me's verdict; an open or crashed one is a
row with no rounds. From the public list (`--public`) there are no scores: each row has its outcome and model minutes
only, and the summary says so.

The tables: every task's row; per group (scored tasks only); per scaffold (the A/B's arms: tasks, leaves, tasks proved,
leaves with an accepted submission, GPU-h); the submit tasks whose result is missing on the gateway (post them with
`p2m-runtime reconcile`); and the case cap's effect on the default lane, against the trial's reference cap (the
settings file's `report`, else 1.5 GPU-h of trials 24-26).

A submit task of a disproof (its spec's proof reference, or its score, says `proof_type: "disprove"`; a record
without one is a proof's) is counted apart from the proofs': the record's `submits` holds the proof and the disproof
submit tasks and how many of each ended accepted, and the summary says so in a line when a trial has any disproof's.
"Leaves accepted" (per scaffold, and in the case cap's effect) counts accepted proofs only.

A row's GPU minutes (`gpu_min`) are a done task's `result.model_min` (the outline pre-check included, which the
score's minutes leave out), else the gateway's live counter (`live.model_ms`), which restarts with each try and which
compaction clears: such minutes are a lower bound (`gpu_min_partial`).

A row's completion tokens (`completion_tokens`) are its rounds' own counts (the score's `round_tokens`), and
`tokens_per_model_min` sets them against the same rounds' model minutes (the score's `model_min`: the outline pre-check,
which has no count, left out), so trials compare across fleets. A task with steps that reported no usage
(`steps_without_usage`) shows the tokens counted but no rate: its count is short. The scaffold and the lane leaf totals
add the tasks with a full count and their minutes; `tasks_without_tokens` counts the tasks with model minutes and no
full count (a record from before the count, steps without usage, a crashed task's live counter).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from prove2me_agent.runtime.ops.tasks import obj_of
from prove2me_agent.runtime.records import obj
from prove2me_agent.runtime.submit import NEG_ID, SUBMIT_KIND, is_submit

Json = dict[str, Any]

# the default lane's case cap before trial 27; a settings file's report names its own
CAP_REFERENCE = (1.5, "trials 24-26")
LEAF_OF = re.compile(r"^(?P<trial>.+?)-(?P<leaf>p2m-[0-9a-f]{6,8})-")  # a trial's or a bench's task id
CAP_EPS_MIN = 1e-6  # a leaf at exactly the reference is not over it (float sums)
NOT_RUN = "not run"
UNFINISHED_OUTCOMES = (NOT_RUN, "crashed, not scored", "cancelled")
LEAF_FIELDS = ("leaf", "theorem", "gpu_h", "above", "accepted", "partial_tasks")  # a lane leaf's row in cap_effect
TOKEN_FIELDS = ("completion_tokens", "tokens_per_model_min", "tasks_without_tokens")


def task_gpu_min(t: Mapping[str, Any]) -> Json:
    """{"gpu_min", "gpu_min_live", "gpu_min_partial"} of a task (see the module docstring); with neither number, None
    for a done task (its score's model_min stands) and 0 for any other."""
    r: Mapping[str, Any] = t.get("result") or {}
    tries = int(t.get("tries") or t.get("try") or 0)
    if t.get("state") == "done" and r.get("model_min") is not None:
        return {"gpu_min": float(r["model_min"]), "gpu_min_live": False, "gpu_min_partial": False}
    live: Mapping[str, Any] = t.get("live") or {}
    ms = float(live.get("model_ms") or 0) or float(live.get("model_s") or 0) * 1000
    if not ms:
        if t.get("state") == "done":
            return {"gpu_min": None, "gpu_min_live": False, "gpu_min_partial": False}
        return {"gpu_min": 0.0, "gpu_min_live": False, "gpu_min_partial": t.get("state") in ("failed", "cancelled")}
    return {"gpu_min": ms / 60000.0, "gpu_min_live": True, "gpu_min_partial": tries > 1}


def task_tokens(sc: Mapping[str, Any]) -> Json:
    """{"completion_tokens", "tokens_per_model_min", "steps_without_usage"} of a task's score (see the module
    docstring); None for each without a count, and no rate for a count that is short."""
    rt = obj_of(sc.get("round_tokens"))
    if rt.get("completion") is None:
        return {"completion_tokens": None, "tokens_per_model_min": None, "steps_without_usage": None}
    tok, mins, missing = int(rt["completion"]), float(sc.get("model_min") or 0), int(rt.get("steps_without_usage") or 0)
    rate = round(tok / mins) if mins > 0 and not missing else None
    return {"completion_tokens": tok, "tokens_per_model_min": rate, "steps_without_usage": missing}


class TokenSum:
    """The completion tokens of a set of rows and the model minutes of those with a full count (`task_tokens`), and
    the rows with model minutes and no full count."""

    def __init__(self) -> None:
        self.tokens, self.minutes, self.without = 0, 0.0, 0

    def add(self, r: Mapping[str, Any]) -> None:
        if r.get("completion_tokens") is not None and not r.get("steps_without_usage"):
            self.tokens += int(r["completion_tokens"])
            self.minutes += float(r.get("model_min") or 0)
        elif _minutes(r) > 0:
            self.without += 1

    def fields(self) -> Json:
        return {
            "completion_tokens": self.tokens,
            "tokens_per_model_min": round(self.tokens / self.minutes) if self.minutes > 0 else None,
            "tasks_without_tokens": self.without,
        }


def _unscored_outcome(t: Mapping[str, Any]) -> str:
    """A task without a score: crashed, cancelled, its result's outcome (a submit task's), else not run."""
    state = t.get("state")
    if state == "failed":
        return "crashed, not scored"
    if state == "cancelled":  # dispatch: ok (a task's state, any other has its result's outcome or none)
        return "cancelled"
    return str(obj(dict(t), "result").get("outcome") or NOT_RUN)


def rows(tasks: list[Json]) -> list[Json]:
    """The results table's rows from the tasks' results (score), in the plan's order; open tasks as not run."""
    out: list[Json] = []
    for t in sorted(tasks, key=lambda t: (t.get("order", 0) or 0, t.get("seq", 0) or 0, str(t.get("id")))):
        sp = obj(t, "spec")
        sc = obj(obj(t, "result"), "score")
        lb = obj(t, "labels")
        served: Json = {"node_classes": t.get("node_classes") or [], "nodes": t.get("nodes") or []}
        lane: Json = {}
        if sp.get("lane") or lb.get("lane"):
            lane["lane"] = sp.get("lane") or lb["lane"]
        if sp.get("scaffold") or lb.get("scaffold"):
            lane["scaffold"] = sp.get("scaffold") or lb["scaffold"]
        leaf = lb.get("leaf") or sp.get("leaf_id")
        gpu = task_gpu_min(t)
        group = sp.get("group") or sc.get("group") or lb.get("group")
        if sc.get("rounds") is not None:
            out.append(
                {**sc, "id": t["id"], "group": group, "leaf_id": leaf, **lane, **served, **gpu, **task_tokens(sc)}
            )
            continue
        detail = sc.get("detail") or sc.get("reason") or sc.get("verdict_text") or t.get("error")
        out.append(
            {
                "id": t["id"],
                "group": sp.get("group") or lb.get("group"),
                "leaf_id": leaf,
                "theorem": sp.get("theorem") or "",
                "outcome": _unscored_outcome(t),
                # a public record has no score: whether it was scored is not known
                "scored": False if t.get("state") in ("failed", "cancelled", "done") and not t.get("public") else None,
                "proved_in_round": None,
                "rounds": 0,
                "round_outcomes": [],
                "holes_by_round": [],
                "steps": 0,
                "model_min": 0,
                "awake_min": 0,
                "first_write_step": None,
                "builds": 0,
                "lean_queries": 0,
                "library_search_share": None,
                "long_turns": 0,
                "gateway_errors": 0,
                "completion_tokens": None,
                "tokens_per_model_min": None,
                "steps_without_usage": None,
                "detail": detail,
                "submit": t.get("kind") == SUBMIT_KIND or is_submit(sp),
                **(
                    {"proof_type": proof_type(sp, sc, t.get("id"))}
                    if t.get("kind") == SUBMIT_KIND or is_submit(sp)
                    else {}
                ),
                **lane,
                **gpu,
                **({"verdict": sc["verdict"]} if sc.get("verdict") else {}),
            }
        )
    return out


def group_counts(rs: list[Json]) -> dict[str, Json]:
    """Per group (calibration, open, open-hard, ...): scored tasks only."""
    groups: dict[str, Json] = {}
    for r in rs:
        zero: Json = dict.fromkeys(("leaves", "finished", "scored", "proved", "unscored", "disproved"), 0)
        g = groups.setdefault(r.get("group") or "-", {**zero, "proved_by_round": {}})
        g["leaves"] += 1
        if r["outcome"] == NOT_RUN:
            continue
        g["finished"] += 1
        if r.get("scored"):
            g["scored"] += 1
            if r["outcome"] == "proved":
                g["proved"] += 1
                k = str(r.get("proved_in_round"))
                g["proved_by_round"][k] = g["proved_by_round"].get(k, 0) + 1
            g["disproved"] += r["outcome"] == "disproved"
        else:
            g["unscored"] += 1
    return groups


def submit_accepted(r: Mapping[str, Any]) -> bool:
    """A submit row ended accepted: its outcome "accepted", or with no outcome a verdict ACCEPTED (SKETCH_ACCEPTED is
    no proof)."""
    o = r.get("outcome")
    if o and o not in UNFINISHED_OUTCOMES:
        return o == "accepted"
    v: object = r.get("verdict")
    return obj_of(v).get("status", v) == "ACCEPTED"  # a verdict object, or its status alone


def _is_submit_row(r: Mapping[str, Any]) -> bool:
    return bool(r.get("submit")) or "-submit-" in str(r.get("id"))


def proof_type(sp: Mapping[str, Any], sc: Mapping[str, Any], tid: object = "") -> str:
    """A submit task's proof type: `disprove` when its spec's proof reference, its score or its task id says so (a
    public record has only the id), else `prove` (a proof's records name none, as every record from before
    disproofs)."""
    said = {obj(dict(sp), "proof").get("proof_type"), sc.get("proof_type")}
    return "disprove" if "disprove" in said or NEG_ID in str(tid) else "prove"


def _disproof_row(r: Mapping[str, Any]) -> bool:
    """A disproof's submit row: by its proof type, else by its task id (a public record has no spec and no score)."""
    return _is_submit_row(r) and (r.get("proof_type") == "disprove" or NEG_ID in str(r.get("id")))


def submit_counts(rs: list[Json]) -> Json:
    """The submit tasks by proof type: {"proofs": {"tasks", "accepted"}, "disproofs": {"tasks", "accepted"}}."""
    out: Json = {k: {"tasks": 0, "accepted": 0} for k in ("proofs", "disproofs")}
    for r in rs:
        if not _is_submit_row(r):
            continue
        g = out["disproofs" if _disproof_row(r) else "proofs"]
        g["tasks"] += 1
        g["accepted"] += submit_accepted(r)
    return out


def _minutes(r: Mapping[str, Any]) -> float:
    return float(r["gpu_min"] if r.get("gpu_min") is not None else (r.get("model_min") or 0))


def by_scaffold(rs: list[Json]) -> dict[str, Json]:
    """Per scaffold (an A/B's arms): its model tasks, their leaves, the tasks proved, the leaves with an accepted
    submission, GPU-h. A submit task (no scaffold label) counts with its leaf's scaffold."""
    leaf_sc: dict[str, str] = {}
    for r in rs:
        if r.get("scaffold") and r.get("leaf_id") and not _is_submit_row(r):
            leaf_sc.setdefault(str(r["leaf_id"]), str(r["scaffold"]))
    out: dict[str, Json] = {}
    for r in rs:
        sc = r.get("scaffold") or leaf_sc.get(str(r.get("leaf_id")))
        if not sc:
            continue
        g = out.setdefault(
            str(sc),
            {
                "tasks": 0,
                "leaves": set[str](),
                "proved": 0,
                "accepted": set[str](),
                "model_min": 0.0,
                "tokens": TokenSum(),
            },
        )
        if _is_submit_row(r):
            if submit_accepted(r) and r.get("leaf_id") and not _disproof_row(r):
                g["accepted"].add(str(r["leaf_id"]))
            continue
        g["tasks"] += 1
        if r.get("leaf_id"):
            g["leaves"].add(str(r["leaf_id"]))
        g["proved"] += r["outcome"] == "proved"
        g["model_min"] += _minutes(r)
        g["tokens"].add(r)
    return {
        k: {
            "tasks": v["tasks"],
            "leaves": len(v["leaves"]),
            "proved": v["proved"],
            "leaves_accepted": len(v["accepted"]),
            "gpu_h": round(v["model_min"] / 60, 2),
            **v["tokens"].fields(),
        }
        for k, v in sorted(out.items())
    }


def cap_effect(rs: list[Json], ref: float = CAP_REFERENCE[0], ref_of: str = CAP_REFERENCE[1]) -> Json:
    """The case cap's effect on the default lane: per leaf, GPU-h = its tasks' GPU minutes / 60 and accepted = one of
    its submit tasks ended accepted. `accepted_over`: the leaves accepted with more than `ref` GPU-h; `gpu_h_above`:
    the GPU-h spent above `ref` over every lane leaf (split by accepted). The lane: the leaves with a task whose block
    has lane "default" (a submit task goes with its leaf); a trial from before lanes, the "open" group."""
    has_lane = any(r.get("lane") for r in rs)

    def leaf_of(r: Mapping[str, Any]) -> str | None:
        m = LEAF_OF.match(str(r.get("id") or ""))
        return m["leaf"] if m else None

    lane = {
        leaf
        for r in rs
        if (leaf := leaf_of(r)) and (r.get("lane") == "default" if has_lane else r.get("group") == "open")
    }
    leaves: dict[str, Json] = {}
    lane_tokens = TokenSum()
    for r in rs:
        leaf = leaf_of(r)
        if leaf is None or leaf not in lane:
            continue
        lf = leaves.setdefault(
            leaf,
            {
                "leaf": leaf,
                "theorem": None,
                "model_min": 0.0,
                "accepted": False,
                "tasks": 0,
                "partial_tasks": 0,
                "tokens": TokenSum(),
            },
        )
        lf["tasks"] += 1
        lf["partial_tasks"] += bool(r.get("gpu_min_partial"))
        lf["model_min"] += _minutes(r)
        lf["tokens"].add(r)
        lane_tokens.add(r)
        if r.get("theorem") and r["theorem"] != "p2m_hole" and not lf["theorem"]:
            lf["theorem"] = r["theorem"]
        if "-submit-" in str(r["id"]) and submit_accepted(r) and not _disproof_row(r):
            lf["accepted"] = True
    limit = ref * 60 + CAP_EPS_MIN
    for lf in leaves.values():
        lf["gpu_h"] = round(lf["model_min"] / 60, 2)
        lf["above"] = round(max(0.0, lf["model_min"] - limit) / 60, 2)
        lf.update(lf.pop("tokens").fields())
    xs = sorted(leaves.values(), key=lambda x: -x["model_min"])
    over = [x for x in xs if x["accepted"] and x["model_min"] > limit]

    def above(ys: list[Json]) -> float:
        return round(sum(max(0.0, y["model_min"] - limit) for y in ys) / 60, 2)

    return {
        "ref_gpu_h": ref,
        "ref_of": ref_of,
        "leaves": len(xs),
        "accepted": sum(x["accepted"] for x in xs),
        "accepted_over": [{k: x[k] for k in ("leaf", "theorem", "gpu_h")} for x in over],
        "gpu_h_above": above(xs),
        "gpu_h_above_accepted": above([x for x in xs if x["accepted"]]),
        "gpu_h_above_not_accepted": above([x for x in xs if not x["accepted"]]),
        "gpu_h_lane": round(sum(x["model_min"] for x in xs) / 60, 2),
        "partial_tasks": sum(x["partial_tasks"] for x in xs),
        "tokens": lane_tokens.fields(),
        "per_leaf": [{k: x[k] for k in (*LEAF_FIELDS, *TOKEN_FIELDS)} for x in xs],
    }


def unposted_submits(tasks: list[Json], results: list[Json]) -> list[Json]:
    """The submit tasks (full records) that submitted and whose result is not on the gateway. A task submitted when
    its score's result_posted is set (True; False: its post failed) or, in a record without the flag, its outcome is a
    verdict. A result is the task's when it names the task's leaf and the proof task or the submit task. A proof's
    tasks (a retry, a resubmit) share one proof task, so they are counted per proof: as many results as the proof's
    tasks that submitted, else the ones not posted (newest first) are missing."""
    groups: dict[tuple[str | None, str | None], list[Json]] = {}
    for t in tasks:
        sp = obj(t, "spec")
        if t.get("kind") != SUBMIT_KIND and not is_submit(sp):
            continue
        sc = obj(obj(t, "result"), "score")
        o = obj(t, "result").get("outcome") or sc.get("outcome")
        posted = sc.get("result_posted")
        if posted is None and o not in ("accepted", "rejected", "pending"):
            continue
        leaf = obj(t, "labels").get("leaf") or sp.get("leaf_id")
        proof = obj(sp, "proof").get("task") or t.get("parent")
        groups.setdefault((leaf, proof), []).append(
            {
                "task": t["id"],
                "leaf": leaf,
                "outcome": o,
                "posted": posted,
                "error": sc.get("result_post_error") or ("not posted" if posted is False else None),
            }
        )
    out: list[Json] = []
    for (leaf, proof), ts in groups.items():
        refs = {proof} | {x["task"] for x in ts}
        have = sum(1 for r in results if r.get("item") == leaf and r.get("task") in refs)
        short = len(ts) - have
        if short <= 0:
            continue
        unposted = sorted((x for x in ts if x["posted"] is not True), key=lambda x: x["task"], reverse=True)
        out += [{k: x[k] for k in ("task", "leaf", "outcome", "error")} for x in unposted[:short]]
    return sorted(out, key=lambda x: x["task"])


# ----------------------------------------------------------------------------- the markdown


def _dash(x: object) -> str:
    return "-" if x is None else str(x)


def _holes(h: list[Any] | None) -> str:
    return " → ".join("-" if x is None else str(x) for x in h) if h else "-"


def table_md(rs: list[Json], groups: dict[str, Json]) -> list[str]:
    """The results table and the per-group table (the research runtime's)."""
    md = [
        (
            "| leaf | group | theorem | final | rounds (outcome each) | holes per round | steps | model min "
            "| completion tokens | tokens/model min | awake min | first write (r1) | Lean runs | p2m-check calls "
            "| library-search share | long turns | gateway errors |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rs:
        fin = (
            str(r["outcome"])
            + (f" in round {r['proved_in_round']}" if r.get("proved_in_round") else "")
            + (", **not scored**" if r.get("scored") is False else "")
        )
        md.append(
            f"| {r['id']} | {r.get('group') or ''} | `{r.get('theorem') or ''}` | {fin} | "
            f"{r.get('rounds', 0)}: {', '.join(r.get('round_outcomes') or [])} | {_holes(r.get('holes_by_round'))} | "
            f"{r.get('steps', 0)} | {r.get('model_min', 0)} | {_dash(r.get('completion_tokens'))} | "
            f"{_dash(r.get('tokens_per_model_min'))} | {r.get('awake_min', 0)} | "
            f"{r.get('first_write_step') or '-'} | {_dash(r.get('lean_runs'))} | {_dash(r.get('checks'))} | "
            f"{r.get('library_search_share')} | {r.get('long_turns', 0)} | {r.get('gateway_errors', 0)} |"
        )
    md += [
        "",
        (
            "| group | leaves | finished | scored | proved (of scored) | proved by round "
            "| not scored (infra, PII refusal) |"
        ),
        "|---|---|---|---|---|---|---|",
    ]
    for k, g in groups.items():
        rounds = ", ".join(f"r{a}: {b}" for a, b in sorted(g["proved_by_round"].items())) or "-"
        dis = f" (+{g['disproved']} disproved)" if g["disproved"] else ""
        md.append(
            f"| {k} | {g['leaves']} | {g['finished']} | {g['scored']} | {g['proved']} of {g['scored']}{dis} | "
            f"{rounds} | {g['unscored']} |"
        )
    return md


def scaffold_md(arms: dict[str, Json]) -> list[str]:
    md = [
        (
            "| scaffold | model tasks | leaves | tasks proved | leaves accepted | GPU-h | completion tokens "
            "| tokens/model min | tasks without tokens |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    md += [
        f"| {k} | {v['tasks']} | {v['leaves']} | {v['proved']} | {v['leaves_accepted']} | {v['gpu_h']} | "
        f"{v['completion_tokens']} | {_dash(v['tokens_per_model_min'])} | {v['tasks_without_tokens']} |"
        for k, v in arms.items()
    ]
    return md


def cap_effect_md(ce: Json) -> list[str]:
    ref = ce["ref_gpu_h"]
    tk = ce["tokens"]
    names = (
        ", ".join(f"{x['leaf']}{' ' + x['theorem'] if x['theorem'] else ''} {x['gpu_h']}" for x in ce["accepted_over"])
        or "none"
    )
    lower = (
        f"; a lower bound: {ce['partial_tasks']} failed or cancelled tasks have minutes from a live counter that "
        "restarts with each try or that compaction cleared"
        if ce.get("partial_tasks")
        else ""
    )
    return [
        (
            f"Case cap's effect on the default lane (against the {ref} GPU-h cap of {ce['ref_of']}; GPU-h = each "
            f"task's result.model_min, else its live counter, / 60; {ce['accepted']} of {ce['leaves']} lane leaves "
            f"accepted, {ce['gpu_h_lane']} GPU-h in all):"
        ),
        "",
        f"- accepted with more than {ref} GPU-h: {len(ce['accepted_over'])} ({names})",
        f"- GPU-h spent above {ref}: {'at least ' if ce.get('partial_tasks') else ''}{ce['gpu_h_above']} over the "
        f"lane ({ce['gpu_h_above_accepted']} on accepted leaves, {ce['gpu_h_above_not_accepted']} on the others)"
        + lower,
        (
            f"- completion tokens: {tk['completion_tokens']} over the lane's tasks with a full count, "
            f"{_dash(tk['tokens_per_model_min'])} per model minute ({tk['tasks_without_tokens']} task(s) with model "
            "minutes and no full count)"
        ),
    ]


def submit_md(trial: str, n_submit: int, missing: list[Json] | None, error: str | None) -> list[str]:
    if error is not None:
        return ["", f"submit results on the gateway: not checked (its result list: {error})"]
    if not missing:
        return ["", f"submit results on the gateway: all there ({n_submit} submit task(s))"]
    lines = [
        "",
        (
            f"**submit results not on the gateway: {len(missing)} of {n_submit} submit task(s)** (post them: "
            f"p2m-runtime reconcile --since <the trial's first day>; trial {trial})"
        ),
    ]
    lines += [
        f"- {m['task']} ({m['leaf']}, {m['outcome']})" + (f": {str(m['error'])[:200]}" if m["error"] else "")
        for m in missing
    ]
    return lines


def summarize(
    trial: str,
    project: str,
    tasks: list[Json],
    results: Callable[[], list[Json]] | None,
    cap_ref: tuple[float, str],
    made_at: str,
) -> tuple[Json, list[str]]:
    """The summary's record and its markdown lines. `results`: the gateway's result list (None: not checked, e.g.
    from the public list, whose records have no submit scores)."""
    rs = rows(tasks)
    groups = group_counts(rs)
    md = table_md(rs, groups)
    done = [r for r in rs if r["outcome"] != NOT_RUN]
    res: Json = {
        "trial": trial,
        "project": project,
        "made_at": made_at,
        "leaves": rs,
        "groups": groups,
        "finished": len(done),
        "scored": sum(1 for r in done if r.get("scored")),
        "proved": sum(r["outcome"] == "proved" for r in done),
        "disproved": sum(r["outcome"] == "disproved" for r in done),
    }
    if any(t.get("public") for t in tasks):
        res["source"] = "public"
        md = ["(from the public task list: no per-round scores; a keyed summary has them)", "", *md]
    arms = by_scaffold(rs)
    if arms:
        res["scaffolds"] = arms
        md += ["", *scaffold_md(arms)]
    counts = submit_counts(rs)
    res["submits"] = counts
    if counts["disproofs"]["tasks"]:
        pr, dis = counts["proofs"], counts["disproofs"]
        md += [
            "",
            (
                f"submit tasks: {pr['tasks']} of proofs ({pr['accepted']} accepted), {dis['tasks']} of disproofs "
                f"({dis['accepted']} accepted; counted apart: not in the leaves accepted above)"
            ),
        ]
    subs = [t for t in tasks if t.get("kind") == SUBMIT_KIND or is_submit(obj(t, "spec"))]
    if subs and results is not None:
        try:
            missing = unposted_submits(subs, [r for r in results() if r.get("campaign") in (None, trial)])
            res["submit_results"] = {"submit_tasks": len(subs), "missing": missing}
            md += submit_md(trial, len(subs), missing, None)
        except (OSError, RuntimeError, ValueError) as e:
            md += submit_md(trial, len(subs), None, type(e).__name__)
    ce = cap_effect(rs, *cap_ref)
    if ce["leaves"]:
        res["cap_effect"] = ce
        md += ["", *cap_effect_md(ce)]
    return res, md
