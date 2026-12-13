# SPDX-License-Identifier: Apache-2.0
"""The AIs@home gateway's task queue for prove2me tasks: the client, the tasks the runtime creates, the slot snapshot.

The queue client is the harness's (`aisathome_harness.queue.QueueClient`), at the address, project and key file of
config part "gateway"; the key goes only into the Authorization header, never across a redirect. On top of it:

- `create` answers a 409 for a task first posted in an older form (before its `bundle` label, its `selection` label,
  its spec's `selection_label`) by posting that form, so a task id posted again keeps the labels it was created with;
- `complete` sends a result's `closed_by` beside it (the gateway's typed field): what made the task's work unnecessary;
- `typed_fields` and `task_record` are a task as the runtime creates it (the next tasks of a leaf, a submit task):
  its kind, role, relations and public labels. The scaffold's claim kind is `p2m-v17`; a submit task's `p2m-submit`.

The package claims only its own kinds, so the research runtime's fallbacks for gateways from before kinds and typed
fields (kind `other`, `spec.task_fields`) are not here.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal, assert_never

from aisathome_harness import queue as HQ
from aisathome_harness import slotgate as SG

from prove2me_agent.runtime import config

MODEL_KIND = "p2m-v17"  # scaffold v22's claim kind (data/scaffolds/v22.json `claim_kind`)
SUBMIT_KIND = "p2m-submit"
NO_MODEL_ROLES = ("assembly",)  # the gateway roles whose task runs no model (RELEASE.json eligibility)
MAX_NEEDS = 64  # the gateway's maxTaskNeeds
CLOSED_BY_RE = re.compile(r"^[\w][\w.:'!?/₀-₉-]{0,199}$")  # the gateway's taskClosedByRe
HOLE_KEY = re.compile(r"^[0-9a-f]{12,64}$")
USER_AGENT = "prove2me-agent-queue"
STATS_USER_AGENT = "aisathome-prove2me"

# the spec's internal role (v5.role) and the gateway's name for it
SpecRole = Literal["skeleton", "hole", "rest", "asm"]

Json = dict[str, Any]
Log = Callable[[str], None]
safe_text = HQ.safe_text
error_text = HQ.error_text
task_headers = HQ.task_headers


def _print(msg: str) -> None:
    print(msg, flush=True)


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
    """A task as older code posted it, newest form first: without its trial bundle (label and spec field), then
    without the `selection` label, then also without its spec's `selection_label`. [] for a task with neither."""
    out: list[Json] = []
    lab: Json = dict(task.get("labels") or {})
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
                if r2.status in (200, 201):
                    return r2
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


def create_tasks(client: HQ.QueueClient, tasks: Iterable[Json], log: Log = _print) -> list[str]:
    """Create tasks with fixed ids (an existing one answers 200 and stays as it is); the ids made or found."""
    made: list[str] = []
    for t in tasks:
        try:
            code, body = client.create(t)
        except OSError as e:
            log(f"[{t['id']}] create: gateway unreachable ({type(e).__name__}); it is created by a later task's end")
            continue
        if code in (200, 201):
            made.append(t["id"])
            log(f"[{t['id']}] {'created' if code == 201 else 'exists'}")
        else:
            log(f"[{t['id']}] create: HTTP {code} {error_text(body)}")
    return made


# ----------------------------------------------------------------------------- the tasks the runtime creates


def bundle_label(bid: object) -> str | None:
    return bid[len("sha256-") :][:12] if isinstance(bid, str) and bid.startswith("sha256-") else None


def labels(spec: Mapping[str, Any], gen: int | None = None, hole_index: int | None = None) -> dict[str, str]:
    """A task's public labels (strings; the gateway's checkLabels): trial, leaf id, alias, group, scaffold, lane,
    rubric class and id, the selection (a spec made with `selection_label`), the bundle's 12 hex, the outline and hole
    numbers, `repair: assembly` for an assembly repair."""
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
    }
    if gen is not None:
        lab["outline"] = str(int(gen))
    if hole_index is not None:
        lab["hole"] = str(int(hole_index) + 1)
    v5: Mapping[str, Any] = spec.get("v5") or {}
    if v5.get("asm_repair"):
        lab["repair"] = "assembly"
    return {k: str(v) for k, v in lab.items() if v not in (None, "")}


def hole_id(key: str) -> str:
    """`h-` + 12 hex of a hole's ledger key."""
    k = (key or "").lower()
    if not HOLE_KEY.match(k):
        raise ValueError(f"hole key {key!r} is not hex")
    return "h-" + k[:12]


def typed_fields(
    spec: Mapping[str, Any],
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
    """A model task's kind and typed fields."""
    out: Json = {"kind": MODEL_KIND, "role": role_name(role), "labels": labels(spec, gen, hole_index)}
    for k, v in (("parent", parent), ("retry_of", retry_of), ("replaces", replaces)):
        if v:
            out[k] = v
    uniq = [n for n in dict.fromkeys(needs) if n]
    if len(uniq) > MAX_NEEDS:
        raise ValueError(f"needs: {len(uniq)} tasks, the gateway takes at most {MAX_NEEDS}")
    if uniq:
        out["needs"] = uniq
    if hole_key:
        out["hole_id"] = hole_id(hole_key)
    return out


def task_record(
    spec: Json, tid: str, title: str, order: int, role: SpecRole, max_tries: int | None = None, **rel: Any
) -> Json:
    """A model task as `create` takes it."""
    tf = typed_fields(spec, role, **rel)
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


def closed_by_text(s: str) -> str:
    """The gateway's closed_by shape (a task id or reuse:<by>, no spaces, at most 200)."""
    t = re.sub(r"[^\w.:'!?/₀-₉-]", "_", s.strip())[:200]
    return t if CLOSED_BY_RE.match(t) else "reuse:" + re.sub(r"[^\w.:-]", "_", t)[:190]


def uses_model(t: Mapping[str, Any]) -> bool:
    """Whether a task (a list entry) takes a model slot: not a submit task, not an assembly."""
    return t.get("kind") != SUBMIT_KIND and t.get("role") not in NO_MODEL_ROLES


# ----------------------------------------------------------------------------- the slot log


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
            code, body = client.list()
            if code == 200:
                listed: list[Json] = body.get("tasks") or []
                tasks = [t for t in listed if uses_model(t)]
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
