# SPDX-License-Identifier: Apache-2.0
"""The candidate record: what a looked-up theorem's lookups say about it, and the flags (reasons not to take it).
A candidate with no flag is "readable"; RULES.md, "After the lookups", gives each flag's reason.
"""

from __future__ import annotations

import re
from collections import Counter

from prove2me_agent.common import pii

from . import lean, rubric, screens
from .facts import SUB_ACCEPTED, SubmissionsRule, detail_out, failed_note, out_value, subs_keep_out

ORPHAN_FLAG = re.compile(r"^its mission's main theorem (.+) is proved without it$")
MODULE_INCOMPLETE = "own statement is a Lean `module` file and its mirror is incomplete"
TITLE_PII = "personal data in the title (the gateway's filter would refuse it)"
NOT_LOOKED_UP = "not looked up (submissions or decompositions missing)"
SHORTLIST_PARTS = ("detail", "subs", "decomp")


def source(r: dict) -> str:
    """The source a theorem comes from (one paper or file): the first part of its namespace, else the namespace its
    preamble opens, else its name up to the first underscore."""
    ns = lean.namespace(r["theorem_name"])
    if ns:
        return ns.split(".")[0]
    for line in (r.get("preamble") or "").splitlines():
        if line.startswith("namespace "):
            return line.split()[1]
    return r["theorem_name"].split("_")[0]


def ns_key(name: str) -> str:
    return lean.namespace(name) or name


# ----------------------------------------------------------------------------- what the lookups say


def siblings(r: dict, ns_rec: dict | None) -> dict:
    ns = lean.namespace(r["theorem_name"])
    if not ns or not ns_rec or "rows" not in ns_rec:
        return {"checked": False}
    body = screens.body(r.get("formal_statement") or "")
    sibs = [
        s
        for s in ns_rec["rows"]
        if s["theorem_name"].startswith(ns + ".")
        and s["theorem_id"] != r["theorem_id"]
        and s.get("mathlib_rev") == r.get("mathlib_rev")
        and not s.get("deprecated_at")
    ]
    same = [s for s in sibs if body and screens.body(s.get("formal_statement") or "") == body]
    return {
        "checked": True,
        "by_status": dict(Counter(s["status"] for s in sibs)),
        "same_statement_proved": any(s["status"] == "Proved" for s in same),
    }


def submissions(r: dict, subs, rule: SubmissionsRule) -> dict:
    if not isinstance(subs, list):
        return {"checked": False}
    return {
        "checked": True,
        "total": len(subs),
        "accepted": [s for s in subs if s.get("status") in SUB_ACCEPTED],
        "keep_out": len(subs_keep_out(subs, rule)),
        "failed_note": failed_note(subs),
    }


def graph_parents(tid: str, graphs: dict) -> list[dict]:
    """Theorems whose accepted sketch imports `tid` (edges: child -> sketch node -> parent theorem)."""
    out = []
    for g in graphs.values():
        if not isinstance(g, dict) or "nodes" not in g:
            continue
        nodes = {(n.get("node_id") or n.get("theorem_id")): n for n in g["nodes"]}
        for e in g["edges"]:
            if e.get("source") != tid:
                continue
            sk = nodes.get(e.get("target")) or {}
            if sk.get("node_type") != "sketch":
                continue
            p = nodes.get(sk.get("parent_theorem_id")) or {}
            row = {
                "theorem_id": sk.get("parent_theorem_id"),
                "theorem_name": p.get("theorem_name"),
                "status": p.get("status"),
            }
            if row not in out:
                out.append(row)
    return out


def parent_gaps(r: dict, snap: dict) -> list[str]:
    """Why the parent check is not complete ([] when it is). A failed lookup is never read as "no parent"."""
    tid = r["theorem_id"]
    ms = snap["missions"].get(tid)
    gaps = []
    if not isinstance(ms, dict):
        gaps.append("missions not looked up")
    elif "missions" not in ms:
        gaps.append(f"missions lookup failed (HTTP {ms.get('error')})")
    else:
        for m in ms["missions"]:
            mm = snap["mission_main"].get(m["id"])
            if mm is None:
                gaps.append(f"mission {m['id']}: main theorem not looked up")
            elif "error" in mm:
                gaps.append(f"mission {m['id']}: main theorem lookup failed (HTTP {mm['error']})")
            elif not mm.get("theorem_id"):
                gaps.append(f"mission {m['id']}: main theorem not found")
            else:
                g = snap["graphs"].get(mm["theorem_id"])
                if not isinstance(g, dict):
                    gaps.append(f"mission {m['id']}: graph not looked up")
                elif "nodes" not in g:
                    gaps.append(f"mission {m['id']}: graph lookup failed (HTTP {g.get('error')})")
    pid = lean.split_parent_id(r["theorem_name"])
    if pid:
        p = snap["theorems"].get(pid)
        if not isinstance(p, dict):
            gaps.append("name-encoded parent not looked up")
        elif "error" in p:
            gaps.append(f"name-encoded parent lookup failed (HTTP {p.get('error')})")
    return gaps


def parent(r: dict, snap: dict) -> dict:
    tid = r["theorem_id"]
    pid = lean.split_parent_id(r["theorem_name"])
    ms = snap["missions"].get(tid)
    if ms is None and not pid:
        return {"checked": False, "parents": [], "missions": []}
    out = {"checked": not parent_gaps(r, snap), "parents": [], "missions": []}
    if pid:
        p = snap["theorems"].get(pid) or {}
        out["parents"].append({"theorem_id": pid, "theorem_name": p.get("theorem_name"), "status": p.get("status")})
    if isinstance(ms, dict) and "missions" in ms:
        for m in ms["missions"]:
            mm = snap["mission_main"].get(m["id"]) or {}
            out["missions"].append(
                {
                    "id": m["id"],
                    "main_theorem": mm.get("theorem_name"),
                    "main_theorem_id": mm.get("theorem_id"),
                    "main_status": mm.get("status"),
                    "leaf_is_main": mm.get("theorem_id") == tid,
                }
            )
        mains = {mm.get("theorem_id"): snap["graphs"].get(mm.get("theorem_id")) for mm in snap["mission_main"].values()}
        out["parents"] += graph_parents(tid, {k: v for k, v in mains.items() if k})
    return out


def module_problems(r: dict, closure: list[str], defs: dict) -> list[str]:
    """Why a theorem whose own statement is a Lean `module` file would have an incomplete mirror: no definition
    resolved although it imports some, or a definition that is not itself a module file."""
    pre = r.get("preamble") or ""
    if not lean.is_module_file(pre):
        return []
    out = []
    wanted = [m for m in lean.imports(pre) if m.startswith("Definitions.")]
    if wanted and not closure:
        out.append(f"no definition resolved of {len(wanted)} imported")
    out += [
        f"definition {d} is not a module file"
        for d in closure
        if d in defs and not lean.is_module_file((defs[d] or {}).get("definition") or "")
    ]
    return out


def shortlist_flags(tid: str, short: dict, rule: SubmissionsRule) -> list[str]:
    """The shortlist refresh's verdict on a chosen theorem ([] when not refreshed or clean)."""
    if tid not in short.get("detail", {}) and tid not in short.get("subs", {}):
        return []
    out = []
    for part in SHORTLIST_PARTS:
        v = short.get(part, {}).get(tid)
        why = detail_out(v) if part == "detail" else out_value(part, v, rule)
        if isinstance(v, dict) and "error" in v:
            out.append(f"shortlist: {part} lookup failed (HTTP {v['error']})")
        elif why:
            out.append(f"shortlist: {why}")
    return out


# ----------------------------------------------------------------------------- the candidate


def candidate(
    r: dict,
    snap: dict,
    defs: dict,
    readings: dict,
    rule: SubmissionsRule,
    *,
    rank: int | None = None,
    origin: str = "pool",
    broken: frozenset[str] = frozenset(),
    short: dict | None = None,
) -> dict:
    """The candidate record of a looked-up theorem row: flags, notes, closure, reading, parent check, orphan."""
    tid = r["theorem_id"]
    order, problems = lean.closure(r, defs)
    if any(pii.has_pii((defs[s] or {}).get("definition") or "") for s in order if s in defs):
        problems = [*problems, "personal-data filter (definitions)"]
    sib = siblings(r, snap["ns"].get(lean.namespace(r["theorem_name"])))
    sub = submissions(r, snap["subs"].get(tid), rule)
    dec = snap["decomp"].get(tid)
    is_leaf = lean.is_leaf(dec) if isinstance(dec, dict) and "error" not in dec else None
    det = snap["detail"].get(tid) or {}
    par = parent(r, snap)
    flags: list[str] = []
    notes: list[str] = []
    if "error" in det:
        flags.append(f"status not checked (detail lookup failed, HTTP {det['error']})")
    elif (det.get("status") or r.get("status")) != "Open":
        flags.append(f"status now {det.get('status') or r.get('status')}")
    if det.get("deprecated_at") or r.get("deprecated_at"):
        flags.append("deprecated")
    if sub.get("accepted"):
        flags.append("an accepted proof or sketch exists")
    if is_leaf is False:
        flags.append("not a leaf (an accepted reduction)")
    if sib.get("same_statement_proved"):
        flags.append("the same statement is proved under another name")
    for p in par["parents"]:
        if p.get("status") == "Proved":
            flags.append(f"parent {p.get('theorem_name') or p.get('theorem_id')} is proved")
    orphan_parents = [m for m in par["missions"] if m["main_status"] == "Proved" and not m["leaf_is_main"]]
    if any(a.get("decision") == "flag" for a in det.get("audits") or [] if isinstance(a, dict)):
        flags.append("a reviewer flagged the statement")
    if problems:
        flags.append("closure: " + "; ".join(problems)[:120])
    if not (sub["checked"] and is_leaf is not None):
        flags.append(NOT_LOOKED_UP)
    if tid in broken:
        flags.append("prove2me's own check rejects proofs of it")
    if sub["checked"] and sub["total"] > 0:
        if rule == "any":
            flags.append(f"{sub['total']} submission(s) on prove2me")
        elif sub["keep_out"]:
            flags.append(f"{sub['keep_out']} accepted or pending submission(s) on prove2me")
        elif sub["failed_note"]:
            notes.append(sub["failed_note"])
    mod = module_problems(r, order, defs)
    if mod:
        flags.append(f"{MODULE_INCOMPLETE}: {'; '.join(mod)}")
    for f in [
        *shortlist_flags(tid, short or {}, rule),
        *([TITLE_PII] if pii.has_pii(str(r.get("theorem_title") or "")) else []),
    ]:
        if f not in flags:
            flags.append(f)
    return {
        "rank": rank,
        "theorem_id": tid,
        "theorem_name": r["theorem_name"],
        "row": r,
        "origin": origin,
        "source": source(r),
        "created_by": r.get("created_by_username"),
        "flags": flags,
        "notes": notes,
        "closure": order,
        "reading": rubric.reading(r["theorem_name"], readings),
        "reuse_likely": (sib.get("by_status") or {}).get("Proved", 0) >= rubric.REUSE_SIBLINGS,
        "parent_checked": par["checked"],
        "orphan": bool(orphan_parents),
        "orphan_parents": [
            {"main_theorem": m["main_theorem"], "main_theorem_id": m["main_theorem_id"], "mission_id": m["id"]}
            for m in orphan_parents
        ],
        "module_file": lean.is_module_file(r.get("preamble") or ""),
    }


def readable(x: dict) -> bool:
    return not x["flags"]


def eligible(x: dict) -> bool:
    """A default-lane leaf: no flag, parent check complete, a check-read easy/moderate reading with no false-statement
    risk, and no likely proof by reuse."""
    rd = x["reading"]
    return (
        not x["flags"]
        and x["parent_checked"]
        and rd is not None
        and not rd["false_risk"]
        and bool(rd["checked_by"])
        and rd["class"] in rubric.DEFAULT_CLASSES
        and not x["reuse_likely"]
    )


def usable(x: dict) -> bool:
    return eligible(x) and not x["reading"]["trivial"]
