# SPDX-License-Identifier: Apache-2.0
"""Which theorems a trial already took: derived each time, never folded.

A theorem is taken when any of these says so:

- `tasks`: a leaf of a task on the gateway's public list (any trial, any state): the leaf id is `p2m-` and the first 6
  (or 8) hex digits of the theorem id, so every theorem whose id starts with them counts as that leaf;
- `catalog`: the catalog's `tried` mark (`readings/`);
- `registry`: a line of the leaf register (leaves.jsonl);
- `state`: the old selection state's `taken` (history.json.gz, read only), or a frozen export of it (`export`, a sorted
  JSON list of theorem ids): the folds before this command recorded leaves there that no other record holds (a leaf
  taken at a fold and never run).

`Taken.sources(tid)` says which records name a theorem; a theorem only the old state names is refused all the same and
listed apart (`only_in_state`), so the export can be checked against the other records over time.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from .store import read_json

Source = Literal["tasks", "catalog", "registry", "state"]


def _hex(tid: str) -> str:
    return tid.replace("-", "").lower()


@dataclass
class Taken:
    by_id: dict[str, set[Source]] = field(default_factory=dict[str, set[Source]])
    leaf_prefixes: dict[str, str] = field(default_factory=dict[str, str])  # hex prefix -> the leaf id of a task

    def add(self, tids: Iterable[str], source: Source) -> None:
        for t in tids:
            self.by_id.setdefault(t, set()).add(source)

    def add_task_leaves(self, leaf_ids: Iterable[str]) -> None:
        for lid in leaf_ids:
            if lid.startswith("p2m-"):
                self.leaf_prefixes[lid[4:].lower()] = lid

    def task_leaf(self, tid: str) -> str | None:
        """The task leaf id that names theorem `tid` (by its 8 or 6 hex digits), else None."""
        h = _hex(tid)
        return self.leaf_prefixes.get(h[:8]) or self.leaf_prefixes.get(h[:6])

    def sources(self, tid: str) -> set[Source]:
        out = set(self.by_id.get(tid, set()))
        if self.task_leaf(tid) is not None:
            out.add("tasks")
        return out

    def __contains__(self, tid: object) -> bool:
        return isinstance(tid, str) and bool(self.sources(tid))

    def only_in_state(self, tids: Iterable[str]) -> list[str]:
        """Of `tids`, those the old state alone names, sorted."""
        return sorted(t for t in tids if self.sources(t) == {"state"})


def derive(
    task_leaf_ids: Iterable[str],
    catalog_tried: Iterable[str],
    registry_lines: Iterable[Mapping[str, Any]],
    state_taken: Iterable[str],
) -> Taken:
    tk = Taken()
    tk.add_task_leaves(task_leaf_ids)
    tk.add(catalog_tried, "catalog")
    tk.add((str(x["theorem_id"]) for x in registry_lines if x.get("theorem_id")), "registry")
    tk.add(state_taken, "state")
    return tk


def from_state(folder: Path) -> list[str]:
    """The old state's `taken`, read only (its history file; nothing there is written or locked)."""
    hist: object = read_json(folder / "history.json.gz", None)
    if not isinstance(hist, dict):
        raise ValueError(f"{folder}: no history.json.gz (not a selection state)")
    raw: object = cast(dict[str, Any], hist).get("taken")
    if not isinstance(raw, list):
        raise ValueError(f"{folder}/history.json.gz: no `taken` list")
    return sorted(str(x) for x in cast(list[object], raw))


def from_seed(path: Path) -> list[str]:
    """A frozen export (`export`): a JSON list of theorem ids."""
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in cast(list[object], raw)):
        raise ValueError(f"{path}: not a JSON list of theorem ids")
    return sorted(cast(list[str], raw))


def export(folder: Path, out: Path) -> int:
    """The old state's `taken` as a seed file (sorted, one JSON list); the count."""
    ids = from_state(folder)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(ids, indent=0) + "\n", encoding="utf-8")
    return len(ids)
