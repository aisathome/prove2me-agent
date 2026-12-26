# SPDX-License-Identifier: Apache-2.0
"""What every running scaffold does follows from its declaration, feature by feature.

`CAPABILITIES` is the table: a feature key and a check that the runtime does what each running scaffold declares for
it, on or off, run for every scaffold in the registry, so a new scaffold is held to it with no test written for it.
A feature whose rule needs a leaf's whole story (a ledger, tasks, rounds) has its own test file by name
(`FEATURE_FILES`), where its rule is tested against its own off. Every switch of the declaration schema is in one
or the other: a new feature key adds its line here.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path

import pytest
from leaf_builders import spec_
from test_runtime_retired import switches

from prove2me_agent.runtime import compute, meter, prompts, scaffold
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import Ledger

UNIT = Path(__file__).parent
PROMPTS = Path(prompts.__file__)


def _budget_unit(sc: scaffold.Scaffold, led: Ledger) -> None:
    assert meter.unit(sc) == sc.budget_unit
    assert compute.leaf_cap(sc.scaffold, 2.0).unit == sc.budget_unit


def _extension(sc: scaffold.Scaffold, led: Ledger) -> None:
    x = sc.extension
    got = compute.leaf_cap(sc.scaffold, 2.0).ext_gpu_h
    assert got == (x.total_gpu_h if x is not None and x.total_gpu_h > 2.0 else None)
    assert compute.leaf_cap(sc.scaffold, 2.0, probe=True).ext_gpu_h is None  # a probe is never extended


def _depth_first(sc: scaffold.Scaffold, led: Ledger) -> None:
    assert TK.child_order(spec_(sc=sc.scaffold), 9004) == (9000 if sc.depth_first else 9004)


def _try_scope(sc: scaffold.Scaffold, led: Ledger) -> None:
    view = ST.tries(led, spec_(sc=sc.scaffold))
    assert (view is led) == (sc.try_scope == "env")


def _earlier_outlines(sc: scaffold.Scaffold, led: Ledger) -> None:
    assert all((t in sc.texts.by_name) == (sc.earlier_outlines is not None) for t in scaffold.EARLIER_OUTLINE_TEXTS)


def _precheck_defs(sc: scaffold.Scaffold, led: Ledger) -> None:
    assert ("precheck-defs" in sc.texts.by_name) == (sc.precheck_defs is not None)


CAPABILITIES: dict[str, Callable[[scaffold.Scaffold, Ledger], None]] = {
    "budget_unit": _budget_unit,
    "extension": _extension,
    "depth_first": _depth_first,
    "try_scope": _try_scope,
    "earlier_outlines": _earlier_outlines,
    "precheck_defs": _precheck_defs,
}
FEATURE_FILES: dict[str, str] = {
    "active_ceiling.exclude_queue": "test_runtime_leaf_rules.py",
    "budget_unit.compactions": "test_runtime_compactions.py",
    "budget_unit.retry_own_min": "test_runtime_compactions.py",
    "depth_gate": "test_runtime_leaf_rules.py",
    "false_claim_notes": "test_runtime_leaf_rules.py",
    "first_outline_stop": "test_runtime_moderate_hard_stops.py",
    "first_step_stop": "test_runtime_moderate_hard_stops.py",
    "hyp_carry": "test_runtime_leaf_rules.py",
    "lemmas_beside_inplace": "test_runtime_leaf_rules.py",
    "post.cut_keeps_plan_caps": "test_runtime_post.py",
    "post.index": "test_runtime_post.py",
    "precheck_patch": "test_runtime_precheck_by_class.py",
    "resume": "test_runtime_resume.py",
    "rule_log": "test_runtime_leaf_rules.py",
    "second_try": "test_runtime_leaf_rules.py",
    "source_extract": "test_runtime_leaf_rules.py",
    "source_extract.strip_private": "test_runtime_leaf_rules.py",
    "step_floors": "test_runtime_moderate_hard_stops.py",
}


@pytest.mark.parametrize("feature", list(CAPABILITIES))
@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_each_scaffold_does_what_it_declares(led: Ledger, name: scaffold.ScaffoldName, feature: str) -> None:
    CAPABILITIES[feature](scaffold.load(name), led)


def test_the_table_covers_every_switch() -> None:
    """Each switch is checked here for every scaffold, or has its test file, which names it."""
    keys = {".".join(p) for p in switches()}
    assert not set(CAPABILITIES) & set(FEATURE_FILES)
    assert set(CAPABILITIES) | set(FEATURE_FILES) == keys, sorted(keys ^ (set(CAPABILITIES) | set(FEATURE_FILES)))
    for key, f in FEATURE_FILES.items():
        assert key.split(".")[-1] in (UNIT / f).read_text(encoding="utf-8"), f"{f} does not name {key}"


def test_the_earlier_outline_texts_are_the_ones_rendered() -> None:
    """`scaffold.EARLIER_OUTLINE_TEXTS` is every text the earlier outlines' section renders, so the load-time check
    (a scaffold showing them pins each) covers each one a prompt may need."""
    tree = ast.parse(PROMPTS.read_text(encoding="utf-8"))
    section = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name.startswith("_earlier_")]
    rendered = {
        f"prompt/{n.right.value}"
        for f in section
        for n in ast.walk(f)
        if isinstance(n, ast.BinOp) and isinstance(n.right, ast.Constant) and isinstance(n.right.value, str)
    }
    assert len(section) == 2 and rendered == {*scaffold.EARLIER_OUTLINE_TEXTS, *scaffold.EARLIER_OUTLINE_USES}


@pytest.mark.parametrize("text", [*scaffold.EARLIER_OUTLINE_TEXTS, *scaffold.EARLIER_OUTLINE_USES])
def test_a_scaffold_showing_earlier_outlines_pins_each_text(text: str) -> None:
    doc = scaffold.declaration(scaffold.name("v27"))
    del doc["texts"][text]
    with pytest.raises(scaffold.ScaffoldError, match=f"{text} is not pinned"):
        scaffold.from_dict(doc)
    if text in scaffold.EARLIER_OUTLINE_USES:  # other sections render it: a scaffold without the section pins it too
        return
    off = scaffold.declaration(scaffold.name("v22"))
    off["texts"][text] = doc_text(text)
    with pytest.raises(scaffold.ScaffoldError, match=f"it is off, and pins {text}"):
        scaffold.from_dict(off)


def doc_text(text: str) -> object:
    return scaffold.declaration(scaffold.name("v27"))["texts"][text]


def test_each_capability_tells_on_from_off() -> None:
    """Each check sees both values among the running scaffolds, so it is no check of a constant."""
    for feature in CAPABILITIES:
        on = {
            scaffold.declaration(n)[feature] is None or scaffold.declaration(n)[feature] in (False, "env")
            for n in scaffold.SCAFFOLDS
        }
        assert on == {True, False}, f"{feature} is the same in every running scaffold"
