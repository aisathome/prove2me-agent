# SPDX-License-Identifier: Apache-2.0
"""A submission's result on the gateway (the project's external results), and the reconcile that posts what is missing.

After prove2me's verdict on a submission (or after its wait, still pending), the submit task posts its result:
source `prove2me`, the prove2me submission id as `external_id` (the gateway keys a result by the two and never shows
the id), the leaf as `item`, the proof task as `task`, the trial as `campaign` (ids t<N> and t<N>p, N >= 4), the
state (accepted, rejected, error, pending) and prove2me's verdict text, the labels (alias, trial, kind proof or reuse,
what a reuse reused). A POST is retried after a network error, 429 or 5xx (POST_WAIT_S), and its outcome goes into
the submission folder (`result-post.json`, synced with it), so a post that never landed is seen.

The idle submit worker runs `reconcile` at most hourly: the last week's ended submit tasks against the gateway's
results, posting a missing result, updating a pending one prove2me has since decided, relinking one whose task or
campaign is not the record's. Idempotent; never prints a key or an external id.

The leaf: the research runtime read it from the leaf registry of its release, else from the folder's leaf.json; the
package has no registry, so the submit task's own leaf id and alias stand in for it, checked against the theorem id
(`Leaf`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, assert_never, cast

from prove2me_agent.runtime import config

SOURCE = "prove2me"
SITE = "https://prove2.me"
USER_AGENT = "prove2me-agent-results"
CAMPAIGN_RE = re.compile(r"^t(?P<n>[0-9]+)(?P<probe>p?)$")
FIRST_CAMPAIGN = 4
TASK_SHAPE = re.compile(
    r"^t[0-9]+p?-(?:p2m-[0-9a-f]{6,8}|[A-Z][0-9]+)(?:-s[0-9]+)?(?:-(?:h[0-9]+|rest|asm))?(?:-a[0-9]+)?$"
)
TRIAL_OF = re.compile(r"^(?P<trial>t[0-9]+p?)-")
PROBE_DIR = re.compile(r"^t[0-9]+p-(?P<alias>[A-Z][0-9]+)$")
OLD_DIR = re.compile(r"^t[0-9]+-(?P<alias>[A-Z][0-9]+)(?:-|$)")
ALIAS_RE = re.compile(r"^[A-Z][A-Za-z0-9]{0,7}$")
LEAF_ID_RE = re.compile(r"^p2m-[0-9a-f]{6}(?:[0-9a-f]{2})?$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$")
MARKER = "result-post.json"
POST_WAIT_S = (5.0, 30.0, 120.0)
RECENT_DAYS = 7
ENDED = ("done", "failed", "cancelled")
SUBMITTED_OUTCOMES = ("accepted", "rejected", "pending")
LINK_FIELDS = ("task", "campaign")

State = Literal["accepted", "rejected", "error", "pending"]
Action = Literal["post", "update", "relink", "ok", "differs"]
Json = dict[str, Any]
Log = Callable[[str], None]


def _log(msg: str) -> None:
    print(f"campaign: {msg}", flush=True)


def now_z(now: dt.datetime | None = None) -> str:
    return (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_z(ts: str | None) -> str | None:
    """Any RFC 3339 time as whole seconds in UTC, Z."""
    if not ts:
        return None
    t = dt.datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", ts.replace("Z", "+00:00")))
    return now_z(t if t.tzinfo else t.replace(tzinfo=dt.UTC))


def cut(s: str, n: int) -> str:
    b = s.encode()
    return s if len(b) <= n else b[:n].decode(errors="ignore").rstrip()


def err_of(body: object) -> str:
    return str(body.get("error") or body)[:300] if isinstance(body, dict) else str(body)[:300]  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType] - JSON


# ----------------------------------------------------------------------------- the gateway's results


class Results:
    """The project's results on the gateway (campaigns_http.go). Each call returns (status, body); a network
    failure raises OSError. The key goes in the Authorization header only, never on a redirect."""

    def __init__(self, gateway: str, key_file: Path, project: str, timeout: float = 20) -> None:
        self.gateway, self.project, self.timeout = gateway.rstrip("/"), project, timeout
        self.key_file = Path(key_file).expanduser()
        self._key: str | None = None
        from prove2me_agent.common.prove2me import _NoRedirect  # pyright: ignore[reportPrivateUsage] - one handler

        self._open = urllib.request.build_opener(_NoRedirect()).open

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Results:
        g = config.gateway(env)
        return cls(g.gateway, g.queue_key_file, g.queue_project)

    def _auth(self) -> str:
        if self._key is None:
            self._key = self.key_file.read_text().strip()
        return self._key

    def call(self, method: str, path: str, body: Json | None = None, auth: bool = True) -> tuple[int, Json]:
        url = f"{self.gateway}/v1/projects/{urllib.parse.quote(self.project, safe='')}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            url, data=data, method=method, headers={"Content-Type": "application/json", "User-Agent": USER_AGENT}
        )
        if auth:
            req.add_unredirected_header("Authorization", "Bearer " + self._auth())
        try:
            with self._open(req, timeout=self.timeout) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def post_result(self, body: Json) -> tuple[int, Json]:
        return self.call("POST", "/results", body)

    def results(self, after: str | None) -> tuple[int, Json]:
        q: Json = {"limit": 500, **({"after": after} if after else {})}
        return self.call("GET", "/results?" + urllib.parse.urlencode(q), auth=False)

    def tasks(self, after: str | None) -> Json:
        """One page of the gateway's public task list of the project."""
        q: Json = {"project": self.project, "limit": 500, **({"after": after} if after else {})}
        req = urllib.request.Request(
            f"{self.gateway}/v1/tasks?{urllib.parse.urlencode(q)}", headers={"User-Agent": USER_AGENT}
        )
        with self._open(req, timeout=30) as r:
            return json.load(r)


def fetch_results(gw: Results) -> list[Json]:
    """The project's results, every page."""
    out: list[Json] = []
    after: str | None = None
    while True:
        code, d = gw.results(after)
        if code != 200:
            raise RuntimeError(f"GET results: HTTP {code} {err_of(d)}")
        out += d.get("results") or []
        after = d.get("next")
        if not after:
            return out


def fetch_tasks(gw: Results) -> list[Json]:
    """The project's tasks from the public list, every page."""
    out: list[Json] = []
    after: str | None = None
    while True:
        d = gw.tasks(after)
        out += d.get("tasks") or []
        after = d.get("next")
        if not after:
            return out


# ----------------------------------------------------------------------------- a submission's result


def state_of(status: str | None) -> State:
    s = (status or "PENDING").upper()
    if s == "ACCEPTED":
        return "accepted"
    if s == "PENDING":
        return "pending"
    if s in ("ERROR", "INTERNAL_ERROR", "TIMEOUT"):
        return "error"
    return "rejected"  # REJECTED, SKETCH_ACCEPTED (not a proof), anything else


def external_id(s: Mapping[str, Any]) -> str | None:
    vp: Mapping[str, Any] = s.get("verify_post") or {}
    v: Mapping[str, Any] = s.get("verdict") or {}
    return vp.get("submission_id") or v.get("id")


def is_campaign(cid: str) -> bool:
    m = CAMPAIGN_RE.match(cid or "")
    return bool(m) and int(m["n"]) >= FIRST_CAMPAIGN


def trial_of(d: Path, leaf: Mapping[str, Any]) -> str | None:
    for name in (d.name, d.parent.name):
        m = TRIAL_OF.match(name)
        if m:
            return m["trial"]
    return leaf.get("trial") or None


def _hex(theorem_id: str) -> str:
    t = (theorem_id or "").strip().lower()
    if not UUID_RE.match(t):
        raise ValueError(f"theorem_id {theorem_id!r} is not a UUID")
    return t.replace("-", "")


@dataclass(frozen=True)
class Leaf:
    """The leaf a submission is of, as its submit task names it."""

    id: str
    alias: str | None


def leaf_entry(s: Mapping[str, Any], lf: Mapping[str, Any], leaf: Leaf | None) -> Json:
    """The submission's leaf: the submit task's when its id is the theorem's, else the folder's leaf.json when its leaf
    id is the theorem's (a leaf id is `p2m-` and the theorem id's first 6 or 8 hex). ValueError otherwise."""
    h = _hex(str(s["theorem_id"]))
    if leaf is not None and LEAF_ID_RE.match(leaf.id) and h.startswith(leaf.id[len("p2m-") :]):
        aliases = [leaf.alias] if leaf.alias and ALIAS_RE.match(leaf.alias) else []
        return {"id": leaf.id, "theorem_id": s["theorem_id"], "aliases": aliases}
    lid, tid, alias = str(lf.get("leaf_id") or ""), str(lf.get("theorem_id") or ""), str(lf.get("leaf") or "")
    if LEAF_ID_RE.match(lid) and tid and _hex(tid) == h and h.startswith(lid[len("p2m-") :]):
        return {"id": lid, "theorem_id": s["theorem_id"], "aliases": [alias] if ALIAS_RE.match(alias) else []}
    raise ValueError(f"{s.get('theorem_name')}: the submit task and leaf.json name no leaf id of this theorem")


def alias_of(d: Path, leaf: Mapping[str, Any], x: Mapping[str, Any]) -> str | None:
    for name in (d.name, d.parent.name):
        m = PROBE_DIR.match(name) or OLD_DIR.match(name)
        if m:
            return m["alias"]
    if ALIAS_RE.match(str(leaf.get("id") or "")):
        return str(leaf["id"])
    return (x.get("aliases") or [None])[-1]


class ReuseError(ValueError):
    """A reuse record that breaks the page's rule."""


def reuse_rule(d: Path, s: Mapping[str, Any]) -> Json | None:
    """The proved prove2me theorem a submission reuses, else None (our own proof): "same" (the index found the
    theorem with the leaf's statement, the solution imports only it, the proof is one application of it) or "part"
    (the solution imports exactly one Proved theorem and the proof is one `exact` of it applied, with at most
    projections after). Raises ReuseError on a record that breaks the rule."""
    imports: list[Json] = list(s.get("imports") or [])
    used = [i["name"] for i in imports if i.get("ok") and i.get("status") == "Proved"]
    if not used:
        return None
    gate_f = d / "formalpedia.json"
    gate: Json = (json.loads(gate_f.read_text()).get("gate") or {}) if gate_f.exists() else {}
    same = set(gate.get("exact") or []) | set(gate.get("same_statement") or [])
    if len(used) != 1 or len(imports) != 1:
        if any(n in same for n in used):
            raise ReuseError(f"{d.name}: a reuse imports exactly the theorem with the leaf's statement, not {used}")
        return None
    name = str(used[0])
    short = name.rsplit(".", 1)[-1]
    proof = (d / "solution.lean").read_text().split(":=", 1)[1].strip()
    relation: Literal["same", "part"]
    if name in same:
        body = proof.split()
        if not body or body[0] != short:
            raise ReuseError(f"{d.name}: the proof is not one application of {name}")
        relation = "same"
    elif re.fullmatch(rf"by\s+exact\s+\(?{re.escape(short)}(\s+[A-Za-z_][A-Za-z0-9_']*)*\)?(\.[0-9]+)*", proof):
        relation = "part"
    else:
        return None
    imps: list[Json] = json.loads((d / "formalpedia-leaf.json").read_text())["imports"]
    i = next(i for i in imps if i["name"] == name)
    return {
        "theorem": name,
        "url": f"{SITE}/theorems/{i['theorem_id']}",
        "author": str(i["author"]).lstrip("@"),
        "relation": relation,
    }


def reuse_of(d: Path, s: Mapping[str, Any], log: Log = _log) -> Json | None:
    """reuse_rule, or {} when it cannot be read (the kind is a label; the result goes without it)."""
    try:
        return reuse_rule(d, s)
    except Exception as e:  # noqa: BLE001 - any record that cannot be read: the result goes without the kind
        log(f"{d.name}: reuse not read ({type(e).__name__}: {e})")
        return {}


def result_body(
    d: Path, s: Mapping[str, Any], leaf: Leaf | None, task: str | None = None, log: Log = _log
) -> Json | None:
    """The result of a submission folder's submit.json, None when nothing was submitted. `task`: the gateway task that
    holds the proof, else the folder's name when it is a task's."""
    ext = external_id(s)
    if not s.get("submitted") or not ext:
        return None
    lf: Json = json.loads((d / "leaf.json").read_text()) if (d / "leaf.json").exists() else {}
    x = leaf_entry(s, lf, leaf)
    v: Json = s.get("verdict") or {}
    state = state_of(v.get("status"))
    trial = trial_of(d, lf)
    alias = alias_of(d, lf, x)
    reuse = reuse_of(d, s, log)
    labels: dict[str, str] = {} if reuse == {} else {"kind": "reuse" if reuse else "proof"}
    if alias:
        labels["alias"] = alias
    if trial:
        labels["trial"] = trial
    if reuse:
        labels["reuses"] = cut(reuse["theorem"], 200)
        if reuse.get("relation"):
            labels["relation"] = reuse["relation"]
    status = str(v.get("status") or "PENDING")
    msg = str(v.get("error_message") or "").strip()
    out: Json = {
        "source": SOURCE,
        "external_id": ext,
        "item": x["id"],
        "url": f"{SITE}/theorems/{x['theorem_id']}",
        "state": state,
        "verdict": cut(f"{status}: {msg}" if msg else status, 1000),
        "labels": labels,
        "submitted_at": to_z(s["at"]),
    }
    if reuse:
        fields = (
            ("name", cut(reuse["theorem"], 200)),
            ("url", reuse.get("url")),
            ("author", reuse.get("author")),
            ("relation", reuse.get("relation")),
        )
        out["reuse"] = {k: val for k, val in fields if val}
    if trial and is_campaign(trial):
        out["campaign"] = trial
    task = task or next((n for n in (d.name, d.parent.name) if TASK_SHAPE.match(n)), None)
    if task:
        out["task"] = task
    if state != "pending" and v.get("updated_at"):
        out["verdict_at"] = max(to_z(v["updated_at"]) or "", out["submitted_at"] or "")
    return out


def post_result(gw: Results, body: Json, log: Log = _log) -> tuple[int, Json]:
    code, r = gw.post_result(body)
    if code == 400 and "reuse" in body and "reuse" in err_of(r):  # a gateway that refuses the reuse field
        body = {k: v for k, v in body.items() if k != "reuse"}
        log(f"POST result {body.get('item')}: reuse refused ({err_of(r)[:200]}); posted without it")
        code, r = gw.post_result(body)
    if code == 400 and "verdict" in err_of(r) and ":" in body["verdict"]:  # prove2me's message refused as public text
        code, r = gw.post_result({**body, "verdict": body["verdict"].split(":", 1)[0]})
    return code, r


def transient_post(code: int | None) -> bool:
    return code is None or code == 429 or code >= 500


def post_with_retry(
    gw: Results, body: Json, sleep: Callable[[float], None] = time.sleep, log: Log = _log
) -> tuple[int | None, Json, int, str | None]:
    """post_result, again after each of POST_WAIT_S while the gateway is unreachable or answers 429/5xx. (HTTP status
    or None, body, tries, the last network error)."""
    code: int | None = None
    r: Json = {}
    err: str | None = None
    n = 0
    for wait in (*POST_WAIT_S, None):
        n += 1
        try:
            code, r = post_result(gw, body, log)
            err = None
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            code, r, err = None, {}, f"{type(e).__name__}: {str(e)[:200]}"
        if not transient_post(code) or wait is None:
            break
        log(f"POST result {body.get('item')}: {err or f'HTTP {code}'}; again in {wait:g} s")
        sleep(wait)
    return code, r, n, err


def write_marker(d: Path, info: Json, log: Log = _log) -> None:
    try:
        (d / MARKER).write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    except OSError as e:
        log(f"{MARKER} not written: {type(e).__name__}")


def read_marker(d: Path) -> Json | None:
    try:
        m = json.loads((d / MARKER).read_text())
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) else None  # pyright: ignore[reportUnknownVariableType] - JSON


def after_submit(
    d: Path,
    out: Mapping[str, Any],
    gw: Results,
    leaf: Leaf | None,
    task: str | None = None,
    mark: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    log: Log = _log,
) -> bool:
    """The submission's result to the gateway, retried; with `mark` its outcome in `d`/result-post.json.
    Never raises."""
    info: Json = {"at": now_z(), "posted": False}
    try:
        ok = _after_submit(d, out, gw, leaf, task, info, sleep, log)
    except Exception as e:  # noqa: BLE001 - logged; the submission stands either way
        log(f"after submit: {type(e).__name__}: {e} (the trial goes on)")
        ok = False
    if not ok and "error" not in info:
        info["error"] = "not posted"
    if mark and out.get("submitted"):
        write_marker(d, info, log)
    return ok


def _after_submit(
    d: Path,
    out: Mapping[str, Any],
    gw: Results,
    leaf: Leaf | None,
    task: str | None,
    info: Json,
    sleep: Callable[[float], None],
    log: Log,
) -> bool:
    try:
        body = result_body(d, out, leaf, task, log)
    except Exception as e:
        info["error"] = f"no result body: {type(e).__name__}: {str(e)[:300]}"
        raise
    if body is None:
        info["error"] = "nothing submitted"
        return False
    info.update(item=body["item"], campaign=body.get("campaign"), state=body["state"])
    try:
        code, r, n, err = post_with_retry(gw, body, sleep, log)
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        raise
    info.update(http=code, tries=n)
    if code not in (200, 201):
        info["error"] = err or f"HTTP {code} {err_of(r)[:300]}"
        log(f"POST result {body['item']}: {info['error']} after {n} tries (the submission stands)")
        return False
    res: Json = r.get("result") or {}
    info.update(posted=True, result=res.get("id"))
    log(f"result {res.get('id') or body['item']}: {body['state']} ({'new' if code == 201 else 'known'})")
    return True


# ----------------------------------------------------------------------------- reconcile


def result_id(source: str, ext: str) -> str:
    """The gateway's public id of a result: no external id needs to be shown."""
    return "r-" + hashlib.sha256(f"{source}\x00{ext}".encode()).hexdigest()[:16]


def is_submit_task(t: Mapping[str, Any]) -> bool:
    return t.get("kind") == "p2m-submit" or t.get("role") == "submit"


def submit_tasks(tasks: list[Json], since: str) -> list[Json]:
    """The ended submit tasks created on or after `since` (a date)."""
    out = [
        t
        for t in tasks
        if is_submit_task(t) and t.get("state") in ENDED and str(t.get("created_at") or "")[:10] >= since[:10]
    ]
    return sorted(out, key=lambda t: str(t.get("created_at") or ""))


def plan_update(body: Mapping[str, Any], old: Mapping[str, Any] | None) -> tuple[Action, str | None]:
    """What to do with a record against the gateway's result: post, update a pending one, relink, ok, or report a
    final verdict that differs (never changed)."""
    if old is None:
        return "post", "not on the gateway"
    if old.get("state") == "pending" and body["state"] != "pending":
        return "update", f"pending -> {body['state']}"
    if old.get("state") != "pending" and body["state"] != "pending" and old.get("state") != body["state"]:
        return "differs", f"gateway {old.get('state')}, record {body['state']}"
    fix = [k for k in LINK_FIELDS if body.get(k) and old.get(k) != body.get(k)]
    if fix:
        return "relink", ", ".join(f"{k} {old.get(k) or '-'} -> {body[k]}" for k in fix)
    return "ok", None


def update_body(body: Json, old: Mapping[str, Any] | None, action: Action) -> Json:
    """The POST for an action: the record's body ("post"); with the gateway's labels kept ("update"); the gateway's own
    result with only the record's task and campaign ("relink")."""
    match action:
        case "post":
            return body
        case "update":
            if not old:
                return body
            return {**body, "labels": {**(body.get("labels") or {}), **(old.get("labels") or {})}}
        case "relink" | "ok" | "differs":  # reconcile sends only the first three; the rest as research's
            if not old:
                return body
            out: Json = {
                "source": body["source"],
                "external_id": body["external_id"],
                "state": old["state"],
                "verdict": old.get("verdict") or body["verdict"],
                "labels": old.get("labels") or {},
                "submitted_at": to_z(old.get("submitted_at")) or body["submitted_at"],
            }
            for k in ("item", "url"):
                if old.get(k) or body.get(k):
                    out[k] = old.get(k) or body[k]
            if old.get("verdict_at") and old["state"] != "pending":
                out["verdict_at"] = to_z(old["verdict_at"])
            for k in LINK_FIELDS:
                if body.get(k) or old.get(k):
                    out[k] = body.get(k) or old[k]
            return out
        case _:
            assert_never(action)


def on_gateway(t: Mapping[str, Any], results: Mapping[str, Json]) -> bool:
    """A result for this submit task's leaf and proof task (or the task itself) is on the gateway."""
    lab: Mapping[str, Any] = t.get("labels") or {}
    leaf = lab.get("leaf")
    refs = {t["id"], t.get("parent")} - {None}
    return any(r.get("item") == leaf and r.get("task") in refs for r in results.values())


def recent(days: int = RECENT_DAYS, now: dt.datetime | None = None) -> str:
    return ((now or dt.datetime.now(dt.UTC)) - dt.timedelta(days=days)).strftime("%Y-%m-%d")


@dataclass(frozen=True, kw_only=True)
class Evidence:
    """What reconcile reads of one submit task: its evidence folder (None: not in the store), its submit.json (None:
    none there), the leaf its labels name and the proof task it belongs to."""

    d: Path | None
    record: Json | None
    leaf: Leaf | None
    parent: str | None

    def body(self, record: Json, log: Log) -> Json | None:
        """The gateway's result body for `record` (this task's submit.json, or it with a verdict read since)."""
        return result_body(self.d, record, self.leaf, task=self.parent, log=log) if self.d else None


def read_evidence(t: Mapping[str, Any], fetch: Callable[[str], Path | None]) -> Evidence:
    """The submit task's evidence, fetched."""
    lb: Json = t.get("labels") or {}
    d = fetch(t["id"])
    s = json.loads((d / "submit.json").read_text()) if d and (d / "submit.json").exists() else None
    leaf = Leaf(str(lb["leaf"]), None) if lb.get("leaf") else None
    return Evidence(d=d, record=s, leaf=leaf, parent=t.get("parent") or None)


def without_record(t: Mapping[str, Any], ev: Evidence, have: Mapping[str, Json], row: Json) -> int:
    """The row of a task with no submission to post (no evidence, no submit.json, nothing submitted). 1 when that
    is wrong: the queue says the task submitted, and the gateway has no result for it."""
    row["action"] = "no evidence" if ev.d is None else "not submitted"
    if ev.d is not None and ev.record is None:
        row["why"] = "no submit.json"
    if t.get("outcome") not in SUBMITTED_OUTCOMES:
        return 0
    if on_gateway(t, have):
        row["why"] = "; ".join(x for x in (row["why"], "its result is on the gateway") if x)
        return 0
    why = f"the queue says {t['outcome']}, and no result is on the gateway"
    row["why"] = "; ".join(x for x in (row["why"], why) if x)
    return 1


def verdict_now(
    body: Json,
    old: Mapping[str, Any] | None,
    verdict: Callable[[str], Json] | None,
    rebuilt: Callable[[Json], Json | None],
) -> tuple[Json, str | None]:
    """A pending record whose result is not final on the gateway either: prove2me is asked for the verdict now
    (`verdict`; None: not asked), and a final one gives the body again (`rebuilt(verdict)`). (the body to go on
    with, why the verdict could not be read or None)."""
    if not (body["state"] == "pending" and (old is None or old.get("state") == "pending") and verdict is not None):
        return body, None
    try:
        v = verdict(body["external_id"])
        if v and str(v.get("status")).upper() != "PENDING":
            body = rebuilt(v) or body
    except Exception as e:  # noqa: BLE001 - the pending result is still posted; the run counts it
        return body, f"verdict not read ({type(e).__name__}: {str(e)[:100]})"
    return body, None


def planned(
    body: Mapping[str, Any], old: Mapping[str, Any] | None, marker: Mapping[str, Any] | None, unread: str | None
) -> tuple[Action, str | None]:
    """`plan_update`'s action for a record, and why: its own reason, then the runner's failed post (its marker),
    then a verdict that could not be read."""
    action, why = plan_update(body, old)
    if marker and not marker.get("posted"):
        failed = f"the runner's post failed: {str(marker.get('error') or '')[:200]}"
        why = "; ".join(x for x in (why, failed) if x)
    if unread:
        why = "; ".join(x for x in (why, unread) if x)
    return action, why


def send(
    gw: Results,
    body: Json,
    old: Json | None,
    action: Literal["post", "update", "relink"],
    rid: str,
    row: Json,
    have: dict[str, Json],
    sleep: Callable[[float], None],
    out: Log,
) -> int:
    """The action's POST, retried: the row says what was done, and `have` holds the gateway's result `rid` as it is
    now. 1 when the POST failed."""
    code, r, _n, err = post_with_retry(gw, update_body(body, old, action), sleep, out)
    if code not in (200, 201):
        row.update(action="failed", why=err or f"HTTP {code} {err_of(r)[:200]}")
        return 1
    have[rid] = {**(old or {}), **(r.get("result") or {})}
    match action:
        case "post":
            row["action"] = "posted"
        case "update":
            row["action"] = "updated"
        case "relink":
            row["action"] = "relinked"
        case _:
            assert_never(action)
    return 0


def reconcile_task(
    gw: Results,
    t: Json,
    row: Json,
    have: dict[str, Json],
    *,
    fetch: Callable[[str], Path | None],
    verdict: Callable[[str], Json] | None,
    sleep: Callable[[float], None],
    out: Log,
) -> int:
    """One submit task against the gateway: its row filled in, its result posted when the gateway's is missing,
    still pending or linked otherwise. Returns how much is left wrong (0; 1 for each of: a verdict not read, a POST
    that failed, a submission the gateway lacks, a record that does not read). Never raises: one task's record
    never stops the others."""
    wrong = 0
    try:
        ev = read_evidence(t, fetch)
        body = ev.body(ev.record, out) if ev.record else None
        if body is None or ev.d is None or ev.record is None:
            return without_record(t, ev, have, row)
        record = ev.record
        rid = result_id(SOURCE, body["external_id"])
        old = have.get(rid)
        body, unread = verdict_now(body, old, verdict, lambda v: ev.body({**record, "verdict": v}, out))
        row.update(item=body["item"], campaign=body.get("campaign"), state=body["state"], result=rid)
        action, why = planned(body, old, read_marker(ev.d), unread)
        if unread:
            wrong += 1
        row.update(action=action, why=why)
        match action:
            case "post" | "update" | "relink":
                wrong += send(gw, body, old, action, rid, row, have, sleep, out)
            case "ok" | "differs":
                pass
            case _:
                assert_never(action)
    except Exception as e:  # noqa: BLE001 - one task's record never stops the others
        wrong += 1
        row.update(action="error", why=f"{type(e).__name__}: {str(e)[:200]}")
    return wrong


def _row(t: Mapping[str, Any]) -> Json:
    """A submit task's row before its record is read."""
    lb: Json = t.get("labels") or {}
    row: Json = {"task": t["id"], "campaign": lb.get("campaign"), "item": lb.get("leaf"), "state": None}
    row.update(action=None, why=None)
    return row


def report(rows: list[Json], counts: Mapping[str, int], bad: int, since: str, out: Log) -> None:
    """A line per row that is not plainly ok, then the run's summary."""
    for r in rows:
        if r["action"] != "ok" or r.get("why"):
            out(
                f"{r['task']}: {r['item'] or '?'} {r['state'] or '-'}: {r['action']}"
                + (f" ({r['why']})" if r["why"] else "")
            )
    summary = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
    out(f"reconcile: {len(rows)} submit task(s) since {since}: {summary}" + (f"; {bad} left wrong" if bad else ""))


def reconcile(
    gw: Results,
    *,
    since: str,
    fetch: Callable[[str], Path | None],
    verdict: Callable[[str], Json] | None,
    tasks: list[Json] | None = None,
    results: list[Json] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    out: Log = _log,
) -> Json:
    """The submit tasks' results against the gateway's. `fetch(task)`: the task's evidence folder, or None;
    `verdict(submission id)`: prove2me's verdict now (None: not asked). Returns {"rows", "counts", "bad"}: one row per
    submit task {task, campaign, item, state, action, why}; `bad` counts what is left wrong."""
    todo = submit_tasks(fetch_tasks(gw) if tasks is None else tasks, since)
    have = {r["id"]: r for r in (fetch_results(gw) if results is None else results)}
    rows: list[Json] = []
    bad = 0
    for t in todo:
        row = _row(t)
        rows.append(row)
        bad += reconcile_task(gw, t, row, have, fetch=fetch, verdict=verdict, sleep=sleep, out=out)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["action"]] = counts.get(r["action"], 0) + 1
    report(rows, counts, bad, since, out)
    return {"rows": rows, "counts": counts, "bad": bad}


class VerdictUnread(RuntimeError):
    """prove2me did not give a submission's verdict (an HTTP error, no status): not the same as still pending."""


def evidence_dir(work: Path) -> Path:
    """Where reconcile keeps the submit tasks' evidence it reads: never raw/ (a fetch replaces local files whose hash
    differs, and raw/ is the archive), but <work>/reconcile-evidence/."""
    return Path(work) / "reconcile-evidence"


def store_fetch(st: Any, root: Path) -> Callable[[str], Path | None]:
    """fetch(task) -> the task's evidence folder from the store under `root`, or None."""
    from prove2me_agent.runtime import store as S

    def fetch(tid: str) -> Path | None:
        root.mkdir(parents=True, exist_ok=True)
        got = S.fetch_evidence(st, tid, root, log=lambda _m: None)
        return got[0] if got else None

    return fetch


class _Getter(Protocol):
    def get(self, path: str) -> tuple[int, Any]: ...


def prove2me_verdict(client: _Getter) -> Callable[[str], Json]:
    """verdict(submission id) -> prove2me's verdict ({http, status, ...}; status PENDING while it is); read-only (GET
    /verify). Raises VerdictUnread when prove2me does not answer with one."""

    def verdict(sid: str) -> Json:
        st, v = client.get("/verify?" + urllib.parse.urlencode({"submission_id": sid}))
        if st != 200 or not isinstance(v, dict) or not v.get("status"):  # pyright: ignore[reportUnknownMemberType] - JSON
            raise VerdictUnread(f"GET /verify: HTTP {st}")
        return {"http": st, **cast(Json, v)}

    return verdict
