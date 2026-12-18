# SPDX-License-Identifier: Apache-2.0
"""Fit the scaffold simulator's outcome model (`runtime/data/outcome-model.json`, read by `runtime/outcome.py`) from
the recorded trials.

    python tools/fit_outcome_model.py --fetch [--save tasks.json] [--rounds DIR ...] [--corpus FILE] --out FILE
    python tools/fit_outcome_model.py --tasks tasks.json ...

Sources:

- the gateway's public task list (`--fetch`: https://api.aisathome.org/v1/tasks?project=prove2me, every page; or a
  saved copy, `--tasks`): every task's role, outcome, try, model minutes and labels (trial, leaf, scaffold, rubric
  class, outline, the outline's step states). It gives the leaf-runs (new to the lane or retried, proved or not, their
  GPU-h), the outlines (accepted, their minutes, their steps), the second tries and the repair outlines' steps;
- the tasks' round records (`--rounds`, repeatable: a folder of task checkpoints, `<task>/raw/rounds.json` with its
  `run.json`, or of research records, `<task>/rounds.json`): round 1's minutes cap, how each round ended and the
  minutes it used, and the task's notes (a step said false). Joined to the task list by task id;
- the test corpus's recorded task ends (`--corpus`, the holes' cases: `after-v22.json`): the same, for its runs.

Scope: moderate-hard leaves of scaffold v17 and later, the calibration lane left out. The rates leave out v24's tasks:
v24 changed what the model reads (its budget-exit message and stray watch), which the simulator cannot see, so a
model fitted on them would charge v24's words to its budget code (v24 stays in `recorded`, for the calibration, and
its continuation and box counts are v24's own: no other scaffold has them). The output holds counts and quantiles
only, no leaf, statement or person.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import re
import sys
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, cast

from prove2me_agent.runtime import outcome as O
from prove2me_agent.runtime.holes import state as ST

Json = dict[str, Any]
URL = "https://api.aisathome.org/v1/tasks?project=prove2me&limit=500"
BUCKETS = (40, 60, 90)
QUANTILES = 11  # 0 %, 10 %, ..., 100 %
MIN_SCAFFOLD = 17
LEFT_OUT = frozenset({"v24"})  # scaffolds whose tasks the rates leave out (the module's docstring)
KAPPA = 4.0
STEP_ID = re.compile(r"-s(\d+)-h(\d+)(?:-a(\d+))?$")
OUTLINE_ID = re.compile(r"-s(\d+)$")


# ----------------------------------------------------------------------------- reading


def fetch(url: str = URL) -> list[Json]:
    """Every page of the public task list."""
    out: list[Json] = []
    nxt: str | None = None
    while True:
        u = url + (f"&after={urllib.parse.quote(nxt)}" if nxt else "")
        req = urllib.request.Request(u, headers={"User-Agent": "prove2me-agent-fit"})
        with urllib.request.urlopen(req, timeout=60) as r:  # the public https endpoint above
            page = cast(Json, json.loads(r.read()))
        out += cast(list[Json], page.get("tasks") or [])
        nxt = page.get("next")
        if not nxt or not page.get("tasks"):
            return out


def _num(s: str | None) -> int | None:
    m = re.match(r"v(\d+)", s or "")
    return int(m.group(1)) if m else None


def campaign(t: Mapping[str, Any]) -> str | None:
    lab = cast(Json, t.get("labels") or {})
    return cast(str | None, lab.get("trial") or lab.get("campaign"))


def rounds_files(roots: Iterable[Path]) -> dict[str, Json]:
    """Each task's round record and its run's caps and notes: task id -> {"rounds", "final", "cap1", "fix_min",
    "notes"}."""
    out: dict[str, Json] = {}
    for root in roots:
        for f in sorted(root.rglob("rounds.json")):
            d = f.parent
            task = d.parent.name if d.name == "raw" else d.name
            try:
                rec = cast(Json, json.loads(f.read_text()))
            except (OSError, ValueError):
                continue
            run: Json = {}
            for name in ("run.round1.json", "run.json"):
                try:
                    run = cast(Json, json.loads((d / name).read_text()))
                    break
                except (OSError, ValueError):
                    continue
            notes = (d / "NOTES.md").read_text(errors="replace")[: ST.SAID_MAX] if (d / "NOTES.md").exists() else ""
            out[task] = {
                "rounds": rec.get("rounds") or [],
                "final": rec.get("final") or {},
                "cap1": run.get("wall_cap_min"),
                "fix_min": run.get("fix_minutes"),
                "notes": notes,
            }
    return out


def corpus_rows(path: Path | None) -> list[Json]:
    """The corpus's recorded hole and outline ends: {"role", "scaffold", "cls", "cap1", "fix_min", "rounds",
    "final", "notes"} (pseudonymous leaves: no position, no lane class)."""
    if path is None:
        return []
    doc = cast(Json, json.loads(path.read_text()))
    out: list[Json] = []
    for c in cast(list[Json], doc["cases"]):
        sp = cast(Json, c["spec"])
        if c["role"] not in ("hole", "skeleton"):
            continue
        st = cast(Json, c.get("state") or {})
        caps = cast(Json, sp.get("caps") or {})
        raw = cast(Json, c.get("raw") or {})
        out.append(
            {
                "role": c["role"],
                "scaffold": sp.get("scaffold"),
                "cls": sp.get("rubric_class"),
                "cap1": caps.get("minutes"),
                "fix_min": caps.get("fix_minutes"),
                "rounds": st.get("rounds") or [],
                "final": st.get("final") or {},
                "notes": str(raw.get("NOTES.md") or "")[: ST.SAID_MAX],
                "attempt": int(cast(Json, sp.get("v5") or {}).get("attempt") or 1),
                "repair": bool(cast(Json, sp.get("v5") or {}).get("repair")),
            }
        )
    return out


# ----------------------------------------------------------------------------- the task list's leaf-runs


def leaf_runs(tasks: list[Json]) -> dict[tuple[str, str], list[Json]]:
    by: dict[tuple[str, str], list[Json]] = collections.defaultdict(list)
    for t in tasks:
        c = campaign(t)
        lab = cast(Json, t.get("labels") or {})
        if not c or not lab.get("leaf") or not t.get("role"):
            continue
        by[(c, str(lab["leaf"]))].append(t)
    for tl in by.values():
        tl.sort(key=lambda t: (str(t.get("created_at")), str(t["id"])))
    return by


def in_scope(tl: list[Json]) -> Json | None:
    """The leaf-run's labels when it is in the model's scope (moderate-hard, v17 or later, not the calibration
    lane), else None."""
    lab = cast(Json, tl[0].get("labels") or {})
    if lab.get("lane") == "calibration" or lab.get("group") == "calibration":
        return None
    if lab.get("rubric_class") != ST.MODERATE_HARD or (_num(lab.get("scaffold")) or 0) < MIN_SCAFFOLD:
        return None
    return lab


def retried_of(by: Mapping[tuple[str, str], list[Json]]) -> dict[tuple[str, str], bool]:
    """A leaf-run is retried when the leaf ran in an earlier campaign (any class, any lane)."""
    first: dict[str, str] = {}
    for (_c, leaf), tl in by.items():
        st = min(str(t.get("created_at")) for t in tl)
        if leaf not in first or st < first[leaf]:
            first[leaf] = st
    return {(c, leaf): first[leaf] < min(str(t.get("created_at")) for t in tl) for (c, leaf), tl in by.items()}


def leaf_ok(tl: list[Json]) -> bool:
    return any(
        (t["role"] == "submit" and t.get("outcome") == "accepted")
        or (t["role"] == "assembly" and t.get("outcome") == "proved")
        or (t["role"] in ("outline", "rest") and t.get("outcome") == "proved")
        for t in tl
    )


def active(tl: list[Json]) -> bool:
    return any(t.get("state") in ("queued", "leased") for t in tl)


def gpu_min(tl: list[Json]) -> float:
    return sum(float(t.get("model_min") or 0) for t in tl if t["role"] != "submit")


# ----------------------------------------------------------------------------- round records


def fail_type(r: Mapping[str, Any], notes: str = "") -> O.Fail | None:
    """A failed round's type (`outcome.Fail`), or None for a round that is no step's failure (proved, unscored)."""
    out = r.get("outcome")
    if out in ("proved", "outline", "rest_done", None) or r.get("unscored"):
        return None
    if out == "disproved":
        return "disproved"
    if r.get("false_exit") or (out == "refused" and notes and ST.says_false(notes)):
        return "said_false"
    if out == "refused":
        hg = cast(Json, r.get("holes") or {})
        errs = hg.get("errors") if hg else int(r.get("errors") or 0) > 0  # an older record keeps the count only
        return "sorry_errors" if errs else "sorry_only"
    return "compile_error"  # a compile error, Lean's timeout, a type mismatch: Lean's errors to fix


def badness(r: Mapping[str, Any]) -> int | None:
    e = r.get("errors")
    if isinstance(e, list):
        e = cast(list[Any], e)[0] if e else None
    left = cast(Json, r.get("progress") or {}).get("holes_left")
    if e is None and left is None:
        return None
    return int(e or 0) + int(left or 0)


def quantiles(xs: list[float], n: int = QUANTILES) -> list[float]:
    s = sorted(xs)
    if not s:
        return [0.0, 1.0]
    out: list[float] = []
    for i in range(n):
        p = i / (n - 1) * (len(s) - 1)
        lo = int(p)
        hi = min(lo + 1, len(s) - 1)
        out.append(round(s[lo] + (s[hi] - s[lo]) * (p - lo), 2))
    return out


def bucket(cap: float) -> str:
    import bisect
    import math

    return O.bucket_name(BUCKETS, bisect.bisect_left(BUCKETS, math.ceil(cap)))


# ----------------------------------------------------------------------------- the fit


def fit(tasks: list[Json], rec: Mapping[str, Json], corpus: list[Json]) -> Json:
    by = leaf_runs(tasks)
    retried = retried_of(by)
    counts: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    fails: dict[str, collections.Counter[str]] = {p: collections.Counter() for p in O.POS}
    proof_min: dict[str, list[float]] = collections.defaultdict(list)
    fail_frac: dict[str, list[float]] = collections.defaultdict(list)
    fix: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    falling = [0, 0]
    fix_proof: list[float] = []
    fix_fail: list[float] = []
    cont = [0, 0]
    box = [0, 0]
    second = [0, 0]
    repair_step = {"falsity": [0, 0], "plain": [0, 0]}
    outl: dict[str, Json] = {k: {"accepted": [0, 0], "minutes": [], "fail": []} for k in ("first", "repair")}
    steps_hist: dict[str, collections.Counter[str]] = {"first": collections.Counter(), "repair": collections.Counter()}
    recorded: dict[str, Json] = {}
    seen = {"leaf_runs": 0, "step_rows": 0, "corpus_rows": 0}

    def add(key: str, ok: bool) -> None:
        counts[key][0] += int(ok)
        counts[key][1] += 1

    def step_row(cap1: float, rs: list[Json], pos: str | None, cls: str | None, notes: str, fix_min: float) -> None:
        """A step's first try with round records: round 1's cell, its failure type, its fix rounds."""
        b = bucket(cap1)
        r1 = rs[0]
        ok = r1.get("outcome") == "proved"
        add(f"{b}", ok)
        if pos:
            add(f"{b}|{pos}", ok)
            if cls:
                add(f"{b}|{pos}|{cls}", ok)
        if ok:
            proof_min[b].append(float(r1.get("model_min") or 0))
        else:
            last = len(rs) == 1
            f = fail_type(r1, notes if last else "")
            if f is not None:
                fails[pos or "later"][f] += 1
                fail_frac[f].append(min(1.0, float(r1.get("model_min") or 0) / max(1.0, cap1)))
        fix_rounds(rs, notes, fix_min)

    def fix_rounds(rs: list[Json], notes: str, fix_min: float) -> None:
        for k in range(1, len(rs)):
            prev, cur = rs[k - 1], rs[k]
            f = fail_type(prev, notes if k == len(rs) - 1 else "")
            if f is None or f in ("disproved",):
                continue
            ok = cur.get("outcome") == "proved"
            g = "sorry_only" if f == "said_false" else f
            fix[g][0] += int(ok)
            fix[g][1] += 1
            if ok:
                fix_proof.append(float(cur.get("model_min") or 0))
            else:
                fix_fail.append(min(1.0, float(cur.get("model_min") or 0) / max(1.0, fix_min)))
                a, b = badness(prev), badness(cur)
                if a is not None and b is not None:
                    falling[0] += int(b < a)
                    falling[1] += 1

    for (c, leaf), tl in sorted(by.items()):
        lab = in_scope(tl)
        if lab is None:
            continue
        sc = str(lab.get("scaffold"))
        cls = "retried" if retried[(c, leaf)] else "new"
        if not active(tl):
            g = gpu_min(tl) / 60
            r = recorded.setdefault(sc, {"leaves": 0, "proved": 0, "gpu_h": 0.0, "gpu_h_sq": 0.0})
            r["leaves"] += 1
            r["proved"] += int(leaf_ok(tl))
            r["gpu_h"] = round(r["gpu_h"] + g, 3)
            r["gpu_h_sq"] = round(r["gpu_h_sq"] + g * g, 3)
            seen["leaf_runs"] += 1
        if sc in LEFT_OUT:  # v24's continuation and box: its own counts
            for t in tl:
                rr = rec.get(str(t["id"]))
                if not rr or not rr["rounds"]:
                    continue
                b0 = cast(Json, rr["rounds"][0].get("box") or {})
                if b0:
                    box[1] += 1
                    box[0] += int(bool(b0.get("extensions")))
                for x in rr["rounds"][1:]:
                    if x.get("continuation") or b0:
                        cont[1] += 1
                        cont[0] += int(x.get("outcome") == "proved")
            continue
        gens: dict[int, list[Json]] = collections.defaultdict(list)
        outlines: dict[int, Json] = {}
        for t in tl:
            m = STEP_ID.search(str(t["id"]))
            if t["role"] in ("hole",) and m:
                gens[int(m.group(1))].append(t)
            mo = OUTLINE_ID.search(str(t["id"]))
            if t["role"] == "outline" and mo:
                outlines.setdefault(int(mo.group(1)), t)
        first_step = next(
            (t for t in tl if t["role"] in ("hole", "rest") and int(t.get("try") or 1) == 1 and t.get("outcome")),
            None,
        )
        falsity: dict[int, bool] = {}
        for g, hs in gens.items():
            falsity[g] = any(
                t.get("outcome") == "disproved"
                or (
                    t.get("outcome") == "refused"
                    and ST.says_false(str((rec.get(str(t["id"])) or {}).get("notes") or ""))
                )
                for t in hs
            )
        for g, o in sorted(outlines.items()):
            if o.get("outcome") in (None, "infra", "check_error") or o.get("state") != "done":
                continue
            kind = "repair" if g > 1 and gens.get(g - 1) else "first"
            ok = o.get("outcome") in ("outline", "proved")
            outl[kind]["accepted"][0] += int(ok)
            outl[kind]["accepted"][1] += 1
            outl[kind]["minutes" if ok else "fail"].append(float(o.get("model_min") or 0))
            hs = gens.get(g) or []
            label = next((str(cast(Json, t.get("labels") or {}).get("hole_states") or "") for t in hs), "")
            if label:
                n_open = sum(1 for x in label.split() if x.split("=", 1)[-1].startswith(("task", "wait")))
                if n_open:
                    steps_hist[kind][str(n_open)] += 1
        for g, hs in gens.items():
            for t in hs:
                if not t.get("outcome") or t.get("state") != "done":
                    continue
                m = STEP_ID.search(str(t["id"]))
                att = int(m.group(3) or 1) if m else 1
                ok = t.get("outcome") == "proved"
                if att > 1:
                    second[0] += int(ok)
                    second[1] += 1
                    continue
                if g > 1 and gens.get(g - 1):
                    k = "falsity" if falsity.get(g - 1) else "plain"
                    repair_step[k][0] += int(ok)
                    repair_step[k][1] += 1
                    continue
                rr = rec.get(str(t["id"]))
                if not rr or not rr["rounds"] or not rr.get("cap1"):
                    continue
                pos = "first" if first_step is not None and first_step["id"] == t["id"] else "later"
                step_row(
                    float(rr["cap1"]),
                    rr["rounds"],
                    pos,
                    cls,
                    str(rr.get("notes") or ""),
                    float(rr.get("fix_min") or 20),
                )
                seen["step_rows"] += 1
    for x in corpus:
        if x["cls"] != ST.MODERATE_HARD or (_num(x["scaffold"]) or 0) < MIN_SCAFFOLD or x["scaffold"] in LEFT_OUT:
            continue
        rs = cast(list[Json], x["rounds"])
        if not rs or not x.get("cap1"):
            continue
        if x["role"] == "hole" and x["attempt"] == 1 and not x["repair"]:
            step_row(float(x["cap1"]), rs, None, None, str(x["notes"]), float(x.get("fix_min") or 20))
            seen["corpus_rows"] += 1
        elif x["role"] == "hole":
            fix_rounds(rs, str(x["notes"]), float(x.get("fix_min") or 20))
    names = O.bucket_names(BUCKETS)
    every = [v for b in names for v in proof_min[b]]
    step_r1: Json = {}
    for b in names:
        cell: Json = {"all": counts[b]}
        for p in O.POS:
            cell[p] = {"all": counts[f"{b}|{p}"], **{c: counts[f"{b}|{p}|{c}"] for c in O.CLS}}
        step_r1[b] = cell
    proof_q = {b: quantiles(proof_min[b] if len(proof_min[b]) >= 5 else every) for b in names}
    all_frac = [v for f in O.FAILS for v in fail_frac[f]]
    fail_q = {f: quantiles(fail_frac[f] if len(fail_frac[f]) >= 5 else all_frac) for f in O.FAILS}
    # the continuation is a longer fix round from a file that compiles with `sorry`s: its own counts on top of the
    # fix rounds' after `sorry` alone
    cont_pair = [cont[0] + fix["sorry_only"][0], cont[1] + fix["sorry_only"][1]]
    return {
        "v": O.MODEL_V,
        "fit": {
            "tool": "tools/fit_outcome_model.py",
            "scope": f"moderate-hard leaves, scaffold v{MIN_SCAFFOLD} and later, no calibration lane; rates without "
            + ", ".join(sorted(LEFT_OUT)),
            "tasks": len(tasks),
            "round_records": len(rec),
            **seen,
        },
        "kappa": KAPPA,
        "buckets": list(BUCKETS),
        "step_r1": step_r1,
        "second_try": second,
        "repair_step": repair_step,
        "fail_type": {p: {f: fails[p][f] for f in O.FAILS} for p in O.POS},
        "fix_rescue": {f: fix[f] for f in O.FIXED},
        "fix_falling": falling,
        "continuation_rescue": cont_pair,
        "box_extend": box,
        "outline": {
            k: {
                "accepted": outl[k]["accepted"],
                "minutes": quantiles(cast(list[float], outl[k]["minutes"])),
                "fail_minutes": quantiles(cast(list[float], outl[k]["fail"])),
            }
            for k in ("first", "repair")
        },
        "steps": {k: dict(sorted(v.items(), key=lambda kv: int(kv[0]))) for k, v in steps_hist.items()},
        "minutes": {
            "proof_r1": proof_q,
            "fail_frac": fail_q,
            "fix_proof": quantiles(fix_proof),
            "fix_fail_frac": quantiles(fix_fail),
        },
        "recorded": dict(sorted(recorded.items(), key=lambda kv: _num(kv[0]) or 0)),
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--tasks", type=Path, help="a saved copy of the public task list (a JSON list)")
    src.add_argument("--fetch", action="store_true", help="fetch the public task list")
    ap.add_argument("--save", type=Path, help="--fetch: keep the list here too")
    ap.add_argument("--rounds", type=Path, action="append", default=[], help="a folder of task round records")
    ap.add_argument("--corpus", type=Path, help="the test corpus's holes cases (after-v22.json)")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.fetch:
        tasks = fetch()
        if a.save:
            a.save.write_text(json.dumps(tasks))
    else:
        tasks = cast(list[Json], json.loads(a.tasks.read_text()))
    doc = fit(tasks, rounds_files(a.rounds), corpus_rows(a.corpus))
    O.from_doc(doc)  # the simulator loads what was written
    a.out.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    f = cast(Json, doc["fit"])
    print(
        f"{a.out}: {f['tasks']} tasks, {f['leaf_runs']} leaf-runs, {f['step_rows']} step rows with rounds, "
        f"{f['corpus_rows']} from the corpus ({dt.datetime.now(dt.UTC):%Y-%m-%d})",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
