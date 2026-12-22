# SPDX-License-Identifier: Apache-2.0
"""Configuration from the environment. Every key is given by the operator; nothing here holds one.

P2M_API_KEY            prove2me agent API key (needed for any live request)
P2M_API_BASE           prove2me API base URL (default: the public prove2.me API)
P2M_STATE_DIR          the selection state folder (pool, history, yields, definitions)
P2M_LOOKUP_CACHE       the lookup cache folder (default: the state folder)
P2M_CATALOG_DIR        the catalog folder (`p2m-select catalog`; scan and run read it when it is given)
P2M_READER_FIRST       the first reader: qwen (default), claude-code, anthropic or recorded
P2M_READER_CHECK       the check reader: claude-code (default), qwen, anthropic or recorded

The Qwen reader (an OpenAI-compatible chat completions API):
P2M_QWEN_BASE_URL      the API base URL (default https://api.aisathome.org/v1)
P2M_QWEN_MODEL         the model (default qwen3.8-27b-q3)
P2M_QWEN_KEY_ENV       the name of the variable that holds the API key (default P2M_QWEN_API_KEY)
P2M_QWEN_THINKING_FIRST, P2M_QWEN_THINKING_CHECK
                       thinking per role: default, low, budget1k or off (defaults: budget1k, default)
P2M_QWEN_BUSY_WAIT_S   how long one request may wait out a busy gateway, in seconds (default 1800)
P2M_QWEN_JOBS          requests at once (default 1)

The Claude Code reader (the `claude` command line, logged in; for a person running a selection on their machine):
P2M_CLAUDE_CODE_BIN    the command (default claude)
P2M_CLAUDE_CODE_MODEL  the model (default claude-opus-5-5)
P2M_CLAUDE_CODE_EFFORT the effort (default high)
P2M_CLAUDE_CODE_TIMEOUT_S  seconds one batch may take (default 3600)

The Claude API reader (not a default):
ANTHROPIC_API_KEY      the Claude API key (or any credential the SDK finds)
P2M_READER_MODEL       the reader model (default claude-opus-5-5)

The state migration (`p2m-select migrate-state`):
P2M_RESEARCH_DIR       the research folder the state is migrated from (default below)
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_API_BASE = "https://prove2.me/api/v1"
READERS = ("qwen", "claude-code", "anthropic", "recorded")
DEFAULT_READERS = {"first": "qwen", "check": "claude-code"}

DEFAULT_QWEN_BASE_URL = "https://api.aisathome.org/v1"
DEFAULT_QWEN_MODEL = "qwen3.8-27b-q3"
DEFAULT_QWEN_KEY_ENV = "P2M_QWEN_API_KEY"
DEFAULT_THINKING = {"first": "budget1k", "check": "default"}
DEFAULT_BUSY_WAIT_S = 1800.0
DEFAULT_QWEN_JOBS = 1

# no default: the research folder is private to the operator; set P2M_RESEARCH_DIR to migrate from it
DEFAULT_RESEARCH_DIR: Path | None = None
# the research folder's lookup cache, relative to it
RESEARCH_LOOKUP_CACHE = Path("work/lookup-cache/lookup-cache.json.gz")


@dataclass(frozen=True)
class QwenConfig:
    base_url: str = DEFAULT_QWEN_BASE_URL
    model: str = DEFAULT_QWEN_MODEL
    key_env: str = DEFAULT_QWEN_KEY_ENV
    thinking: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_THINKING))  # role -> thinking
    busy_wait_s: float = DEFAULT_BUSY_WAIT_S
    jobs: int = DEFAULT_QWEN_JOBS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> QwenConfig:
        e = os.environ if env is None else env
        return cls(
            base_url=(e.get("P2M_QWEN_BASE_URL") or DEFAULT_QWEN_BASE_URL).rstrip("/"),
            model=e.get("P2M_QWEN_MODEL") or DEFAULT_QWEN_MODEL,
            key_env=e.get("P2M_QWEN_KEY_ENV") or DEFAULT_QWEN_KEY_ENV,
            thinking={
                "first": e.get("P2M_QWEN_THINKING_FIRST") or DEFAULT_THINKING["first"],
                "check": e.get("P2M_QWEN_THINKING_CHECK") or DEFAULT_THINKING["check"],
            },
            busy_wait_s=float(e.get("P2M_QWEN_BUSY_WAIT_S") or DEFAULT_BUSY_WAIT_S),
            jobs=max(1, int(e.get("P2M_QWEN_JOBS") or DEFAULT_QWEN_JOBS)),
        )


@dataclass(frozen=True)
class ClaudeCodeConfig:
    exe: str = "claude"
    model: str = "claude-opus-5-5"
    effort: str = "high"
    timeout: float = 3600.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ClaudeCodeConfig:
        e = os.environ if env is None else env
        d = cls()
        return cls(
            exe=e.get("P2M_CLAUDE_CODE_BIN") or d.exe,
            model=e.get("P2M_CLAUDE_CODE_MODEL") or d.model,
            effort=e.get("P2M_CLAUDE_CODE_EFFORT") or d.effort,
            timeout=float(e.get("P2M_CLAUDE_CODE_TIMEOUT_S") or d.timeout),
        )


@dataclass(frozen=True)
class Config:
    api_base: str
    api_key: str | None
    state_dir: Path | None
    cache_dir: Path | None
    readers: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_READERS))  # role -> backend
    qwen: QwenConfig = field(default_factory=QwenConfig)
    claude_code: ClaudeCodeConfig = field(default_factory=ClaudeCodeConfig)
    research_dir: Path | None = DEFAULT_RESEARCH_DIR
    catalog_dir: Path | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        e = os.environ if env is None else env
        state = Path(e["P2M_STATE_DIR"]) if e.get("P2M_STATE_DIR") else None
        cache = Path(e["P2M_LOOKUP_CACHE"]) if e.get("P2M_LOOKUP_CACHE") else state
        roles: dict[str, str] = {}
        for role, default in DEFAULT_READERS.items():
            var = f"P2M_READER_{role.upper()}"
            roles[role] = e.get(var) or default
            if roles[role] not in READERS:
                raise SystemExit(f"{var}={roles[role]!r}: one of {', '.join(READERS)}")
        return cls(
            e.get("P2M_API_BASE") or DEFAULT_API_BASE,
            e.get("P2M_API_KEY") or None,
            state,
            cache,
            roles,
            QwenConfig.from_env(e),
            ClaudeCodeConfig.from_env(e),
            Path(e["P2M_RESEARCH_DIR"]) if e.get("P2M_RESEARCH_DIR") else DEFAULT_RESEARCH_DIR,
            Path(e["P2M_CATALOG_DIR"]) if e.get("P2M_CATALOG_DIR") else None,
        )

    def __repr__(self) -> str:  # never show the key
        key = "set" if self.api_key else "unset"
        return (
            f"Config(api_base={self.api_base!r}, api_key={key}, state_dir={self.state_dir!r}, readers={self.readers!r})"
        )
