# SPDX-License-Identifier: Apache-2.0
"""A small statement index made by the package's own builder (`statement_index_build.build`) from a synthetic
export: what the runtime's index tests and the end-to-end test open. Nothing here computes a key."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from prove2me_agent.runtime import statement_index_build as B
from prove2me_agent.runtime.holes import text as H

Json = dict[str, Any]
COMMIT = "0123456789abcdef0123456789abcdef01234567"
ENV = "0df444a"
DATE = "2026-01-01"
Layout = Literal["flat", "sharded", "mixed"]  # the export's layouts; mixed: every second module sharded
_PLATFORM_IMPORT = re.compile(r"^([ \t]*(?:public[ \t]+)?import[ \t]+)((?:Theorems|Definitions)\.\S+)", re.M)


def module_of(name: str) -> str:
    return "Theorems.Thm_" + name.replace(".", "_")


@dataclass
class Thm:
    name: str
    text: str | None = None
    status: str = "Proved"
    kind: str = "T"
    module: str | None = None
    author: str = "a1"
    sols: list[Json] = field(default_factory=list[Json])


def def_file(names: list[tuple[str, str]]) -> str:
    """A definitions file that declares each (short, full) name."""
    out: list[str] = []
    for short, full in names:
        ns = full.removesuffix(short).rstrip(".")
        body = f"def {short} : Nat := 0\n"
        out.append(f"namespace {ns}\n\n{body}\nend {ns}\n" if ns else body)
    return "\n".join(out)


class Shards:
    """Where a layout puts each module: the export shards by the first four hex characters of the theorem's id; here
    by a hash of the flat module's name."""

    def __init__(self, layout: Layout, modules: list[str]) -> None:
        self.sharded = {
            m for n, m in enumerate(sorted(modules)) if layout == "sharded" or (layout == "mixed" and n % 2 == 0)
        }

    def module(self, flat: str) -> str:
        """The export's name of a flat platform module."""
        if flat not in self.sharded:
            return flat
        h = hashlib.sha256(flat.encode()).hexdigest()
        kind, rest = flat.split(".", 1)
        return f"{kind}.hex_{h[:2]}.hex_{h[2:4]}.{rest}"

    def path(self, flat: str) -> str:
        return f"envs/{ENV}/" + self.module(flat).replace(".", "/") + ".lean"

    def text(self, text: str) -> str:
        """A file as the export writes it: its platform imports named as the layout names them."""
        return _PLATFORM_IMPORT.sub(lambda m: m.group(1) + self.module(m.group(2)), text)

    def solution(self, path: str, of: str) -> str:
        """A solution's path: beside its theorem's shard."""
        if of not in self.sharded:
            return path
        folder = "/".join(self.module(of).split(".")[1:3])
        return path.replace("/Solutions/", f"/Solutions/{folder}/")


def write_export(
    root: Path,
    thms: list[Thm],
    defn: dict[str, list[tuple[str, str]]],
    layout: Layout = "flat",
    def_texts: dict[str, str] | None = None,
) -> Path:
    """A checkout of the export under `root` with `thms` and the definitions modules `defn` (slug -> its (short,
    full) names; `def_texts`: a module's own text instead of the generated one); returns its environment folder. A
    theorem without text has a row and no file. `layout`: where the files are and how the modules are named; the
    texts given here always name platform modules flat, as a leaf does."""
    env = root / "envs" / ENV
    env.mkdir(parents=True)
    module = {t.name: t.module if t.module is not None else module_of(t.name) for t in thms}
    sh = Shards(layout, [f"Definitions.Def_{s}" for s in defn] + list(module.values()))

    def put(flat: str, text: str) -> str:
        path = sh.path(flat)
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(sh.text(text), encoding="utf-8")
        return path

    rows: list[Json] = []
    edges: list[Json] = []
    for slug, names in defn.items():
        flat = f"Definitions.Def_{slug}"
        path = put(flat, (def_texts or {}).get(slug) or def_file(names))  # dispatch: ok (an optional text)
        rows.append(
            {
                "id": None,
                "theorem_name": slug,
                "status": "Definition",
                "module": sh.module(flat),
                "author": "",
                "statement_path": path,
                "solutions": [],
            }
        )
    for n, t in enumerate(thms, len(rows) + 1):
        flat = module[t.name]
        path = sh.path(flat)
        if t.text is not None:
            put(flat, t.text)
            for m in H.imports_of(t.text):
                if m.removeprefix("Definitions.Def_") in defn:
                    edges.append({"parent": t.name, "child": m.removeprefix("Definitions.Def_"), "via": ["statement"]})
        sols = [
            {
                "n": s["n"],
                "id": s["sid"],
                "path": sh.solution(s["path"], flat),
                "sha256": "0" * 64,
                "status": s["status"],
                "author": "a2",
                "lean_lines": 10,
            }
            for s in t.sols
        ]
        rows.append(
            {
                "id": f"id-{n}",
                "theorem_name": t.name,
                "status": "Definition" if t.kind == "D" else t.status,
                "module": sh.module(flat),
                "author": t.author,
                "statement_path": path,
                "solutions": sols,
            }
        )
    (env / "index-000.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (env / "graph-000.jsonl").write_text("".join(json.dumps(e) + "\n" for e in edges), encoding="utf-8")
    return env


def build_index(path: Path, thms: list[Thm], defn: dict[str, list[tuple[str, str]]], cap: float | None = None) -> Json:
    """The builder's index of a synthetic export, moved to `path`; returns the build's record. `cap`: the index's
    `informative_max_df` set to it afterwards (a test that needs every constant to count as common)."""
    with tempfile.TemporaryDirectory() as tmp:
        src = write_export(Path(tmp) / "export", thms, defn)
        stats = B.build(src, COMMIT, DATE, Path(tmp) / "out")
        (Path(tmp) / "out" / "index.sqlite").replace(path)
    if cap is not None:
        db = sqlite3.connect(path)
        db.execute("UPDATE meta SET v=? WHERE k='informative_max_df'", (json.dumps(cap),))
        db.commit()
        db.close()
    return stats
