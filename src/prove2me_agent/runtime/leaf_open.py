# SPDX-License-Identifier: Apache-2.0
"""Before a model task starts: is its leaf still open on prove2me? (`OpenCheck.check`, called by task.run_task)

Other provers close leaves while ours wait in the queue, and nothing else looks between a leaf's posting and its
submit task. A leaf is no longer open when prove2me shows its theorem with a status other than Open (Proved by anyone,
or deprecated), or when a submit task of ours on it is queued, running, or ended accepted or pending. A task of such a
leaf ends `closed_elsewhere` at its start, without the model, and the leaf's other queued tasks are cancelled, closed
by it (`cancel_queued`).

- The status comes from prove2me's public search (`/search?q=<theorem name>`), which needs no key: a model worker holds
  no prove2me key, and this check gives it none. A row counts only when its theorem name is the leaf's and its id
  begins with the leaf id's hex.
- Our own submit tasks come from the gateway's queue (kind `p2m-submit`, label `leaf`).
- One answer per leaf is cached on this host for P2M_OPEN_CHECK_S seconds (config.TUNING) under
  P2M_WORK/queue/leaf-open/, so the leaf's tasks do not each ask prove2me; 0 turns the check off. An answer that could
  not be read is never cached.
- It fails open: prove2me not answering (a network error, a timeout, an HTTP error, an answer of another shape, the
  theorem not in it) lets the task run as before, and the log says why. A 401 from the public search is logged on its
  own line: the search then asks for a key, and the check needs one before it can work again.
- Exempt (`exempt`): calibration leaves (proved on prove2me on purpose), probes and benches (they rerun closed leaves
  by design).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, assert_never, cast, get_args

from prove2me_agent.common.prove2me import Transport, no_redirect_transport
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import after as AF
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.release import SUBMIT_KIND

USER_AGENT = "prove2me-agent-open-check/0.1"
TIMEOUT_S = 20.0  # one search request; a slow answer is not worth holding a claimed task for
OPEN = "open"  # prove2me's status word for an open theorem, compared lower-case
OURS_DONE = ("accepted", "pending")  # a finished submit task of ours whose submission still stands
OPEN_STATES = ("queued", "leased")
CACHE_DIR = Path("queue") / "leaf-open"
LEAF_ID = re.compile(r"p2m-([0-9a-f]{6,8})")
SEARCH_401 = (
    "prove2me's public search answered HTTP 401: it now asks for a key, so the open check reads nothing until it "
    "has one"
)

Verdict = Literal["open", "closed_elsewhere", "our_submission"]
VERDICTS: tuple[Verdict, ...] = get_args(Verdict)
Json = dict[str, Any]
Log = Callable[[str], None]


@dataclass(frozen=True, kw_only=True)
class Standing:
    """The leaf on prove2me, as read at `at` (UTC): prove2me's status word, its deprecation, our submit task on it."""

    verdict: Verdict
    status: str
    deprecated_at: str | None
    submit: str | None
    at: str

    def why(self, theorem: str) -> str:
        """Why the leaf is no longer open, in one line ('' when it is)."""
        match self.verdict:
            case "open":
                return ""
            case "closed_elsewhere":
                dep = f", deprecated {self.deprecated_at}" if self.deprecated_at else ""
                return f"closed elsewhere: {theorem} is {self.status} on prove2me{dep}"
            case "our_submission":
                return f"our submission stands: submit task {self.submit} (prove2me shows {self.status})"
            case _:
                assert_never(self.verdict)

    def record(self) -> Json:
        return asdict(self)


def standing_of(rec: Mapping[str, Any]) -> Standing | None:
    """A cached record back as a Standing; None when it is not one."""
    v = rec.get("verdict")
    if v not in VERDICTS or not isinstance(rec.get("status"), str) or not isinstance(rec.get("at"), str):
        return None
    dep, sub = rec.get("deprecated_at"), rec.get("submit")
    return Standing(
        verdict=v,
        status=str(rec["status"]),
        deprecated_at=dep if isinstance(dep, str) else None,
        submit=sub if isinstance(sub, str) else None,
        at=str(rec["at"]),
    )


def exempt(spec: Mapping[str, Any]) -> str | None:
    """Why the task is not checked, or None."""
    if spec.get("group") == "calibration":
        return "a calibration leaf"
    if spec.get("probe"):
        return "a probe"
    if str(spec.get("trial") or "").startswith("bench"):  # a bench's trial is bench-<...> (post/approval.py)
        return "a bench"
    return None


def theorem_status(
    api_base: str, name: str, leaf_id: str, transport: Transport = no_redirect_transport, timeout: float = TIMEOUT_S
) -> Json:
    """prove2me's status of the leaf's theorem now, from the public search (no key): {"status", "deprecated_at"}, or
    {"error"} (with "http" when prove2me answered) when it could not be read."""
    m = LEAF_ID.fullmatch(leaf_id)
    if not name or not m:
        return {"error": "no theorem name or leaf id"}
    url = api_base.rstrip("/") + "/search?" + urllib.parse.urlencode({"q": name})
    try:
        ans = transport("GET", url, {"User-Agent": USER_AGENT, "Accept": "application/json"}, None, timeout)
    except (OSError, ValueError) as e:  # a timeout is an OSError
        return {"error": type(e).__name__}
    code = ans[0]
    if code != 200:
        return {"error": f"HTTP {code}", "http": code}
    try:
        doc: Any = json.loads(ans[1])
    except ValueError:
        return {"error": "unreadable answer", "http": code}
    rows: Any = cast(Json, doc).get("theorems") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        return {"error": "malformed answer", "http": code}
    hexid = m.group(1)
    for row in cast(list[Any], rows):
        if not isinstance(row, dict):
            continue
        r = cast(Json, row)
        rid = str(r.get("id") or "").replace("-", "").lower()
        if r.get("theorem_name") == name and rid.startswith(hexid):
            st, dep = r.get("status"), r.get("deprecated_at")
            if not isinstance(st, str) or not st.strip():
                return {"error": "no status in the answer", "http": code}
            return {"status": st.strip(), "deprecated_at": dep if isinstance(dep, str) and dep else None}
    return {"error": "not found", "http": code}


def _outcome(t: Mapping[str, Any]) -> str:
    res: Any = t.get("result")
    return str(t.get("outcome") or (cast(Json, res).get("outcome") if isinstance(res, dict) else "") or "")


def our_submission(q: B.Queue, leaf_id: str) -> str | None:
    """Our submit task on the leaf that is queued, running, or ended accepted or pending, or None. Raises OSError
    when the gateway cannot be reached, and RuntimeError when it answers anything but 200."""
    code, body = q.list(kind=SUBMIT_KIND)
    if code != 200:
        raise RuntimeError(f"submit tasks: list HTTP {code}")
    for t in B.tasks_of(body):
        labels: Any = t.get("labels") or {}
        if not isinstance(labels, dict) or cast(Json, labels).get("leaf") != leaf_id:
            continue
        if t.get("state") in OPEN_STATES or (t.get("state") == "done" and _outcome(t) in OURS_DONE):
            return str(t.get("id"))
    return None


def _now(clock: Callable[[], float]) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))


@dataclass
class OpenCheck:
    """The check with its cache (`work`/queue/leaf-open/<leaf id>.json, `cache_s` seconds), prove2me's API base, the
    gateway's queue (None: our submit tasks are not looked at) and the transport (tests fake it)."""

    work: Path
    api_base: str
    queue: B.Queue | None
    cache_s: float
    transport: Transport = no_redirect_transport
    clock: Callable[[], float] = time.time
    log: Log = print

    def _cache_file(self, leaf_id: str) -> Path | None:
        return self.work / CACHE_DIR / f"{leaf_id}.json" if LEAF_ID.fullmatch(leaf_id) else None

    def _cached(self, leaf_id: str) -> Standing | None:
        f = self._cache_file(leaf_id)
        if f is None:
            return None
        try:
            rec: Any = json.loads(f.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(rec, dict):
            return None
        r = cast(Json, rec)
        read_s = r.get("read_s")
        if not isinstance(read_s, (int, float)) or not 0 <= self.clock() - float(read_s) < self.cache_s:
            return None
        st: Any = r.get("standing")
        return standing_of(cast(Json, st)) if isinstance(st, dict) else None

    def _keep(self, leaf_id: str, st: Standing) -> None:
        f = self._cache_file(leaf_id)
        if f is None:
            return
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"read_s": self.clock(), "standing": st.record()}) + "\n")
            os.replace(tmp, f)  # another worker on this host reads the old file or the new one, never half of one
        except OSError as e:
            self.log(f"open check: cache for {leaf_id} not written ({type(e).__name__})")

    def check(self, spec: T.ModelRun) -> Standing | None:
        """The leaf's standing now (cached), or None when the task is exempt or nothing could be read (it runs)."""
        if exempt(spec):
            return None
        tid, leaf_id, name = spec["task"], spec["leaf_id"], spec["theorem"]
        hit = self._cached(leaf_id)
        if hit is not None:
            return hit
        got = theorem_status(self.api_base, name, leaf_id, self.transport)
        if got.get("error"):
            if got.get("http") == 401:
                self.log(f"[{tid}] open check: {SEARCH_401}; the task runs")
            else:
                self.log(f"[{tid}] open check: prove2me's status of {name} not read ({got['error']}); the task runs")
            return None
        status, dep = str(got["status"]), got.get("deprecated_at")
        closed = status.lower() != OPEN or bool(dep)
        sub: str | None = None
        if self.queue is not None:
            try:
                sub = our_submission(self.queue, leaf_id)
            except (OSError, RuntimeError) as e:
                if not closed:  # prove2me's answer alone decides a closed leaf; an open one cannot be told apart
                    self.log(f"[{tid}] open check: our submit tasks not read ({type(e).__name__}: {e}); the task runs")
                    return None
        verdict: Verdict = "our_submission" if sub else "closed_elsewhere" if closed else "open"
        st = Standing(
            verdict=verdict,
            status=status,
            deprecated_at=dep if isinstance(dep, str) else None,
            submit=sub,
            at=_now(self.clock),
        )
        self._keep(leaf_id, st)
        return st


def cancel_queued(q: B.Queue, spec: T.ModelRun, why: str, log: Log) -> list[str]:
    """The leaf's other queued model tasks (any trial but a bench, never a calibration task or a submit task) are
    cancelled, closed by this task; the ids cancelled. A gateway that cannot be listed cancels nothing."""
    try:
        code, body = q.list(state="queued")
    except OSError as e:
        log(f"[{spec['task']}] {why}: the leaf's queued tasks not listed ({type(e).__name__})")
        return []
    if code != 200:
        log(f"[{spec['task']}] {why}: the leaf's queued tasks not listed (HTTP {code})")
        return []
    out: list[str] = []
    for t in B.tasks_of(body):
        labels: Any = t.get("labels") or {}
        lab = cast(Json, labels) if isinstance(labels, dict) else {}
        tid = str(t.get("id") or "")
        if (
            not tid
            or tid == spec["task"]
            or lab.get("leaf") != spec["leaf_id"]
            or t.get("kind") == SUBMIT_KIND
            or t.get("state", "queued") != "queued"
            or lab.get("group") == "calibration"
            or str(lab.get("trial") or "").startswith("bench")
        ):
            continue
        if AF.cancel(q, tid, why, spec["task"], log):
            out.append(tid)
    return out
