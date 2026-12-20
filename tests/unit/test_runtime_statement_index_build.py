# SPDX-License-Identifier: Apache-2.0
"""The statement index's builder on a small synthetic export (no Lean, no network): what it writes, that the reader
finds it, and the command."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from index_build import COMMIT, DATE, ENV, Layout, Shards, Thm, write_export

from prove2me_agent.runtime import cli
from prove2me_agent.runtime import statement_index as SI
from prove2me_agent.runtime import statement_index_build as B
from prove2me_agent.runtime import statement_keys as SK

Json = dict[str, Any]
PRE = "-- export: provenance\nimport Mathlib\nimport Definitions.Def_Demo\nopen scoped Classical\n\n"


def thm(body: str) -> str:
    return PRE + body


SWAP_LT = (
    "namespace Demo\n\ntheorem swap_lt (t j : ℕ) (hj : j < 2 ^ (4 * t)) : swapAdj t j < 2 ^ (4 * t) := by\n"
    "  sorry\n\nend Demo\n"
)
SWAP_TWICE = (
    "namespace Demo\n\n/-- doc -/\ntheorem swap_twice (t j : ℕ) : swapAdj t (swapAdj t j) = j := by sorry\n\nend Demo\n"
)
RENAMED = (
    "namespace Other\n\ntheorem renamed {n m : Nat} (hm : m < 2 ^ (4 * n)) : Demo.swapAdj n m < 2 ^ (4 * n) := by "
    "sorry\n\nend Other\n"
)


def sol(name: str, sid: str, status: str) -> Json:
    return {"n": 1, "sid": sid, "path": f"envs/{ENV}/Solutions/Sol_{name.replace('.', '_')}_1.lean", "status": status}


THMS = [
    Thm("Demo.swap_twice", thm(SWAP_TWICE), sols=[sol("Demo.swap_twice", "s1", "ACCEPTED")]),
    Thm("Demo.swap_lt", thm(SWAP_LT), status="Open"),
    Thm("Other.renamed", thm(RENAMED), sols=[sol("Other.renamed", "s2", "SKETCH_ACCEPTED")]),
    Thm("Other.iff", thm("theorem Other.iff (a b : ℕ) : a ≤ b ↔ Demo.swapAdj a b = b := by sorry\n")),
    Thm("Other.no_file"),
    Thm("Other.no_theorem", thm("def Other.no_theorem : ℕ := 1\n")),
    Thm("Other.wrong_name", thm("theorem Elsewhere.other (x : ℝ) : x ^ 2 ≥ 0 := by sorry\n")),
]
DEFN = {"Demo": [("swapAdj", "Demo.swapAdj")], "Unused": [("spare", "Unused.spare")]}


LAYOUTS: tuple[Layout, ...] = ("flat", "sharded", "mixed")
MODULES = [f"Definitions.Def_{s}" for s in DEFN] + ["Theorems.Thm_" + t.name.replace(".", "_") for t in THMS]


@pytest.fixture(params=LAYOUTS)
def layout(request: pytest.FixtureRequest) -> Layout:
    return request.param


@pytest.fixture
def src(tmp_path: Path, layout: Layout) -> Path:
    env = write_export(tmp_path / "export", THMS, DEFN, layout)
    with open(env / "graph-000.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"parent": "Other.renamed", "child": "Demo.swap_twice", "via": ["solution"]}) + "\n")
        fh.write(json.dumps({"parent": "Other.renamed", "child": "Demo", "via": ["solution"]}) + "\n\n")
        fh.write(json.dumps({"parent": "Gone.away", "child": "Demo", "via": ["statement"]}) + "\n")
    return env


@pytest.fixture
def built(src: Path, tmp_path: Path) -> tuple[Path, Json]:
    stats = B.build(src, COMMIT, DATE, tmp_path / "out")
    return tmp_path / "out" / "index.sqlite", stats


def test_the_reader_finds_what_the_builder_wrote(built: tuple[Path, Json], layout: Layout) -> None:
    """The contract between the two sides: a leaf whose text is the export's file is found by its exact key, the
    same statement in another context by its sig key, a renamed one by its struct key, one direction of an `↔` by the
    iff-half key. In every layout of the export: the leaf's text names its imports flat."""
    sh = Shards(layout, MODULES)
    idx = SI.open_index(built[0])
    assert idx is not None
    assert idx.meta["key_env"] == SK.KEY_ENV and idx.meta["commit"] == COMMIT and idx.meta["env_dir"] == ENV
    leaf = idx.lookup(thm(SWAP_LT), "Demo.swap_lt")
    assert [r["name"] for r in leaf["exact"]] == ["Demo.swap_lt"]
    assert leaf["name"]["status"] == "Open"
    assert sorted(r["name"] for r in leaf["struct"]) == ["Demo.swap_lt", "Other.renamed"]  # renamed binders, full name
    moved = idx.lookup(thm(SWAP_LT).replace("open scoped Classical", "open scoped Topology"), "Demo.swap_lt")
    assert moved["exact"] == [] and [r["name"] for r in moved["sig"]] == ["Demo.swap_lt"]
    hole = idx.lookup_hole({"sig": "(u v : ℕ) (h : u ≤ v) : Demo.swapAdj u v = v"})
    assert [r["name"] for r in hole["iff_half"]] == ["Other.iff"]
    twice = idx.by_name("Demo.swap_twice")
    assert twice is not None and twice["accepted"] == 1 and twice["defs"] == ["Demo"]
    assert twice["module"] == "Theorems.Thm_Demo_swap_twice"  # the name a workspace imports, whatever the layout
    assert twice["statement_url"] == f"{SI.EXPORT_RAW}/{COMMIT}/{sh.path('Theorems.Thm_Demo_swap_twice')}"
    assert idx.statement_path(twice) == sh.path("Theorems.Thm_Demo_swap_twice")
    assert ("/hex_" in twice["statement_url"]) == ("Theorems.Thm_Demo_swap_twice" in sh.sharded)
    assert bool(sh.sharded) == (layout != "flat")
    assert [s["sid"] for s in idx.solutions(twice["id"])] == ["s1"]
    assert idx.fulls("swapAdj") == {"Demo.swapAdj"}
    assert idx.fulls("spare") == set()  # declared, but no statement mentions it
    assert [r["name"] for r in idx.siblings("Demo.swap_lt", status=None)][:2] == ["Demo.swap_twice", "Other.iff"]
    assert [r["name"] for r in idx.similar("(n : ℕ) : swapAdj n n = n", 5, set(), status=None)] != []
    idx.close()


def test_the_build_record(built: tuple[Path, Json], tmp_path: Path) -> None:
    path, stats = built
    rec = json.loads((tmp_path / "out" / "build.json").read_text())
    assert rec == stats
    assert stats["failures"] == {
        "file missing": 1,
        "no theorem found": 1,
        "name differs (indexed under the export's name)": 1,
    }
    assert stats["examples"]["name differs (indexed under the export's name)"] == [
        "Other.wrong_name vs Elsewhere.other"
    ]
    assert (stats["index_rows"], stats["definitions"], stats["theorems"]) == (9, 2, 6)
    assert stats["by_status"] == {"Open": 1, "Proved": 6}
    assert (stats["defn_declared"], stats["defn_names"]) == (2, 1)
    assert (stats["edge_lines"], stats["edges"], stats["graph_names_not_in_index"]) == (9, 8, 1)
    assert stats["exact_keys"] == 5 and stats["iff_half_keys"] == 2 and stats["exact_64bit_collisions"] == 0
    assert stats["struct_shared_keys"] == 1 and stats["struct_theorems_on_shared_keys"] == 2
    assert (stats["commit"], stats["date"], stats["env_dir"], stats["key_env"]) == (COMMIT, DATE, ENV, SK.KEY_ENV)
    assert stats["format"] == B.FORMAT == 2
    assert stats["bytes"] == path.stat().st_size
    db = sqlite3.connect(path)
    assert db.execute("SELECT via FROM edge e JOIN thm p ON p.id=e.p JOIN thm c ON c.id=e.c "
                      "WHERE p.name='Other.renamed' AND c.name='Demo'").fetchone() == (3,)  # fmt: skip
    assert db.execute("SELECT kind, status FROM thm WHERE name='Gone.away'").fetchone() == ("?", None)
    assert db.execute("SELECT nacc, nsketch FROM thm WHERE name='Other.renamed'").fetchone() == (0, 1)
    meta = {k: json.loads(v) for k, v in db.execute("SELECT k, v FROM meta")}
    assert meta["informative_max_df"] == B.INFORMATIVE_MIN and meta["struct_v"] == SK.STRUCT_V
    assert meta["theorems"] == 6 and meta["format"] == 2
    db.close()
    assert not (tmp_path / "out" / "index.sqlite.tmp").exists()


def test_a_file_that_cannot_be_parsed_is_counted(src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = SK.statement_of_text

    def odd(text: str, name: str | None = None, env: str = SK.KEY_ENV, fulls: SK.Fulls | None = None) -> Json | None:
        if name == "Demo.swap_lt":
            raise RecursionError("too deep")
        return real(text, name, env, fulls)

    monkeypatch.setattr(SK, "statement_of_text", odd)
    stats = B.build(src, COMMIT, DATE, tmp_path / "out")
    assert stats["failures"]["parse error RecursionError"] == 1
    assert stats["failures"]["no theorem found"] == 2
    assert stats["theorems"] == 6 and stats["exact_keys"] == 4


def test_a_path_outside_the_export_or_an_unreadable_file_is_counted(src: Path, tmp_path: Path) -> None:
    (tmp_path / "private.lean").write_text("theorem Private.secret (hidden : ℕ) : hidden = hidden := by sorry\n")
    (src / "Theorems" / "Thm_Bad_bytes.lean").write_bytes(b"theorem Bad.bytes : True := \xff\xfe\n")
    (src / "Theorems" / "Thm_Bad_link.lean").symlink_to(tmp_path / "private.lean")
    (src / "Theorems" / "Thm_Bad_loop.lean").symlink_to(src / "Theorems" / "Thm_Bad_loop.lean")
    rows = [
        {"theorem_name": "Private.secret", "statement_path": str(tmp_path / "private.lean")},
        {"theorem_name": "Private.dots", "statement_path": f"envs/{ENV}/../../../private.lean"},
        {"theorem_name": "Bad.link", "statement_path": f"envs/{ENV}/Theorems/Thm_Bad_link.lean"},
        {"theorem_name": "Bad.bytes", "statement_path": f"envs/{ENV}/Theorems/Thm_Bad_bytes.lean"},
        {"theorem_name": "Bad.loop", "statement_path": f"envs/{ENV}/Theorems/Thm_Bad_loop.lean"},
    ]
    with open(src / "index-000.jsonl", "a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(
                json.dumps({"id": None, "status": "Open", "module": None, "author": "", "solutions": [], **r}) + "\n"
            )
    stats = B.build(src, COMMIT, DATE, tmp_path / "out")
    assert stats["failures"]["path outside the export"] == 3
    assert stats["failures"]["file unreadable UnicodeDecodeError"] == 1
    assert sum(n for k, n in stats["failures"].items() if k.startswith("file unreadable")) == 2  # and the link loop
    assert stats["theorems"] == 6 and stats["exact_keys"] == 5  # none of the four was read
    db = sqlite3.connect(tmp_path / "out" / "index.sqlite")
    assert db.execute("SELECT COUNT(*) FROM const WHERE name='hidden'").fetchone() == (0,)
    assert db.execute("SELECT COUNT(*) FROM thm WHERE name LIKE 'Private.%' OR name LIKE 'Bad.%'").fetchone() == (5,)
    db.close()


def test_a_limit_stops_after_that_many_theorems(src: Path, tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "index.sqlite.tmp").write_text("left by a build that died")
    stats = B.build(src, COMMIT, DATE, tmp_path / "out", limit=2)
    assert stats["theorems"] == 2 and stats["definitions"] == 2 and stats["exact_keys"] == 2


def test_two_builds_have_one_digest(src: Path, built: tuple[Path, Json], tmp_path: Path) -> None:
    again = B.build(src, COMMIT, DATE, tmp_path / "again")
    a, b = B.digest(built[0]), B.digest(tmp_path / "again" / "index.sqlite")
    assert a["content"] == b["content"] and a["tables"] == b["tables"] and a["layout"] == b["layout"]
    assert set(a["tables"]) == {*B.CONTENT_TABLES, B.FTS_TERMS} and a["tables"]["thm"]["rows"] == 10
    assert a["tables"][B.FTS_TERMS]["rows"] > 0
    assert a["meta"]["commit"] == COMMIT and a["sha256"] == built[1]["sha256"] and b["sha256"] == again["sha256"]
    db = sqlite3.connect(built[0])
    db.execute("UPDATE meta SET v='\"2001-01-01T00:00:00Z\"' WHERE k='built'")
    db.commit()
    assert B.digest(built[0])["content"] == a["content"]  # the build's time is not content
    db.execute("UPDATE k SET h = h + 1 WHERE kind=1 AND thm=(SELECT id FROM thm WHERE name='Demo.swap_lt')")
    db.commit()
    db.close()
    changed = B.digest(built[0])
    assert changed["content"] != a["content"]
    assert [t for t in B.CONTENT_TABLES if changed["tables"][t] != a["tables"][t]] == ["k"]


def test_digest_refuses_another_database(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "other.sqlite")
    db.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
    db.commit()
    db.close()
    with pytest.raises(ValueError, match="no table thm"):
        B.digest(tmp_path / "other.sqlite")


def test_the_keys_do_not_depend_on_the_layout(tmp_path: Path) -> None:
    """One export in its three layouts: the same keys, constants, definitions' names, full-text rows and edges. Only
    the modules and the proofs' paths differ."""
    digests: dict[str, Json] = {}
    for lay in LAYOUTS:
        env = write_export(tmp_path / lay / "export", THMS, DEFN, lay)
        B.build(env, COMMIT, DATE, tmp_path / lay / "out")
        digests[lay] = B.digest(tmp_path / lay / "out" / "index.sqlite")["tables"]
    same = ("k", "const", "mention", "edge", "defn", "fdf", "fts_docsize", B.FTS_TERMS)
    for lay in ("sharded", "mixed"):
        assert {t: digests[lay][t] for t in same} == {t: digests["flat"][t] for t in same}
        assert digests[lay]["thm"] != digests["flat"]["thm"]
    assert digests["sharded"]["sol"] != digests["flat"]["sol"]
    db = sqlite3.connect(tmp_path / "sharded" / "out" / "index.sqlite")
    module, defs = db.execute("SELECT module, defs FROM thm WHERE name='Demo.swap_lt'").fetchone()
    assert module == Shards("sharded", MODULES).module("Theorems.Thm_Demo_swap_lt") and ".hex_" in module
    assert defs == "Demo"  # the slug, without the shard
    assert "/hex_" in db.execute("SELECT path FROM sol WHERE sid='s1'").fetchone()[0]
    db.close()


class DiskExport:
    """The export's raw files, served from a checkout on disk."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.paths: list[str] = []

    def __call__(self, url: str) -> bytes:
        path = url.removeprefix(f"{SI.EXPORT_RAW}/{COMMIT}/")
        assert path != url
        self.paths.append(path)
        try:
            return (self.root / path).read_bytes()
        except FileNotFoundError as e:
            raise OSError("404") from e


@pytest.mark.parametrize("lay", ["sharded", "mixed"])
def test_a_task_on_a_sharded_export(tmp_path: Path, lay: Layout) -> None:
    """A leaf, with flat imports as the platform gives it, on an index of a sharded export: its Proved twin is found
    by exact key; its imports are fetched from the export's nested paths and written to the workspace under the flat
    names, with flat import lines; a proof is fetched from its nested path."""
    def_texts = {
        "Demo": "import Definitions.Def_Base\n\nnamespace Demo\n\ndef swapAdj (t j : ℕ) : ℕ := j + base\n\nend Demo\n"
    }
    defn = {**DEFN, "Base": [("base", "base")]}
    root = tmp_path / "export"
    env = write_export(root, THMS, defn, lay, def_texts)
    sh = Shards(lay, [f"Definitions.Def_{s}" for s in defn] + MODULES[len(DEFN) :])
    proof = root / sh.solution(f"envs/{ENV}/Solutions/Sol_Demo_swap_twice_1.lean", "Theorems.Thm_Demo_swap_twice")
    proof.parent.mkdir(parents=True)
    proof.write_text(
        sh.text("import Mathlib\nimport Theorems.Thm_Demo_swap_lt\n\ntheorem solution : True := trivial\n")
    )
    B.build(env, COMMIT, DATE, tmp_path / "out")
    fetch = DiskExport(root)
    ctx = SI.context(tmp_path / "work", tmp_path / "out" / "index.sqlite", fetch)
    assert ctx is not None

    twin: Json = {"theorem_name": "Mine.copy", "preamble": PRE, "formal_statement": SWAP_TWICE, "closure": []}
    gate = SI.leaf_gate(ctx, twin, calibration=False)
    assert (gate["action"], gate["exact"], gate["by"]) == (
        "confirm",
        ["Demo.swap_twice"],
        "formalpedia:Demo.swap_twice",
    )
    own: Json = {**twin, "theorem_name": "Demo.swap_twice"}
    assert SI.leaf_gate(ctx, own, calibration=False)["action"] == "skip"

    leaf = SI.enrich_leaf(ctx, twin, calibration=False, plain_only=True)
    fp = leaf["fp"]
    imp = next(i for i in fp["imports"] if i["name"] == "Demo.swap_twice")
    assert imp["module"] == "Theorems.Thm_Demo_swap_twice"
    assert imp["path"] == sh.path("Theorems.Thm_Demo_swap_twice")
    assert {d["slug"]: d["path"] for d in fp["defs"]} == {
        "Demo": sh.path("Definitions.Def_Demo"),
        "Base": sh.path("Definitions.Def_Base"),
    }
    assert any("/hex_" in p for p in [imp["path"], *(d["path"] for d in fp["defs"])])
    assert "`import Theorems.Thm_Demo_swap_twice`" in fp["prompt"] and "hex_" not in fp["prompt"]
    sibs = ctx.idx.siblings(defs=["Demo"], status=None)  # by the definitions' slugs, which carry no shard
    assert {"Demo.swap_twice", "Demo.swap_lt", "Other.renamed"} <= {r["name"] for r in sibs}
    assert all(r["shared_defs"] == 1 for r in sibs)

    ws = tmp_path / "ws"
    done = SI.write_ws(ws, fp, tmp_path / "work", fetch)
    assert "Theorems.Thm_Demo_swap_twice" in done
    stub = (ws / "Theorems" / "Thm_Demo_swap_twice.lean").read_text()
    assert "import Definitions.Def_Demo\n" in stub and "axiom swap_twice" in stub and "hex_" not in stub
    assert (ws / "Definitions" / "Def_Demo.lean").read_text().startswith("import Definitions.Def_Base\n")
    assert (ws / "Definitions" / "Def_Base.lean").exists()
    assert "Theorems.Thm_Demo_swap_twice Demo.swap_twice\n" in (ws / "Theorems" / SI.ALLOWED_FILE).read_text()
    assert not list(ws.rglob("hex_*"))

    row = ctx.idx.by_name("Demo.swap_twice")
    assert row is not None
    sol = ctx.idx.solutions(row["id"])[0]
    assert sol["path"] == str(proof.relative_to(root))
    text = ctx.export.text(sol["path"])
    assert text is not None and "theorem solution" in text
    assert ctx.export.text(f"envs/{ENV}/Theorems/hex_zz/hex_00/Thm_X.lean") is None  # not a shard folder: not fetched
    assert ctx.export.text(f"envs/{ENV}/Theorems/hex_00/Thm_X.lean") is None
    assert all(p.startswith(f"envs/{ENV}/") for p in fetch.paths)


def test_a_local_declaration_keeps_one_exact_key_across_layouts(tmp_path: Path) -> None:
    """A statement file that declares something before its theorem: the key's context then carries the file's own
    text, import lines included, and those are named flat too. A flat leaf finds its sharded export file."""
    local = thm(
        "namespace Demo\n\ndef twice (n : ℕ) : ℕ := swapAdj n n\n\n"
        "theorem twice_le (n : ℕ) : twice n ≤ twice n := by sorry\n\nend Demo\n"
    )
    flat = SK.statement_of_text(local, "Demo.twice_le")
    sharded = SK.statement_of_text(Shards("sharded", ["Definitions.Def_Demo"]).text(local), "Demo.twice_le")
    assert flat is not None and sharded is not None
    assert ".hex_" in "\n".join(sharded["imports"]) and ".hex_" not in "\n".join(flat["imports"])
    assert flat["keys"] == sharded["keys"]
    thms = [*THMS, Thm("Demo.twice_le", local)]
    env = write_export(tmp_path / "export", thms, DEFN, "sharded")
    assert "import Definitions.hex_" in next((env / "Theorems").rglob("Thm_Demo_twice_le.lean")).read_text()
    B.build(env, COMMIT, DATE, tmp_path / "out")
    idx = SI.open_index(tmp_path / "out" / "index.sqlite")
    assert idx is not None
    assert [r["name"] for r in idx.lookup(local, "Demo.twice_le")["exact"]] == ["Demo.twice_le"]
    idx.close()


def test_the_layout_helpers() -> None:
    assert SK.flat_module("Definitions.hex_4d.hex_f3.Def_M") == "Definitions.Def_M"
    assert SK.flat_module("Theorems.hex_5e.hex_05.Thm_A_b") == "Theorems.Thm_A_b"
    for same in ("Definitions.Def_M", "Theorems.Thm_A", "Mathlib.hex_4d.hex_f3.Basic", "Definitions.hex_4d.Def_M"):
        assert SK.flat_module(same) == same
    assert SK.module_path("Theorems.hex_5e.hex_05.Thm_A_b") == "Theorems/hex_5e/hex_05/Thm_A_b.lean"
    assert SK.module_path("Definitions.hex_4d.hex_f3.Def_M") == "Definitions/hex_4d/hex_f3/Def_M.lean"
    assert SK.module_path("Theorems.Thm_A_b") == "Theorems/Thm_A_b.lean"
    assert SK.module_path("Definitions.Def_M") == "Definitions/Def_M.lean"
    text = (
        "-- import Definitions.hex_00.hex_11.Def_Comment\nimport Mathlib\nimport Definitions.hex_4d.hex_f3.Def_M\n"
        "public import Theorems.hex_5e.hex_05.Thm_A\nimport Definitions.Def_Flat\n\n"
        "theorem t : Definitions.hex_4d.hex_f3.Def_M = 1 := by sorry\n"
    )
    assert SK.flat_imports(text) == (
        "-- import Definitions.hex_00.hex_11.Def_Comment\nimport Mathlib\nimport Definitions.Def_M\n"
        "public import Theorems.Thm_A\nimport Definitions.Def_Flat\n\n"
        "theorem t : Definitions.hex_4d.hex_f3.Def_M = 1 := by sorry\n"
    )
    flat = "import Mathlib\nimport Definitions.Def_M\n\ntheorem t : True := trivial\n"
    assert SK.flat_imports(flat) == flat


def test_decl_names() -> None:
    text = (
        "namespace A.B\nsection X\nnoncomputable def foo : Nat := 1\nend X\nstructure Bar where\n"
        "  x : Nat\nend A.B\ndef _root_.Baz := 1\ninstance : Foo := 1\nend\n@[simp] theorem t.{u} : True := trivial\n"
    )
    assert B.decl_names(text) == [("foo", "A.B.foo"), ("Bar", "A.B.Bar"), ("_root_.Baz", "Baz"), ("t", "t")]
    assert B.decl_names("namespace\ndef a := 1\nnamespace N\ndef _root_.b := 1\n") == [("a", "a"), ("_root_.b", "b")]


def test_the_inputs_name_the_environment_the_keys_are_for() -> None:
    doc = B.inputs()
    assert set(B.INPUT_KEYS) <= set(doc)
    env_dir = doc["env_dir"]
    assert env_dir == f"envs/{ENV}" and SK.KEY_ENV.startswith(env_dir.split("/")[-1])
    assert f"/{env_dir}/Theorems/" in doc["sparse"] and f"/{env_dir}/Definitions/" in doc["sparse"]
    assert not any("Solutions" in p for p in doc["sparse"])  # proofs are fetched on demand, never downloaded
    assert doc["repo"] == SI.EXPORT_RAW.replace("raw.githubusercontent.com", "github.com") + ".git"


def test_the_inputs_must_be_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(B, "INPUT_KEYS", (*B.INPUT_KEYS, "mirror"))
    with pytest.raises(ValueError, match="no mirror"):
        B.inputs()


def test_the_command(src: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "cli-out"
    build = ["statement-index", "build", "--src", str(src), "--date", DATE, "--out", str(out)]
    assert cli.main([*build, "--commit", COMMIT]) == 0
    printed = json.loads(capsys.readouterr().out)
    rec = json.loads((out / "build.json").read_text())
    assert "examples" not in printed and printed == {k: v for k, v in rec.items() if k != "examples"}
    assert cli.main(["statement-index", "digest", str(out / "index.sqlite")]) == 0
    assert json.loads(capsys.readouterr().out)["sha256"] == rec["sha256"]
    assert cli.main(["statement-index", "inputs"]) == 0
    assert json.loads(capsys.readouterr().out) == B.inputs()
    assert cli.main([*build, "--commit", COMMIT, "--limit", "1", "--key-env", "another-env"]) == 0
    other = json.loads(capsys.readouterr().out)
    assert (other["theorems"], other["key_env"]) == (1, "another-env")


def test_the_command_refuses_bad_arguments(src: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = ["--out", str(tmp_path / "o")]
    assert (
        cli.main(["statement-index", "build", "--src", str(src), "--commit", "627eb1723e31", "--date", DATE, *out]) == 2
    )
    assert "--commit" in capsys.readouterr().err
    assert cli.main(["statement-index", "build", "--src", str(src), "--commit", COMMIT, "--date", "Nov 27", *out]) == 2
    assert "--date" in capsys.readouterr().err
    assert cli.main(["statement-index", "build", "--src", str(tmp_path), "--commit", COMMIT, "--date", DATE, *out]) == 1
    assert "no index-*.jsonl" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()
    assert cli.main(["statement-index", "digest", str(tmp_path / "missing.sqlite")]) == 1
    assert capsys.readouterr().err
