# SPDX-License-Identifier: Apache-2.0
"""The reading rubric: the signals a reader records for a theorem and the class they give. The full rubric text the
readers get is `data/rubric.md`; this module is its rule in code.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from importlib import resources
from typing import get_args

from .shapes import Reading, ReadingClass, ReadingRecord, Readings

HARD_SIGNALS = ("analysis", "structure", "long_chain")  # any one moves a theorem out of the default lane
EASY_MARKERS = ("standard", "finite", "few_defs", "short_chain")  # tell easy from moderate only
RESEARCH = "research"  # a paper's main theorem or a named deep result: no lane
SIGNALS = HARD_SIGNALS + EASY_MARKERS + (RESEARCH,)
CLASSES: tuple[ReadingClass, ...] = get_args(ReadingClass)
DEFAULT_CLASSES: tuple[ReadingClass, ...] = ("easy", "moderate")
HARD_LANE_CLASSES: tuple[ReadingClass, ...] = ("moderate-hard", "hard")  # the classes the hard lane's plan runs
# the classes a disproof-lane leaf may have: those a plan has a lane for (research-level has none)
DISPROOF_CLASSES: tuple[ReadingClass, ...] = (*DEFAULT_CLASSES, *HARD_LANE_CLASSES)
REUSE_SIBLINGS = 70  # this many Proved siblings in the namespace: a proof by reuse is likely


def classify(signals: Iterable[str]) -> ReadingClass:
    """research -> research-level; else k hard signals: k >= 2 hard, k = 1 moderate-hard; k = 0 easy when the method
    is standard and the chain short, else moderate."""
    s = set(signals)
    unknown = s - set(SIGNALS)
    if unknown:
        raise ValueError(f"unknown signals {sorted(unknown)}; the rubric's are {SIGNALS}")
    if RESEARCH in s:
        return "research-level"
    k = len(s & set(HARD_SIGNALS))
    if k >= 2:
        return "hard"
    if k == 1:
        return "moderate-hard"
    return "easy" if {"standard", "short_chain"} <= s else "moderate"


def text(name: str) -> str:
    """A data file of the package (rubric.md, first-brief.md, check-brief.md)."""
    return resources.files("prove2me_agent.selection").joinpath("data").joinpath(name).read_text(encoding="utf-8")


# a line that is one whole HTML comment: the files' licence headers (`<!-- SPDX-License-Identifier: ... -->`)
COMMENT_LINE = re.compile(r"^<!--.*-->[ \t]*\n?", re.MULTILINE)


def prompt_text(name: str) -> str:
    """A data file as a model reads it: `text(name)` without its comment lines. The licence header is for the
    repository's tooling, not for a reader, so every backend builds its prompt from this and none sends it."""
    return COMMENT_LINE.sub("", text(name))


def rubric_id() -> str:
    """`rubric.md@<12 hex>`: the rubric text a reading was made against."""
    return "rubric.md@" + hashlib.sha256(text("rubric.md").encode()).hexdigest()[:12]


def reading(name: str, readings: Readings) -> Reading | None:
    """A theorem's reading as the selection uses it (class from the signals), or None when it was not read."""
    x = readings.get(name)
    if not x or "signals" not in x:
        return None
    out: Reading = {
        "class": classify(x["signals"]),
        "signals": sorted(x["signals"]),
        "note": x.get("note", ""),
        "trivial": bool(x.get("trivial")),
        "uncertain": bool(x.get("uncertain")),
        "false_risk": bool(x.get("false_risk")),
        "reader": x.get("reader"),
        "checked_by": x.get("checked_by"),
    }
    first = x.get("first_reading")
    if first:
        out["first_reading"] = first
    return out


def confirmed(x: ReadingRecord) -> bool:
    """A check-read, non-trivial easy/moderate reading (the kind a namespace is "proven" by)."""
    return bool(x.get("checked_by")) and classify(x["signals"]) in DEFAULT_CLASSES and not x.get("trivial")
