# SPDX-License-Identifier: Apache-2.0
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import loop
from ..host import Host

HOME: str
RUN: str

@dataclass
class Mount:
    source: Path
    target: Path | str
    ro: bool = True
    def args(self) -> list[str]: ...

@dataclass
class Recipe:
    image: str
    user: str = ...
    mounts: list[Mount] = ...
    env: dict[str, str] = ...
    path: list[str] = ...
    sinkhole: list[str] = ...
    overlays: list[tuple[Path, Path]] = ...
    slot_commands: dict[str, str] = ...
    knowledge: Path | None = None
    forwarder_image: str | None = None
    hold_preempted: bool = False
    def merged(self, **parts: Any) -> Recipe: ...

def container_name(key: str) -> str: ...

class Sandbox:
    recipe: Recipe
    host: Host
    key: str
    tree: Path
    home: Path
    state: Path
    base_url: str
    key_file: str | None
    model: str
    provider: loop.Provider
    name: str
    network: str
    def __init__(
        self,
        recipe: Recipe,
        host: Host,
        key: str,
        tree: Path,
        home: Path,
        state: Path,
        base_url: str,
        key_file: str | None,
        model: str,
        provider: loop.Provider | None = None,
    ) -> None: ...
    def volumes(self) -> list[str]: ...
    def model_url(self, base_url: str) -> str: ...
    def command(self, message: str, session_id: str | None) -> list[str]: ...
    def before(self) -> None: ...
    def stop(self) -> None: ...
    def opencode_version(self) -> str | None: ...
    def export(self, session_id: str) -> str: ...
    def close(self) -> None: ...
    def drop(self) -> None: ...
