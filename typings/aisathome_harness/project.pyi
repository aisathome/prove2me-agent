# SPDX-License-Identifier: Apache-2.0
import enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

class Status(enum.Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    LOCAL_ONLY = "local-only"
    ENDED = "ended"

class SubmitRefused(RuntimeError): ...

@dataclass(frozen=True)
class ProjectStatus:
    status: Status
    since: str | None = None
    agreement: str | None = None
    @property
    def may_submit(self) -> bool: ...
    def why_not(self) -> str | None: ...

def parse_status(text: str) -> ProjectStatus: ...
def read_status(path: Path) -> ProjectStatus: ...

@dataclass
class Task:
    id: str
    data: dict[str, Any] = field(default_factory=dict)

@dataclass
class Workspace:
    tree: Path
    home: Path
    raw: Path
    state: Path

class Project:
    name: str
    project_md: Path
    def __init__(self, project_md: Path) -> None: ...
    @property
    def status(self) -> ProjectStatus: ...
    def submit(self, task: Task, ws: Workspace) -> Any: ...
    def _submit(self, task: Task, ws: Workspace) -> Any: ...
