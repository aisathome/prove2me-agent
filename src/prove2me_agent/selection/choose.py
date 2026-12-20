# SPDX-License-Identifier: Apache-2.0
"""Choosing a trial's leaves from the candidate records: one trial size, filled easy first, then moderate, then
moderate-hard.

The candidates are the leaves in hand, then the lookups in lookup order. The fill order puts every usable easy leaf
first, then every usable moderate one, then the moderate-hard ones; within a class non-orphans come before orphans.
The trial takes the leaves in that order, up to its size, and the reserves are the next ones. A source gives at most
`per_source` easy and moderate leaves, and a moderate-hard leaf only when it gives no other: the limit keeps a trial
from measuring one paper. A moderate-hard leaf is so chosen only for a place the easy and moderate leaves leave open.

Moderate-hard leaves: readings whose only hard signal is `long_chain` (no analysis, no structure), with no flag, no
false-statement risk, not trivial, no likely proof by reuse, and a complete parent check. Their order within the
class: check-read, not uncertain, a small closure, few definitions, lookup order.
"""

from __future__ import annotations

from collections import Counter
from typing import TypedDict

from . import rubric
from .checks import usable
from .shapes import Candidate, Reading, ReadingClass

FILL_ORDER: tuple[ReadingClass, ...] = (*rubric.DEFAULT_CLASSES, "moderate-hard")  # the classes a trial takes


class Fill(TypedDict):
    """A trial's leaves by class, its reserves in fill order, and how many leaves the trial is short."""

    default: list[Candidate]  # the easy leaves, then the moderate ones
    moderate_hard: list[Candidate]
    reserves: list[Candidate]
    shortfall: int


def mh_candidates(items: list[Candidate]) -> list[Candidate]:
    out: list[tuple[Candidate, Reading]] = []
    for x in items:
        rd = x["reading"]
        if not rd or rd["class"] != "moderate-hard" or rd["false_risk"] or rd["trivial"] or x["flags"]:
            continue
        if set(rd["signals"]) & set(rubric.HARD_SIGNALS) != {"long_chain"} or x["reuse_likely"]:
            continue
        out.append((x, rd))
    out.sort(
        key=lambda xr: (
            not xr[1]["checked_by"],
            xr[1]["uncertain"],
            len(xr[0]["closure"]),
            "few_defs" not in xr[1]["signals"],
            xr[0]["rank"] or 0,
        ),
    )
    return [x for x, _ in out]


def fill_order(cands: list[Candidate]) -> list[Candidate]:
    """Every candidate a trial may take, in the order it takes them: class by class (`FILL_ORDER`), non-orphans
    before orphans within a class, and within those the candidates' own order (moderate-hard: `mh_candidates`)."""
    by_class: dict[ReadingClass, list[Candidate]] = {
        c: [x for x in cands if usable(x) and (rd := x["reading"]) and rd["class"] == c] for c in rubric.DEFAULT_CLASSES
    }
    by_class["moderate-hard"] = [x for x in mh_candidates(cands) if x["parent_checked"]]
    out: list[Candidate] = []
    for c in FILL_ORDER:
        out += [x for x in by_class[c] if not x["orphan"]] + [x for x in by_class[c] if x["orphan"]]
    return out


def fill(cands: list[Candidate], size: int, reserves: int, per_source: int) -> Fill:
    """The trial's leaves and reserves: `size` leaves in fill order, then `reserves` more. A source gives at most
    `per_source` easy and moderate leaves to both together, and a moderate-hard leaf only when it gives no other.
    `cands` are in candidate order: the leaves in hand, then the lookups; a theorem that is in both is one leaf."""
    chosen: list[Candidate] = []
    res: list[Candidate] = []
    given: Counter[str] = Counter()
    seen: set[str] = set()
    for x in fill_order(cands):
        if x["theorem_id"] in seen or given[x["source"]] >= (1 if is_mh(x) else per_source):
            continue
        if len(chosen) < size:
            chosen.append(x)
        elif len(res) < reserves:
            res.append(x)
        else:
            break
        given[x["source"]] += 1
        seen.add(x["theorem_id"])
    return {
        "default": [x for x in chosen if not is_mh(x)],
        "moderate_hard": [x for x in chosen if is_mh(x)],
        "reserves": res,
        "shortfall": max(0, size - len(chosen)),
    }


def over_limit(leaves: list[Candidate], per_source: int) -> list[str]:
    """The sources that give `leaves` more than the limit allows ([] for a choice `fill` makes at `per_source`)."""
    n = Counter(x["source"] for x in leaves)
    mh = {x["source"] for x in leaves if is_mh(x)}
    return sorted(s for s, k in n.items() if k > (1 if s in mh else per_source))


def is_mh(x: Candidate) -> bool:
    rd = x["reading"]
    return rd is not None and rd["class"] == "moderate-hard"


def yield_usable(x: Candidate, broken: frozenset[str] = frozenset()) -> bool:
    """The creator-yield metric of one lookup: a check-read, non-trivial easy/moderate reading with no false-statement
    risk, not an orphan, not already proved, not a theorem prove2me cannot check."""
    rd = x["reading"]
    return bool(
        rd
        and rd["class"] in rubric.DEFAULT_CLASSES
        and rd["checked_by"]
        and not rd["trivial"]
        and not rd["false_risk"]
        and x["theorem_id"] not in broken
        and not x["orphan"]
        and not any(f.startswith("status now Proved") for f in x["flags"])
    )
