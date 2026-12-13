# SPDX-License-Identifier: Apache-2.0
"""The check's process boundary: everything that runs Lean, behind one interface (`Lean`).

The check never starts a process itself. It asks `Lean` to

- `workspace`: make a fresh check workspace from the Lean environment (the definitions of the leaf's closure, extra
  definition modules, the Formalpedia stubs, the target modules);
- `build`: run one `lake build ...` command line in a workspace, in a jail (no network, no secrets, the workspace
  writable in `.lake` only), under a wall-clock limit and optionally a CPU-time limit per Lean process;
- `snapshot`: keep the workspace's trusted build outputs aside (Definitions, Theorems, Targets) before the model's
  file is in it;
- `kernel`: replay the compiled solution's `.olean` through the kernel against the target as compiled before the
  solution existed, in a process that never loads the solution's module.

On a runner these are the harness's jail, toolchain and kernel replay. The tests answer them from recorded Lean
outputs (`tests/check_replay.py`) or fakes, so no test needs a Lean toolchain.

Every answer is a `Run`: Lake's exit code and output. A run over its wall-clock limit raises `LeanTimeout` (with the
output so far). When the call names a log, the run's command, output and exit are appended to it in the jail's format
(`$ <cmd>`, the output, `[exit <rc>, <s>s]`), which the hole goals, the hidden-`sorry` scan and salvage read back.

This module also holds the parts of the check that read Lean's answers: the kernel replay's verdict line
(`parse_check`), CPU-limit detection, and the error lines a fix message shows.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

Kind = Literal["Sol", "Neg"]  # the solution file, or the disproof file

ALLOWED_AXIOMS = ("propext", "Classical.choice", "Quot.sound")
TRUSTED_TREES = ("Definitions", "Theorems", "Targets")
VERIFIED = "kernel-replay-v1"  # what a `proved` verdict says it rests on (check.json `verified`)


class LeanTimeout(Exception):
    """A Lean run over its wall-clock limit (the jail was killed)."""

    def __init__(self, cmd: str, timeout: float, output: str = "") -> None:
        super().__init__(f"`{cmd}` timed out after {timeout} s")
        self.cmd, self.timeout, self.output = cmd, timeout, output


@dataclass(frozen=True)
class Run:
    rc: int | None
    output: str


class Lean(Protocol):
    """What the check needs from Lean (see the module's docstring)."""

    def workspace(
        self,
        ws: Path,
        closure: list[str],
        *,
        extra: dict[str, str] | None,
        fp: dict[str, Any] | None,
        targets: dict[str, str] | None,
    ) -> list[str]:
        """A fresh workspace at `ws`: the definitions `Definitions/Def_<name>.lean` of `closure` (from the
        environment, or `extra` when it has the name), the stubs of `fp`'s Formalpedia imports, the `targets` modules
        (module name -> text). Returns the Formalpedia modules stubbed."""
        ...

    def build(self, cmd: str, ws: Path, *, timeout: float, log: Path | None, cpu_s: int | None) -> Run:
        """`cmd` (a `lake build ...` line) in workspace `ws`, jailed; `cpu_s`: each Lean process's CPU-time limit.
        Raises LeanTimeout past `timeout` seconds."""
        ...

    def snapshot(self, ws: Path) -> None:
        """The workspace's trusted build outputs (TRUSTED_TREES) copied aside, for the kernel replay. Raises OSError
        when they cannot be read safely (a symlink where a build output should be)."""
        ...

    def kernel(
        self,
        ws: Path,
        *,
        module: str,
        decl: str,
        target: str,
        target_module: str,
        mark: str,
        allowed: tuple[str, ...],
        timeout: float,
        cpu_s: int | None,
        log: Path | None,
    ) -> Run:
        """The kernel replay of `module`'s compiled `decl` against `target` (compiled in `target_module` before the
        solution), allowing the axioms `allowed`; prints `<mark>_OK ...` or `<mark>_FAIL <reason>: ...`. Raises
        LeanTimeout, or OSError / ValueError when the compiled solution cannot be read."""
        ...


def cpu_limited(cmd: str, cpu_s: int | None) -> str:
    """`cmd` under a CPU-time limit per process, as the jail's log shows it (`ulimit -t`), or as it is."""
    return f"ulimit -t {int(cpu_s)}; {cmd}" if cpu_s else cmd


# A Lean process over its CPU limit is killed: Lake says "Lean exited with code 137", bash "Killed" (152 and "CPU time
# limit exceeded" for SIGXCPU). An out-of-memory kill looks the same; under the limit both are a resource failure.
_XCPU = re.compile(
    r"Lean exited with (?:code (?:137|152)|signal (?:9|24))\b|CPU time limit exceeded|^bash: line \d+: +\d+ Killed",
    re.M,
)


def cpu_exceeded(output: str, rc: int | None = None) -> bool:
    """Whether a run under a CPU limit ended because a process hit the limit."""
    return rc in (137, 152) or bool(_XCPU.search(output or ""))


def trusted_modules(ws: Path) -> list[str]:
    """The workspace's own modules that are built before the solution: the definitions, the Formalpedia stubs and the
    target."""
    return [f"{d}.{p.stem}" for d in TRUSTED_TREES for p in sorted((ws / d).glob("*.lean")) if (ws / d).is_dir()]


def new_mark(prefix: str = "P2M") -> str:
    """A mark for one check: the prefix and a random nonce, made after the solution compiled, so nothing in it can
    know the mark and print it."""
    return f"{prefix}_{secrets.token_hex(8)}"


_ERROR_LINE = re.compile(r"(?m)^(?:\S+:\d+:\d+:\s*)?error\b")

KernelReason = Literal["type_mismatch", "axioms", "not_theorem", "no_solution", "not_allowed"]


@dataclass(frozen=True)
class KernelVerdict:
    ok: bool
    same_expr: bool = False
    axioms: tuple[str, ...] = ()
    reason: str | None = None  # the failure line's reason (None: no failure line, the replay did not run)
    detail: str | None = None


def parse_check(output: str, mark: str, rc: int | None) -> KernelVerdict:
    """The kernel replay's verdict: ok only when the run exited 0, printed no error, and its success line stands on
    its own (the harness's `lean.axioms.parse_check`)."""
    m = re.escape(mark)
    fail = re.search(m + r"_FAIL (\w+): ?(.*)", output)
    ok = re.findall(
        r"(?m)^(?:\S+:\d+:\d+:\s*(?:info:\s*)?)?" + m + r"_OK same_expr=(true|false) axioms=\[([^\]\n]*)\]\s*$", output
    )
    if rc == 0 and not _ERROR_LINE.search(output) and not fail and len(ok) == 1:
        same, axs = ok[0]
        return KernelVerdict(True, same == "true", tuple(a.strip() for a in axs.split(",") if a.strip()))
    return KernelVerdict(False, reason=fail.group(1) if fail else None, detail=fail.group(2) if fail else None)


def unwrap_ok(output: str, mark: str) -> str:
    """The success line on one line again: Lean wraps a long message, and with a Formalpedia theorem's name among the
    axioms `axioms=[...]` can span lines. Only the list inside our own OK message is joined."""
    return re.sub(
        re.escape(mark) + r"_OK same_expr=(true|false) axioms=\[([^\]]*)\]",
        lambda m: f"{mark}_OK same_expr={m.group(1)} axioms=[{' '.join(m.group(2).split())}]",
        output,
    )


def errors_from(output: str, limit: int = 5, *, fail: bool = False) -> str:
    """The first `limit` lines of `output` that mention an error (with `fail`, also our replay's `_FAIL` lines),
    joined with ` | `: a verdict's detail."""
    return " | ".join([line for line in output.splitlines() if "error" in line or (fail and "_FAIL" in line)][:limit])


def lean_errors(log: str, ws: Path | None = None, limit: int = 40) -> list[str]:
    """The first `limit` lines of Lean's output from the first error on, without the log's own lines (the command,
    traces, successful builds) and with the check workspace's path removed."""
    out: list[str] = []
    started = False
    for line in log.splitlines():
        if line.startswith(("$ ", "trace:", "✔", "[exit ")) or (not line.strip() and not started):
            continue
        if not started and "error" in line:
            started = True
        if started:
            out.append(line.replace(f"{ws}/", "") if ws else line)
            if len(out) >= limit:
                break
    return out


def read_log(path: Path) -> str:
    return path.read_text(errors="replace") if path.exists() else ""
