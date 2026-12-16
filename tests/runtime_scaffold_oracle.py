# SPDX-License-Identifier: Apache-2.0
"""The recorded tasks decided again under a later scaffold: the oracle that holds v23's decisions where they are, and
shows where v24's differ from them.

The holes' part of the test corpus (`runtime_after_corpus`) holds what followed each recorded task of the research
runtime's v21/v22 runs. Replayed with the package's holes under scaffold v23 (`as_scaffold`), each case gives the
ledger objects the task's end writes, the tasks its decision creates (each one's order and spec) and what it cancels.
`tests/expected/runtime-after-v23.json` holds a digest of each case's result, made when v23 was the newest scaffold
(before any v24 rule was written): a change that moves one of v23's decisions changes its digest. v24's results are
compared with v23's case by case; a difference must come with a rule line of a v24 rule (`tests/regression`).

`python tests/runtime_scaffold_oracle.py` prints the v23 digests (the expected file's content); it is only ever made
again for a change that means to move v23's decisions, and the commit says why.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

import recordings
import runtime_after_corpus as RAC

Json = dict[str, Any]
V23 = "runtime-after-v23.json"  # in tests/expected/


def decided(doc: Json, tmp: Path, scaffold: str) -> dict[str, Json]:
    """Each case's result under `scaffold` (steady: wall-clock stamps left out), or {"error"} when it raised."""
    out: dict[str, Json] = {}
    for k, case in enumerate(cast(list[Json], doc["cases"])):
        name = str(case.get("case") or case.get("task"))
        try:
            out[name] = cast(Json, RAC.steady(RAC.replay(case, tmp / f"{scaffold}-c{k}", as_scaffold=scaffold)))
        except Exception as e:  # noqa: BLE001 - one case's error is its result
            out[name] = {"error": f"{type(e).__name__}: {e}"}
    return out


def digest(result: Json) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def digests(results: dict[str, Json]) -> dict[str, str]:
    return {k: digest(v) for k, v in sorted(results.items())}


# what v24 adds to a record v23 writes too (holes/resume.py): a manifest's statement hash and resume record, a failed
# try's Lean errors for the next trial
V24_FIELDS: dict[str, frozenset[str]] = {
    "manifest": frozenset({"statement_sha256", "resume"}),
    "attempt": frozenset({"errors", "continuation"}),  # the try's Lean errors; its box and continuation (steps)
    "": frozenset(),  # any other record: as v23 writes it
}


def _kind(key: str) -> str:
    parts = key.split("/")
    if parts[0] == "leaves" and parts[-1].startswith("gen"):
        return "manifest"
    return "attempt" if "attempts" in parts else ""


def without_v24(result: Json) -> Json:
    """`result` without what v24 adds to v23's records (`V24_FIELDS`): equal to v23's result where v24's rules did
    not change a decision."""
    if "error" in result:
        return result
    writes: list[Json] = []
    for w in cast(list[Json], result["writes"]):
        drop = V24_FIELDS[_kind(str(w["key"]))]
        rec = w["rec"]
        if isinstance(rec, dict) and drop:
            rec = {k: v for k, v in cast(Json, rec).items() if k not in drop}
        writes.append({**w, "rec": rec})
    return {**result, "writes": writes}


# the rule lines v24's rules change (the extension's, the second try's arms, the leaf's stop line)
V24_RULES = frozenset({"extension", "ab_arm", "ab_result", "leaf_stop"})
# v24's stop-loss reasons (`decide.stop_loss`)
V24_STOPS = frozenset({"first_step_failed", "unseeded_retry", "unseeded_outline"})
# what v24's budget rules change in a task's spec (the sibling reserve, the extension, the outline caps)
BUDGET_FIELDS = frozenset({"caps", "leaf_caps", "reserve_min"})


def _rule_of(key: str) -> str | None:
    parts = key.split("/")
    if len(parts) < 2 or parts[-2] != "rules":
        return None
    return next((r for r in sorted(V24_RULES, key=len, reverse=True) if f"-{r}" in parts[-1]), "other")


def _v24_stop(result: Json) -> bool:
    return any(
        cast(Json, w["rec"]).get("rule") == "leaf_stop"
        and cast(Json, cast(Json, w["rec"]).get("outcome") or {}).get("why") in V24_STOPS
        for w in cast(list[Json], result["writes"])
        if isinstance(w["rec"], dict)
    )


def _arm_b(result: Json) -> bool:
    return any(
        isinstance(w["rec"], dict)
        and cast(Json, w["rec"]).get("rule") == "ab_arm"
        and cast(Json, cast(Json, w["rec"]).get("outcome") or {}).get("arm") == "B"
        for w in cast(list[Json], result["writes"])
    )


def differences(case: Json, v23: Json, v24: Json) -> list[str]:
    """What in v24's result of `case` no v24 rule explains (empty: every difference from v23's is one of v24's):
    - a record other than v24's own fields (`V24_FIELDS`) or the lines of the rules v24 changes (`V24_RULES`);
    - a task both create with another order than its trial's band (`depth_first`) or other spec fields than the
      budget's (`BUDGET_FIELDS`: the sibling reserve, the extension, the outline caps);
    - a task only one of them creates that is no model task of the leaf, or a new outline v23 makes that v24 does
      not without a v24 stop line or arm B instead (`stop_loss`); a step task is funded or not by the budget's order
      (`step_order`, the reserve) only under a case cap;
    - other cancels without a v24 stop line."""
    a, b = without_v24(v23), without_v24(v24)
    if a == b:
        return []
    if "error" in a or "error" in b:
        return [f"error: {a.get('error') or b.get('error')}"]
    out: list[str] = []
    wa = {str(w["key"]): w["rec"] for w in cast(list[Json], a["writes"])}
    wb = {str(w["key"]): w["rec"] for w in cast(list[Json], b["writes"])}
    for k in sorted(set(wa) | set(wb)):
        if wa.get(k) != wb.get(k) and _rule_of(k) not in V24_RULES:
            out.append(f"record {k}")
    ta = {str(x["id"]): x for x in cast(list[Json], a["tasks"])}
    tb = {str(x["id"]): x for x in cast(list[Json], b["tasks"])}
    for i in sorted(set(ta) & set(tb)):
        sa, sb = cast(Json, ta[i]["spec"]), cast(Json, tb[i]["spec"])
        if ta[i]["order"] != tb[i]["order"] and tb[i]["order"] != sb.get("band"):
            out.append(f"order {i}")
        moved = {f for f in set(sa) | set(sb) if sa.get(f) != sb.get(f)} - BUDGET_FIELDS
        if moved:
            out.append(f"spec {i}: {sorted(moved)}")
    capped = bool(cast(Json, case["spec"]).get("case_cap"))
    for i in sorted(set(ta) ^ set(tb)):
        x = ta.get(i) or tb[i]
        role = cast(Json, cast(Json, x["spec"]).get("v5") or {}).get("role")
        match role:
            case "skeleton":
                if i in ta and not (_v24_stop(b) or _arm_b(b)):
                    out.append(f"outline {i} dropped")
                elif i in tb:
                    out.append(f"outline {i} added")
            case "hole" | "rest":
                if not (capped or _v24_stop(b) or (_arm_b(b) and i in tb)):
                    out.append(f"task {i}")
            case _:  # dispatch: ok (an assembly v24 creates or not is no rule of v24's)
                out.append(f"task {i} ({role})")
    if a["cancelled"] != b["cancelled"] and not _v24_stop(b):
        out.append("cancels")
    return out


def unexplained(doc: Json, v23: dict[str, Json], v24: dict[str, Json]) -> dict[str, list[str]]:
    """The cases where v24's result differs from v23's in what no v24 rule explains (`differences`)."""
    cases = {str(c.get("case") or c.get("task")): c for c in cast(list[Json], doc["cases"])}
    out = {k: differences(cases[k], v23[k], v24[k]) for k in v23}
    return {k: v for k, v in out.items() if v}


def expected_v23() -> Json:
    return cast(Json, json.loads((recordings.EXPECTED / V23).read_text(encoding="utf-8")))


def main() -> int:
    doc = RAC.load()
    with tempfile.TemporaryDirectory() as td:
        res = decided(doc, Path(td), "v23")
    errors = sorted(k for k, v in res.items() if "error" in v)
    if errors:
        print(f"{len(errors)} cases raised: {errors[:3]}", file=sys.stderr)
        return 1
    print(json.dumps({"scaffold": "v23", "cases": digests(res)}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
