# SPDX-License-Identifier: Apache-2.0
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

INFRA_MAX_STEPS: int

def round_errors(raw: Path, rm: dict[str, Any], refusal: str | None = None) -> dict[str, int]: ...
def classify_round(
    raw: Path,
    rm: dict[str, Any],
    outcome: str,
    refusal: str | None = None,
    refused_kind: str = "refused_by_endpoint",
    infra_max_steps: int = ...,
    proved: str = "proved",
) -> dict[str, Any]: ...
def gateway_probe(base_url: str, key_file: str | None, model: str, timeout: float = 60) -> bool: ...
def wait_for_gateway(
    probe: Callable[[], bool], poll_s: int = 300, max_wait_s: int = ..., sleep: Callable[[float], object] = ...
) -> bool: ...

@dataclass
class Rounds:
    raw: Path
    fix_rounds: int
    start: Callable[[], None]
    resume: Callable[[], None]
    followup: Callable[[str], None]
    check: Callable[[dict[str, Any], int], dict[str, Any]]
    feedback: Callable[[dict[str, Any], int, int], str | None]
    infra_retry: bool = True
    proved: str = "proved"
    retry_kinds: tuple[str, ...] = ("infra",)
    archive: Callable[[int], object] | None = None
    retry: Callable[[], None] | None = None
    probe: Callable[[], bool] | None = None
    room: Callable[[], None] | None = None
    wait: Callable[[Callable[[], bool]], bool] = ...
    pause: Callable[[dict[str, Any]], None] | None = None
    label: str = ""

def give_back(rm: dict[str, Any]) -> None: ...
def run_rounds(r: Rounds) -> dict[str, Any]: ...
