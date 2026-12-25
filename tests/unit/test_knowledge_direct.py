# SPDX-License-Identifier: Apache-2.0
"""The sandbox's `p2m-check` with its direct build (the knowledge mount's bin/p2m-build and lib/p2m_direct.py): the
real script run on the golden builds recorded with Lean and Lake (tests/fixtures/lakelog/golden.json), once with Lake
answering as recorded and once with the direct build, Lean answering as recorded. What the script prints must be the
same text, and the log the same as Lake's (job numbers, times and the order of replayed modules aside). Also: the
builds the direct build leaves to Lake, the switch, and the mount's copies and twins of the runtime's code."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness.host import Host as HarnessHost
from aisathome_harness.lean.toolchain import JAIL_ELAN, JAIL_WS, LeanToolchain

from prove2me_agent.runtime import config, lean_text, runner
from prove2me_agent.runtime import lean_env as LE
from prove2me_agent.runtime.check import lakelog as LL
from prove2me_agent.runtime.check import verdict as V

Json = dict[str, Any]
KNOWLEDGE = runner.KNOWLEDGE
LIB = KNOWLEDGE / "lib"


def _load() -> Any:
    """The mount's module, imported as the sandbox's python3 finds it (its folder on the path), without a bytecode
    file left in the mount."""
    kept = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(LIB))
    try:
        import p2m_direct

        return p2m_direct
    finally:
        sys.path.remove(str(LIB))
        sys.dont_write_bytecode = kept


D = _load()
GOLDEN: Json = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "lakelog" / "golden.json").read_text())
CASES: list[Json] = GOLDEN["cases"]
MOD, REL = "Solutions.Sol_g", "Solutions/Sol_g.lean"
TC = LE.toolchain_dir()
# the golden definitions have a warning with `error` in it (the name `error_bound__x`), which the direct build leaves
# to Lake; the builds below that compare the two paths run on the same recording with the name changed
PLAIN = ("error_bound__x", "err_bound__x")
AXIOMS = "'solution' depends on axioms: [propext, Classical.choice, Quot.sound]"

FAKE_LAKE = r"""#!/bin/bash
# Lake, faked: `build` answers as recorded, `env` runs the command (a build slot is held as for any lake call)
echo "$*" >> "$FAKE/calls"
[ -f "$FAKE/wait" ] && sleep "$(cat "$FAKE/wait")"  # for a build slot
case "$1" in
build)
    cat "$FAKE/lake.out"
    [ -f "$FAKE/hang" ] && sleep 30
    rc=$(cat "$FAKE/lake.rc")
    out=.lake/build/lib/lean/${2//.//}.olean
    if [ "$rc" = 0 ]; then mkdir -p "$(dirname "$out")"; echo lake > "$out"; fi
    exit "$rc" ;;
env)
    shift
    [ -f "$FAKE/noise" ] && cat "$FAKE/noise"
    exec "$@" ;;
esac
exit 64
"""
FAKE_COMPILER = r"""#!/bin/bash
# the toolchain's Lean as the direct build runs it: its recorded --json output, its three outputs on success
printf '%s\n' "$@" > "$FAKE/lean.argv"
echo "$LEAN_PATH" > "$FAKE/lean.path"
cat "$FAKE/raw.stdout"
cat "$FAKE/raw.stderr" >&2
[ -f "$FAKE/hang" ] && sleep 30
[ -f "$FAKE/slow" ] && sleep "$(cat "$FAKE/slow")"
rc=$(cat "$FAKE/raw.rc")
if [ "$rc" = 0 ]; then for f in "$3" "$5" "$7"; do echo direct > "$f"; done; fi
exit "$rc"
"""
FAKE_LEAN = f"""#!/bin/bash
# `lean` on the PATH (the elan shim): the kernel-rule script passes, `#print axioms` answers
echo "lean $*" >> "$FAKE/calls"
[ "$1" = --run ] && exit 0
echo "{AXIOMS}"
"""


def plain(s: str) -> str:
    return s.replace(*PLAIN)


class Project:
    """A task's tree as prepare leaves it, from the golden workspace: the environment's Lake files, the definitions
    and the Formalpedia stub built (their build logs in their `.trace`), the base commit, the package farm and the
    toolchain (empty files where Lean's are), and the fakes on the PATH."""

    def __init__(self, tmp: Path, case: Json, *, change: bool = True) -> None:
        self.tmp, self.case, self.change = tmp, case, change
        self.root, self.fake, self.bin = tmp / "tree", tmp / "fake", tmp / "bin"
        self.txt = plain if change else str
        root = self.root
        root.mkdir()
        for f in LE.LAKE_FILES:
            shutil.copy(LE.ENV_SRC / f, root / f)
        (root / ".gitignore").write_text(".lake/\n")
        for rel, text in GOLDEN["files"].items():
            if not rel.startswith("Targets/"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(self.txt(text))
        (root / "Solutions").mkdir()
        # p2m-check refuses `import Lean` itself (not one of the check's import roots); the recording answers anyway
        (root / REL).write_text(case["solution"].replace("import Lean\n", "import Mathlib\n"))
        for argv in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
            self.git(*argv)
        for mod, entries in GOLDEN["deps"].items():
            if not mod.startswith("Targets."):
                self.built(mod, entries)
        for p in ("mathlib/.lake/build/lib/lean/Mathlib.olean", "mathlib/.lake/build/lib/lean/Mathlib/Tactic.olean"):
            (root / ".lake" / "packages" / p).parent.mkdir(parents=True, exist_ok=True)
            (root / ".lake" / "packages" / p).write_bytes(b"")
        elan = tmp / "elan" / "toolchains" / TC
        (elan / "lib" / "lean").mkdir(parents=True)
        (elan / "lib" / "lean" / "Lean.olean").write_bytes(b"")
        self.fake.mkdir()
        self.script(elan / "bin" / "lean", FAKE_COMPILER)
        self.script(self.bin / "lake", FAKE_LAKE)
        self.script(self.bin / "lean", FAKE_LEAN)
        self.script(self.bin / "python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        raw, lake = case["raw"], case["lake"]
        (self.fake / "raw.stdout").write_text(raw["stdout"])
        (self.fake / "raw.stderr").write_text(raw["stderr"])
        (self.fake / "raw.rc").write_text(f"{raw['rc']}\n")
        (self.fake / "lake.out").write_text(self.txt(lake["output"]))
        (self.fake / "lake.rc").write_text(f"{lake.get('rc', 1)}\n")
        if raw["timeout"]:
            (self.fake / "hang").write_text("")

    @staticmethod
    def script(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def env(self, **over: str) -> dict[str, str]:
        return {
            "PATH": f"{self.bin}:{KNOWLEDGE / 'bin'}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "ELAN_HOME": str(self.tmp / "elan"),
            "FAKE": str(self.fake),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "P2M_CHECK_POLL": "0.05",
            **over,
        }

    def git(self, *argv: str) -> None:
        subprocess.run(["git", *argv], cwd=self.root, env=self.env(), check=True, capture_output=True)

    def built(self, mod: str, entries: list[list[str]], *, age_s: int = 60) -> None:
        """Lake's outputs of a module, built `age_s` after its source was written."""
        rel = mod.replace(".", "/")
        log = [{"level": "trace", "message": f".> lean {rel}.lean"}] + [
            {"level": lv, "message": self.txt(m)} for lv, m in entries
        ]
        files = [self.root / d / f"{rel}{x}" for d, x in ((LE.BUILD_LIB, ".olean"), (LE.BUILD_LIB, ".ilean"))]
        files += [self.root / LE.BUILD_IR / f"{rel}.c", self.root / LE.BUILD_LIB / f"{rel}.trace"]
        at = (self.root / f"{rel}.lean").stat().st_mtime + age_s
        for f in files:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"depHash": "0", "log": log}) if f.suffix == ".trace" else "built")
            os.utime(f, (at, at))

    def check(self, *, direct: bool, **over: str) -> str:
        """p2m-check on the solution file, as the model runs it; what it prints."""
        env = self.env(**({"P2M_CHECK_DIRECT": "1"} if direct else {}), **over)
        p = subprocess.run(
            [str(KNOWLEDGE / "bin" / "p2m-check")], cwd=self.root, env=env, capture_output=True, text=True, timeout=120
        )
        assert p.returncode == 0 and p.stderr == "", (p.returncode, p.stdout, p.stderr)
        return p.stdout

    def calls(self) -> list[str]:
        f = self.fake / "calls"
        return f.read_text().splitlines() if f.exists() else []

    def builds(self) -> list[str]:
        """Which way each build went: `lake` (a `lake build`) or `direct` (Lean under `lake env`)."""
        out: list[str] = []
        for c in self.calls():
            if c.startswith("build "):
                out.append("lake")
            elif c.startswith("env /bin/sh -c "):
                out.append("direct")
        return out

    def log(self) -> str:
        return (self.root / ".lake" / "p2m-check" / f"{MOD}.log").read_text()

    def how(self) -> str:
        return (self.root / ".lake" / "p2m-check" / f"{MOD}.how").read_text().strip()

    def olean(self) -> Path:
        return self.root / LE.BUILD_LIB / "Solutions" / "Sol_g.olean"

    def lake_paths(self, s: str) -> str:
        """A log with the recording's paths (the jail's) where this project's are."""
        return s.replace(str(self.root), JAIL_WS).replace(str(self.tmp / "elan"), JAIL_ELAN)


def seconds(out: str) -> str:
    """p2m-check's lines without the build's seconds (they differ on every run)."""
    return re.sub(r"\b(in|after) \d+ s\b", r"\1 N s", out)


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
        elif blocks and not line.startswith(
            ("Build completed", "Some required targets", "- Solutions.", "error: build")
        ):
            blocks[-1] += "\n" + line
        else:
            tail.append(line)
    return [*sorted(blocks), *tail]


def both(tmp: Path, case: Json, **over: str) -> tuple[Project, str, Project, str]:
    """The case through p2m-check twice, in two projects of their own: with `lake build`, and with the direct build."""
    (tmp / "lake").mkdir(parents=True)
    (tmp / "direct").mkdir(parents=True)
    a, b = Project(tmp / "lake", case), Project(tmp / "direct", case)
    return a, a.check(direct=False, **over), b, b.check(direct=True, **over)


# ----------------------------------------------------------------------------- the same text, the same log


@pytest.mark.parametrize("case", [c for c in CASES if not c["raw"]["timeout"]], ids=lambda c: c["name"])
def test_p2m_check_prints_the_same_with_the_direct_build(tmp_path: Path, case: Json) -> None:
    a, with_lake, b, with_direct = both(tmp_path, case)
    assert (a.builds(), b.builds()) == (["lake"], ["direct"]) and b.how() == "direct"
    assert seconds(with_direct) == seconds(with_lake)
    assert f"p2m-check {REL} " in with_direct and "\nwould be: " in with_direct
    lake = case["lake"]
    assert ("build: ok in" in with_direct) == (lake["rc"] == 0)
    # the log is Lake's: the recording's own text, and what the script greps in it
    assert norm(b.lake_paths(b.log())) == norm(plain(lake["output"]))
    assert (b.root / ".lake/p2m-check" / f"{MOD}.rc").read_text() == f"{lake['rc']}\n"
    # Lean ran as Lake runs it (the runner's recorded command line), under `lake env`: in a build slot
    argv = (b.fake / "lean.argv").read_text().split("\n")[:-1]
    lean_path = (b.fake / "lean.path").read_text().strip()
    assert b.lake_paths(lean_path) == LE.jail_lean_path()
    trace = LL.command_line([("LEAN_PATH", lean_path)], [f"{b.tmp}/elan/toolchains/{TC}/bin/lean", *argv])
    if lake["rc"] != 0:
        assert f"trace: {b.lake_paths(trace)}" in lake["output"].split("\n")
    assert json.loads((b.root / LE.BUILD_IR / "Solutions/Sol_g.setup.json").read_text()) == json.loads(
        LE.setup_json(MOD)
    )
    # what a later `lake build` or `lake env lean` finds: Lean's outputs where Lake puts them, no record of Lake's
    assert b.olean().exists() == (case["raw"]["rc"] == 0)
    assert not (b.root / LE.BUILD_LIB / "Solutions/Sol_g.trace").exists()
    if lake["rc"] == 0:  # the kernel rule and the axioms ran on that module, through `lake env` as before
        assert [c for c in b.calls() if c.startswith("lean ")] == [c for c in a.calls() if c.startswith("lean ")]


def test_the_cases_cover_what_the_script_prints(tmp_path: Path) -> None:
    by = {c["name"]: c for c in CASES}
    proved = seconds(both(tmp_path / "p", by["proved"])[3])
    assert f"build: ok in N s\naxioms: {AXIOMS} \nwould be: proved-candidate\n" in proved
    _, _, b, errors = both(tmp_path / "e", by["errors"])
    errors = seconds(errors)
    first = "build: failed in N s; Lean's first lines from the first error (log: .lake/p2m-check/Solutions.Sol_g.log):"
    assert f"{first}\nerror: Solutions/Sol_g.lean:7:2: `simp` made no progress\n" in errors
    assert errors.endswith("- Solutions.Sol_g\nerror: build failed\nwould be: compile_error\n")
    assert "trace:" not in errors and "[" not in errors.split(first)[1]  # no command line, no job line
    assert "✖ [3/3] Building Solutions.Sol_g" in b.log()
    sorry = both(tmp_path / "s", by["sorry_info"])[3]
    assert "Lean: declarations with sorry start at line(s) 5 \nwould be: refused (sorry ×1; meta-level" in sorry
    fp = both(tmp_path / "f", by["fp_import"])[3]  # the stub's `sorry` is in the log either way (its replay)
    assert "Lean: declarations with sorry start at line(s) 7 \n" in fp


def test_a_build_past_the_limit_ends_the_same(tmp_path: Path) -> None:
    case = next(c for c in CASES if c["raw"]["timeout"])
    a, with_lake, b, with_direct = both(tmp_path, case, P2M_CHECK_LIMIT="1")
    assert (a.builds(), b.builds()) == (["lake"], ["direct"])
    assert seconds(with_direct) == seconds(with_lake)
    assert "build: did not finish within 1 s" in with_direct
    # while Lean runs the log has what Lake has printed by then: the imports' replays
    assert norm(b.log()) == norm(plain(case["lake"]["output"])) and b.log() != ""
    assert not b.olean().exists()


def test_a_cut_call_leaves_the_direct_build_running(tmp_path: Path) -> None:
    case = next(c for c in CASES if c["name"] == "sorry_info")
    p = Project(tmp_path, case)
    (p.fake / "slow").write_text("1.5")
    first = p.check(direct=True, P2M_CHECK_WAIT="0")
    assert "build: still running after" in first and first.endswith("would be: still building (run p2m-check again)\n")
    again = p.check(direct=True)
    assert "build: an earlier build of this same file is still running; waiting for it\nbuild: ok in" in again
    assert again.endswith("would be: refused (sorry ×1; meta-level command ×2)\n") and p.builds() == ["direct"]


def test_nothing_is_in_the_log_before_the_build_slot_is_held(tmp_path: Path) -> None:
    # the Formalpedia stub's `sorry` is in the imports' replays: Lake prints them once it runs, not while its call
    # waits for a build slot, so a call cut during the wait shows no `sorry` line either way
    case = next(c for c in CASES if c["name"] == "fp_import")
    (tmp_path / "lake").mkdir()
    (tmp_path / "direct").mkdir()
    a, b = Project(tmp_path / "lake", case), Project(tmp_path / "direct", case)
    for p in (a, b):
        (p.fake / "wait").write_text("2")
    with_lake, with_direct = a.check(direct=False, P2M_CHECK_WAIT="0"), b.check(direct=True, P2M_CHECK_WAIT="0")
    assert seconds(with_direct) == seconds(with_lake) and "sorry" not in with_direct and b.log() == ""
    assert with_direct.endswith("would be: still building (run p2m-check again)\n")
    for p in (a, b):
        (p.fake / "wait").unlink()
    again = b.check(direct=True)
    assert seconds(again) == seconds(a.check(direct=False)) and b.builds() == ["direct"]
    assert "Lean: declarations with sorry start at line(s) 7 \n" in again


def test_an_unchanged_file_is_replayed_not_built_again(tmp_path: Path) -> None:
    # Lake builds a module once and replays its log while nothing changed; so does the direct build
    case = next(c for c in CASES if c["name"] == "sorry_info")
    p = Project(tmp_path, case)
    first, log = p.check(direct=True), p.log()
    (p.fake / "lean.argv").unlink()
    assert seconds(p.check(direct=True)) == seconds(first)
    assert p.builds() == ["direct"] and p.how() == "direct: up to date" and not (p.fake / "lean.argv").exists()
    built = "⚠ [3/3] Built Solutions.Sol_g"
    assert built in log and norm(p.log()) == norm(
        re.sub(rf"{re.escape(built)} \(\d+ms\)", "⚠ [3/3] Replayed Solutions.Sol_g", log)
    )
    # the outputs are not the ones it left (another build wrote them): built again
    at = time.time() + 5
    os.utime(p.olean(), (at, at))
    assert seconds(p.check(direct=True)) == seconds(first) and p.builds() == ["direct", "direct"]
    assert p.how() == "direct"
    # the file changed: built again
    (p.root / REL).write_text(case["solution"] + "\n")
    p.check(direct=True)
    assert p.builds() == ["direct"] * 3 and p.how() == "direct"
    # an imported definition changed since: Lake's
    with open(p.root / "Definitions" / "Def_G.lean", "a") as f:
        f.write("\n-- changed\n")
    p.check(direct=True)
    assert p.builds() == ["direct", "direct", "direct", "lake"]


def test_a_failed_build_is_never_replayed(tmp_path: Path) -> None:
    p = Project(tmp_path, next(c for c in CASES if c["name"] == "errors"))
    first = p.check(direct=True)
    assert seconds(p.check(direct=True)) == seconds(first) and p.builds() == ["direct", "direct"]
    assert not (p.root / LE.DIRECT_OUT / f"{MOD}.built.json").exists()


def test_a_definition_older_than_its_import_is_lakes(tmp_path: Path) -> None:
    a, b = left_to_lake(tmp_path, CASES[0])
    for p in (a, b):  # Def_G built again after Def_H, which imports it: Lake builds Def_H again
        p.built("Definitions.Def_G", GOLDEN["deps"]["Definitions.Def_G"], age_s=600)
    same_as_lake(a, b, "an import is not built")


# ----------------------------------------------------------------------------- the switch, and what is Lake's


def test_without_the_switch_the_build_is_lake_build(tmp_path: Path) -> None:
    p = Project(tmp_path, CASES[0])
    p.check(direct=False)
    assert p.calls()[0] == f"build {MOD}" and p.builds() == ["lake"]
    assert not (p.root / ".lake/p2m-check" / f"{MOD}.how").exists() and not (p.fake / "lean.argv").exists()
    p.check(direct=False, P2M_CHECK_DIRECT="0")
    assert p.builds() == ["lake", "lake"]


def left_to_lake(tmp: Path, case: Json, change: bool = True) -> tuple[Project, Project]:
    (tmp / "lake").mkdir(parents=True)
    (tmp / "direct").mkdir(parents=True)
    return Project(tmp / "lake", case, change=change), Project(tmp / "direct", case, change=change)


def same_as_lake(a: Project, b: Project, why: str) -> None:
    """The direct build left this one to Lake, before Lean ran: the same lines, the same log, Lake's module."""
    with_lake, with_direct = a.check(direct=False), b.check(direct=True)
    assert b.builds() == ["lake"] and b.how() == f"lake: {why}"
    assert seconds(with_direct) == seconds(with_lake) and b.log() == a.log()
    assert not (b.fake / "lean.argv").exists()


@pytest.mark.parametrize("case", [c for c in CASES if c["name"] in ("proved", "errors")], ids=lambda c: c["name"])
def test_a_log_line_with_error_before_leans_is_lakes(tmp_path: Path, case: Json) -> None:
    # the recording as it is: a definition's warning names `error_bound__x`, so p2m-check's lines from the first
    # `error` on include Lake's own job line, with Lake's count of Mathlib's modules
    a, b = left_to_lake(tmp_path, case, change=False)
    same_as_lake(a, b, "an import's build log has `error` in it")
    if case["lake"]["rc"] != 0:
        assert "✖ [8708/8708] Building Solutions.Sol_g (2.6s)\n" in a.check(direct=False)


def test_changed_added_or_stale_project_files_are_lakes(tmp_path: Path) -> None:
    case = CASES[0]
    a, b = left_to_lake(tmp_path / "changed", case)
    for p in (a, b):
        with open(p.root / "Definitions" / "Def_G.lean", "a") as f:
            f.write("\n-- changed\n")
        p.built("Definitions.Def_G", [])  # built again since: only the base commit tells
    same_as_lake(a, b, "the project's own files changed: Definitions/Def_G.lean")
    a, b = left_to_lake(tmp_path / "added", case)
    for p in (a, b):
        (p.root / "Definitions" / "Mine.lean").write_text("def mine := 1\n")
    same_as_lake(a, b, "the project's own files changed: Definitions/Mine.lean")
    a, b = left_to_lake(tmp_path / "lakefile", case)
    for p in (a, b):
        with open(p.root / "lakefile.lean", "a") as f:
            f.write("\n-- changed\n")
    same_as_lake(a, b, "the project's own files changed: lakefile.lean")
    a, b = left_to_lake(tmp_path / "stale", case)
    for p in (a, b):  # the source written again with the same text after its build: Lake checks it, so Lake builds
        at = time.time() + 3600
        os.utime(p.root / "Definitions" / "Def_G.lean", (at, at))
    same_as_lake(a, b, "an import is not built")
    a, b = left_to_lake(tmp_path / "nogit", case)
    for p in (a, b):
        shutil.rmtree(p.root / ".git")
    same_as_lake(a, b, "git rev-list failed (exit 128)")


def test_headers_imports_and_toolchains_it_does_not_know_are_lakes(tmp_path: Path) -> None:
    case = CASES[0]
    for name, header, why in (
        ("module", "module\nimport Definitions.Def_H\n", "the header is not plain imports"),
        ("public", "public import Definitions.Def_H\n", "the header is not plain imports"),
        ("unbuilt", "import Definitions.Def_New\n", "an import is not built"),
        ("solution", "import Solutions.Other\n", "an import is not built"),
        ("unknown", "import Mathlib.NoSuchModule\n", "an import is not built"),
    ):
        a, b = left_to_lake(tmp_path / name, case)
        for p in (a, b):
            (p.root / REL).write_text(header + "theorem solution : True := trivial\n")
        if name == "solution":  # p2m-check refuses the import itself, before any build
            assert b.check(direct=True) == a.check(direct=False) and b.builds() == []
        else:
            same_as_lake(a, b, why)
    a, b = left_to_lake(tmp_path / "toolchain", case)
    for p in (a, b):
        (p.tmp / "elan" / "toolchains" / TC / "bin" / "lean").unlink()
    same_as_lake(a, b, "no Lean of the project's toolchain")


def test_a_direct_build_that_does_not_answer_is_built_by_lake(tmp_path: Path) -> None:
    case = next(c for c in CASES if c["name"] == "errors")
    # `lake env` says something itself (a warning of Lake's, a build slot that cannot be taken): Lake's log, from the
    # top, and nothing of the try left in the build folder
    a, b = left_to_lake(tmp_path / "noise", case)
    (b.fake / "noise").write_text("warning: manifest out of date\n")
    with_lake, with_direct = a.check(direct=False), b.check(direct=True)
    assert b.builds() == ["direct", "lake"] and b.how().startswith("lake: Lean's output is not where it should be")
    assert seconds(with_direct) == seconds(with_lake) and b.log() == a.log()
    assert not (b.root / LE.BUILD_IR / "Solutions/Sol_g.setup.json").exists()
    # and no file is built twice again in this project: the next build is Lake's alone
    (b.fake / "noise").unlink()
    assert seconds(b.check(direct=True)) == seconds(with_lake) and b.builds() == ["direct", "lake", "lake"]
    assert b.how() == "lake: an earlier direct build here was thrown away"
    # the helper itself fails (no python3 that runs it): Lake
    a, b = left_to_lake(tmp_path / "python", case)
    Project.script(b.bin / "python3", "#!/bin/sh\nexit 1\n")
    assert seconds(b.check(direct=True)) == seconds(a.check(direct=False))
    assert b.builds() == ["lake"] and b.how() == "lake: the direct build did not answer (exit 1)" and b.log() == a.log()


def test_a_solution_named_with_error_is_lakes(tmp_path: Path) -> None:
    p = Project(tmp_path, CASES[0])
    with pytest.raises(D.LeftToLake, match="the module's name has `error` in it"):
        D.plan(p.root, "Solutions.Sol_error_bound", p.env())
    with pytest.raises(D.LeftToLake, match="not one solution module"):
        D.plan(p.root, "Definitions.Def_G", p.env())
    assert D.main(["p2m_direct.py"]) == 2


# ----------------------------------------------------------------------------- the copies and the twins


def test_the_mounts_modules_are_the_runtimes() -> None:
    assert (LIB / "lakelog.py").read_bytes() == Path(LL.__file__).read_bytes()
    assert (LIB / "lean_text.py").read_bytes() == Path(lean_text.__file__).read_bytes()
    assert not list(KNOWLEDGE.rglob("__pycache__"))


def test_the_twins_are_lean_envs(tmp_path: Path) -> None:
    assert (D.BUILD_LIB, D.BUILD_IR, D.DIRECT_OUT, D.DIRECT_READ) == (
        LE.BUILD_LIB,
        LE.BUILD_IR,
        LE.DIRECT_OUT,
        LE.DIRECT_READ,
    )
    assert (D.LOCAL_LIBS, D.LAKE_PACKAGE, D.LEAN_OPTIONS, D.FILE_LIMIT) == (
        LE.LOCAL_LIBS,
        LE.LAKE_PACKAGE,
        LE.LEAN_OPTIONS,
        V.FILE_LIMIT,
    )
    assert set(D.OURS) == {*LE.LOCAL_LIBS, *LE.LAKE_FILES}
    for mod in (MOD, "Solutions.Neg_a_b'"):
        assert D.setup_json(mod) == LE.setup_json(mod)
        assert D.module_outputs(mod.replace(".", "/")) == LE.module_outputs(mod.replace(".", "/"))
    assert D.toolchain_dir((LE.ENV_SRC / "lean-toolchain").read_text()) == LE.toolchain_dir()
    assert D.lean_path(JAIL_WS, (LE.ENV_SRC / "lake-manifest.json").read_text()) == LE.jail_lean_path()
    for header in (
        "import Mathlib\nimport Definitions.Def_H\n\ntheorem solution : True := trivial\n",
        "/- a\n/- nested -/ import X -/\nimport Mathlib -- import Y\nopen Nat\nimport Late\n",
        "",
        "theorem solution : True := trivial\n",
        "module\nimport Mathlib\n",
        "prelude\nimport Init\n",
        "import Mathlib\npublic import Aesop\n",
        "import all Mathlib\n",
        "import meta Mathlib\n",
        "import «Mathlib»\n",
        "import Mathlib import Aesop\nimport\n",
        'import Mathlib\ndef s := "import Evil"\n',
    ):
        assert D.header_imports(header) == LE.header_imports(header), header
    # a build forgets every file of the module the host's does (`LeanHost._forget`), and what an earlier header's
    # build left besides (the module system's files, which Lake clears too); no other module's
    host_ws, ws = tmp_path / "host", tmp_path / "ws"
    names = (".olean", ".olean.hash", ".olean.private", ".olean.server", ".ilean", ".ilean.hash", ".trace", ".ir")
    for w in (host_ws, ws):
        for d, exts in ((LE.BUILD_LIB, names), (LE.BUILD_IR, (".c", ".c.hash", ".setup.json", ".ir.sig"))):
            (w / d / "Solutions").mkdir(parents=True)
            for x in exts:
                (w / d / "Solutions" / f"Sol_g{x}").write_text("x")
        (w / LE.BUILD_LIB / "Solutions" / "Sol_h.olean").write_text("x")
        (w / LE.BUILD_LIB / "Solutions" / "Sol_g'.olean").write_text("x")
    lh = LE.LeanHost(
        work=tmp_path,
        image="i",
        jail_image="j",
        toolchain=LeanToolchain(tmp_path / "elan"),
        host=HarnessHost(state=tmp_path / "state"),
        jail_user="64000:64000",
        jail_memory_gb=8,
        defs_cache=None,
        warm=False,
        direct=True,
    )

    def left(w: Path) -> set[str]:
        return {str(p.relative_to(w)) for p in w.rglob("*") if p.is_file()}

    lh._forget(host_ws, "Solutions/Sol_g")  # pyright: ignore[reportPrivateUsage] - the twin's other half
    D.forget(ws, MOD)
    others = {f"{LE.BUILD_LIB}/Solutions/Sol_h.olean", f"{LE.BUILD_LIB}/Solutions/Sol_g'.olean"}
    assert left(ws) == others and left(ws) < left(host_ws)


def test_the_closure_is_lean_envs(tmp_path: Path) -> None:
    p = Project(tmp_path, CASES[0], change=False)
    tc = tmp_path / "elan" / "toolchains" / TC

    def resolve(ws: Path, mod: str) -> bool:
        return D.resolves(ws, tc, mod)

    def here(mod: str) -> bool:
        return resolve(p.root, mod)

    for mods in (
        ["Definitions.Def_H"],
        ["Definitions.Def_H", "Theorems.Thm_G_double_pos", "Mathlib.Tactic", "Lean"],
        ["Definitions.Def_H", "Mathlib.Nope"],
        ["Definitions.Nope"],
        ["Solutions.Sol_g"],
        [],
    ):
        ours = D.built_closure(p.root, mods, here)
        theirs = LE.built_closure(p.root, mods, LE.LOCAL_LIBS, resolve)
        assert (ours is None) == (theirs is None), mods
        if ours is not None and theirs is not None:
            assert [(j.caption, j.action, [e.text() for e in j.log]) for j in ours] == [
                (j.caption, j.action, [e.text() for e in j.log]) for j in theirs
            ]


# ----------------------------------------------------------------------------- the runner's switch


def test_the_switch_follows_the_checks_unless_set(tmp_path: Path) -> None:
    env = {"P2M_WORK": str(tmp_path), "P2M_IMAGE": "img", "P2M_ELAN_HOME": str(tmp_path)}
    assert config.TUNING["P2M_CHECK_DIRECT"] == ""
    assert not config.lean(env, tmp_path).check_direct
    assert config.lean({**env, "P2M_LEAN_DIRECT": "1"}, tmp_path).check_direct
    lc = config.lean({**env, "P2M_LEAN_DIRECT": "1", "P2M_CHECK_DIRECT": "0"}, tmp_path)
    assert lc.direct and not lc.check_direct
    lc = config.lean({**env, "P2M_CHECK_DIRECT": "1"}, tmp_path)
    assert lc.check_direct and not lc.direct
    with pytest.raises(config.ConfigError, match="P2M_CHECK_DIRECT must be 1 or 0"):
        config.lean({**env, "P2M_CHECK_DIRECT": "maybe"}, tmp_path)
