# SPDX-License-Identifier: Apache-2.0
"""Writing a trial's posting files (`p2m-runtime trial write`, runtime/post/trialwrite.py) in the research layout.

`tests/fixtures/trialwrite/write.json` adds three invented leaves (a two-module closure, a leaf whose first 6 hex are
another theorem's, a module-file statement) to the synthetic root of the poster's tests (`tests/fixtures/post/root`),
with a settings file and a plan. `expected/` is what the research runtime's own code made from the same write file
(`select_trial11.leaf_record`, `cal_leaf`, `check_preregistration`, then `p2m_ids.py sync`): the package must write the
same bytes."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.runtime import cli
from prove2me_agent.runtime.post import trialwrite as TW
from prove2me_agent.runtime.post.registry import Registry, RegistryError, leaf_id, sync

Json = dict[str, Any]
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
WRITE = FIXTURES / "trialwrite" / "write.json"
EXPECTED = FIXTURES / "trialwrite" / "expected"
FOLDER = "2000-01-07-t36mh"
TODAY = "2000-01-07"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "root"
    shutil.copytree(FIXTURES / "post" / "root", r)
    return r


def spec() -> Json:
    return TW.load(WRITE)


def files_under(d: Path) -> dict[str, bytes]:
    """Every file under `d` but the registry's lock file (empty; the research layout's git ignores it)."""
    return {
        str(f.relative_to(d)): f.read_bytes()
        for f in sorted(d.rglob("*"))
        if f.is_file() and f.name != "leaves.jsonl.lock"
    }


def written(root: Path) -> dict[str, bytes]:
    """The files of `expected/`, as the root holds them now."""
    return {rel: (root / rel).read_bytes() for rel in files_under(EXPECTED) if (root / rel).exists()}


def test_the_write_is_the_research_runtimes_byte_for_byte(root: Path) -> None:
    prep, new = TW.write(root, spec(), TODAY)
    assert written(root) == files_under(EXPECTED)
    assert [x["alias"] for x in new] == ["N326", "N327", "N328"]
    assert [lf["leaf_id"] for lf in prep.leaves] == ["p2m-f0a1b2", "p2m-35ed0b77", "p2m-c0ffee"]
    assert not (root / "raw" / FOLDER / "mirror" / "Definitions" / "Def_DemoUnused.lean").exists()


def test_a_second_write_keeps_the_aliases_and_adds_no_line(root: Path) -> None:
    TW.write(root, spec(), TODAY)
    _, new = TW.write(root, spec(), "2000-01-09")
    assert new == []
    assert written(root) == files_under(EXPECTED)


def test_a_dry_run_writes_nothing_and_says_what_it_would_add(root: Path) -> None:
    before = files_under(root)
    prep, new = TW.write(root, spec(), TODAY, dry_run=True)
    assert files_under(root) == before
    assert [x["alias"] for x in new] == ["N326", "N327", "N328"]
    assert len(prep.mirror) == 6


def test_the_cli_writes_and_prints_the_registry_lines(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["trial", "write", str(WRITE), "--root", str(root), "--today", TODAY]) == 0
    out = capsys.readouterr().out
    assert "added p2m-35ed0b77 N327 (2000-01-07-t36mh)" in out
    assert "wrote plans/t36-mh.json" in out
    assert written(root) == files_under(EXPECTED)


def test_the_cli_refuses_without_writing(root: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    bad = spec()  # its definitions inline
    del bad["definition_files"]
    bad["selection"]["caps"]["hard"] = 2
    f = tmp_path / "bad.json"
    f.write_text(json.dumps(bad))
    before = files_under(root)
    assert cli.main(["trial", "write", str(f), "--root", str(root)]) == 1
    assert "a lane over its size" in capsys.readouterr().out
    assert files_under(root) == before


def test_sync_ids_registers_every_selection_not_yet_in(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    TW.write(root, spec(), TODAY)
    reg = root / "leaves.jsonl"
    lines = reg.read_text(encoding="utf-8").splitlines(keepends=True)
    reg.write_text("".join(lines[:-3]), encoding="utf-8")
    assert cli.main(["trial", "sync-ids", "--root", str(root), "--today", TODAY]) == 0
    assert "3 new registry line(s)" in capsys.readouterr().out
    assert reg.read_bytes() == (EXPECTED / "leaves.jsonl").read_bytes()
    assert TW.sync_ids(root, TODAY) == []


def test_the_registry_sync_follows_the_research_tools_order(tmp_path: Path) -> None:
    for name, tid in (
        ("2000-01-10", "11111111-0000-4000-8000-000000000000"),
        ("2000-01-10-x", "22222222-0000-4000-8000-000000000000"),
    ):
        d = tmp_path / "raw" / name
        d.mkdir(parents=True)
        lf = {"id": "A", "theorem_id": tid, "theorem_name": name, "group": "open"}
        (d / "selection.json").write_text(json.dumps({"mode": "m", "leaves": [lf]}))
    new = sync(tmp_path / "raw", Registry(tmp_path / "leaves.jsonl"), TODAY)
    # glob's string order: "2000-01-10-x/..." sorts before "2000-01-10/..."
    assert [x["selection"] for x in new] == ["2000-01-10-x", "2000-01-10"]
    assert [x["first_seen"] for x in new] == ["2000-01-10", "2000-01-10"]


def test_leaf_ids_take_8_hex_on_a_clash_and_never_change() -> None:
    taken = {"p2m-35ed0b": "35ed0b194518"}
    assert leaf_id("35ed0b77-0000-4000-8000-000000000000", taken) == "p2m-35ed0b77"
    assert leaf_id("35ed0b19-4518-1ade-45da-c75e67ce7619", {"p2m-x": "35ed0b1945181ade45dac75e67ce7619"}) == "p2m-x"
    with pytest.raises(RegistryError, match="10 hex"):
        leaf_id("35ed0b77-0000-4000-8000-000000000000", {**taken, "p2m-35ed0b77": "35ed0b77ffff"})


def _refused(root: Path, s: Json, match: str) -> None:
    before = files_under(root)
    with pytest.raises(TW.TrialWriteError, match=match):
        TW.write(root, s, TODAY)
    assert files_under(root) == before


def _leaf(s: Json, i: int) -> Json:
    return cast(Json, s["selection"]["leaves"][i])


def test_a_leaf_whose_closure_does_not_resolve_is_refused(root: Path) -> None:
    s = spec()
    del s["definitions"]["DemoW1_Base"]
    _refused(root, s, "closure problems")


def _widen(s: Json) -> None:
    """Leaf 0's closure made five modules: DemoW1_Base imports a chain of three more."""
    d = s["definitions"]
    d["DemoW1_Base"] = {"definition": "import Definitions.Def_DemoW1_L1\n\n" + d["DemoW1_Base"]["definition"]}
    d["DemoW1_L1"] = {"definition": "import Definitions.Def_DemoW1_L2\n\ndef l1 : Nat := 1\n"}
    d["DemoW1_L2"] = {"definition": "import Definitions.Def_DemoW1_L3\n\ndef l2 : Nat := 2\n"}
    d["DemoW1_L3"] = {"definition": "def l3 : Nat := 3\n"}
    del _leaf(s, 0)["closure"]


def test_a_closure_over_the_selections_limit_is_refused(root: Path) -> None:
    s = spec()
    _widen(s)
    _refused(root, s, r"closure of 5 definition modules \(max 4\)")  # no limit in the rules: 4
    s["selection"]["rules"]["max_closure"] = 4
    _refused(root, s, r"closure of 5 definition modules \(max 4\)")


def test_a_closure_within_the_selections_limit_is_written(root: Path) -> None:
    s = spec()
    _widen(s)
    s["selection"]["rules"]["max_closure"] = 5
    prep, _ = TW.write(root, s, TODAY, dry_run=True)
    assert prep.leaves[0]["closure"] == ["DemoW1_L3", "DemoW1_L2", "DemoW1_L1", "DemoW1_Base", "DemoW1_Top"]
    assert "Definitions/Def_DemoW1_L3.lean" in prep.mirror
    s["selection"]["rules"]["max_closure"] = 0
    assert any("max_closure" in e for e in TW.errors(s))


def test_a_definition_with_sorry_is_refused(root: Path) -> None:
    s = spec()
    s["definitions"]["DemoW3_Mod"] = {"definition": "def h (n : Nat) : Nat := sorry\n"}
    _refused(root, s, "contains sorry")


def test_personal_data_in_a_leaf_is_refused(root: Path) -> None:
    s = spec()
    _leaf(s, 2)["row"]["natural_language_statement"] = "ask someone@example.org"
    _refused(root, s, "personal-data filter")


def test_a_class_its_lane_does_not_allow_is_refused(root: Path) -> None:
    s = spec()
    _leaf(s, 0)["reading"]["class"] = "easy"
    _refused(root, s, "not allowed in the hard lane")


def test_a_leaf_off_the_runners_environment_is_refused(root: Path) -> None:
    s = spec()
    _leaf(s, 1)["row"]["mathlib_rev"] = "f" * 40
    _refused(root, s, "not the runners'")


def test_an_unexpected_leaf_id_or_closure_is_refused(root: Path) -> None:
    s = spec()
    _leaf(s, 0)["leaf_id"] = "p2m-000000"
    _refused(root, s, "leaf_id")
    s = spec()
    _leaf(s, 0)["closure"] = ["DemoW1_Top"]
    _refused(root, s, "closure")


def test_a_plan_naming_a_leaf_the_registry_will_not_know_is_refused(root: Path) -> None:
    s = spec()
    s["files"]["plans/t36-mh.json"]["blocks"][0]["leaves"].append("p2m-123456")
    _refused(root, s, "not one of selection")
    s = spec()
    s["files"]["plans/t36-mh.json"]["blocks"][1]["leaves"] = ["p2m-a6ee9d"]
    _refused(root, s, "not in selection 2000-01-05-t35mh")


def test_a_document_that_is_not_a_plan_or_settings_file_is_refused(root: Path) -> None:
    s = spec()
    del s["files"]["plans/t36-mh.json"]["blocks"]
    _refused(root, s, "is not a plan")
    s = spec()
    s["files"]["trials/t36.json"]["approved"] = "another line"
    _refused(root, s, "approval line")
    s = spec()
    s["files"]["trials/t36.json"]["trial"] = "36"
    _refused(root, s, "trials/t36.json")


def test_a_raw_folder_with_other_leaves_is_kept(root: Path) -> None:
    TW.write(root, spec(), TODAY)
    s = spec()
    s["selection"]["leaves"] = s["selection"]["leaves"][:2]
    s["selection"]["caps"]["hard"] = 2
    s["files"]["plans/t36-mh.json"]["blocks"][0]["leaves"] = ["p2m-f0a1b2", "p2m-35ed0b77"]
    _refused(root, s, "holds other leaves")


def test_the_calibration_leaf_must_be_the_registrys(root: Path) -> None:
    s = spec()
    s["selection"]["calibration"]["leaf"] = "p2m-35ed0b"
    _refused(root, s, "calibration C01 is p2m-a6ee9d")
    s = spec()
    s["selection"]["calibration"]["id"] = "C99"
    _refused(root, s, "C99 is not in")


def test_the_write_files_format_is_checked(tmp_path: Path) -> None:
    doc: Json = json.loads(WRITE.read_text(encoding="utf-8"))
    cases: list[Json] = [
        {**doc, "schema": "p2m-trial-write/2"},
        {**doc, "files": {"../escape.json": {}}},
        {**doc, "selection": {**doc["selection"], "lane": "continuation"}},
    ]
    for broken in cases:
        f = tmp_path / "w.json"
        f.write_text(json.dumps(broken))
        with pytest.raises(TW.TrialWriteError, match="is not a write file"):
            TW.load(f)


def test_a_mirror_name_with_a_path_in_it_is_refused(root: Path) -> None:
    s = spec()
    row = _leaf(s, 1)["row"]
    row["theorem_name"] = "Demo/../../x"
    _refused(root, s, "a file name with a path")


def test_the_environment_is_the_packages_lean_project() -> None:
    env = TW.environment()
    assert env["toolchain"].startswith("leanprover/lean4:")
    assert len(env["mathlib_rev"]) == 40


def test_the_expected_files_hold_no_unlisted_leaf() -> None:
    sel = json.loads((EXPECTED / "raw" / FOLDER / "selection.json").read_text(encoding="utf-8"))
    pre = copy.deepcopy(sel["preregistered"])
    assert [x["alias"] for x in pre] == ["N326", "N327", "N328"]
    assert sel["leaves"][1]["why"].endswith("y") and len(sel["leaves"][1]["why"]) == TW.WHY_MAX
    assert sel["leaves"][2]["orphan_parents"] == []
    assert "notes" not in sel["leaves"][1]


def test_a_row_that_is_not_public_is_refused(root: Path) -> None:
    s = spec()
    _leaf(s, 0)["row"]["visibility"] = "private"
    _refused(root, s, "not public")


def test_a_failed_rewrite_keeps_the_old_selection_folder(root: Path) -> None:
    TW.write(root, spec(), TODAY)
    raw = root / "raw" / FOLDER
    before = files_under(raw)
    with pytest.raises(OSError):
        TW._replace_dir(raw, {"x": "a file", "x/y": "under a file"})  # pyright: ignore[reportPrivateUsage]
    assert files_under(raw) == before
    assert sorted(p.name for p in raw.parent.iterdir() if p.name.startswith(".")) == []
