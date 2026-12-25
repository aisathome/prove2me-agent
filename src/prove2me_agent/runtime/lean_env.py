# SPDX-License-Identifier: Apache-2.0
"""The Lean environment on a runner, and the check's Lean (`HarnessLean`, the `check.lean.Lean` a task uses).

The environment is prove2me's (`data/lean-env/`: the Lean and Mathlib versions the platform builds with, laid out as
its setup guide describes). A runner keeps it built under `<P2M_WORK>/env/<key>/`, the key being the harness's
`pkgsets.key` of its `lake-manifest.json` (the same key the release records). A workspace (a task's tree or a check's)
is that environment's Lake files, the leaf's definitions, the Formalpedia stubs, and the environment's packages as a
hard-link farm (`LeanHost.fresh_ws`).

Every Lean run on text a model wrote goes through `LeanHost.shell` or `HarnessLean.kernel`: a throwaway container
(the harness's jail: no network, no secrets, a uid of its own that can write the workspace's `.lake` only, memory,
process and CPU-time limits), holding one of the host's build slots meanwhile. A run over its wall clock raises
`LeanTimeout` with the output so far.

Three speed-ups that change no verdict:

- the definitions cache: a check workspace (under `<P2M_WORK>/checks/`, never mounted into a sandbox) whose
  definitions, Formalpedia stubs, targets and Lake files are byte-identical to an earlier one's gets that one's build
  outputs copied in, so Lake finds them up to date; the outputs are built once per key, in the jail;
- the Mathlib warm-up (`warm_mathlib`): page cache is charged to the cgroup that reads a page first, so after
  Mathlib's files were evicted a model's Lean start inside its memory-capped sandbox could not read them back in
  time. When a sample of Mathlib's largest build files is much less resident than after the last warm-up, one
  `import Mathlib` runs on the host, in a build slot, at idle priority;
- the direct build (`LeanHost.direct_build`, `P2M_LEAN_DIRECT`): the check's `lake build` of one solution module runs
  Lean as Lake would (the same command line, environment, jail and outputs) without Lake's walk over every Mathlib
  module, and its `lake build` of definitions, stubs and targets that are all built already (from the definitions
  cache) runs nothing: in both, the output is Lake's, rebuilt from Lean's messages and the build logs
  (`check.lakelog`). Anything it does not know to be the same (a header it does not read plainly, an import not built
  yet, Lean's output not where it should be) falls back to `lake build`. The model's own `p2m-check` builds the same
  way in its sandbox when `P2M_CHECK_DIRECT` (unset: this setting) is on: the knowledge mount's `lib/p2m_direct.py`,
  with byte copies of `check.lakelog` and `lean_text` beside it.

The tuning (jail image, user and memory, build slots, the cache's folder, the warm-up) is config.py's `TUNING`.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import json
import mmap
import os
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from aisathome_harness import safefs
from aisathome_harness.host import Host, mem_total_gb
from aisathome_harness.lean import pkgsets, replay
from aisathome_harness.lean.toolchain import JAIL_ELAN, JAIL_WS, LeanToolchain, open_build_dirs
from aisathome_harness.sandbox import jail as HJ
from aisathome_harness.sandbox import sandbox as HS

from prove2me_agent.runtime import config, lean_text
from prove2me_agent.runtime import scaffold as SC
from prove2me_agent.runtime.check import lakelog as LL
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.check.lean import TRUSTED_TREES, Lean, LeanTimeout, Run

Json = dict[str, Any]
Log = Callable[[str], None]
Execute = Callable[[HJ.Jail, list[str], float | None, Path | None], tuple[int, str]]
FpWriter = Callable[[Path, Json], list[str]]  # the Formalpedia stubs into a workspace; returns the modules written
Probe = Callable[[Path], tuple[int, int]]
DefsCache = Literal["hit", "built", "none", "failed"]

ENV_SRC = Path(__file__).resolve().parent / "data" / "lean-env"
LAKE_FILES = ("lakefile.lean", "lean-toolchain", "lake-manifest.json")  # a workspace's copies of the environment's
TARGETS_LIB = (
    "\n-- the check's targets, compiled before the solution (check.verdict.target_module)\nlean_lib «Targets»\n"
)
DEFS_TIMEOUT_S = 3600  # the definitions cache's one build of a key
WARM_SAMPLE = 48  # the largest Mathlib build files: a cheap residency probe (mincore, no reads)
# An import touches only part of each file (the sample is about half resident right after a warm import), so the
# trigger is relative to the residency measured after this runner's last warm-up: below WARM_DROP times it, or none yet.
WARM_DROP = 0.8
WARM_TIMEOUT_S = 900
# the direct build: the module tree of a build's outputs (Lake's layout), where Lean's own output is kept for us, how
# much of it is read, and the workspace's libraries an import may come from (Targets only where the lakefile has it)
BUILD_LIB = ".lake/build/lib/lean"
BUILD_IR = ".lake/build/ir"
DIRECT_OUT = ".lake/build/p2m-direct"
DIRECT_READ = 64 << 20
LOCAL_LIBS = ("Definitions", "Theorems")
LAKE_PACKAGE = "prove2me"  # the lakefile's package and its leanOptions, as Lake puts them in a module's setup file
LEAN_OPTIONS: dict[str, Any] = {"autoImplicit": False}
_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_']*(?:\.[A-Za-z_][A-Za-z0-9_']*)*")
_HEADER_WORDS = frozenset({"module", "prelude", "public", "meta", "private", "all", "import"})


def _say(msg: str) -> None:
    print(msg, flush=True)


# ----------------------------------------------------------------------------- the environment


def env_key() -> str:
    """The environment's key: the harness's pkgsets.key of its lake-manifest.json."""
    return pkgsets.key((ENV_SRC / "lake-manifest.json").read_text())


def env_dir(work: Path) -> Path:
    return work / "env" / env_key()


def env_ready(d: Path) -> bool:
    """The environment at `d` is built: its record and Mathlib's compiled root module are there."""
    return (d / "env.json").exists() and (d / pkgsets.MATHLIB_OLEAN).exists()


def run_jailed(jail: HJ.Jail, argv: list[str], timeout: float | None, log: Path | None) -> tuple[int, str]:
    """Run `argv` in `jail`: the one place a jail is started, so a test can stand in for Docker."""
    return jail.run(argv, timeout=timeout, log=log)


def _text(out: str | bytes | None) -> str:
    if isinstance(out, bytes):
        return out.decode("utf-8", errors="replace")
    return out or ""


def _plain_dir(root: Path, rel: str) -> bool:
    """`root/rel` is a directory reached without a symlink below `root` (a jail can write `.lake`)."""
    p = root
    for part in rel.split("/"):
        p = p / part
        if p.is_symlink() or not p.is_dir():
            return False
    return True


# ----------------------------------------------------------------------------- the host


@dataclass(frozen=True, kw_only=True)
class LeanHost:
    """This runner's Lean: where the work goes, the toolchain, the host's slots and limits, the jail's settings."""

    work: Path
    image: str  # the sandbox image (a root-owned leftover is removed in a container of it)
    jail_image: str
    toolchain: LeanToolchain
    host: Host
    jail_user: str
    jail_memory_gb: float
    defs_cache: Path | None  # the definitions cache's folder; None: off
    warm: bool
    direct: bool  # the direct build (module docstring)
    check_direct: bool = False  # the same build in the sandbox's `p2m-check` (runner.recipe, the knowledge mount)
    execute: Execute = run_jailed  # a test's stand-in for the jail
    say: Log = _say

    @staticmethod
    def from_env(env: Mapping[str, str], *, execute: Execute = run_jailed, say: Log = _say) -> LeanHost:
        """The host part of the configuration and the Lean tuning; ConfigError when either is incomplete or
        malformed. The jail's defaults: the host's image, the harness's user, 3/4 of the machine's memory (at least
        8 GB: a Lean start maps ~7 GB of Mathlib)."""
        h = config.host(env)
        lc = config.lean(env, h.work)
        over: dict[str, Any] = {}
        if lc.build_slots is not None:
            over["slots"] = lc.build_slots
        if lc.build_min_free_gb is not None:
            over["build_min_free_gb"] = lc.build_min_free_gb
        host = Host.sized(**over)
        return LeanHost(
            work=h.work,
            image=h.image,
            jail_image=lc.jail_image or h.image,
            toolchain=LeanToolchain(
                h.elan_home, cache_dir=h.work / "lake-cache", artifact_cache=False, threads=host.threads
            ),
            host=host,
            jail_user=lc.jail_user or HJ.JAIL_USER,
            jail_memory_gb=lc.jail_memory_gb or max(8, round(0.75 * mem_total_gb())),
            defs_cache=lc.defs_cache,
            warm=lc.warm,
            direct=lc.direct,
            check_direct=lc.check_direct,
            execute=execute,
            say=say,
        )

    @property
    def env_dir(self) -> Path:
        return env_dir(self.work)

    def jail_limits(self, cpu_s: int | None = None) -> dict[str, Any]:
        return {
            "user": self.jail_user,
            "memory_gb": self.jail_memory_gb,
            "pids": self.host.pids,
            "cpus": self.host.cpus,
            "cpu_s": cpu_s,
        }

    def _slot(self, slot: bool) -> AbstractContextManager[object]:
        return self.host.slot() if slot else nullcontext()

    def shell(
        self,
        cmd: str,
        ws: Path,
        *,
        timeout: float | None,
        log: Path | None,
        slot: bool = True,
        cpu_s: int | None = None,
    ) -> Run:
        """`cmd` (a `lake ...` command line) in workspace `ws`, in a jail: elan and the package farm read-only, the
        workspace writable for the jail's uid in `.lake` only. `cpu_s`: each process's CPU-time limit. `slot`: hold
        one of the host's build slots meanwhile. Raises LeanTimeout (with the output so far) past `timeout`."""
        pkgsets.make_readable(self.env_dir)
        open_build_dirs(ws)
        jail = self.toolchain.jail(self.jail_image, ws, **self.jail_limits(cpu_s))
        try:
            with self._slot(slot):
                rc, out = self.execute(jail, shlex.split(cmd), timeout, log)
        except subprocess.TimeoutExpired as e:
            raise LeanTimeout(cmd, e.timeout, _text(e.output)) from e
        return Run(rc, out)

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
        timeout: float | None,
        cpu_s: int | None,
        log: Path | None,
    ) -> Run:
        """The harness's kernel replay of `module`'s compiled `decl` against `target`, compiled in `target_module`
        into the trusted snapshot (ws/../trusted) before the solution existed; in a jail, in a build slot. The
        solution's module is never imported."""
        try:
            with self._slot(True):
                rc, out = replay.run(
                    self.toolchain,
                    self.jail_image,
                    ws=ws,
                    trusted=ws.parent / "trusted",
                    module=module,
                    target=target,
                    target_module=target_module,
                    decl=decl,
                    mark=mark,
                    allowed=allowed,
                    work=ws.parent / "replay",
                    timeout=timeout,
                    log=log,
                    execute=self.execute,
                    **self.jail_limits(cpu_s),
                )
        except subprocess.TimeoutExpired as e:
            raise LeanTimeout(f"kernel replay of {module}", e.timeout, _text(e.output)) from e
        return Run(rc, out)

    # ------------------------------------------------------------------------- the direct build

    def direct_build(self, cmd: str, ws: Path, *, timeout: float, log: Path | None, cpu_s: int | None) -> Run | None:
        """`cmd` (`lake build <modules>`) without Lake's walk over the environment, with Lake's output (module
        docstring): one `Solutions.*` module compiled by Lean in the jail, or workspace modules that are all built
        already replayed from their build logs. None when this build is not one it can do the same way: the caller
        runs `lake build`. Raises LeanTimeout past `timeout` as the jailed `lake build` does."""
        argv = cmd.split(" ")
        if len(argv) < 3 or argv[:2] != ["lake", "build"] or not all(_MODULE.fullmatch(m) for m in argv[2:]):
            return None
        mods = argv[2:]
        libs = local_libs(ws)
        if len(mods) == 1 and mods[0].split(".")[0] == "Solutions" and mods[0].count(".") == 1:
            return self._direct_compile(cmd, ws, mods[0], libs, timeout=timeout, log=log, cpu_s=cpu_s)
        if all(m.split(".")[0] in libs for m in mods):
            jobs = built_closure(ws, mods, libs, self.resolves)
            if jobs is None:
                return None
            rc, out = LL.build_output(jobs)
            _log_run(log, f"{cmd} (direct: up to date, the build logs replayed)", out, f"exit {rc}", time.time())
            return Run(rc, out)
        return None

    def _direct_compile(
        self,
        cmd: str,
        ws: Path,
        mod: str,
        libs: tuple[str, ...],
        *,
        timeout: float,
        log: Path | None,
        cpu_s: int | None,
    ) -> Run | None:
        rel = mod.replace(".", "/")
        try:
            text = safefs.read_text(ws, f"{rel}.lean", limit=V.FILE_LIMIT)
        except (OSError, ValueError):
            return None
        imports = header_imports(text)
        lean = self.lean_bin()
        if imports is None or lean is None:
            return None
        deps = built_closure(ws, imports, libs, self.resolves)
        if deps is None:
            return None
        arts = module_outputs(rel)
        out_f, err_f = f"{DIRECT_OUT}/{mod}.out", f"{DIRECT_OUT}/{mod}.err"
        try:
            self._forget(ws, rel)
            for f in (out_f, err_f):
                safefs.unlink(ws, f)
            for d in (str(Path(arts["o"]).parent), str(Path(arts["c"]).parent), DIRECT_OUT):
                safefs.mkdirs(ws, d)
            safefs.write_text(ws, arts["setup"], setup_json(mod))
            pkgsets.make_readable(self.env_dir)
            open_build_dirs(ws)
        except OSError:
            return None
        lean_argv = [f"{JAIL_WS}/{rel}.lean", "-o", f"{JAIL_WS}/{arts['o']}", "-i", f"{JAIL_WS}/{arts['i']}"]
        lean_argv = [
            lean,
            *lean_argv,
            "-c",
            f"{JAIL_WS}/{arts['c']}",
            "--setup",
            f"{JAIL_WS}/{arts['setup']}",
            "--json",
        ]
        lp = jail_lean_path()
        jail = self.toolchain.jail(self.jail_image, ws, **self.jail_limits(cpu_s))
        jail.env = {**jail.env, "LEAN_PATH": lp}
        argv = ["/bin/sh", "-c", 'o=$1 e=$2; shift 2; exec "$@" >"$o" 2>"$e"', "p2m-direct"]
        argv += [f"{JAIL_WS}/{out_f}", f"{JAIL_WS}/{err_f}", *lean_argv]
        shown = shlex.join(lean_argv)
        t0 = time.time()
        try:
            with self._slot(True):
                rc, pipe = self.execute(jail, argv, timeout, None)
        except subprocess.TimeoutExpired as e:
            _, so_far = LL.build_output([*deps, LL.Job(mod, "build", [])], finished=False)
            _log_run(log, shown, so_far, f"timed out after {e.timeout:.0f}s", t0)
            raise LeanTimeout(cmd, e.timeout, so_far) from e
        ms = max(1, round((time.time() - t0) * 1000))  # a build Lake ran always has a time
        try:
            stdout = safefs.read_text(ws, out_f, limit=DIRECT_READ)
            stderr = safefs.read_text(ws, err_f, limit=DIRECT_READ)
        except (OSError, ValueError):
            stdout = stderr = None
        if stdout is None or stderr is None or pipe.strip():
            # Lean's output is not where the jail should have left it, or the jail said something itself (Docker,
            # the shell): Lake builds the module again from nothing, and its output says what happened
            with suppress(OSError):
                self._forget(ws, rel)
            return None
        entries = LL.compile_log(LL.command_line([("LEAN_PATH", lp)], lean_argv), stdout, stderr, rc, f"{rel}.lean")
        code, out = LL.build_output([*deps, LL.Job(mod, "build", entries, ms)])
        out = capped(out, jail.output_limit)
        _log_run(log, shown, out, f"exit {code}", t0)
        return Run(code, out)

    @staticmethod
    def _forget(ws: Path, rel: str) -> None:
        """A module's build outputs and Lake's record of them removed (never through a symlink), so that nothing of an
        earlier build of it stays and Lake, after us, builds it again."""
        outs = module_outputs(rel)
        for f in (*outs.values(), f"{BUILD_LIB}/{rel}.trace", *(f"{outs[k]}.hash" for k in ("o", "i", "c"))):
            safefs.unlink(ws, f)

    def lean_bin(self) -> str | None:
        """Lean of the environment's toolchain as Lake runs it in the jail, or None when the host has no such
        toolchain."""
        tc = toolchain_dir()
        if not (self.toolchain.elan_home / "toolchains" / tc / "bin" / "lean").is_file():
            return None
        return f"{JAIL_ELAN}/toolchains/{tc}/bin/lean"

    def resolves(self, ws: Path, mod: str) -> bool:
        """`mod` is a module Lean finds built in the workspace's packages or in Lean's own library."""
        rel = mod.replace(".", "/") + ".olean"
        pk = ws / ".lake" / "packages"
        try:
            names = sorted(p.name for p in pk.iterdir()) if safefs.is_dir(ws, ".lake/packages") else []
        except OSError:
            return False
        if any(safefs.exists(pk / n, f"{BUILD_LIB}/{rel}") for n in names):
            return True
        return (self.toolchain.elan_home / "toolchains" / toolchain_dir() / "lib" / "lean" / rel).is_file()

    def remove_tree(self, d: Path) -> None:
        """Remove a workspace: what a jail wrote there is removable by an ordinary removal (umask 0), and what it made
        unremovable goes as root in a throwaway container (remove_state)."""
        shutil.rmtree(d, ignore_errors=True)
        if d.exists() or d.is_symlink():
            self.remove_state(d)

    def remove_state(self, d: Path) -> None:
        """Remove a host-only folder, also what overlayfs leaves root-owned in it (after a reboot mid-session): an
        ordinary removal first, then the harness's `remove_as_root`. Never for the model's tree or HOME. Raises
        RuntimeError when anything is left."""
        if d.is_symlink():
            d.unlink()
            return
        if not d.exists():
            return
        shutil.rmtree(d, ignore_errors=True)
        if d.exists():
            HS.remove_as_root(d, self.image)
        if d.exists():
            raise RuntimeError(f"cannot remove {d}: root-owned files that a container as root could not remove either")

    def relink(self, tree: Path) -> None:
        """The tree's .lake/packages as a hard-link farm of this host's environment (again, after a restore). A
        restored tree is the model's: a symlink at `.lake`, `.lake/packages` or `.lake/pkgset` goes first, so the
        farm and its mark are never written through one to a path outside the tree."""
        lake = tree / ".lake"
        for p in (lake, lake / "packages", lake / "pkgset"):
            if p.is_symlink():
                p.unlink()
        pkgsets.link_packages(self.env_dir, tree)

    # ------------------------------------------------------------------------- workspaces

    def fresh_ws(
        self,
        ws: Path,
        *,
        mirror: Path,
        closure: Sequence[str],
        extra: Mapping[str, str] | None,
        fp: Json | None,
        targets: Mapping[str, str] | None,
        fp_writer: FpWriter,
    ) -> list[str]:
        """A Lake workspace at `ws`: the environment's Lake files, the definitions of `closure` (`extra`'s text when it
        has the name, else the mirror's `Definitions/Def_<name>.lean`), an empty Solutions/, the Formalpedia stubs of
        `fp`'s imports (`fp_writer`), the `targets` modules (module name -> text) in a library of their own, and the
        environment's packages as a hard-link farm. Returns the Formalpedia modules written. A check workspace gets
        its definitions' build outputs from the cache."""
        if ws.exists():
            self.remove_tree(ws)
        (ws / "Definitions").mkdir(parents=True)
        (ws / "Solutions").mkdir()
        for f in LAKE_FILES:
            shutil.copy(ENV_SRC / f, ws / f)
        for s in closure:
            if extra and s in extra:
                (ws / "Definitions" / f"Def_{s}.lean").write_text(extra[s])
                continue
            shutil.copy(mirror / "Definitions" / f"Def_{s}.lean", ws / "Definitions" / f"Def_{s}.lean")
        done = fp_writer(ws, fp) if fp and fp.get("imports") else []
        for mod, text in (targets or {}).items():
            (ws / "Targets").mkdir(exist_ok=True)
            (ws / (mod.replace(".", "/") + ".lean")).write_text(text)
        if targets:  # a library of its own in the check's workspace only (a task's tree has none)
            with open(ws / "lakefile.lean", "a") as fh:
                fh.write(TARGETS_LIB)
        (ws / ".gitignore").write_text(".lake/\n")
        pkgsets.link_packages(self.env_dir, ws)
        if self.defs_cache is not None and self.defs_cache_applies(ws):
            try:
                self.defs_from_cache(ws)
            except OSError as e:  # the cache is a speed-up: the caller's own build goes on without it
                self.say(f"definitions cache: {type(e).__name__}: {str(e)[:200]}; building without it")
        return done

    def defs_cache_applies(self, ws: Path) -> bool:
        """Only the check workspaces (<work>/checks/: host-only, never mounted into a sandbox); a task's tree builds
        its definitions itself."""
        try:
            ws.resolve().relative_to((self.work / "checks").resolve())
        except ValueError:
            return False
        return True

    def defs_key(self, ws: Path) -> tuple[str, list[str]] | None:
        """(the key of the workspace's own modules, their module names), or None when it has none to build."""
        h = hashlib.sha256(f"env {self.env_dir.name}\n".encode())
        mods: list[str] = []
        for f in LAKE_FILES:
            h.update(f"{f}\n".encode() + (ws / f).read_bytes() + b"\n")
        for d in TRUSTED_TREES:
            for p in sorted((ws / d).glob("*")) if (ws / d).is_dir() else []:
                h.update(f"{d}/{p.name} {hashlib.sha256(p.read_bytes()).hexdigest()}\n".encode())
                if p.suffix == ".lean":
                    mods.append(f"{d}.{p.stem}")
        return (h.hexdigest()[:32], mods) if mods else None

    def defs_from_cache(self, ws: Path, timeout: float = DEFS_TIMEOUT_S) -> DefsCache:
        """The workspace's Definitions/Theorems/Targets build outputs put in place from the template of its key, the
        template built first when there is none (one `lake build` of those modules, jailed, in a slot). `hit`,
        `built`, `none` (no modules), or `failed` (they do not build: nothing cached, the caller's own build reports
        it, and a later workspace of the same key does not try again)."""
        root = self.defs_cache
        k = self.defs_key(ws)
        if root is None or k is None:
            return "none"
        key, mods = k
        tpl = root / key
        if (tpl / "build").is_dir():
            shutil.copytree(tpl / "build", ws / ".lake" / "build", symlinks=True, dirs_exist_ok=True)
            return "hit"
        if (tpl / "FAILED").exists():
            return "failed"
        try:
            rc: int | str | None = self.shell(
                "lake build " + " ".join(mods), ws, timeout=timeout, log=ws.parent / "defs-cache.log"
            ).rc
        except LeanTimeout:
            rc = "timeout"
        tpl.parent.mkdir(parents=True, exist_ok=True)
        if rc != 0:
            tpl.mkdir(exist_ok=True)
            (tpl / "FAILED").write_text(f"rc {rc}\n")
            return "failed"
        if not _plain_dir(ws, ".lake/build"):  # written by the jail's uid: never copied through a symlink
            return "failed"
        tmp = root / f".tmp-{key}-{os.getpid()}"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(ws / ".lake" / "build", tmp / "build", symlinks=True)
        try:
            tmp.rename(tpl)  # atomic; another worker's template of the same key may have won
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)
        return "built"


# ----------------------------------------------------------------------------- the direct build's parts


def header_imports(text: str) -> list[str] | None:
    """The modules a Lean file's header imports, when the header is plain `import <Module>` commands only; None for
    anything else (a `module` or `prelude` file, `public`/`meta`/`all` imports, a name that is not a plain
    identifier), which the direct build leaves to Lake."""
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


def local_libs(ws: Path) -> tuple[str, ...]:
    """The workspace's own libraries an import may name (not Solutions: a check never imports another solution)."""
    try:
        has_targets = safefs.read_text(ws, "lakefile.lean", limit=1 << 20).endswith(TARGETS_LIB)
    except (OSError, ValueError):
        has_targets = False
    return (*LOCAL_LIBS, "Targets") if has_targets else LOCAL_LIBS


def module_outputs(rel: str) -> dict[str, str]:
    """Lake's outputs of the workspace module at `rel` (its path without `.lean`): .olean, .ilean, .c, setup file."""
    return {
        "o": f"{BUILD_LIB}/{rel}.olean",
        "i": f"{BUILD_LIB}/{rel}.ilean",
        "c": f"{BUILD_IR}/{rel}.c",
        "setup": f"{BUILD_IR}/{rel}.setup.json",
    }


def built_closure(
    ws: Path, mods: Sequence[str], libs: tuple[str, ...], resolve: Callable[[Path, str], bool]
) -> list[LL.Job] | None:
    """The replay jobs Lake runs for the modules `mods` and the workspace modules they import, imports first: each
    one's build log from its `.trace`. None when a workspace module among them is not built (one of Lake's outputs of
    it is missing), its header is not plain, or a module from elsewhere is not one `resolve` finds built."""
    jobs: list[LL.Job] = []
    seen: set[str] = set()

    def visit(m: str) -> bool:
        if m in seen:
            return True
        seen.add(m)
        if m.split(".")[0] not in libs:
            return m.split(".")[0] != "Solutions" and resolve(ws, m)
        rel = m.replace(".", "/")
        try:
            outs = module_outputs(rel)
            if not all(safefs.exists(ws, outs[k]) for k in ("o", "i", "c")):
                return False
            imports = header_imports(safefs.read_text(ws, f"{rel}.lean", limit=V.FILE_LIMIT))
            trace = LL.trace_log(safefs.read_text(ws, f"{BUILD_LIB}/{rel}.trace", limit=DIRECT_READ))
        except (OSError, ValueError):
            return False
        if imports is None or trace is None or not all(visit(i) for i in imports):
            return False
        jobs.append(LL.Job(m, "replay", trace))
        return True

    if not all(visit(m) for m in mods):
        return None
    return jobs


def toolchain_dir() -> str:
    """The environment's toolchain as elan names its folder: `leanprover/lean4:v4.33.1` is
    `leanprover--lean4---v4.33.1`."""
    tc = (ENV_SRC / "lean-toolchain").read_text().strip()
    return tc.replace("/", "--").replace(":", "---")


def jail_lean_path() -> str:
    """LEAN_PATH as Lake gives it to Lean in the jail: each package's build outputs in the workspace's order (the
    manifest's, last first), then the workspace's own."""
    pk = json.loads((ENV_SRC / "lake-manifest.json").read_text())["packages"]
    dirs = [f"{JAIL_WS}/.lake/packages/{p['name']}/{BUILD_LIB}" for p in reversed(pk)]
    return ":".join([*dirs, f"{JAIL_WS}/{BUILD_LIB}"])


def setup_json(mod: str) -> str:
    """The setup file Lake gives Lean for a module of the workspace (`ModuleSetup`), without its map of import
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


def capped(out: str, limit: int) -> str:
    """`out` through the jail's output cap (the harness's `Jail.run`: the first `limit` bytes and a note)."""
    b = out.encode()
    if len(b) <= limit:
        return out
    return b[:limit].decode("utf-8", errors="replace") + f"\n[output cut: {len(b) - limit} more bytes]\n"


def _log_run(log: Path | None, shown: str, out: str, end: str, t0: float) -> None:
    """A run in the jail log's format (`$ <cmd>`, the output, `[<end>, <s>s]`)."""
    if not log:
        return
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as f:
        f.write(f"$ {shown}\n{out}\n[{end}, {time.time() - t0:.0f}s]\n")


# ----------------------------------------------------------------------------- the check's Lean


@dataclass(frozen=True, kw_only=True)
class HarnessLean:
    """`check.lean.Lean` on this runner, for one task: its workspaces from the environment, the leaf's definitions
    from the task's mirror, its Formalpedia stubs through `fp_writer`."""

    lh: LeanHost
    mirror: Path
    fp_writer: FpWriter

    def workspace(
        self,
        ws: Path,
        closure: list[str],
        *,
        extra: dict[str, str] | None,
        fp: dict[str, Any] | None,
        targets: dict[str, str] | None,
    ) -> list[str]:
        return self.lh.fresh_ws(
            ws, mirror=self.mirror, closure=closure, extra=extra, fp=fp, targets=targets, fp_writer=self.fp_writer
        )

    def build(self, cmd: str, ws: Path, *, timeout: float, log: Path | None, cpu_s: int | None) -> Run:
        if self.lh.direct:
            r = self.lh.direct_build(cmd, ws, timeout=timeout, log=log, cpu_s=cpu_s)
            if r is not None:
                return r
        return self.lh.shell(cmd, ws, timeout=timeout, log=log, cpu_s=cpu_s)

    def snapshot(self, ws: Path) -> None:
        replay.snapshot(ws, ws.parent / "trusted", TRUSTED_TREES)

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
        return self.lh.kernel(
            ws,
            module=module,
            decl=decl,
            target=target,
            target_module=target_module,
            mark=mark,
            allowed=allowed,
            timeout=timeout,
            cpu_s=cpu_s,
            log=log,
        )


def stamp() -> str:
    """A verdict's `checked_at`: local time with its offset."""
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def checker(lean: Lean, work: Path, sc: SC.Scaffold) -> V.Checker:
    """The check of a task: its workspaces under <work>/checks/, this environment's key, the scaffold's compile
    limit, the wall clock."""
    return V.Checker(
        lean=lean, work=work, env_key=env_key(), build_timeout_s=sc.check.build_timeout_s, clock=time.time, stamp=stamp
    )


# ----------------------------------------------------------------------------- the Mathlib warm-up


def warm_sample(work: Path, env: Path) -> list[Path]:
    """The environment's WARM_SAMPLE largest Mathlib build files (.olean, .olean.private), found once per environment
    and kept in <work>/warm/sample-<env>.json."""
    f = work / "warm" / f"sample-{env.name}.json"
    if f.exists():
        files = [Path(x) for x in json.loads(f.read_text())]
        if files and all(x.exists() for x in files):
            return files
    root = env / ".lake" / "packages" / "mathlib" / ".lake" / "build" / "lib" / "lean"
    found = sorted(
        (
            (p.stat().st_size, p)
            for p in root.rglob("*")
            if p.is_file() and (p.name.endswith(".olean") or p.name.endswith(".olean.private"))
        ),
        reverse=True,
    )
    files = [p for _, p in found[:WARM_SAMPLE]]
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps([str(p) for p in files]) + "\n")
    return files


def page_residency(path: Path) -> tuple[int, int]:
    """(resident bytes, size) of one file in the page cache: mincore(2) on a read-only shared mapping, which reads
    nothing."""
    size = os.path.getsize(path)
    if size == 0:
        return 0, 0
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    page = mmap.PAGESIZE
    fd = os.open(path, os.O_RDONLY)
    try:
        addr: int | None = libc.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, fd, 0)
        if addr is None or addr == ctypes.c_void_p(-1).value:
            raise OSError(ctypes.get_errno(), "mmap failed")
        try:
            n = (size + page - 1) // page
            vec = (ctypes.c_ubyte * n)()
            if libc.mincore(ctypes.c_void_p(addr), size, vec) != 0:
                raise OSError(ctypes.get_errno(), "mincore failed")
            return min(sum(b & 1 for b in vec) * page, size), size
        finally:
            libc.munmap(ctypes.c_void_p(addr), size)
    finally:
        os.close(fd)


def residency(files: Sequence[Path], probe: Probe = page_residency) -> float | None:
    """The resident share (0-1) of the files' bytes in the page cache, None when unknown."""
    res = size = 0
    try:
        for f in files:
            r, n = probe(f)
            res, size = res + r, size + n
    except (OSError, ValueError):
        return None
    return res / size if size else None


def warm_mathlib(
    lh: LeanHost,
    log: Log,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    force: bool = False,
    probe: Probe = page_residency,
) -> Json:
    """Mathlib's pages back into the page cache on the host when the sample is much less resident than after the last
    warm-up: one `import Mathlib` under `ionice -c3 nice -n19`, inside a build slot (rechecked once the slot is held).
    What it did (`action`: off, none, warmed, failed). Never raises: it is a speed-up."""
    try:
        return _warm(lh, log, run, force, probe)
    except Exception as e:  # noqa: BLE001 - a speed-up must not fail a task
        log(f"Mathlib pre-warm: {type(e).__name__}: {str(e)[:200]}")
        return {"action": "failed", "why": type(e).__name__}


def _warm(
    lh: LeanHost, log: Log, run: Callable[..., subprocess.CompletedProcess[str]], force: bool, probe: Probe
) -> Json:
    if not lh.warm:
        return {"action": "off"}
    env = lh.env_dir
    try:
        files = warm_sample(lh.work, env)
    except OSError as e:
        return {"action": "none", "why": f"no sample: {type(e).__name__}"}
    r0 = residency(files, probe)
    if r0 is None:
        return {"action": "none", "why": "residency unknown"}
    base_f = lh.work / "warm" / f"baseline-{env.name}.json"
    try:
        base: float | None = float(json.loads(base_f.read_text())["after"])
    except (OSError, ValueError, KeyError, TypeError):
        base = None

    def low(r: float) -> bool:
        return base is None or r < WARM_DROP * base

    if not low(r0) and not force:
        return {"action": "none", "residency": round(r0, 3), "baseline": round(base or 0.0, 3)}
    smoke = lh.work / "warm" / "Warm.lean"
    smoke.parent.mkdir(parents=True, exist_ok=True)
    smoke.write_text("import Mathlib\n")
    with lh.host.slot():
        r1 = residency(files, probe)
        if r1 is not None and not low(r1) and not force:
            return {"action": "none", "residency": round(r1, 3), "why": "warmed meanwhile"}
        t0 = time.time()
        try:
            p = run(
                ["ionice", "-c3", "nice", "-n19", "lake", "env", "lean", str(smoke)],
                cwd=env,
                env=lh.toolchain.host_env(),
                capture_output=True,
                text=True,
                timeout=WARM_TIMEOUT_S,
            )
            rc: int | str = p.returncode
        except (OSError, subprocess.TimeoutExpired) as e:
            rc = type(e).__name__
        s = round(time.time() - t0, 1)
    r2 = residency(files, probe)
    if rc == 0 and r2:
        base_f.write_text(json.dumps({"after": r2, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n")
    out: Json = {
        "action": "warmed",
        "rc": rc,
        "s": s,
        "before": round(r0, 3),
        "after": round(r2, 3) if r2 is not None else None,
    }
    log(f"Mathlib pre-warm on the host: residency {out['before']} -> {out['after']} in {s} s (rc {rc})")
    return out
