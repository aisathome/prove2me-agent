# SPDX-License-Identifier: Apache-2.0
"""The statement index on a runner: our index of Formalpedia (prove2me's public Apache-2.0 export), read-only, and
what a task asks it. The index is built by `statement_index_build` (`p2m-runtime statement-index build`) and
published as one SQLite file (`P2M_STATEMENT_INDEX`); this module only reads it.

Is a statement already stated or proved on prove2me, and what is it related to? Four layers per theorem of the
export's environment, as the index's builder wrote them:

  1. exact / sig   the hole ledger's own key (`holes.text.statement_key` of the statement and its context) and the
                   statement alone (`signature_key`);
  2. struct        binder names made canonical, binder kinds merged, leading `∀` binders and `→` hypotheses moved into
                   the binders, the binders sorted, one top-level relation in canonical form; `iff_half`: each
                   direction of an `A ↔ B` theorem;
  3. constants     the identifiers a statement mentions that it does not bind (IDF-weighted "related" query);
  4. graph         a theorem's definitions and namespace (siblings); and BM25 over the free identifiers ("similar"),
                   with pointers to the matches' accepted proofs in the export.

A key here must equal the builder's for the same text: both sides call the one implementation in `statement_keys`.

What a task does with it (scaffold v22):

- The gate (`leaf_gate`, `index_leaf`): an outline task's first skeleton of a leaf. The leaf itself Proved on the
  platform: no task. Another Proved theorem with its statement: our Lean check through the import (`confirm_leaf`),
  then no model task. A calibration leaf is never gated, nor is an isolated bench's leaf that never submits
  (`measured_bench`); neither is offered its own statement's copies.
- Imports (`build_fp`, `write_ws`): prove2me accepts a proof whose `import Theorems.Thm_<slug>` are all Proved. In a
  workspace each imported theorem becomes `Theorems/Thm_<slug>.lean` with its statement as an `axiom` of the same
  name (`axiom_stub`), so `#print axioms` names the ones a proof uses, and `Theorems/P2M_ALLOWED` lists them for the
  sandbox's checker. At most IMPORT_CAP imports per leaf or hole.
- The prompt section (`prompt_section`): the importable results and how the most similar ones were proved.
- A hole's lookup (`enrich_hole`, behind `index.Index` as `PublishedIndex`): only its own paper's suggestions.

The export's files (statements, definitions, accepted proofs) are fetched from the export's public GitHub raw URL at
the index's commit and cached under `<work>/formalpedia/<commit>/`. The export is read in either of its layouts
(flat, or sharded into `hex_XX/hex_YY/` folders with module names to match); a workspace always gets the flat module
names the platform and a leaf's text use: a row's `module` is flat, and a fetched file's platform imports are
rewritten flat before it is written or shown (`statement_keys.flat_imports`). The rules are the research runtime's
(`p2m_index`, `statement_index`) for scaffold v22.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, assert_never

from prove2me_agent.runtime import index as PI
from prove2me_agent.runtime import lean_text
from prove2me_agent.runtime import records as R
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime import statement_keys as SK
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.task import GiveBack

Json = dict[str, Any]
Log = Callable[[str], None]
Get = Callable[[str], bytes]
GateAction = Literal["run", "skip", "confirm"]

KEY_ENV = SK.KEY_ENV  # the ledger's environment key, part of every exact key (the index's `key_env`)
KINDS = SK.KINDS  # the `k` table's key kinds
STATUS_ORDER = {"Proved": 0, "Disproved": 1, "Open": 2}

IMPORT_CAP = 8  # Formalpedia imports per leaf or hole (each is a module Lake builds in every check)
SIMILAR_N = 3  # similar proved statements with their proofs in a prompt
SIMILAR_CHARS = 4000  # the prompt section's length cap
RELATED_N = 2  # related (shared rare constants) statements among the imports
STUB_MAX = 64 << 10  # a statement file larger than this is not imported
EXTRA_DEFS_MAX = 256 << 10  # definitions fetched for imports beyond the leaf's closure, in all (they build each check)
# imports that need another paper's definitions, per leaf or hole: those modules build in every check, and
# Formalpedia reuse is mostly within one paper
EXTRA_DEF_IMPORTS = 1
FETCH_MAX = 2 << 20
FETCH_TIMEOUT_S = 30
CONFIRM_BASE_S = 120  # the confirm pre-pass's allowance for the imports' load, at least
ALLOWED_FILE = "P2M_ALLOWED"  # Theorems/P2M_ALLOWED: "<module> <name>" per import (the sandbox's p2m-check reads it)
EXPORT_RAW = "https://raw.githubusercontent.com/prove2me/formalpedia"
USER_AGENT = "prove2me-agent"

# The prompt section (what the model reads about the imports). Kept here, not under data/prompts: scaffold v22's
# declaration does not pin it, and a pinned text would change that declaration.
FP_HEAD = (
    "\n## Proved results you may import (Formalpedia)\n\nThese theorems are proved on prove2me in this "
    "environment. You may import exactly these modules and use the theorems by name (our check and prove2me "
    "accept them; prove2me credits their authors); no other `Theorems.*` import is allowed. Their statements "
    "are in `Theorems/` (as `axiom`s, for our local check).\n\n"
)
FP_SIMILAR = "\n### How similar statements were proved\n"
FP_NOT_IMPORTABLE = "not importable here: for its method only"
STUB_HEAD = (
    "-- Formalpedia `{name}` (Proved; export {commit}): its statement as an axiom for our local check.\n"
    "-- prove2me ACCEPTs a proof whose imported platform theorems are all Proved (their bodies are `sorry`\n"
    "-- there); here `#print axioms` names the ones a proof uses.\n"
)

_NAME = re.compile(r"^[A-Za-z_][\w']*(?:\.[A-Za-z_][\w']*)*$")
# a file of the export, in the flat layout or the sharded one (two `hex_XX` folders above the file)
_PATH = re.compile(
    r"^envs/[0-9a-z]+/(?:Theorems|Definitions|Solutions)/(?:hex_[0-9a-f]{2}/hex_[0-9a-f]{2}/)?[A-Za-z0-9_.'-]+\.lean$"
)
_DEF_IMPORT = re.compile(r"^Definitions\.Def_([A-Za-z0-9_']+)$")
_MODULE_FILE = re.compile(r"^[ \t]*module[ \t]*$", re.M)


# ----------------------------------------------------------------------------- the published index (read-only)

_ROW = ("id", "name", "theorem_id", "kind", "status", "module", "defs", "author", "accepted", "sketch")


def _status_rank(status: object) -> int:
    return STATUS_ORDER.get(str(status), 9)  # dispatch: ok (a sort rank; other statuses last)


class StatementIndex:
    """The published index, opened read-only."""

    def __init__(self, path: Path) -> None:
        self.path = path
        uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
        self.db = sqlite3.connect(uri, uri=True, check_same_thread=False)
        self.meta: Json = {str(k): json.loads(v) for k, v in self.db.execute("SELECT k, v FROM meta")}
        self._fulls: dict[str, set[str]] = {}
        self._export_module: dict[int, str] = {}  # a row's module as the export names it (sharded or flat)

    def close(self) -> None:
        self.db.close()

    def proof_url(self, path: str) -> str:
        return f"{EXPORT_RAW}/{self.meta['commit']}/{path}"

    def _rows(self, ids: Iterable[int], extra: dict[int, Json] | None = None) -> list[Json]:
        ids = list(ids)
        if not ids:
            return []
        q = ",".join("?" * len(ids))
        out: list[Json] = []
        sql = f"SELECT id, name, tid, kind, status, module, defs, author, nacc, nsketch FROM thm WHERE id IN ({q})"
        for r in self.db.execute(sql, ids):
            d: Json = dict(zip(_ROW, r, strict=True))
            if d["module"]:
                # the export's module finds the file; a row's `module` is the flat name a workspace imports
                self._export_module[int(d["id"])] = str(d["module"])
                if d["kind"] == "T":
                    d["statement_url"] = self.proof_url(self.statement_path(d))
                d["module"] = SK.flat_module(str(d["module"]))
            d["defs"] = [x for x in str(d["defs"] or "").split(",") if x]
            if extra and d["id"] in extra:
                d.update(extra[d["id"]])
            out.append(d)
        return sorted(out, key=lambda d: (_status_rank(d["status"]), d["name"]))

    def statement_path(self, row: Json) -> str:
        """The export's path of a row's statement file, in the layout the index was built from."""
        module = self._export_module.get(int(row["id"])) or str(row["module"])  # dispatch: ok (a row from a record)
        if SK.flat_module(module) == module:
            return f"envs/{self.meta['env_dir']}/Theorems/{module.removeprefix('Theorems.')}.lean"
        return f"envs/{self.meta['env_dir']}/{SK.module_path(module)}"

    def by_key(self, kind: str, hexkey: str) -> list[Json]:
        ids = [
            int(r[0]) for r in self.db.execute("SELECT thm FROM k WHERE kind=? AND h=?", (KINDS[kind], SK.i64(hexkey)))
        ]
        return self._rows(ids)

    def by_name(self, name: str) -> Json | None:
        i = self.id_of(name)
        return self._rows([i])[0] if i is not None else None

    def id_of(self, name: str) -> int | None:
        r = self.db.execute("SELECT id FROM thm WHERE name=?", (name,)).fetchone()
        return int(r[0]) if r else None

    def fulls(self, b: str) -> set[str]:
        """The full names of the platform constants (declared in Definitions/) whose last component is `b`."""
        if b not in self._fulls:
            self._fulls[b] = {str(r[0]) for r in self.db.execute("SELECT full FROM defn WHERE name=?", (b,))}
        return self._fulls[b]

    def lookup_keys(self, keys: dict[str, str | None], name: str | None = None) -> Json:
        """{"name": the theorem of that name, "exact"/"sig"/"struct": matches, "iff_half": theorems `A ↔ B` of which
        this statement (struct key) is one direction} (each a list of theorem rows)."""
        out: Json = {k: self.by_key(k, v) for k, v in keys.items() if k in KINDS and v}
        if st := keys.get("struct"):
            out["iff_half"] = self.by_key("iff_half", st)
        if name:
            out["name"] = self.by_name(name)
        return out

    def lookup(self, text: str, name: str | None = None) -> Json:
        st = SK.statement_of_text(text, name, str(self.meta.get("key_env") or KEY_ENV), self.fulls)
        if not st:
            return {"error": "no theorem in the text"}
        return {
            "statement": {k: st[k] for k in ("name", "sig", "keys", "consts")},
            **self.lookup_keys(st["keys"], st["name"]),
        }

    def lookup_hole(self, hole: Json) -> Json:
        """A hole leaf (or its `hole` object, or a ledger statement record): its own exact and sig keys, our struct
        key with its scope lines' `open`s."""
        h: Json = hole.get("hole") or R.obj(R.obj(hole, "leaf"), "hole") or hole
        sig = str(h["sig"])
        res = SK.resolver(self.fulls, [], SK.opens_of(R.arr(h, "drop")))
        keys: dict[str, str | None] = {
            "exact": h.get("key"),
            "sig": h.get("sig_key") or H.signature_key(sig),
            "struct": SK.struct_key(sig, res),
        }
        return {"statement": {"sig": sig, "keys": keys, "consts": SK.constants(sig)}, **self.lookup_keys(keys)}

    def related(self, consts: Iterable[str], n: int, exclude: set[int], status: str | None = "Proved") -> list[Json]:
        """Theorems ranked by IDF-weighted Jaccard over their informative constants (`informative_max_df`)."""
        names = list(consts)
        if not names:
            return []
        q0 = ",".join("?" * len(names))
        cs = {
            int(r[0]): (str(r[1]), int(r[2]), float(r[3]))
            for r in self.db.execute(f"SELECT id, name, df, idf FROM const WHERE name IN ({q0})", names)
        }
        cap = self.meta["informative_max_df"]
        inf = {c: v for c, v in cs.items() if v[1] <= cap}
        if not inf:
            return []
        wq = sum(v[2] for v in inf.values())
        q = ",".join("?" * len(inf))
        sql = (
            "SELECT m.thm, SUM(c.idf) AS inter, t.cw FROM mention m JOIN const c ON c.id=m.c JOIN thm t ON t.id=m.thm "
            f"WHERE m.c IN ({q})" + (" AND t.status=?" if status else "") + " GROUP BY m.thm"
        )
        args: list[object] = [*inf, *([status] if status else [])]
        scored: list[tuple[float, float, int]] = []
        for tid, inter, cw in self.db.execute(sql, args):
            if tid in exclude:
                continue
            union = wq + (cw or 0) - inter
            scored.append((inter / union if union > 0 else 0.0, inter, int(tid)))
        scored.sort(reverse=True)
        top = scored[:n]
        shared: dict[int, Json] = {}
        for s, _inter, tid in top:
            got = [
                str(r[0])
                for r in self.db.execute(
                    "SELECT c.name FROM mention m JOIN const c ON c.id=m.c "
                    f"WHERE m.thm=? AND m.c IN ({q}) ORDER BY c.df",
                    [tid, *inf],
                )
            ]
            shared[tid] = {"score": round(s, 3), "shared": got[:8]}
        rows = self._rows([t for _, _, t in top], shared)
        return sorted(rows, key=lambda d: -d["score"])

    def solutions(self, tid: int) -> list[Json]:
        """Pointers to a theorem's proofs in the export."""
        cols = ("n", "sid", "path", "sha256", "status", "author", "lines")
        sql = "SELECT n, sid, path, sha256, status, author, lines FROM sol WHERE thm=? ORDER BY n"
        return [dict(zip(cols, r, strict=True)) for r in self.db.execute(sql, (tid,))]

    def similar(self, sig: str, n: int, exclude: set[int], status: str | None = "Proved") -> list[Json]:
        """BM25 over the statements' free identifiers (FTS5), with pointers to each match's accepted proofs. Query
        terms in more than the informative share of statements are dropped."""
        words = sorted({w.lower() for w in re.findall(r"\w+", SK.fts_body(sig))})
        if not words:
            return []
        q0 = ",".join("?" * len(words))
        df = {str(r[0]): int(r[1]) for r in self.db.execute(f"SELECT term, df FROM fdf WHERE term IN ({q0})", words)}
        words = [w for w in words if df.get(w)]
        if not words:
            return []
        cap = self.meta["informative_max_df"]
        rare = [w for w in words if df[w] <= cap]
        if not rare:  # only ubiquitous identifiers (`Nat`, `Real`): BM25 has nothing to rank by
            return []
        q = " OR ".join('"' + w.replace('"', '""') + '"' for w in rare)
        ranked = [
            (int(t), float(sc))
            for t, sc in self.db.execute(
                "SELECT rowid, rank FROM fts WHERE fts MATCH ? ORDER BY rank LIMIT ?", (q, max(200, 20 * n))
            ).fetchall()
        ]
        st = {r["id"]: r["status"] for r in self._rows([t for t, _ in ranked])} if status else {}
        hits = [(tid, sc) for tid, sc in ranked if tid not in exclude and (not status or st.get(tid) == status)][:n]
        extra: dict[int, Json] = {}
        for tid, sc in hits:
            sols = [x for x in self.solutions(tid) if x["status"] == "ACCEPTED"]
            extra[tid] = {
                "bm25": round(-sc, 2),
                "solutions": sols,
                "proof_url": self.proof_url(sols[0]["path"]) if sols else None,
            }
        return sorted(self._rows([t for t, _ in hits], extra), key=lambda d: -d["bm25"])

    def siblings(
        self,
        name: str | None = None,
        defs: list[str] | None = None,
        ns: str | None = None,
        status: str | None = "Proved",
        limit: int = 100,
    ) -> list[Json]:
        """Theorems that import any of the same Definitions modules (statement edges) or share the namespace."""
        i = self.id_of(name) if name else None
        if i is not None:
            r = self.db.execute("SELECT defs, ns FROM thm WHERE id=?", (i,)).fetchone()
            defs = defs or [x for x in str(r[0] or "").split(",") if x]
            ns = ns if ns is not None else r[1]
        counts: dict[int, int] = {}
        for d in defs or []:
            j = self.id_of(d)
            if j is None:
                continue
            for (p,) in self.db.execute("SELECT p FROM edge WHERE c=? AND via & 1", (j,)):
                counts[int(p)] = counts.get(int(p), 0) + 1
        if ns:
            for (p,) in self.db.execute("SELECT id FROM thm WHERE ns=? AND kind='T'", (ns,)):
                counts.setdefault(int(p), 0)
        if i is not None:
            counts.pop(i, None)
        rows = [
            x
            for x in self._rows(list(counts), {k: {"shared_defs": v} for k, v in counts.items()})
            if x["kind"] == "T" and (not status or x["status"] == status)
        ]
        return sorted(rows, key=lambda d: (-d["shared_defs"], _status_rank(d["status"]), d["name"]))[:limit]

    def constants_of(self, tid: int) -> set[str]:
        """The constants a theorem's statement mentions."""
        sql = "SELECT c.name FROM mention m JOIN const c ON c.id = m.c WHERE m.thm = ?"
        return {str(r[0]) for r in self.db.execute(sql, (tid,))}


def open_index(path: Path) -> StatementIndex | None:
    """The index at `path`, or None when there is none there (callers then skip: the index is an optimisation)."""
    return StatementIndex(path) if path.is_file() else None


def existing_proof(found: Json) -> Json:
    """What a task asks before spending a model: {"proved": Proved theorems with the exact key (or the leaf's own
    name), "same_statement": Proved theorems with the same statement in another context (sig key), "near": Proved
    theorems with the same struct key or of which it is one `↔` direction}. `found`: the lookup's result. Every match
    is a candidate for Lean to confirm through the import, never a hit by similarity alone."""

    def pr(rows: list[Json]) -> list[Json]:
        return [x for x in rows if x["status"] == "Proved"]

    out: Json = {"proved": [], "same_statement": [], "near": []}
    seen: set[int] = set()
    own = [found["name"]] if found.get("name") else []
    for slot, rows in (
        ("proved", pr(R.arr(found, "exact")) + pr(own)),
        ("same_statement", pr(R.arr(found, "sig"))),
        ("near", pr(R.arr(found, "struct")) + pr(R.arr(found, "iff_half"))),
    ):
        for x in rows:
            if x["id"] not in seen:
                seen.add(x["id"])
                out[slot].append(x)
    return out


# ----------------------------------------------------------------------------- the export's files


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
        data: bytes = r.read(FETCH_MAX + 1)
        return data


class Export:
    """Files of the export commit the index was built from (GitHub raw), cached under <cache>/<commit>/."""

    def __init__(self, commit: str, cache: Path, get: Get | None = None) -> None:
        if not re.fullmatch(r"[0-9a-f]{7,40}", commit or ""):
            raise ValueError(f"bad export commit {commit!r}")
        self.commit, self.cache = commit, cache
        self.get: Get = get or _fetch

    def url(self, path: str) -> str:
        return f"{EXPORT_RAW}/{self.commit}/{path}"

    def text(self, path: str) -> str | None:
        """The file's text, or None (a bad path, a fetch error, over FETCH_MAX)."""
        if not _PATH.match(path or "") or ".." in path:
            return None
        f = self.cache / self.commit / path
        if f.exists():
            return f.read_text(errors="replace")
        try:
            data = self.get(self.url(path))
        except OSError:
            return None
        if len(data) > FETCH_MAX:
            return None
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(f".tmp{os.getpid()}")
        tmp.write_bytes(data)
        tmp.replace(f)
        return data.decode(errors="replace")


def export_for(fp: Json, work: Path, get: Get | None = None) -> Export:
    return Export(str(fp["commit"]), work / "formalpedia", get)


# ----------------------------------------------------------------------------- the index and its context


@dataclass
class Ctx:
    """The index and its export, for one task's child (the stage keeps one)."""

    idx: StatementIndex
    export: Export
    env_dir: str


def context(work: Path, path: Path, get: Get | None = None) -> Ctx | None:
    """The Ctx of the index at `path`, or None when there is none (callers then skip the index's steps)."""
    idx = open_index(path)
    if idx is None:
        return None
    env_dir = str(idx.meta.get("env_dir") or PI.DEFAULT_ENV_DIR)
    return Ctx(idx, Export(str(idx.meta["commit"]), work / "formalpedia", get), env_dir)


def importable(r: Json, exclude: Iterable[str] = ()) -> bool:
    return (
        r.get("status") == "Proved"
        and r.get("kind") == "T"
        and bool(r.get("module"))
        and str(r["module"]).startswith("Theorems.Thm_")
        and bool(_NAME.match(r.get("name") or ""))
        and r["name"] not in exclude
    )


def lookup(
    ctx: Ctx, *, text: str | None = None, name: str | None = None, hole: Json | None = None, exclude: Iterable[str] = ()
) -> Json:
    """The gate's question: {"proved", "same_statement", "near": Proved rows (existing_proof), "open_exact": exact
    hits that are not Proved, "self": the leaf itself is Proved}. `exclude`: names never offered (`self` aside)."""
    idx = ctx.idx
    r = idx.lookup_hole(hole) if hole else idx.lookup(text or "", name)
    if r.get("error"):
        return {"error": r["error"], "proved": [], "same_statement": [], "near": [], "open_exact": [], "self": False}
    ep = existing_proof(r)
    ex = set(exclude)
    self_ = bool(name) and any(x["name"] == name for x in ep["proved"])

    def keep(rows: list[Json]) -> list[Json]:
        return [x for x in rows if x["name"] not in ex and x["name"] != name]

    return {
        "proved": keep(ep["proved"]),
        "same_statement": keep(ep["same_statement"]),
        "near": keep(ep["near"]),
        "open_exact": [x for x in R.arr(r, "exact") if x["status"] != "Proved" and x["name"] != name],
        "self": self_,
    }


def leaf_text(lf: Json) -> str:
    return str(lf["preamble"]).rstrip() + "\n\n" + str(lf["formal_statement"]).strip() + "\n"


def leaf_gate(ctx: Ctx | None, lf: Json, calibration: bool) -> Json:
    """{"action": "run" | "skip" | "confirm", "self", "exact", "confirm", "open_exact", "same_statement", "near", "by",
    "commit"}: skip when the leaf itself is Proved on the platform; confirm (our Lean check through the import) when
    another Proved theorem has its statement (exact key, or the same statement up to binder order and kinds); a
    calibration leaf always runs (the hit is recorded)."""
    if ctx is None:
        return {"action": "run", "index": None}
    name = str(lf["theorem_name"])
    look = lookup(ctx, text=leaf_text(lf), name=name)
    exact = [str(x["name"]) for x in look["proved"] if importable(x)]
    confirm = exact + [str(x["name"]) for x in look["same_statement"] if importable(x) and x["name"] not in exact]
    action: GateAction = "run" if calibration else "skip" if look["self"] else "confirm" if confirm else "run"
    return {
        "action": action,
        "self": look["self"],
        "exact": exact,
        "confirm": confirm,
        "open_exact": [x["name"] for x in look["open_exact"]],
        "same_statement": [x["name"] for x in look["same_statement"]],
        "near": [x["name"] for x in look["near"]],
        "by": f"formalpedia:{name}" if look["self"] else (f"formalpedia:{confirm[0]}" if confirm else None),
        "commit": ctx.idx.meta.get("commit"),
        **({"calibration": True} if calibration else {}),
    }


# ----------------------------------------------------------------------------- the candidates and their stubs

Via = Literal["exact", "sig", "near", "related", "similar", "sibling"]
Cand = tuple[Json, Via]


def candidates(
    ctx: Ctx,
    look: Json,
    sig: str,
    *,
    sib_name: str | None,
    sib_defs: list[str] | None,
    sib_ns: str | None,
    exclude: set[str],
) -> tuple[list[Cand], Json, list[Json]]:
    """(candidate rows with how each was found, in priority order: exact, same statement, near, related, similar,
    siblings; the hit counts per layer; the top similar rows, for the prompt). Only importable rows, never `exclude`."""
    idx = ctx.idx
    ex_ids = {i for n in exclude if (i := idx.id_of(n)) is not None}
    rel = idx.related(SK.constants(sig), RELATED_N + 3, ex_ids)
    sim = idx.similar(sig, SIMILAR_N + 3, ex_ids)
    try:
        sibs = idx.siblings(sib_name, defs=sib_defs, ns=sib_ns) if (sib_name or sib_defs or sib_ns) else []
    except sqlite3.Error:  # a sibling query never stops a task
        sibs = []
    out: list[Cand] = []
    seen: set[int] = set()

    def add(rows: list[Json], via: Via, k: int | None = None) -> None:
        n = 0
        for r in rows:
            if k is not None and n >= k:
                break
            if not importable(r, exclude) or r["id"] in seen:
                continue
            seen.add(r["id"])
            out.append((r, via))
            n += 1

    add(look["proved"], "exact")
    add(look["same_statement"], "sig")
    add(look["near"], "near")
    add(rel, "related", RELATED_N)
    add(sim, "similar", SIMILAR_N)
    add(sibs, "sibling")
    hits = {
        "exact": len(look["proved"]),
        "open_exact": len(look["open_exact"]),
        "sig": len(look["same_statement"]),
        "near": len(look["near"]),
        "related": sum(importable(r, exclude) for r in rel),
        "similar": sum(importable(r, exclude) for r in sim),
        "siblings": sum(importable(r, exclude) for r in sibs),
    }
    return out, hits, [r for r in sim if importable(r, exclude)][:SIMILAR_N]


def axiom_stub(text: str, name: str, commit: str = "") -> str | None:
    """A Formalpedia statement file (preamble, then `theorem <name> ... := by sorry`) with that theorem as an `axiom`
    of the same name and type (its `sorry` proof gone): `#print axioms` of a proof that uses it then lists it by name,
    and nothing else of the file changes. None when the file has no such shape (a proof other than `sorry`)."""
    t = SK.strip_header(text)
    code = H.blank(t)
    short = name.split(".")[-1]
    m = next((x for x in SK.THM_HEAD.finditer(code) if x.group(2).rstrip(".").split(".")[-1] == short), None)
    if not m:
        return None
    assign = lean_text._assign_at(code, m.end())  # pyright: ignore[reportPrivateUsage] - the skeleton's own `:=` finder
    if assign < 0:
        return None
    s = H.SORRY.search(code, assign)
    if not s or code[assign + 2 : s.start()].strip() not in ("", "by"):
        return None
    lead = re.sub(r"\b(?:noncomputable|nonrec)\s+", "", t[m.start() : m.start(1)])
    return (
        STUB_HEAD.format(name=name, commit=commit[:12])
        + t[: m.start()]
        + lead
        + "axiom"
        + t[m.end(1) : assign].rstrip()
        + "\n"
        + t[s.end() :].lstrip("\n")
    )


def module_file(text: str) -> bool:
    """A Lean `module` file (the module system's header line `module`): its imports are `public import ...`."""
    return bool(_MODULE_FILE.search(H.blank(text)))


def _platform_import(mods: list[str]) -> bool:
    return any(x.startswith(("Theorems.", "Solutions.")) for x in mods)


def build_fp(
    ctx: Ctx, cands: list[Cand], closure: Iterable[str] | None, *, base: Json | None, plain_only: bool
) -> Json:
    """The `fp` of a leaf or hole: up to IMPORT_CAP imports (those of `base` first, e.g. the outline's own), each with
    the definitions it needs beyond the closure (within EXTRA_DEFS_MAX in all, at most EXTRA_DEF_IMPORTS imports with
    another paper's definitions); a candidate whose statement file cannot be fetched or turned into a stub, or that
    imports another platform theorem, is left out. `plain_only`: a statement or definition file in Lean's module
    system (`module`, then `public import ...`) is left out too, since the walk reads plain `import` lines only."""
    env = ctx.env_dir
    fp: Json = {
        "commit": ctx.idx.meta["commit"],
        "env_dir": env,
        "imports": list(R.arr(base, "imports")),
        "defs": list(R.arr(base, "defs")),
    }
    have = {i["module"] for i in fp["imports"]}
    known = set(closure or []) | {d["slug"] for d in fp["defs"]}
    spent = 0
    foreign = 0
    skipped: list[Json] = []
    for r, via in cands:
        if len(fp["imports"]) >= IMPORT_CAP:
            break
        if r["module"] in have:
            continue
        path = ctx.idx.statement_path(r)
        text = ctx.export.text(path)
        if text is None or len(text) > STUB_MAX or axiom_stub(text, r["name"], fp["commit"]) is None:
            skipped.append({"name": r["name"], "why": "no statement file" if text is None else "not a stub"})
            continue
        if plain_only and module_file(SK.strip_header(text)):
            skipped.append({"name": r["name"], "why": "a Lean `module` file (its `public import`s are not read)"})
            continue
        mods = H.imports_of(SK.strip_header(text))
        if _platform_import(mods):
            skipped.append({"name": r["name"], "why": "imports a platform theorem"})
            continue
        need: list[Json] = []
        ok = True
        # the export's own module names (they find the files); a slug is the flat name's
        stack = [x for x in mods if _DEF_IMPORT.match(SK.flat_module(x))]
        while stack and ok:
            dmod = stack.pop()
            dm = _DEF_IMPORT.match(SK.flat_module(dmod))
            assert dm is not None
            slug = dm.group(1)
            if slug in known or any(d["slug"] == slug for d in need):
                continue
            dpath = f"envs/{env}/{SK.module_path(dmod)}"
            dt = ctx.export.text(dpath)
            if dt is None or spent + sum(len(d["_t"]) for d in need) + len(dt) > EXTRA_DEFS_MAX:
                ok = False
                break
            if plain_only and module_file(SK.strip_header(dt)):
                ok = False
                break
            need.append({"slug": slug, "path": dpath, "_t": dt})
            dmods = H.imports_of(SK.strip_header(dt))
            stack += [x for x in dmods if _DEF_IMPORT.match(SK.flat_module(x))]
            if _platform_import(dmods):
                ok = False
        if not ok:
            skipped.append({"name": r["name"], "why": "its definitions are missing or too large"})
            continue
        if need and foreign >= EXTRA_DEF_IMPORTS:
            skipped.append({"name": r["name"], "why": "another paper's definitions (one such import only)"})
            continue
        foreign += bool(need)
        spent += sum(len(d["_t"]) for d in need)
        known |= {d["slug"] for d in need}
        fp["defs"] += [{"slug": d["slug"], "path": d["path"]} for d in need]
        fp["imports"].append(
            {
                "module": r["module"],
                "name": r["name"],
                "path": path,
                "via": via,
                "theorem_id": r.get("theorem_id"),
                "author": r.get("author"),
            }
        )
        have.add(r["module"])
    if skipped:
        fp["skipped"] = skipped[:20]
    return fp


def write_ws(ws: Path, fp: Json, work: Path, get: Get | None = None) -> list[str]:
    """The workspace's Formalpedia files: each import's stub in Theorems/, the extra definitions in Definitions/ (a
    closure module already there stays), and Theorems/P2M_ALLOWED. Returns the modules written (a failed fetch leaves
    its import out: a file that imports it then fails to build, and our scan refuses it)."""
    ex = export_for(fp, work, get)
    (ws / "Theorems").mkdir(parents=True, exist_ok=True)
    (ws / "Definitions").mkdir(parents=True, exist_ok=True)
    for d in R.arr(fp, "defs"):
        f = ws / "Definitions" / f"Def_{d['slug']}.lean"
        if not f.exists() and (t := ex.text(d["path"])) is not None:
            f.write_text(SK.flat_imports(t))
    done: list[str] = []
    for i in R.arr(fp, "imports"):
        t = ex.text(i["path"])
        st = axiom_stub(SK.flat_imports(t), i["name"], fp["commit"]) if t is not None else None
        if st is None:
            continue
        (ws / PI.stub_path(i["module"])).write_text(st)
        done.append(str(i["module"]))
    names = {i["module"]: i["name"] for i in R.arr(fp, "imports")}
    (ws / "Theorems" / ALLOWED_FILE).write_text("".join(f"{m} {names[m]}\n" for m in done))
    return done


# ----------------------------------------------------------------------------- the prompt section


def _proof_text(ex: Export, row: Json) -> str | None:
    sols = [s for s in R.arr(row, "solutions") if s.get("status") == "ACCEPTED"]
    t = ex.text(sols[0]["path"]) if sols else None
    return SK.flat_imports(SK.strip_header(t)).strip() if t else None


def prompt_section(ctx: Ctx, fp: Json, similar: list[Json], cap: int = SIMILAR_CHARS) -> str:
    """The prompt's section: the importable results (name, import line), then how the most similar ones were proved
    (accepted proofs, each trimmed), in at most `cap` characters. Empty without imports."""
    if not fp.get("imports"):
        return ""
    lines = "".join(f"- `{i['name']}`: `import {i['module']}`\n" for i in fp["imports"])
    text = FP_HEAD + lines
    mods = PI.modules(fp)
    proofs = [(r, p) for r in similar[:SIMILAR_N] if (p := _proof_text(ctx.export, r))]
    if proofs:
        left = cap - len(text) - len(FP_SIMILAR)
        each = left // len(proofs) - 60
        if each > 200:
            text += FP_SIMILAR
            for r, p in proofs:
                body = p if len(p) <= each else p[:each].rsplit("\n", 1)[0] + "\n-- [...]"
                how = f"`import {r['module']}`" if r.get("module") in mods else FP_NOT_IMPORTABLE
                text += f"\n`{r['name']}` ({how}), an accepted proof:\n```lean\n{body}\n```\n"
    return text[:cap]


# ----------------------------------------------------------------------------- leaves and holes


def _ns_of(name: str) -> str | None:
    return name.rsplit(".", 1)[0] if "." in name else None


def enrich_leaf(ctx: Ctx | None, lf: Json, calibration: bool, plain_only: bool) -> Json:
    """The leaf with its `fp` (imports, the prompt section, hits) for an outline task; unchanged without an index. A
    calibration leaf (a proved statement that measures the model) is offered none of its own statement's copies: its
    exact, same-statement and near hits join the excluded names, for its holes too."""
    if ctx is None:
        return lf
    name = str(lf["theorem_name"])
    look = lookup(ctx, text=leaf_text(lf), name=name, exclude={name})
    excl = {name}
    if calibration:
        excl |= {x["name"] for k in ("proved", "same_statement", "near") for x in look[k]}
        nothing: list[Json] = []
        look = {**look, "proved": nothing, "same_statement": nothing, "near": nothing}
    st = SK.statement_of_text(leaf_text(lf), name) or {}
    sig = str(st.get("sig") or "")
    known = ctx.idx.id_of(name) is not None
    cands, hits, sim = candidates(
        ctx,
        look,
        sig,
        sib_name=name if known else None,
        sib_defs=None if known else list(R.arr(lf, "closure")),
        sib_ns=None if known else _ns_of(name),
        exclude=excl,
    )
    fp = build_fp(ctx, cands, lf.get("closure"), base=None, plain_only=plain_only)
    fp.update(
        hits=hits,
        candidates=[i["name"] for i in fp["imports"]][: PI.PREPASS_CANDIDATES],
        exact=[r["name"] for r, via in cands if via == "exact"],
        exclude=sorted(excl),
    )
    fp["prompt"] = prompt_section(ctx, fp, sim)
    return {**lf, "fp": fp}


def enrich_hole(ctx: Ctx | None, hl: Json, lf: Json, own_paper: bool, plain_only: bool) -> Json:
    """A hole leaf with its `fp`: the outline's own Formalpedia imports that its file has, then the hole's candidates
    (its parent theorem, and the parent leaf's excluded names, never), the import lines in its preamble (after the
    key was computed: keys stay those of a run without the index), the prompt section and the hit counts.
    `own_paper`: the suggestions only from the hole's own paper (own_paper_only)."""
    if ctx is None:
        return hl
    parent = str(lf["theorem_name"])
    exclude = {parent, *R.arr(R.obj(lf, "fp"), "exclude")}
    h: Json = hl["hole"]
    look = lookup(ctx, hole=hl, exclude=exclude)
    known = ctx.idx.id_of(parent) is not None
    cands, hits, sim = candidates(
        ctx,
        look,
        str(h["sig"]),
        sib_name=parent if known else None,
        sib_defs=None if known else list(R.arr(lf, "closure")),
        sib_ns=None if known else _ns_of(parent),
        exclude=exclude,
    )
    if own_paper:
        cands, sim, other = own_paper_only(ctx, cands, sim, lf, str(h["sig"]))
        hits = {**hits, "other_paper": other}
    inherited: Json | None = None
    if lf.get("fp"):
        mine = set(H.imports_of(str(hl["preamble"])))
        lfp: Json = lf["fp"]
        inherited = {"imports": [i for i in R.arr(lfp, "imports") if i["module"] in mine], "defs": R.arr(lfp, "defs")}
    fp = build_fp(ctx, cands, hl.get("closure"), base=inherited, plain_only=plain_only)
    new = [i for i in fp["imports"] if not inherited or i not in inherited["imports"]]
    fp.update(
        hits=hits,
        exact=[r["name"] for r, via in cands if via == "exact" and r["module"] in PI.modules(fp)],
        candidates=[i["name"] for i in new if i["via"] != "sibling"][: PI.PREPASS_CANDIDATES],
        exclude=sorted(exclude),
    )
    fp["prompt"] = prompt_section(ctx, fp, sim)
    out = {**hl, "fp": fp}
    if fp["imports"]:
        out["preamble"] = PI.with_imports(str(hl["preamble"]), [i["module"] for i in fp["imports"]])
    return out


SAME_STATEMENT: tuple[Via, ...] = ("exact", "sig", "near")  # hits on the hole's own statement: reuse, not suggestions


def same_paper(row: Json, lf: Json) -> bool:
    """A Formalpedia theorem of the leaf's paper: it shares one of the leaf's definitions (its closure) or the leaf
    theorem's namespace (the paper's, on prove2me: `A.Main.fact_7_6` -> `A.Main`)."""
    if set(R.arr(lf, "closure")) & set(R.arr(row, "defs")):
        return True
    ns = _ns_of(str(lf.get("theorem_name") or ""))
    rns = _ns_of(str(row.get("name") or ""))
    return bool(ns and rns and (rns == ns or rns.startswith(ns + ".") or ns.startswith(rns + ".")))


def resolved_constants(ctx: Ctx, sig: str) -> set[str]:
    """The statement's constants that the index resolves to a definition of the export: the paper's and the
    library's notions, not its variables."""
    out: set[str] = set()
    for c in SK.constants(sig):
        try:
            if ctx.idx.fulls(c):
                out.add(c)
        except sqlite3.Error:  # an index without the table: no ranking
            return set()
    return out


def row_constants(ctx: Ctx, row: Json) -> set[str]:
    try:
        return ctx.idx.constants_of(int(row["id"]))
    except sqlite3.Error:
        return set()


def own_paper_only(
    ctx: Ctx, cands: list[Cand], sim: list[Json], lf: Json, sig: str
) -> tuple[list[Cand], list[Json], int]:
    """A hole's suggestions (related, similar, siblings) only from its own paper (same_paper), ranked by the resolved
    constants they share with the hole's statement (more first; ties keep the index's order). Hits on the hole's own
    statement (exact, same statement, near) stay first and are never dropped. Returns (candidates, similar rows for
    the prompt, how many suggestions of other papers were dropped)."""
    keep: list[Cand] = [(r, via) for r, via in cands if via in SAME_STATEMENT]
    mine: list[Cand] = [(r, via) for r, via in cands if via not in SAME_STATEMENT and same_paper(r, lf)]
    dropped = sum(1 for r, via in cands if via not in SAME_STATEMENT and not same_paper(r, lf))
    rc = resolved_constants(ctx, sig)
    if rc:
        ranked = sorted(enumerate(mine), key=lambda kx: (-len(rc & row_constants(ctx, kx[1][0])), kx[0]))
        mine = [x for _, x in ranked]
    return keep + mine, [r for r in sim if same_paper(r, lf)], dropped


class PublishedIndex:
    """`index.Index` over the published index (the check's hole lookups)."""

    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx

    def enrich_hole(self, hl: Json, lf: Json, *, own_paper: bool, plain_only: bool) -> Json:
        return enrich_hole(self.ctx, hl, lf, own_paper, plain_only)


# ----------------------------------------------------------------------------- the gate's confirmation


def confirm_leaf(lf: Json, sk: str, ops: X.Ops, out: Path, base_s: float) -> Json:
    """A leaf whose statement is a Proved Formalpedia theorem: the pre-pass's compile with only the exact hits'
    tactics (`exact <name>`, ...) under the wall clock, then our full check of each that closed it until one is
    proved (while the time left allows a second). {"by", "proof", "prepass"}. `base_s`: the imports' load."""
    first, _ = PI.candidate_tactics(lf.get("fp"))
    t0 = time.monotonic()
    base = float(base_s)
    res: Json = {"by": None, "s": 0.0, "base_s": base_s, "closed": [], "timed_out": False, "checked": []}
    proof: Json | None = None
    f = X.prepass_file(sk, tuple(first))
    if f is None:
        res["skipped"] = "no skeleton shape"
        return {"by": None, "proof": None, "prepass": res}
    text, rows = f
    out.mkdir(parents=True, exist_ok=True)
    (out / "prepass.lean").write_text(text)
    hl = {**lf, "hole": {"key": "leaf"}}
    b = ops.try_build(hl, text, out, round(X.PREPASS_TRY_S + base), None)
    res["timed_out"] = bool(b.get("timed_out"))
    cands = [] if res["timed_out"] else X.prepass_closed(b.get("output") or "", b.get("rel") or "", rows)
    res["closed"] = [c["tactic"] for c in cands]
    offs = H.sorry_offsets(sk)
    for c in cands:
        left = X.PREPASS_BUDGET_S + 3 * base - (time.monotonic() - t0)
        floor = X.PREPASS_CHECK_MIN_S + 2 * base
        if left < floor and res["checked"]:
            break
        body = sk[: offs[-1]] + c["body"] + sk[offs[-1] + len("sorry") :]
        cdir = out / f"check-{re.sub(r'[^A-Za-z0-9_-]', '', c['tactic'])}"
        r = ops.check(hl, body, cdir, round(max(floor, left)), None)
        res["checked"].append({"tactic": c["tactic"], "outcome": r.get("outcome")})
        if r.get("outcome") == "proved":
            res["by"] = c["tactic"]
            check = {k: r.get(k) for k in ("outcome", "axioms", "same_expr", "build_s", "env")}
            proof = {"text": body, "task": lf["id"], "by": X.by_of(c["tactic"]), "at": X.now(), "check": check}
            break
    res["s"] = round(time.monotonic() - t0, 1)
    (out / "prepass.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
    return {"by": res["by"], "proof": proof, "prepass": res}


def _dump(x: Json) -> str:
    return json.dumps(x, ensure_ascii=False, indent=1) + "\n"


def _calibration(spec: T.ModelRun, lf: Json) -> bool:
    return spec["group"] == "calibration" or lf.get("group") == "calibration"


def measured_bench(spec: Mapping[str, Any]) -> bool:
    """An isolated bench's task that never submits (trial bench-<...>, `ledger_isolate`, no `submit`): a paired run
    measures the scaffolds on leaves that may be Proved on prove2me already, by us or by others. The gate treats its
    leaf as a calibration leaf: it always runs, and none of its own statement's copies is offered (the leaf's own
    proof in the export would end the measurement)."""
    return (
        str(spec.get("trial") or "").startswith("bench")
        and bool(spec.get("ledger_isolate"))
        and spec.get("submit") != "auto"
    )


def _measured(spec: T.ModelRun, lf: Json) -> bool:
    return _calibration(spec, lf) or measured_bench(spec)


def _confirm(ctx: Ctx, g: Json, lf: Json, raw: Path, ops: X.Ops, rec: Json) -> tuple[Json | None, Json]:
    """The confirm path of the gate: (the confirmed proof's record or None, the leaf with the hits' imports)."""
    names: list[str] = g.get("confirm") or g["exact"]
    rows: list[Cand] = [(r, "exact" if n in g["exact"] else "sig") for n in names if (r := ctx.idx.by_name(n))]
    fp = build_fp(ctx, rows, lf.get("closure"), base=None, plain_only=False)
    fp.update(exact=[i["name"] for i in fp["imports"]], candidates=[])
    lf2 = {**lf, "fp": fp}
    sk = ops.skeleton(lf2)
    c: Json | None = None
    why = "no skeleton for the leaf" if not sk else "no import could be stubbed" if not fp["imports"] else None
    if sk and not why:
        sk = PI.with_imports(sk, [i["module"] for i in fp["imports"]])
        # the statement with its imports, compiled alone: it must, and its time is the pre-pass's base
        v = ops.verify(lf2, sk, raw / "formalpedia" / "verify")
        rec["verify"] = {k: v.get(k) for k in ("ok", "outcome", "build_s")}
        if v.get("ok"):
            # twice the statement's build: the pre-pass's fresh workspace builds the definitions again
            c = confirm_leaf(lf2, sk, ops, raw / "formalpedia", max(CONFIRM_BASE_S, 2 * (v.get("build_s") or 60)))
        else:
            why = f"the statement with its import did not compile ({v.get('outcome')})"
    rec["confirm"] = {k: v for k, v in c.items() if k != "proof"} if c else {"skipped": why}
    return (c if c and c.get("by") else None), lf2


def index_leaf(
    spec: T.ModelRun, lf: Json, raw: Path, raw_ref: str, ctx: Ctx | None, ops: X.Ops, log: Log, pinned: bool
) -> tuple[Json | None, Json]:
    """The statement index at an outline (or rest) task's start: a leaf's first skeleton task is gated (the leaf
    itself Proved on the platform: no task; another Proved theorem with its statement: our check through the import,
    then no model); otherwise the leaf gets its Formalpedia imports and prompt section (`plain_only`). Returns (the
    task's result when gated, else None; the leaf). No index: (None, the leaf unchanged), or GiveBack when the spec
    pins one (`pinned`). The caller syncs the evidence."""
    if ctx is None:
        if pinned:
            raise GiveBack("the statement index is pinned and there is none here")
        return None, lf
    v5: Mapping[str, Any] = spec.get("v5") or {}
    if v5.get("role") == "skeleton" and int(v5.get("gen") or 1) == 1:
        g = leaf_gate(ctx, lf, _measured(spec, lf))
        if measured_bench(spec) and not _calibration(spec, lf):
            g.pop("calibration", None)
            g["bench"] = True
        raw.mkdir(parents=True, exist_ok=True)
        rec: Json = {"gate": g, "at": X.now()}
        outcome: str | None = None
        action: GateAction = g["action"]
        match action:
            case "skip":
                outcome = "formalpedia_proved"
            case "confirm":
                c, lf2 = _confirm(ctx, g, lf, raw, ops, rec)
                if c is not None:
                    outcome = "formalpedia_import"
                    (raw / "solution.lean").write_text(str(c["proof"]["text"]))
                    lf = lf2
            case "run":
                pass
            case _:
                assert_never(action)
        (raw / "formalpedia.json").write_text(_dump(rec))
        if outcome:
            log(f"[{spec['task']}] {outcome}: {g.get('by') or ''}; no model task")
            return _gated(spec, g, outcome, raw_ref), lf
    lf = enrich_leaf(ctx, lf, _measured(spec, lf), plain_only=True)
    fp = R.obj(lf, "fp")
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "formalpedia-leaf.json").write_text(_dump({k: v for k, v in fp.items() if k != "prompt"}))
    log(f"[{spec['task']}] index: {len(R.arr(fp, 'imports'))} imports, hits {fp.get('hits')}")
    return None, lf


def _gated(spec: T.ModelRun, g: Json, outcome: str, raw_ref: str) -> Json:
    """The result of a task the gate ended: no model ran."""
    row: Json = {
        "id": spec["task"],
        "leaf": spec["leaf"],
        "trial": spec["trial"],
        "group": spec["group"],
        "theorem": spec["theorem"],
        "outcome": outcome,
        "scored": False,
        "proved_in_round": None,
        "rounds": 0,
        "round_outcomes": [],
        "holes_by_round": [],
        "steps": 0,
        "model_min": 0,
        "awake_min": 0,
        "first_write_step": None,
        "builds": 0,
        "lean_queries": 0,
        "library_search_share": None,
        "long_turns": 0,
        "gateway_errors": 0,
        "detail": (g.get("by") or "")[:300] or None,
        "formalpedia": {
            "gate": g.get("action"),
            "by": g.get("by"),
            "exact": g.get("exact"),
            "open_exact": g.get("open_exact"),
        },
    }
    return {
        "outcome": outcome,
        "checks_passed": outcome == "formalpedia_import",
        "score": row,
        "steps": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "model_min": 0,
        "awake_min": 0,
        "raw_ref": raw_ref,
    }
