# SPDX-License-Identifier: Apache-2.0
"""The Lean environment and the check's Lean (runtime/lean_env.py), with the jail, the package farm and the warm-up's
process faked: workspaces, the definitions cache, jailed runs and their timeouts, the kernel replay's arguments,
removal, the Mathlib warm-up's decisions, and the host's configuration."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness.host import Host, mem_total_gb
from aisathome_harness.lean import pkgsets
from aisathome_harness.lean.toolchain import LeanToolchain
from aisathome_harness.sandbox import jail as HJ
from aisathome_harness.sandbox import sandbox as HS

from prove2me_agent.runtime import config, release
from prove2me_agent.runtime import lean_env as LE
from prove2me_agent.runtime import scaffold as SC
from prove2me_agent.runtime.check.lean import Lean, LeanTimeout, Run

Json = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]
# the environment's files as prove2me's default environment has them (the key and the definitions cache depend on them)
ENV_SHA256 = {
    "lakefile.lean": "60ef263f8884c31b6da644600ccf174e09dc082515e61c864011f5289bc23219",
    "lean-toolchain": "3aac669c7a910ec2389f4e4f921b605adf6ebf2d1e0c9b9cd0be4d33f3f5db71",
    "lake-manifest.json": "1c593ec07796390d3e1ef70c0f511ed41a1d12b42b241470988157983c879e35",
    "Solutions/SmokeTest.lean": "7fb8f2d1f3e70bf9eb10a851d4e502bd76086d975b026144d1add0d35317649d",
}
ENV_KEY = "0df444a360ea-1638f8c7"


def ok(argv: list[str]) -> tuple[int, str]:
    return 0, "ok"


class Exec:
    """The jail as LeanHost starts it: each call recorded, answered by `answer` (default: exit 0, "ok")."""

    def __init__(self, answer: Callable[[list[str]], tuple[int, str]] | None = None) -> None:
        self.calls: list[tuple[HJ.Jail, list[str], float | None, Path | None]] = []
        self.answer: Callable[[list[str]], tuple[int, str]] = answer or ok

    def __call__(self, jail: HJ.Jail, argv: list[str], timeout: float | None, log: Path | None) -> tuple[int, str]:
        self.calls.append((jail, argv, timeout, log))
        return self.answer(argv)


class Links:
    """pkgsets.link_packages, faked: the calls, and an empty farm in the tree."""

    def __init__(self) -> None:
        self.calls: list[tuple[Path, Path]] = []

    def __call__(self, pset: Path, tree: Path, run: object = None) -> None:
        self.calls.append((pset, tree))
        (tree / ".lake" / "packages").mkdir(parents=True, exist_ok=True)


@pytest.fixture
def links(monkeypatch: pytest.MonkeyPatch) -> Links:
    fake = Links()
    monkeypatch.setattr(pkgsets, "link_packages", fake)
    return fake


def make_host(
    tmp: Path,
    ex: Exec | None = None,
    *,
    defs_cache: bool = False,
    warm: bool = True,
    direct: bool = False,
    said: list[str] | None = None,
) -> LE.LeanHost:
    work = tmp / "work"
    work.mkdir(parents=True, exist_ok=True)
    out = said if said is not None else []
    return LE.LeanHost(
        work=work,
        image="img/sandbox",
        jail_image="img/jail",
        toolchain=LeanToolchain(tmp / "elan", cache_dir=work / "lake-cache", threads=4),
        host=Host(state=tmp / "state", slots=1, build_min_free_gb=0, cpus=2, pids=256),
        jail_user="64000:64000",
        jail_memory_gb=8,
        defs_cache=work / "defs-cache" if defs_cache else None,
        warm=warm,
        direct=direct,
        execute=ex or Exec(),
        say=out.append,
    )


def mirror(tmp: Path) -> Path:
    m = tmp / "mirror"
    (m / "Definitions").mkdir(parents=True, exist_ok=True)
    (m / "Definitions" / "Def_A.lean").write_text("-- A from the mirror\n")
    (m / "Definitions" / "Def_B.lean").write_text("-- B from the mirror\n")
    return m


class FpWriter:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, Json]] = []

    def __call__(self, ws: Path, fp: Json) -> list[str]:
        self.calls.append((ws, fp))
        (ws / "Theorems").mkdir(exist_ok=True)
        (ws / "Theorems" / "T.lean").write_text("-- a stub\n")
        return ["Theorems.T"]


# ----------------------------------------------------------------------------- the environment


def test_env_files_and_key() -> None:
    for name, sha in ENV_SHA256.items():
        assert hashlib.sha256((LE.ENV_SRC / name).read_bytes()).hexdigest() == sha, name
    manifest = LE.ENV_SRC / "lake-manifest.json"
    assert LE.env_key() == pkgsets.key(manifest.read_text()) == release.env_key(manifest) == ENV_KEY


def test_the_release_records_the_packages_own_env_key(tmp_path: Path) -> None:
    """The runner package's env_key is the key of the environment its code uses (data/lean-env/), the same one
    research's env/ gave (its built archive is reused): no lake manifest from outside is needed."""
    tree = tmp_path / "tree"
    for rel in ("src/prove2me_agent/runtime/worker.py", release.ENV_MANIFEST):
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
    (tree / "src/prove2me_agent/runtime/worker.py").write_text("x\n")
    shutil.copyfile(LE.ENV_SRC / "lake-manifest.json", tree / release.ENV_MANIFEST)
    # the file the packager reads is the one the runtime uses
    assert (LE.ENV_SRC / "lake-manifest.json").as_posix().endswith(release.ENV_MANIFEST.removeprefix("src/"))
    got = release.package(tree, tmp_path / "out", "b" * 40, checkout=lambda _t: None)
    assert got["env_key"] == LE.env_key() == ENV_KEY
    # the published research environment's manifest (the files above) agrees, so it is accepted in its place too
    research_env = LE.ENV_SRC / "lake-manifest.json"
    again = release.package(tree, tmp_path / "o2", "b" * 40, research_env, checkout=lambda _t: None)
    assert again["env_key"] == ENV_KEY


def test_env_dir_and_ready(tmp_path: Path) -> None:
    d = LE.env_dir(tmp_path)
    assert d == tmp_path / "env" / ENV_KEY
    assert not LE.env_ready(d)
    d.mkdir(parents=True)
    (d / "env.json").write_text("{}\n")
    assert not LE.env_ready(d)
    (d / pkgsets.MATHLIB_OLEAN).parent.mkdir(parents=True)
    (d / pkgsets.MATHLIB_OLEAN).write_bytes(b"")
    assert LE.env_ready(d)


# ----------------------------------------------------------------------------- workspaces


def test_fresh_ws_layout(tmp_path: Path, links: Links) -> None:
    lh = make_host(tmp_path)
    ws = tmp_path / "tree"
    (ws / "Solutions").mkdir(parents=True)
    (ws / "Solutions" / "Old.lean").write_text("left over\n")
    fpw = FpWriter()
    fp: Json = {"imports": [{"module": "Theorems.T"}]}
    done = lh.fresh_ws(
        ws,
        mirror=mirror(tmp_path),
        closure=["A", "B"],
        extra={"B": "-- B from the hole\n"},
        fp=fp,
        targets={"Targets.Sol_x": "-- the target\n"},
        fp_writer=fpw,
    )
    assert done == ["Theorems.T"] and fpw.calls == [(ws, fp)]
    assert not (ws / "Solutions" / "Old.lean").exists() and (ws / "Solutions").is_dir()
    assert (ws / "Definitions" / "Def_A.lean").read_text() == "-- A from the mirror\n"
    assert (ws / "Definitions" / "Def_B.lean").read_text() == "-- B from the hole\n"
    assert (ws / "Targets" / "Sol_x.lean").read_text() == "-- the target\n"
    for f in ("lean-toolchain", "lake-manifest.json"):
        assert (ws / f).read_bytes() == (LE.ENV_SRC / f).read_bytes()
    assert (ws / "lakefile.lean").read_text() == (LE.ENV_SRC / "lakefile.lean").read_text() + LE.TARGETS_LIB
    assert (ws / ".gitignore").read_text() == ".lake/\n"
    assert links.calls == [(lh.env_dir, ws)]


def test_fresh_ws_without_imports_or_targets(tmp_path: Path, links: Links) -> None:
    lh = make_host(tmp_path, defs_cache=True)  # a task's tree: outside <work>/checks, no cache
    fpw = FpWriter()
    ws = tmp_path / "tree"
    assert (
        lh.fresh_ws(
            ws, mirror=mirror(tmp_path), closure=["A"], extra=None, fp={"imports": []}, targets=None, fp_writer=fpw
        )
        == []
    )
    assert fpw.calls == [] and not (ws / "Targets").exists()
    assert (ws / "lakefile.lean").read_bytes() == (LE.ENV_SRC / "lakefile.lean").read_bytes()
    assert not (lh.work / "defs-cache").exists() and isinstance(lh.execute, Exec) and lh.execute.calls == []


def build_outputs(ws: Path) -> None:
    lib = ws / ".lake" / "build" / "lib" / "lean" / "Definitions"
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "Def_A.olean").write_bytes(b"olean A")


def check_ws(lh: LE.LeanHost, name: str) -> Path:
    return lh.work / "checks" / name / "ws"


def test_defs_cache_built_then_hit(tmp_path: Path, links: Links) -> None:
    ws1: list[Path] = []

    def answer(argv: list[str]) -> tuple[int, str]:
        build_outputs(ws1[0])
        return 0, "built"

    ex = Exec(answer)
    lh = make_host(tmp_path, ex, defs_cache=True)
    m = mirror(tmp_path)
    ws1.append(check_ws(lh, "leaf1"))
    lh.fresh_ws(
        ws1[0], mirror=m, closure=["A"], extra=None, fp=None, targets={"Targets.Sol_x": "t\n"}, fp_writer=FpWriter()
    )
    assert len(ex.calls) == 1
    jail, argv, timeout, log = ex.calls[0]
    assert argv == ["lake", "build", "Definitions.Def_A", "Targets.Sol_x"]
    assert timeout == LE.DEFS_TIMEOUT_S and log == ws1[0].parent / "defs-cache.log"
    assert jail.image == "img/jail" and jail.user == "64000:64000"
    k = lh.defs_key(ws1[0])
    assert (
        k is not None
        and (lh.work / "defs-cache" / k[0] / "build" / "lib" / "lean" / "Definitions" / "Def_A.olean").exists()
    )
    # the same files in another check workspace: the outputs copied in, nothing built
    ws2 = check_ws(lh, "leaf2")
    lh.fresh_ws(
        ws2, mirror=m, closure=["A"], extra=None, fp=None, targets={"Targets.Sol_x": "t\n"}, fp_writer=FpWriter()
    )
    assert len(ex.calls) == 1
    assert (ws2 / ".lake" / "build" / "lib" / "lean" / "Definitions" / "Def_A.olean").read_bytes() == b"olean A"
    assert lh.defs_from_cache(ws2) == "hit"
    # another target: another key
    ws3 = check_ws(lh, "leaf3")
    lh.fresh_ws(
        ws3, mirror=m, closure=["A"], extra=None, fp=None, targets={"Targets.Sol_x": "u\n"}, fp_writer=FpWriter()
    )
    assert lh.defs_key(ws3) != k


def test_defs_cache_failed_is_remembered(tmp_path: Path, links: Links) -> None:
    ex = Exec(lambda _argv: (1, "error: unknown identifier"))
    lh = make_host(tmp_path, ex, defs_cache=True)
    m = mirror(tmp_path)
    ws = check_ws(lh, "leaf1")
    lh.fresh_ws(ws, mirror=m, closure=["A"], extra=None, fp=None, targets=None, fp_writer=FpWriter())
    k = lh.defs_key(ws)
    assert k is not None and (lh.work / "defs-cache" / k[0] / "FAILED").read_text() == "rc 1\n"
    assert lh.defs_from_cache(ws) == "failed" and len(ex.calls) == 1


def test_defs_cache_timeout_fails(tmp_path: Path, links: Links) -> None:
    def answer(argv: list[str]) -> tuple[int, str]:
        raise subprocess.TimeoutExpired(argv, 5, output="partial")

    lh = make_host(tmp_path, Exec(answer), defs_cache=True)
    ws = check_ws(lh, "leaf1")
    lh.fresh_ws(ws, mirror=mirror(tmp_path), closure=["A"], extra=None, fp=None, targets=None, fp_writer=FpWriter())
    k = lh.defs_key(ws)
    assert k is not None and (lh.work / "defs-cache" / k[0] / "FAILED").read_text() == "rc timeout\n"


def test_defs_cache_refuses_a_symlinked_build(tmp_path: Path, links: Links) -> None:
    ws1: list[Path] = []

    def answer(argv: list[str]) -> tuple[int, str]:
        b = ws1[0] / ".lake" / "build"
        shutil.rmtree(b)
        (tmp_path / "elsewhere").mkdir()
        b.symlink_to(tmp_path / "elsewhere")
        return 0, "built"

    lh = make_host(tmp_path, Exec(answer), defs_cache=True)
    ws1.append(lh.work / "trees" / "ws")  # outside the checks: fresh_ws leaves the cache to the call below
    lh.fresh_ws(ws1[0], mirror=mirror(tmp_path), closure=["A"], extra=None, fp=None, targets=None, fp_writer=FpWriter())
    assert lh.defs_from_cache(ws1[0]) == "failed"
    k = lh.defs_key(ws1[0])
    assert k is not None and not (lh.work / "defs-cache" / k[0]).exists()


def test_defs_cache_none_without_modules(tmp_path: Path, links: Links) -> None:
    ex = Exec()
    lh = make_host(tmp_path, ex, defs_cache=True)
    ws = check_ws(lh, "smoke")
    lh.fresh_ws(ws, mirror=mirror(tmp_path), closure=[], extra=None, fp=None, targets=None, fp_writer=FpWriter())
    assert lh.defs_key(ws) is None and lh.defs_from_cache(ws) == "none" and ex.calls == []
    off = make_host(tmp_path / "off")
    assert off.defs_from_cache(ws) == "none"


def test_defs_cache_error_is_logged(tmp_path: Path, links: Links, monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []
    lh = make_host(tmp_path, defs_cache=True, said=said)

    def broken(self: LE.LeanHost, ws: Path, timeout: float = 0) -> LE.DefsCache:
        raise PermissionError("no access")

    monkeypatch.setattr(LE.LeanHost, "defs_from_cache", broken)
    ws = check_ws(lh, "leaf1")
    assert (
        lh.fresh_ws(ws, mirror=mirror(tmp_path), closure=["A"], extra=None, fp=None, targets=None, fp_writer=FpWriter())
        == []
    )
    assert said == ["definitions cache: PermissionError: no access; building without it"]


def test_defs_cache_applies_to_checks_only(tmp_path: Path) -> None:
    lh = make_host(tmp_path, defs_cache=True)
    assert lh.defs_cache_applies(lh.work / "checks" / "x" / "ws")
    assert not lh.defs_cache_applies(lh.work / "trees" / "x")


# ----------------------------------------------------------------------------- jailed runs


def test_shell_runs_in_the_jail(tmp_path: Path) -> None:
    ex = Exec(lambda argv: (2, "out of " + " ".join(argv)))
    lh = make_host(tmp_path, ex)
    ws = tmp_path / "ws"
    ws.mkdir()
    r = lh.shell("lake build 'Solutions.Sol_x'", ws, timeout=60, log=tmp_path / "log", cpu_s=30)
    assert r == Run(2, "out of lake build Solutions.Sol_x")
    jail, argv, timeout, log = ex.calls[0]
    assert argv == ["lake", "build", "Solutions.Sol_x"] and timeout == 60 and log == tmp_path / "log"
    assert (jail.image, jail.user, jail.memory_gb, jail.pids, jail.cpus, jail.cpu_s) == (
        "img/jail",
        "64000:64000",
        8,
        256,
        2,
        30,
    )
    assert (ws / ".lake" / "build").is_dir()  # opened for the jail's uid
    assert lh.shell("lake env", ws, timeout=None, log=None, slot=False) == Run(2, "out of lake env")
    assert ex.calls[1][3] is None and ex.calls[1][0].cpu_s is None


@pytest.mark.parametrize(("output", "want"), [("partial", "partial"), (b"bytes \xff", "bytes \ufffd"), (None, "")])
def test_shell_timeout_carries_the_output(tmp_path: Path, output: str | bytes | None, want: str) -> None:
    def answer(argv: list[str]) -> tuple[int, str]:
        raise subprocess.TimeoutExpired(argv, 5, output=output)

    lh = make_host(tmp_path, Exec(answer))
    (tmp_path / "ws").mkdir()
    with pytest.raises(LeanTimeout) as e:
        lh.shell("lake build X", tmp_path / "ws", timeout=5, log=None)
    assert (e.value.cmd, e.value.timeout, e.value.output) == ("lake build X", 5, want)


def kernel_ws(tmp: Path) -> Path:
    ws = tmp / "checks" / "leaf" / "ws"
    olean = ws / ".lake" / "build" / "lib" / "lean" / "Solutions" / "Sol_x.olean"
    olean.parent.mkdir(parents=True)
    olean.write_bytes(b"compiled")
    (ws / "lean-toolchain").write_text("leanprover/lean4:v4.33.1\n")
    return ws


def test_kernel_arguments(tmp_path: Path) -> None:
    ex = Exec(lambda _argv: (0, "P2M_ab_OK same_expr=true axioms=[]"))
    lh = make_host(tmp_path, ex)
    ws = kernel_ws(tmp_path)
    allowed = ("propext", "Classical.choice", "Quot.sound", "Theorems.T")
    r = lh.kernel(
        ws,
        module="Solutions.Sol_x",
        decl="solution",
        target="p2m_check_target",
        target_module="Targets.Sol_x",
        mark="P2M_ab",
        allowed=allowed,
        timeout=600,
        cpu_s=120,
        log=tmp_path / "check.log",
    )
    assert r == Run(0, "P2M_ab_OK same_expr=true axioms=[]")
    jail, argv, timeout, log = ex.calls[0]
    assert argv[:2] == ["lean", "--run"]
    assert argv[3:7] == ["P2M_ab", "p2m_check_target", "solution", "Targets.Sol_x"]
    assert tuple(argv[-4:]) == allowed and timeout == 600 and log == tmp_path / "check.log"
    assert (jail.image, jail.user, jail.memory_gb, jail.cpu_s) == ("img/jail", "64000:64000", 8, 120)
    assert (ws.parent / "replay" / "Proof.olean").read_bytes() == b"compiled"  # the replay's own folder beside ws
    assert any(str(m.source) == str((ws.parent / "trusted").resolve()) for m in jail.mounts)


def test_kernel_timeout(tmp_path: Path) -> None:
    def answer(argv: list[str]) -> tuple[int, str]:
        raise subprocess.TimeoutExpired(argv, 9, output="so far")

    lh = make_host(tmp_path, Exec(answer))
    ws = kernel_ws(tmp_path)
    with pytest.raises(LeanTimeout) as e:
        lh.kernel(
            ws,
            module="Solutions.Sol_x",
            decl="solution",
            target="t",
            target_module="Targets.Sol_x",
            mark="M",
            allowed=(),
            timeout=9,
            cpu_s=None,
            log=None,
        )
    assert e.value.output == "so far" and e.value.timeout == 9


# ----------------------------------------------------------------------------- the check's Lean


def test_harness_lean(tmp_path: Path, links: Links, monkeypatch: pytest.MonkeyPatch) -> None:
    ex = Exec()
    lh = make_host(tmp_path, ex)
    fpw = FpWriter()
    lean: Lean = LE.HarnessLean(lh=lh, mirror=mirror(tmp_path), fp_writer=fpw)
    ws = check_ws(lh, "leaf")
    fp: Json = {"imports": [{"module": "Theorems.T"}]}
    assert lean.workspace(ws, ["A"], extra=None, fp=fp, targets={"Targets.Sol_x": "t\n"}) == ["Theorems.T"]
    assert (ws / "Definitions" / "Def_A.lean").exists() and fpw.calls == [(ws, fp)]
    assert lean.build("lake build Targets.Sol_x", ws, timeout=30, log=None, cpu_s=7) == Run(0, "ok")
    assert ex.calls[0][1] == ["lake", "build", "Targets.Sol_x"] and ex.calls[0][0].cpu_s == 7
    build_outputs(ws)
    (ws / ".lake" / "build" / "lib" / "lean" / "Solutions").mkdir()
    (ws / ".lake" / "build" / "lib" / "lean" / "Solutions" / "Sol_x.olean").write_bytes(b"not trusted")
    lean.snapshot(ws)
    assert (ws.parent / "trusted" / "Definitions" / "Def_A.olean").read_bytes() == b"olean A"
    assert not (ws.parent / "trusted" / "Solutions").exists()
    seen: list[dict[str, Any]] = []

    def kernel(self: LE.LeanHost, ws_: Path, **kw: Any) -> Run:
        seen.append({"ws": ws_, **kw})
        return Run(0, "done")

    monkeypatch.setattr(LE.LeanHost, "kernel", kernel)
    args: dict[str, Any] = {
        "module": "Solutions.Sol_x",
        "decl": "solution",
        "target": "t",
        "target_module": "Targets.Sol_x",
        "mark": "M",
        "allowed": ("propext",),
        "timeout": 5.0,
        "cpu_s": None,
        "log": None,
    }
    assert lean.kernel(ws, **args) == Run(0, "done")
    assert seen == [{"ws": ws, **args}]


def test_checker(tmp_path: Path) -> None:
    lean = LE.HarnessLean(lh=make_host(tmp_path), mirror=tmp_path, fp_writer=FpWriter())
    ck = LE.checker(lean, tmp_path / "work", SC.load("v22"))
    assert (ck.env_key, ck.build_timeout_s, ck.work, ck.lean) == (ENV_KEY, 1200, tmp_path / "work", lean)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}", ck.stamp())
    assert isinstance(ck.clock(), float)


# ----------------------------------------------------------------------------- removal and relinking


def test_remove_tree_and_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lh = make_host(tmp_path)
    d = tmp_path / "d"
    (d / "x").mkdir(parents=True)
    lh.remove_tree(d)
    assert not d.exists()
    lh.remove_state(d)  # nothing there
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    lh.remove_state(link)
    assert not link.is_symlink() and target.is_dir()


def test_remove_as_root_when_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lh = make_host(tmp_path)
    real = shutil.rmtree
    asked: list[tuple[Path, str]] = []

    def as_root(path: Path, image: str) -> bool:
        asked.append((path, image))
        real(path)
        return True

    def leaves(path: Path, ignore_errors: bool = False) -> None:  # root-owned: an ordinary removal leaves it
        return None

    monkeypatch.setattr(shutil, "rmtree", leaves)
    monkeypatch.setattr(HS, "remove_as_root", as_root)
    d = tmp_path / "state"
    d.mkdir()
    lh.remove_tree(d)
    assert asked == [(d, "img/sandbox")] and not d.exists()

    def cannot(path: Path, image: str) -> bool:
        return False

    monkeypatch.setattr(HS, "remove_as_root", cannot)
    d.mkdir()
    with pytest.raises(RuntimeError, match="cannot remove"):
        lh.remove_state(d)


def test_relink(tmp_path: Path, links: Links) -> None:
    lh = make_host(tmp_path)
    lh.relink(tmp_path / "tree")
    assert links.calls == [(lh.env_dir, tmp_path / "tree")]


def test_relink_never_writes_through_a_restored_symlink(tmp_path: Path, links: Links) -> None:
    lh = make_host(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / ".lake").symlink_to(outside)  # a checkpoint keeps the model's symlinks
    lh.relink(tree)
    assert not (tree / ".lake").is_symlink() and (tree / ".lake" / "packages").is_dir()
    assert list(outside.iterdir()) == []
    (tree / ".lake" / "pkgset").symlink_to(outside / "mark")
    shutil.rmtree(tree / ".lake" / "packages")
    (tree / ".lake" / "packages").symlink_to(outside)
    lh.relink(tree)
    assert not (tree / ".lake" / "packages").is_symlink() and not (tree / ".lake" / "pkgset").exists()
    assert list(outside.iterdir()) == []


# ----------------------------------------------------------------------------- configuration


def host_env(tmp: Path, **over: str) -> dict[str, str]:
    return {
        "P2M_WORK": str(tmp / "work"),
        "P2M_IMAGE": "img/sandbox:1",
        "P2M_ELAN_HOME": str(tmp / "elan"),
        "P2M_STATEMENT_INDEX": str(tmp / "index"),
        "P2M_LANE_TABLE": str(tmp / "lanes.json"),
        **over,
    }


def test_from_env_defaults(tmp_path: Path) -> None:
    lh = LE.LeanHost.from_env(host_env(tmp_path))
    work = tmp_path / "work"
    sized = Host.sized()
    assert (lh.work, lh.image, lh.jail_image, lh.jail_user) == (work, "img/sandbox:1", "img/sandbox:1", HJ.JAIL_USER)
    assert lh.jail_memory_gb == max(8, round(0.75 * mem_total_gb()))
    assert (lh.host.slots, lh.host.build_min_free_gb, lh.host.threads) == (
        sized.slots,
        sized.build_min_free_gb,
        sized.threads,
    )
    tc = lh.toolchain
    assert (tc.elan_home, tc.cache_dir, tc.artifact_cache, tc.threads) == (
        tmp_path / "elan",
        work / "lake-cache",
        False,
        sized.threads,
    )
    assert lh.defs_cache == work / "defs-cache" and lh.warm and not lh.direct
    assert lh.execute is LE.run_jailed


def test_from_env_tuning(tmp_path: Path) -> None:
    ex = Exec()
    env = host_env(
        tmp_path,
        P2M_JAIL_IMAGE="img/jail:2",
        P2M_JAIL_USER="65000:65000",
        P2M_JAIL_MEMORY_GB="12",
        P2M_BUILD_SLOTS="3",
        P2M_BUILD_MIN_FREE_GB="0",
        P2M_DEFS_CACHE="off",
        P2M_WARM="0",
        P2M_LEAN_DIRECT="1",
    )
    lh = LE.LeanHost.from_env(env, execute=ex)
    assert (lh.jail_image, lh.jail_user, lh.jail_memory_gb) == ("img/jail:2", "65000:65000", 12)
    assert (lh.host.slots, lh.host.build_min_free_gb) == (3, 0)
    assert lh.defs_cache is None and not lh.warm and lh.direct and lh.execute is ex
    lc = config.lean(host_env(tmp_path, P2M_DEFS_CACHE=str(tmp_path / "cache"), P2M_JAIL_MEMORY_GB="0"), tmp_path)
    assert lc.defs_cache == tmp_path / "cache" and lc.jail_memory_gb is None and lc.warm
    assert config.lean(host_env(tmp_path, P2M_DEFS_CACHE="yes"), tmp_path).defs_cache == tmp_path / "defs-cache"


def test_from_env_refuses_malformed(tmp_path: Path) -> None:
    env = host_env(
        tmp_path,
        P2M_BUILD_SLOTS="9",
        P2M_JAIL_USER="0:0",
        P2M_WARM="maybe",
        P2M_JAIL_MEMORY_GB="lots",
        P2M_LEAN_DIRECT="sometimes",
    )
    with pytest.raises(config.ConfigError) as e:
        LE.LeanHost.from_env(env)
    for var in ("P2M_BUILD_SLOTS", "P2M_JAIL_USER", "P2M_WARM", "P2M_JAIL_MEMORY_GB", "P2M_LEAN_DIRECT"):
        assert var in str(e.value)
    with pytest.raises(config.ConfigError, match="P2M_JAIL_USER"):
        config.lean(host_env(tmp_path, P2M_JAIL_USER="worker"), tmp_path)
    with pytest.raises(config.ConfigError, match="P2M_WORK"):
        LE.LeanHost.from_env({})


def test_readme_lists_every_tuning_variable() -> None:
    readme = (ROOT / "README.md").read_text()
    assert [v for v in config.TUNING if f"`{v}`" not in readme] == []


# ----------------------------------------------------------------------------- the Mathlib warm-up


class Pages:
    """Page residency, faked: every sample file is `share` resident."""

    def __init__(self, share: float) -> None:
        self.share = share
        self.calls = 0

    def __call__(self, path: Path) -> tuple[int, int]:
        self.calls += 1
        return round(self.share * 1000), 1000


class Runs:
    """subprocess.run for the warm-up: the calls; a run warms the pages (or raises `error`)."""

    def __init__(self, pages: Pages, rc: int = 0, error: Exception | None = None) -> None:
        self.pages, self.rc, self.error = pages, rc, error
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, kw))
        if self.error is not None:
            raise self.error
        self.pages.share = 0.5
        return subprocess.CompletedProcess(argv, self.rc, "", "")


def mathlib(lh: LE.LeanHost, sizes: dict[str, int]) -> Path:
    root = lh.env_dir / ".lake" / "packages" / "mathlib" / ".lake" / "build" / "lib" / "lean"
    for name, n in sizes.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"x" * n)
    return root


def baseline(lh: LE.LeanHost) -> Path:
    return lh.work / "warm" / f"baseline-{lh.env_dir.name}.json"


def test_warm_sample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lh = make_host(tmp_path)
    monkeypatch.setattr(LE, "WARM_SAMPLE", 2)
    root = mathlib(lh, {"A.olean": 30, "B/C.olean.private": 20, "D.olean": 10, "E.ilean": 99})
    assert LE.warm_sample(lh.work, lh.env_dir) == [root / "A.olean", root / "B/C.olean.private"]
    kept = lh.work / "warm" / f"sample-{ENV_KEY}.json"
    assert json.loads(kept.read_text()) == [str(root / "A.olean"), str(root / "B/C.olean.private")]
    (root / "A.olean").unlink()
    (root / "D.olean").write_bytes(b"x" * 40)
    assert LE.warm_sample(lh.work, lh.env_dir) == [root / "D.olean", root / "B/C.olean.private"]
    assert LE.warm_sample(lh.work, lh.env_dir) == [root / "D.olean", root / "B/C.olean.private"]  # from the file


def test_warm_without_baseline_warms(tmp_path: Path) -> None:
    lh = make_host(tmp_path)
    mathlib(lh, {"A.olean": 10})
    pages, said = Pages(0.4), list[str]()
    runs = Runs(pages)
    out = LE.warm_mathlib(lh, said.append, run=runs, probe=pages)
    assert out["action"] == "warmed" and (out["rc"], out["before"], out["after"]) == (0, 0.4, 0.5)
    argv, kw = runs.calls[0]
    assert argv == ["ionice", "-c3", "nice", "-n19", "lake", "env", "lean", str(lh.work / "warm" / "Warm.lean")]
    assert (
        kw["cwd"] == lh.env_dir
        and kw["timeout"] == LE.WARM_TIMEOUT_S
        and kw["env"]["ELAN_HOME"] == str(tmp_path / "elan")
    )
    assert (lh.work / "warm" / "Warm.lean").read_text() == "import Mathlib\n"
    assert json.loads(baseline(lh).read_text())["after"] == 0.5
    assert said and said[0].startswith("Mathlib pre-warm on the host: residency 0.4 -> 0.5")


def test_warm_decisions(tmp_path: Path) -> None:
    lh = make_host(tmp_path)
    mathlib(lh, {"A.olean": 10})
    baseline(lh).parent.mkdir(parents=True, exist_ok=True)
    baseline(lh).write_text(json.dumps({"after": 0.5}))
    resident = Pages(0.45)  # above 0.8 of the baseline
    runs = Runs(resident)
    assert LE.warm_mathlib(lh, print, run=runs, probe=resident) == {
        "action": "none",
        "residency": 0.45,
        "baseline": 0.5,
    }
    assert runs.calls == []
    assert LE.warm_mathlib(lh, print, run=runs, force=True, probe=resident)["action"] == "warmed"
    evicted = Pages(0.1)
    assert LE.warm_mathlib(lh, print, run=Runs(evicted), probe=evicted)["before"] == 0.1


def test_warm_meanwhile(tmp_path: Path) -> None:
    lh = make_host(tmp_path)
    mathlib(lh, {"A.olean": 10})
    baseline(lh).parent.mkdir(parents=True, exist_ok=True)
    baseline(lh).write_text(json.dumps({"after": 0.5}))
    seq = iter([(100, 1000), (900, 1000)])  # low before the slot, warm once it is held

    def probe(path: Path) -> tuple[int, int]:
        return next(seq)

    runs = Runs(Pages(0))
    assert LE.warm_mathlib(lh, print, run=runs, probe=probe) == {
        "action": "none",
        "residency": 0.9,
        "why": "warmed meanwhile",
    }
    assert runs.calls == []


def test_warm_failures(tmp_path: Path) -> None:
    lh = make_host(tmp_path)
    mathlib(lh, {"A.olean": 10})
    assert LE.warm_mathlib(make_host(tmp_path, warm=False), print) == {"action": "off"}
    pages = Pages(0.1)
    out = LE.warm_mathlib(lh, print, run=Runs(pages, error=subprocess.TimeoutExpired(["lake"], 900)), probe=pages)
    assert out["rc"] == "TimeoutExpired" and not baseline(lh).exists()
    out = LE.warm_mathlib(lh, print, run=Runs(pages, rc=1), probe=pages)
    assert out["rc"] == 1 and not baseline(lh).exists()

    def unreadable(path: Path) -> tuple[int, int]:
        raise OSError("gone")

    assert LE.warm_mathlib(lh, print, probe=unreadable) == {"action": "none", "why": "residency unknown"}
    said: list[str] = []
    out = LE.warm_mathlib(lh, said.append, run=Runs(pages, error=RuntimeError("odd")), probe=pages)
    assert out == {"action": "failed", "why": "RuntimeError"} and said == ["Mathlib pre-warm: RuntimeError: odd"]
    blocked = make_host(tmp_path / "b")
    (blocked.work / "warm").write_text("a file where the folder goes")
    assert LE.warm_mathlib(blocked, print, probe=pages) == {"action": "none", "why": "no sample: FileExistsError"}


def test_residency(tmp_path: Path) -> None:
    f = tmp_path / "f"
    f.write_bytes(b"x" * 10000)
    r, n = LE.page_residency(f)
    assert n == 10000 and 0 <= r <= n
    (tmp_path / "empty").write_bytes(b"")
    assert LE.page_residency(tmp_path / "empty") == (0, 0)
    assert LE.residency([f, f], probe=lambda _p: (5, 10)) == 0.5
    assert LE.residency([], probe=lambda _p: (5, 10)) is None
    assert LE.residency([tmp_path / "empty"]) is None


def test_run_jailed_runs_the_jail() -> None:
    class Jail(HJ.Jail):
        def run(self, argv: list[str], timeout: float | None = None, log: Path | None = None) -> tuple[int, str]:
            return 3, f"{argv} {timeout} {log}"

    assert LE.run_jailed(Jail("img"), ["lake"], 5, None) == (3, "['lake'] 5 None")
