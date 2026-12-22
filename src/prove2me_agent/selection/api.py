# SPDX-License-Identifier: Apache-2.0
"""The prove2me API for selections: the client (paced, counted, capped) and the endpoints a selection reads.

The client is shared with the runtime (`prove2me_agent.common.prove2me`); a selection uses its default policy,
`SELECTION`. Every GET waits 0.2 s first, so a selection never sends prove2me more than about five requests a second.
A 429 or 5xx answer is retried once after 60 s (longer when a 429's Retry-After asks for it); a second one stops the
run (`StopRun`), because a busy server is a reason to stop, not to push. `cap` is a hard limit on the requests this
client sends (the token refresh included): a request that would pass it is refused before it is sent (`BudgetSpent`),
which is how a run's lookup budget holds.

The only non-GET request is the token refresh (POST /agent/refresh with the API key). Response fields that look
like credentials or e-mail addresses are redacted before anyone sees them.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Iterable

from prove2me_agent.common.prove2me import (
    SELECTION_USER_AGENT as USER_AGENT,
)
from prove2me_agent.common.prove2me import (
    TOKEN_MARGIN_S,
    BudgetSpent,
    Client,
    Prove2meClient,
    StopRun,
    redact,
)

__all__ = ["TOKEN_MARGIN_S", "USER_AGENT", "BudgetSpent", "Client", "Prove2meClient", "StopRun", "redact"]


# ----------------------------------------------------------------------------- the endpoints a selection reads


def q(s: str) -> str:
    return urllib.parse.quote(s, safe="")


PAGE = 200


def open_theorems_path(rev: str, offset: int, limit: int = PAGE) -> str:
    return f"/theorems?status=Open&sort=newest&view=full&limit={limit}&offset={offset}&env={rev}"


def siblings_path(ns_query: str) -> str:
    return f"/theorems?view=full&limit=200&q={q(ns_query)}"


def submissions_path(tid: str) -> str:
    return f"/theorems/{tid}/submissions?limit=50"


def decompositions_path(tid: str) -> str:
    return f"/theorems/{tid}/decompositions"


def theorem_path(tid: str) -> str:
    return f"/theorems/{tid}"


def missions_path(tid: str) -> str:
    return f"/theorems/{tid}/missions"


def mission_search_path(name: str) -> str:
    return f"/missions?limit=10&q={q(name[:150])}"


def graph_path(tid: str) -> str:
    return f"/theorems/{tid}/graph?depth=10"


def definition_path(name: str) -> str:
    return f"/definitions?view=full&limit=5&definition_name={q(name)}"


def definitions_batch_path(names: Iterable[str], limit: int = 5) -> str:
    return f"/definitions?view=full&limit={limit}&" + "&".join(f"q={q(n)}" for n in names)
