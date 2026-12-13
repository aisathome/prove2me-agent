# SPDX-License-Identifier: Apache-2.0
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

def default_state() -> Path: ...
def mem_available_gb() -> float: ...
def mem_total_gb() -> float: ...

class Host:
    state: Path
    slots: int
    build_min_free_gb: float
    cpus: float
    memory_gb: int
    pids: int
    threads: int
    nice: int
    slot_poll_s: float
    def __init__(
        self,
        state: Path = ...,
        slots: int = ...,
        build_min_free_gb: float = ...,
        cpus: float = ...,
        memory_gb: int = ...,
        pids: int = ...,
        threads: int = ...,
        nice: int = ...,
        slot_poll_s: float = ...,
    ) -> None: ...
    @classmethod
    def sized(cls, state: Path | None = None, **over: Any) -> Host: ...
    @property
    def slot_dir(self) -> Path: ...
    def limits(self) -> dict[str, int]: ...
    def slot(self, log: Path | None = None, sleep: Any = ...) -> AbstractContextManager[int]: ...
    def shell(
        self,
        cmd: str | list[str],
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        log: Path | None = None,
        slot: bool = False,
        timeout: float | None = None,
        check: bool = False,
    ) -> tuple[int, str]: ...
