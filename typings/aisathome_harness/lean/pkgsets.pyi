# SPDX-License-Identifier: Apache-2.0
from collections.abc import Callable
from pathlib import Path

MATHLIB_OLEAN: Path
READABLE: str

def key(manifest_text: str) -> str: ...
def make_readable(pset: Path) -> int: ...
def link_packages(pset: Path, tree: Path, run: Callable[[str], object] | None = None) -> None: ...
