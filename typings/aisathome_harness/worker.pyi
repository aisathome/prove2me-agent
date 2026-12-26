# SPDX-License-Identifier: Apache-2.0
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Protocol

GIVE_BACK: int
CRASH: int
STOP_WAIT_S: float
CHECKPOINT_WAIT_S: float
CLEANUP_WAIT_S: float
LEASE_S: int
HEARTBEAT_S: float
POLL_S: float
REPORT_TRIES: int
REPORT_WAIT_S: float
MAX_CRASHES_IN_A_ROW: int
GIVE_BACK_REASON: str
LOCK_WAIT_S: dict[str, float]

class Refuse(Exception): ...
class GiveBack(Exception): ...
class Pause(GiveBack): ...

class _Clock(Protocol):
    def time(self) -> float: ...
    def monotonic(self) -> float: ...

class _Watch(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...

class Worker:
    c: Any
    name: str
    state: Path
    child: list[str]
    kinds: list[str] | None
    gate: Callable[[], str | None] | None
    clock: _Clock
    log: Callable[[str], None]
    popen: Callable[..., subprocess.Popen[bytes]]
    run: Callable[..., subprocess.CompletedProcess[bytes]]
    stopping: threading.Event
    lock: threading.Lock
    crashes: int
    proc: subprocess.Popen[bytes] | None
    pause_file: Path | None
    hold_s: int | None
    poll_s: float
    lease_s: int
    checkpoints: bool
    describe: str
    def __init__(
        self,
        client: Any,
        name: str,
        state: Path,
        child: list[str],
        *,
        on_claim: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        kinds: list[str] | None = None,
        lease_s: int = ...,
        heartbeat_s: float = ...,
        poll_s: float = ...,
        stop_wait_s: float = ...,
        checkpoint_wait_s: float = ...,
        cleanup_wait_s: float = ...,
        report_tries: int = ...,
        report_wait_s: float = ...,
        max_crashes: int = ...,
        min_free_gb: float = 0,
        disk_path: Path | None = None,
        pause_file: Path | None = None,
        keep_trees: bool = False,
        checkpoints: bool = False,
        hold_s: int | None = None,
        watchers: tuple[Callable[[Callable[[str], None]], _Watch], ...] = (),
        busy_file: Path | None = None,
        give_back_reason: str = ...,
        gate: Callable[[], str | None] | None = None,
        claim_lock: Path | None = None,
        describe: str = "",
        log: Callable[[str], None] = ...,
        clock: Any = ...,
        popen: Callable[..., Any] = ...,
        run: Callable[..., Any] = ...,
    ) -> None: ...
    def held_file(self, tid: str) -> Path: ...
    def hold(self, rec: dict[str, Any]) -> None: ...
    def held(self) -> list[dict[str, Any]]: ...
    def release(self, tid: str) -> None: ...
    def stop(self, *_: object) -> None: ...
    def notice(self, why: str = "") -> None: ...
    def paused(self) -> str | None: ...
    def run_forever(self, once: bool = False) -> int: ...
    def step(self) -> bool: ...
    def start(self, task: dict[str, Any], lease: str) -> None: ...
    def resume(self, rec: dict[str, Any]) -> None: ...
    def execute(self, rec: dict[str, Any]) -> None: ...
    def report_fail(self, rec: dict[str, Any], reason: str) -> None: ...
    def give_back(self, rec: dict[str, Any], save: bool = True) -> None: ...
    def checkpoint(self, rec: dict[str, Any]) -> None: ...
    def cleanup(self, rec: dict[str, Any]) -> None: ...
    def _claim_lock(self) -> AbstractContextManager[None]: ...
    def _busy(self, tid: str) -> Iterator[None]: ...

def child_main(
    argv: list[str],
    run: Callable[[dict[str, Any]], dict[str, Any]],
    cleanup: Callable[[dict[str, Any]], None] | None = None,
    checkpoint: Callable[[dict[str, Any]], int] | None = None,
    lock: Callable[[str, float], AbstractContextManager[object] | None] | None = None,
) -> int: ...
