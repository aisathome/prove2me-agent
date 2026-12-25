# SPDX-License-Identifier: Apache-2.0
"""The task runner (runtime/runner.py): the harness's session with the task's hooks, the sandbox's recipe, trial.json,
and the rounds of a task driven through the harness's round engine with the session and the check faked (no Docker,
no Lean, no model)."""

from __future__ import annotations

import json
import stat
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from aisathome_harness import loop
from aisathome_harness import rounds as HR
from aisathome_harness import worker as HW
from aisathome_harness.host import Host as HarnessHost
from aisathome_harness.lean.toolchain import LeanToolchain
from aisathome_harness.sandbox import container

from prove2me_agent.runtime import prepare, prompts, rounds, runner, scaffold, session, watches
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.prompts import Message, Role

Json = dict[str, Any]
SLUG = "Foo_bar"
SOL = f"Solutions/Sol_{SLUG}.lean"
NEG = f"Solutions/Neg_{SLUG}.lean"
FORMAL = "theorem bar (n : Nat) : n + 0 = n := by\n  sorry\n"
SOL_SORRY = "theorem solution (n : Nat) : n + 0 = n := by\n  sorry\n"
SOL_OK = "theorem solution (n : Nat) : n + 0 = n := by\n  simp\n"
SC = scaffold.load("v22")
RUN_SESSION = loop.run_session  # the harness's own (the fixture patches the module's)


def leaf(role: str = "hole", **extra: Any) -> Json:
    return {
        "id": "h1",
        "slug": SLUG,
        "theorem_name": "bar",
        "preamble": "",
        "formal_statement": FORMAL,
        "closure": [],
        "fp": None,
        "v5_role": role,
        **extra,
    }


def spec(**extra: Any) -> Json:
    return {
        "caps": {"steps": 50, "minutes": 30, "fix_rounds": 2, "fix_steps": 20, "fix_minutes": 20},
        "thinking_budget": None,
        "selection": "2026-01-01",
        "index": True,
        "outline_min_holes": 2,
        **extra,
    }


class Fake:
    """The task's stages and the harness's session, scripted: each session call pops its expected kind and the run.json
    it leaves; each check pops an outcome."""

    def __init__(self, tmp: Path, sessions: list[tuple[str, Json]], outcomes: list[str], role: Role = "hole") -> None:
        self.tmp = tmp
        self.raw = tmp / "raw"
        self.raw.mkdir()
        self.sessions = list(sessions)
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, Json, Any]] = []
        self.prepared = 0
        self.checked = 0
        self.ats: list[tuple[int | None, bool]] = []
        self.logs: list[str] = []
        self.rooms = 0
        self.env_stopped: list[str] = []
        self.role: Role = role
        self.prepare_raises: Exception | None = None
        self.finished = 0
        self.texts = {"refused": SOL_SORRY, "proved": SOL_OK}

    def run_session(
        self,
        s: loop.Session,
        base_url: str,
        key_file: str | None,
        model: str,
        wall_min: int,
        steps: int,
        resume: bool = False,
        followup: str | None = None,
        retry: bool = False,
    ) -> Json:
        kind = "followup" if followup else "retry" if retry else "resume" if resume else "start"
        want, rm = self.sessions.pop(0)
        assert kind == want, (kind, want)
        self.calls.append((kind, {"wall_min": wall_min, "steps": steps, "followup": followup, "key": key_file}, s))
        self.finished += 1
        ev = self.raw / "events.jsonl"
        start = ev.stat().st_size if ev.exists() else 0
        extra: list[str] = rm.pop("_events", [])
        lines = [*extra, '{"type":"step_finish","timestamp":1}']
        with ev.open("a") as fh:
            fh.write("".join(ln + "\n" for ln in lines))
        doc: Json = {
            "finished_at": f"t{self.finished}",
            "session": "ses_1",
            "segments": [],
            "steps": 10,
            "step_cap": steps,
            "wall_cap_min": wall_min,
            "model_s": 600,
            "active_s": 600,
            "events_start": start,
            "exit": 0,
            **rm,
        }
        (self.raw / "run.json").write_text(json.dumps(doc))
        return doc

    def prepare(self) -> None:
        self.prepared += 1
        if self.prepare_raises is not None:
            raise self.prepare_raises

    def check(self, at: X.RoundAt) -> Json:
        self.checked += 1
        self.ats.append((at.round, at.last))
        o = self.outcomes.pop(0)
        (self.raw / "solution.lean").write_text(self.texts.get(o, SOL_SORRY))
        rec: Json = {"outcome": o, "detail": f"the check said {o}", "proved": o == "proved", "build_s": 1.0}
        (self.raw / "check.json").write_text(json.dumps(rec))
        return rec

    def env_stop(self, detail: str) -> Json:
        self.env_stopped.append(detail)
        return {"rounds": [], "final": {"outcome": "check_error", "scored": False, "unscored": "check_error_env"}}

    def room(self) -> None:
        self.rooms += 1

    def prompt(self, steps: int, minutes: int) -> str:
        return f"prove it in {steps} steps and {minutes} minutes"

    def run(self, **over: Any) -> runner.TaskRun:
        fields: Json = {
            "spec": spec(),
            "lf": leaf({"hole": "hole", "rest": "rest", "outline": "skeleton"}[self.role]),
            "prompt": self.prompt,
            "sc": SC,
            "role": self.role,
            "raw": self.raw,
            "tree": self.tmp / "tree",
            "home": self.tmp / "home",
            "state": self.tmp / "state",
            "work": self.tmp / "work",
            "base_url": "http://endpoint.invalid/v1",
            "key_file": self.tmp / "key",
            "model": "m",
            "headers": {"X-Task": "t1"},
            "image": "sandbox:test",
            "toolchain": LeanToolchain(self.tmp / "elan"),
            "host": HarnessHost(state=self.tmp / "host"),
            "prepare": self.prepare,
            "check": self.check,
            "env_stop": self.env_stop,
            "probe": lambda: True,
            "room": self.room,
            "log": self.logs.append,
        }
        fields.update(over)
        return runner.TaskRun(**fields)


def opencode(version: str) -> Callable[[container.Sandbox], str]:
    """Sandbox.opencode_version without Docker."""

    def v(self: container.Sandbox) -> str:
        return version

    return v


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Fake]:
    monkeypatch.setattr(container.Sandbox, "opencode_version", opencode("2.4.2"))

    def make(sessions: list[tuple[str, Json]], outcomes: list[str], role: Role = "hole") -> Fake:
        f = Fake(tmp_path, sessions, outcomes, role)
        monkeypatch.setattr(loop, "run_session", f.run_session)
        return f

    return make


ROUND2: Json = {"followup_round": 1, "round_steps": 6}
ROUND3: Json = {"followup_round": 2, "round_steps": 6}
INFRA_EVENTS = ['{"type":"error","timestamp":2,"error":"no node serving the model"}']


# ----------------------------------------------------------------------------- the rounds


def test_round_one_proved(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {})], ["proved"])
    st = runner.run_rounds(f.run())
    assert st["final"]["outcome"] == "proved" and st["final"]["proved_in_round"] == 1
    assert f.prepared == 1 and f.checked == 1
    kind, args, s = f.calls[0]
    assert (kind, args["wall_min"], args["steps"], args["key"]) == ("start", 30, 50, str(f.tmp / "key"))
    assert isinstance(s, runner.TaskLoopSession) and isinstance(s.prompts, runner.LivePrompts)
    assert s.headers == {"X-Task": "t1"} and s.task_id == "p2m-h1" and s.first_edit_targets == [SOL, NEG]
    assert s.timing.preempt_wait_cap_s == SC.preempt_wait_cap_min * 60
    assert s.config_extra is not None and not isinstance(s.config_extra, dict)
    assert s.config_extra(100_000)["compaction"]["keep"] == {"tokens": SC.opencode.keep_tokens}
    assert s.meta is not None and s.meta() == {"scaffold": "v22", "playbook": session.PLAYBOOK}
    assert isinstance(s.sandbox, container.Sandbox) and s.sandbox.key == "prove2me/h1"
    rec = st["rounds"][0]
    assert rec["round"] == 1 and rec["no_tool_calls"] is False and rec["behaviour"]["checks"] == 0
    tj = json.loads((f.raw / "trial.json").read_text())
    assert tj["scaffold"] == "v22" and tj["knowledge"] == runner.KNOWLEDGE_NAME
    assert tj["steps"] == 50 and tj["minutes"] == 30 and tj["snapshot"] == "2026-01-01"
    assert tj["fix_rounds"] == 4 and tj["fix_rounds_base"] == 2 and tj["infra_retry"] is True
    assert tj["first_edit_message"] == prompts.first_edit(SC, SLUG).text
    assert tj["resume_message"] == prompts.resume(SC, "machine_stop").text
    assert len(tj["p2m_check_sha256"]) == 64 and len(tj["playbook_sha256"]) == 64
    assert "model_options" in tj and "thinking_budget_tokens" not in tj["model_options"]


def test_trial_json_once(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    t = f.run(spec=spec(thinking_budget=4096))
    assert runner.write_trial_json(t, runner.round_plan(t))
    first = (f.raw / "trial.json").read_text()
    assert not runner.write_trial_json(t, runner.round_plan(t))
    assert (f.raw / "trial.json").read_text() == first
    assert json.loads(first)["model_options"]["thinking_budget_tokens"] == 4096


def test_refused_then_fixed(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {}), ("followup", ROUND2)], ["refused", "proved"])
    st = runner.run_rounds(f.run())
    assert st["final"]["outcome"] == "proved" and st["final"]["rounds"] == 2
    # each round's check knows its number and whether it is the plan's last (2 + the rounds while errors fall)
    assert f.ats == [(1, False), (2, False)]
    kind, args, _ = f.calls[1]
    assert kind == "followup" and (args["wall_min"], args["steps"]) == (20, 20)
    assert "refused" in args["followup"] and SOL in args["followup"]
    assert st["rounds"][0]["refused_lines"] == {"sorry": [2]}
    assert f.rooms == 1 and f.prepared == 1


def test_no_progress_ends_the_task(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {}), ("followup", ROUND2)], ["refused", "refused"])
    st = runner.run_rounds(f.run())
    fin = st["final"]
    assert fin["outcome"] == "no-progress" and fin["check_outcome"] == "refused" and fin["stopped_after_round"] == 2
    assert json.loads((f.raw / "rounds.json").read_text())["final"]["outcome"] == "no-progress"
    assert any("no progress in round 2" in m for m in f.logs)


def test_infra_round_one_runs_again(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {"steps": 2, "_events": INFRA_EVENTS}), ("start", {})], ["compile_error", "proved"])
    st = runner.run_rounds(f.run())
    assert st["final"]["outcome"] == "proved" and st["try"] == 2
    assert st["rounds"][0]["unscored"] == "infra" and st["rounds"][0]["retried"]
    assert f.prepared == 2
    tried = f.raw / "infra-try1"
    assert (tried / "run.json").exists() and (f.raw / "trial.json").exists() and not (tried / "trial.json").exists()


def test_infra_fix_round_retried_with_its_caps(fake: Callable[..., Fake]) -> None:
    infra2 = {**ROUND2, "round_steps": 1, "_events": INFRA_EVENTS}
    f = fake(
        [("start", {}), ("followup", infra2), ("retry", {**ROUND2, "retry_from": {"events_offset": 0}})],
        ["refused", "compile_error", "proved"],
    )
    st = runner.run_rounds(f.run())
    assert st["final"]["outcome"] == "proved" and st["final"]["rounds"] == 2
    assert [c[0] for c in f.calls] == ["start", "followup", "retry"]
    assert f.calls[2][1]["wall_min"] == 30


def test_resume_of_an_unfinished_round(fake: Callable[..., Fake]) -> None:
    f = fake([("resume", {})], ["proved"])
    (f.raw / "run.json").write_text(json.dumps({"partial": True, "session": "ses_1"}))
    st = runner.run_rounds(f.run())
    assert st["final"]["outcome"] == "proved" and f.prepared == 0


def test_preempt_wait_exhausted_gives_the_task_back(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {"preempt_wait_exhausted": True, "preempt_wait_s": 7200})], [])
    with pytest.raises(HW.Pause):
        runner.run_rounds(f.run())
    assert f.checked == 0
    assert json.loads((f.raw / "rounds.json").read_text())["paused"]


def test_check_of_a_preempted_round_is_a_pause(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    t = f.run()
    calls = runner.Calls(
        t=t, rp=runner.round_plan(t), host=runner.ResearchRoundHost(lf=t.lf, work=t.work, error_lines=40)
    )
    with pytest.raises(HW.Pause, match="waited 120 min"):
        calls.check({"preempt_wait_exhausted": True, "preempt_wait_s": 7200}, 1)
    assert f.checked == 0


def test_env_stop(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    f.prepare_raises = prepare.EnvStop("the target statement or its definitions do not compile here: x")
    st = runner.run_rounds(f.run())
    assert f.env_stopped == ["the target statement or its definitions do not compile here: x"]
    assert st["final"]["unscored"] == "check_error_env" and f.calls == []


def test_check_error_of_a_hole_task_is_not_scored(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {})], ["check_error"])
    st = runner.run_rounds(f.run())
    assert st["final"]["outcome"] == "check_error" and st["final"]["scored"] is False
    assert st["final"]["unscored"] == "check_error"
    assert json.loads((f.raw / "rounds.json").read_text())["final"]["unscored"] == "check_error"
    assert any("not scored" in m for m in f.logs)


def test_finished_task_is_not_run_again(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    (f.raw / "rounds.json").write_text(json.dumps({"rounds": [], "final": {"outcome": "proved", "scored": True}}))
    assert runner.run_rounds(f.run())["final"]["outcome"] == "proved" and f.calls == []


def test_wrong_opencode_gives_back(fake: Callable[..., Fake], monkeypatch: pytest.MonkeyPatch) -> None:
    f = fake([("start", {})], [])
    monkeypatch.setattr(container.Sandbox, "opencode_version", opencode("2.0.28"))
    with pytest.raises(HW.GiveBack, match=r"opencode 2\.0\.28"):
        runner.run_rounds(f.run())
    assert f.prepared == 0


# ----------------------------------------------------------------------------- the round plan


def test_round_plan_without_reserve(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    rp = runner.round_plan(f.run())
    assert (rp.fix_rounds, rp.base, rp.infra_retry) == (2 + SC.fix_while_falling_extra, 2, True)


def test_round_plan_fits_the_reserve(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    rp = runner.round_plan(f.run(spec=spec(reserve_min=55)))
    assert (rp.fix_rounds, rp.base, rp.infra_retry, rp.fix_minutes) == (1, 1, False, 20)
    roomy = runner.round_plan(f.run(spec=spec(reserve_min=500)))
    assert (roomy.fix_rounds, roomy.base, roomy.infra_retry) == (4, 2, False)


def test_reserve_fitted_rounds_run_no_more(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {}), ("followup", ROUND2)], ["refused", "compile_error"])
    st = runner.run_rounds(f.run(spec=spec(reserve_min=55)))
    assert st["final"]["outcome"] == "compile_error" and st["final"]["rounds"] == 2
    assert f.ats == [(1, False), (2, True)]  # the reserve fits one fix round: the second round is the last
    assert json.loads((f.raw / "trial.json").read_text())["infra_retry"] is False


def test_infra_without_retry_under_a_reserve(fake: Callable[..., Fake]) -> None:
    f = fake([("start", {"steps": 2, "_events": INFRA_EVENTS})], ["compile_error"])
    st = runner.run_rounds(f.run(spec=spec(reserve_min=55)))
    assert st["final"]["outcome"] == "infra" and st["final"]["scored"] is False and f.prepared == 1


# ----------------------------------------------------------------------------- the session and the sandbox


def test_recipe(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    t = f.run()
    plan = runner.session_plan(t)
    r = runner.recipe(t, plan)
    assert r.image == "sandbox:test" and r.knowledge == runner.KNOWLEDGE and r.hold_preempted
    assert f"{container.HOME}/knowledge/bin" in r.path and str(f.tmp / "elan" / "bin") in r.path
    assert r.env["OPENCODE_EXPERIMENTAL_BASH_DEFAULT_TIMEOUT_MS"] == "900000"
    assert all(r.env[k] == v for k, v in loop.OPENCODE24_ENV.items())
    assert "prove2.me" in r.sinkhole and "github.com" in r.sinkhole
    assert "lake" in r.slot_commands
    # p2m-check's direct build: the sandbox gets the switch only on a host that has it on
    assert "P2M_CHECK_DIRECT" not in r.env
    on = f.run(check_direct=True)
    assert runner.recipe(on, runner.session_plan(on)).env["P2M_CHECK_DIRECT"] == "1"


def test_knowledge_mount() -> None:
    k = runner.KNOWLEDGE
    files = sorted(str(p.relative_to(k)) for p in k.rglob("*") if p.is_file())
    assert files == [
        "bin/p2m-build",
        "bin/p2m-check",
        "bin/p2m-imports.awk",
        "bin/p2m-safety.lean",
        "bin/p2m-scan.awk",
        "lib/lakelog.py",
        "lib/lean_text.py",
        "lib/p2m_direct.py",
        "playbooks/prove2me-proof.md",
    ]
    assert (k / "bin" / "p2m-check").stat().st_mode & stat.S_IXUSR
    assert (k / "playbooks" / f"{session.PLAYBOOK}.md").exists()


def test_seed_text(tmp_path: Path) -> None:
    assert runner.seed_text(leaf(seed_text="lemma x : True := trivial"), tmp_path) == "lemma x : True := trivial"
    assert runner.seed_text(leaf(), tmp_path) is None
    (tmp_path / "skeleton.json").write_text(json.dumps({"seeded": False}))
    assert runner.seed_text(leaf(), tmp_path) is None
    (tmp_path / "skeleton.json").write_text(json.dumps({"seeded": True}))
    assert runner.seed_text(leaf(), tmp_path) is None  # no form: no seed
    (tmp_path / "skeleton.json").write_text(json.dumps({"seeded": True, "form": "open"}))
    seeded = runner.seed_text(leaf(), tmp_path)
    assert seeded is not None and "sorry" in seeded


def test_session_plan_claim_exit(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    assert runner.session_plan(f.run()).false_exit is not None
    assert runner.session_plan(f.run(lf=leaf(v15_claim_exit=False))).false_exit is None


class FakeSandbox:
    """What loop.Session takes from a sandbox: the messages it was asked to send."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def command(self, message: str, session_id: str | None) -> list[str]:
        self.messages.append(message)
        return ["true"]

    def before(self) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...

    def export(self, session_id: str) -> str | None:
        return None


def _session_dirs(f: Fake) -> None:
    for d in ("tree", "home", "state"):
        (f.tmp / d).mkdir(exist_ok=True)
    (f.tmp / "tree" / "Solutions").mkdir(exist_ok=True)
    (f.tmp / "tree" / SOL).write_text(FORMAL)


def test_live_prompts_follow_the_task_session(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    t = f.run()
    s = runner.loop_session(t, runner.session_plan(t), FakeSandbox(), 60)
    lp = s.prompts
    ts = s.task
    assert lp.first_edit == ts.plan.first_edit.text and lp.resume == ts.plan.resume.text
    assert lp.loop == SC.texts.text("loop")
    assert lp.resume_after(True) == lp.resume.replace(prompts.MACHINE_STOP, prompts.GATEWAY_ERROR)
    ts.prompts.first_edit = Message(kind="drop-switch", template="t", text="changed")
    ts.prompts.loop = "again {signature} {count}"
    assert lp.first_edit == "changed" and lp.loop == "again {signature} {count}"
    assert lp.step_continue == loop.Prompts().step_continue


def test_harness_sends_the_swapped_first_edit(fake: Callable[..., Fake]) -> None:
    """The real harness loop: a watch that swaps the first-edit text in a segment changes the message the harness
    sends with the next segment."""
    f = fake([], [])
    _session_dirs(f)
    t = f.run()
    sb = FakeSandbox()
    s = runner.loop_session(t, runner.session_plan(t), sb, 60)
    s.context = lambda base_url, key_file, model: (131072, "test")  # the endpoint's context window, not asked
    calls: list[Json] = []

    def inner(cmd: list[str], raw: Path, left: float, /, **kw: Any) -> Json:
        calls.append(kw)
        with (raw / "events.jsonl").open("a") as fh:
            fh.write('{"type":"step_start","timestamp":1000,"sessionID":"ses_abc"}\n')
            fh.write('{"type":"step_finish","timestamp":2000,"sessionID":"ses_abc"}\n')
        seg: Json = {"exit": 0, "timed_out": False, "suspend_interrupted": False, "active_s": 1, "wall_s": 1}
        if len(calls) == 1:  # a watch fired and swapped the text
            s.task.prompts.first_edit = Message(kind="progress-nudge", template="t", text="the swapped nudge")
            seg["first_edit_nudge"] = True
        return seg

    s.segment = s.task.segment(inner)
    rm = RUN_SESSION(s, "http://endpoint.invalid/v1", None, "m", 30, 50)
    assert sb.messages == [t.prompt(50, 30), "the swapped nudge"]
    assert isinstance(calls[0]["nudge"], watches.Gate) and rm["first_edit_nudge"]["fired"]


def test_segment_defaults_to_the_harness_run_segment(
    fake: Callable[..., Fake], monkeypatch: pytest.MonkeyPatch
) -> None:
    f = fake([], [])
    t = f.run()
    seen: list[Json] = []

    def run_segment(cmd: list[str], raw: Path, left: float, **kw: Any) -> Json:
        seen.append(kw)
        return {"exit": 0}

    monkeypatch.setattr(loop, "run_segment", run_segment)
    s = runner.loop_session(t, runner.session_plan(t), FakeSandbox(), 60)
    assert s.segment is not None
    assert s.segment(["x"], t.raw, 10.0) == {"exit": 0}
    assert seen[0]["timing"] is s.timing and seen[0]["log"] == s.say


def test_first_edit_watcher_is_the_task_sessions(fake: Callable[..., Fake]) -> None:
    f = fake([], [], role="outline")
    t = f.run()
    s = runner.loop_session(t, runner.session_plan(t), FakeSandbox(), 60)
    w = s.first_edit_watcher(t.raw / "events.jsonl", 8)
    assert isinstance(w, watches.OutlineWatch)
    f2 = replace(t, role="hole", lf=leaf())
    s2 = runner.loop_session(f2, runner.session_plan(f2), FakeSandbox(), 60)
    assert isinstance(s2.first_edit_watcher(t.raw / "events.jsonl", 8), watches.DropWatch)
    s.say("hello")
    assert f.logs[-1] == "[p2m-h1] hello"


# ----------------------------------------------------------------------------- the adapters


def test_files_host(tmp_path: Path) -> None:
    tree, home, state = tmp_path / "tree", tmp_path / "home", tmp_path / "state"
    for d in (tree, home, state):
        d.mkdir()
    (tree / "a.lean").write_text("abc")
    h = runner.FilesHost(tree=tree, home=home, state=state, clock=lambda: 5.0)
    assert h.read("tree", "a.lean") == "abc" and h.read("tree", "a.lean", limit=10) == "abc"
    assert h.read("tree", "a.lean", limit=1) is None and h.read("home", "missing") is None
    (tree / "link").symlink_to(tree / "a.lean")
    assert h.read("tree", "link") is None and not h.exists("tree", "link")
    h.write("home", "NOTES.md", "notes")
    assert h.exists("home", "NOTES.md") and (home / "NOTES.md").read_text() == "notes"
    assert h.changed(["a.lean"])  # no base snapshot: never nudge on a doubt
    loop.snapshot_base(tree, state)
    assert not h.changed(["a.lean"])
    (tree / "a.lean").write_text("abcd")
    assert h.changed(["a.lean"])
    assert h.is_edit("sed -i s/a/b/ x.lean") and not h.is_edit("ls")
    assert h.model_time_s(tmp_path / "none.jsonl", 0, 1.0) == 0.0 and h.now() == 5.0


def test_check_rules() -> None:
    rules = runner.CheckRules(limits=SC.outline)
    assert not rules.over_size(SOL_SORRY)
    assert rules.over_size("\n".join(["-- x"] * (SC.outline.max_lines + 1)))
    assert rules.sorry_in_data("def f : Nat := sorry\n") and not rules.sorry_in_data(SOL_SORRY)


def test_behaviour(tmp_path: Path) -> None:
    ev = [
        {"type": "step_start", "timestamp": 1},
        {"type": "tool_use", "part": {"tool": "bash", "state": {"input": {"command": "p2m-check"}}}},
        {"type": "tool_use", "part": {"tool": "bash", "state": {"input": {"command": "echo p2m-checker"}}}},
        {"type": "step_finish", "timestamp": 2},
    ]
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ev) + '{"tool_use" p2m-check\n')
    rows = [{"round": 1, "build_s": 3.0}, {"round": 1, "build_s": 0}, {"round": 2, "build_s": 5.0}]
    (tmp_path / "steps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n")
    b = runner.behaviour(tmp_path, 0, 1)
    assert b["lean_runs"] == 1 and b["checks"] == 1 and b["tool_calls"] == 2
    empty = runner.behaviour(tmp_path / "none", 0, 1)
    assert empty["lean_runs"] == 0 and empty["checks"] == 0


def test_round_host(tmp_path: Path) -> None:
    lf = leaf(fp={"imports": [{"module": "Theorems.T_x"}]})
    h = runner.ResearchRoundHost(lf=lf, work=tmp_path, error_lines=2, clock=lambda: 7.0)
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "events.jsonl").write_text(
        json.dumps({"type": "error", "error": runner.PII_REFUSAL}) + "\n" + '{"type":"step_finish","timestamp":1}\n'
    )
    c = h.classify(raw, {"events_start": 0, "steps": 3}, "compile_error")
    assert c == {"unscored": runner.PII_REFUSED, "gateway_errors": 0, "pii_refusals": 1, "round_steps": 3}
    assert h.classify(raw, {"events_start": 0, "steps": 3}, "disproved")["unscored"] is None
    assert h.scan_lines(SOL_SORRY) == {"sorry": [2]}
    ws = tmp_path / "checks" / "h1_neg" / "ws"
    log = f"$ lake build\n{ws}/Solutions/Neg_x.lean:1:0: error: bad\nline 2\nline 3\n"
    assert h.lean_errors(log, True) == ["Solutions/Neg_x.lean:1:0: error: bad", "line 2"]
    assert h.error_count("Solutions/Sol_x.lean:1:0: error: bad\n") >= 0
    assert h.error_count("") == 0
    assert not h.env_check_error({"outcome": "refused"}) and h.now() == 7.0
    assert h.behaviour(raw, {}, 1)["tool_calls"] == 0


def test_task_facts(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    facts = runner.task_facts(
        f.run(lf=leaf(fp={"imports": [{"module": "Theorems.T_x"}]}, v13_repair={"from_task": "x"}))
    )
    assert facts.offered_imports and facts.repair and facts.slug == SLUG and facts.role == "hole"
    plain = runner.task_facts(f.run())
    assert not plain.offered_imports and not plain.repair


def test_feedback_none_for_an_outcome_with_no_fix(fake: Callable[..., Fake]) -> None:
    f = fake([], [])
    t = f.run()
    calls = runner.Calls(
        t=t, rp=runner.round_plan(t), host=runner.ResearchRoundHost(lf=t.lf, work=t.work, error_lines=40)
    )
    assert calls.feedback({"outcome": "proved"}, 1, 5) is None
    calls.room()
    no_room = runner.Calls(t=replace(t, room=None), rp=calls.rp, host=calls.host)
    no_room.room()
    assert f.rooms == 1


def test_gateway_wait_and_probe(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    answers = iter([False, False, True])
    slept: list[float] = []
    assert runner.wait_for_gateway(lambda: next(answers), poll_s=1, sleep=slept.append)
    assert slept == [1, 1] and "does not answer" in capsys.readouterr().out
    seen: list[tuple[Any, ...]] = []

    def probe(base_url: str, key_file: str | None, model: str, timeout: float = 60) -> bool:
        seen.append((base_url, key_file, model, timeout))
        return True

    monkeypatch.setattr(HR, "gateway_probe", probe)
    assert runner.gateway_probe("http://x/v1", Path("/k"), "m")
    assert seen == [("http://x/v1", "/k", "m", runner.PROBE_TIMEOUT_S)]


def test_rounds_record_keys(fake: Callable[..., Fake]) -> None:
    """The record keeps the research runtime's fields: the verdict's, the round engine's identity, our measures."""
    f = fake([("start", {})], ["proved"])
    rec = runner.run_rounds(f.run())["rounds"][0]
    for k in ("outcome", "detail", "unscored", "steps", "behaviour", "progress", "errors", "preempted", "try"):
        assert k in rec, k
    assert rounds.FIXABLE  # the package's fixable outcomes drive the engine's feedback
