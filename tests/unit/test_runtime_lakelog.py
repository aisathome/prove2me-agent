# SPDX-License-Identifier: Apache-2.0
"""Lake's output rebuilt (runtime/check/lakelog.py): Lean's `--json` messages as Lake logs them, a compile's log, the
job lines, the end of a build, and the build logs Lake keeps in a module's `.trace`. The expected texts are Lake
4.33's own (the shapes recorded from runner builds); the golden test (test_runtime_lean_direct.py) compares whole
builds with Lake's."""

from __future__ import annotations

import json
from typing import Any

import pytest

from prove2me_agent.runtime.check import lakelog as LL

REL = "Solutions/Sol_x.lean"
CMD = ".> LEAN_PATH=/ws/.lake/build/lib/lean /opt/elan/toolchains/t/bin/lean /ws/Solutions/Sol_x.lean --json"


def msg(data: str, severity: str = "error", line: int = 3, col: int = 2, **over: Any) -> str:
    m = {
        "caption": "",
        "data": data,
        "endPos": {"column": col + 1, "line": line},
        "fileName": "/ws/Solutions/Sol_x.lean",
        "isSilent": False,
        "keepFullRange": False,
        "kind": "[anonymous]",
        "pos": {"column": col, "line": line},
        "severity": severity,
        **over,
    }
    return json.dumps(m, ensure_ascii=False)


def test_a_message_as_lake_logs_it() -> None:
    m = LL.serial_message(msg("unsolved goals\n⊢ False\n"))
    assert m is not None
    assert LL.message_entry(m, REL) == LL.Entry("error", "Solutions/Sol_x.lean:3:2: unsolved goals\n⊢ False")
    w = LL.serial_message(msg("  declaration uses `sorry`", "warning", 5, 8))
    assert w is not None and LL.message_entry(w, REL) == LL.Entry("warning", f"{REL}:5:8: declaration uses `sorry`")
    i = LL.serial_message(msg("hi\n", "information", 7, 0, caption=" trace "))
    assert i is not None and LL.message_entry(i, REL) == LL.Entry("info", f"{REL}:7:0: trace:\nhi")
    s = LL.serial_message(msg("quiet", isSilent=True))
    assert s is not None and LL.message_entry(s, REL) is None


@pytest.mark.parametrize(
    "line",
    [
        "",
        "not json",
        "[1, 2]",
        msg("x", "fatal"),
        msg("x").replace('"isSilent": false', '"isSilent": 0'),
        msg("x").replace('"line": 3', '"line": -3'),
        msg("x").replace('"line": 3', '"line": NaN'),
        json.dumps({"data": "x"}),
    ],
)
def test_lines_that_are_not_messages(line: str) -> None:
    assert LL.serial_message(line) is None


def test_compile_log_in_lakes_order() -> None:
    out = "\n".join([msg("first", "warning", 2, 0), "raw text", "", msg("second", "information", 4, 1), ""])
    log = LL.compile_log(CMD, out + "\n", "  panic!\n", 1, REL)
    assert [e.text() for e in log] == [
        f"trace: {CMD}",
        f"warning: {REL}:2:0: first",
        # Lake keeps the other stdout text and logs it again before each later message and at the end
        "info: stdout:\nraw text\n\n",
        f"info: {REL}:4:1: second",
        "info: stdout:\nraw text\n\n\n\n",  # (the empty lines after it are Lake's text too)
        "info: stderr:\npanic!",
        "error: Lean exited with code 1",
    ]
    assert LL.compile_log(CMD, "", "", 0, REL) == [LL.Entry("trace", CMD)]
    assert LL.compile_log(CMD, "\n\n", "", 152, REL)[-1] == LL.Entry("error", "Lean exited with code 152")


def test_command_line() -> None:
    assert LL.command_line([("LEAN_PATH", "/a:/b"), ("PATH", "/bin")], ["lean", "f.lean"]) == (
        ".> LEAN_PATH=/a:/b PATH lean f.lean"
    )


@pytest.mark.parametrize(
    ("ms", "want"),
    [
        (0, "0ms"),
        (999, "999ms"),
        (1000, "1000ms"),
        (2950, "2.0s"),
        (4610, "4.6s"),
        (10000, "10.0s"),
        (10001, "10s"),
        (67400, "67s"),
    ],
)
def test_format_time(ms: int, want: str) -> None:
    assert LL.format_time(ms) == want


def test_a_failed_build() -> None:
    log = LL.compile_log(CMD, msg("Unknown identifier `x`") + "\n", "", 1, REL)
    rc, out = LL.build_output([LL.Job("Solutions.Sol_x", "build", log, 3400)])
    assert rc == 1
    assert out == (
        "✖ [1/1] Building Solutions.Sol_x (3.4s)\n"
        f"trace: {CMD}\n"
        f"error: {REL}:3:2: Unknown identifier `x`\n"
        "error: Lean exited with code 1\n"
        "Some required targets logged failures:\n"
        "- Solutions.Sol_x\n"
        "error: build failed\n"
    )


def test_a_built_module_and_its_replayed_imports() -> None:
    dep = [LL.Entry("trace", ".> lean dep"), LL.Entry("warning", "Definitions/Def_a.lean:3:4: name check\n\nNote: x")]
    quiet = [LL.Entry("trace", ".> lean quiet")]
    built = LL.compile_log(CMD, msg("done", "information", 9, 0) + "\n", "", 0, REL)
    jobs = [
        LL.Job("Definitions.Def_a", "replay", dep),
        LL.Job("Definitions.Def_b", "replay", quiet),
        LL.Job("Solutions.Sol_x", "build", built, 2700),
    ]
    rc, out = LL.build_output(jobs)
    assert rc == 0
    assert out == (
        "⚠ [1/3] Replayed Definitions.Def_a\n"
        "warning: Definitions/Def_a.lean:3:4: name check\n\nNote: x\n"
        "ℹ [3/3] Built Solutions.Sol_x (2.7s)\n"
        f"info: {REL}:9:0: done\n"
        "Build completed successfully (3 jobs).\n"
    )
    clean = LL.build_output([LL.Job("Solutions.Sol_x", "build", [LL.Entry("trace", CMD)], 4600)])
    assert clean == (0, "✔ [1/1] Built Solutions.Sol_x (4.6s)\nBuild completed successfully (1 job).\n")
    assert LL.build_output([]) == (0, "Nothing to build.\n")
    assert LL.build_output([LL.Job("Definitions.Def_b", "replay", quiet)]) == (
        0,
        "Build completed successfully (1 job).\n",
    )


def test_a_build_stopped_before_its_module_ended() -> None:
    dep = [LL.Entry("warning", "Definitions/Def_a.lean:3:4: w")]
    jobs = [LL.Job("Definitions.Def_a", "replay", dep), LL.Job("Solutions.Sol_x", "build", [])]
    assert LL.build_output(jobs, finished=False) == (
        1,
        "⚠ [1/2] Replayed Definitions.Def_a\nwarning: Definitions/Def_a.lean:3:4: w\n",
    )
    assert LL.build_output([LL.Job("Solutions.Sol_x", "build", [])], finished=False) == (1, "")


def test_a_failed_replay_shows_its_whole_log() -> None:
    log = [LL.Entry("trace", "cmd"), LL.Entry("error", "Definitions/Def_a.lean:1:0: bad")]
    rc, out = LL.build_output([LL.Job("Definitions.Def_a", "replay", log)])
    assert rc == 1 and out.startswith("✖ [1/1] Replaying Definitions.Def_a\ntrace: cmd\nerror: ")


def test_trace_log() -> None:
    t = {"log": [{"level": "trace", "message": "cmd"}, {"level": "warning", "message": "w"}], "depHash": "1"}
    assert LL.trace_log(json.dumps(t)) == [LL.Entry("trace", "cmd"), LL.Entry("warning", "w")]
    assert LL.trace_log(json.dumps({"log": []})) == []
    for bad in (
        "",
        "[]",
        '{"log": 1}',
        '{"log": [1]}',
        '{"log": [{"level": "loud", "message": "m"}]}',
        '{"log": [{"level": "info", "message": 1}]}',
    ):
        assert LL.trace_log(bad) is None
