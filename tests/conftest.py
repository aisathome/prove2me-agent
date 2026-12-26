# SPDX-License-Identifier: Apache-2.0
"""Fixtures every test may use. Builders (a spec, a manifest's rows, a task record) are in `tests/leaf_builders.py`."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.post import busy


@pytest.fixture(autouse=True)
def _no_gateway_task_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads a real gateway's task list: the poster's default reader (`p2m-runtime post`'s, the open trials'
    leaves) answers an empty list. A test that needs tasks there passes `Services(tasks=...)`."""

    def empty(env: Mapping[str, str]) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(busy, "public_tasks", empty)


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    """An empty hole ledger in a folder store (environment `env`)."""
    return Ledger(DirStore(tmp_path / "bucket"), "env")
