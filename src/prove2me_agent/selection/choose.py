# SPDX-License-Identifier: Apache-2.0
"""Choosing the leaves from the candidate records: the default lane and the moderate-hard leaves.

Default lane: candidates in order (the leaves in hand first, then the lookups in lookup order; orphans after every
non-orphan), the first usable leaf of each source, up to the lane size; then reserves the same way from sources not
in the lane. One leaf per source keeps a lane from measuring one paper.

Moderate-hard leaves: readings whose only hard signal is `long_chain` (no analysis, no structure), with no flag, no
false-statement risk, not trivial, no likely proof by reuse, and a complete parent check. Preferred: check-read, not
uncertain, a small closure, few definitions, lookup order; then non-orphans before orphans and sources not in the
default lane first; one per source.
"""

from __future__ import annotations

from . import rubric
from .checks import usable


def ordered(in_hand: list[dict], looked: list[dict]) -> list[dict]:
    out = in_hand + looked
    return [x for x in out if not x["orphan"]] + [x for x in out if x["orphan"]]


def assign(cands: list[dict], lane: int, reserves: int) -> dict:
    ok = [x for x in cands if usable(x)]
    chosen, res, srcs = [], [], set()
    for x in ok:
        if len(chosen) >= lane:
            break
        if x["source"] not in srcs:
            chosen.append(x)
            srcs.add(x["source"])
    for x in ok:
        if len(res) >= reserves:
            break
        if x["source"] not in srcs and x not in chosen:
            res.append(x)
            srcs.add(x["source"])
    return {"default": chosen, "reserves": res, "shortfall": max(0, lane - len(chosen))}


def mh_candidates(items: list[dict]) -> list[dict]:
    out = []
    for x in items:
        rd = x["reading"]
        if not rd or rd["class"] != "moderate-hard" or rd["false_risk"] or rd["trivial"] or x["flags"]:
            continue
        if set(rd["signals"]) & set(rubric.HARD_SIGNALS) != {"long_chain"} or x["reuse_likely"]:
            continue
        out.append(x)
    return sorted(
        out,
        key=lambda x: (
            not x["reading"]["checked_by"],
            x["reading"]["uncertain"],
            len(x["closure"]),
            "few_defs" not in x["reading"]["signals"],
            x["rank"] or 0,
        ),
    )


def mh_picks(items: list[dict], k: int, lane_sources: set[str]) -> list[dict]:
    xs = sorted(
        (x for x in mh_candidates(items) if x["parent_checked"]),
        key=lambda x: (x["orphan"], x["source"] in lane_sources),
    )
    out, srcs = [], set()
    for x in xs:
        if len(out) == k:
            break
        if x["source"] not in srcs:
            out.append(x)
            srcs.add(x["source"])
    return out


def yield_usable(x: dict, broken: frozenset[str] = frozenset()) -> bool:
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
