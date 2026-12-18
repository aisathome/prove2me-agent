# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
from typing import Any

JAIL_UID: int
JAIL_USER: str

class Jail:
    image: str
    mounts: list[Any]
    env: dict[str, str]
    workdir: str
    user: str
    memory_gb: float
    pids: int
    cpus: float | None
    cpu_s: int | None
    output_limit: int
    def __init__(
        self,
        image: str,
        mounts: list[Any] = ...,
        env: dict[str, str] = ...,
        workdir: str = ...,
        user: str = ...,
        memory_gb: float = ...,
        pids: int = ...,
        cpus: float | None = ...,
        cpu_s: int | None = ...,
        tmp_mb: int = ...,
        fsize_mb: int = ...,
        output_limit: int = ...,
        umask: str = ...,
        name_prefix: str = ...,
    ) -> None: ...
    def args(self, argv: list[str], name: str) -> list[str]: ...
    def run(self, argv: list[str], timeout: float | None = None, log: Path | None = None) -> tuple[int, str]: ...

def kill(name: str) -> None: ...
def sweep() -> None: ...
