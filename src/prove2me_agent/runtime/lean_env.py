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

Two speed-ups that change no verdict:

- the definitions cache: a check workspace (under `<P2M_WORK>/checks/`, never mounted into a sandbox) whose
  definitions, Formalpedia stubs, targets and Lake files are byte-identical to an earlier one's gets that one's build
  outputs copied in, so Lake finds them up to date; the outputs are built once per key, in the jail;
- the Mathlib warm-up (`warm_mathlib`): page cache is charged to the cgroup that reads a page first, so after
  Mathlib's files were evicted a model's Lean start inside its memory-capped sandbox could not read them back in
  time. When a sample of Mathlib's largest build files is much less resident than after the last warm-up, one
  `import Mathlib` runs on the host, in a build slot, at idle priority.

The tuning (jail image, user and memory, build slots, the cache's folder, the warm-up) is config.py's `TUNING`.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import json
import mmap
import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from aisathome_harness.host import Host, mem_total_gb
from aisathome_harness.lean import pkgsets, replay
from aisathome_harness.lean.toolchain import LeanToolchain, open_build_dirs
from aisathome_harness.sandbox import jail as HJ
from aisathome_harness.sandbox import sandbox as HS

from prove2me_agent.runtime import config
from prove2me_agent.runtime import scaffold as SC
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
