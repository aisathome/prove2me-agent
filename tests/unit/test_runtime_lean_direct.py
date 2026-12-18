# SPDX-License-Identifier: Apache-2.0
"""The direct build (runtime/lean_env.py `LeanHost.direct_build`, runtime/check/lakelog.py): the golden builds
recorded with Lean and Lake (tests/fixtures/lakelog/golden.json) answered again through the direct build with the jail
faked, against Lake's own answers: the same output (job numbers, times and the order of replayed modules aside), the
same verdict and the same texts the check derives from it; and the cases it leaves to Lake."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness.host import Host
from aisathome_harness.lean.toolchain import LeanToolchain
from aisathome_harness.sandbox import jail as HJ

from prove2me_agent.runtime import config
from prove2me_agent.runtime import lean_env as LE
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.check.lean import LeanTimeout, Run
from prove2me_agent.runtime.holes import assemble as HA
from prove2me_agent.runtime.holes import record as HR
from prove2me_agent.runtime.holes import text as H

Json = dict[str, Any]
GOLDEN: Json = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "lakelog" / "golden.json").read_text())
CASES: list[Json] = GOLDEN["cases"]
MOD, REL = "Solutions.Sol_g", "Solutions/Sol_g.lean"
TC = "leanprover--lean4---v4.33.1"
# what Lake ran on a runner (a recorded check's `trace:` line, the module's name aside)
RUNNER_TRACE = (
    "trace: .> LEAN_PATH=/ws/.lake/packages/Cli/.lake/build/lib/lean:/ws/.lake/packages/batteries/.lake/build/lib/lean:"
    "/ws/.lake/packages/Qq/.lake/build/lib/lean:/ws/.lake/packages/aesop/.lake/build/lib/lean:"
    "/ws/.lake/packages/proofwidgets/.lake/build/lib/lean:/ws/.lake/packages/importGraph/.lake/build/lib/lean:"
    "/ws/.lake/packages/LeanSearchClient/.lake/build/lib/lean:/ws/.lake/packages/plausible/.lake/build/lib/lean:"
    "/ws/.lake/packages/mathlib/.lake/build/lib/lean:/ws/.lake/build/lib/lean "
    "/opt/elan/toolchains/leanprover--lean4---v4.33.1/bin/lean /ws/Solutions/Sol_g.lean "
    "-o /ws/.lake/build/lib/lean/Solutions/Sol_g.olean -i /ws/.lake/build/lib/lean/Solutions/Sol_g.ilean "
    "-c /ws/.lake/build/ir/Solutions/Sol_g.c --setup /ws/.lake/build/ir/Solutions/Sol_g.setup.json --json"
)


def counters(out: str) -> str:
    """Lake's output with its job counters and times blanked: the two texts that differ (Lake numbers each of the
    ~8,700 jobs of a check that imports Mathlib, the direct build only the workspace's own; a time differs on every
    run)."""
    out = re.sub(r"^([✔⚠✖ℹ]) \[\d+/\d+\]", r"\1 [n]", out, flags=re.M)
    out = re.sub(r" \((?:\d+(?:\.\d)?s|\d+ms)\)$", " (t)", out, flags=re.M)
    return re.sub(r"\(\d+ jobs?\)", "(n jobs)", out)


def norm(out: str) -> list[str]:
    """Lake's output without what differs between two of its own runs: job numbers, times, the job count, and the
    order of the jobs (each job's block of lines kept whole)."""
    blocks: list[str] = []
    tail: list[str] = []
    for line in out.splitlines():
        line = re.sub(r"^([✔⚠✖ℹ]) \[\d+/\d+\]", r"\1 [n]", line)
        line = re.sub(r" \((?:\d+(?:\.\d)?s|\d+ms)\)$", " (t)", line)
        line = re.sub(r"\(\d+ jobs?\)", "(n jobs)", line)
        if re.match(r"^[✔⚠✖ℹ] \[n\]", line):
            blocks.append(line)
        elif line.startswith(("Build completed", "Some required targets", "- Solutions.", "error: build failed")):
            tail.append(line)
        elif blocks:
            blocks[-1] += "\n" + line
        else:
            tail.append(line)
    return [*sorted(blocks), *tail]


class Jail:
    """The jail, faked: the direct build's Lean answered from a golden case (its stdout and stderr written where the
    jail would leave them), every call kept."""

    def __init__(self, ws: Path, case: Json | None, pipe: str = "") -> None:
        self.ws, self.case, self.pipe = ws, case, pipe
        self.calls: list[tuple[HJ.Jail, list[str], float | None, Path | None]] = []

    def __call__(self, jail: HJ.Jail, argv: list[str], timeout: float | None, log: Path | None) -> tuple[int, str]:
        self.calls.append((jail, argv, timeout, log))
        assert self.case is not None, "no Lean run expected"
        raw = self.case["raw"]
        out, err = (self.ws / a.removeprefix("/ws/") for a in argv[4:6])
        out.write_text(raw["stdout"])
        err.write_text(raw["stderr"])
        if raw["timeout"]:
            raise subprocess.TimeoutExpired(argv, timeout or 0, output="")
        return raw["rc"], self.pipe


def golden_ws(tmp: Path) -> Path:
    """The golden check workspace as the recording had it: the environment's Lake files with the targets' library,
    the definitions, stub and target with their build outputs and build logs, the package farm and Lean's library
    (empty files where Lean's are)."""
    ws = tmp / "work" / "checks" / "golden" / "ws"
    ws.mkdir(parents=True)
    for f in LE.LAKE_FILES:
        shutil.copy(LE.ENV_SRC / f, ws / f)
    with open(ws / "lakefile.lean", "a") as fh:
        fh.write(LE.TARGETS_LIB)
    for rel, text in GOLDEN["files"].items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(text)
    (ws / "Solutions").mkdir()
    for mod, entries in GOLDEN["deps"].items():
        rel = mod.replace(".", "/")
        for d, x in ((LE.BUILD_LIB, ".olean"), (LE.BUILD_LIB, ".ilean"), (LE.BUILD_IR, ".c")):
            (ws / d / f"{rel}{x}").parent.mkdir(parents=True, exist_ok=True)
            (ws / d / f"{rel}{x}").write_bytes(b"built")
        log = [{"level": "trace", "message": f".> lean {rel}.lean"}] + [
            {"level": lv, "message": m} for lv, m in entries
        ]
        (ws / LE.BUILD_LIB / f"{rel}.trace").write_text(json.dumps({"depHash": "0", "log": log}))
    for p in ("mathlib/.lake/build/lib/lean/Mathlib.olean", "mathlib/.lake/build/lib/lean/Mathlib/Tactic.olean"):
        (ws / ".lake" / "packages" / p).parent.mkdir(parents=True, exist_ok=True)
        (ws / ".lake" / "packages" / p).write_bytes(b"")
    elan = tmp / "elan" / "toolchains" / TC
    (elan / "bin").mkdir(parents=True, exist_ok=True)
    (elan / "bin" / "lean").write_bytes(b"")
    (elan / "lib" / "lean").mkdir(parents=True, exist_ok=True)
    (elan / "lib" / "lean" / "Lean.olean").write_bytes(b"")
    return ws


def host(tmp: Path, ex: Any, *, direct: bool = True) -> LE.LeanHost:
    work = tmp / "work"
    (work / "env" / LE.env_key()).mkdir(parents=True, exist_ok=True)
    (work / "env" / LE.env_key() / ".readable").write_text("0\n")
    return LE.LeanHost(
        work=work,
        image="img/sandbox",
        jail_image="img/jail",
        toolchain=LeanToolchain(tmp / "elan", cache_dir=work / "lake-cache", threads=4),
        host=Host(state=tmp / "state", slots=1, build_min_free_gb=0, cpus=2, pids=256),
        jail_user="64000:64000",
        jail_memory_gb=8,
        defs_cache=None,
        warm=False,
        direct=direct,
        execute=ex,
    )


def derived(out: str, rc: int | None, text: str) -> Json:
    """What the check reads from a build of the solution: the compile's outcome and detail, the fix message's errors,
    the messages about the file, the hidden `sorry`s, the hole goals, the error count, the assembly's errors (the job
    counters and times blanked)."""
    out = counters(out)
    return {
        "failed": rc != 0,
        "cpu": L.cpu_exceeded(out),
        "detail": L.errors_from(out)[:800],
        "lean_errors": L.lean_errors(out),
        "messages": [(m.sev, m.line, m.col, m.text) for m in H.messages(out, REL)],
        "hidden": V.hidden_sorries(text, out, REL),
        "holes": V.parse_holes(out, REL, 0, 0),
        "error_count": HR.error_count(out),
        "assembly_errors": HA.lean_error_text(out),
    }


def direct_run(tmp: Path, case: Json, log: Path | None = None) -> tuple[Jail, Run | LeanTimeout]:
    ws = golden_ws(tmp)
    (ws / REL).write_text(case["solution"])
    ex = Jail(ws, case)
    lean = LE.HarnessLean(lh=host(tmp, ex), mirror=tmp, fp_writer=lambda w, fp: [])
    try:
        return ex, lean.build(f"lake build {MOD}", ws, timeout=case["timeout"], log=log, cpu_s=case["cpu_s"])
    except LeanTimeout as e:
        return ex, e


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_golden_build_as_lake_gave_it(tmp_path: Path, case: Json) -> None:
    ex, got = direct_run(tmp_path, case, log=tmp_path / "check.log")
    lake = case["lake"]
    if lake.get("timeout"):
        assert isinstance(got, LeanTimeout) and got.timeout == case["timeout"]
        assert norm(got.output) == norm(lake["output"])
        assert (tmp_path / "check.log").read_text().endswith(f"[timed out after {case['timeout']}s, 0s]\n")
        return
    assert isinstance(got, Run)
    assert got.rc == lake["rc"] and norm(got.output) == norm(lake["output"])
    assert derived(got.output, got.rc, case["solution"]) == derived(lake["output"], lake["rc"], case["solution"])
    jail, argv, timeout, log = ex.calls[0]
    assert (jail.cpu_s, timeout, log) == (case["cpu_s"], case["timeout"], None)  # the log is ours, in Lake's text
    assert jail.env["LEAN_PATH"] == LE.jail_lean_path() and argv[:4] == ["/bin/sh", "-c", argv[2], "p2m-direct"]
    assert f"trace: .> LEAN_PATH={jail.env['LEAN_PATH']} {' '.join(argv[6:])}" == RUNNER_TRACE
    logged = (tmp_path / "check.log").read_text()
    assert logged.startswith("$ /opt/elan/toolchains/") and f"\n{got.output}\n[exit {got.rc}, " in logged


def test_the_trusted_build_replayed_as_lake_gave_it(tmp_path: Path) -> None:
    ws = golden_ws(tmp_path)
    ex = Jail(ws, None)
    lean = LE.HarnessLean(lh=host(tmp_path, ex), mirror=tmp_path, fp_writer=lambda w, fp: [])
    got = lean.build(GOLDEN["trusted"]["cmd"], ws, timeout=600, log=tmp_path / "check.log", cpu_s=None)
    assert ex.calls == []  # nothing runs: every module is built
    lakes = GOLDEN["trusted"]["lake"]
    for lake in lakes:
        assert got.rc == lake["rc"] and norm(got.output) == norm(lake["output"])
    # Lake replays the workspace's modules in no fixed order: ours is one of those it gave
    assert L.lean_errors(counters(got.output)) in [L.lean_errors(counters(lake["output"])) for lake in lakes]
    assert (tmp_path / "check.log").read_text().startswith(f"$ {GOLDEN['trusted']['cmd']} (direct: up to date")


class GoldenLean:
    """The check's Lean over the golden workspace: the builds answered by Lake's recorded answers or by the direct
    build, the kernel replay by a success line (the same for both)."""

    def __init__(self, tmp: Path, case: Json, direct: bool) -> None:
        self.ws = golden_ws(tmp)
        self.case, self.direct = case, direct
        self.lean = LE.HarnessLean(lh=host(tmp, Jail(self.ws, case)), mirror=tmp, fp_writer=lambda w, fp: [])

    def workspace(self, ws: Path, closure: list[str], **kw: Any) -> list[str]:
        assert ws == self.ws
        return []

    def build(self, cmd: str, ws: Path, *, timeout: float, log: Path | None, cpu_s: int | None) -> Run:
        if self.direct:
            return self.lean.build(cmd, ws, timeout=timeout, log=log, cpu_s=cpu_s)
        if cmd == GOLDEN["trusted"]["cmd"]:
            return Run(0, GOLDEN["trusted"]["lake"][0]["output"])
        lake = self.case["lake"]
        if lake.get("timeout"):
            raise LeanTimeout(cmd, timeout, lake["output"])
        return Run(lake["rc"], lake["output"])

    def snapshot(self, ws: Path) -> None:
        return None

    def kernel(self, ws: Path, *, mark: str, **kw: Any) -> Run:
        return Run(0, f"{mark}_OK same_expr=true axioms=[propext]\n")


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_golden_verdict_is_the_same(tmp_path: Path, case: Json) -> None:
    lf = V.Leaf.from_json(
        {
            "id": "golden",
            "slug": "g",
            "theorem_name": "G.quad_eq",
            "preamble": "import Definitions.Def_H\n\nset_option autoImplicit false\n\nopen G",
            "formal_statement": "theorem G.quad_eq (n : ℕ) : quad n = 4 * n := by sorry",
            "closure": ["G", "H"],
        }
    )
    got: list[Json] = []
    for direct in (False, True):
        lean = GoldenLean(tmp_path / str(direct), case, direct)
        ck = V.Checker(
            lean=lean,
            work=tmp_path / str(direct) / "work",
            env_key="k",
            build_timeout_s=case["timeout"],
            clock=lambda: 0.0,
            stamp=lambda: "T",
            mark=lambda: "M",
        )
        out = tmp_path / str(direct) / "out"
        out.mkdir()
        r = V.judge(ck, lf, "Sol", case["solution"], None, lean.ws, out, do_scan=False, cpu_s=case["cpu_s"])
        got.append(r)
    assert got[0] == got[1]


# ----------------------------------------------------------------------------- what it leaves to Lake


def lake_too(tmp: Path, ws: Path, cmd: str, ex: Jail | None = None) -> tuple[Run | None, Jail]:
    ex = ex or Jail(ws, None)
    return host(tmp, ex).direct_build(cmd, ws, timeout=60, log=None, cpu_s=None), ex


@pytest.mark.parametrize(
    "cmd",
    [
        "lake env lean Solutions/Sol_g.lean",
        "lake build",
        "lake build Solutions.Sol_g Solutions.Sol_h",
        "lake build Solutions.Sub.Sol_g",
        "lake build Mathlib",
        "lake build Definitions.Def_G Mathlib",
        "lake build 'Solutions.Sol_g'",
    ],
)
def test_commands_it_leaves_to_lake(tmp_path: Path, cmd: str) -> None:
    ws = golden_ws(tmp_path)
    (ws / REL).write_text(CASES[0]["solution"])
    assert lake_too(tmp_path, ws, cmd)[0] is None


@pytest.mark.parametrize(
    "header",
    [
        "module\n\nimport Definitions.Def_H\n",
        "prelude\nimport Init\n",
        "public import Definitions.Def_H\n",
        "import all Definitions.Def_H\n",
        "import «Definitions».Def_H\n",
        "import Definitions.Def_H.\n",
        "import Definitions.Def_Missing\n",
        "import Solutions.Sol_other\n",
        "import Targets.Sol_g\nimport Mathlib.Data.Missing\n",
        "import Mathlib.Data.Missing\n",
        "import Definitions.Def_H\nimport\n",
    ],
)
def test_headers_it_leaves_to_lake(tmp_path: Path, header: str) -> None:
    ws = golden_ws(tmp_path)
    (ws / REL).write_text(header + "\ntheorem solution : True := trivial\n")
    assert lake_too(tmp_path, ws, f"lake build {MOD}")[0] is None


def test_header_imports() -> None:
    assert LE.header_imports("/- a\n import X -/\nimport A.B -- c\nimport C\n\ntheorem t : True := trivial") == [
        "A.B",
        "C",
    ]
    assert LE.header_imports("theorem t : True := trivial\nimport A\n") == []
    assert LE.header_imports("") == []
    assert LE.header_imports("import A\npublic def x := 1") is None


def test_unbuilt_or_unread_imports_are_left_to_lake(tmp_path: Path) -> None:
    ws = golden_ws(tmp_path)
    (ws / REL).write_text(CASES[0]["solution"])
    (ws / LE.BUILD_IR / "Definitions" / "Def_G.c").unlink()  # one of Lake's outputs of an import's import is missing
    assert lake_too(tmp_path, ws, f"lake build {MOD}")[0] is None
    assert lake_too(tmp_path, ws, GOLDEN["trusted"]["cmd"])[0] is None
    ws2 = golden_ws(tmp_path / "2")
    (ws2 / REL).write_text(CASES[0]["solution"])
    (ws2 / LE.BUILD_LIB / "Definitions" / "Def_G.trace").write_text("not a trace")
    assert lake_too(tmp_path / "2", ws2, f"lake build {MOD}")[0] is None
    ws3 = golden_ws(tmp_path / "3")
    (ws3 / "lakefile.lean").write_text((LE.ENV_SRC / "lakefile.lean").read_text())  # no Targets library
    assert lake_too(tmp_path / "3", ws3, GOLDEN["trusted"]["cmd"])[0] is None
    assert lake_too(tmp_path / "3", ws3, "lake build Definitions.Def_G")[0] is not None
    ws4 = golden_ws(tmp_path / "4")
    shutil.rmtree(tmp_path / "4" / "elan")  # no toolchain on this host
    (ws4 / REL).write_text(CASES[0]["solution"])
    assert lake_too(tmp_path / "4", ws4, f"lake build {MOD}")[0] is None


def test_a_jail_that_says_something_is_left_to_lake(tmp_path: Path) -> None:
    ws = golden_ws(tmp_path)
    (ws / REL).write_text(CASES[0]["solution"])
    (ws / LE.BUILD_LIB / "Solutions").mkdir(parents=True, exist_ok=True)
    (ws / LE.BUILD_LIB / "Solutions" / "Sol_g.trace").write_text("{}")
    got, ex = lake_too(tmp_path, ws, f"lake build {MOD}", Jail(ws, CASES[0], pipe="docker: no such image\n"))
    assert got is None and len(ex.calls) == 1
    assert not (ws / LE.BUILD_LIB / "Solutions" / "Sol_g.trace").exists()  # Lake builds it again from nothing


def test_lean_output_through_a_symlink_is_left_to_lake(tmp_path: Path) -> None:
    ws = golden_ws(tmp_path)
    (ws / REL).write_text(CASES[0]["solution"])
    secret = tmp_path / "secret"
    secret.write_text("host file\n")

    class Planted(Jail):
        def __call__(self, jail: HJ.Jail, argv: list[str], timeout: float | None, log: Path | None) -> tuple[int, str]:
            rc, out = super().__call__(jail, argv, timeout, log)
            p = self.ws / argv[4].removeprefix("/ws/")
            p.unlink()
            p.symlink_to(secret)
            return rc, out

    assert lake_too(tmp_path, ws, f"lake build {MOD}", Planted(ws, CASES[0]))[0] is None


def test_harness_lean_falls_back_to_lake(tmp_path: Path) -> None:
    ws = golden_ws(tmp_path)
    (ws / REL).write_text("import Mathlib.Data.Missing\n")
    calls: list[list[str]] = []

    def ex(jail: HJ.Jail, argv: list[str], timeout: float | None, log: Path | None) -> tuple[int, str]:
        calls.append(argv)
        return 1, "lake says"

    for direct in (True, False):
        lean = LE.HarnessLean(lh=host(tmp_path, ex, direct=direct), mirror=tmp_path, fp_writer=lambda w, fp: [])
        assert lean.build(f"lake build {MOD}", ws, timeout=60, log=None, cpu_s=None) == Run(1, "lake says")
    (ws / REL).write_text(CASES[0]["solution"])
    lean = LE.HarnessLean(lh=host(tmp_path, ex, direct=False), mirror=tmp_path, fp_writer=lambda w, fp: [])
    assert lean.build(f"lake build {MOD}", ws, timeout=60, log=None, cpu_s=None) == Run(1, "lake says")
    assert calls == [["lake", "build", MOD]] * 3


def test_the_jail_cap_on_the_output() -> None:
    assert LE.capped("short", 10) == "short"
    assert LE.capped("ab€cd", 3) == "ab\ufffd\n[output cut: 4 more bytes]\n"


def test_the_setup_file_and_the_lakefile_agree() -> None:
    lakefile = (LE.ENV_SRC / "lakefile.lean").read_text()
    assert f"package «{LE.LAKE_PACKAGE}» where\n  leanOptions := #[⟨`autoImplicit, false⟩]\n" in lakefile
    assert LE.LEAN_OPTIONS == {"autoImplicit": False}
    assert re.findall(r"lean_lib «(\w+)»", lakefile) == ["Definitions", "Theorems", "Solutions"]
    assert set(LE.LOCAL_LIBS) < set(re.findall(r"lean_lib «(\w+)»", lakefile))
    assert json.loads(LE.setup_json(MOD)) == {
        "plugins": [],
        "package": "prove2me",
        "options": {"autoImplicit": False},
        "name": MOD,
        "isModule": False,
        "importArts": {},
        "dynlibs": [],
    }
    assert LE.toolchain_dir() == TC


def test_direct_is_off_by_default(tmp_path: Path) -> None:
    env = {"P2M_WORK": str(tmp_path), "P2M_IMAGE": "img", "P2M_ELAN_HOME": str(tmp_path / "elan")}
    assert config.TUNING["P2M_LEAN_DIRECT"] == "0"
    assert not config.lean(env, tmp_path).direct
    assert config.lean({**env, "P2M_LEAN_DIRECT": "1"}, tmp_path).direct
