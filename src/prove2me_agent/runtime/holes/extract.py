# SPDX-License-Identifier: Apache-2.0
"""An outline's steps, extracted in its round: the holes as lemmas of their own, falsified, closed by cheap tactics
where they can be, and the outline gate's decision on what is left.

`outline(...)` runs, for an outline that compiles with its `sorry`s:

1. **Extraction.** A stand-in copy of the outline is compiled; each hole Lean reached once in a theorem gets its
   statement (`holes.text`). Each statement becomes a hole leaf (`hole_leaf`: the outline's imports, scope lines,
   its definitions before the hole as a module of their own) and is compiled alone. A statement already proved in the
   ledger is reused; one proved in another context is checked here (`reuse`).
2. **Plausible** (`falsify`): Lean's `plausible` tests the statement on random values; a counterexample marks the
   step false and records it in the ledger. Statements it cannot sample (a `Type`/`Sort` binder, the reals) are
   skipped.
3. **The pre-pass** (`prepass`): one compile with the statement once per cheap tactic (rfl ... exact?, with the
   arithmetic, unfolding and Formalpedia variants), each under its own heartbeat limit and the whole under a CPU-time
   limit; then our full check of the first that closed it, whose proof goes into the ledger.
4. **The dry assembly**: the outline with each lemma applied in its hole's place must compile with `sorry` only; a
   lemma whose application does not elaborate is proved in place instead.
5. **The gate** (`gate`): the outline is refused when a step restates the theorem or one of its `∧` parts, or when
   fewer than `min_holes` steps are left that the pre-pass did not close; an outline whose every step the pre-pass
   closed is checked as a whole proof instead (`closed_outline`); and a step shown or claimed false before refuses it
   (`known_false`).

`outline` is those steps in order: `cut` (the stand-in copy's compile), `hole_step` per hole (steps 1 to 3, ending at
the first check that settles the step), `dry_assemble`, `manifest`, `decide`. A scaffold's features are asked at named
points of them, each one a function that does nothing for a scaffold that declares it off: `source_leaf` (a step
without a usable printed statement) and `source_switch` with `dry_tries` (a step whose application fails) for
`source_extract`, `hyp_refusal` (the last rule of `decide`) for `hyp_carry`.

The manifest (`outline.json`) records all of it. These are the research runtime's rules and records for scaffold
v22, unchanged; RULES.md (part "Runtime", "The outline") says why each is there.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, cast

from prove2me_agent.runtime import index as PI
from prove2me_agent.runtime import records as R
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.holes.ledger import Ledger
from prove2me_agent.runtime.index import Tactic, tactic_name
from prove2me_agent.runtime.scaffold import HypCarry, SourceExtract

Json = dict[str, Any]
BLOCK = "P2MHole"
DRY_TRIES = 3  # dry-assembly compiles before the remaining failures go in place

# The pre-pass's tactics, cheapest first; `exact?` last, and its "Try this" term is what is checked and kept.
PREPASS: tuple[Tactic, ...] = (
    "rfl",
    "trivial",
    "decide",
    "omega",
    "norm_num",
    "simp",
    "simp_all",
    "linarith",
    "positivity",
    "aesop",
    "exact?",
)
PREPASS_HEARTBEATS = {"exact?": 100000, "aesop": 100000, "plausible": 400000}  # Lean's maxHeartbeats (x1000)
PREPASS_HEARTBEATS_DEFAULT = 40000
# grind, nlinarith and try?, each after (or before) its kin
PREPASS_MORE_AFTER = {"linarith": "nlinarith", "aesop": "grind"}
PREPASS_MORE_BEFORE = {"exact?": "try?"}
PREPASS_HEARTBEATS_MORE = {"grind": 100000, "try?": 100000}
# CPU seconds per Lean process: the tactics' compile, the check of a winner, plausible; the imports a fixed allowance
PREPASS_BUDGET_S = 90
PREPASS_TRY_S = 60
PREPASS_CHECK_MIN_S = 20
PREPASS_IMPORT_CPU_S = 20
PREPASS_WALL_FACTOR = 4  # the wall-clock backstop: this many times the CPU budget, plus the imports' load
PREPASS_CPU_CHECKS = 3  # candidates checked at most
# the tactics' modules, added when the hole's file does not import all of Mathlib
PREPASS_IMPORTS = ("Mathlib.Tactic.NormNum", "Mathlib.Tactic.Linarith", "Mathlib.Tactic.Positivity", "Aesop")
PLAUSIBLE_S = 30
PLAUSIBLE_FOUND = "Found a counter-example!"
# The holes' statements are printed with their binder and numeral types, and their keys are in a namespace of their own.
D12_HEADER = "set_option pp.funBinderTypes true\nset_option pp.numericTypes true\n"
KEY_NS_D12 = "\0pp:funBinderTypes,numericTypes"
_NUM_ASC = re.compile(r"\((\d+) : [^()]+\)")
_FUN_TYPED = re.compile(r"fun((?: [\w'₀-₉]+)*) \(([\w'₀-₉ ]+) : [^()]+\)")


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def d12_copy(c: H.Copy) -> H.Copy:
    """The stand-in copy with D12_HEADER after the stand-in's header, the holes' positions moved down by its lines."""
    n = D12_HEADER.count("\n")
    lines = c.text.splitlines(True)
    at = c.after + c.inserted
    text = "".join(lines[:at]) + D12_HEADER + "".join(lines[at:])
    pos = [(ln + n if oln > c.after else ln, col) for (ln, col), (_, oln, _) in zip(c.copy_pos, c.holes, strict=False)]
    return H.Copy(text, list(c.holes), pos, c.inserted + n, c.after)


# ----------------------------------------------------------------------------- what extraction runs in Lean


class Build(Protocol):
    def __call__(self, lf: Json, text: str, out: Path) -> Json: ...


class Verify(Protocol):
    def __call__(self, lf: Json, text: str, out: Path) -> Json: ...


class TryBuild(Protocol):
    def __call__(self, lf: Json, text: str, out: Path, timeout: int, cpu_s: int | None) -> Json: ...


@dataclass(frozen=True)
class Ops:
    """What extraction needs from Lean (`check.outline.checker_ops` makes them from a Checker). Each returns a JSON
    object; `output` is Lake's output, `rel` the compiled file's path in it.

    build(lf, text, out)     compile `text` as the leaf's solution file (no type check)
    verify(lf, text, out)    our check without the scan: {"ok": fails only on sorryAx, "outcome", "output", "rel"}
    check(lf, text, out, timeout, cpu_s)   our full check: check.json's object
    skeleton(lf)             the leaf's skeleton text (`theorem solution <statement> := by sorry`), or None
    try_build(lf, text, out, timeout, cpu_s)   the pre-pass's compile: build's object plus "timed_out"
    """

    build: Build
    verify: Verify
    check: A.Checks
    skeleton: Callable[[Json], str | None]
    try_build: TryBuild


# ----------------------------------------------------------------------------- a hole as a leaf


def hole_leaf(
    lf: Json,
    text: str,
    cmd: int,
    h: H.Hole,
    cmds: list[H.Command],
    n: int,
    env: str,
    d12: bool = True,
    statement: H.Statement | None = None,
    public: bool = False,
) -> Json:
    """The hole as a leaf of its own: the outline's imports, scope lines and universes; its definitions before the
    hole as a module of their own (`extra_defs`); `theorem p2m_hole <sig>`. `statement`: the hole's statement by its
    source text instead of the extracted one; `public`: its context module drops `private` (both v23)."""
    st = statement or h.statement
    assert st is not None
    imports = H.imports_of(text)
    scope = H.scope_lines(text, cmd, cmds)
    ctx = H.context_text(text, cmd, cmds)
    if ctx and public:
        ctx = H.public_context(ctx)
    declared = {u for line in scope if line.startswith("universe ") for u in line.split()[1:]}
    levels = [u for u in st["levels"] if u not in declared]
    scope = scope + ([f"universe {' '.join(levels)}"] if levels else [])
    context = "\n".join(imports) + "\n" + "\n".join(scope) + "\n" + (ctx or "")
    key = H.statement_key(st["sig"], context, env + KEY_NS_D12 if d12 else env)
    extra: dict[str, str] = {}
    closure = list(lf["closure"])
    if ctx:
        cslug = f"{lf['slug']}_ctx{hashlib.sha256(H.normalise(ctx).encode()).hexdigest()[:8]}"
        extra[cslug] = ctx
        closure.append(cslug)
        imports = [*imports, f"Definitions.Def_{cslug}"]
    nl = str(lf.get("natural_language_statement") or "").strip()
    return {
        "id": lf["id"],
        "theorem_name": "p2m_hole",
        "slug": f"{lf['slug']}_h{key[:10]}",
        "closure": closure,
        "extra_defs": extra,
        "group": lf.get("group"),
        "preamble": "".join(f"import {m}\n" for m in dict.fromkeys(imports)) + "\n" + "\n".join(scope),
        "formal_statement": f"theorem p2m_hole {st['sig']} := by\n  sorry\n",
        "natural_language_statement": (
            f"One step of the proof of `{lf['theorem_name']}` (hole {h.index + 1} of {n}), cut out "
            "of an outline as a lemma of its own. The theorem it serves: " + nl[:1500]
        ),
        "title": f"hole {h.index + 1} of {n} of {lf['theorem_name']}",
        "hole": {
            "key": key,
            "sig_key": H.signature_key(st["sig"]),
            "sig": st["sig"],
            "levels": st["levels"],
            "drop": scope,
            "parent_leaf": lf.get("leaf") or lf["id"],
            "index": h.index,
            "of": n,
            **({"key_v": "d12"} if d12 else {}),
        },
        # the parent statement's pinned platform imports, which the hole's preamble (the outline's imports) carries
        # too; not part of the key, so a leaf without pins keeps its keys
        **({"platform_imports": lf["platform_imports"]} if lf.get("platform_imports") else {}),
    }


# ----------------------------------------------------------------------------- the pre-pass

_SOLUTION = re.compile(r"\btheorem\s+(?:_root_\.)?solution\b")


def with_more(tactics: tuple[Tactic, ...]) -> tuple[Tactic, ...]:
    """The tactics with nlinarith, grind and try? inserted beside their kin."""
    out: list[Tactic] = []
    for t in tactics:
        name = tactic_name(t)
        if name in PREPASS_MORE_BEFORE:
            out.append(PREPASS_MORE_BEFORE[name])
        out.append(t)
        if name in PREPASS_MORE_AFTER:
            out.append(PREPASS_MORE_AFTER[name])
    return tuple(dict.fromkeys(out))


def try_suggestion(msg: str) -> str | None:
    """`try?`'s first suggestion from its message ("Try this:\\n  [apply] t" or "Try these: ..."), or None."""
    m = re.search(r"Try (?:this|these):\s*(.*)", msg, re.S)
    if not m:
        return None
    items = re.split(r"(?m)^\s*\[apply\]\s*", m.group(1))
    return next((x.strip() for x in items if x.strip()), "") or None


def prepass_file(sk: str, tactics: tuple[Tactic, ...] = PREPASS) -> tuple[str, list[Json]] | None:
    """The pre-pass's file from a hole's skeleton: the statement once per tactic as an `example` under its own
    heartbeat limit, the tactics' modules added unless it imports Mathlib. Returns the text and per tactic
    {"tactic", "lines": (first, last)}; None when the skeleton has no such shape."""
    code = H.blank(sk)
    offs = H.sorry_offsets(sk)
    m = _SOLUTION.search(code)
    if not offs or not m or offs[-1] < m.end():
        return None
    head, decl, tail = sk[: m.start()], sk[m.start() : offs[-1]], sk[offs[-1] + len("sorry") :]
    # a doc comment right before `theorem solution` cannot stand before `set_option ... in example`: a plain comment
    d = re.search(r"/--((?:(?!-/).)*)-/\s*$", head, re.S)
    if d and not code[d.start() : d.start() + 3].strip():
        head = head[: d.start()] + "/-" + head[d.start() + 3 :]
    have = H.imports_of(sk)
    if "Mathlib" not in have:
        head = "".join(f"import {m}\n" for m in PREPASS_IMPORTS if m not in have) + head
    text = head
    rows: list[Json] = []
    for t in tactics:
        name, tac = t if isinstance(t, tuple) else (t, t)
        # any tactic name (a Formalpedia candidate's too) has a limit: the default unless the table names it
        more = PREPASS_HEARTBEATS_MORE.get(name, PREPASS_HEARTBEATS_DEFAULT)  # dispatch: ok (open tactic names)
        hb = PREPASS_HEARTBEATS.get(name, more)  # dispatch: ok (open tactic names)
        # `example`, not a named theorem: Lean keeps a declaration that failed, and `exact?` would offer it
        block = f"set_option maxHeartbeats {hb} in\n" + _SOLUTION.sub("example", decl, count=1) + tac + "\n\n"
        first = text.count("\n") + 1
        text += block
        rows.append({"tactic": name, "lines": (first, text.count("\n") - 1), **({"text": tac} if tac != name else {})})
    return text + tail.lstrip("\n"), rows


def prepass_closed(output: str, rel: str, rows: list[Json]) -> list[Json]:
    """The tactics whose statement has no error in Lake's output, in order, each with the text that replaces the
    skeleton's `sorry` (for `exact?` and `try?`, the suggestion; a success without one is not kept)."""
    msgs = H.messages(output, rel)
    out: list[Json] = []
    for r in rows:
        a, b = r["lines"]
        mine = [x for x in msgs if a <= x.line <= b]
        if any(x.sev == "error" for x in mine):
            continue
        body = r.get("text") or r["tactic"]
        if r["tactic"] == "try?":
            sug = next((s for x in mine if (s := try_suggestion(x.text))), None)
            if not sug:
                continue
            body = sug.replace("\n", "\n  ")
        elif str(r["tactic"]).endswith("?"):
            found = next((x.text.split("Try this:", 1)[1].strip() for x in mine if "Try this:" in x.text), None)
            sug = re.sub(r"^\[apply\]\s*", "", found or "").strip()  # newer Lean marks the suggestion
            if not sug:
                continue
            body = sug.replace("\n", "\n  ")
        out.append({"tactic": r["tactic"], "body": body})
    return out


def by_of(tactic: str) -> str:
    """The ledger's provenance of a pre-pass proof: `prepass:<tactic>`, or `formalpedia:<name>` for a candidate."""
    return tactic if tactic.startswith("formalpedia:") else f"prepass:{tactic}"


def prepass(
    hl: Json,
    sk: str,
    ops: Ops,
    led: Ledger,
    out: Path,
    task: str,
    clock: Callable[[], float],
    base_s: float | None,
    tactics: tuple[Tactic, ...] = PREPASS,
) -> Json:
    """The pre-pass on one extracted hole: {"by": tactic or None, "s", "base_s", "closed", "timed_out", "checked",
    "cpu"}. A checked proof goes into the ledger with `"by": "prepass:<tactic>"`."""
    t0 = clock()
    base = float(base_s or 0)
    res: Json = {"by": None, "s": 0.0, "base_s": base_s, "closed": [], "timed_out": False, "checked": []}
    f = prepass_file(sk, tactics)
    if f is None:
        res["skipped"] = "no skeleton shape"
        return res
    text, rows = f
    out.mkdir(parents=True, exist_ok=True)
    (out / "prepass.lean").write_text(text)
    res["cpu"] = True
    try_cpu = PREPASS_TRY_S + PREPASS_IMPORT_CPU_S
    b = ops.try_build(hl, text, out, round(PREPASS_WALL_FACTOR * try_cpu + base), try_cpu)
    res["timed_out"] = bool(b.get("timed_out"))
    cands = [] if res["timed_out"] else prepass_closed(b.get("output") or "", b.get("rel") or "", rows)
    res["closed"] = [c["tactic"] for c in cands]
    offs = H.sorry_offsets(sk)
    for c in cands:
        proof = sk[: offs[-1]] + c["body"] + sk[offs[-1] + len("sorry") :]
        cdir = out / f"check-{re.sub(r'[^A-Za-z0-9_-]', '', c['tactic'])}"
        if len(res["checked"]) >= PREPASS_CPU_CHECKS:
            break
        check_cpu = PREPASS_BUDGET_S - PREPASS_TRY_S + PREPASS_CHECK_MIN_S + PREPASS_IMPORT_CPU_S
        r = ops.check(hl, proof, cdir, round(PREPASS_WALL_FACTOR * check_cpu + 2 * base), check_cpu)
        res["checked"].append({"tactic": c["tactic"], "outcome": r.get("outcome")})
        if r.get("outcome") == "proved":
            res["by"] = c["tactic"]
            check = {k: r.get(k) for k in ("outcome", "axioms", "same_expr", "build_s", "env")}
            led.put_proof(
                hl["hole"]["key"],
                {"text": proof, "task": task, "by": by_of(c["tactic"]), "at": now(), "check": check},
            )
            break
    res["s"] = round(clock() - t0, 1)
    (out / "prepass.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
    return res


# ----------------------------------------------------------------------------- plausible

# Plausible has no sampler for a universe-polymorphic `Type`/`Sort` binder or for the reals: it only says "Failed to
# create a `testable` instance" there, so such a statement is not tried.
_UNTESTABLE = re.compile(r"\b(?:Type|Sort)\b|ℝ|ℂ|\bReal\b|\bComplex\b|√|ENNReal|NNReal|ℝ≥0|\bEReal\b|\bMeasure\b")


def untestable(sig: str) -> bool:
    return bool(_UNTESTABLE.search(sig or ""))


def falsify(hl: Json, sk: str, ops: Ops, out: Path, clock: Callable[[], float], base_s: float | None) -> Json:
    """`plausible` on one extracted hole: {"false", "counterexample", "s", "timed_out", "said"}. Never false on a
    timeout, an error of another kind or a missing instance."""
    t0 = clock()
    res: Json = {"false": False, "counterexample": None, "s": 0.0, "timed_out": False, "said": None}
    f = prepass_file(sk, (("plausible", "plausible"),))
    if f is None:
        res["skipped"] = "no skeleton shape"
        return res
    text, rows = f
    if "Mathlib" not in H.imports_of(text) and "Plausible" not in H.imports_of(text):
        text = "import Plausible\n" + text
        rows = [{**r, "lines": (r["lines"][0] + 1, r["lines"][1] + 1)} for r in rows]
    out.mkdir(parents=True, exist_ok=True)
    (out / "plausible.lean").write_text(text)
    pl_cpu = PLAUSIBLE_S + PREPASS_IMPORT_CPU_S
    b = ops.try_build(hl, text, out, round(PREPASS_WALL_FACTOR * pl_cpu + float(base_s or 0)), pl_cpu)
    res["timed_out"] = bool(b.get("timed_out"))
    if not res["timed_out"]:
        a, z = rows[0]["lines"]
        mine = [x for x in H.messages(b.get("output") or "", b.get("rel") or "") if a <= x.line <= z]
        res["said"] = mine[0].text[:300] if mine else None
        hit = next((x for x in mine if x.sev == "error" and PLAUSIBLE_FOUND in x.text), None)
        if hit:
            res.update(false=True, counterexample=hit.text[:2000])
    res["s"] = round(clock() - t0, 1)
    (out / "plausible.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
    return res


# ----------------------------------------------------------------------------- the pre-pass's variants

# Arithmetic holes: a power with a variable exponent in a statement over ℕ/ℤ gets one variant more: the power
# generalised to a variable, then `omega`/`nlinarith`.
_POW = re.compile(r"(?<![\w'.])(\d+|[A-Za-z_][\w'.]*|\([^()]*\))\s*\^\s*([A-Za-z_][\w'.]*|\((?:[^()]|\([^()]*\))*\))")
_REAL = re.compile(r"ℝ|ℂ|\bReal\b|\bComplex\b|√")


def denum(code: str) -> str:
    """Numeral ascriptions taken off (`(2 : ℕ)` -> `2`)."""
    return _NUM_ASC.sub(r"\1", code)


def arith_powers(sig: str) -> list[tuple[str, str]]:
    """(base, exponent) of the powers with a variable exponent in the statement, in order."""
    code = denum(H.normalise(sig))
    return [(m.group(1), m.group(2)) for m in _POW.finditer(code) if re.search(r"[A-Za-z_]", m.group(2))]


def arith_hole(sig: str) -> bool:
    """Div/mod/pow with a symbolic exponent over ℕ/ℤ."""
    pw = arith_powers(sig)
    code = denum(H.normalise(sig))
    return bool(pw) and not _REAL.search(code) and ("/" in code or "%" in code or any(b.isdigit() for b, _ in pw))


def prepass_tactics(sig: str) -> tuple[Tactic, ...]:
    """PREPASS, and for an arithmetic hole one variant before `exact?`."""
    if not arith_hole(sig):
        return PREPASS
    pw = arith_powers(sig)
    bases = [b for b, _ in pw if b.isdigit()] or [b for b, _ in pw]
    base = max(dict.fromkeys(bases), key=bases.count)
    names = {n for b, e in pw if b == base for n in re.findall(r"[A-Za-z_][\w']*", e)}
    if len(names) != 1:
        return PREPASS
    t = names.pop()
    pos = "pow_pos (by norm_num) _" if base.isdigit() else "by positivity"
    var = (
        "generalize",
        (
            f"(try simp only [pow_mul'] at *); have p2m_hB : 0 < {base} ^ {t} := ({pos}); "
            f"generalize {base} ^ {t} = B at *; first | omega | nlinarith [p2m_hB] | positivity"
        ),
    )
    return (*PREPASS[:-1], var, PREPASS[-1])


def unfold_tactics(sig: str) -> tuple[Tactic, ...]:
    """For a step whose conclusion is an equation (or `↔`), tactics that only unfold the head constant of a side."""
    groups, concl = H.split_signature(sig or "")
    if not concl:
        return ()
    vs, _ = _binders(groups, [])
    rel = _relation(_norm_expr(concl, [], True))
    if not rel or rel[1] not in ("=", "↔"):
        return ()
    out: list[Tactic] = []
    for side in (rel[0], rel[2]):
        m = re.match(r"([A-Za-z_][\w'.]*)\s+\S", side)
        if not m or m.group(1) in vs or m.group(1) in ("fun", "if", "let", "match", "show", "by", "do"):
            continue
        x = m.group(1)
        out += [
            (f"unfold {x}", f"(unfold {x}) <;> simp"),
            (f"simp [{x}]", f"simp [{x}]"),
            (f"unfold {x}; rfl", f"(unfold {x}) <;> rfl"),
        ]
    return tuple(dict.fromkeys(out))


def with_unfold(tactics: tuple[Tactic, ...], sig: str) -> tuple[Tactic, ...]:
    """The tactics with unfold_tactics before `exact?` (or at the end)."""
    extra = [t for t in unfold_tactics(sig) if t not in tactics]
    if not extra:
        return tuple(tactics)
    ts = list(tactics)
    at = next((k for k, t in enumerate(ts) if tactic_name(t) == "exact?"), len(ts))
    return tuple(ts[:at] + extra + ts[at:])


# ----------------------------------------------------------------------------- the gate

_RELS = (" = ", " ↔ ", " ≤ ", " < ", " ≥ ", " > ", " ≠ ")
_PROP = re.compile(r"[=≠<>≤≥↔∈∉∣⊆⊂¬∧∨]|^\s*(∀|∃)")
GATE_TEXT = (
    "Each step must be smaller than the theorem: a step may not restate the theorem or one of its `∧` parts "
    "with the same variables and hypotheses (one side rewritten or a definition unfolded is the same claim), "
    "and the outline needs at least {k} steps that simple tactics (rfl, simp, omega, linarith, exact?, ...) do "
    "not close. Split the proof into real steps, along the method the statement itself gives."
)
Relation = tuple[str, str, str]


def _depth_split(s: str, sep: str) -> list[str]:
    """`s` split at the top-level occurrences of `sep` (outside brackets)."""
    out: list[str] = []
    depth, start, i = 0, 0, 0
    while i < len(s):
        c = s[i]
        if c in "([{⦃⟨":
            depth += 1
        elif c in ")]}⦄⟩":
            depth -= 1
        elif depth == 0 and s.startswith(sep, i):
            out.append(s[start:i])
            start = i + len(sep)
            i = start
            continue
        i += 1
    return [x.strip() for x in [*out, s[start:]]]


def _outer_parens(s: str) -> str:
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        for i, c in enumerate(s):
            depth += c in "([{⦃⟨"
            depth -= c in ")]}⦄⟩"
            if depth == 0 and i < len(s) - 1:
                return s
        s = s[1:-1].strip()
    return s


def _norm_expr(s: str, ns: list[str], d12: bool = False) -> str:
    """An expression for comparison: layout, coercion arrows, numeral ascriptions, the leaf's namespace prefixes and
    outer parentheses gone; `d12`: `fun (x : T) =>` binder types too."""
    s = H.normalise(s).replace("↑", "")
    if d12:
        while m := _FUN_TYPED.search(s):
            s = s[: m.start()] + "fun" + m.group(1) + " " + m.group(2).strip() + s[m.end() :]
    s = re.sub(r"\((\d+) : [^()]+\)", r"\1", s)
    for n in sorted({x for full in ns for x in [full, *full.split(".")]}, key=len, reverse=True):
        s = re.sub(rf"(?<![\w'.]){re.escape(n)}\.", "", s)
    s = re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", s))
    return _outer_parens(s.strip())


def _binders(groups: list[str], ns: list[str]) -> tuple[dict[str, str], set[str]]:
    """(variables {name: type}, hypothesis types) of binder groups; instance binders aside."""
    vs: dict[str, str] = {}
    hs: set[str] = set()
    for g in groups:
        if g[0] == "[":
            continue
        inner = g[1:-1]
        parts = _depth_split(inner, " : ") if " : " in inner else [inner]
        if len(parts) < 2:
            continue
        names, ty = parts[0].split(), _norm_expr(" : ".join(parts[1:]), ns)
        if _PROP.search(ty):
            hs.add(ty)
        else:
            vs.update(dict.fromkeys(names, ty))
    return vs, hs


def _relation(c: str) -> Relation | None:
    if c.startswith(("∀", "∃", "fun ", "λ", "let ")):
        return None
    for op in _RELS:
        parts = _depth_split(c, op)
        if len(parts) == 2:
            return _outer_parens(parts[0]), op.strip(), _outer_parens(parts[1])
    return None


def leaf_claim(formal_statement: str) -> tuple[dict[str, str], set[str], str, list[str]] | None:
    """The leaf's (variables, hypotheses, conclusion, namespaces) from its formal statement, or None."""
    code = H.blank(formal_statement or "")
    ns = re.findall(r"(?m)^\s*namespace\s+(\S+)", code)
    m = re.search(r"\btheorem\s+[^\s(:{\[⦃]+", code)
    if not m:
        return None
    rest = code[m.end() :]
    k = rest.rfind(":=")
    groups, concl = H.split_signature(rest[:k] if k > 0 else rest)
    if not concl:
        return None
    vs, hs = _binders(groups, ns)
    return vs, hs, _norm_expr(concl, ns), ns


def _vars_in(s: str, names: dict[str, str]) -> set[str]:
    return {t for t in re.findall(r"(?<![\w'.])[\w']+", s) if t in names}


def _near(rh: Relation | None, rc: Relation | None, others: set[str], lv: dict[str, str]) -> bool:
    """The hole's `=`/`↔` shares one side (an application) with the theorem's part, its other side is a side of no
    other hole, and it mentions every variable of the theorem the part's other side mentions."""
    if not (rh and rc and rh[1] == rc[1] in ("=", "↔")):
        return False
    for a, b in ((rh[0], rh[2]), (rh[2], rh[0])):
        if (
            a in (rc[0], rc[2])
            and " " in a
            and b not in others
            and _vars_in(rc[2] if a == rc[0] else rc[0], lv) <= _vars_in(b, lv)
        ):
            return True
    return False


def _closed_by_prepass(rows: list[Json], index: int) -> bool:
    none: Json = {}
    r = next((x for x in rows if x.get("index") == index), none)
    return any(str(r.get(k) or "").startswith("prepass:") for k in ("reused", "by"))


def gate_text(k: int) -> str:
    return GATE_TEXT.format(k=k).replace("at least 1 steps", "at least one step")


def gate(formal_statement: str, rows: list[Json], min_holes: int) -> Json | None:
    """Why an outline is refused, or None: {"rule": "main_claim" | "too_few", "holes", "text"}. A step restates the
    claim when it binds no variable and assumes no hypothesis the theorem does not have, and its conclusion is the
    theorem's conclusion or a top-level `∧` part (either way round for `=`/`↔`), one direction (`≤`/`≥`) of such an
    equation, or a "near" match the pre-pass did not close. Then: fewer than `min_holes` steps the pre-pass did not
    close (now, or earlier: a proof in the ledger made by it)."""
    claim = leaf_claim(formal_statement)
    if claim:
        lv, lh, lc, ns = claim
        parts = [lc] + (_depth_split(lc, " ∧ ") if len(_depth_split(lc, " ∧ ")) > 1 else [])
        parts = [_outer_parens(x) for x in parts]
        concl: dict[int, tuple[list[str], str] | None] = {}
        for r in rows:
            if r.get("sig"):
                groups, c = H.split_signature(r["sig"])
                concl[r["index"]] = (groups, _norm_expr(c, ns, True)) if c else None
        sides = {i: {x for x in (_relation(v[1]) or ("", "", ""))[::2] if x} for i, v in concl.items() if v}
        bad: list[int] = []
        said: list[str] = []
        for i, v in concl.items():
            if not v:
                continue
            hv, hh = _binders(v[0], ns)
            if any(lv.get(n) != t for n, t in hv.items()) or not hh <= lh:
                continue
            others: set[str] = set[str]().union(*(sd for j, sd in sides.items() if j != i))
            rh = _relation(v[1])
            for c in parts:
                rc = _relation(c)
                same = v[1] == c or bool(
                    rh and rc and rh[1] == rc[1] in ("=", "↔") and (rh[2], rh[0]) == (rc[0], rc[2])
                )
                near = _near(rh, rc, others, lv)
                if near and not same and _closed_by_prepass(rows, i):
                    near = False  # closed by unfolding (or another pre-pass tactic): a definitional step
                half = bool(
                    rh
                    and rc
                    and rc[1] == "="
                    and rh[1] in ("≤", "≥")
                    and {rh[0], rh[2]} == {rc[0], rc[2]}
                    and rh[0] != rh[2]
                )
                if same or near or half:
                    bad.append(i)
                    line = next((r["line"] for r in rows if r["index"] == i), "?")
                    how = "is" if same else "is one direction of" if half and not near else "restates"
                    said.append(f"hole {i + 1} (line {line}): `{v[1][:300]}` {how} the theorem's claim `{c[:300]}`")
                    break
        if bad:
            return {
                "rule": "main_claim",
                "holes": bad,
                "text": "The outline was refused: " + "; ".join(said) + ". " + gate_text(min_holes),
            }
    real = [
        r["index"]
        for r in rows
        if not (str(r.get("reused") or "").startswith("prepass:") or str(r.get("by") or "").startswith("prepass:"))
    ]
    if len(real) < min_holes:
        closed = len(rows) - len(real)
        return {
            "rule": "too_few",
            "holes": real,
            "text": (
                f"The outline was refused: it has {len(rows)} `sorry` step{'s' if len(rows) != 1 else ''}"
                + (f", and simple tactics closed {closed} of them" if closed else "")
                + f"; {len(real)} real step{'s are' if len(real) != 1 else ' is'} left. "
                + gate_text(min_holes)
            ),
        }
    return None


# ----------------------------------------------------------------------------- the hypothesis carry (v23)

HYP_TEXT = (
    "A step must restate every hypothesis of the theorem on the variables it uses (and the equation of each local "
    "`set ... with` it uses): a step that drops one may be false even when the theorem is true. Missing: {missing}. "
    "Add each one to that lemma's binders, as the theorem states it, and change nothing else."
)
_SET_WITH = re.compile(
    r"(?<![\w'.])set\s+([^\W\d][\w'₀-₉]*)\s*(?::[^:=]*)?:=\s*(.+?)\s+with\s+←?\s*([^\W\d][\w'₀-₉]*)\s*$"
)
_HEAD_TOKEN = re.compile(r"^[(\s]*([^\s()]+)")


def _toks(s: str) -> set[str]:
    out: set[str] = set()
    for t in re.findall(r"(?<![\w'.])[^\W\d][\w'₀-₉]*(?:\.[\w'₀-₉]+)*", s):
        out |= {t, t.split(".")[0]}
    return out


def _groups(groups: list[str], ns: list[str]) -> list[tuple[str, str]]:
    """(name, normalised type) of each named binder (instance binders aside)."""
    out: list[tuple[str, str]] = []
    for g in groups:
        if g[0] == "[":
            continue
        inner = g[1:-1]
        parts = _depth_split(inner, " : ") if " : " in inner else [inner]
        if len(parts) < 2:
            continue
        ty = _norm_expr(" : ".join(parts[1:]), ns)
        out += [(n, ty) for n in parts[0].split()]
    return out


def leaf_hypotheses(formal_statement: str) -> tuple[list[tuple[str, str, set[str]]], list[str]]:
    """The theorem's hypotheses as (name, normalised type, the variables it is on), and its namespaces. A hypothesis is
    a binder whose type is a proposition (a relation, a connective, a quantifier), or one named `h...` whose type
    applies something to the theorem's variables."""
    code = H.blank(formal_statement or "")
    ns = re.findall(r"(?m)^\s*namespace\s+(\S+)", code)
    m = re.search(r"\btheorem\s+[^\s(:{\[⦃]+", code)
    if not m:
        return [], ns
    rest = code[m.end() :]
    k = rest.rfind(":=")
    groups, _ = H.split_signature(rest[:k] if k > 0 else rest)
    named = _groups(groups, ns)
    hyps: list[tuple[str, str]] = []
    var_names: set[str] = set()
    for n, ty in named:
        hm = _HEAD_TOKEN.match(ty)
        head = hm.group(1) if hm else ""
        if _PROP.search(ty) or (n.startswith("h") and head not in var_names and _toks(ty) & var_names):
            hyps.append((n, ty))
        else:
            var_names.add(n)
    return [(n, ty, _toks(ty) & var_names) for n, ty in hyps], ns


def set_equations(text: str) -> list[tuple[str, str, set[str]]]:
    """The outline's `set x := e with hx` lines as hypotheses (hx, `x = e`, {x})."""
    lines = H.blank(text).splitlines()
    out: list[tuple[str, str, set[str]]] = []
    for i, ln in enumerate(lines):
        if not re.match(r"\s*(?:·\s*)?set\s", ln):
            continue
        ind = len(ln) - len(ln.lstrip())
        cmd = [ln]
        for nxt in lines[i + 1 :]:  # its continuation lines: indented deeper
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= ind:
                break
            cmd.append(nxt)
        m = _SET_WITH.search(" ".join(x.strip() for x in cmd))
        if m:
            x, e, hx = m.groups()
            out.append((hx, H.normalise(f"{x} = {e}"), {x}))
    return out


def hyp_missing(hyps: list[tuple[str, str, set[str]]], sig: str, ns: list[str]) -> list[tuple[str, str]]:
    """The hypotheses a lemma statement `sig` drops: on variables it binds (by name), and neither restated (the same
    type, each `∧` part of it, or a binder of the same name) nor assumed after its colon (`... → `); the conclusion
    itself does not carry it."""
    groups, concl = H.split_signature(sig)
    own = _groups(groups, ns)
    names = {n for n, _ in own}
    types = {ty for _, ty in own}
    concl_n = _norm_expr(concl, ns) if concl else ""
    out: list[tuple[str, str]] = []
    for n, ty, on in hyps:
        if not on or not on <= names or n in names:
            continue
        t = _norm_expr(ty, ns)
        parts = [_outer_parens(x) for x in _depth_split(t, " ∧ ")]
        assumed = bool(t) and any(f"{x} →" in concl_n for x in (t, f"({t})"))  # an antecedent, not the conclusion
        if t in types or all(p in types for p in parts) or assumed:
            continue
        out.append((n, ty))
    return out


def hyp_carry(cfg: HypCarry, formal_statement: str, text: str, rows: list[Json], seen: list[str]) -> Json | None:
    """Why the outline goes back for a fix round (`hyp_carry`), or None: an open lemma step drops a hypothesis of the
    theorem (or of a `set ... with`) on its variables. `seen`: the outline texts this task was already sent back for;
    a new text is sent back only while fewer than `cfg.texts` were (so the check never ends a task by itself)."""
    hyps, ns = leaf_hypotheses(formal_statement)
    hyps += set_equations(text)
    if not hyps:
        return None
    bad: list[tuple[int, str, str]] = []
    for r in rows:
        if r.get("kind") != "lemma" or r.get("status") != "open" or not r.get("sig"):
            continue
        bad += [(int(r["index"]), n, ty) for n, ty in hyp_missing(hyps, str(r["sig"]), ns)]
    if not bad:
        return None
    sha = hashlib.sha256(text.encode()).hexdigest()
    if sha not in seen and len(seen) >= cfg.texts:
        return None
    shown = "; ".join(f"step {i + 1}: `{n} : {ty}`" for i, n, ty in bad[: cfg.shown])
    more = f" (and {len(bad) - cfg.shown} more)" if len(bad) > cfg.shown else ""
    return {
        "rule": "hyp_carry",
        "holes": sorted({i for i, _, _ in bad}),
        "missing": [{"index": i, "name": n, "type": ty} for i, n, ty in bad],
        "text": HYP_TEXT.format(missing=shown + more),
        "text_sha256": sha,
    }


def known_false(led: Ledger, rows: list[Json], task: str) -> Json | None:
    """Why an outline is refused when one of its lemma steps is a statement shown false before (an accepted disproof
    or plausible's counterexample) or claimed false by a hole task's exit, or None. This outline's own plausible run
    does not count."""
    bad: list[int] = []
    said: list[str] = []
    for r in rows:
        if r.get("kind") != "lemma" or not r.get("key"):
            continue
        att = sorted(
            (a for a in led.attempts(r["key"]) if a.get("task") != f"{task}-plausible" and not a.get("free_retry")),
            key=lambda a: str(a.get("at") or ""),
        )
        f = next((a for a in att if a.get("failure") == "false"), None)
        c = next((a for a in att if a.get("claimed_false")), None)
        if not (f or c):
            continue
        bad.append(r["index"])
        if f:
            ev = f.get("counterexample") or ("its negation was proved" if f.get("disproof_text") else "")
            how = "shown false by plausible" if f.get("by") == "plausible" else "disproved by its task"
        else:
            assert c is not None
            cf: Json = R.obj(c, "claimed_false")
            ev = cf.get("counterexample") or ""
            how = "claimed false by its task (not verified): " + str(cf.get("claim") or "")[:300]
        said.append(
            f"step {r['index'] + 1} (line {r.get('line', '?')}) is exactly a statement an earlier task {how}"
            + (f"; counterexample: {str(ev).strip()[:300]}" if ev else "")
        )
    if not bad:
        return None
    return {
        "rule": "known_false",
        "holes": bad,
        "text": "The outline was refused: "
        + "; ".join(said)
        + ". Change those steps (add the hypothesis they lack, restrict them to the case the proof uses, or take "
        "another route); a step with exactly the same statement is refused again.",
    }


def all_closed(m: Json) -> bool:
    """The gate refused the outline only as `too_few` with no real step left, every hole an extracted lemma the
    pre-pass closed, none in place."""
    g: Json = R.obj(m, "rejected")
    return (
        g.get("rule") == "too_few" and not g.get("holes") and m["n"] > 0 and not m["inplace"] and m["lemmas"] == m["n"]
    )


def closed_outline(lf: Json, m: Json, led: Ledger, ops: Ops, out: Path) -> tuple[Json | None, Json]:
    """An outline whose every hole the pre-pass closed is, with those proofs, a whole proof: the assembly and our
    full check now (nothing recorded in the ledger). Returns (the refusal, the record): no refusal when the check
    proves the leaf, else the gate's refusal as before with why (`assembly`)."""
    g: Json = m["rejected"]
    try:
        text, _, r = A.assembly_check(lf, m, led, ops.check, out)
    except ValueError as e:
        text, r = None, {"outcome": "not_ready", "detail": str(e)}
    rec: Json = {
        "check_outcome": r.get("outcome"),
        "detail": (r.get("detail") or "")[:500] or None,
        "axioms": r.get("axioms"),
        "same_expr": r.get("same_expr"),
        "at": now(),
        "text_sha256": hashlib.sha256(text.encode()).hexdigest() if text is not None else None,
    }
    if r.get("outcome") == "proved":
        return None, {**rec, "waived": g["rule"]}
    return {**g, "assembly": rec}, rec


# ----------------------------------------------------------------------------- reuse


def _ctx_imports(hl: Json) -> list[str]:
    return [f"Definitions.Def_{k}" for k in (R.obj(hl, "extra_defs"))]


def _decl_names(text: str) -> set[str]:
    return {c.name.split(".")[-1] for c in H.commands(text) if c.name}


def reuse_texts(text: str, other: Json, hl: Json) -> list[tuple[str, str]]:
    """The other hole's proof file as candidates for this hole: `moved` (its context imports replaced by this
    hole's), then `pasted` (with the other context's declarations this context lacks pasted after the imports)."""
    body = A.without_context_imports(text, other) if other else text
    mine = _ctx_imports(hl)
    ims = list(H.IMPORT.finditer(H.blank(body)))
    at = ims[-1].end() + 1 if ims else 0
    have = set(H.imports_of(body))
    add = "".join(f"import {m}\n" for m in mine if m not in have)
    moved = body[:at] + add + body[at:]
    out = [(moved, "moved")]
    have_names: set[str] = set()
    for t in (R.obj(hl, "extra_defs")).values():
        have_names |= _decl_names(str(t))
    have_names |= _decl_names(body)
    paste: list[str] = []
    for ctx in (R.obj(other, "extra_defs")).values():
        for c in H.commands(str(ctx)):
            if c.kind in ("theorem", "def", "other") and c.name and c.name.split(".")[-1] not in have_names:
                paste.append(str(ctx)[c.start : c.end].rstrip() + "\n")
                have_names.add(c.name.split(".")[-1])
    if paste:
        mi = list(H.IMPORT.finditer(H.blank(moved)))
        at2 = mi[-1].end() + 1 if mi else 0
        out.append((moved[:at2] + "\n" + "\n".join(paste) + "\n" + moved[at2:], "pasted"))
    return out


def reuse(hl: Json, led: Ledger, ops: Ops, out: Path, task: str) -> bool:
    """A proof of the same statement made in another context, moved into this one and checked here: on success it is
    this key's proof."""
    hk = hl["hole"]
    for other in led.same_statement(hk["sig_key"]):
        if other == hk["key"]:
            continue
        p = led.proof(other)
        if not p:
            continue
        for k, (text, how) in enumerate(reuse_texts(p["text"], R.obj((led.statement(other) or {}), "leaf"), hl)):
            r = ops.check(hl, text, out if k == 0 else out.with_name(out.name + f"-{how}"))
            if r.get("outcome") == "proved":
                check = {x: r.get(x) for x in ("outcome", "axioms", "build_s", "env")}
                led.put_proof(
                    hk["key"],
                    {
                        **p,
                        "text": text,
                        "reused_from": other,
                        "task": task,
                        "at": now(),
                        "reuse_how": how,
                        "check": check,
                    },
                )
                return True
    return False


# ----------------------------------------------------------------------------- the outline


def unfaithful(row: Json) -> None:
    """A step extracted as a lemma whose application then did not elaborate in the outline was extracted
    unfaithfully: whatever closed it closed another statement. The step stays open for the in-place task, the closure
    kept apart as `unfaithful`."""
    if row.get("status") not in ("proved", "false"):
        return
    row["unfaithful"] = {"status": row["status"], **{k: row.pop(k) for k in ("reused", "by") if k in row}}
    row["status"] = "open"


@dataclass(frozen=True, kw_only=True)
class RoundAt:
    """Where an outline's extraction runs: in round `round` of its task (None: at the task's end, after its rounds),
    and whether a fix round can follow (`last`: none can)."""

    round: int | None
    last: bool


@dataclass(frozen=True, kw_only=True)
class Outline:
    """One outline's extraction: its leaf (`leaf.json`), Lean, the ledger, the index, where its files go, and the
    round it runs in (`round_at`; None outside a task's rounds)."""

    lf: Json
    ops: Ops
    led: Ledger
    index: PI.Index
    out: Path  # raw/<task>/outline
    trial: str
    gen: int
    task: str
    min_holes: int
    clock: Callable[[], float]
    source: SourceExtract | None = None  # v23: a hole that does not round-trip is cut out by its source text
    hyp_carry: HypCarry | None = None  # v23: each lemma restates the leaf's hypotheses on its variables
    round_at: RoundAt | None = None


def verify_alone(o: Outline, hl: Json, lf: Json, row: Json, tag: str) -> tuple[Json, str | None, Json]:
    """The hole leaf with the index's imports, its skeleton, and our compile of it alone (without the imports when
    they broke it): (leaf, skeleton, verdict)."""
    hl = o.index.enrich_hole(hl, lf, own_paper=True, plain_only=True)
    row["formalpedia"] = PI.hole_stats(hl.get("fp"))
    sk = o.ops.skeleton(hl)
    v: Json = o.ops.verify(hl, sk, o.out / tag) if sk else {"ok": False, "outcome": "no skeleton"}
    if not v["ok"] and (R.obj(hl, "fp")).get("imports"):
        hl = PI.without_fp(hl, f"the statement with its imports did not compile ({v['outcome']})")
        row["formalpedia"] = PI.hole_stats(hl["fp"])
        sk = o.ops.skeleton(hl)
        v = o.ops.verify(hl, sk, o.out / f"{tag}-noimports") if sk else {"ok": False, "outcome": "no skeleton"}
    return hl, sk, v


def source_leaf(
    o: Outline, text: str, i: int, h: H.Hole, cmds: list[H.Command], n: int, row: Json, why: str
) -> tuple[Json, str, Json] | None:
    """v23: the hole cut out by its source text (`text.source_signature`), its context made public, when the
    extracted statement failed (`why`): (leaf, skeleton, verdict) when it compiles alone, else None. The row records
    the try (`source`)."""
    if o.source is None:
        return None
    src = H.source_signature(text, cmds, i, h.offset)
    if src is None or (row.get("sig") and H.normalise(src) == H.normalise(str(row["sig"]))):
        return None
    st: H.Statement = {"cmd": "theorem", "levels": [], "sig": src}
    hl = hole_leaf(o.lf, text, i, h, cmds, n, o.led.env, statement=st, public=o.source.strip_private)
    hl, sk, v = verify_alone(o, hl, o.lf, row, f"hole{h.index + 1:02d}-source")
    row["source"] = {"why": why, "sig": src, "ok": bool(v["ok"] and sk is not None), "outcome": v.get("outcome")}
    if not v["ok"] or sk is None:
        return None
    return hl, sk, v


def _lemma_row(o: Outline, row: Json, hl: Json, h: H.Hole) -> None:
    """The row as a lemma step of `hl`, its statement in the ledger."""
    hk = hl["hole"]
    row.update(
        kind="lemma",
        leaf=hl,
        key=hk["key"],
        sig=hk["sig"],
        levels=hk["levels"],
        block=f"{BLOCK}{h.index + 1:02d}_{hk['key'][:8]}",
    )
    _put_statement(o, hl)


def source_switch(
    o: Outline, text: str, cmds: list[H.Command], found: list[H.Hole], n: int, row: Json, why: str
) -> bool:
    """v23: a lemma step whose application does not elaborate becomes the step by its source text (never tried for
    it yet) when that compiles alone: its row a lemma of the new statement, open (a proof of the old statement proved
    another claim, kept apart as `unfaithful`). False: it goes in place."""
    if o.source is None or row.get("source"):
        return False
    h = next(x for x in found if x.index == row["index"])
    i = H.enclosing(cmds, h.offset)
    if i is None:
        return False
    alt = source_leaf(o, text, i, h, cmds, n, row, why)
    if alt is None:
        return False
    unfaithful(row)
    _lemma_row(o, row, alt[0], h)
    row.update(kind="lemma", status="open", why=None)
    if pf := o.led.proof(row["key"]):
        row.update(status="proved", reused="ledger", **({"by": pf["by"]} if pf.get("by") else {}))
    return True


HYP_CARRY_JSON = "hyp_carry.json"  # the hypothesis carry's record, in the outline's folder (raw/outline)


def hyp_accepted(out: Path, n: object) -> bool:
    """The hypothesis carry accepted round n's outline text instead of sending it back (out/hyp_carry.json's
    `accepted`): resubmitted unchanged, or in the last round. False without a record or a round number."""
    if not isinstance(n, int):
        return False
    try:
        rec: object = json.loads((out / HYP_CARRY_JSON).read_text())
    except (OSError, ValueError):
        return False
    acc = R.arr(cast(Json, rec), "accepted") if isinstance(rec, dict) else []
    return any(isinstance(x, dict) and cast(Json, x).get("round") == n for x in acc)


def hyp_round(o: Outline, text: str, rows: list[Json]) -> Json | None:
    """The hypothesis carry with the task's own record of the texts it sent back (out/hyp_carry.json: their sha256s,
    the round each went back in and what it dropped, for the task end's rule lines). It sends a text back for a fix
    round only: a text it sent back in an earlier round and the model resubmitted unchanged (the model kept its
    statements; the round engine would end the task as making no progress), and any text in the task's last round or
    at its end (no fix round is left), are accepted instead, each noted in the record (`accepted`), so the carry
    never ends a task by itself."""
    assert o.hyp_carry is not None
    f = o.out / HYP_CARRY_JSON
    try:
        rec: Json = json.loads(f.read_text()) if f.exists() else {}
    except (OSError, ValueError):
        rec = {}
    seen = [str(x) for x in R.arr(rec, "texts")]
    rej = hyp_carry(o.hyp_carry, str(o.lf.get("formal_statement") or ""), text, rows, seen)
    if rej is None:
        return None
    sha = str(rej["text_sha256"])
    at = o.round_at
    what = {k: rej[k] for k in ("text_sha256", "holes", "missing")}
    sent_in = next((x.get("round") for x in R.arr(rec, "sent") if x.get("text_sha256") == sha), None)
    resubmitted = at is not None and at.round is not None and isinstance(sent_in, int) and sent_in < at.round
    if at is not None and (at.last or resubmitted):
        accepted = [x for x in R.arr(rec, "accepted") if x.get("text_sha256") != sha]
        accepted.append({**what, "round": at.round, "last": at.last, "resubmitted": sha in seen})
        f.write_text(json.dumps({**rec, "texts": seen, "accepted": accepted}) + "\n")
        return None
    if sha not in seen:
        sent = [*R.arr(rec, "sent"), {**what, "round": at.round if at is not None else None}]
        f.write_text(json.dumps({**rec, "texts": [*seen, sha], "sent": sent}) + "\n")
    return rej


@dataclass(frozen=True, kw_only=True)
class Cut:
    """An outline as extraction reads it: its text, its commands, and its holes as the stand-in copy's compile saw
    them."""

    text: str
    cmds: list[H.Command]
    found: list[H.Hole]

    @property
    def n(self) -> int:
        return len(self.found)


@dataclass(frozen=True)
class Alone:
    """A step as a statement that compiles alone: its hole leaf, its skeleton and our compile's verdict."""

    hl: Json
    sk: str
    v: Json


# What extraction made of one hole (`hole_step`). The row holds the same as `kind`, `status` and `reused`.
Fate = Literal["inplace", "ledger", "elsewhere", "false", "closed", "open"]


def cut(o: Outline, text: str) -> Cut:
    """Step 1's compile: the stand-in copy (kept as out/extract_copy.lean) built, and each hole as Lean saw it."""
    copy = d12_copy(H.standin_copy(text))
    (o.out / "extract_copy.lean").write_text(copy.text)
    b = o.ops.build(o.lf, copy.text, o.out)
    return Cut(text=text, cmds=H.commands(text), found=H.extracted(b["output"], b["rel"], copy))


def _new_row(h: H.Hole) -> Json:
    """A hole's row before anything is known of it: proved in place, open."""
    return {
        "index": h.index,
        "line": h.line,
        "offset": h.offset,
        "position": h.position,
        "why": h.why,
        "goal": h.goal,
        "kind": "inplace",
        "status": "open",
    }


def _statement_row(o: Outline, row: Json, hl: Json, h: H.Hole) -> bool:
    """The row's statement (key, sig, levels, block) from the hole leaf. True when the ledger holds its proof
    already: the row is a proved lemma step, and nothing more is run for it."""
    hk = hl["hole"]
    row.update(key=hk["key"], sig=hk["sig"], levels=hk["levels"], block=f"{BLOCK}{h.index + 1:02d}_{hk['key'][:8]}")
    pf = o.led.proof(hk["key"])
    if not pf:
        return False
    row.update(kind="lemma", status="proved", leaf=hl, reused="ledger", **({"by": pf["by"]} if pf.get("by") else {}))
    return True


def _printed_alone(o: Outline, x: Cut, i: int, h: H.Hole, row: Json) -> Alone | Literal["ledger"] | None:
    """The step by the statement Lean printed for it, compiled alone. None when it does not compile alone (the row's
    `why` says so)."""
    hl = hole_leaf(o.lf, x.text, i, h, x.cmds, x.n, o.led.env)
    if _statement_row(o, row, hl, h):
        return "ledger"
    hl, sk, v = verify_alone(o, hl, o.lf, row, f"hole{h.index + 1:02d}")
    if not v["ok"] or sk is None:
        row["why"] = f"the statement does not compile alone ({v['outcome']})"
        return None
    return Alone(hl, sk, v)


def _source_alone(o: Outline, x: Cut, i: int, h: H.Hole, row: Json, why: str) -> Alone | Literal["inplace", "ledger"]:
    """v23 (`source_extract`): the step by its source text, when the printed statement failed (`why`). A scaffold
    that declares the feature off tries nothing (`source_leaf`), and the step stays in place."""
    alt = source_leaf(o, x.text, i, h, x.cmds, x.n, row, why)
    if alt is None:
        return "inplace"
    hl, sk, v = alt
    row["why"] = None
    if _statement_row(o, row, hl, h):
        return "ledger"
    return Alone(hl, sk, v)


def _alone(o: Outline, x: Cut, h: H.Hole, row: Json) -> Alone | Literal["inplace", "ledger"]:
    """The step as a statement that compiles alone: the one Lean printed, else (v23) the one its source text gives.
    "inplace" when there is none (the row's `why`), "ledger" when the ledger holds its proof already."""
    i = H.enclosing(x.cmds, h.offset)
    if not h.extracted:
        # a hole reached once whose goal gave no usable statement may still be cut out by its source text
        if i is None or h.position is None or x.cmds[i].kind != "theorem":
            return "inplace"
        return _source_alone(o, x, i, h, row, str(h.why))
    if i is None or x.cmds[i].kind not in ("theorem", "example"):
        row["why"] = "in a definition, not a theorem"
        return "inplace"
    printed = _printed_alone(o, x, i, h, row)
    if printed is None:
        return _source_alone(o, x, i, h, row, row["why"])
    return printed


def _put_statement(o: Outline, hl: Json) -> None:
    """The hole leaf's statement in the ledger (written once: a statement seen before keeps its first record)."""
    hk = hl["hole"]
    o.led.put_statement(
        hk["key"],
        {
            "key": hk["key"],
            "sig_key": hk["sig_key"],
            "sig": hk["sig"],
            "env": o.led.env,
            "leaf": hl,
            "first_seen": {"trial": o.trial, "task": o.task, "gen": o.gen},
            "at": now(),
            "key_v": "d12",
        },
    )


def _reused_elsewhere(o: Outline, h: H.Hole, row: Json, a: Alone) -> bool:
    """A proof of the same statement in another context, checked here (`reuse`): the row proved by it."""
    if not reuse(a.hl, o.led, o.ops, o.out / f"hole{h.index + 1:02d}-reuse", o.task):
        return False
    pf = o.led.proof(a.hl["hole"]["key"]) or {}
    row.update(status="proved", reused="same statement elsewhere", **({"by": pf["by"]} if pf.get("by") else {}))
    return True


def _falsified(o: Outline, h: H.Hole, row: Json, a: Alone) -> bool:
    """Step 2, plausible (the row's `plausible`): True when it found a counterexample, with the row false and the
    attempt in the ledger. A statement it cannot sample is skipped, one proved elsewhere (an exact Formalpedia
    match) is not tested."""
    hk = a.hl["hole"]
    gated = bool((R.obj(a.hl, "fp")).get("exact"))  # proved elsewhere: no falsification
    if untestable(hk["sig"]):
        row["plausible"] = {
            "false": False,
            "counterexample": None,
            "s": 0.0,
            "timed_out": False,
            "said": None,
            "skipped": "untestable",
        }
        return False
    if gated:
        return False
    fz = falsify(a.hl, a.sk, o.ops, o.out / f"hole{h.index + 1:02d}-plausible", o.clock, a.v.get("build_s"))
    row["plausible"] = fz
    if not fz["false"]:
        return False
    row["status"] = "false"
    o.led.add_attempt(
        hk["key"],
        f"{o.task}-plausible",
        {
            "task": f"{o.task}-plausible",
            "trial": o.trial,
            "gen": o.gen,
            "outcome": "disproved",
            "failure": "false",
            "by": "plausible",
            "counterexample": fz["counterexample"],
            "model": None,
            "at": now(),
        },
    )
    return True


def _prepassed(o: Outline, h: H.Hole, row: Json, a: Alone) -> bool:
    """Step 3, the pre-pass (the row's `prepass`): True when a cheap tactic closed the step, the row proved by it."""
    sig = a.hl["hole"]["sig"]
    tacs = with_unfold(PI.with_candidates(with_more(prepass_tactics(sig)), a.hl.get("fp")), sig)
    out = o.out / f"hole{h.index + 1:02d}-prepass"
    pp = prepass(a.hl, a.sk, o.ops, o.led, out, o.task, o.clock, a.v.get("build_s"), tacs)
    row["prepass"] = pp
    if not pp["by"]:
        return False
    row.update(status="proved", reused=by_of(pp["by"]))
    return True


def hole_step(o: Outline, x: Cut, h: H.Hole) -> tuple[Json, Fate]:
    """One hole through steps 1 to 3: its row for the manifest, and what became of it. Each check that settles the
    step ends it: no statement that compiles alone (in place), a proof in the ledger, a proof of the same statement
    elsewhere, a counterexample, the pre-pass; a step none of them settles is an open lemma."""
    row = _new_row(h)
    a = _alone(o, x, h, row)
    if not isinstance(a, Alone):
        return row, a
    row.update(kind="lemma", leaf=a.hl)
    _put_statement(o, a.hl)
    if _reused_elsewhere(o, h, row, a):
        return row, "elsewhere"
    if _falsified(o, h, row, a):
        return row, "false"
    if _prepassed(o, h, row, a):
        return row, "closed"
    return row, "open"


def dry_tries(source: SourceExtract | None) -> int:
    """The dry assembly's compiles before the steps still failing go in place; v23 (`source_extract`): one more, for
    the steps switched to their source text."""
    return DRY_TRIES + (1 if source is not None else 0)


def _dry_hole(r: Json) -> H.DryHole:
    return {
        "offset": r["offset"],
        "block": r["block"],
        "sig": r["sig"],
        "levels": R.arr(r, "levels"),
        "position": r["position"],
    }


def _applications_failed(o: Outline, x: Cut, lemmas: list[Json], dry: str, v: Json) -> None:
    """The lemma steps whose block or application Lean's errors point at (all of them when it points at none) leave
    the dry assembly: tried again by their source text (v23, `source_switch`), else proved in place."""
    bad = H.failed_blocks(v.get("output") or "", v.get("rel") or "", dry, [r["block"] for r in lemmas])
    if not bad:
        bad = {r["block"] for r in lemmas}
    for r in lemmas:
        if r["block"] in bad:
            why = f"its application does not elaborate in the outline ({v['outcome']})"
            if source_switch(o, x.text, x.cmds, x.found, x.n, r, why):
                continue
            r.update(kind="inplace", why=why)
            unfaithful(r)


def dry_assemble(o: Outline, x: Cut, rows: list[Json]) -> tuple[str, int]:
    """Step 4: the outline with each lemma step applied in its hole's place, compiled until it verifies with the
    steps that are left: (the text the in-place task starts from, the lemma steps in it). A step that fails moves
    in place (its row changed here); without a lemma step left, or without a compile that verifies, the text is the
    outline's own."""
    lemmas = [r for r in rows if r["kind"] == "lemma"]
    for k in range(dry_tries(o.source)):
        if not lemmas:
            return x.text, 0
        dry = H.dry_assembly(x.text, [_dry_hole(r) for r in lemmas])
        v = o.ops.verify(o.lf, dry, o.out / f"dry{k + 1}")
        if v["ok"]:
            return dry, len(lemmas)
        _applications_failed(o, x, lemmas, dry, v)
        lemmas = [r for r in lemmas if r["kind"] == "lemma"]
    for r in lemmas:
        r.update(kind="inplace", why="the dry assembly did not verify")
        unfaithful(r)
    return x.text, 0


def manifest(o: Outline, x: Cut, rows: list[Json], base: str, lemmas: int) -> Json:
    """The manifest of an extraction, before the gate: the outline, its rows and the counts over them."""
    lf = o.lf
    pps: list[Json] = [r["prepass"] for r in rows if r.get("prepass") and not r.get("unfaithful")]
    by_count = {t: sum(1 for p in pps if p["by"] == t) for t in dict.fromkeys(p["by"] for p in pps if p["by"])}
    m: Json = {
        "v": 1,
        "trial": o.trial,
        "leaf": lf.get("leaf") or lf["id"],
        "task": o.task,
        "gen": o.gen,
        "env": o.led.env,
        "slug": lf["slug"],
        "outline_sha256": hashlib.sha256(x.text.encode()).hexdigest(),
        "outline": x.text,
        "base": base,
        "holes": rows,
        "n": x.n,
        "lemmas": lemmas,
        "inplace": sum(r["kind"] == "inplace" for r in rows),
        "at": now(),
        "prepass": {
            "tried": len(pps),
            "closed": sum(1 for p in pps if p["by"]),
            "s": round(sum(p["s"] for p in pps), 1),
            "by": by_count,
        },
        "spec": {},
    }
    if any(r.get("unfaithful") for r in rows):  # kept apart, not "closed"
        m["prepass"]["unfaithful"] = sum(1 for r in rows if r.get("unfaithful"))
    m["formalpedia"] = PI.manifest_stats(rows)
    if (R.obj(lf, "fp")).get("imports"):  # the outline's own imports (an assembly needs their stubs)
        m["fp"] = {k: v for k, v in lf["fp"].items() if k != "prompt"}
    if lf.get("platform_imports"):  # the statement's pinned imports (never dropped from an assembly)
        m["platform_imports"] = lf["platform_imports"]
    fzs: list[Json] = [r["plausible"] for r in rows if r.get("plausible")]
    if fzs:
        m["plausible"] = {
            "tried": len(fzs),
            "false": sum(1 for f in fzs if f["false"]),
            "s": round(sum(f["s"] for f in fzs), 1),
        }
    return m


def hyp_refusal(o: Outline, text: str, rows: list[Json], so_far: Json | None) -> Json | None:
    """v23 (`hyp_carry`): a lemma that drops a leaf hypothesis sends the outline back (`hyp_round`). `so_far`,
    unchanged, for an outline refused already and for a scaffold that declares no carry."""
    if so_far or o.hyp_carry is None:
        return so_far
    return hyp_round(o, text, rows)


def decide(o: Outline, x: Cut, m: Json) -> None:
    """Step 5: why the outline is refused (the manifest's `rejected`, None when it is not), each rule asked only
    while none before it refused: the gate (or, every step closed, the outline checked as a whole proof:
    `all_closed`), a step shown or claimed false before, the hypothesis carry."""
    rows: list[Json] = m["holes"]
    if o.min_holes:
        m["rejected"] = gate(str(o.lf.get("formal_statement") or ""), rows, o.min_holes)
        if all_closed(m):  # the outline and the pre-pass's proofs are a proof
            m["rejected"], m["all_closed"] = closed_outline(o.lf, m, o.led, o.ops, o.out / "assembly")
    if not m.get("rejected"):  # a statement shown or claimed false before
        m["rejected"] = known_false(o.led, rows, o.task)
    m["rejected"] = hyp_refusal(o, x.text, rows, m["rejected"])


def outline(o: Outline, text: str) -> Json:
    """The holes of an outline that compiles with them, extracted, falsified, pre-passed and assembled dry, and the
    gate's decision (`rejected`). Returns the manifest, also written to out/outline.json (never to the ledger here:
    the task's end commits an accepted one)."""
    o.out.mkdir(parents=True, exist_ok=True)
    x = cut(o, text)
    rows = [hole_step(o, x, h)[0] for h in x.found]
    base, lemmas = dry_assemble(o, x, rows)
    m = manifest(o, x, rows, base, lemmas)
    decide(o, x, m)
    (o.out / "outline.json").write_text(json.dumps(m, ensure_ascii=False, indent=1) + "\n")
    return m
