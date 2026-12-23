# SPDX-License-Identifier: Apache-2.0
"""The two contracts with a runner's operator as schemas (runtime/contracts.py): the runner package's RELEASE.json
(`data/release.schema.json`) and the lane table (`data/lane-table.schema.json`). The schemas against what the code
writes and reads (so neither drifts from the other), valid and invalid files, and the commands an operator calls
(`release schema|check|eligible`, `lane-table schema|check`). No gateway, no network."""

from __future__ import annotations

import copy
import io
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from prove2me_agent.runtime import cli, contracts
from prove2me_agent.runtime import lean_env as LE
from prove2me_agent.runtime import release as R
from prove2me_agent.runtime import worker as W

Json = dict[str, Any]
Change = Callable[[Json], object]


def NOLOG(_m: object) -> None:
    """A log that drops what it is given."""


def packaged(tmp: Path, name: str = "out") -> Path:
    """A runner package made by `release.package` from a small tree with the package's own Lean environment."""
    tree = tmp / f"{name}-tree"
    for rel in ("src/prove2me_agent/runtime/worker.py", R.ENV_MANIFEST):
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
    (tree / "src/prove2me_agent/runtime/worker.py").write_text("x\n")
    shutil.copyfile(LE.ENV_SRC / "lake-manifest.json", tree / R.ENV_MANIFEST)
    R.package(tree, tmp / name, "b" * 40, ref="v1", date="2030-01-01", checkout=lambda _t: None)
    return tmp / name


@pytest.fixture
def rel(tmp_path: Path) -> Json:
    return json.loads((packaged(tmp_path) / "RELEASE.json").read_text())


# ----------------------------------------------------------------------------- the schemas


@pytest.mark.parametrize("name", contracts.CONTRACTS)
def test_each_contract_is_a_schema_of_the_packages_dialect(name: contracts.Contract) -> None:
    sch = contracts.schema(name)
    jsonschema.Draft202012Validator.check_schema(sch)
    assert sch["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert sch["$id"].endswith(f"/runtime/{contracts.schema_file(name)}")
    assert (LE.ENV_SRC.parent / contracts.schema_file(name)).is_file()  # beside the other schemas, in the package


# ----------------------------------------------------------------------------- RELEASE.json


def test_a_freshly_packaged_release_keeps_the_schema(tmp_path: Path, rel: Json) -> None:
    assert contracts.release_errors(rel) == []
    # a key the schema does not name is allowed: a later release may add one
    assert contracts.release_errors({**rel, "later": 1, "eligibility": {**rel["eligibility"], "later": []}}) == []
    # a release from before a scaffold listed its `kinds`, or its eligibility `selections` and `bundles`
    older = copy.deepcopy(rel)
    for sc in older["scaffolds"].values():
        del sc["kinds"]
    del older["eligibility"]["selections"], older["eligibility"]["bundles"]
    assert contracts.release_errors(older) == []


def test_the_release_schema_names_what_the_packager_writes(rel: Json) -> None:
    """The drift test: a key added to RELEASE.json, its eligibility or a scaffold's entry without the schema (or the
    other way round) fails here, and so does a changed format number or file name."""
    sch = contracts.schema("release")
    props: Json = sch["properties"]
    assert set(props) == set(rel) == set(sch["required"])
    assert set(R.MANIFEST_KEYS) <= set(sch["required"])
    assert props["manifest"]["const"] == R.PACKAGE_FORMAT and props["format"]["const"] == R.FORMAT
    assert props["layout"]["const"] == R.LAYOUT and props["files"]["properties"]["list"]["const"] == R.FILE_LIST
    assert set(props["files"]["properties"]) == set(rel["files"]) == set(props["files"]["required"])
    e = props["eligibility"]
    assert set(e["properties"]) == set(R.eligibility())
    # what `eligible` reads without a fallback is required; it reads `selections` and `bundles` only when present
    assert set(e["properties"]) - set(e["required"]) == {"selections", "bundles"}
    entry = props["scaffolds"]["additionalProperties"]
    assert all(set(entry["properties"]) == set(x) for x in rel["scaffolds"].values())
    assert set(entry["properties"]) - set(entry["required"]) == {"kinds"}  # `runs_at` reads a release without it
    assert set(rel["features"]) == set(R.FEATURES)


RELEASE_BAD: list[tuple[Change, str]] = [
    (lambda r: r.update(manifest=2), "manifest: 1 was expected"),
    (lambda r: r.update(layout="checkout"), "layout: 'package' was expected"),
    (lambda r: r.update(commit="b" * 39), "commit: "),
    (lambda r: r.update(harness_min="0.4"), "harness_min: "),
    (lambda r: r.update(kinds=[]), "kinds: "),
    (lambda r: r.update(kinds=["P2M"]), "kinds/0: "),
    (lambda r: r.update(env_key="none"), "env_key: "),
    (lambda r: r["files"].update(list="FILES"), "files/list: "),
    (lambda r: r["files"].update(sha256="0" * 63), "files/sha256: "),
    (lambda r: r.update(scaffolds={}), "scaffolds: "),
    (lambda r: r["scaffolds"]["v22"].pop("kind"), "scaffolds/v22: 'kind' is a required property"),
    (lambda r: r["eligibility"].pop("no_model_roles"), "eligibility: 'no_model_roles' is a required property"),
    (lambda r: r["eligibility"].update(model_kinds="p2m-v17"), "eligibility/model_kinds: "),
    (lambda r: r["eligibility"].update(bundles=True), "eligibility/bundles: "),
    # the rules between the keys
    (lambda r: r["eligibility"]["submit_kinds"].append("p2m-other"), "kinds: not the eligibility's model_kinds"),
    (lambda r: r["kinds"].append("p2m-other"), "kinds: not the eligibility's model_kinds and submit_kinds"),
    (lambda r: r.update(opt_in_kinds=[]), "opt_in_kinds: not the eligibility's opt_in_kinds"),
    (lambda r: r.update(spec_versions=[2.0]), "spec_versions: not whole numbers"),
    (lambda r: r["eligibility"].update(spec_versions=[2.0]), "eligibility/spec_versions: not whole numbers"),
    (lambda r: r["scaffolds"]["v22"].update(kinds=["p2m-v18"]), "scaffolds/v22: its kind p2m-v17 is not in its kinds"),
    (lambda r: r["eligibility"]["opt_in_kinds"].append("p2m-v99"), "eligibility/opt_in_kinds: p2m-v99 not in model"),
    (lambda r: r["eligibility"]["scaffolds"].pop(), "eligibility/scaffolds: not the names in scaffolds"),
    (lambda r: r["scaffolds"]["v22"].update(kind="p2m-submit"), "scaffolds/v22: p2m-submit not in eligibility/model"),
    (lambda r: r["scaffolds"]["v27"]["kinds"].append("p2m-v99"), "scaffolds/v27: p2m-v99 not in eligibility/model"),
]


@pytest.mark.parametrize(("change", "why"), RELEASE_BAD)
def test_a_release_that_breaks_the_contract_says_where(rel: Json, change: Change, why: str) -> None:
    change(rel)
    got = contracts.release_errors(rel)
    assert got and any(line.startswith(why) for line in got), got


@pytest.mark.parametrize("key", contracts.schema("release")["required"])
def test_every_key_of_a_release_is_required(rel: Json, key: str) -> None:
    del rel[key]
    assert contracts.release_errors(rel) == [f"(release): {key!r} is a required property"]


@pytest.mark.parametrize("doc", [None, [], "RELEASE", 1])
def test_a_release_that_is_not_an_object(doc: object) -> None:
    assert contracts.release_errors(doc)[0].startswith("(release): ")


def test_the_packager_writes_no_release_that_breaks_the_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(R, "env_key", lambda _f: "not-a-key")  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(ValueError, match=r"release\.schema\.json\): env_key: "):
        packaged(tmp_path)
    assert not (tmp_path / "out" / "RELEASE.json").exists()


def test_release_check_and_schema_on_the_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = packaged(tmp_path) / "RELEASE.json"
    assert cli.main(["release", "check", str(f)]) == 0
    assert capsys.readouterr().out == f"{f}: ok (release.schema.json)\n"
    assert cli.main(["release", "schema"]) == 0
    assert json.loads(capsys.readouterr().out) == contracts.schema("release")
    doc = json.loads(f.read_text())
    del doc["env_key"]
    doc["manifest"] = 2
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(doc))
    assert cli.main(["release", "check", str(bad)]) == 1
    got = capsys.readouterr()
    assert got.out == "" and got.err.splitlines() == [
        f"{bad}: (release): 'env_key' is a required property",
        f"{bad}: manifest: 1 was expected",
    ]
    bad.write_text("{")
    assert cli.main(["release", "check", str(bad)]) == 1
    assert capsys.readouterr().err == f"{bad}: unreadable (JSONDecodeError)\n"
    assert cli.main(["release", "check", str(tmp_path / "none.json")]) == 1
    assert "unreadable (FileNotFoundError)" in capsys.readouterr().err
    assert cli.main(["release", "check"]) == 2
    assert capsys.readouterr().err == "release check FILE\n"


# ----------------------------------------------------------------------------- release eligible

TASKS: list[Json] = [
    {"id": "t1-a-s1", "kind": "p2m-v17", "labels": {"scaffold": "v22", "selection": "2030-01-01", "bundle": "b1"}},
    {"id": "t1-b-s1", "kind": "p2m-v17", "labels": {"scaffold": "v99"}},
    {"id": "t1-c-s1", "kind": "p2m-v18", "labels": {"scaffold": "v27"}},
    {"id": "t1-a-submit", "kind": "p2m-submit"},
    {"id": "t1-d-s1", "kind": "p2m-v17", "labels": {"scaffold": "v22", "selection": "2030-01-01"}},
]


def eligible(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, Json | str]:
    rc = cli.main(["release", "eligible", *args])
    got = capsys.readouterr()
    return rc, (json.loads(got.out) if rc == 0 else got.err)


def test_release_eligible_gives_the_releases_own_decision(
    tmp_path: Path, rel: Json, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps({"tasks": TASKS, "next": None}))  # the gateway's list, as it answers
    f = tmp_path / "out" / "RELEASE.json"
    for claim, model, submit in (("p2m-v17", True, True), ("", True, False), ("p2m-v17,p2m-v18", False, True)):
        args = [str(f), "--tasks", str(tasks), "--claim-kinds", claim]
        args += ([] if model else ["--no-model-workers"]) + ([] if submit else ["--no-submit-worker"])
        rc, got = eligible(capsys, *args)
        want = [R.eligible(rel["eligibility"], t, claim, model, submit) for t in TASKS]
        assert rc == 0 and isinstance(got, dict)
        assert got["tasks"] == [{"id": t["id"], "kind": t["kind"], "why": w} for t, w in zip(TASKS, want, strict=True)]
        assert got["eligible"] == sum(w is None for w in want)
    # one claim, read by hand: the bundled task and the submit task are taken; the others say why not
    rc, by_hand = eligible(capsys, str(f), "--tasks", str(tasks), "--claim-kinds", "p2m-v17")
    assert isinstance(by_hand, dict) and [t["why"] for t in by_hand["tasks"]] == [
        None,
        "scaffold v99 is not in this release",
        "kind p2m-v18 is not claimed (claims p2m-v17)",
        None,
        "selection 2030-01-01 is not in this release",
    ]
    # no RELEASE.json named: this code's own eligibility; a bare list on standard input
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(TASKS)))
    rc, got = eligible(capsys, "--tasks", "-", "--claim-kinds", "p2m-v18")
    assert rc == 0 and isinstance(got, dict) and got["eligible"] == 2
    # an older release: only its eligibility is read, so the keys a package has since gained are not asked for
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"format": 1, "eligibility": rel["eligibility"]}))
    assert eligible(capsys, str(old), "--tasks", str(tasks), "--claim-kinds", "p2m-v17") == (0, by_hand)


def test_release_eligible_refuses_what_it_cannot_judge(
    tmp_path: Path, rel: Json, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps(TASKS))
    f = tmp_path / "r.json"
    f.write_text(json.dumps({**rel, "eligibility": {"model_kinds": ["p2m-v17"]}}))
    rc, err = eligible(capsys, str(f), "--tasks", str(tasks))
    assert rc == 1 and isinstance(err, str) and "eligibility: (eligibility): 'opt_in_kinds' is a required" in err
    without: list[object] = [[], {"commit": "b" * 40}]
    for doc in without:
        f.write_text(json.dumps(doc))
        rc, err = eligible(capsys, str(f), "--tasks", str(tasks))
        assert rc == 1 and isinstance(err, str) and "eligibility: (eligibility): None is not of type 'object'" in err
    f.write_text(json.dumps(rel))
    for doc in ({"tasks": "none"}, ["t1"], 3, [{"id": "t1", "kind": "p2m-v17", "labels": ["v22"]}]):
        tasks.write_text(json.dumps(doc))
        rc, err = eligible(capsys, str(f), "--tasks", str(tasks))
        assert rc == 1 and isinstance(err, str) and "not a list of tasks" in err
    rc, err = eligible(capsys, str(f), "--tasks", str(tmp_path / "none.json"))
    assert rc == 1 and isinstance(err, str) and "unreadable (FileNotFoundError)" in err
    rc, err = eligible(capsys, str(f))
    assert rc == 2 and isinstance(err, str) and err.startswith("release eligible [RELEASE.json] --tasks FILE")


# ----------------------------------------------------------------------------- the lane table


def lane(name: str = "v17", kinds: str = "p2m-v17", **more: object) -> Json:
    return {"name": name, "image": f"registry.example/p2m:{name}", "claim_kinds": kinds, **more}


def reads(doc: object, tmp: Path) -> str | None:
    """Why the worker does not read the table `doc` (None: it does)."""
    f = tmp / "lanes.json"
    f.write_text(json.dumps(doc))
    try:
        W.read_lane_table(f, tmp, log=NOLOG, harness_version="0.4.2")
    except ValueError as e:
        return str(e)
    return None


def test_the_lane_table_schema_has_the_workers_own_rules() -> None:
    sch = contracts.schema("lane-table")
    ln = sch["properties"]["lanes"]["items"]["properties"]
    assert sch["properties"]["format"]["const"] == W.LANE_TABLE_FORMAT
    assert ln["name"]["pattern"] == f"^{W.LANE_NAME_RE.pattern}$"
    assert ln["image"]["pattern"] == f"^{W.LANE_IMAGE_RE.pattern}$"
    assert ln["claim_kinds"]["pattern"] == f"^{W.LANE_KINDS_RE.pattern}$"
    assert sch["$defs"]["path"]["maxLength"] == W.LANE_PATH_MAX - 1
    assert set(ln) == {"name", "image", "statement_index", "claim_kinds", "code"}  # what `read_lane_table` reads


# a lane the worker takes and one it refuses, each beside a good first lane; the schema must say the same
LANES_OK: list[Json] = [
    lane("canary", "p2m-v18"),
    lane("canary", "p2m-v18", statement_index=None, code=None),
    lane("canary", "p2m-v18", statement_index="/var/lib/index/2030-01-01/index.sqlite"),
    lane("canary", "p2m-v18", statement_index="/" + "i" * 398),
    lane("canary", "p2m-v18", code="/opt/releases/" + "b" * 40),  # a tree that does not load: the lane is left out
    lane("canary", "p2m-v18", code="/" + "c" * 398),
    lane("canary", "p2m-v18", workers=2, note="the writer's own keys"),
    lane("a" * 32, "p2m-v18,p2m-v17"),
    lane("canary", "p2m-v18," + "k" * 192),  # 200 characters
    lane("canary", "p2m-other"),  # a kind its release lacks: the lane is left out, the table stands
    {**lane("canary", "p2m-v18"), "image": "p2m:" + "t" * 128},
]
LANES_BAD: list[Any] = [
    "canary",
    None,
    {k: v for k, v in lane("canary").items() if k != "name"},
    {k: v for k, v in lane("canary").items() if k != "image"},
    {k: v for k, v in lane("canary").items() if k != "claim_kinds"},
    lane("Canary"),
    lane("a" * 33),
    lane("canary\n"),
    lane(""),
    {**lane("canary"), "image": "p2m"},
    {**lane("canary"), "image": "p2m:" + "t" * 129},
    {**lane("canary"), "image": "p2m:tag\n"},
    {**lane("canary"), "image": None},
    lane("canary", ""),
    lane("canary", "p2m-v18,"),
    lane("canary", "p2m-v18, p2m-v17"),
    lane("canary", "p2m-v18\n"),
    {**lane("canary"), "claim_kinds": ["p2m-v18"]},
    lane("canary", "p2m-v18," + "k" * 193),
    lane("canary", statement_index="var/index.sqlite"),
    lane("canary", statement_index="/var/index\n.sqlite"),
    lane("canary", statement_index="/" + "i" * 399),
    lane("canary", statement_index=7),
    lane("canary", code="releases/b"),
    lane("canary", code="/opt/releases\n/b"),
    lane("canary", code="/" + "c" * 399),
    lane("canary", code="/opt/releases/b\x00"),  # the worker cannot resolve it
    lane("canary", code=False),
]
TABLES_OK: list[Json] = [
    {"format": 1, "lanes": [lane()]},
    {"format": 1, "profile": "p2m", "lanes": [lane()], "written_by": "the runner's set-up"},
    {"format": 1.0, "lanes": [lane()]},
]
TABLES_BAD: list[Any] = [
    {"format": 2, "lanes": [lane()]},
    {"format": "1", "lanes": [lane()]},
    {"lanes": [lane()]},
    {"format": 1},
    {"format": 1, "lanes": {"v17": lane()}},
    {"format": 1, "lanes": []},  # the worker: no lane claims a kind
    [lane()],
    None,
]


@pytest.mark.parametrize("doc", [*TABLES_OK, *({"format": 1, "lanes": [lane(), x]} for x in LANES_OK)])
def test_a_table_the_worker_reads_keeps_the_schema(tmp_path: Path, doc: Json) -> None:
    assert reads(doc, tmp_path) is None
    assert contracts.lane_table_errors(doc) == []


@pytest.mark.parametrize("doc", [*TABLES_BAD, *({"format": 1, "lanes": [lane(), x]} for x in LANES_BAD)])
def test_a_table_the_worker_refuses_breaks_the_schema(tmp_path: Path, doc: object) -> None:
    assert reads(doc, tmp_path) is not None
    assert contracts.lane_table_errors(doc)


def test_where_the_schema_and_the_worker_differ(tmp_path: Path) -> None:
    """The one known difference, and it is the schema that is stricter: the worker compares `format` with `==`, so it
    reads a table whose format is `true`. The schema describes what a writer should write; the worker's behaviour on a
    table is its own (`read_lane_table` does not use the schema)."""
    doc = {"format": True, "lanes": [lane()]}
    assert reads(doc, tmp_path) is None
    assert contracts.lane_table_errors(doc) == ["format: 1 was expected"]


def test_lane_table_check_and_schema_on_the_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "lane-table.json"
    f.write_text(json.dumps({"format": 1, "lanes": [lane(), lane("canary", "p2m-v18", statement_index=None)]}))
    assert cli.main(["lane-table", "check", str(f)]) == 0
    assert capsys.readouterr().out == f"{f}: ok (lane-table.schema.json)\n"
    assert cli.main(["lane-table", "schema"]) == 0
    assert json.loads(capsys.readouterr().out) == contracts.schema("lane-table")
    f.write_text(json.dumps({"format": 1, "lanes": [lane("Canary"), {"name": "v17"}]}))
    assert cli.main(["lane-table", "check", str(f)]) == 1
    got = capsys.readouterr()
    assert got.out == "" and got.err.splitlines() == [
        f"{f}: lanes/0/name: 'Canary' does not match '^[a-z0-9][a-z0-9_-]{{0,31}}$'",
        f"{f}: lanes/1: 'image' is a required property",
        f"{f}: lanes/1: 'claim_kinds' is a required property",
    ]
    f.write_text("format: 1")
    assert cli.main(["lane-table", "check", str(f)]) == 1
    assert capsys.readouterr().err == f"{f}: unreadable (JSONDecodeError)\n"
    assert cli.main(["lane-table", "check"]) == 2
    assert capsys.readouterr().err == "lane-table check FILE\n"
