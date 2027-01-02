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

Hard leaves, only when the caller asks for them (`hard`: the automatic selection's `hard_fallback`): the class after
moderate-hard, under the same rules (one a source, only from a source that gives no other leaf, the same test and
order), for check-read readings of the catalog summary's grade "hard" (two hard signals and an easy marker).

The disproof lane (`selection.disproof_lane`) is a choice of its own, never mixed with the fill above, which leaves
out every reading with false-statement risk: `disproof_fill` takes only candidates whose reading has that risk and
carries a check that judged the statement false with a counterexample (`disproof_usable`), by the check's effort
(short first), then not uncertain first, then in candidate order, at most `per_source` of a source whatever the
class. Its easy and moderate leaves run in the default lane, its moderate-hard and hard ones in the hard lane
(`runs_hard`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import TypedDict

from . import rubric
from .checks import usable
from .shapes import Candidate, Reading, ReadingClass, effort_rank

FILL_ORDER: tuple[ReadingClass, ...] = (*rubric.DEFAULT_CLASSES, "moderate-hard")  # the classes a trial takes


class Fill(TypedDict):
    """A trial's leaves by class, its reserves in fill order, and how many leaves the trial is short."""

    default: list[Candidate]  # the easy leaves, then the moderate ones
    moderate_hard: list[Candidate]
    reserves: list[Candidate]
    shortfall: int


def _graded_hard(rd: Reading) -> bool:
    from .trialtools.catalog_read import grade  # the summary's split of the rubric's hard class

    return bool(rd["checked_by"]) and grade(rd["signals"]) == "hard"


def _long_chain_only(rd: Reading) -> bool:
    return set(rd["signals"]) & set(rubric.HARD_SIGNALS) == {"long_chain"}


# the hard-lane classes the fill takes, each with its own test (a class not here has no lane in the fill)
_OF_CLASS: dict[ReadingClass, Callable[[Reading], bool]] = {"moderate-hard": _long_chain_only, "hard": _graded_hard}


def mh_candidates(items: list[Candidate], cls: ReadingClass = "moderate-hard") -> list[Candidate]:
    """The usable leaves of a hard-lane class, in their order: moderate-hard (`long_chain` the only hard signal), or
    with `cls` "hard" the check-read grade-"hard" ones."""
    out: list[tuple[Candidate, Reading]] = []
    for x in items:
        rd = x["reading"]
        if not rd or rd["class"] != cls or rd["false_risk"] or rd["trivial"] or x["flags"] or x["reuse_likely"]:
            continue
        if not _OF_CLASS[cls](rd):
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


def fill_order(cands: list[Candidate], *, hard: bool = False) -> list[Candidate]:
    """Every candidate a trial may take, in the order it takes them: class by class (`FILL_ORDER`, then hard with
    `hard`), non-orphans before orphans within a class, and within those the candidates' own order (moderate-hard and
    hard: `mh_candidates`)."""
    by_class: dict[ReadingClass, list[Candidate]] = {
        c: [x for x in cands if usable(x) and (rd := x["reading"]) and rd["class"] == c] for c in rubric.DEFAULT_CLASSES
    }
    classes: tuple[ReadingClass, ...] = (*FILL_ORDER, "hard") if hard else FILL_ORDER
    for c in classes[len(rubric.DEFAULT_CLASSES) :]:
        by_class[c] = [x for x in mh_candidates(cands, c) if x["parent_checked"]]
    out: list[Candidate] = []
    for c in classes:
        out += [x for x in by_class[c] if not x["orphan"]] + [x for x in by_class[c] if x["orphan"]]
    return out


def fill(cands: list[Candidate], size: int, reserves: int, per_source: int, *, hard: bool = False) -> Fill:
    """The trial's leaves and reserves: `size` leaves in fill order, then `reserves` more. A source gives at most
    `per_source` easy and moderate leaves to both together, and a moderate-hard (or, with `hard`, hard) leaf only when
    it gives no other. `cands` are in candidate order: the leaves in hand, then the lookups; a theorem that is in both
    is one leaf. `moderate_hard` holds the hard leaves too (the hard lane runs both)."""
    chosen: list[Candidate] = []
    res: list[Candidate] = []
    given: Counter[str] = Counter()
    seen: set[str] = set()
    for x in fill_order(cands, hard=hard):
        if x["theorem_id"] in seen or given[x["source"]] >= (1 if runs_hard(x) else per_source):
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
        "default": [x for x in chosen if not runs_hard(x)],
        "moderate_hard": [x for x in chosen if runs_hard(x)],
        "reserves": res,
        "shortfall": max(0, size - len(chosen)),
    }


def disproof_usable(x: Candidate) -> bool:
    """A disproof-lane leaf: no flag, a complete parent check, a reading with false-statement risk and a class a plan
    has a lane for (`rubric.DISPROOF_CLASSES`), and the catalog's check beside it that judged the statement false with
    a counterexample. The class, the check reading, triviality and a likely proof by reuse do not decide: they are
    about proving the statement, and this lane is for disproving it."""
    rd = x["reading"]
    if rd is None or x["flags"] or not x["parent_checked"] or not rd["false_risk"]:
        return False
    check = rd.get("false_risk_check")
    return (
        rd["class"] in rubric.DISPROOF_CLASSES
        and check is not None
        and check["false"]
        and bool(check["counterexample"].strip())
    )


def disproof_fill(cands: list[Candidate], size: int, reserves: int, per_source: int) -> Fill:
    """The disproof lane's leaves and reserves (`disproof_usable` candidates only): by the check's effort (short,
    medium, long, none), then a check that is not uncertain before an uncertain one, then in candidate order; `size`
    leaves, then `reserves` more, at most `per_source` of a source, a theorem once. The easy and moderate leaves are
    `default`, the moderate-hard and hard ones `moderate_hard` (the hard lane's plan)."""
    xs = [x for x in cands if disproof_usable(x)]
    xs.sort(key=_check_rank)  # stable: candidate order within each
    chosen: list[Candidate] = []
    res: list[Candidate] = []
    given: Counter[str] = Counter()
    seen: set[str] = set()
    for x in xs:
        if x["theorem_id"] in seen or given[x["source"]] >= per_source:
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
        "default": [x for x in chosen if not runs_hard(x)],
        "moderate_hard": [x for x in chosen if runs_hard(x)],
        "reserves": res,
        "shortfall": max(0, size - len(chosen)),
    }


def _check_rank(x: Candidate) -> tuple[int, bool]:
    rd = x["reading"]
    check = rd.get("false_risk_check") if rd else None
    return effort_rank(check), bool(check and check["uncertain"])


def over_limit(leaves: list[Candidate], per_source: int, *, disproof: bool = False) -> list[str]:
    """The sources that give `leaves` more than the limit allows ([] for a choice `fill` makes at `per_source`, or,
    with `disproof`, one `disproof_fill` makes: there every class counts against `per_source`)."""
    n = Counter(x["source"] for x in leaves)
    mh = set[str]() if disproof else {x["source"] for x in leaves if is_mh(x)}
    return sorted(s for s, k in n.items() if k > (1 if s in mh else per_source))


def is_mh(x: Candidate) -> bool:
    rd = x["reading"]
    return rd is not None and rd["class"] == "moderate-hard"


def runs_hard(x: Candidate) -> bool:
    """A leaf the hard lane runs: a moderate-hard or hard reading (`fill` takes no hard one)."""
    rd = x["reading"]
    return rd is not None and rd["class"] in rubric.HARD_LANE_CLASSES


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
