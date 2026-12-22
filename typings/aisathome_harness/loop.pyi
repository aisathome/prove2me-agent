# SPDX-License-Identifier: Apache-2.0
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .hostgit import TreeGit

def snapshot_base(tree: Path, state: Path) -> str: ...

@dataclass
class Timing:
    poll_s: float = 15
    first_edit_poll_s: float = 2
    checkpoint_s: float = 120
    suspend_jump_s: float = 60
    max_resumes: int = 3
    awake_ceiling: int = 3
    stall_after_error_s: float = 180
    stall_after_preempt_s: float = 720
    stall_after_retry_s: float = 1800
    first_edit_grace: int = 2
    loop_grace: int = 2
    gateway_backoff_s: float = 120
    wake_wait_s: float = 30
    preempt_wait_cap_s: float = 0
    preempt_backoff_s: float = 15
    preempt_backoff_max_s: float = 60
    background_wait_s: float = 0

@dataclass
class Prompts:
    resume: str = ...
    first_edit: str = ...
    loop: str = ...
    step_continue: str = ...
    step_reset_note: str = ...
    step_reset_cleared: str = ...
    step_notice_gone: str = ...
    machine_stop: str = ...
    gateway_error: str = ...
    def resume_after(self, gateway: bool) -> str: ...

@dataclass
class Provider:
    id: str = ...
    name: str = ...
    key_path: str = ...

DEFAULT_TIMING: Timing
DEFAULT_PROMPTS: Prompts
DEFAULT_PROVIDER: Provider
OPENCODE24_ENV: dict[str, str]

def gateway_context(base_url: str, key_file: str | None, model: str, timeout: float = 5) -> tuple[int, str]: ...
def opencode24_config(context: int, keep_tokens: int = 15_000, buffer: int | str | None = None) -> dict[str, Any]: ...
def tree_changed(git: TreeGit, targets: list[str], accept: Callable[[str], bool] = ...) -> bool: ...
def model_time_s(events: Path, start: int = 0, now: float | None = None) -> float: ...
def model_used_s(events: Path, start: int, segments: list[dict[str, Any]]) -> float: ...

class FirstEditWatch:
    events: Path
    step: int
    changed: Callable[[], bool]
    targets: list[str]
    grace: int
    offset: int
    steps: int
    last: bytes | None
    edited: bool
    def __init__(
        self, events: Path, step: int, changed: Callable[[], bool], targets: list[str] = ..., grace: int = ...
    ) -> None: ...
    def read(self) -> None: ...
    @property
    def near(self) -> bool: ...
    def again(self) -> bool: ...
    def poll(self) -> bool: ...

def run_segment(
    cmd: list[str], raw: Path, active_left_s: float, on_tick: Callable[[float], object] | None = None, **kw: Any
) -> dict[str, Any]: ...

@dataclass
class Session:
    task_id: str
    tree: Path
    raw: Path
    home: Path
    state: Path
    prompt: Callable[[int, int], str]
    command: Callable[[str, str | None], list[str]] | None = None
    sandbox: object | None = None
    prompts: Prompts = ...
    timing: Timing = ...
    provider: Provider = ...
    model_options: dict[str, Any] | None = None
    first_edit_step: int | None = None
    first_edit_targets: list[str] = ...
    first_edit_accept: Callable[[str], bool] = ...
    first_edit_again: bool = False
    loop_guard: bool = True
    before: Callable[[], object] | None = None
    stop: Callable[[], object] | None = None
    export: Callable[[str], str | None] | None = None
    close: Callable[[], object] | None = None
    collect: tuple[str, ...] = ()
    meta: Callable[[], dict[str, Any]] | None = None
    context: Callable[[str, str | None, str], tuple[int, str]] = ...
    model_url: Callable[[str], str] | None = None
    usage: Callable[[Path], dict[str, Any]] = ...
    headers: dict[str, str] | None = None
    segment: Callable[..., dict[str, Any]] | None = None
    log: Callable[[str], None] | None = None
    config_extra: dict[str, Any] | Callable[[int], dict[str, Any]] | None = None
    version: Callable[[], str | None] | None = None
    def __post_init__(self) -> None: ...
    @property
    def git(self) -> TreeGit: ...
    def say(self, msg: str) -> None: ...
    def first_edit_watcher(self, events: Path, step: int) -> FirstEditWatch: ...

def task_lock(raw: Path) -> AbstractContextManager[None]: ...
def run_session(
    s: Session,
    base_url: str,
    key_file: str | None,
    model: str,
    wall_min: int,
    steps: int,
    resume: bool = False,
    followup: str | None = None,
    retry: bool = False,
) -> dict[str, Any]: ...
