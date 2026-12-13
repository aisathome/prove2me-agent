# SPDX-License-Identifier: Apache-2.0
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

TASK_HEADER: str
DEFAULT_LEASE_S: int
SECRET_LIKE: re.Pattern[str]

def safe_text(text: object, limit: int) -> str: ...
def error_text(body: object) -> str: ...
def task_headers(task: str) -> dict[str, str]: ...
def last_note(task: dict[str, Any]) -> str: ...

class Reply(NamedTuple):
    status: int
    body: Any

class QueueClient:
    gateway: str
    project: str
    base: str
    key_file: Path | None
    timeout: float
    user_agent: str
    hold_refused: bool
    def __init__(
        self,
        gateway: str,
        key_file: str | Path | None,
        project: str,
        timeout: float = 30,
        *,
        key: str | None = None,
        user_agent: str = ...,
        retries: int = 0,
        retry_wait_s: float = 1.0,
        sleep: Callable[[float], None] = ...,
    ) -> None: ...
    def call(self, method: str, path: str = "", body: dict[str, Any] | None = None) -> Reply: ...
    @staticmethod
    def _t(task: str) -> str: ...
    def create(self, task: dict[str, Any]) -> Reply: ...
    def list(self, state: str = "", kind: str = "", exported: str = "") -> Reply: ...
    def get(self, task: str) -> Reply: ...
    def claim(
        self,
        worker: str,
        lease_seconds: int = ...,
        kinds: list[str] | None = None,
        task: str | None = None,
        max_class: int | None = None,
        hold_seconds: int | None = None,
    ) -> Reply: ...
    def waiting(self, worker: str) -> Reply: ...
    def heartbeat(self, task: str, worker: str, lease: str) -> Reply: ...
    def complete(self, task: str, worker: str, lease: str, result: dict[str, Any]) -> Reply: ...
    def fail(
        self,
        task: str,
        worker: str,
        lease: str,
        reason: str = "",
        requeue: bool = False,
        fix: dict[str, Any] | None = None,
    ) -> Reply: ...
    def give_back(self, task: str, worker: str, lease: str, reason: str = ...) -> Reply: ...
    def cancel(self, task: str, reason: str = "") -> Reply: ...
