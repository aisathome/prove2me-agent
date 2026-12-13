# SPDX-License-Identifier: Apache-2.0
"""A task's prepare (runtime/prepare.py) with a fake Lean environment: the order of its steps, the broken-import guard,
the skeleton's seed, the environment's stop, and the records it writes in the research runtime's format."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness import evidence as HE

from prove2me_agent.runtime import lean_text
from prove2me_agent.runtime import prepare as P
from prove2me_agent.runtime import statement_index as SI
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.holes import extract as X

Json = dict[str, Any]
STATEMENT = "theorem foo (n : Nat) : n = n := by\n  sorry\n"
ENV = "the target statement or its definitions do not compile here: unknown identifier"


def leaf(**kw: Any) -> Json:
    lf: Json = {
        "id": "p2m-0a1b2c",
        "slug": "foo",
        "theorem_name": "foo",
        "preamble": "import Mathlib\n",
        "formal_statement": STATEMENT,
        "closure": ["A"],
    }
    lf.update(kw)
    return lf


def stub(mod: str, *imports: str) -> str:
    return "".join(f"import {i}\n" for i in imports) + f"-- {mod}\ntheorem t : True := trivial\n"


class FakeHost:
    """The Lean environment: a tree with Solutions/ and the closure's definitions, the stubs `stubs` names (module ->
    its text) written when `fp` offers them; each `lake build` answered from `rcs` (command -> rc, an exception to
    raise, or 0)."""

    def __init__(self, stubs: Mapping[str, str] | None = None, rcs: Mapping[str, int | Exception | None] | None = None):
        self.stubs = dict(stubs or {})
        self.rcs = dict(rcs or {})
        self.calls: list[tuple[str, Any]] = []

    def shell(
        self, cmd: str, ws: Path, *, timeout: float, log: Path | None, slot: bool = True, cpu_s: int | None = None
    ) -> L.Run:
        self.calls.append(("shell", (cmd, timeout, log.name if log else None)))
        rc = self.rcs.get(cmd, 0)
        if isinstance(rc, Exception):
            raise rc
        return L.Run(rc, "")

    def remove_state(self, d: Path) -> None:
        self.calls.append(("remove_state", d))
        shutil.rmtree(d, ignore_errors=True)

    def fresh_ws(
        self,
        ws: Path,
        *,
        mirror: Path,
        closure: list[str],
        extra: dict[str, str] | None,
        fp: Json | None,
        targets: dict[str, str] | None,
        fp_writer: P.FpWriter,
    ) -> list[str]:
        self.calls.append(("fresh_ws", (closure, extra, targets)))
        shutil.rmtree(ws, ignore_errors=True)
        (ws / "Solutions").mkdir(parents=True)
        (ws / "Definitions").mkdir()
        for s in closure:
            (ws / "Definitions" / f"Def_{s}.lean").write_text(f"def {s} := 1\n")
        for s, text in (extra or {}).items():
            (ws / "Definitions" / f"Def_{s}.lean").write_text(text)
        return fp_writer(ws, fp) if fp else []

    def writer(self, ws: Path, fp: Json) -> list[str]:
        out: list[str] = []
        imports: list[Json] = fp.get("imports") or []
        for i in imports:
            m = str(i["module"])
            if m in self.stubs:
                P.mod_path(ws, m).parent.mkdir(parents=True, exist_ok=True)
                P.mod_path(ws, m).write_text(self.stubs[m])
                out.append(m)
        return out

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]

    def builds(self) -> list[tuple[str, float, str | None]]:
        return [c[1] for c in self.calls if c[0] == "shell"]


class Verify:
    def __init__(self, *answers: Json) -> None:
        self.answers = list(answers)
        self.texts: list[str] = []

    def __call__(self, lf: Json, text: str, out: Path) -> Json:
        self.texts.append(text)
        return self.answers.pop(0)


def ops(verify: Verify) -> X.Ops:
    def no(*a: Any, **k: Any) -> Any:
        raise AssertionError("prepare verifies only")

    return X.Ops(build=no, verify=verify, check=no, skeleton=no, try_build=no)


SORRY_ONLY: Json = {"ok": True, "outcome": "axioms", "detail": "[sorryAx]"}


class World:
    def __init__(self, tmp: Path, lf: Json, host: FakeHost, verify: Verify) -> None:
        self.tmp, self.lf, self.host, self.verify = tmp, lf, host, verify
        self.events: list[str] = []
        self.logs: list[str] = []
        self.gits: list[tuple[list[str], Mapping[str, str]]] = []
        self.snaps: list[tuple[Path, Path]] = []

    def git(self, argv: list[str], cwd: Path, env: Mapping[str, str]) -> None:
        self.events.append("git")
        self.gits.append((argv, env))

    def snap(self, tree: Path, state: Path) -> None:
        self.events.append("snapshot")
        self.snaps.append((tree, state))

    def prep(self) -> P.Prep:
        return P.Prep(
            lf=self.lf,
            raw=self.tmp / "raw",
            tree=self.tmp / "tree",
            home=self.tmp / "home",
            state=self.tmp / "state",
            mirror=self.tmp / "mirror",
            host=self.host,
            ops=ops(self.verify),
            fp_writer=self.host.writer,
            drop_sandbox=lambda: self.events.append("drop"),
            log=self.logs.append,
            git=self.git,
            snapshot_base=self.snap,
        )

    @property
    def raw(self) -> Path:
        return self.tmp / "raw"

    @property
    def sol(self) -> Path:
        return self.tmp / "tree" / "Solutions" / "Sol_foo.lean"


def test_prepare_seeds_the_verified_skeleton_and_ends_with_the_base_snapshot(tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "old").write_text("x")
    (tmp_path / "state").mkdir()
    w = World(tmp_path, leaf(), FakeHost(), Verify(SORRY_ONLY))
    P.prepare(w.prep())
    assert w.events == ["drop", "git", "git", "git", "snapshot"]
    assert w.host.names() == ["remove_state", "fresh_ws", "shell"]
    assert list((tmp_path / "home").iterdir()) == [] and not (tmp_path / "state").exists()
    want = lean_text.skeleton("import Mathlib\n", STATEMENT, "open")
    assert w.sol.read_text() == want == w.verify.texts[0]
    sk = json.loads((w.raw / "skeleton.json").read_text())
    assert (
        sk["seeded"]
        and sk["form"] == "open"
        and sk["tried"] == [{"form": "open", "outcome": "axioms", "detail": "[sorryAx]", "ok": True}]
    )
    assert [g[0] for g in w.gits] == [["git", "init", "-q"], ["git", "add", "-A"], ["git", "commit", "-qm", "base"]]
    assert all(g[1]["GIT_AUTHOR_DATE"] == "2000-01-01T00:00:00Z" for g in w.gits)
    assert w.host.builds() == [("lake build Definitions.Def_A", P.DEFS_TIMEOUT_S, "prepare.log")]
    assert json.loads((w.raw / "leaf.json").read_text()) == w.lf
    assert w.snaps == [(tmp_path / "tree", tmp_path / "state")]
    assert any("definitions built" in m for m in w.logs) and w.logs[-1].endswith(f"prepared: {tmp_path / 'tree'}")


def test_a_seeded_skeleton_with_the_same_text_is_reused_without_a_check(tmp_path: Path) -> None:
    w = World(tmp_path, leaf(closure=[]), FakeHost(), Verify(SORRY_ONLY))
    P.prepare(w.prep())
    before = (w.raw / "skeleton.json").read_text()
    w2 = World(tmp_path, leaf(closure=[]), FakeHost(), Verify())
    P.prepare(w2.prep())
    assert w2.verify.texts == [] and (w.raw / "skeleton.json").read_text() == before
    assert w2.sol.exists() and w2.host.builds() == []  # no closure: no definitions build


def test_the_in_place_task_starts_from_its_seed(tmp_path: Path) -> None:
    w = World(tmp_path, leaf(seed_text="-- the outline\n"), FakeHost(), Verify())
    P.prepare(w.prep())
    assert w.sol.read_text() == "-- the outline\n" and not (w.raw / "skeleton.json").exists()


def test_the_second_form_wins_when_the_first_does_not_verify(tmp_path: Path) -> None:
    w = World(tmp_path, leaf(), FakeHost(), Verify({"outcome": "failed", "detail": "1 error"}, SORRY_ONLY))
    P.prepare(w.prep())
    sk = json.loads((w.raw / "skeleton.json").read_text())
    assert sk["form"] == "root" and [t["ok"] for t in sk["tried"]] == [False, True]
    assert w.sol.read_text() == lean_text.skeleton("import Mathlib\n", STATEMENT, "root")


def test_no_skeleton_for_the_models_reason_leaves_the_file_to_the_model(tmp_path: Path) -> None:
    w = World(tmp_path, leaf(), FakeHost(), Verify({"outcome": "failed", "detail": "e"}, {"outcome": "check_error"}))
    P.prepare(w.prep())
    sk = json.loads((w.raw / "skeleton.json").read_text())
    assert sk == {
        "seeded": False,
        "tried": [
            {"form": "open", "outcome": "failed", "detail": "e", "ok": False},
            {"form": "root", "outcome": "check_error", "detail": None, "ok": False},
        ],
    }
    assert not w.sol.exists() and w.snaps


def test_a_skeleton_form_that_does_not_apply_is_recorded(tmp_path: Path) -> None:
    # a dotted name: "root" does not apply
    lf = leaf(formal_statement="theorem A.foo (n : Nat) : n = n := by\n  sorry\n")
    w = World(tmp_path, lf, FakeHost(), Verify({"outcome": "check_error", "detail": ENV}))
    with pytest.raises(P.EnvStop) as e:
        P.prepare(w.prep())
    assert e.value.detail == ENV
    tried = json.loads((w.raw / "skeleton.json").read_text())["tried"]
    assert tried[1] == {"form": "root", "outcome": "not applicable"}
    assert w.events == ["drop"]  # no base commit, no snapshot


def test_env_stop_without_a_detail_says_the_environments_reason(tmp_path: Path) -> None:
    env = {"outcome": "check_error", "detail": "Solutions/Sol_foo.lean: the check's target module X is missing"}
    w = World(tmp_path, leaf(), FakeHost(), Verify(env, env))
    with pytest.raises(P.EnvStop) as e:
        P.prepare(w.prep())
    assert e.value.detail == env["detail"]
    assert not P.env_stop([]) and not P.env_stop([{"form": "open", "outcome": "not applicable"}])
    assert not P.env_stop([{"outcome": "check_error", "detail": ""}])  # an empty detail is not the environment's


def test_definitions_that_do_not_build_fail_prepare(tmp_path: Path) -> None:
    w = World(tmp_path, leaf(), FakeHost(rcs={"lake build Definitions.Def_A": 1}), Verify(SORRY_ONLY))
    with pytest.raises(RuntimeError, match=r"definitions do not build here; see prepare\.log"):
        P.prepare(w.prep())
    assert not w.snaps


def fp_of(*mods: str, defs: tuple[str, ...] = ()) -> Json:
    imports = [{"module": m, "name": f"T{k}"} for k, m in enumerate(mods)]
    prompt = "Head\n" + "".join(f"- `T{k}`: `import {m}`\n" for k, m in enumerate(mods))
    return {
        "imports": imports,
        "defs": [{"slug": d} for d in defs],
        "prompt": prompt,
        "candidates": [f"T{k}" for k in range(len(mods))],
    }


def test_an_import_whose_stub_does_not_build_is_dropped_before_the_skeleton(tmp_path: Path) -> None:
    mod = "Theorems.Formalpedia.T0"
    host = FakeHost(stubs={mod: stub(mod, "Definitions.Def_A")}, rcs={f"lake build {mod}": 2})
    w = World(tmp_path, leaf(fp=fp_of(mod)), host, Verify(SORRY_ONLY))
    P.prepare(w.prep())
    assert [b[2] for b in host.builds()] == [
        "prepare-formalpedia-guard.log",
        "prepare-formalpedia-guard-1.log",
        "prepare.log",
    ]
    assert w.lf["fp"]["imports"] == [] and json.loads((w.raw / "leaf.json").read_text())["fp"]["imports"] == []
    assert (w.raw / P.DROPPED).exists() and not P.mod_path(tmp_path / "tree", mod).exists()


def test_a_kept_import_is_built_after_the_definitions_and_its_errors_logged(tmp_path: Path) -> None:
    mod = "Theorems.Formalpedia.T0"
    host = FakeHost(stubs={mod: stub(mod, "Definitions.Def_A")})
    w = World(tmp_path, leaf(fp=fp_of(mod)), host, Verify(SORRY_ONLY))
    P.prepare(w.prep())
    assert host.builds()[1:] == [
        ("lake build Definitions.Def_A", P.DEFS_TIMEOUT_S, "prepare.log"),
        (f"lake build {mod}", P.FP_TIMEOUT_S, "prepare-formalpedia.log"),
    ]
    assert f"[{w.lf['id']}] 1 Formalpedia imports built" in w.logs
    assert not (w.raw / P.DROPPED).exists()
    # the imports' build fails: logged, not raised (the guard built the same module alone, so this is rare)
    host2 = FakeHost(stubs={mod: stub(mod, "Definitions.Def_A")})
    w2 = World(tmp_path / "b", leaf(fp=fp_of(mod)), host2, Verify(SORRY_ONLY))
    real = host2.shell

    def shell(
        cmd: str, ws: Path, *, timeout: float, log: Path | None, slot: bool = True, cpu_s: int | None = None
    ) -> L.Run:
        r = real(cmd, ws, timeout=timeout, log=log)
        return L.Run(3, "") if log is not None and log.name == "prepare-formalpedia.log" else r

    host2.shell = shell
    P.prepare(w2.prep())
    assert any("with errors (rc 3; see prepare-formalpedia.log)" in m for m in w2.logs) and w2.snaps


def test_the_guard_drops_missing_definitions_failed_builds_and_unwritten_stubs(tmp_path: Path) -> None:
    ws, raw = tmp_path / "ws", tmp_path / "raw"
    ok, broken, nodefs, slow = (f"Theorems.Formalpedia.{x}" for x in ("Ok", "Broken", "NoDefs", "Slow"))
    unwritten = "Theorems.Formalpedia.Unwritten"
    (ws / "Definitions").mkdir(parents=True)
    for s in ("A", "B", "C", "D"):
        (ws / "Definitions" / f"Def_{s}.lean").write_text("")
    (ws / "Definitions" / "Def_B.lean").write_text("public import Definitions.Def_C\n")
    for m, imps in ((ok, ("Definitions.Def_B",)), (broken, ("Definitions.Def_D",)), (slow, ())):
        P.mod_path(ws, m).parent.mkdir(parents=True, exist_ok=True)
        P.mod_path(ws, m).write_text(stub(m, *imps))
    P.mod_path(ws, nodefs).write_text(stub(nodefs, "Definitions.Def_Gone", "Mathlib"))
    fp = fp_of(ok, broken, nodefs, slow, unwritten, defs=("B", "C", "D"))
    lf = leaf(fp=fp, closure=["A"])
    built: list[tuple[list[str], str]] = []

    def build(mods: list[str], name: str) -> int:
        built.append((mods, name))
        return 0 if mods == [ok] else 1

    logs: list[str] = []
    keep = P.fp_guard(lf, ws, raw, build, [ok, broken, nodefs, slow], logs.append)
    assert keep == [ok]
    assert built == [
        ([ok, broken, slow], "prepare-formalpedia-guard.log"),
        ([ok], "prepare-formalpedia-guard-1.log"),
        ([broken], "prepare-formalpedia-guard-2.log"),
        ([slow], "prepare-formalpedia-guard-3.log"),
    ]
    rec = json.loads((raw / P.DROPPED).read_text())
    assert rec["kept"] == [ok] and rec["defs"] == ["D"]
    why = {d["module"]: d["why"] for d in rec["dropped"]}
    assert why == {
        nodefs: "its definitions are missing here: `Definitions.Def_Gone`",
        broken: "its statement does not build here",
        slow: "its statement does not build here",
        unwritten: "its statement file could not be written",
    }
    assert {d["name"] for d in rec["dropped"]} == {"T1", "T2", "T3", "T4"}
    assert not P.mod_path(ws, broken).exists() and P.mod_path(ws, ok).exists()
    assert not (ws / "Definitions" / "Def_D.lean").exists() and (ws / "Definitions" / "Def_C.lean").exists()
    assert (ws / "Theorems" / SI.ALLOWED_FILE).read_text() == f"{ok} T0\n"
    new = lf["fp"]
    assert [i["module"] for i in new["imports"]] == [ok] and new["candidates"] == ["T0"]
    assert new["prompt"] == f"Head\n- `T0`: `import {ok}`\n" and new["dropped_defs"] == ["D"]
    assert [d["slug"] for d in new["defs"]] == ["B", "C"]
    assert len(logs) == 4 and "dropped before the model" in logs[0]
    # the drop is recorded in research's format (indent 1, a newline at the end)
    assert (raw / P.DROPPED).read_text().endswith("\n}\n")


def test_the_guard_keeps_everything_that_builds(tmp_path: Path) -> None:
    lf = leaf(fp=fp_of("M"))
    assert P.fp_guard(leaf(), tmp_path, tmp_path, lambda m, n: 1, ["X"], print) == ["X"]  # no imports offered
    assert P.fp_guard(lf, tmp_path, tmp_path, lambda m, n: 0, ["M"], print) == ["M"]
    assert not (tmp_path / P.DROPPED).exists()
    # with no stub written, every offered import goes
    assert P.fp_guard(lf, tmp_path, tmp_path / "raw", lambda m, n: 0, [], print) == []
    assert lf["fp"]["imports"] == [] and lf["fp"]["prompt"] == ""


def test_the_guards_build_counts_a_timeout_as_a_failure(tmp_path: Path) -> None:
    host = FakeHost(rcs={"lake build A B": L.LeanTimeout("lake build A B", 1800), "lake build C": None})
    b = P.guard_build(host, tmp_path, tmp_path)
    assert b(["A", "B"], "g.log") == P.TIMED_OUT_RC == b(["C"], "g.log")
    assert b(["D"], "g.log") == 0
    assert host.builds()[0] == ("lake build A B", P.GUARD_TIMEOUT_S, "g.log")


def test_drop_fp_rewrites_the_prompt_and_records_the_drop() -> None:
    fp = fp_of("M0", "M1")
    fp["prompt"] += "A similar proof (`import M1`) uses it.\n"
    fp["dropped_imports"] = [{"name": "Old", "module": "Old", "why": "x"}]
    out = P.drop_fp(fp, {"M1"}, set())
    assert (
        out["prompt"]
        == "Head\n- `T0`: `import M0`\nA similar proof (not importable here: for its method only) uses it.\n"
    )
    assert out["dropped_imports"][-1] == {"name": "T1", "module": "M1", "why": "it does not build here"}
    assert "dropped_defs" not in out and len(out["dropped_imports"]) == 2
    assert P.drop_fp(fp, set(), set()) == fp
    assert P.drop_fp({"imports": []}, set(), {"Z"})["dropped_defs"] == ["Z"]


def test_imports_and_definitions_are_followed_through_the_workspace(tmp_path: Path) -> None:
    text = "module\n-- import Fake\npublic import Definitions.Def_A\nmeta import B\nimport all C\nprivate import D\n"
    assert P.imports_any(text) == ["Definitions.Def_A", "B", "C", "D"]
    (tmp_path / "Definitions").mkdir()
    (tmp_path / "Definitions" / "Def_A.lean").write_text("import Definitions.Def_B\nimport Definitions.Def_A\n")
    (tmp_path / "M.lean").write_text(text)
    assert P.missing_defs(tmp_path, "M") == ["Definitions.Def_B"]
    assert P.missing_defs(tmp_path, "Absent") == []
    assert P.needed_defs(tmp_path, ["M", "Absent"]) == {"A", "B"}


def test_env_check_error_reads_the_environments_check_errors() -> None:
    assert P.env_check_error({"outcome": "check_error", "detail": ENV})
    assert P.env_check_error({"outcome": "check_error", "detail": "Solutions/Neg_x.lean: " + ENV})
    assert not P.env_check_error({"outcome": "check_error", "detail": "lake crashed"})
    assert not P.env_check_error({"outcome": "refused", "detail": ENV})
    assert not P.env_check_error(None)


def test_env_stop_state_writes_research_records(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    logs: list[str] = []
    st = P.env_stop_state(raw, "unknown identifier", logs.append)
    ck = json.loads((raw / "check.json").read_text())
    assert ck == {"outcome": "check_error", "detail": ENV, "proved": False, "stopped_before_model": True}
    assert HE.load_rounds(raw) == st and st["final"]["unscored"] == "check_error_env"
    assert st["rounds"][0]["detail"] == ENV and st["rounds"][0]["steps"] == 0
    assert (raw / "rounds.json").read_text() == json.dumps(st, ensure_ascii=False, indent=1) + "\n"
    assert logs == [f"[raw] stopped before the model: {ENV}"]
    assert P.env_stop_state(raw, ENV)["final"]["outcome"] == "check_error"  # the reason is not said twice
    assert json.loads((raw / "check.json").read_text())["detail"] == ENV


def test_the_base_commit_is_the_same_on_every_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)  # no signing or hooks from the host's settings
    if shutil.which("git") is None:
        pytest.skip("no git")
    heads: list[str] = []
    for d in ("a", "b"):
        tree = tmp_path / d
        tree.mkdir()
        (tree / "f.lean").write_text("x\n")
        P.base_commit(tree, P.run_git)
        out = subprocess.run(
            ["git", "log", "-1", "--format=%H %an <%ae> %aI %cn"], cwd=tree, capture_output=True, text=True, check=True
        )
        heads.append(out.stdout.strip())
    assert heads[0] == heads[1] and heads[0].endswith(" base <base@local> 2000-01-01T00:00:00+00:00 base")
