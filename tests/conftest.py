# SPDX-License-Identifier: Apache-2.0
"""Fixtures every test may use. Builders (a spec, a manifest's rows, a task record) are in `tests/leaf_builders.py`."""

from __future__ import annotations

from pathlib import Path

import pytest

from prove2me_agent.runtime.holes.ledger import DirStore, Ledger


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    """An empty hole ledger in a folder store (environment `env`)."""
    return Ledger(DirStore(tmp_path / "bucket"), "env")
