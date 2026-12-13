# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
from typing import Any

LONG_TURN: int
LIBRARY: tuple[str, ...]

def round_behaviour(
    events: Path,
    start: int = 0,
    steps_file: Path | None = None,
    round_no: int | None = None,
    target: str | None = None,
    library: tuple[str, ...] = ...,
    long_turn: int = ...,
    target_cmd: str | None = None,
) -> dict[str, Any]: ...
