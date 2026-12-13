# SPDX-License-Identifier: Apache-2.0
"""A model task's workspace before its first round: everything the session starts from, built once per try.

`prepare(t)` runs, in this order:

1. The task's leftover sandbox (container, network, overlays) is dropped; the sandbox HOME is made empty and the
   session's host-only state removed (also what overlayfs leaves root-owned in it).
2. A fresh tree from the Lean environment (`Host.fresh_ws`): the definitions of the leaf's closure, its extra
   definitions and the stubs of its Formalpedia imports.
3. **The broken-import guard** (`fp_guard`): an offered import whose definitions are missing from the tree, or whose
   stub does not build, leaves the leaf (its `fp` is changed in place, so the prompt and every check use the rest) and
   the tree before anything else compiles; the drop is recorded in `formalpedia-dropped.json` so a resumed task drops
   the same imports. An import whose stub could not be written at all is dropped too.
4. **The seed**: the in-place task's assembled outline (`seed_text`; v23's arm B: the last file of the try it
   continues), else the skeleton (`theorem solution` with the
   statement, proved by `sorry`) in the first form our check verifies (`seed_skeleton`, recorded in `skeleton.json`).
   When every form that applies fails for the environment's reason, the leaf's own statement does not compile here and
   no model time can help: `EnvStop`, which the task turns into an unscored result (`env_stop_state`).
5. The base commit of the tree (fixed author and date, so the same tree gives the same commit on every runner), the
   definitions' build (`prepare.log`; a failure fails the task), the Formalpedia imports' build
   (`prepare-formalpedia.log`), the leaf as run (`leaf.json`), and the harness's base snapshot, which the session's
   checkpoints and first-edit check compare with.

The records (`skeleton.json`, `formalpedia-dropped.json`, `rounds.json`, `check.json`, `leaf.json`) and the log names
keep the research runtime's format: either runtime resumes the other's tasks. The Lean environment, the jail and the
check's own Lean runs are behind `Host` and `holes.extract.Ops`, so this module starts no Lean process itself.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from aisathome_harness import evidence as HE
from aisathome_harness import loop as HL

from prove2me_agent.runtime import lean_text
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.records import arr
from prove2me_agent.runtime.statement_index import ALLOWED_FILE

Json = dict[str, Any]
Log = Callable[[str], None]
FpWriter = Callable[[Path, Json], list[str]]  # the Formalpedia stubs into a workspace -> the modules written
GitRun = Callable[[list[str], Path, Mapping[str, str]], object]  # (argv, cwd, environment); raises on failure
SnapshotBase = Callable[[Path, Path], object]  # (tree, state): the harness's base snapshot

SKELETON = "skeleton.json"
DROPPED = "formalpedia-dropped.json"
DEFS_TIMEOUT_S = 3600
FP_TIMEOUT_S = 1800
GUARD_TIMEOUT_S = 1800
TIMED_OUT_RC = 124  # a guard build over its limit counts as failed with this exit code
# the base commit's author and date: the same tree gives the same commit on every runner
BASE_ENV = {
    "GIT_AUTHOR_NAME": "base",
    "GIT_AUTHOR_EMAIL": "base@local",
    "GIT_COMMITTER_NAME": "base",
    "GIT_COMMITTER_EMAIL": "base@local",
    "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
}
# The check's `check_error`s that come before the model's file is in the workspace (check.verdict's target step): the
# environment's fault, never the model's.
ENV_ERRORS = (
    "the target statement or its definitions do not compile here",
    "the check's target module",
    "the target's build outputs cannot be read",
)
_FILE_PREFIX = re.compile(r"^Solutions/(?:Sol|Neg)_[^:\s]+\.lean: ")
_DEF_MOD = re.compile(r"^Definitions\.Def_([A-Za-z0-9_']+)$")
# a Lean file's imports, plain or module-system (`public import X`, `meta import X`, `import all X`)
_ANY_IMPORT = re.compile(r"^[ \t]*(?:(?:public|private|meta)[ \t]+)*import[ \t]+(?:all[ \t]+)?([^\s]+)[ \t]*$", re.M)


class EnvStop(RuntimeError):
    """The leaf's own statement or its definitions do not compile in our workspace: no model time can help. The task
    ends with an unscored `check_error` (`check_error_env`) instead of a crash."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class Host(Protocol):
    """What prepare needs from the Lean environment (`lean_env.LeanHost`)."""

    def shell(
        self, cmd: str, ws: Path, *, timeout: float, log: Path | None, slot: bool = True, cpu_s: int | None = None
    ) -> L.Run:
        """`cmd` (a `lake ...` line) in workspace `ws`, jailed; raises check.lean.LeanTimeout past `timeout`."""
        ...

    def remove_state(self, d: Path) -> None:
        """A session's host-only state directory removed, root-owned leftovers too; raises if anything is left."""
        ...

    def fresh_ws(
        self,
        ws: Path,
        *,
        mirror: Path,
        closure: list[str],
        extra: dict[str, str] | None,
        fp: Json | None,
        targets: dict[str, str] | None,
        fp_writer: FpWriter,
    ) -> list[str]:
        """A fresh workspace at `ws`; returns the Formalpedia modules whose stubs were written."""
        ...


def run_git(argv: list[str], cwd: Path, env: Mapping[str, str]) -> None:
    subprocess.run(argv, cwd=cwd, env=dict(env), check=True, capture_output=True)


@dataclass(frozen=True, kw_only=True)
class Prep:
    """One task's prepare. `lf` is the leaf as run (research's leaf.json object); prepare changes its `fp` in place when
    the guard drops an import, so the caller's prompt and checks see the rest. `ops.verify` checks the skeleton;
    `fp_writer` writes the Formalpedia stubs; `drop_sandbox` removes the task's leftover container, network and
    overlays."""

    lf: Json
    raw: Path
    tree: Path
    home: Path
    state: Path
    mirror: Path
    host: Host
    ops: X.Ops
    fp_writer: FpWriter
    drop_sandbox: Callable[[], None]
    log: Log
    git: GitRun = run_git
    snapshot_base: SnapshotBase = HL.snapshot_base


def _read(path: Path) -> Json:
    """A record that may be absent ({}); a damaged one raises, as research reads it."""
    return cast(Json, json.loads(path.read_text())) if path.exists() else {}


def _write(path: Path, doc: Json) -> None:
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")


# ----------------------------------------------------------------------------- the broken-import guard


def imports_any(text: str) -> list[str]:
    """Every module `text` imports, plain or module-system, comments and strings blanked."""
    return _ANY_IMPORT.findall(H.blank(text))


def mod_path(ws: Path, mod: str) -> Path:
    return ws / (mod.replace(".", "/") + ".lean")


def missing_defs(ws: Path, mod: str) -> list[str]:
    """The `Definitions.*` modules the workspace file of `mod` imports that the workspace does not have, transitively
    through the definitions it has."""
    out: list[str] = []
    seen: set[str] = set()
    todo = [mod]
    while todo:
        m = todo.pop()
        if m in seen:
            continue
        seen.add(m)
        f = mod_path(ws, m)
        if not f.exists():
            if m != mod:
                out.append(m)
            continue
        todo += [x for x in imports_any(f.read_text(errors="replace")) if _DEF_MOD.match(x)]
    return sorted(out)


def needed_defs(ws: Path, mods: list[str]) -> set[str]:
    """The definition slugs the workspace files of `mods` reach through their imports."""
    out: set[str] = set()
    todo = list(mods)
    while todo:
        m = todo.pop()
        f = mod_path(ws, m)
        if not f.exists():
            continue
        for x in imports_any(f.read_text(errors="replace")):
            d = _DEF_MOD.match(x)
            if d and d.group(1) not in out:
                out.add(d.group(1))
                todo.append(x)
    return out


def drop_fp(
    given: Mapping[str, Any], modules: set[str], defs: set[str], why: Mapping[str, str | None] | None = None
) -> Json:
    """`fp` without the imports of `modules` and the extra definitions `defs`: the prompt section's import lines go,
    a similar proof's import is said not importable, and `dropped_imports` records each with its reason."""
    why = why or {}
    fp: Json = dict(given)
    imports: list[Json] = arr(fp, "imports")
    gone = [i for i in imports if i["module"] in modules]
    if not gone and not defs:
        return fp
    out: Json = {
        **fp,
        "imports": [i for i in imports if i["module"] not in modules],
        "defs": [d for d in arr(fp, "defs") if d["slug"] not in defs],
    }
    if out.get("candidates"):
        names = {i["name"] for i in gone}
        out["candidates"] = [c for c in out["candidates"] if c not in names]
    p = str(fp.get("prompt") or "")
    for i in gone:
        p = p.replace(f"- `{i['name']}`: `import {i['module']}`\n", "")
        p = p.replace(f"(`import {i['module']}`)", "(not importable here: for its method only)")
    if not out["imports"]:
        p = ""  # the section's head says "you may import exactly these modules"
    out["prompt"] = p
    out["dropped_imports"] = arr(fp, "dropped_imports") + [
        {"name": i["name"], "module": i["module"], "why": why.get(i["module"]) or "it does not build here"}
        for i in gone
    ]
    if defs:
        out["dropped_defs"] = sorted(set(arr(fp, "dropped_defs")) | defs)
    return out


Build = Callable[[list[str], str], int]  # (modules, log name) -> Lake's exit code


def guard_build(host: Host, ws: Path, raw: Path, timeout: float = GUARD_TIMEOUT_S) -> Build:
    """The guard's Lake build; a build over `timeout` counts as failed (TIMED_OUT_RC), so one slow stub sends the
    guard to its one-by-one builds instead of failing prepare."""

    def build(mods: list[str], name: str) -> int:
        try:
            rc = host.shell("lake build " + " ".join(mods), ws, timeout=timeout, log=raw / name).rc
        except L.LeanTimeout:
            return TIMED_OUT_RC
        return TIMED_OUT_RC if rc is None else rc

    return build


def fp_guard(lf: Json, ws: Path, raw: Path, build: Build, written: list[str], log: Log) -> list[str]:
    """After the workspace is written and before the skeleton is verified: each written Formalpedia stub (`written`)
    whose `Definitions.*` imports are missing from the workspace is dropped; the others are built together, and when
    that fails each alone, and the ones that fail are dropped; an offered import whose stub was not written is dropped
    too. A dropped import leaves the leaf's `fp` (in place), its stub and its Theorems/P2M_ALLOWED line leave the
    workspace, and so do the extra definitions no remaining import needs. The drop is written to
    formalpedia-dropped.json. Returns the modules that remain."""
    fp: Json = lf.get("fp") or {}
    imports: list[Json] = arr(fp, "imports")
    if not imports:
        return list(written)
    why: dict[str, str] = {}
    for m in written:
        miss = missing_defs(ws, m)
        if miss:
            why[m] = "its definitions are missing here: " + ", ".join(f"`{x}`" for x in miss[:4])
    rest = [m for m in written if m not in why]
    if rest and build(rest, "prepare-formalpedia-guard.log") != 0:
        for k, m in enumerate(rest):
            if build([m], f"prepare-formalpedia-guard-{k + 1}.log") != 0:
                why[m] = "its statement does not build here"
    for i in imports:
        if i["module"] not in written and i["module"] not in why:
            why[i["module"]] = "its statement file could not be written"
    if not why:
        return list(written)
    keep = [m for m in written if m not in why]
    need = needed_defs(ws, keep) | set(arr(lf, "closure"))
    extra = {d["slug"] for d in arr(fp, "defs")}
    gone_defs = {s for s in extra if s not in need}
    for m in why:
        f = mod_path(ws, m)
        if f.exists():
            f.unlink()
    for s in gone_defs:
        f = ws / "Definitions" / f"Def_{s}.lean"
        if f.exists():
            f.unlink()
    names: dict[str, str] = {i["module"]: i["name"] for i in imports}
    (ws / "Theorems").mkdir(parents=True, exist_ok=True)
    (ws / "Theorems" / ALLOWED_FILE).write_text("".join(f"{m} {names[m]}\n" for m in keep if m in names))
    lf["fp"] = drop_fp(fp, set(why), gone_defs, why)
    rec: Json = {
        "dropped": [{"module": m, "name": names.get(m), "why": w} for m, w in why.items()],
        "defs": sorted(gone_defs),
        "kept": keep,
    }
    raw.mkdir(parents=True, exist_ok=True)
    _write(raw / DROPPED, rec)
    for d in rec["dropped"]:
        log(f"[{lf.get('id')}] Formalpedia import {d['name'] or d['module']} dropped before the model: {d['why']}")
    return keep


# ----------------------------------------------------------------------------- the environment's check_error


def env_check_error(rec: Json | None) -> bool:
    """A check_error before the model's file was built (a disproof's verdict carries its file's name first, which is
    taken off)."""
    r = rec or {}
    return r.get("outcome") == "check_error" and _FILE_PREFIX.sub("", str(r.get("detail") or "")).startswith(ENV_ERRORS)


def env_stop(tried: list[Json]) -> bool:
    """seed_skeleton's tries (skeleton.json `tried`): every form that applied ended `check_error` from the environment,
    so the leaf's own statement does not compile in our workspace."""
    ran = [t for t in tried if t.get("outcome") != "not applicable"]
    return bool(ran) and all(env_check_error(t) for t in ran)


def env_stop_state(raw: Path, detail: str, log: Log | None = None) -> Json:
    """A task whose prepare raised EnvStop ends as a normal result: our check's verdict `check_error` with the reason
    (check.json), one round of 0 steps, final unscored `check_error_env` (rounds.json, the harness's evidence format),
    so the holes' step, the evidence sync and the result follow as for any task. Returns the state."""
    raw.mkdir(parents=True, exist_ok=True)
    d = detail if detail.startswith("the target statement") else ENV_ERRORS[0] + ": " + detail
    _write(
        raw / "check.json", {"outcome": "check_error", "detail": d[:800], "proved": False, "stopped_before_model": True}
    )
    st: Json = {
        "rounds": [
            {
                "round": 1,
                "outcome": "check_error",
                "detail": d[:800],
                "unscored": "check_error_env",
                "steps": 0,
                "model_min": 0.0,
                "awake_min": 0.0,
                "stopped_before_model": True,
            }
        ],
        "final": {
            "outcome": "check_error",
            "proved": False,
            "scored": False,
            "unscored": "check_error_env",
            "rounds": 1,
            "proved_in_round": None,
            "stopped_before_model": True,
        },
    }
    HE.save_rounds(raw, st)
    if log is not None:
        log(f"[{raw.name}] stopped before the model: {d[:200]}")
    return st


# ----------------------------------------------------------------------------- the skeleton


def seed_skeleton(lf: Json, raw: Path, verify: X.Verify, log: Log) -> str | None:
    """The skeleton to seed, verified by our check without the scan: it must compile and fail only on `sorryAx` (so
    `solution` has the target's type). The first form that verifies wins; the tries are kept in skeleton.json, and a
    seeded skeleton whose text is unchanged is reused without a check. None: no form verified (the model writes the
    file itself)."""
    f = raw / SKELETON
    old = _read(f)
    tried: list[Json] = []
    for form in lean_text.SKELETON_FORMS:
        text = lean_text.skeleton(str(lf["preamble"]), str(lf["formal_statement"]), form)
        if text is None:
            tried.append({"form": form, "outcome": "not applicable"})
            continue
        sha = hashlib.sha256(text.encode()).hexdigest()
        if old.get("seeded") and old.get("sha256") == sha:
            return text
        r = verify(lf, text, raw / "skeleton" / form)
        ok = V.compiles_with_sorry(r)
        tried.append({"form": form, "outcome": r["outcome"], "detail": r.get("detail"), "ok": ok})
        if ok:
            f.write_text(json.dumps({"seeded": True, "form": form, "sha256": sha, "tried": tried}, indent=1) + "\n")
            log(f"[{lf['id']}] skeleton verified (form {form})")
            return text
    f.write_text(json.dumps({"seeded": False, "tried": tried}, indent=1) + "\n")
    log(f"[{lf['id']}] no skeleton: none verified ({tried})")
    return None


# ----------------------------------------------------------------------------- prepare


def base_commit(tree: Path, git: GitRun) -> None:
    """The prepared tree's base commit, with BASE_ENV's author and date."""
    env = {**os.environ, **BASE_ENV}
    for argv in (["git", "init", "-q"], ["git", "add", "-A"], ["git", "commit", "-qm", "base"]):
        git(argv, tree, env)


def prepare(t: Prep) -> None:
    """A fresh workspace for the leaf, its definitions built, an empty sandbox HOME and fresh state, the seed in the
    solution file as part of the base commit, and the base snapshot (see the module's docstring). Raises EnvStop when
    the leaf's statement does not compile here, RuntimeError when its definitions do not build."""
    lf, raw, tree = t.lf, t.raw, t.tree
    t.drop_sandbox()
    if t.home.exists():
        shutil.rmtree(t.home)
    t.host.remove_state(t.state)
    t.home.mkdir(parents=True)
    raw.mkdir(parents=True, exist_ok=True)
    closure = [str(s) for s in lf["closure"]]
    fp_done = t.host.fresh_ws(
        tree,
        mirror=t.mirror,
        closure=closure,
        extra=lf.get("extra_defs"),
        fp=lf.get("fp"),
        targets=None,
        fp_writer=t.fp_writer,
    )
    fp_done = fp_guard(lf, tree, raw, guard_build(t.host, tree, raw), fp_done, t.log)
    sol = tree / "Solutions" / f"Sol_{lf['slug']}.lean"
    if lf.get("seed_text"):  # the in-place task: the dry-assembled outline; v23 arm B: the try it continues
        sol.write_text(str(lf["seed_text"]))
    else:
        sk = seed_skeleton(lf, raw, t.ops.verify, t.log)
        if sk:
            sol.write_text(sk)
        else:
            tried: list[Json] = arr(_read(raw / SKELETON), "tried")
            if env_stop(tried):  # the leaf's own statement does not compile here: no model time can help
                why = next((str(x["detail"]) for x in tried if x.get("detail")), "")
                raise EnvStop(why or ENV_ERRORS[0])
    base_commit(tree, t.git)
    # the definitions' oleans before the model starts (not counted in its time); the sandbox sees them through the
    # build overlay, its own writes stay in the overlay
    if closure:
        t0 = time.time()
        defs = " ".join(f"Definitions.Def_{s}" for s in closure)
        rc = t.host.shell("lake build " + defs, tree, timeout=DEFS_TIMEOUT_S, log=raw / "prepare.log").rc
        if rc != 0:
            raise RuntimeError(f"[{lf['id']}] the platform's definitions do not build here; see prepare.log")
        t.log(f"[{lf['id']}] definitions built in {time.time() - t0:.0f} s")
    if fp_done:  # the index's imports: built now, so the model's first check does not pay for them
        rc = t.host.shell(
            "lake build " + " ".join(fp_done), tree, timeout=FP_TIMEOUT_S, log=raw / "prepare-formalpedia.log"
        ).rc
        t.log(
            f"[{lf['id']}] {len(fp_done)} Formalpedia imports built"
            + ("" if rc == 0 else f" with errors (rc {rc}; see prepare-formalpedia.log)")
        )
    _write(raw / "leaf.json", lf)
    t.snapshot_base(tree, t.state)
    t.log(f"[{lf['id']}] prepared: {tree}")
