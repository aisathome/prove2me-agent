# SPDX-License-Identifier: Apache-2.0
"""A fake AIs@home gateway that holds the runtime to the gateway's API shape, without a network.

The field sets are the gateway's request structs (gateway/tasks.go taskNew, taskControl, TaskResult; gateway/
campaigns.go resultIn, ResultReuse), which it decodes with DisallowUnknownFields: an unknown field is a 400 there and
an AssertionError here. The public lists answer with the gateway's own golden files (tests/expected/gateway/, copied
from the code repository's gateway/testdata/public/). `open` stands in for urllib's opener (a client's `_open`).
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

GOLDEN = Path(__file__).parent / "expected" / "gateway"

TASK_NEW = {
    "id",
    "kind",
    "title",
    "spec",
    "created_by",
    "max_tries",
    "order",
    "role",
    "parent",
    "needs",
    "retry_of",
    "replaces",
    "labels",
    "hole_id",
    "repost_cancelled",
}
TASK_CONTROL = {
    "worker",
    "lease",
    "lease_seconds",
    "kinds",
    "max_class",
    "result",
    "reason",
    "requeue",
    "task",
    "closed_by",
    "hold_seconds",
    "waiting",
}
CLAIM = {"worker", "lease_seconds", "kinds", "max_class", "task", "hold_seconds", "waiting"}
TASK_RESULT = {
    "outcome",
    "checks_passed",
    "score",
    "steps",
    "prompt_tokens",
    "cached_tokens",
    "completion_tokens",
    "model_min",
    "awake_min",
    "raw_ref",
    "finished_at",
}
RESULT_IN = {
    "source",
    "external_id",
    "campaign",
    "item",
    "task",
    "url",
    "state",
    "verdict",
    "labels",
    "reuse",
    "submitted_at",
    "verdict_at",
}
RESULT_REUSE = {"name", "url", "author", "relation"}
RESULT_STATES = {"pending", "accepted", "rejected", "error"}


def golden(name: str) -> Any:
    return json.loads((GOLDEN / f"{name}.json").read_text())


def check_task(t: dict[str, Any]) -> None:
    """A task as POST .../tasks takes it."""
    assert set(t) <= TASK_NEW, f"unknown task fields {sorted(set(t) - TASK_NEW)}"
    assert isinstance(t.get("id"), str) and t["id"], "a task needs its id"
    assert isinstance(t.get("kind"), str) and t["kind"], "a task needs its kind"
    labels: dict[str, Any] = t.get("labels") or {}
    assert all(isinstance(v, str) for v in labels.values()), "labels are strings"
    assert len(t.get("needs") or []) <= 64


def check_result(r: dict[str, Any]) -> None:
    """A task's result as .../complete takes it."""
    assert set(r) <= TASK_RESULT, f"unknown result fields {sorted(set(r) - TASK_RESULT)}"


def check_result_in(r: dict[str, Any]) -> None:
    """A result as POST .../results takes it."""
    assert set(r) <= RESULT_IN, f"unknown result fields {sorted(set(r) - RESULT_IN)}"
    assert set(r.get("reuse") or {}) <= RESULT_REUSE
    assert r.get("source") and r.get("external_id"), "a result needs its source and external id"
    assert r.get("state") in RESULT_STATES
    result_labels: dict[str, Any] = r.get("labels") or {}
    assert all(isinstance(v, str) for v in result_labels.values()), "labels are strings"


class _Resp(io.BytesIO):
    def __init__(self, status: int, data: bytes) -> None:
        super().__init__(data)
        self.status = status

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_a: object) -> None:
        self.close()


TASK_STATES = {"queued", "leased", "done", "failed", "cancelled"}  # the gateway's; another one in a list is a 400


class FakeGateway:
    """One project's gateway. `calls`: (method, path, body, Authorization header) of every request; `tasks`: the tasks
    created; `answers`: path suffix -> a list of (status, body) answered before the default."""

    def __init__(self, project: str = "prove2me") -> None:
        self.project = project
        self.calls: list[tuple[str, str, Any, str | None]] = []
        self.tasks: dict[str, dict[str, Any]] = {}
        self.list_queries: list[dict[str, str]] = []  # the query of every keyed task list
        self.results: list[dict[str, Any]] = []
        self.answers: dict[str, list[tuple[int, Any]]] = {}

    def open(self, req: urllib.request.Request, timeout: float | None = None) -> _Resp:
        u = urllib.parse.urlsplit(req.full_url)
        method = req.get_method()
        body = json.loads(req.data) if isinstance(req.data, bytes) and req.data else None
        auth = req.get_header("Authorization")
        assert not req.has_header("Authorization") or req.unredirected_hdrs.get("Authorization") == auth, (
            "the key goes only in an unredirected header"
        )
        self.calls.append((method, u.path, body, auth))
        for suffix, queue in self.answers.items():
            if u.path.endswith(suffix) and queue:
                return self._answer(req.full_url, *queue.pop(0))
        return self._answer(req.full_url, *self.route(method, u.path, urllib.parse.parse_qs(u.query), body, auth))

    @staticmethod
    def _answer(url: str, status: int, body: Any) -> _Resp:
        data = b"" if body is None else json.dumps(body).encode()
        if status >= 400:
            raise urllib.error.HTTPError(url, status, "error", Message(), io.BytesIO(data))
        return _Resp(status, data)

    def route(self, method: str, path: str, q: dict[str, list[str]], body: Any, auth: str | None) -> tuple[int, Any]:
        base = f"/v1/projects/{self.project}"
        if path == "/v1/stats" and method == "GET":
            return 200, golden("stats")
        if path == "/v1/tasks" and method == "GET":
            assert auth is None, "the public list takes no key"
            assert q.get("project") == [self.project]
            return 200, golden("tasks") if "after" not in q else {"tasks": [], "next": None}
        assert path.startswith(base), path
        assert auth == "Bearer test-key" or (method == "GET" and path == base + "/results"), "a project call is keyed"
        rest = path[len(base) :]
        if rest == "/results" and method == "GET":
            assert auth is None, "the result list is public"
            return 200, golden("results") if "after" not in q else {"results": [], "next": None}
        if rest == "/results" and method == "POST":
            check_result_in(body)
            known = any(r["external_id"] == body["external_id"] for r in self.results)
            self.results.append(body)
            return (200 if known else 201), {"result": {"id": "r-0123456789abcdef", **body}}
        if rest == "/tasks" and method == "POST":
            check_task(body)
            if body["id"] in self.tasks:
                return 200, {"task": self.tasks[body["id"]]}
            self.tasks[body["id"]] = body
            return 201, {"task": body}
        if rest == "/tasks" and method == "GET":
            self.list_queries.append({k: v[0] for k, v in q.items()})
            states = q["state"][0].split(",") if "state" in q else []
            assert set(states) <= TASK_STATES, f"unknown task states {sorted(set(states) - TASK_STATES)}"
            listed = [{"state": "queued", **t} for t in self.tasks.values()]
            return 200, {"tasks": [t for t in listed if not states or t["state"] in states]}
        if rest == "/tasks/claim" and method == "POST":
            assert set(body) <= CLAIM, f"unknown claim fields {sorted(set(body) - CLAIM)}"
            assert "worker" in body
            if "task" in body:
                assert "kinds" not in body and "max_class" not in body, "a claim of one task names no kinds"
            if body.get("waiting"):
                return 204, None
            want = body.get("kinds")
            for t in self.tasks.values():
                if not want or t["kind"] in want:
                    # the gateway's claim answer: the lease is an object (the worker reads lease["id"])
                    lease = {
                        "id": "lease-1",
                        "expires_at": "2000-01-01T00:10:00Z",
                        "ttl_seconds": body["lease_seconds"],
                    }
                    return 200, {"task": {"state": "leased", **t}, "lease": lease}
            return 204, None
        parts = rest.split("/")
        if len(parts) == 4 and parts[1] == "tasks" and method == "POST":
            action = parts[3]
            assert set(body) <= TASK_CONTROL, f"unknown control fields {sorted(set(body) - TASK_CONTROL)}"
            assert body.get("worker") and body.get("lease"), "a worker's call names its worker and lease"
            if action == "complete":
                check_result(body["result"])
            assert action in ("heartbeat", "complete", "fail"), action
            return 200, {"task": {"id": urllib.parse.unquote(parts[2])}}
        raise AssertionError(f"no route {method} {path}")
