# SPDX-License-Identifier: Apache-2.0
"""Every running scaffold's resolved declaration, as committed snapshots.

A declaration file under `runtime/data/scaffolds/` states only what its scaffold changes from its base
(`scaffold.declaration` resolves it against the root, `runtime/data/scaffold-root.json`). The snapshot is the resolved,
complete declaration, every key in sorted order: what the scaffold runs. A change to the root (a new feature key with
its off value) or to any file in a scaffold's lineage changes the snapshot of every scaffold it reaches, so a pull
request shows each one, and nothing changes a shipped scaffold unseen. syrupy fails on a missing snapshot (a new
scaffold adds its own file) and on one no test uses (a retired scaffold's goes with it).

Update after a deliberate change: `uv run pytest tests/snapshots/test_scaffold_declarations.py --snapshot-update`,
then read the diff.
"""

from __future__ import annotations

import json

import pytest
from syrupy.assertion import SnapshotAssertion
from syrupy.extensions.single_file import SingleFileSnapshotExtension, WriteMode

from prove2me_agent.runtime import scaffold


class Json(SingleFileSnapshotExtension):
    """One JSON file per snapshot, so a diff shows the keys."""

    _write_mode = WriteMode.TEXT
    file_extension = "json"


@pytest.fixture
def snap(snapshot: SnapshotAssertion) -> SnapshotAssertion:
    return snapshot.use_extension(Json)


def canonical(doc: object) -> str:
    return json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_resolved_declaration(snap: SnapshotAssertion, name: scaffold.ScaffoldName) -> None:
    assert canonical(scaffold.declaration(name)) == snap
