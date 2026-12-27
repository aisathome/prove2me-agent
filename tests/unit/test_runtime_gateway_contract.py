# SPDX-License-Identifier: Apache-2.0
"""The runtime against the gateway's API shape (tests/gateway_fake.py): every request it makes, with the gateway's
request structs and public golden answers. No network."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

import gateway_fake as F
import research_v22 as T

from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import results as RS
from prove2me_agent.runtime import submit as SB
from prove2me_agent.runtime import task as TK
from prove2me_agent.runtime.spec_types import ModelRun


def NOLOG(_m: object) -> None:
    """A log that drops what it is given."""


GW = "https://gateway.invalid"


@pytest.fixture
def fake() -> F.FakeGateway:
    return F.FakeGateway()


@pytest.fixture
def key(tmp_path: Path) -> Path:
    f = tmp_path / "queue.key"
    f.write_text("test-key\n")
    return f


@pytest.fixture
def queue(fake: F.FakeGateway, key: Path) -> G.Queue:
    q = G.Queue(GW, key, "prove2me")
    q._open = fake.open  # pyright: ignore[reportAttributeAccessIssue]
    return q


@pytest.fixture
def results(fake: F.FakeGateway, key: Path) -> RS.Results:
    r = RS.Results(GW, key, "prove2me")
    r._open = fake.open  # pyright: ignore[reportAttributeAccessIssue, reportPrivateUsage] - the fake stands in for the opener
    return r


SPEC: dict[str, Any] = {
    **T.load("submit_records")["spec"],
    "lane": "default",
    "rubric_class": "moderate",
    "rubric": "0123456789ab",
    "selection_label": True,
}


def created(queue: G.Queue, recs: list[dict[str, Any]]) -> list[str]:
    """The ids the gateway took (201) or had (200), as the holes' create reads its answers."""
    return [str(t["id"]) for t in recs if queue.create(t)[0] in (200, 201)]


def test_model_tasks_fit_task_new(queue: G.Queue, fake: F.FakeGateway) -> None:
    recs = [
        G.task_record(SPEC, "t90-a", "outline", 1, "skeleton", gen=1),
        G.task_record(
            SPEC,
            "t90-b",
            "hole",
            2,
            "hole",
            gen=1,
            hole_index=0,
            parent="t90-a",
            needs=["t90-a"],
            hole_key="abcdef0123456789",
        ),
        G.task_record(SPEC, "t90-c", "rest", 3, "rest", retry_of="t90-b", replaces="t90-b"),
        G.task_record(SPEC, "t90-d", "asm", 4, "asm", needs=["t90-b", "t90-c"]),
    ]
    assert created(queue, recs) == ["t90-a", "t90-b", "t90-c", "t90-d"]
    assert created(queue, recs[:1]) == ["t90-a"]  # an existing task answers 200
    assert {t["role"] for t in fake.tasks.values()} == {"outline", "hole", "rest", "assembly"}
    assert all(c[3] == "Bearer test-key" for c in fake.calls)


def test_submit_task_fits_task_new(queue: G.Queue, fake: F.FakeGateway, tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "solution.lean").write_text(T.SOL)
    (raw / "explanation.md").write_text("By rfl.")
    rec = SB.task_record(SPEC, raw, raw)
    assert created(queue, [rec]) == [rec["id"]]
    assert fake.tasks[rec["id"]]["kind"] == "p2m-submit"
    retry = SB.retry_record({**rec["spec"], "task": rec["id"], "worker": "w"}, "Token scanner timed out")
    assert created(queue, [retry]) == [retry["id"]]


def test_create_retries_older_forms_on_409(queue: G.Queue, fake: F.FakeGateway) -> None:
    rec = G.task_record(SPEC, "t90-a", "outline", 1, "skeleton")
    fake.answers["/tasks"] = [(409, {"error": "unknown label bundle"}), (409, {"error": "unknown label selection"})]
    code, _body = queue.create(rec)
    assert code == 201
    sent = [c[2] for c in fake.calls]
    assert "bundle" in sent[0]["labels"] and "bundle" not in sent[1]["labels"]
    assert "selection" not in sent[2]["labels"]


def test_create_retries_the_form_without_the_model_label_on_409(queue: G.Queue, fake: F.FakeGateway) -> None:
    rec = G.task_record({**SPEC, "model": "new-model", "release": "rel-new", "v": 3}, "t90-a", "outline", 1, "skeleton")
    assert rec["labels"]["model"] == "new-model"
    fake.answers["/tasks"] = [(409, {"error": "labels differ"})]
    code, _body = queue.create(rec)
    assert code == 201
    sent = [c[2] for c in fake.calls]
    assert "model" in sent[0]["labels"] and "model" not in sent[1]["labels"]


def test_create_unreachable_is_logged(queue: G.Queue) -> None:
    def down(_req: urllib.request.Request, timeout: float | None = None) -> Any:
        raise OSError("down")

    queue._open = down  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(OSError):  # the holes' create (holes/after.py) tries again, then names the task
        queue.create(G.task_record(SPEC, "t90-a", "o", 1, "skeleton"))


def test_claim_and_control_fit_task_control(queue: G.Queue, fake: F.FakeGateway) -> None:
    created(queue, [G.task_record(SPEC, "t90-a", "o", 1, "skeleton")])
    code, body = queue.claim("w-1", 600, kinds=["p2m-v17"], hold_seconds=600)
    assert code == 200 and body["lease"]["id"] == "lease-1" and body["lease"]["ttl_seconds"] == 600
    assert queue.claim("w-1", 600, task="t90-a", kinds=["p2m-v17"])[0] == 200  # the task, not the kinds, is sent
    assert queue.waiting("w-1")[0] == 204
    assert queue.heartbeat("t90-a", "w-1", "lease-1")[0] == 200
    assert queue.give_back("t90-a", "w-1", "lease-1", "stopping")[0] == 200


def test_results_fit_task_result(queue: G.Queue, fake: F.FakeGateway) -> None:
    """Every result the runtime completes a task with: the submit task's (research's goldens and the package's), a
    model task's, the PII screen's, with and without closed_by."""
    for case in T.load("submit_run")["cases"]:
        if "result" in case:
            F.check_result(case["result"])
    spec = {**SPEC, "role": "submit", "proof": {"task": "t90-s1"}}
    res = SB.result(spec, Path("/w/raw/d/t"), Path("/w"), "accepted", out={"verdict": {"status": "ACCEPTED"}})
    assert queue.complete("t90-a", "w-1", "lease-1", res)[0] == 200
    row = {"steps": 3, "model_min": 1.5, "awake_min": 2.0, "tokens_in": 10, "tokens_cached": 4, "tokens_out": 2}
    model = TK.result_of(
        cast(ModelRun, {**SPEC, "caps": {}}), "raw/d/t", row, "proved", {"final": {"outcome": "proved"}}
    )
    assert queue.complete("t90-a", "w-1", "lease-1", {**model, "closed_by": "t90-other"})[0] == 200
    assert fake.calls[-1][2]["closed_by"] == "t90-other" and "closed_by" not in fake.calls[-1][2]["result"]
    assert queue.complete("t90-a", "w-1", "lease-1", TK.pii_result(cast(ModelRun, SPEC), "raw/d/t", 2))[0] == 200


def test_result_bodies_fit_result_in(results: RS.Results, fake: F.FakeGateway) -> None:
    for o in T.load("result_body")["out"]:
        if o.get("body"):
            code, _r = results.post_result(o["body"])
            assert code in (200, 201)
    for case in T.load("submit_run")["cases"]:
        for _m, _p, body in case["posted"]:
            F.check_result_in(body)
    assert all(c[3] == "Bearer test-key" for c in fake.calls)


def test_public_lists_page_over_the_goldens(results: RS.Results, fake: F.FakeGateway) -> None:
    rs = RS.fetch_results(results)
    assert len(rs) == len(F.golden("results")["results"])
    ts = RS.fetch_tasks(results)
    assert [t["id"] for t in ts] == [t["id"] for t in F.golden("tasks")["tasks"]]
    assert [c[3] for c in fake.calls] == [None] * 4  # public: no key sent
    res = RS.reconcile(results, since="2026-01-01", fetch=lambda _t: None, verdict=None, out=NOLOG)
    assert res["rows"] == [] and res["bad"] == 0  # the golden list has no submit task


def test_result_list_error(results: RS.Results, fake: F.FakeGateway) -> None:
    fake.answers["/results"] = [(503, {"error": "busy"})]
    with pytest.raises(RuntimeError, match="HTTP 503 busy"):
        RS.fetch_results(results)


def test_stats_and_slot_log(
    queue: G.Queue, fake: F.FakeGateway, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", fake.open)
    stats = queue.stats()
    assert stats["nodes"] == F.golden("stats")["nodes"]
    created(queue, [G.task_record(SPEC, "t90-a", "o", 1, "skeleton")])
    rec = G.log_slots(tmp_path, "start", queue, queue.stats)
    assert rec["start"]["nodes"] == {k: stats["nodes"][k] for k in ("online", "slots", "busy", "held", "paused")}
    assert rec["start"]["project"] == {"leased_model": 0, "queued_model": 1}
    assert fake.list_queries == [{"state": "queued,leased"}]  # the open tasks only, never the finished ones
    rec = G.log_slots(tmp_path, "start", queue, queue.stats)
    assert len(rec["resumed"]) == 1
    rec = G.log_slots(tmp_path, "end", None, lambda: json.loads("{nope"))
    assert rec["end"]["error"] == "stats: JSONDecodeError"


class Listed:
    """A queue client that answers `list` with what it was given, whatever was asked."""

    def __init__(self, tasks: list[dict[str, Any]], honour: bool) -> None:
        self.tasks, self.honour = tasks, honour
        self.asked: list[tuple[str, str, str]] = []

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
        self.asked.append((state, kind, exported))
        states = state.split(",") if state and self.honour else []
        return 200, {"tasks": [t for t in self.tasks if not states or t["state"] in states]}


@pytest.mark.parametrize("honour", [True, False])
def test_slot_snapshot_lists_open_tasks_only(honour: bool) -> None:
    def t(i: int, state: str, **kw: Any) -> dict[str, Any]:
        return {"id": f"t90-{i}", "state": state, "kind": "p2m-v17", "role": "hole", **kw}

    tasks = [
        t(1, "leased"),
        t(2, "leased"),
        t(3, "queued"),
        t(4, "queued", role="assembly"),  # no model slot
        t(5, "leased", kind="p2m-submit", role=None),  # no model slot
        *[t(10 + i, state) for i, state in enumerate(["done", "failed", "cancelled"] * 3)],
    ]
    client = Listed(tasks, honour)  # honour False: a gateway that ignores the state filter and lists everything
    snap = G.slot_snapshot(cast(Any, client), lambda: {"nodes": {"online": 2, "slots": 4}, "updated": "u"}, lambda: 0.0)
    assert client.asked == [("queued,leased", "", "")]
    assert snap["project"] == {"leased_model": 2, "queued_model": 1}
    assert snap["nodes"] == {"online": 2, "slots": 4} and snap["stats_updated"] == "u"
