# SPDX-License-Identifier: Apache-2.0
"""A fake of the check's Lean interface (`runtime.check.lean.Lean`) for the unit tests: no toolchain, no process.

It answers from the text a command compiles, by rules a test can read:

- a build of the trusted modules succeeds (unless `trusted_fails`);
- a build of a solution file fails with an `unknown identifier` error at each line that has the token `BAD`, prints
  "declaration uses 'sorry'" at each `theorem` whose block has a `sorry` (or `apply?`), and succeeds otherwise; a file
  with `SLOW` times out, one with `CPU` exceeds its CPU limit;
- the outline's stand-in copy prints, at each stand-in, its marker and the next statement of `sigs`;
- the holes' copy prints a goal at each stand-in;
- the pre-pass's file closes the tactics named in `closes` (each tactic block without one of them has an error), and
  `exact?`'s block prints its suggestion; plausible's file finds a counterexample when `counterexample` is set;
- the kernel replay passes a file without `sorry`, fails `axioms: [sorryAx]` with one, and `type_mismatch` with the
  token `WRONG`.

Every run is appended to its log in the jail's format, as on a runner.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prove2me_agent.runtime.check.lean import LeanTimeout, Run, cpu_limited

STANDIN = "aisathome_hole"
HOLE = "p2m_hole"


@dataclass
class FakeLean:
    sigs: list[str] = field(default_factory=list[str])  # the statements the stand-in copy extracts, in order
    closes: set[str] = field(default_factory=set[str])  # the pre-pass tactics that close their statement
    suggestion: str = "exact Nat.le_refl _"  # `exact?`'s "Try this"
    counterexample: bool = False
    trusted_fails: bool = False
    calls: list[str] = field(default_factory=list[str])
    workspaces: list[Path] = field(default_factory=list[Path])

    def workspace(
        self,
        ws: Path,
        closure: list[str],
        *,
        extra: dict[str, str] | None,
        fp: dict[str, Any] | None,
        targets: dict[str, str] | None,
    ) -> list[str]:
        if ws.exists():
            shutil.rmtree(ws)
        (ws / "Solutions").mkdir(parents=True)
        (ws / "Definitions").mkdir(exist_ok=True)
        for name in closure:
            (ws / "Definitions" / f"Def_{name}.lean").write_text((extra or {}).get(name, ""))
        for mod, text in (targets or {}).items():
            p = ws / (mod.replace(".", "/") + ".lean")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.workspaces.append(ws)
        imports: list[dict[str, Any]] = (fp or {}).get("imports") or []
        return [str(i["module"]) for i in imports]

    def _log(self, log: Path | None, cmd: str, out: str, rc: int | None, timed_out: bool = False) -> None:
        if log is None:
            return
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(f"$ {cmd}\n{out}\n[exit {rc}, 0s{', timed out' if timed_out else ''}]\n")

    def build(self, cmd: str, ws: Path, *, timeout: float, log: Path | None, cpu_s: int | None) -> Run:
        self.calls.append(cmd)
        m = re.search(r"lake build (Solutions\.\S+)$", cmd)
        if not m:
            rc = 1 if self.trusted_fails else 0
            out = "error: Definitions/Def_x.lean:1:0: unknown constant" if rc else "Build completed successfully."
            self._log(log, cmd, out, rc)
            return Run(rc, out)
        rel = m.group(1).replace(".", "/") + ".lean"
        text = (ws / rel).read_text()
        if "SLOW" in text:
            self._log(log, cpu_limited(cmd, cpu_s), "", None, True)
            raise LeanTimeout(cmd, timeout, "")
        if "CPU" in text and cpu_s:
            out = "error: Lean exited with code 152"
            self._log(log, cpu_limited(cmd, cpu_s), out, 152)
            return Run(152, out)
        if STANDIN in text:
            out = self._extract(text, rel)
        elif "set_option maxHeartbeats" in text and "example" in text:
            out = self._prepass(text, rel)
        else:
            out = self._plain(text, rel)
        rc = 1 if re.search(r"(?m)^error:", out) else 0
        self._log(log, cpu_limited(cmd, cpu_s), out, rc)
        return Run(rc, out)

    def _plain(self, text: str, rel: str) -> str:
        lines: list[str] = []
        for n, line in enumerate(text.splitlines(), 1):
            for mt in re.finditer(r"\bBAD\b", line):
                lines.append(f"error: {rel}:{n}:{mt.start()}: unknown identifier 'BAD'")
        for n, line in enumerate(text.splitlines(), 1):
            if HOLE in line and not line.lstrip().startswith(("syntax", "macro_rules", "--")):
                col = line.index(HOLE)
                lines.append(f"info: {rel}:{n}:{col}: x : ℕ\n⊢ x = x")
        for start, block in _theorems(text):
            if re.search(r"\bsorry\b|apply\?", block):
                lines.append(f"warning: {rel}:{start}:8: declaration uses 'sorry'")
        return "\n".join(lines)

    def _extract(self, text: str, rel: str) -> str:
        lines: list[str] = []
        k = 0
        for n, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith(("syntax", "macro_rules", "--", "set_option")):
                continue
            for mt in re.finditer(STANDIN, line):
                sig = self.sigs[k] if k < len(self.sigs) else "(x : ℕ) : x = x"
                k += 1
                pos = "term" if line[: mt.start()].rstrip().endswith(":=") else "tactic"
                lines.append(f"info: {rel}:{n}:{mt.start()}: aisathome_hole:{pos}")
                lines.append(f"info: {rel}:{n}:{mt.start()}: theorem aisathome_extracted {sig} := sorry")
        return "\n".join(lines + [e for e in self._plain(text, rel).splitlines() if e.startswith("error")])

    def _prepass(self, text: str, rel: str) -> str:
        lines: list[str] = []
        src = text.splitlines()
        for n, line in enumerate(src, 1):
            if not line.startswith("set_option maxHeartbeats"):
                continue
            body = src[n] if n < len(src) else ""
            tac = body.rsplit(" by ", 1)[-1].strip() if " by " in body else ""
            j = n + 1
            while j < len(src) and src[j].strip() and not src[j].startswith("set_option"):
                tac = src[j].strip()
                j += 1
            if tac == "plausible":
                if self.counterexample:
                    lines.append(f"error: {rel}:{n + 1}:0: Found a counter-example!\nx := 0")
                continue
            if tac == "exact?" and "exact?" in self.closes:
                lines.append(f"info: {rel}:{n + 1}:0: Try this: {self.suggestion}")
                continue
            if tac not in self.closes:
                lines.append(f"error: {rel}:{n + 1}:0: {tac} failed")
        return "\n".join(lines)

    def snapshot(self, ws: Path) -> None:
        if (ws / "SNAPSHOT_FAILS").exists():
            raise OSError("a symlink where a build output should be")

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
        cmd = f"lean --run replay.lean {target} {decl} {target_module} {mark}"
        self.calls.append(cmd)
        text = (ws / (module.replace(".", "/") + ".lean")).read_text()
        if "KTIMEOUT" in text:
            raise LeanTimeout(cmd, timeout, "")
        if "UNREADABLE" in text:
            raise OSError("not a regular file")
        if "WRONG" in text:
            out, rc = f"{mark}_FAIL type_mismatch: solution : False", 1
        elif "ODD" in text:
            out, rc = f"{mark}_FAIL something_new: ?", 1
        elif "NOTALLOWED" in text:
            out, rc = f"{mark}_FAIL not_allowed: Lean.ofReduceBool", 1
        elif re.search(r"\bsorry\b|apply\?", text):
            out, rc = f"{mark}_FAIL axioms: [sorryAx]", 1
        else:
            axioms = ", ".join(a for a in allowed if a != "Quot.sound")
            out, rc = f"{mark}_OK same_expr=true axioms=[{axioms}]", 0
        self._log(log, cmd, out, rc)
        return Run(rc, out)


def _theorems(text: str) -> list[tuple[int, str]]:
    """(line, block) of each top-level theorem or lemma: from its keyword to the next top-level declaration."""
    lines = text.splitlines()
    out: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        if re.match(r"(theorem|lemma)\s", line):
            j = i + 1
            while j < len(lines) and not re.match(r"(theorem|lemma|def|example|end|namespace)\b", lines[j]):
                j += 1
            out.append((i + 1, "\n".join(lines[i:j])))
    return out
