# SPDX-License-Identifier: Apache-2.0
# pyright: strict
"""The named steps of the submit task, the reconcile and the poster, each alone: what one step decides, without the
steps around it. The functions as a whole are held to the research runtime's answers
(test_runtime_research_v22.py, test_runtime_post.py)."""

from __future__ import annotations

import json
import os
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast, get_args

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from prove2me_agent.common.prove2me import SUBMIT, Prove2meClient, Transient
from prove2me_agent.runtime import results as RS
from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime import submit as SB
from prove2me_agent.runtime.post import plan as P

Json = dict[str, Any]
THEOREM_ID = "0a1b2c3d-0000-4000-8000-000000000001"
SOLUTION = "theorem bar (n : Nat) : n = n := rfl\n"
MIRROR = "theorem bar (n : Nat) : n = n := by\n  sorry\n"
LEAF: Json = {"id": "N01", "theorem_id": THEOREM_ID, "theorem_name": "Foo.bar", "selection": "sel", "trial": "t90"}
PROOF = SB.Proof(
    theorem_id=THEOREM_ID,
    theorem_name="Foo.bar",
    solution=SOLUTION.encode(),
    explanation="By rfl.",
    imports=[],
    statement="(n : Nat) : n = n",
    proof_type="prove",
)


def nolog(_m: str) -> None:
    return None


def nosleep(_s: float) -> None:
    return None


# ----------------------------------------------------------------------------- submit.submit_proof


def folder(tmp: Path, **files: str | None) -> tuple[Path, Path]:
    """(raw root, a submit task's folder) with a proof every check passes; `files` replaces or (None) leaves out."""
    raw = tmp / "raw"
    d = raw / "2030-01-02" / "t90-p2m-0a1b2c-submit-x"
    d.mkdir(parents=True)
    texts: dict[str, str | None] = {
        "leaf.json": json.dumps(LEAF),
        "solution.lean": SOLUTION,
        "explanation.md": "By rfl.",
        **files,
    }
    for name, text in texts.items():
        if text is not None:
            (d / name).write_text(text)
    m = raw / "sel" / "mirror" / "Theorems" / "Thm_Foo_bar.lean"
    m.parent.mkdir(parents=True)
    m.write_text(MIRROR)
    return raw, d


def test_an_earlier_final_verdict_is_the_result_and_a_pending_one_is_not() -> None:
    assert SB.settled_before(None) is None
    assert SB.settled_before({"submitted": False, "verify_post": {"http": 400}}) is None
    assert SB.settled_before({"submitted": True, "verify_post": {"submission_id": "s"}}) is None  # still pending
    done = SB.settled_before({"submitted": True, "verdict": {"status": "ACCEPTED"}, "result": "error"})
    assert done is not None and (done["result"], done["code"]) == ("accepted", 0) and "reason" not in done
    no = SB.settled_before({"submitted": True, "verdict": {"status": "REJECTED", "error_message": "no"}})
    assert no is not None and (no["result"], no["code"], no["reason"]) == ("rejected", 5, "REJECTED: no")


def test_an_intent_without_a_submission_id_ends_the_run(tmp_path: Path) -> None:
    posted: Json = {"submitted": True, "verify_post": {"submission_id": "s-1"}}
    assert SB.lost_post(tmp_path, None, False) is None  # no intent
    (tmp_path / SB.INTENT).write_text("{}")
    lost = SB.lost_post(tmp_path, None, False)
    assert lost is not None and (lost["result"], lost["code"], lost["submitted"]) == ("error", 4, None)
    assert SB.lost_post(tmp_path, {"submitted": False, "verify_post": {"http": 400}}, False) is not None
    assert SB.lost_post(tmp_path, posted, False) is None  # the POST is accounted for: its verdict is polled
    assert SB.lost_post(tmp_path, None, True) is None  # a dry run posts nothing either way


def test_the_checks_without_a_request_refuse_in_order(tmp_path: Path) -> None:
    said: list[str] = []
    raw, d = folder(tmp_path / "ok")
    proof = SB.read_proof(d, raw, said.append)
    assert proof == PROOF and [s.split(":")[0] for s in said] == ["explanation", "mirror"]

    def refusal(name: str, **files: str | None) -> str:
        raw, d = folder(tmp_path / name, **files)
        got = SB.read_proof(d, raw, nolog)
        assert isinstance(got, SB.Refusal) and got.code == 2
        return got.reason

    codex = json.dumps({**LEAF, "trial": "t9-codex"})
    assert "Codex ceiling control" in refusal("codex", **{"leaf.json": codex, "explanation.md": None})
    assert refusal("expl", **{"explanation.md": None, "solution.lean": "sorry"}).startswith("no explanation")
    assert refusal("sorry", **{"solution.lean": "theorem bar : 1 = 1 := sorry\n"}).startswith("solution has sorry")
    imported = "import Theorems.Thm_Foo_baz\n" + SOLUTION
    assert refusal("import", **{"solution.lean": imported}).endswith("(Theorems.Thm_Foo_baz)")
    fp = {"imports": [{"module": "Theorems.Thm_Foo_baz", "name": "Foo.baz", "author": "alice"}]}
    credited = {"leaf.json": json.dumps({**LEAF, "fp": fp}), "solution.lean": imported}
    assert refusal("credit", **credited).endswith(": Foo.baz")
    other = json.dumps({**LEAF, "theorem_name": "Foo.other"})
    assert refusal("mirror", **{"leaf.json": other}).startswith("no mirror under")


BEFORE: Json = {"http": 200, "status": "Open", "mathlib_rev": None, "statement_matches_mirror": True}
OPEN: Json = {"status": "Open", "mathlib_rev": None}


@pytest.mark.parametrize(
    ("before", "theorem", "imports", "found"),
    [
        ({}, {}, [], "open"),
        ({}, {"status": "open", "mathlib_rev": SB.ENV}, [{"ok": True}], "open"),
        ({}, {}, [{"ok": True}, {"ok": False}], "import_not_proved"),
        ({}, {"status": "Proved"}, [{"ok": False}], "import_not_proved"),  # asked first
        ({}, {"status": "Proved"}, [], "closed_elsewhere"),
        ({}, {"status": "Proved", "mathlib_rev": "deadbeef"}, [], "not_open"),  # closed in another environment
        ({"statement_matches_mirror": False}, {"status": "Proved"}, [], "not_open"),  # another statement
        ({"statement_matches_mirror": False}, {}, [], "not_open"),
        ({}, {"mathlib_rev": "deadbeef"}, [], "not_open"),
        ({}, {"status": None}, [], "not_open"),
        ({"http": 404}, {}, [], "not_open"),
        ({"http": 404}, {"status": "Proved"}, [], "not_open"),
    ],
)
def test_what_prove2me_shows_before_a_post(before: Json, theorem: Json, imports: list[Json], found: str) -> None:
    assert SB.standing({**BEFORE, **before}, {**OPEN, **theorem}, imports) == found


# what each standing ends the run with before any post (None: the run goes on to the post)
ENDS: dict[SB.Standing, tuple[str, int] | None] = {
    "import_not_proved": ("refused", 3),
    "closed_elsewhere": ("closed_elsewhere", 7),
    "not_open": ("refused", 3),
    "open": None,
}


@pytest.mark.parametrize("found", get_args(SB.Standing))
def test_only_an_open_theorem_goes_on_to_the_post(found: SB.Standing) -> None:
    assert set(ENDS) == set(get_args(SB.Standing))
    end = ENDS[found]
    out: Json = {"at": "now", "before": dict(BEFORE)}
    said: list[str] = []
    stopped = SB.stopped_before_post(out, {"status": "Proved"}, found, said.append)
    assert stopped is (end is not None)
    if end is None:
        assert out == {"at": "now", "before": BEFORE} and not said
        return
    assert out["submitted"] is False and len(said) == 1
    assert (out["result"], out["code"]) == end
    assert ("closed_elsewhere" in out) is (end[0] == "closed_elsewhere")


class Prove2me:
    """A scripted prove2me behind the client's transport: each POST /verify takes the next of `posts` (a status and
    a body, or an exception to raise). `seen` is, per request, the method and whether the intent was on disk."""

    def __init__(self, d: Path, posts: list[tuple[int, Any] | Exception]) -> None:
        self.d, self.posts = d, list(posts)
        self.seen: list[tuple[str, bool]] = []

    def transport(self, method: str, url: str, _h: dict[str, str], _b: bytes | None, _t: float) -> tuple[int, bytes]:
        self.seen.append((f"{method} {url.rsplit('/', 1)[-1]}", (self.d / SB.INTENT).exists()))
        answer = self.posts.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer[0], json.dumps(answer[1]).encode()

    def client(self) -> Prove2meClient:
        c = Prove2meClient("https://p2m.invalid/api/v1", "k", policy=SUBMIT, transport=self.transport, sleep=nosleep)
        c._token = {"access_token": "tok", "expires_at": 4e9}  # pyright: ignore[reportPrivateUsage] - no refresh
        return c


def post(
    d: Path, posts: list[tuple[int, Any] | Exception], sync: list[bool] | None = None
) -> tuple[Prove2me, Json, list[Any], tuple[int, str | None]]:
    """post_under_intent against a scripted prove2me: (the server, the record, the events in order, its result)."""
    server = Prove2me(d, posts)
    events: list[Any] = []
    answers = list(sync or [])

    def synced() -> bool:
        events.append(("sync", (d / SB.INTENT).exists()))
        return answers.pop(0) if answers else True

    def sleep(s: float) -> None:
        events.append(("sleep", s, (d / SB.INTENT).exists()))

    out: Json = {}
    got = SB.post_under_intent(
        d, server.client(), PROOF, out, sync=synced, sleep=sleep, say=nolog, out_log=lambda m: events.append("out")
    )
    return server, out, events, got


def test_the_intent_is_written_and_synced_before_the_post(tmp_path: Path) -> None:
    server, out, events, got = post(tmp_path, [(200, {"submission_id": "s-1", "token": "secret"})])
    assert got == (200, "s-1")
    assert server.seen == [("POST verify", True)] and events == [("sync", True), "out"]
    assert (tmp_path / SB.INTENT).exists()  # it stays: the caller's submit.json takes over
    intent = json.loads((tmp_path / SB.INTENT).read_text())
    assert set(intent) == {"at", "solution_sha256"} and len(intent["solution_sha256"]) == 64
    assert out["verify_post"]["http"] == 200 and "secret" not in json.dumps(out)


def test_the_sync_comes_before_the_post(tmp_path: Path) -> None:
    order: list[str] = []

    class Ordered(Prove2me):
        def transport(
            self, method: str, url: str, _h: dict[str, str], _b: bytes | None, _t: float
        ) -> tuple[int, bytes]:
            order.append("post")
            return super().transport(method, url, _h, _b, _t)

    def synced() -> bool:
        order.append("sync")
        return True

    server = Ordered(tmp_path, [(200, {"submission_id": "s-1"})])
    SB.post_under_intent(tmp_path, server.client(), PROOF, {}, sync=synced, sleep=nosleep, say=nolog, out_log=nolog)
    assert order == ["sync", "post"]


def test_no_post_without_a_synced_intent(tmp_path: Path) -> None:
    server = Prove2me(tmp_path, [])
    with pytest.raises(Transient, match="nothing posted"):
        SB.post_under_intent(
            tmp_path, server.client(), PROOF, {}, sync=lambda: False, sleep=nosleep, say=nolog, out_log=nolog
        )
    assert server.seen == [] and not (tmp_path / SB.INTENT).exists()


def test_a_post_that_was_not_made_is_tried_again_without_its_intent(tmp_path: Path) -> None:
    refused = urllib.error.URLError(ConnectionRefusedError(111, "refused"))
    server, _out, events, got = post(tmp_path, [refused, (429, "slow"), (200, {"submission_id": "s-2"})])
    assert got == (200, "s-2") and server.seen == [("POST verify", True)] * 3
    # between two tries the intent is gone: a stop there leaves nothing that looks like a post
    assert [e for e in events if e != "out"] == [
        ("sync", True),
        ("sleep", SB.POST_WAIT_S[0], False),
        ("sync", True),
        ("sleep", SB.POST_WAIT_S[1], False),
        ("sync", True),
    ]
    server, _out, events, got = post(tmp_path, [(429, "slow")] * 4)
    assert got == (429, None) and len(server.seen) == len(SB.POST_WAIT_S) + 1
    assert (tmp_path / SB.INTENT).exists()  # the last try's: `post_failed` withdraws it for a 4xx


def test_a_post_that_may_have_been_made_is_never_repeated(tmp_path: Path) -> None:
    server, out, events, got = post(tmp_path, [TimeoutError("timed out"), (200, {"submission_id": "never"})])
    assert got == (-1, None) and server.seen == [("POST verify", True)]
    assert (tmp_path / SB.INTENT).exists() and not [e for e in events if e[0] == "sleep"]
    assert out["verify_post"] == {"http": -1, "error": "TimeoutError", "sent": None}
    server, _out, _events, got = post(tmp_path, [(500, "oops"), (200, {"submission_id": "never"})])
    assert got == (500, None) and len(server.seen) == 1  # only 429 and never-sent are certain


def test_a_post_without_a_submission_id(tmp_path: Path) -> None:
    for st, cleared in ((400, True), (404, True), (429, True), (500, False), (-1, False), (200, False), (0, False)):
        SB.write_intent(tmp_path, b"x")
        res = SB.post_failed(tmp_path, st)
        assert (res["result"], res["code"]) == ("error", 4) and list(res) == ["result", "code", "reason"]
        assert (tmp_path / SB.INTENT).exists() is (not cleared)
        assert ("refused by prove2me" in res["reason"]) is cleared
        assert ("nothing is posted again" in res["reason"]) is (not cleared)


def test_the_record_is_written_without_the_runs_own_result(tmp_path: Path) -> None:
    synced: list[str] = []

    def sync() -> bool:
        synced.append((tmp_path / "submit.json").read_text())
        return False  # a failed sync after the POST changes nothing: the record is on this host

    out: Json = {"leaf": "x", "submitted": True, "result": "accepted", "reason": "r", "code": 0}
    SB.write_record(tmp_path, out, sync)
    assert json.loads(synced[0]) == {"leaf": "x", "submitted": True}
    SB.write_record(tmp_path, {"leaf": "y"}, None)
    assert SB.earlier_record(tmp_path, False) == {"leaf": "y"} and SB.earlier_record(tmp_path, True) is None
    assert SB.submission_id({"submitted": True, "verify_post": {"submission_id": "s"}}) == "s"
    assert SB.submission_id({"submitted": False, "verify_post": {"submission_id": "s"}}) is None
    assert SB.submission_id({"submitted": True}) is None


def test_the_verdict_is_polled_until_it_is_final(tmp_path: Path) -> None:
    server = Prove2me(tmp_path, [(200, {"status": "PENDING"}), (200, {"status": "REJECTED", "error_message": "no"})])
    out: Json = {"submitted": True}
    slept: list[float] = []
    logged: list[str] = []
    SB.await_verdict(server.client(), "s-1", out, polls=5, poll_s=15, sleep=slept.append, out_log=logged.append)
    assert slept == [15, 15] and out["verdict"] == {"http": 200, "status": "REJECTED", "error_message": "no"}
    SB.conclude(out)
    assert (out["result"], out["code"], out["reason"]) == ("rejected", 5, "REJECTED: no")
    waiting: Json = {"submitted": True}
    SB.await_verdict(
        Prove2me(tmp_path, []).client(), "s-1", waiting, polls=0, poll_s=15, sleep=nosleep, out_log=logged.append
    )
    SB.conclude(waiting)
    assert "verdict" not in waiting and (waiting["result"], waiting["code"]) == ("pending", 5)
    assert "still PENDING after 0 min" in logged[-1] and "reason" not in waiting


# ----------------------------------------------------------------------------- results.reconcile

RECORD: Json = {
    "at": "2030-01-02T09:00:00Z",
    "submitted": True,
    "theorem_id": THEOREM_ID,
    "theorem_name": "Foo.bar",
    "verify_post": {"submission_id": "sub-1"},
    "verdict": {"status": "PENDING"},
}
SUBMIT_TASK: Json = {
    "id": "t90-a-submit-1",
    "kind": "p2m-submit",
    "labels": {"campaign": "t90", "leaf": "p2m-0a1b2c"},
    "outcome": "accepted",
    "parent": "t90-a-s1",
    "state": "done",
}
RESULT_ID = RS.result_id(RS.SOURCE, "sub-1")


class Gateway:
    """The gateway's results: each POST takes the next of `answers` (201 with the result's id after them)."""

    def __init__(self, answers: list[tuple[int, Json]] | None = None) -> None:
        self.answers = list(answers or [])
        self.posted: list[Json] = []

    def post_result(self, body: Json) -> tuple[int, Json]:
        self.posted.append(body)
        if self.answers:
            return self.answers.pop(0)
        kept = {k: body[k] for k in ("state", "item", "task", "campaign") if k in body}
        return 201, {"result": {"id": RESULT_ID, **kept}}

    def results(self) -> RS.Results:
        return cast(RS.Results, self)


def evidence(tmp: Path, record: Json | None = RECORD, marker: Json | None = None) -> Callable[[str], Path | None]:
    """reconcile's fetch: the task's evidence folder with the given submit.json and runner's marker."""

    def fetch(tid: str) -> Path | None:
        d = tmp / tid
        d.mkdir(exist_ok=True)
        (d / "leaf.json").write_text(json.dumps(LEAF))
        if record is not None:
            (d / "submit.json").write_text(json.dumps(record))
        if marker is not None:
            (d / RS.MARKER).write_text(json.dumps(marker))
        return d

    return fetch


def row_of(t: Json) -> Json:
    return {"task": t["id"], "campaign": "t90", "item": "p2m-0a1b2c", "state": None, "action": None, "why": None}


def test_a_submit_task_without_a_submission_to_post(tmp_path: Path) -> None:
    on_gateway: dict[str, Json] = {"r-x": {"item": "p2m-0a1b2c", "task": "t90-a-s1", "state": "accepted"}}
    none = RS.Evidence(d=None, record=None, leaf=None, parent=None)
    folder_only = RS.Evidence(d=tmp_path, record=None, leaf=None, parent=None)
    refused = RS.Evidence(d=tmp_path, record={"submitted": False}, leaf=None, parent=None)

    def left(t: Json, ev: RS.Evidence, have: dict[str, Json]) -> tuple[int, str, str | None]:
        row = row_of(t)
        wrong = RS.without_record(t, ev, have, row)
        return wrong, row["action"], row["why"]

    quiet = {**SUBMIT_TASK, "outcome": "refused"}
    assert left(quiet, none, {}) == (0, "no evidence", None)
    assert left(quiet, folder_only, {}) == (0, "not submitted", "no submit.json")
    assert left(quiet, refused, {}) == (0, "not submitted", None)
    # the queue says the task submitted: its result must be on the gateway
    assert left(SUBMIT_TASK, none, on_gateway) == (0, "no evidence", "its result is on the gateway")
    assert left(SUBMIT_TASK, none, {}) == (
        1,
        "no evidence",
        "the queue says accepted, and no result is on the gateway",
    )
    assert left(SUBMIT_TASK, folder_only, {}) == (
        1,
        "not submitted",
        "no submit.json; the queue says accepted, and no result is on the gateway",
    )


def test_a_pending_record_asks_prove2me_for_its_verdict() -> None:
    pending: Json = {"state": "pending", "external_id": "sub-1"}
    final: Json = {"state": "accepted", "external_id": "sub-1"}
    asked: list[str] = []

    def verdict(v: Json) -> Callable[[str], Json]:
        def ask(sid: str) -> Json:
            asked.append(sid)
            return v

        return ask

    def never(_v: Json) -> Json | None:
        raise AssertionError("no verdict to build a body from")

    accepted = verdict({"status": "ACCEPTED"})
    assert RS.verdict_now(pending, None, None, never) == (pending, None)  # not asked for
    assert RS.verdict_now(final, None, accepted, never) == (final, None)  # the record is final
    assert RS.verdict_now(pending, {"state": "accepted"}, accepted, never) == (pending, None)  # the gateway's is
    assert asked == []
    assert RS.verdict_now(pending, None, accepted, lambda v: {**final, "from": v}) == (
        {**final, "from": {"status": "ACCEPTED"}},
        None,
    )
    assert RS.verdict_now(pending, {"state": "pending"}, verdict({"status": "pending"}), never) == (pending, None)
    assert RS.verdict_now(pending, None, verdict({}), never) == (pending, None)
    assert RS.verdict_now(pending, None, accepted, lambda v: None) == (pending, None)  # no body from it: the old one
    assert asked == ["sub-1"] * 4

    def down(sid: str) -> Json:
        raise RS.VerdictUnread("GET /verify: HTTP 500")

    assert RS.verdict_now(pending, None, down, never) == (
        pending,
        "verdict not read (VerdictUnread: GET /verify: HTTP 500)",
    )


def test_the_planned_action_and_every_reason_for_it() -> None:
    body: Json = {"state": "accepted", "task": "t90-a-s1", "campaign": "t90"}
    same: Json = {"state": "accepted", "task": "t90-a-s1", "campaign": "t90"}
    assert RS.planned(body, same, None, None) == ("ok", None)
    assert RS.planned(body, same, {"posted": True}, None) == ("ok", None)
    assert RS.planned(body, same, {"posted": False, "error": "HTTP 500"}, None) == (
        "ok",
        "the runner's post failed: HTTP 500",
    )
    assert RS.planned(body, None, {"posted": False}, "verdict not read (x)") == (
        "post",
        "not on the gateway; the runner's post failed: ; verdict not read (x)",
    )
    assert RS.planned(body, {**same, "state": "rejected"}, None, "verdict not read (x)") == (
        "differs",
        "gateway rejected, record accepted; verdict not read (x)",
    )


SENT: dict[Literal["post", "update", "relink"], str] = {"post": "posted", "update": "updated", "relink": "relinked"}


@pytest.mark.parametrize("action", list(SENT))
def test_a_sent_action_is_named_in_the_row_and_the_gateways_result_kept(
    action: Literal["post", "update", "relink"],
) -> None:
    assert set(SENT) | {"ok", "differs"} == set(get_args(RS.Action))
    body: Json = {
        "source": "prove2me",
        "external_id": "sub-1",
        "state": "accepted",
        "verdict": "ACCEPTED",
        "labels": {},
        "submitted_at": "2030-01-02T09:00:00Z",
    }
    old: Json = {"id": RESULT_ID, "state": "pending", "labels": {"keep": "1"}, "item": "p2m-0a1b2c"}
    gw, have, row = Gateway(), dict[str, Json](), row_of(SUBMIT_TASK)
    assert RS.send(gw.results(), body, old, action, RESULT_ID, row, have, nosleep, nolog) == 0
    assert row["action"] == SENT[action] and len(gw.posted) == 1
    assert have[RESULT_ID]["state"] == gw.posted[0]["state"] and have[RESULT_ID]["labels"] == {"keep": "1"}
    failing, have, row = Gateway([(400, {"error": "bad body"})]), dict[str, Json](), row_of(SUBMIT_TASK)
    assert RS.send(failing.results(), body, old, action, RESULT_ID, row, have, nosleep, nolog) == 1
    assert (row["action"], row["why"], have) == ("failed", "HTTP 400 bad body", {})


def test_one_submit_task_against_the_gateway(tmp_path: Path) -> None:
    def one(gw: Gateway, have: dict[str, Json], verdict: Callable[[str], Json] | None, **kw: Any) -> tuple[int, Json]:
        row = row_of(SUBMIT_TASK)
        wrong = RS.reconcile_task(
            gw.results(),
            SUBMIT_TASK,
            row,
            have,
            fetch=evidence(tmp_path, **kw),
            verdict=verdict,
            sleep=nosleep,
            out=nolog,
        )
        return wrong, row

    def unread(sid: str) -> Json:
        raise RS.VerdictUnread("GET /verify: HTTP 500")

    gw, have = Gateway(), dict[str, Json]()
    wrong, row = one(gw, have, None)
    assert (wrong, row["action"], row["state"], row["result"]) == (0, "posted", "pending", RESULT_ID)
    assert have[RESULT_ID]["state"] == "pending" and len(gw.posted) == 1
    wrong, row = one(gw, have, lambda sid: {"status": "ACCEPTED", "updated_at": "2030-01-03T00:00:00Z"})
    assert (wrong, row["action"], row["why"]) == (0, "updated", "pending -> accepted")
    assert have[RESULT_ID]["state"] == "accepted" and gw.posted[1]["state"] == "accepted"
    wrong, row = one(gw, have, unread)  # the gateway's result is final: prove2me is not asked again
    assert (wrong, row["action"], row["state"]) == (0, "ok", "pending") and len(gw.posted) == 2
    # a verdict that cannot be read and a POST that fails are each counted: two things are left wrong
    wrong, row = one(Gateway([(400, {"error": "bad body"})]), {}, unread)
    assert (wrong, row["action"], row["why"]) == (2, "failed", "HTTP 400 bad body")
    wrong, row = one(Gateway(), {}, unread)
    assert (wrong, row["action"]) == (1, "posted") and row["why"].endswith("HTTP 500)")

    # nothing here raises: evidence that does not read is the row's error
    def store_down(tid: str) -> Path | None:
        raise OSError("store down")

    row = row_of(SUBMIT_TASK)
    args = (Gateway().results(), SUBMIT_TASK, row, dict[str, Json]())
    assert RS.reconcile_task(*args, fetch=store_down, verdict=None, sleep=nosleep, out=nolog) == 1
    assert (row["action"], row["why"], row["state"]) == ("error", "OSError: store down", None)
    wrong, row = one(Gateway(), {}, None, record={"submitted": False})
    assert (wrong, row["action"], row["why"]) == (1, "not submitted", row["why"]) and "the queue says" in row["why"]


def test_the_report_names_what_is_not_plainly_ok() -> None:
    rows: list[Json] = [
        {"task": "a", "item": "p2m-1", "state": "accepted", "action": "ok", "why": None},
        {"task": "b", "item": "p2m-2", "state": "accepted", "action": "ok", "why": "the runner's post failed: x"},
        {"task": "c", "item": None, "state": None, "action": "no evidence", "why": None},
    ]
    said: list[str] = []
    RS.report(rows, {"ok": 2, "no evidence": 1}, 1, "2030-01-01", said.append)
    assert said == [
        "b: p2m-2 accepted: ok (the runner's post failed: x)",
        "c: ? -: no evidence",
        "reconcile: 3 submit task(s) since 2030-01-01: no evidence 1, ok 2; 1 left wrong",
    ]
    RS.report(rows[:1], {"ok": 1}, 0, "2030-01-01", said.append)
    assert said[-1] == "reconcile: 1 submit task(s) since 2030-01-01: ok 1"


# ----------------------------------------------------------------------------- post.plan.tasks

PLAN: Json = {
    "trial": "t35",
    "scaffold": "v27",
    "steps": 100,
    "fix_rounds": 2,
    "lanes": {"hard": {"steps": 70, "minutes": 80, "probe": True}},
    "pins": {"statement_index": "627eb1723e31"},
    "blocks": [],
}
BLOCK: Json = {"group": "open-hard", "lane": "hard", "selection": "2000-01-05-t35mh", "leaves": ["p2m-35ed0b", "N02"]}
SELECTION_LEAF: Json = {"id": "N01", "group": "g", "theorem_name": "Foo.bar"}


def block(plan: Json | None = None, **b: Any) -> P.Block:
    doc = {**PLAN, **(plan or {})}
    return P.block_settings(doc, P.plan_settings(doc), 3, {**BLOCK, **b})


def test_the_plans_own_settings() -> None:
    ps = P.plan_settings(PLAN)
    assert (ps.trial, ps.sc.scaffold, ps.band, ps.submit_auto, ps.created_by) == ("t35", "v27", 35000, False, "owner")
    bench = P.plan_settings({**PLAN, "trial": "bench-a", "paired_with": "t34", "submit": "auto", "created_by": "x"})
    assert (bench.band, bench.submit_auto, bench.created_by) == (34000, True, "x")
    assert P.plan_settings({**PLAN, "trial": "bench-a"}).band is None
    with pytest.raises(P.PlanError, match="trial 'T 35' must be"):
        P.plan_settings({**PLAN, "trial": "T 35"})
    with pytest.raises(P.PlanError, match=r"is not a scaffold of this package \(it runs v22, v27"):
        P.plan_settings({**PLAN, "scaffold": "v21"})
    assert P.ledger_isolate(PLAN, "t35") is False and P.ledger_isolate({"ledger_isolate": True}, "bench-a") is True
    with pytest.raises(P.PlanError, match="ledger_isolate is for benches"):
        P.ledger_isolate({"ledger_isolate": True}, "t35")


def test_a_blocks_setting_wins_over_its_lanes_over_the_plans_over_the_scaffolds() -> None:
    sc = scaffold.load("v27")
    blk = block(minutes=45)
    assert blk.caps == {
        "steps": 70,  # the lane's, over the plan's 100
        "minutes": 45,  # the block's, over the lane's 80
        "fix_rounds": 2,  # the plan's
        "fix_steps": sc.post.fix.steps,  # nobody says: the scaffold's
        "fix_minutes": sc.post.fix.minutes,
    }
    assert list(blk.caps) == ["steps", "minutes", "fix_rounds", "fix_steps", "fix_minutes"]
    assert blk.probe is True and block(probe=False).probe is False
    assert block(lane="default", group="open").caps["steps"] == 100
    assert blk.order == 35000 + 1 + 3 and block(order=0).order == 35001  # its place in the plan, in the band
    assert block({"trial": "bench-a"}).order == 3 and block({"trial": "bench-a"}, order=5000).order == 5000
    assert blk.pins["statement_index"] == "627eb1723e31" and blk.index is sc.post.index
    assert blk.case_cap is None and block({"case_cap": {"gpu_h": 2}}).case_cap == {"gpu_h": 2}
    assert block({"case_cap": {"gpu_h": 2}}, case_cap={"gpu_h": 1}).case_cap == {"gpu_h": 1}
    assert blk.limits == {} and block({"skeletons": 2}, hole_attempts=3).limits == {"hole_attempts": 3, "skeletons": 2}
    assert blk.leaves == ["p2m-35ed0b", "N02"]  # as the plan names them: no file is read here


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"group": "Bad Group"}, "group .* and selection .* are required"),
        ({"selection": "nope"}, "group .* and selection .* are required"),
        ({"group": "calibration"}, "the calibration lane is the calibration group"),
        ({"classes": {"p2m-ffffff": "easy"}}, "classes must map the block's leaves"),
        ({"classes": {"N02": "simple"}}, "classes must map the block's leaves"),
        ({"rubric": "xyz"}, "the rubric's 12-hex id"),
        ({"order": 999}, "order 999: 0-998 within a trial's band"),
        ({"thinking_budget": 40000}, r"thinking_budget must be -1 or 0\.\.32768"),
        ({"outline_min_holes": 0}, "outline_min_holes must be a whole number >= 1"),
        ({"skeletons": 0}, "skeletons must be a whole number >= 1, not 0"),
    ],
)
def test_a_block_the_poster_refuses_names_the_block(change: Json, says: str) -> None:
    with pytest.raises(P.PlanError, match="plan block 3: .*" + says):
        block(**change)


def test_a_block_is_refused_for_its_first_wrong_setting_and_its_pins_last() -> None:
    with pytest.raises(P.PlanError, match=r"group .* and selection"):
        block({"pins": {}}, group="", rubric="xyz", order=999)
    with pytest.raises(P.PlanError, match="the rubric's 12-hex id"):
        block({"pins": {}}, rubric="xyz", order=999)
    with pytest.raises(P.PlanError, match="so pin its export"):
        block({"pins": {}})


def spec_of(blk: P.Block, plan: Json | None = None, **kw: Any) -> Json:
    ps = P.plan_settings({**PLAN, **(plan or {})})
    kw = {"allow_pii": False, "isolate": False, **kw}
    return P.leaf_spec(ps, blk, SELECTION_LEAF, "p2m-35ed0b", "t35-p2m-35ed0b-s1", **kw)


def test_a_leafs_spec_in_the_research_posters_key_order() -> None:
    full = block(
        {"case_cap": {"gpu_h": 20}, "outline_min_holes": 2, "skeletons": 2},
        classes={"p2m-35ed0b": "hard"},
        rubric="0123456789ab",
        lane="continuation",
        group="open",
        index=True,
        probe=True,
    )
    spec = spec_of(full, {"submit": "auto", "max_tries": 3}, allow_pii=True, isolate=True)
    assert list(spec) == [
        *("v", "trial", "leaf", "selection", "group", "leaf_group", "theorem", "scaffold", "thinking_budget"),
        *("allow_pii", "caps", "lane", "rubric_class", "rubric", "order", "v5", "skeletons", "outline_min_holes"),
        *("case_cap", "ledger_isolate", "probe", "carry", "index", "leaf_id", "pins", "max_tries"),
        *("selection_label", "band", "submit"),
    ]
    assert spec["case_cap"] == {"gpu_h": 20, "from_gen": 1} and "reserve_min" not in spec
    assert (spec["max_tries"], spec["band"], spec["submit"], spec["rubric_class"]) == (3, 35000, "auto", "hard")
    assert spec["v5"] == {"role": "skeleton", "gen": 1, "task": "t35-p2m-35ed0b-s1"}
    plain = spec_of(block(lane=None, group="open"), {"trial": "bench-a"})
    assert list(plain) == [
        *("v", "trial", "leaf", "selection", "group", "leaf_group", "theorem", "scaffold", "thinking_budget"),
        *("allow_pii", "caps", "order", "v5", "index", "leaf_id", "pins", "max_tries", "selection_label"),
    ]
    assert plain["max_tries"] == 2 and plain["allow_pii"] is False
    assert (
        spec_of(block(leaves=["N01"], classes={"N01": "easy"}))["rubric_class"] == "easy"
    )  # by the selection's alias too
    assert "carry" not in spec_of(block())


def test_a_case_capped_leafs_first_outline_is_cut_to_the_cap() -> None:
    blk = block({"minutes": 110, "fix_rounds": 1, "fix_minutes": 20, "lanes": {}}, case_cap={"gpu_h": 1.5})
    spec = spec_of(blk)
    assert spec["reserve_min"] == 90 and spec["caps"]["minutes"] == 60 and spec["caps"]["fix_rounds"] == 1
    assert list(spec).index("reserve_min") == list(spec).index("case_cap") + 1
    assert blk.caps["minutes"] == 110  # the block's settings are not changed by one leaf's cut
    assert "reserve_min" not in spec_of(block(case_cap={"tasks": 4}))  # no GPU budget: nothing to cut to


def test_a_leafs_first_task_and_the_note_for_one_left_out() -> None:
    blk = block()
    ps = P.plan_settings({**PLAN, "created_by": "someone"})
    spec = P.leaf_spec(ps, blk, SELECTION_LEAF, "p2m-35ed0b", "t35-p2m-35ed0b-s1", allow_pii=False, isolate=False)
    t = P.first_task(ps, blk, SELECTION_LEAF, spec, "t35-p2m-35ed0b-s1")
    assert (t["id"], t["order"], t["created_by"]) == ("t35-p2m-35ed0b-s1", blk.order, "someone")
    assert t["title"] == "prove2me t35 N01 (open-hard, hard lane)" and t["spec"] is spec
    assert P.first_task(ps, block(lane=None), SELECTION_LEAF, spec, "x")["title"] == "prove2me t35 N01 (open-hard)"
    hits: list[Json] = [{"kind": "email", "in": "prompt"}, {"kind": "phone", "in": "Def_Foo"}]
    assert P.pii_note(SELECTION_LEAF, hits) == (
        "N01: the gateway would refuse it as personal data (2 hits, e.g. email in prompt)"
    )
