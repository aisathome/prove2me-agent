# SPDX-License-Identifier: Apache-2.0
"""The shapes of the records a selection passes around and writes to its files.

A record whose keys the code fixes is a `TypedDict` (a reading, a candidate, a lookup cache entry): it is plain JSON,
read and written as it is. What prove2me answers is typed only as far as the code relies on it: a theorem row, a
definition record and a looked-up part are JSON objects whose keys vary by endpoint, so they stay `dict[str, Any]`
under a name that says what they are.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict, TypeGuard

# ----------------------------------------------------------------------------- what prove2me answers

Row = dict[str, Any]  # a theorem row: as listed, as trimmed for the pool or a snapshot, or slimmed for a run folder
Definition = dict[str, Any]  # a definition record ({"definition": text, ...})
Defs = dict[str, Definition | None]  # slug -> definition record; None: the name was asked and does not exist
Looked = dict[str, Any] | list[Any] | str | None  # a looked-up part: its value, {"error": status}, or not fetched
Snapshot = dict[str, dict[str, Any]]  # what a run saw: part -> key -> the looked-up part (`lookups`)

# ----------------------------------------------------------------------------- readings

ReadingClass = Literal["easy", "moderate", "moderate-hard", "hard", "research-level"]


class FirstReading(TypedDict):
    """What a check keeps of the first reading when it changes the signals."""

    signals: list[str]
    note: NotRequired[str]
    reader: NotRequired[str]


Effort = Literal["short", "medium", "long"]  # how big a Lean disproof with Mathlib as it is would be
EFFORT_ORDER: tuple[Effort, ...] = ("short", "medium", "long")


class FalseRiskCheck(TypedDict):
    """A check of a `false_risk` reading, as the catalog's readings store keeps it beside the reading
    (`false_risk_check`): whether the statement as written is false, with a counterexample, and whether the falsity is
    a formalisation slip (a missing hypothesis, say) rather than false mathematics, and how big the disproof would be
    (`effort`). The disproof lane reads `false`, `uncertain`, `counterexample` and `effort`; the rest is carried into
    the records. Only these fields are kept, and a text that fails the personal-data screen is dropped
    (`catalog.false_check`): a check goes into a selection, which goes to every runner."""

    false: bool
    uncertain: bool
    counterexample: str  # "" when the store's text failed the personal-data screen
    reader: NotRequired[str]
    at: NotRequired[str]
    slip: NotRequired[bool]
    note: NotRequired[str]
    effort: NotRequired[Effort]
    effort_note: NotRequired[str]


class ReadingRecord(TypedDict):
    """A reading as a reader gives it and as readings.json and the state keep it. A record in a state made from older
    files may lack `signals`; the code that reads the state checks for it."""

    signals: list[str]
    note: NotRequired[str]
    trivial: NotRequired[bool]
    uncertain: NotRequired[bool]
    false_risk: NotRequired[bool]
    recursive_def: NotRequired[bool]
    recursive_note: NotRequired[str]
    reader: NotRequired[str]
    checked_by: NotRequired[str]
    first_reading: NotRequired[FirstReading]


Readings = dict[str, ReadingRecord]  # theorem name -> reading

# `class` is a keyword, so this one is written as a call
Reading = TypedDict(
    "Reading",
    {
        "class": ReadingClass,
        "signals": list[str],
        "note": str,
        "trivial": bool,
        "uncertain": bool,
        "false_risk": bool,
        "reader": str | None,
        "checked_by": str | None,
        "first_reading": NotRequired[FirstReading],
        "false_risk_check": NotRequired[FalseRiskCheck],
    },
)
"""A reading as the selection uses it (`rubric.reading`): the class its signals give, every flag present."""

# ----------------------------------------------------------------------------- candidates

Origin = Literal["pool", "window"]


class OrphanParent(TypedDict):
    main_theorem: str | None
    main_theorem_id: str | None
    mission_id: Any


class ParentCheck(TypedDict):
    checked: bool
    parents: list[dict[str, Any]]
    missions: list[dict[str, Any]]


class Readable(TypedDict):
    """What a reader is shown of a candidate (`readers.batch_text`); every `Candidate` is one."""

    row: Row
    closure: list[str]
    reading: Reading | None


class Candidate(TypedDict):
    """What a looked-up theorem's lookups say about it (`checks.candidate`)."""

    rank: int | None
    theorem_id: str
    theorem_name: str
    row: Row
    origin: Origin
    source: str
    created_by: str | None
    flags: list[str]
    notes: list[str]
    closure: list[str]
    reading: Reading | None
    reuse_likely: bool
    parent_checked: bool
    orphan: bool
    orphan_parents: list[OrphanParent]
    module_file: bool


# ----------------------------------------------------------------------------- the lookup cache


class Entry(TypedDict):
    """One cached part: its value, when it was fetched (UTC) and, for a status, which listing showed it."""

    v: Any
    at: str
    src: NotRequired[str]


class CacheData(TypedDict):
    version: int
    theorems: dict[str, dict[str, Entry]]  # theorem id -> part (subs, decomp, status) -> entry
    ns: dict[str, Entry]
    defs: dict[str, Entry]


KeyKind = Literal["ns", "defs"]


# ----------------------------------------------------------------------------- narrowing a JSON value


def is_obj(v: object) -> TypeGuard[dict[str, Any]]:
    """Is `v` a JSON object? (`isinstance(v, dict)`, with the type a JSON object has.)"""
    return isinstance(v, dict)


def is_list(v: object) -> TypeGuard[list[Any]]:
    """Is `v` a JSON array? (`isinstance(v, list)`, with the type a JSON array has.)"""
    return isinstance(v, list)


def or_empty(v: dict[str, Any] | None) -> dict[str, Any]:
    """`v or {}` for a JSON object that may be missing or null."""
    return v or {}


def or_list(v: list[Any] | None) -> list[Any]:
    """`v or []` for a JSON array that may be missing or null."""
    return v or []


def effort_rank(check: FalseRiskCheck | None) -> int:
    """A check's place by its `effort`: short, medium, long, then a missing or unknown one. Effort only ranks."""
    e = check.get("effort") if check else None
    return EFFORT_ORDER.index(e) if e in EFFORT_ORDER else len(EFFORT_ORDER)
