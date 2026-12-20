# SPDX-License-Identifier: Apache-2.0
"""A leaf's budgets: the model work it has done (`leaf_events`), the lemma budget, the plan's case cap, and the
reserve that keeps a leaf's tasks, run in parallel, inside that cap (RULES.md, "The leaf's decisions").

- The **lemma budget** (`lemma_budget`): since the leaf's last step proved by a model, at most
  `lemma_budget.outlines` accepted outlines and `lemma_budget.hours` GPU-hours.
- The **case cap** (the spec's `case_cap`: `gpu_h`, `outlines` beyond `from_gen`): no new model task past it.
- The **reserve** (`reserve_caps`): the leaf's live siblings (queued and leased, read from the gateway once per
  decision, leased, queued, leased again: `reserve_view`) hold their whole caps; each new task's caps are cut to what
  the case cap leaves (`allot`), and a task the reserve cannot give `reserve_caps.min_task_min` minutes waits for a
  later decision.

The gateway's live tasks reach the decisions only through the spec (`reserve`, `inflight`), read once per task end;
a child's spec never carries them (`holes/tasks.child_spec`).

Every minute here is the scaffold's budget unit (`meter`): a model minute, or under v28 a budget-minute of completion
tokens (a record's `metered_tokens`, a live task's `live.completion_tokens`). Under v28 a leaf also stops when its
tasks' own model time reaches the time backstop times its case cap (`case_cap_hit`, rule `time_backstop`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol, cast

from prove2me_agent.runtime import meter as M
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.assemble import rest_key
from prove2me_agent.runtime.holes.ledger import Ledger

Json = dict[str, Any]
Spec = T.Spec
Log = Callable[[str], None]

# the assembly runs no model: its spec role (v5.role) and its gateway role (release.NO_MODEL_ROLES)
NO_MODEL_ROLES = ("asm", "assembly")
# decisions that start new model work on a failed step, or a new outline: what the lemma budget gates
BUDGET_GATED = ("reskeleton", "retry")
# every decision that starts a model task: what the case cap gates
CAP_GATED = ("reskeleton", "retry", "start", "rest", "asm_repair")


class Queue(Protocol):
    """The gateway's queue as the holes read and change it (the harness's QueueClient)."""

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]: ...

    def get(self, task: str) -> tuple[int, Any]: ...

    def create(self, task: Json) -> tuple[int, Any]: ...

    def call(self, method: str, path: str = "", body: Json | None = None) -> tuple[int, Any]: ...

    def cancel(self, task: str, reason: str = "") -> tuple[int, Any]: ...

    @staticmethod
    def _t(task: str) -> str: ...


def tasks_of(body: object) -> list[Json]:
    return [ST.obj(t) for t in ST.items(ST.obj(body).get("tasks"))]


# ----------------------------------------------------------------------------- the leaf's model work


def leaf_events(spec: Spec, led: Ledger, leaf: str) -> list[Json]:
    """The leaf's model work in this trial, oldest first: each hole, in-place and assembly-repair attempt on the keys
    of its outlines (this trial's and this leaf's: the ledger is shared by statement) and each outline task's end
    (`runs/`), plus the running tasks' minutes so far (the spec's `inflight`). `proved`: a step proved by a model of
    this leaf (the pre-pass, imports and reuse record no attempt). `min`: the budget-minutes each spent
    (`meter.spent_min`); v28 also keeps the model minutes (`model_min`) for the leaf's time backstop."""
    trial, alias = spec["trial"], spec["leaf"]
    sc = ST.scaffold_of(spec)
    tokens = sc.budget_unit is not None
    keys: dict[str, tuple[str, int]] = {}
    for mm in led.manifests(str(trial), leaf):
        for r in ST.rows_of(mm):
            if r.get("kind") == "lemma" and r.get("key"):
                keys.setdefault(str(r["key"]), ("hole", int(mm["gen"])))
        if mm.get("inplace"):
            keys.setdefault(rest_key(mm), ("rest", int(mm["gen"])))
        if mm.get("base") and mm.get("env"):
            keys.setdefault(ST.asm_repair_key(mm), ("asm_repair", int(mm["gen"])))
    out: list[Json] = []
    for k, (kind, gen) in keys.items():
        for a in led.attempts(k):
            if a.get("trial", trial) != trial or a.get("leaf", alias) != alias:
                continue
            o = a.get("outcome")
            out.append(
                {
                    "at": str(a.get("at") or ""),
                    "min": M.spent_min(sc, a),
                    "kind": kind,
                    "gen": int(a.get("gen") or gen),
                    "task": a.get("task"),
                    "proved": o == "proved" if kind != "rest" else o in ("rest_done", "proved"),
                    **({"model_min": M.true_min(a)} if tokens else {}),
                }
            )
    for r in led.outline_runs(str(trial), leaf):
        out.append(
            {
                "at": str(r.get("at") or ""),
                "min": M.spent_min(sc, r),
                "kind": "outline",
                "gen": int(r.get("gen") or 0),
                "proved": False,
                "accepted": bool(r.get("accepted")),
                "task": r.get("task"),
                **({"model_min": M.true_min(r)} if tokens else {}),
            }
        )
    fl: Json = ST.obj(spec.get("inflight"))
    if tokens and isinstance(fl.get("by_task"), dict):  # v28: a sibling whose end the ledger has is counted there
        ended = {str(e.get("task")) for e in out}
        live = {k: ST.obj(v) for k, v in ST.obj(fl.get("by_task")).items() if k not in ended}
        fl = {
            "min": round(sum(float(v.get("min") or 0) for v in live.values()), 1),
            "model_min": round(sum(float(v.get("model_min") or 0) for v in live.values()), 1),
            "tasks": sorted(live),
        }
    if fl and float(fl.get("min") or 0) > 0:
        out.append(
            {
                "at": "~inflight",
                "min": float(fl["min"]),
                "kind": "inflight",
                "gen": 0,
                "proved": False,
                "tasks": ST.items(fl.get("tasks")),
                **({"model_min": float(fl.get("model_min") or 0)} if tokens else {}),
            }
        )
    return sorted(out, key=lambda e: str(e["at"]))


REST_GEN = re.compile(r"-s(\d+)-rest(?:-a\d+)?$")


def step_tries(spec: Spec, led: Ledger, leaf: str, unscored: bool = False) -> list[Json]:
    """The leaf's step tries in this trial, oldest first: each scored try of a hole or in-place task (a free retry, an
    end our check or the infrastructure failed (`unscored`, kept with `unscored`) and a disproof attempt are none) on
    the keys of this trial's outlines, as {"attempt", "kind" ("hole" | "rest"), "key", "gen", "index" (the step's,
    None for the in-place task)}."""
    trial, alias = spec["trial"], spec["leaf"]
    out: list[Json] = []
    seen: set[str] = set()
    for mm in led.manifests(str(trial), leaf):
        keys: list[tuple[str, str, int | None]] = [
            (str(r["key"]), "hole", int(r["index"]))
            for r in ST.rows_of(mm)
            if r.get("kind") == "lemma" and r.get("key")
        ]
        if mm.get("inplace") and mm.get("base") and mm.get("env"):
            keys.append((rest_key(mm), "rest", None))
        for key, kind, index in keys:
            if key in seen:
                continue
            seen.add(key)
            for a in led.attempts(key):
                if a.get("trial", trial) != trial or a.get("leaf", alias) != alias:
                    continue
                if not unscored and (a.get("free_retry") or a.get("unscored")):
                    continue
                if a.get("mode") or a.get("asm_repair"):
                    continue
                rg = REST_GEN.search(str(a.get("task") or "")) if kind == "rest" else None
                gen = int(rg.group(1)) if rg else int(a.get("gen") or mm["gen"])
                out.append({"attempt": a, "kind": kind, "key": key, "gen": gen, "index": index})
    return sorted(out, key=lambda x: str(x["attempt"].get("at") or ""))


def lemma_budget(spec: Spec, led: Ledger, leaf: str, reskeleton: bool) -> Json | None:
    """None, or why the leaf stops: since its last step proved by a model, `outlines_since` accepted outlines (at
    least `lemma_budget.outlines`; only for a new outline, `reskeleton`) or `hours_since` GPU-hours (at least
    `lemma_budget.hours`, for any new try). An outline counts after the last proof by its outline task's end
    (`runs/`), else by its generation against the proving task's."""
    cfg = ST.scaffold_of(spec).lemma_budget
    ev = leaf_events(spec, led, leaf)
    proved = [e for e in ev if e["proved"]]
    last_at = str(proved[-1]["at"]) if proved else ""
    last_gen = max((int(e["gen"]) for e in proved), default=0)
    hours = sum(float(e["min"]) for e in ev if str(e["at"]) > last_at) / 60
    runs: dict[int, str] = {}
    for e in ev:
        if e["kind"] == "outline" and e.get("accepted"):
            runs[int(e["gen"])] = max(runs.get(int(e["gen"]), ""), str(e["at"]))
    since = sum(
        1
        for mm in led.manifests(str(spec["trial"]), leaf)
        if (runs[int(mm["gen"])] > last_at if int(mm["gen"]) in runs else int(mm["gen"]) > last_gen)
    )
    n, x = int(cfg.outlines), float(cfg.hours)
    info: Json = {
        "outlines_since": since,
        "hours_since": round(hours, 2),
        "last_proved": last_at or None,
        "limits": {"outlines": n, "hours": x},
    }
    if reskeleton and n and since >= n:
        return {"rule": "outlines", **info}
    if x and hours >= x:
        return {"rule": "hours", **info}
    return None


def task_proved(spec: Spec, led: Ledger, key: str) -> bool:
    """v23: a step proved by one of this trial's hole tasks (a `proved` attempt of this trial in the ledger), not by
    an outline's pre-pass, by a proof reused at extraction or by an earlier trial: what the extension counts as
    progress. v24 (`resume`): a step an earlier trial's hole task proved counts too, so an adopted outline's proved
    steps are progress."""
    earlier = ST.scaffold_of(spec).resume is not None
    return bool(led.proof(key)) and any(
        a.get("outcome") == "proved" and (earlier or a.get("trial") == spec["trial"]) for a in led.attempts(key)
    )


def proof_min(spec: Spec, led: Ledger, key: str) -> float:
    """v24: the minutes (`meter.spent_min`) of the task that proved the step (or the in-place task's gaps), 0 when
    none did."""
    sc = ST.scaffold_of(spec)
    return max((M.spent_min(sc, a) for a in led.attempts(key) if a.get("outcome") == "proved"), default=0)


def extension(spec: Spec, led: Ledger, leaf: str) -> Json | None:
    """v23 (`extension`): the minutes past the plan's case cap (up to `total_gpu_h` in all) the newest outline's open
    steps may use, and why: {"min", "why", "gen", "left", "proved", "steps"}. It holds when no step is false, at least
    one is proved, and exactly one step is left (the in-place task counts as one: `last_step`), at least
    `proved_frac` of the steps are proved (`proved_frac`; v24: with at most `max_left` steps left), or the riskiest
    step is (`riskiest_proved`; v24: by a task of at least `riskiest_min` model minutes). Only a step a
    hole or in-place task proved counts as proved (`task_proved`); a step closed otherwise (the outline's pre-pass, a
    reused proof) is neither proved nor left, so the extension is never granted at an outline's end. The lemmas the
    second try's arm A cut one step into (an outline with `split`: its lemmas not in the outline it repairs) count as
    that one step, proved when all of them are and a task proved one, so the extension that funded the cut funds its
    lemmas too. Stateless: each decision reads it from the ledger again. None: no such extension."""
    cfg = ST.scaffold_of(spec).extension
    cap = ST.obj(spec.get("case_cap"))
    if cfg is None or not cap.get("gpu_h") or spec.get("probe") or cfg.total_gpu_h <= float(cap["gpu_h"]):
        return None
    ms = led.manifests(str(spec["trial"]), leaf)
    if not ms:
        return None
    m = ms[-1]
    st = ST.statuses(led, spec, m)
    rest = ST.rest_status(led, m)
    lem = [(r, x) for r, x in zip(ST.rows_of(m), st, strict=False) if r.get("kind") == "lemma"]
    if any(x.get("status") == "false" for _, x in lem):
        return None
    by_task = {int(r["index"]) for r, x in lem if x.get("status") == "proved" and task_proved(spec, led, str(r["key"]))}
    closed = {int(r["index"]) for r, x in lem if x.get("status") == "proved"} - by_task  # pre-pass, reused
    inplace = bool(m.get("inplace"))
    pieces = split_pieces(m, ms)
    whole = [int(r["index"]) for r, _ in lem if int(r["index"]) not in pieces and int(r["index"]) not in closed]
    cut = bool(pieces) and not pieces <= closed  # a cut the pre-pass closed whole is no step left
    cut_proved = cut and pieces <= by_task | closed
    proved = sum(1 for i in whole if i in by_task) + int(cut_proved) + int(inplace and rest == "proved")
    steps = len(whole) + int(cut) + int(inplace)
    left = steps - proved
    if not proved or not left:
        return None
    rk = ST.riskiest(m)
    rk_proved = bool(rk and ((rk[0] == "rest" and rest == "proved") or (rk[0] == "hole" and rk[1] in by_task)))
    if rk and rk_proved and cfg.riskiest_min:  # v24: a riskiest step proved in a few minutes is no progress
        rows = {int(r["index"]): r for r, _ in lem}
        key = rest_key(dict(m)) if rk[0] == "rest" else str(rows[int(rk[1] or 0)]["key"])
        rk_proved = proof_min(spec, led, key) >= cfg.riskiest_min
    frac = proved >= cfg.proved_frac * steps and (cfg.max_left is None or left <= cfg.max_left)
    why = "last_step" if left == 1 else "proved_frac" if frac else "riskiest_proved" if rk_proved else None
    if why is None:
        return None
    extra = (cfg.total_gpu_h - float(cap["gpu_h"])) * 60
    return {"min": round(extra, 1), "why": why, "gen": m["gen"], "left": left, "proved": proved, "steps": steps}


def split_pieces(m: Mapping[str, Any], ms: list[Json]) -> set[int]:
    """v23: the lemma steps of an arm-A outline (`split`) that cut its step: those whose statement the outline it
    repairs (`split.from_gen`) does not have. Empty for any other outline."""
    sp = ST.obj(m.get("split"))
    if not sp:
        return set()
    prev = next((x for x in ms if x.get("gen") == sp.get("from_gen")), None)
    kept = {str(r.get("key")) for r in ST.rows_of(prev or {}) if r.get("kind") == "lemma"}
    return {int(r["index"]) for r in ST.rows_of(m) if r.get("kind") == "lemma" and str(r.get("key")) not in kept}


def extension_task(d: Mapping[str, Any]) -> bool:
    """A decision whose tasks may draw on the extension: work on the newest outline's open steps (a try, the held
    steps' start, the in-place task, the assembly repair) or the second try's arm A (a repair that cuts one step);
    never a new outline."""
    n = d.get("next")
    if n == "reskeleton":
        return bool(ST.obj(d.get("repair")).get("split"))
    return n in ("retry", "start", "rest", "asm_repair") or bool(d.get("almost") or d.get("rest_attempt"))


def task_on_extension(t: Mapping[str, Any]) -> bool:
    """A created task that may draw on the extension (`extension_task`, from its spec)."""
    v5 = ST.obj(ST.obj(t.get("spec")).get("v5"))
    if v5.get("role") == "skeleton":
        return bool(ST.obj(v5.get("repair")).get("split"))
    return v5.get("role") in ("hole", "rest")


def case_cap_hit(spec: Spec, led: Ledger, leaf: str, m: Mapping[str, Any] | None, d: Mapping[str, Any]) -> Json | None:
    """None, or why the leaf starts no new model task under the plan's `case_cap`: its tasks used `gpu_h` GPU-hours
    or more, the reserve funds no task and nothing of the leaf is live (`reserve_hit`), or the decision is an outline
    beyond the cap's first plus `outlines`."""
    cap = ST.obj(spec.get("case_cap"))
    if not cap or not (d.get("next") in CAP_GATED or d.get("almost") or d.get("rest_attempt")):
        return None
    events = leaf_events(spec, led, leaf)
    used = sum(float(e["min"]) for e in events) / 60
    gpu_h = cap.get("gpu_h")
    ext = extension(spec, led, leaf) if extension_task(d) else None
    extra_h = float(ext["min"]) / 60 if ext else 0.0
    if gpu_h and used >= float(gpu_h) + extra_h:
        return {"rule": "gpu_h", "used_h": round(used, 2), "cap": cap, **({"extension": ext} if ext else {})}
    ceiling = M.leaf_ceiling_h(ST.scaffold_of(spec), float(gpu_h) + extra_h) if gpu_h else None
    model_h = sum(float(e.get("model_min") or 0) for e in events) / 60
    if ceiling is not None and model_h >= ceiling:  # v28: the leaf's time backstop
        return {
            "rule": "time_backstop",
            "used_h": round(used, 2),
            "model_h": round(model_h, 2),
            "ceiling_h": round(ceiling, 2),
            "cap": cap,
            **({"extension": ext} if ext else {}),
        }
    if ext and gpu_h and used >= float(gpu_h):
        RL.write(
            led,
            spec,
            "extension",
            inputs={"used_h": round(used, 2), "cap_h": float(gpu_h), **ext},
            outcome={"lifted": "gpu_h", "decision": d.get("next")},
        )
    r = reserve_hit(spec, led, leaf, float(ext["min"]) if ext else 0.0)
    if r:
        return r
    g = int(ST.obj(m).get("gen") or ST.obj(spec.get("v5")).get("gen") or 1)
    if (
        d.get("next") == "reskeleton"
        and not ST.obj(d.get("repair")).get("split")  # v23's arm A cuts one step: not a new outline
        and cap.get("outlines") is not None
        and g + 1 - int(cap.get("from_gen") or 1) > int(cap["outlines"])
    ):
        return {"rule": "outlines", "used_h": round(used, 2), "cap": cap}
    return None


# ----------------------------------------------------------------------------- the live tasks


def live_model_ms(t: Mapping[str, Any]) -> float:
    """A task's live model time in ms: the project view's `live.model_ms`, else the public list's `live.model_s`."""
    live = ST.obj(t.get("live"))
    return float(live.get("model_ms") or 0) or float(live.get("model_s") or 0) * 1000


def live_tokens(t: Mapping[str, Any]) -> int:
    """A task's live completion tokens (both views' `live.completion_tokens`; 0 before its first counted call)."""
    x = ST.obj(t.get("live")).get("completion_tokens")
    return x if isinstance(x, int) and not isinstance(x, bool) and x > 0 else 0


def live_min(spec: Spec, t: Mapping[str, Any]) -> float:
    """A live task's minutes so far in the leaf's budget unit: its model minutes, or v28's tokens in budget-minutes
    (a task the gateway has counted no tokens for yet, or a gateway that lists none: its minutes at the anchor)."""
    u = ST.scaffold_of(spec).budget_unit
    tokens = live_tokens(t)
    if u is None or not tokens:
        return live_model_ms(t) / 60000
    return tokens / u.tokens_per_min


def leaf_prefix(spec: Spec) -> str | None:
    """`<trial>-<leaf id>-s`: every task of the leaf's outlines starts with it."""
    if not spec.get("leaf_id") or not spec.get("trial"):
        return None
    return f"{spec['trial']}-{spec['leaf_id']}-s"


def inflight_minutes(client: Queue | None, spec: Spec, log: Log) -> Json | None:
    """The leaf's leased tasks other than this one, with their live minutes (`live_min`): {"min", "tasks"}, v28 also
    their model minutes (`model_min`) and each task's (`by_task`: a sibling whose end reaches the ledger while the
    gateway still lists it is counted once, `leaf_events`); None when the gateway cannot be read (the budgets then
    count finished work only)."""
    pre = leaf_prefix(spec)
    if client is None or pre is None:
        return None
    try:
        code, body = client.list(state="leased")
    except OSError as e:
        log(f"[{spec.get('task')}] in-flight minutes: gateway unreachable ({type(e).__name__})")
        return None
    if code != 200:
        return None
    rows = [
        t
        for t in tasks_of(body)
        if str(t.get("id") or "").startswith(pre)
        and t.get("id") != spec.get("task")
        and t.get("state", "leased") == "leased"
    ]
    out: Json = {
        "min": round(sum(live_min(spec, t) for t in rows), 1),
        "tasks": sorted(str(t["id"]) for t in rows),
    }
    if ST.scaffold_of(spec).budget_unit is not None:
        out["model_min"] = round(sum(live_model_ms(t) for t in rows) / 60000, 1)
        out["by_task"] = {
            str(t["id"]): {"min": round(live_min(spec, t), 1), "model_min": round(live_model_ms(t) / 60000, 1)}
            for t in rows
        }
    return out


# ----------------------------------------------------------------------------- the reserve


def budget_min(spec: Spec) -> float | None:
    """The leaf's case budget in minutes (`case_cap.gpu_h` x 60; v28: budget-minutes), or None: no reserve (no such
    cap, a probe)."""
    cap = ST.obj(spec.get("case_cap"))
    if not cap.get("gpu_h") or spec.get("probe"):
        return None
    return float(cap["gpu_h"]) * 60


def min_task_min(spec: Spec) -> float:
    return float(ST.scaffold_of(spec).reserve_min_task_min)


def fix_total(spec: Spec) -> int:
    """A task's fix rounds at most: its caps' `fix_rounds`, plus `fix_while_falling.extra` for a hole or in-place task
    with at least one."""
    n = int(ST.obj(spec.get("caps")).get("fix_rounds") or 0)
    if n >= 1 and ST.obj(spec.get("v5")).get("role") in ("hole", "rest"):
        n += ST.scaffold_of(spec).fix_while_falling_extra
    return n


def precheck_min(spec: Spec) -> float:
    """An outline task's step pre-check (run in its after stage) at most: its timeout (none for v23's split repair)."""
    v5 = ST.obj(spec.get("v5"))
    if v5.get("role") != "skeleton" or ST.obj(v5.get("repair")).get("split"):
        return 0.0
    return float(ST.scaffold_of(spec).step_precheck.timeout_s) / 60


def _number(x: object) -> float | None:
    """A JSON number as a float; None for anything else (a bool too)."""
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def full_cap_min(spec: Spec) -> float:
    """A task's model minutes at most: round 1 plus every fix round it may get (plus an outline's pre-check); a funded
    task's `reserve_min` when lower."""
    c = ST.obj(spec.get("caps"))
    full = float(c.get("minutes") or 0) + fix_total(spec) * float(c.get("fix_minutes") or 0) + precheck_min(spec)
    r = _number(spec.get("reserve_min"))
    return min(full, r) if r is not None else full


def _uncut(spec: Spec) -> Spec:
    """The spec without its own cut (`reserve_min` null: never posted, read by `full_cap_min` only)."""
    return cast(Spec, {**spec, "reserve_min": None})


def clamp(spec: Spec, cap_min: float, floor_min: float, step_floor: float = 0.0) -> Json:
    """The spec with its caps cut to `cap_min` model minutes in all: the fix rounds kept when round 1 still gets
    `floor_min`, else none and round 1 the whole cap. `reserve_min` records the cap. A cut keeps the plan's caps in
    `leaf_caps`, so the task's children start from those, not from its cut ones. v26 (`step_floors`, `step_floor`
    > 0): where the fix rounds would leave round 1 at least `floor_min` but under `step_floor`, round 1 gets the
    floor and only the fix rounds that still fit after it are kept, round 1 taking what is left; round 1 never gets
    less than without the floor, and no funded minute is left idle."""
    c = dict(ST.obj(spec.get("caps")))
    out: Json = {}
    if cap_min < full_cap_min(_uncut(spec)):
        fix_min = float(c.get("fix_minutes") or 0)
        fixes = fix_total(spec) * fix_min
        room = cap_min - precheck_min(spec)  # an outline's pre-check stays reserved
        floor_r1 = min(step_floor, float(c.get("minutes") or 0))
        if floor_min <= room - fixes < floor_r1:  # v26: round 1 raised to its floor, fewer fix rounds
            k = min(fix_total(spec), max(0, math.floor((room - floor_r1) / fix_min))) if fix_min > 0 else 0
            c["minutes"] = math.floor(room - k * fix_min)
            if k < int(c.get("fix_rounds") or 0):
                c["fix_rounds"] = k
        elif room - fixes >= floor_min:
            c["minutes"] = math.floor(room - fixes)
        else:
            c.update(minutes=max(1, math.floor(room)), fix_rounds=0)
        out["leaf_caps"] = spec.get("leaf_caps") or spec["caps"]
    return {**spec, **out, "caps": c, "reserve_min": math.floor(cap_min)}


def fit_rounds(
    fix_rounds: int, base: int | None, minutes: float, fix_minutes: float, reserve_min: object
) -> tuple[int, int | None, bool]:
    """A funded task's round plan (the spec's `reserve_min`): no more fix rounds (the extra ones while the errors fall
    included) than its reserve leaves room for after round 1, and no infrastructure retry of a round (a retry runs
    with its own caps, past the reserve; an `infra` end gets a funded task of its own). Returns (fix rounds, the base
    of the extra ones, infra retry). Unchanged without a reserve."""
    r = _number(reserve_min)
    if r is None:
        return fix_rounds, base, True
    room = r - float(minutes)
    most = max(0, math.floor(room / fix_minutes)) if fix_minutes > 0 else fix_rounds
    if fix_rounds <= most:
        return fix_rounds, base, False
    return most, None if base is None else min(base, most), False


def live_siblings(client: Queue | None, spec: Spec, log: Log, ended: Iterable[str] = ()) -> list[Json] | None:
    """The leaf's queued and leased model tasks other than this one: {"id", "state", "cap_min", "live_min"} (the cap
    from each task's spec; the leaf's own whole cap when it cannot be read; v28 also `live_tokens` and
    `live_model_min`, `live_min` then its tokens in budget-minutes). The lists are read leased, queued, leased
    again, so a sibling that moves between them while they are read (claimed, or its lease given back) is in one of
    them. A sibling whose end the ledger has already (`ended`) is not live. None when the gateway cannot be read: the
    reserve is unknown."""
    pre = leaf_prefix(spec)
    if client is None or pre is None:
        return None
    done = set(ended)
    rows: list[Json] = []
    try:
        for state in ("leased", "queued", "leased"):
            code, body = client.list(state=state)
            if code != 200:
                return None
            rows += [
                t
                for t in tasks_of(body)
                if str(t.get("id") or "").startswith(pre)
                and t.get("id") != spec.get("task")
                and t.get("id") not in done
                and t.get("state", state) == state
                and t.get("role") not in NO_MODEL_ROLES
            ]
    except OSError as e:
        log(f"[{spec.get('task')}] reserve: gateway unreachable ({type(e).__name__})")
        return None
    out: list[Json] = []
    fallback = full_cap_min(_uncut(spec))
    for t in {str(t["id"]): t for t in rows}.values():
        sp: object = t.get("spec")
        if not ST.obj(sp):
            try:
                code, body = client.get(str(t["id"]))
                sp = ST.obj(body).get("task") if code == 200 else None
                sp = ST.obj(sp).get("spec") if sp is not None else None
            except (OSError, AttributeError):
                sp = None
        sd = ST.obj(sp)
        if sd and ST.obj(sd.get("v5")).get("role") in NO_MODEL_ROLES:
            continue
        cap = full_cap_min(cast(T.ModelSpec, sd)) if sd and sd.get("caps") else fallback
        out.append(
            {
                "id": t["id"],
                "state": t.get("state"),
                "cap_min": round(cap, 1),
                "live_min": round(live_min(spec, t), 1),
                **(
                    {"live_tokens": live_tokens(t), "live_model_min": round(live_model_ms(t) / 60000, 1)}
                    if ST.scaffold_of(spec).budget_unit is not None
                    else {}
                ),
            }
        )
    return sorted(out, key=lambda r: str(r["id"]))


def _reserved(live: list[Json]) -> float:
    return round(sum(max(float(r["cap_min"]), float(r["live_min"])) for r in live), 1)


def reserve_view(client: Queue | None, spec: Spec, log: Log, led: Ledger | None = None) -> Json | None:
    """What the leaf's decisions read (spec `reserve`): {"live": live_siblings, "reserved_min": their caps (a running
    task past its cap counts its minutes so far)}; None without a budget or a gateway."""
    if budget_min(spec) is None:
        return None
    ended: set[str] = set()
    if led is not None:
        ended = {str(e["task"]) for e in leaf_events(spec, led, ST.ledger_leaf(spec)) if e.get("task")}
    live = live_siblings(client, spec, log, ended)
    if live is None:
        return None
    return {"live": live, "reserved_min": _reserved(live)}


def without(rv: Json, cancelled: Iterable[str]) -> Json:
    """The reserve view after the decision cancelled some live siblings: a cancelled task holds no cap any more."""
    gone = set(cancelled)
    if not gone or not rv:
        return rv
    live = [r for r in (ST.obj(r) for r in ST.items(rv.get("live"))) if r["id"] not in gone]
    return {**rv, "live": live, "reserved_min": _reserved(live)}


def record_cancelled(spec: Spec, led: Ledger, rv: Json, cancelled: Iterable[str]) -> list[str]:
    """The minutes the cancelled live siblings ran, into the leaf's ledger (as outline runs, outcome `cancelled`), so
    every later decision counts them: a cancelled task records no attempt. v28: their live tokens as `metered_tokens`
    and their model minutes as `model_min` (a sibling the gateway counted no tokens for: its minutes at the anchor)."""
    gone = set(cancelled)
    tokens = ST.scaffold_of(spec).budget_unit is not None
    out: list[str] = []
    for r in (ST.obj(r) for r in ST.items(ST.obj(rv).get("live"))):
        if r["id"] in gone and float(r.get("live_min") or 0) + float(r.get("live_model_min") or 0) > 0:
            spent: Json = {"model_min": float(r["live_min"])}
            if tokens:
                spent = {"model_min": float(r.get("live_model_min") or 0)}
                if int(r.get("live_tokens") or 0) > 0:
                    spent["metered_tokens"] = int(r["live_tokens"])
            led.put_outline_run(
                str(spec["trial"]),
                ST.ledger_leaf(spec),
                str(r["id"]),
                {
                    "task": r["id"],
                    "gen": 0,
                    "trial": spec["trial"],
                    "leaf": spec["leaf"],
                    "outcome": "cancelled",
                    "accepted": False,
                    **spent,
                    "at": E.now(),
                },
            )
            out.append(str(r["id"]))
    return out


def record_precheck(spec: T.ModelRun, led: Ledger, pc: Mapping[str, Any] | None) -> bool:
    """An outline's step pre-check model time into the leaf's ledger (an outline run of its own, `<task>-precheck`).
    v28: its answer's completion tokens as `metered_tokens` (an answer without usage: its seconds at the anchor)."""
    s = float(ST.obj(pc).get("model_s") or 0)
    if s <= 0:
        return False
    u = ST.scaffold_of(spec).budget_unit
    spent: Json = {}
    if u is not None:
        ct = ST.obj(ST.obj(pc).get("usage")).get("completion_tokens")
        ok = isinstance(ct, int) and not isinstance(ct, bool) and ct >= 0
        spent["metered_tokens"] = ct if ok else math.ceil(s * M.per_s(u))
    tid = f"{spec['task']}-precheck"
    led.put_outline_run(
        str(spec["trial"]),
        ST.ledger_leaf(spec),
        tid,
        {
            "task": tid,
            "gen": 0,
            "trial": spec["trial"],
            "leaf": spec["leaf"],
            "outcome": "precheck",
            "accepted": False,
            "model_min": round(s / 60, 1),
            **spent,
            "at": E.now(),
        },
    )
    return True


def stranded(spec: Spec, created: list[Json], rec: list[Json]) -> bool:
    """allot deferred every model task of the decision and nothing of the leaf is live: no later decision would come,
    so the leaf ends (`case_cap`, rule `reserve`)."""
    model = [t for t in created if ST.obj(ST.obj(t.get("spec")).get("v5")).get("role") not in NO_MODEL_ROLES]
    return bool(any(r.get("deferred") for r in rec) and not model and not ST.obj(spec.get("reserve")).get("live"))


def recorded_min(spec: Spec, led: Ledger, leaf: str) -> float:
    """The leaf's model minutes in the ledger, without the in-flight estimate (the live siblings' caps stand in)."""
    return sum(float(e["min"]) for e in leaf_events(spec, led, leaf) if e["kind"] != "inflight")


def free_min(spec: Spec, led: Ledger, leaf: str, extra: float = 0.0) -> float | None:
    """The leaf's budget (plus `extra`: v23's extension) not spent and not reserved by a live sibling; None without a
    reserve view. v28: no more than its time backstop leaves (`time_backstop` x the budget in model minutes, less
    the model minutes spent, in budget-minutes), so a task is not funded past the leaf's time ceiling; it binds only
    where the model's own time has run past `time_backstop` x the budget-minutes spent (a node slower than half the
    anchor)."""
    b, rv = budget_min(spec), spec.get("reserve")
    if b is None or not isinstance(rv, dict):
        return None
    reserved = float(ST.obj(cast(object, rv)).get("reserved_min") or 0)
    free = b + extra - recorded_min(spec, led, leaf) - reserved
    u = ST.scaffold_of(spec).budget_unit
    if u is not None:
        model = sum(float(e.get("model_min") or 0) for e in leaf_events(spec, led, leaf) if e["kind"] != "inflight")
        free = min(free, b + extra - reserved - model / u.time_backstop)
    return free


def reserve_hit(spec: Spec, led: Ledger, leaf: str, extra: float = 0.0) -> Json | None:
    """The free budget (with `extra`, the extension the decision may use) cannot fund one more task of
    `min_task_min` minutes and nothing of the leaf is live: the leaf ends. With a live sibling the decision stands and
    allot defers its tasks."""
    f = free_min(spec, led, leaf, extra)
    rv = ST.obj(spec.get("reserve"))
    if f is None or f >= min_task_min(spec) or rv.get("live"):
        return None
    return {
        "rule": "reserve",
        "used_h": round(recorded_min(spec, led, leaf) / 60, 2),
        "reserved_h": round(float(rv.get("reserved_min") or 0) / 60, 2),
        "free_min": round(f, 1),
        "cap": spec.get("case_cap"),
    }


def untried(spec: Spec, led: Ledger, leaf: str, live: Iterable[str]) -> set[str]:
    """v24 (`sibling_reserve_min`): the newest outline's steps no task has tried and none works on ("<index>", and
    "rest" for its in-place gaps): the siblings a task funded past its round 1 leaves minutes for."""
    ms = led.manifests(str(spec["trial"]), leaf)
    if not ms:
        return set()
    m = ms[-1]
    skel = ST.skel_id(spec, int(m["gen"]))
    busy = list(live)
    out: set[str] = set()
    for r in ST.rows_of(m):
        if r.get("kind") != "lemma" or led.proof(str(r["key"])):
            continue
        hid = ST.hole_task_id(skel, int(r["index"]))
        tried = [a for a in led.attempts(str(r["key"])) if not a.get("free_retry")]
        if not tried and not any(x == hid or x.startswith(hid + "-") for x in busy):
            out.add(str(r["index"]))
    rk = rest_key(dict(m)) if m.get("inplace") else None
    if rk and not led.proof(rk) and not led.attempts(rk) and not any(x.startswith(f"{skel}-rest") for x in busy):
        out.add("rest")
    return out


def _step_of(t: Mapping[str, Any]) -> str | None:
    v5 = ST.obj(ST.obj(t.get("spec")).get("v5"))
    match v5.get("role"):
        case "hole":
            return str(v5.get("index"))
        case "rest":
            return "rest"
        case _:  # dispatch: ok (an outline or assembly is no sibling step)
            return None


def sibling_keep(spec: Spec, t: Mapping[str, Any], waiting: set[str]) -> float:
    """v24: the minutes a step's task leaves for its untried siblings (`sibling_reserve_min` each); 0 for an outline."""
    own = _step_of(t)
    per = ST.scaffold_of(spec).sibling_reserve_min
    if own is None or not per:
        return 0.0
    return float(per * len(waiting - {own}))


def step_floor(t: Mapping[str, Any], tried: bool) -> float:
    """v26 (`step_floors`): the least round 1 a moderate-hard leaf's step task (hole or in-place, not the assembly
    repair) gets when the reserve cuts it: the first step's when no step of the leaf was tried in this trial
    (`tried`), else a later step's; 0 for any other task."""
    sp = cast(T.Spec, ST.obj(t.get("spec")))
    fl = ST.scaffold_of(sp).step_floors
    v5 = ST.obj(sp.get("v5"))
    if fl is None or not ST.moderate_hard(sp) or v5.get("role") not in ("hole", "rest") or v5.get("asm_repair"):
        return 0.0
    return float(fl.later_min if tried else fl.first_min)


def allot(spec: Spec, tasks: list[Json], led: Ledger, leaf: str, log: Log) -> tuple[list[Json], list[Json]]:
    """The decision's new tasks funded in order from the free budget: each model task's caps cut to what is left
    (`clamp`), a task the budget cannot give `min_task_min` minutes left out (deferred); assemblies and tasks already
    live pass as they are. v24 (`sibling_reserve_min`): a step's task gets more than its round 1 only from what is
    left after its untried siblings' reserve (`kept_min`). v26 (`step_floors`): a step task's round 1 at least its
    floor (`step_floor`, `clamp`; `floor` in its record when that raised it). Returns (the tasks to create, the
    record of each)."""
    ext = extension(spec, led, leaf)
    ext_min = float(ext["min"]) if ext else 0.0
    free = free_min(spec, led, leaf, ext_min)
    if free is None:
        return tasks, []
    floor_min = min_task_min(spec)
    live = {str(ST.obj(r).get("id")) for r in ST.items(ST.obj(spec.get("reserve")).get("live"))}
    waiting: set[str] = untried(spec, led, leaf, live) if ST.scaffold_of(spec).sibling_reserve_min else set()
    tried = bool(step_tries(spec, led, leaf)) if ST.scaffold_of(spec).step_floors else False
    out: list[Json] = []
    rec: list[Json] = []
    for t in tasks:
        sp = cast(T.ModelSpec, ST.obj(t.get("spec")))
        if ST.obj(sp.get("v5")).get("role") in NO_MODEL_ROLES or t.get("id") in live:
            out.append(t)
            continue
        on_ext = bool(ext) and task_on_extension(t)
        avail = free if on_ext else free - ext_min  # only the newest outline's open steps draw on the extension
        a = min(full_cap_min(_uncut(sp)), avail)
        keep = sibling_keep(spec, t, waiting)
        if keep:  # v24: past its round 1 only with the untried siblings' minutes kept
            box = min(float(ST.obj(sp.get("caps")).get("minutes") or 0), avail)
            a = min(a, max(box, avail - keep))
        if a < floor_min:
            rec.append({"task": t["id"], "deferred": True})
            continue
        sf = step_floor(t, tried)
        cut = clamp(sp, a, floor_min, sf)
        out.append({**t, "spec": cut})
        rec.append({"task": t["id"], "min": math.floor(a), **({"kept_min": keep} if keep else {})})
        if sf and cut != clamp(sp, a, floor_min):  # v26: the floor raised its round 1
            rec[-1]["floor"] = math.floor(sf)
        tried = tried or bool(sf)  # v26: the batch's first step task is the leaf's first step; the others are later
        waiting.discard(_step_of(t) or "")  # funded now: its minutes are out of `free` already
        if on_ext and ext and a > free - ext_min:  # this task uses minutes past the plan's case cap
            rec[-1]["extension"] = ext["why"]
            RL.write(
                led,
                spec,
                "extension",
                task=str(t["id"]),
                hole=str(ST.obj(sp.get("v5")).get("key") or "") or None,
                inputs={"free_min": round(free, 1), "cap_min": budget_min(spec), **ext},
                outcome={"funded_min": math.floor(a), "past_cap_min": round(a - max(0.0, free - ext_min), 1)},
            )
        free -= math.floor(a)
    if any(r.get("deferred") for r in rec):
        log(
            f"[{spec.get('task')}] reserve: {sum(1 for r in rec if r.get('deferred'))} task(s) wait for the leaf's "
            f"budget ({free:.0f} min free of {budget_min(spec):.0f})"
        )
    return out, rec
