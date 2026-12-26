# SPDX-License-Identifier: Apache-2.0
# pyright: strict
"""A disproof's submit task: the task a disproved leaf adds (only under `submit_disproofs`), the file prove2me takes
(our `solution_neg` renamed `solution`, checked again before the post), no platform theorem in it, and prove2me's
`proof_type` in the POST, the records and the summary. Invented leaves and files; prove2me is scripted."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

import research_v22 as T
from aisathome_harness.queue import Reply

from prove2me_agent.common.prove2me import SUBMIT, Prove2meClient
from prove2me_agent.runtime import spec as SP
from prove2me_agent.runtime import submit as SB
from prove2me_agent.runtime.holes import explain as X
from prove2me_agent.runtime.ops import summary as SM
from prove2me_agent.runtime.ops import tasks as TO

Json = dict[str, Any]
BASE = "https://p2m.invalid/api/v1"
NEG = (
    "import Mathlib\n\n-- `solution_neg`: a counterexample\ntheorem solution_neg : ¬ (∀ n : Nat, n = n + 1) := by\n"
    "  simp\n"
)
POSTED = (
    "import Mathlib\n\n-- `solution_neg`: a counterexample\ntheorem solution : ¬ (∀ n : Nat, n = n + 1) := by\n  simp\n"
)
SOL = "import Mathlib\n\ntheorem solution (n : Nat) : n = n + 1 := by\n  sorry\n"
EXPLANATION = "The statement as formalised in Lean is false: n = 0 is a counterexample.\n"
DISPROVED: Json = {"outcome": "disproved", "proved": False, "file": "neg", "same_expr": True, "verified": SB.VERIFIED}
PROOF_TASK = "t90-p2m-0a1b2c-s1"


def nolog(_m: object) -> None:
    return None


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def model_spec(**kw: Any) -> Json:
    s: Json = {
        "v": 2,
        "task": PROOF_TASK,
        "date": "2030-01-01",
        "trial": "t90",
        "leaf": "N01",
        "leaf_id": "p2m-0a1b2c",
        "selection": "2030-01-01-t90",
        "theorem": "Foo.bar",
        "scaffold": "v22",
        "group": "open",
        "bundle": "sha256-" + "0" * 64,
        "submit": "auto",
        "submit_disproofs": True,
    }
    s.update(kw)
    return s


class Queue:
    def __init__(self) -> None:
        self.created: list[Json] = []

    def create(self, task: Json) -> Reply:
        self.created.append(task)
        return Reply(201, {"task": {"id": task["id"]}})


def evidence(raw: Path) -> Path:
    """A task's evidence after our check disproved its leaf, with its model's unproved solution beside it."""
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "solution_neg.lean").write_text(NEG)
    (raw / "solution.lean").write_text(SOL)
    (raw / "explanation.md").write_text(EXPLANATION)
    (raw / "check.json").write_text(json.dumps(DISPROVED))
    (raw / "leaf.json").write_text(json.dumps(T.LEAF))
    return raw


# ----------------------------------------------------------------------------- 1. the task a disproof adds


def test_a_disproved_leaf_queues_one_submit_task_only_when_the_plan_says_so(tmp_path: Path) -> None:
    raw = evidence(tmp_path / "raw")
    q = Queue()
    got = SB.after_disproved(model_spec(), raw, raw, q, log=nolog)
    assert got == {"task": f"t90-p2m-0a1b2c-submit-neg-{sha(NEG)[:12]}", "state": "created"}
    (t,) = q.created
    assert t["spec"]["proof"]["proof_type"] == "disprove"
    assert t["spec"]["proof"]["solution_sha256"] == sha(NEG)  # the disproof file's, not solution.lean's
    assert t["title"] == "prove2me submit disproof t90 p2m-0a1b2c (N01)"
    assert SP.errors(t["spec"]) == []  # the task meets the spec contract
    assert SB.after_disproved(model_spec(), raw, raw, q, log=nolog)["state"] == "created"  # the same id again
    assert len({x["id"] for x in q.created}) == 1

    off = Queue()
    for spec, why in (
        (model_spec(submit_disproofs=None), "the plan's submit_disproofs is off"),
        (model_spec(submit=None), "the plan's submit is not auto"),
        (model_spec(group="calibration"), "a calibration leaf"),
        (model_spec(trial="bench-t90-v22"), "a bench task"),
        (model_spec(trial="t90-codex"), "the Codex control"),
    ):
        assert SB.after_disproved({k: v for k, v in spec.items() if v is not None}, raw, raw, off) == {"skipped": why}
    assert off.created == []
    (raw / "solution_neg.lean").unlink()
    assert SB.after_disproved(model_spec(), raw, raw, off) == {"skipped": "no solution_neg.lean beside the proof"}


def test_a_proof_and_a_disproof_of_one_leaf_are_two_tasks(tmp_path: Path) -> None:
    raw = evidence(tmp_path / "raw")
    (raw / "solution.lean").write_text(NEG)  # even the same bytes: another task id
    q = Queue()
    proof = SB.after_proved(model_spec(), raw, raw, q, log=nolog)
    disproof = SB.after_disproved(model_spec(), raw, raw, q, log=nolog)
    assert proof["task"] != disproof["task"] and len(q.created) == 2
    assert "proof_type" not in q.created[0]["spec"]["proof"]  # a proof's reference is as it always was
    assert SB.task_id(model_spec(), "ab" * 32) == "t90-p2m-0a1b2c-submit-abababababab"
    assert SB.task_id(model_spec(), "ab" * 32, "disprove") == "t90-p2m-0a1b2c-submit-neg-abababababab"


def test_a_calibration_leaf_in_an_open_block_queues_nothing(tmp_path: Path) -> None:
    raw = evidence(tmp_path / "raw")
    q = Queue()
    spec = model_spec(group="open", leaf_group="calibration")  # the selection's group, not the block's
    assert SB.after_disproved(spec, raw, raw, q) == {"skipped": "a calibration leaf"}
    assert SB.after_proved(spec, raw, raw, q) == {"skipped": "a calibration leaf"}
    assert q.created == []
    assert SB.skip_reason(model_spec(leaf_group="open")) is None


# ----------------------------------------------------------------------------- 2. the file prove2me takes


def test_the_posted_file_renames_the_declaration_only() -> None:
    assert SB.disproof_as_solution(NEG) == POSTED
    root = "theorem _root_.solution_neg : ¬ (1 = 1) := by\n  simp\n"
    assert SB.disproof_as_solution(root) == "theorem _root_.solution : ¬ (1 = 1) := by\n  simp\n"
    in_string = 'theorem solution_neg : ¬ (∀ s : String, s = "solution") := by\n  simp\n'
    assert SB.disproof_as_solution(in_string).startswith("theorem solution : ")


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("theorem other : False := sorry\n", "declares `theorem solution_neg` 0 times"),
        ("namespace X\ntheorem solution_neg : False := sorry\nend X\n", "0 times at the top level"),
        ("theorem solution_neg : False := sorry\nlemma solution_neg : True := trivial\n", "2 times"),
        ("theorem solution_neg : ¬ True := by simp\n#print axioms solution_neg\n", "outside its declaration (1 more"),
        ("theorem solution (n : Nat) : n = n := rfl\ntheorem solution_neg : ¬ False := id\n", "already names"),
    ],
)
def test_a_disproof_that_cannot_be_renamed_exactly_is_refused(text: str, why: str) -> None:
    with pytest.raises(ValueError, match=why.replace("(", r"\(")):
        SB.disproof_as_solution(text)


def folder(tmp: Path, solution: str, fp: Json | None = None) -> tuple[Path, Path]:
    raw, d = T.setup_submit({"solution": solution, "leaf": {**T.LEAF, **({"fp": fp} if fp else {})}}, tmp)
    return raw, d


def test_a_disproof_imports_no_platform_theorem(tmp_path: Path) -> None:
    fp = {"imports": [{"module": "Theorems.Thm_Foo_baz", "name": "Foo.baz", "author": "someone"}]}
    imported = "import Theorems.Thm_Foo_baz\n" + POSTED
    raw, d = folder(tmp_path / "a", imported, fp)
    got = SB.read_proof(d, raw, nolog, "disprove")
    assert isinstance(got, SB.Refusal) and got.code == 2
    assert got.reason == (
        "a disproof imports a platform theorem, which prove2me does not take in one (Theorems.Thm_Foo_baz)"
    )
    prove = SB.read_proof(d, raw, nolog, "prove")  # a proof may import it, credited in its explanation
    assert isinstance(prove, SB.Refusal) and prove.reason.startswith("the explanation does not credit each import")
    raw, d = folder(tmp_path / "b", "import Definitions.Def_Foo\n" + POSTED)
    ok = SB.read_proof(d, raw, nolog, "disprove")
    assert isinstance(ok, SB.Proof) and ok.proof_type == "disprove"
    raw, d = folder(tmp_path / "c", "-- import Theorems.Thm_Foo_baz\n" + POSTED)  # a comment is no import
    assert isinstance(SB.read_proof(d, raw, nolog, "disprove"), SB.Proof)


# ----------------------------------------------------------------------------- the POST


class Capture:
    """prove2me's POST /verify, the multipart body kept."""

    def __init__(self) -> None:
        self.bodies: list[bytes] = []

    def transport(self, method: str, url: str, _h: dict[str, str], b: bytes | None, _t: float) -> tuple[int, bytes]:
        self.bodies.append(b or b"")
        return 200, json.dumps({"submission_id": "s-1"}).encode()

    def client(self) -> Prove2meClient:
        c = Prove2meClient(BASE, "k", policy=SUBMIT, transport=self.transport, sleep=nolog)
        c._token = {"access_token": "tok", "expires_at": 4e9}  # pyright: ignore[reportPrivateUsage] - no refresh
        return c


def field(body: bytes, name: str) -> str | None:
    head = f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
    if head not in body:
        return None
    return body.split(head, 1)[1].split(b"\r\n", 1)[0].decode()


def test_the_post_says_the_proof_type() -> None:
    cap = Capture()
    SB.post_verify(cap.client(), "tid", POSTED.encode(), "why", "disprove")
    SB.post_verify(cap.client(), "tid", b"theorem solution : True := trivial\n", "why")
    assert [field(b, "proof_type") for b in cap.bodies] == ["disprove", "prove"]  # prove: the default
    assert POSTED.encode() in cap.bodies[0] and field(cap.bodies[0], "theorem_id") == "tid"


# ----------------------------------------------------------------------------- 3. the submit task, end to end


def world(tmp: Path, **files: str | None) -> tuple[Path, Any, Json]:
    """The submit task's world: (work, the store, its spec), the disproof in the proof task's evidence."""
    shutil.rmtree(tmp, ignore_errors=True)
    work = tmp / "work"
    raw = work / "raw"
    src = evidence(raw / "2030-01-01" / PROOF_TASK)
    for name, text in files.items():
        if text is None:
            (src / name).unlink()
        else:
            (src / name).write_text(text)
    m = raw / "2030-01-01-t90" / "mirror" / "Theorems" / "Thm_Foo_bar.lean"
    m.parent.mkdir(parents=True)
    m.write_text(T.MIRROR)
    (tmp / "PROJECT.md").write_text(T.PROJECT_ACTIVE)
    task = SB.task_record(model_spec(), src, src, "disprove")
    spec = {**task["spec"], "task": task["id"], "date": T.DATE}
    from aisathome_harness import checkpoint as K

    (tmp / "store").mkdir()
    return work, K.DirStore(tmp / "store"), spec


class Posts(T.Server):
    """The scripted prove2me, each POST's body kept."""

    def __init__(self, sc: Json) -> None:
        super().__init__(sc)
        self.bodies: list[bytes] = []

    def transport(self) -> Any:
        inner = super().transport()

        def t(method: str, url: str, h: dict[str, str], b: bytes | None, to: float) -> tuple[int, bytes]:
            if method == "POST" and url.endswith("/verify"):
                self.bodies.append(b or b"")
            return inner(method, url, h, b, to)

        return t


def run(tmp: Path, recheck_says: Json | None = None, **files: str | None) -> tuple[Json, Posts, list[Any], Path]:
    work, st, spec = world(tmp, **files)
    sc: Json = {
        "name": "disproof",
        "theorem": T.THM,
        "posts": [{"status": 200, "body": {"submission_id": "s-1"}}],
        "verdicts": [{"status": "ACCEPTED"}],
    }
    server = Posts(sc)
    seen: list[Any] = []

    def recheck(leaf: Any, solution: Path, out: Path, kind: str) -> Json:
        seen.append((kind, solution.name, solution.read_text()))
        return recheck_says or {"outcome": "disproved", "verified": SB.VERIFIED, "same_expr": True}

    def client() -> Prove2meClient:
        c = Prove2meClient(BASE, "k", policy=SUBMIT, transport=server.transport(), sleep=nolog)
        c._token = {"access_token": "tok", "expires_at": 4e9}  # pyright: ignore[reportPrivateUsage] - no refresh
        return c

    res = SB.run(
        spec,
        work=work,
        st=st,
        project=SB.SubmitProject(T.file_switch(tmp / "PROJECT.md")),
        client_factory=client,
        gw=cast(Any, T.FakeGw()),
        queue=cast(Any, T.FakeQueue()),
        recheck=recheck,
        log=nolog,
        sleep=nolog,
        poll_s=15,
        clock=lambda: T.FIXED_CLOCK,
    )
    return res, server, seen, work / "raw" / T.DATE / spec["task"]


def test_the_renamed_file_is_checked_again_and_posted_as_a_disproof(tmp_path: Path) -> None:
    res, server, seen, d = run(tmp_path)
    assert res["outcome"] == "accepted", res
    assert seen == [("Neg", "solution.lean", POSTED)]  # our check, on the very file posted, against the negation
    assert (d / "solution.lean").read_text() == POSTED and (d / "solution_neg.lean").read_text() == NEG
    (body,) = server.bodies
    assert field(body, "proof_type") == "disprove" and POSTED.encode() in body and NEG.encode() not in body
    assert json.loads((d / "submit.json").read_text())["proof_type"] == "disprove"
    assert res["score"]["proof_type"] == "disprove"
    intent = json.loads((d / SB.INTENT).read_text())
    assert intent["solution_sha256"] == sha(POSTED)


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (
            {"recheck_says": {"outcome": "proved", "verified": SB.VERIFIED}},
            "did not disprove the leaf with the renamed",
        ),
        ({"recheck_says": {"outcome": "disproved", "verified": "other"}}, "did not disprove the leaf with the renamed"),
        ({"recheck_says": {**DISPROVED, "same_expr": False}}, "only by the kernel"),
        ({"check.json": json.dumps({**DISPROVED, "outcome": "proved", "proved": True})}, "did not disprove the leaf"),
        ({"check.json": json.dumps({**DISPROVED, "file": None})}, "did not disprove the leaf"),
        ({"check.json": json.dumps({**DISPROVED, "verified": None})}, "not the verified one"),
        ({"check.json": json.dumps({**DISPROVED, "same_expr": False})}, "only by the kernel"),
        ({"explanation.md": None}, "no explanation"),
    ],
)
def test_a_disproof_our_check_does_not_stand_behind_is_never_posted(tmp_path: Path, change: Json, says: str) -> None:
    rv = cast(Json | None, change.pop("recheck_says", None))
    res, server, _seen, _d = run(tmp_path, rv, **cast(dict[str, str | None], change))
    assert res["outcome"] == "refused" and says in res["score"]["reason"], res["score"]["reason"]
    assert server.bodies == [] and res["score"]["proof_type"] == "disprove"


def test_a_disproof_that_imports_a_platform_theorem_is_refused_before_the_post(tmp_path: Path) -> None:
    imported = "import Theorems.Thm_Foo_baz\n" + NEG
    res, server, _seen, _d = run(tmp_path, None, **{"solution_neg.lean": imported})
    # the task names that file by its sha256, so the task is made from it
    assert res["outcome"] == "refused", res
    assert "prove2me does not take in one (Theorems.Thm_Foo_baz)" in res["score"]["reason"]
    assert server.bodies == []


def test_a_disproof_that_cannot_be_renamed_is_refused(tmp_path: Path) -> None:
    twice = NEG + "\n#check solution_neg\n"
    res, server, seen, _d = run(tmp_path, None, **{"solution_neg.lean": twice})
    assert res["outcome"] == "refused" and "cannot be renamed for prove2me" in res["score"]["reason"]
    assert seen == [] and server.bodies == []


# ----------------------------------------------------------------------------- the explanation and the summary


def test_a_disproofs_explanation_says_it_disproves_the_statement_as_written(tmp_path: Path) -> None:
    f = X.write_disproof(tmp_path, "COUNTEREXAMPLE: n = 0, where 0 = 1 fails\n", NEG, None, "t9", "v22")
    assert f is not None
    text = f.read_text()
    assert text.startswith(X.DISPROOF_LEAD) and "Counterexample: n = 0, where 0 = 1 fails" in text
    assert "Disproof by" in text and "Proof by" not in text and "Lemmas" not in text


@pytest.mark.parametrize(
    ("notes", "neg", "want"),
    [
        # the structured lines, wherever they stand, a list bullet or bold allowed
        ("# Notes\nTried a few.\n- **FALSE:** it fails at zero\nCOUNTEREXAMPLE: n = 0\n", NEG, "Counterexample: n = 0"),
        # a section about the counterexample, its prompt-specific sentence dropped
        (
            "## Attempts\nsimp loops.\n\n## Counterexample\nAt n = 0 the left side is 1. The check passes.\n",
            NEG,
            "At n = 0 the left side is 1.",
        ),
        # no note: the disproof file's comments at its declaration, not the preamble's
        (
            None,
            (
                "-- the platform's preamble comment\nimport Mathlib\n\n/-- the witness n = 0 breaks it -/\n"
                "theorem solution_neg : ¬ (∀ n : Nat, n = n + 1) := by\n  -- 0 ≠ 1 closes it\n  simp\n"
            ),
            "the witness n = 0 breaks it\n0 ≠ 1 closes it",
        ),
        # free text in the note: the note
        ("At zero the two sides differ, so the claim fails.\n", NEG, "At zero the two sides differ"),
    ],
)
def test_a_disproofs_reason_is_the_models_own(notes: str | None, neg: str, want: str) -> None:
    got = X.disproof_reason(notes, neg)
    assert got is not None and want in got
    assert "preamble comment" not in got and "check passes" not in got


def test_no_reason_no_explanation_and_no_submit_task(tmp_path: Path) -> None:
    bare = "import Mathlib\n\ntheorem solution_neg : ¬ (∀ n : Nat, n = n + 1) := by\n  simp\n"
    assert X.disproof_reason(None, bare) is None
    assert X.disproof_reason("ok\n", bare) is None  # too short to say anything
    raw = evidence(tmp_path / "raw")
    assert X.write_disproof(raw, None, bare, None, "t9", "v22") is None
    assert not (raw / "explanation.md").exists()  # an earlier one goes too
    q = Queue()
    assert SB.after_disproved(model_spec(), raw, raw, q) == {
        "skipped": "no explanation.md beside the disproof (the model gave no reason)"
    }
    assert q.created == []
    assert len(X.disproof_reason("x" * 5000, bare) or "") == X.REASON_MAX


def submit_row(tid: str, outcome: str, proof_type: str | None) -> Json:
    proof: Json = {"task": "t39-p2m-aaaaaa-s1", **({"proof_type": proof_type} if proof_type else {})}
    return {
        "id": tid,
        "kind": "p2m-submit",
        "state": "done",
        "labels": {"leaf": "p2m-aaaaaa", "campaign": "t39"},
        "spec": {"role": "submit", "leaf_id": "p2m-aaaaaa", "proof": proof},
        "result": {"outcome": outcome, "model_min": 0, "score": {"outcome": outcome, "result_posted": True}},
    }


def test_the_summary_counts_disproof_submissions_apart() -> None:
    model: Json = {
        "id": "t39-p2m-aaaaaa-s1",
        "state": "done",
        "labels": {"scaffold": "v22", "leaf": "p2m-aaaaaa", "lane": "default"},
        "spec": {"scaffold": "v22", "leaf_id": "p2m-aaaaaa", "lane": "default"},
        "result": {"outcome": "disproved", "model_min": 30, "score": {"outcome": "disproved", "rounds": 1}},
    }
    tasks = [
        model,
        submit_row("t39-p2m-aaaaaa-submit-neg-0123456789ab", "accepted", "disprove"),
        submit_row("t39-p2m-aaaaaa-submit-0123456789ab", "rejected", None),
    ]
    res, md = SM.summarize("t39", "prove2me", tasks, None, SM.CAP_REFERENCE, "now")
    assert res["submits"] == {"proofs": {"tasks": 1, "accepted": 0}, "disproofs": {"tasks": 1, "accepted": 1}}
    assert res["scaffolds"]["v22"]["leaves_accepted"] == 0  # an accepted disproof is no accepted proof
    assert res["cap_effect"]["accepted"] == 0
    assert "submit tasks: 1 of proofs (0 accepted), 1 of disproofs (1 accepted;" in "\n".join(md)
    plain, md = SM.summarize("t39", "prove2me", [model, tasks[2]], None, SM.CAP_REFERENCE, "now")
    assert plain["submits"]["disproofs"] == {"tasks": 0, "accepted": 0} and not any("of disproofs" in x for x in md)


def test_the_public_summary_tells_disproofs_apart_by_their_task_id() -> None:
    def public(tid: str, outcome: str, **labels: str) -> Json:  # the public list's shape: no spec, no score
        lb = {"leaf": tid.split("-")[1] + "-" + tid.split("-")[2], **labels}
        return TO.normalized({"id": tid, "state": "done", "labels": lb, "outcome": outcome, "model_min": 30})

    tasks = [
        public("t39-p2m-aaaaaa-s1", "disproved", scaffold="v22", lane="default"),
        public("t39-p2m-aaaaaa-submit-neg-0123456789ab", "accepted"),
        public("t39-p2m-bbbbbb-s1", "proved", scaffold="v22", lane="default"),
        public("t39-p2m-bbbbbb-submit-0123456789ab", "rejected"),
    ]
    res, _md = SM.summarize("t39", "prove2me", tasks, None, SM.CAP_REFERENCE, "now")
    assert res["source"] == "public"
    assert res["submits"] == {"proofs": {"tasks": 1, "accepted": 0}, "disproofs": {"tasks": 1, "accepted": 1}}
    assert res["scaffolds"]["v22"]["leaves_accepted"] == 0  # the accepted disproof is no accepted proof
    assert res["cap_effect"]["accepted"] == 0
    assert SM.proof_type({}, {}, "t39-p2m-aaaaaa-submit-neg-0123456789ab") == "disprove"
