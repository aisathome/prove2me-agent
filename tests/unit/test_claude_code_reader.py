# SPDX-License-Identifier: Apache-2.0
"""The Claude Code reader against a fake `claude` command on PATH: the real command is never run."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.selection import readers
from prove2me_agent.selection.config import ClaudeCodeConfig

BATCH = (
    readers.SEP
    + "\nNAME: P.a\nTITLE: t\nNL: x\nPREAMBLE+STATEMENT:\ntheorem a : True := sorry\n"
    + readers.SEP
    + "\nNAME: P.b\nTITLE: t\nNL: y\nPREAMBLE+STATEMENT:\ntheorem b : True := sorry\n"
)
READING = {"signals": ["finite", "short_chain", "standard"], "note": "confirmed", "trivial": False}

FAKE = """#!{python}
import json, os, sys
log, script = os.environ["FAKE_CLAUDE_LOG"], os.environ["FAKE_CLAUDE_SCRIPT"]
with open(log, "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "stdin": sys.stdin.read(), "cwd": os.getcwd(),
                        "api_key": "ANTHROPIC_API_KEY" in os.environ}}) + "\\n")
n = sum(1 for _ in open(log))
answers = json.load(open(script))
a = answers[min(n, len(answers)) - 1]
sys.stdout.write(json.dumps(a["out"]) if "out" in a else a.get("raw", ""))
sys.stderr.write(a.get("err", ""))
sys.exit(a.get("code", 0))
"""


def result(text: str, **kw: Any) -> dict[str, Any]:
    return {"out": {"type": "result", "subtype": "success", "is_error": False, "result": text, **kw}}


Fake = tuple[Callable[..., None], Callable[[], list[Any]]]


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    """A fake `claude` on PATH; returns (set the answers, read the calls)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "claude"
    exe.write_text(FAKE.format(python=sys.executable))
    exe.chmod(0o755)
    log, script = tmp_path / "calls.jsonl", tmp_path / "answers.json"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_SCRIPT", str(script))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-reach-the-command")
    for v in readers.CI_VARS:
        monkeypatch.delenv(v, raising=False)

    def answers(*xs: Any) -> None:
        script.write_text(json.dumps(list(xs)))

    def calls() -> list[Any]:
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    return answers, calls


def test_it_refuses_an_automated_environment_unless_local(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(readers.ReaderUnavailable, match=r"no terminal is attached.*--local"):
        readers.ClaudeCodeReader(tty=False)
    monkeypatch.setenv("CI", "true")
    with pytest.raises(readers.ReaderUnavailable, match="CI is set"):
        readers.ClaudeCodeReader(tty=True)
    assert readers.ClaudeCodeReader(local=True).name == "claude-code"
    monkeypatch.delenv("CI")
    assert readers.ClaudeCodeReader(tty=True).exe.endswith("/claude")


def test_a_batch_is_one_headless_call_with_the_prompt_on_stdin(fake: Fake) -> None:
    answers, calls = fake
    answers(result("Here it is:\n```json\n" + json.dumps({"P.a": READING, "P.b": READING}) + "\n```"))
    r = readers.ClaudeCodeReader(model="opus", effort="max", local=True)
    out = r.read("check", BATCH, ["P.a", "P.b"])
    assert set(out) == {"P.a", "P.b"} and out["P.a"].get("note") == "confirmed" and r.unreadable == {}
    (c,) = calls()
    assert c["argv"] == [
        "-p",
        "--output-format",
        "json",
        "--model",
        "opus",
        "--effort",
        "max",
        "--tools",
        "",
        "--no-session-persistence",
    ]
    assert "Check reading" in c["stdin"] and "NAME: P.b" in c["stdin"] and "## Signals" in c["stdin"]
    assert not c["api_key"] and Path(c["cwd"]).name.startswith("p2m-reader-")
    assert r.requests == {"check": 1}


def test_bad_entries_are_asked_once_more_then_unreadable(fake: Fake) -> None:
    answers, calls = fake
    answers(
        result(json.dumps({"P.a": READING, "P.b": {"signals": ["easy"]}})),
        result(json.dumps({"P.b": {"signals": "finite"}})),
    )
    r = readers.ClaudeCodeReader(local=True)
    out = r.read("check", BATCH, ["P.a", "P.b"])
    assert list(out) == ["P.a"] and "unreadable after one repair" in r.unreadable["P.b"]
    second = calls()[1]["stdin"]
    assert "NAME: P.b" in second and "NAME: P.a" not in second and r.repairs == {"check": 1}
    answers(result("no json"), result(json.dumps({"P.a": READING, "P.b": READING})))
    assert set(readers.ClaudeCodeReader(local=True).read("check", BATCH, ["P.a", "P.b"])) == {"P.a", "P.b"}


def test_a_failed_command_stops_the_run(fake: Fake) -> None:
    answers, _ = fake
    answers({"out": {"type": "result", "is_error": True, "result": "Claude usage limit reached"}, "code": 1})
    with pytest.raises(readers.ReaderUnavailable, match="usage limit"):
        readers.ClaudeCodeReader(local=True).read("check", BATCH, ["P.a"])
    answers({"raw": "", "err": "boom", "code": 2})
    with pytest.raises(readers.ReaderUnavailable, match=r"exit 2.*boom"):
        readers.ClaudeCodeReader(local=True).read("check", BATCH, ["P.a"])


def test_no_command_on_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(readers.ReaderUnavailable, match="no `claude` command"):
        readers.ClaudeCodeReader(local=True)


def test_by_role_puts_qwen_first_and_claude_code_on_checks(fake: Fake) -> None:
    answers, calls = fake
    answers(result(json.dumps({"P.b": READING})))

    class FirstFake(readers.RecordedReader):
        name = "qwen"

    first = FirstFake({"P.a": {"signals": ["finite"], "note": "n"}})
    r = readers.ByRole(first, readers.ClaudeCodeReader(local=True))
    assert r.name == "qwen/claude-code"
    assert readers.label(r, "first") == "qwen-first" and readers.label(r, "check") == "claude-code-check"
    assert set(r.read("first", BATCH, ["P.a"])) == {"P.a"} and calls() == []
    assert set(r.read("check", BATCH, ["P.b"])) == {"P.b"} and len(calls()) == 1
    assert r.requests == {"first": 1, "check": 1}
    assert r.stats()["check"]["backend"] == "claude-code"
    rr = readers.RecordedReader({})
    assert readers.for_roles("recorded", "recorded", {}) is not rr and readers.label(rr, "check") == "recorded-check"


def test_for_roles_builds_the_configured_backends(fake: Fake) -> None:
    from prove2me_agent.selection.config import QwenConfig

    r = readers.for_roles(
        "qwen",
        "claude-code",
        qwen=QwenConfig(),
        claude=ClaudeCodeConfig(model="m", effort="low"),
        api_key="k",
        local=True,
    )
    assert isinstance(r, readers.ByRole)
    assert isinstance(r.roles["first"], readers.QwenReader) and r.roles["first"].cfg.thinking["first"] == "budget1k"
    cc = r.roles["check"]
    assert isinstance(cc, readers.ClaudeCodeReader) and (cc.model, cc.effort) == ("m", "low")
