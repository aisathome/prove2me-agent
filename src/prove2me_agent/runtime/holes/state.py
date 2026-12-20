# SPDX-License-Identifier: Apache-2.0
"""What the ledger says about a leaf: its tasks' ids, each step's status, and the plain decision from its newest
outline (`decide`), before the scaffold's adjustments and gates (`holes/decide.py`).

A leaf's tasks (ids from `<trial>-<leaf id>`):

    outline   <trial>-<leaf>-s<g>          the outline, generation g
    hole      <outline>-h<k>[-a<n>]        step k as a lemma of its own; try n after a failed one
    rest      <outline>-rest[-a<n>]        the steps that could not be cut out, in place; an assembly repair too
    asm       <outline>-asm[-a<n>]         the assembly: no model, our full check

The records are the research runtime's (`holes/ledger.py`); a step's status counts every attempt of the same
statement in the same environment, whichever leaf or trial made it. Under `try_scope: trial` (v27) the decisions read
the ledger through `tries`: another trial's try that neither proved the step nor showed or claimed it false is set
aside, so the step is open, on its first try, in each trial.
"""

from __future__ import annotations

import functools
import hashlib
import re
from collections.abc import Mapping
from typing import Any, Literal, assert_never, cast, get_args

from prove2me_agent.runtime import scaffold as S
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.holes.assemble import rest_key
from prove2me_agent.runtime.holes.ledger import Ledger, TrialTries

Json = dict[str, Any]
Spec = T.Spec
Status = Literal["proved", "false", "failed", "open", "inplace"]
RestStatus = Literal["proved", "failed", "open", "none"]
SpecRole = T.SpecRole  # a holes task's role (`v5.role`)
Next = Literal["wait", "retry", "start", "rest", "assemble", "asm_repair", "reskeleton", "done"]
NEXTS: tuple[Next, ...] = get_args(Next)

MAX_ATTEMPTS = 2  # tries of a step when the spec has no `hole_attempts`
MAX_GENS = 3  # fresh outlines of a leaf when the spec has no `skeletons`
ASM_TRIES = 2  # assemblies per outline; the second only when the assembled text changed
LEAF_ID = re.compile(r"^p2m-[0-9a-f]{6}(?:[0-9a-f]{2})?$")

# failed tries that end a step at once (RULES.md, "The leaf's decisions"): a refused try, a compile error (unless the
# task's last fix round lowered Lean's errors: `stalled` false), a session that ended on the model's claim
STALLED = "compile_error:stalled"
CLAIMED = "claimed_false"
ENDS = frozenset({"compile_error", "refused", STALLED, CLAIMED})

SAID_MAX = 1500  # the head of a task's NOTES.md kept in its attempt and shown to the next outline
COUNTEREXAMPLE_MAX = 1500  # plausible's counterexample shown to the next outline
DISPROOF_MAX = 6000  # a disproof file kept in an attempt and shown to the next outline
FALSE_CUE = re.compile(
    r"(statement|step|lemma|claim|hole)[^.\n]{0,40}\b(is|appears|seems|looks)(\s+to\s+be)?\s+(\*\*)?false", re.I
)
RISKIEST = re.compile(r"--\s*riskiest\b", re.I)
PRECHECK_RANK = {"false": 0, "doubtful": 1}
MODERATE_HARD: T.RubricClass = "moderate-hard"  # the class v26's rules are for


@functools.cache
def _scaffold(name: S.ScaffoldName) -> S.Scaffold:
    return S.load(name)


def scaffold_of(spec: Spec) -> S.Scaffold:
    """The task's scaffold (its declaration's numbers); raises ScaffoldError for one this package does not know."""
    name = str(spec.get("scaffold") or "")
    for known in S.SCAFFOLDS:
        if name == known:
            return _scaffold(known)
    raise S.ScaffoldError(f"unknown scaffold {name!r}")


def moderate_hard(spec: Spec) -> bool:
    """The leaf's rubric class is moderate-hard (v26's rules hold for those leaves only; a probe is none)."""
    return spec.get("rubric_class") == MODERATE_HARD and not spec.get("probe")


def tries(led: Ledger, spec: Spec) -> Ledger:
    """The ledger as the task's leaf decides from it, by its scaffold's `try_scope`: `env`, the ledger as it is (a
    step's tries are every trial's); `trial` (v27), this trial's view of it (`ledger.TrialTries`: a step's status,
    its try number, its second try, its disproof attempt and the untried siblings count this trial's tries, with the
    proofs and the steps shown or claimed false of every trial). A view of the same trial is returned as it is."""
    scope = scaffold_of(spec).try_scope
    match scope:
        case "env":
            return led
        case "trial":
            trial = str(spec["trial"])
            return led if isinstance(led, TrialTries) and led.trial == trial else TrialTries(led, trial)
        case _:
            assert_never(scope)


def obj(x: object) -> Json:
    """A JSON object, or {} for anything else (a field that may be missing, null or empty)."""
    return cast(Json, x) if isinstance(x, dict) else {}


def items(x: object) -> list[Any]:
    """A JSON list, or [] for anything else."""
    return cast(list[Any], x) if isinstance(x, list) else []


def role_of(spec: Spec) -> SpecRole | None:
    """The task's holes role (`v5.role`), or None for a task outside the holes."""
    r = obj(spec.get("v5")).get("role")
    match r:
        case "skeleton" | "hole" | "rest" | "asm":
            return r
        case _:  # dispatch: ok (parsing an open JSON value: anything else is no hole role)
            return None


def strs(x: object) -> list[str]:
    """A JSON list's items as strings ([] for anything else)."""
    return [str(v) for v in items(x)]


def ints(x: object) -> list[int]:
    """A JSON list's integers ([] for anything else; other items left out)."""
    return [int(v) for v in items(x) if isinstance(v, int)]


def rows_of(m: Mapping[str, Any]) -> list[Json]:
    """A manifest's hole rows."""
    return [obj(r) for r in items(m.get("holes"))]


# ----------------------------------------------------------------------------- ids


def ledger_leaf(spec: Spec) -> str:
    """The leaf's folder in the ledger: its id."""
    return str(spec.get("leaf_id") or spec["leaf"])


def skel_id(spec: Spec, gen: int) -> str:
    """Outline g's task id: `<trial>-<leaf id>-s<g>`."""
    leaf = str(spec["leaf_id"])
    if not LEAF_ID.match(leaf):
        raise ValueError(f"leaf id {leaf!r}: p2m- and 6 or 8 hex")
    if int(gen) < 1:
        raise ValueError("outline generations count from 1")
    return f"{spec['trial']}-{leaf}-s{int(gen)}"


def hole_task_id(skel: str, index: int, attempt: int = 1) -> str:
    return f"{skel}-h{index + 1:02d}" + (f"-a{attempt}" if attempt > 1 else "")


def asm_repair_key(m: Mapping[str, Any]) -> str:
    """The assembly repair's attempts, apart from the in-place task's (rest_key)."""
    return hashlib.sha256(("asm-repair-v1\0" + str(m["env"]) + "\0" + H.normalise(str(m["base"]))).encode()).hexdigest()


def manifest_of(led: Ledger, spec: Spec, gen: object) -> Json | None:
    return next((x for x in led.manifests(str(spec["trial"]), ledger_leaf(spec)) if x["gen"] == gen), None)


# ----------------------------------------------------------------------------- limits and statuses


def limits(spec: Spec) -> tuple[int, int]:
    """(tries per step, outlines per leaf): the plan's `hole_attempts` and `skeletons`; an outline the gateway
    consumed adds one (`free_gens`, at most one) and each repair outline one (`repair_gens`)."""
    return (
        int(spec.get("hole_attempts") or MAX_ATTEMPTS),
        int(spec.get("skeletons") or MAX_GENS)
        + min(int(spec.get("free_gens") or 0), 1)
        + int(spec.get("repair_gens") or 0),
    )


def refused_ends(a: Mapping[str, Any]) -> bool:
    """A proof try (not a disproof attempt, not a free retry) that ended `refused`."""
    return a.get("outcome") == "refused" and not a.get("mode") and not a.get("free_retry")


def ends(a: Mapping[str, Any]) -> bool:
    """A failed try that ends its step (ENDS)."""
    if a.get("mode") or a.get("free_retry"):
        return False
    if a.get("claimed_false"):
        return True
    if a.get("outcome") == "compile_error" and a.get("stalled") is False:
        return False
    return a.get("outcome") in ENDS


def hole_status(led: Ledger, row: Mapping[str, Any], attempts: int = MAX_ATTEMPTS, end_rule: bool = False) -> Json:
    """{"status", "attempts", "failures"} of a step: proved (the ledger has its proof), false (a try disproved it),
    failed (`attempts` failures, or with `end_rule` a try that ends it), else open; `inplace` for a gap left in the
    outline. A free retry (our check failed) and a disproof attempt that did not disprove are no failures."""
    if row.get("kind") != "lemma":
        return {"status": "inplace"}
    key = str(row["key"])
    if led.proof(key):
        return {"status": "proved", "attempts": len(led.attempts(key))}
    att = led.attempts(key)
    fails = [
        a
        for a in att
        if a.get("outcome") != "proved"
        and not a.get("free_retry")
        and not (a.get("mode") == "disproof" and a.get("failure") != "false")
    ]
    failures = [a.get("failure") for a in fails]
    if any(a.get("failure") == "false" for a in fails):
        return {"status": "false", "attempts": len(att), "failures": failures}
    if end_rule and any(ends(a) for a in fails):
        return {
            "status": "failed",
            "refused": any(refused_ends(a) for a in fails),
            "attempts": len(att),
            "failures": failures,
        }
    if len(fails) >= attempts:
        return {"status": "failed", "attempts": len(att), "failures": failures}
    return {"status": "open", "attempts": len(att), "failures": failures}


def statuses(led: Ledger, spec: Spec, m: Mapping[str, Any]) -> list[Json]:
    att = limits(spec)[0]
    return [hole_status(led, r, att, True) for r in rows_of(m)]


def rest_status(led: Ledger, m: Mapping[str, Any]) -> RestStatus:
    """The in-place task: proved (its file is in the ledger), failed (a try that was not a free retry), open, or none
    (the outline left nothing in place)."""
    if not m.get("inplace"):
        return "none"
    k = rest_key(dict(m))
    if led.proof(k):
        return "proved"
    att = [a for a in led.attempts(k) if not a.get("free_retry")]
    return "failed" if att else "open"


def rest_attempts(led: Ledger, m: Mapping[str, Any]) -> list[Json]:
    return [a for a in led.attempts(rest_key(dict(m))) if not a.get("free_retry")]


def decide(
    m: Mapping[str, Any], st: list[Json], rest: RestStatus, asm: Json | None, gens: int, retry_asm: bool = False
) -> Json:
    """What the leaf needs next from its newest outline: {"next", "holes": indexes, "progress": (proved, n)}. A failed
    or false step, or a failed in-place try, sends the leaf to a new outline (after `gens` outlines the leaf is done);
    every step proved: the assembly; an assembly ends the leaf, unless it may run again (`retry_asm`)."""
    rows = rows_of(m)
    lem = [(r, s) for r, s in zip(rows, st, strict=False) if r.get("kind") == "lemma"]
    inplace = [r for r in rows if r.get("kind") != "lemma"]
    rest_proved, rest_none = rest == "proved", rest == "none"
    proved = sum(s["status"] == "proved" for _, s in lem) + (len(inplace) if rest_proved else 0)
    prog = (proved, m["n"])
    if asm and retry_asm:
        return {"next": "assemble", "attempt": int(asm.get("attempt") or 1) + 1, "progress": prog, "holes": []}
    if asm:
        return {"next": "done", "outcome": asm.get("outcome"), "progress": prog, "holes": []}
    bad = [int(r["index"]) for r, s in lem if s["status"] in ("false", "failed")]
    if rest == "failed":
        bad += [int(r["index"]) for r in inplace]
    if bad:
        last = int(m["gen"]) >= gens
        return {
            "next": "done" if last else "reskeleton",
            "holes": sorted(bad),
            "outcome": "holes_failed" if last else None,
            "progress": prog,
        }
    if all(s["status"] == "proved" for _, s in lem) and (rest_proved or rest_none):
        return {"next": "assemble", "progress": prog, "holes": []}
    retry = [int(r["index"]) for r, s in lem if s["status"] == "open" and s["attempts"] >= 1]
    return {"next": "retry" if retry else "wait", "holes": retry, "progress": prog}


def next_of(d: Mapping[str, Any]) -> Next:
    """A decision's `next`, checked against the closed set."""
    n = str(d["next"])
    for k in NEXTS:
        if n == k:
            return k
    raise ValueError(f"unknown decision {n!r}")


def makes_tasks(n: Next) -> bool:
    """Whether a decision asks for tasks (the others wait or end the leaf)."""
    match n:
        case "retry" | "start" | "rest" | "assemble" | "asm_repair" | "reskeleton":
            return True
        case "wait" | "done":
            return False
        case _:
            assert_never(n)


# ----------------------------------------------------------------------------- what the steps' tries said


def by_time(atts: list[Json]) -> list[Json]:
    return sorted(atts, key=lambda a: str(a.get("at") or ""))


def claimed_attempt(led: Ledger, row: Mapping[str, Any]) -> Json | None:
    """The newest try of the step whose session ended on the model's claim that the step is false."""
    if row.get("kind") != "lemma" or not row.get("key"):
        return None
    cl = [a for a in led.attempts(str(row["key"])) if a.get("claimed_false") and not a.get("free_retry")]
    return by_time(cl)[-1] if cl else None


def refused_said(led: Ledger, row: Mapping[str, Any], fallback: bool = False) -> str | None:
    """None unless a refused try ended the step; then the newest such try's `said` (its NOTES.md's head), or with
    `fallback` its `said_session` (the model's words from its session), or ""."""
    if row.get("kind") != "lemma":
        return None
    hits = [a for a in led.attempts(str(row["key"])) if refused_ends(a)]
    if not hits:
        return None
    a = by_time(hits)[-1]
    return str(a.get("said") or (a.get("said_session") if fallback else "") or "")[:SAID_MAX]


def said_false(led: Ledger, row: Mapping[str, Any], claims: bool = False) -> bool:
    """The step's task said its step is false (a `FALSE:` note, the falsity cue in its words, or with `claims` a
    session that ended on the claim) without a disproof our check accepted."""
    if claims and claimed_attempt(led, row):
        return True
    return says_false(refused_said(led, row, fallback=True) or "")


def says_false(said: str) -> bool:
    """A task's words say its step is false: a `FALSE:` head, the claim's own line, or the falsity cue."""
    return (
        said.lstrip().upper().startswith("FALSE")
        or "Where it called the step false:" in said
        or bool(FALSE_CUE.search(said))
    )


def false_evidence(led: Ledger, row: Mapping[str, Any]) -> Json:
    """What shows a false step false, from its attempts: `counterexample` (plausible's message) and `disproof` (a
    disproof file our check accepted, with its task), each capped; {} when the ledger has neither."""
    out: Json = {}
    for a in by_time(led.attempts(str(row["key"]))):
        if a.get("failure") != "false":
            continue
        if a.get("counterexample") and "counterexample" not in out:
            out["counterexample"] = str(a["counterexample"])[:COUNTEREXAMPLE_MAX]
        if a.get("disproof_text") and "disproof" not in out:
            out["disproof"] = str(a["disproof_text"])[:DISPROOF_MAX]
            out["disproof_by"] = a.get("task")
    return out


def model_proved(led: Ledger, row: Mapping[str, Any]) -> bool:
    """A step with a proof that is not the pre-pass's (a model's, a reuse of one, a Formalpedia import)."""
    p = led.proof(str(row["key"])) if row.get("kind") == "lemma" and row.get("key") else None
    return p is not None and bool(p) and not str(p.get("by") or "").startswith("prepass:")


# ----------------------------------------------------------------------------- the step pre-check's order


def last_notes(led: Ledger, row: Mapping[str, Any]) -> str | None:
    """What the step's newest try wrote down: its NOTES.md (`notes`, v23 records it on every try that did not end the
    step proved), else what it said when it refused; None when nothing."""
    for a in reversed(by_time(led.attempts(str(row.get("key") or "")))):
        said = a.get("notes") or a.get("said")
        if said:
            return str(said)[:SAID_MAX]
    return None


def flagged(m: Mapping[str, Any]) -> list[int]:
    """The steps the outline's pre-check flagged (false, then doubtful; outline order within each)."""
    pc = obj(obj(m.get("precheck")).get("steps"))
    lemmas = {int(r["index"]) for r in rows_of(m) if r.get("kind") == "lemma"}
    marked = [
        (PRECHECK_RANK[str(v["verdict"])], int(i))
        for i, v in pc.items()
        if obj(v).get("verdict") in PRECHECK_RANK and int(i) in lemmas
    ]
    return [i for _, i in sorted(marked)]


def verdict_of(m: Mapping[str, Any], index: int) -> str | None:
    v = obj(obj(obj(m.get("precheck")).get("steps")).get(str(index))).get("verdict")
    return None if v is None else str(v)


def riskiest(m: Mapping[str, Any], precheck: bool = True) -> tuple[Literal["hole", "rest"], int | None] | None:
    """The step the outline runs first: the step the pre-check flagged first (before the in-place gaps only when it
    was judged false), else the in-place gaps, else the lemma after the outline's first `-- riskiest` line, else None
    (all at once). `precheck=False`: the outline's own choice, the pre-check left out (the public `hole_states` label
    has always shown that one)."""
    if precheck and m.get("precheck"):
        fl = flagged(m)
        if fl and (not m.get("inplace") or verdict_of(m, fl[0]) == "false"):
            return ("hole", fl[0])
    if m.get("inplace"):
        return ("rest", None)
    marks = [i + 1 for i, ln in enumerate(str(m.get("outline") or "").splitlines()) if RISKIEST.search(ln)]
    if not marks:
        return None
    after = [r for r in rows_of(m) if r.get("kind") == "lemma" and int(r.get("line") or 0) > marks[0]]
    return ("hole", int(min(after, key=lambda r: int(r.get("line") or 0))["index"])) if after else None
