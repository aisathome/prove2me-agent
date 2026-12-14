# SPDX-License-Identifier: Apache-2.0
# pyright: strict
"""The named steps of the submit task, the reconcile and the poster, each alone: what one step decides, without the
steps around it. The functions as a whole are held to the research runtime's answers
(test_runtime_research_v22.py, test_runtime_post.py)."""

from __future__ import annotations

import json
import os
import urllib.error
from pathlib import Path
from typing import Any, get_args

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from prove2me_agent.common.prove2me import SUBMIT, Prove2meClient, Transient
from prove2me_agent.runtime import submit as SB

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
