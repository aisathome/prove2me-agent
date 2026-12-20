# SPDX-License-Identifier: Apache-2.0
"""The statement index's builder: one SQLite file from a checkout of Formalpedia (prove2me's public Apache-2.0
export) at one commit. `statement_index` reads what this writes; both compute a statement's keys with
`statement_keys`, so a key stored here is the key a task looks up.

    p2m-runtime statement-index inputs
    p2m-runtime statement-index build --src <checkout>/<env_dir> --commit <export sha> --date YYYY-MM-DD --out DIR
    p2m-runtime statement-index digest DIR/index.sqlite

`inputs` prints `data/statement-index-inputs.json`: the export's repository, branch, environment folder and the
sparse paths a build reads (statements and definitions; proofs are not downloaded). An operator's wrapper clones that
selection, then runs `build`, which writes `DIR/index.sqlite` and `DIR/build.json` (the counts, the failures with
examples, the seconds per phase, the file's size and sha256) and prints the counts.

Per theorem of `<env_dir>/Theorems/` the index holds (format 2):

  keys       exact, sig, struct and iff_half (`statement_keys`), each stored as its first 64 bits (`k`); two full
             keys that share those bits are counted at build time;
  constants  the identifiers a statement mentions that are not bound in it, with an inverted index and each
             constant's IDF (`const`, `mention`), and each theorem's weight over its informative constants (`thm.cw`:
             those in at most `INFORMATIVE_DF` of the theorems, at least `INFORMATIVE_MIN`); `defn` maps a platform
             constant (declared in `Definitions/`) that some statement mentions to its module;
  graph      the export's `graph-*.jsonl` import edges (`edge`; via 1: the statement imports it, 2: an accepted proof
             does), each theorem's namespace and its definitions modules;
  similar    BM25 (SQLite FTS5) over each statement's free identifiers (`fts`, with each term's document count in
             `fdf`), and pointers to each theorem's submitted proofs in the export (`sol`).

Both layouts of the export are read, also mixed in one export: the flat one (`Theorems/Thm_<slug>.lean`) and the
sharded one (`Theorems/hex_XX/hex_YY/Thm_<slug>.lean`, whose files import `Definitions.hex_XX.hex_YY.Def_<slug>`).
A row's file is the export's `statement_path`, `thm.module` is the export's module as given, `thm.defs` holds the
definitions' slugs without the shard segments, and an exact key names its imports flat (`statement_keys`), so the
keys of a statement do not depend on the layout. An index of a flat export is unchanged by this.

Definitions are read first, so a platform constant written short in a statement resolves to its full name whatever
the order of the export's rows. One file that cannot be read or parsed is counted (`failures`), never fatal.

Two builds of the same export give the same tables. The files differ in `meta.built` (the build's time) and may
differ in what SQLite itself lays out (its version stamp in the header, the full-text segments), so two indexes are
compared with `digest`: a sha256 per table over its rows in order, `built` left out, and one over the tables that
hold the index's content.

Defaults (named constants here): `FORMAT`, `INFORMATIVE_DF`, `INFORMATIVE_MIN`; the key environment is
`statement_keys.KEY_ENV` unless `--key-env` names another.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import Any

from prove2me_agent.runtime import statement_keys as SK

Json = dict[str, Any]

FORMAT = 2  # 2: no statement text (fetched by URL), `defn` only for names a statement mentions
INFORMATIVE_DF = 0.02  # constants in more than 2% of the theorems are left out of "related" ...
INFORMATIVE_MIN = 50  # ... but never one that fewer than 50 theorems mention
PROGRESS_ROWS = 20000  # a progress line on stderr every this many rows
EXAMPLES = 5  # names kept per kind of failure
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
INPUT_KEYS = ("repo", "branch", "env_dir", "sparse", "manifest")

# The tables as the builder creates them; `fdf` and the indexes come after the rows (`_finish`).
SCHEMA = """
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE thm(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, tid TEXT, kind TEXT, status TEXT, ns TEXT,
                 module TEXT, defs TEXT, author TEXT, nacc INTEGER, nsketch INTEGER, cw REAL);
CREATE TABLE k(kind INTEGER, h INTEGER, thm INTEGER, PRIMARY KEY(kind, h, thm)) WITHOUT ROWID;
CREATE TABLE const(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, df INTEGER, idf REAL);
CREATE TABLE mention(thm INTEGER, c INTEGER, PRIMARY KEY(thm, c)) WITHOUT ROWID;
CREATE TABLE edge(p INTEGER, c INTEGER, via INTEGER, PRIMARY KEY(p, c)) WITHOUT ROWID;
CREATE TABLE defn(name TEXT, full TEXT, mod INTEGER);
CREATE TABLE sol(thm INTEGER, n INTEGER, sid TEXT, path TEXT, sha256 TEXT, status TEXT, author TEXT, lines INTEGER);
CREATE VIRTUAL TABLE fts USING fts5(body, content='', tokenize="unicode61 remove_diacritics 0 tokenchars '_'");
"""
POST = """
CREATE INDEX mention_c ON mention(c, thm);
CREATE INDEX edge_c ON edge(c, p);
CREATE INDEX thm_ns ON thm(ns);
CREATE INDEX defn_name ON defn(name);
CREATE INDEX sol_thm ON sol(thm);
"""
TERM_DF = """
CREATE TABLE fdf(term TEXT PRIMARY KEY, df INTEGER) WITHOUT ROWID;
CREATE VIRTUAL TABLE temp.fv USING fts5vocab(main, fts, row);
INSERT INTO fdf SELECT term, doc FROM temp.fv;
DROP TABLE temp.fv;
"""
# a definitions file's declarations: column-0 commands only
_DSCAN = re.compile(
    r"^(?:@\[[^\]\n]*\]\s*)*(?:(?:private|protected|noncomputable|nonrec|partial|unsafe)\s+)*"
    r"(namespace|section|end|def|abbrev|structure|class|inductive|instance|opaque|irreducible_def|"
    r"theorem|lemma)\b[ \t]*([^\s(:{\[⦃]*)",
    re.M,
)
# a statement's definitions modules, by slug; the sharded layout's two segments are not part of the slug
_DEF_IMPORT = re.compile(r"^import[ \t]+Definitions\.(?:hex_[0-9a-f]{2}\.hex_[0-9a-f]{2}\.)?Def_(\S+)", re.M)
_IMPORT_HEAD = 65536  # imports precede every command in Lean 4: only a file's head is searched for them
_ROW_KEYS = ("id", "theorem_name", "status", "module", "author", "statement_path")
_SOL_KEYS = ("n", "id", "path", "sha256", "status", "author", "lean_lines")
_STAGE = 50000  # graph edges staged per insert

# `digest`: the tables that hold the index's content, and SQLite's own (reported, not part of the content digest)
CONTENT_TABLES = ("meta", "thm", "k", "const", "mention", "edge", "defn", "sol", "fdf", "fts_docsize")
# in `digest`: the full-text index's postings (term, theorem, column, offset), read through fts5vocab
FTS_TERMS = "fts_terms"
LAYOUT_TABLES = ("fts_data", "sqlite_stat1")
META_VOLATILE = ("built",)


def inputs() -> Json:
    """The export selection a build reads (`data/statement-index-inputs.json`), every key present."""
    raw = resources.files("prove2me_agent.runtime").joinpath("data", "statement-index-inputs.json").read_text("utf-8")
    doc: Json = json.loads(raw)
    missing = [k for k in INPUT_KEYS if k not in doc]
    if missing:
        raise ValueError(f"statement-index-inputs.json: no {', '.join(missing)}")
    return doc


def decl_names(text: str) -> list[tuple[str, str]]:
    """(short, full) names declared in a definitions file: column-0 commands only, namespaces tracked; one regex
    pass, no lexer (a column-0 `def` inside a block comment would be a false name: accepted)."""
    stack: list[str | None] = []
    out: list[tuple[str, str]] = []
    for m in _DSCAN.finditer(text):
        kw, nm = str(m.group(1)), str(m.group(2)).split(".{")[0].rstrip(".")
        if kw == "namespace":
            stack.append(nm or None)
        elif kw == "section":
            stack.append(None)
        elif kw == "end":
            if stack:
                stack.pop()
        elif nm and nm not in ("where", ":"):
            ns = ".".join(x for x in stack if x)
            out.append((nm, nm.removeprefix("_root_.") if nm.startswith("_root_.") or not ns else ns + "." + nm))
    return out


def _read_jsonl(src: Path, pattern: str) -> Iterator[Json]:
    for f in sorted(src.glob(pattern)):
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)


def _export_rows(src: Path) -> list[Json]:
    """The export's `index-*.jsonl` rows, cut to what the index keeps."""
    rows: list[Json] = []
    for r in _read_jsonl(src, "index-*.jsonl"):
        sols: list[Json] = r.get("solutions") or []
        row: Json = {k: r.get(k) for k in _ROW_KEYS}
        row["solutions"] = [{k: x.get(k) for k in _SOL_KEYS} for x in sols]
        row["_nacc"] = sum(x.get("status") == "ACCEPTED" for x in sols)
        row["_nsk"] = sum(x.get("status") == "SKETCH_ACCEPTED" for x in sols)
        rows.append(row)
    return rows


class _Failures:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.examples: dict[str, list[str]] = {}

    def add(self, kind: str, name: str) -> None:
        self.counts[kind] = self.counts.get(kind, 0) + 1
        ex = self.examples.setdefault(kind, [])
        if len(ex) < EXAMPLES:
            ex.append(name)


class _Parsed:
    """What the pass over the export's rows leaves for the later phases."""

    def __init__(self) -> None:
        self.n_thm = 0
        self.collisions = dict.fromkeys(SK.KINDS, 0)
        self.cnames: dict[str, int] = {}
        self.mentions: list[tuple[int, int]] = []


def _read(root: Path, rel: str, name: str, fails: _Failures) -> str | None:
    """A row's statement file, or None with the failure counted. A path that leaves the checkout (absolute, `..`, a
    link) is not read: the index is published, and it must hold nothing but the export."""
    try:
        path = (root / rel).resolve()
    except (OSError, RuntimeError) as e:  # a loop of links
        fails.add(f"file unreadable {type(e).__name__}", name)
        return None
    if not path.is_relative_to(root):
        fails.add("path outside the export", name)
        return None
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        fails.add("file missing", name)
    except (OSError, UnicodeDecodeError) as e:
        fails.add(f"file unreadable {type(e).__name__}", name)
    return None


def _statement(text: str, name: str, env: str, fulls: SK.Fulls, fails: _Failures) -> Json | None:
    try:
        st = SK.statement_of_text(text, name, env, fulls)
    except Exception as e:  # noqa: BLE001 - one odd file must not stop the build
        st = None
        fails.add(f"parse error {type(e).__name__}", name)
    if st is None:
        fails.add("no theorem found", name)
    elif st["name"] != name:
        fails.add("name differs (indexed under the export's name)", f"{name} vs {st['name']}")
    return st


def _parse(
    db: sqlite3.Connection, src: Path, rows: list[Json], env: str, limit: int | None, fails: _Failures
) -> _Parsed:
    """Every row's `thm` and `sol` rows; a definition's names; a theorem's keys, constants and full-text body."""
    out = _Parsed()
    root = src.parent.parent.resolve()  # the checkout: a row's `statement_path` is relative to it
    full_keys: dict[tuple[int, int], str] = {}
    fulls_mem: dict[str, set[str]] = {}
    order = sorted(range(len(rows)), key=lambda j: rows[j].get("status") != "Definition")  # definitions first
    for done_rows, i in enumerate(order, 1):
        r = rows[i]
        if limit and out.n_thm >= limit:
            break
        tid = i + 1
        status, name = r.get("status"), str(r["theorem_name"])
        kind = "D" if status == "Definition" else "T"
        ns = name.rsplit(".", 1)[0] if "." in name else ""
        defs: list[str] = []
        text = None
        if r.get("statement_path"):
            text = _read(root, str(r["statement_path"]), name, fails)
        if text is not None:
            defs = _DEF_IMPORT.findall(text, 0, _IMPORT_HEAD)
            if kind == "D":
                for short, full in decl_names(text):
                    db.execute("INSERT INTO defn VALUES(?,?,?)", (SK.base(short), full, tid))
                    fulls_mem.setdefault(SK.base(short), set()).add(full)
            else:
                out.n_thm += 1
                st = _statement(text, name, env, fulls_mem.get, fails)
                if st is not None:
                    for kv in st["iff_halves"]:
                        db.execute("INSERT OR IGNORE INTO k VALUES(?,?,?)", (SK.KINDS["iff_half"], SK.i64(kv), tid))
                    for kn, kv in st["keys"].items():
                        h = SK.i64(kv)
                        prev = full_keys.get((SK.KINDS[kn], h))
                        if prev is not None and prev != kv:
                            out.collisions[kn] += 1
                        full_keys[(SK.KINDS[kn], h)] = kv
                        db.execute("INSERT OR IGNORE INTO k VALUES(?,?,?)", (SK.KINDS[kn], h, tid))
                    for cn in st["consts"]:
                        out.mentions.append((tid, out.cnames.setdefault(cn, len(out.cnames) + 1)))
                    db.execute("INSERT INTO fts(rowid, body) VALUES(?,?)", (tid, SK.fts_body(st["sig"])))
        for s in r["solutions"]:
            db.execute(
                "INSERT INTO sol VALUES(?,?,?,?,?,?,?,?)",
                (tid, s["n"], s["id"], s["path"], s["sha256"], s["status"], s["author"], s["lean_lines"]),
            )
        if done_rows % PROGRESS_ROWS == 0:
            print(f"{time.strftime('%H:%M:%S')} {done_rows} rows, {out.n_thm} theorems", file=sys.stderr, flush=True)
        db.execute(
            "INSERT INTO thm VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                tid,
                name,
                r["id"],
                kind,
                status,
                ns,
                r["module"],
                ",".join(defs),
                r["author"],
                r["_nacc"],
                r["_nsk"],
                None,
            ),
        )
    return out


def _constants(db: sqlite3.Connection, p: _Parsed, stats: Json) -> float:
    """`const`, `mention` and each theorem's informative weight; returns the informative cap (a document count)."""
    df: dict[int, int] = {}
    for _, c in p.mentions:
        df[c] = df.get(c, 0) + 1
    n = max(p.n_thm, 1)
    idf = {c: math.log(n / d) for c, d in df.items()}
    db.executemany("INSERT INTO const VALUES(?,?,?,?)", ((cid, cn, df[cid], idf[cid]) for cn, cid in p.cnames.items()))
    p.mentions.sort()
    db.executemany("INSERT INTO mention VALUES(?,?)", p.mentions)
    cap = max(INFORMATIVE_DF * n, INFORMATIVE_MIN)
    cw: dict[int, float] = {}
    for t, c in p.mentions:
        if df[c] <= cap:
            cw[t] = cw.get(t, 0.0) + idf[c]
    db.executemany("UPDATE thm SET cw=? WHERE id=?", ((w, t) for t, w in cw.items()))
    stats["constants"] = len(p.cnames)
    stats["mentions"] = len(p.mentions)
    stats["informative_constants"] = sum(1 for d in df.values() if d <= cap)
    return cap


def _graph(db: sqlite3.Connection, src: Path, rows: list[Json], stats: Json) -> None:
    """`edge` from the export's `graph-*.jsonl`; a name the index rows do not have gets a `thm` row of kind `?`."""
    by_name = {str(r["theorem_name"]): j for j, r in enumerate(rows)}
    unknown = 0
    next_id = len(rows) + 1
    n_edges = 0
    db.execute("CREATE TEMP TABLE stage(p INTEGER, c INTEGER, via INTEGER)")
    batch: list[tuple[int, int, int]] = []
    for e in _read_jsonl(src, "graph-*.jsonl"):
        ids: list[int] = []
        for nm in (str(e["parent"]), str(e["child"])):
            j = by_name.get(nm)
            if j is None:
                unknown += 1
                by_name[nm] = j = next_id - 1
                db.execute("INSERT INTO thm(id, name, kind) VALUES(?,?,?)", (next_id, nm, "?"))
                next_id += 1
            ids.append(j + 1)
        via: list[str] = e.get("via") or []
        batch.append((ids[0], ids[1], (1 if "statement" in via else 0) | (2 if "solution" in via else 0)))
        n_edges += 1
        if len(batch) >= _STAGE:
            db.executemany("INSERT INTO stage VALUES(?,?,?)", batch)
            batch.clear()
    db.executemany("INSERT INTO stage VALUES(?,?,?)", batch)
    db.execute(
        "INSERT INTO edge SELECT p, c, via FROM stage WHERE true ORDER BY p, c "
        "ON CONFLICT(p, c) DO UPDATE SET via = via | excluded.via"
    )
    db.execute("DROP TABLE stage")
    stats["edges"] = db.execute("SELECT COUNT(*) FROM edge").fetchone()[0]
    stats["edge_lines"] = n_edges
    stats["graph_names_not_in_index"] = unknown


def _finish(db: sqlite3.Connection, p: _Parsed, rows: list[Json], stats: Json) -> None:
    """`defn` cut to the names a statement mentions, the indexes, the full-text terms' counts, the key counts."""
    stats["defn_declared"] = db.execute("SELECT COUNT(*) FROM defn").fetchone()[0]
    # Definitions/ declares millions of names, mostly data tables; one no statement mentions never decides a match
    db.execute("DELETE FROM defn WHERE name NOT IN (SELECT name FROM const)")
    db.executescript(POST)
    db.execute("INSERT INTO fts(fts) VALUES('optimize')")
    db.executescript(TERM_DF)
    # the same key on several theorems is a duplicate statement, not a hash collision
    for kn, kv in SK.KINDS.items():
        shared = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(c),0) FROM (SELECT COUNT(*) c FROM k WHERE kind=? GROUP BY h HAVING c>1)",
            (kv,),
        ).fetchone()
        stats[f"{kn}_keys"] = db.execute("SELECT COUNT(DISTINCT h) FROM k WHERE kind=?", (kv,)).fetchone()[0]
        stats[f"{kn}_shared_keys"] = shared[0]
        stats[f"{kn}_theorems_on_shared_keys"] = shared[1]
        stats[f"{kn}_64bit_collisions"] = p.collisions[kn]
    stats["theorems"] = p.n_thm
    stats["by_status"] = dict(db.execute("SELECT status, COUNT(*) FROM thm WHERE kind='T' GROUP BY status").fetchall())
    stats["definitions"] = sum(1 for r in rows if r.get("status") == "Definition")
    stats["defn_names"] = db.execute("SELECT COUNT(*) FROM defn").fetchone()[0]
    stats["format"] = FORMAT


def build(src: Path, commit: str, date: str, out: Path, env: str = SK.KEY_ENV, limit: int | None = None) -> Json:
    """The index of the export checked out at `src` (its environment folder, `<checkout>/envs/<env>`), written as
    `out/index.sqlite` with its record `out/build.json`. `limit`: stop after that many theorems (a trial build)."""
    t0 = time.monotonic()
    out.mkdir(parents=True, exist_ok=True)
    db_path = out / "index.sqlite"
    tmp = out / "index.sqlite.tmp"
    if tmp.exists():
        tmp.unlink()
    db = sqlite3.connect(tmp)
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA page_size=4096;" + SCHEMA)
    fails = _Failures()
    stats: Json = {
        "commit": commit,
        "date": date,
        "env_dir": src.name,
        "key_env": env,
        "format": FORMAT,
        "failures": fails.counts,
        "examples": fails.examples,
    }
    rows = _export_rows(src)
    t_index = time.monotonic()
    stats["index_rows"] = len(rows)
    parsed = _parse(db, src, rows, env, limit, fails)
    t_parse = time.monotonic()
    cap = _constants(db, parsed, stats)
    parsed.mentions = []
    _graph(db, src, rows, stats)
    t_graph = time.monotonic()
    _finish(db, parsed, rows, stats)
    meta: Json = {
        "format": FORMAT,
        "commit": commit,
        "date": date,
        "key_env": env,
        "env_dir": src.name,
        "struct_v": SK.STRUCT_V,
        "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "informative_max_df": cap,
        "theorems": parsed.n_thm,
    }
    db.executemany("INSERT INTO meta VALUES(?,?)", ((k, json.dumps(v)) for k, v in meta.items()))
    db.commit()
    db.execute("ANALYZE")
    db.commit()
    db.execute("VACUUM")
    db.close()
    os.replace(tmp, db_path)
    t_end = time.monotonic()
    stats["seconds"] = {
        "index": round(t_index - t0, 1),
        "parse": round(t_parse - t_index, 1),
        "graph": round(t_graph - t_parse, 1),
        "finish": round(t_end - t_graph, 1),
        "total": round(t_end - t0, 1),
    }
    stats["bytes"] = db_path.stat().st_size
    stats["sha256"] = hashlib.sha256(db_path.read_bytes()).hexdigest()
    (out / "build.json").write_text(json.dumps(stats, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return stats


def _table_digest(db: sqlite3.Connection, table: str, columns: int | None = None) -> tuple[int, str]:
    """(rows, sha256) of a table's rows in the order of all its columns; `meta` without its volatile keys."""
    ncols = columns or len(db.execute(f"PRAGMA table_info({table})").fetchall())
    h = hashlib.sha256()
    n = 0
    for row in db.execute(f"SELECT * FROM {table} ORDER BY {', '.join(str(i + 1) for i in range(ncols))}"):
        if table == "meta" and row[0] in META_VOLATILE:
            continue
        cells = [c.hex() if isinstance(c, bytes) else c for c in row]
        h.update(json.dumps(cells, ensure_ascii=False).encode() + b"\n")
        n += 1
    return n, h.hexdigest()


def digest(path: Path) -> Json:
    """What two builds of the same export must share: per table its row count and a sha256 over its rows, and
    `content`, one sha256 over `CONTENT_TABLES`, the full-text postings and the schema. `layout` holds the tables
    SQLite fills by itself (the full-text segments, the planner's statistics): equal for the same SQLite, not part
    of `content`."""
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        have = {str(r[0]) for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [t for t in CONTENT_TABLES if t not in have]
        if missing:
            raise ValueError(f"{path}: no table {', '.join(missing)} (not a format {FORMAT} statement index)")
        schema = [
            [str(x) for x in r]
            for r in db.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY 2")
        ]
        tables: Json = {}
        total = hashlib.sha256(json.dumps(schema, ensure_ascii=False).encode())
        for t in CONTENT_TABLES:
            n, h = _table_digest(db, t)
            tables[t] = {"rows": n, "sha256": h}
            total.update(f"{t} {n} {h}\n".encode())
        db.execute("CREATE VIRTUAL TABLE temp.fts_terms USING fts5vocab(main, fts, instance)")
        n, h = _table_digest(db, "temp.fts_terms", 4)
        tables[FTS_TERMS] = {"rows": n, "sha256": h}
        total.update(f"{FTS_TERMS} {n} {h}\n".encode())
        layout: Json = {}
        for t in LAYOUT_TABLES:
            if t in have:
                n, h = _table_digest(db, t)
                layout[t] = {"rows": n, "sha256": h}
        meta: Json = {str(k): json.loads(v) for k, v in db.execute("SELECT k, v FROM meta")}
    finally:
        db.close()
    return {
        "content": total.hexdigest(),
        "tables": tables,
        "layout": layout,
        "meta": meta,
        "bytes": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "sqlite": sqlite3.sqlite_version,
    }
