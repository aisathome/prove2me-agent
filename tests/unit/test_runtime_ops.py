# SPDX-License-Identifier: Apache-2.0
"""The operator's commands (runtime/ops/): tasks list, summary, cancel, resubmit, order; campaign finish and priority;
key check; evidence fetch. No network: the gateway, prove2me, SSM and the store are fakes."""

from __future__ import annotations

import datetime as dt
import json
import os
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

import gateway_fake as F
import research_v22 as T
from aisathome_harness import checkpoint as K
from aisathome_harness.queue import Reply

from prove2me_agent.runtime import cli, config, gateway, ops, results
from prove2me_agent.runtime import store as S
from prove2me_agent.runtime import submit as SB
from prove2me_agent.runtime.ops import campaigns as CM
from prove2me_agent.runtime.ops import evidence as EV
from prove2me_agent.runtime.ops import key as KY
from prove2me_agent.runtime.ops import summary as SM
from prove2me_agent.runtime.ops import tasks as TK

Json = dict[str, Any]
ENV = {"P2M_GATEWAY": "https://gw.example/", "P2M_QUEUE_PROJECT": "prove2me", "P2M_QUEUE_KEY": "/k/queue.key"}


class Lines:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, m: str) -> None:
        self.lines.append(m)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


class FakeQueue:
    """The keyed task queue over a dict of full records: list, get, cancel, create, call (order)."""

    def __init__(self, tasks: list[Json]) -> None:
        self.tasks = {t["id"]: t for t in tasks}
        self.created: list[Json] = []
        self.cancelled: list[tuple[str, str]] = []
        self.calls: list[tuple[str, str, Json | None]] = []
        self.listed: list[tuple[str, str]] = []

    def list(self, state: str = "", kind: str = "", exported: str = "") -> Reply:
        self.listed.append((state, kind))
        ts = [
            {k: v for k, v in t.items() if k != "spec"}
            for t in self.tasks.values()
            if (not state or t.get("state") in state.split(",")) and (not kind or t.get("kind") in kind.split(","))
        ]
        return Reply(200, {"tasks": ts})

    def get(self, task: str) -> Reply:
        t = self.tasks.get(task)
        return Reply(200, {"task": t}) if t is not None else Reply(404, {"error": {"message": "no such task"}})

    def cancel(self, task: str, reason: str = "") -> Reply:
        self.cancelled.append((task, reason))
        self.tasks[task] = {**self.tasks[task], "state": "cancelled"}
        return Reply(200, {"task": self.tasks[task]})

    def create(self, task: Json) -> Reply:
        F.check_task(task)
        if task["id"] in self.tasks:
            return Reply(200, {"task": self.tasks[task["id"]]})
        self.created.append(task)
        self.tasks[task["id"]] = {**task, "state": "queued"}
        return Reply(201, {"task": task})

    def call(self, method: str, path: str = "", body: Json | None = None) -> Reply:
        self.calls.append((method, path, body))
        return Reply(200, {"task": {"id": "x", "order": (body or {}).get("order")}})


# ----------------------------------------------------------------------------- configuration and reading


def test_address_names_what_is_missing() -> None:
    a = TK.address(ENV)
    assert (a.gateway, a.project, a.key_file) == ("https://gw.example", "prove2me", Path("/k/queue.key"))
    assert TK.address({k: v for k, v in ENV.items() if k != "P2M_QUEUE_KEY"}, keyed=False).key_file is None
    with pytest.raises(config.ConfigError, match="P2M_QUEUE_KEY"):
        TK.address({k: v for k, v in ENV.items() if k != "P2M_QUEUE_KEY"})
    with pytest.raises(config.ConfigError, match="P2M_GATEWAY, P2M_QUEUE_PROJECT"):
        TK.address({}, keyed=False)
    with pytest.raises(config.ConfigError, match="not a URL"):
        TK.address({**ENV, "P2M_GATEWAY": "gw.example"})


def test_public_list_reads_every_page_without_a_key() -> None:
    fake = F.FakeGateway()
    r = results.Results("https://gw.example", Path(), "prove2me")
    r._open = fake.open  # pyright: ignore[reportAttributeAccessIssue, reportPrivateUsage] - the fake stands in for the opener
    ts = TK.public_tasks(r, "prove2me")
    assert len(ts) == len(F.golden("tasks")["tasks"]) and all(t["public"] for t in ts)
    assert [c[3] for c in fake.calls] == [None, None]  # two pages, no Authorization header
    first = ts[0]
    assert first["result"] is None and first["tries"] == 1  # an open task: no outcome yet
    done = next(t for t in ts if t.get("outcome"))
    assert done["result"]["outcome"] == done["outcome"]
    assert TK.line(first).split()[2:4] == ["order", "-"]  # the public list has no order


def test_filter_matches_labels_and_spec() -> None:
    t = {
        "id": "t39-p2m-0a1b2c-s1",
        "kind": "p2m-v17",
        "state": "queued",
        "labels": {"trial": "t39", "lane": "hard", "scaffold": "v25", "leaf": "p2m-0a1b2c", "alias": "N9"},
        "spec": {"v5": {"role": "skeleton"}},
    }
    sub = {
        "id": "t39-p2m-0a1b2c-submit-abc",
        "kind": "p2m-submit",
        "labels": {"campaign": "t39"},
        "spec": {"role": "submit"},
    }
    assert TK.Filter(trial="t39", lanes=("hard",), scaffolds=("v25",), states=("queued",)).match(t)
    assert TK.Filter(campaign="t39").match(t) and TK.Filter(campaign="t39").match(sub)
    assert not TK.Filter(trial="t3").match(t)  # t39 is not t3
    assert TK.Filter(roles=("outline",)).match(t) and TK.Filter(roles=("submit",)).match(sub)
    assert TK.Filter(leaves=("N9",)).match(t) and not TK.Filter(leaves=("N9",)).match(sub)
    assert not TK.Filter(kinds=("p2m-v18",)).match(t)


def test_keyed_tasks_reads_full_records_and_narrows_at_the_gateway() -> None:
    q = FakeQueue(
        [
            {"id": "t39-a", "state": "done", "kind": "p2m-v17", "spec": {"x": 1}, "labels": {"trial": "t39"}},
            {"id": "t38-b", "state": "done", "kind": "p2m-v17", "spec": {"x": 2}},
        ]
    )
    flt = TK.Filter(trial="t39", states=("done",), kinds=("p2m-v17",))
    assert [t["id"] for t in TK.keyed_tasks(q, flt)] == ["t39-a"]
    assert "spec" not in TK.keyed_tasks(q, flt)[0] and TK.keyed_tasks(q, flt, full=True)[0]["spec"] == {"x": 1}
    assert q.listed[0] == ("done", "p2m-v17")

    class Refused(FakeQueue):
        def list(self, state: str = "", kind: str = "", exported: str = "") -> Reply:
            return Reply(401, {"error": {"message": "bad key"}})

    with pytest.raises(TK.OpsError, match="list: HTTP 401 bad key"):
        TK.keyed_tasks(Refused([]), TK.Filter())


def test_line_and_counts() -> None:
    t = {
        "id": "t39-x",
        "state": "failed",
        "order": 39001,
        "tries": 2,
        "max_tries": 2,
        "interruptions": 1,
        "labels": {"lane": "hard", "scaffold": "v25"},
        "error": "crashed",
    }
    assert TK.line(t).split() == [
        "t39-x",
        "failed",
        "order",
        "39001",
        "tries",
        "2/2",
        "(+1",
        "interruptions)",
        "hard",
        "v25",
        "crashed",
    ]
    assert TK.state_counts([t, {"state": "queued"}, t]) == {"failed": 2, "queued": 1}


# ----------------------------------------------------------------------------- cancel and order


def test_cancel_is_a_dry_run_without_yes() -> None:
    q = FakeQueue([{"id": "a", "state": "queued"}, {"id": "b", "state": "done"}, {"id": "c", "state": "leased"}])
    out, err = Lines(), Lines()
    assert TK.cancel(q, ["a", "b", "c", "nope"], "why", False, out, err) == 1  # "nope" is no task
    assert q.cancelled == [] and "would cancel" in out.text and "b: done, not open" in out.text
    assert "nope: HTTP 404" in err.text
    assert TK.cancel(q, ["a", "b", "c"], "x" * 300, True, out, err) == 0
    assert [c[0] for c in q.cancelled] == ["a", "c"] and len(q.cancelled[0][1]) == TK.REASON_MAX


def test_order_and_cancel_go_to_the_gateways_paths() -> None:
    sent: list[tuple[str, str, Any, str | None]] = []

    def opener(req: urllib.request.Request, timeout: float | None = None) -> Any:
        body = json.loads(req.data) if isinstance(req.data, bytes) else None
        sent.append((req.get_method(), urllib.parse.urlsplit(req.full_url).path, body, req.get_header("Authorization")))
        return F._Resp(200, b'{"task": {"id": "t39-x", "state": "queued"}}')  # pyright: ignore[reportPrivateUsage]

    q = gateway.Queue("https://gw.example", Path("/none"), "prove2me")
    q._key = "test-key"  # pyright: ignore[reportAttributeAccessIssue] - no key file in a test
    q._open = opener  # pyright: ignore[reportAttributeAccessIssue]
    TK.set_order(q, "t39-x", 5, "op", "r" * 300)
    q.cancel("t39-x", "stop")
    assert sent[0][:2] == ("POST", "/v1/projects/prove2me/tasks/t39-x/order")
    assert sent[0][2] == {"order": 5, "by": "op", "reason": "r" * 200}
    assert sent[1][:3] == ("POST", "/v1/projects/prove2me/tasks/t39-x/cancel", {"reason": "stop"})
    assert set(sent[1][2]) <= F.TASK_CONTROL
    assert all(s[3] == "Bearer test-key" for s in sent)


# ----------------------------------------------------------------------------- resubmit


def submit_task(tmp: Path, **kw: Any) -> Json:
    """A submit task as the gateway holds it: the record a proof task created (submit.task_record), and its state."""
    (tmp / "solution.lean").write_text(T.SOL)
    (tmp / "explanation.md").write_text("By rfl.")
    rec = SB.task_record(T.load("submit_records")["spec"], tmp, tmp)
    return {**rec, "spec": {**rec["spec"], "task": rec["id"], "date": "2030-01-03", "worker": "w"}, **kw}


FAILED = {"state": "failed", "error": "KeyRejected"}


def test_which_submit_tasks_go_again(tmp_path: Path) -> None:
    t = submit_task(tmp_path)
    ok = [
        FAILED,
        {"state": "cancelled"},
        {"state": "done", "result": {"outcome": "refused"}},
        {"state": "done", "result": {"outcome": "error", "score": {"verdict": "FAILED"}}},
    ]
    for kw in ok:
        assert TK.why_not({**t, **kw}) is None, kw
    no = {
        "queued": {"state": "queued"},
        "only a failed": {"state": "leased"},
        "outcome accepted": {"state": "done", "result": {"outcome": "accepted"}},
        "outcome pending": {"state": "done", "result": {"outcome": "pending"}},
        "may have reached prove2me": {"state": "done", "result": {"outcome": "error", "score": {"verdict": "PENDING"}}},
        "no proof": {**FAILED, "spec": {"role": "submit"}},
        "not p2m-submit": {**FAILED, "kind": "p2m-v17"},
    }
    for why, kw in no.items():
        assert why in str(TK.why_not({**t, **kw})), why


def test_resubmit_record_is_a_new_start(tmp_path: Path) -> None:
    t = submit_task(tmp_path, **FAILED)
    t["spec"] = {**t["spec"], "not_before": 1, "auto_retry": 1}
    r = TK.resubmit_record(t, str(t["id"]) + "-r2")
    F.check_task(r)
    assert r["retry_of"] == t["id"] and r["created_by"] == "prove2me-resubmit" and r["parent"] == t["parent"]
    assert r["kind"] == "p2m-submit" and r["role"] == "submit" and r["labels"] == t["labels"]
    assert not set(r["spec"]) & set(TK.SPEC_DROPPED)
    assert r["spec"]["proof"] == t["spec"]["proof"]


def never(_tid: str) -> bool:
    """No attempt's evidence holds a POST."""
    return False


def test_resubmit_creates_the_next_free_id_once(tmp_path: Path) -> None:
    t = submit_task(tmp_path, **FAILED)
    q = FakeQueue([t])
    out, err = Lines(), Lines()
    assert TK.resubmit(q, q, [t["id"]], never, False, out, err) == 0
    assert q.created == [] and f"{t['id']}-r2 (dry run" in out.text
    assert TK.resubmit(q, q, [t["id"]], never, True, out, err) == 0
    assert [c["id"] for c in q.created] == [t["id"] + "-r2"]
    # again: the resubmit is queued, so nothing new (idempotent)
    assert TK.resubmit(q, q, [t["id"]], never, True, out, err) == 1
    assert len(q.created) == 1 and t["id"] + "-r2 is queued" in err.text
    # it failed too: the next one is -r3, from the task, from -r2 or from a retry alike
    q.tasks[t["id"] + "-r2"]["state"] = "failed"
    for sel in (t["id"], t["id"] + "-r2"):
        assert TK.plan_resubmit(q, sel, never).new_id == t["id"] + "-r3"
    # an earlier resubmit reached prove2me: nothing to submit again
    q.tasks[t["id"] + "-r2"].update(state="done", result={"outcome": "rejected"})
    assert "-r2 ended rejected" in str(TK.plan_resubmit(q, t["id"], never).why)


def test_no_resubmit_beside_an_automatic_retry(tmp_path: Path) -> None:
    t = submit_task(tmp_path, state="done", result={"outcome": "error", "score": {"verdict": "FAILED"}})
    for rid, state in ((t["id"] + "-t1", "queued"), (t["id"] + "-r2-t1", "leased")):
        q = FakeQueue([t, {"id": rid, "state": state}])
        if "-r2-" in rid:  # a manual attempt's own retry
            q.tasks[t["id"] + "-r2"] = {**t, "id": t["id"] + "-r2", "state": "failed"}
        p = TK.plan_resubmit(q, t["id"], never)
        assert p.record is None and f"{rid} is {state}" in str(p.why)


def test_any_attempt_that_may_have_posted_refuses(tmp_path: Path) -> None:
    t = submit_task(tmp_path, **FAILED)
    root = t["id"]
    no_verdict = {"state": "done", "result": {"outcome": "error", "score": {"verdict": "PENDING"}}}
    # the task itself failed after its POST began (its evidence holds the intent)
    p = TK.plan_resubmit(FakeQueue([t]), root, lambda tid: tid == root)
    assert p.record is None and "may have reached prove2me" in str(p.why)
    # selecting the first task, an earlier resubmit or the retry ended error without a verdict
    for other in (root + "-r2", root + "-t1"):
        q = FakeQueue([t, {**t, "id": other, **no_verdict}])
        p = TK.plan_resubmit(q, root, never)
        assert p.record is None and f"{other} ended error with no final prove2me verdict" in str(p.why)
    # selecting a failed retry while the proof's resubmit is queued: one proof, one root
    q = FakeQueue([{**t, "state": "done", "result": {"outcome": "refused"}}, {**t, "id": root + "-t1"}])
    q.tasks[root + "-r2"] = {**t, "id": root + "-r2", "state": "queued"}
    p = TK.plan_resubmit(q, root + "-t1", never)
    assert p.record is None and f"{root}-r2 is queued" in str(p.why)
    del q.tasks[root + "-r2"]
    assert TK.plan_resubmit(q, root + "-t1", never).new_id == root + "-r2"

    # an answer it cannot read refuses too
    class Down(FakeQueue):
        def get(self, task: str) -> Reply:
            return super().get(task) if task == root else Reply(503, {"error": {"message": "busy"}})

    p = TK.plan_resubmit(Down([t]), root, never)
    assert p.record is None and "not checked" in str(p.why) and "HTTP 503" in str(p.why)

    def store_down(_tid: str) -> bool:
        raise K.StoreError("denied")

    p = TK.plan_resubmit(FakeQueue([t]), root, store_down)
    assert p.record is None and "not checked (StoreError: denied)" in str(p.why)


def test_posted_maybe_reads_the_evidence(tmp_path: Path) -> None:
    st = S.DirStore(tmp_path / "store")
    assert not TK.posted_maybe(st, "t39-x-submit-a")  # no evidence: nothing was synced, so nothing posted

    def evidence(task: str, files: dict[str, bytes]) -> None:
        raw = tmp_path / task
        raw.mkdir()
        for name, body in files.items():
            (raw / name).write_bytes(body)
        K.sync_evidence(
            st,
            raw,
            S.evidence_prefix(task),
            tmp_path / f"{task}.ix",
            {"task": task, "date": "2030-01-02"},
            log=lambda _m: None,
        )

    evidence("t39-a-submit-b", {SB.INTENT: b"{}"})
    sent = {"submitted": True, "verify_post": {"submission_id": "s"}}
    refused = {"submitted": False, "verify_post": {"status": 400}}
    evidence("t39-c-submit-d", {"submit.json": json.dumps(sent).encode()})
    evidence("t39-e-submit-f", {"submit.json": json.dumps(refused).encode()})
    evidence("t39-g-submit-h", {"leaf.json": b"{}"})
    got = {t: TK.posted_maybe(st, t) for t in ("t39-a-submit-b", "t39-c-submit-d", "t39-e-submit-f", "t39-g-submit-h")}
    assert got == {"t39-a-submit-b": True, "t39-c-submit-d": True, "t39-e-submit-f": False, "t39-g-submit-h": False}


def test_resubmit_refuses_a_spec_the_runners_would_refuse(tmp_path: Path) -> None:
    t = submit_task(tmp_path, **FAILED)
    t["spec"] = {"role": "submit", "proof": {"task": "x"}}
    p = TK.plan_resubmit(FakeQueue([t]), t["id"], never)
    assert p.record is None and "breaks the contract" in str(p.why)


def test_failed_submits_takes_the_newest_attempt(tmp_path: Path) -> None:
    t = submit_task(tmp_path, **FAILED, created_at="2030-01-05T00:00:00Z")
    old = {**t, "id": "t80-p2m-0a1b2c-submit-0123456789ab", "created_at": "2029-12-01T00:00:00Z"}
    r2 = {**t, "id": t["id"] + "-r2", "created_at": "2030-01-06T00:00:00Z"}
    q = FakeQueue([t, old, r2, {**t, "id": "t90-other-submit-x", "state": "done"}])
    assert TK.failed_submits(q, "2030-01-01") == [t["id"] + "-r2"]
    assert q.listed == [("failed", "p2m-submit")]


# ----------------------------------------------------------------------------- summary


def model_task(tid: str, sc: str, outcome: str, model_min: float, **kw: Any) -> Json:
    score = {
        "outcome": outcome,
        "scored": True,
        "proved_in_round": 1 if outcome == "proved" else None,
        "rounds": 1,
        "round_outcomes": [outcome],
        "holes_by_round": [0],
        "steps": 10,
        "model_min": model_min,
        "awake_min": 1,
        "first_write_step": 3,
        "theorem": "Foo.bar",
        "library_search_share": 0.1,
        "long_turns": 0,
        "gateway_errors": 0,
        "lean_runs": 2,
        "checks": 1,
    }
    leaf = tid.split("-s")[0].split("-", 1)[1]
    return {
        "id": tid,
        "kind": "p2m-v17",
        "state": "done",
        "order": 39001,
        "seq": 1,
        "tries": 1,
        "labels": {"trial": "t39", "lane": "hard", "scaffold": sc, "leaf": leaf, "group": "open-hard"},
        "spec": {"group": "open-hard", "lane": "hard", "scaffold": sc, "leaf_id": leaf},
        "result": {"outcome": outcome, "model_min": model_min, "score": score},
        **kw,
    }


def submit_row_task(tid: str, leaf: str, outcome: str, posted: bool | None) -> Json:
    return {
        "id": tid,
        "kind": "p2m-submit",
        "state": "done",
        "order": 0,
        "seq": 9,
        "parent": f"t39-{leaf}-s1",
        "labels": {"leaf": leaf, "campaign": "t39"},
        "spec": {"role": "submit", "leaf_id": leaf, "proof": {"task": f"t39-{leaf}-s1"}},
        "result": {
            "outcome": outcome,
            "model_min": 0,
            "score": {"outcome": outcome, "verdict": outcome.upper(), "result_posted": posted},
        },
    }


def trial_tasks() -> list[Json]:
    return [
        model_task("t39-p2m-aaaaaa-s1", "v25", "proved", 90),
        model_task("t39-p2m-bbbbbb-s1", "v23", "unfinished", 120),
        {
            "id": "t39-p2m-bbbbbb-s2",
            "kind": "p2m-v17",
            "state": "failed",
            "tries": 2,
            "error": "crash",
            "labels": {"scaffold": "v23", "leaf": "p2m-bbbbbb", "lane": "hard"},
            "live": {"model_ms": 600000},
        },
        {"id": "t39-p2m-cccccc-s1", "kind": "p2m-v17", "state": "queued", "labels": {"scaffold": "v25"}},
        submit_row_task("t39-p2m-aaaaaa-submit-0123456789ab", "p2m-aaaaaa", "accepted", True),
    ]


def test_summary_rows_and_tables() -> None:
    rs = SM.rows(trial_tasks())
    by_id = {r["id"]: r for r in rs}
    assert by_id["t39-p2m-bbbbbb-s2"]["outcome"] == "crashed, not scored"
    assert by_id["t39-p2m-bbbbbb-s2"]["gpu_min"] == 10.0 and by_id["t39-p2m-bbbbbb-s2"]["gpu_min_partial"]
    assert by_id["t39-p2m-cccccc-s1"]["outcome"] == "not run" and by_id["t39-p2m-cccccc-s1"]["scored"] is None
    assert by_id["t39-p2m-aaaaaa-submit-0123456789ab"]["outcome"] == "accepted"
    g = SM.group_counts(rs)["open-hard"]
    assert (g["scored"], g["proved"], g["proved_by_round"]) == (2, 1, {"1": 1})
    arms = SM.by_scaffold(rs)
    no_tokens = {"completion_tokens": 0, "tokens_per_model_min": None}  # scores from before the round's counts
    assert arms["v25"] == {
        "tasks": 2,
        "leaves": 1,
        "proved": 1,
        "leaves_accepted": 1,
        "gpu_h": 1.5,
        **no_tokens,
        "tasks_without_tokens": 1,
    }
    assert arms["v23"] == {
        "tasks": 2,
        "leaves": 1,
        "proved": 0,
        "leaves_accepted": 0,
        "gpu_h": 2.17,
        **no_tokens,
        "tasks_without_tokens": 2,
    }


def test_summarize_checks_the_submit_results() -> None:
    tasks = [*trial_tasks(), submit_row_task("t39-p2m-dddddd-submit-0123456789ab", "p2m-dddddd", "rejected", False)]
    have = [{"item": "p2m-aaaaaa", "task": "t39-p2m-aaaaaa-s1", "campaign": "t39"}]
    res, md = SM.summarize("t39", "prove2me", tasks, lambda: have, SM.CAP_REFERENCE, "now")
    assert res["proved"] == 1 and res["submit_results"]["missing"] == [
        {
            "task": "t39-p2m-dddddd-submit-0123456789ab",
            "leaf": "p2m-dddddd",
            "outcome": "rejected",
            "error": "not posted",
        }
    ]
    assert any("submit results not on the gateway: 1 of 2" in x for x in md)
    assert "cap_effect" not in res  # no default lane

    def down() -> list[Json]:
        raise OSError("down")

    _res, md = SM.summarize("t39", "prove2me", tasks, down, SM.CAP_REFERENCE, "now")
    assert "submit results on the gateway: not checked (its result list: OSError)" in md


def test_summary_from_the_public_list_says_it_has_no_scores() -> None:
    pub = [
        TK.normalized(
            {
                "id": "t39-p2m-aaaaaa-s1",
                "state": "done",
                "outcome": "proved",
                "model_min": 30,
                "try": 1,
                "labels": {"scaffold": "v25", "leaf": "p2m-aaaaaa"},
            }
        )
    ]
    res, md = SM.summarize("t39", "prove2me", pub, None, SM.CAP_REFERENCE, "now")
    assert res["source"] == "public" and md[0].startswith("(from the public task list")
    assert res["leaves"][0]["scored"] is None and "not scored" not in md[3]
    assert res["scaffolds"]["v25"]["gpu_h"] == 0.5


def test_cap_effect_on_the_default_lane() -> None:
    a = model_task("t30-p2m-aaaaaa-s1", "v22", "proved", 100)
    a["labels"]["lane"] = a["spec"]["lane"] = "default"
    b = {**model_task("t30-p2m-aaaaaa-s1-h01", "v22", "proved", 40)}
    b["spec"] = {**b["spec"], "lane": "default"}
    sub = submit_row_task("t30-p2m-aaaaaa-submit-0123456789ab", "p2m-aaaaaa", "accepted", True)
    ce = SM.cap_effect(SM.rows([a, b, sub]), 2.0, "t30")
    assert ce["accepted_over"] == [{"leaf": "p2m-aaaaaa", "theorem": "Foo.bar", "gpu_h": 2.33}]
    assert ce["gpu_h_above"] == 0.33 and ce["gpu_h_above_accepted"] == 0.33 and ce["accepted"] == 1
    assert "accepted with more than 2.0 GPU-h: 1" in "\n".join(SM.cap_effect_md(ce))


def counted(t: Json, completion: int, missing: int = 0) -> Json:
    """A model task whose score carries its rounds' token counts."""
    t["result"]["score"]["round_tokens"] = {"completion": completion, "prompt": 1, "steps_without_usage": missing}
    return t


def test_summary_sets_completion_tokens_against_model_minutes() -> None:
    a = counted(model_task("t40-p2m-aaaaaa-s1", "v26", "proved", 100), 300_000)
    a["labels"]["lane"] = a["spec"]["lane"] = "default"
    b = counted(model_task("t40-p2m-aaaaaa-s1-h01", "v26", "unfinished", 50), 60_000)
    b["spec"] = {**b["spec"], "lane": "default"}
    old = model_task("t40-p2m-bbbbbb-s1", "v26", "unfinished", 30)  # a score from before the counts
    old["spec"] = {**old["spec"], "lane": "default"}
    crashed: Json = {
        "id": "t40-p2m-bbbbbb-s2",
        "state": "failed",
        "labels": {"scaffold": "v26", "leaf": "p2m-bbbbbb"},
        "spec": {"lane": "default"},
        "live": {"model_ms": 120000},
    }
    rs = SM.rows([a, b, old, crashed])
    by_id = {r["id"]: r for r in rs}
    assert (by_id[a["id"]]["completion_tokens"], by_id[a["id"]]["tokens_per_model_min"]) == (300_000, 3000)
    assert (by_id[b["id"]]["completion_tokens"], by_id[b["id"]]["tokens_per_model_min"]) == (60_000, 1200)
    for t in (old, crashed):
        assert by_id[t["id"]]["completion_tokens"] is None and by_id[t["id"]]["tokens_per_model_min"] is None
    counts = {"completion_tokens": 360_000, "tokens_per_model_min": 2400}  # 360,000 over 150 counted minutes
    assert SM.by_scaffold(rs)["v26"] == {
        "tasks": 4,
        "leaves": 2,
        "proved": 1,
        "leaves_accepted": 0,
        "gpu_h": 3.03,
        **counts,
        "tasks_without_tokens": 2,
    }
    ce = SM.cap_effect(rs, 2.0, "t30")
    leaves = {x["leaf"]: x for x in ce["per_leaf"]}
    assert {k: leaves["p2m-aaaaaa"][k] for k in SM.TOKEN_FIELDS} == {**counts, "tasks_without_tokens": 0}
    assert {k: leaves["p2m-bbbbbb"][k] for k in SM.TOKEN_FIELDS} == {
        "completion_tokens": 0,
        "tokens_per_model_min": None,
        "tasks_without_tokens": 2,
    }
    assert ce["tokens"] == {**counts, "tasks_without_tokens": 2}
    md = "\n".join(SM.table_md(rs, SM.group_counts(rs)) + SM.scaffold_md(SM.by_scaffold(rs)) + SM.cap_effect_md(ce))
    assert "| model min | completion tokens | tokens/model min |" in md
    assert "| 100 | 300000 | 3000 |" in md and "| 30 | - | - |" in md
    assert "| v26 | 4 | 2 | 1 | 0 | 3.03 | 360000 | 2400 | 2 |" in md
    assert "- completion tokens: 360000 over the lane's tasks with a full count, 2400 per model minute (2 task(s)" in md


def test_a_short_count_shows_its_tokens_and_no_rate() -> None:
    a = counted(model_task("t40-p2m-aaaaaa-s1", "v26", "proved", 100), 300_000)
    b = counted(model_task("t40-p2m-aaaaaa-s2", "v26", "unfinished", 50), 60_000, missing=3)
    rs = SM.rows([a, b])
    short = next(r for r in rs if r["id"] == b["id"])
    assert (short["completion_tokens"], short["tokens_per_model_min"], short["steps_without_usage"]) == (
        60_000,
        None,
        3,
    )
    arm = SM.by_scaffold(rs)["v26"]
    assert {k: arm[k] for k in SM.TOKEN_FIELDS} == {
        "completion_tokens": 300_000,
        "tokens_per_model_min": 3000,
        "tasks_without_tokens": 1,
    }


# ----------------------------------------------------------------------------- campaigns


class FakeCampaigns:
    def __init__(self, answers: list[tuple[int, Json]]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, Json | None]] = []

    def call(self, method: str, path: str, body: Json | None = None, auth: bool = True) -> tuple[int, Json]:
        self.calls.append((method, path, body))
        return self.answers.pop(0)


def test_campaign_finish() -> None:
    gw = FakeCampaigns([(200, {"campaign": {"status": "finished", "ended_at": "2030-01-02T03:04:05Z"}})])
    out, err = Lines(), Lines()
    assert CM.finish(gw, "t39", "2030-01-02T04:04:05+01:00", out, err) == 0
    assert gw.calls == [("PATCH", "/campaigns/t39", {"status": "finished", "ended_at": "2030-01-02T03:04:05Z"})]
    assert "campaign t39: finished" in out.text
    assert CM.finish(gw, "bench-v18", None, out, err) == 2 and len(gw.calls) == 1
    gw.answers = [(404, {"error": "no such campaign"})]
    assert CM.finish(gw, "t40", None, out, err) == 1 and "HTTP 404" in err.text


def test_campaign_priority_requests() -> None:
    assert CM.priority_request(None, "op", None) == ("GET", None)
    assert CM.priority_request("clear", "op", "r") == ("DELETE", {"by": "op", "reason": "r"})
    assert CM.priority_request("default", "op", None) == ("PUT", {"priority": None, "by": "op"})
    assert CM.priority_request("bench", "op", None) == ("PUT", {"class": "bench", "priority": None, "by": "op"})
    assert CM.priority_request("-20", "op", None) == ("PUT", {"priority": -20, "by": "op"})
    for bad in ("high", "1001"):
        with pytest.raises(ValueError, match="a number"):
            CM.priority_request(bad, "op", None)
    out, err = Lines(), Lines()
    gw = FakeCampaigns([(200, {"priority": {"class": "trial"}}), (404, {}), (400, {"error": "by: bad"})])
    assert CM.priority(gw, "t39", None, "op", None, out, err) == 0 and '"class": "trial"' in out.text
    assert gw.calls[0] == ("GET", "/campaigns/t39/priority", None)
    assert CM.priority(gw, "t39", "5", "op", None, out, err) == 0 and "no campaign priority yet" in out.text
    assert CM.priority(gw, "t39", "5", "op", None, out, err) == 1 and "HTTP 400 by: bad" in err.text
    assert CM.priority(gw, "t39", "x", "op", None, out, err) == 2


# ----------------------------------------------------------------------------- key check


class Prove2me:
    """prove2me's token refresh: one answer per call; records the bodies sent."""

    def __init__(self, status: int, body: bytes = b"{}") -> None:
        self.status, self.body = status, body
        self.sent: list[tuple[str, str, bytes | None]] = []

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        self.sent.append((method, url, body))
        return self.status, self.body


OK = json.dumps({"access_token": "tok-123", "expires_at": 4102444800, "version": "0.9.0"}).encode()
NOW = dt.datetime(2030, 1, 10, tzinfo=dt.UTC)


def test_key_check_with_a_file(tmp_path: Path) -> None:
    f = tmp_path / "key"
    f.write_text("p2m_secret_value\n")
    at = dt.datetime(2030, 1, 1, tzinfo=dt.UTC).timestamp()
    os.utime(f, (at, at))
    out = Lines()
    p = Prove2me(200, OK)
    assert KY.check(KY.file_source(f), "https://p2m.example/api/v1", out, p, now=lambda: NOW) == 0
    assert p.sent[0][:2] == ("POST", "https://p2m.example/api/v1/agent/refresh")
    assert json.loads(p.sent[0][2] or b"{}") == {"api_key": "p2m_secret_value"}
    assert out.lines == [
        (
            "prove2me key (file): ok (platform version 0.9.0); written 2030-01-01, so it lasts until about "
            "2030-01-31 (21 days)"
        )
    ]
    for status, want in ((401, "expired or revoked"), (500, "error (RuntimeError: prove2me token refresh failed")):
        out = Lines()
        assert KY.check(KY.file_source(f), "https://p2m.example/api/v1", out, Prove2me(status)) == 1
        assert want in out.text and "p2m_secret_value" not in out.text and "tok-123" not in out.text
    out = Lines()
    assert KY.check(KY.file_source(tmp_path / "none"), "https://p2m.example", out, Prove2me(200, OK)) == 1
    assert out.lines == ["prove2me key (file): error (FileNotFoundError)"]


def test_key_check_with_ssm() -> None:
    read: list[tuple[str, str]] = []

    def get(name: str, region: str) -> dict[str, object]:
        read.append((name, region))
        return {"Value": " p2m_ssm_value ", "LastModifiedDate": dt.datetime(2030, 1, 5, tzinfo=dt.UTC).timestamp()}

    out = Lines()
    src = KY.ssm_source("/x/key", "xx-north-1", get)
    assert KY.check(src, "https://p2m.example", out, Prove2me(200, OK), now=lambda: NOW) == 0
    assert read == [("/x/key", "xx-north-1")]  # read once
    assert "prove2me key (ssm /x/key): ok" in out.text and "until about 2030-02-04" in out.text
    assert "p2m_ssm_value" not in out.text


def test_key_source_from_the_environment(tmp_path: Path) -> None:
    assert KY.source_of({"P2M_API_KEY_FILE": str(tmp_path / "k")}, None, None).what == "file"
    assert KY.source_of({"P2M_SUBMIT_KEY_SSM": "/a", "P2M_S3_REGION": "r"}, None, "").what == "ssm /a"
    assert KY.source_of({"P2M_S3_REGION": "r"}, None, "/b").what == "ssm /b"
    with pytest.raises(config.ConfigError, match="P2M_S3_REGION"):
        KY.source_of({"P2M_SUBMIT_KEY_SSM": "/a"}, None, "")
    with pytest.raises(config.ConfigError, match="--key-file"):
        KY.source_of({}, None, None)
    assert KY.api_base({}) == config.DEFAULT_API_BASE and KY.api_base({"P2M_API_BASE": "https://x/"}) == "https://x"


def test_ssm_parameter_keeps_its_date() -> None:
    from test_runtime_submit_cli import Creds

    def opener(_req: Any) -> bytes:
        return json.dumps({"Parameter": {"Value": "v", "LastModifiedDate": 1.5e9}}).encode()

    p = SB.ssm_parameter("/s", "xx-north-1", Creds(), opener)  # pyright: ignore[reportArgumentType]
    assert p == {"Value": "v", "LastModifiedDate": 1.5e9}
    with pytest.raises(RuntimeError, match="KeyError"):
        SB.ssm_parameter("/s", "xx-north-1", Creds(), lambda _r: b'{"Parameter": {}}')  # pyright: ignore[reportArgumentType]


# ----------------------------------------------------------------------------- evidence


def test_evidence_fetch_and_the_ledger(tmp_path: Path) -> None:
    st = S.DirStore(tmp_path / "store")
    raw = tmp_path / "runner" / "t39-p2m-aaaaaa-s1"
    (raw / "r1").mkdir(parents=True)
    (raw / "r1" / "solution.lean").write_text("theorem x : True := trivial\n")
    K.sync_evidence(
        st,
        raw,
        S.evidence_prefix(raw.name),
        tmp_path / "ix.json",
        {"task": raw.name, "date": "2030-01-02"},
        log=lambda _m: None,
    )
    st.put("evidence/t390-p2m-bbbbbb-s1/_index.json", b"{}")  # another trial's
    assert EV.tasks_of_trial(st, "t39") == ["t39-p2m-aaaaaa-s1"]
    out, err = Lines(), Lines()
    to = tmp_path / "raw"
    assert EV.fetch(st, ["t39-p2m-aaaaaa-s1", "t39-none"], to, out, err) == 0
    assert (to / "2030-01-02" / "t39-p2m-aaaaaa-s1" / "r1" / "solution.lean").read_text().startswith("theorem x")
    assert "t39-none: no evidence in the store" in out.text
    st.put("holes/bench/x/stmt.json", b"{}")
    st.put("holes/bench/x/proof.lean", b"p")
    assert EV.fetch_ledger(st, ["holes/bench/"], tmp_path / "ledger", out) == 2
    assert EV.fetch_ledger(st, ["holes/bench/"], tmp_path / "ledger", out) == 0  # unchanged: not written again
    assert (tmp_path / "ledger" / "holes" / "bench" / "x" / "proof.lean").read_bytes() == b"p"
    with pytest.raises(ValueError, match="not a hole-ledger prefix"):
        EV.fetch_ledger(st, ["evidence/"], tmp_path / "ledger", out)
    # an index whose date is not a day, or a task name that is not one folder, is refused before any write
    st.put("evidence/t39-p2m-cccccc-s1/_index.json", json.dumps({"date": "../../escape", "files": {}}).encode())
    assert EV.fetch(st, ["t39-p2m-cccccc-s1", ".."], to, out, err) == 1
    assert "is not a day" in err.text and "'..': not a task id" in err.text
    assert not (tmp_path / "escape").exists()


# ----------------------------------------------------------------------------- the CLI


class NoResults:
    """The gateway's result list, empty."""

    def results(self, after: str | None) -> tuple[int, Json]:
        return 200, {"results": [], "next": None}


def services(q: FakeQueue, gw: FakeCampaigns | None = None, st: Any = None, pub: Any = None) -> ops.Services:
    pub = pub or NoResults()
    return ops.Services(
        queue=lambda: q,
        public=lambda: pub,
        campaigns=lambda: cast(Any, gw),
        store=lambda: st,
        project=lambda: "prove2me",
    )


def test_cli_tasks(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    q = FakeQueue(trial_tasks())

    def svc(_env: Mapping[str, str]) -> ops.Services:
        return services(q)

    monkeypatch.setattr(ops, "services", svc)
    assert cli.main(["tasks", "list", "--trial", "t39", "--scaffold", "v23,v25", "--state", "done"]) == 0
    got = capsys.readouterr().out
    assert "t39-p2m-aaaaaa-s1" in got and "2 task(s): done 2" in got
    assert cli.main(["tasks", "summary"]) == 2
    assert cli.main(["tasks", "summary", "--trial", "t39", "--out", str(tmp_path)]) == 0
    assert "proved 1 of" in capsys.readouterr().out
    assert json.loads((tmp_path / "summary-queue-t39.json").read_text())["proved"] == 1
    assert cli.main(["tasks", "cancel", "t39-p2m-cccccc-s1"]) == 0 and q.cancelled == []
    assert cli.main(["tasks", "cancel", "t39-p2m-cccccc-s1", "--yes", "--reason", "stop"]) == 0
    assert q.cancelled == [("t39-p2m-cccccc-s1", "stop")]
    assert cli.main(["tasks", "resubmit"]) == 2
    assert cli.main(["tasks", "order", "t39-x", "7", "--by", "op"]) == 0
    assert q.calls[-1] == ("POST", "/t39-x/order", {"order": 7, "by": "op"})


def test_cli_resubmit_failed_since(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    t = submit_task(tmp_path, **FAILED, created_at="2030-01-05T00:00:00Z")
    q = FakeQueue([t])

    def svc(_env: Mapping[str, str]) -> ops.Services:
        return services(q, st=S.DirStore(tmp_path / "store"))

    monkeypatch.setattr(ops, "services", svc)
    assert cli.main(["tasks", "resubmit", "--failed-since", "2030-01-01"]) == 0 and q.created == []
    assert cli.main(["tasks", "resubmit", "--failed-since", "2030-01-01", "--yes"]) == 0
    assert [c["id"] for c in q.created] == [t["id"] + "-r2"]
    assert cli.main(["tasks", "resubmit", "--failed-since", "2030-02-01"]) == 0  # none since


def test_cli_campaign_key_evidence(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    gw = FakeCampaigns([(200, {"campaign": {"status": "finished"}}), (200, {"priority": {}})])

    def svc(_env: Mapping[str, str]) -> ops.Services:
        return services(FakeQueue([]), gw)

    monkeypatch.setattr(ops, "services", svc)
    assert cli.main(["campaign", "finish", "t39"]) == 0
    assert cli.main(["campaign", "priority", "t39", "trial", "--by", "op", "--reason", "r"]) == 0
    assert gw.calls[1] == (
        "PUT",
        "/campaigns/t39/priority",
        {"class": "trial", "priority": None, "by": "op", "reason": "r"},
    )
    monkeypatch.delenv("P2M_API_KEY_FILE", raising=False)
    assert cli.main(["key", "check"]) == 2
    assert cli.main(["evidence", "fetch"]) == 2
    assert cli.main(["evidence", "fetch", "--ledger", "holes/x/"]) == 2
    assert "--ledger needs --ledger-to" in capsys.readouterr().err


def test_cli_config_errors_are_named(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    for var in ("P2M_GATEWAY", "P2M_QUEUE_PROJECT", "P2M_QUEUE_KEY", "P2M_S3_BUCKET", "P2M_S3_REGION", "P2M_S3_DIR"):
        monkeypatch.delenv(var, raising=False)
    assert cli.main(["tasks", "list"]) == 2
    assert cli.main(["campaign", "finish", "t39"]) == 2
    assert cli.main(["evidence", "fetch", "t39-x"]) == 2
    err = capsys.readouterr().err
    assert "not set: P2M_GATEWAY, P2M_QUEUE_PROJECT, P2M_QUEUE_KEY" in err and "P2M_S3_BUCKET" in err


def test_services_from_env_build_the_clients(tmp_path: Path) -> None:
    svc = ops.Services.from_env({**ENV, "P2M_S3_DIR": str(tmp_path)})
    q = svc.queue()
    assert isinstance(q, gateway.Queue) and q.base == "https://gw.example/v1/projects/prove2me/tasks"
    assert isinstance(svc.campaigns(), results.Results) and isinstance(svc.public(), results.Results)
    assert svc.project() == "prove2me" and isinstance(svc.store(), S.DirStore)
