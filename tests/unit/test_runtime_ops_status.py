# SPDX-License-Identifier: Apache-2.0
"""`p2m-runtime status` (runtime/ops/status.py): the project's runner status built from the gateway's task list. Every
body is checked against the gateway's own rules for a status (schema 1), copied below, so the gateway never answers
400. No network: the queue and the gateway are fakes."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from collections.abc import Mapping
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness.queue import Reply

from prove2me_agent.runtime import cli, ops, scaffold
from prove2me_agent.runtime.ops import status as SS
from prove2me_agent.runtime.spec import TASK_ROLES

Json = dict[str, Any]
NOW = dt.datetime(2030, 1, 5, 12, 0, tzinfo=dt.UTC)

# ----------------------------------------------------------------------------- the gateway's rules (projstatus.go)

TOP = {"schema", "generated_at", "runner", "attempts", "candidates", "ci", "interruptions", "baselines", "nodes",
       "cost_today"}  # fmt: skip
RUNNER = {"paused", "service", "free_gb", "instance"}
ATTEMPT = {
    "attempt", "title", "task_type", "size", "state", "stage", "round", "task", "run", "run_round", "pr", "fix_round",
    "steps", "step_cap", "used_min", "budget_min", "budget_kind", "used_tokens", "budget_tokens", "awake_min",
    "cache_hit", "interruptions", "added_at", "started_at", "last_activity", "last_step", "outcome",
}  # fmt: skip
INTERRUPTION = {"at", "attempt", "by"}
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
TASK_RE = re.compile(r"^[A-Z][A-Za-z0-9-]{0,23}$")
TYPE_RE = re.compile(r"^[A-Z]{1,8}$")
SECRET_LIKE = re.compile(
    r"[A-Za-z0-9_+/=-]{32,}|(?i:\b(?:ak|sk|ghp|gho|ghs|ghu|github_pat|xox[abp])[-_][a-z0-9])|\bAKIA[0-9A-Z]{16}\b"
    r"|(?i:\bbearer\s)|-----BEGIN"
)
STATES = {"queued", "running", "interrupted", "done", "failed", "skipped"}
SERVICES = {"active", "inactive", "failed", "activating", "deactivating", "unknown"}
MAX_BODY = 64 << 10


def _time(v: object, field: str) -> dt.datetime:
    assert isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", v), f"{field}: RFC 3339"
    return dt.datetime.fromisoformat(v)


def _int(a: Mapping[str, Any], k: str, lo: int, hi: int) -> None:
    v = a.get(k, 0)
    assert isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi, f"{k}: {v!r}"


def _num(a: Mapping[str, Any], k: str, hi: float) -> None:
    v = a.get(k, 0)
    assert isinstance(v, int | float) and not isinstance(v, bool) and 0 <= v <= hi, f"{k}: {v!r}"


def _text(v: object, field: str, n: int) -> None:
    assert isinstance(v, str) and len(v.encode()) <= n and v.isprintable(), field
    assert not SECRET_LIKE.search(v), f"{field}: looks like a key"


def check_status(raw: str, now: dt.datetime = NOW) -> Json:
    """The gateway's decodeStatus and validate, for the fields this producer sends."""
    assert len(raw.encode()) <= MAX_BODY
    s = json.loads(raw)
    assert set(s) <= TOP and {"schema", "generated_at", "runner", "attempts"} <= set(s)
    assert s["schema"] == 1
    gen = _time(s["generated_at"], "generated_at")
    assert now - dt.timedelta(hours=1) <= gen <= now + dt.timedelta(minutes=10)
    r = s["runner"]
    assert set(r) <= RUNNER and r["service"] in SERVICES and isinstance(r["paused"], bool)
    _num(r, "free_gb", 1e6)
    _text(r.get("instance", ""), "runner.instance", 80)
    assert len(s["attempts"]) <= 200 and len(s.get("candidates") or []) <= 50
    assert len(s.get("interruptions") or []) <= 100
    for a in s["attempts"]:
        assert set(a) <= ATTEMPT, set(a) - ATTEMPT
        assert ID_RE.match(a["attempt"]) and a["state"] in STATES
        assert "task" not in a or TASK_RE.match(a["task"])
        assert "task_type" not in a or TYPE_RE.match(a["task_type"])
        assert a.get("budget_kind", "") in ("", "model", "awake")
        for k in ("steps", "step_cap"):
            _int(a, k, 0, 100_000)
        _int(a, "interruptions", 0, 10_000)
        for k in ("used_tokens", "budget_tokens"):
            _int(a, k, 0, 1_000_000_000)
        for k in ("used_min", "budget_min", "awake_min"):
            _num(a, k, 1e5)
        _num(a, "cache_hit", 1)
        for k in ("added_at", "started_at", "last_activity"):
            if k in a:
                _time(a[k], k)
    gaps: list[Json] = s.get("interruptions") or []
    for x in gaps:
        assert set(x) <= INTERRUPTION and "at" in x and "by" in x
        _time(x["at"], "at")
        _text(x["by"], "by", 40)
        assert "attempt" not in x or ID_RE.match(x["attempt"])
    return s


# ----------------------------------------------------------------------------- fakes


def spec(sc: str = "v28", role: str = "hole", **caps: int) -> Json:
    c = {"steps": 80, "minutes": 60, "fix_rounds": 1, "fix_steps": 30, "fix_minutes": 20, **caps}
    return {"v": 2, "scaffold": sc, "caps": c, "v5": {"role": role}}


def task(tid: str, state: str = "leased", sp: Json | None = None, **kw: Any) -> Json:
    t: Json = {"id": tid, "kind": "p2m-v18", "role": "hole", "state": state, "created_at": "2030-01-05T09:00:00Z"}
    if state == "leased":
        t |= {
            "started_at": "2030-01-05T11:00:00.123456789Z",
            "lease": {"worker": "w-1", "since": "2030-01-05T11:00:00Z"},
            "live": {
                "requests": 40,
                "prompt_tokens": 100_000,
                "cached_tokens": 60_000,
                "completion_tokens": 120_000,
                "model_ms": 1_800_000,
                "updated_at": "2030-01-05T11:58:00Z",
            },
        }
    if sp is not None:
        t["spec"] = sp
    return t | kw


class FakeQueue:
    """The keyed list (no spec, no events) and each task's own record."""

    def __init__(self, tasks: list[Json]) -> None:
        self.tasks = {t["id"]: t for t in tasks}
        self.got: list[str] = []
        self.listed: list[str] = []

    def list(self, state: str = "", kind: str = "", exported: str = "") -> Reply:
        self.listed.append(state)
        keep = state.split(",") if state else None
        ts = [
            {k: v for k, v in t.items() if k not in ("spec", "events")}
            for t in self.tasks.values()
            if keep is None or t["state"] in keep
        ]
        return Reply(200, {"tasks": ts})

    def get(self, task: str) -> Reply:
        self.got.append(task)
        t = self.tasks.get(task)
        return Reply(200, {"task": t}) if t is not None else Reply(404, {"error": {"message": "no such task"}})


class FakeGateway:
    def __init__(self, *codes: int, now: dt.datetime = NOW) -> None:
        self.codes, self.now = list(codes) or [200], now
        self.posted: list[tuple[str, str, str]] = []

    def call(self, method: str, path: str, body: Json | None = None, auth: bool = True) -> tuple[int, Json]:
        raw = json.dumps(body)
        check_status(raw, self.now)  # what the gateway would refuse, it refuses here
        self.posted.append((method, path, raw))
        code = self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]
        return code, ({"stored": True, "warnings": 0} if code == 200 else {"error": {"message": "no"}})


def by_id(body: Json) -> dict[str, Json]:
    return {a["attempt"]: a for a in body["attempts"]}


# ----------------------------------------------------------------------------- the budget


def test_a_token_scaffold_gets_its_cap_in_tokens_and_the_time_backstop() -> None:
    # round 1 60 + (1 fix round + 2 while falling) x 20 = 120 budget-minutes = 360,000 tokens; backstop 2 x 120
    b = SS.budget_of(spec("v28"))
    assert b == SS.Budget(budget_min=240.0, budget_tokens=360_000, step_cap=80 + 3 * 30)
    # funded below that: the fix rounds that fit whole in the reserve (one of 20 in 90 - 60), as the runtime runs them
    funded = SS.budget_of({**spec("v28"), "reserve_min": 90})
    assert funded == SS.Budget(budget_min=160.0, budget_tokens=240_000, step_cap=80 + 30)
    # an outline's pre-check calls the model under the task: its 10 minutes are in the cap
    out = SS.budget_of(spec("v28", role="skeleton", fix_rounds=0))
    assert out == SS.Budget(budget_min=140.0, budget_tokens=210_000, step_cap=80)


def test_a_minute_scaffold_gets_minutes_and_no_tokens() -> None:
    assert SS.budget_of(spec("v22")) == SS.Budget(budget_min=120.0, budget_tokens=None, step_cap=170)
    # v24's continuation: its caps come after round 1, so the leaf's budget rule and no step cap
    assert SS.budget_of(spec("v24")) == SS.Budget(budget_min=120.0, budget_tokens=None, step_cap=None)
    for name in scaffold.SCAFFOLDS:
        b = SS.budget_of(spec(name))
        assert b is not None and (b.budget_tokens is None) == (scaffold.load(name).budget_unit is None)


def test_no_budget_without_a_model_or_a_known_scaffold() -> None:
    assert SS.budget_of({"role": "submit", "scaffold": "v28"}) is None
    assert SS.budget_of(spec("v28", role="asm")) is None
    assert SS.budget_of(spec("v99")) is None
    assert SS.budget_of(spec("v28", minutes=0, fix_rounds=0)) is None
    assert SS.budget_of({**spec("v28"), "caps": {"steps": 1}}) is None
    assert SS.budget_of(spec("v28", role="other")) is None


def test_every_role_has_a_task_type() -> None:
    assert set(SS.TASK_TYPE) == set(TASK_ROLES)
    assert all(re.fullmatch(r"[A-Z]{1,8}", v) for v in SS.TASK_TYPE.values())


# ----------------------------------------------------------------------------- the status


def test_running_tasks_with_their_live_counts_and_budgets() -> None:
    q = FakeQueue(
        [
            task("t50-p2m-aaaaaa-s1-h01", sp=spec("v28")),
            task("t50-p2m-bbbbbb-s1-h02", sp=spec("v22"), live={"requests": 3, "in_flight": 1}),
            task("t50-p2m-cccccc-s1-h03", "done"),
        ]
    )
    b = SS.build(q, NOW)
    body = check_status(json.dumps(b.body))
    assert q.listed == ["leased,queued"] and sorted(q.got) == ["t50-p2m-aaaaaa-s1-h01", "t50-p2m-bbbbbb-s1-h02"]
    a, v22 = by_id(body)["t50-p2m-aaaaaa-s1-h01"], by_id(body)["t50-p2m-bbbbbb-s1-h02"]
    assert a == {
        "attempt": "t50-p2m-aaaaaa-s1-h01",
        "state": "running",
        "task_type": "HOLE",
        "steps": 40,
        "used_min": 30.0,
        "used_tokens": 120_000,
        "budget_tokens": 360_000,
        "budget_min": 240.0,
        "budget_kind": "model",
        "step_cap": 170,
        "awake_min": 60.0,
        "cache_hit": 0.6,
        "interruptions": 0,
        "added_at": "2030-01-05T09:00:00Z",
        "started_at": "2030-01-05T11:00:00Z",
        "last_activity": "2030-01-05T11:58:00Z",
    }
    assert "task" not in a  # the status's task field takes no prove2me id
    assert v22["budget_min"] == 120.0 and "budget_tokens" not in v22 and "used_tokens" not in v22
    assert v22["last_activity"] == "2030-01-05T12:00:00Z"  # a call in flight: active now
    assert body["runner"] == {"paused": False, "service": "active", "free_gb": 0, "instance": "1 worker holding leases"}
    assert body["candidates"] == [] and body["interruptions"] == []


def test_queued_and_interrupted_tasks() -> None:
    gone = {"events": [{"at": "2030-01-05T11:30:00Z", "what": "expired", "worker": "w-2"}]}
    old = {"events": [{"at": "2030-01-05T08:00:00Z", "what": "requeued"}, {"at": "2030-01-05T11:40:00Z", "what": "x"}]}
    q = FakeQueue(
        [
            task("t50-q-late", "queued", seq=1),
            task("t50-q-first", "queued", priority=5, seq=2),
            task("t50-q-order", "queued", order=-1, seq=3),
            task(
                "t50-i-1",
                "queued",
                sp=spec(),
                interrupted="expired",
                interruptions=1,
                started_at=NOW.isoformat(),
                **gone,
            ),
            task("t50-old", "leased", sp=spec(), **old),
        ]
    )
    body = check_status(json.dumps(SS.build(q, NOW).body))
    assert [(a["attempt"], a["state"]) for a in body["attempts"]] == [
        ("t50-old", "running"),
        ("t50-i-1", "interrupted"),
        ("t50-q-first", "queued"),
        ("t50-q-order", "queued"),
        ("t50-q-late", "queued"),
    ]
    i = by_id(body)["t50-i-1"]
    assert i["interruptions"] == 1 and i["budget_tokens"] == 360_000 and i["awake_min"] == 0
    assert "started_at" not in by_id(body)["t50-q-late"] and "budget_min" not in by_id(body)["t50-q-late"]
    # only an interruption within the last 2 h, from the tasks read one by one
    assert body["interruptions"] == [{"at": "2030-01-05T11:30:00Z", "by": "lease expired", "attempt": "t50-i-1"}]
    q2 = FakeQueue([task(f"t50-q{i:03}", "queued", seq=i) for i in range(SS.MAX_QUEUED + 10)])
    b2 = SS.build(q2, NOW).body
    assert len(b2["attempts"]) == SS.MAX_QUEUED and q2.got == []
    assert b2["runner"]["service"] == "unknown" and "instance" not in b2["runner"]
    assert "10 more queued not listed" in SS.summary(SS.build(q2, NOW))


def test_an_unreadable_task_or_id_the_gateway_refuses() -> None:
    class Down(FakeQueue):
        def get(self, task: str) -> Reply:
            return Reply(500, {"error": {"message": "down"}})

    q = Down([task("t50-ok", sp=spec()), task("bad id!", sp=spec())])
    b = SS.build(q, NOW)
    body = check_status(json.dumps(b.body))
    assert list(by_id(body)) == ["t50-ok"] and b.read_errors == 2
    assert "budget_min" not in body["attempts"][0] and "used_tokens" not in body["attempts"][0]

    class Timeout(FakeQueue):
        def get(self, task: str) -> Reply:
            raise TimeoutError("timed out")

    b = SS.build(Timeout([task("t50-ok", sp=spec())]), NOW)
    assert [a["attempt"] for a in b.body["attempts"]] == ["t50-ok"] and b.read_errors == 1


def test_a_submit_task_is_alive_by_its_heartbeat() -> None:
    sub = task("t50-p2m-aaaaaa-submit", sp={"role": "submit", "scaffold": "v28"}, role="submit", live=None)
    sub["lease"] = {"worker": "w-1", "heartbeat_at": "2030-01-05T11:59:30Z"}
    a = check_status(json.dumps(SS.build(FakeQueue([sub]), NOW).body))["attempts"][0]
    assert a["task_type"] == "SUBMIT" and a["last_activity"] == "2030-01-05T11:59:30Z" and "budget_min" not in a


def test_the_body_stays_under_the_gateways_cap() -> None:
    long = "x" * 40
    q = FakeQueue([task(f"t50-p2m-{i:06x}-s1-h01-{long}"[:64], sp=spec()) for i in range(220)])
    b = SS.build(q, NOW)
    raw = json.dumps(b.body)
    check_status(raw)
    assert SS.size(b.body) <= SS.MAX_BODY < MAX_BODY
    assert b.dropped == 220 - len(b.body["attempts"]) > 0
    assert len(q.got) == SS.MAX_READ  # the rest from the list's record
    assert "left out (size)" in SS.summary(b)


# ----------------------------------------------------------------------------- posting


class Lines(list[str]):
    def __call__(self, m: str) -> None:
        self.append(m)


def test_post_once_and_the_gateways_answers() -> None:
    q, out, err = FakeQueue([task("t50-a", sp=spec())]), Lines(), Lines()
    gw = FakeGateway(200)
    assert SS.run(q, gw, None, out, err, clock=lambda: NOW) == 0
    assert gw.posted[0][:2] == ("POST", "/status") and "1 running" in out[-1] and "stored" in out[-1]
    assert SS.run(q, FakeGateway(429), None, out, err, clock=lambda: NOW) == 1 and "less than 10 s" in out[-1]
    assert SS.run(q, FakeGateway(400), None, out, err, clock=lambda: NOW) == 1 and "HTTP 400" in err[-1]

    class Down(FakeQueue):
        def list(self, state: str = "", kind: str = "", exported: str = "") -> Reply:
            return Reply(503, {"error": {"message": "busy"}})

    assert SS.run(Down([]), gw, None, out, err, clock=lambda: NOW) == 1 and "HTTP 503" in err[-1]

    class NotJson(FakeGateway):
        def call(self, method: str, path: str, body: Json | None = None, auth: bool = True) -> tuple[int, Json]:
            raise json.JSONDecodeError("Expecting value", "<html>", 0)

    class ListNotJson(FakeQueue):
        def list(self, state: str = "", kind: str = "", exported: str = "") -> Reply:
            raise json.JSONDecodeError("Expecting value", "<html>", 0)

    assert SS.run(q, NotJson(), None, out, err, clock=lambda: NOW) == 1 and "Expecting value" in err[-1]
    assert SS.run(ListNotJson([]), gw, None, out, err, clock=lambda: NOW) == 1 and "Expecting value" in err[-1]


def test_the_loop_posts_every_interval_and_survives_a_failure() -> None:
    q, out, err = FakeQueue([task("t50-a", sp=spec())]), Lines(), Lines()
    gw, slept = FakeGateway(500, 200, 200), list[float]()
    times = iter(NOW + dt.timedelta(seconds=60 * i) for i in range(10))
    assert SS.run(q, gw, 60, out, err, clock=lambda: next(times), sleep=slept.append, ticks=3) == 0
    assert len(gw.posted) == 3 and len(slept) == 2 and all(59 < s <= 60 for s in slept)
    assert "HTTP 500" in err[0] and len(out) == 2
    stamps = [json.loads(p[2])["generated_at"] for p in gw.posted]
    assert stamps == ["2030-01-05T12:00:00Z", "2030-01-05T12:01:00Z", "2030-01-05T12:02:00Z"]
    assert SS.run(q, gw, SS.MIN_EVERY - 1, out, err) == 2 and "at least" in err[-1]


def test_cli_status(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    q, gw = FakeQueue([task("t50-a", sp=spec())]), FakeGateway(200, now=dt.datetime.now(dt.UTC))

    def svc(_env: Mapping[str, str]) -> ops.Services:
        return ops.Services(
            queue=lambda: cast(Any, q),
            public=lambda: cast(Any, None),
            campaigns=lambda: cast(Any, gw),
            store=lambda: cast(Any, None),
            project=lambda: "prove2me",
        )

    monkeypatch.setattr(ops, "services", svc)
    assert cli.main(["status", "--print"]) == 0 and gw.posted == []
    printed = capsys.readouterr().out
    check_status(printed[: printed.rindex("}") + 1], dt.datetime.now(dt.UTC))
    assert cli.main(["status"]) == 0 and len(gw.posted) == 1
    monkeypatch.setattr(ops, "services", ops.Services.from_env)
    monkeypatch.delenv("P2M_GATEWAY", raising=False)
    assert cli.main(["status"]) == 2 and "P2M_GATEWAY" in capsys.readouterr().err
