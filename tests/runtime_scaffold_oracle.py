# SPDX-License-Identifier: Apache-2.0
"""The recorded tasks decided again under each running scaffold: the oracle that holds their decisions where they are,
and shows where a scaffold's differ from the one before it.

The holes' part of the test corpus (`runtime_after_corpus`) holds what followed each recorded task of the research
runtime's v21/v22 runs and of the package's own recorded runs. Replayed with the package's holes under a scaffold
(`as_scaffold`), each case gives the ledger objects the task's end writes, the tasks its decision creates (each one's
order and spec) and what it cancels. `tests/expected/runtime-after-decisions.json` holds a digest of each case's
result under each running scaffold: a change that moves one of their decisions changes its digest
(`tests/regression`). A new scaffold adds its digests, and its results are compared with its predecessor's case by
case; a difference must come with one of its rules. A retired scaffold's digests go with it.

What a scaffold changes in the time and rounds a task gets is not explained away: it is the budget delta report
(`budget_report`), committed as `tests/expected/runtime-budget-<from>-<to>.txt` and compared, so every budget change is
a reviewed diff. Two checks hold the recorded proofs: no recorded proving task may be funded fewer minutes, or fewer
rounds, than its proof used (`proof_losses`), and no new stop may end a recorded proved leaf's path (`new_stops`).

`python tests/runtime_scaffold_oracle.py` prints the digests (the expected file's content); it is only ever made again
for a change that means to move a running scaffold's decisions, or for a new scaffold, and the commit says why.
`python tests/runtime_scaffold_oracle.py budget <from> <to>` prints the budget delta report.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import recordings
import runtime_after_corpus as RAC

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import state as ST

Json = dict[str, Any]
EXPECTED = "runtime-after-decisions.json"  # in tests/expected/
BUDGET_FIELDS = frozenset({"caps", "leaf_caps", "reserve_min"})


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
    """Each case's digest, of its whole result (its first 16 hex digits: the file holds one per case and scaffold)."""
    return {k: digest(v)[:16] for k, v in sorted(results.items())}


def expected() -> Json:
    """{"scaffolds": {name: {case: digest}}}, the committed digests."""
    return cast(Json, json.loads((recordings.EXPECTED / EXPECTED).read_text(encoding="utf-8")))


# ----------------------------------------------------------------------------- a scaffold against its base


def rule_name(key: str) -> str | None:
    """The rule of a rule line's key (`<task>-<rule>[-<hole>].json`), None for any other record."""
    parts = key.split("/")
    if len(parts) < 2 or parts[-2] != "rules":
        return None
    return next((r for r in sorted(RL.RULES, key=len, reverse=True) if f"-{r}" in parts[-1]), "other")


# what `budget_unit` (counting in tokens) adds to a record the scaffold without it writes too: a run's or an attempt's
# tokens; a rule line's budget-minutes beside its model minutes; a proving in-place task's attempt its rounds' spend
TOKENS = frozenset({"metered_tokens", "estimated_tokens"})
REST_SPEND = frozenset({"trial", "leaf", "model_min", "completion_tokens", "steps_without_usage", *TOKENS})


def _token_rec(key: str, rec: Json) -> Json:
    out = {k: v for k, v in rec.items() if k not in TOKENS}
    if isinstance(out.get("inputs"), dict):
        out["inputs"] = {k: v for k, v in cast(Json, out["inputs"]).items() if k != "budget_min"}
    if (
        "/attempts/" in key
        and str(out.get("task") or "").endswith("-rest")
        and out.get("outcome") in ("proved", "disproved")
    ):
        out = {k: v for k, v in out.items() if k not in REST_SPEND}
    return out


def _backstop_rec(key: str, rec: Json) -> Json:
    if rule_name(key) == "active_ceiling" and isinstance(rec.get("outcome"), dict):
        return {**rec, "outcome": {k: v for k, v in cast(Json, rec["outcome"]).items() if k != "backstop"}}
    return rec


def _same(key: str, rec: Json) -> Json:
    return rec


def precheck_tokens(result: Json) -> list[Json]:
    """The pre-check runs a case's end writes whose answer reported its completion tokens: a scaffold that counts
    tokens counts those (`holes.budget.record_precheck`), where one in minutes counts the answer's model minutes."""
    if "error" in result:
        return []
    return [
        cast(Json, w["rec"])
        for w in cast(list[Json], result["writes"])
        if str(w["key"]).endswith("-precheck.json") and isinstance(cast(Json, w["rec"]).get("metered_tokens"), int)
    ]


# A path into a case's result: keys, and "[]" for every element of a list.
Path_ = tuple[str, ...]
# What a leaf's spend moves in a case where it is counted otherwise: the minutes a task gets and the reserve they come
# from, the caps of the step that follows, and the cap a stop rule read.
SPEND: frozenset[Path_] = frozenset(
    {
        ("tasks", "[]", "spec", "reserve_min"),
        ("tasks", "[]", "spec", "caps", "minutes"),
        ("next", "[]", "caps", "minutes"),
        ("writes", "[]", "rec", "inputs", "cap", "used_h"),
        ("writes", "[]", "rec", "inputs", "cap", "free_min"),
    }
)


def _counted_otherwise(ra: Json, rb: Json) -> bool:
    """A case whose pre-check answer the two scaffolds count otherwise (one its tokens, the other its minutes)."""
    return bool(precheck_tokens(rb)) and precheck_tokens(ra) != precheck_tokens(rb)


@dataclass(frozen=True)
class Recorded:
    """A declaration key whose change moves no recorded case's decisions but for what it adds to the records (`mask`,
    the record without it) and the cases it explains (`explains`), where only the paths of `moves` may differ."""

    mask: Callable[[str, Json], Json]
    explains: Callable[[Json, Json], bool] | None = None  # (the base's result, the scaffold's)
    moves: frozenset[Path_] = frozenset()


def _drop(x: object, path: Path_) -> object:
    """`x` without what `path` reaches."""
    if not path:
        return None
    head, rest = path[0], path[1:]
    if head == "[]":
        return [_drop(e, rest) for e in cast(list[object], x)] if isinstance(x, list) else x
    if not isinstance(x, dict):
        return x
    d = cast(Json, x)
    if head not in d:
        return d
    return {k: v for k, v in d.items() if k != head} if not rest else {**d, head: _drop(d[head], rest)}


def dropped(result: Json, paths: frozenset[Path_]) -> Json:
    """`result` without the paths `paths` reach."""
    out: object = result
    for p in sorted(paths):
        out = _drop(out, p)
    return cast(Json, out)


# The declaration keys a scaffold may change from its base and still decide every recorded case as its base, record
# for record: the corpus's rounds carry no token count, so a scaffold that counts tokens reads them at the anchor (a
# model minute is a budget-minute) and decides as its base but where a pre-check answer reports its tokens. A pair
# whose changes are all here is held to that (`unexplained`); any other pair moves decisions, and its budget report,
# recorded proofs and stops hold it (tests/regression/test_runtime_after.py).
RECORDED: dict[str, Recorded] = {
    "messages": Recorded(_same),  # what a model reads: no decision reads a message id
    "texts": Recorded(_same),  # what a model reads: the corpus's rounds are recorded, not rendered again
    "active_ceiling": Recorded(_backstop_rec),  # the awake ceiling's backstop: a rule line's number
    "budget_unit": Recorded(_token_rec, _counted_otherwise, SPEND),
}


def changed(a: str, b: str) -> list[str]:
    """The top-level declaration keys scaffold `b` changes from scaffold `a`."""
    ch, rm = scaffold.changes(scaffold.declaration(scaffold.name(a)), scaffold.declaration(scaffold.name(b)))
    return sorted({*ch, *(p[0] for p in rm)})


def record_only(a: str, b: str) -> bool:
    """Every key `b` changes from `a` is one that moves no recorded decision (`RECORDED`)."""
    return all(k in RECORDED for k in changed(a, b))


def without(keys: list[str], result: Json) -> Json:
    """`result` without what the features `keys` add to its records (`RECORDED`)."""
    if "error" in result:
        return result
    masks = [RECORDED[k].mask for k in keys]
    writes: list[Json] = []
    for w in cast(list[Json], result["writes"]):
        rec = w["rec"]
        if isinstance(rec, dict):
            for m in masks:
                rec = m(str(w["key"]), cast(Json, rec))
        writes.append({**w, "rec": rec})
    return {**result, "writes": writes}


def unexplained(a: str, b: str, ra: dict[str, Json], rb: dict[str, Json]) -> list[str]:
    """The cases scaffold `b` decides otherwise than its base `a` (records, tasks, orders or cancels), what its
    changed features add to their records left out (`without`): in a case no changed feature explains, anywhere; in
    one a feature explains, beyond what it moves (`Recorded.moves`)."""
    keys = changed(a, b)
    out: list[str] = []
    for k in sorted(ra):
        x, y = without(keys, ra[k]), without(keys, rb[k])
        if x == y:
            continue
        moves = frozenset(
            p for c in keys if (f := RECORDED[c].explains) is not None and f(ra[k], rb[k]) for p in RECORDED[c].moves
        )
        if not moves or dropped(x, moves) != dropped(y, moves):
            out.append(k)
    return out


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
    r = BT.row_of(scaffold.load(scaffold.name(name)), "riskiest step", {**sp, "scaffold": name}, None, 0)
    return f"r1 {r.r1} min, {r.after}, usable {r.usable}"


def budget_report(a: str, b: str, ra: dict[str, Json], rb: dict[str, Json]) -> str:
    """Each recorded task whose budget differs between scaffold `a`'s decisions (`ra`) and `b`'s (`rb`): its caps,
    the leaf's caps it carries, its reserve and the rounds it gets from them (`rounds`: equal caps may run otherwise),
    as `<case> <task>: <field> <a's> -> <b's>`; a task one of them does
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


# A round ends at the first step boundary past its minute cap, so a recorded round can use a little more than the cap
# it ran under (part of one step's overrun): a proof whose minutes exceed its recorded cap by at most this many
# model-minutes was made under that cap, and the same cap (or more) funds it. A smaller cap does not.
OVERRUN_MIN = 0.5


def short(funded: float, used: float, cap: float) -> bool:
    """`funded` minutes do not fund a recorded proof that used `used` under a recorded cap of `cap`: fewer than it
    used, unless at least that cap and the proof overran the cap by no more than `OVERRUN_MIN`."""
    return used > funded and not (funded >= cap and used - cap <= OVERRUN_MIN)


# The scaffold whose funding stands for a recorded proving task's own when that scaffold is retired: v23's recorded
# proofs get the same row under v27 (the same posted caps, reserve and fix rounds; the step floors raise no round 1
# of theirs), and v24's differ only in usable minutes (110 for 95), all above what those proofs used.
RETIRED_FUNDING = "v27"


def _recorded_row(p: Json) -> BT.Row:
    """The funding the recorded proving task ran under: its own spec under its own scaffold (research's v21 tasks ran
    as the package's v22 runs them; a retired scaffold's as `RETIRED_FUNDING`)."""
    sp = cast(Json, p["spec"])
    name = RAC.SAME_AS.get(str(sp["scaffold"]), RETIRED_FUNDING)
    sc = scaffold.load(scaffold.name(name))
    return BT.row_of(sc, "riskiest step", {**sp, "scaffold": name}, None, 0.0)


def proof_losses(doc: Json, name: str, res: dict[str, Json], base: dict[str, Json] | None = None) -> list[str]:
    """Recorded proofs scaffold `name` would not have funded: a recorded proving task it creates with fewer usable
    minutes than the proof used, round 1 shorter than the proof's round 1 used (whichever round proved it), fewer
    rounds than the proof took; and, given the base scaffold's decisions
    (`base`), a recorded proving task the base creates and `name` does not (deferred, dropped). Minutes are short
    when they fall short by more than `OVERRUN_MIN`."""
    sc = scaffold.load(scaffold.name(name))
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
    every = RAC.combined(RAC.load(), RAC.load_runs())  # both parts, as the tests decide them
    if argv[:1] == ["budget"] and len(argv) == 3:
        a, b = argv[1], argv[2]
        with tempfile.TemporaryDirectory() as td:
            ra, rb = decided(every, Path(td) / a, a), decided(every, Path(td) / b, b)
        print(budget_report(a, b, ra, rb), end="")
        return 0
    out: dict[str, dict[str, str]] = {}
    with tempfile.TemporaryDirectory() as td:
        for name in scaffold.SCAFFOLDS:
            res = decided(every, Path(td) / name, name)
            errors = sorted(k for k, v in res.items() if "error" in v)
            if errors:
                print(f"{name}: {len(errors)} cases raised: {errors[:3]}", file=sys.stderr)
                return 1
            out[name] = digests(res)
    print(json.dumps({"scaffolds": out}, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
