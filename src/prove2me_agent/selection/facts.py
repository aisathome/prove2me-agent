# SPDX-License-Identifier: Apache-2.0
"""Facts from prove2me that put a theorem out for good ("out facts"), shared by the lookup cache, the lookups and
the candidate checks. RULES.md, "After the lookups", gives each rule's reason.
"""

from __future__ import annotations

from typing import Any, Literal, assert_never

from . import lean
from .shapes import Looked, is_list, is_obj

SubmissionsRule = Literal["any", "accepted_or_pending"]
SUBMISSIONS_RULES = ("any", "accepted_or_pending")
SUB_KEYS = ("username", "status", "created_at", "accepted_at", "updated_at")
SUB_ACCEPTED = ("ACCEPTED", "SKETCH_ACCEPTED")
SUB_FAILED = ("FAILED", "CE", "WA", "SORRY", "ERROR")
SUBS_PAGE = 50  # the submissions lookup asks for one page of this many


def subs_keep_out(subs: Looked, rule: SubmissionsRule) -> list[Any]:
    """The submissions that keep a theorem out: all of them under "any"; under "accepted_or_pending" all but the
    failed ones (an unknown status keeps it out), and all of them when the page is full (an older submission past it
    may be accepted or pending). Not a list (not fetched, an error): none."""
    if rule not in SUBMISSIONS_RULES:
        raise ValueError(f"submissions rule {rule!r}: one of {', '.join(SUBMISSIONS_RULES)}")
    if not is_list(subs):
        return []
    match rule:
        case "any":
            return list(subs)
        case "accepted_or_pending":
            if len(subs) >= SUBS_PAGE:
                return list(subs)
            return [s for s in subs if not (is_obj(s) and s.get("status") in SUB_FAILED)]
        case _:
            assert_never(rule)


def failed_note(subs: Looked) -> str | None:
    """ "failed CE attempt" or "2 failed attempts (CE, WA)" when every submission failed; else None."""
    if not is_list(subs) or not subs or subs_keep_out(subs, "accepted_or_pending"):
        return None
    st = sorted({s.get("status") for s in subs})
    return f"failed {st[0]} attempt" if len(subs) == 1 else f"{len(subs)} failed attempts ({', '.join(st)})"


def out_value(part: str, v: Looked, rule: SubmissionsRule) -> str | None:
    """Why a looked-up part keeps a theorem out for good, or None for a clean value (which can go stale)."""
    if part == "status" and v and v != "Open":
        return f"status {v}"
    if part == "subs" and subs_keep_out(v, rule):
        return "submitted"
    if part == "decomp" and is_obj(v) and "error" not in v and not lean.is_leaf(v):
        return "not a leaf"
    return None


def sticky(part: str, v: Looked, rule: SubmissionsRule) -> bool:
    """Is `v` an out fact that never expires? Every out fact but one: under "accepted_or_pending", a submissions list
    kept out only by pending submissions, which may still fail; it ages like a clean fact and is asked again."""
    if not out_value(part, v, rule):
        return False
    if part != "subs":
        return True
    match rule:
        case "any":
            return True
        case "accepted_or_pending":
            return any(not is_obj(s) or s.get("status") != "PENDING" for s in subs_keep_out(v, rule))
        case _:
            assert_never(rule)


def detail_out(v: Looked) -> str | None:
    """Why a theorem's detail record (GET /theorems/<id>) puts it out, or None."""
    if not is_obj(v) or "error" in v:
        return None
    if v.get("status") != "Open":
        return f"status {v.get('status')}"
    if v.get("deprecated_at"):
        return "deprecated"
    if (v.get("visibility") or "public") != "public":
        return f"visibility {v.get('visibility')}"
    audits: list[Any] = v.get("audits") or []
    if any(is_obj(a) and a.get("decision") == "flag" for a in audits):
        return "a reviewer flagged the statement"
    return None
