# SPDX-License-Identifier: Apache-2.0
"""The JSON records the check reads and writes (check.json, the outline's manifest, the ledger's entries, a leaf):
plain objects, as the research runtime writes them, so both runtimes read each other's files. `obj` and `arr` read a
field that may be missing or empty."""

from __future__ import annotations

from typing import Any

Json = dict[str, Any]


def obj(d: Json | None, key: str) -> Json:
    """d[key] when it is a non-empty object, else {} (`(d or {}).get(key) or {}`)."""
    v: Json | None = d.get(key) if d else None
    return v or {}


def arr(d: Json | None, key: str) -> list[Any]:
    """d[key] when it is a non-empty list, else [] (`(d or {}).get(key) or []`)."""
    v: list[Any] | None = d.get(key) if d else None
    return v or []
