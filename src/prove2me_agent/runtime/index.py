# SPDX-License-Identifier: Apache-2.0
"""The statement index as the check uses it: a hole's Formalpedia lookup (`Index.enrich_hole`, read-only; the index
is built elsewhere) and the text rules on a task's Formalpedia list (`fp`: the proved theorems it may import, their
definitions, the exact hits and candidates).

`Index` is the interface; on a runner it is the published index (`statement_index.PublishedIndex`), on a host without
one `NoIndex`, in the tests a recorded answer per hole. The helpers are the research runtime's (`p2m_index`),
unchanged.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

from prove2me_agent.runtime import records as R
from prove2me_agent.runtime.holes import text as H

Json = dict[str, Any]
PREPASS_CANDIDATES = 3  # candidates the pre-pass tries before `exact?`
LAYERS = ("exact", "open_exact", "sig", "near", "related", "similar", "siblings")


class Index(Protocol):
    def enrich_hole(self, hl: Json, lf: Json, *, own_paper: bool, plain_only: bool) -> Json:
        """The hole leaf `hl` (cut from the outline of leaf `lf`) with the index's answer: `fp` (its imports,
        prompt section, exact hits and candidates) and the imports added to its preamble."""
        ...


class NoIndex:
    """`Index` on a host without the published index: a hole keeps the outline's own Formalpedia imports that its
    file has (`inherit_fp`), and gets no lookup of its own."""

    def enrich_hole(self, hl: Json, lf: Json, *, own_paper: bool, plain_only: bool) -> Json:
        return inherit_fp(hl, lf)


def stub_path(module: str) -> str:
    return "Theorems/" + module.removeprefix("Theorems.") + ".lean"


def modules(fp: Json | None) -> set[str]:
    return {str(i["module"]) for i in R.arr(fp, "imports")}


def names_imported(fp: Json | None, text: str) -> list[str]:
    """The Formalpedia theorems `text` imports (its `import Theorems.X` lines that are in `fp`), by name."""
    by = {str(i["module"]): str(i["name"]) for i in R.arr(fp, "imports")}
    return [by[m] for m in dict.fromkeys(H.imports_of(text)) if m in by]


def with_imports(text: str, mods: list[str]) -> str:
    """`text` with `import M` added after its last import for each module not imported yet."""
    have = set(H.imports_of(text))
    add = [m for m in dict.fromkeys(mods) if m not in have]
    if not add:
        return text
    imps = list(H.IMPORT.finditer(H.blank(text)))
    at = imps[-1].end() if imps else 0
    ins = "".join(f"\nimport {m}" for m in add) if imps else "".join(f"import {m}\n" for m in add)
    return text[:at] + ins + text[at:]


def prune_imports(text: str, fp: Json | None) -> str:
    """`text` without the Formalpedia imports whose theorem's name (last component) never appears in its code."""
    by = {str(i["module"]): str(i["name"]) for i in R.arr(fp, "imports")}
    if not by:
        return text
    code = H.blank(text)
    body = H.IMPORT.sub("", code)
    drop = {m for m, n in by.items() if not re.search(r"(?<![\w'])" + re.escape(n.split(".")[-1]) + r"(?![\w'])", body)}
    if not drop:
        return text
    return "".join(
        raw
        for raw, c in zip(text.splitlines(True), code.splitlines(True), strict=False)
        if not ((im := H.IMPORT.match(c.rstrip("\n"))) and im.group(1) in drop)
    )


# the environment folder of an `fp` that names none (every list made before it was recorded used this one)
DEFAULT_ENV_DIR = "0df444a"


def union_fp(fps: list[Json | None], text: str | None = None) -> Json | None:
    """One `fp` from several (an assembly: the outline's and its holes'), restricted to the modules `text` imports."""
    have = [f for f in fps if f and f.get("imports")]
    if not have:
        return None
    used = set(H.imports_of(text)) if text is not None else None
    imports: list[Json] = []
    defs: list[Json] = []
    for f in have:
        for i in f["imports"]:
            if (used is None or i["module"] in used) and i["module"] not in {x["module"] for x in imports}:
                imports.append(i)
        for d in R.arr(f, "defs"):
            if d["slug"] not in {x["slug"] for x in defs}:
                defs.append(d)
    if not imports:
        return None
    return {
        "commit": have[0]["commit"],
        "env_dir": have[0].get("env_dir") or DEFAULT_ENV_DIR,
        "imports": imports,
        "defs": defs,
    }


def inherit_fp(hl: Json, lf: Json) -> Json:
    """Without an index answer: the hole keeps the outline's own Formalpedia imports that its file has."""
    mine = set(H.imports_of(str(hl["preamble"])))
    lfp: Json = R.obj(lf, "fp")
    imps = [i for i in R.arr(lfp, "imports") if i["module"] in mine]
    if not imps:
        return hl
    return {
        **hl,
        "fp": {
            "commit": lfp["commit"],
            "env_dir": lfp.get("env_dir"),
            "imports": imps,
            "defs": R.arr(lfp, "defs"),
            "exclude": R.arr(lfp, "exclude"),
        },
    }


def without_fp(hl: Json, why: str) -> Json:
    """The hole leaf without its Formalpedia imports (they did not compile with its statement): the preamble as the
    outline gave it, `fp` kept as a record only."""
    fp: Json = R.obj(hl, "fp")
    mods = modules(fp)
    pre = str(hl["preamble"])
    code = H.blank(pre)
    kept = "".join(
        raw
        for raw, c in zip(pre.splitlines(True), code.splitlines(True), strict=False)
        if not ((im := H.IMPORT.match(c.rstrip("\n"))) and im.group(1) in mods)
    )
    rec = {k: v for k, v in fp.items() if k not in ("imports", "defs", "prompt")}
    dropped = [i["name"] for i in R.arr(fp, "imports")]
    return {
        **hl,
        "preamble": kept,
        "fp": {**rec, "imports": [], "defs": [], "dropped": why, "dropped_imports": dropped},
    }


Tactic = str | tuple[str, str]  # a pre-pass tactic: its text, or (its name, its text)


def candidate_tactics(fp: Json | None) -> tuple[list[Tactic], list[Tactic]]:
    """(the exact hits' tactics, the other candidates' tactics), each named `formalpedia:<name>`."""
    if not fp:
        return [], []
    mods = {i["name"] for i in R.arr(fp, "imports")}

    def tac(n: str) -> Tactic:
        return (f"formalpedia:{n}", f"first | exact {n} | (apply {n} <;> assumption) | simpa using {n}")

    exact = [str(n) for n in R.arr(fp, "exact") if n in mods]
    rest = [str(n) for n in R.arr(fp, "candidates") if n in mods and n not in exact]
    return [tac(n) for n in exact], [tac(n) for n in rest[:PREPASS_CANDIDATES]]


def tactic_name(t: Tactic) -> str:
    return t[0] if isinstance(t, tuple) else t


def with_candidates(tactics: tuple[Tactic, ...], fp: Json | None) -> tuple[Tactic, ...]:
    """The pre-pass's tactics with the candidates: exact hits first of all, the others just before `exact?`."""
    first, before = candidate_tactics(fp)
    if not first and not before:
        return tuple(tactics)
    t = list(tactics)
    names = [tactic_name(x) for x in t]
    at = names.index("exact?") if "exact?" in names else len(t)
    return tuple(first + t[:at] + before + t[at:])


def hole_stats(fp: Json | None) -> Json | None:
    if not fp:
        return None
    first, rest = candidate_tactics(fp)
    return {
        "hits": R.obj(fp, "hits"),
        "imports": len(R.arr(fp, "imports")),
        "candidates": len(first) + len(rest),
        "exact": list(R.arr(fp, "exact")),
        **({"dropped": fp["dropped"]} if fp.get("dropped") else {}),
    }


def manifest_stats(rows: list[Json]) -> Json:
    """A manifest's index counts."""
    st: list[Json] = [r["formalpedia"] for r in rows if r.get("formalpedia")]

    def by(r: Json) -> str:
        return str((R.obj(r, "prepass")).get("by") or "")

    return {
        "holes": len(st),
        "with_hit": {k: sum(1 for s in st if (R.obj(s, "hits")).get(k)) for k in LAYERS},
        "candidates": sum(s.get("candidates") or 0 for s in st),
        "imports": sum(s.get("imports") or 0 for s in st),
        "closed_by_candidate": sum(1 for r in rows if by(r).startswith("formalpedia:")),
        "gated_exact": sum(
            1
            for r in rows
            if r.get("formalpedia") and r["formalpedia"].get("exact") and by(r).startswith("formalpedia:")
        ),
    }
