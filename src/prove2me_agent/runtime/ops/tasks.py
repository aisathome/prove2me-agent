# SPDX-License-Identifier: Apache-2.0
"""The operator's view of the project's tasks on the gateway: read them, cancel them, order them, and submit a failed
submit task's proof once more.

Where the tasks come from (`Source`): the project's own list with the queue key (every field, the spec and the result
included; `get` per task for the full record), or the gateway's public task list without a key (`--public`: labels,
state, outcome and counts, no spec and no result score). A record from the public list is read through `normalized`,
so both give one shape to the filters and the summary.

Cancel and resubmit change the queue: each shows what it would do and does it only with `--yes`.

Resubmit (after a prove2me key expiry, or a submit task that failed for another reason): a failed or cancelled
`p2m-submit` task, or a done one whose outcome was `refused` (our check before the POST) or `error` with prove2me's own
final verdict on record, goes again as `<root>-r<n>`, where the root is the proof's first submit task (the id without
`-r<n>` and `-t1`) and n the first free number from 2: the same spec (the proof by its sha256), title, labels and
parent, `retry_of` the task, `created_by` prove2me-resubmit. The submit worker runs it with every check before the one
POST, as the first time. Every attempt of the proof is read first (the root, its resubmits and their automatic retries
`-t1`), and any one of them refuses the resubmit when it

- is queued or leased (it is the proof's next try; so running the command twice creates nothing the second time);
- reached prove2me (accepted, rejected, pending), or ended otherwise than error or refused;
- may have reached prove2me: a done `error` without a final verdict, or a failed or cancelled one whose evidence in
  the store holds the intent of a POST or a submission id (the intent is synced before every POST);

and so does a record whose spec has no proof (a compacted task), a spec the runners would refuse, or any answer from
the gateway or the store that cannot be read. Then look at the account's submissions instead.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from aisathome_harness import queue as HQ
from aisathome_harness.checkpoint import StoreError

from prove2me_agent.runtime import config, spec
from prove2me_agent.runtime import store as S
from prove2me_agent.runtime.submit import INTENT, ROLE, SUBMIT_KIND, is_submit, retry_id

Json = dict[str, Any]
Out = Callable[[str], None]

RESUBMIT_OUTCOMES = ("error", "refused")  # a done submit task that may go again
NOT_FINAL = (None, "", "PENDING", "ACCEPTED", "SKETCH_ACCEPTED")  # verdicts after which a done `error` stays done
SUBMITTED = ("accepted", "rejected", "pending")  # a submit task that reached prove2me
OPEN_STATES = ("queued", "leased")
SPEC_DROPPED = ("task", "date", "worker", "not_before", "auto_retry", "retry_why")  # a new start, not a retry
ATTEMPT_RE = re.compile(r"(?:-r\d+|-t\d+)+$")  # a proof's later attempts: resubmits and automatic retries
MAX_RESUBMITS = 50  # `<base>-r2` .. `-r51`: far more than any proof has had
REASON_MAX = 200


def obj_of(v: object) -> Json:
    """A JSON value as an object ({} when it is not one)."""
    return cast(Json, v) if isinstance(v, dict) else {}


def objs_of(v: object) -> list[Json]:
    """A JSON value as a list of objects (anything else left out)."""
    return [cast(Json, x) for x in cast(list[object], v) if isinstance(x, dict)] if isinstance(v, list) else []


class OpsError(RuntimeError):
    """A command that cannot go on (a gateway refusal of a read, a malformed answer); nothing was changed."""


class Reader(Protocol):
    """The project's keyed task list (`gateway.Queue` is one)."""

    def list(self, state: str = "", kind: str = "", exported: str = "") -> HQ.Reply: ...

    def get(self, task: str) -> HQ.Reply: ...


class Writer(Reader, Protocol):
    def create(self, task: Json) -> HQ.Reply: ...

    def cancel(self, task: str, reason: str = "") -> HQ.Reply: ...

    def call(self, method: str, path: str = "", body: Json | None = None) -> HQ.Reply: ...


class PublicReader(Protocol):
    """The gateway's public task list (`results.Results` is one): one page per call."""

    def tasks(self, after: str | None) -> Json: ...


# ----------------------------------------------------------------------------- configuration


@dataclass(frozen=True, kw_only=True)
class QueueAddress:
    gateway: str
    project: str
    key_file: Path | None  # None: the public list only


def address(env: Mapping[str, str], keyed: bool = True) -> QueueAddress:
    """The gateway, the project and (keyed) the queue key file: P2M_GATEWAY, P2M_QUEUE_PROJECT, P2M_QUEUE_KEY, the
    variables of config part "gateway" an operator's command needs (the model's are not read). ConfigError names every
    missing one."""
    names = config.VARIABLES["gateway"]
    want = ["gateway", "queue_project", *(["queue_key_file"] if keyed else [])]
    got = {f: env.get(names[f], "").strip() for f in want}
    missing = [names[f] for f in want if not got[f]]
    if missing:
        raise config.ConfigError(f"gateway configuration: not set: {', '.join(missing)}")
    if not got["gateway"].startswith(("https://", "http://")):
        raise config.ConfigError("gateway configuration: P2M_GATEWAY is not a URL")
    key = got.get("queue_key_file")
    return QueueAddress(
        gateway=got["gateway"].rstrip("/"), project=got["queue_project"], key_file=Path(key) if key else None
    )


# ----------------------------------------------------------------------------- reading


def checked(r: HQ.Reply, what: str) -> Json:
    if r.status != 200:
        raise OpsError(f"{what}: HTTP {r.status} {HQ.error_text(r.body)}")
    return r.body


def normalized(t: Mapping[str, Any]) -> Json:
    """A public list record in the keyed list's shape: its outcome and model minutes as a result, its try as tries."""
    if "result" in t or "outcome" not in t:
        return dict(t)
    res = {k: t[k] for k in ("outcome", "model_min", "steps") if t.get(k) is not None}
    return {**t, "result": res or None, "tries": t.get("try") or 0, "public": True}


def public_tasks(src: PublicReader, project: str) -> list[Json]:
    """The project's tasks from the public list, every page (records of other projects are left out)."""
    out: list[Json] = []
    after: str | None = None
    for _ in range(10_000):
        d = src.tasks(after)
        out += [normalized(t) for t in objs_of(d.get("tasks")) if t.get("project") in (None, project)]
        after = d.get("next")
        if not after:
            return out
    raise OpsError("public task list: too many pages")


@dataclass(frozen=True, kw_only=True)
class Filter:
    """Which tasks a command reads: each set field must match (a list: any of its values)."""

    trial: str | None = None  # the task id starts with `<trial>-` (a trial's model and submit tasks alike)
    campaign: str | None = None  # the label `campaign` or `trial`
    states: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    roles: tuple[str, ...] = ()
    lanes: tuple[str, ...] = ()
    scaffolds: tuple[str, ...] = ()
    leaves: tuple[str, ...] = ()  # the label `leaf` (a leaf id) or `alias`

    def match(self, t: Mapping[str, Any]) -> bool:
        lb: Mapping[str, Any] = t.get("labels") or {}
        sp = obj_of(t.get("spec"))
        checks = (
            not self.trial or str(t.get("id") or "").startswith(self.trial + "-"),
            not self.campaign or self.campaign in (lb.get("campaign"), lb.get("trial")),
            not self.states or t.get("state") in self.states,
            not self.kinds or t.get("kind") in self.kinds,
            not self.roles or (t.get("role") or role_of(sp)) in self.roles,
            not self.lanes or (lb.get("lane") or sp.get("lane")) in self.lanes,
            not self.scaffolds or (lb.get("scaffold") or sp.get("scaffold")) in self.scaffolds,
            not self.leaves
            or bool({lb.get("leaf"), lb.get("alias"), sp.get("leaf_id"), sp.get("leaf")} & set(self.leaves)),
        )
        return all(checks)


def role_of(sp: Mapping[str, Any]) -> str | None:
    if is_submit(sp):
        return ROLE
    v5 = obj_of(sp.get("v5"))
    return {"skeleton": "outline", "hole": "hole", "rest": "rest", "asm": "assembly"}.get(str(v5.get("role")))


def keyed_tasks(src: Reader, flt: Filter, full: bool = False) -> list[Json]:
    """The project's tasks that match, from the keyed list (narrowed by state and kind at the gateway); `full`: each
    task's whole record (its spec and result), one GET per task."""
    body = checked(src.list(state=",".join(flt.states), kind=",".join(flt.kinds)), "list")
    ts = [t for t in objs_of(body.get("tasks")) if flt.match(t)]
    if not full:
        return ts
    return [obj_of(checked(src.get(str(t["id"])), f"get {t['id']}").get("task")) for t in ts]


def line(t: Mapping[str, Any]) -> str:
    """One task as `tasks list` prints it: id, state, order, tries, lane and scaffold, outcome or error."""
    r: Mapping[str, Any] = t.get("result") or {}
    lb: Mapping[str, Any] = t.get("labels") or {}
    tries = f"{t.get('tries', 0)}/{t['max_tries']}" if t.get("max_tries") else str(t.get("tries") or t.get("try") or 0)
    where = " ".join(x for x in (lb.get("lane"), lb.get("scaffold")) if x)
    stop = f" (+{t['interruptions']} interruptions)" if t.get("interruptions") else ""
    order = str(t.get("order") or 0) if "order" in t or not t.get("public") else "-"  # the public list has none
    return (
        f"{t['id']:<34} {t.get('state', ''):<9} order {order:>5}  tries {tries}{stop}  "
        f"{where:<20} {r.get('outcome') or t.get('error') or ''}"
    ).rstrip()


def state_counts(ts: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for t in ts:
        s = str(t.get("state"))
        out[s] = out.get(s, 0) + 1
    return dict(sorted(out.items()))


# ----------------------------------------------------------------------------- cancel


def cancel(src: Writer, ids: list[str], reason: str, yes: bool, out: Out, err: Out) -> int:
    """Cancel each open task (queued or leased; a finished one is left as it is). Without `yes`: what it would do."""
    bad = 0
    for tid in ids:
        r = src.get(tid)
        if r.status != 200:
            err(f"{tid}: HTTP {r.status} {HQ.error_text(r.body)}")
            bad += 1
            continue
        state = obj_of(r.body.get("task")).get("state")
        if state not in OPEN_STATES:
            out(f"{tid}: {state}, not open; left as it is")
            continue
        if not yes:
            out(f"{tid}: {state}; would cancel (dry run: --yes cancels)")
            continue
        c = src.cancel(tid, reason[:REASON_MAX])
        ok = c.status == 200
        bad += not ok
        (out if ok else err)(f"{tid}: {'cancelled' if ok else f'HTTP {c.status} {HQ.error_text(c.body)}'}")
    return 1 if bad else 0


# ----------------------------------------------------------------------------- order


def set_order(src: Writer, task: str, order: int, by: str, reason: str | None) -> HQ.Reply:
    """An open task's order (lower first, after the campaign priority)."""
    body: Json = {"order": order, "by": by, **({"reason": reason[:REASON_MAX]} if reason else {})}
    return src.call("POST", "/" + urllib.parse.quote(task, safe="") + "/order", body)


# ----------------------------------------------------------------------------- resubmit


def task_outcome(t: Mapping[str, Any]) -> str | None:
    """A finished task's outcome as its result records it (`result.outcome`, else `result.score.outcome`)."""
    r = obj_of(t.get("result"))
    return r.get("outcome") or obj_of(r.get("score")).get("outcome")


def task_verdict(t: Mapping[str, Any]) -> str | None:
    """prove2me's verdict status as a finished submit task's result records it (`result.score.verdict`)."""
    return obj_of(obj_of(t.get("result")).get("score")).get("verdict")


def why_not(t: Mapping[str, Any]) -> str | None:
    """Why this submit task's record may not go again, or None."""
    tid, state, outcome = t.get("id"), t.get("state"), task_outcome(t)
    if t.get("kind") != SUBMIT_KIND:
        return f"{tid}: kind {t.get('kind')}, not {SUBMIT_KIND}"
    if state not in ("failed", "cancelled", "done"):
        return f"{tid}: {state}; only a failed, cancelled or done (error, refused) submit task goes again"
    if state == "done" and outcome not in RESUBMIT_OUTCOMES:
        return f"{tid}: done, outcome {outcome}; a done submit task goes again only after error or refused"
    if state == "done" and outcome == "error" and task_verdict(t) in NOT_FINAL:
        return (
            f"{tid}: done, outcome error with no final prove2me verdict ({task_verdict(t)}): the POST may have reached "
            "prove2me unanswered; look at the account's submissions, not a resubmit"
        )
    if not obj_of(obj_of(t.get("spec")).get("proof")).get("task"):
        return f"{tid}: its record has no proof in the spec (compacted?); nothing to submit again"
    return None


def resubmit_record(t: Mapping[str, Any], new_id: str) -> Json:
    """The task once more for the submit worker, as `new_id` (see the module docstring)."""
    sp = {k: v for k, v in obj_of(t.get("spec")).items() if k not in SPEC_DROPPED}
    rec: Json = {
        "id": new_id,
        "kind": SUBMIT_KIND,
        "role": ROLE,
        "title": t.get("title"),
        "labels": t.get("labels") or {},
        "parent": t.get("parent"),
        "retry_of": t["id"],
        "spec": sp,
        "created_by": "prove2me-resubmit",
        "order": 0,
        "max_tries": 3,
    }
    return {k: v for k, v in rec.items() if v is not None}


@dataclass(frozen=True, kw_only=True)
class Plan:
    task: str
    new_id: str | None  # None: refused (`why`)
    record: Json | None
    why: str | None


def root_of(tid: str) -> str:
    """The proof's first submit task: the id without its attempts' suffixes (`-r<n>` resubmits, `-t1` retries)."""
    return ATTEMPT_RE.sub("", tid)


class EvidenceReader(Protocol):
    """The store, read only (`store.open_store`'s stores are)."""

    def list(self, prefix: str) -> list[str]: ...

    def get(self, key: str) -> bytes: ...


def posted_maybe(st: EvidenceReader, task: str) -> bool:
    """Whether a submit task's POST reached prove2me or may have, by its evidence in the store (submit.post_made's
    rule): its index lists the intent of a POST, or a submit.json with a submission id. The intent is synced before
    every POST, so a task with neither posted nothing. Raises (StoreError, OSError, ValueError) when it cannot tell."""
    prefix = S.evidence_prefix(task)
    if prefix + "_index.json" not in st.list(prefix):
        return False
    files = obj_of(obj_of(json.loads(st.get(prefix + "_index.json"))).get("files"))
    if INTENT in files:
        return True
    if "submit.json" not in files:
        return False
    rec = obj_of(json.loads(st.get(prefix + "submit.json")))
    return bool(rec.get("submitted")) and bool(obj_of(rec.get("verify_post")).get("submission_id"))


Posted = Callable[[str], bool]


def blocker(a: Mapping[str, Any], posted: Posted) -> str | None:
    """Why this attempt of the proof (the task, an earlier resubmit, an automatic retry) stops a new one, or None: it
    is open, it reached prove2me or may have (a done `error` without prove2me's final verdict, a failed or cancelled
    one whose evidence holds a POST's intent or submission id), or it ended otherwise than error or refused."""
    aid, state, outcome = a.get("id"), a.get("state"), task_outcome(a)
    if state in OPEN_STATES:
        return f"{aid} is {state}; no second attempt beside it"
    if state == "done" and outcome not in RESUBMIT_OUTCOMES:
        return f"{aid} ended {outcome}; nothing to submit again"
    if state == "done" and outcome == "error" and task_verdict(a) in NOT_FINAL:
        return f"{aid} ended error with no final prove2me verdict: the POST may have reached prove2me"
    if state in ("failed", "cancelled") and posted(str(aid)):
        return f"{aid} {state} after its POST was made or begun: the proof may have reached prove2me"
    return None


def plan_resubmit(src: Reader, tid: str, posted: Posted) -> Plan:
    """What `resubmit` does with one task: the record it would create, or why it creates none. Reads only: the task,
    every attempt of its proof on the queue, and (`posted`) the failed or cancelled attempts' evidence. Any of them
    that is open, or reached prove2me or may have, refuses it (`blocker`; the module docstring); so does an answer it
    cannot read."""

    def no(why: str) -> Plan:
        return Plan(task=tid, new_id=None, record=None, why=f"{tid}: {why}")

    def read(aid: str) -> Json | None:
        x = src.get(aid)
        if x.status == 404:
            return None
        if x.status != 200:
            raise OpsError(f"{aid}: HTTP {x.status} {HQ.error_text(x.body)}")
        return obj_of(x.body.get("task"))

    try:
        t = read(tid)
        if t is None:
            return no("no such task")
        why = why_not(t)
        if why:
            return Plan(task=tid, new_id=None, record=None, why=why)
        root = root_of(tid)
        attempts: dict[str, Json] = {tid: t}
        for aid in (root, retry_id(root)):
            a = read(aid)
            if a is not None:
                attempts[aid] = a
        n = 2
        while (a := read(f"{root}-r{n}")) is not None:
            attempts[f"{root}-r{n}"] = a
            rt = read(retry_id(f"{root}-r{n}"))
            if rt is not None:
                attempts[retry_id(f"{root}-r{n}")] = rt
            n += 1
            if n >= 2 + MAX_RESUBMITS:
                return no(f"{MAX_RESUBMITS} resubmits exist already")
        for a in attempts.values():
            b = blocker(a, posted)
            if b:
                return no(b)
    except (OpsError, StoreError, OSError, ValueError, RuntimeError) as e:
        return no(f"not checked ({type(e).__name__}: {str(e)[:200]}); nothing created")
    new_id = f"{root}-r{n}"
    rec = resubmit_record(t, new_id)
    try:
        spec.check(rec["spec"])
    except spec.SpecError as e:
        return no(f"the new task's spec breaks the contract ({str(e)[:300]})")
    return Plan(task=tid, new_id=new_id, record=rec, why=None)


def resubmit(src: Reader, create: Writer, ids: list[str], posted: Posted, yes: bool, out: Out, err: Out) -> int:
    """Each task once more (plan_resubmit); without `yes`, what it would create. Exit 1 when any was refused."""
    bad = 0
    for tid in ids:
        p = plan_resubmit(src, tid, posted)
        if p.record is None:
            err(str(p.why))
            bad += 1
            continue
        if not yes:
            out(f"{tid} -> {p.new_id} (dry run: --yes creates it)")
            continue
        r = create.create(p.record)
        ok = r.status in (200, 201)
        bad += not ok
        (out if ok else err)(f"{tid} -> {p.new_id}: HTTP {r.status}{'' if ok else ' ' + HQ.error_text(r.body)}")
    return 1 if bad else 0


def failed_submits(src: Reader, since: str) -> list[str]:
    """The failed submit tasks created on or after `since` (a date) that no later resubmit replaces: the ones a key
    expiry left behind, for `resubmit --failed-since`."""
    body = checked(src.list(state="failed", kind=SUBMIT_KIND), "list")
    ts = [t for t in objs_of(body.get("tasks")) if str(t.get("created_at") or "")[:10] >= since[:10]]
    newest: dict[str, str] = {}  # one per proof: its newest failed attempt (plan_resubmit reads the others)
    for tid in sorted((str(t["id"]) for t in ts), key=_attempt_order):
        newest[root_of(tid)] = tid
    return sorted(newest.values())


def _attempt_order(tid: str) -> tuple[str, int, int]:
    m = re.search(r"-r(\d+)", tid[len(root_of(tid)) :])
    return root_of(tid), int(m.group(1)) if m else 0, tid.endswith("-t1")
