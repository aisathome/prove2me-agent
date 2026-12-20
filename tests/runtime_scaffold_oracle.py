# SPDX-License-Identifier: Apache-2.0
"""The recorded tasks decided again under a later scaffold: the oracle that holds v23's decisions where they are, and
shows where a later scaffold's differ from them.

The holes' part of the test corpus (`runtime_after_corpus`) holds what followed each recorded task of the research
runtime's v21/v22 runs. Replayed with the package's holes under scaffold v23 (`as_scaffold`), each case gives the
ledger objects the task's end writes, the tasks its decision creates (each one's order and spec) and what it cancels.
`tests/expected/runtime-after-v23.json` holds a digest of each case's result, made when v23 was the newest scaffold
(before any v24 rule was written): a change that moves one of v23's decisions changes its digest. A later scaffold's
results are compared with v23's case by case; a difference must come with a rule line of one of its rules
(`tests/regression`).

What a later scaffold changes in the time and rounds a task gets is not explained away: it is the budget delta report
(`budget_report`), committed as `tests/expected/runtime-budget-<from>-<to>.txt` and compared, so every budget change is
a reviewed diff. Two checks hold the recorded proofs: no recorded proving task may be funded fewer minutes, or fewer
rounds, than its proof used (`proof_losses`), and no new stop may end a recorded proved leaf's path (`new_stops`).

`python tests/runtime_scaffold_oracle.py` prints the v23 digests (the expected file's content); it is only ever made
again for a change that means to move v23's decisions, and the commit says why. `python tests/runtime_scaffold_oracle.py
budget <from> <to>` prints the budget delta report.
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

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import rounds, scaffold, steps
from prove2me_agent.runtime.holes import ledger as HL
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import state as ST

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
    """Each case's digest, of its result without the shadow lines (`without_shadow`)."""
    return {k: digest(without_shadow(v)) for k, v in sorted(results.items())}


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


def _shadow(w: Json) -> bool:
    """A rule line that only says what a rule would have done (`holes.rules.shadow`: v23 and v25's `first_step`)."""
    rec: object = w["rec"]
    return "/rules/" in str(w["key"]) and isinstance(rec, dict) and RL.shadow(cast(Json, rec))


def without_shadow(result: Json) -> Json:
    """`result` without its shadow lines (`_shadow`) and without what an outline's run record keeps for a later
    outline (`RAC.unkept`: read by no decision): what the scaffold decided and wrote for its decisions. v23's digests
    are of this (they were made before the shadow log and the kept fields), so neither moves a digest and anything
    else v23 writes or decides otherwise does."""
    if "error" in result:
        return result
    return RAC.unkept({**result, "writes": [w for w in cast(list[Json], result["writes"]) if not _shadow(w)]})


def shadow_lines(result: Json) -> list[Json]:
    """The shadow lines a case's result wrote (their records)."""
    return [cast(Json, w["rec"]) for w in cast(list[Json], result.get("writes") or []) if _shadow(w)]


def without_v24(result: Json) -> Json:
    """`result` without what v24 adds to v23's records (`V24_FIELDS`) and without the shadow lines (`without_shadow`:
    v24 writes none): equal to v23's result where v24's rules did not change a decision."""
    if "error" in result:
        return result
    result = without_shadow(result)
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
# the spec fields a scaffold's budget sets (the reserve, the extension, the outline caps): a difference in them is no
# rule's to explain; it is the budget delta report's (`budget_report`), which is committed and compared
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
      budget's (`BUDGET_FIELDS`, which the committed budget delta report holds instead: `budget_report`);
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


# ----------------------------------------------------------------------------- v26 against v25

# what v26 adds to a record v25 writes too: a step try's round 1 minutes (the first-step rule's fair-try guard), an
# in-place try's notes head (its falsity reading)
V26_FIELDS: dict[str, frozenset[str]] = {
    "manifest": frozenset(),
    "attempt": frozenset({"r1_min", "rest_said"}),
    "": frozenset(),
}
# the rule lines v26's rules write or change (the first-step rule's, the leaf's stop line)
V26_RULES = frozenset({"first_step", "leaf_stop"})
# a v25 line v26 leaves out when one of its rules stops the leaf: the coin of a second try the stop never creates
V26_STOPPED_RULES = frozenset({"ab_arm"})
# the reasons v26's rules end a leaf (`decide.first_step_rule`, `decide.first_outline_stop`)
V26_STOPS = frozenset({"first_step_failed", "first_outline_cap"})


def rule_name(key: str) -> str | None:
    """The rule of a rule line's key (`<task>-<rule>[-<hole>].json`), None for any other record."""
    parts = key.split("/")
    if len(parts) < 2 or parts[-2] != "rules":
        return None
    return next((r for r in sorted(RL.RULES, key=len, reverse=True) if f"-{r}" in parts[-1]), "other")


def without_v26(result: Json) -> Json:
    """`result` without the shadow lines and without what v26 adds to v25's records (`V26_FIELDS`)."""
    if "error" in result:
        return result
    result = without_shadow(result)
    writes: list[Json] = []
    for w in cast(list[Json], result["writes"]):
        drop = V26_FIELDS[_kind(str(w["key"]))]
        rec = w["rec"]
        if isinstance(rec, dict) and drop:
            rec = {k: v for k, v in cast(Json, rec).items() if k not in drop}
        writes.append({**w, "rec": rec})
    return {**result, "writes": writes}


def v26_stops(result: Json) -> set[str]:
    """The leaf stops of v26's rules in a case's result."""
    return _stops(result) & V26_STOPS


def _first_step_waits(result: Json) -> bool:
    """Rule E waited: the first step failed while a sibling of the leaf still runs, so v26 decides again when it
    ends (no plan repair, no cancel now)."""
    return any(
        isinstance(w["rec"], dict)
        and cast(Json, w["rec"]).get("rule") == "first_step"
        and cast(Json, cast(Json, w["rec"]).get("outcome") or {}).get("applied") is True
        and cast(Json, cast(Json, w["rec"]).get("outcome") or {}).get("next") == "wait"
        for w in cast(list[Json], result["writes"])
    )


def _falsity_repairs(result: Json) -> bool:
    return any(
        isinstance(w["rec"], dict)
        and cast(Json, w["rec"]).get("rule") == "first_step"
        and cast(Json, cast(Json, w["rec"]).get("outcome") or {}).get("rule1_would") == "falsity_repair"
        for w in cast(list[Json], result["writes"])
    )


def v26_differences(base: Json, v26: Json) -> list[str]:
    """What in v26's result of a case none of its rules explains (empty: every difference from v25's is v26's):
    - a record other than its round-1 field (`V26_FIELDS`) and the lines of its rules (`V26_RULES`), or than a
      second try's line a v26 stop leaves out (`V26_STOPPED_RULES`);
    - a task both create with another order, or with spec fields other than the budget's (`BUDGET_FIELDS`: the step
      floors, which the committed budget delta report holds);
    - a task only v25 creates without a v26 stop (`V26_STOPS`) or rule E's wait for a live sibling, a task only v26
      creates that is no falsity repair;
    - other cancels without a v26 stop, and under rule E's wait any cancel v25 does not make."""
    a, b = without_v26(base), without_v26(v26)
    if a == b:
        return []
    if "error" in a or "error" in b:
        return [f"error: {a.get('error') or b.get('error')}"]
    out: list[str] = []
    wa = {str(w["key"]): w["rec"] for w in cast(list[Json], a["writes"])}
    wb = {str(w["key"]): w["rec"] for w in cast(list[Json], b["writes"])}
    stopped = bool(v26_stops(b))
    for k in sorted(set(wa) | set(wb)):
        if wa.get(k) == wb.get(k) or rule_name(k) in V26_RULES:
            continue
        if stopped and k not in wb and rule_name(k) in V26_STOPPED_RULES:
            continue
        out.append(f"record {k}")
    ta = {str(x["id"]): x for x in cast(list[Json], a["tasks"])}
    tb = {str(x["id"]): x for x in cast(list[Json], b["tasks"])}
    for i in sorted(set(ta) & set(tb)):
        sa, sb = cast(Json, ta[i]["spec"]), cast(Json, tb[i]["spec"])
        if ta[i]["order"] != tb[i]["order"]:
            out.append(f"order {i}")
        moved = {f for f in set(sa) | set(sb) if sa.get(f) != sb.get(f)} - BUDGET_FIELDS
        if moved:
            out.append(f"spec {i}: {sorted(moved)}")
    held = stopped or _first_step_waits(b)
    for i in sorted(set(ta) - set(tb)):
        if not held:
            out.append(f"task {i} dropped")
    for i in sorted(set(tb) - set(ta)):
        role = cast(Json, cast(Json, tb[i]["spec"]).get("v5") or {}).get("role")
        if not (role == "skeleton" and _falsity_repairs(b)):
            out.append(f"task {i} added")
    waited = not stopped and _first_step_waits(b)  # a wait cancels nothing v25 would not: the sibling it waits for runs
    if a["cancelled"] != b["cancelled"] and not (stopped or (waited and set(b["cancelled"]) <= set(a["cancelled"]))):
        out.append("cancels")
    return out


def v26_unexplained(v25: dict[str, Json], v26: dict[str, Json]) -> dict[str, list[str]]:
    out = {k: v26_differences(v25[k], v26[k]) for k in v25}
    return {k: v for k, v in out.items() if v}


# ----------------------------------------------------------------------------- v27 against v26


def other_trials_tries(case: Json) -> list[str]:
    """The tries in a case's ledger that v27 sets aside (`try_scope: trial`): another trial's tries of a statement
    that neither proved it nor showed or claimed it false, as `<key>/<task>`. v27 may decide such a case otherwise
    than v26; any other case it decides as v26 does."""
    trial = str(cast(Json, case["spec"])["trial"])
    return sorted(k for k, a in attempts_in(case).items() if not (HL.of_trial(a, trial) or HL.env_wide(a)))


def attempts_in(case: Json) -> dict[str, Json]:
    """The step tries a case's ledger holds, by their object's key."""
    led = cast(Json, case.get("ledger") or {})
    return {k: cast(Json, json.loads(str(t))) for k, t in led.items() if "/attempts/" in k}


def without_precheck_prompt(result: Json) -> Json:
    """`result` without its pre-check records' prompt hash: v27's pre-check reads its own text (`precheck_defs`), so
    the hash of what it was sent differs from v26's while its recorded answer, and every decision read from it, is the
    same."""
    if "error" in result:
        return result
    writes: list[Json] = []
    for w in cast(list[Json], result["writes"]):
        rec = w["rec"]
        if isinstance(rec, dict) and isinstance(pc := cast(Json, rec).get("precheck"), dict):
            rec = {**cast(Json, rec), "precheck": {k: v for k, v in cast(Json, pc).items() if k != "prompt_sha256"}}
        writes.append({**w, "rec": rec})
    return {**result, "writes": writes}


def precheck_by_class(case: Json, v26: Json, v27: Json) -> bool:
    """A moderate leaf's outline end whose pre-check flagged a step: v26 sends it to a patch round (or its gates stop
    the patch), v27 keeps the outline (`precheck_patch.verdicts_by_class`) and says so in its rule line."""
    if cast(Json, case["spec"]).get("rubric_class") != "moderate" or "error" in v26 or "error" in v27:
        return False
    lines = [w["rec"] for w in cast(list[Json], v27["writes"]) if rule_name(str(w["key"])) == "precheck_patch"]
    return any(ST.obj(r.get("outcome")).get("by_class") for r in lines)


def v27_unexplained(doc: Json, v26: dict[str, Json], v27: dict[str, Json]) -> list[str]:
    """The cases v27 decides otherwise than v26 (records, tasks, orders or cancels), its pre-check's prompt hash left
    out, whose ledger holds no try of another trial that v27 sets aside and that are no moderate leaf's pre-check
    (`precheck_by_class`). v27's other keys change a prompt, never a decision."""
    cases = {str(c.get("case") or c.get("task")): c for c in cast(list[Json], doc["cases"])}
    return sorted(
        k
        for k in v26
        if without_precheck_prompt(v27[k]) != without_precheck_prompt(v26[k])
        and not other_trials_tries(cases[k])
        and not precheck_by_class(cases[k], v26[k], v27[k])
    )


# what v28 (`budget_unit`) adds to a record v27 writes too: a run's or an attempt's tokens; a rule line's
# budget-minutes beside its model minutes; a proving in-place task's attempt its rounds' spend (v27 records none)
V28_TOKENS = frozenset({"metered_tokens", "estimated_tokens"})
V28_REST_SPEND = frozenset({"trial", "leaf", "model_min", "completion_tokens", "steps_without_usage", *V28_TOKENS})


def _v28_rec(key: str, rec: Json) -> Json:
    out = {k: v for k, v in rec.items() if k not in V28_TOKENS}
    if isinstance(out.get("inputs"), dict):
        out["inputs"] = {k: v for k, v in cast(Json, out["inputs"]).items() if k != "budget_min"}
    if rule_name(key) == "active_ceiling" and isinstance(out.get("outcome"), dict):  # the awake backstop, 8 -> 4
        out["outcome"] = {k: v for k, v in cast(Json, out["outcome"]).items() if k != "backstop"}
    if (
        "/attempts/" in key
        and str(out.get("task") or "").endswith("-rest")
        and out.get("outcome") in ("proved", "disproved")
    ):
        out = {k: v for k, v in out.items() if k not in V28_REST_SPEND}
    return out


def without_v28(result: Json) -> Json:
    """`result` without what v28 adds to its records (`V28_TOKENS`, a rule line's `budget_min`, the active ceiling's
    backstop, a proving in-place task's spend)."""
    if "error" in result:
        return result
    writes = [
        {**w, "rec": _v28_rec(str(w["key"]), cast(Json, w["rec"])) if isinstance(w["rec"], dict) else w["rec"]}
        for w in cast(list[Json], result["writes"])
    ]
    return {**result, "writes": writes}


def precheck_tokens(v28: Json) -> list[Json]:
    """The pre-check runs a case's end writes under v28 whose answer reported its completion tokens: v28 counts those
    (`holes.budget.record_precheck`), where v27 counts the answer's model minutes."""
    if "error" in v28:
        return []
    return [
        cast(Json, w["rec"])
        for w in cast(list[Json], v28["writes"])
        if str(w["key"]).endswith("-precheck.json") and isinstance(cast(Json, w["rec"]).get("metered_tokens"), int)
    ]


def v28_unexplained(v27: dict[str, Json], v28: dict[str, Json]) -> list[str]:
    """The cases v28 decides otherwise than v27 (records, tasks, orders or cancels), what v28 adds to its records left
    out (`without_v28`), whose end writes no pre-check run counted in tokens (`precheck_tokens`): a recorded round has
    no token count, so v28 reads its minutes at the anchor and decides as v27; only a recorded pre-check answer
    carries its tokens."""
    return sorted(k for k in v27 if without_v28(v28[k]) != without_v28(v27[k]) and not precheck_tokens(v28[k]))


def expected_v23() -> Json:
    return cast(Json, json.loads((recordings.EXPECTED / V23).read_text(encoding="utf-8")))


# ----------------------------------------------------------------------------- the budget delta report


def _specs(result: Json) -> dict[str, Json]:
    """The model tasks a case's decision creates: id -> spec (assemblies run no model)."""
    out: dict[str, Json] = {}
    for t in cast(list[Json], result.get("tasks") or []):
        sp = cast(Json, t["spec"])
        if cast(Json, sp.get("v5") or {}).get("role") != "asm":
            out[str(t["id"])] = sp
    return out


def _caps(c: object) -> str:
    if not isinstance(c, dict):
        return "-"
    d = cast(Json, c)
    return f"{d.get('minutes')}m/{d.get('steps')}s fix {d.get('fix_rounds')}x{d.get('fix_minutes')}m"


def _plan(name: str, sp: Json) -> str:
    """The rounds a task's spec gets under scaffold `name`, as the runtime runs them (`budget_table.row_of`): round 1,
    what may follow it, the most minutes it can use."""
    r = BT.row_of(scaffold.load(cast(scaffold.ScaffoldName, name)), "riskiest step", {**sp, "scaffold": name}, None, 0)
    return f"r1 {r.r1} min, {r.after}, usable {r.usable}"


def budget_report(a: str, b: str, ra: dict[str, Json], rb: dict[str, Json]) -> str:
    """Each recorded task whose budget differs between scaffold `a`'s decisions (`ra`) and `b`'s (`rb`): its caps,
    the leaf's caps it carries, its reserve and the rounds it gets from them (`rounds`: equal caps may run otherwise,
    as v24's continuation in place of fix rounds), as `<case> <task>: <field> <a's> -> <b's>`; a task one of them does
    not create (the reserve deferred it, or a stop) as `only <scaffold>`. A summary line first."""
    lines: list[str] = []
    both = moved = 0
    for k in sorted(ra):
        sa, sb = _specs(ra[k]), _specs(rb.get(k) or {})
        for i in sorted(set(sa) | set(sb)):
            if i not in sa or i not in sb:
                lines.append(f"{k} {i}: only {a if i in sa else b}")
                continue
            both += 1
            d = [
                f"{f} {_caps(sa[i].get(f)) if f != 'reserve_min' else sa[i].get(f)} -> "
                f"{_caps(sb[i].get(f)) if f != 'reserve_min' else sb[i].get(f)}"
                for f in sorted(BUDGET_FIELDS)
                if sa[i].get(f) != sb[i].get(f)
            ]
            pa, pb = _plan(a, sa[i]), _plan(b, sb[i])
            if pa != pb:
                d.append(f"rounds {pa} -> {pb}")
            if d:
                moved += 1
                lines.append(f"{k} {i}: " + "; ".join(d))
    head = f"budget {a} -> {b}: {moved} of {both} recorded tasks both create are funded otherwise"
    return "\n".join([head, *lines]) + "\n"


def budget_file(a: str, b: str) -> Path:
    return recordings.EXPECTED / f"runtime-budget-{a}-{b}.txt"


# ----------------------------------------------------------------------------- the recorded proofs


def proved_tasks(doc: Json) -> dict[str, Json]:
    """Each recorded hole or in-place task that proved its step (an in-place task that closed its gaps, `rest_done`,
    too): {"case", "used" (its model minutes), "round" (the round that proved it), "first" (round 1's record),
    "rounds", "mh" (a moderate-hard leaf's)}."""
    out: dict[str, Json] = {}
    for c in cast(list[Json], doc["cases"]):
        st = cast(Json, c.get("state") or {})
        fin = cast(Json, st.get("final") or {})
        if c["role"] not in ("hole", "rest") or not (fin.get("proved") or fin.get("outcome") == "rest_done"):
            continue
        rs = cast(list[Json], st.get("rounds") or [])
        out[str(cast(Json, cast(Json, c["spec"])["v5"])["task"])] = {
            "case": c.get("case"),
            "used": round(sum(float(r.get("model_min") or 0) for r in rs), 1),
            "round": int(fin.get("proved_in_round") or len(rs) or 1),
            "first": rs[0] if rs else {},
            "rounds": rs,
            "mh": cast(Json, c["spec"]).get("rubric_class") == ST.MODERATE_HARD,
            "spec": c["spec"],
        }
    return out


def sorry_stop_round(sc: scaffold.Scaffold, p: Json) -> int | None:
    """v26 (`sorry_fix_stop`): the round of a recorded moderate-hard proof, before the round that proved it, after
    which the scaffold runs no fix round (`rounds.sorry_only`: refused for `sorry` alone, no claimed-false exit; the
    recording keeps no NOTES.md per round, so none is taken to claim the step false); None when there is none."""
    if not sc.sorry_fix_stop or not p.get("mh"):
        return None
    rs = cast(list[Json], p.get("rounds") or [])
    return next((k + 1 for k, r in enumerate(rs[: int(p["round"]) - 1]) if rounds.sorry_only(r)), None)


# A round ends at the first step boundary past its minute cap, so a recorded round can use a little more than the cap
# it ran under (part of one step's overrun): a proof whose minutes exceed its recorded cap by at most this many
# model-minutes was made under that cap, and the same cap (or more) funds it. A smaller cap does not.
OVERRUN_MIN = 0.5


def short(funded: float, used: float, cap: float) -> bool:
    """`funded` minutes do not fund a recorded proof that used `used` under a recorded cap of `cap`: fewer than it
    used, unless at least that cap and the proof overran the cap by no more than `OVERRUN_MIN`."""
    return used > funded and not (funded >= cap and used - cap <= OVERRUN_MIN)


def _recorded_row(p: Json) -> BT.Row:
    """The funding the recorded proving task ran under: its own spec under its own scaffold."""
    sp = cast(Json, p["spec"])
    name = RAC.SAME_AS[str(sp["scaffold"])]  # research's v21 tasks ran as the package's v22 runs them
    sc = scaffold.load(cast(scaffold.ScaffoldName, name))
    return BT.row_of(sc, "riskiest step", {**sp, "scaffold": name}, None, 0.0)


def proof_losses(doc: Json, name: str, res: dict[str, Json], base: dict[str, Json] | None = None) -> list[str]:
    """Recorded proofs scaffold `name` would not have funded: a recorded proving task it creates with fewer usable
    minutes than the proof used, round 1 shorter than the proof's round 1 used (whichever round proved it), fewer
    rounds than the proof took (or a continuation its first round would not have started), a fix round the proof
    needed after a round its scaffold runs none after (`sorry_stop_round`); and, given the base scaffold's decisions
    (`base`), a recorded proving task the base creates and `name` does not (deferred, dropped). Minutes are short
    when they fall short by more than `OVERRUN_MIN`."""
    sc = scaffold.load(cast(scaffold.ScaffoldName, name))
    proved = proved_tasks(doc)
    out: list[str] = []
    for k in sorted(res):
        mine = _specs(res[k])
        for i in sorted(set(_specs((base or {}).get(k) or {})) - set(mine)):
            if i in proved:
                out.append(f"{k} {i}: not created (the base scaffold creates it)")
        for i, sp in mine.items():
            p = proved.get(i)
            if p is None:
                continue
            r = BT.row_of(sc, "riskiest step", {**sp, "scaffold": name}, None, 0.0)
            first = float(cast(Json, p["first"]).get("model_min") or 0)
            n = int(p["round"])
            why: list[str] = []
            rec = _recorded_row(p)
            if short(r.usable, float(p["used"]), rec.usable):
                why.append(f"{r.usable} usable min < {p['used']} the proof used")
            if short(r.r1, first, rec.r1):
                why.append(f"round 1 {r.r1} min < {first} the proof's round 1 used")
            if n > r.rounds:
                why.append(f"proved in round {n}, but the task runs at most {r.rounds}")
            elif n > 1 and r.cont_min is not None and not steps.continuation_due(cast(Json, p["first"])):
                why.append(f"proved in round {n}, but round 1 would start no continuation")
            stop_at = sorry_stop_round(sc, p)
            if stop_at is not None:
                why.append(f"proved in round {n}, but round {stop_at} left only `sorry`: no fix round follows it")
            if why:
                out.append(f"{k} {i}: " + "; ".join(why))
    return out


def proved_leaves(doc: Json) -> set[tuple[str, str]]:
    """(trial, leaf id) of each recorded leaf that was proved: by its assembly, or by a task that proved the leaf
    itself (an outline or in-place task that wrote the leaf's `result.json`)."""
    out: set[tuple[str, str]] = set()
    for c in cast(list[Json], doc["cases"]):
        for w in cast(list[Json], cast(Json, c["expected"])["writes"]):
            rec: object = w["rec"]
            key = str(w["key"])
            asm = c["role"] == "asm" and key.endswith("-asm.json")
            if (
                (asm or key.split("/")[-1] == "result.json")
                and isinstance(rec, dict)
                and cast(Json, rec).get("outcome") == "proved"
            ):
                sp = cast(Json, c["spec"])
                out.add((str(sp["trial"]), str(sp["leaf_id"])))
    return out


def _stops(result: Json) -> set[str]:
    return {
        str(cast(Json, cast(Json, w["rec"]).get("outcome") or {}).get("why"))
        for w in cast(list[Json], result.get("writes") or [])
        if isinstance(w["rec"], dict) and cast(Json, w["rec"]).get("rule") == "leaf_stop"
    }


def new_stops(doc: Json, ra: dict[str, Json], rb: dict[str, Json]) -> list[str]:
    """The cases of a recorded proved leaf where the later scaffold's decision (`rb`) stops the leaf for a reason the
    earlier one's (`ra`) does not."""
    cases = {str(c.get("case") or c.get("task")): c for c in cast(list[Json], doc["cases"])}
    proved = proved_leaves(doc)
    out: list[str] = []
    for k in sorted(rb):
        sp = cast(Json, cases[k]["spec"])
        if (str(sp["trial"]), str(sp["leaf_id"])) not in proved:
            continue
        new = _stops(rb[k]) - _stops(ra.get(k) or {})
        if new:
            out.append(f"{k} ({sp['leaf_id']}): {', '.join(sorted(new))}")
    return out


def main(argv: list[str]) -> int:
    doc = RAC.load()
    if argv[:1] == ["budget"] and len(argv) == 3:
        a, b = argv[1], argv[2]
        every = RAC.combined(doc, RAC.load_runs())  # the report covers both parts, as the tests do
        with tempfile.TemporaryDirectory() as td:
            ra, rb = decided(every, Path(td) / a, a), decided(every, Path(td) / b, b)
        print(budget_report(a, b, ra, rb), end="")
        return 0
    with tempfile.TemporaryDirectory() as td:
        res = decided(doc, Path(td), "v23")
    errors = sorted(k for k, v in res.items() if "error" in v)
    if errors:
        print(f"{len(errors)} cases raised: {errors[:3]}", file=sys.stderr)
        return 1
    print(json.dumps({"scaffold": "v23", "cases": digests(res)}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
