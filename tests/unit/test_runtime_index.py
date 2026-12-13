# SPDX-License-Identifier: Apache-2.0
"""The statement index on a runner, on a small invented index built with the published index's schema: the keys and
lookups, the gate, the candidates and their stubs, the workspace's files, the prompt section, a leaf's and a hole's
Formalpedia list, the gate's confirmation and the task's index step. Nothing is fetched: the export's files come from
a dict through the injected `get`."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from prove2me_agent.runtime import index as PI
from prove2me_agent.runtime import statement_index as SI
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.task import GiveBack

Json = dict[str, Any]
COMMIT = "0123456789abcdef0123456789abcdef01234567"
ENV = "0df444a"
HEADER = "-- Formalpedia export: provenance\n-- of this file\n"
PRE = "import Mathlib\nimport Definitions.Def_P\n"
DEF_P = "namespace P\n\ndef dbl (n : ℕ) : ℕ := 2 * n\n\nend P\n"
DEF_R = "import Definitions.Def_R0\n\nnamespace R\n\ndef tri (n : ℕ) : ℕ := 3 * n\n\nend R\n"
DEF_R0 = "namespace R\n\ndef one : ℕ := 1\n\nend R\n"
DEF_S = "namespace S\n\ndef quad (n : ℕ) : ℕ := 4 * n\n\nend S\n"
MAIN = "namespace P\n\ntheorem main (x y : ℕ) : dbl x + y = y + dbl x := by\n  sorry\n\nend P\n"


def thm_file(name: str, sig: str, pre: str = PRE, opens: str = "") -> str:
    ns, short = name.rsplit(".", 1)
    return f"{HEADER}{pre}\n{opens}namespace {ns}\n\ntheorem {short} {sig} := by\n  sorry\n\nend {ns}\n"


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


SIG_MAIN = "(x y : ℕ) : dbl x + y = y + dbl x"
SIG_SWAP = "(a b : ℕ) : dbl a + b = b + dbl a"


def sol(name: str, n: int = 1, status: str = "ACCEPTED") -> Json:
    return {
        "n": n,
        "sid": f"s{n}",
        "path": f"envs/{ENV}/Solutions/Sol_{name.replace('.', '_')}_{n}.lean",
        "status": status,
    }


THMS = [
    Thm("P.main", thm_file("P.main", SIG_MAIN), status="Open"),
    Thm("P.twin", thm_file("P.twin", SIG_MAIN), sols=[sol("P.twin")]),
    Thm("P.open_twin", thm_file("P.open_twin", SIG_MAIN), status="Open"),
    Thm("P.ctx", thm_file("P.ctx", SIG_MAIN, opens="open Nat\n\n")),
    Thm("P.swap", thm_file("P.swap", SIG_SWAP)),
    Thm("P.iff", thm_file("P.iff", "(x y : ℕ) : 0 < x + y ↔ dbl x + y = y + dbl x")),
    Thm("P.dbl_pos", thm_file("P.dbl_pos", "(n : ℕ) : Even (dbl n)"), sols=[sol("P.dbl_pos")]),
    Thm(
        "P.dbl_mono",
        thm_file("P.dbl_mono", "(m n : ℕ) (h : m ≤ n) : dbl m ≤ dbl n"),
        sols=[sol("P.dbl_mono", 2, "SKETCH_ACCEPTED")],
    ),
    Thm(
        "P.modfile", thm_file("P.modfile", "(n : ℕ) : dbl n = dbl n", pre="module\n\npublic import Definitions.Def_P\n")
    ),
    Thm("P.uses_thm", thm_file("P.uses_thm", "(n : ℕ) : dbl n ≤ dbl n", pre=PRE + "import Theorems.Thm_P_twin\n")),
    Thm("Q.far", thm_file("Q.far", "(n : ℕ) (h : 0 < n) : 0 < P.dbl n + 1", pre=PRE.replace("Def_P", "Def_Q"))),
    Thm("R.tri_pos", thm_file("R.tri_pos", "(n : ℕ) : 0 ≤ tri n", pre="import Mathlib\nimport Definitions.Def_R\n")),
    Thm("S.quad_pos", thm_file("S.quad_pos", "(n : ℕ) : 0 ≤ quad n", pre="import Mathlib\nimport Definitions.Def_S\n")),
    Thm("P.disproved", thm_file("P.disproved", "(n : ℕ) : dbl n = 0"), status="Disproved"),
]
DEFN = {
    "P": [("dbl", "P.dbl")],
    "Q": [("qq", "Q.qq")],
    "R": [("tri", "R.tri")],
    "R0": [("one", "R.one")],
    "S": [("quad", "S.quad")],
}


def export_files() -> dict[str, str]:
    files = {f"envs/{ENV}/{PI.stub_path(module_of(t.name))}": t.text for t in THMS if t.text is not None}
    files |= {
        f"envs/{ENV}/Definitions/Def_P.lean": DEF_P,
        f"envs/{ENV}/Definitions/Def_Q.lean": "namespace Q\n\ndef qq : ℕ := 0\n\nend Q\n",
        f"envs/{ENV}/Definitions/Def_R.lean": DEF_R,
        f"envs/{ENV}/Definitions/Def_R0.lean": DEF_R0,
        f"envs/{ENV}/Definitions/Def_S.lean": DEF_S,
        sol("P.twin")["path"]: HEADER + "theorem twin_proof : True := by\n  trivial\n",
        sol("P.dbl_pos")["path"]: HEADER + "import Mathlib\n\ntheorem dbl_pos_proof : 0 < 1 := by\n  norm_num\n",
    }
    return files


class Fetcher:
    def __init__(self, files: dict[str, str]) -> None:
        self.files = files
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        assert url.startswith(f"{SI.EXPORT_RAW}/{COMMIT}/")
        path = url.removeprefix(f"{SI.EXPORT_RAW}/{COMMIT}/")
        if path not in self.files:
            raise OSError("404")
        return self.files[path].encode()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    p = tmp_path / "statement-index" / "index.sqlite"
    p.parent.mkdir()
    build_index(p, THMS, DEFN)
    return p


@pytest.fixture
def fetch() -> Fetcher:
    return Fetcher(export_files())


@pytest.fixture
def ctx(tmp_path: Path, db: Path, fetch: Fetcher) -> SI.Ctx:
    c = SI.context(tmp_path / "work", db, fetch)
    assert c is not None
    return c


def leaf(**kw: Any) -> Json:
    return {
        "id": "p2m-abc123",
        "theorem_name": "P.main",
        "slug": "P_main",
        "preamble": PRE,
        "formal_statement": MAIN,
        "closure": ["P"],
        **kw,
    }


def names(rows: list[Json]) -> list[str]:
    return [str(r["name"]) for r in rows]


# ----------------------------------------------------------------------------- the keys


def test_keys_are_stable_across_renamings_and_relation_sides() -> None:
    a = SI.statement_of_text(thm_file("P.a", "(x y : ℕ) (h : x ≥ y) : y + 1 ≤ x + 1"), "P.a")
    b = SI.statement_of_text(thm_file("P.b", "(u v : ℕ) (h : v ≤ u) : v + 1 ≤ u + 1"), "P.b")
    assert a is not None and b is not None
    assert a["keys"]["struct"] == b["keys"]["struct"] and a["keys"]["sig"] != b["keys"]["sig"]
    assert a["name"] == "P.a" and a["imports"] == ["Mathlib", "Definitions.Def_P"]
    assert SI.struct_form("(a b : ℝ) : a > b") == SI.struct_form("(a b : ℝ) : b < a")
    assert SI.struct_form("(a b : ℕ) : a = b + 1") == SI.struct_form("(a b : ℕ) : b + 1 = a")
    assert SI.struct_form("(p : Prop) : ∀ x : ℕ, x = x → p") == SI.struct_form("(p : Prop) (x : ℕ) (h : x = x) : p")
    assert SI.struct_form("(s : Set ℕ) : ∀ x ∈ s, x = x").endswith("∀ x ∈ #0 , x = x")
    assert SI.struct_form("[inst : Fintype α] (s : Finset α) : s = s").startswith("e #0")
    assert SI.iff_halves("(a : ℕ) : a = 1 ↔ 1 = a") == ["(a : ℕ) (_h : a = 1) : 1 = a", "(a : ℕ) (_h : 1 = a) : a = 1"]
    assert SI.iff_halves("(a : ℕ) : ∀ b, a = b ↔ b = a") == []
    assert SI.constants("(s : Finset ℕ) : ∑ i ∈ s, f i = s.card") == ["Finset", "Nat", "card"]
    assert SI.fts_body("(n : ℕ) : Nat.succ n = n + 1") == "Nat Nat.succ"
    assert SI.i64("ffffffffffffffff" + "0" * 48) == -1 and SI.i64("7" + "0" * 63) == 0x7 << 60
    assert SI.statement_of_text("import Mathlib\n\ndef d : ℕ := 1\n") is None


def test_binders_quantifiers_and_set_builders() -> None:
    toks = SI.tokens("∀ (x : ℕ) (y : ℕ), ∃! z, {w | w = x} = {v : ℕ // v = y} ∧ fun t => t")
    assert {"x", "y", "z", "w", "v", "t"} <= SI.bound_in(toks) and "∃!" in toks and "=>" in toks
    assert SI.is_ident("x") and not SI.is_ident("") and not SI.is_ident("fun") and SI.is_ident(".foo")
    assert SI.base("Set.Ici") == "Ici" and SI.base(".toReal") == "toReal" and SI.head("A.b") == "A"
    peeled = "(p : Prop) : ∀ (x : ℕ) (y : ℕ) z, x = y → z = x → p"
    assert SI.struct_form(peeled) == SI.struct_form("(p : Prop) (x y : ℕ) (z : _) (h1 : x = y) (h2 : z = x) : p")
    assert SI.struct_form("(p : Prop) : ∀ x : ℕ x = x").endswith("∀ x : Nat x = x")  # no comma: left as it is
    assert SI.struct_form("(f : ℕ → ℕ) : fun x => f x = f").endswith("fun x => #0 x = #0")
    assert "[" not in SI.struct_form("[Fintype α] [DecidableEq α] (s : Finset α) : s.card = s.card")
    assert SI.struct_form(": True") == " ⊢ True" and SI.struct_form("x y") == SI.struct_form("x y")
    assert SI.struct_form("(a : ℕ) : ¬ a > 1") == "e #0 : Nat ⊢ ¬ #0 > 1"  # a negation is left as it is
    assert SI.struct_form("(a b : ℕ) : a = b ∧ b = a") == "e #0 : Nat ; e #1 : Nat ⊢ #0 = #1 ∧ #1 = #0"
    assert SI.struct_form("(x : ℝ) : ↑x = x.toNNReal") == "e #0 : Real ⊢ #0 = #0.toNNReal"
    assert SI.struct_form("{a} (b) : a = b") == SI.struct_form("(a : _) (b : _) : a = b")
    assert SI.constants("(x : ℝ) : x.toNNReal = 1 ∧ (2 : ℕ) = 2") == ["Nat", "Real", "toNNReal"]


def test_theorem_sig_finds_the_named_theorem_levels_and_namespaces() -> None:
    text = (
        "namespace A\nnamespace B\ntheorem t1 : True := by trivial\nend B\n"
        "theorem t2.{u} (α : Sort u) : α = α := rfl\n"
        "theorem _root_.t3 : 1 = 1 := rfl\nend A\n"
        "theorem t4 (n : ℕ) : n = n\n  | 0 => rfl\n  | k + 1 => rfl\n"
    )
    t = SI.theorem_sig(text, "A.B.t1")
    assert t is not None and t.name == "A.B.t1" and t.sig == ": True"
    t2 = SI.theorem_sig(text, "A.t2")
    assert t2 is not None and t2.levels == ["u"] and t2.sig == "(α : Sort u) : α = α"
    t3 = SI.theorem_sig(text, "t3")
    assert t3 is not None and t3.name == "t3"
    last = SI.theorem_sig(text)
    assert last is not None and last.name == "t4" and last.sig == "(n : ℕ) : n = n"
    assert SI.theorem_sig("def x := 1\n") is None
    ctxt = SI.context_of(text, t2.cmd, t2.cmds, ["u", "v"])
    assert "open A" in ctxt and "universe u v" in ctxt


def test_the_resolver_and_opens() -> None:
    assert SI.opens_of(["open A B", "open scoped C", "open D hiding x", "open E in", "set_option a b"]) == [
        "A",
        "B",
        "D",
        "E",
    ]
    fulls = {"dbl": {"P.dbl"}, "sqrt": {"Real.sqrt"}}.get
    r = SI.resolver(fulls, ["P"], ["Real"])
    assert r("dbl") == "P.dbl" and r("sqrt") == "Real.sqrt" and r("ℕ") == "Nat" and r(".x") == ".x"
    assert r("_root_.dbl") == "P.dbl" and r("Other.dbl") == "Other.dbl"
    assert SI.resolver(None, [], [])("ℝ") == "Real"


def test_strip_header_keeps_the_code() -> None:
    assert SI.strip_header(HEADER + "\nimport Mathlib\n-- later\n") == "import Mathlib\n-- later\n"


# ----------------------------------------------------------------------------- the published index


def test_open_index_reads_the_meta_and_none_without_a_file(db: Path, tmp_path: Path) -> None:
    assert SI.open_index(tmp_path / "none.sqlite") is None
    assert SI.context(tmp_path, tmp_path / "none.sqlite") is None
    idx = SI.open_index(db)
    assert idx is not None and idx.meta["commit"] == COMMIT and idx.meta["env_dir"] == ENV
    with pytest.raises(sqlite3.OperationalError):  # read-only
        idx.db.execute("INSERT INTO meta VALUES('x', '1')")
    idx.close()


def test_lookup_finds_each_layer(ctx: SI.Ctx) -> None:
    idx = ctx.idx
    r = idx.lookup(SI.leaf_text(leaf()), "P.main")
    assert names(r["exact"]) == ["P.twin", "P.main", "P.open_twin"]  # Proved first, then Open, by name
    assert names(r["sig"]) == ["P.ctx", "P.twin", "P.main", "P.open_twin"]
    assert "P.swap" in names(r["struct"]) and r["iff_half"] == []
    q = idx.lookup(thm_file("P.q", "(a b : ℕ) (h : 0 < a + b) : dbl a + b = b + dbl a"), "P.q")
    assert names(q["iff_half"]) == ["P.iff"] and q["name"] is None
    assert r["name"]["name"] == "P.main" and r["statement"]["name"] == "P.main"
    twin = r["exact"][0]
    assert twin["statement_url"].endswith(f"/{COMMIT}/envs/{ENV}/Theorems/Thm_P_twin.lean")
    assert twin["defs"] == ["P"] and twin["accepted"] == 1 and twin["theorem_id"].startswith("id-")
    assert idx.lookup("def d := 1\n") == {"error": "no theorem in the text"}
    assert idx.by_name("nope") is None and idx.id_of("nope") is None
    assert idx.fulls("dbl") == {"P.dbl"} and idx.fulls("dbl") == {"P.dbl"}  # the second from the cache


def test_lookup_hole_uses_its_own_keys_and_open_lines(ctx: SI.Ctx) -> None:
    hole = {"key": "0" * 64, "sig": SIG_SWAP, "drop": ["open P"]}
    r = ctx.idx.lookup_hole({"hole": hole})
    assert r["exact"] == [] and "P.swap" in names(r["sig"]) and "P.twin" in names(r["struct"])
    assert ctx.idx.lookup_hole({"leaf": {"hole": hole}})["statement"] == r["statement"]
    assert "sig" in ctx.idx.lookup_hole({**hole, "sig_key": None})["statement"]["keys"]


def test_existing_proof_keeps_proved_rows_once(ctx: SI.Ctx) -> None:
    r = ctx.idx.lookup(SI.leaf_text(leaf()), "P.main")
    ep = SI.existing_proof(r)
    assert names(ep["proved"]) == ["P.twin"]
    assert names(ep["same_statement"]) == ["P.ctx"]  # P.twin is in `proved` already
    assert names(ep["near"]) == ["P.swap"]
    own = SI.existing_proof({"name": {"id": 99, "name": "X", "status": "Proved"}})
    assert names(own["proved"]) == ["X"]


def test_related_similar_and_siblings(ctx: SI.Ctx) -> None:
    idx = ctx.idx
    rel = idx.related(["dbl"], 3, set())
    assert rel and all(r["status"] == "Proved" for r in rel) and rel[0]["shared"] == ["dbl"]
    assert idx.related([], 3, set()) == [] and idx.related(["nothing"], 3, set()) == []
    ex = {i for n in ("P.dbl_pos",) if (i := idx.id_of(n)) is not None}
    assert "P.dbl_pos" not in names(idx.related(["dbl"], 20, ex))
    sim = idx.similar("(m : ℕ) : Even (dbl m)", 3, set())
    assert sim and sim[0]["name"] == "P.dbl_pos" and sim[0]["proof_url"].endswith(sol("P.dbl_pos")["path"])
    assert idx.similar("(n : T) : n = n", 3, set()) == []  # no identifier
    assert idx.similar("(n : T) : zzz n = n", 3, set()) == []  # an unknown one
    assert "P.disproved" in names(idx.similar("(n : ℕ) : dbl n = 0", 20, set(), status=None))
    sibs = idx.siblings("P.main")
    assert "P.twin" in names(sibs) and "P.main" not in names(sibs) and all(s["status"] == "Proved" for s in sibs)
    assert names(idx.siblings(defs=["R", "nope"])) == ["R.tri_pos"]
    assert names(idx.siblings(ns="S")) == ["S.quad_pos"]
    tid = idx.id_of("P.dbl_pos")
    assert tid is not None and idx.constants_of(tid) == {"Even", "Nat", "dbl"}
    assert idx.solutions(tid)[0]["status"] == "ACCEPTED"


def test_a_tiny_informative_cap_leaves_related_and_similar_empty(tmp_path: Path) -> None:
    p = tmp_path / "i.sqlite"
    build_index(p, THMS, DEFN, cap=0)
    idx = SI.open_index(p)
    assert idx is not None
    assert idx.related(["dbl"], 3, set()) == [] and idx.similar("(n : ℕ) : 0 < dbl n", 3, set()) == []


# ----------------------------------------------------------------------------- the export


def test_the_export_fetches_once_and_refuses_bad_paths(tmp_path: Path, fetch: Fetcher) -> None:
    ex = SI.Export(COMMIT, tmp_path / "fp", fetch)
    path = f"envs/{ENV}/Definitions/Def_P.lean"
    assert ex.text(path) == DEF_P and ex.text(path) == DEF_P and len(fetch.urls) == 1
    assert (tmp_path / "fp" / COMMIT / path).read_text() == DEF_P
    assert ex.text("envs/x/../../etc.lean") is None and ex.text("README.md") is None
    assert ex.text(f"envs/{ENV}/Definitions/Def_None.lean") is None  # the fetch failed
    big = SI.Export(COMMIT, tmp_path / "fp2", lambda url: b"x" * (SI.FETCH_MAX + 1))
    assert big.text(path) is None
    with pytest.raises(ValueError, match="bad export commit"):
        SI.Export("main", tmp_path)
    assert SI.export_for({"commit": COMMIT}, tmp_path).cache == tmp_path / "formalpedia"


def test_the_default_fetch_names_no_account(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    class Resp:
        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def read(self, n: int) -> bytes:
            return b"ok"

    def urlopen(req: Any, timeout: int) -> Resp:
        seen.append((req.full_url, req.get_header("User-agent"), timeout))
        return Resp()

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert SI.Export(COMMIT, Path("/nonexistent")).get("https://example.invalid/x") == b"ok"
    assert seen == [("https://example.invalid/x", "prove2me-agent", SI.FETCH_TIMEOUT_S)]


# ----------------------------------------------------------------------------- the gate


def test_the_gate_skips_confirms_or_runs(ctx: SI.Ctx, tmp_path: Path, fetch: Fetcher) -> None:
    g = SI.leaf_gate(ctx, leaf(), False)
    assert g["action"] == "confirm" and g["exact"] == ["P.twin"] and g["confirm"] == ["P.twin", "P.ctx"]
    assert g["open_exact"] == ["P.open_twin"] and g["by"] == "formalpedia:P.twin" and g["commit"] == COMMIT
    assert "P.swap" in g["near"] and not g["self"]
    cal = SI.leaf_gate(ctx, leaf(), True)
    assert cal["action"] == "run" and cal["calibration"] and cal["by"] == "formalpedia:P.twin"
    # the leaf itself Proved: skip
    p = tmp_path / "self.sqlite"
    build_index(p, [Thm("P.main", thm_file("P.main", SIG_MAIN))], DEFN)
    c2 = SI.context(tmp_path / "w2", p, fetch)
    assert c2 is not None
    g2 = SI.leaf_gate(c2, leaf(), False)
    assert g2["action"] == "skip" and g2["self"] and g2["by"] == "formalpedia:P.main"
    # nothing like it: run
    other = leaf(theorem_name="P.other", formal_statement=MAIN.replace("main", "other").replace("+ y", "* y"))
    g3 = SI.leaf_gate(ctx, other, False)
    assert g3["action"] == "run" and g3["by"] is None
    assert SI.leaf_gate(None, leaf(), False) == {"action": "run", "index": None}
    assert SI.lookup(ctx, text="def d := 1\n")["error"]


# ----------------------------------------------------------------------------- the stubs


def test_axiom_stub_turns_the_sorry_theorem_into_an_axiom() -> None:
    text = thm_file("P.twin", SIG_MAIN).replace("theorem", "noncomputable theorem")
    st = SI.axiom_stub(text, "P.twin", COMMIT)
    assert st is not None
    assert st.startswith(SI.STUB_HEAD.format(name="P.twin", commit=COMMIT[:12]))
    assert f"axiom twin {SIG_MAIN}\nend P\n" in st and ":= by" not in st and "noncomputable" not in st
    assert SI.axiom_stub(text.replace("by\n  sorry", "by\n  simp"), "P.twin") is None
    assert SI.axiom_stub(text, "P.other") is None
    assert SI.axiom_stub("theorem t : True\n", "t") is None  # no `:=`
    assert SI.axiom_stub("theorem t : True := trivial\n", "t") is None  # no `sorry`


def test_module_file() -> None:
    assert SI.module_file("module\n\npublic import A\n") and not SI.module_file("-- module\nimport A\n")


def rows(ctx: SI.Ctx, *ns: str) -> list[SI.Cand]:
    out: list[SI.Cand] = []
    for n in ns:
        r = ctx.idx.by_name(n)
        assert r is not None
        out.append((r, "related"))
    return out


def test_build_fp_stubs_the_importable_and_says_why_not(ctx: SI.Ctx) -> None:
    missing: Json = {"id": 999, "name": "P.gone", "module": "Theorems.Thm_P_gone", "status": "Proved", "kind": "T"}
    cands: list[SI.Cand] = [
        *rows(ctx, "P.twin", "P.twin", "P.modfile", "P.uses_thm", "R.tri_pos", "S.quad_pos"),
        (missing, "near"),
    ]
    fp = SI.build_fp(ctx, cands, ["P"], base=None, plain_only=True)
    assert fp["commit"] == COMMIT and fp["env_dir"] == ENV
    assert [i["name"] for i in fp["imports"]] == ["P.twin", "R.tri_pos"]
    assert fp["imports"][0] == {
        "module": "Theorems.Thm_P_twin",
        "name": "P.twin",
        "path": f"envs/{ENV}/Theorems/Thm_P_twin.lean",
        "via": "related",
        "theorem_id": fp["imports"][0]["theorem_id"],
        "author": "a1",
    }
    assert [d["slug"] for d in fp["defs"]] == ["R", "R0"]  # R's definitions, and theirs
    why = {s["name"]: s["why"] for s in fp["skipped"]}
    assert why == {
        "P.modfile": "a Lean `module` file (its `public import`s are not read)",
        "P.uses_thm": "imports a platform theorem",
        "S.quad_pos": "another paper's definitions (one such import only)",
        "P.gone": "no statement file",
    }
    # without plain_only the module file passes the module check, and has no plain definitions import to walk
    fp2 = SI.build_fp(ctx, rows(ctx, "P.modfile"), ["P"], base=None, plain_only=False)
    assert [i["name"] for i in fp2["imports"]] == ["P.modfile"] and "skipped" not in fp2
    # the base comes first and counts towards the cap
    base = {"imports": [{"module": f"Theorems.Thm_X{k}", "name": f"X{k}"} for k in range(SI.IMPORT_CAP)], "defs": []}
    assert SI.build_fp(ctx, rows(ctx, "P.twin"), ["P"], base=base, plain_only=True)["imports"] == base["imports"]


def test_build_fp_refuses_missing_large_or_module_definitions(ctx: SI.Ctx, fetch: Fetcher) -> None:
    fetch.files[f"envs/{ENV}/Definitions/Def_R0.lean"] = "module\n\nnamespace R\nend R\n"
    fp = SI.build_fp(ctx, rows(ctx, "R.tri_pos"), [], base=None, plain_only=True)
    assert fp["imports"] == [] and fp["skipped"][0]["why"] == "its definitions are missing or too large"
    del fetch.files[f"envs/{ENV}/Definitions/Def_S.lean"]
    fp = SI.build_fp(ctx, rows(ctx, "S.quad_pos"), [], base=None, plain_only=True)
    assert fp["imports"] == [] and fp["skipped"][0]["why"] == "its definitions are missing or too large"


def test_build_fp_refuses_definitions_that_import_a_theorem(tmp_path: Path, db: Path) -> None:
    files = export_files()
    files[f"envs/{ENV}/Definitions/Def_S.lean"] = "import Theorems.Thm_P_twin\n" + DEF_S
    c = SI.context(tmp_path / "w", db, Fetcher(files))
    assert c is not None
    fp = SI.build_fp(c, rows(c, "S.quad_pos"), [], base=None, plain_only=True)
    assert fp["imports"] == [] and fp["skipped"][0]["why"] == "its definitions are missing or too large"


def test_write_ws_writes_stubs_definitions_and_the_allowed_list(tmp_path: Path, fetch: Fetcher, ctx: SI.Ctx) -> None:
    fp = SI.build_fp(ctx, rows(ctx, "P.twin", "R.tri_pos"), ["P"], base=None, plain_only=True)
    fp["imports"].append(
        {"module": "Theorems.Thm_P_gone", "name": "P.gone", "path": f"envs/{ENV}/Theorems/Thm_P_gone.lean"}
    )
    ws = tmp_path / "ws"
    (ws / "Definitions").mkdir(parents=True)
    (ws / "Definitions" / "Def_R0.lean").write_text("-- the closure's own\n")
    done = SI.write_ws(ws, fp, tmp_path / "work", fetch)
    assert done == ["Theorems.Thm_P_twin", "Theorems.Thm_R_tri_pos"]
    assert (ws / "Theorems" / "Thm_P_twin.lean").read_text().count("axiom twin") == 1
    assert (ws / "Definitions" / "Def_R.lean").read_text() == DEF_R
    assert (ws / "Definitions" / "Def_R0.lean").read_text() == "-- the closure's own\n"
    assert (ws / "Theorems" / SI.ALLOWED_FILE).read_text() == (
        "Theorems.Thm_P_twin P.twin\nTheorems.Thm_R_tri_pos R.tri_pos\n"
    )
    assert SI.write_ws(tmp_path / "ws2", {"commit": COMMIT}, tmp_path / "work", fetch) == []
    assert (tmp_path / "ws2" / "Theorems" / SI.ALLOWED_FILE).read_text() == ""


# ----------------------------------------------------------------------------- the prompt section


def test_prompt_section_lists_imports_then_similar_proofs(ctx: SI.Ctx) -> None:
    fp = SI.build_fp(ctx, rows(ctx, "P.dbl_pos"), ["P"], base=None, plain_only=True)
    sim = ctx.idx.similar("(m : ℕ) : Even (dbl m)", 3, set())
    assert sim[0]["name"] == "P.dbl_pos"
    text = SI.prompt_section(ctx, fp, sim)
    assert text.startswith(SI.FP_HEAD) and "- `P.dbl_pos`: `import Theorems.Thm_P_dbl_pos`\n" in text
    assert SI.FP_SIMILAR in text and "norm_num" in text and "provenance" not in text
    assert "(`import Theorems.Thm_P_dbl_pos`), an accepted proof" in text
    other = SI.prompt_section(ctx, {"imports": [{"name": "P.x", "module": "Theorems.Thm_P_x"}]}, sim)
    assert SI.FP_NOT_IMPORTABLE in other
    assert SI.prompt_section(ctx, {"imports": []}, sim) == ""
    short = SI.prompt_section(ctx, fp, sim, cap=len(text) - 60)
    assert SI.FP_SIMILAR not in short  # no room for a proof
    long_proof = HEADER + "theorem p : True := by\n" + "  trivial\n" * 600
    ctx.export.cache.joinpath(COMMIT, sol("P.dbl_pos")["path"]).write_text(long_proof)
    trimmed = SI.prompt_section(ctx, fp, sim)
    assert "-- [...]" in trimmed and len(trimmed) <= SI.SIMILAR_CHARS


# ----------------------------------------------------------------------------- leaves and holes


def test_enrich_leaf_offers_candidates_and_its_prompt(ctx: SI.Ctx) -> None:
    out = SI.enrich_leaf(ctx, leaf(), False, True)
    fp = out["fp"]
    got = [i["name"] for i in fp["imports"]]
    assert got[:2] == ["P.twin", "P.ctx"] and "P.main" not in got and "P.modfile" not in got
    assert [i["via"] for i in fp["imports"]][:3] == ["exact", "sig", "near"]
    assert len(got) <= SI.IMPORT_CAP and fp["candidates"] == got[: PI.PREPASS_CANDIDATES]
    assert fp["exact"] == ["P.twin"] and fp["exclude"] == ["P.main"] and fp["hits"]["exact"] == 1
    assert fp["prompt"].startswith(SI.FP_HEAD)
    assert SI.enrich_leaf(None, leaf(), False, True) == leaf()


def test_a_calibration_leaf_is_offered_no_copy_of_itself(ctx: SI.Ctx) -> None:
    fp = SI.enrich_leaf(ctx, leaf(), True, True)["fp"]
    got = [i["name"] for i in fp["imports"]]
    assert not {"P.twin", "P.ctx", "P.swap"} & set(got)
    assert {"P.twin", "P.ctx", "P.swap", "P.main"} <= set(fp["exclude"]) and fp["exact"] == []


def test_enrich_leaf_of_a_theorem_not_in_the_index_uses_closure_and_namespace(ctx: SI.Ctx) -> None:
    lf = leaf(theorem_name="P.fresh", formal_statement=MAIN.replace("main", "fresh"))
    fp = SI.enrich_leaf(ctx, lf, False, True)["fp"]
    assert fp["hits"]["siblings"] >= 1 and "P.fresh" in fp["exclude"]


def hole_leaf(sig: str = SIG_SWAP) -> Json:
    return {
        "id": "p2m-abc123",
        "theorem_name": "p2m_hole",
        "closure": ["P"],
        "preamble": PRE + "\nopen P",
        "formal_statement": f"theorem p2m_hole {sig} := by\n  sorry\n",
        "hole": {"key": "f" * 64, "sig": sig, "sig_key": H.signature_key(sig), "drop": ["open P"]},
    }


def test_enrich_hole_inherits_then_adds_its_own_candidates(ctx: SI.Ctx) -> None:
    lf = SI.enrich_leaf(ctx, leaf(), False, True)
    hl = hole_leaf()
    hl["preamble"] = PI.with_imports(str(hl["preamble"]), ["Theorems.Thm_P_twin"])
    out = SI.enrich_hole(ctx, hl, lf, own_paper=True, plain_only=True)
    fp = out["fp"]
    got = [i["name"] for i in fp["imports"]]
    assert got[0] == "P.twin"  # inherited from the outline, its file imports it
    assert "P.swap" in got and "P.main" not in got
    assert "P.twin" not in fp["candidates"] and "P.swap" in fp["candidates"]
    assert fp["hits"]["other_paper"] >= 0 and fp["exclude"] == lf["fp"]["exclude"]
    for m in (i["module"] for i in fp["imports"]):
        assert f"import {m}" in out["preamble"]
    assert out["hole"] == hl["hole"]  # the key is not touched
    assert SI.enrich_hole(None, hl, lf, own_paper=True, plain_only=True) is hl
    assert SI.PublishedIndex(ctx).enrich_hole(hl, lf, own_paper=True, plain_only=True) == out


def test_enrich_hole_without_hits_keeps_its_preamble(ctx: SI.Ctx) -> None:
    hl = hole_leaf("(n : ℕ) : n = n")
    out = SI.enrich_hole(ctx, hl, leaf(theorem_name="Z.unknown", closure=[]), own_paper=True, plain_only=True)
    assert out["fp"]["imports"] == [] and out["preamble"] == hl["preamble"] and out["fp"]["prompt"] == ""


def test_own_paper_only_drops_other_papers_and_ranks_by_shared_constants(ctx: SI.Ctx) -> None:
    lf = leaf()
    far = ctx.idx.by_name("Q.far")
    pos = ctx.idx.by_name("P.dbl_pos")
    twin = ctx.idx.by_name("P.twin")
    mono = ctx.idx.by_name("P.dbl_mono")
    sq = ctx.idx.by_name("S.quad_pos")
    assert far and pos and twin and mono and sq
    cands: list[SI.Cand] = [(sq, "exact"), (far, "related"), (sq, "similar"), (mono, "similar"), (pos, "sibling")]
    got, sim, dropped = SI.own_paper_only(ctx, cands, [far, pos], lf, "(n : ℕ) : 0 < dbl n")
    assert [(r["name"], v) for r, v in got] == [
        ("S.quad_pos", "exact"),
        ("P.dbl_mono", "similar"),
        ("P.dbl_pos", "sibling"),
    ]
    assert names(sim) == ["P.dbl_pos"] and dropped == 2
    got2, _, _ = SI.own_paper_only(ctx, cands, [], lf, "(n : ℕ) : n = n")  # no resolved constant: the index's order
    assert [r["name"] for r, _ in got2][1:] == ["P.dbl_mono", "P.dbl_pos"]
    assert SI.same_paper({"name": "P.Sub.x", "defs": []}, lf) and SI.same_paper({"name": "Q.y", "defs": ["P"]}, lf)
    assert not SI.same_paper({"name": "Q.y", "defs": []}, lf) and not SI.same_paper({"name": "top"}, leaf(closure=[]))
    assert SI.resolved_constants(ctx, "(n : ℕ) : dbl n = tri n + x") == {"dbl", "tri"}


def test_the_lookups_survive_a_broken_index(ctx: SI.Ctx) -> None:
    ctx.idx.db.close()
    assert SI.resolved_constants(ctx, "(n : ℕ) : dbl n = 0") == set()  # nothing cached yet: the query fails
    assert SI.row_constants(ctx, {"id": 1}) == set()


def test_candidates_survive_a_failing_sibling_query(ctx: SI.Ctx, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*a: object, **k: object) -> list[Json]:
        raise sqlite3.OperationalError("x")

    monkeypatch.setattr(ctx.idx, "siblings", broken)
    look = SI.lookup(ctx, text=SI.leaf_text(leaf()), name="P.main")
    cands, hits, _ = SI.candidates(
        ctx, look, SIG_MAIN, sib_name="P.main", sib_defs=None, sib_ns=None, exclude={"P.main"}
    )
    assert hits["siblings"] == 0 and cands


def test_no_index_inherits_the_outline_imports_its_file_has() -> None:
    lf = leaf(fp={"commit": COMMIT, "env_dir": ENV, "imports": [{"module": "Theorems.Thm_P_twin", "name": "P.twin"}]})
    hl = hole_leaf()
    assert PI.NoIndex().enrich_hole(hl, lf, own_paper=True, plain_only=True) == hl
    hl2 = {**hl, "preamble": PI.with_imports(str(hl["preamble"]), ["Theorems.Thm_P_twin"])}
    out = PI.NoIndex().enrich_hole(hl2, lf, own_paper=True, plain_only=True)
    assert out["fp"]["imports"] == lf["fp"]["imports"]


def test_names_imported() -> None:
    fp = {"imports": [{"module": "Theorems.Thm_A", "name": "A.a"}, {"module": "Theorems.Thm_B", "name": "B.b"}]}
    text = "import Mathlib\nimport Theorems.Thm_B\nimport Theorems.Thm_A\nimport Theorems.Thm_B\n"
    assert PI.names_imported(fp, text) == ["B.b", "A.a"] and PI.names_imported(None, text) == []


# ----------------------------------------------------------------------------- the gate's confirmation


@dataclass
class FakeOps:
    """Extraction's Lean runs, answered from a script."""

    closed: bool = True
    proved: bool = True
    verify_ok: bool = True
    skeleton_text: str | None = "import Mathlib\n\ntheorem solution (x y : ℕ) : x + y = y + x := by\n  sorry\n"
    timed_out: bool = False
    calls: list[tuple[str, int | None]] = field(default_factory=list[tuple[str, "int | None"]])

    def build(self, lf: Json, text: str, out: Path) -> Json:
        raise AssertionError("not used")

    def verify(self, lf: Json, text: str, out: Path) -> Json:
        self.calls.append(("verify", None))
        assert "import Theorems.Thm_P_twin" in text
        return {"ok": self.verify_ok, "outcome": "ok" if self.verify_ok else "compile_error", "build_s": 30}

    def check(self, lf: Json, text: str, out: Path, timeout: int | None = None, cpu_s: int | None = None) -> Json:
        self.calls.append(("check", timeout))
        assert cpu_s is None and lf["hole"] == {"key": "leaf"}
        return {"outcome": "proved" if self.proved else "compile_error", "axioms": ["P.twin"], "build_s": 3}

    def try_build(self, lf: Json, text: str, out: Path, timeout: int, cpu_s: int | None) -> Json:
        self.calls.append(("try", timeout))
        assert cpu_s is None and "formalpedia" not in text  # the tactic texts, not their names
        rel = "Solutions/Sol_P_main.lean"
        if self.closed:
            return {"rc": 0, "output": "", "rel": rel, "timed_out": self.timed_out}
        first = text.count("\n", 0, text.index("example")) + 1
        return {"rc": 1, "output": f"error: {rel}:{first + 1}:2: no", "rel": rel, "timed_out": False}

    def skeleton(self, lf: Json) -> str | None:
        return self.skeleton_text

    def ops(self) -> X.Ops:
        return X.Ops(
            build=self.build, verify=self.verify, check=self.check, skeleton=self.skeleton, try_build=self.try_build
        )


def test_confirm_leaf_checks_the_first_closing_hit(tmp_path: Path) -> None:
    lf = leaf(fp={"imports": [{"module": "Theorems.Thm_P_twin", "name": "P.twin"}], "exact": ["P.twin"]})
    fo = FakeOps()
    sk = str(fo.skeleton_text)
    c = SI.confirm_leaf(lf, sk, fo.ops(), tmp_path / "fp", 120)
    assert c["by"] == "formalpedia:P.twin" and c["proof"]["by"] == "formalpedia:P.twin"
    assert c["proof"]["task"] == "p2m-abc123" and "exact P.twin" in c["proof"]["text"]
    assert c["proof"]["check"]["axioms"] == ["P.twin"]
    assert fo.calls[0] == ("try", X.PREPASS_TRY_S + 120) and fo.calls[1][0] == "check"
    assert json.loads((tmp_path / "fp" / "prepass.json").read_text())["by"] == "formalpedia:P.twin"
    fo2 = FakeOps(proved=False)
    c2 = SI.confirm_leaf(lf, sk, fo2.ops(), tmp_path / "fp2", 120)
    assert c2["by"] is None and c2["proof"] is None and c2["prepass"]["checked"][0]["outcome"] == "compile_error"
    fo3 = FakeOps(closed=False)
    assert SI.confirm_leaf(lf, sk, fo3.ops(), tmp_path / "fp3", 120)["prepass"]["closed"] == []
    fo4 = FakeOps(timed_out=True)
    assert SI.confirm_leaf(lf, sk, fo4.ops(), tmp_path / "fp4", 120)["prepass"]["timed_out"]
    bad = SI.confirm_leaf(lf, "def x := 1\n", fo.ops(), tmp_path / "fp5", 120)
    assert bad == {"by": None, "proof": None, "prepass": bad["prepass"]} and bad["prepass"]["skipped"]


def test_confirm_leaf_stops_checking_when_time_is_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fp = {
        "imports": [{"module": "Theorems.Thm_P_a", "name": "P.a"}, {"module": "Theorems.Thm_P_b", "name": "P.b"}],
        "exact": ["P.a", "P.b"],
    }
    clock = iter([0.0, 0.0, 10_000.0, 10_000.0])
    monkeypatch.setattr(SI, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    fo = FakeOps(proved=False)
    c = SI.confirm_leaf(leaf(fp=fp), str(fo.skeleton_text), fo.ops(), tmp_path, 0)
    assert [x["tactic"] for x in c["prepass"]["checked"]] == ["formalpedia:P.a"] and c["prepass"]["s"] == 10_000.0


# ----------------------------------------------------------------------------- the task's index step


def spec(role: str = "skeleton", gen: int = 1, group: str = "main") -> Json:
    return {
        "task": "t1-p2m-abc123-o1",
        "leaf": "L01",
        "trial": "t1",
        "group": group,
        "theorem": "P.main",
        "v5": {"role": role, "gen": gen, "task": "t1-p2m-abc123-o1"},
    }


Logs = list[str]


def logger() -> tuple[Logs, Callable[[str], None]]:
    out: Logs = []
    return out, out.append


def test_index_leaf_without_an_index(tmp_path: Path) -> None:
    lines, log = logger()
    assert SI.index_leaf(spec(), leaf(), tmp_path, "ref", None, FakeOps().ops(), log, False) == (None, leaf())
    with pytest.raises(GiveBack, match="pinned"):
        SI.index_leaf(spec(), leaf(), tmp_path, "ref", None, FakeOps().ops(), log, True)
    assert lines == []


def test_index_leaf_confirms_through_the_import(ctx: SI.Ctx, tmp_path: Path) -> None:
    lines, log = logger()
    raw = tmp_path / "raw"
    fo = FakeOps()
    res, lf = SI.index_leaf(spec(), leaf(), raw, "ref/x", ctx, fo.ops(), log, True)
    assert res is not None and res["outcome"] == "formalpedia_import" and res["checks_passed"]
    assert res["raw_ref"] == "ref/x" and res["score"]["formalpedia"]["gate"] == "confirm"
    assert res["score"]["detail"] == "formalpedia:P.twin" and res["score"]["rounds"] == 0
    assert [i["name"] for i in lf["fp"]["imports"]] == ["P.twin", "P.ctx"] and lf["fp"]["candidates"] == []
    assert "exact P.twin" in (raw / "solution.lean").read_text()
    rec = json.loads((raw / "formalpedia.json").read_text())
    assert rec["gate"]["action"] == "confirm" and rec["verify"]["ok"] and rec["confirm"]["by"] == "formalpedia:P.twin"
    assert "proof" not in rec["confirm"] and lines == [
        "[t1-p2m-abc123-o1] formalpedia_import: formalpedia:P.twin; no model task"
    ]
    assert ("try", X.PREPASS_TRY_S + SI.CONFIRM_BASE_S) in fo.calls


def test_index_leaf_runs_the_model_when_the_confirmation_fails(ctx: SI.Ctx, tmp_path: Path) -> None:
    for fo, why in (
        (FakeOps(verify_ok=False), {"skipped": "the statement with its import did not compile (compile_error)"}),
        (FakeOps(skeleton_text=None), {"skipped": "no skeleton for the leaf"}),
        (FakeOps(proved=False), None),
    ):
        raw = tmp_path / str(len(fo.calls)) / str(id(fo))
        lines, log = logger()
        res, lf = SI.index_leaf(spec(), leaf(), raw, "ref", ctx, fo.ops(), log, False)
        assert res is None and lf["fp"]["exact"] == ["P.twin"]  # the leaf as enrich_leaf made it
        rec = json.loads((raw / "formalpedia.json").read_text())
        if why is not None:
            assert rec["confirm"] == why
        else:
            assert rec["confirm"]["by"] is None
        assert json.loads((raw / "formalpedia-leaf.json").read_text())["hits"]["exact"] == 1
        assert lines[-1].startswith("[t1-p2m-abc123-o1] index: ")


def test_index_leaf_skips_a_leaf_proved_on_the_platform(tmp_path: Path, fetch: Fetcher) -> None:
    p = tmp_path / "self.sqlite"
    build_index(p, [Thm("P.main", thm_file("P.main", SIG_MAIN))], DEFN)
    c = SI.context(tmp_path / "w", p, fetch)
    assert c is not None
    _, log = logger()
    res, lf = SI.index_leaf(spec(), leaf(), tmp_path / "raw", "ref", c, FakeOps().ops(), log, False)
    assert res is not None and res["outcome"] == "formalpedia_proved" and not res["checks_passed"]
    assert lf == leaf() and not (tmp_path / "raw" / "solution.lean").exists()
    assert json.loads((tmp_path / "raw" / "formalpedia.json").read_text())["gate"]["action"] == "skip"


def test_index_leaf_gates_only_a_first_skeleton_and_never_calibration(ctx: SI.Ctx, tmp_path: Path) -> None:
    for sp in (spec(gen=2), spec(role="rest"), spec(group="calibration")):
        raw = tmp_path / f"{sp['v5']['role']}-{sp['v5']['gen']}-{sp['group']}"
        res, lf = SI.index_leaf(sp, leaf(), raw, "ref", ctx, FakeOps().ops(), logger()[1], False)
        assert res is None and lf["fp"]["imports"]
        if sp["group"] == "calibration":
            assert json.loads((raw / "formalpedia.json").read_text())["gate"]["action"] == "run"
            assert "P.twin" not in [i["name"] for i in lf["fp"]["imports"]]
        else:
            assert not (raw / "formalpedia.json").exists()
