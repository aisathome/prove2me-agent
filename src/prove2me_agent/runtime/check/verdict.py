# SPDX-License-Identifier: Apache-2.0
"""Our verdict on a model's Lean file: the scan, the jailed compile, the kernel replay against the target.

`check` judges a leaf's solution file (`Solutions/Sol_<slug>.lean`) and, unless that proves the statement, its
disproof file (`Solutions/Neg_<slug>.lean`, `theorem solution_neg : ¬ (statement)`). Each file (`judge`) is:

1. refused before anything compiles when the scan finds a reason (the full scan, or with `do_scan` off the
   allow-list only), or when it declares no `solution` (`solution_neg`);
2. the target: the preamble and the statement under a fixed name (`target_module`), compiled with the definitions
   before the model's file is in the workspace, and those outputs kept aside;
3. the model's file compiled (a failure is `compile_error`, a run over the limit `timeout`);
4. the verdict: a kernel replay of the compiled file against the target as compiled in step 2, which never loads the
   model's module (`proved`, or why not: `type_mismatch`, `axioms`, `not_theorem`, `no_solution`, `refused`, or
   `check_error` when our own check could not run).

A disproof as it is posted to prove2me (`theorem solution : ¬ (statement)`, the submit task's renamed copy of the
model's `solution_neg`) is judged the same way against the negated target (`check_posted_disproof`), with no platform
theorem allowed. A file refused for `sorry` alone also gets the goal at each hole (`hole_goals`), for the fix
message. A round whose own file did not end its task is proved by a scratch file of the tree that passes the full check
(`scratch_rescue`).

The verdict is the record `check.json` holds (a JSON object: `outcome`, `proved`, `detail`, ...), written to the
round's folder with the files it was judged from (`solution.lean`, `check.log`, `check_file.lean`, and the same with
`_neg` for a disproof). These are the research runtime's records and files, unchanged. RULES.md (part "Runtime", "The
check") says why each step is there.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from prove2me_agent.runtime import lean_text, safefs
from prove2me_agent.runtime import records as R
from prove2me_agent.runtime.check import scan as S
from prove2me_agent.runtime.check.lean import (
    ALLOWED_AXIOMS,
    VERIFIED,
    Kind,
    Lean,
    LeanTimeout,
    cpu_exceeded,
    errors_from,
    lean_errors,
    new_mark,
    parse_check,
    read_log,
    trusted_modules,
    unwrap_ok,
)
from prove2me_agent.runtime.holes import text as H

Json = dict[str, Any]
Role = Literal[
    "skeleton", "hole", "rest"
]  # the research runtime's task roles: an outline, one step, the in-place steps

NEG_TARGET = "p2m_check_target_neg"
NEG_FILES = ("solution_neg.lean", "check_neg.log", "check_file_neg.lean")
FILE_LIMIT = 8 * 2**20  # bytes of a model's file read


class CheckError(ValueError):
    """A leaf the check cannot judge (no theorem in its statement)."""


# ----------------------------------------------------------------------------- the leaf and the checker


@dataclass(frozen=True, kw_only=True)
class Leaf:
    """The leaf as one task runs it (its `leaf.json`), with the fields the check reads; `json` keeps the whole record
    (a hole leaf goes into the outline's manifest as it is)."""

    id: str
    slug: str
    theorem_name: str
    preamble: str
    formal_statement: str
    closure: tuple[str, ...]
    extra_defs: dict[str, str] | None
    fp: Json | None  # the Formalpedia imports the task may use (the statement index's answer)
    role: Role | None
    blocks: tuple[str, ...]  # an in-place task: the lemma blocks it must leave as they are
    seed_text: str | None  # an in-place task: the file it starts from
    json: Json = field(repr=False)

    @staticmethod
    def from_json(d: Json) -> Leaf:
        role = d.get("v5_role")
        if role == "asm":  # an assembly's leaf: the plain check of the whole proof, as for a leaf outside the holes
            role = None
        if role not in (None, "skeleton", "hole", "rest"):
            raise CheckError(f"leaf {d.get('id')}: no check for role {role!r}")
        return Leaf(
            id=str(d["id"]),
            slug=str(d["slug"]),
            theorem_name=str(d["theorem_name"]),
            preamble=str(d.get("preamble") or ""),
            formal_statement=str(d.get("formal_statement") or ""),
            closure=tuple(str(x) for x in R.arr(d, "closure")),
            extra_defs={str(k): str(v) for k, v in d["extra_defs"].items()} if d.get("extra_defs") else None,
            fp=d.get("fp") or None,
            role=role,
            blocks=tuple(str(x) for x in R.arr(d, "v5_blocks")),
            seed_text=d.get("seed_text") or None,
            json=d,
        )

    def with_fp(self, fp: Json | None) -> Leaf:
        return replace(self, fp=fp, json={**self.json, "fp": fp})

    @property
    def sol(self) -> str:
        return f"Solutions/Sol_{self.slug}.lean"


@dataclass(frozen=True, kw_only=True)
class Checker:
    """What a check needs from outside: Lean, where its workspaces go, the environment's key, the clocks."""

    lean: Lean
    work: Path  # check workspaces under <work>/checks/
    env_key: str
    build_timeout_s: int
    clock: Callable[[], float]  # seconds, for the compile time a verdict records
    stamp: Callable[[], str]  # the verdict's `checked_at`
    mark: Callable[[], str] = new_mark

    def ws(self, name: str) -> Path:
        return self.work / "checks" / name / "ws"


def write_json(path: Path, obj: object) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def read_model_file(tree: Path, rel: str) -> tuple[str | None, str | None]:
    """(the text of the model's file `rel` in its tree or None, why it is unsafe or None): read without following a
    symlink (it could point at any host file), at most FILE_LIMIT bytes."""
    try:
        return safefs.read_text(tree, rel, limit=FILE_LIMIT), None
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as e:
        what = "solution" if "/Sol_" in rel else "disproof"
        return None, f"the {what} file is not a regular file ({type(e).__name__})"


# ----------------------------------------------------------------------------- the target


def check_mods(mods: list[str], text: str | None) -> list[str]:
    """The preamble's imports for a target: without a `Theorems.*` module the checked file does not import itself."""
    if text is None:
        return mods
    own = {m.group(1) for m in lean_text.IMPORT_LINE.finditer(lean_text.blank_comments(text))}
    return [m for m in mods if not m.startswith("Theorems.") or m in own]


def target_module(lf: Leaf, kind: Kind, text: str | None) -> tuple[str, str, str]:
    """(module name, its text, the target's full name): the preamble and the statement under a fixed name, proved by
    `sorry`, compiled before and without the model's file. kind "Neg": the negation of the whole statement is the
    target. `text`: the model's file, whose own imports decide the preamble's `Theorems.*` ones."""
    mods, rest = lean_text.split_preamble(lf.preamble)
    try:
        stmt, _, target = lean_text.rename_target(lf.preamble, lf.formal_statement)
    except ValueError as e:
        raise CheckError(f"leaf {lf.id}: {e}") from e
    src = (
        "".join(f"import {m}\n" for m in dict.fromkeys(check_mods(mods, text)))
        + "\nset_option autoImplicit false\n\n"
        + rest.strip("\n")
        + "\n\n"
        + stmt.rstrip()
        + "\n"
    )
    match kind:
        case "Sol":
            pass
        case "Neg":
            src += f"\ntheorem _root_.{NEG_TARGET} : ¬ (type_of% @{target}) := sorry\n"
            target = NEG_TARGET
    return f"Targets.{kind}_{lf.slug}", src, target


def fp_axioms(lf: Leaf, text: str) -> tuple[str, ...]:
    """The proved Formalpedia theorems `text` imports: axioms in our workspace, allowed as such."""
    imports = R.arr(lf.fp, "imports")
    if not imports:
        return ()
    by = {str(i["module"]): str(i["name"]) for i in imports}
    return tuple(by[m] for m in dict.fromkeys(H.imports_of(text)) if m in by)


# ----------------------------------------------------------------------------- one file


def judge(
    ck: Checker,
    lf: Leaf,
    kind: Kind,
    text: str | None,
    unsafe: str | None,
    ws: Path | None,
    out: Path,
    *,
    do_scan: bool,
    timeout: int | None = None,
    cpu_s: int | None = None,
    decl: str | None = None,
) -> Json:
    """One file's verdict: {"outcome", "detail"?, ...} (see the module's docstring). Writes solution{sfx}.lean,
    check{sfx}.log and check_file{sfx}.lean to `out`. `decl`: the declaration judged, when not the kind's own
    (`solution`, `solution_neg`): the disproof as prove2me takes it names its theorem `solution`."""
    sol = kind == "Sol"
    name = f"{kind}_{lf.slug}.lean"
    if decl is None:
        decl = "solution" if sol else "solution_neg"
    sfx = "" if sol else "_neg"
    what = "solution" if sol else "disproof"
    if unsafe:
        return {"outcome": "refused", "detail": unsafe}
    if text is None:
        return {"outcome": "no_solution", "detail": f"no Solutions/{name}"}
    (out / f"solution{sfx}.lean").write_text(text)
    refused = (
        S.scan(text, lf.preamble, lf.formal_statement, lf.fp)
        if do_scan
        else S.security_refusals(text, lf.preamble, lf.formal_statement)
    )
    if refused:
        return {"outcome": "refused", "detail": "; ".join(refused), "refused": refused}
    if not re.search(
        r"\b(theorem|lemma|def|abbrev|instance|example)\s+(?:_root_\.)?" + decl + r"\b", lean_text.blank_comments(text)
    ):
        return {"outcome": "no_solution", "detail": f"no declaration named `{decl}`"}
    ws = ws or ck.ws(lf.id + sfx)
    tmod, ttext, target = target_module(lf, kind, text)
    ck.lean.workspace(ws, list(lf.closure), extra=lf.extra_defs, fp=lf.fp, targets={tmod: ttext})
    log = out / f"check{sfx}.log"
    if log.exists():
        log.unlink()
    r: Json = {"target": target}
    limit = timeout or ck.build_timeout_s
    # 1. the target and the definitions, before the model's file is in the workspace; their outputs kept aside
    mods = trusted_modules(ws)
    if tmod not in mods:
        return {**r, "outcome": "check_error", "detail": f"the check's target module {tmod} is missing"}
    try:
        b = ck.lean.build("lake build " + " ".join(mods), ws, timeout=limit, log=log, cpu_s=cpu_s)
        rc, o = b.rc, b.output
    except LeanTimeout:
        rc, o = None, f"timed out after {limit} s"
    if rc != 0:
        errs = [line for line in o.splitlines() if "error" in line][:5] or [o.strip()[-300:]]
        detail = "the target statement or its definitions do not compile here: " + " | ".join(errs)
        return {**r, "outcome": "check_error", "detail": detail[:800]}
    try:
        ck.lean.snapshot(ws)
    except OSError as e:  # a symlink where the build outputs should be
        return {**r, "outcome": "check_error", "detail": f"the target's build outputs cannot be read: {e}"[:800]}
    # 2. the model's file
    (ws / "Solutions" / name).write_text(text)
    t0 = ck.clock()
    try:
        b = ck.lean.build(f"lake build Solutions.{kind}_{lf.slug}", ws, timeout=limit, log=log, cpu_s=cpu_s)
    except LeanTimeout:
        return {**r, "outcome": "timeout", "detail": f"the {what} did not compile in {limit} s"}
    build_s = round(ck.clock() - t0)
    r.update(build_s=build_s, over_platform_limit=build_s > 300)
    if b.rc != 0 and cpu_s and cpu_exceeded(b.output):
        return {**r, "outcome": "timeout", "detail": f"the {what} used over {cpu_s} s of CPU"}
    if b.rc != 0:
        return {**r, "outcome": "compile_error", "detail": errors_from(b.output)[:800]}
    # 3. the verdict: the mark is made only now, after the compile (nothing in the file can know it)
    mark = ck.mark()
    extra = fp_axioms(lf, text)
    (out / f"check_file{sfx}.lean").write_text(
        ttext + f"\n-- prove2me trial check ({tmod}, compiled before and without the {what}): the {what}'s .olean "
        f"replayed through the kernel\n-- (aisathome_harness.lean.replay), `{decl}` against `{target}`, mark {mark}, "
        f"allowed axioms {list(ALLOWED_AXIOMS + extra)}\n"
    )
    try:
        k = ck.lean.kernel(
            ws,
            module=f"Solutions.{kind}_{lf.slug}",
            decl=decl,
            target=target,
            target_module=tmod,
            mark=mark,
            allowed=ALLOWED_AXIOMS + extra,
            timeout=limit,
            cpu_s=cpu_s,
            log=log,
        )
    except LeanTimeout:
        return {**r, "outcome": "timeout", "detail": f"the check did not run in {limit} s"}
    except (OSError, ValueError) as e:  # the .olean is missing, or not a regular file
        return {**r, "outcome": "check_error", "detail": f"the compiled {what} cannot be read: {type(e).__name__}"}
    if k.rc != 0 and cpu_s and cpu_exceeded(k.output, k.rc):
        return {**r, "outcome": "timeout", "detail": f"the check used over {cpu_s} s of CPU"}
    v = parse_check(unwrap_ok(k.output, mark) if extra else k.output, mark, k.rc)
    if v.ok:
        return {**r, "outcome": "proved", "same_expr": v.same_expr, "axioms": list(v.axioms), "verified": VERIFIED}
    match v.reason:
        case "type_mismatch" | "axioms" | "not_theorem" | "no_solution":
            return {**r, "outcome": v.reason, "detail": (v.detail or "")[:500]}
        case "not_allowed":
            return {**r, "outcome": "refused", "detail": (v.detail or "")[:500]}
        # no failure line, or one this check does not know: our check could not judge the file
        case _:  # dispatch: ok (a reason read from Lean's output, an open set)
            return {**r, "outcome": "check_error", "detail": errors_from(k.output, fail=True)[:800]}


# ----------------------------------------------------------------------------- the round's files


def with_holes(ck: Checker, lf: Leaf, r: Json, text: str | None, out: Path, holes: bool, kind: Kind = "Sol") -> Json:
    """The holes' goals of a file refused for `sorry`, but never of one the allow-list refused (our copy is
    compiled, and the allow-list is what keeps a compile of the model's text from running its code)."""
    refused: list[str] = R.arr(r, "refused")
    if (
        holes
        and text is not None
        and r["outcome"] == "refused"
        and "sorry" in refused
        and not S.SECURITY & set(refused)
    ):
        r = {**r, "holes": hole_goals(ck, lf, text, out, kind)}
    return {k: v for k, v in r.items() if k != "refused"}


def check(
    ck: Checker,
    lf: Leaf,
    tree: Path | None,
    out: Path,
    *,
    text: str | None = None,
    ws: Path | None = None,
    do_scan: bool = True,
    holes: bool = False,
    neg: bool = False,
    timeout: int | None = None,
    cpu_s: int | None = None,
    neg_aside: bool = False,
) -> Json:
    """Our verdict on a leaf's solution (`text`, or the model's file in `tree`), written to out/check.json.

    `holes`: a file refused for `sorry` gets the goal at each hole. `neg`: unless the solution proves the statement,
    the disproof file is judged against the negated target; a proved one is `disproved`, else its verdict is the
    round's (file "neg"). `neg_aside` (the outline's and the in-place task's checks): a disproof that is not proved
    does not replace the solution's verdict and is kept beside it as `neg`; a proved one is `disproved` as before,
    and its `check_error` is the round's as before. `timeout`: each compile's limit; `cpu_s`: each Lean process's
    CPU-time limit (`timeout` is then the wall-clock backstop)."""
    out.mkdir(parents=True, exist_ok=True)
    for stale in ("holes.log", "holes_copy.lean", *NEG_FILES):  # an earlier round's
        if (out / stale).exists():
            (out / stale).unlink()
    res: Json = {
        "leaf": lf.id,
        "theorem": lf.theorem_name,
        "checked_at": ck.stamp(),
        "env": ck.env_key,
        "allowed_axioms": list(ALLOWED_AXIOMS),
    }

    def done(r: Json, **kw: Any) -> Json:
        res.update(outcome=r["outcome"], proved=r["outcome"] == "proved")
        res.update({k: v for k, v in r.items() if k != "outcome"}, **kw)
        write_json(out / "check.json", res)
        return res

    if text is not None:
        sol_text, sol_unsafe = text, None
    elif tree is not None:
        sol_text, sol_unsafe = read_model_file(tree, lf.sol)
    else:
        sol_text, sol_unsafe = None, None
    sol = judge(ck, lf, "Sol", sol_text, sol_unsafe, ws, out, do_scan=do_scan, timeout=timeout, cpu_s=cpu_s)
    if sol["outcome"] == "proved" or not neg:
        return done(with_holes(ck, lf, sol, sol_text, out, holes))
    neg_text, neg_unsafe = read_model_file(tree, f"Solutions/Neg_{lf.slug}.lean") if tree else (None, None)
    if neg_text is None and not neg_unsafe:
        return done(with_holes(ck, lf, sol, sol_text, out, holes))
    n = judge(ck, lf, "Neg", neg_text, neg_unsafe, None, out, do_scan=do_scan, timeout=timeout, cpu_s=cpu_s)
    first = {k: sol[k] for k in ("outcome", "detail") if sol.get(k)}
    if n["outcome"] == "proved":
        return done({**n, "outcome": "disproved"}, file="neg", solution=first)
    neg_path = f"Solutions/Neg_{lf.slug}.lean"
    if neg_aside and n["outcome"] != "check_error":
        aside = {"outcome": n["outcome"], "detail": f"{neg_path}: {n.get('detail') or n['outcome']}"}
        return done(with_holes(ck, lf, sol, sol_text, out, holes), neg=aside)
    n = with_holes(ck, lf, n, neg_text, out, holes, "Neg")
    return done({**n, "detail": f"{neg_path}: {n.get('detail') or n['outcome']}"}, file="neg", solution=first)


def check_posted_disproof(
    ck: Checker,
    lf: Leaf,
    out: Path,
    *,
    text: str,
    ws: Path | None = None,
    timeout: int | None = None,
    cpu_s: int | None = None,
) -> Json:
    """Our verdict on a disproof as it is posted to prove2me (`text`: `theorem solution : ¬ (statement)`, the submit
    task's copy of the model's `solution_neg` with only the name changed), written to out/check.json: judged as `check`
    judges a disproof file, against the negated target, with the declaration `solution` and no platform theorem
    allowed (prove2me takes none in a disproof: the leaf's Formalpedia imports are left out, so the scan refuses any
    `import Theorems.*`). A proved one is `disproved`, else its verdict is the file's."""
    out.mkdir(parents=True, exist_ok=True)
    for stale in NEG_FILES:
        if (out / stale).exists():
            (out / stale).unlink()
    res: Json = {
        "leaf": lf.id,
        "theorem": lf.theorem_name,
        "checked_at": ck.stamp(),
        "env": ck.env_key,
        "allowed_axioms": list(ALLOWED_AXIOMS),
    }
    n = judge(
        ck, lf.with_fp(None), "Neg", text, None, ws, out, do_scan=True, timeout=timeout, cpu_s=cpu_s, decl="solution"
    )
    outcome = "disproved" if n["outcome"] == "proved" else n["outcome"]
    res.update(outcome=outcome, proved=False, file="neg", decl="solution")
    res.update({k: v for k, v in n.items() if k != "outcome"})
    write_json(out / "check.json", res)
    return res


# ----------------------------------------------------------------------------- the holes' goals

# A file refused for `sorry` is compiled once more, as our own copy: every `sorry` (code only) becomes `p2m_hole`, a
# stand-in that prints Lean's goal there and closes it with `sorry`. Its definition goes right after the imports;
# HOLE_HEADER's lines are taken off the line numbers.
HOLE = "p2m_hole"
HOLE_HEADER = (
    "-- prove2me trial check: each `sorry` of the solution became `p2m_hole`, which prints its goal\n"
    'syntax (name := p2mHoleTactic) "p2m_hole" : tactic\n'
    'syntax (name := p2mHoleTerm) "p2m_hole" : term\n'
    "macro_rules | `(tactic| p2m_hole) => `(tactic| focus (trace_state; sorry))\n"
    "macro_rules | `(term| p2m_hole) => `(term| by trace_state; sorry)\n"
)
_SORRY_TOKEN = re.compile(r"(?<![\w.'])sorry(?![\w'])")
_MSG = re.compile(r"^(info|warning|error): (?:\./)*(\S+?):(\d+):(\d+): ?(.*)$")
_NOT_MSG = (
    "info:",
    "warning:",
    "error:",
    "trace:",
    "✔",
    "⚠",
    "✖",
    "Build completed",
    "Some required targets",
    "[exit ",
    "$ ",
)


def hole_lines(text: str) -> list[int]:
    """The lines (1-based) of the `sorry`s in code (not in comments or strings)."""
    code = lean_text.code_mask(text, literals=True)
    return [code.count("\n", 0, m.start()) + 1 for m in _SORRY_TOKEN.finditer(code)]


def holes_copy(text: str) -> tuple[str, int, int]:
    """(our copy with the stand-in, the lines inserted, the line after which they were inserted)."""
    code = lean_text.code_mask(text, literals=True)
    s = text
    for m in reversed(list(_SORRY_TOKEN.finditer(code))):
        s = s[: m.start()] + HOLE + s[m.end() :]
    imps = list(lean_text.IMPORT_LINE.finditer(lean_text.blank_comments(s)))
    after = s.count("\n", 0, imps[-1].end()) + 1 if imps else 0
    lines = s.splitlines(True)
    if after and not lines[after - 1].endswith("\n"):
        lines[after - 1] += "\n"
    return "".join(lines[:after]) + HOLE_HEADER + "".join(lines[after:]), HOLE_HEADER.count("\n"), after


def parse_holes(out: str, rel: str, inserted: int, after: int) -> list[Json]:
    """The goals the stand-ins printed (Lake's `info: <file>:<line>:<col>: <message>` and its further lines), at the
    file's own line numbers, each (line, goal) once, in order."""
    found: list[tuple[int, list[str]]] = []
    cur: list[str] | None = None
    for line in out.splitlines():
        m = _MSG.match(line)
        if m or line.startswith(_NOT_MSG):
            cur = None
            if m and m.group(1) == "info" and m.group(2) == rel:
                n = int(m.group(3))
                cur = [m.group(5)] if m.group(5) else []
                found.append((n - inserted if n > after + inserted else n, cur))
            continue
        if cur is not None:
            cur.append(line)
    seen: set[tuple[int, str]] = set()
    res: list[Json] = []
    for n, goal in found:
        g = "\n".join(goal).strip("\n")
        if (n, g) not in seen:
            seen.add((n, g))
            res.append({"line": n, "goal": g})
    return res


def hole_goals(ck: Checker, lf: Leaf, text: str, out: Path, kind: Kind = "Sol") -> Json:
    """Our copy of a file refused for `sorry`, compiled in a workspace of its own: the goal at each hole Lean
    reached, the `sorry` lines it did not reach, and Lean's errors if the copy does not compile. Kept in out/holes.log
    and holes_copy.lean."""
    sol_name = f"{kind}_{lf.slug}.lean"
    src, inserted, after = holes_copy(text)
    ws = ck.ws(f"{lf.id}-holes")
    ck.lean.workspace(ws, list(lf.closure), extra=lf.extra_defs, fp=lf.fp, targets=None)
    (ws / "Solutions" / sol_name).write_text(src)
    (out / "holes_copy.lean").write_text(src)
    log = out / "holes.log"
    if log.exists():
        log.unlink()
    lines = hole_lines(text)
    t0 = ck.clock()
    try:
        b = ck.lean.build(f"lake build Solutions.{kind}_{lf.slug}", ws, timeout=ck.build_timeout_s, log=log, cpu_s=None)
    except LeanTimeout:
        return {"rc": None, "timeout": True, "holes": [], "unreached": lines, "errors": []}
    holes = parse_holes(b.output, f"Solutions/{sol_name}", inserted, after)
    errs = lean_errors(b.output, ws) if b.rc != 0 else []
    return {
        "rc": b.rc,
        "build_s": round(ck.clock() - t0),
        "holes": holes,
        "unreached": sorted(set(lines) - {h["line"] for h in holes}),
        "errors": errs,
    }


# ----------------------------------------------------------------------------- the hidden `sorry`

# The outline's and the in-place task's checks count `sorry` in the text, but a search tactic can leave one the text
# does not show: `apply?` that finds no complete proof admits the goal, so the file compiles with `sorryAx` and nothing
# in the text says where. Lean warns "declaration uses 'sorry'" at each declaration that uses one.
SORRY_WARNING = "declaration uses 'sorry'"
_ADMITS = re.compile(r"(?<![\w.'])apply\?(?![\w'!?])")


def hidden_sorries(text: str, log: str, rel: str, blocks: tuple[str, ...] | list[str] = ()) -> list[Json]:
    """The declarations of `text` (outside the lemma `blocks`) that Lean completed with `sorry` although their code
    has none: [{"line", "decl", "why"}]. From the check's log, Lean's "declaration uses 'sorry'" warnings for `rel`;
    when the log has no such warning at all although the code has a `sorry`, the code's `apply?` instead."""
    cmds = H.commands(text)
    code = H.blank(text)
    spans = [sp for b in blocks if (sp := H.block_spans(text, b))]

    def inside(o: int) -> bool:
        return any(a <= o < c for a, c in spans)

    lines_at = [0]
    for ln in text.splitlines(True):
        lines_at.append(lines_at[-1] + len(ln))

    def off_of(line: int) -> int:
        return lines_at[min(max(line, 1), len(lines_at) - 1) - 1]

    out: list[Json] = []
    seen: set[int] = set()
    warned = [m for m in H.messages(log or "", rel) if m.sev == "warning" and SORRY_WARNING in m.text]
    for w in warned:
        i = H.enclosing(cmds, off_of(w.line))
        if i is None or i in seen:
            continue
        c = cmds[i]
        if inside(c.start) or H.SORRY.search(code[c.start : c.end]):
            continue
        seen.add(i)
        admits = _ADMITS.search(code[c.start : c.end])
        why = "uses `sorry` without one in its text" + (
            " (`apply?` admits its goal when it finds no complete proof)" if admits else ""
        )
        out.append({"line": w.line, "decl": c.name or c.keyword, "why": why})
    if not warned and H.sorry_offsets(text):
        for mt in _ADMITS.finditer(code):
            i = H.enclosing(cmds, mt.start())
            if i is None or i in seen or inside(mt.start()):
                continue
            seen.add(i)
            out.append(
                {
                    "line": H.line_col(text, mt.start())[0],
                    "decl": cmds[i].name or cmds[i].keyword,
                    "why": "`apply?` left in it (it admits its goal when it finds no complete proof)",
                }
            )
    return out


def hidden_text(hits: list[Json]) -> str:
    """The verdict's detail (outcome `axioms`: what our full check would say of the assembled file)."""
    return (
        "[sorryAx], from a `sorry` the text does not show: "
        + "; ".join(f"`{h['decl']}` (line {h['line']}) {h['why']}" for h in hits[:5])
        + ". Replace it with the proof it suggests (`exact ...`), or with `sorry` where a step is still open."
    )


def compiles_with_sorry(v: Json) -> bool:
    """A check without the scan that fails only on `sorryAx`: the file compiles and keeps its statement."""
    return v["outcome"] == "axioms" and (v.get("detail") or "").strip() == "[sorryAx]"


# ----------------------------------------------------------------------------- the scratch rescue

# A round whose own file neither proved nor disproved the statement, and which is not an outline or in-place success,
# runs the full check on each scratch file of the tree that declares `solution`, newest first; the first one it
# proves is the round's proof.
SCRATCH_NAME = re.compile(r"^Scratch[A-Za-z0-9_.-]{0,40}\.lean$")
SCRATCH_MAX = 3  # scratch files checked per round, newest first (each a full check)
SCRATCH_DONE = ("proved", "disproved", "outline", "rest_done")
SCRATCH_RETRY = ("timeout", "check_error", "infra", None)  # not a verdict on the text: checked again next round
_SOLUTION_DECL = re.compile(r"\b(?:theorem|lemma)\s+(?:_root_\.)?solution\b")


def scratch_files(tree: Path, limit: int = SCRATCH_MAX) -> list[tuple[str, str]]:
    """[(name, text)] of the tree's top-level scratch files (regular files, never a symlink) whose code declares a
    theorem `solution`, newest first, at most `limit`."""
    try:
        found = [p for p in tree.iterdir() if SCRATCH_NAME.match(p.name) and p.is_file() and not p.is_symlink()]
    except OSError:
        return []
    out: list[tuple[str, str]] = []
    for p in sorted(found, key=lambda p: (-p.stat().st_mtime, p.name)):
        try:
            text = safefs.read_text(tree, p.name, limit=FILE_LIMIT)
        except (OSError, ValueError):
            continue
        if _SOLUTION_DECL.search(lean_text.blank_comments(text)):
            out.append((p.name, text))
        if len(out) >= limit:
            break
    return out


def scratch_rescue(ck: Checker, lf: Leaf, tree: Path, raw: Path, res: Json) -> Json:
    """The round's verdict `res`, or, when the round did not end its task and a scratch file passes the full check as
    the solution, that verdict: its files replace the round's in `raw`, and check.json records `scratch_rescue`
    {"file", "was": the round's own outcome and detail}. A failed rescue keeps `res`."""
    if res.get("outcome") in SCRATCH_DONE:
        return res
    for name, text in scratch_files(tree):
        out = raw / "scratch-rescue" / name[: -len(".lean")]
        sha = hashlib.sha256(text.encode()).hexdigest()[:16]
        if (out / "tried.sha").exists() and (out / "tried.sha").read_text().strip() == sha:
            continue  # this text was checked and refused already
        try:
            r = check(ck, lf, None, out, text=text, ws=ck.ws(f"{lf.id}-scratch"))
        except (OSError, CheckError):
            continue
        if r.get("outcome") != "proved":
            if r.get("outcome") not in SCRATCH_RETRY:  # a verdict on the text, not a transient fault
                out.mkdir(parents=True, exist_ok=True)
                (out / "tried.sha").write_text(sha + "\n")
            continue
        for n in ("solution.lean", "check.log", "check_file.lean"):
            if (out / n).exists():
                shutil.copy(out / n, raw / n)
        got = {**r, "scratch_rescue": {"file": name, "was": {k: res.get(k) for k in ("outcome", "detail")}}}
        write_json(raw / "check.json", got)
        return got
    return res


def log_text(path: Path) -> str:
    return read_log(path)
