# SPDX-License-Identifier: Apache-2.0
"""The outline's round and the in-place task's round: their verdicts on top of the check.

An outline round (`check_outline_v7`) ends `outline` when the model's file compiles with `sorry` only and keeps the
statement, is not over the size limits, hides no `sorry`, defines no data as `sorry`, and passes the outline gate
(its holes extracted now: `holes.extract.outline`). A file that does not compile is salvaged first: the proof block
around each error becomes `sorry`, a declaration whose statement fails is removed, compiled again (at most
`salvage_tries` passes); a salvaged outline that passes replaces the model's file. Inline proofs over the shape limits
are feedback only. The model's `PLAN.md` is recorded, never judged.

An in-place round (`check_rest`) ends `rest_done` when the file compiles with `sorry` only in the lemma blocks it was
given, those blocks unchanged.

These are the research runtime's rules for scaffold v22, unchanged; RULES.md (part "Runtime", "The outline") says
why each is there.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from prove2me_agent.runtime import lean_text, safefs
from prove2me_agent.runtime import records as R
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.check import scan as S
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.check.verdict import Checker, Json, Leaf
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.holes.ledger import Ledger
from prove2me_agent.runtime.index import Index
from prove2me_agent.runtime.scaffold import Outline as Limits

PLAN_FILE = "PLAN.md"
PLAN_LIMIT = 64 << 10
MAIN = "solution"

# ----------------------------------------------------------------------------- declarations and their proofs

_OPEN, _CLOSE = "([{⟨⦃", ")]}⟩⦄"
_BINDS = re.compile(r"(?<![\w.'])(?:let|have|set)(?![\w'])")


def _depth0(code: str, start: int, end: int, token: str = ":=", binds: bool = False) -> int | None:
    """The offset of the first `token` at bracket depth 0 in code[start:end], or None. `binds`: a `:=` that belongs
    to a `let`/`have`/`set` inside a statement is skipped."""
    depth, i, open_binds = 0, start, 0
    while i < end:
        ch = code[i]
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth = max(0, depth - 1)
        elif binds and _BINDS.match(code, i):
            open_binds += 1
            i += 3
            continue
        elif depth == 0 and code.startswith(token, i):
            if not open_binds:
                return i
            open_binds -= 1
        i += 1
    return None


@dataclass(frozen=True)
class Decl:
    cmd: int  # its index in H.commands(text)
    kind: str  # theorem (theorem, lemma), example, def (every other declaration)
    name: str | None
    start: int  # the command's span (its doc comment included)
    end: int
    line: int  # 1-based line of its keyword
    body: int | None  # offset of the proof's `:=` (or of the first `|` of an equation-style proof)
    main: bool  # `theorem solution`
    eqns: bool = False  # an equation-style proof (`| pat => ...`, no `:=`)


def decls(text: str, main: str = MAIN) -> list[Decl]:
    """The file's declarations (theorems, examples, definitions) with where each proof starts."""
    code = H.blank(text)
    out: list[Decl] = []
    for i, c in enumerate(H.commands(text)):
        if c.kind not in ("theorem", "example", "def"):
            continue
        m = re.search(r"(?<![\w.'])" + re.escape(c.keyword.split()[-1]) + r"(?![\w'])", code[c.start : c.end])
        kpos = c.start + (m.start() if m else 0)
        body, eqns = _depth0(code, kpos, c.end, binds=True), False
        if body is None:
            e = re.compile(r"(?m)^[ \t]*\|").search(code, kpos, c.end)
            body, eqns = (e.start(), True) if e else (None, False)
        nm = re.match(r"\s+([^\s(:{\[⦃]+)", code[kpos + len(m.group(0)) : c.end]) if m else None
        name = ((nm.group(1) if nm else None) or c.name or "").removeprefix("_root_.") or None
        out.append(
            Decl(
                i,
                c.kind,
                name,
                c.start,
                c.end,
                text.count("\n", 0, kpos) + 1,
                body,
                c.kind == "theorem" and name == main,
                eqns,
            )
        )
    return out


def _proof(code: str, d: Decl) -> str:
    assert d.body is not None
    return code[d.body + (0 if d.eqns else 2) : d.end]


def sorry_only(code: str, d: Decl) -> bool:
    """The proof is `sorry` alone (`:= sorry`, `:= by sorry`, over any lines)."""
    return d.body is not None and not d.eqns and _proof(code, d).split() in (["sorry"], ["by", "sorry"])


def proof_lines(code: str, d: Decl) -> int:
    """Lines of the proof with code on them (a line with `by` alone not counted)."""
    if d.body is None:
        return 0
    return sum(1 for ln in _proof(code, d).splitlines() if ln.strip() and ln.strip() != "by")


# ----------------------------------------------------------------------------- shape and size

SHAPE_TEXT = (
    "Make each such proof `sorry` (a lemma may keep a proof of at most {h} line{hs}): simple tactics close the "
    "easy steps after this task, and every other `sorry` becomes a task of its own with its exact goal. "
    "`solution` only combines the steps, in at most {k} lines; a step it proves inline becomes a lemma above "
    "it, proved by `sorry`."
)
SIZE_TEXT = (
    "An outline has at most {h} holes and {m} lines; group the steps into fewer lemmas, each proved by `sorry`, "
    "and `solution` combining them."
)


def shape(text: str, main_max_lines: int, helper_max_lines: int = 0, main: str = MAIN) -> Json | None:
    """Why the outline is not holes only, or None: {"rule": "inline_proof", "decls", "text"}. Feedback, never a
    refusal. Definitions are not judged."""
    code = H.blank(text)
    bad: list[Json] = []
    for d in decls(text, main):
        if d.kind == "def" or d.body is None:
            continue
        n = proof_lines(code, d)
        if d.main:
            if n > main_max_lines:
                bad.append({"decl": d.name, "line": d.line, "lines": n, "main": True})
        elif not sorry_only(code, d) and n > helper_max_lines:
            bad.append({"decl": d.name or "example", "line": d.line, "lines": n, "main": False})
    if not bad:
        return None
    return {"rule": "inline_proof", "decls": bad, "text": shape_text(bad, main_max_lines, helper_max_lines)}


def shape_text(bad: list[Json], k: int, h: int = 0) -> str:
    said = [
        f"`{b['decl']}` (line {b['line']}) has {b['lines']} line{'s' if b['lines'] != 1 else ''}, more than {k}"
        if b["main"]
        else f"`{b['decl']}` (line {b['line']}) has a proof of {b['lines']} line{'s' if b['lines'] != 1 else ''}"
        for b in bad
    ]
    return (
        "Leave holes: an outline has holes only. "
        + "; ".join(said)
        + ". "
        + SHAPE_TEXT.format(k=k, h=h, hs="s" if h != 1 else "")
    )


def too_long(text: str, max_lines: int, max_holes: int = 12) -> Json | None:
    """A size refusal: an outline over `max_lines` lines in all."""
    n = len(text.splitlines())
    if n <= max_lines:
        return None
    return {
        "rule": "too_long",
        "lines": n,
        "text": f"The outline was refused (`inline_proof`): it has {n} lines, more than {max_lines}. "
        + SIZE_TEXT.format(h=max_holes, m=max_lines),
    }


def too_many_holes(text: str, max_holes: int, max_lines: int = 300) -> Json | None:
    """The other size refusal: more than `max_holes` `sorry`s (after salvage)."""
    n = len(H.sorry_offsets(text))
    if n <= max_holes:
        return None
    return {
        "rule": "too_many_holes",
        "holes": n,
        "text": f"The outline was refused (`inline_proof`): it has {n} holes, more than {max_holes}. "
        + SIZE_TEXT.format(h=max_holes, m=max_lines),
    }


def size(text: str, lim: Limits) -> Json | None:
    return too_long(text, lim.max_lines, lim.max_holes) or too_many_holes(text, lim.max_holes, lim.max_lines)


# ----------------------------------------------------------------------------- data defined as `sorry`

DATA_KEYWORDS = ("def", "abbrev", "instance", "structure", "class", "inductive", "opaque", "irreducible_def")
SORRY_DEF_TEXT = (
    "The outline was refused: {what}. Only theorem and lemma steps may be `sorry`: a definition "
    "(`def`, `abbrev`, `instance`, a `structure` field) must be written out, because a step about an "
    "object defined as `sorry` cannot be proved. Define it in full (from the paper or `Definitions/`), "
    "or state the steps about the object itself."
)
_DATA_DECL = re.compile(
    r"^([ \t]*)(?:@\[[^\]]*\][ \t]*)*(?:(?:private|protected|noncomputable|nonrec|partial|unsafe|"
    r"scoped|local)[ \t]+)*(" + "|".join(DATA_KEYWORDS) + r")\b[ \t]*([^\s(:{\[⦃]*)"
)


def sorry_defs(text: str) -> list[Json]:
    """The data declarations whose code has a `sorry`: [{"decl", "keyword", "line"}]. A declaration at any
    indentation runs to the next non-blank line indented no deeper."""
    lines = H.blank(text).splitlines()
    out: list[Json] = []
    for i, ln in enumerate(lines):
        m = _DATA_DECL.match(ln)
        if not m:
            continue
        ind = len(m.group(1).expandtabs())
        j = i + 1
        while j < len(lines) and (not lines[j].strip() or len(lines[j]) - len(lines[j].lstrip()) > ind):
            j += 1
        hit = next((k for k in range(i, j) if H.SORRY.search(lines[k])), None)
        if hit is not None:
            out.append({"decl": m.group(3) or m.group(2), "keyword": m.group(2), "line": hit + 1})
    return out


def sorry_def_text(hits: list[Json]) -> str:
    what = "; ".join(f"`{h['decl']}` (line {h['line']}) is a `{h['keyword']}` with `sorry` in it" for h in hits[:5])
    return SORRY_DEF_TEXT.format(what=what)


# ----------------------------------------------------------------------------- salvage


def _starts(text: str) -> list[int]:
    out = [0]
    for ln in text.split("\n")[:-1]:
        out.append(out[-1] + len(ln) + 1)
    return out


def _offset(starts: list[int], text: str, line: int, col: int) -> int:
    if line < 1:
        return 0
    if line > len(starts):
        return len(text)
    return min(starts[line - 1] + max(col, 0), len(text))


def _first_line(s: str, n: int = 160) -> str:
    return (s.strip().splitlines() or [""])[0][:n]


def _main_block(code: str, d: Decl, off: int) -> tuple[int, int, str, str] | None:
    """The innermost block of `solution`'s proof around offset `off` that can become `sorry`: (start, end,
    replacement, kind) for a `have` or calc step whose `:=` comes before the error, or a bullet. None: the error is in
    the proof's top level."""
    assert d.body is not None
    lines = code.split("\n")
    starts = _starts(code)
    first = code.count("\n", 0, d.body)
    last = code.count("\n", 0, max(d.body, d.end - 1))
    at = code.count("\n", 0, off)

    def ind(k: int) -> int:
        return len(lines[k]) - len(lines[k].lstrip(" "))

    def unit_end(k: int) -> int:
        m = k
        for j in range(k + 1, last + 1):
            if not lines[j].strip():
                continue
            if ind(j) <= ind(k):
                break
            m = j
        return starts[m] + len(lines[m])

    cur: int | None = None
    for k in range(at, first, -1):
        if not lines[k].strip():
            continue
        if cur is not None and ind(k) >= cur:
            continue
        cur = ind(k)
        st = lines[k].strip()
        us, ue = starts[k] + ind(k), unit_end(k)
        if st[:1] in ("·", ".") and st[1:2] in (" ", "\t", ""):
            if code[us + 1 : ue].split() != ["sorry"] and off > us:
                return us, ue, "· sorry", "bullet"
            continue
        if re.match(r"(?:have|_)(?![\w'])", st):
            q = _depth0(code, us, ue)
            if q is not None and q < off and code[q + 2 : ue].split() not in (["sorry"], ["by", "sorry"]):
                return q + 2, ue, " sorry", "have" if st.startswith("have") else "calc step"
    return None


def salvage_pass(text: str, output: str, rel: str, main: str = MAIN) -> tuple[str, list[Json], str | None]:
    """One pass: the text with each error's block replaced, the actions, and why nothing can be done (None when the
    actions apply)."""
    errs = [m for m in H.messages(output, rel) if m.sev == "error"]
    if not errs:
        return text, [], "Lean's output has no error in the file"
    code = H.blank(text)
    starts = _starts(text)
    cmds = H.commands(text)
    ds = {d.cmd: d for d in decls(text, main)}
    edits: list[tuple[int, int, str, Json]] = []
    for e in errs:
        off = _offset(starts, text, e.line, e.col)
        i = H.enclosing(cmds, off)
        d = ds.get(i) if i is not None else None
        what = _first_line(e.text)
        where = {"error_line": e.line, "error": what}
        if d is None:
            return text, [], f"an error outside a declaration (line {e.line}): {what}"
        name = d.name or "example"
        if d.kind == "def" or d.body is None or off < d.body or sorry_only(code, d):
            if d.main:
                return text, [], f"the statement of `{main}` does not compile (line {e.line}): {what}"
            edits.append((d.start, d.end, "", {"action": "removed", "decl": name, "line": d.line, **where}))
            continue
        if d.main:
            b = _main_block(code, d, off)
            if b:
                act = {"action": "sorry_block", "decl": name, "block": b[3], "line": text.count("\n", 0, b[0]) + 1}
                edits.append((b[0], b[1], b[2], {**act, **where}))
                continue
        a, tail = d.body, text[d.body : d.end]
        trailing = tail[len(tail.rstrip()) :]
        rep = ":= by\n  sorry" + (trailing if "\n" in trailing else "\n")
        if d.eqns:  # `| pat => ...`: the signature ends before it
            while a > 0 and text[a - 1] in " \t\n":
                a -= 1
            rep = " := by\n  sorry" + (trailing if "\n" in trailing else "\n")
        edits.append((a, d.end, rep, {"action": "sorry", "decl": name, "line": d.line, **where}))
    edits.sort(key=lambda x: (x[0], -x[1]))
    kept: list[tuple[int, int, str, Json]] = []
    end = -1
    for ed in edits:  # an edit inside another one goes (the outer one covers it)
        if ed[0] < end:
            continue
        kept.append(ed)
        end = max(end, ed[1])
    out = text
    for a, b, rep, _ in reversed(kept):
        out = out[:a] + rep + out[b:]
    acts: list[Json] = []
    for _, _, _, act in kept:
        if not any(
            x["action"] == act["action"] and x["decl"] == act["decl"] and x.get("line") == act.get("line") for x in acts
        ):
            acts.append(act)
    return out, acts, None


Compile = Callable[[str, int], Json]


def salvage(text: str, output: str, rel: str, compile_: Compile, tries: int, main: str = MAIN) -> Json:
    """An outline that does not compile, salvaged: up to `tries` passes, each replacing the blocks of the errors so
    far and compiling again with `compile_(text, k)` -> {"ok", "outcome", "output", "rel", ...}. Returns {"ok",
    "text", "passes", "actions", "removed", "reason", "verify", "original_sha256"}."""
    passes: list[Json] = []
    cur = text
    last: Json | None = None
    why: str | None = None
    for k in range(1, tries + 1):
        new, acts, why = salvage_pass(cur, output, rel, main)
        if why is None and new == cur:
            why = "nothing left to replace"
        if why:
            break
        v = compile_(new, k)
        last = v
        errors = sum(1 for m in H.messages(v.get("output") or "", v.get("rel") or rel) if m.sev == "error")
        passes.append({"pass": k, "actions": acts, "outcome": v.get("outcome"), "errors": errors})
        cur = new
        if v.get("ok"):
            why = None
            break
        if v.get("outcome") != "compile_error":
            detail = f" ({_first_line(v.get('detail') or '', 200)})" if v.get("detail") else ""
            why = f"after pass {k}: {v.get('outcome')}" + detail
            break
        output, rel = v.get("output") or "", v.get("rel") or rel
    else:
        why = f"it still does not compile after {tries} passes"
    ok = bool(last and last.get("ok"))
    acts = [a for p in passes for a in p["actions"]]
    return {
        "ok": ok,
        "text": cur,
        "passes": passes,
        "actions": acts,
        "removed": [a["decl"] for a in acts if a["action"] == "removed"],
        "reason": None if ok else why,
        "verify": last,
        "original_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }


MAIN_REPLACED_TEXT = (
    "The outline was refused: with the failing proofs replaced by `sorry`, the whole proof of `{main}` "
    "(line {line}) became one `sorry` (Lean's error at line {err}: {error}), and that hole is the "
    "theorem itself, not a step. `{main}` must compile on its own lines: it only combines the steps, in "
    "at most {k} lines, and a step that fails becomes a lemma above it, proved by `sorry`."
)


def main_replaced(sv: Json, main_max_lines: int, main: str = MAIN) -> Json | None:
    """Why a salvaged outline is refused because salvage replaced the leaf theorem's whole proof (an action `sorry`
    on `main` in any pass), else None."""
    for p in R.arr(sv, "passes"):
        for a in R.arr(p, "actions"):
            if a.get("action") == "sorry" and a.get("decl") == main:
                return {
                    "rule": "main_replaced",
                    "pass": p.get("pass"),
                    "line": a.get("line"),
                    "error_line": a.get("error_line"),
                    "error": a.get("error"),
                    "text": MAIN_REPLACED_TEXT.format(
                        main=main, line=a.get("line"), err=a.get("error_line"), error=a.get("error"), k=main_max_lines
                    ),
                }
    return None


def plan_record(tree: Path) -> tuple[Json, str | None]:
    """({"exists", "bytes", "lines"}, its text or None) of the model's PLAN.md (read without following a symlink)."""
    try:
        t = safefs.read_text(tree, PLAN_FILE, limit=PLAN_LIMIT)
    except (OSError, ValueError):
        return {"exists": False}, None
    return {"exists": True, "bytes": len(t.encode()), "lines": len(t.splitlines())}, t


# ----------------------------------------------------------------------------- the round


@dataclass(frozen=True, kw_only=True)
class Round:
    """One round's check: the checker, the leaf, the model's tree, the round's folder (`raw`), the scaffold's outline
    limits, the task's gate minimum, what extraction needs (the ledger, the index, the task's names), and the round
    (`at`: its number, and whether it is the task's last)."""

    ck: Checker
    lf: Leaf
    tree: Path
    raw: Path
    limits: Limits
    min_holes: int
    led: Ledger
    index: Index
    trial: str
    task: str
    gen: int
    at: X.RoundAt

    @property
    def rel(self) -> str:
        return self.lf.sol


def seed_text(rd: Round) -> str | None:
    """The file the task started from: the in-place task's seed, else the verified skeleton (skeleton.json)."""
    if rd.lf.seed_text:
        return rd.lf.seed_text
    f = rd.raw / "skeleton.json"
    sk: Json = json.loads(f.read_text()) if f.exists() else {}
    return lean_text.skeleton(rd.lf.preamble, rd.lf.formal_statement, sk["form"]) if sk.get("seeded") else None


def checker_ops(ck: Checker) -> X.Ops:
    """Extraction's Lean runs, made from the checker (each in its own workspace)."""

    def leaf(d: Json) -> Leaf:
        return Leaf.from_json(d)

    def build(lf: Json, text: str, out: Path) -> Json:
        lv = leaf(lf)
        w = ck.ws(f"{lv.id}-extract")
        ck.lean.workspace(w, list(lv.closure), extra=lv.extra_defs, fp=lv.fp, targets=None)
        (w / lv.sol).write_text(text)
        out.mkdir(parents=True, exist_ok=True)
        log = out / "extract.log"
        if log.exists():
            log.unlink()
        b = ck.lean.build(f"lake build Solutions.Sol_{lv.slug}", w, timeout=ck.build_timeout_s, log=log, cpu_s=None)
        return {"rc": b.rc, "output": b.output, "rel": lv.sol}

    def try_build(lf: Json, text: str, out: Path, timeout: int, cpu_s: int | None) -> Json:
        lv = leaf(lf)
        w = ck.ws(f"{lv.id}-prepass")
        ck.lean.workspace(w, list(lv.closure), extra=lv.extra_defs, fp=lv.fp, targets=None)
        (w / lv.sol).write_text(text)
        out.mkdir(parents=True, exist_ok=True)
        cmd = f"lake build Solutions.Sol_{lv.slug}"
        log = out / "prepass.log"
        if log.exists():
            log.unlink()
        t0 = ck.clock()
        try:
            b = ck.lean.build(cmd, w, timeout=timeout, log=log, cpu_s=cpu_s)
            rc, o, timed_out = b.rc, b.output, False
        except L.LeanTimeout as e:
            rc, o, timed_out = None, e.output, True
        if not timed_out and cpu_s and rc != 0 and L.cpu_exceeded(o, rc):
            timed_out = True
        log.write_text(
            f"$ {L.cpu_limited(cmd, cpu_s)}\n{o}\n[exit {rc}, {ck.clock() - t0:.0f}s"
            f"{', timed out' if timed_out else ''}]\n"
        )
        return {"rc": rc, "output": "" if timed_out else o, "rel": lv.sol, "timed_out": timed_out}

    def verify(lf: Json, text: str, out: Path) -> Json:
        lv = leaf(lf)
        r = V.check(ck, lv, None, out, text=text, ws=ck.ws(f"{lv.id}-verify"), do_scan=False)
        log = out / "check.log"
        return {
            "ok": V.compiles_with_sorry(r),
            "outcome": r["outcome"],
            "detail": r.get("detail"),
            "build_s": r.get("build_s"),
            "output": V.log_text(log),
            "rel": lv.sol,
        }

    def check(lf: Json, text: str, out: Path, timeout: int | None = None, cpu_s: int | None = None) -> Json:
        lv = leaf(lf)
        return V.check(ck, lv, None, out, text=text, ws=ck.ws(f"{lv.id}-asm"), timeout=timeout, cpu_s=cpu_s)

    def skeleton(lf: Json) -> str | None:
        for form in lean_text.SKELETON_FORMS:
            s = lean_text.skeleton(str(lf.get("preamble") or ""), str(lf.get("formal_statement") or ""), form)
            if s:
                return s
        return None

    return X.Ops(build=build, verify=verify, check=check, skeleton=skeleton, try_build=try_build)


def outline_gate(rd: Round, text: str) -> Json | None:
    """The outline's holes extracted now, in its round, then the gate. Returns why the outline is refused, or None;
    the manifest stays in raw/outline/outline.json."""
    o = X.Outline(
        lf=rd.lf.json,
        ops=checker_ops(rd.ck),
        led=rd.led,
        index=rd.index,
        out=rd.raw / "outline",
        trial=rd.trial,
        gen=rd.gen,
        task=rd.task,
        min_holes=rd.min_holes,
        clock=rd.ck.clock,
        source=rd.limits.source_extract,
        hyp_carry=rd.limits.hyp_carry,
        round_at=rd.at,
    )
    rejected: Json | None = X.outline(o, text).get("rejected")
    return rejected


def _without_verdict(r: Json) -> Json:
    return {k: v for k, v in r.items() if k not in ("outcome", "detail", "proved")}


def _read_log(p: Path) -> str:
    return V.log_text(p) if p.exists() else ""


def check_rest(rd: Round) -> Json:
    """The in-place task's round: `rest_done` when the file compiles with `sorry` only in its lemma blocks, the
    blocks as seeded; else the verdict that says what is wrong."""
    lf, raw = rd.lf, rd.raw
    text, unsafe = V.read_model_file(rd.tree, lf.sol)
    r = V.check(rd.ck, lf, rd.tree, raw, holes=False, neg=True, neg_aside=True)
    if (
        r["outcome"] != "refused"
        or text is None
        or unsafe
        or r.get("file") == "neg"
        or S.scan(text, lf.preamble, lf.formal_statement, lf.fp) != ["sorry"]
    ):
        return r
    seed = seed_text(rd)
    out = raw / "outline-verify"
    v = V.check(rd.ck, lf, None, out, text=text, ws=rd.ck.ws(f"{lf.id}-outline"), do_scan=False)
    ok = V.compiles_with_sorry(v)
    blocks = lf.blocks
    hidden = V.hidden_sorries(text, _read_log(out / "check.log"), lf.sol, blocks) if ok else []
    if ok and not (A.blocks_intact(seed or "", text, blocks) and A.holes_outside_blocks(text, blocks) == 0):
        res = {**r, "detail": "the lemma blocks changed, or a `sorry` is left outside them"}
    elif ok and hidden:
        res = {
            **_without_verdict(r),
            "outcome": "axioms",
            "proved": False,
            "detail": V.hidden_text(hidden),
            "hidden_sorry": hidden,
        }
    elif ok:
        n = len(V.hole_lines(text))
        res = {
            **_without_verdict(r),
            "outcome": "rest_done",
            "proved": False,
            "detail": f"compiles with {n} `sorry` (all in the lemma blocks)",
        }
    else:
        res = {**_without_verdict(r), **v, "proved": False}
        if (out / "check.log").exists():
            shutil.copy(out / "check.log", raw / "check.log")
    V.write_json(raw / "check.json", res)
    return res


@dataclass(frozen=True)
class Compiled:
    """Our compile of an outline round's file: its verdict, its log, and whether it is the round's own check (a file
    without `sorry` that does not compile was compiled by that check already)."""

    v: Json
    log: Path
    own: bool


def start_round(rd: Round) -> Json:
    """An outline round starts clean: the last round's salvage files and PLAN.md copy leave raw/, and the model's
    PLAN.md as it is now is recorded (returned) and kept."""
    for stale in ("salvage.json", "solution.presalvage.lean", PLAN_FILE):
        if (rd.raw / stale).exists():
            (rd.raw / stale).unlink()
    plan, plan_text = plan_record(rd.tree)
    if plan_text is not None:
        (rd.raw / PLAN_FILE).write_text(plan_text)
    return plan


def outline_shaped(r: Json, scanned: list[str]) -> bool:
    """Whether the check's verdict leaves the file to the outline's rules: its own file (not the disproof), refused
    for `sorry` and nothing else, or not compiling with nothing refused by the scan."""
    if r.get("file") == "neg":
        return False
    return (r["outcome"] == "refused" and scanned == ["sorry"]) or (r["outcome"] == "compile_error" and scanned == [])


def outline_text(rd: Round, r: Json, text: str | None, unsafe: str | None) -> str | None:
    """The file's text when the round's file is to be judged as an outline; None when the check's verdict stands: no
    file or an unsafe one, a verdict that is not an outline's (`outline_shaped`), or the seeded skeleton unchanged
    (no outline yet)."""
    if text is None or unsafe:
        return None
    if not outline_shaped(r, S.scan(text, rd.lf.preamble, rd.lf.formal_statement, rd.lf.fp)):
        return None
    seed = seed_text(rd)
    if seed is not None and lean_text.code_of(seed) == lean_text.code_of(text):
        return None
    return text


def compile_with_sorry(rd: Round, r: Json, text: str) -> Compiled:
    """The file compiled without the scan (raw/outline-verify), or the round's own check when that was a compile
    error already (no `sorry` at all, and it does not compile)."""
    if r["outcome"] == "compile_error":
        return Compiled(r, rd.raw / "check.log", True)
    out = rd.raw / "outline-verify"
    v = V.check(rd.ck, rd.lf, None, out, text=text, ws=rd.ck.ws(f"{rd.lf.id}-outline"), do_scan=False)
    return Compiled(v, out / "check.log", False)


def keep_log(rd: Round, c: Compiled) -> None:
    """The compile's log as the round's check.log (the round's own check wrote it there already)."""
    if not c.own and c.log.exists():
        shutil.copy(c.log, rd.raw / "check.log")


def judge(rd: Round, t: str, lg: str = "") -> Json:
    """An outline text that compiles with `sorry` only, by the outline's rules in order: the size limits (before any
    extraction), a hidden `sorry`, data defined as `sorry`, then the gate (the holes extracted now). Inline proofs
    over the shape limits are feedback on an outline, never a refusal."""
    lim = rd.limits
    tl = size(t, lim)
    if tl:  # the size refusals (lines, holes), before the extraction
        return {"outcome": "inline_proof", "detail": tl["text"], "shape": tl}
    hs = V.hidden_sorries(t, lg, rd.lf.sol)
    if hs:
        return {"outcome": "axioms", "detail": V.hidden_text(hs), "hidden_sorry": hs}
    sd = sorry_defs(t)
    if sd:
        return {
            "outcome": "degenerate_outline",
            "detail": sorry_def_text(sd),
            "gate": {"rule": "sorry_def", "holes": [], "decls": sd},
        }
    sh = shape(t, lim.main_max_lines, lim.helper_max_lines)  # feedback only
    n = len(V.hole_lines(t))
    res: Json = {"outcome": "outline", "detail": f"compiles with {n} `sorry`"}
    g = outline_gate(rd, t) if rd.min_holes else None
    if g:
        gate: Json = {"rule": g["rule"], "holes": g["holes"]}
        if g.get("assembly"):
            gate["assembly"] = g["assembly"]
        res = {"outcome": "degenerate_outline", "detail": g["text"], "gate": gate}
    if sh:
        res["shape"] = {"rule": sh["rule"], "decls": sh["decls"], "text": sh["text"]}
        if not g:
            res["detail"] += "; inline proofs over the limits: " + ", ".join(
                f"`{b['decl']}` ({b['lines']} lines)" for b in sh["decls"]
            )
    return res


def run_salvage(rd: Round, text: str, log_text: str) -> tuple[Json, Json]:
    """Salvage of a file that does not compile (each pass compiled under raw/salvage/): (salvage's result, its
    record for the verdict), the record with the salvaged text kept as raw/salvage.json."""
    rel = rd.lf.sol
    sdir = rd.raw / "salvage"

    def comp(t: str, k: int) -> Json:
        d = sdir / f"pass{k}"
        x = V.check(rd.ck, rd.lf, None, d, text=t, ws=rd.ck.ws(f"{rd.lf.id}-salvage"), do_scan=False)
        return {**x, "ok": V.compiles_with_sorry(x), "output": _read_log(d / "check.log"), "rel": rel}

    sv = salvage(text, log_text, rel, comp, rd.limits.salvage_tries)
    rec: Json = {k: sv[k] for k in ("ok", "passes", "removed", "reason", "original_sha256")}
    rec["salvaged_sha256"] = hashlib.sha256(sv["text"].encode()).hexdigest()
    V.write_json(rd.raw / "salvage.json", {**rec, "text": sv["text"]})
    return sv, rec


def judge_salvaged(rd: Round, sv: Json) -> Json:
    """The salvaged text's verdict: refused when salvage replaced `solution`'s whole proof (`rule` and
    `main_replaced` say so), else judged like any outline."""
    mr = main_replaced(sv, rd.limits.main_max_lines)
    if not mr:
        return judge(rd, sv["text"], str((R.obj(sv, "verify")).get("output") or ""))
    return {
        "outcome": "degenerate_outline",
        "detail": mr["text"],
        "rule": "main_replaced",
        "main_replaced": {k: mr[k] for k in ("pass", "line", "error_line", "error")},
    }


def salvage_refusal(j: Json) -> Json:
    """What the salvage record says of a salvaged text that was not accepted as an outline."""
    refused: Json = {"outcome": j["outcome"], "detail": j["detail"]}
    if "main_replaced" in j:
        refused.update({k: j[k] for k in ("rule", "main_replaced")})
    return refused


def salvaged_detail(j: Json, sv: Json) -> str:
    """An accepted salvaged outline's detail: the outline's own, and what salvage did to get there."""
    n = len(sv["actions"])
    nr = len(sv["removed"])
    removed = f", {nr} declaration{'s' if nr != 1 else ''} removed" if sv["removed"] else ""
    return j["detail"] + f" after salvage ({n} block{'s' if n != 1 else ''} replaced by `sorry`" + removed + ")"


def keep_salvaged(rd: Round, text: str, salvaged: str) -> None:
    """An accepted salvaged outline replaces the model's file: the model's text kept as
    raw/solution.presalvage.lean, the salvaged one as raw/solution.lean and in the tree."""
    (rd.raw / "solution.presalvage.lean").write_text(text)
    (rd.raw / "solution.lean").write_text(salvaged)
    with suppress(OSError, ValueError):  # else the tree's file stays the model's (the records have it)
        safefs.write_text(rd.tree, rd.lf.sol, salvaged)


def check_outline_v7(rd: Round) -> Json:
    """The outline's round: the check, then (a file that compiles with `sorry` only, or does not compile and has no
    other refusal) the size limits, hidden `sorry`s, data defined as `sorry`, the gate; a file that does not compile
    is salvaged first. See the module's docstring."""
    lf, raw, lim = rd.lf, rd.raw, rd.limits
    plan = start_round(rd)
    model_text, unsafe = V.read_model_file(rd.tree, lf.sol)
    r = V.check(rd.ck, lf, rd.tree, raw, holes=False, neg=True, neg_aside=True)

    def done(res: Json) -> Json:
        res = {**res, "plan": plan}
        V.write_json(raw / "check.json", res)
        return res

    text = outline_text(rd, r, model_text, unsafe)
    if text is None:
        return done(r)  # the check's verdict stands
    base = _without_verdict(r)
    c = compile_with_sorry(rd, r, text)
    if V.compiles_with_sorry(c.v):
        return done({**base, "proved": False, **judge(rd, text, _read_log(c.log))})
    if c.v["outcome"] != "compile_error":  # e.g. `solution`'s type changed: nothing to salvage
        keep_log(rd, c)
        return done({**base, **c.v, "proved": False})
    sv, rec = run_salvage(rd, text, _read_log(c.log))
    if sv["ok"]:
        j = judge_salvaged(rd, sv)
        if j["outcome"] == "outline":
            keep_salvaged(rd, text, sv["text"])
            detail = salvaged_detail(j, sv)
            return done({**base, "proved": False, **j, "salvage": rec, "salvaged": True, "detail": detail})
        rec["refused"] = salvage_refusal(j)
    res = {**base, **c.v, "proved": False, "salvage": rec}
    sh = too_long(text, lim.max_lines, lim.max_holes) or shape(text, lim.main_max_lines, lim.helper_max_lines)
    if sh:
        res["shape"] = sh
    keep_log(rd, c)
    return done(res)


def check_round(rd: Round) -> Json:
    """A round's verdict: the outline's and the in-place task's rounds by their own rules, every other round by the
    check (with the holes' goals and the disproof file); then, unless the round ended its task, a scratch file of the
    tree that passes the full check (the scratch rescue)."""
    match rd.lf.role:
        case "skeleton":
            res = check_outline_v7(rd)
        case "rest":
            res = check_rest(rd)
        case "hole" | None:
            res = V.check(rd.ck, rd.lf, rd.tree, rd.raw, holes=True, neg=True)
    return V.scratch_rescue(rd.ck, rd.lf, rd.tree, rd.raw, res)
