# SPDX-License-Identifier: Apache-2.0
"""p2m-check's build of one solution module without Lake's walk over the environment (bin/p2m-build runs it).

    python3 -B p2m_direct.py Solutions.Sol_<slug>      in the project; stdout is the build's log

`lake build Solutions.<module>` spends most of its CPU time before Lean starts: Lake walks every module of Mathlib to
find them up to date. This runs Lean on the one file as Lake would (the same command line, LEAN_PATH, setup file and
output files in `.lake/build`) and prints what Lake prints, rebuilt from Lean's `--json` messages and the build logs
of the imported project modules. It is our check's direct build (the runtime's `lean_env.LeanHost.direct_build`) for
the sandbox: `lakelog.py` and `lean_text.py` beside this file are byte copies of the runtime's modules, and the
functions here that have a twin there are held to it by the tests.

Lean runs under `lake env`, so it holds one of the host's build slots exactly as every `lake` call in the sandbox
does (and waits for one the same way).

It builds only what it knows to be the same as `lake build`, and leaves everything else to Lake:

- the file's header is plain `import <Module>` lines;
- every imported project module (Definitions, Theorems) is built, with its build log, from the source as it is now,
  and the project's own files are the task's base commit's (nothing changed, nothing added): Lake would rebuild a
  changed one, this would not;
- every other import is a built module of the packages or of Lean;
- nothing Lake would print before Lean's own messages contains `error`, and the module's name does not: p2m-check
  shows Lean's lines from the first `error` on, and Lake's job lines (which count Mathlib's modules) must not be
  among them;
- afterwards: Lean's output is where it should be and `lake env` said nothing itself. A build that fails this is
  thrown away and built again by Lake, and the project is Lake's from then on (`.lake/build/p2m-direct/left-to-lake`):
  a second build of the same file must not happen twice.

Lake builds a module once and replays its build log while nothing changed. So does this: a build that Lean ended
with 0 leaves a record (the file's hash, the outputs as they were left, the log), and a later call on the same file
with the same outputs prints Lake's replay from it and runs nothing. Lake keeps no record of a failed build, nor
does this.

The answer is in `.lake/p2m-check/<module>.how`: `direct` when this built the module (the exit code is then Lake's),
else `lake: <why>`, and bin/p2m-build runs `lake build`. Standard library only.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import lakelog as LL
import lean_text

# Lake's layout of a build's outputs, where Lean's own output is kept, how much of a file is read (lean_env's values)
BUILD_LIB = ".lake/build/lib/lean"
BUILD_IR = ".lake/build/ir"
DIRECT_OUT = ".lake/build/p2m-direct"
DIRECT_READ = 64 << 20
FILE_LIMIT = 8 * 2**20
LOCAL_LIBS = ("Definitions", "Theorems")  # the project's libraries an import may come from
LAKE_PACKAGE = "prove2me"  # the lakefile's package and its leanOptions, as Lake puts them in a module's setup file
LEAN_OPTIONS: dict[str, Any] = {"autoImplicit": False}
# the project's own files: the direct build needs them as the task's base commit has them
OURS = (*LOCAL_LIBS, "lakefile.lean", "lake-manifest.json", "lean-toolchain")
HOW_DIR = ".lake/p2m-check"
GIT_TIMEOUT_S = 60
SHOWN = "error"  # p2m-check prints the log from the first line with this text on
LEFT = f"{DIRECT_OUT}/left-to-lake"  # a direct build here was thrown away: no other is tried in this project
POLL_S = 0.2  # how often the build looks whether Lean has started
# under `lake env`, once the build slot is held: a file that says Lean starts now, Lean's stdout and stderr to files,
# LEAN_PATH as Lake gives it to a compile (`lake env` sets its own)
RUN_SH = ': > "$1"; o=$2 e=$3 LEAN_PATH=$4; export LEAN_PATH; shift 4; exec "$@" >"$o" 2>"$e"'
_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_']*(?:\.[A-Za-z_][A-Za-z0-9_']*)*")
_HEADER_WORDS = frozenset({"module", "prelude", "public", "meta", "private", "all", "import"})

Resolve = Callable[[str], bool]


class LeftToLake(Exception):
    """This build is not one the direct build knows to be the same: `lake build` runs it."""


@dataclass(frozen=True)
class Plan:
    """One direct build: the module's path without `.lean`, Lean's binary and LEAN_PATH, the replay jobs of the
    imported project modules, and what Lake has printed by the time Lean starts."""

    mod: str
    rel: str
    sha: str  # of the module's file as it was read
    lean: str
    lean_path: str
    deps: list[LL.Job]
    before: str


# ----------------------------------------------------------------------------- lean_env's twins


def header_imports(text: str) -> list[str] | None:
    """The modules a Lean file's header imports, when the header is plain `import <Module>` commands only; None for
    anything else (a `module` or `prelude` file, `public`/`meta`/`all` imports, a name that is not a plain
    identifier)."""
    toks = lean_text.blank_comments(text).split()
    mods: list[str] = []
    i = 0
    while i < len(toks) and toks[i] == "import":
        if i + 1 >= len(toks) or toks[i + 1] in _HEADER_WORDS or not _MODULE.fullmatch(toks[i + 1]):
            return None
        mods.append(toks[i + 1])
        i += 2
    if i < len(toks) and toks[i] in _HEADER_WORDS:
        return None
    return mods


def module_outputs(rel: str) -> dict[str, str]:
    """Lake's outputs of the project module at `rel` (its path without `.lean`): .olean, .ilean, .c, setup file."""
    return {
        "o": f"{BUILD_LIB}/{rel}.olean",
        "i": f"{BUILD_LIB}/{rel}.ilean",
        "c": f"{BUILD_IR}/{rel}.c",
        "setup": f"{BUILD_IR}/{rel}.setup.json",
    }


def toolchain_dir(toolchain: str) -> str:
    """A toolchain as elan names its folder: `leanprover/lean4:v4.33.1` is `leanprover--lean4---v4.33.1`."""
    return toolchain.strip().replace("/", "--").replace(":", "---")


def lean_path(root: str, manifest: str) -> str:
    """LEAN_PATH as Lake gives it to Lean in the project at `root`: each package's build outputs in the workspace's
    order (the manifest's, last first), then the project's own."""
    pk = json.loads(manifest)["packages"]
    dirs = [f"{root}/.lake/packages/{p['name']}/{BUILD_LIB}" for p in reversed(pk)]
    return ":".join([*dirs, f"{root}/{BUILD_LIB}"])


def setup_json(mod: str) -> str:
    """The setup file Lake gives Lean for a module of the project (`ModuleSetup`), without its map of import
    artifacts: Lean then finds the imports on LEAN_PATH, the same files."""
    return json.dumps(
        {
            "plugins": [],
            "package": LAKE_PACKAGE,
            "options": LEAN_OPTIONS,
            "name": mod,
            "isModule": False,
            "importArts": {},
            "dynlibs": [],
        },
        indent=1,
    )


def lean_argv(lean: str, root: str, rel: str) -> list[str]:
    """Lean's command line for the module, as Lake runs it."""
    arts = module_outputs(rel)
    return [
        lean,
        f"{root}/{rel}.lean",
        "-o",
        f"{root}/{arts['o']}",
        "-i",
        f"{root}/{arts['i']}",
        "-c",
        f"{root}/{arts['c']}",
        "--setup",
        f"{root}/{arts['setup']}",
        "--json",
    ]


# ----------------------------------------------------------------------------- what must hold before


def read_bytes(path: Path, limit: int) -> bytes:
    """A regular file's bytes, at most `limit` (ValueError for more)."""
    if not path.is_file():
        raise ValueError(f"{path} is not a file")
    with open(path, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path} is larger than {limit} bytes")
    return data


def read_text(path: Path, limit: int) -> str:
    """A regular file's text, at most `limit` bytes (ValueError for more), undecodable bytes replaced."""
    return read_bytes(path, limit).decode(errors="replace")


def built_closure(root: Path, mods: Sequence[str], resolve: Resolve) -> list[LL.Job] | None:
    """The replay jobs Lake runs for the modules `mods` and the project modules they import, imports first: each
    one's build log from its `.trace`. None when a project module among them is not built from its source and its
    imports as they are now (an output is missing, the source is as new as its .olean, or an imported project
    module's .olean is newer), its header is not plain, or a module from elsewhere is not one `resolve` finds
    built."""
    jobs: list[LL.Job] = []
    seen: set[str] = set()

    def visit(m: str) -> bool:
        if m in seen:
            return True
        seen.add(m)
        if m.split(".")[0] not in LOCAL_LIBS:
            return m.split(".")[0] != "Solutions" and resolve(m)
        rel = m.replace(".", "/")
        try:
            outs = module_outputs(rel)
            if not all((root / outs[k]).is_file() for k in ("o", "i", "c")):
                return False
            built = (root / outs["o"]).stat().st_mtime_ns
            if (root / f"{rel}.lean").stat().st_mtime_ns >= built:
                return False
            imports = header_imports(read_text(root / f"{rel}.lean", FILE_LIMIT))
            trace = LL.trace_log(read_text(root / f"{BUILD_LIB}/{rel}.trace", DIRECT_READ))
            if imports is None or trace is None or not all(visit(i) for i in imports):
                return False
            ours = [i.replace(".", "/") for i in imports if i.split(".")[0] in LOCAL_LIBS]
            if any((root / module_outputs(i)["o"]).stat().st_mtime_ns > built for i in ours):
                return False
        except (OSError, ValueError):
            return False
        jobs.append(LL.Job(m, "replay", trace))
        return True

    if not all(visit(m) for m in mods):
        return None
    return jobs


def resolves(root: Path, toolchain: Path, mod: str) -> bool:
    """`mod` is a module Lean finds built in the project's packages or in Lean's own library."""
    rel = mod.replace(".", "/") + ".olean"
    pk = root / ".lake" / "packages"
    try:
        names = sorted(p.name for p in pk.iterdir()) if pk.is_dir() else []
    except OSError:
        return False
    if any((pk / n / BUILD_LIB / rel).is_file() for n in names):
        return True
    return (toolchain / "lib" / "lean" / rel).is_file()


def _git(root: Path, *args: str) -> str:
    try:
        p = subprocess.run(
            ["git", *args],
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise LeftToLake(f"git {args[0]}: {type(e).__name__}") from e
    if p.returncode != 0:
        raise LeftToLake(f"git {args[0]} failed (exit {p.returncode})")
    return p.stdout


def ours_unchanged(root: Path) -> None:
    """The project's own files are the base commit's: none changed or removed, none added to its libraries."""
    base = _git(root, "rev-list", "--max-parents=0", "HEAD").split()
    if not base:
        raise LeftToLake("no base commit")
    changed = _git(root, "diff", "--name-only", base[-1], "--", *OURS).split("\n")
    added = _git(root, "ls-files", "--others", "--", *LOCAL_LIBS).split("\n")
    names = [n for n in (*changed, *added) if n]
    if names:
        raise LeftToLake(f"the project's own files changed: {' '.join(names[:5])}")


def plan(root: Path, mod: str, env: Mapping[str, str]) -> Plan:
    """The direct build of `mod` in the project at `root`; LeftToLake (with the reason) when it is Lake's."""
    if not _MODULE.fullmatch(mod) or mod.split(".")[0] != "Solutions" or mod.count(".") != 1:
        raise LeftToLake("not one solution module")
    if SHOWN in mod:
        raise LeftToLake(f"the module's name has `{SHOWN}` in it")
    rel = mod.replace(".", "/")
    if (root / LEFT).exists():
        raise LeftToLake("an earlier direct build here was thrown away")
    try:
        source = read_bytes(root / f"{rel}.lean", FILE_LIMIT)
        imports = header_imports(source.decode(errors="replace"))
        toolchain = toolchain_dir(read_text(root / "lean-toolchain", 1 << 16))
        lp = lean_path(str(root), read_text(root / "lake-manifest.json", 1 << 20))
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise LeftToLake(f"the project's files: {type(e).__name__}") from e
    if imports is None:
        raise LeftToLake("the header is not plain imports")
    elan = env.get("ELAN_HOME", "")
    tc = Path(elan) / "toolchains" / toolchain
    if not elan or not (tc / "bin" / "lean").is_file():
        raise LeftToLake("no Lean of the project's toolchain")
    ours_unchanged(root)
    deps = built_closure(root, imports, lambda m: resolves(root, tc, m))
    if deps is None:
        raise LeftToLake("an import is not built")
    _, before = LL.build_output([*deps, LL.Job(mod, "build", [])], finished=False)
    if SHOWN in before:
        raise LeftToLake(f"an import's build log has `{SHOWN}` in it")
    sha = hashlib.sha256(source).hexdigest()
    return Plan(mod=mod, rel=rel, sha=sha, lean=str(tc / "bin" / "lean"), lean_path=lp, deps=deps, before=before)


# ----------------------------------------------------------------------------- the build


def forget(root: Path, mod: str) -> None:
    """Every build output of a module and every record of them (Lake's `.trace` and `.hash` files, a module-system
    file of an earlier header, our own record) removed, as Lake clears them before it builds: nothing of an earlier
    build stays, and Lake, after us, builds the module again."""
    rel = Path(mod.replace(".", "/"))
    for d in (BUILD_LIB, BUILD_IR):
        folder = root / d / rel.parent
        for f in sorted(folder.glob(f"{rel.name}.*")) if folder.is_dir() else []:
            if f.is_file() or f.is_symlink():
                f.unlink(missing_ok=True)
    (root / record_file(mod)).unlink(missing_ok=True)


def record_file(mod: str) -> str:
    return f"{DIRECT_OUT}/{mod}.built.json"


def outputs_now(root: Path, rel: str) -> dict[str, list[int]]:
    """The module's .olean, .ilean and .c as they are: size and time of each (OSError when one is missing)."""
    outs = module_outputs(rel)
    stats = {k: (root / outs[k]).stat() for k in ("o", "i", "c")}
    return {k: [st.st_size, st.st_mtime_ns] for k, st in stats.items()}


def remember(root: Path, p: Plan, entries: list[LL.Entry]) -> None:
    """The record of a build Lean ended with 0, when the file is still the one that was read: what Lake keeps in a
    module's `.trace` (its log), and what tells that nothing changed since."""
    with contextlib.suppress(OSError, ValueError):
        if hashlib.sha256(read_bytes(root / f"{p.rel}.lean", FILE_LIMIT)).hexdigest() != p.sha:
            return
        doc = {
            "source": p.sha,
            "outputs": outputs_now(root, p.rel),
            "log": [{"level": e.level, "message": e.message} for e in entries],
        }
        (root / record_file(p.mod)).write_text(json.dumps(doc))


def up_to_date(root: Path, p: Plan) -> list[LL.Entry] | None:
    """The build log of the module's last direct build, when that build is still what a build would give: the same
    file, the outputs as it left them (the imports are the same ones: `plan` holds them to the base commit). None
    for anything else."""
    try:
        text = read_text(root / record_file(p.mod), DIRECT_READ)
        doc: Any = json.loads(text)
        if not isinstance(doc, dict):
            return None
        rec = cast(dict[str, Any], doc)
        if rec.get("source") != p.sha or rec.get("outputs") != outputs_now(root, p.rel):
            return None
    except (OSError, ValueError):
        return None
    return LL.trace_log(text)


def emit(text: str) -> None:
    sys.stdout.buffer.write(text.encode())
    sys.stdout.buffer.flush()


def take_back() -> None:
    """What was printed so far removed from the log (stdout is p2m-check's log file): Lake writes it from the top."""
    with contextlib.suppress(OSError, ValueError):
        sys.stdout.buffer.flush()
        os.ftruncate(1, 0)
        os.lseek(1, 0, os.SEEK_SET)


def build(root: Path, p: Plan, env: Mapping[str, str], how: Path) -> int:
    """Lean on the module as Lake runs it, in a build slot (`lake env`); Lake's output on stdout, Lake's exit code,
    and `direct` in `how`. LeftToLake when Lean's output is not where it should be or `lake env` said something
    itself: nothing of the try stays, in the log or in `.lake/build`."""
    arts = module_outputs(p.rel)
    out_f, err_f = root / DIRECT_OUT / f"{p.mod}.out", root / DIRECT_OUT / f"{p.mod}.err"
    started = root / DIRECT_OUT / f"{p.mod}.started"
    try:
        forget(root, p.mod)
        for d in (Path(arts["o"]).parent, Path(arts["c"]).parent, Path(DIRECT_OUT)):
            (root / d).mkdir(parents=True, exist_ok=True)
        for f in (out_f, err_f, started):
            f.unlink(missing_ok=True)
        (root / arts["setup"]).write_text(setup_json(p.mod))
    except OSError as e:
        raise LeftToLake(f"the build folder: {type(e).__name__}") from e
    argv = lean_argv(p.lean, str(root), p.rel)
    sh = ["/bin/sh", "-c", RUN_SH, "p2m-direct", str(started), str(out_f), str(err_f), p.lean_path]
    t0 = time.time()
    printed = ""
    try:
        with subprocess.Popen(
            ["lake", "env", *sh, *argv],
            cwd=root,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ) as proc:
            while True:
                try:
                    said, _ = proc.communicate(timeout=POLL_S)
                    break
                except subprocess.TimeoutExpired:
                    if not printed and started.exists():
                        # as Lake has it once it holds its slot: the imports' replays are in the log while Lean runs
                        t0 = time.time()
                        printed = p.before
                        emit(printed)
            rc = proc.returncode
    except OSError as e:
        take_back()
        raise LeftToLake(f"lake env: {type(e).__name__}") from e
    ms = max(1, round((time.time() - t0) * 1000))  # a build Lake ran always has a time
    try:
        stdout, stderr = read_text(out_f, DIRECT_READ), read_text(err_f, DIRECT_READ)
    except (OSError, ValueError):
        stdout = stderr = None
    why = None
    if stdout is None or stderr is None or said.strip():
        why = "Lean's output is not where it should be, or `lake env` said something itself"
    else:
        try:
            how.write_text("direct\n")
        except OSError as e:
            why = f"the answer file: {type(e).__name__}"
    if why is not None or stdout is None or stderr is None:
        take_back()
        with contextlib.suppress(OSError):
            forget(root, p.mod)
            (root / LEFT).write_text(f"{why}\n")
        raise LeftToLake(why or "")
    cmd = LL.command_line([("LEAN_PATH", p.lean_path)], argv)
    entries = LL.compile_log(cmd, stdout, stderr, rc, f"{p.rel}.lean")
    code, out = LL.build_output([*p.deps, LL.Job(p.mod, "build", entries, ms)])
    if out.startswith(printed):
        emit(out[len(printed) :])
    else:
        take_back()
        emit(out)
    if rc == 0 and code == 0:
        remember(root, p, entries)
    return code


def main(argv: Sequence[str]) -> int:
    """0 or 1 with `direct` in the module's .how file (`direct: up to date` for a replay): Lake's exit code for the
    build this ran. Anything else, with `lake: <why>` there: `lake build` is to run."""
    if len(argv) != 2:
        return 2
    root, mod = Path.cwd(), argv[1]
    how = root / HOW_DIR / f"{mod}.how"
    try:
        p = plan(root, mod, os.environ)
        entries = up_to_date(root, p)
        if entries is None:
            return build(root, p, os.environ, how)
        code, out = LL.build_output([*p.deps, LL.Job(mod, "replay", entries)])
        how.write_text("direct: up to date\n")
        emit(out)
        return code
    except LeftToLake as e:
        why = str(e)
    except Exception as e:  # noqa: BLE001 - a speed-up: whatever goes wrong here, Lake builds the module
        take_back()
        why = f"{type(e).__name__}: {str(e)[:200]}"
    with contextlib.suppress(OSError):
        how.write_text(f"lake: {why}\n")
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
