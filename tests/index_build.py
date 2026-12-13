# SPDX-License-Identifier: Apache-2.0
"""A small statement index with the published index's schema (format 2), its keys computed as the index builder
computes them: what the runtime's index tests and the end-to-end test open."""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prove2me_agent.runtime import statement_index as SI
from prove2me_agent.runtime.holes import text as H

Json = dict[str, Any]
COMMIT = "0123456789abcdef0123456789abcdef01234567"
ENV = "0df444a"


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


def build_index(path: Path, thms: list[Thm], defn: dict[str, list[tuple[str, str]]], cap: float = 50.0) -> None:
    """An index with the published schema, the keys computed as the builder computes them. `defn`: definitions
    module slug -> its (short, full) names."""
    db = sqlite3.connect(path)
    db.executescript(SI.SCHEMA)
    fulls: dict[str, set[str]] = {}
    ids: dict[str, int] = {}
    for slug in defn:
        ids[slug] = len(ids) + 1
    for t in thms:
        ids[t.name] = len(ids) + 1
    for slug, names in defn.items():
        db.execute(
            "INSERT INTO thm VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (ids[slug], slug, None, "D", "Definition", "", f"Definitions.Def_{slug}", "", None, 0, 0, None),
        )
        for short, full in names:
            db.execute("INSERT INTO defn VALUES(?,?,?)", (SI.base(short), full, ids[slug]))
            fulls.setdefault(SI.base(short), set()).add(full)
    cnames: dict[str, int] = {}
    mentions: list[tuple[int, int]] = []
    n_thm = 0
    for t in thms:
        tid = ids[t.name]
        defs: list[str] = []
        if t.text is not None:
            n_thm += 1
            defs = [m.removeprefix("Definitions.Def_") for m in H.imports_of(SI.strip_header(t.text))]
            defs = [d for d in defs if not d.startswith(("Mathlib", "Theorems."))]
            st = SI.statement_of_text(t.text, t.name, SI.KEY_ENV, fulls.get)
            assert st is not None, t.name
            for kv in st["iff_halves"]:
                db.execute("INSERT OR IGNORE INTO k VALUES(?,?,?)", (SI.KINDS["iff_half"], SI.i64(kv), tid))
            for kn, kv in st["keys"].items():
                db.execute("INSERT OR IGNORE INTO k VALUES(?,?,?)", (SI.KINDS[kn], SI.i64(kv), tid))
            for cn in st["consts"]:
                mentions.append((tid, cnames.setdefault(cn, len(cnames) + 1)))
            db.execute("INSERT INTO fts(rowid, body) VALUES(?,?)", (tid, SI.fts_body(st["sig"])))
            for d in defs:
                if d in ids:
                    db.execute("INSERT OR IGNORE INTO edge VALUES(?,?,?)", (tid, ids[d], 1))
        for s in t.sols:
            db.execute(
                "INSERT INTO sol VALUES(?,?,?,?,?,?,?,?)",
                (tid, s["n"], s["sid"], s["path"], "0" * 64, s["status"], "a2", 10),
            )
        ns = t.name.rsplit(".", 1)[0] if "." in t.name else ""
        nacc = sum(s["status"] == "ACCEPTED" for s in t.sols)
        module = t.module if t.module is not None else module_of(t.name)
        db.execute(
            "INSERT INTO thm VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, t.name, f"id-{tid}", t.kind, t.status, ns, module, ",".join(defs), t.author, nacc, 0, None),
        )
    df: dict[int, int] = {}
    for _, c in mentions:
        df[c] = df.get(c, 0) + 1
    n = max(n_thm, 1)
    idf = {c: math.log(n / d) + 0.1 for c, d in df.items()}
    db.executemany("INSERT INTO const VALUES(?,?,?,?)", [(c, nm, df[c], idf[c]) for nm, c in cnames.items()])
    db.executemany("INSERT INTO mention VALUES(?,?)", sorted(mentions))
    cw: dict[int, float] = {}
    for tid, c in mentions:
        cw[tid] = cw.get(tid, 0.0) + idf[c]
    db.executemany("UPDATE thm SET cw=? WHERE id=?", [(w, tid) for tid, w in cw.items()])
    db.executescript(
        "CREATE VIRTUAL TABLE temp.fv USING fts5vocab(main, fts, row);"
        "INSERT INTO fdf SELECT term, doc FROM temp.fv; DROP TABLE temp.fv;"
    )
    meta = {
        "format": 2,
        "commit": COMMIT,
        "env_dir": ENV,
        "key_env": SI.KEY_ENV,
        "informative_max_df": cap,
        "theorems": n_thm,
    }
    db.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
    db.commit()
    db.close()
