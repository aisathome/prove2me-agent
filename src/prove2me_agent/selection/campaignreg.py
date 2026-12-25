# SPDX-License-Identifier: Apache-2.0
"""Register lines kept on the gateway: a trial the replenisher posts writes no git file, so each of its campaign items
carries the leaf's register fields in its public labels, and a later selection reads them back.

An item's labels (`register_labels`): `theorem_id`, `theorem` (the Lean name), `alias`, `group`, `selection` (the
selection the leaf first ran from), `added` (that line's date), `source` (the name's first dotted part), and the
trial's own `class` and `orphan`. Nothing else: no creator, no statement. Each value is at most LABEL_MAX bytes (a
longer one is left out; a line without a theorem id or a selection is not one).

`fetch` saves the project's public campaign list (`GET /v1/projects/{project}/campaigns`, paged by `next`); `lines`
reads the register lines from it; `merge` adds them to a register text where it has no line for that leaf or that
theorem (the register file wins).
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from typing import Any, cast

from prove2me_agent.runtime.post.registry import FIELDS, LEAF_ID_RE, RegistryError, theorem_hex

Json = dict[str, Any]
LABEL_MAX = 200
PAGE = 200
MAX_PAGES = 50
KEYS = ("theorem_id", "theorem", "alias", "group", "selection", "added", "source", "class", "orphan")


def register_labels(line: Mapping[str, Any], *, cls: str | None, orphan: bool | None) -> dict[str, str]:
    """The labels an item carries for its leaf's first register line (and the trial's class and orphan mark)."""
    theorem = str(line.get("theorem") or "")
    vals: dict[str, object] = {
        "theorem_id": line.get("theorem_id"),
        "theorem": theorem,
        "alias": line.get("alias"),
        "group": line.get("group"),
        "selection": line.get("selection"),
        "added": line.get("added"),
        "source": theorem.split(".")[0] if theorem else None,
        "class": cls,
        "orphan": None if orphan is None else ("yes" if orphan else "no"),
    }
    return {k: str(v) for k, v in vals.items() if v not in (None, "") and len(str(v).encode()) <= LABEL_MAX}


def fetch(get: Callable[[str], Json], gateway: str, project: str) -> list[Json]:
    """Every campaign of `project`, as the public list gives them."""
    out: list[Json] = []
    after: str | None = None
    base = f"{gateway.rstrip('/')}/v1/projects/{urllib.parse.quote(project, safe='')}/campaigns?limit={PAGE}"
    for _ in range(MAX_PAGES):
        page = get(base + (f"&after={urllib.parse.quote(after, safe='')}" if after else ""))
        raw = page.get("campaigns")
        if not isinstance(raw, list):
            raise ValueError("the campaign list holds no list of campaigns")
        out.extend(cast(Json, c) for c in cast(list[Any], raw) if isinstance(c, dict))
        nxt = page.get("next")
        if not nxt:
            return out
        after = str(nxt)
    raise ValueError(f"the campaign list needs more than {MAX_PAGES} pages")


def _items(c: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = c.get("items")
    return (
        [cast(Mapping[str, Any], i) for i in cast(list[Any], raw) if isinstance(i, Mapping)]
        if isinstance(raw, list)
        else []
    )


def lines(campaigns: Iterable[Mapping[str, Any]]) -> list[Json]:
    """The register lines the campaigns' items carry, oldest campaign first (by created_at), each leaf once."""
    out: dict[str, Json] = {}
    for c in sorted(campaigns, key=lambda c: str(c.get("created_at") or "")):
        for it in _items(c):
            lid = str(it.get("id") or "")
            raw = it.get("labels")
            lb = cast(Mapping[str, Any], raw if isinstance(raw, Mapping) else {})
            if not LEAF_ID_RE.match(lid) or lid in out or not lb.get("theorem_id") or not lb.get("selection"):
                continue
            try:
                theorem_hex(lb["theorem_id"])
            except RegistryError:
                continue
            out[lid] = {
                "id": lid,
                "theorem_id": str(lb["theorem_id"]),
                "theorem": lb.get("theorem"),
                "alias": lb.get("alias"),
                "selection": str(lb["selection"]),
                "group": lb.get("group"),
                "origin": None,
                "first_seen": None,
                "added": lb.get("added"),
            }
    return list(out.values())


def merge(text: str, extra: Iterable[Json]) -> tuple[str, list[str]]:
    """`text` (a register's lines) and the `extra` lines for leaves and theorems it does not name; the ids added."""
    ids: set[str] = set()
    hexes: set[str] = set()
    for raw in text.splitlines():
        if raw.strip():
            x = cast(Json, json.loads(raw))
            ids.add(str(x.get("id")))
            try:
                hexes.add(theorem_hex(x.get("theorem_id")))
            except RegistryError:
                continue
    added: list[str] = []
    out = text if not text or text.endswith("\n") else text + "\n"
    for x in extra:
        h = theorem_hex(x["theorem_id"])
        if x["id"] in ids or h in hexes:
            continue
        out += json.dumps({k: x.get(k) for k in FIELDS}, ensure_ascii=False) + "\n"
        ids.add(str(x["id"]))
        hexes.add(h)
        added.append(str(x["id"]))
    return out, added
