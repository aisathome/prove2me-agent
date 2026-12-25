# SPDX-License-Identifier: Apache-2.0
"""Lake's output for a build, written by us: what `lake build` prints when it compiles one module or finds its modules
up to date, from Lean's own `--json` output and the build logs Lake keeps in each module's `.trace`.

The check's direct builds (`lean_env.LeanHost.direct_build`) run Lean the way Lake runs it and skip Lake's walk over
the environment's ~8,700 Mathlib modules (several CPU-seconds per build, before any proof work). Everything that reads
a build's output (the verdict's detail, the fix message's errors, the hole goals, the hidden-`sorry` scan, salvage)
reads Lake's format, so the output is rebuilt here line for line as Lake 4.33 (Lean v4.33.1) prints it without a
terminal (`lake/Lake/Build/Run.lean` `reportJob`, `Build/Actions.lean` `compileLeanModule`, `Util/Log.lean`):

- a job's line `<icon> [<n>/<total>] <verb> <module>` (and ` (<time>)` for a build), then its log when it has output:
  every entry of a failed job (its `trace:` command line too), the `info` entries and up of one that did not fail;
- a compile's log: the command line (`trace:`), each Lean message as `<level>: <file>:<line>:<col>: <text>`, Lean's
  other output (`info: stdout:` / `info: stderr:`), and `error: Lean exited with code <n>`;
- the end: `Build completed successfully (<n> jobs).`, or the failed targets and `error: build failed`.

Two things differ from Lake's own output and are read by nothing: the job numbers (Lake counts every Mathlib module,
we count the jobs we print) and the order of the replayed modules (Lake's is the order its jobs finish in).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, cast

Level = Literal["trace", "info", "warning", "error"]
LEVELS: tuple[Level, ...] = ("trace", "info", "warning", "error")  # Lake's order
_RANK: dict[Level, int] = {lv: i for i, lv in enumerate(LEVELS)}
_ICON: dict[Level, str] = {"trace": "ℹ", "info": "ℹ", "warning": "⚠", "error": "✖"}
_SEVERITY: dict[str, Level] = {"information": "info", "warning": "warning", "error": "error"}
WS = " \t\r\n"  # Lean's `Char.isWhitespace`, what `String.trimAscii` drops


@dataclass(frozen=True)
class Entry:
    """One entry of a Lake job's log."""

    level: Level
    message: str

    def text(self) -> str:
        return f"{self.level}: {self.message}"


def _is_pos(v: object) -> bool:
    if not isinstance(v, dict):
        return False
    d = cast(dict[str, Any], v)
    return all(isinstance(d.get(k), int) and not isinstance(d.get(k), bool) and d[k] >= 0 for k in ("line", "column"))


def serial_message(line: str) -> dict[str, Any] | None:
    """A line of Lean's `--json` output read as a message (Lean's `SerialMessage`), or None when it is not one (Lake
    then keeps the line as other output)."""
    try:
        v = json.loads(line, parse_constant=_no_constant)
    except ValueError:
        return None
    if not isinstance(v, dict):
        return None
    m = cast(dict[str, Any], v)
    if not (
        isinstance(m.get("fileName"), str)
        and _is_pos(m.get("pos"))
        and (m.get("endPos") is None or _is_pos(m.get("endPos")))
        and isinstance(m.get("keepFullRange"), bool)
        and m.get("severity") in _SEVERITY
        and isinstance(m.get("isSilent"), bool)
        and isinstance(m.get("caption"), str)
        and isinstance(m.get("data"), str)
        and isinstance(m.get("kind"), str)
    ):
        return None
    return m


def _no_constant(name: str) -> object:
    raise ValueError(f"not JSON: {name}")


def message_entry(m: dict[str, Any], rel: str) -> Entry | None:
    """Lake's entry for one Lean message about the module's file `rel` (`LogEntry.ofSerialMessage`, the file name
    replaced by `rel` as `compileLeanModule` does); None for a silent message, which Lake does not log."""
    if m["isSilent"]:
        return None
    caption, data = str(m["caption"]).strip(WS), str(m["data"]).strip(WS)
    text = f"{caption}:\n{data}" if caption else data
    pos = m["pos"]
    return Entry(_SEVERITY[m["severity"]], f"{rel}:{pos['line']}:{pos['column']}: {text}")


def command_line(env: Iterable[tuple[str, str]], argv: list[str]) -> str:
    """The `trace:` entry of a process Lake runs (`mkCmdLog`, no working directory given)."""
    envs = "".join("PATH " if k == "PATH" else f"{k}={v} " for k, v in env)
    return f".> {envs}{' '.join(argv)}"


def compile_log(cmd: str, stdout: str, stderr: str, rc: int, rel: str) -> list[Entry]:
    """The log of Lake's job compiling `rel` (`compileLeanModule`): the command line, Lean's messages in order (and
    any other stdout text, which Lake logs again before each later message, as it does), stderr, the exit code."""
    out = [Entry("trace", cmd)]
    if stdout:
        txt = ""
        for ln in stdout.split("\n"):
            m = serial_message(ln)
            if m is not None:
                if txt:
                    out.append(Entry("info", f"stdout:\n{txt}"))
                e = message_entry(m, rel)
                if e is not None:
                    out.append(e)
            elif not (txt == "" and ln == ""):
                txt += ln + "\n"
        if txt:
            out.append(Entry("info", f"stdout:\n{txt}"))
    if stderr:
        out.append(Entry("info", f"stderr:\n{stderr.strip(WS)}"))
    if rc != 0:
        out.append(Entry("error", f"Lean exited with code {rc}"))
    return out


def trace_log(trace: str) -> list[Entry] | None:
    """The build log a module's `.trace` keeps (Lake's `log`), or None when the file is not one Lake wrote."""
    try:
        d = json.loads(trace, parse_constant=_no_constant)
    except ValueError:
        return None
    if not isinstance(d, dict) or not isinstance(cast(dict[str, Any], d).get("log"), list):
        return None
    out: list[Entry] = []
    for e in cast(list[Any], cast(dict[str, Any], d)["log"]):
        if not isinstance(e, dict):
            return None
        ed = cast(dict[str, Any], e)
        lv, msg = ed.get("level"), ed.get("message")
        level: list[Level] = [x for x in LEVELS if x == lv]
        if not level or not isinstance(msg, str):
            return None
        out.append(Entry(level[0], msg))
    return out


def format_time(ms: int) -> str:
    """A job's time as Lake shows it (`reportJob.formatTime`)."""
    if ms > 10000:
        return f"{ms // 1000}s"
    if ms > 1000:
        return f"{ms // 1000}.{(ms + 50) // 100 % 10}s"
    return f"{ms}ms"


Action = Literal["build", "replay"]


@dataclass(frozen=True)
class Job:
    caption: str  # the module
    action: Action
    log: list[Entry]
    ms: int = 0  # the build's time (a replay has none)

    @property
    def failed(self) -> bool:
        return any(e.level == "error" for e in self.log)

    def shown(self) -> bool:
        """Lake prints a build's line always, a replay's only when its log has something to show."""
        return self.action == "build" or self.failed or self._has_output()

    def _has_output(self) -> bool:
        return self.failed or any(_RANK[e.level] >= _RANK["info"] for e in self.log)

    def lines(self, no: int, total: int) -> list[str]:
        failed = self.failed
        has_output = self._has_output()
        icon = _ICON[LEVELS[max(_RANK[e.level] for e in self.log)]] if has_output else "✔"
        match self.action:
            case "build":
                verb = "Building" if failed else "Built"
            case "replay":
                verb = "Replaying" if failed else "Replayed"
        time = f" ({format_time(self.ms)})" if self.ms > 0 else ""
        out = [f"{icon} [{no}/{total}] {verb} {self.caption}{time}"]
        if has_output:
            least = _RANK["trace"] if failed else _RANK["info"]
            out += [e.text() for e in self.log if _RANK[e.level] >= least]
        return out


def build_output(jobs: list[Job], *, finished: bool = True) -> tuple[int, str]:
    """(Lake's exit code, its output) for a `lake build` whose jobs are `jobs`, in the order they end (each job counted,
    printed only when Lake prints it); `finished` False: the build was stopped before its last job ended, so only the
    jobs before it are printed, as Lake had printed them by then."""
    total = len(jobs)
    lines: list[str] = []
    for i, j in enumerate(jobs if finished else jobs[:-1], 1):
        if j.shown():
            lines += j.lines(i, total)
    if not finished:
        return 1, "".join(x + "\n" for x in lines)
    failures = [j.caption for j in jobs if j.failed]
    if failures:
        lines += ["Some required targets logged failures:", *(f"- {c}" for c in failures), "error: build failed"]
        return 1, "".join(x + "\n" for x in lines)
    lines.append(
        "Nothing to build."
        if total == 0
        else f"Build completed successfully ({'1 job' if total == 1 else f'{total} jobs'})."
    )
    return 0, "".join(x + "\n" for x in lines)
