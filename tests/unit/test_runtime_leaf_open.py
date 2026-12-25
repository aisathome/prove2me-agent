# SPDX-License-Identifier: Apache-2.0
"""The open check before a model task (runtime/leaf_open.py), the route that ends a task whose leaf is closed
(runtime/task.py), and the client's words for a refused prove2me key (common/prove2me.py)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from prove2me_agent.common import prove2me as api
from prove2me_agent.runtime import config
from prove2me_agent.runtime import leaf_open as LO
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
BASE = "https://p2m.invalid/api/v1"
TID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


def spec_of(**kw: Any) -> ModelRun:
    s: Json = {
        "v": 2,
        "task": "t90-p2m-0a1b2c-s1-h02",
        "date": "2030-01-02",
        "trial": "t90",
        "leaf": "N01",
        "leaf_id": "p2m-0a1b2c",
        "theorem": "Foo.bar",
        "group": "open-hard",
    }
    s.update(kw)
    return cast(ModelRun, s)


def search(status: str = "Proved", name: str = "Foo.bar", tid: str = TID, dep: str | None = None) -> bytes:
    other = {"id": "ffffffff-0000-4000-8000-000000000000", "theorem_name": name, "status": "Open"}
    row = {"id": tid, "theorem_name": name, "status": status, "deprecated_at": dep}
    return json.dumps({"tags": [], "theorems": [other, row]}).encode()


class Search:
    """prove2me's public search, faked at the transport: each answer in turn (a status and body, or an exception)."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        assert method == "GET" and body is None and timeout == LO.TIMEOUT_S
        self.urls.append(url)
        self.headers.append(headers)
        a = self.answers.pop(0)
        if isinstance(a, BaseException):
            raise a
        return a


class Queue:
    """The gateway's queue: the project's tasks, listed by state and kind; cancels recorded."""

    def __init__(self, tasks: list[Json], list_code: int = 200) -> None:
        self.tasks, self.list_code = tasks, list_code
        self.any_state = False  # True: a gateway that ignores the state filter
        self.lists: list[tuple[str, str]] = []
        self.cancelled: list[tuple[str, Json]] = []

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
        self.lists.append((state, kind))
        states = state.split(",") if state else []
        if self.any_state:
            states = []
        got = [t for t in self.tasks if (not states or t["state"] in states) and (not kind or t["kind"] == kind)]
        return self.list_code, {"tasks": got}

    def get(self, task: str) -> tuple[int, Any]:
        raise AssertionError("not used")

    def create(self, task: Json) -> tuple[int, Any]:
        raise AssertionError("not used")

    def call(self, method: str, path: str = "", body: Json | None = None) -> tuple[int, Any]:
        assert method == "POST" and path.endswith("/cancel")
        self.cancelled.append((path.split("/")[1], body or {}))
        return 200, {}

    def cancel(self, task: str, reason: str = "") -> tuple[int, Any]:
        raise AssertionError("closed_by is sent")

    @staticmethod
    def _t(task: str) -> str:
        return "/" + task


def task(tid: str, state: str = "queued", kind: str = "p2m-v17", **labels: str) -> Json:
    return {"id": tid, "state": state, "kind": kind, "labels": {"leaf": "p2m-0a1b2c", "trial": "t90", **labels}}


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


def checker(
    tmp_path: Path, transport: Search, queue: Queue | None = None, clock: Clock | None = None
) -> tuple[LO.OpenCheck, list[str]]:
    logs: list[str] = []
    c = LO.OpenCheck(tmp_path, BASE, queue, 1800, transport=transport, clock=clock or Clock(), log=logs.append)
    return c, logs


@pytest.mark.parametrize(
    ("status", "dep", "verdict"),
    [("Proved", None, "closed_elsewhere"), ("Open", None, "open"), ("Open", "2030-01-01", "closed_elsewhere")],
)
def test_status_from_the_public_search(tmp_path: Path, status: str, dep: str | None, verdict: str) -> None:
    s = Search((200, search(status, dep=dep)))
    c, _ = checker(tmp_path, s)
    st = c.check(spec_of())
    assert st is not None and st.verdict == verdict and st.status == status and st.deprecated_at == dep
    assert s.urls == [BASE + "/search?q=Foo.bar"]
    assert not any(k.lower() == "authorization" for k in s.headers[0])  # no key: the search is public


def test_a_closed_leaf_names_the_theorem() -> None:
    st = LO.Standing(verdict="closed_elsewhere", status="Proved", deprecated_at=None, submit=None, at="x")
    assert st.why("Foo.bar") == "closed elsewhere: Foo.bar is Proved on prove2me"
    assert LO.Standing(verdict="open", status="Open", deprecated_at=None, submit=None, at="x").why("Foo.bar") == ""


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (TimeoutError("timed out"), "TimeoutError"),
        (OSError("down"), "OSError"),
        ((503, b"busy"), "HTTP 503"),
        ((429, b"slow"), "HTTP 429"),
        ((200, b"{not json"), "unreadable answer"),
        ((200, b'{"theorems": {}}'), "malformed answer"),
        ((200, search(name="Foo.baz")), "not found"),  # another theorem's name
        ((200, search(tid="99999999-0000-4000-8000-000000000000")), "not found"),  # another theorem's id
        ((200, json.dumps({"theorems": [{"id": TID, "theorem_name": "Foo.bar"}]}).encode()), "no status"),
    ],
)
def test_fails_open_and_caches_nothing(tmp_path: Path, answer: Any, said: str) -> None:
    s = Search(answer, (200, search("Proved")))
    c, logs = checker(tmp_path, s)
    assert c.check(spec_of()) is None
    assert len(logs) == 1 and said in logs[0] and logs[0].endswith("the task runs")
    st = c.check(spec_of())  # nothing was cached: the next task asks again
    assert st is not None and st.verdict == "closed_elsewhere" and len(s.urls) == 2


def test_a_401_from_the_search_has_its_own_line(tmp_path: Path) -> None:
    c, logs = checker(tmp_path, Search((401, b'{"error": "Missing or invalid Authorization header"}')))
    assert c.check(spec_of()) is None
    assert logs == [f"[t90-p2m-0a1b2c-s1-h02] open check: {LO.SEARCH_401}; the task runs"]


def verdict(c: LO.OpenCheck, spec: ModelRun) -> str | None:
    st = c.check(spec)
    return st.verdict if st is not None else None


def test_one_answer_per_leaf_is_kept_for_the_cache_time(tmp_path: Path) -> None:
    clock = Clock()
    s = Search((200, search("Open")), (200, search("Proved")))
    c, _ = checker(tmp_path, s, clock=clock)
    assert verdict(c, spec_of()) == "open"
    clock.t += 1799
    assert verdict(c, spec_of(task="t91-p2m-0a1b2c-s2")) == "open"  # another task of the leaf: the cache
    assert len(s.urls) == 1
    f = tmp_path / "queue" / "leaf-open" / "p2m-0a1b2c.json"
    assert json.loads(f.read_text())["standing"]["verdict"] == "open"
    other, _ = checker(tmp_path, Search(), clock=clock)  # another worker on this host reads the same file
    assert verdict(other, spec_of()) == "open"
    clock.t += 2
    assert verdict(c, spec_of()) == "closed_elsewhere" and len(s.urls) == 2  # past 30 min: asked again
    f.write_text("{not json")
    assert c._cached("p2m-0a1b2c") is None  # pyright: ignore[reportPrivateUsage] - a broken file is no answer
    assert c._cache_file("../x") is None  # pyright: ignore[reportPrivateUsage] - never a path out of the folder


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"group": "calibration"}, "a calibration leaf"),
        ({"probe": True}, "a probe"),
        ({"trial": "bench-t35-v23"}, "a bench"),
    ],
)
def test_exempt_tasks_ask_nothing(tmp_path: Path, kw: Json, why: str) -> None:
    assert LO.exempt(spec_of(**kw)) == why
    c, _ = checker(tmp_path, Search())  # no answer: a request would fail the test
    assert c.check(spec_of(**kw)) is None
    assert LO.exempt(spec_of()) is None


@pytest.mark.parametrize(
    ("submit", "verdict"),
    [
        (task("t90-p2m-0a1b2c-submit-aa", "queued", "p2m-submit"), "our_submission"),
        (task("t90-p2m-0a1b2c-submit-aa", "leased", "p2m-submit"), "our_submission"),
        (
            {**task("t90-p2m-0a1b2c-submit-aa", "done", "p2m-submit"), "result": {"outcome": "pending"}},
            "open",  # a pending outcome stays after a later rejection
        ),
        (
            {**task("t90-p2m-0a1b2c-submit-aa", "done", "p2m-submit"), "outcome": "accepted"},
            "open",
        ),  # Proved on prove2me tells it
        ({**task("t90-p2m-0a1b2c-submit-aa", "done", "p2m-submit"), "result": {"outcome": "rejected"}}, "open"),
        ({**task("t90-p2m-ffffff-submit-aa", "queued", "p2m-submit"), "labels": {"leaf": "p2m-ffffff"}}, "open"),
    ],
)
def test_our_own_submission_closes_the_leaf(tmp_path: Path, submit: Json, verdict: str) -> None:
    q = Queue([submit, task("t90-p2m-0a1b2c-s1-h03")])
    c, _ = checker(tmp_path, Search((200, search("Open"))), q)
    st = c.check(spec_of())
    assert st is not None and st.verdict == verdict and q.lists == [("queued,leased", "p2m-submit")]
    if verdict == "our_submission":
        assert st.submit == "t90-p2m-0a1b2c-submit-aa" and "submit task t90-p2m-0a1b2c-submit-aa" in st.why("Foo.bar")


def test_our_submission_with_the_state_filter_ignored(tmp_path: Path) -> None:
    done = {**task("t90-p2m-0a1b2c-submit-aa", "done", "p2m-submit"), "result": {"outcome": "pending"}}
    q = Queue([done, task("t90-p2m-0a1b2c-s1-h03")])
    q.any_state = True
    assert LO.our_submission(q, "p2m-0a1b2c") is None  # a finished submit task that is listed all the same
    q.tasks.append(task("t90-p2m-0a1b2c-submit-ab", "leased", "p2m-submit"))
    assert LO.our_submission(q, "p2m-0a1b2c") == "t90-p2m-0a1b2c-submit-ab"


def test_our_submit_tasks_unread(tmp_path: Path) -> None:
    c, logs = checker(tmp_path, Search((200, search("Open"))), Queue([], list_code=503))
    assert c.check(spec_of()) is None and "our submit tasks not read" in logs[0]  # an open leaf: it runs
    c, logs = checker(tmp_path / "b", Search((200, search("Proved"))), Queue([], list_code=503))
    st = c.check(spec_of())
    assert st is not None and st.verdict == "closed_elsewhere" and logs == []  # prove2me's answer is enough


def test_cancel_queued_takes_the_leafs_model_tasks_only() -> None:
    q = Queue(
        [
            task("t90-p2m-0a1b2c-s1-h02"),  # the task itself
            task("t90-p2m-0a1b2c-s1-h03"),
            task("t91-p2m-0a1b2c-s1", trial="t91"),  # the same leaf in another trial
            task("t90-p2m-0a1b2c-s1-h04", "leased"),  # running: it finishes
            task("t90-p2m-0a1b2c-submit-aa", kind="p2m-submit"),
            task("t90-p2m-0a1b2c-cal", group="calibration"),
            task("bench-x-p2m-0a1b2c-s1", trial="bench-x"),
            {**task("t90-p2m-ffffff-s1"), "labels": {"leaf": "p2m-ffffff"}},
        ]
    )
    logs: list[str] = []
    got = LO.cancel_queued(q, spec_of(), "closed elsewhere: Foo.bar is Proved on prove2me", logs.append)
    assert got == ["t90-p2m-0a1b2c-s1-h03", "t91-p2m-0a1b2c-s1"]
    assert [b["closed_by"] for _, b in q.cancelled] == ["t90-p2m-0a1b2c-s1-h02"] * 2
    assert q.lists == [("queued", "")] and len(logs) == 2
    q = Queue([task("t90-p2m-0a1b2c-s1-h03")], list_code=500)
    assert LO.cancel_queued(q, spec_of(), "why", logs.append) == [] and "HTTP 500" in logs[-1]


def test_the_check_is_configured_without_a_key() -> None:
    oc = config.open_check({})
    assert oc == config.OpenCheckConfig(api_base=config.DEFAULT_API_BASE, cache_s=1800.0)
    assert config.open_check({"P2M_OPEN_CHECK_S": "0"}) is None
    assert config.open_check({"P2M_OPEN_CHECK_S": "60", "P2M_API_BASE": "https://x.invalid/"}) == (
        config.OpenCheckConfig(api_base="https://x.invalid", cache_s=60.0)
    )
    with pytest.raises(config.ConfigError, match="P2M_OPEN_CHECK_S"):
        config.open_check({"P2M_OPEN_CHECK_S": "soon"})
    with pytest.raises(config.ConfigError, match="P2M_API_BASE"):
        config.open_check({"P2M_API_BASE": "prove2.me"})


# ----------------------------------------------------------------------------- a refused prove2me key


@pytest.mark.parametrize("policy", [api.SELECTION, api.SUBMIT])
def test_a_refused_key_says_so(policy: api.Policy) -> None:
    logs: list[str] = []
    slept: list[float] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> api.Answer:
        return 401, b'{"error": "invalid api key"}'

    c = api.Prove2meClient(BASE, "key", policy=policy, transport=transport, sleep=slept.append, log=logs.append)
    with pytest.raises(api.KeyRejected, match=r"^prove2me key expired or revoked"):
        c.token()
    assert logs == ["prove2me key expired or revoked (HTTP 401 on the token refresh)"]
    assert slept == [] and c.requests == 1  # never retried


def test_a_get_refused_with_a_token_says_so() -> None:
    logs: list[str] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> api.Answer:
        if method == "POST":
            return 200, json.dumps({"access_token": "tok", "expires_at": 4e9}).encode()
        return 401, b"no"

    c = api.Prove2meClient(BASE, "key", policy=api.SUBMIT, transport=transport, sleep=lambda _s: None, log=logs.append)
    assert c.get("/theorems/x?y=1") == (401, {"error": "no"})
    assert logs[-1] == "GET /theorems/x: HTTP 401 (prove2me key expired or revoked, or its token refused)"
