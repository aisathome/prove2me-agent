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
from collections.abc import Callable, Mapping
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
from prove2me_agent.runtime import submit as SU
from prove2me_agent.runtime import task as TK
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import ledger as HL
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.decide import Arm
from prove2me_agent.runtime.spec_types import ModelRun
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


def outline_spec() -> ModelRun:
    task = f"{TRIAL}-{LEAF_ID}-s1"
    return cast(
        ModelRun,
        {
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
        },
    )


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
        self.ceilings: list[tuple[str, int, int]] = []  # each session call: the task, its minutes, its awake ceiling
        self.stages = STG.RunnerStages(
            env=self.env,
            work=self.work,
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

        def loop_session(
            t: runner.TaskRun, plan: Any, sb: object, minutes: int, retry: bool = False
        ) -> runner.TaskLoopSession:
            s = LOOP_SESSION(t, plan, sb, minutes, retry)
            self.ceilings.append((str(t.spec["task"]), minutes, s.timing.awake_ceiling))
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

    def ask_of(self, ep: Endpoint, spec: ModelRun) -> Callable[[str], Json]:
        def ask(prompt: str) -> Json:
            self.asks.append(str(spec["task"]))
            return {"error": "the pre-check is not asked in this test"}

        return ask

    def run(self, spec: ModelRun) -> Json:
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
        r = world.run(
            cast(ModelRun, {**nxt["spec"], "task": nxt["id"], "date": "2030-01-02"})
        )  # as the worker gives it
        done.append(f"{nxt.get('role')}:{r['outcome']}")
        details.append(str(r["score"].get("detail")))
    assert done[-1] == "assembly:proved", (done, details)
    assert sorted(d for d in done if d.startswith("hole")) == ["hole:proved", "hole:proved"], done

    submits = [t for t in world.gw.tasks.values() if t["kind"] == R.SUBMIT_KIND]
    assert len(submits) == 1
    asm_task = next(t for t in world.gw.tasks.values() if t.get("role") == "assembly")
    asm_spec = cast(ModelRun, {**asm_task["spec"], "task": asm_task["id"], "date": "2030-01-02"})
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
    v = world.stages.recheck(leaf, sol, asm / "reverify", "Sol")
    assert v["outcome"] == "proved", v
    # a disproof as prove2me takes it (`theorem solution : ¬ ...`): judged against the negated statement
    neg = asm / "neg" / "solution.lean"
    neg.parent.mkdir()
    neg.write_text(SU.disproof_as_solution("theorem solution_neg : ¬ (∀ n : ℕ, n + 0 = n) := by\n  simp\n"))
    d = world.stages.recheck(leaf, neg, asm / "reverify-neg", "Neg")
    assert (d["outcome"], d["decl"], d["target"], d["file"]) == ("disproved", "solution", V.NEG_TARGET, "neg"), d
    neg.write_text("import Theorems.Thm_Foo_baz\n" + neg.read_text())  # no platform theorem in a disproof
    d = world.stages.recheck(leaf, neg, asm / "reverify-neg", "Neg")
    assert d["outcome"] == "refused" and "platform theorem" in d["detail"], d
    assert {c for _, _, c in world.ceilings} == {3}  # v22: the awake ceiling stays 3 x the time cap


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
    # the sandbox's p2m-check builds directly where the check does, unless set apart
    assert not st.check_direct and STG.RunnerStages.from_env({**env, "P2M_LEAN_DIRECT": "1"}).check_direct
    assert not STG.RunnerStages.from_env({**env, "P2M_LEAN_DIRECT": "1", "P2M_CHECK_DIRECT": "0"}).check_direct
    assert isinstance(st.ledger_store, HL.DirStore)
    with pytest.raises(config.ConfigError):
        STG.RunnerStages.from_env({})
    # a submit task's child: the recheck needs the host's Lean only, not the lanes' index
    bare = {k: v for k, v in env.items() if k not in ("P2M_STATEMENT_INDEX", "P2M_LANE_TABLE")}
    sub = STG.RunnerStages.from_env(bare, submit=True)
    assert sub.index_path is None and sub.ctx() is None and sub.index_commit() is None
    with pytest.raises(config.ConfigError, match="P2M_STATEMENT_INDEX"):
        STG.RunnerStages.from_env(bare)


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
    assert callable(st.ask_of(ep, cast(ModelRun, {"task": "t1", "scaffold": "v27"})))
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
    # the leaf's definition modules for v27's pre-check: the selection mirror's, as the workspace has them
    defs_dir = st.mirror(SELECTION) / "Definitions"
    defs_dir.mkdir(parents=True, exist_ok=True)
    (defs_dir / "Def_Toy_Q.lean").write_text("def Toy.q : Nat := 1\n")
    lf0 = {**st.leaf(sp, True), "closure": ["Toy_Q", "Toy_gone"]}
    assert w.defs(lf0) == {"Toy_Q": "def Toy.q : Nat := 1\n"}
    # our check again before a submit: no environment, then a leaf's definitions missing
    sol = tmp_path / "proof" / "solution.lean"
    sol.parent.mkdir()
    sol.write_text("theorem solution : True := trivial\n")
    lf = {**LEAF, "id": "t9-p2m-abc123-s1", "selection": SELECTION, "closure": ["Gone"]}
    assert st.recheck(lf, sol, tmp_path / "out", "Sol")["outcome"] == "error"
    env = lean_env.env_dir(world.work)
    env.mkdir(parents=True)
    (env / "env.json").write_text("{}")
    (env / pkgsets.MATHLIB_OLEAN).parent.mkdir(parents=True)
    (env / pkgsets.MATHLIB_OLEAN).write_bytes(b"")
    v = st.recheck(lf, sol, tmp_path / "out", "Sol")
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


# ----------------------------------------------------------------------------- scaffold v27 end to end

V27_PINS: Json = {**PINS, "scaffold": "v27"}
CAP_H = 0.68  # the plan's case cap: the outline and both first tries fit; the failed try ends past it
H01_BAD = "BAD"  # the first try on step 1 leaves a file that does not compile (Lean fake: `unknown identifier`)
H01_NOTES = "NOTES-H01: induction on n gets stuck at the successor case"
OUTLINE_A = """import Mathlib

theorem step1a (n : ℕ) : n ≤ n := by
  sorry

theorem step1b (n : ℕ) : n ≤ n.succ := by
  sorry

theorem step2 (m : ℕ) : m = m := by
  sorry

theorem solution (n : ℕ) : n + 0 = n := by
  have h := step1b n
  have h2 := step2 n
  simpa using h
"""
SIGS_A = ["(n : ℕ) : n ≤ n", "(n : ℕ) : n ≤ n.succ", "(m : ℕ) : m = m"]


def v27_spec(kind: str = "p2m-v17") -> ModelRun:
    sp: Json = dict(outline_spec())
    sp.update(
        scaffold="v27",
        pins={**V27_PINS, "kind": kind},
        caps={"steps": 60, "minutes": 20, "fix_rounds": 0, "fix_steps": 20, "fix_minutes": 20},
        case_cap={"from_gen": 1, "gpu_h": CAP_H},
    )
    return cast(ModelRun, sp)


class V27Model(Model):
    """The model of the v27 run: the outline task writes the two-step outline, the first try on step 1 fails (a file
    that does not compile, its notes in NOTES.md) and runs a minute past its cap, every other try proves its step;
    arm A's repair cuts step 1 into two lemmas. Each task's starting file and prompt are kept for the test."""

    def __init__(self) -> None:
        super().__init__()
        self.spec: Json = {}
        self.home: Path | None = None
        self.started: dict[str, str] = {}  # task -> its solution file as the session found it
        self.prompts: dict[str, str] = {}

    def segment(self, cmd: list[str], raw: Path, left: float, /, **kw: Any) -> Json:
        assert self.tree is not None and self.home is not None
        sol = next((self.tree / "Solutions").glob("Sol_*.lean"))
        v5 = cast(Json, self.spec["v5"])
        task = str(self.spec["task"])
        self.started.setdefault(task, sol.read_text())
        if (raw / "prompt.md").exists():
            self.prompts.setdefault(task, (raw / "prompt.md").read_text())
        model_s = 60
        if v5["role"] == "skeleton":  # dispatch: ok (a scripted model: every other task proves its step)
            sol.write_text(OUTLINE_A if v5.get("repair") else OUTLINE)
            (self.tree / "PLAN.md").write_text(PLAN)
        elif v5["role"] == "hole" and v5["index"] == 0 and v5["gen"] == 1 and not v5.get("arm"):
            sol.write_text(sol.read_text().replace("sorry", H01_BAD))
            self.home.mkdir(parents=True, exist_ok=True)
            (self.home / "NOTES.md").write_text(H01_NOTES + "\n")
            model_s = int(cast(Json, self.spec["caps"])["minutes"]) * 60 + 60
        else:
            sol.write_text(sol.read_text().replace("sorry", "simp").replace(H01_BAD, "simp"))
        if v5["role"] == "hole" and v5["gen"] == 1 and v5["index"] == 1:
            model_s = int(cast(Json, self.spec["caps"])["minutes"]) * 60  # the second step uses its whole cap
        self.runs.append(f"{task}:{sol.name}")
        with (raw / "events.jsonl").open("a") as fh:
            fh.write('{"type":"step_start","timestamp":1000,"sessionID":"ses_1"}\n')
            write = {"tool": "write", "state": {"status": "completed", "input": {"filePath": str(sol)}}}
            fh.write(json.dumps({"type": "tool_use", "timestamp": 1500, "sessionID": "ses_1", "part": write}) + "\n")
            end = 1000 + model_s * 1000
            fh.write(f'{{"type":"step_finish","timestamp":{end},"sessionID":"ses_1"}}\n')
        return {"exit": 0, "timed_out": False, "suspend_interrupted": False, "active_s": model_s, "wall_s": model_s}


class V27World(World):
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answer: Json | None = None  # the step pre-check's answer to the first outline (None: no answer)
        super().__init__(tmp, monkeypatch)
        self.model = V27Model()
        self.results: list[Json] = []
        monkeypatch.setattr(loop, "run_segment", self.model.segment)

    def run(self, spec: ModelRun) -> Json:
        assert isinstance(self.model, V27Model)
        self.model.spec = dict(spec)
        self.model.home = self.stages.paths(spec).run / "home"
        if ST.obj(spec["v5"]).get("repair"):
            self.lean.sigs = list(SIGS_A)
        return super().run(spec)

    def ask_of(self, ep: Endpoint, spec: ModelRun) -> Callable[[str], Json]:
        def ask(prompt: str) -> Json:
            self.asks.append(str(spec["task"]))
            gen = int(cast(Json, spec["v5"]).get("gen") or 1)
            return self.answer if self.answer is not None and gen == 1 else {"error": "no answer", "seconds": 0}

        return ask

    def drain(self) -> list[str]:
        """The leaf's tasks, each run to its end: model tasks first, the newest first (so the outline's second step
        proves before its first fails), then the assembly."""
        done: list[str] = []
        for _ in range(20):
            q = self.gw.queued("p2m-v17") + self.gw.queued(R.CANARY_KIND)
            model_tasks = [t for t in q if t.get("role") != "assembly"]
            asm = [t for t in q if t.get("role") == "assembly"]
            nxt = model_tasks[-1] if model_tasks else asm[0] if asm else None
            if nxt is None:
                break
            assert spec.errors(nxt["spec"]) == [], nxt["id"]
            r = self.run(cast(ModelRun, {**nxt["spec"], "task": nxt["id"], "date": "2030-01-02"}))
            done.append(f"{nxt['id'].removeprefix(f'{TRIAL}-{LEAF_ID}-')}:{r['outcome']}")
            self.results.append(r)
        return done


@pytest.mark.parametrize("arm", ["A", "B"])
def test_one_leaf_under_v27_with_each_second_try_arm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arm: str) -> None:
    w = V27World(tmp_path, monkeypatch)
    coins: list[str] = []

    def coin(sp: Mapping[str, Any], key: str) -> Arm:
        coins.append(key)
        return "A" if arm == "A" else "B"

    monkeypatch.setattr(D, "ab_coin", coin)
    kind = R.CANARY_KIND if arm == "B" else "p2m-v17"  # arm B's leaf is queued under the canary kind
    sp = v27_spec(kind)
    assert spec.errors(sp) == []
    res = w.run(sp)
    assert res["outcome"] == "outline", res
    done = w.drain()
    second = ["s1-h01-a2:proved", "s1-asm:proved"] if arm == "B" else ["s2:outline", "s2-h02:proved", "s2-h01:proved"]
    assert done == ["s1-h02:proved", "s1-h01:compile_error", *second, *(["s2-asm:proved"] if arm == "A" else [])]
    assert len(set(coins)) == 1  # the step that failed its first try met the coin
    m = w.model
    assert isinstance(m, V27Model)
    first = f"{TRIAL}-{LEAF_ID}-s1-h01"
    if arm == "B":  # a fresh task from the first try's last file, told its notes
        b = f"{first}-a2"
        assert (
            H01_BAD in m.started[b]
            and m.started[b]
            == (w.stages.paths(cast(ModelRun, {"task": first, "date": "2030-01-02"})).raw / "solution.lean").read_text()
        )
        assert "An earlier task on this step did not finish" in m.prompts[b] and H01_NOTES in m.prompts[b]
        lf = json.loads(
            (w.stages.paths(cast(ModelRun, {"task": b, "date": "2030-01-02"})).raw / "leaf.json").read_text()
        )
        assert lf["continued"] == {"notes": H01_NOTES} and lf["v23_continue"]["from"] == first
    else:  # a short repair that cuts the step, told why (`split`) and the try's notes
        rep = f"{TRIAL}-{LEAF_ID}-s2"
        assert "cut it into smaller lemmas" in m.prompts[rep] and H01_NOTES in m.prompts[rep]
        assert m.started[rep] == OUTLINE  # seeded with the outline it repairs
    # every v27 session's awake ceiling is the hang guard (8 x its cap), not v22's 3
    assert {c for _, _, c in w.ceilings} == {8}
    # the rule log: the coin, the arm's result, the extension past the cap, and the leaf's stop line
    lines = RL.lines(w.stages.ledger(sp), TRIAL, ST.ledger_leaf(sp))
    rules = [ln["rule"] for ln in lines]
    assert {"ab_arm", "ab_result", "extension", "leaf_stop"} <= set(rules), rules
    ab = next(ln for ln in lines if ln["rule"] == "ab_arm")
    assert ab["outcome"]["arm"] == arm and not ab["outcome"]["forced"] and ab["outcome"]["minutes"] == 15
    res_line = next(ln for ln in lines if ln["rule"] == "ab_result")
    assert res_line["outcome"]["arm"] == arm and res_line["inputs"]["arm"] == arm
    ext = next(ln for ln in lines if ln["rule"] == "extension")
    assert ext["inputs"]["why"] == "last_step" and ext["inputs"]["cap_h"] == CAP_H
    stop = next(ln for ln in lines if ln["rule"] == "leaf_stop")
    assert stop["outcome"] == {"why": "all_proved"} and stop["inputs"]["extension_used"]
    assert [x["arm"] for x in stop["inputs"]["ab"]] == [arm]
    assert len([t for t in w.gw.tasks.values() if t["kind"] == R.SUBMIT_KIND]) == 1
    # every follow-up task of the leaf is claimed as its first task was (the canary kind stays the canary's)
    assert {t["kind"] for t in w.gw.tasks.values() if t["kind"] != R.SUBMIT_KIND} == {kind}


def test_a_pre_check_flag_reaches_the_patch_round_under_v27(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """precheck_patch end to end: the pre-check rates step 1 false, so the outline goes back as a patch round before
    any step is sent out, its prompt naming the step's verdict and reason (why `precheck_false`, unchanged)."""
    w = V27World(tmp_path, monkeypatch)
    why = "it drops the hypothesis that n is positive"
    w.answer = {"text": f"STEP 1: FALSE - {why}\nSTEP 2: FINE", "usage": {}, "seconds": 1.0}
    res = w.run(v27_spec())
    v5 = res["score"]["v5"]
    assert res["outcome"] == "outline" and v5["next"] == "reskeleton" and v5["precheck_patch"] == [0], v5
    assert w.drain()[0] == "s2:outline"  # no step task went out before the patch round
    assert isinstance(w.model, V27Model)
    p = w.model.prompts[f"{TRIAL}-{LEAF_ID}-s2"]
    assert "Step 1 was flagged before any task tried it" in p and f"rated this step false: {why}" in p
    patch = next(ln for ln in RL.lines(w.stages.ledger(v27_spec()), TRIAL, LEAF_ID) if ln["rule"] == "precheck_patch")
    assert patch["outcome"]["patched"] and patch["outcome"]["holes"] == [0]


def test_the_capacity_names_the_tasks_model_only_to_a_harness_that_counts_per_model(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A harness with per-model counts gets the spec's model and the runner's default role; an older one (the
    runners' today) is called as before, without them."""
    from aisathome_harness import slotgate as SG

    seen: list[dict[str, Any]] = []

    def newer(client: Any, stats: Any, *, model: str | None = None, default_model: str | None = None, **kw: Any) -> Any:
        seen.append({"model": model, "default_model": default_model, **kw})
        return {"free": 1, "queued": 0, "slots": 1}

    def older(client: Any, stats: Any, **kw: Any) -> Any:
        assert "model" not in kw and "default_model" not in kw
        seen.append(kw)
        return {"free": 1, "queued": 0, "slots": 1}

    st = dataclasses.replace(world.stages, env={**world.stages.env, "P2M_MODEL": "agent"})
    sp = cast(Any, {**outline_spec(), "model": "agent-muse"})
    monkeypatch.setattr(SG, "spare_capacity", newer)
    assert st.capacity(world.queue)(sp) is not None
    assert (seen[-1]["model"], seen[-1]["default_model"]) == ("agent-muse", "agent")
    assert st.capacity(world.queue)(outline_spec()) is not None
    assert seen[-1]["model"] is None
    monkeypatch.setattr(SG, "spare_capacity", older)
    assert st.capacity(world.queue)(sp) is not None
    assert "model" not in seen[-1]
