# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the runtime's session, watches and rounds on small invented events, files and run records (no model,
no harness: a fake host stands for the model's files and the harness's helpers)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.runtime import prompts, rounds, scaffold, session, spec, watches
from prove2me_agent.runtime.watches import Root

SLUG = "Example_lemma"
SOL = prompts.solution_path(SLUG)
NEG = prompts.disproof_path(SLUG)
Json = dict[str, Any]


def sc() -> scaffold.Scaffold:
    return scaffold.load("v22")


# ----------------------------------------------------------------------------- fakes


class Host:
    """The model's tree and HOME as dicts; a target is changed when it differs from `base`."""

    def __init__(self) -> None:
        self.files: dict[tuple[str, str], str] = {}
        self.base: dict[str, str] = {}
        self.edit_words = (">", "sed -i", "tee ")
        self.model_s = 0.0
        self.clock = 1_000_000.0
        self.fail_exists = False
        self.fail_write = False

    def read(self, root: Root, rel: str, limit: int | None = None) -> str | None:
        return self.files.get((root, rel))

    def exists(self, root: Root, rel: str) -> bool:
        if self.fail_exists:
            raise OSError("no")
        return (root, rel) in self.files

    def write(self, root: Root, rel: str, text: str) -> None:
        if self.fail_write:
            raise OSError("read-only")
        self.files[(root, rel)] = text

    def changed(self, targets: Sequence[str]) -> bool:
        return any(self.files.get(("tree", t)) != self.base.get(t) for t in targets)

    def is_edit(self, command: str) -> bool:
        return any(w in command for w in self.edit_words)

    def model_time_s(self, events: Path, start: int, now: float) -> float:
        return self.model_s

    def now(self) -> float:
        return self.clock


class Rules:
    def __init__(self, over: bool = False, data: bool = False):
        self.over, self.data = over, data

    def over_size(self, text: str) -> bool:
        return self.over

    def sorry_in_data(self, text: str) -> bool:
        return self.data


class Events:
    def __init__(self, path: Path):
        self.path = path
        self.ts = 1_700_000_000_000
        path.write_bytes(b"")

    def add(self, *evs: Json) -> None:
        with open(self.path, "a") as fh:
            for e in evs:
                fh.write(json.dumps(e, separators=(",", ":")) + "\n")

    def _t(self) -> int:
        self.ts += 1000
        return self.ts

    def start(self) -> None:
        self.add({"type": "step_start", "timestamp": self._t()})

    def finish(self, prompt: int = 1000, out: int = 10, reasoning: int = 0) -> None:
        tok = {"input": prompt, "output": out, "reasoning": reasoning, "cache": {"read": 0, "write": 0}}
        self.add({"type": "step_finish", "timestamp": self._t(), "part": {"tokens": tok}})

    def step(self, n: int = 1, prompt: int = 1000, out: int = 10) -> None:
        for _ in range(n):
            self.start()
            self.finish(prompt, out)

    def tool(self, tool: str, output: str = "", **inp: Any) -> None:
        part = {"tool": tool, "state": {"input": inp, "output": output}}
        self.add({"type": "tool_use", "timestamp": self._t(), "part": part})


@pytest.fixture
def raw(tmp_path: Path) -> Path:
    d = tmp_path / "raw"
    d.mkdir()
    return d


@pytest.fixture
def ev(raw: Path) -> Events:
    return Events(raw / "events.jsonl")


def texts() -> watches.Texts:
    return watches.Texts(sc=sc(), slug=SLUG)


def pr() -> watches.Prompts:
    return watches.Prompts(
        resume=prompts.resume(sc(), "machine_stop"),
        first_edit=prompts.first_edit(sc(), SLUG),
        loop=sc().texts.text("loop"),
    )


def drop(raw: Path, host: Host, step: int = 3, stall: int = 4, p: watches.Prompts | None = None) -> watches.DropWatch:
    return watches.DropWatch(
        raw / "events.jsonl",
        step,
        stall,
        min_tokens=5000,
        fall=0.25,
        raw=raw,
        host=host,
        prompts_=p or pr(),
        texts=texts(),
        targets=[SOL, NEG],
    )


# ----------------------------------------------------------------------------- helpers


def test_sorry_lines_and_code_ignore_comments_and_strings() -> None:
    text = 'theorem a : True := by\n  sorry -- sorry\n/- sorry -/\ndef s := "sorry"\nexample : x := sorry\n'
    assert watches.sorry_lines(text) == [2, 5]
    assert watches.code_of("a  -- c\n  b") == "a b"


def test_token_and_tool_helpers() -> None:
    line = b'{"type":"step_finish","part":{"tokens":{"input":5,"output":1,"reasoning":2,"cache":{"read":7,"w":0}}}}'
    assert watches.prompt_tokens(line) == 12
    assert watches.prompt_tokens(b"{}") is None
    assert watches.turn_tokens(json.loads(line)) == 3
    assert watches.turn_tokens({"tokens": {"output": "x"}}) == 0
    assert watches.turn_tokens({"part": "no"}) == 0
    assert watches.runs_lean("cd x && timeout 60 lake env lean A.lean")
    assert not watches.runs_lean("cat lakefile.lean")
    assert not watches.runs_lean("")
    assert watches.module_of(SOL) == SOL[:-5].replace("/", ".")
    assert watches.module_of("Solutions/X") == "Solutions.X"


def test_green_of() -> None:
    ok = f"p2m-check {SOL}\nbuild: ok\nwould be: refused (sorry ×3)\n"
    assert watches.green_of(ok, SOL) == 3
    assert watches.green_of(ok) == 3
    assert watches.green_of(ok, "Solutions/Sol_Other.lean") is None
    assert watches.green_of("build: ok\nwould be: refused (sorry ×3)") is None
    assert watches.green_of(f"p2m-check {SOL}\nbuild: failed\n") is None
    assert watches.green_of(f"p2m-check {SOL}\nbuild: ok\nwould be: accepted\n") is None
    assert watches.green_of("") is None


def test_parse_claim_and_hedges() -> None:
    good = "# Notes\n\nFALSE: the bound fails for n equal to zero here\n\nCOUNTEREXAMPLE: n = 0, m = 1\n"
    c = watches.parse_claim(good)
    assert c == {"claim": "the bound fails for n equal to zero here", "counterexample": "n = 0, m = 1"}
    assert c is not None and watches.hedges(c) == []
    assert watches.hedges({"claim": "probably false?", "counterexample": "maybe n = 0"}) == ["probably", "?", "maybe"]
    assert watches.parse_claim(None) is None
    assert watches.parse_claim("# only a heading\n") is None
    assert watches.parse_claim("FALSE: short\nCOUNTEREXAMPLE: n = 0, m = 1\n") is None
    assert watches.parse_claim("Some prose first\nFALSE: the bound fails for n equal to zero\n") is None
    assert watches.parse_claim("FALSE: the bound fails for n equal to zero here\nCOUNTEREXAMPLE: n=0\n") is None


def test_read_target_write_of_and_is_write() -> None:
    host = Host()

    def tool(t: str, **inp: Any) -> Json:
        return {"part": {"tool": t, "state": {"input": inp}}}

    assert (
        watches.read_target(tool("read", filePath="/a/B.lean", offset=10, limit=5))
        == "read /a/B.lean offset=10 limit=5"
    )
    assert watches.read_target(tool("read", filePath="/a/B.lean")) == "read /a/B.lean"
    assert watches.read_target(tool("bash", command="cat 'x.txt'")) == "read x.txt"
    assert watches.read_target(tool("bash", command="cat x | head")) is None
    assert watches.read_target(tool("grep", pattern="x")) is None
    assert watches.write_of(tool("write", filePath=SOL), host) == (True, True, False)
    assert watches.write_of(tool("edit", filePath="PLAN.md"), host) == (True, False, True)
    assert watches.write_of(tool("write"), host) == (True, True, False)
    assert watches.write_of(tool("bash", command=f"sed -i s/a/b/ {SOL}"), host) == (True, True, False)
    assert watches.write_of(tool("bash", command="ls"), host) == (False, False, False)
    assert watches.is_write(tool("bash", command="echo x > y"), host)
    assert not watches.is_write(tool("read", filePath="y"), host)


# ----------------------------------------------------------------------------- the first-edit watch


def test_first_edit_watch(raw: Path, ev: Events) -> None:
    host = Host()
    w = watches.FirstEditWatch(raw / "missing.jsonl", 2, [SOL], host)
    assert not w.poll()  # no events file yet
    w = watches.FirstEditWatch(raw / "events.jsonl", 2, [SOL], host)
    ev.step(1)
    assert not w.poll() and not w.near
    ev.step(1)
    ev.start()
    assert not w.poll() and w.near  # a step is open: wait for its end or the grace
    ev.finish()
    assert w.poll()
    assert not w.again()
    host.files[("tree", SOL)] = "x"
    ev.step(1)
    assert not w.poll() and w.edited and not w.poll() and not w.near


# ----------------------------------------------------------------------------- hole and in-place tasks


def test_progress_watch_first_edit_then_progress_nudge(raw: Path, ev: Events) -> None:
    host = Host()
    p = pr()
    w = watches.ProgressWatch(
        raw / "events.jsonl", 2, 5, raw=raw, host=host, prompts_=p, texts=texts(), targets=[SOL, NEG]
    )
    ev.step(2)
    assert w.poll() and w.reason == "first_edit" and w.again()
    assert json.loads((raw / watches.PROGRESS_STATE).read_text())["first_edit_fired"]
    # resumed: the first-edit nudge was sent; it only waits for the edit now
    w = watches.ProgressWatch(
        raw / "events.jsonl", 2, 5, raw=raw, host=host, prompts_=p, texts=texts(), targets=[SOL, NEG]
    )
    assert w.first_fired and not w.poll() and not w.edited
    host.files[("tree", SOL)] = "a := sorry\nb := sorry\n"
    ev.step(1)
    assert not w.poll() and w.edited and w.holes == 2
    host.files[("tree", SOL)] = "a := sorry\nb := rfl\n"
    ev.step(1)
    assert not w.poll() and w.holes == 1 and w.last_drop == w.steps == 4
    ev.step(4)
    assert not w.poll() and not w.near
    ev.step(1)
    assert w.poll() and w.reason == "no_progress" and w.near
    assert p.first_edit.kind == "progress-nudge"
    fired = json.loads((raw / watches.PROGRESS_FIRED).read_text())
    assert fired["at_step"] == w.steps and fired["holes"] == 1 and fired["stall"] == 5
    assert not w.again() and not w.poll()


def test_progress_watch_without_a_file(raw: Path, ev: Events) -> None:
    host = Host()
    w = watches.ProgressWatch(
        raw / "events.jsonl", 1, 3, raw=raw, host=host, prompts_=pr(), texts=texts(), targets=[SOL, NEG]
    )
    host.files[("tree", NEG)] = "x"  # the disproof file counts as an edit; the solution file is absent
    ev.step(1)
    assert not w.poll() and w.edited and w.holes is None and not w.poll()


def test_drop_watch_fires_once_at_the_context_drop(raw: Path, ev: Events) -> None:
    host = Host()
    p = pr()
    host.files[("tree", SOL)] = "x := sorry\n"
    w = drop(raw, host, step=1, stall=50, p=p)
    ev.step(2, prompt=9000)
    assert not w.poll() and w.edited
    ev.start()
    ev.finish(prompt=2000)
    assert w.drop_at == 3 or w.poll()
    st = json.loads((raw / watches.DROP_STATE).read_text())
    assert st["drop_at"] == 3 and st["prev"] == 2000
    assert w.reason == "context_drop" and w.drop_fired and p.first_edit.kind == "drop-switch"
    assert json.loads((raw / watches.DROP_FIRED).read_text())["drop_at_step"] == 3
    assert not w.poll() and w.again()  # the progress nudge may still come
    w2 = drop(raw, host, step=1, stall=50)
    assert w2.drop_fired and w2.tok_off == w.tok_off


def test_drop_watch_waits_for_the_step_end(raw: Path, ev: Events) -> None:
    host = Host()
    host.files[("tree", SOL)] = "x := sorry\n"
    w = drop(raw, host, step=1, stall=50)
    ev.step(1, prompt=9000)
    ev.start()
    ev.add({"type": "step_finish", "timestamp": 1, "part": {"tokens": {"output": 1}}})  # no prompt size
    ev.finish(prompt=100)
    ev.start()
    assert not w.poll() and w.near and w.drop_at == 3  # due at a step's end or GRACE steps later
    assert drop(raw, host).again()
    w.events = raw / "gone.jsonl"
    w.scan()  # a missing file is no data
    assert w.drop_at == 3


# ----------------------------------------------------------------------------- the outline task


def outline(
    raw: Path,
    host: Host,
    finish: watches.Finish | None = None,
    p: watches.Prompts | None = None,
    every: int = 4,
    churn: int = 2,
) -> watches.OutlineWatch:
    return watches.OutlineWatch(
        raw / "events.jsonl",
        3,
        2,
        every=every,
        churn_turns=churn,
        churn_tokens=100,
        churn_max=1,
        finish=finish,
        raw=raw,
        host=host,
        prompts_=p or pr(),
        texts=texts(),
        targets=[SOL, NEG],
    )


def test_plan_nudge_then_outline_nudge_then_write_again(raw: Path, ev: Events) -> None:
    host = Host()
    p = watches.Prompts(resume=pr().resume, first_edit=prompts.outline_first_edit(sc(), SLUG), loop="x")
    w = outline(raw, host, p=p, churn=0)
    ev.step(2)
    assert w.poll() and w.reason == "plan" and p.first_edit.kind == "plan-nudge"
    assert w.edit_step == 2 + 4 and w.again()
    ev.step(4)
    assert w.poll() and w.reason == "first_edit" and p.first_edit.kind == "outline-first-edit"
    assert w.next_due == w.steps + 4
    ev.step(4)
    assert w.poll() and w.reason == "write_again" and p.first_edit.kind == "write-again"
    host.files[("tree", SOL)] = "x"
    ev.step(4)
    assert not w.poll() and w.wrote
    log = json.loads((raw / watches.OUTLINE_STATE).read_text())["log"]
    assert [e["reason"] for e in log] == ["plan", "first_edit", "write_again"]
    assert json.loads((raw / watches.PLAN_FIRED).read_text())["plan_step"] == 2


def test_plan_written_and_the_file_written_early(raw: Path, ev: Events) -> None:
    host = Host()
    w = outline(raw, host, churn=0, every=0)
    host.files[("tree", "PLAN.md")] = "plan"
    ev.step(2)
    assert not w.poll() and w.plan_seen and w.edit_step == 3
    host.files[("tree", SOL)] = "outline"
    ev.step(1)
    assert not w.poll() and w.edited and w.wrote
    assert w.again()  # no finish, the plan done, the file written: only the churn guard is left (max 1)


def test_plan_watch_waits_and_the_outline_nudge_waits(raw: Path, ev: Events) -> None:
    host = Host()
    w = watches.PlanWatch(
        raw / "events.jsonl", 3, 2, raw=raw, host=host, prompts_=pr(), texts=texts(), targets=[SOL, NEG]
    )
    ev.step(1)
    ev.start()
    ev.finish()
    ev.start()
    assert not w.poll()  # the plan step reached in an open step: wait
    ev.finish()
    assert w.poll() and w.reason == "plan" and w.edit_step == 6
    ev.step(2)
    ev.start()
    assert not w.poll()
    ev.finish()
    assert w.poll() and w.reason == "first_edit"
    assert not w.poll() and not w.again()
    w2 = watches.PlanWatch(
        raw / "events.jsonl", 3, 2, raw=raw, host=host, prompts_=pr(), texts=texts(), targets=[SOL, NEG]
    )
    assert w2.plan_fired and w2.first_fired


def test_churn_nudge(raw: Path, ev: Events) -> None:
    host = Host()
    host.files[("tree", "PLAN.md")] = "plan"
    host.files[("tree", SOL)] = "outline"
    w = outline(raw, host, every=0)
    ev.start()
    ev.finish(out=500)
    ev.start()
    ev.tool("read", filePath="x")
    ev.finish(out=500)
    assert w.poll() and w.reason == "churn" and w.churn_fired == 1
    ev.step(3, out=500)
    assert not w.poll()  # at most once
    ev.start()
    ev.tool("bash", command="lake build")
    ev.finish(out=500)
    w.read()
    assert w.turns[-1] is False  # a turn that ran Lean is no churn


def green_tree(host: Host, text: str = "a := sorry\nb := sorry\n", rc: str = "0") -> None:
    mod = watches.module_of(SOL)
    host.files[("tree", SOL)] = text
    host.files[("tree", f"{watches.CHECK_DIR}/{mod}.sha")] = hashlib.sha256(text.encode()).hexdigest()[:16] + "\n"
    host.files[("tree", f"{watches.CHECK_DIR}/{mod}.rc")] = rc + "\n"


def check_out(holes: int) -> str:
    return f"p2m-check {SOL}\nbuild: ok\nwould be: refused (sorry ×{holes})\n"


def test_outline_finish_at_the_green_check(raw: Path, ev: Events) -> None:
    host = Host()
    host.files[("tree", "PLAN.md")] = "plan"
    fin = watches.Finish(max_holes=4, rules=Rules(), seed_code=None)
    w = outline(raw, host, finish=fin, churn=0)
    green_tree(host)
    ev.start()
    ev.tool("bash", command=f"p2m-check {SOL}", output=check_out(2))
    assert not w.poll() and w.near  # the check is seen; the round ends at the step's end
    ev.finish()
    assert w.poll() and w.reason == "outline_green" and w.done
    rec = json.loads((raw / watches.GREEN).read_text())
    assert rec["holes"] == 2 and rec["check_step"] == 1
    assert not w.poll() and not w.again() and not w.final_green()
    assert w.still_green()
    host.files[("tree", SOL)] = "changed := sorry\n"
    assert not w.still_green() and w.reason == "green_moved" and not (raw / watches.GREEN).exists()


@pytest.mark.parametrize(
    ("setup", "why"),
    [
        ("nofile", "no file"),
        ("sha", "p2m-check's last build was of another version of the file"),
        ("rc", "p2m-check's last build did not succeed"),
        ("holes", "1 `sorry`s now, 2 at the check"),
        ("over", "over the outline's size limits"),
        ("seed", "the seeded skeleton, unchanged"),
        ("data", "a `sorry` in a data declaration"),
    ],
)
def test_a_green_check_not_taken(raw: Path, ev: Events, setup: str, why: str) -> None:
    host = Host()
    text = "a := sorry\nb := sorry\n"
    rules = Rules(over=setup == "over", data=setup == "data")
    fin = watches.Finish(max_holes=4, rules=rules, seed_code=watches.code_of(text) if setup == "seed" else None)
    w = outline(raw, host, finish=fin, churn=0, every=0)
    green_tree(host, text, rc="1" if setup == "rc" else "0")
    if setup == "nofile":
        del host.files[("tree", SOL)]
    if setup == "sha":
        host.files[("tree", SOL)] = text + "\n"
    if setup == "holes":
        green_tree(host, "a := sorry\n")
    ev.start()
    ev.tool("bash", command=f"p2m-check {SOL}", output=check_out(2))
    ev.finish()
    assert not w.poll() or w.reason != "outline_green"
    assert w.log[-1] == {"reason": "green_not_taken", "at_step": 1, "why": why}


def test_a_write_after_the_green_check_and_the_final_green(raw: Path, ev: Events) -> None:
    host = Host()
    fin = watches.Finish(max_holes=4, rules=Rules(), seed_code=None)
    w = outline(raw, host, finish=fin, churn=0, every=0)
    green_tree(host)
    ev.start()
    ev.tool("bash", command=f"p2m-check {SOL}", output=check_out(2))
    ev.tool("write", filePath=SOL)
    assert not w.final_green()  # the write after the check withdrew it
    ev.tool("bash", command=f"p2m-check {SOL}", output=check_out(2))
    assert w.final_green() and w.done and w.reason == "outline_green"


def test_outline_resume_keeps_its_state(raw: Path, ev: Events) -> None:
    host = Host()
    w = outline(raw, host, churn=0)
    ev.step(3)
    assert w.poll() and w.reason == "plan"
    w2 = outline(raw, host, churn=0)
    assert w2.plan_fired and w2.log and w2.edit_step == w.plan_at + 4 if w.plan_at else False


# ----------------------------------------------------------------------------- the claimed-false exit


CLAIM = "FALSE: the bound fails for n equal to zero here\nCOUNTEREXAMPLE: n = 0, m = 1\n"


def test_false_claim_watch_by_steps(raw: Path, ev: Events) -> None:
    host = Host()
    w = watches.FalseClaimWatch(raw, raw / "events.jsonl", NEG, 3, 20, host)
    ev.step(1)
    assert not w.poll()
    host.files[("home", "NOTES.md")] = CLAIM
    ev.step(1)
    assert not w.poll() and w.seen is None  # no negation file yet
    host.files[("tree", NEG)] = "theorem solution_neg ..."
    ev.step(1)
    assert not w.poll() and w.seen is not None and w.near
    host.files[("home", "NOTES.md")] = CLAIM.replace("zero here", "zero, here")
    ev.step(2)
    assert not w.poll() and w.seen["claim"].endswith("zero, here")
    ev.step(1)
    assert w.poll()
    rec = watches.false_exit_record(raw)
    assert rec is not None and rec["claimed_at_step"] == 3 and rec["steps_after_claim"] == 3 and not rec["verified"]
    assert not w.poll()
    assert watches.FalseClaimWatch(raw, raw / "events.jsonl", NEG, 3, 20, host).fired


def test_false_claim_watch_by_minutes_hedged_withdrawn_and_reset(raw: Path, ev: Events) -> None:
    host = Host()
    w = watches.FalseClaimWatch(raw, raw / "events.jsonl", NEG, 100, 1, host)
    host.files[("tree", NEG)] = "x"
    host.files[("home", "NOTES.md")] = CLAIM.replace("here", "probably")
    ev.step(1)
    assert not w.poll() and w.history[-1]["event"] == "hedged"
    ev.step(1)
    assert not w.poll() and len(w.history) == 1  # the same hedges are logged once
    host.files[("home", "NOTES.md")] = CLAIM
    ev.step(1)
    assert not w.poll() and w.seen is not None
    del host.files[("home", "NOTES.md")]
    ev.step(1)
    assert not w.poll() and w.seen is None and w.history[-1]["event"] == "withdrawn"
    host.files[("home", "NOTES.md")] = CLAIM
    ev.step(1)
    ev.start()
    host.model_s = 61.0
    assert not w.poll()  # due by minutes, but a step is open
    ev.finish()
    assert w.poll() and w.fired is not None and w.fired["model_min_after_claim"] == 1.0
    w2 = watches.FalseClaimWatch(raw, raw / "events.jsonl", NEG, 100, 1, host)
    (raw / "events.jsonl").write_bytes(b"")
    w2.read()
    assert w2.offset == 0 and w2.seen is None
    host.fail_exists = True
    assert watches.FalseClaimWatch(raw, raw / "events.jsonl", NEG, 1, 1, host).claim() is None
    assert watches.FalseClaimWatch(raw, raw / "gone", None, 1, 1, host).claim() is None
    w3 = watches.FalseClaimWatch(raw, raw / "gone.jsonl", NEG, 1, 1, host)
    before = w3.offset
    w3.read()
    assert w3.offset == before


def test_false_exit_record_needs_a_firing(raw: Path) -> None:
    assert watches.false_exit_record(raw) is None
    (raw / watches.FALSE_STATE).write_text('{"seen": {"step": 1}, "fired": null}')
    assert watches.false_exit_record(raw) is None
    (raw / watches.FALSE_STATE).write_text("[]")
    assert watches.false_exit_record(raw) is None


# ----------------------------------------------------------------------------- the re-read nudge and the gate


def test_reread_watch(raw: Path, ev: Events) -> None:
    host = Host()
    w = watches.RereadWatch(raw / "events.jsonl", 3, 0, host)
    ev.start()
    ev.tool("read", filePath="/a/X.lean")
    ev.tool("read", filePath="/a/X.lean")
    ev.tool("bash", command="echo x > y")  # a write starts the counts again
    ev.tool("read", filePath="/a/X.lean")
    ev.tool("bash", command="cat /a/X.lean")
    ev.add({"type": "tool_use", "part": "not an object"})
    ev.finish()
    assert not w.poll()
    ev.start()
    ev.tool("read", filePath="/a/X.lean")
    ev.tool("read", filePath="/a/X.lean")
    assert not w.poll() and w.near and w.signature == "read /a/X.lean"
    ev.finish()
    assert w.poll() and w.record() == {"fired": True, "signature": "read /a/X.lean", "count": 3, "at_step": 2}
    (raw / "events.jsonl").write_bytes(b"")
    w.read()
    assert w.offset == 0
    w.events = raw / "gone"
    w.read()


class Flag:
    def __init__(self, fire: bool, near: bool = False):
        self.fire, self._near, self.polled = fire, near, 0

    @property
    def near(self) -> bool:
        return self._near

    def poll(self) -> bool:
        self.polled += 1
        return self.fire


def test_gate_polls_the_other_watches_first() -> None:
    inner, a, b = Flag(True), Flag(False, near=True), Flag(True)
    g = watches.Gate(inner, [a, b])
    assert g.near and g.poll() and g.fired is b and inner.polled == 0
    g = watches.Gate(inner, [a])
    assert g.poll() and g.fired is None and inner.polled == 1
    g = watches.Gate(None, [Flag(False)])
    assert not g.near and not g.poll()


# ----------------------------------------------------------------------------- the session's plan


def test_plan_per_role() -> None:
    o = session.plan(
        sc(), role="outline", slug=SLUG, claim_exit=True, seed_text="theorem x := sorry -- c\n", thinking_budget=None
    )
    assert o.outline is not None and o.hole is None and o.false_exit is None
    assert o.outline.seed_code == "theorem x := sorry"
    assert o.first_edit.kind == "outline-first-edit" and o.targets == (SOL, NEG)
    assert o.meta == {"scaffold": "v22", "playbook": session.PLAYBOOK} and o.preempt_wait_cap_s == 120 * 60
    # the platform's own site is unreachable under its real name (research v22 listed only the older one)
    assert {"prove2.me", "www.prove2.me", "prove2me.com", "www.prove2me.com"} <= set(o.recipe.sinkhole)
    h = session.plan(sc(), role="hole", slug=SLUG, claim_exit=True, seed_text=None, thinking_budget=-1)
    assert h.hole is not None and h.false_exit is not None and h.model_options["thinking_budget_tokens"] == -1
    assert h.first_edit.kind == "first-edit" and h.resume.kind == "resume"
    assert (
        session.plan(sc(), role="hole", slug=SLUG, claim_exit=False, seed_text=None, thinking_budget=0).false_exit
        is None
    )
    r = session.plan(sc(), role="rest", slug=SLUG, claim_exit=True, seed_text=None, thinking_budget=None)
    assert r.hole is not None and r.false_exit is None and "thinking_budget_tokens" not in r.model_options
    with pytest.raises(session.SessionError, match="thinking_budget"):
        session.model_options(sc(), 40000)


def test_require_opencode() -> None:
    session.require_opencode("2.4.2")
    for v in (None, "2.0.28"):
        with pytest.raises(session.SessionError, match="opencode"):
            session.require_opencode(v)


# ----------------------------------------------------------------------------- one call of the session


class Loop:
    def __init__(self, signature: str | None = None):
        self.signature, self.hit_at, self.repeats, self.steps = signature, 0, 5, 7


def task_session(
    raw: Path, role: spec.TaskRole, host: Host, claim: bool = True, rules: watches.OutlineRules | None = None
) -> session.TaskSession:
    assert role in ("outline", "hole", "rest")
    p = session.plan(sc(), role=role, slug=SLUG, claim_exit=claim, seed_text=None, thinking_budget=None)
    return session.TaskSession(p, raw, host, rules=rules, log=lambda m: None)


def test_the_round_one_watch_per_role(raw: Path, ev: Events) -> None:
    host = Host()
    assert isinstance(task_session(raw, "hole", host).first_edit_watcher(ev.path, 8), watches.DropWatch)
    assert isinstance(task_session(raw, "rest", host).first_edit_watcher(ev.path, 8), watches.DropWatch)
    with pytest.raises(session.SessionError, match="rules"):
        task_session(raw, "outline", host).first_edit_watcher(ev.path, 8)
    w = task_session(raw, "outline", host, rules=Rules()).first_edit_watcher(ev.path, 8)
    assert isinstance(w, watches.OutlineWatch) and w.finish is not None
    ts = task_session(raw, "hole", host)
    assert ts.loop_message("cat x", 3).kind == "loop"
    ts.loop_kind = "reread-nudge"
    assert ts.loop_message("cat x", 3).kind == "reread-nudge"


def test_the_false_exit_ends_the_session(raw: Path, ev: Events) -> None:
    host = Host()
    ts = task_session(raw, "hole", host)
    assert ts.false_watch is not None
    ts.false_watch.max_steps = 1
    host.files[("home", "NOTES.md")] = CLAIM
    host.files[("tree", NEG)] = "x"

    def run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        gate = kw["nudge"]
        ev.step(1)
        assert not gate.poll()
        ev.step(1)
        assert gate.poll()
        return {"first_edit_nudge": True, "exit": 137}

    seg = ts.segment(run)([], raw, 1.0, nudge=None, loop=Loop("taken"))
    assert seg == {"exit": 137, "timed_out": True, "cap": "false_exit", "false_exit": True}


def test_the_reread_nudge_takes_the_loop_message_once(raw: Path, ev: Events) -> None:
    host = Host()
    ts = task_session(raw, "rest", host)
    loop = Loop()

    def run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        gate = kw["nudge"]
        ev.start()
        for _ in range(3):
            ev.tool("read", filePath="/a/X.lean")
        ev.finish()
        assert gate.poll()
        return {"first_edit_nudge": True, "exit": 137}

    loop_text = ts.prompts.loop
    seg = ts.segment(run)([], raw, 1.0, nudge=None, loop=loop)
    assert seg["loop_nudge"] and "first_edit_nudge" not in seg and seg["reread_nudge"]["signature"] == "read /a/X.lean"
    assert loop.signature == "read /a/X.lean" and loop.hit_at == 7 and loop.repeats == 3
    assert ts.loop_kind == "reread-nudge" and ts.prompts.loop != loop_text and ts.reread_watch is None
    seg = ts.segment(lambda cmd, raw_, left, **kw: {"exit": 0})([], raw, 1.0, nudge=None, loop=None)
    assert seg == {"exit": 0} and ts.prompts.loop == loop_text and ts.loop_kind == "loop"


def outline_segment(raw: Path, ev: Events, host: Host, end: Json, *, notes: bool = False) -> tuple[Json, Any]:
    ts = task_session(raw, "outline", host, rules=Rules())
    if notes:
        host.files[("home", "NOTES.md")] = "mine"
    w = ts.first_edit_watcher(ev.path, 8)
    green_tree(host)

    def run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        ev.start()
        ev.tool("bash", command=f"p2m-check {SOL}", output=check_out(2))
        ev.finish()
        if end.get("poll"):
            assert kw["nudge"].poll()
            return {"first_edit_nudge": True, "exit": 137}
        return dict(end)

    return ts.segment(run)([], raw, 1.0, nudge=w, loop=Loop("taken")), ts


def test_the_outline_round_ends_at_the_green_check(raw: Path, ev: Events) -> None:
    host = Host()
    seg, _ = outline_segment(raw, ev, host, {"poll": True})
    assert seg["cap"] == "outline_green" and seg["timed_out"] and seg["outline_green"]["holes"] == 2
    assert "first_edit_nudge" not in seg
    assert host.files[("home", "NOTES.md")] == session.OUTLINE_REPORT.format(step=1, holes=2, sol=SOL)


def test_the_outline_report_never_replaces_the_models(raw: Path, ev: Events) -> None:
    host = Host()
    seg, _ = outline_segment(raw, ev, host, {"poll": True}, notes=True)
    assert seg["cap"] == "outline_green" and host.files[("home", "NOTES.md")] == "mine"
    host2 = Host()
    host2.fail_write = True
    seg, _ = outline_segment(
        raw / "x" if (raw / "x").mkdir() is None else raw, Events(raw / "x" / "events.jsonl"), host2, {"poll": True}
    )
    assert seg["cap"] == "outline_green" and ("home", "NOTES.md") not in host2.files


def test_the_model_ended_right_after_the_green_check(raw: Path, ev: Events) -> None:
    host = Host()
    seg, _ = outline_segment(raw, ev, host, {"exit": 0, "timed_out": False})
    assert seg["cap"] == "outline_green"


def test_a_green_file_that_moved_goes_on(raw: Path, ev: Events) -> None:
    host = Host()
    ts = task_session(raw, "outline", host, rules=Rules())
    w = ts.first_edit_watcher(ev.path, 8)
    green_tree(host)

    def run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        ev.start()
        ev.tool("bash", command=f"p2m-check {SOL}", output=check_out(2))
        ev.finish()
        assert kw["nudge"].poll()
        host.files[("tree", SOL)] = "moved := sorry\n"
        return {"first_edit_nudge": True, "exit": 137}

    seg = ts.segment(run)([], raw, 1.0, nudge=w, loop=None)
    assert seg == {"first_edit_nudge": True, "exit": 137} and ts.prompts.first_edit.kind == "go-on"


def test_a_segment_without_the_outline_watch(raw: Path) -> None:
    host = Host()
    ts = task_session(raw, "outline", host, rules=Rules())
    seg = ts.segment(lambda cmd, raw_, left, **kw: {"exit": 1})([], raw, 1.0, nudge=None, loop=None)
    assert seg == {"exit": 1}


# ----------------------------------------------------------------------------- rounds


class RoundHost:
    def __init__(self, errors: int = 2, env: bool = False):
        self.errors, self.env = errors, env
        self.calls: list[str] = []

    def classify(self, raw: Path, rm: Json, outcome: str) -> Json:
        self.calls.append("classify")
        return {
            "unscored": rm.get("_unscored"),
            "gateway_errors": rm.get("_gw", 0),
            "pii_refusals": 0,
            "round_steps": rm.get("_steps", 10),
        }

    def behaviour(self, raw: Path, rm: Json, n: int) -> Json:
        return {"tool_calls": 1}

    def scan_lines(self, text: str) -> Json:
        return {"sorry": [1]}

    def error_count(self, log: str) -> int:
        return self.errors

    def lean_errors(self, log: str, neg: bool) -> list[str]:
        return ["error: x"]

    def env_check_error(self, check: Json) -> bool:
        return self.env

    def model_s_from(self, raw: Path, rm: Json, start: int) -> float:
        return 0.0

    def now(self) -> float:
        return 0.0


def write_round(raw: Path, n: int, outcome: str, text: str = "a := sorry\n", log: str = "error\n") -> None:
    (raw / "check.json").write_text(json.dumps({"outcome": outcome, "detail": "d"}))
    (raw / "solution.lean").write_text(text)
    (raw / "check.log").write_text(log)
    rounds.record_round(raw, {}, {"outcome": outcome}, n, RoundHost())


def plan_hole(fix: int = 1) -> rounds.RoundPlan:
    return rounds.round_plan(
        sc(), spec.Caps(steps=80, minutes=60, fix_rounds=fix, fix_steps=20, fix_minutes=20), "hole"
    )


def test_round_plan() -> None:
    p = plan_hole()
    assert (p.fix_rounds, p.base, p.total, p.infra_retry) == (3, 1, 4, True)
    caps = spec.Caps(steps=80, minutes=60, fix_rounds=1, fix_steps=20, fix_minutes=20)
    o = rounds.round_plan(sc(), caps, "outline")
    assert (o.fix_rounds, o.base) == (1, None)
    assert (
        rounds.round_plan(sc(), spec.Caps(steps=1, minutes=1, fix_rounds=0, fix_steps=1, fix_minutes=1), "rest").base
        is None
    )


def test_round_preemptions(raw: Path) -> None:
    lines = [
        '{"type":"step_start","timestamp":1000}',
        '{"type":"error","timestamp":2000,"error":"preempted for a person"}',
        '{"type":"retry","timestamp":3000,"error":"preempted for a person"}',
        "not json",
        '{"type":"text","timestamp":3500}',
        '{"type":"step_start","timestamp":62000}',
        '{"type":"retry","timestamp":70000,"error":"preempted for a person"}',
    ]
    (raw / "events.jsonl").write_text("\n".join(lines) + "\n")
    got = rounds.round_preemptions(raw, {"events_start": 0}, end_s=130.0)
    assert got == {"preempted": 3, "preempt_wait_min": 2.0, "preempt_errors": 1}
    assert rounds.round_preemptions(raw / "none", {}) == {"preempted": 0, "preempt_wait_min": 0.0}


def test_round_progress_and_badness(raw: Path) -> None:
    host = RoundHost(errors=2)
    assert rounds.round_progress(raw, 1)["holes_left"] is None
    assert rounds.lean_error_count(raw, 1, host) is None and rounds.badness(raw, 1, host) is None
    write_round(raw, 1, "compile_error", "a := sorry\nb := sorry\n")
    assert rounds.lean_error_count(raw, 1, host) == 2 and rounds.badness(raw, 1, host) == 4
    write_round(raw, 2, "refused", "a := sorry\nb := sorry\n")
    pg = rounds.round_progress(raw, 2)
    assert pg == {"holes_left": 2, "hole_lines": [1, 2], "holes_prev": 2, "unchanged": True, "no_progress": True}
    assert rounds.lean_error_count(raw, 2, host) == 0 and rounds.falling(raw, 2, host)
    assert not rounds.falling(raw, 1, host)
    (raw / "solution_neg.round2.lean").write_text("neg")
    assert not rounds.round_progress(raw, 2)["unchanged"]
    (raw / "check.round2.json").write_text(json.dumps({"outcome": "timeout"}))
    (raw / "check.round2.log").unlink()
    assert rounds.lean_error_count(raw, 2, host) is None


def rm(**kw: Any) -> Json:
    return {"events_start": 0, "step_cap": 100, "wall_cap_min": 60, "model_s": 600.0, "active_s": 900.0, **kw}


def test_verdict_records_the_round(raw: Path) -> None:
    (raw / "events.jsonl").write_text('{"type":"step_start","timestamp":1}\n')
    (raw / "solution.lean").write_text("a := sorry\n")
    (raw / "check.json").write_text("{}")
    (raw / watches.PROGRESS_FIRED).write_text(json.dumps({"fired": True, "at_step": 4}))
    run = rm(cap="false_exit", segments=[{}, {"reread_nudge": {"fired": True}}], followup_no_tool_calls=True)
    res: Json = {
        "outcome": "refused",
        "detail": "sorry",
        "holes": {"holes": []},
        "file": "sol",
        "solution": None,
        "shape": {"text": "s"},
    }
    v = rounds.verdict(raw, run, res, 1, sc(), RoundHost())
    rec = v.record()
    assert v.outcome == "refused" and rec["refused_lines"] == {"sorry": [1]} and rec["steps"] == 10
    assert rec["model_min"] == 10.0 and rec["awake_min"] == 15.0 and rec["first_edit_nudge"] is None
    assert rec["progress_nudge"] == {"fired": True, "at_step": 4} and rec["no_tool_calls"]
    assert rec["false_exit"] == {"verified": False} and rec["reread_nudge"] == {"fired": True}
    assert rec["progress"]["judged"] is False and rec["errors"] == 0 and rec["shape"] == {"text": "s"}
    assert (raw / "check.round1.json").exists() and (raw / "solution.round1.lean").exists()


def test_a_round_that_waited_too_long_is_given_back(raw: Path) -> None:
    with pytest.raises(rounds.Pause, match="waited 30 min for the endpoint in round 2"):
        rounds.verdict(
            raw, rm(preempt_wait_exhausted=True, preempt_wait_s=1800), {"outcome": "x"}, 2, sc(), RoundHost()
        )


def test_a_round_only_preempted_is_not_infra(raw: Path) -> None:
    (raw / "events.jsonl").write_text(
        '{"type":"step_start","timestamp":1000}\n{"type":"error","timestamp":2000,"x":"preempted for a person"}\n'
        '{"type":"step_start","timestamp":3000}\n'
    )
    v = rounds.verdict(raw, rm(_unscored="infra", _gw=1, cap="steps"), {"outcome": "no_solution"}, 1, sc(), RoundHost())
    assert v.unscored is None and v.data["preempted"] == 1


def test_not_the_models(raw: Path) -> None:
    host = RoundHost()
    (raw / "events.jsonl").write_text(
        '{"type":"step_start","timestamp":1}\n{"type":"error","timestamp":2,'
        '"e":"prompt is longer than the context window"}\n\n'
    )
    v = rounds.verdict(raw, rm(exit=1), {"outcome": "no_solution"}, 1, sc(), host)
    assert v.unscored == "infra" and v.data["unscored_why"] == "context_overflow"
    assert json.loads((raw / rounds.RESTART).read_text())["round"] == 1
    v = rounds.verdict(raw, rm(exit=1, _gw=3, _steps=5), {"outcome": "no_solution"}, 2, sc(), host)
    assert v.data["unscored_why"] == "short_round"
    v = rounds.verdict(raw, rm(exit=1, _gw=3, _steps=5, cap="steps"), {"outcome": "no_solution"}, 2, sc(), host)
    assert v.unscored is None
    assert rounds.not_the_models(raw, rm(), {"outcome": "proved"}, 1, sc()) is None
    assert rounds.not_the_models(raw, rm(exit=1), {"outcome": "x", "steps": 80, "gateway_errors": 3}, 2, sc()) is None


def test_round_check_refuses_what_gets_no_fix_message() -> None:
    with pytest.raises(ValueError, match="gets no fix message"):
        rounds.round_check({"outcome": "proved"})
    with pytest.raises(ValueError, match="salvage refusal"):
        rounds.round_check({"outcome": "refused", "salvage": {"refused": {"x": 1}}})
    c = rounds.round_check(
        {
            "outcome": "refused",
            "detail": "sorry",
            "file": "neg",
            "solution": {"outcome": "refused"},
            "refused_lines": {"sorry": [3]},
            "holes": {"holes": [{"line": 3, "goal": "⊢ True"}], "timeout": False},
            "progress": {"holes_left": 1, "hole_lines": [3], "holes_prev": 2, "unchanged": False},
            "neg": {"outcome": "compile_error", "detail": "x"},
            "salvage": {"refused": {"detail": "why"}},
            "plan": {"exists": False},
            "shape": {"text": "too long"},
        }
    )
    assert c["neg"] and c["solution_outcome"] == "refused" and c["plan_missing"] and c["salvage_refused"] == "why"


def facts(role: prompts.Role = "hole") -> rounds.TaskFacts:
    return rounds.TaskFacts(role=role, slug=SLUG, preamble="", offered_imports=False, repair=False)


def test_feedback(raw: Path) -> None:
    host = RoundHost()
    p = plan_hole()
    assert rounds.feedback(raw, {"outcome": "proved"}, 1, sc(), p, facts(), host) is None
    assert (
        rounds.feedback(raw, {"outcome": "refused", "false_exit": {"verified": False}}, 1, sc(), p, facts(), host)
        is None
    )
    assert (
        rounds.feedback(raw, {"outcome": "refused", "progress": {"no_progress": True}}, 2, sc(), p, facts(), host)
        is None
    )
    write_round(raw, 1, "compile_error", "a := sorry\n")
    write_round(raw, 2, "compile_error", "a := sorry\n")
    assert rounds.feedback(raw, {"outcome": "compile_error", "detail": "x"}, 2, sc(), p, facts(), host) is None
    m = rounds.feedback(raw, {"outcome": "compile_error", "detail": "x"}, 1, sc(), p, facts(), host)
    assert m is not None and m.kind == "fix" and "error: x" in m.text
    m = rounds.feedback(
        raw,
        {"outcome": "compile_error", "detail": "x", "file": "neg"},
        1,
        sc(),
        rounds.round_plan(sc(), spec.Caps(steps=1, minutes=1, fix_rounds=1, fix_steps=1, fix_minutes=1), "outline"),
        facts("outline"),
        host,
    )
    assert m is not None


def test_mark_no_progress_and_unscore_check_error() -> None:
    p = plan_hole(fix=2)
    st: Json = {
        "final": {"scored": True, "outcome": "refused", "rounds": 2},
        "rounds": [{}, {"progress": {"no_progress": True}}],
    }
    assert rounds.mark_no_progress(st, p)
    assert st["final"] == {
        "scored": True,
        "outcome": "no-progress",
        "rounds": 2,
        "check_outcome": "refused",
        "stopped_after_round": 2,
    }
    assert not rounds.mark_no_progress(st, p) and not rounds.mark_no_progress({}, p)
    # a check error stays one, so the unscoring below finds it (a checker failure is not the model's no-progress)
    st = {
        "final": {"scored": True, "outcome": "check_error", "rounds": 2},
        "rounds": [{}, {"progress": {"no_progress": True}}],
    }
    assert not rounds.mark_no_progress(st, p) and st["final"]["outcome"] == "check_error"
    host = RoundHost()
    st = {"final": {"scored": True, "outcome": "check_error"}}
    assert rounds.unscore_check_error(st, "hole", None, host) == "check_error" and not st["final"]["scored"]
    st = {"final": {"scored": True, "outcome": "check_error"}}
    assert rounds.unscore_check_error(st, "outline", {"outcome": "check_error"}, host) is None
    assert rounds.unscore_check_error(st, "outline", None, RoundHost(env=True)) == "check_error_env"
    assert rounds.unscore_check_error({"final": {"outcome": "proved", "scored": True}}, "rest", None, host) is None
