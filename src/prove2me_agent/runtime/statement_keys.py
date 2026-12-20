# SPDX-License-Identifier: Apache-2.0
"""The statement index's keys: what a Lean statement's text becomes before it is stored or looked up.

One implementation, used by both sides: the builder (`statement_index_build`) stores these keys for every theorem of
the export, and the reader (`statement_index`) computes them for a leaf or a hole and looks them up. A key is text
level, so any change here changes what matches: an index built before the change stops matching statements it holds.
`tests/unit/test_runtime_statement_keys.py` pins the keys of a few statements; a deliberate change is a new
`STRUCT_V` (or `KEY_ENV`) and a rebuilt index, never an edit that leaves the pins behind.

  exact      the hole ledger's own key (`holes.text.statement_key` of the statement, its context and `KEY_ENV`);
  sig        the statement alone (`holes.text.signature_key`);
  struct     binder names made canonical, binder kinds merged, leading `∀` binders and `→` hypotheses moved into the
             binders, the binders sorted, one top-level relation in canonical form (`struct_form`);
  iff_half   the struct key of each direction of an `A ↔ B` theorem.

Besides the keys: a statement's constants (`constants`) and the body its full-text row holds (`fts_body`).

The export's two layouts. Its earlier snapshots are flat (`Theorems/Thm_<slug>.lean`, module
`Theorems.Thm_<slug>`); the later ones are sharded by the theorem's id (`Theorems/hex_XX/hex_YY/Thm_<slug>.lean`,
module `Theorems.hex_XX.hex_YY.Thm_<slug>`), and it rewrites a file's platform imports to the sharded names. The
platform itself, a leaf's text and a runner's workspace keep the flat names. So the flat name is the canonical one
here: `flat_module` drops the shard segments, `flat_imports` does it for a file's import lines, `module_path` gives
the export's file for a module of either layout, and the exact key's context names its imports flat (`context_of`),
so a leaf and its export file have one key under either layout. Text and modules of the flat layout pass through
unchanged, so do their keys.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from prove2me_agent.runtime.holes import text as H

Json = dict[str, Any]
Resolve = Callable[[str], str]
Fulls = Callable[[str], set[str] | None]

KEY_ENV = "0df444a360ea-1638f8c7"  # the ledger's environment key, part of every exact key (the index's `key_env`)
KINDS = {"exact": 1, "sig": 2, "struct": 3, "iff_half": 4}  # the `k` table's key kinds
STRUCT_V = "struct-v2"

# ----------------------------------------------------------------------------- the export's layouts

_SHARD = r"hex_[0-9a-f]{2}\.hex_[0-9a-f]{2}"
_SHARDED = re.compile(rf"^(Theorems|Definitions|Solutions)\.({_SHARD})\.(.+)$")
_SHARDED_IMPORT = re.compile(
    rf"^([ \t]*(?:(?:public|meta)[ \t]+)*import[ \t]+(?:Theorems|Definitions|Solutions)\.){_SHARD}\.", re.M
)


def flat_module(module: str) -> str:
    """A platform module without the sharded layout's two segments: `Definitions.hex_4d.hex_f3.Def_M` ->
    `Definitions.Def_M`. Any other module is returned as it is."""
    m = _SHARDED.match(module)
    return f"{m.group(1)}.{m.group(3)}" if m else module


def module_path(module: str) -> str:
    """The export's file of a statement module, under its environment folder: `Theorems.Thm_X` ->
    `Theorems/Thm_X.lean`, `Theorems.hex_5e.hex_05.Thm_X` -> `Theorems/hex_5e/hex_05/Thm_X.lean` (a definitions or
    solutions module of the sharded layout likewise)."""
    m = _SHARDED.match(module)
    if m:
        return f"{m.group(1)}/{m.group(2).replace('.', '/')}/{m.group(3)}.lean"
    kind = "Definitions" if module.startswith("Definitions.") else "Theorems"
    return f"{kind}/" + module.removeprefix(f"{kind}.") + ".lean"


def flat_imports(text: str) -> str:
    """`text` with the platform modules of its import lines named flat (`flat_module`): what a file of the sharded
    export becomes before it is written to a workspace, where every platform module has its flat name."""
    return _SHARDED_IMPORT.sub(r"\1", text)


# ----------------------------------------------------------------------------- tokens

_IDP = r"(?:«[^»]*»|[^\W\d][\w']*)"
_TOK = re.compile(r"(?P<id>\.?" + _IDP + r"(?:\." + r"(?:" + _IDP + r"|\d+))*)|(?P<num>\d+(?:\.\d+)?)|(?P<sym>\S)")
KEYWORDS = {
    "fun", "λ", "let", "have", "show", "from", "by", "if", "then", "else", "match", "with", "do", "in", "at",
    "Type", "Sort", "Prop", "where", "this", "_", "calc", "open", "using", "only",
}  # fmt: skip
BINDERS = {
    "∀", "∃", "∃!", "fun", "λ", "∑", "∏", "⋃", "⋂", "⨆", "⨅", "∫", "∮", "Σ", "Π", "∫⁻", "∀ᶠ", "∃ᶠ", "forall",
    "exists", "let", "have",
}  # fmt: skip
_VARLIKE = re.compile(r"[A-Za-zα-ωΑ-Ω](?:_?[0-9₀-₉]+)?'*")
_OPEN, _CLOSE = "([{⦃⟨", ")]}⦄⟩"
ALIAS = {"ℕ": "Nat", "ℤ": "Int", "ℚ": "Rat", "ℝ": "Real", "ℂ": "Complex"}  # notation = the type's name
_GLUED = ("∃!", "∫⁻", "∀ᶠ", "∃ᶠ", "=>", ":=", "//")


def _alias(t: str) -> str:
    return ALIAS.get(t, t)  # dispatch: ok (an identifier, most of them not notation)


def tokens(s: str) -> list[str]:
    out: list[str] = []
    for m in _TOK.finditer(s):
        t = m.group(0)
        if out and (out[-1] + t) in _GLUED:
            out[-1] += t
        else:
            out.append(t)
    return out


def is_ident(t: str) -> bool:
    if not t:
        return False
    return ((t[0] == "." and len(t) > 1) or t[0] == "«" or t[0].isalpha() or t[0] == "_") and t not in KEYWORDS


def base(t: str) -> str:
    """Last component of a (possibly dotted) identifier: `Set.Ici` -> `Ici`, `.toReal` -> `toReal`."""
    parts = [p for p in re.split(r"\.(?![^«]*»)", t.lstrip(".")) if p and not p.isdigit()]
    return _alias(parts[-1] if parts else t)


def head(t: str) -> str:
    return re.split(r"\.(?![^«]*»)", t.lstrip("."))[0]


def bound_in(toks: list[str]) -> set[str]:
    """Names bound inside a term: after ∀/∃/fun/∑/..., set-builder `{x | ..}`, `{x : T // ..}`, `let x :=`."""
    out: set[str] = set()
    n = len(toks)
    for i, t in enumerate(toks):
        if t in BINDERS:
            j = i + 1
            while j < n:
                u = toks[j]
                if u in _OPEN:
                    depth, k, before_colon = 0, j, True
                    while k < n:
                        if toks[k] in _OPEN:
                            depth += 1
                        elif toks[k] in _CLOSE:
                            depth -= 1
                            if depth == 0:
                                break
                        elif toks[k] == ":" and depth == 1:
                            before_colon = False
                        elif depth == 1 and before_colon and is_ident(toks[k]):
                            out.add(toks[k])
                        k += 1
                    j = k + 1
                elif is_ident(u):
                    out.add(u)
                    j += 1
                else:
                    break
        elif t == "{" and i + 2 < n and is_ident(toks[i + 1]) and toks[i + 2] in ("|", ":", "//", ","):
            out.add(toks[i + 1])
    return out


# ----------------------------------------------------------------------------- statements

THM_HEAD = re.compile(
    r"^(?:@\[[^\]]*\]\s*)*(?:(?:private|protected|noncomputable|nonrec)\s+)*(theorem|lemma)\s+([^\s(:{\[⦃]+)", re.M
)


@dataclass(frozen=True)
class Theorem:
    cmd: int  # its index in `cmds`
    name: str  # its full name
    short: str
    sig: str  # the text between the name and the top-level `:=`
    levels: list[str]
    cmds: list[H.Command]


def theorem_sig(text: str, name: str | None = None) -> Theorem | None:
    """The theorem in `text` whose full name is `name`, else the last theorem."""
    cmds = H.commands(text)
    code = H.blank(text)
    found: list[Theorem] = []
    for i, c in enumerate(cmds):
        if c.kind != "theorem":
            continue
        m = THM_HEAD.search(code, c.start, c.end)
        if not m:
            continue
        short = m.group(2)
        levels: list[str] = []
        rest_start = m.end()
        if short.endswith(".") and code.startswith("{", rest_start):  # `foo.{u, v}`
            close = code.index("}", rest_start)
            levels = [x.strip() for x in code[rest_start + 1 : close].split(",") if x.strip()]
            short, rest_start = short[:-1], close + 1
        ns = H.namespaces(cmds, i)
        full = (ns[-1] + "." + short) if ns and not short.startswith("_root_.") else short.removeprefix("_root_.")
        depth, k, stop = 0, rest_start, None
        while k < c.end:
            ch = code[k]
            if ch in _OPEN:
                depth += 1
            elif ch in _CLOSE:
                depth -= 1
            elif depth == 0 and (code.startswith(":=", k) or code.startswith("\n  |", k)):
                stop = k
                break
            k += 1
        sig = text[rest_start : stop if stop is not None else c.end].strip()
        found.append(Theorem(i, full, short, sig, levels, cmds))
    if not found:
        return None
    if name:
        for f in found:
            if f.name == name or (f.short == name.split(".")[-1] and name.endswith(f.name)):
                return f
    return found[-1]


def context_of(text: str, cmd: int, cmds: list[H.Command], levels: Sequence[str] = ()) -> str:
    """The context string the hole pipeline feeds `statement_key` (imports, scope lines, definitions). A platform
    import is named flat, whichever layout the file has: in the import list, and in the import lines that the
    definitions' text carries when the file declares something before the theorem."""
    imports = [flat_module(m) for m in H.imports_of(text)]
    scope = H.scope_lines(text, cmd, cmds)
    ctx = H.context_text(text, cmd, cmds)
    ctx = flat_imports(ctx) if ctx else ctx
    declared = {u for line in scope if line.startswith("universe ") for u in line.split()[1:]}
    lv = [u for u in levels if u not in declared]
    scope = scope + ([f"universe {' '.join(lv)}"] if lv else [])
    return "\n".join(imports) + "\n" + "\n".join(scope) + "\n" + (ctx or "")


def _top_colon(s: str) -> int:
    return H._top_colon(s)  # pyright: ignore[reportPrivateUsage] - the holes text's own binder split


Binder = tuple[str, str | None, str]  # (kind "i" instance / "e" other, name or None, type text)


def _split_binders(groups: list[str]) -> list[Binder]:
    out: list[Binder] = []
    for g in groups:
        kind = "i" if g[0] == "[" else "e"
        inner = g[1:-1].strip()
        k = _top_colon(inner)
        if k < 0:
            if kind == "i":
                out.append(("i", None, inner))
            else:
                out += [("e", n, "_") for n in inner.split()]
            continue
        names, ty = inner[:k].split(), inner[k + 1 :].strip()
        if kind == "i":
            out.append(("i", None, ty))
        else:
            out += [("e", n, ty) for n in names]
    return out


def _peel(ty: str, binders: list[Binder]) -> str:
    """Move leading `∀ binders,` and top-level `A → B` hypotheses of the conclusion into the binder list."""
    for _ in range(64):
        t = ty.strip()
        m = re.match(r"^(∀|forall)\s+", t)
        if m:
            body = t[m.end() :]
            depth, comma = 0, -1
            for i, ch in enumerate(body):
                if ch in _OPEN:
                    depth += 1
                elif ch in _CLOSE:
                    depth -= 1
                elif ch == "," and depth == 0:
                    comma = i
                    break
            if comma < 0:
                return t
            head_, rest = body[:comma].strip(), body[comma + 1 :]
            if re.search(r"[∈∉<>≤≥⊆]", head_.split(":")[0]):  # `∀ x ∈ s,` keeps its bounded form
                return t
            groups: list[str] = []
            j = 0
            while j < len(head_) and head_[j] in _OPEN:
                d, k = 0, j
                while k < len(head_):
                    if head_[k] in _OPEN:
                        d += 1
                    elif head_[k] in _CLOSE:
                        d -= 1
                        if d == 0:
                            break
                    k += 1
                groups.append(head_[j : k + 1])
                j = k + 1
                while j < len(head_) and head_[j] == " ":
                    j += 1
            if j < len(head_):  # bare names, optional `: T`
                bare = head_[j:]
                c = _top_colon(bare)
                names, bty = (bare[:c].split(), bare[c + 1 :].strip()) if c >= 0 else (bare.split(), "_")
                groups.append("(" + " ".join(names) + " : " + bty + ")")
            binders += _split_binders(groups)
            ty = rest
            continue
        depth, arrow = 0, -1
        for i, ch in enumerate(t):
            if ch in _OPEN:
                depth += 1
            elif ch in _CLOSE:
                depth -= 1
            elif ch == "→" and depth == 0:
                arrow = i
                break
        if arrow > 0 and not re.match(r"^(∃|fun|λ|∑|∏|∫|⨆|⨅|⋃|⋂)", t):
            binders.append(("e", None, t[:arrow].strip()))
            ty = t[arrow + 1 :]
            continue
        return t
    return ty


_CONNECTIVES = {"∧", "∨", "→", "↔", ",", "↦", "=>", "|"}
_RELS = {"=", "≠", "≤", "<", "≥", ">"}


def _canon_rel(toks: list[str], keyf: Callable[[list[str]], str]) -> list[str]:
    """One top-level relation put in canonical form: `a ≥ b` -> `b ≤ a`, `a > b` -> `b < a`, the sides of `=`, `≠`
    and `↔` in a fixed order (by `keyf`, the side with its variables anonymised). Anything else is left as it is."""
    if not toks or toks[0] in BINDERS or toks[0] in ("¬", "{", "∃!"):
        return toks
    depth = 0
    ops: list[tuple[int, str]] = []
    for i, t in enumerate(toks):
        if t in _OPEN:
            depth += 1
        elif t in _CLOSE:
            depth -= 1
        elif depth == 0 and (t in _CONNECTIVES or t in _RELS or t in BINDERS):
            ops.append((i, t))
    if len(ops) != 1:
        return toks
    i, op = ops[0]
    lhs, rhs = toks[:i], toks[i + 1 :]
    if not lhs or not rhs:
        return toks
    if op == "≥":
        return [*rhs, "≤", *lhs]
    if op == ">":
        return [*rhs, "<", *lhs]
    if op in ("=", "≠", "↔") and keyf(rhs) < keyf(lhs):
        return [*rhs, op, *lhs]
    return toks


def opens_of(scope: Iterable[str]) -> list[str]:
    """Namespaces whose names an `open` line makes visible (not `open scoped`), from scope lines."""
    out: list[str] = []
    for line in scope:
        m = re.match(r"^open\s+(?!scoped\b)(.*?)(?:\s+in)?$", line.strip())
        if not m:
            continue
        sel = re.match(r"^(\S+)\s+(?:hiding|renaming|\()", m.group(1))
        out += [sel.group(1)] if sel else m.group(1).split()
    return out


def resolver(fulls: Fulls | None, namespaces: list[str], opens: list[str]) -> Resolve:
    """`tok -> qualified name`: a platform constant (`fulls(base)` gives the full names declared in Definitions/)
    written short inside its namespace or under `open` becomes its full name; anything else stays as written."""

    def r(tok: str) -> str:
        if tok.startswith(".") or not fulls:
            return _alias(tok)
        t = tok.removeprefix("_root_.")
        fs = fulls(base(t))
        if not fs:
            return _alias(t)
        for c in [ns + "." + t for ns in reversed(namespaces)] + [o + "." + t for o in opens] + [t]:
            if c in fs:
                return c
        return t

    return r


def _plain_resolve(t: str) -> str:
    return _alias(t.lstrip(".")) if not t.startswith(".") else t


def struct_form(sig: str, resolve: Resolve | None = None) -> str:
    """The canonical text behind the struct key (see the module docstring)."""
    rs = resolve or _plain_resolve
    groups, ty = H.split_signature(H.normalise(sig))
    if not groups and not ty:
        ty = H.normalise(sig)
    binders = _split_binders(groups)
    ty = _peel(ty, binders)
    btoks = [tokens(b[2]) for b in binders]
    ctoks = tokens(ty)
    names = [b[1] for b in binders if b[1] and b[1] != "_"]
    used: set[str] = set()
    for i, _b in enumerate(binders):
        for t in [*btoks[i + 1 :], ctoks]:
            used.update(head(x) for x in t if is_ident(x))
    variables = [n for n in names if n in used]

    def name(x: str) -> str:
        return ("." + base(x)) if x.startswith(".") else rs(x)

    def anon(ts: list[str]) -> str:
        return " ".join(
            "_" if is_ident(x) and head(x) in variables else (name(x) if is_ident(x) else x) for x in ts if x != "↑"
        )

    ctoks = _canon_rel(ctoks, anon)
    btoks = [_canon_rel(t, anon) for t in btoks]
    first: dict[str, int] = {}
    for pos, t in enumerate(ctoks):
        if is_ident(t) and head(t) in variables and head(t) not in first:
            first[head(t)] = pos
    btype = {b[1]: anon(btoks[i]) for i, b in enumerate(binders) if b[1] in variables}
    order = sorted(
        dict.fromkeys(variables),
        key=lambda v: (first.get(v, 1 << 30), btype.get(v, ""), names.index(v)),  # dispatch: ok (sort keys)
    )
    ren = {v: f"#{i}" for i, v in enumerate(order)}

    def canon(ts: list[str]) -> str:
        out: list[str] = []
        for x in ts:
            if is_ident(x) and head(x) in ren:
                tail = x.lstrip(".")[len(head(x)) :]
                out.append(ren[head(x)] + ("." + base(tail) if tail.strip(".") else ""))
            elif is_ident(x):
                out.append(name(x))
            elif x != "↑":
                out.append(x)
        return " ".join(out)

    bs = sorted(f"{b[0]} {ren.get(b[1] or '', '_')} : {canon(btoks[i])}" for i, b in enumerate(binders))
    return " ; ".join(bs) + " ⊢ " + canon(ctoks)


def struct_key(sig: str, resolve: Resolve | None = None) -> str:
    return hashlib.sha256((STRUCT_V + "\0" + struct_form(sig, resolve)).encode()).hexdigest()


def iff_halves(sig: str) -> list[str]:
    """`<binders> : A ↔ B` -> the signatures `<binders> (_h : A) : B` and `<binders> (_h : B) : A` (text level)."""
    groups, ty = H.split_signature(H.normalise(sig))
    depth = 0
    cut: list[int] = []
    for i, ch in enumerate(ty):
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth -= 1
        elif depth == 0 and ch == "↔":
            cut.append(i)
    if len(cut) != 1 or re.match(r"^(∀|∃|fun|λ|forall)", ty.strip()):
        return []
    a_, b_ = ty[: cut[0]].strip(), ty[cut[0] + 1 :].strip()
    bs = " ".join(groups)
    return [f"{bs} (_h : {a_}) : {b_}".strip(), f"{bs} (_h : {b_}) : {a_}".strip()]


def constants(sig: str) -> list[str]:
    """Base names of the identifiers the statement mentions that are not bound in it."""
    groups, _ = H.split_signature(H.normalise(sig))
    binders = _split_binders(groups)
    toks = tokens(H.normalise(sig))
    bound = {b[1] for b in binders if b[1]} | bound_in(toks)
    out: list[str] = []
    for t in toks:
        if not is_ident(t):
            continue
        h = head(t)
        if h in bound or (h == t.lstrip(".") and _VARLIKE.fullmatch(h)):
            tail = t.lstrip(".")[len(h) :].strip(".")
            if not tail:
                continue
            b = base(tail)
        else:
            b = base(t)
        if b and not b.isdigit() and b not in KEYWORDS and not _VARLIKE.fullmatch(b):
            out.append(b)
    return sorted(set(out))


def fts_body(sig: str) -> str:
    """The statement's free identifiers as written (with repeats), for BM25."""
    groups, _ = H.split_signature(H.normalise(sig))
    toks = tokens(H.normalise(sig))
    bound = {b[1] for b in _split_binders(groups) if b[1]} | bound_in(toks)
    out: list[str] = []
    for t in toks:
        if is_ident(t) and head(t) not in bound and not _VARLIKE.fullmatch(head(t).lstrip(".")):
            out.append(_alias(t).replace("«", "").replace("»", ""))
    return " ".join(out)


def i64(hexkey: str) -> int:
    """A key as the index stores it: its first 64 bits, signed."""
    v = int(hexkey[:16], 16)
    return v - (1 << 64) if v >= 1 << 63 else v


def keys_of(sig: str, context: str, env: str = KEY_ENV, resolve: Resolve | None = None) -> dict[str, str]:
    return {
        "exact": H.statement_key(sig, context, env),
        "sig": H.signature_key(sig),
        "struct": struct_key(sig, resolve),
    }


def strip_header(text: str) -> str:
    """The export's provenance header (leading `--` lines) removed: comments only, so every key is unchanged."""
    m = re.match(r"(?:[ \t]*(?:--[^\n]*)?\n)*", text)
    return text[m.end() :] if m else text


def statement_of_text(
    text: str, name: str | None = None, env: str = KEY_ENV, fulls: Fulls | None = None
) -> Json | None:
    """A Lean file (preamble + theorem) -> its keys, constants and names (None: no theorem in it). `fulls(base)`
    gives the full names of platform constants with that last component (for the struct key)."""
    text = strip_header(text)
    t = theorem_sig(text, name)
    if not t:
        return None
    ctx = context_of(text, t.cmd, t.cmds, t.levels)
    res = resolver(fulls, H.namespaces(t.cmds, t.cmd), opens_of(H.scope_lines(text, t.cmd, t.cmds)))
    return {
        "name": t.name,
        "sig": t.sig,
        "keys": keys_of(t.sig, ctx, env, res),
        "consts": constants(t.sig),
        "iff_halves": [struct_key(x, res) for x in iff_halves(t.sig)],
        "imports": H.imports_of(text),
    }
