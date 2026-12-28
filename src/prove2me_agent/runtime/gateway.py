# SPDX-License-Identifier: Apache-2.0
"""The AIs@home gateway's task queue for prove2me tasks: the client, the tasks the runtime creates, the slot snapshot.

The queue client is the harness's (`aisathome_harness.queue.QueueClient`), at the address, project and key file of
config part "gateway"; the key goes only into the Authorization header, never across a redirect. On top of it:

- `create` answers a 409 for a task first posted in an older form (before its `model` label, its `budget_tokens`
  label, its `bundle` label, its `selection` label, its spec's `selection_label`) by posting that form, so a task id
  posted again keeps the labels it was created with; a 429 or 5xx to such a form is the answer (the gateway could
  not tell), not the 409;
- `complete` sends a result's `closed_by` beside it (the gateway's typed field): what made the task's work unnecessary;
- `typed_fields` and `task_record` are a task as the runtime creates it (the next tasks of a leaf, a submit task):
  its kind, role, relations and public labels. A model task's kind is its spec's pinned kind (`p2m-v17`, the
  scaffolds' claim kind, or the canary kind `p2m-v18`), so every task of a leaf is claimed as its first task was; a
  submit task's is `p2m-submit`.

The package claims only its own kinds, so the research runtime's fallbacks for gateways from before kinds and typed
fields (kind `other`, `spec.task_fields`) are not here.
"""

from __future__ import annotations

import inspect
import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal, assert_never, cast

from aisathome_harness import queue as HQ
from aisathome_harness import slotgate as SG

from prove2me_agent.runtime import budget_label as BL
from prove2me_agent.runtime import config
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.release import NO_MODEL_ROLES, SUBMIT_KIND, model_kinds, scaffold_kind, scaffold_of

MAX_NEEDS = 64  # the gateway's maxTaskNeeds
HOLE_KEY = re.compile(r"^[0-9a-f]{12,64}$")
ROLE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")  # a role name, as the gateway's public role and `model_slots` keys
USER_AGENT = "prove2me-agent-queue"
STATS_USER_AGENT = "aisathome-prove2me"

# the spec's internal role (v5.role) and the gateway's name for it
SpecRole = Literal["skeleton", "hole", "rest", "asm"]

Json = dict[str, Any]
Log = Callable[[str], None]
safe_text = HQ.safe_text
error_text = HQ.error_text
task_headers = HQ.task_headers


def role_name(role: SpecRole) -> str:
    match role:
        case "skeleton":
            return "outline"
        case "hole":
            return "hole"
        case "rest":
            return "rest"
        case "asm":
            return "assembly"
        case _:
            assert_never(role)


def legacy_forms(task: Json) -> list[Json]:
    """A task as older code posted it, newest form first: without its `model` label, then also without its
    `budget_tokens` label, then also without its trial bundle (label and spec field), then without the `selection`
    label, then also without its spec's `selection_label`. [] for a task with none of them."""
    out: list[Json] = []
    lab: Json = dict(task.get("labels") or {})
    if "model" in lab:
        lab = {k: v for k, v in lab.items() if k != "model"}
        task = {**task, "labels": lab}
        out.append(task)
    if BL.LABEL in lab:
        lab = {k: v for k, v in lab.items() if k != BL.LABEL}
        task = {**task, "labels": lab}
        out.append(task)
    sp: Any = task.get("spec")
    if "bundle" in lab or (isinstance(sp, dict) and "bundle" in sp):
        lab = {k: v for k, v in lab.items() if k != "bundle"}
        if isinstance(sp, dict):
            sp = {k: v for k, v in sp.items() if k != "bundle"}  # pyright: ignore[reportUnknownVariableType] - JSON
        out.append({**task, "labels": lab, "spec": sp})
    if "selection" not in lab:
        return out
    bare: Json = {**task, "labels": {k: v for k, v in lab.items() if k != "selection"}}
    if "spec" in task:
        bare["spec"] = sp
    out.append(bare)
    if isinstance(sp, dict) and "selection_label" in sp:
        out.append({**bare, "spec": {k: v for k, v in sp.items() if k != "selection_label"}})  # pyright: ignore[reportUnknownVariableType] - JSON
    return out


class Queue(HQ.QueueClient):
    """The project's task queue (see the module docstring). Each call returns (status, body); a network failure
    raises OSError."""

    def __init__(self, gateway: str, key_file: Path, project: str, timeout: float = 30) -> None:
        super().__init__(gateway, key_file, project, timeout, user_agent=USER_AGENT)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Queue:
        g = config.gateway(env)
        return cls(g.gateway, g.queue_key_file, g.queue_project)

    def create(self, task: Json) -> HQ.Reply:
        r = super().create(task)
        if r.status == 409:
            for old in legacy_forms(task):
                r2 = super().create(old)
                if r2.status in (200, 201) or r2.status == 429 or r2.status >= 500:
                    return r2  # found, or the gateway cannot answer now: the caller's retry posts the task again
        return r

    def complete(self, task: str, worker: str, lease: str, result: Json) -> HQ.Reply:
        cb = result.get("closed_by")
        if not cb:
            return super().complete(task, worker, lease, result)
        res = {k: v for k, v in result.items() if k != "closed_by"}
        body = {"worker": worker, "lease": lease, "result": res, "closed_by": cb}
        return self.call("POST", self._t(task) + "/complete", body)

    def stats(self) -> Json:
        """The gateway's public /v1/stats."""
        return SG.get_json(self.gateway + "/v1/stats", 15, user_agent=STATS_USER_AGENT)


# ----------------------------------------------------------------------------- the tasks the runtime creates


def bundle_label(bid: object) -> str | None:
    return bid[len("sha256-") :][:12] if isinstance(bid, str) and bid.startswith("sha256-") else None


def labels(spec: T.Spec, gen: int | None = None, hole_index: int | None = None) -> dict[str, str]:
    """A task's public labels (strings; the gateway's checkLabels): trial, leaf id, alias, group, scaffold, lane,
    rubric class and id, the selection (a spec made with `selection_label`), the bundle's 12 hex, the release a spec
    names (`release`: a worker without that release passes the task over from the label, without a claim), the model a
    spec names (`model`: the public list shows no spec), the outline and hole numbers, `repair: assembly` for an
    assembly repair, and under a token scaffold the task's funded cap in completion tokens (`budget_tokens`,
    `budget_label`). The `release` and `model` labels are the spec's own values, so they never disagree with it."""
    lab: dict[str, object] = {
        "trial": spec["trial"],
        "leaf": spec["leaf_id"],
        "alias": spec["leaf"],
        "group": spec["group"],
        "scaffold": spec["scaffold"],
        "lane": spec.get("lane"),
        "rubric_class": spec.get("rubric_class"),
        "rubric": spec.get("rubric"),
        "selection": spec.get("selection") if spec.get("selection_label") else None,
        "bundle": bundle_label(spec.get("bundle")),
        "release": spec.get("release"),
        "model": spec.get("model"),
        BL.LABEL: BL.value(spec),
    }
    if gen is not None:
        lab["outline"] = str(int(gen))
    if hole_index is not None:
        lab["hole"] = str(int(hole_index) + 1)
    v5: Mapping[str, Any] = spec.get("v5") or {}
    if v5.get("asm_repair"):
        lab["repair"] = "assembly"
    return {k: str(v) for k, v in lab.items() if v not in (None, "")}


def gateway_hole_id(key: str) -> str:
    """`h-` + 12 hex of a hole's ledger key."""
    k = (key or "").lower()
    if not HOLE_KEY.match(k):
        raise ValueError(f"hole key {key!r} is not hex")
    return "h-" + k[:12]


def typed_fields(
    spec: T.Spec,
    role: SpecRole,
    *,
    gen: int | None = None,
    parent: str | None = None,
    needs: Iterable[str] = (),
    retry_of: str | None = None,
    replaces: str | None = None,
    hole_key: str | None = None,
    hole_index: int | None = None,
) -> Json:
    """A model task's kind (its spec's pinned kind: a leaf's tasks keep the kind its first task was queued as) and
    typed fields."""
    pins: Mapping[str, Any] = spec.get("pins") or {}
    sc = scaffold_of(spec.get("scaffold"))
    kind = pins.get("kind") if pins else scaffold_kind(sc) if sc is not None else None  # a spec without pins: older
    if kind not in model_kinds():
        raise ValueError(f"the spec's kind {kind!r}; a model task is one of {', '.join(model_kinds())}")
    out: Json = {"kind": kind, "role": role_name(role), "labels": labels(spec, gen, hole_index)}
    for k, v in (("parent", parent), ("retry_of", retry_of), ("replaces", replaces)):
        if v:
            out[k] = v
    uniq = [n for n in dict.fromkeys(needs) if n]
    if len(uniq) > MAX_NEEDS:
        raise ValueError(f"needs: {len(uniq)} tasks, the gateway takes at most {MAX_NEEDS}")
    if uniq:
        out["needs"] = uniq
    if hole_key:
        out["hole_id"] = gateway_hole_id(hole_key)
    return out


def task_record(
    spec: Json, tid: str, title: str, order: int, role: SpecRole, max_tries: int | None = None, **rel: Any
) -> Json:
    """A model task as `create` takes it."""
    tf = typed_fields(cast(T.ModelSpec, spec), role, **rel)
    return {
        "id": tid,
        "kind": tf.pop("kind"),
        "title": title[:200],
        "spec": spec,
        "created_by": f"prove2me-{spec['scaffold']}",
        "order": int(order),
        "max_tries": int(max_tries or spec.get("max_tries") or 2),
        **tf,
    }


def uses_model(t: Mapping[str, Any]) -> bool:
    """Whether a task (a list entry) takes a model slot: not a submit task, not an assembly."""
    return t.get("kind") != SUBMIT_KIND and t.get("role") not in NO_MODEL_ROLES


def default_model(env: Mapping[str, str]) -> str | None:
    """The model a task without a `model` label runs on, for the slot gate's per-model count: P2M_MODEL when it is a
    role name (e.g. `agent`), else None (a model name no role list holds: the gate counts every model slot)."""
    m = env.get("P2M_MODEL", "").strip()
    return m if ROLE_RE.fullmatch(m) else None


def harness_kwargs(fn: Callable[..., object], **kw: Any) -> dict[str, Any]:
    """Of `kw`, the keyword arguments the installed harness's `fn` takes: the per-model ones (`default_model`,
    `model`) only from a harness that has them, so a runner with an older harness runs as before."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    return {k: v for k, v in kw.items() if k in params}


# ----------------------------------------------------------------------------- the slot log


SLOT_STATES = ("queued", "leased")  # the task states a slot snapshot counts, and so the only ones it lists


def slot_snapshot(
    client: HQ.QueueClient | None, stats: Callable[[], Json], clock: Callable[[], float] = time.time
) -> Json:
    """The gateway's /v1/stats `nodes` (online, slots, busy, held, paused) and its `updated`, and with a client this
    project's leased and queued model tasks; {"error"} when the stats cannot be read. Never raises."""
    out: Json = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))}
    try:
        st = stats()
        nodes: Json = (st or {}).get("nodes") or {}
        out["nodes"] = {k: nodes.get(k) for k in ("online", "slots", "busy", "held", "paused") if k in nodes}
        out["stats_updated"] = (st or {}).get("updated")
    except (OSError, ValueError, TypeError, AttributeError) as e:
        out["error"] = f"stats: {type(e).__name__}"
    if client is not None:
        try:
            # only the two states counted below: the unfiltered list is every task the project ever had
            code, body = client.list(state=",".join(SLOT_STATES))
            if code == 200:
                listed: list[Json] = body.get("tasks") or []
                tasks = [t for t in listed if uses_model(t)]  # a gateway that sent more: the counts go by state
                out["project"] = {
                    "leased_model": sum(t.get("state") == "leased" for t in tasks),
                    "queued_model": sum(t.get("state") == "queued" for t in tasks),
                }
        except (OSError, ValueError, TypeError, AttributeError) as e:
            out["project_error"] = type(e).__name__
    return out


SlotWhen = Literal["start", "end"]


def log_slots(raw: Path, when: SlotWhen, client: HQ.QueueClient | None, stats: Callable[[], Json]) -> Json:
    """slot_snapshot as raw/slots.json's `start` or `end` (a resumed task keeps its first start, the later ones go
    to `resumed`)."""
    f = raw / "slots.json"
    try:
        rec: Json = json.loads(f.read_text()) if f.exists() else {}
    except (OSError, ValueError):
        rec = {}
    snap = slot_snapshot(client, stats)
    match when:
        case "start":
            if rec.get("start"):
                rec.setdefault("resumed", []).append(snap)
            else:
                rec["start"] = snap
        case "end":
            rec["end"] = snap
        case _:
            assert_never(when)
    raw.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(rec, indent=1) + "\n")
    return rec
