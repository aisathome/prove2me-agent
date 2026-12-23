# SPDX-License-Identifier: Apache-2.0
"""v24's depth-first order (`depth_first`), which v25 took alone and every running scaffold after v22 keeps: a
leaf's follow-up tasks are claimed at its trial's band, before every leaf's first task, so a started leaf finishes
before new ones start; v22 claims them at their parent's order. The steps start in the outline's order either way."""

from __future__ import annotations

from pathlib import Path

import pytest
from leaf_builders import manifest, record, spec_

from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger


@pytest.mark.parametrize("sc", scaffold.SCAFFOLDS)
def test_follow_ups_are_claimed_at_the_trials_band_when_depth_first(tmp_path: Path, sc: str) -> None:
    led = Ledger(DirStore(tmp_path / "bucket"), "env")
    m = manifest(led, n=3)
    deep = scaffold.load(sc).depth_first
    assert deep is (sc != "v22")
    assert TK.child_order(spec_(sc=sc), 9004) == (9000 if deep else 9004)
    assert [r["index"] for r in TK.step_rows(m, ST.rows_of(m))] == [0, 1, 2]
    tasks = TK.next_tasks(spec_(sc=sc), m, {"next": "start", "holes": [0, 2]}, led, 9004, record)
    assert [t["order"] for t in tasks] == ([9000, 9000] if deep else [9004, 9004])
