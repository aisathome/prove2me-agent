# SPDX-License-Identifier: Apache-2.0
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..sandbox.jail import Jail
from .toolchain import LeanToolchain

IMPORT_ROOTS: tuple[str, ...]
LIB: str

def snapshot(ws: Path, dest: Path, dirs: tuple[str, ...]) -> int: ...
def run(
    tc: LeanToolchain,
    image: str,
    *,
    ws: Path,
    trusted: Path,
    module: str,
    target: str,
    target_module: str,
    decl: str,
    mark: str,
    allowed: tuple[str, ...],
    work: Path,
    roots: tuple[str, ...] = ...,
    timeout: float | None = None,
    log: Path | None = None,
    execute: Callable[[Jail, list[str], float | None, Path | None], tuple[int, str]] | None = None,
    **limits: Any,
) -> tuple[int, str]: ...
