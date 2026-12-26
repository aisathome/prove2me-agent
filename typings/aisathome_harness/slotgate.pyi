# SPDX-License-Identifier: Apache-2.0
from collections.abc import Callable
from typing import Any

STARTUP_S: float
MAX_PER_SLOT: int

def get_json(url: str, timeout: float = 15, user_agent: str = ...) -> dict[str, Any]: ...
def meminfo(path: str = ...) -> dict[str, float]: ...
def private_gb(m: dict[str, float]) -> float: ...
def holds_slot(
    t: dict[str, Any], now: float, idle_s: float | None, inflight_known: bool = False, startup_s: float = ...
) -> bool: ...

class MemoryGate:
    session: float
    reserve: float
    def __init__(
        self, session_gb: float, reserve_gb: float = 0.0, read: Callable[[], dict[str, float]] = ...
    ) -> None: ...
    def __call__(self) -> str | None: ...

class SlotGate:
    pick: str | None
    skip: dict[str, float]
    memory: Callable[[], str | None] | None
    def __init__(
        self,
        client: Any,
        per_slot: int | None,
        stats: Callable[[], dict[str, Any]] | None = None,
        clock: Any = ...,
        worker: str = "",
        kinds: list[str] | None = None,
        runnable: Callable[[dict[str, Any]], str | None] | None = None,
        memory: Callable[[], str | None] | None = None,
        idle_s: float | None = None,
        max_per_slot: int = ...,
        startup_s: float = ...,
        uses_model: Callable[[dict[str, Any]], bool] | None = None,
        log: Callable[[str], None] = ...,
        bootstrap: int = 0,
        waiting_s: float | None = ...,
    ) -> None: ...
    def __call__(self) -> str | None: ...

class Picking:
    def __init__(self, client: Any, gate: SlotGate) -> None: ...
    def __getattr__(self, k: str) -> Any: ...
    def claim(
        self, worker: str, lease_seconds: int = ..., kinds: list[str] | None = None, task: str | None = None, **kw: Any
    ) -> tuple[int, dict[str, Any]]: ...

def spare_capacity(
    client: Any,
    stats: Callable[[], dict[str, Any]],
    per_slot: int = 1,
    idle_s: float | None = None,
    max_per_slot: int = ...,
    startup_s: float = ...,
    uses_model: Callable[[dict[str, Any]], bool] | None = None,
    exclude: str | None = None,
    clock: Any = ...,
) -> dict[str, int] | None: ...
