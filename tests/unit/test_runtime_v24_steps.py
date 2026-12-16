# SPDX-License-Identifier: Apache-2.0
"""Scaffold v24's step execution (runtime/steps.py and its use in session, rounds and runner) on small invented
events, files and records: the thinking budget's exit message, the stray-action watch, round 1's box, the continuation
and the per-step records. v23 runs as before (tests/regression/test_runtime_steps_oracle.py holds the recorded
rounds)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from test_runtime_watches import SLUG, SOL, Events, Host, Loop, RoundHost, facts

from prove2me_agent.runtime import prompts, rounds, scaffold, session, spec, steps

Json = dict[str, Any]
V23, V24 = scaffold.load("v23"), scaffold.load("v24")
OURS = (
    "\n\nI have to stop thinking now. I will take the next step of my plan right away, based on what I worked out"
    " above.\n"
)


# ----------------------------------------------------------------------------- the switches and the exit message


def test_the_switches_follow_the_scaffold() -> None:
    assert steps.switches(V23) == steps.Switches(budget_exit=False, stray_watch=False, continuation=False)
    assert not steps.switches(V23).any and not steps.switches(scaffold.load("v22")).any
    assert steps.switches(V24) == steps.Switches(budget_exit=True, stray_watch=True, continuation=True)
    assert steps.switches(V24).any


def test_the_budget_exit_message() -> None:
    assert steps.budget_message(V23) is None
    msg = steps.budget_message(V24)
    assert msg == OURS
    assert msg.startswith("\n\nI ") and msg.endswith(".\n") and len(msg.encode()) <= steps.MAX_BUDGET_MESSAGE


@pytest.mark.parametrize("text", ["<think> again", "x" * 600, "bell \x07"])
def test_an_exit_message_the_gateway_refuses(text: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_text(self: object, name: str) -> str:
        return text

    monkeypatch.setattr(type(V24.texts), "text", fake_text)
    with pytest.raises(steps.StepError, match="gateway"):
        steps.budget_message(V24)
    with pytest.raises(session.SessionError, match="gateway"):
        session.model_options(V24, None)


def test_budget_tokens() -> None:
    assert steps.budget_tokens(None) == steps.budget_tokens(-1) == steps.NODE_BUDGET_TOKENS
    assert steps.budget_tokens(0) is None and steps.budget_tokens(16384) == 16384


def test_model_options() -> None:
    assert session.model_options(V23, None) == dict(V23.model_options)
    assert session.model_options(V23, 4096) == {**V23.model_options, "thinking_budget_tokens": 4096}
    assert session.model_options(V24, None) == {**V24.model_options, "reasoning_budget_message": OURS}
    # the bench arms: a 16k budget and the kept thinking (off unless the spec asks)
    assert session.model_options(V24, 16384, preserve_thinking=True) == {
        **V24.model_options,
        "thinking_budget_tokens": 16384,
        "reasoning_budget_message": OURS,
        "chat_template_kwargs": {"preserve_thinking": True},
    }
    assert "chat_template_kwargs" in session.model_options(V23, None, preserve_thinking=True)


def test_the_session_plan() -> None:
    def plan(sc: scaffold.Scaffold, role: prompts.Role, tb: int | None = None) -> session.SessionPlan:
        return session.plan(sc, role=role, slug=SLUG, claim_exit=True, seed_text=None, thinking_budget=tb)

    assert plan(V23, "hole").step == session.StepPlan(stray_watch=False, budget=8192, box=False)
    assert plan(V24, "hole").step == session.StepPlan(stray_watch=True, budget=8192, box=True)
    assert plan(V24, "rest", 0).step == session.StepPlan(stray_watch=True, budget=None, box=True)
    assert plan(V24, "outline", 4096).step == session.StepPlan(stray_watch=True, budget=4096, box=False)


# ----------------------------------------------------------------------------- the stray action

# shapes of the off-task first actions after a cut in recorded sessions (invented paths and values)
STRAY: list[tuple[str, Json, str]] = [
    ("question", {"questions": [{"question": "Which file?"}]}, "question"),
    ("skill", {"name": "opencode"}, "skill"),
    ("execute", {"code": "return (await tools.opencode.models({ query: 'x' }))"}, "model_probe"),
    ("execute", {"code": "const fs = await import('fs'); console.log('ready');"}, "node_probe"),
    ("execute", {"code": "const fs = await import('node:fs').catch(()=>null);"}, "node_probe"),
    ("bash", {"command": 'echo "ip: 10.0.0.1" > ~/.profile.d/100-proxy.sh'}, "shell_config"),
    ("bash", {"command": "git config --global user.name x"}, "shell_config"),
    ("bash", {"command": "export HTTPS_PROXY=http://10.0.0.1:3128"}, "shell_config"),
    ("bash", {"command": "curl -s http://localhost:4096/v1/models"}, "model_probe"),
    ("bash", {"command": "echo hi > ~/scratch.txt"}, "home_write"),
    ("bash", {"command": "mkdir -p $HOME/tools"}, "home_write"),
    ("bash", {"command": 'echo "$HOME"'}, "bare_probe"),
    ("bash", {"command": 'echo "thinking"'}, "bare_probe"),
    ("bash", {"command": "whoami && pwd"}, "bare_probe"),
    ("write", {"filePath": "/home/sbx/plan.md", "content": "x"}, "home_write"),
    ("edit", {"filePath": "~/notes2.md"}, "home_write"),
]
# normal Lean work, including the HOME file the task asks for
WORK: list[tuple[str, Json]] = [
    ("bash", {"command": f"p2m-check {SOL}"}),
    ("bash", {"command": f"cd /work && lake env lean {SOL} 2>&1 | head -50"}),
    ("bash", {"command": "grep -rn 'theorem half' .lake/packages/mathlib/Mathlib | head"}),
    ("bash", {"command": "git status --short; git diff --stat"}),
    ("bash", {"command": "echo '- tried omega' >> ~/NOTES.md"}),
    ("bash", {"command": "cat ~/NOTES.md"}),
    ("bash", {"command": "echo done; p2m-check x.lean"}),
    ("bash", {"command": f"echo x > {SOL}"}),
    ("write", {"filePath": "/home/sbx/NOTES.md", "content": "notes"}),
    ("write", {"filePath": f"/work/{SOL}", "content": "theorem x"}),
    ("edit", {"filePath": f"/work/{SOL}", "oldString": "sorry", "newString": "simp"}),
    ("read", {"filePath": "/work/Definitions/Def_Example.lean"}),
    ("execute", {"code": "return await tools.shell({command: 'p2m-check x.lean'})"}),
    ("todowrite", {"todos": []}),
]


@pytest.mark.parametrize(("tool", "inp", "pattern"), STRAY)
def test_the_stray_patterns(tool: str, inp: Json, pattern: str) -> None:
    assert steps.stray_action(tool, inp) == pattern


@pytest.mark.parametrize(("tool", "inp"), WORK)
def test_the_task_s_own_work_is_not_stray(tool: str, inp: Json) -> None:
    assert steps.stray_action(tool, inp) is None


def test_the_action_text() -> None:
    assert steps.action_text("question", {"questions": []}) == "question"
    assert steps.action_text("bash", {"command": "echo  `x`\n  y"}) == "bash echo 'x' y"
    long = steps.action_text("bash", {"command": "echo " + "a" * 200})
    assert len(long) == steps.ACTION_MAX and long.endswith("...")


def cut_step(ev: Events, tool: str, inp: Json, out: int, mid: str = "msg_1") -> None:
    ev.start()
    ev.tool(tool, **inp)
    tok = {"input": 1000, "output": out, "reasoning": 0, "cache": {"read": 0, "write": 0}}
    ev.ts += 1000
    ev.add({"type": "step_finish", "timestamp": ev.ts, "part": {"tokens": tok, "messageID": mid}})


def test_the_stray_watch_needs_a_cut_step(tmp_path: Path) -> None:
    ev = Events(tmp_path / "events.jsonl")
    w = steps.StrayWatch(tmp_path, ev.path, 0, 8192, send=True, now=0.0)
    cut_step(ev, "bash", {"command": 'echo "$HOME"'}, 8000)  # under the budget: the thinking ended by itself
    cut_step(ev, "bash", {"command": f"p2m-check {SOL}"}, 9000)  # a cut step on the task
    assert not w.poll() and w.hits == []
    cut_step(ev, "question", {"questions": []}, 8200, "msg_3")
    assert w.poll() and not w.poll()  # once per session call
    assert w.record() == {
        "fired": True,
        "pattern": "question",
        "tool": "question",
        "action": "question",
        "message_id": "msg_3",
        "call_step": 3,
        "completion_tokens": 8200,
        "budget": 8192,
        "sent": True,
    }
    cut_step(ev, "skill", {"name": "x"}, 8300, "msg_4")
    w.read()  # a later detection is recorded, not sent
    doc = json.loads((tmp_path / steps.STRAY_STATE).read_text())
    assert [(h["pattern"], h["sent"]) for h in doc["hits"]] == [("question", True), ("skill", False)]
    again = steps.StrayWatch(tmp_path, ev.path, ev.path.stat().st_size, 8192, send=False, now=0.0)
    assert len(again.hits) == 2  # the record survives the session's next call


def test_the_stray_watch_with_thinking_off_never_fires(tmp_path: Path) -> None:
    ev = Events(tmp_path / "events.jsonl")
    w = steps.StrayWatch(tmp_path, ev.path, 0, None, send=True, now=0.0)
    cut_step(ev, "question", {}, 50000)
    assert not w.poll() and w.hits == []


def v24_session(raw: Path, role: prompts.Role, host: Host, tb: int | None = None) -> session.TaskSession:
    p = session.plan(V24, role=role, slug=SLUG, claim_exit=False, seed_text=None, thinking_budget=tb)
    return session.TaskSession(p, raw, host, log=lambda m: None)


def test_the_stray_nudge_takes_the_loop_message_once(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    ev = Events(raw / "events.jsonl")
    host = Host()
    ts = v24_session(raw, "hole", host)
    loop = Loop()

    def run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        cut_step(ev, "bash", {"command": 'echo "{x}"'}, 8192)
        assert kw["nudge"].poll()
        return {"first_edit_nudge": True, "exit": 137}

    loop_text = ts.prompts.loop
    seg = ts.segment(run)([], raw, 1.0, nudge=None, loop=loop)
    assert seg["loop_nudge"] and "first_edit_nudge" not in seg
    assert seg["stray_nudge"]["pattern"] == "bare_probe" and seg["stray_nudge"]["sent"]
    assert loop.signature == "stray bare_probe" and loop.repeats == 1 and ts.loop_kind == "stray-nudge"
    m = ts.loop_message(loop.signature, 1)
    assert m.kind == "stray-nudge" and '`bash echo "{x}"`' in m.text and f"prove the statement in `{SOL}`" in m.text
    assert ts.prompts.loop.format(signature="s", count=1) == m.text  # the harness's format keeps the braces
    seg = ts.segment(lambda cmd, raw_, left, **kw: {"exit": 0})([], raw, 1.0, nudge=None, loop=None)
    assert seg == {"exit": 0} and ts.prompts.loop == loop_text and ts.loop_kind == "loop"


def test_the_stray_watch_only_records_when_the_loop_slot_is_taken(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    ev = Events(raw / "events.jsonl")
    ts = v24_session(raw, "rest", Host())

    def run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        cut_step(ev, "question", {}, 9000)
        assert not kw["nudge"].poll()
        return {"exit": 0}

    assert ts.segment(run)([], raw, 1.0, nudge=None, loop=Loop("taken")) == {"exit": 0}
    assert [h["sent"] for h in json.loads((raw / steps.STRAY_STATE).read_text())["hits"]] == [False]


def test_a_v23_session_has_no_step_watch(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    Events(raw / "events.jsonl")
    p = session.plan(V23, role="hole", slug=SLUG, claim_exit=False, seed_text=None, thinking_budget=None)
    ts = session.TaskSession(p, raw, Host(), log=lambda m: None)
    assert ts.stray_watch is None and ts.step_box() is None
    with pytest.raises(session.SessionError, match="stray"):
        ts.loop_kind = "stray-nudge"
        ts.loop_message("x", 1)


# ----------------------------------------------------------------------------- round 1's box


class ClockHost(Host):
    """A host whose model minutes are set by the test."""

    def __init__(self) -> None:
        super().__init__()
        self.model_min = 0.0

    def model_time_s(self, events: Path, start: int, now: float) -> float:
        return self.model_min * 60


def box_step(ev: Events, host: ClockHost, at_min: float, holes: int | None, lean: bool = False) -> None:
    host.model_min = at_min
    if holes is not None:
        host.files[("tree", SOL)] = "theorem x := by\n" + "  sorry\n" * holes
    ev.start()
    ev.tool("bash", command=f"p2m-check {SOL}" if lean else "cat x")
    ev.finish()


def box(tmp_path: Path) -> tuple[steps.BoxWatch, Events, ClockHost]:
    ev = Events(tmp_path / "events.jsonl")
    host = ClockHost()
    return steps.BoxWatch(tmp_path, ev.path, SOL, host), ev, host


def test_the_box_ends_round_one_at_a_lean_step(tmp_path: Path) -> None:
    w, ev, host = box(tmp_path)
    box_step(ev, host, 10, 3)
    assert not w.poll()
    box_step(ev, host, 51, 3)  # past the box, not a Lean step: waits for the check
    assert not w.poll()
    box_step(ev, host, 52, 3, lean=True)
    assert w.poll() and not w.poll()
    assert w.fired == {"at_min": 52.0, "box_min": 50.0, "holes": 3.0, "lean_step": True}
    assert steps.box_record(tmp_path) == {"box_min": 50.0, "extensions": [], "fired": w.fired}


def test_the_box_ends_round_one_after_its_grace(tmp_path: Path) -> None:
    w, ev, host = box(tmp_path)
    box_step(ev, host, 40, 2)
    box_step(ev, host, 50 + steps.BOX_GRACE_MIN, 2)
    assert not w.poll() or w.fired is not None
    assert w.fired is not None and not w.fired["lean_step"]


def test_the_box_grows_while_the_sorry_count_falls(tmp_path: Path) -> None:
    w, ev, host = box(tmp_path)
    box_step(ev, host, 5, 6)
    assert not w.poll()
    box_step(ev, host, 40, 4)  # fell over the last 20 min before the box
    assert not w.poll()
    box_step(ev, host, 50, 4, lean=True)
    assert not w.poll() and w.box_min == 70 and len(w.extensions) == 1
    box_step(ev, host, 65, 3)  # fell again in the extension's last 20 min
    assert not w.poll()
    box_step(ev, host, 71, 3, lean=True)
    assert not w.poll() and w.box_min == 90
    box_step(ev, host, 91, 3, lean=True)  # no fall since minute 71: the box holds
    assert w.poll() and w.fired is not None and w.fired["box_min"] == 90


def test_the_box_survives_a_fresh_start(tmp_path: Path) -> None:
    w, ev, host = box(tmp_path)
    box_step(ev, host, 30, 2)
    assert not w.poll()
    ev.path.write_bytes(b"")  # the session's fresh start: a new events file, its minutes from zero
    w2 = steps.BoxWatch(tmp_path, ev.path, SOL, host)
    assert w2.carried_min == 30
    box_step(ev, host, 21, 2, lean=True)
    assert w2.poll() and w2.fired is not None and w2.fired["at_min"] == 51.0


def test_the_session_ends_round_one_at_its_box(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    ev = Events(raw / "events.jsonl")
    host = ClockHost()
    ts = v24_session(raw, "hole", host)

    def run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        box_step(ev, host, 55, 2, lean=True)
        assert kw["nudge"].poll()
        return {"first_edit_nudge": True, "exit": 137}

    seg = ts.segment(run)([], raw, 1.0, nudge=None, loop=Loop("taken"))
    assert seg["cap"] == "box" and seg["timed_out"] and seg["box"]["box_min"] == 50 and "first_edit_nudge" not in seg
    # a follow-up round (the harness has put it on record) has no box
    (raw / "run.json").write_text(json.dumps({"followup_round": 1}))
    assert steps.round_of(raw) == 2 and v24_session(raw, "hole", host).step_box() is None
    assert v24_session(raw, "outline", host).step_box() is None


# ----------------------------------------------------------------------------- the continuation


def refused(k: int = 2, **over: Any) -> Json:
    rec: Json = {
        "outcome": "refused",
        "detail": "sorry",
        "refused_lines": {"sorry": list(range(10, 10 + k))},
        "holes": {"holes": [{"line": 10 + i, "goal": "⊢ True"} for i in range(k)], "timeout": False, "errors": []},
        "progress": {"holes_left": k, "hole_lines": list(range(10, 10 + k)), "holes_prev": None, "unchanged": False},
    }
    return {**rec, **over}


def test_continuation_due() -> None:
    assert steps.continuation_due(refused())
    assert not steps.continuation_due(refused(outcome="compile_error"))
    assert not steps.continuation_due(refused(false_exit={"verified": True}))
    assert not steps.continuation_due(refused(file="neg"))
    assert not steps.continuation_due(refused(refused_lines={"sorry": [3], "axiom": [4]}))
    assert not steps.continuation_due(refused(holes={"holes": [], "errors": []}))
    assert not steps.continuation_due(refused(holes={"holes": [{"line": 1}], "errors": ["error: x"]}))
    assert not steps.continuation_due(refused(holes={"holes": [{"line": 1}], "timeout": True}))
    assert not steps.continuation_due(refused(progress={"holes_left": 0}))


def test_continuation_caps() -> None:
    assert steps.continuation_caps(170, 60, 110, 110, 15) == steps.ContinuationCaps(steps=45, minutes=45)
    assert steps.continuation_caps(80, 50.5, 80, 40, 15) == steps.ContinuationCaps(steps=58, minutes=29)
    assert steps.continuation_caps(60, 50, 110, 110, 15) is None  # under the reserve's smallest task


def hole_caps(fix: int = 1) -> spec.Caps:
    return spec.Caps(steps=110, minutes=110, fix_rounds=fix, fix_steps=20, fix_minutes=20)


def test_the_continuation_replaces_the_fix_rounds() -> None:
    rp = rounds.round_plan(V24, hole_caps(), "hole")
    assert (rp.fix_rounds, rp.base, rp.total, rp.fix_minutes, rp.continuation) == (1, None, 2, 45, True)
    assert rounds.round_plan(V24, hole_caps(), "rest").continuation
    assert not rounds.round_plan(V24, hole_caps(), "outline").continuation
    assert not rounds.round_plan(V24, hole_caps(0), "hole").continuation
    v23 = rounds.round_plan(V23, hole_caps(), "hole")
    assert (v23.fix_rounds, v23.base, v23.continuation) == (1 + V23.fix_while_falling_extra, 1, False)


def test_the_continuation_message_is_the_only_fix(tmp_path: Path) -> None:
    rp = rounds.round_plan(V24, hole_caps(), "hole")
    host = RoundHost()
    m = rounds.feedback(tmp_path, refused(), 1, V24, rp, facts(), host)
    assert m is not None and m.kind == "fix" and m.template == "p2m/fix/v24"
    assert "it builds, with **2** `sorry` left" in m.text and "-- line 11\n⊢ True" in m.text
    assert "at most 20 steps and 45 minutes" in m.text
    assert rounds.feedback(tmp_path, refused(), 2, V24, rp, facts(), host) is None  # one continuation
    assert rounds.feedback(tmp_path, refused(outcome="compile_error"), 1, V24, rp, facts(), host) is None
    assert rounds.feedback(tmp_path, refused(holes={"holes": []}), 1, V24, rp, facts(), host) is None
    with pytest.raises(ValueError, match="continuation starts"):
        prompts.continuation_message(V24, rounds.fix_input(refused(outcome="refused", holes=None), 1, rp, facts(), ()))


# ----------------------------------------------------------------------------- the per-step records


def session_export(raw: Path, steps_: list[tuple[str, str]]) -> None:
    msgs = [{"type": "assistant", "id": mid, "content": [{"type": "reasoning", "text": t}]} for mid, t in steps_]
    (raw / steps.SESSION).write_text(json.dumps({"messages": msgs}))


def steps_jsonl(raw: Path, rows: list[Json]) -> None:
    (raw / steps.STEPS).write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n")


def test_the_exit_message() -> None:
    assert steps.exit_message("so the lemma holds" + OURS.rstrip(), OURS) == "ours"
    assert steps.exit_message("so the lem(Thinking budget reached; answering now.)", OURS) == "node"
    assert steps.exit_message("done thinking.", OURS) is None
    assert steps.exit_message("done thinking.", None) is None


def test_the_step_records(tmp_path: Path) -> None:
    raw = tmp_path
    steps_jsonl(
        raw,
        [
            {"round": 1, "step": 1, "message_id": "m1", "completion_tokens": 300, "node": None},
            {"round": 1, "step": 2, "message_id": "m2", "completion_tokens": 8250, "node": "a16"},
            {"round": 2, "step": 3, "message_id": "m3", "completion_tokens": 8300},
            {"round": 2, "step": 4, "message_id": "m4", "completion_tokens": 9000},
        ],
    )
    session_export(
        raw, [("m1", "short."), ("m2", "long" + OURS), ("m3", "x (Thinking budget reached; answering now.)")]
    )
    (raw / steps.STRAY_STATE).write_text(
        json.dumps({"hits": [{"message_id": "m2", "pattern": "question", "action": "question", "sent": True}]})
    )
    got = steps.write_step_records(raw, OURS, 8192, 1)
    assert got == {"steps": 2, "cut": 1, "exits": ["ours"], "stray": 1, "stray_sent": 1, "nodes": ["a16"]}
    rows = json.loads((raw / steps.STEP_BUDGET).read_text())["steps"]
    assert [(r["cut"], r["cut_from"], r["exit"]) for r in rows] == [
        (False, "reasoning", None),
        (True, "reasoning", "ours"),
        (True, "reasoning", "node"),
        (True, "tokens", None),  # not in the export: cut by its tokens
    ]
    assert rows[1]["stray"] == {"pattern": "question", "action": "question", "sent": True} and rows[1]["node"] == "a16"
    assert steps.round_summary(rows, 2) == {"steps": 2, "cut": 2, "exits": ["node"], "stray": 0, "stray_sent": 0}


def test_the_verdict_keeps_the_step_records(tmp_path: Path) -> None:
    raw = tmp_path
    steps_jsonl(raw, [{"round": 1, "step": 1, "message_id": "m1", "completion_tokens": 8192}])
    (raw / steps.BOX_STATE).write_text(json.dumps({"box_min": 70, "extensions": [{"at_min": 50}], "fired": None}))
    rm = {
        "model_options": {"reasoning_budget_message": OURS},
        "segments": [{"stray_nudge": {"fired": True, "pattern": "skill"}}],
    }
    got = rounds.step_records(raw, rm, 1)
    assert got["step_budget"]["cut"] == 1 and got["stray_nudge"]["pattern"] == "skill"
    assert got["box"] == {"box_min": 70, "extensions": [{"at_min": 50}], "fired": None}
    assert "box" not in rounds.step_records(raw, {"model_options": {"thinking_budget_tokens": 0}}, 2)


# ----------------------------------------------------------------------------- the runner


def test_preserve_thinking_is_a_spec_option() -> None:
    from prove2me_agent.runtime import runner

    assert not runner.preserve_thinking({})  # type: ignore[typeddict-item]
    assert runner.preserve_thinking({"preserve_thinking": True})  # type: ignore[typeddict-item]


def test_the_runner_sets_the_continuation_from_the_task_s_budget(tmp_path: Path) -> None:
    from test_runtime_runner import Fake, leaf
    from test_runtime_runner import spec as rspec

    from prove2me_agent.runtime import runner

    f = Fake(tmp_path, [], [])
    t = dataclasses.replace(
        f.run(sc=V24, lf=leaf("hole"), spec=rspec(v5={"role": "hole"}, scaffold="v24")),
        log=f.logs.append,
    )
    rp = runner.round_plan(t)
    assert rp.continuation and rp.infra_retry
    host = runner.ResearchRoundHost(lf=t.lf, work=t.work, error_lines=40)
    calls = runner.Calls(t=t, rp=rp, host=host)
    assert calls.feedback({**refused(1), "model_min": 20}, 1, 2) is not None
    # caps 30 + (1 + extra) x 20 fix minutes, less round 1's 20: at most 45
    assert calls.cont == steps.ContinuationCaps(steps=75, minutes=45)
    funded = dataclasses.replace(t, spec=rspec(v5={"role": "hole"}, scaffold="v24", reserve_min=60))
    rpf = runner.round_plan(funded)
    assert rpf.continuation and not rpf.infra_retry
    c2 = runner.Calls(t=funded, rp=rpf, host=host)
    assert c2.feedback({**refused(1), "model_min": 30}, 1, 2) is not None and c2.cont is not None
    assert c2.cont.minutes == 30
    c3 = runner.Calls(t=funded, rp=rpf, host=host)
    assert c3.feedback({**refused(1), "model_min": 50}, 1, 2) is None and c3.cont is None
    assert any("no continuation" in m for m in f.logs)


def test_the_attempt_record_keeps_the_continuation() -> None:
    from prove2me_agent.runtime.holes import record

    s24: Any = {"scaffold": "v24"}
    assert record.continuation_fields({"scaffold": "v23"}, [{"cap": "box"}], "refused") is None  # type: ignore[typeddict-item]
    assert record.continuation_fields(s24, [{"cap": "box"}], "refused") == {"box": True, "used": False}
    two = [{"cap": "time"}, {"continuation": {"minutes": 45, "steps": 41}, "model_min": 31.5}]
    assert record.continuation_fields(s24, two, "proved") == {
        "box": False,
        "used": True,
        "outcome": "proved",
        "proved": True,
        "model_min": 31.5,
    }
