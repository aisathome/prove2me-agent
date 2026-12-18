# SPDX-License-Identifier: Apache-2.0
"""Every registered scaffold's budget table at a trial's production settings, as committed snapshots.

The table (`runtime/budget_table.py`) is the minutes and rounds each kind of task gets: the first outline, the riskiest
step, the continuation, the other steps, the in-place task, the second try, the repair outline and the assembly repair,
each at several levels of the leaf's free budget. It is made by the runtime's own code. The settings are those of
`examples/settings.json`, the trial settings file's format: its plan's round 1 and fix rounds and the moderate-hard
lane's case cap.

A change to any budget, round or stop rule changes a file here, so a pull request shows what time and rounds a task now
gets, as the prompt snapshots show what text it reads; syrupy fails on a missing snapshot and on one no test uses. A
new scaffold adds its own file.

Update after a deliberate change: `uv run pytest tests/snapshots/test_budget_table.py --snapshot-update`, then read
the diff.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from syrupy.assertion import SnapshotAssertion
from syrupy.extensions.single_file import SingleFileSnapshotExtension, WriteMode

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import scaffold

SETTINGS = Path(__file__).resolve().parents[2] / "examples" / "settings.json"
LANE = "moderate_hard"


class Text(SingleFileSnapshotExtension):
    """One plain-text file per snapshot, so a diff shows the numbers."""

    _write_mode = WriteMode.TEXT
    file_extension = "txt"


@pytest.fixture
def snap(snapshot: SnapshotAssertion) -> SnapshotAssertion:
    return snapshot.use_extension(Text)


def production() -> BT.Regime:
    doc = json.loads(SETTINGS.read_text(encoding="utf-8"))
    return BT.regime_from_settings(doc, LANE, f"{SETTINGS.name}, lane {LANE}")


@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_budget_table(snap: SnapshotAssertion, name: scaffold.ScaffoldName) -> None:
    assert BT.render(scaffold.load(name), production()) == snap
