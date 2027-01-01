# SPDX-License-Identifier: Apache-2.0
"""The replenisher (`p2m-replenish`, replenish/): the trigger over recorded queues, the hold, the policy, and whole runs
against a fake gateway and store, with the selection (`p2m-select auto`, recorded rechecks) and the poster real.

The world is test_auto's: a synthetic catalog, the fixture register and a task list where t35 ran and finished, so the
next trial is t36."""

from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import io
import json
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from email.message import Message
from pathlib import Path
from typing import Any, cast

import pytest
from aisathome_harness.queue import Reply
from test_auto import NOW, World, gone, rules, tid

from prove2me_agent.replenish import cli as rcli
from prove2me_agent.replenish import gw
from prove2me_agent.replenish import policy as RP
from prove2me_agent.replenish import run as R
from prove2me_agent.replenish import trigger as T
from prove2me_agent.runtime import cli as runtime_cli
from prove2me_agent.runtime.post import command as PC
from prove2me_agent.runtime.store import DirStore
from prove2me_agent.runtime.submit import SUBMIT_KIND
from prove2me_agent.selection import auto
from prove2me_agent.selection import campaignreg as CR
from prove2me_agent.selection import cli as select_cli

Json = dict[str, Any]
T0 = dt.datetime(2000, 1, 8, 9, 0, tzinfo=dt.UTC)
LIMITS = T.Limits(lead_h=12, max_open_trials=3, max_posts_per_day=2, fallback_factor=2)


def z(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def tk(tid: str, trial: str, leaf: str, state: str = "done", end: dt.datetime | None = None) -> Json:
    return {
        "id": tid,
        "state": state,
        "labels": {"trial": trial, "leaf": leaf},
        "finished_at": z(end) if end is not None and state != "queued" else None,
        "updated_at": z(end or T0),
    }


def buckets(hours: int, slots: float, open_tasks: float = 5) -> list[Json]:
    return [
        {
            "start": (T0 - dt.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%MZ"),
            "science_slots": {"avg": slots},
            "open_tasks": {"avg": open_tasks},
        }
        for h in range(1, hours + 1)
    ]


def pressure(slots: int, bs: list[Json] | None = None, limit: str = "queue_empty") -> Json:
    return {"now": {"science_slots": slots, "slots": slots, "limit": limit}, "buckets": bs or []}


def draining(open_leaves: int, done_per_hour: int, hours: int = 72) -> list[Json]:
    """A trial with `open_leaves` leaves running and `done_per_hour` leaves finished in each of the last hours."""
    out = [tk(f"t9-p2m-o{i:04d}-s1", "t9", f"p2m-o{i:04d}", "leased") for i in range(open_leaves)]
    k = 0
    for h in range(hours):
        for _ in range(done_per_hour):
            end = T0 - dt.timedelta(hours=h, minutes=30)
            out.append(tk(f"t8-p2m-d{k:05d}-s1", "t8", f"p2m-d{k:05d}", "done", end))
            k += 1
    return out


# ---------------------------------------------------------------------- the trigger


def test_an_empty_queue_posts() -> None:
    t = T.compute([], pressure(4), now=T0, limits=LIMITS)
    assert t.decision == "post" and t.reason == "no open leaves" and t.unfinished == 0


def test_a_draining_trial_posts_once_its_lead_is_short() -> None:
    bs = buckets(72, 4)
    long = T.compute(draining(60, 1), pressure(4, bs), now=T0, limits=LIMITS)
    assert long.per_slot_source.startswith("learned") and long.per_slot == pytest.approx(0.25)
    assert long.rate_projected == pytest.approx(1.0) and long.rate_measured == pytest.approx(1.0)
    assert long.decision == "wait" and long.lead_h == pytest.approx(60.0)
    short = T.compute(draining(10, 1), pressure(4, bs), now=T0, limits=LIMITS)
    assert short.decision == "post" and short.lead_h == pytest.approx(10.0)


def test_a_models_and_a_benchs_leaves_do_not_count_toward_the_lead() -> None:
    """Tasks the runners' pool does not serve (a `model` label, a model arm's bench) are no leaves: neither open nor
    finished. A scaffold arm's bench runs on the runners' model and counts."""
    bs = buckets(72, 4)
    base = draining(10, 1)
    muse = tk("bench-t9-mu-p2m-b00001-s1", "bench-t9-mu", "p2m-b00001", "leased")
    arm = tk("bench-t9-mub-p2m-b00002-s1", "bench-t9-mub", "p2m-b00002", "queued")
    labelled = tk("t9-p2m-m00001-s1", "t9", "p2m-m00001", "queued")
    labelled["labels"]["model"] = "agent-muse"
    done = tk("bench-t9-mu-p2m-b00003-s1", "bench-t9-mu", "p2m-b00003", "done", T0 - dt.timedelta(minutes=10))
    extra = [muse, *(dict(muse, id=f"{muse['id']}-h0{i}") for i in range(3)), arm, labelled, done]
    without = T.compute(base, pressure(4, bs), now=T0, limits=LIMITS)
    t = T.compute([*base, *extra], pressure(4, bs), now=T0, limits=LIMITS)
    assert (t.unfinished, t.rate_measured, t.lead_h) == (without.unfinished, without.rate_measured, without.lead_h)
    assert t.decision == "post" and t.outside_pool == 3  # three leaves: the bench's (four tasks), the arm, the model's
    assert t.reason == without.reason + "; 3 open leaves of a model or a bench left out"
    assert without.outside_pool == 0 and "left out" not in without.reason
    assert T.open_trials([*base, *extra]) == ["t9"]
    scaffold = tk("bench-t9-v28-p2m-b00004-s1", "bench-t9-v28", "p2m-b00004", "queued")
    with_arm = T.compute([*base, *extra, scaffold], pressure(4, bs), now=T0, limits=LIMITS)
    assert with_arm.unfinished == without.unfinished + 1 and with_arm.outside_pool == 3


def test_doubled_nodes_raise_the_rate_at_once() -> None:
    bs = buckets(72, 4)
    before = T.compute(draining(20, 1), pressure(4, bs), now=T0, limits=LIMITS)
    after = T.compute(draining(20, 1), pressure(8, bs), now=T0, limits=LIMITS)
    assert before.decision == "wait" and before.lead_h == pytest.approx(20.0)
    assert after.rate_projected == pytest.approx(2.0) and after.rate_measured == pytest.approx(1.0)
    assert after.decision == "post" and after.lead_h == pytest.approx(10.0)


def test_with_no_rate_the_slots_decide() -> None:
    # no node online and nothing finished: post only while fewer than fallback x max(slots, 1) leaves are open
    few = T.compute(draining(1, 0), pressure(0), now=T0, limits=LIMITS)
    many = T.compute(draining(5, 0), pressure(0), now=T0, limits=LIMITS)
    assert few.lead_h is None and few.decision == "post" and few.reason.startswith("no rate; 1 open leaves < 2")
    assert many.decision == "wait"


def test_a_capacity_collapse_is_reported_not_rushed() -> None:
    bs = buckets(72, 4)
    t = T.compute(draining(30, 1), pressure(1, bs, limit="pilots_busy"), now=T0, limits=LIMITS)
    assert t.decision == "wait" and "capacity-bound (pilots_busy)" in t.reason and t.limit == "pilots_busy"


def test_too_little_history_uses_the_prior() -> None:
    t = T.compute(draining(3, 0), pressure(2, buckets(3, 2)), now=T0, limits=LIMITS)
    assert t.per_slot_source.startswith("prior") and t.per_slot == T.PRIOR_PER_SLOT
    assert t.rate_projected == pytest.approx(0.4)


def test_a_retried_outline_is_the_same_leaf() -> None:
    tasks = [
        tk("t9-p2m-aaaaaa-s1", "t9", "p2m-aaaaaa", "done", T0 - dt.timedelta(hours=2)),
        tk("t9-p2m-aaaaaa-s2", "t9", "p2m-aaaaaa", "queued"),
        tk("t9-p2m-aaaaaa-s2-h01", "t9", "p2m-aaaaaa", "leased"),
        tk("t9-p2m-bbbbbb-s1", "t9", "p2m-bbbbbb", "done", T0 - dt.timedelta(hours=1)),
        tk("t9-p2m-bbbbbb-s2", "t9", "p2m-bbbbbb", "done", T0 - dt.timedelta(minutes=10)),
    ]
    lv = T.leaves(tasks)
    assert len(lv) == 2 and lv[("t9", "p2m-aaaaaa")].open and not lv[("t9", "p2m-bbbbbb")].open
    assert lv[("t9", "p2m-bbbbbb")].end == T0 - dt.timedelta(minutes=10, seconds=-0.123456)
    t = T.compute(tasks, pressure(1), now=T0, limits=LIMITS)
    assert t.unfinished == 1 and t.rate_measured == pytest.approx(1 / 6, abs=1e-3)


def test_the_limits_hold_whatever_the_lead() -> None:
    tasks = [tk(f"t{n}-p2m-a{n:05d}-s1", f"t{n}", f"p2m-a{n:05d}", "queued") for n in (7, 8)]
    t = T.compute(tasks, pressure(4), now=T0, limits=LIMITS, preparing=["t9"])
    assert t.decision == "wait" and t.reason.startswith("3 unfinished trials (max 3)")
    t = T.compute([], pressure(4), now=T0, limits=LIMITS, posts_24h=2)
    assert t.decision == "wait" and t.reason.startswith("2 replenisher posts in 24 h")


def test_gateway_times_parse() -> None:
    assert T.parse_time("2026-11-12T15:52:29.948047349Z") == dt.datetime(2026, 11, 12, 15, 52, 29, 948047, dt.UTC)
    assert T.parse_time("2026-11-28T10:00Z") == dt.datetime(2026, 11, 28, 10, 0, tzinfo=dt.UTC)
    assert T.parse_time("soon") is None and T.parse_time(None) is None


# ---------------------------------------------------------------------- the hold and the policy


def test_a_hold_holds_until_its_time() -> None:
    assert R.parse_hold("", T0) is None and R.parse_hold(None, T0) is None
    assert R.parse_hold("disk full", T0) == R.Hold("disk full", None)
    h = R.parse_hold("upgrade until=2000-01-09T00:00:00Z", T0)
    assert h is not None and h.reason == "upgrade" and h.until == dt.datetime(2000, 1, 9, tzinfo=dt.UTC)
    assert R.parse_hold("upgrade until=2000-01-08", T0) is None  # past: no hold
    bad = R.parse_hold("upgrade until=tomorrow", T0)
    assert bad is not None and bad.until is None and "not a time" in bad.reason


def policy_doc(
    tmp: Path, approved: str | None = "standing OK for the test", expires: str | None = "2999-12-31", **over: Any
) -> Json:
    return {
        "schema": RP.SCHEMA,
        "approval": {"approved": approved, "by": "the maintainer", "expires": expires},
        "limits": {"lead_h": 12, "max_open_trials": 2, "max_posts_per_day": 2},
        "selection": json.loads(rules(tmp, **over).read_text()),
    }


def write_policy(tmp: Path, **kw: Any) -> Path:
    p = tmp / "policy.json"
    p.write_text(json.dumps(policy_doc(tmp, **kw), indent=1))
    return p


def test_an_approval_covers_nothing_when_null_unbounded_or_expired(tmp_path: Path) -> None:
    day = dt.date(2000, 1, 8)
    assert RP.load(write_policy(tmp_path)).approval_problem(day) is None
    assert "not approved" in str(RP.load(write_policy(tmp_path, approved=None)).approval_problem(day))
    assert "no expiry" in str(RP.load(write_policy(tmp_path, expires=None)).approval_problem(day))
    assert "expired on 2000-01-07" in str(RP.load(write_policy(tmp_path, expires="2000-01-07")).approval_problem(day))


def test_a_policy_that_is_not_right_is_refused(tmp_path: Path) -> None:
    d = policy_doc(tmp_path)
    d["limits"]["max_open_trials"] = 0
    (tmp_path / "p.json").write_text(json.dumps(d))
    with pytest.raises(RP.PolicyError, match="limits/max_open_trials"):
        RP.load(tmp_path / "p.json")
    d = policy_doc(tmp_path)
    d["selection"]["size"] = 99
    (tmp_path / "p.json").write_text(json.dumps(d))
    with pytest.raises(RP.PolicyError, match="selection"):
        RP.load(tmp_path / "p.json")


@pytest.fixture
def w(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.delenv("P2M_API_KEY", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return World(tmp_path)


def written_root(w: World) -> Path:
    """A root `auto` wrote under the test policy's own rules (its rules file is the policy's selection, as a run
    writes it), so the policy's provenance check holds."""
    rules_file = w.tmp / "policy-rules.json"
    rules_file.write_bytes(RP.load(write_policy(w.tmp)).rules_bytes)
    argv = w.argv("--replay", "--recheck-from", str(w.recorded()), "--trial", "36", rules_path=rules_file)
    assert select_cli.main(argv) == 0
    return w.out


def test_the_policy_covers_the_plans_its_rules_make_and_nothing_else(w: World, tmp_path: Path) -> None:
    root = written_root(w)
    pol = RP.load(write_policy(tmp_path))
    main = cast(Json, json.loads((root / "plans" / "t36-mh.json").read_text()))
    cal = cast(Json, json.loads((root / "plans" / "t36.json").read_text()))
    assert RP.plan_problems(main, pol, "p2m-v17") == [] and RP.plan_problems(cal, pol, None) == []
    assert RP.plan_problems(main, pol, "p2m-v18") == ["kind p2m-v18, the policy's is p2m-v17"]
    loose = {**main, "blocks": [{**b, "case_cap": {"gpu_h": 9}} for b in main["blocks"]]}
    assert any("case cap 9" in x for x in RP.plan_problems(loose, pol, None))
    other = {**main, "scaffold": "v22", "pins": cal["pins"]}
    assert {"scaffold v22, the policy's is v28", "the plan's pins are not the policy's"} <= set(
        RP.plan_problems(other, pol, None)
    )
    big = {**main, "blocks": main["blocks"] * 3}
    assert any("leaves, the policy's size is 4" in x for x in RP.plan_problems(big, pol, None))
    assert any("calibration leaves" in x for x in RP.plan_problems({**cal, "blocks": cal["blocks"] * 2}, pol, None))


def test_the_poster_writes_the_standing_line_and_refuses_another(w: World, tmp_path: Path) -> None:
    root = written_root(w)
    pol_file = write_policy(tmp_path)
    pol = RP.load(pol_file)
    plan = cast(Json, json.loads((root / "plans" / "t36-mh.json").read_text()))
    settings = root / "trials" / "t36.json"
    dry = RP.apply(pol_file, plan, settings, kind=None, dry_run=True, out=lambda _m: None)
    assert dry != settings and json.loads(dry.read_text())["approved"] == pol.line()
    assert json.loads(settings.read_text())["approved"] is None  # a dry run leaves the trial's own file
    copy = RP.apply(pol_file, plan, settings, kind="p2m-v17", dry_run=False, out=lambda _m: None)
    assert json.loads(settings.read_text())["approved"] is None  # checked on a copy: written once the post passed
    RP.write_line(copy, settings, out=lambda _m: None)
    d = cast(Json, json.loads(settings.read_text()))
    assert d["approved"] == f"standing approval {pol.sha256[:12]}: standing OK for the test"
    assert d["decisions"][-1]["by"] == "standing approval"
    RP.apply(pol_file, plan, settings, kind=None, dry_run=False, out=lambda _m: None)  # the same line again: fine
    d["approved"] = "approved by hand"
    settings.write_text(json.dumps(d))
    with pytest.raises(RP.PolicyError, match="already has an approval line"):
        RP.apply(pol_file, plan, settings, kind=None, dry_run=False)


def test_the_poster_refuses_an_expired_policy(w: World, tmp_path: Path) -> None:
    root = written_root(w)
    pol_file = write_policy(tmp_path, expires="2001-01-01")
    plan = root / "plans" / "t36-mh.json"
    with pytest.raises(SystemExit, match="expired on 2001-01-01"):
        runtime_cli.main(["post", str(plan), "--policy", str(pol_file)])
    notes: list[str] = []
    o = PC.Options(
        plan=plan,
        trial_file=None,
        root=None,
        dry_run=True,
        allow_pii=False,
        no_bundle=True,
        show_spec=False,
        json_out=None,
        kind="p2m-v17",
        policy=pol_file,
    )
    assert PC.run(o, no_services(), out=notes.append) == 0
    assert any("expired" in n and "a real post refuses" in n for n in notes)


def no_services() -> PC.Services:
    def fail() -> Any:
        raise AssertionError("a dry run reaches no service")

    return PC.Services(queue=fail, store=fail, campaigns=fail, tasks=list)


# ---------------------------------------------------------------------- whole runs


class FakeApi:
    """The gateway: the public task list, campaigns and pressure; the campaign, priority and heartbeat writes."""

    def __init__(self, tasks: list[Json], press: Json, keyed: bool = True) -> None:
        self.tasks = tasks
        self.press = press
        self.campaigns: dict[str, Json] = {}
        self.priority: dict[str, int] = {}
        self.priority_puts: dict[str, list[Json]] = {}
        self.calls: list[tuple[str, str]] = []
        self.gets: list[str] = []
        self.taken_on_get: set[str] = set()  # another poster makes these between the list and the create
        self.taken_on_put: set[str] = set()  # ... or between the GET and the PUT (412)
        self.hide_tasks = False
        self.later_tasks: list[Json] = []  # posted by hand after the first task list: in every later list
        self.task_lists = 0
        self.fail_get: set[str] = set()  # campaigns whose GET answers 503
        self.fail_patch: set[str] = set()  # campaigns whose PATCH answers 503
        self.heartbeats: list[Json] = []  # the bodies sent
        self._keyed = keyed
        self.clock = T0

    @property
    def base(self) -> str:
        return "https://gw.example"

    @property
    def project(self) -> str:
        return "prove2me"

    @property
    def keyed(self) -> bool:
        return self._keyed

    def get(self, path: str) -> Json:
        self.gets.append(path)
        if path.startswith("/v1/tasks?"):
            self.task_lists += 1
            later = self.later_tasks if self.task_lists > 1 else []
            return {"tasks": [] if self.hide_tasks else [*self.tasks, *later], "next": None}
        if path.startswith("/v1/projects/prove2me/campaigns?"):
            return {"campaigns": sorted(self.campaigns.values(), key=lambda c: c["id"]), "next": None}
        if path.startswith("/v1/stats/pressure?"):
            return self.press
        raise AssertionError(path)

    def _other(self, cid: str) -> None:
        self.campaigns[cid] = {"id": cid, "status": "running", "labels": {"kind": "trial"}, "created_at": z(T0)}

    def call(
        self,
        method: str,
        path: str,
        body: Json | None = None,
        auth: bool = True,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, Json]:
        self.calls.append((method, path))
        if path == "/heartbeat":
            self.heartbeats.append(dict(body or {}))
            return 404, {"error": "no such route"}
        if path.startswith("/tasks/"):  # the project's own task GET (with the key, not cached)
            t = next((t for t in self.tasks if t["id"] == path[len("/tasks/") :]), None)
            return (200, {"task": t}) if t is not None else (404, {"error": "no such task"})
        parts = path.split("/")
        cid = parts[2]
        if len(parts) == 4:
            if method == "GET":
                p = self.priority.get(cid)
                return 200, {"priority": {"priority": p if p is not None else 0, "source": "p2m" if p else "none"}}
            self.priority_puts.setdefault(cid, []).append(dict(body or {}))
            self.priority[cid] = int((body or {}).get("priority") or 0)
            return 200, {"priority": {"priority": self.priority[cid], "source": "p2m"}}
        if method == "GET":
            if cid in self.fail_get:
                return 503, {"error": "unavailable"}
            if cid in self.taken_on_get:
                self.taken_on_get.discard(cid)
                self._other(cid)
            return (200, {"campaign": self.campaigns[cid]}) if cid in self.campaigns else (404, {"error": "none"})
        if method == "PUT":
            if headers and headers.get("If-None-Match") == "*" and cid in self.taken_on_put:
                self.taken_on_put.discard(cid)
                self._other(cid)
                return 412, {"error": "exists"}
            old = self.campaigns.get(cid, {})
            self.campaigns[cid] = {"created_at": old.get("created_at", z(self.clock)), **dict(body or {}), "id": cid}
            return (200 if old else 201), {"campaign": self.campaigns[cid]}
        if method == "PATCH":
            if cid in self.fail_patch:
                return 503, {"error": "unavailable"}
            self.campaigns[cid] = {**self.campaigns[cid], **(body or {})}
            return 200, {"campaign": self.campaigns[cid]}
        if method == "DELETE":
            return (200, {"deleted": cid}) if self.campaigns.pop(cid, None) else (404, {})
        raise AssertionError((method, path))


class Queue:
    def __init__(self, api: FakeApi, fail_after: int | None = None) -> None:
        self.api, self.fail_after, self.n = api, fail_after, 0

    def create(self, task: Json) -> Reply:
        self.api.calls.append(("POST", "/tasks"))  # the gateway's one event log: task creates in order with the rest
        self.n += 1
        if self.fail_after is not None and self.n > self.fail_after:
            return Reply(503, {"error": "busy"})
        ids = {t["id"] for t in self.api.tasks}
        if task["id"] in ids:
            return Reply(200, {"task": task})
        self.api.tasks.append({**task, "state": "queued"})
        return Reply(201, {"task": task})


class Env:
    def __init__(self, w: World, tmp: Path, *, keyed: bool = True) -> None:
        self.w = w
        self.api = FakeApi(w.tasks, pressure(4), keyed=keyed)
        self.store = DirStore(tmp / "store")
        self.queue = Queue(self.api)
        self.lines: list[str] = []
        self.policy = write_policy(tmp)
        self.runs = 0
        self.recorded: list[Path] = [w.recorded()]  # what the injected checker answers (a run that posts is live)
        self.before_post: Callable[[PC.Options], None] | None = None  # another poster, right before ours checks
        self.list_down_in_real_post = False  # the task list cannot be read by a real post

    def select(self, argv: list[str]) -> int:
        """The selection with an injected checker: a run that posts rechecks live, so the test answers its rechecks
        from recorded results (a dry run's argv is passed as it is)."""
        if "--dry-run" in argv or not self.recorded:
            return select_cli.main(argv)
        return select_cli.main([*argv, "--replay", *(x for f in self.recorded for x in ("--recheck-from", str(f)))])

    def post(self, o: PC.Options) -> int:
        if self.before_post is not None:
            self.before_post(o)
        sv = PC.Services(
            queue=lambda: self.queue,
            store=lambda: self.store,
            campaigns=lambda: self.api,
            tasks=lambda: self.listed(o),  # the gateway's list as it is now (the run read it earlier)
        )
        return PC.run(o, sv)

    def listed(self, o: PC.Options) -> list[Json]:
        if self.list_down_in_real_post and not o.dry_run:
            raise http.client.IncompleteRead(b"")
        return list(self.api.tasks)

    def args(self, **kw: Any) -> R.Args:
        self.runs += 1
        w = self.w
        base: Json = {
            "policy": self.policy,
            "catalog": w.catalog,
            "out": w.tmp / f"run{self.runs}",
            "registry": w.root / "leaves.jsonl",
            "selections": w.root / "raw",
            "run_id": f"run{self.runs}",
        }
        return R.Args(**{**base, **kw})

    def run(
        self, env: Mapping[str, str] | None = None, sleep: Callable[[float], None] | None = None, **kw: Any
    ) -> tuple[int, Json]:
        a = self.args(**kw)
        d = R.Deps(
            api=self.api,
            store=lambda: self.store,
            select=self.select,
            post=self.post,
            now=lambda: T0,
            say=self.lines.append,
            env=dict(env or {}),
            sleep=sleep or (lambda _s: None),
        )
        code = R.run(a, d)
        return code, cast(Json, json.loads((a.out / "replenish.json").read_text()))


@pytest.fixture
def env(w: World, tmp_path: Path) -> Env:
    return Env(w, tmp_path)


def test_a_run_posts_the_next_trial_campaign_first(env: Env, tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    code, rep = env.run({"GITHUB_STEP_SUMMARY": str(summary)})
    assert code == 0 and rep["decision"] == "post" and rep["trial"] == "t36", rep
    c = env.api.campaigns["t36"]
    assert c["status"] == "running" and c["title"] == "Trial 36"
    lb = c["labels"]
    assert lb["posted_by"] == "replenisher" and lb["run"] == "run1" and lb["plan_sha256"] == rep["post"]["plan_sha256"]
    # the approving policy and the day, for the writeback's approval line
    assert lb["approval"] == f"{hashlib.sha256(env.policy.read_bytes()).hexdigest()[:12]} 2000-01-08"
    key = lb["bundle"]
    assert key.startswith("env/replenish/sha256-") and env.store.get_or_none(key) is not None
    puts = [p for m, p in env.api.calls if m == "PUT" and p == "/campaigns/t36"]
    assert len(puts) >= 2  # preparing first, then running with its items
    # the campaign reserves the number before the first task exists (both in the one ordered event log)
    first_put = env.api.calls.index(("PUT", "/campaigns/t36"))
    first_task = env.api.calls.index(("POST", "/tasks"))
    assert first_put < first_task, env.api.calls[: first_task + 1]
    posted = [t for t in env.api.tasks if t["labels"].get("trial") == "t36"]
    assert len(posted) == rep["post"]["tasks"] == 5 and rep["post"]["read_back"]["missing"] == []
    assert {it["id"] for it in c["items"]} == {t["labels"]["leaf"] for t in posted}
    trial_file = env.w.out.parent / "run1" / "root-t36-run1" / "trials" / "t36.json"
    assert json.loads(trial_file.read_text())["approved"].startswith("standing approval ")
    line = env.lines[-2] if env.lines[-1].startswith("replenish: the gateway has no heartbeat") else env.lines[-1]
    assert line == rep["line"] and line.startswith("decision=post trial=t36 lead_h=0 unfinished=0 ")
    assert summary.read_text() == f"`{line}`\n"
    assert ("POST", "/heartbeat") in env.api.calls and "no heartbeat endpoint yet" in env.lines[-1]
    # the root is in the bundle, plans included, and unpacks to the same plans
    data = env.store.get_or_none(key)
    assert data is not None
    R.unpack_root(data, tmp_path / "x")
    assert R.plan_sha256(tmp_path / "x", R.plans_of(tmp_path / "x", "t36")) == lb["plan_sha256"]


def test_a_posted_trial_keeps_the_default_priority_like_a_hand_posted_one(env: Env) -> None:
    """No number below the running trials: an automatic trial runs in posting order, as a hand-posted one does."""
    env.api.campaigns["t35"] = {"id": "t35", "status": "running", "labels": {"kind": "trial"}, "created_at": z(T0)}
    env.api.priority["t35"] = 0
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "post" and rep["trial"] == "t36", rep
    assert env.api.priority.get("t36", 0) == 0 and "priority" not in rep["post"]
    # the poster's own record, as for a hand-posted trial: the class trial, no number
    puts = env.api.priority_puts["t36"]
    assert puts and all(p["class"] == "trial" and p.get("priority") is None for p in puts), puts
    assert ("GET", "/campaigns/t35/priority") not in env.api.calls


def test_a_run_with_a_release_stamps_every_task_it_posts(env: Env) -> None:
    key = "code-prove2me-agent-0123456789ab"
    code, rep = env.run(release=key)
    assert code == 0 and rep["decision"] == "post", rep
    posted = [t for t in env.api.tasks if t["labels"].get("trial") == "t36"]
    assert len(posted) == 5 and rep["post"]["read_back"]["missing"] == []
    assert {(t["spec"]["release"], t["spec"]["v"], t["spec"]["pins"]["spec"]) for t in posted} == {(key, 3, 3)}


@pytest.mark.parametrize(("first", "later"), [("code-prove2me-agent-0123456789ab", None), (None, "other-release")])
def test_a_resumed_trial_keeps_the_release_its_first_tasks_were_posted_with(
    env: Env, first: str | None, later: str | None
) -> None:
    """The run that finishes a partly posted trial was started with another release (or none): the tasks that are
    there cannot change, so the rest is posted as they were, and the log says so."""
    env.queue = Queue(env.api, fail_after=2)
    assert env.run(release=first)[0] == 1 and env.api.campaigns["t36"]["status"] == "preparing"
    env.queue = Queue(env.api)
    code, rep = env.run(release=later)
    assert code == 0 and rep["decision"] == "resume", rep
    posted = [t for t in env.api.tasks if t["labels"].get("trial") == "t36"]
    assert len(posted) == 5 and env.api.campaigns["t36"]["status"] == "running"
    assert {(t["spec"].get("release"), t["labels"].get("release"), t["spec"]["v"]) for t in posted} == {
        (first, first, 3 if first else 2)
    }
    was = f"release {first}" if first else "no release"
    now = f"release {later}" if later else "none"
    assert f"replenish: t36 was posted with {was}; it is finished with that, not this run's {now}" in env.lines
    # tasks that name two releases: nothing is guessed
    env.api.campaigns["t36"]["status"] = "preparing"
    posted[0]["labels"] = {**posted[0]["labels"], "release": "a-third"}
    code, rep = env.run(release=later)
    assert code == 1 and "its tasks do not name one release (2 values)" in rep["reason"]


TAKEN = "trial t36 was taken meanwhile; next run decides on fresh data"


def test_a_trial_number_someone_else_took_waits_for_the_next_run(env: Env) -> None:
    env.api.taken_on_get.add("t36")
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "wait" and rep["reason"] == TAKEN and rep["trial"] == "t36"
    assert env.api.campaigns["t36"]["labels"] == {"kind": "trial"}  # the other's, untouched
    assert list(env.api.campaigns) == ["t36"] and env.store.get_or_none(rep["post"]["bundle"]) is None
    assert not [t for t in env.api.tasks if t["labels"].get("trial") in ("t36", "t37")]
    assert not (env.w.tmp / "run1" / "root-t37-run1").exists()  # no second selection in the run


def test_a_bench_posted_by_hand_during_the_selection_takes_the_number(env: Env) -> None:
    """A hand-posted bench has tasks but no campaign: the task list read again before the create sees it."""
    env.api.later_tasks = [tk("bench-t36-mu-p2m-0000f1-s1", "bench-t36-mu", "p2m-0000f1", "queued")]
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "wait" and rep["reason"] == TAKEN and rep["trial"] == "t36"
    assert rep["post"]["taken"] == "by tasks posted meanwhile"
    assert "t36" not in env.api.campaigns and env.store.get_or_none(rep["post"]["bundle"]) is None


def test_a_412_on_the_create_waits_for_the_next_run(env: Env) -> None:
    env.api.taken_on_put.add("t36")
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "wait" and rep["reason"] == TAKEN
    assert "posted_by" not in env.api.campaigns["t36"]["labels"] and "t37" not in env.api.campaigns


def test_a_number_taken_by_a_trial_with_the_same_leaves_posts_none_of_them_twice(env: Env) -> None:
    """The other poster's t36 holds this run's leaves: the run posts nothing, and the next one, on fresh data, sees
    them taken and selects others."""
    env.api.taken_on_put.add("t36")
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "wait"
    chosen = json.loads((env.w.tmp / "run1" / "root-t36-run1" / "auto.json").read_text())
    leaves = [x["leaf"] for x in chosen["new"]]
    env.api.tasks += [tk(f"t36-{x}-s1", "t36", x, "queued") for x in leaves]  # the other's tasks: the same leaves
    env.api.campaigns["t36"]["status"] = "running"
    code, rep = env.run()
    t37 = {t["labels"]["leaf"] for t in env.api.tasks if t["labels"].get("trial") == "t37"}
    assert rep["trial"] == "t37" and not (t37 & set(leaves)), rep


def test_a_read_back_that_misses_tasks_is_an_error_and_stays_preparing(env: Env) -> None:
    real = env.api.call

    def hiding(method: str, path: str, *a: Any, **k: Any) -> tuple[int, Json]:
        if method == "GET" and path.startswith("/tasks/t36-"):
            env.api.calls.append((method, path))
            return 404, {"error": "no such task"}
        return real(method, path, *a, **k)

    env.api.call = hiding
    code, rep = env.run()
    assert code == 1 and rep["decision"] == "error" and "read back: 5 of 5 tasks of t36" in rep["reason"]
    assert env.api.campaigns["t36"]["status"] == "preparing" and rep["post"]["read_back"]["by"] == "task GET"


def test_with_a_key_the_read_back_does_not_trust_the_cached_list(env: Env) -> None:
    real = env.api.get

    def stale(path: str) -> Json:  # the public list is a snapshot from before the post
        if path.startswith("/v1/tasks?") and any(m == "PUT" for m, _ in env.api.calls):
            return {"tasks": [t for t in env.api.tasks if t["labels"].get("trial") != "t36"], "next": None}
        return real(path)

    env.api.get = stale
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "post" and rep["post"]["read_back"]["missing"] == [], rep
    assert len([p for m, p in env.api.calls if m == "GET" and p.startswith("/tasks/t36-")]) == 5


def test_without_a_key_the_read_back_reads_the_list_again(env: Env) -> None:
    env.api._keyed = False  # pyright: ignore[reportPrivateUsage]
    real = env.api.get
    stale_reads = [2]

    def cached(path: str) -> Json:  # two reads of the old snapshot after the post, then the fresh one
        if path.startswith("/v1/tasks?") and any(m == "PUT" for m, _ in env.api.calls) and stale_reads[0] > 0:
            stale_reads[0] -= 1
            return {"tasks": [t for t in env.api.tasks if t["labels"].get("trial") != "t36"], "next": None}
        return real(path)

    env.api.get = cached
    slept: list[float] = []
    code, rep = env.run(sleep=slept.append)
    assert code == 0 and rep["decision"] == "post", rep
    assert slept == [R.READBACK_STEP_S] * 2 and rep["post"]["read_back"]["by"] == "public list (20 s)"


def test_an_unapproved_policy_posts_nothing(env: Env, tmp_path: Path) -> None:
    env.policy = write_policy(tmp_path, approved=None)
    code, rep = env.run()
    assert code == 2 and rep["decision"] == "unapproved" and env.api.gets == []
    code, rep = env.run(dry_run=True)
    assert code == 0 and rep["decision"] == "post" and "dry run" in rep["reason"]
    assert env.api.campaigns == {} and [c for c in env.api.calls if c[0] != "GET"] == [("POST", "/heartbeat")]
    env.policy = write_policy(tmp_path, expires="1999-12-31")
    code, rep = env.run()
    assert code == 2 and "expired on 1999-12-31" in rep["reason"]


def test_a_hold_reads_nothing(env: Env) -> None:
    code, rep = env.run(hold="new runner image until=2000-01-09T12:00:00Z")
    assert code == 0 and rep["decision"] == "hold" and env.api.gets == []
    assert (
        rep["line"].startswith("decision=hold trial=- lead_h=- ")
        and 'reason="new runner image (until 2000-01-09T12:00Z)"' in rep["line"]
    )


SHORT_9 = "the new half is 5 short (5 of 10), 2 more retries fill part of it: 9 of 12 leaves"


def test_a_short_new_half_is_posted_with_retries_and_every_record_says_so(env: Env, tmp_path: Path) -> None:
    env.policy = write_policy(tmp_path, size=12, new=10, retries=2)
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "post" and rep["exit"] == 0, rep
    assert rep["reason"].startswith(f"t36 posted, SHORT ({SHORT_9}): ")
    assert f'reason="t36 posted, SHORT ({SHORT_9}): ' in rep["line"] and rep["line"] in env.lines
    assert rep["short"] | {"text": ""} == {
        "new": 5,
        "retries": 0,
        "retries_for_new": 2,
        "leaves": 9,
        "size": 12,
        "min_leaves": 6,
        "posts": True,
        "text": "",
    }
    # the poster took the plan under the policy: more retries than the retry half, in the new half's places
    posted = [t for t in env.api.tasks if t["labels"].get("trial") == "t36"]
    assert len(posted) == rep["post"]["tasks"] == 10 and env.api.campaigns["t36"]["status"] == "running"
    beat = env.api.heartbeats[-1]
    assert beat["decision"] == "post (new half 5 short)" and beat["reason"].startswith("t36 posted, SHORT (the new")
    # the counts a later reader needs, with the run's folder gone
    sel = rep["selection"]
    assert sel["new_half"]["chosen"] == 5 and sel["new_half"]["wanted"] == 10 and sel["shortfall"]["new"] == 5
    assert sel["recheck"]["request_budget"] == 100 and "easy_moderate_out" not in sel["pool"]
    assert sel["pool"]["moderate_hard"] == 2 and "supply" in sel


def test_a_full_trial_says_nothing_of_a_shortage(env: Env) -> None:
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "post" and "short" not in rep and "SHORT" not in rep["line"]
    assert env.api.heartbeats[-1]["decision"] == "post" and rep["selection"]["new_half"]["chosen"] == 2


def test_a_selection_that_makes_no_trial_is_short_not_a_crash(env: Env, tmp_path: Path) -> None:
    env.policy = write_policy(tmp_path, size=12, new=10, retries=2)
    env.recorded = [env.w.recorded(failed=gone(2, 3, 4, 5, 6))]  # one new leaf and four retries: under half of 12
    code, rep = env.run()
    assert code == 3 and rep["decision"] == "short" and rep["reason"].startswith("the new half is 9 short (1 of 10)")
    assert "under the 6 a trial is written with" in rep["reason"] and rep["short"]["posts"] is False
    assert env.api.campaigns == {} and "supply" in rep["selection"]
    assert rep["selection"]["new_half"]["failed_by_cause"] == {"no longer open": 5}
    assert env.api.heartbeats[-1]["decision"] == "short"


def test_trigger_only_reads_the_public_endpoints_only(w: World, tmp_path: Path) -> None:
    e = Env(w, tmp_path, keyed=False)
    e.policy = write_policy(tmp_path, approved=None)
    code, rep = e.run(trigger_only=True)
    assert code == 0 and rep["decision"] == "post" and rep["reason"] == "no open leaves (trigger only)"
    assert e.api.calls == [] and rep["policy"]["problem"].startswith("the policy is not approved")
    assert not (w.tmp / "run1" / "root-t36-run1").exists()


def test_a_preparing_campaign_with_no_task_is_voided_when_old_and_waited_on_when_young(env: Env) -> None:
    env.api.campaigns["t36"] = {
        "id": "t36",
        "status": "preparing",
        "labels": {"posted_by": "replenisher", "run": "old"},
        "created_at": z(T0 - dt.timedelta(minutes=30)),
    }
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "wait" and "being posted by run old" in rep["reason"]
    env.api.campaigns["t36"]["created_at"] = z(T0 - dt.timedelta(hours=3))
    code, rep = env.run()
    assert code == 0 and rep["voided"] == ["t36"] and rep["decision"] == "post" and rep["trial"] == "t37", rep
    old = env.api.campaigns["t36"]  # never deleted: finished, labelled, its number burned
    assert old["status"] == "finished" and old["labels"] == {"posted_by": "replenisher", "run": "old", "voided": "run2"}
    assert not [c for c in env.api.calls if c[0] == "DELETE"] and env.api.campaigns["t37"]["labels"]["run"] == "run2"
    code, rep = env.run()  # a voided campaign is neither resumed nor a post of the day
    assert "voided" not in rep and rep["preparing"] == []


@pytest.mark.parametrize("meanwhile", ["replaced", "voided by the other job"])
def test_two_jobs_voiding_the_same_campaign_never_touch_a_replacement(env: Env, meanwhile: str) -> None:
    labels = {"posted_by": "replenisher", "run": "old"}
    stale: Json = {
        "id": "t36",
        "status": "preparing",
        "labels": labels,
        "created_at": z(T0 - dt.timedelta(hours=3)),
    }
    env.api.campaigns["t36"] = dict(stale)
    after: Json = (
        {**stale, "labels": {"posted_by": "replenisher", "run": "other"}, "created_at": z(T0)}
        if meanwhile == "replaced"
        else {**stale, "status": "finished", "labels": {**labels, "voided": "other"}}
    )
    real = env.api.call
    swapped: list[bool] = []

    def racing(method: str, path: str, *a: Any, **k: Any) -> tuple[int, Json]:
        if method == "GET" and path == "/campaigns/t36" and not swapped:  # the other job acts between list and GET
            swapped.append(True)
            env.api.campaigns["t36"] = dict(after)
        return real(method, path, *a, **k)

    env.api.call = racing
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "wait" and "changed since it was read" in rep["reason"], rep
    assert env.api.campaigns["t36"] == after  # untouched
    assert not [c for c in env.api.calls if c[0] in ("DELETE", "PATCH")]


def test_a_run_works_from_the_policy_it_read_when_the_file_changes_under_it(env: Env, tmp_path: Path) -> None:
    read = env.policy.read_bytes()

    def deploy(_o: PC.Options) -> None:  # a deploy replaces the file between the selection and the post
        write_policy(env.policy.parent, approved="Standing approval: renewed.")

    env.before_post = deploy
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "post", rep
    assert env.policy.read_bytes() != read
    lb = env.api.campaigns["t36"]["labels"]
    assert lb["approval"] == f"{hashlib.sha256(read).hexdigest()[:12]} 2000-01-08"
    data = env.store.get_or_none(lb["bundle"])
    assert data is not None
    R.unpack_root(data, tmp_path / "x")
    assert (tmp_path / "x" / R.POLICY_COPY).read_bytes() == read
    trial = json.loads((env.w.out.parent / "run1" / "root-t36-run1" / "trials" / "t36.json").read_text())
    assert trial["approved"] == RP.standing_line(read)


def test_a_half_posted_trial_is_finished_from_its_bundle(env: Env) -> None:
    env.queue = Queue(env.api, fail_after=2)
    code, rep = env.run()
    assert code == 1 and rep["decision"] == "error" and env.api.campaigns["t36"]["status"] == "preparing"
    assert len([t for t in env.api.tasks if t["labels"].get("trial") == "t36"]) == 2
    # labelled when it was created, before its first task: the policy whose approval posts it
    first = env.api.campaigns["t36"]["labels"]["approval"]
    assert first == f"{hashlib.sha256(env.policy.read_bytes()).hexdigest()[:12]} 2000-01-08"
    env.queue = Queue(env.api)
    write_policy(env.policy.parent, approved="Standing approval: renewed.")  # a later policy finishes it
    code, rep = env.run()  # no selection: the plans come from the bundle
    assert code == 0 and rep["decision"] == "resume" and rep["trial"] == "t36", rep
    assert env.api.campaigns["t36"]["status"] == "running"
    assert len([t for t in env.api.tasks if t["labels"].get("trial") == "t36"]) == 5
    assert not (env.w.tmp / "run2" / "root-t37-run2").exists()
    assert env.api.campaigns["t36"]["labels"]["approval"] == first  # kept


def test_a_campaign_an_older_release_created_gets_the_finishing_runs_label(env: Env) -> None:
    env.queue = Queue(env.api, fail_after=2)
    assert env.run()[0] == 1
    del env.api.campaigns["t36"]["labels"]["approval"]  # as an older release created it
    env.queue = Queue(env.api)
    write_policy(env.policy.parent, approved="Standing approval: renewed.")
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "resume", rep
    want = hashlib.sha256(env.policy.read_bytes()).hexdigest()[:12]
    assert env.api.campaigns["t36"]["labels"]["approval"] == f"{want} 2000-01-08"


def test_a_resume_that_posts_no_task_keeps_the_first_runs_approval_label(env: Env) -> None:
    env.api.fail_patch.add("t36")  # every task posted and the items labelled; the campaign is not set running
    code, rep = env.run()
    assert code == 1 and env.api.campaigns["t36"]["status"] == "preparing", rep
    first = env.api.campaigns["t36"]["labels"]["approval"]
    assert first == f"{hashlib.sha256(env.policy.read_bytes()).hexdigest()[:12]} 2000-01-08"
    env.api.fail_patch.clear()
    write_policy(env.policy.parent, approved="Standing approval: renewed.")
    code, rep = env.run()  # every task is there: the renewed policy approves none of them
    assert code == 0 and rep["decision"] == "resume" and env.api.campaigns["t36"]["status"] == "running", rep
    assert env.api.campaigns["t36"]["labels"]["approval"] == first


def test_a_preparing_trial_whose_bundle_is_gone_is_an_error(env: Env) -> None:
    env.api.tasks.append(tk("t36-p2m-aaaaaa-s1", "t36", "p2m-aaaaaa", "queued"))
    env.api.campaigns["t36"] = {
        "id": "t36",
        "status": "preparing",
        "labels": {"posted_by": "replenisher", "bundle": "env/replenish/sha256-00/root.tar.gz"},
        "created_at": z(T0 - dt.timedelta(hours=3)),
    }
    code, rep = env.run()
    assert code == 1 and "is not in the store" in rep["reason"]


def test_the_cli_parses_every_flag(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[R.Args] = []

    def fake(a: R.Args, d: R.Deps) -> int:
        seen.append(a)
        return 0

    monkeypatch.setattr(R, "run", fake)
    monkeypatch.setenv("P2M_REPLENISH_HOLD", "")
    argv = ["run", "--policy", "p.json", "--catalog", "c", "--out", "o", "--trigger-only", "--hold", "x until=2001"]
    assert rcli.main([*argv, "--dry-run", "--taken-seed", "s.json", "--recheck-from", "a.json", "b.json"]) == 0
    a = seen[0]
    assert a.trigger_only and a.hold == "x until=2001" and a.taken_seed == Path("s.json")
    assert a.recheck_from == (Path("a.json"), Path("b.json")) and a.next_check_s == 3600
    assert a.release is None
    monkeypatch.setenv("P2M_REPLENISH_RELEASE", "code-prove2me-agent-0123456789ab")
    assert rcli.main(argv) == 0 and seen[1].release == "code-prove2me-agent-0123456789ab"
    assert rcli.main([*argv, "--release", "code-prove2me-agent-ba9876543210"]) == 0
    assert seen[2].release == "code-prove2me-agent-ba9876543210"


def test_the_client_reads_its_configuration(tmp_path: Path) -> None:
    c = gw.Client.from_env({})
    assert c.base == "https://api.aisathome.org" and c.project == "prove2me" and not c.keyed
    key = tmp_path / "k"
    key.write_text("secret\n")
    c = gw.Client.from_env({"P2M_GATEWAY": "https://gw.example/", "P2M_QUEUE_KEY": str(key)})
    assert c.base == "https://gw.example" and c.keyed
    with pytest.raises(OSError, match="no project key"):
        gw.Client.from_env({}).call("PUT", "/campaigns/t1", {})


def test_the_campaign_list_pages(tmp_path: Path) -> None:
    pages = {
        "/v1/projects/prove2me/campaigns?limit=200": {"campaigns": [{"id": "t2"}], "next": "t2"},
        "/v1/projects/prove2me/campaigns?limit=200&after=t2": {"campaigns": [{"id": "t1"}], "next": None},
    }
    api = FakeApi([], {})
    api.get = lambda path: pages[path]
    assert [c["id"] for c in gw.campaigns(api)] == ["t2", "t1"]
    assert R.next_trial([{"id": "t2"}, {"id": "bench-t9-v28"}], [{"labels": {"trial": "t5"}}]) == 10


def test_a_hand_posted_bench_burns_its_trial_number() -> None:
    """A bench posted by hand has tasks but no campaign; its number is a trial in the records."""
    camps: list[Json] = [{"id": "t60"}, {"id": "t59"}]
    bench = {"labels": {"trial": "bench-t61-mu", "leaf": "p2m-ed2003"}}
    assert R.next_trial(camps, [{"labels": {"trial": "t60"}}]) == 61
    assert R.next_trial(camps, [bench]) == 62
    assert R.next_trial(camps, [{"labels": {"trial": "bench-t61"}}, {"labels": {"trial": "xt70"}}]) == 61
    assert NOW.startswith("2000-01-08")


def test_the_example_policy_is_valid_and_not_approved() -> None:
    example = Path(__file__).resolve().parents[2] / "examples" / "replenish-policy.json"
    pol = RP.load(example)
    assert pol.approved is None and pol.approval_problem(dt.date(2000, 1, 1)) is not None
    auto_rules = json.loads((example.parent / "auto-rules.json").read_text())
    assert pol.raw["selection"] == auto_rules  # the same rules as p2m-select auto's example


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def test_the_client_sends_the_key_and_reads_errors(tmp_path: Path) -> None:
    key = tmp_path / "k"
    key.write_text("k-123\n")
    c = gw.Client("https://gw.example", "prove2me", key)
    sent: list[urllib.request.Request] = []
    answers: list[Any] = [
        _Resp(b'{"campaign": {"id": "t9"}}'),
        urllib.error.HTTPError("u", 412, "exists", Message(), io.BytesIO(b'{"error": "exists"}')),
        urllib.error.HTTPError("u", 502, "bad", Message(), io.BytesIO(b"<html>")),
        _Resp(b'{"tasks": []}'),
        urllib.error.HTTPError("u", 404, "none", Message(), io.BytesIO(b"")),
    ]

    def opener(req: urllib.request.Request, timeout: float) -> Any:
        sent.append(req)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    c._open = opener  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    assert c.call("PUT", "/campaigns/t9", {"status": "preparing"}, headers={"If-None-Match": "*"}) == (
        200,
        {"campaign": {"id": "t9"}},
    )
    r = sent[0]
    assert r.full_url == "https://gw.example/v1/projects/prove2me/campaigns/t9" and r.get_method() == "PUT"
    assert r.unredirected_hdrs["Authorization"] == "Bearer k-123" and r.get_header("If-none-match") == "*"
    assert c.call("PUT", "/campaigns/t9", {}) == (412, {"error": "exists"})
    assert c.call("GET", "/campaigns/t9", auth=False) == (502, {"error": "<html>"})
    assert "Authorization" not in sent[2].unredirected_hdrs
    assert c.get("/v1/tasks?project=prove2me") == {"tasks": []}
    with pytest.raises(OSError, match="HTTP 404"):
        c.get("/v1/stats/pressure?range=7d")


# ---------------------------------------------------------------------- the register on the gateway


def test_the_posted_items_carry_their_register_line_and_no_creator(env: Env) -> None:
    code, rep = env.run()
    assert code == 0 and rep["post"]["register_labels"] == 5
    items = {it["id"]: it for it in env.api.campaigns["t36"]["items"]}
    first = auto.leaf_of(tid(1))
    lb = items[first]["labels"]
    assert lb["theorem_id"] == tid(1) and lb["selection"] == "2000-01-08-t36" and lb["class"] == "easy"
    assert lb["source"] == "DemoA" and lb["orphan"] == "no" and lb["added"] == "2000-01-08"
    values = [v for it in items.values() for v in it["labels"].values()]
    assert all(len(v.encode()) <= 200 for v in values) and len(max(items.values(), key=len)["labels"]) <= 16
    assert not any("creator" in v for v in values)  # the fixture's rows are all by "creator-x"


def failed_t36(api: FakeApi) -> None:
    """t36's tasks end: each leaf's outline had two holes, the first proved, the second not; no leaf was proved."""
    holes: list[Json] = []
    for t in api.tasks:
        if t["labels"].get("trial") == "t36":
            t |= {"state": "done", "outcome": "outline", "model_min": 30.0, "finished_at": "2000-01-09T00:00:00Z"}
            t["labels"] = {**t["labels"], "hole_states": "1=open 2=open"}
            h = {**t, "id": t["id"] + "-h01", "outcome": "proved", "model_min": 10.0}
            holes += [h, {**h, "id": t["id"] + "-h02", "outcome": "unfinished"}]
    api.tasks += holes


def test_a_leaf_the_job_posted_and_that_failed_is_ranked_without_a_register_file(env: Env, tmp_path: Path) -> None:
    assert env.run()[0] == 0
    failed_t36(env.api)
    w = env.w
    camps = tmp_path / "campaigns.json"
    camps.write_text(json.dumps({"campaigns": list(env.api.campaigns.values())}))
    (tmp_path / "tasks2.json").write_text(json.dumps({"fetched": NOW, "tasks": env.api.tasks}))
    out = tmp_path / "next"
    argv = [
        "auto",
        "--rules",
        str(rules(tmp_path)),
        "--catalog",
        str(w.catalog),
        "--tasks",
        str(tmp_path / "tasks2.json"),
    ]
    argv += ["--out", str(out), "--campaigns", str(camps), "--trial", "37", "--now", NOW, "--dry-run"]
    assert select_cli.main(argv) in (0, 3)  # the new half may be short: the posted leaves are taken now
    rep = cast(Json, json.loads((out / "auto.json").read_text()))
    posted = {auto.leaf_of(tid(1)), auto.leaf_of(tid(2))}
    assert posted <= set(rep["register_from_campaigns"])
    ranked = {o["leaf"]: o for o in rep["retry_order"]}
    assert posted <= set(ranked), ranked
    assert all(ranked[x]["trials"] == ["t36"] and ranked[x]["frac"] == 0.5 for x in posted)


def as_retries(recorded: Path, leaves: set[str], dest: Path) -> Path:
    """The recorded recheck's items of `leaves`, as the retry half rechecks them (a later file wins)."""
    doc = cast(Json, json.loads(recorded.read_text()))
    doc["items"] = [{**x, "half": "failed 2000-01-08-t36"} for x in doc["items"] if x["leaf_id"] in leaves]
    dest.write_text(json.dumps(doc))
    return dest


def test_the_next_run_retries_it_from_its_bundle(env: Env, tmp_path: Path) -> None:
    assert env.run()[0] == 0
    failed_t36(env.api)
    posted = {auto.leaf_of(tid(1)), auto.leaf_of(tid(2))}
    third = auto.leaf_of(tid(3))  # the third DemoA leaf, taken elsewhere: the new half has no DemoA leaf to block them
    env.api.tasks.append({"id": f"t30-{third}-s1", "state": "done", "labels": {"trial": "t30", "leaf": third}})
    rec = env.w.recorded()
    env.recorded = [rec, as_retries(rec, posted, tmp_path / "retry.json")]
    code, rep = env.run()
    assert code == 0 and rep["trial"] == "t37", rep
    assert rep["selections_from_bundles"] == ["2000-01-08-t36"]
    root = env.w.tmp / "run2" / "root-t37-run2"
    picked = json.loads((root / "auto.json").read_text())
    retried = [y["leaf"] for y in picked["retries"]]
    assert set(retried) & {auto.leaf_of(tid(1)), auto.leaf_of(tid(2))}, picked["retry_skipped"]
    assert (root / "raw" / "2000-01-08-t36" / "selection.json").is_file()
    t37 = [t for t in env.api.tasks if t["labels"].get("trial") == "t37"]
    assert any(t["labels"]["selection"] == "2000-01-08-t36" for t in t37)


def test_the_register_file_wins_over_a_campaign(tmp_path: Path) -> None:
    line = {"id": "p2m-abcdef", "theorem_id": tid(9), "theorem": "X.y", "selection": "s1", "added": "2000-01-01"}
    camp = {
        "id": "t9",
        "created_at": "2000-01-02",
        "items": [{"id": "p2m-abcdef", "labels": {**line, "selection": "s2"}}],
    }
    other = {"id": "p2m-123456", "labels": {"theorem_id": tid(10), "selection": "s3"}}
    bad = {"id": "p2m-777777", "labels": {"theorem_id": "not-a-uuid", "selection": "s3"}}
    lines = CR.lines([camp, {"id": "t10", "created_at": "2000-01-03", "items": [other, bad, {"id": "C07"}]}])
    assert [x["id"] for x in lines] == ["p2m-abcdef", "p2m-123456"]
    text, added = CR.merge(json.dumps(line) + "\n", lines)
    assert added == ["p2m-123456"] and text.count("\n") == 2 and '"s2"' not in text
    assert CR.register_labels({"theorem": "a" * 300, "theorem_id": tid(1)}, cls=None, orphan=True) == {
        "theorem_id": tid(1),
        "orphan": "yes",
    }


TRIGGER_ONLY = """
import importlib.abc, sys

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "aisathome_harness" or name.startswith("aisathome_harness."):
            raise ImportError("blocked: " + name)
        return None

sys.meta_path.insert(0, Block())
from prove2me_agent.replenish import cli, gw

class Api:
    base, project, keyed = "https://gw.example", "prove2me", False

    def get(self, path):
        if path.startswith("/v1/tasks?"):
            return {"tasks": [], "next": None}
        if "/campaigns?" in path:
            return {"campaigns": [], "next": None}
        return {"now": {"science_slots": 2}, "buckets": []}

    def call(self, *a, **k):
        raise AssertionError("a trigger-only run writes nothing")

gw.Client.from_env = staticmethod(lambda env=None: Api())
code = cli.main(["run", "--trigger-only", "--policy", sys.argv[1], "--out", sys.argv[2]])
assert "aisathome_harness" not in sys.modules, "the harness was imported"
sys.exit(code)
"""


def test_trigger_only_needs_neither_the_harness_nor_a_catalog(tmp_path: Path) -> None:
    pol = write_policy(tmp_path, approved=None)
    r = subprocess.run(
        [sys.executable, "-c", TRIGGER_ONLY, str(pol), str(tmp_path / "out")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert r.returncode == 0, r.stderr
    assert "decision=post trial=- lead_h=0 unfinished=0" in r.stdout and "(trigger only)" in r.stdout


def test_a_run_that_selects_needs_the_catalog(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as e:
        rcli.main(["run", "--policy", str(write_policy(tmp_path)), "--out", str(tmp_path / "o")])
    assert e.value.code == 2


def test_recorded_rechecks_are_for_dry_runs_only(env: Env, tmp_path: Path) -> None:
    rec = env.w.recorded()
    code, rep = env.run(recheck_from=(rec,))
    assert code == 1 and rep["decision"] == "error" and "only with --dry-run" in rep["reason"]
    t36 = lambda: [t for t in env.api.tasks if t["labels"].get("trial") == "t36"]  # noqa: E731
    assert env.api.campaigns == {} and t36() == []
    code, rep = env.run(recheck_from=(rec,), dry_run=True)
    assert code == 0 and rep["decision"] == "post" and "would be posted (dry run)" in rep["reason"]
    assert env.api.campaigns == {} and t36() == []
    argv = ["run", "--policy", str(env.policy), "--catalog", "c", "--out", str(tmp_path / "o"), "--recheck-from", "a"]
    with pytest.raises(SystemExit) as e:
        rcli.main(argv)
    assert e.value.code == 2


def test_a_failed_register_label_write_stays_preparing_and_the_next_run_finishes_it(env: Env) -> None:
    real = env.api.call
    failed: list[str] = []

    def refusing(
        method: str, path: str, body: Json | None = None, auth: bool = True, headers: Mapping[str, str] | None = None
    ) -> tuple[int, Json]:
        items = cast(list[Json], (body or {}).get("items") or [])
        if method == "PUT" and not failed and any("theorem_id" in it.get("labels", {}) for it in items):
            failed.append(path)
            env.api.calls.append((method, path))
            return 503, {"error": "busy"}
        return real(method, path, body, auth, headers)

    env.api.call = refusing
    code, rep = env.run()
    assert failed == ["/campaigns/t36"]
    assert code == 1 and rep["decision"] == "error" and "register labels were not written" in rep["reason"], rep
    c = env.api.campaigns["t36"]
    assert c["status"] == "preparing" and not any("theorem_id" in it["labels"] for it in c["items"])
    assert len([t for t in env.api.tasks if t["labels"].get("trial") == "t36"]) == 5
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "resume" and rep["trial"] == "t36", rep
    c = env.api.campaigns["t36"]
    assert c["status"] == "running" and rep["post"]["register_labels"] == 5
    assert all("theorem_id" in it["labels"] for it in c["items"])


# ---------------------------------------------------------------------- the review's fixes


def subdir(tmp: Path, name: str) -> Path:
    (tmp / name).mkdir(exist_ok=True)
    return tmp / name


def test_nothing_reaches_the_store_before_the_root_passed_the_personal_data_screen(env: Env) -> None:
    sel = env.w.root / "raw" / "2000-01-05-t35mh" / "selection.json"  # an earlier selection the root copies
    doc = cast(Json, json.loads(sel.read_text()))
    doc["leaves"][-1]["row"] = {**doc["leaves"][-1].get("row", {}), "note": "write to someone@example.org"}
    sel.write_text(json.dumps(doc))
    code, rep = env.run()
    assert code == 1 and rep["decision"] == "error" and "looks like personal data" in rep["reason"], rep
    assert any("raw/2000-01-05-t35mh/selection.json" in h for h in rep["post"]["personal_data"])
    assert env.api.campaigns == {} and [c for c in env.store.calls if c[0] != "get"] == []
    assert not [t for t in env.api.tasks if t["labels"].get("trial") == "t36"]


def test_the_standing_approval_checks_every_block_and_who_wrote_the_plans(w: World, tmp_path: Path) -> None:
    root = written_root(w)
    pol = RP.load(write_policy(tmp_path))
    main = cast(Json, json.loads((root / "plans" / "t36-mh.json").read_text()))
    retry = next(b for b in main["blocks"] if b["lane"] == "continuation")
    probe = {**retry, "leaves": ["p2m-c88438"], "classes": {"p2m-c88438": "moderate-hard"}, "probe": True}
    bad = RP.plan_problems({**main, "blocks": [*main["blocks"], probe]}, pol, None)
    assert "block key 'probe': the policy's rules never write it" in bad
    assert any("retries, the policy's are" in x for x in bad)
    # what the selection never writes is refused too: no new leaf, or under half the size
    only_retries = [b for b in main["blocks"] if b["lane"] == "continuation"]
    assert any(
        "a new leaf and at least 2 leaves" in x for x in RP.plan_problems({**main, "blocks": only_retries}, pol, None)
    )
    one = [b for b in main["blocks"] if b["lane"] == "default"][:1]
    assert any("1 new of 1 leaves" in x for x in RP.plan_problems({**main, "blocks": one}, pol, None))
    moved = [{**b, "lane": "hard"} if b["lane"] == "default" else b for b in main["blocks"]]
    assert any("not the rules' hard lane" in x for x in RP.plan_problems({**main, "blocks": moved}, pol, None))
    assert any("plan key 'probe'" in x for x in RP.plan_problems({**main, "probe": True}, pol, None))
    settings = cast(Json, json.loads((root / "trials" / "t36.json").read_text()))
    assert RP.provenance_problems(pol, settings, root) == []
    other_file = write_policy(subdir(tmp_path, "x"), size=5, new=3)
    assert len(RP.provenance_problems(RP.load(other_file), settings, root)) == 2  # other rules: both records say so
    with pytest.raises(RP.PolicyError, match="not written by p2m-select auto"):
        RP.apply(other_file, main, root / "trials" / "t36.json", kind=None, dry_run=True)


def test_a_refused_post_leaves_no_approval_line(w: World, tmp_path: Path) -> None:
    root = written_root(w)
    settings = root / "trials" / "t36.json"
    d = cast(Json, json.loads(settings.read_text()))
    d["plan"] = {**d["plan"], "steps": d["plan"]["steps"] + 1}  # the settings no longer make the plan
    settings.write_text(json.dumps(d))
    o = PC.Options(
        plan=root / "plans" / "t36-mh.json",
        trial_file=None,
        root=root,
        dry_run=False,
        allow_pii=False,
        no_bundle=True,
        show_spec=False,
        json_out=None,
        kind="p2m-v17",
        policy=write_policy(tmp_path),
    )
    with pytest.raises(SystemExit, match="the plan differs"):
        PC.run(o, no_services(), out=lambda _m: None)
    assert json.loads(settings.read_text())["approved"] is None


def test_the_post_limits_are_read_again_right_before_the_create(env: Env, tmp_path: Path) -> None:
    doc = policy_doc(tmp_path)
    doc["limits"]["max_posts_per_day"] = 1
    env.policy.write_text(json.dumps(doc))
    real = env.api.get
    reads = [0]

    def another_run_posts(path: str) -> Json:
        if "/campaigns?" in path:
            reads[0] += 1
            if reads[0] == 2:  # between this run's first read and its create
                env.api.campaigns["t36"] = {
                    "id": "t36",
                    "status": "preparing",
                    "labels": {"posted_by": "replenisher", "run": "other"},
                    "created_at": z(T0),
                }
        return real(path)

    env.api.get = another_run_posts
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "wait", rep
    assert rep["reason"].startswith("1 replenisher posts in 24 h (max 1) on a fresh read")
    assert env.api.campaigns["t36"]["labels"]["run"] == "other" and list(env.api.campaigns) == ["t36"]


def test_a_resumed_trial_is_checked_against_the_policy_it_was_posted_under(env: Env, tmp_path: Path) -> None:
    env.queue = Queue(env.api, fail_after=2)
    assert env.run()[0] == 1
    env.queue = Queue(env.api)
    v22 = {"scaffold": "v22", "harness_min": "0.4.1", "statement_index": "627eb1723e31"}
    changed = write_policy(subdir(tmp_path, "new"), scaffold="v22", pins=v22)
    assert RP.load(changed).rules.scaffold == "v22"
    env.policy = write_policy(subdir(tmp_path, "revoked"), approved=None, scaffold="v22", pins=v22)
    code, rep = env.run()  # a revoked approval resumes nothing
    assert code == 2 and rep["decision"] == "unapproved" and env.api.campaigns["t36"]["status"] == "preparing"
    env.policy = changed
    code, rep = env.run()  # another scaffold now: the old trial is still finished under its own policy
    assert code == 0 and rep["decision"] == "resume" and env.api.campaigns["t36"]["status"] == "running", rep
    trial_file = env.w.tmp / "run3" / "resume-t36-run3" / "trials" / "t36.json"
    assert json.loads(trial_file.read_text())["approved"] == RP.load(changed).line()


def test_a_short_run_leaves_nothing_that_blocks_the_next(env: Env, tmp_path: Path) -> None:
    out = tmp_path / "same-out"
    good = env.policy
    env.policy = write_policy(subdir(tmp_path, "s"), size=12, new=10)
    env.recorded = [env.w.recorded(failed=gone(1, 2, 3, 4, 5, 6))]  # no new leaf: no trial
    code, rep = env.run(out=out)
    assert code == 3 and rep["decision"] == "short" and (out / "root-t36-run1" / "auto.json").is_file()
    env.policy, env.recorded = good, [env.w.recorded()]
    code, rep = env.run(out=out)
    assert code == 0 and rep["decision"] == "post" and (out / "root-t36-run2" / "plans").is_dir(), rep


def test_an_explicit_zero_of_science_slots_is_zero() -> None:
    assert T.slots_of({"science_slots": 0, "slots": 10}) == 0
    assert T.slots_of({"science_slots": {"avg": 0}, "slots": {"avg": 10}}) == 0
    assert T.slots_of({"slots": 10}) == 10
    t = T.compute(draining(10, 1), {"now": {"science_slots": 0, "slots": 10}, "buckets": []}, now=T0, limits=LIMITS)
    assert t.slots == 0 and t.rate_projected == 0


# ---------------------------------------------------------------------- the follow-ups


def test_a_trigger_only_run_with_a_key_sends_nothing_authenticated(env: Env) -> None:
    """A trigger-only run promises public reads only: no heartbeat, though a key is set (the scheduled poster's
    heartbeat is not overwritten by it)."""
    assert env.api.keyed
    code, rep = env.run(trigger_only=True)
    assert code == 0 and rep["decision"] == "post" and rep["reason"] == "no open leaves (trigger only)"
    assert env.api.calls == [] and not any("heartbeat" in x for x in env.lines)


@pytest.mark.parametrize("where", ["earlier trial's bundle", "resumed trial's bundle"])
def test_a_bundle_that_does_not_unpack_ends_the_run_with_a_decision(env: Env, where: str) -> None:
    if where == "resumed trial's bundle":
        env.queue = Queue(env.api, fail_after=2)  # t36 stays preparing, with tasks: the next run resumes it
        assert env.run()[0] == 1
        env.queue = Queue(env.api)
    else:
        assert env.run()[0] == 0
        failed_t36(env.api)  # t36 ran and failed: the next run reads its bundle for the retry half
    key = env.api.campaigns["t36"]["labels"]["bundle"]
    stored = env.store.root / key
    good = stored.read_bytes()
    stored.write_bytes(good[: len(good) // 2])  # a truncated tar.gz
    code, rep = env.run()
    assert code == 1 and rep["decision"] == "error", rep
    assert f"bundle {key} does not unpack" in rep["reason"]
    assert rep["line"] in env.lines and rep["line"].startswith("decision=error ")
    assert (env.w.tmp / "run2" / "replenish.json").is_file()
    assert not [t for t in env.api.tasks if t["labels"].get("trial") == "t37"] and "t37" not in env.api.campaigns


def test_an_approval_names_who_gave_it(tmp_path: Path) -> None:
    for by in (None, "", "   "):
        d = policy_doc(tmp_path)
        d["approval"]["by"] = by
        (tmp_path / "p.json").write_text(json.dumps(d))
        with pytest.raises(RP.PolicyError, match="approval/by"):
            RP.load(tmp_path / "p.json")
    d = policy_doc(tmp_path, approved=None)
    d["approval"]["by"] = None
    (tmp_path / "p.json").write_text(json.dumps(d))
    pol = RP.load(tmp_path / "p.json")  # not approved, by no one: valid, and covers nothing
    assert pol.approved is None and pol.by is None and pol.approval_problem(dt.date(2000, 1, 8)) is not None


def submit_task(trial: str, leaf: str, state: str, *, kind: bool = True) -> Json:
    """A submit task as `runtime.submit` writes it (the public list may leave kind and role out: the id says it)."""
    t: Json = {
        "id": f"{trial}-{leaf}-submit-0123456789ab",
        "state": state,
        "labels": {"leaf": leaf, "campaign": trial},
        "finished_at": z(T0 - dt.timedelta(hours=1)) if state == "done" else None,
        "updated_at": z(T0 - dt.timedelta(hours=1)),
    }
    return {**t, "kind": SUBMIT_KIND, "role": "submit"} if kind else t


def test_submit_tasks_are_not_trial_leaves() -> None:
    assert T.SUBMIT_KIND == SUBMIT_KIND
    tasks = [submit_task("t9", f"p2m-s{i:05d}", "queued", kind=i % 2 == 0) for i in range(6)]
    tasks += [submit_task("t9", "p2m-sdone0", "done")]
    t = T.compute(tasks, pressure(1), now=T0, limits=LIMITS)
    assert t.unfinished == 0 and t.rate_measured == 0 and t.decision == "post" and t.reason == "no open leaves"
    # beside a trial's own tasks, they add nothing: one open leaf, whose submission of another leaf is queued
    mixed = [tk("t9-p2m-aaaaaa-s1", "t9", "p2m-aaaaaa", "leased"), *tasks]
    assert T.compute(mixed, pressure(1), now=T0, limits=LIMITS).unfinished == 1


def test_a_bundles_policy_copy_without_a_by_still_resumes_under_the_current_approval(env: Env, tmp_path: Path) -> None:
    """The copy a bundle holds may predate the `approval.by` rule: its approval is never used (the current policy's
    is), so a resume checks its plans and rules, not its approval block."""
    env.queue = Queue(env.api, fail_after=2)
    assert env.run()[0] == 1
    env.queue = Queue(env.api)
    key = env.api.campaigns["t36"]["labels"]["bundle"]
    stored = env.store.root / key
    old = tmp_path / "old-bundle"
    R.unpack_root(stored.read_bytes(), old)
    copy = cast(Json, json.loads((old / R.POLICY_COPY).read_text()))
    copy["approval"]["by"] = None  # as written before the rule
    (old / R.POLICY_COPY).write_text(json.dumps(copy, indent=1))
    with pytest.raises(RP.PolicyError, match="approval/by"):
        RP.load(old / R.POLICY_COPY)  # as a current policy it is refused
    stored.write_bytes(R.pack_root(old)[1])
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "resume" and env.api.campaigns["t36"]["status"] == "running", rep
    trial_file = env.w.tmp / "run2" / "resume-t36-run2" / "trials" / "t36.json"
    assert json.loads(trial_file.read_text())["approved"] == RP.load(env.policy).line()


def test_a_reused_out_still_checks_every_bundle(env: Env, tmp_path: Path) -> None:
    out = tmp_path / "same-out"
    assert env.run(out=out)[0] == 0
    failed_t36(env.api)
    key = env.api.campaigns["t36"]["labels"]["bundle"]
    stored = env.store.root / key
    good = stored.read_bytes()
    cached = out / "bundles" / hashlib.sha256(key.encode()).hexdigest()[:16]
    R.unpack_root(good, cached)  # an earlier run's extraction of the same key
    stored.write_bytes(good[: len(good) // 2])  # the object is damaged since
    code, rep = env.run(out=out)
    assert code == 1 and rep["decision"] == "error" and f"bundle {key} does not unpack" in rep["reason"], rep
    assert not cached.exists() and "t37" not in env.api.campaigns


# ---------------------------------------------------------------------- leaves another open trial holds


def plan_leaves(plan: Json) -> list[str]:
    return [leaf for b in RP.blocks(plan) for leaf in RP.leaves(b)]


def take_a_leaf(env: Env, *, real_only: bool = False) -> list[str]:
    """Another poster's trial t90 takes the main plan's first leaf right before ours checks it (in its dry run, or
    with `real_only` in its real post, after the campaign was created); the leaves taken."""
    taken: list[str] = []

    def hook(o: PC.Options) -> None:
        if taken or (real_only and o.dry_run) or o.plan.name != "t36-mh.json":
            return
        leaf = plan_leaves(json.loads(o.plan.read_text()))[0]
        taken.append(leaf)
        env.api.tasks.append(tk(f"t90-{leaf}-s1", "t90", leaf, "queued"))

    env.before_post = hook
    return taken


def test_a_leaf_taken_since_the_runs_read_waits_before_the_campaign(env: Env) -> None:
    taken = take_a_leaf(env)
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "wait" and rep["trial"] == "t36", rep
    assert f"open trials took leaves of it since this run's read: {taken[0]} (t90)" in rep["reason"]
    assert rep["post"]["shared_leaves"] == {taken[0]: ["t90"]}
    assert "t36" not in env.api.campaigns  # refused in the poster's dry run, before the campaign
    assert ("POST", "/tasks") not in env.api.calls
    assert not any(k.startswith("env/") for k in env.store.list(""))  # no bundle


def test_a_leaf_taken_after_the_campaign_was_created_voids_it(env: Env) -> None:
    taken = take_a_leaf(env, real_only=True)
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "wait" and taken, rep
    c = env.api.campaigns["t36"]
    assert c["status"] == "finished" and c["labels"]["voided"] == "run1" and rep["voided"] == ["t36"]
    assert ("POST", "/tasks") not in env.api.calls  # no task of it: no trial with holes


def test_a_campaign_that_cannot_be_voided_is_an_error(env: Env) -> None:
    take_a_leaf(env, real_only=True)
    taker = env.before_post
    assert taker is not None

    def hook(o: PC.Options) -> None:
        taker(o)
        if not o.dry_run:
            env.api.fail_get.add("t36")  # the void's fresh GET fails

    env.before_post = hook
    code, rep = env.run()
    assert code == 1 and rep["decision"] == "error", rep
    assert "campaign t36 was not voided" in rep["reason"] and "it stays preparing" in rep["reason"]
    assert env.api.campaigns["t36"]["status"] == "preparing" and rep["post"]["not_voided"] == "t36"


def test_a_task_list_a_real_post_cannot_read_voids_the_campaign(env: Env) -> None:
    env.list_down_in_real_post = True  # the dry run read it; the real post's read is cut short
    code, rep = env.run()
    assert code == 1 and rep["decision"] == "error", rep
    assert "the gateway's task list was not read (IncompleteRead" in rep["reason"]
    assert "campaign t36 voided" in rep["reason"] and rep["voided"] == ["t36"]
    c = env.api.campaigns["t36"]
    assert c["status"] == "finished" and c["labels"]["voided"] == "run1"
    assert ("POST", "/tasks") not in env.api.calls


def test_a_voided_campaigns_bundle_is_no_earlier_trials_selection(env: Env) -> None:
    take_a_leaf(env, real_only=True)
    assert env.run()[1]["voided"] == ["t36"]  # its root bundle was stored before the refusal
    key = env.api.campaigns["t36"]["labels"]["bundle"]
    assert env.store.get_or_none(key) is not None
    env.before_post = None
    code, rep = env.run(dry_run=True)
    assert code == 0 and rep["trial"] == "t91", rep  # above t90, the trial that took the leaf
    out = env.w.tmp / "run2"
    assert not (out / "bundles" / hashlib.sha256(key.encode()).hexdigest()[:16]).exists()
    assert "selections_from_bundles" not in rep


def test_a_campaign_voided_by_this_runs_resume_lends_no_bundle_to_its_selection(env: Env) -> None:
    key = "env/replenish/sha256-" + "0" * 64 + "/root.tar.gz"
    env.store.put(key, b"not a gzip: reading it would end the run with error")
    env.api.campaigns["t36"] = {
        "id": "t36",
        "status": "preparing",
        "labels": {"posted_by": "replenisher", "run": "old", "bundle": key},
        "created_at": z(T0 - dt.timedelta(hours=3)),
    }
    code, rep = env.run()
    assert code == 0 and rep["voided"] == ["t36"] and rep["decision"] == "post" and rep["trial"] == "t37", rep


def test_a_void_cut_short_is_reported_and_names_the_campaign(env: Env) -> None:
    r = R.Run(env.args(), R.Deps(api=env.api, store=lambda: env.store, select=env.select, post=env.post))

    def cut_short(*a: Any, **k: Any) -> Any:
        raise http.client.IncompleteRead(b"")

    env.api.call = cut_short
    ok, why = r.void_fresh("t36")
    assert not ok and "campaign t36 was not voided (IncompleteRead" in why and r.rep["post"]["not_voided"] == "t36"


def test_a_selection_that_took_a_held_leaf_is_an_error(env: Env) -> None:
    r = R.Run(env.args(), R.Deps(api=env.api, store=lambda: env.store, select=env.select, post=env.post))
    r.tasks = [tk("t40-p2m-aaaaaa-s1", "t40", "p2m-aaaaaa", "leased")]
    s = r.shared("t36", {"p2m-aaaaaa": ["t40"]}, created=False)
    assert s.decision == "error" and "the selection took leaves that open trials hold: p2m-aaaaaa (t40)" in s.reason
    r.tasks = []
    assert r.shared("t36", {"p2m-aaaaaa": ["t40"]}, created=False).decision == "wait"


def test_a_resumed_trial_is_finished_even_when_another_trial_took_a_leaf_meanwhile(env: Env) -> None:
    env.queue = Queue(env.api, fail_after=2)
    assert env.run()[0] == 1 and env.api.campaigns["t36"]["status"] == "preparing"
    plan = json.loads(next((env.w.tmp / "run1").glob("root-t36-*/plans/t36-mh.json")).read_text())
    leaf = plan_leaves(plan)[-1]  # not posted yet (the first two tasks were)
    env.api.tasks.append(tk(f"t90-{leaf}-s1", "t90", leaf, "queued"))
    env.queue = Queue(env.api)
    code, rep = env.run()
    assert code == 0 and rep["decision"] == "resume", rep  # its leaves were checked when it was first posted
    assert len([t for t in env.api.tasks if t["labels"].get("trial") == "t36"]) == 5
