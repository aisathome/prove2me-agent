# SPDX-License-Identifier: Apache-2.0
"""The scaffold registry and its files (`runtime/scaffold.py`, `runtime/data/scaffolds/`).

- The folder is the registry: `SCAFFOLDS` is its files' names by number, and a stray file there stops the import.
- A file states only what its scaffold changes from its base (the root or an earlier running scaffold): resolving it
  and taking the changes back out of the resolved declaration give the file again, so no file carries a value its base
  already has.
- The root gives every switch its off value: a new feature key is added there, off, and no scaffold's file changes.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.runtime import scaffold

Json = dict[str, Any]
DATA = Path(scaffold.__file__).parent / "data"
ROOT_ON = {"post.index": "a plan setting (posts carry the statement index), not a feature: v22's own value"}


def test_the_registry_is_the_folder() -> None:
    files = sorted(p.stem for p in (DATA / "scaffolds").iterdir())
    assert set(scaffold.SCAFFOLDS) == set(files)
    assert [int(n[1:]) for n in scaffold.SCAFFOLDS] == sorted(int(n[1:]) for n in files)


def test_a_stray_file_in_the_folder_stops_the_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "scaffolds").mkdir()
    for n in ("v9.json", "v10.json"):
        (tmp_path / "scaffolds" / n).write_text("{}")
    monkeypatch.setattr(scaffold, "_data", lambda: tmp_path)
    assert scaffold._registry() == ("v9", "v10")  # pyright: ignore[reportPrivateUsage]  # by number, not by text
    (tmp_path / "scaffolds" / "v30-draft.json").write_text("{}")
    with pytest.raises(scaffold.ScaffoldError, match=r"v30-draft.json: not a scaffold declaration \(vN.json\)"):
        scaffold._registry()  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_each_file_states_only_what_it_changes(name: scaffold.ScaffoldName) -> None:
    doc = scaffold.written(name)
    b = scaffold.base_of(name)
    base = scaffold.declaration(b) if b is not None else {"scaffold": name, **scaffold.root()}
    assert scaffold.resolve(doc) == scaffold.declaration(name)
    ch, rm = scaffold.changes(base, scaffold.declaration(name))
    assert (ch, rm) == (doc["changes"], doc.get("remove") or [])
    assert doc["about"].strip()


def test_the_root_has_every_switch_off() -> None:
    from test_runtime_retired import ABSENT, _at, switches  # pyright: ignore[reportPrivateUsage]

    root = scaffold.root()
    assert "scaffold" not in root
    on: dict[str, object] = {}
    for path, off in switches().items():
        node = _at(root, path)
        if node is not ABSENT and node not in off:
            on[".".join(path)] = node
    assert set(on) == set(ROOT_ON), f"switches the root turns on (a feature's off belongs there): {on}"


NEWEST = scaffold.SCAFFOLDS[-1]
NEXT = f"v{int(NEWEST[1:]) + 1}"  # a name no file has: the next scaffold's


def file_(**kw: Any) -> Json:
    return {"scaffold": NEXT, "base": NEWEST, "about": "a test scaffold", "changes": {}, **kw}


def test_a_file_resolves_its_changes_and_removals() -> None:
    base = scaffold.declaration(scaffold.name(NEWEST))
    got = scaffold.resolve(file_(changes={"post": {"round1": {"minutes": 90}}, "rule_log": False}))
    assert got["scaffold"] == NEXT and got["post"]["round1"] == {**base["post"]["round1"], "minutes": 90}
    assert got["rule_log"] is False and {k: v for k, v in got.items() if k not in ("scaffold", "post", "rule_log")} == {
        k: v for k, v in base.items() if k not in ("scaffold", "post", "rule_log")
    }
    off = scaffold.resolve(file_(changes={"second_try": {"mode": "blank"}}, remove=[["second_try", "minutes"]]))
    assert off["second_try"] == {"mode": "blank", "seed": base["second_try"]["seed"]}  # what is not removed stays


@pytest.mark.parametrize(
    ("doc", "why"),
    [
        (file_(changes={"rule_log": True}), "the change is its base's value"),
        (file_(remove=[["texts", "no-such-text"]]), "which its base does not have"),
        (file_(base="v24"), "scaffold 'v24' is retired"),
        (file_(base="v31"), "'v31' is not a scaffold of this package"),
        ({**file_(base=NEWEST), "scaffold": "v1"}, f"its base {NEWEST} is no earlier scaffold"),
        (file_(changes={"scaffold": "v22"}), "its name is its file's `scaffold`, not a change"),
        (file_(remove=[["scaffold"]]), "its name is its file's `scaffold`, not a change"),
        (file_(extra=1), "Additional properties are not allowed"),
        ({k: v for k, v in file_().items() if k != "about"}, "'about' is a required property"),
    ],
)
def test_a_file_that_is_not_a_change_of_its_base_is_refused(doc: Json, why: str) -> None:
    with pytest.raises(scaffold.ScaffoldError, match=why):
        scaffold.resolve(doc)


def test_a_new_scaffold_is_one_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A scaffold that changes one number is one file: the registry, the resolution, the load and the spec contract
    take it with nothing else changed."""
    from prove2me_agent.runtime import spec

    folder = tmp_path / "data"
    folder.mkdir()
    for f in DATA.iterdir():
        (folder / f.name).symlink_to(f)
    (folder / "scaffolds").unlink()
    (folder / "scaffolds").mkdir()
    for f in (DATA / "scaffolds").iterdir():
        (folder / "scaffolds" / f.name).symlink_to(f)
    (folder / "scaffolds" / f"{NEXT}.json").write_text(json.dumps(file_(changes={"post": {"round1": {"minutes": 90}}})))
    monkeypatch.setattr(scaffold, "_data", lambda: folder)
    names = scaffold._registry()  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(scaffold, "SCAFFOLDS", names)
    caches = (scaffold.load, scaffold._resolved, spec._schema, spec._validator)  # pyright: ignore[reportPrivateUsage]
    for f in caches:
        f.cache_clear()
    try:
        assert names[-1] == NEXT and scaffold.base_of(scaffold.name(NEXT)) == NEWEST
        sc = scaffold.load(scaffold.name(NEXT))
        assert sc.post.round1.minutes == 90 and sc.budget_unit == scaffold.load(scaffold.name(NEWEST)).budget_unit
        assert NEXT in spec.schema()["$defs"]["running"]["enum"]
    finally:  # the real registry's again, once monkeypatch has put it back
        monkeypatch.undo()
        for f in caches:
            f.cache_clear()


def test_a_draft_not_in_the_folder_plans_under_the_simulator() -> None:
    """`simulate --scaffold-file` runs a next scaffold's file before it is in the folder: the plan reads it by name."""
    from prove2me_agent.runtime import simulate
    from prove2me_agent.runtime.post import plan

    sc = scaffold.from_dict(scaffold.resolve(file_(changes={"post": {"fix": {"minutes": 25}}})))
    with pytest.raises(plan.PlanError, match="is not a scaffold of this package"):
        plan._scaffold(NEXT)  # pyright: ignore[reportPrivateUsage]
    with simulate.as_declared(sc):
        assert plan._scaffold(NEXT) is sc  # pyright: ignore[reportPrivateUsage]
    assert scaffold.name(NEWEST) == NEWEST and not scaffold.known(NEXT)


def test_scaffold_show_prints_the_resolved_declaration(capsys: pytest.CaptureFixture[str]) -> None:
    from prove2me_agent.runtime import cli

    assert cli.main(["scaffold", "show", "v29"]) == 0
    assert json.loads(capsys.readouterr().out) == scaffold.declaration(scaffold.name("v29"))
    assert cli.main(["scaffold", "file", "v29"]) == 0
    assert json.loads(capsys.readouterr().out) == scaffold.written(scaffold.name("v29"))


def test_a_declaration_copy_is_the_callers() -> None:
    a = scaffold.declaration(scaffold.name("v22"))
    a["rule_log"] = "changed"
    assert scaffold.declaration(scaffold.name("v22"))["rule_log"] is False
    assert copy.deepcopy(scaffold.root()) == scaffold.root()
