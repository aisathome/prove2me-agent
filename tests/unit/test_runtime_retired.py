# SPDX-License-Identifier: Apache-2.0
"""The running scaffolds and the retired ones (CONTRIBUTING.md, "Retiring a scaffold").

- No dead feature: every switch of the declaration schema (a key that can be off: null, false, or the value its
  `x-off` names) is on in at least one running scaffold. A switch that every running scaffold declares off is code no
  task runs: retire it with its schema key, or turn it on in a scaffold that runs. The one exception is a switch
  added for the next scaffold (`AWAITING`), and only while every running scaffold has it off.
- A retired scaffold's name is refused where a task would run under it, with a message that says it is retired: the
  task spec, the poster's plan, a claimed task's pins and the holes' lookup.
- Old records that name a retired scaffold are still read: the summary and the task list treat the name as a label.
"""

from __future__ import annotations

import copy
import json
from importlib import resources
from typing import Any, cast

import pytest

from prove2me_agent.runtime import release, scaffold, spec, worker
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.ops import summary as SM
from prove2me_agent.runtime.ops import tasks as TK
from prove2me_agent.runtime.post import plan as P

Json = dict[str, Any]
ABSENT = object()  # a switch inside a block a declaration leaves off (null): neither on nor off there


def schema() -> Json:
    raw = resources.files("prove2me_agent.runtime").joinpath("data", "scaffold.schema.json").read_text("utf-8")
    return cast(Json, json.loads(raw))


def _types(node: Json) -> set[str]:
    t: object = node.get("type")
    out: set[str] = (
        {str(x) for x in cast(list[object], t)} if isinstance(t, list) else {t} if isinstance(t, str) else set()
    )
    for alt in cast(list[Json], node.get("oneOf") or node.get("anyOf") or []):
        out |= _types(alt)
    return out


def _objects(node: Json) -> list[Json]:
    """The object forms of a schema node (itself, or its `oneOf` alternatives)."""
    alts = cast(list[Json], node.get("oneOf") or [])
    return [a for a in [node, *alts] if "properties" in a]


def switches(node: Json | None = None, path: tuple[str, ...] = ()) -> dict[tuple[str, ...], list[object]]:
    """Each switch of the schema, by its path, with its off values."""
    node = node if node is not None else schema()
    out: dict[tuple[str, ...], list[object]] = {}
    for obj in _objects(node):
        for k, sub in cast(dict[str, Json], obj["properties"]).items():
            p = (*path, k)
            off: list[object] = []
            ts = _types(sub)
            if "null" in ts:
                off.append(None)
            if ts == {"boolean"}:
                off.append(False)
            if "x-off" in sub:
                off.append(sub["x-off"])
            if off:
                out[p] = off
            out |= switches(sub, p)
    return out


def _at(doc: Json, path: tuple[str, ...]) -> object:
    x: Any = doc
    for k in path:
        if not isinstance(x, dict) or k not in x:
            return ABSENT
        x = cast(Json, x)[k]
    return cast(object, x)


def dead(decls: list[Json]) -> list[str]:
    """The switches off in every declaration of `decls` that declares them (a switch inside a block counts where
    the block is on)."""
    out: list[str] = []
    for p, off in switches().items():
        vals = [v for v in (_at(d, p) for d in decls) if v is not ABSENT]
        if vals and all(v in off for v in vals):
            out.append(".".join(p))
    return sorted(out)


def running() -> list[Json]:
    return [scaffold.declaration(n) for n in scaffold.SCAFFOLDS]


# Switches added off for the next scaffold to turn on: a running scaffold keeps the behaviour it ran with, so none of
# them may turn one on. A switch stays here only while it is off in every running scaffold: the scaffold that turns it
# on takes it out of this set (the test below fails until it does).
AWAITING = frozenset({"post.cut_keeps_plan_caps"})


def live_dead(decls: list[Json]) -> list[str]:
    """`dead`, without the switches that await their scaffold."""
    return [x for x in dead(decls) if x not in AWAITING]


def test_no_running_scaffold_leaves_a_feature_dead() -> None:
    got = dead(running())
    live = [x for x in got if x not in AWAITING]
    assert not live, f"switches no running scaffold turns on (dead code: retire them with their keys): {live}"
    assert set(got) >= AWAITING, f"on in a running scaffold, so no longer awaiting one: {sorted(AWAITING - set(got))}"


def test_the_switches_are_the_schemas() -> None:
    """The test above bites: the schema has switches of each kind, and one that every running scaffold turned off
    would be named."""
    sw = switches()
    assert sw[("depth_first",)] == [False] and sw[("extension",)] == [None] and sw[("try_scope",)] == ["env"]
    assert sw[("second_try",)] == [{"mode": "blank"}]
    for path, off in ((("depth_first",), False), (("try_scope",), "env"), (("extension",), None)):
        decls = copy.deepcopy(running())
        for d in decls:
            d[path[0]] = off
        assert live_dead(decls) == [".".join(path)]
    nested = copy.deepcopy(running())
    for d in nested:
        if d["budget_unit"] is not None:  # v28 declares it off, v29 on; v22 and v27 have no budget unit
            d["budget_unit"]["compactions"] = False
    assert live_dead(nested) == ["budget_unit.compactions"]


# ----------------------------------------------------------------------------- a retired scaffold's name


@pytest.mark.parametrize("name", sorted(scaffold.RETIRED))
def test_a_task_spec_naming_a_retired_scaffold_is_refused_as_retired(name: str) -> None:
    from test_runtime_units import SPECS

    doc = copy.deepcopy(SPECS["hole"])
    doc["scaffold"] = name
    doc["pins"]["scaffold"] = name
    errs = spec.errors(doc)
    assert errs[0] == f"scaffold: scaffold '{name}' is retired (this package runs {', '.join(scaffold.SCAFFOLDS)})"
    with pytest.raises(spec.SpecError, match=f"scaffold '{name}' is retired"):
        spec.check(doc)


def test_an_unknown_name_is_not_called_retired() -> None:
    runs = ", ".join(scaffold.SCAFFOLDS)
    assert scaffold.unknown("v999") == f"scaffold 'v999' is not a scaffold of this package (it runs {runs})"
    assert scaffold.unknown("v24").startswith("scaffold 'v24' is retired")


@pytest.mark.parametrize("name", sorted(scaffold.RETIRED))
def test_the_runtime_refuses_a_retired_scaffold_where_a_task_would_run(name: str) -> None:
    with pytest.raises(scaffold.ScaffoldError, match="is retired"):
        ST.scaffold_of(cast(Any, {"scaffold": name}))
    with pytest.raises(P.PlanError, match="is retired"):
        P.plan_settings({"trial": "t35", "scaffold": name, "blocks": [], "pins": {}})
    sp = {"v": 2, "scaffold": name, "pins": {"scaffold": name, "kind": "p2m-v17", "spec": 2}}
    (why,) = worker.pin_misses(sp, "9.9.9")
    assert why.startswith(f"scaffold '{name}' is retired (this release runs ")
    assert name not in release.eligibility()["scaffolds"]


# ----------------------------------------------------------------------------- old records


def test_old_records_naming_a_retired_scaffold_are_still_read() -> None:
    """A trial's gateway tasks from a retired scaffold's run: the summary counts them under its name, and the task
    list filters by it (tests/unit/test_runtime_ops.py holds more such tasks)."""
    from test_runtime_ops import model_task

    task = model_task("t30-p2m-aaaaaa-s1", "v24", "unfinished", 30)
    rs = SM.rows([task])
    assert rs[0]["scaffold"] == "v24" and SM.by_scaffold(rs)["v24"]["tasks"] == 1
    lanes = (str(task["labels"]["lane"]),)
    assert TK.Filter(trial="t30", lanes=lanes, scaffolds=("v24",), states=(str(task["state"]),)).match(task)


@pytest.mark.parametrize("name", sorted(scaffold.RETIRED))
def test_a_submit_task_from_a_retired_scaffold_is_still_valid(name: str) -> None:
    """A submit task's scaffold is the proof's provenance: a proof a retired scaffold made is still submitted, and
    `tasks resubmit` validates the copy it posts."""
    from test_runtime_units import SPECS

    doc = copy.deepcopy(SPECS["submit"])
    doc["scaffold"] = name
    assert spec.errors(doc) == []
    assert spec.check(doc).scaffold == name
