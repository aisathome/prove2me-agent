# SPDX-License-Identifier: Apache-2.0
"""One leaf end to end through the runner's stages, with no GPU, no Docker and no Lean: the task route
(`task.run_task`) on `stages.RunnerStages`, the harness's real session loop and round engine with a scripted model in
place of opencode, Lean answered by tests/lean_fake.py, and the gateway fake holding every request to the gateway's
shape. The outline task writes a two-step outline; its steps become hole tasks; each hole task proves its step; the
assembly checks the whole proof and adds the submit task, whose check before the POST (`recheck`) passes too."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

import gateway_fake as F
from aisathome_harness import loop
from aisathome_harness.host import Host as HarnessHost
from aisathome_harness.lean import pkgsets
from aisathome_harness.lean.toolchain import LeanToolchain
from index_build import COMMIT, Thm, build_index
from lean_fake import FakeLean

from prove2me_agent.runtime import config, lean_env, prepare, runner, scaffold, spec
from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import release as R
from prove2me_agent.runtime import stages as STG
from prove2me_agent.runtime import store as S
from prove2me_agent.runtime import task as TK
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.holes import ledger as HL
from prove2me_agent.runtime.task import Endpoint

Json = dict[str, Any]
GW = "https://gateway.invalid"
SELECTION = "2030-01-01-t9"
TRIAL = "t9"
LEAF_ID = "p2m-abc123"
SC = scaffold.load("v22")
PINS: Json = {"harness_min": "0.4.1", "kind": "p2m-v17", "scaffold": "v22", "spec": 2, "statement_index": COMMIT[:12]}
# the published index here holds one Proved theorem that is not the leaf's: the gate runs the leaf
OTHER = (
    "-- Formalpedia export\nimport Mathlib\n\nnamespace Q\n\n"
    "theorem other (a : ℕ) : a * 1 = a := by\n  sorry\n\nend Q\n"
)
LEAF: Json = {
    "id": "N01",
    "slug": "ex",
    "theorem_name": "add_zero_example",
    "theorem_id": "0a1b2c3d-0000",
    "title": "Adding zero",
    "preamble": "import Mathlib\n",
    "formal_statement": "theorem add_zero_example (n : ℕ) : n + 0 = n := by\n  sorry\n",
    "natural_language_statement": "Adding zero to a natural number changes nothing.",
    "closure": [],
}
OUTLINE = """import Mathlib

theorem step1 (n : ℕ) : n ≤ n + 1 := by
  sorry

theorem step2 (m : ℕ) : m = m := by
  sorry

theorem solution (n : ℕ) : n + 0 = n := by
  have h := step1 n
  have h2 := step2 n
  simpa using h
"""
SIGS = ["(n : ℕ) : n ≤ n + 1", "(m : ℕ) : m = m"]
PLAN = "1. n ≤ n + 1\n2. m = m\n"


def outline_spec() -> Json:
    task = f"{TRIAL}-{LEAF_ID}-s1"
    return {
        "v": 2,
        "scaffold": "v22",
        "trial": TRIAL,
        "leaf": "N01",
        "leaf_id": LEAF_ID,
        "group": "open",
        "theorem": "add_zero_example",
        "selection": SELECTION,
        "order": 100,
        "task": task,
        "date": "2030-01-02",
        "caps": {"steps": 60, "minutes": 60, "fix_rounds": 1, "fix_steps": 20, "fix_minutes": 20},
        "pins": PINS,
        "max_tries": 2,
        "allow_pii": False,
        "index": True,
        "outline_min_holes": 2,
        "selection_label": True,
        "thinking_budget": None,
        "submit": "auto",
        "v5": {"role": "skeleton", "gen": 1, "task": task},
    }


class LiveGateway(F.FakeGateway):
    """The gateway fake with task states: a list answers each task's state, a completed task is done, a cancelled
    one cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.state: dict[str, str] = {}

    def route(self, method: str, path: str, q: dict[str, list[str]], body: Any, auth: str | None) -> tuple[int, Any]:
        rest = path.removeprefix(f"/v1/projects/{self.project}")
        if method == "GET" and rest == "/tasks":
            want = (q.get("state") or [""])[0]
            ts = [{**t, "state": self.state[i]} for i, t in self.tasks.items() if not want or self.state[i] == want]
            return 200, {"tasks": ts}
        if method == "POST" and rest.endswith("/cancel"):
            self.state[urllib.parse.unquote(rest.split("/")[2])] = "cancelled"
            return 200, {"task": {}}
        code, out = super().route(method, path, q, body, auth)
        if method == "POST" and rest == "/tasks":
            self.state.setdefault(str(body["id"]), "queued")
        return code, out

    def queued(self, kind: str) -> list[Json]:
        return [t for i, t in self.tasks.items() if self.state[i] == "queued" and t["kind"] == kind]


class Model:
    """The model, scripted: an outline task writes the outline and its plan; any other task closes its seeded file's
    `sorry` (the file prepare seeded from the statement). Each segment leaves the harness's events as opencode
    would."""

    def __init__(self) -> None:
        self.tree: Path | None = None
        self.role = ""
        self.runs: list[str] = []

    def segment(self, cmd: list[str], raw: Path, left: float, /, **kw: Any) -> Json:
        assert self.tree is not None
        sol = next((self.tree / "Solutions").glob("Sol_*.lean"))
        if self.role == "skeleton":
            sol.write_text(OUTLINE)
            (self.tree / "PLAN.md").write_text(PLAN)
        else:
            sol.write_text(sol.read_text().replace("sorry", "simp"))
        self.runs.append(f"{self.role}:{sol.name}")
        with (raw / "events.jsonl").open("a") as fh:
            fh.write('{"type":"step_start","timestamp":1000,"sessionID":"ses_1"}\n')
            write = {"tool": "write", "state": {"status": "completed", "input": {"filePath": str(sol)}}}
            fh.write(json.dumps({"type": "tool_use", "timestamp": 1500, "sessionID": "ses_1", "part": write}) + "\n")
            fh.write('{"type":"step_finish","timestamp":2000,"sessionID":"ses_1"}\n')
        return {"exit": 0, "timed_out": False, "suspend_interrupted": False, "active_s": 60, "wall_s": 60}


class FakeSandbox:
    """What the harness's session takes from a sandbox, and what cleanup drops."""

    def __init__(self) -> None:
        self.dropped = 0

    def command(self, message: str, session_id: str | None) -> list[str]:
        return ["true"]

    def before(self) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...

    def export(self, session_id: str) -> str | None:
        return None

    def drop(self) -> None:
        self.dropped += 1


class FakeLeanEnv:
    """prepare's host (lean_env.LeanHost's part): a shell whose builds all pass, fresh workspaces from the Lean fake."""

    def __init__(self, lean: FakeLean) -> None:
        self.lean = lean
        self.shells: list[str] = []

    def shell(
        self, cmd: str, ws: Path, *, timeout: float, log: Path | None, slot: bool = True, cpu_s: int | None = None
    ) -> L.Run:
        self.shells.append(cmd)
        return L.Run(0, "Build completed successfully.")

    def remove_state(self, d: Path) -> None:
        shutil.rmtree(d, ignore_errors=True)

    def fresh_ws(
        self,
        ws: Path,
        *,
        mirror: Path,
        closure: list[str],
        extra: dict[str, str] | None,
        fp: Json | None,
        targets: dict[str, str] | None,
        fp_writer: prepare.FpWriter,
    ) -> list[str]:
        return self.lean.workspace(ws, closure, extra=extra, fp=fp, targets=targets)

    def relink(self, tree: Path) -> None: ...


def stats() -> Json:
    out: Json = F.golden("stats")
    return out


def no_check(sb: object) -> None: ...


def engine_build(*_a: object, **_k: object) -> Json:
    return {"system_fingerprint": "fp", "model": "m"}


class World:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp = tmp
        self.work = tmp / "work"
        sel = S.raw_root(self.work) / SELECTION
        (sel / "mirror" / "Definitions").mkdir(parents=True)
        (sel / "selection.json").write_text(json.dumps({"leaves": [LEAF]}))
        build_index(tmp / "index.sqlite", [Thm("Q.other", OTHER)], {})
        key = tmp / "queue.key"
        key.write_text("test-key\n")
        model_key = tmp / "model.key"
        model_key.write_text("model-key\n")
        self.env = {
            "P2M_WORK": str(self.work),
            "P2M_GATEWAY": GW,
            "P2M_QUEUE_PROJECT": "prove2me",
            "P2M_QUEUE_KEY": str(key),
            "P2M_BASE_URL": "http://endpoint.invalid/v1",
            "P2M_MODEL_KEY": str(model_key),
            "P2M_MODEL": "m",
        }
        self.gw = LiveGateway()
        self.queue = G.Queue(GW, key, "prove2me")
        self.queue._open = self.gw.open  # pyright: ignore[reportAttributeAccessIssue] - the fake's opener
        self.queue.stats = stats  # the public stats, offline
        self.lean = FakeLean(sigs=list(SIGS))
        self.host = FakeLeanEnv(self.lean)
        self.model = Model()
        self.sandbox = FakeSandbox()
        self.asks: list[str] = []
        self.logs: list[str] = []
        self.stages = STG.RunnerStages(
            env=self.env,
            work=self.work,
            sc=SC,
            lean_env=self.host,
            lean_of=lambda _mirror: self.lean,
            warm_mathlib=lambda _log: None,
            ledger_store=HL.DirStore(tmp / "bucket"),
            index_path=tmp / "index.sqlite",
            image="sandbox:test",
            toolchain=LeanToolchain(tmp / "elan"),
            harness_host=HarnessHost(state=tmp / "host"),
            sandbox_of=self.sandbox_of,
            ask_of=self.ask_of,
            probe_of=lambda _ep: lambda: True,
            log=self.logs.append,
        )
        self.child = TK.Child(self.env, self.work, None, self.stages, log=self.logs.append, queue=self.queue)
        model = self.model

        def loop_session(t: runner.TaskRun, plan: Any, sb: object) -> runner.TaskLoopSession:
            s = LOOP_SESSION(t, plan, sb)
            s.context = lambda base_url, key_file, m: (131072, "test")  # the endpoint is not asked
            return s

        monkeypatch.setattr(runner, "sandbox", self.task_sandbox)
        monkeypatch.setattr(runner, "require_opencode", no_check)
        monkeypatch.setattr(runner, "loop_session", loop_session)
        monkeypatch.setattr(loop, "run_segment", model.segment)
        monkeypatch.setattr(R, "engine_build", engine_build)

    def sandbox_of(self, lf: Json, tree: Path, home: Path, state: Path) -> FakeSandbox:
        return self.sandbox

    def task_sandbox(self, t: runner.TaskRun, plan: object) -> FakeSandbox:
        return self.sandbox

    def ask_of(self, ep: Endpoint, task: str) -> Callable[[str], Json]:
        def ask(prompt: str) -> Json:
            self.asks.append(task)
            return {"error": "the pre-check is not asked in this test"}

        return ask

    def run(self, spec: Json) -> Json:
        """One task as the worker's child runs it: the route, then its result completes the task."""
        role = str(cast(Json, spec.get("v5") or {}).get("role") or "")
        self.model.tree = self.stages.paths(spec).tree
        self.model.role = role
        res = TK.run_task(self.child, spec)
        self.gw.state[str(spec["task"])] = "done"
        return res


LOOP_SESSION = runner.loop_session


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


def test_one_leaf_from_its_outline_to_its_submit_task(world: World) -> None:
    assert spec.errors(outline_spec()) == []
    res = world.run(outline_spec())
    assert res["outcome"] == "outline", res
    v5 = res["score"]["v5"]
    assert v5["holes"] == 2 and v5["lemmas"] == 2
    raw = world.stages.paths(outline_spec()).raw
    assert json.loads((raw / "skeleton.json").read_text())["seeded"]
    assert (raw / "trial.json").exists() and (raw / "outline" / "outline.json").exists()
    assert (raw / "formalpedia-leaf.json").exists() and world.stages.index_commit() == COMMIT  # the index's step ran
    assert world.model.runs == ["skeleton:Sol_ex.lean"]
    assert world.asks == [outline_spec()["task"]]  # the step pre-check asked through the task's endpoint

    # the hole tasks, then the assembly, as the gateway hands them out
    done: list[str] = []
    details: list[str] = []
    for _ in range(10):
        holes = world.gw.queued(R.OPT_IN_KINDS[0]) + world.gw.queued("p2m-v17")
        model_tasks = [t for t in holes if t.get("role") != "assembly"]
        asm = [t for t in holes if t.get("role") == "assembly"]
        nxt = model_tasks[0] if model_tasks else asm[0] if asm else None
        if nxt is None:
            break
        assert spec.errors(nxt["spec"]) == [], nxt["id"]  # every task the holes create meets the contract
        r = world.run({**nxt["spec"], "task": nxt["id"], "date": "2030-01-02"})  # as the worker gives it
        done.append(f"{nxt.get('role')}:{r['outcome']}")
        details.append(str(r["score"].get("detail")))
    assert done[-1] == "assembly:proved", (done, details)
    assert sorted(d for d in done if d.startswith("hole")) == ["hole:proved", "hole:proved"], done

    submits = [t for t in world.gw.tasks.values() if t["kind"] == R.SUBMIT_KIND]
    assert len(submits) == 1
    asm_task = next(t for t in world.gw.tasks.values() if t.get("role") == "assembly")
    asm_spec = {**asm_task["spec"], "task": asm_task["id"], "date": "2030-01-02"}
    asm = world.stages.paths(asm_spec).raw / "assembly"
    sol = asm / "solution.lean"
    assert "simp" in sol.read_text() and "sorry" not in sol.read_text()
    leaf = json.loads((asm / "leaf.json").read_text())

    # the submit task's check before its POST: our full check again, on this host's environment
    env = lean_env.env_dir(world.work)
    (env / "env.json").parent.mkdir(parents=True)
    (env / "env.json").write_text("{}")
    olean = env / pkgsets.MATHLIB_OLEAN
    olean.parent.mkdir(parents=True)
    olean.write_bytes(b"")
    v = world.stages.recheck(leaf, sol, asm / "reverify")
    assert v["outcome"] == "proved", v


def test_cleanup_and_checkpoint_stop_the_sandbox(world: World) -> None:
    spec = outline_spec()
    TK.cleanup_task(world.child, spec)
    assert world.sandbox.dropped == 1
    world.stages.stop_sandbox(spec, world.stages.leaf(spec, False))


def test_from_env_builds_the_runner(tmp_path: Path) -> None:
    env = {
        "P2M_WORK": str(tmp_path / "work"),
        "P2M_IMAGE": "sandbox:test",
        "P2M_ELAN_HOME": str(tmp_path / "elan"),
        "P2M_STATEMENT_INDEX": str(tmp_path / "index.sqlite"),
        "P2M_LANE_TABLE": str(tmp_path / "lanes.json"),
    }
    st = STG.RunnerStages.from_env(env)
    assert st.work == tmp_path / "work" and st.index_commit() is None
    assert isinstance(st.ledger_store, HL.DirStore)
    with pytest.raises(config.ConfigError):
        STG.RunnerStages.from_env({})


def test_from_env_parts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {
        "P2M_WORK": str(tmp_path / "work"),
        "P2M_IMAGE": "sandbox:test",
        "P2M_ELAN_HOME": str(tmp_path / "elan"),
        "P2M_STATEMENT_INDEX": str(tmp_path / "index.sqlite"),
        "P2M_LANE_TABLE": str(tmp_path / "lanes.json"),
        "P2M_S3_DIR": str(tmp_path / "bucket"),
    }
    st = STG.RunnerStages.from_env(env)
    assert not isinstance(st.ledger_store, HL.DirStore) or str(tmp_path / "bucket") in str(st.ledger_store.root)
    assert isinstance(st.lean_of(tmp_path / "mirror"), lean_env.HarnessLean)

    def warm(lh: lean_env.LeanHost, say: Callable[[str], None]) -> Json:
        return {"action": "skipped"}

    def probe(base_url: str, key_file: Path, model: str) -> bool:
        return model == "m"

    monkeypatch.setattr(lean_env, "warm_mathlib", warm)
    assert st.warm_mathlib(print) == {"action": "skipped"}
    ep = Endpoint("http://endpoint.invalid/v1", tmp_path / "key", "m")
    monkeypatch.setattr(runner, "gateway_probe", probe)
    assert st.probe_of(ep)()
    assert callable(st.ask_of(ep, "t1"))
    sb = st.sandbox_of({"id": "t1"}, tmp_path / "tree", tmp_path / "home", tmp_path / "state")
    assert getattr(sb, "key", "") == "prove2me/t1"


def test_stage_edges(world: World, tmp_path: Path) -> None:
    st = world.stages
    sp = outline_spec()
    assert st.index_leaf({**sp, "index": False}, {"id": "x"}, tmp_path, "r", print) == (None, {"id": "x"})
    assert st.capacity(None)(sp) is None
    assert st.capacity(world.queue)({**sp, "task": ""}) is not None
    bad = dataclasses.replace(st, env={"P2M_WORKERS_PER_SLOT": "x"})
    assert bad.capacity(world.queue)(sp) is None
    st.relink(tmp_path)
    (tmp_path / "state").mkdir()
    st.remove(tmp_path / "state")
    assert not (tmp_path / "state").exists()
    # the outline's extraction when its round left no manifest
    w = st.world(sp, None, print)
    m = w.extract(sp, {**st.leaf(sp, True), "v5_role": "skeleton"}, OUTLINE, tmp_path / "outline")
    assert m["n"] == 2
    # our check again before a submit: no environment, then a leaf's definitions missing
    sol = tmp_path / "proof" / "solution.lean"
    sol.parent.mkdir()
    sol.write_text("theorem solution : True := trivial\n")
    lf = {**LEAF, "id": "t9-p2m-abc123-s1", "selection": SELECTION, "closure": ["Gone"]}
    assert st.recheck(lf, sol, tmp_path / "out")["outcome"] == "error"
    env = lean_env.env_dir(world.work)
    env.mkdir(parents=True)
    (env / "env.json").write_text("{}")
    (env / pkgsets.MATHLIB_OLEAN).parent.mkdir(parents=True)
    (env / pkgsets.MATHLIB_OLEAN).write_bytes(b"")
    v = st.recheck(lf, sol, tmp_path / "out")
    assert v["outcome"] == "error" and "Def_Gone.lean" in v["detail"]


def test_a_stopped_prepare_ends_unscored(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def stop(t: prepare.Prep) -> None:
        raise prepare.EnvStop("the target statement or its definitions do not compile here")

    monkeypatch.setattr(prepare, "prepare", stop)
    res = world.run(outline_spec())
    assert res["score"]["outcome"] == "check_error" and not res["score"]["scored"]


def test_the_worker_warms_through_its_stages(monkeypatch: pytest.MonkeyPatch) -> None:
    from prove2me_agent.runtime import cli

    built: list[int] = []
    warmed: list[object] = []

    class Warm:
        def warm(self, log: object) -> None:
            warmed.append(log)

    def make() -> Warm:
        built.append(1)
        return Warm()

    monkeypatch.setattr(cli, "stages", make)
    warm = cli.warmer()
    warm()
    warm()
    assert len(built) == 1 and len(warmed) == 2
