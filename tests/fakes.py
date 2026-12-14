# SPDX-License-Identifier: Apache-2.0
"""A prove2me client that answers from recorded responses (no network)."""

from __future__ import annotations

import urllib.parse
from typing import Any

from prove2me_agent.selection.api import BudgetSpent

NOT_RECORDED = 599


class FakeClient:
    """`answers`: {phase: {path: body}}; `definitions`: definition records, searched by exact name. A path with no
    recorded answer gets NOT_RECORDED and is listed in `misses`."""

    def __init__(self, answers: dict[str, dict[str, Any]], definitions: list[dict[str, Any]], cap: int | None = None):
        self.answers, self.phase = answers, next(iter(answers))
        self.by_name: dict[str, list[dict[str, Any]]] = {}
        for d in definitions:
            self.by_name.setdefault(d["definition_name"], []).append(d)
        self.cap, self.requests = cap, 0
        self.misses: list[str] = []
        self.paths: list[str] = []

    def get(self, path: str) -> tuple[int, Any]:
        if self.cap is not None and self.requests >= self.cap:
            raise BudgetSpent(path)
        self.requests += 1
        self.paths.append(path)
        if path.startswith("/definitions?"):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            names = q.get("definition_name") or q.get("q") or []
            return 200, {"definitions": [d for n in names for d in self.by_name.get(n, [])]}
        if path in self.answers[self.phase]:
            return 200, self.answers[self.phase][path]
        self.misses.append(path)
        return NOT_RECORDED, {}
