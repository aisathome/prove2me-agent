# SPDX-License-Identifier: Apache-2.0
"""What a selection carries from one trial to the next, in one folder (the state):

- `pool.json.gz`: every scanned theorem that passed the static screens, with its pre-rank and, for the rows of a
  trial's own scan window, `window` (that trial's number);
- `history.json.gz`: `looked` (every theorem an earlier selection looked up: id -> name, or null when only the id is
  known), `taken` (theorems some selection chose: never offered again), `readings` (every reading so far, by name),
  `scan_floor` (where the next window scan stops) and `leaf_ids` (leaf id -> theorem id, to keep leaf ids unique);
- `yields.json`: per creator [usable leaves, lookups], the base of the creator yield estimates (`counts`), and
  `folded`: one record per trial that `close` folded in;
- `definitions.json.gz`: the resolved definitions (slug -> record);
- the lookup cache (`lookup-cache.json.gz`, or the folder P2M_LOOKUP_CACHE names).

`close` folds a finished run into it, once per trial: the state is one lasting folder that every trial's `close`
advances. The creator counts are the one part a second fold of the same run would change (it would count every lookup
twice), so the record of a fold is in the same file as the counts and that file is written last: a fold that was
interrupted left no record and its counts unchanged, and can be run again; a fold with a record is refused. A state
from before the record has none: it takes the next fold and starts the record there, and the trials folded into it
earlier are not guarded.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypedDict

from . import rubric
from .checks import ns_key
from .shapes import Definition, ReadingRecord, Readings, Row
from .store import read_json, write_json


class FoldRecord(TypedDict):
    """One trial folded into the state: which trial, when, the run it was (the digest of its result file) and what
    the fold added."""

    trial: int
    closed_at: str
    result_sha256: str
    lookups: int
    taken: int


class AlreadyFolded(RuntimeError):
    """The state already holds this trial's fold."""

    def __init__(self, record: FoldRecord, folder: Path | None) -> None:
        super().__init__(
            f"trial {record['trial']} is already folded into {folder or 'the state'} "
            f"(closed {record['closed_at']}, {record['lookups']} lookups, {record['taken']} leaves taken)"
        )
        self.record = record


class YieldRecord(TypedDict):
    """One lookup for the creator counts: whose theorem it was, and whether it gave a usable leaf."""

    creator: str | None
    usable: bool


@dataclass
class State:
    pool: list[Row]
    looked: dict[str, str | None]
    taken: set[str]
    readings: Readings
    yields: dict[str, list[int]]
    definitions: dict[str, Definition]
    folder: Path | None = None
    extra: dict[str, Any] = field(default_factory=dict[str, Any])  # scan_floor, leaf_ids
    folded: list[FoldRecord] = field(default_factory=list[FoldRecord])  # in the order they were folded

    @classmethod
    def load(cls, folder: str | Path) -> State:
        f = Path(folder)
        hist = read_json(f / "history.json.gz", {})
        yields = read_json(f / "yields.json", {})
        return cls(
            pool=read_json(f / "pool.json.gz", []),
            looked=hist.get("looked", {}),
            taken=set(hist.get("taken", [])),
            readings=hist.get("readings", {}),
            yields=yields.get("counts", {}),
            definitions=read_json(f / "definitions.json.gz", {}),
            folder=f,
            extra={k: hist[k] for k in ("scan_floor", "leaf_ids") if k in hist},
            folded=yields.get("folded", []),
        )

    def save(self, folder: str | Path | None = None) -> None:
        target = folder or self.folder
        if target is None:
            raise ValueError("a state with no folder cannot be saved: give one")
        f = Path(target)
        write_json(f / "pool.json.gz", sorted(self.pool, key=lambda r: r["theorem_id"]), indent=None)
        write_json(
            f / "history.json.gz",
            {
                "looked": dict(sorted(self.looked.items())),
                "taken": sorted(self.taken),
                "readings": self.readings,
                **self.extra,
            },
            indent=None,
        )
        write_json(f / "definitions.json.gz", self.definitions, indent=None)
        # last, and the counts with the fold record in one file: see the module text
        write_json(
            f / "yields.json",
            {"counts": dict(sorted(self.yields.items())), **({"folded": self.folded} if self.folded else {})},
        )

    def fold_of(self, trial: int) -> FoldRecord | None:
        """The record of `trial`'s fold, or None when this state has none."""
        return next((r for r in self.folded if r["trial"] == trial), None)

    def proven_namespaces(self) -> frozenset[str]:
        """Namespaces with a confirmed easy/moderate reading: they may give more than `per_ns` candidates."""
        return frozenset(ns_key(n) for n, x in self.readings.items() if "signals" in x and rubric.confirmed(x))

    def eligible(
        self,
        per_ns: int,
        per_ns_proven: int,
        in_hand: Collection[str] | None = None,
        closed: Collection[str] = (),
    ) -> list[Row]:
        """The pool in pre-rank order, without what any selection looked up or took, without the leaves in hand and
        without what the catalog knows is closed (`closed`), and at most `per_ns` candidates a namespace
        (`per_ns_proven` in a proven one) counting earlier lookups."""
        excluded = set(self.looked) | set(in_hand or ()) | set(closed)
        proven = self.proven_namespaces()
        counts = Counter(ns_key(n) for n in self.looked.values() if n)
        out: list[Row] = []
        for r in sorted(self.pool, key=lambda r: (r["prerank"], r["theorem_id"])):
            tid, ns = r["theorem_id"], ns_key(r["theorem_name"])
            if tid in self.taken or tid in excluded:
                continue
            if counts[ns] >= (per_ns_proven if ns in proven else per_ns):
                continue
            counts[ns] += 1
            out.append(r)
        return out

    def add_rows(self, rows: list[Row], window: int | None = None) -> int:
        """New scan rows into the pool (an older row wins). Returns how many were new."""
        have = {r["theorem_id"] for r in self.pool}
        new = [{**r, **({"window": window} if window is not None else {})} for r in rows if r["theorem_id"] not in have]
        self.pool += new
        return len(new)

    def close(
        self,
        looked: Mapping[str, str | None],
        readings: Mapping[str, ReadingRecord],
        yield_records: list[YieldRecord],
        definitions: Mapping[str, Definition | None],
        taken: Iterable[str],
        *,
        trial: int,
        closed_at: str,
        result_sha256: str,
    ) -> FoldRecord:
        """Fold a finished run in: its lookups, readings, creator counts, definitions and chosen theorems, and the
        record of the fold. A trial with a record is refused (`AlreadyFolded`) before anything changes."""
        earlier = self.fold_of(trial)
        if earlier is not None:
            raise AlreadyFolded(earlier, self.folder)
        chosen = set(taken)
        record: FoldRecord = {
            "trial": trial,
            "closed_at": closed_at,
            "result_sha256": result_sha256,
            "lookups": len(looked),
            "taken": len(chosen),
        }
        self.looked.update(looked)
        for n, x in readings.items():
            self.readings[n] = x
        for rec in yield_records:
            k, n = self.yields.get(rec["creator"] or "?", [0, 0])
            self.yields[rec["creator"] or "?"] = [k + int(bool(rec["usable"])), n + 1]
        self.definitions.update({k: v for k, v in definitions.items() if v})
        self.taken |= chosen
        self.folded.append(record)
        return record
