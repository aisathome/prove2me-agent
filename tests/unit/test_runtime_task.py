# SPDX-License-Identifier: Apache-2.0
"""The child's route (runtime/task.py) with fake stages: what it calls, in which order, and the result it builds."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness import checkpoint as K
from aisathome_harness import worker as HW
from aisathome_harness.project import ProjectStatus, Status

from prove2me_agent.runtime import leaf_open as LO
from prove2me_agent.runtime import release as R
from prove2me_agent.runtime import task as TK
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.spec_types import ModelRun, SubmitRun

Json = dict[str, Any]


def NOLOG(_m: object) -> None:
    """A log that drops what it is given."""


PINS = {"scaffold": "v22", "kind": "p2m-v17", "spec": 2, "harness_min": "0.4.1"}


NO_SPEC = cast(ModelRun, {})  # a stage that is missing never reads the spec


def spec_of(**kw: Any) -> ModelRun:
    s: Json = {
        "v": 2,
        "task": "t90-p2m-0a1b2c-s1",
        "date": "2030-01-02",
        "trial": "t90",
        "leaf": "N01",
        "leaf_id": "p2m-0a1b2c",
        "selection": "2030-01-01-t90",
        "theorem": "Foo.bar",
        "scaffold": "v22",
        "group": "open",
        "caps": {"rounds": 3},
        "pins": PINS,
        "worker": "w-1",
    }
    s.update(kw)
    return cast(ModelRun, s)


class FakeStages:
    """Every stage recorded in `calls`; answers set by the test."""

    def __init__(self, **answers: Any) -> None:
        self.calls: list[str] = []
        self.a = answers

    def _rec(self, name: str) -> Any:
        self.calls.append(name)
        v = self.a.get(name)
        if isinstance(v, BaseException):
            raise v
        return v

    def leaf(self, spec: ModelRun, full: bool) -> Json:
        self._rec("leaf")
        return {"id": "N01", "theorem_name": "Foo.bar", "theorem_id": "0a1b2c3d-0000", "fp": {"hits": 2, "imports": []}}

    def index_commit(self) -> str | None:
        self.calls.append("index_commit")
        return self.a.get("index_commit")

    def warm(self, log: Callable[[str], None]) -> None:
        self._rec("warm")

    def relink(self, tree: Path) -> None:
        self._rec("relink")

    def remove(self, path: Path) -> None:
        self._rec("remove")

    def pii_hits(self, spec: ModelRun, lf: Json) -> int:
        return int(self._rec("pii_hits") or 0)

    def closed_hole(self, spec: ModelRun, client: Any, log: Callable[[str], None]) -> Json | None:
        return self._rec("closed_hole")

    def index_leaf(self, spec: ModelRun, lf: Json, raw: Path, raw_ref: str, log: Callable[[str], None]) -> Any:
        self._rec("index_leaf")
        return self.a.get("gated"), lf

    def leaf_imports(self, lf: Json, raw: Path) -> Json:
        self._rec("leaf_imports")
        return lf

    def adopt_outline(self, spec: ModelRun, lf: Json, client: Any, log: Callable[[str], None]) -> Json | None:
        return self._rec("adopt_outline")

    def wait_for_gateway(self, ep: TK.Endpoint) -> None:
        self._rec("wait_for_gateway")

    def run_rounds(
        self, spec: ModelRun, lf: Json, raw: Path, ep: TK.Endpoint, room: Callable[[], object], log: Any
    ) -> Json:
        self._rec("run_rounds")
        (raw / "run.json").write_text("{}")
        work = raw.parents[2]  # the session's tree and HOME, as a checkpoint needs them
        (work / "trees" / spec["task"] / "ws" / ".git").mkdir(parents=True, exist_ok=True)
        (work / "runs" / f"p2m-{spec['task']}" / "home").mkdir(parents=True, exist_ok=True)
        room()
        return {"final": {"outcome": "proved"}, "rounds": [1]}

    def after_run(
        self, spec: ModelRun, lf: Json, raw: Path, state: Json, client: Any, ep: TK.Endpoint, log: Any
    ) -> Any:
        return self._rec("after_run")

    def leaf_row(self, spec: ModelRun, lf: Json, raw: Path, state: Json) -> tuple[Json, str]:
        self._rec("leaf_row")
        return {"steps": 7, "model_min": 1.0, "awake_min": 2.0, "tokens_in": 100, "tokens_out": 9}, "proved"

    def outline_cost(self, raw: Path) -> Json | None:
        return self._rec("outline_cost")

    def assemble(self, spec: ModelRun, lf: Json, raw: Path, client: Any, log: Any) -> Json:
        self._rec("assemble")
        r = self.a.get("asm") or {"outcome": "proved", "detail": "", "check_outcome": "proved", "fp": None}
        if r["outcome"] == "proved":
            (raw / "assembly").mkdir(parents=True, exist_ok=True)
            (raw / "assembly" / "assembled.lean").write_text("theorem bar : True := trivial\n")
        return r

    def drop_sandbox(self, spec: ModelRun, lf: Json) -> None:
        self._rec("drop_sandbox")

    def stop_sandbox(self, spec: ModelRun, lf: Json) -> None:
        self._rec("stop_sandbox")

    def recheck(self, leaf: Mapping[str, Any], solution: Path, out: Path, kind: str) -> Mapping[str, Any]:
        return self._rec("recheck") or {}


ENV = {
    "P2M_GATEWAY": "https://gateway.invalid",
    "P2M_QUEUE_PROJECT": "prove2me",
    "P2M_QUEUE_KEY": "/nonexistent/queue.key",
    "P2M_MODEL_KEY": "/nonexistent/model.key",
    "P2M_BASE_URL": "https://gateway.invalid/v1",
    "P2M_MODEL": "deep",
}


@pytest.fixture(autouse=True)
def no_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    build = {"system_fingerprint": "b1", "model": "deep"}

    def engine_build(*_a: object, **_k: object) -> dict[str, str]:
        return build

    monkeypatch.setattr(R, "engine_build", engine_build)


def child(tmp_path: Path, stages: Any, store: bool = True) -> TK.Child:
    st = K.DirStore(tmp_path / "store") if store else None
    return TK.Child(ENV, tmp_path / "work", st, stages, log=NOLOG, queue=None)


def test_skeleton_route(tmp_path: Path) -> None:
    stages = FakeStages(after_run={"result": "open", "precheck": {"model_s": 30}}, outline_cost={"gpu_min": 1})
    c = child(tmp_path, stages)
    res = TK.run_task(c, spec_of(v5={"role": "skeleton", "gen": 1}))
    assert stages.calls == [
        "warm",
        "leaf",
        "pii_hits",
        "index_leaf",
        "leaf_imports",
        "wait_for_gateway",
        "run_rounds",
        "after_run",
        "leaf_row",
        "outline_cost",
    ]
    assert res["outcome"] == "proved" and res["checks_passed"] is True
    assert res["model_min"] == 1.5  # the pre-check's model time added
    sc = res["score"]
    assert sc["outline_cost"] == {"gpu_min": 1} and sc["v5"]["result"] == "open"
    assert sc["formalpedia_leaf"] == {"hits": 2, "imports": 0}
    assert set(sc["slots"]) == {"start", "end"}
    assert sc["provenance"]["engine"] == {"system_fingerprint": "b1", "model": "deep"}
    raw = tmp_path / "work" / "raw" / "2030-01-02" / "t90-p2m-0a1b2c-s1"
    assert json.loads((raw / "provenance.json").read_text())["engine"]["model"] == "deep"
    keys = K.DirStore(tmp_path / "store").list("")
    assert any(k.startswith("ckpt/t90/t90-p2m-0a1b2c-s1/latest") for k in keys)
    assert any(k.startswith("evidence/t90-p2m-0a1b2c-s1/") for k in keys)


class DisprovedStages(FakeStages):
    """An outline task whose check disproved its leaf: the disproof and its explanation in the task's evidence."""

    def after_run(
        self, spec: ModelRun, lf: Json, raw: Path, state: Json, client: Any, ep: TK.Endpoint, log: Any
    ) -> Any:
        (raw / "solution_neg.lean").write_text("theorem solution_neg : ¬ (∀ n : Nat, n = 0) := by\n  simp\n")
        (raw / "explanation.md").write_text("n = 1.\n")
        return {"result": "disproved"}


class Creates:
    """The gateway's queue as the task's submit step and slot log call it."""

    def __init__(self) -> None:
        self.created: list[Json] = []

    def create(self, task: Json) -> tuple[int, Json]:
        self.created.append(task)
        return 201, {"task": {"id": task["id"]}}

    def stats(self) -> Json:
        return {}


@pytest.mark.parametrize("on", [True, False])
def test_a_disproved_leaf_adds_its_submit_task_only_under_submit_disproofs(tmp_path: Path, on: bool) -> None:
    c = child(tmp_path, DisprovedStages())
    q = Creates()
    c.queue = cast(Any, q)
    extra: Json = {"submit_disproofs": True} if on else {}
    res = TK.run_task(
        c, spec_of(v5={"role": "skeleton", "gen": 1}, submit="auto", bundle="sha256-" + "0" * 64, **extra)
    )
    sub = res["score"]["submit"]
    if on:
        assert sub["state"] == "created" and "-submit-neg-" in sub["task"]
        assert [t["spec"]["proof"]["proof_type"] for t in q.created] == ["disprove"]
    else:
        assert sub == {"skipped": "the plan's submit_disproofs is off"} and q.created == []


def test_gated_and_pii_and_outline_cost_error(tmp_path: Path) -> None:
    stages = FakeStages(gated={"outcome": "reused", "score": {}})
    res = TK.run_task(child(tmp_path, stages), spec_of(v5={"role": "rest"}))
    assert res["outcome"] == "reused" and "provenance" in res["score"]
    stages = FakeStages(pii_hits=3)
    res = TK.run_task(child(tmp_path, stages), spec_of())
    assert res["outcome"] == "skipped_pii" and res["score"]["pii_hits"] == 3
    stages = FakeStages(outline_cost=ValueError("no cost"))
    res = TK.run_task(child(tmp_path, stages, store=False), spec_of(v5={"role": "skeleton"}, allow_pii=True))
    assert "outline_cost" not in res["score"] and "pii_hits" not in stages.calls


def test_hole_closed_already(tmp_path: Path) -> None:
    stages = FakeStages(closed_hole={"outcome": "closed", "score": {}})
    res = TK.run_task(child(tmp_path, stages), spec_of(v5={"role": "hole"}))
    assert res["outcome"] == "closed" and stages.calls == ["warm", "closed_hole"]


class AdoptStages(FakeStages):
    """A leaf whose first outline resumes an earlier trial's (v24's `resume`, mode `adopt`)."""

    def leaf(self, spec: ModelRun, full: bool) -> Json:
        return {**super().leaf(spec, full), "v24_resume": {"mode": "adopt"}}


def test_an_adopted_outline_needs_no_model(tmp_path: Path) -> None:
    sk: Json = {"role": "skeleton", "gen": 1}
    stages = AdoptStages(adopt_outline={"outcome": "adopted", "score": {}})
    res = TK.run_task(child(tmp_path, stages), spec_of(v5=sk))
    assert res["outcome"] == "adopted" and "run_rounds" not in stages.calls and "adopt_outline" in stages.calls
    fallback = AdoptStages(adopt_outline=None)  # the extraction refused it: the model writes the outline
    TK.run_task(child(tmp_path, fallback), spec_of(task="t90-p2m-0a1b2c-s2", v5=sk))
    assert "adopt_outline" in fallback.calls and "run_rounds" in fallback.calls
    plain = FakeStages()
    TK.run_task(child(tmp_path, plain), spec_of(task="t90-p2m-0a1b2c-s3", v5=sk))
    assert "adopt_outline" not in plain.calls


def test_assembly(tmp_path: Path) -> None:
    stages = FakeStages()
    res = TK.run_task(child(tmp_path, stages), spec_of(v5={"role": "asm", "gen": 2}))
    assert res["outcome"] == "proved" and res["score"]["v5"] == {"role": "asm", "gen": 2, "check_outcome": "proved"}
    asm = tmp_path / "work" / "raw" / "2030-01-02" / "t90-p2m-0a1b2c-s1" / "assembly"
    assert (asm / "solution.lean").exists() and json.loads((asm / "leaf.json").read_text())["selection"]
    nxt = {"outcome": "assembly_failed", "detail": "x", "check_outcome": "failed", "next": {"repair": "t90-r"}}
    res = TK.run_task(child(tmp_path, FakeStages(asm=nxt)), spec_of(v5={"role": "asm", "gen": 3}))
    assert res["checks_passed"] is False and res["score"]["v5"]["repair"] == "t90-r"


def test_pins_and_missing_stages(tmp_path: Path) -> None:
    with pytest.raises(TK.GiveBack, match="pins not met"):
        TK.run_task(child(tmp_path, FakeStages()), spec_of(pins={**PINS, "kind": "p2m-v9"}))
    with pytest.raises(TK.GiveBack, match="none here"):
        TK.run_task(child(tmp_path, FakeStages()), spec_of(pins={**PINS, "statement_index": "abc"}))
    with pytest.raises(TK.GiveBack, match="this runner has"):
        TK.run_task(child(tmp_path, FakeStages(index_commit="def0")), spec_of(pins={**PINS, "statement_index": "abc"}))
    with pytest.raises(TK.StageMissing, match="no leaf stage"):
        TK.run_task(child(tmp_path, TK.NoStages()), spec_of())
    with pytest.raises(TK.StageMissing, match="no check stage"):
        TK.run_task(child(tmp_path, TK.NoStages()), spec_of(role="submit"))
    res = TK.run_task(child(tmp_path, TK.NoStages()), spec_of(role="submit"), submit=lambda s: {"outcome": "x"})
    assert res["score"]["provenance"]["research"]
    ns = TK.NoStages()
    assert ns.index_commit() is None and ns.warm(NOLOG) is None and ns.outline_cost(tmp_path) is None
    for call in (
        lambda: ns.relink(tmp_path),
        lambda: ns.pii_hits(NO_SPEC, {}),
        lambda: ns.closed_hole(NO_SPEC, None, NOLOG),
        lambda: ns.index_leaf(NO_SPEC, {}, tmp_path, "", NOLOG),
        lambda: ns.leaf_imports({}, tmp_path),
        lambda: ns.adopt_outline(NO_SPEC, {}, None, NOLOG),
        lambda: ns.wait_for_gateway(TK.Endpoint("u", tmp_path, "m")),
        lambda: ns.run_rounds(NO_SPEC, {}, tmp_path, TK.Endpoint("u", tmp_path, "m"), lambda: None, NOLOG),
        lambda: ns.after_run(NO_SPEC, {}, tmp_path, {}, None, TK.Endpoint("u", tmp_path, "m"), NOLOG),
        lambda: ns.leaf_row(NO_SPEC, {}, tmp_path, {}),
        lambda: ns.assemble(NO_SPEC, {}, tmp_path, None, NOLOG),
        lambda: ns.drop_sandbox(NO_SPEC, {}),
        lambda: ns.stop_sandbox(NO_SPEC, {}),
        lambda: ns.recheck({}, tmp_path, tmp_path, "Sol"),
    ):
        with pytest.raises(HW.GiveBack):
            call()
    (tmp_path / "gone").mkdir()
    ns.remove(tmp_path / "gone")
    assert not (tmp_path / "gone").exists()


class OpenFake:
    """The gateway's queue for the open check: our submit tasks (none) and the leaf's queued tasks; cancels kept."""

    def __init__(self, tasks: list[Json]) -> None:
        self.tasks = tasks
        self.cancelled: list[str] = []

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
        return 200, {
            "tasks": [t for t in self.tasks if (not state or t["state"] == state) and (not kind or t["kind"] == kind)]
        }

    def call(self, method: str, path: str = "", body: Json | None = None) -> tuple[int, Any]:
        self.cancelled.append(path.split("/")[1])
        return 200, {}

    @staticmethod
    def _t(task: str) -> str:
        return "/" + task


def open_child(tmp_path: Path, stages: Any, status: str, queue: OpenFake | None = None) -> tuple[TK.Child, list[str]]:
    """A child whose open check reads `status` from a faked public search ('' : no answer is expected)."""
    urls: list[str] = []
    body = {"theorems": [{"id": "0a1b2c3d-0000-4000-8000-000000000000", "theorem_name": "Foo.bar", "status": status}]}

    def transport(method: str, url: str, headers: dict[str, str], b: bytes | None, timeout: float) -> tuple[int, bytes]:
        urls.append(url)
        assert status, "no lookup expected"
        return 200, json.dumps(body).encode()

    c = child(tmp_path, stages)
    c.queue = cast(Any, queue)
    c.open_check = LO.OpenCheck(
        tmp_path / "work", "https://p2m.invalid/api/v1", cast(Any, queue), 1800, transport=transport
    )
    return c, urls


@pytest.mark.parametrize("role", ["skeleton", "hole", "rest", "asm"])
def test_a_leaf_closed_elsewhere_ends_the_task_at_its_start(tmp_path: Path, role: str) -> None:
    q = OpenFake(
        [
            {"id": "t90-p2m-0a1b2c-s1-h03", "state": "queued", "kind": "p2m-v17", "labels": {"leaf": "p2m-0a1b2c"}},
            {"id": "t90-p2m-0a1b2c-s1-h04", "state": "leased", "kind": "p2m-v17", "labels": {"leaf": "p2m-0a1b2c"}},
        ]
    )
    stages = FakeStages()
    c, urls = open_child(tmp_path, stages, "Proved", q)
    res = TK.run_task(c, spec_of(v5={"role": role, "gen": 1}))
    assert stages.calls == [] and len(urls) == 1  # no stage ran: no Lean, no model
    assert res["outcome"] == "closed_elsewhere" and res["checks_passed"] is False and res["model_min"] == 0
    sc = res["score"]
    assert sc["scored"] is False and sc["detail"] == "closed elsewhere: Foo.bar is Proved on prove2me"
    assert sc["race"]["verdict"] == "closed_elsewhere" and sc["v5"]["end"] == "closed_elsewhere"
    assert sc["v5"]["cancelled"] == ["t90-p2m-0a1b2c-s1-h03"] == q.cancelled  # the running one finishes
    assert "provenance" in sc
    raw = tmp_path / "work" / "raw" / "2030-01-02" / "t90-p2m-0a1b2c-s1"
    assert json.loads((raw / "closed_elsewhere.json").read_text())["status"] == "Proved"
    assert any(k.startswith("evidence/t90-p2m-0a1b2c-s1/") for k in K.DirStore(tmp_path / "store").list(""))


def test_an_open_leaf_runs_and_a_resumed_or_calibration_task_is_not_checked(tmp_path: Path) -> None:
    stages = FakeStages()
    c, urls = open_child(tmp_path, stages, "Open")
    res = TK.run_task(c, spec_of(v5={"role": "skeleton", "gen": 1}))
    assert res["outcome"] == "proved" and "run_rounds" in stages.calls and len(urls) == 1
    stages = FakeStages()
    c, urls = open_child(tmp_path / "b", stages, "")
    raw = tmp_path / "b" / "work" / "raw" / "2030-01-02" / "t90-p2m-0a1b2c-s1"
    raw.mkdir(parents=True)
    (raw / "rounds.json").write_text("{}")  # a resumed task: its model ran already
    assert TK.run_task(c, spec_of(v5={"role": "skeleton", "gen": 1}))["outcome"] == "proved" and urls == []
    c, urls = open_child(tmp_path / "c", FakeStages(), "")
    res = TK.run_task(c, spec_of(v5={"role": "skeleton", "gen": 1}, group="calibration"))
    assert res["outcome"] == "proved" and urls == []
    c, urls = open_child(tmp_path / "d", FakeStages(), "")  # the check itself breaks: the task runs (fail open)
    assert TK.run_task(c, spec_of(v5={"role": "skeleton", "gen": 1}))["outcome"] == "proved" and len(urls) == 1


def test_role_of() -> None:
    assert ST.role_of(cast(ModelRun, {"v5": {"role": "hole"}})) == "hole"
    assert ST.role_of(cast(ModelRun, {"v5": {"role": "other"}})) is None
    assert ST.role_of(cast(ModelRun, {})) is None


def test_no_model_roles_agree() -> None:
    # the reserve reads both a sibling's spec role and its gateway role: each must name the assembly
    from prove2me_agent.runtime import release
    from prove2me_agent.runtime.holes import budget

    assert set(release.NO_MODEL_ROLES) | {"asm"} == set(budget.NO_MODEL_ROLES)


def test_restore_failure_gives_back(tmp_path: Path) -> None:
    class Broken(K.DirStore):
        def get(self, key: str) -> bytes:
            raise K.StoreError("broken")

        def list(self, prefix: str) -> list[str]:
            raise K.StoreError("broken")

    c = TK.Child(ENV, tmp_path / "work", Broken(tmp_path / "s"), FakeStages(), log=NOLOG)
    with pytest.raises(TK.GiveBack, match="restore"):
        TK.restore_task(c, spec_of())
    logs: list[str] = []
    c.log = logs.append
    TK.save_task(c, spec_of(), "round")  # never raises


def test_cleanup_and_checkpoint(tmp_path: Path) -> None:
    stages = FakeStages()
    c = child(tmp_path, stages)
    s = spec_of()
    p = c.paths(s)
    for d in (p.raw, p.tree, p.run / "home", p.run / "state", tmp_path / "work" / "checks" / f"{s['task']}-asm"):
        d.mkdir(parents=True, exist_ok=True)
        (d / "f").write_text("x")
    assert TK.checkpoint_task(c, cast(ModelRun, {**s, "why": "stop"})) == 0
    assert stages.calls == ["leaf", "stop_sandbox"]
    TK.cleanup_task(c, s)
    assert not p.run.exists() and not p.tree.exists() and p.raw.exists()
    assert "drop_sandbox" in stages.calls and "remove" in stages.calls
    # nothing to checkpoint; a stop that fails is logged; a submit task syncs its folder; no store
    stages = FakeStages(stop_sandbox=RuntimeError("busy"))
    assert TK.checkpoint_task(child(tmp_path / "b", stages), s) == 0
    sub = cast(SubmitRun, {**s, "role": "submit", "task": "t90-x-submit-1"})
    cs = child(tmp_path, FakeStages())
    cs.paths(sub).raw.mkdir(parents=True)
    (cs.paths(sub).raw / "submit.json").write_text("{}")
    assert TK.checkpoint_task(cs, sub) == 0
    TK.cleanup_task(cs, sub)
    assert TK.checkpoint_task(child(tmp_path, FakeStages(), store=False), s) == 0


def test_submit_checkpoint_finds_a_resumed_folder_and_reports_a_failed_upload(tmp_path: Path) -> None:
    """A submit child that resumed another host's folder works under that host's day, not this claim's: the
    checkpoint sends that folder, and a failed upload is not reported as saved."""
    c = child(tmp_path, FakeStages())
    assert c.store is not None
    sub = cast(SubmitRun, {**spec_of(), "role": "submit", "task": "t90-x-submit-1", "date": "2030-01-03"})
    older = c.paths(cast(SubmitRun, {**sub, "date": "2030-01-01"})).raw
    older.mkdir(parents=True)
    (older / "submit.json").write_text('{"verify_post": {"submission_id": "s-1"}}')
    assert not c.paths(sub).raw.exists()
    assert TK.checkpoint_task(c, sub) == 0
    keys = c.store.list("evidence/t90-x-submit-1/")
    assert any(k.endswith("submit.json") for k in keys)

    class Down(K.DirStore):
        def put(self, key: str, data: bytes) -> None:
            raise K.StoreError("down")

        def put_file(self, key: str, path: Path) -> None:
            raise K.StoreError("down")

    c.store = Down(tmp_path / "store-down")
    (older / "submit.json").write_text('{"verify_post": {"submission_id": "s-2"}}')
    assert TK.checkpoint_task(c, sub) == 3


def test_child_main_runs_and_names_where_it_failed(tmp_path: Path) -> None:
    stages = FakeStages(pii_hits=ValueError("screen broke"))
    c = child(tmp_path, stages)
    sf, out, err = tmp_path / "spec.json", tmp_path / "out.json", tmp_path / "err.json"
    sf.write_text(json.dumps(spec_of()))
    rc = TK.child_main(["run-task", str(sf), str(out), str(err)], c, None)
    assert rc == HW.CRASH
    e = json.loads(err.read_text())["error"]
    assert "screen broke" in e and "(at runtime/task.py:" in e
    stages.a["pii_hits"] = 0
    assert TK.child_main(["run-task", str(sf), str(out), str(err)], c, None) == 0
    assert json.loads(out.read_text())["outcome"] == "proved"
    assert TK.child_main(["cleanup-task", str(sf)], c, None) == 0


def test_lock_and_errors(tmp_path: Path) -> None:
    lk = TK.task_lock(tmp_path, "t1", 0)
    assert lk is not None
    assert TK.task_lock(tmp_path, "t1", 0.01, sleep=lambda _s: None) is None
    with lk:
        pass
    assert TK.task_lock(tmp_path, "t1", 0) is not None
    errf = tmp_path / "err.json"
    errf.write_text(json.dumps({"error": "x" * 1000}))
    TK.at_error(errf, "runtime/task.py:1 f")
    msg = json.loads(errf.read_text())["error"]
    assert len(msg.encode()) <= TK.FAIL_REASON_BYTES and msg.endswith("(at runtime/task.py:1 f)")
    TK.at_error(errf, "")
    TK.at_error(tmp_path / "missing.json", "x")
    assert TK.raised_at(None) == ""


def test_child_of_config(tmp_path: Path) -> None:
    env = {
        **ENV,
        "P2M_WORK": str(tmp_path),
        "P2M_IMAGE": "img:1",
        "P2M_ELAN_HOME": "/e",
        "P2M_STATEMENT_INDEX": "/i/x/index.sqlite",
        "P2M_LANE_TABLE": "/l.json",
        "P2M_S3_DIR": str(tmp_path / "s3"),
    }
    c = TK.child(env, log=NOLOG)
    assert isinstance(c.store, K.DirStore) and c.queue is not None and isinstance(c.stages, TK.NoStages)
    assert c.open_check is not None and c.open_check.queue is c.queue and c.open_check.cache_s == 1800
    assert c.open_check.api_base == "https://prove2.me/api/v1"
    assert TK.child({**env, "P2M_OPEN_CHECK_S": "0"}, log=NOLOG).open_check is None
    assert c.endpoint() == TK.Endpoint("https://gateway.invalid/v1", Path("/nonexistent/model.key"), "deep")
    active = lambda: ProjectStatus(Status.ACTIVE, agreement="on file")  # noqa: E731
    assert callable(TK.submit_runner(c, active, "https://p2m.invalid/api/v1", lambda: "k"))
    c.queue = None
    with pytest.raises(ValueError, match="needs the queue"):
        TK.submit_runner(c, active, "https://p2m.invalid/api/v1", lambda: "k")


def test_a_task_that_names_its_release_runs_only_in_a_child_its_worker_started_for_that_release(tmp_path: Path) -> None:
    """A worker from before a spec could name its release starts the child without saying which release it resolved
    (its lane's package may well read the spec's version): the child gives the task back before it reads, restores or
    starts anything, and takes no checkpoint. The same when the worker resolved another release."""
    key = "release-0123456789ab"
    spec = spec_of(v=3, release=key, pins={**PINS, "spec": 3})
    for env, says in (
        (ENV, "did not resolve its release"),
        ({**ENV, "P2M_RELEASE_ID": ""}, "did not resolve its release"),
        ({**ENV, "P2M_RELEASE_ID": "release-other"}, "resolved it to 'release-other'"),
    ):
        stages = FakeStages()
        c = TK.Child(env, tmp_path / "work", K.DirStore(tmp_path / "store"), stages, log=NOLOG, queue=None)
        with pytest.raises(TK.GiveBack, match=f"needs a new runner: the task names release '{key}'; the worker {says}"):
            TK.run_task(c, spec)
        assert TK.checkpoint_task(c, spec) == 3
        assert stages.calls == [] and not (tmp_path / "work").exists() and not list((tmp_path / "store").rglob("*"))
    assert TK.release_miss({"P2M_RELEASE_ID": key}, spec) is None
    assert TK.release_miss({}, spec_of()) is None and TK.release_miss({"P2M_RELEASE_ID": key}, spec_of()) is None
    # the worker that resolved it: the task runs
    stages = FakeStages(after_run={"result": "open"})
    c = TK.Child({**ENV, "P2M_RELEASE_ID": key}, tmp_path / "work", None, stages, log=NOLOG, queue=None)
    assert TK.run_task(c, cast(Any, {**spec, "v5": {"role": "skeleton", "gen": 1}}))["outcome"] == "proved"


# ----------------------------------------------------------------------------- a task on a model of its own


class EndpointStages(FakeStages):
    """The stages, keeping the endpoint each model step was given."""

    def __init__(self, **a: Any) -> None:
        super().__init__(**a)
        self.eps: list[tuple[str, TK.Endpoint]] = []

    def wait_for_gateway(self, ep: TK.Endpoint) -> None:
        self.eps.append(("probe", ep))
        super().wait_for_gateway(ep)

    def run_rounds(
        self, spec: ModelRun, lf: Json, raw: Path, ep: TK.Endpoint, room: Callable[[], object], log: Any
    ) -> Json:
        self.eps.append(("rounds", ep))
        return super().run_rounds(spec, lf, raw, ep, room, log)

    def after_run(
        self, spec: ModelRun, lf: Json, raw: Path, state: Json, client: Any, ep: TK.Endpoint, log: Any
    ) -> Any:
        self.eps.append(("after", ep))
        return super().after_run(spec, lf, raw, state, client, ep, log)


@pytest.mark.parametrize(("named", "model"), [(None, "deep"), ("new-model", "new-model"), ("", "deep")])
def test_a_task_names_its_own_model_in_every_call_else_the_runners(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: str | None, model: str
) -> None:
    asked: list[str] = []

    def engine_build(_url: object, _key: object, m: str, *_a: object, **_k: object) -> dict[str, str]:
        asked.append(m)
        return {"system_fingerprint": "b1", "model": m}

    monkeypatch.setattr(R, "engine_build", engine_build)
    stages = EndpointStages(after_run={"result": "open"})
    spec = spec_of(v5={"role": "skeleton", "gen": 1}, **({} if named is None else {"model": named}))
    res = TK.run_task(child(tmp_path, stages), spec)
    assert [w for w, _ in stages.eps] == ["probe", "rounds", "after"]
    assert {ep.model for _, ep in stages.eps} == {model} and asked == [model]
    assert res["score"]["provenance"]["model"] == model
    c = child(tmp_path, stages)
    assert c.endpoint(spec) == TK.Endpoint("https://gateway.invalid/v1", Path("/nonexistent/model.key"), model)
    assert c.endpoint() == TK.Endpoint("https://gateway.invalid/v1", Path("/nonexistent/model.key"), "deep")
