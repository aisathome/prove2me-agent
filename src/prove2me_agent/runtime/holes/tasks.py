# SPDX-License-Identifier: Apache-2.0
"""The tasks a leaf's decision asks for: each child's spec and its gateway record, with fixed ids so that creating
one twice is harmless (the gateway answers 200 for an id it has).

A child's spec is its parent's (the leaf, the selection, the scaffold, the plan's limits and caps) plus its own
`v5` fields; what one task read from the gateway (`reserve`, `inflight`) or was given for itself (`hole_leaf`, its
reserve) never travels to a child. The gateway record (`kind`, typed fields, labels) is made by the queue's own
function (`TaskRecord`, the runtime's gateway module), so both runtimes post the same records.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any, Protocol, cast

from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.assemble import rest_key
from prove2me_agent.runtime.holes.ledger import Ledger
from prove2me_agent.runtime.holes.state import SpecRole

Json = dict[str, Any]
Spec = T.Spec

SPEC_LEAF_MAX = 48 << 10  # a hole leaf travels in the task's spec below this (the gateway's spec limit is 64 KiB)
FALSE_SHOWN = 3  # false steps whose evidence the next outline's spec carries
REJECTED_KEEP = 12  # earlier outline refusals a new outline's spec carries
REJECTED_MAX = 4000  # the refusal text a new outline's spec carries
CHILD_DROPS = (
    "task",
    "date",
    "worker",
    "v5",
    "hole_leaf",
    "rest_leaf",
    "why",
    "leaf_caps",
    "task_fields",
    "inflight",
    "reserve",
    "reserve_min",
)
HOLE_STATES = "hole_states"  # the public label of an outline's steps
LABEL_MAX = 200  # the gateway's longest label value
LABELS_MAX = 16  # the gateway's most labels
_ARG_OK = re.compile(r"^[A-Za-z0-9_.'?!]{1,80}$")
# what the gateway refuses in a public label (a secret-like or an e-mail-like value), kept wide
_ARG_BAD = re.compile(r"(?i)\b(?:ak|sk|ghp|gho|ghs|ghu|github_pat|xox[abp])[-_]|\bnt-|pc-[0-9a-f]|AKIA|bearer|BEGIN|@")


class TaskRecord(Protocol):
    """The gateway record of a model task (`create`'s body): the runtime gateway module's `task_record`."""

    def __call__(
        self,
        spec: Json,
        tid: str,
        title: str,
        order: int,
        role: SpecRole,
        *,
        gen: int | None = None,
        parent: str | None = None,
        needs: Iterable[str] = (),
        retry_of: str | None = None,
        replaces: str | None = None,
        hole_key: str | None = None,
        hole_index: int | None = None,
    ) -> Json: ...


def child_spec(spec: Spec, role: SpecRole, task: str, **v5: Any) -> Json:
    """A child task's spec: the parent's without its own fields (CHILD_DROPS), the leaf's caps (`leaf_caps` when a
    hole task's caps differ), its role and its `v5` fields. A hole task with the plan's `hole_fix_rounds` gets those
    fix rounds and keeps the leaf's caps in `leaf_caps`."""
    base: Json = {k: v for k, v in spec.items() if k not in CHILD_DROPS}
    caps = spec.get("leaf_caps") or spec["caps"]
    base["caps"] = caps
    fix_rounds = spec.get("hole_fix_rounds")
    if role == "hole" and fix_rounds is not None:
        base.update(leaf_caps=caps, caps={**ST.obj(caps), "fix_rounds": int(fix_rounds)})
    return {**base, "v5": {"role": role, "task": task, **v5}}


def _tried(led: Ledger, key: str, tid: str) -> bool:
    """A task of that id recorded an attempt on the step (so a retry may name it as retry_of)."""
    return any(a.get("task") == tid for a in led.attempts(key))


def _try_no(t: str, base: str) -> int:
    return int(t.rsplit("-a", 1)[1]) if t != base else 1


def asm_needs(m: Mapping[str, Any], led: Ledger, skel: str) -> list[str]:
    """The assembly's needs: the newest try of each step's task in this outline that the ledger has an attempt of
    (a step closed by the pre-pass, an import or a reuse has none), and the in-place task when there is one."""
    out: list[str] = []
    for r in ST.rows_of(m):
        if r.get("kind") != "lemma":
            continue
        base = ST.hole_task_id(skel, int(r["index"]))
        mine = [
            str(a.get("task"))
            for a in led.attempts(str(r["key"]))
            if a.get("task") == base or str(a.get("task") or "").startswith(base + "-a")
        ]
        if mine:
            out.append(max(mine, key=lambda t: _try_no(t, base)))
    if m.get("inplace"):
        rest = f"{skel}-rest"
        mine = [
            str(a.get("task"))
            for a in led.attempts(rest_key(dict(m)))
            if str(a.get("task") or "").startswith(rest + "-a")
        ]
        out.append(max(mine, key=lambda t: int(t.rsplit("-a", 1)[1])) if mine else rest)
    return out


def child_order(spec: Spec, order: int) -> int:
    """v24 (`depth_first`): a leaf's follow-up task is claimed at its trial's band (the spec's `band`), before every
    leaf's first task (band + 1 + the block's order), so a started leaf finishes before new ones start; else its
    parent's order."""
    if not ST.scaffold_of(spec).depth_first:
        return order
    return asm_order(spec, order)


def step_rows(spec: Spec, m: Mapping[str, Any], rows: list[Json]) -> list[Json]:
    """The steps in the order a decision creates (and funds) their tasks: the pre-check's flagged steps first (v23),
    then by the scaffold's `step_order`: the outline's, or (v24) the riskiest step, then the shortest statement."""
    rank = {i: k for k, i in enumerate(ST.flagged(m))} if m.get("precheck") else {}
    match ST.scaffold_of(spec).step_order:
        case "outline":
            if rank:
                rows = sorted(rows, key=lambda r: (rank.get(int(r["index"]), len(rank)), int(r["index"])))
            return rows
        case "shortest":
            rk = ST.riskiest(m)
            first = rk[1] if rk and rk[0] == "hole" else None

            def key(r: Json) -> tuple[int, bool, int, int]:
                i = int(r["index"])
                return rank.get(i, len(rank)), i != first, len(str(r.get("sig") or "")), i

            return sorted(rows, key=key)


def asm_order(spec: Spec, order: int) -> int:
    """An assembly is claimed first within its trial's band (the spec's `band`), else at its parent's order."""
    b = spec.get("band")
    return b if isinstance(b, int) and not isinstance(b, bool) else order


def disproof_due(spec: Spec, led: Ledger, row: Mapping[str, Any]) -> Json | None:
    """The step's next task is a short disproof attempt (`disproof_after_refusal`'s caps) when its newest try ended
    `refused` and it has had no disproof attempt yet; None otherwise."""
    cfg = ST.scaffold_of(spec).disproof_after_refusal
    att = sorted(led.attempts(str(row["key"])), key=lambda a: (int(a.get("attempt") or 0), str(a.get("at") or "")))
    if any(a.get("mode") == "disproof" for a in att):
        return None
    tries = [a for a in att if not a.get("free_retry")]
    return {"steps": cfg.steps, "minutes": cfg.minutes} if tries and tries[-1].get("outcome") == "refused" else None


def next_tasks(
    spec: Spec, m: Mapping[str, Any], d: Mapping[str, Any], led: Ledger, order: int, rec: TaskRecord
) -> list[Json]:
    """The tasks a decision asks for (idempotent ids)."""
    gen = int(m["gen"])
    skel = ST.skel_id(spec, gen)
    att_max = ST.limits(spec)[0]
    out: list[Json] = []
    order = child_order(spec, order)
    rows = step_rows(spec, m, ST.rows_of(m))  # equal orders: the oldest is claimed first
    n = ST.next_of(d)
    holes = set(ST.ints(d.get("holes")))
    if n in ("retry", "start"):
        for r in rows:
            if r.get("kind") != "lemma" or int(r["index"]) not in holes:
                continue
            idx, key = int(r["index"]), str(r["key"])
            att = int(ST.hole_status(led, r, att_max, True).get("attempts", 0)) + 1
            tid = ST.hole_task_id(skel, idx, att)
            probe = None if d.get("almost") else disproof_due(spec, led, r)
            extra: Json = {"mode": "disproof"} if probe else {}
            if ST.claimed_attempt(led, r):  # the claimed-false exit once per statement
                extra["claim_exit"] = False
            ab = ST.obj(ST.obj(d.get("ab")).get(str(idx)))
            arm = ab.get("arm")
            if arm == "B" and not probe:  # v23: the second try's arm B starts from the first try's file and notes
                extra.update(arm="B", seed_last=True, **({"seed_from": ab["from"]} if ab.get("from") else {}))
            cs = child_spec(spec, "hole", tid, gen=gen, index=idx, attempt=att, key=key, parent=skel, **extra)
            if probe:  # its own small caps, no fix round; its children get the leaf's
                cs.update(
                    leaf_caps=cs.get("leaf_caps") or cs["caps"],
                    caps={**ST.obj(cs["caps"]), "steps": probe["steps"], "minutes": probe["minutes"], "fix_rounds": 0},
                )
            elif arm == "B":
                ab_caps(spec, cs)
            if len(json.dumps(r["leaf"], ensure_ascii=False).encode()) < SPEC_LEAF_MAX:
                cs["hole_leaf"] = r["leaf"]  # else the worker reads it from the ledger's statement.json
            prev = ST.hole_task_id(skel, idx, att - 1) if att > 1 else None
            title = f"prove2me {spec['trial']} {m['leaf']} g{gen} hole {idx + 1}/{m['n']}" + (
                " disproof attempt" if probe else ""
            )
            out.append(
                rec(
                    cs,
                    tid,
                    title,
                    order,
                    "hole",
                    gen=gen,
                    parent=skel,
                    hole_key=key,
                    hole_index=idx,
                    retry_of=prev if prev and _tried(led, key, prev) else None,
                )
            )
    if n == "rest" or d.get("rest_attempt"):
        att = int(d.get("rest_attempt") or d.get("attempt") or 1)
        tid = f"{skel}-rest" + (f"-a{att}" if att > 1 else "")
        extra = {"attempt": att} if att > 1 else {}
        if d.get("almost"):
            extra["seed_last"] = True
        cs = child_spec(spec, "rest", tid, gen=gen, parent=skel, key=rest_key(dict(m)), **extra)
        title = f"prove2me {spec['trial']} {m['leaf']} g{gen} in-place holes" + (f" (try {att})" if att > 1 else "")
        retry = (f"{skel}-rest" + (f"-a{att - 1}" if att > 2 else "")) if att > 1 else None
        out.append(rec(cs, tid, title, order, "rest", gen=gen, parent=skel, retry_of=retry))
    if n == "assemble":
        att = int(d.get("attempt") or 1)
        tid = f"{skel}-asm" + (f"-a{att}" if att > 1 else "")
        cs = child_spec(spec, "asm", tid, gen=gen, parent=skel, attempt=att)
        title = f"prove2me {spec['trial']} {m['leaf']} g{gen} assembly" + (f" (try {att})" if att > 1 else "")
        retry = (f"{skel}-asm" + (f"-a{att - 1}" if att > 2 else "")) if att > 1 else None
        out.append(
            rec(
                cs,
                tid,
                title,
                asm_order(spec, order),
                "asm",
                gen=gen,
                parent=skel,
                needs=asm_needs(m, led, skel),
                retry_of=retry,
            )
        )
    if n == "asm_repair":
        out.append(asm_repair_task(spec, m, ST.obj(d.get("asm_repair")), led, skel, order, rec))
    if n == "reskeleton":
        out.append(reskeleton_task(spec, m, d, led, order, rec))
    return with_hole_states(out, spec, m)


def ab_caps(spec: Spec, cs: Json) -> None:
    """v23: a second try's task (either arm) gets `second_try.minutes` in one round, no fix round; its children start
    from the leaf's caps again (`leaf_caps`)."""
    minutes = ST.scaffold_of(spec).second_try.minutes
    assert minutes is not None
    cs.update(
        leaf_caps=cs.get("leaf_caps") or cs["caps"],
        caps={**ST.obj(cs["caps"]), "minutes": int(minutes), "fix_rounds": 0},
    )


def failed_steps(spec: Spec, m: Mapping[str, Any], d: Mapping[str, Any], led: Ledger) -> list[Json]:
    """The steps a new outline is told about: each blocking step's statement and goal, why it blocks (failed,
    refused with what its task said, claimed false with the claim, restate, false with its evidence)."""
    att_max = ST.limits(spec)[0]
    holes = set(ST.ints(d.get("holes")))
    rows = ST.rows_of(m)
    by_index = {int(r["index"]): r for r in rows}
    failed: list[Json] = [
        {
            "index": r["index"],
            "sig": r.get("sig"),
            "goal": r.get("goal"),
            "why": ST.hole_status(led, r, att_max, True).get("status"),
        }
        for r in rows
        if int(r["index"]) in holes
    ]
    for f in failed:  # a refused step, with what its task's NOTES.md said
        said = ST.refused_said(led, by_index[int(f["index"])], fallback=True)
        if said is not None and f["why"] == "failed":  # a false step keeps "false" and its evidence
            f.update(why="refused", **({"said": said} if said else {}))
    for f in failed:  # a step whose task ended on its claim that it is false
        ca = ST.claimed_attempt(led, by_index[int(f["index"])])
        if ca and f["why"] in ("failed", "refused"):
            cf = ST.obj(ca.get("claimed_false"))
            f.update(why="claimed_false", claim=cf.get("claim"), counterexample=cf.get("counterexample"))
    pc = ST.obj(d.get("precheck"))
    for f in failed:  # v23: a step the pre-check flagged, with its reason (`precheck_patch`)
        flag = ST.obj(pc.get(str(f["index"])))
        if flag:
            f.update(why=f"precheck_{flag['verdict']}", said=flag["why"])
    for f in failed:  # v23: the step the second try's arm A cuts into smaller lemmas, with its try's notes
        if int(f["index"]) in set(ST.ints(ST.obj(d.get("repair")).get("split"))):
            notes = ST.last_notes(led, by_index[int(f["index"])])
            f.update(why="split", **({"said": notes} if notes else {}))
    rs = ST.obj(d.get("restate"))
    if rs:  # a proved step whose statement must change (the assembly repair said so)
        for f in failed:
            if f["index"] == rs["index"]:
                f.update(why="restate", **({"said": rs["said"]} if rs.get("said") else {}))
    shown = 0
    for f in failed:  # why a false step is false
        if f["why"] != "false" or shown >= FALSE_SHOWN:
            continue
        f.update(ST.false_evidence(led, by_index[int(f["index"])]))
        shown += 1
    return failed


def reskeleton_task(
    spec: Spec, m: Mapping[str, Any], d: Mapping[str, Any], led: Ledger, order: int, rec: TaskRecord
) -> Json:
    """The leaf's next outline: a repair of this one (`repair`: its text the seed), or a new outline (its repairs count
    from 0 again). It replaces this outline and has no parent."""
    g = int(m["gen"]) + 1
    tid = ST.skel_id(spec, g)
    failed = failed_steps(spec, m, d, led)
    repair = ST.obj(d.get("repair"))
    if repair:
        sp = cast(
            Spec,
            {
                **spec,
                "repair_gens": int(spec.get("repair_gens") or 0) + 1,
                "repair_depth": repair["depth"],
            },
        )
        extra: Json = {"repair": d["repair"]}
    else:
        sp, extra = cast(Spec, {**spec, "repair_depth": 0}), {}
    cs = child_spec(sp, "skeleton", tid, gen=g, parent=m["task"], failed=failed, **extra)
    if repair.get("split"):  # v23: the second try's arm A, capped as arm B is
        ab_caps(spec, cs)
    elif repair:
        repair_caps(spec, cs)
    title = f"prove2me {spec['trial']} {m['leaf']} {'repair' if extra else 'skeleton'} {g}"
    return rec(cs, tid, title, child_order(spec, order), "skeleton", gen=g, replaces=str(m["task"]))


def repair_caps(spec: Spec, cs: Json) -> None:
    """v24 (`outline_cap`): a repair outline's round 1 at most `repair_min`, its fix rounds at most the first
    outline's; its children start from the leaf's caps again (`leaf_caps`). Unchanged without `outline_cap`."""
    oc = ST.scaffold_of(spec).outline_cap
    if oc is not None:
        cs.update(leaf_caps=cs.get("leaf_caps") or cs["caps"], caps=oc.cut(ST.obj(cs["caps"]), oc.repair_min))


def first_outline_caps(spec: Spec, cs: Json) -> None:
    """v24 (`outline_cap`): a new first outline (one written again after an outline that was not accepted) gets the
    first outline's caps, as the poster gives the leaf's first; its children start from the leaf's caps."""
    oc = ST.scaffold_of(spec).outline_cap
    if oc is not None:
        cs.update(leaf_caps=cs.get("leaf_caps") or cs["caps"], caps=oc.cut(ST.obj(cs["caps"]), oc.first_min))


def skeleton_retry(
    spec: T.ModelRun,
    order: int,
    why: str,
    rec: TaskRecord,
    rejected: Mapping[str, Any] | None = None,
    free: bool = False,
    history: list[Json] | None = None,
) -> list[Json]:
    """An outline task that wrote no accepted outline gets a new outline while the plan's `skeletons` allow, told why
    (`rejected`'s text, else `why`), with the steps that failed before it and every earlier try's refusal
    (`rejected_history`, this task's own last). `free`: the gateway consumed the outline, so the new one does not count
    (once per leaf)."""
    v5 = ST.obj(spec.get("v5"))
    sp = cast(T.ModelRun, dict(spec))
    if free and not int(spec.get("free_gens") or 0):
        sp = cast(T.ModelRun, {**spec, "free_gens": 1})
    gen, gens = int(v5.get("gen") or 1), ST.limits(sp)[1]
    if gen >= gens:
        return []
    g = gen + 1
    tid = ST.skel_id(sp, g)
    text = str(ST.obj(rejected).get("text") or why)
    sp = cast(T.ModelRun, {**sp, "repair_depth": 0})  # never a repair of a repair that failed to start
    failed = ST.items(v5.get("failed"))
    rows = ST.items(v5.get("rejected_history")) + list(history or [])
    hist = [
        {k: ST.obj(r).get(k) for k in ("gen", "round", "outcome", "text") if ST.obj(r).get(k) is not None} for r in rows
    ][-REJECTED_KEEP:]
    cs = child_spec(
        sp,
        "skeleton",
        tid,
        gen=g,
        parent=sp["task"],
        failed=failed,
        rejected=text[:REJECTED_MAX],
        rejected_history=hist,
    )
    first_outline_caps(sp, cs)
    return [
        rec(
            cs,
            tid,
            f"prove2me {sp['trial']} {sp['leaf']} skeleton {g}",
            child_order(sp, order),
            "skeleton",
            gen=g,
            replaces=str(sp["task"]),
        )
    ]


def rest_retry(spec: Spec, led: Ledger, order: int, rec: TaskRecord) -> list[Json]:
    """The in-place task again (`-rest-a<n>`) after a free retry of our check's failure; [] without its manifest."""
    m = ST.manifest_of(led, spec, ST.obj(spec.get("v5")).get("gen"))
    if not m:
        return []
    return next_tasks(spec, m, {"next": "rest", "attempt": len(led.attempts(rest_key(m))) + 1}, led, order, rec)


def asm_repair_task(
    spec: Spec, m: Mapping[str, Any], ar: Mapping[str, Any], led: Ledger, skel: str, order: int, rec: TaskRecord
) -> Json:
    """The assembly repair as an in-place task (gateway role `rest`), numbered on from the in-place task's tries, its
    attempts under asm_repair_key, its caps `asm_repair`'s (one round, no fix round), label `repair` = assembly."""
    cfg = ST.scaffold_of(spec).asm_repair
    gen = int(m["gen"])
    att = (len(led.attempts(rest_key(dict(m)))) if m.get("inplace") else 0) + int(ar.get("n") or 1)
    tid = f"{skel}-rest" + (f"-a{att}" if att > 1 else "")
    extra: Json = {"attempt": att} if att > 1 else {}
    cs = child_spec(
        spec,
        "rest",
        tid,
        gen=gen,
        parent=skel,
        key=ST.asm_repair_key(m),
        **extra,
        asm_repair={"try": ar["try"], "from": ar["from"]},
    )
    cs["caps"] = {**ST.obj(cs["caps"]), "steps": cfg.steps, "minutes": cfg.minutes, "fix_rounds": 0}
    cs["leaf_caps"] = cs.get("leaf_caps") or spec.get("leaf_caps") or spec["caps"]
    title = f"prove2me {spec['trial']} {m['leaf']} g{gen} assembly repair (try {ar['try']})"
    return rec(cs, tid, title, order, "rest", gen=gen, parent=skel)


# ----------------------------------------------------------------------------- the outline's steps, public


def _arg(s: object) -> str | None:
    t = str(s or "")
    return t if _ARG_OK.match(t) and not _ARG_BAD.search(t) else None


def hole_states(m: Mapping[str, Any], beside: bool = False) -> str | None:
    """The outline's steps in one public label, `<step>=<state>` from the manifest alone (so every task of the outline
    carries the same value and a create stays idempotent): task, wait:<k> (held back behind step k, the riskiest;
    wait:inplace behind the in-place task), busy (an earlier outline's task works on the same statement),
    prepass:<tactic>, known:<name> (an imported Formalpedia theorem), reused, false, inplace. Only names and short
    words; a name that is not a plain identifier is left out, and None when it does not fit in a label. `beside`
    (`lemmas_beside_inplace`, v23): no step waits behind the in-place task."""
    rows = sorted(ST.rows_of(m), key=lambda r: int(r.get("index") or 0))
    if not rows:
        return None
    rk = ST.riskiest(m, precheck=False)  # the label shows the outline's own riskiest step
    open_ = [int(r["index"]) for r in rows if r.get("kind") == "lemma" and r.get("status") == "open"]
    kept = set(ST.items(m.get("kept_running")))
    wait = None
    if rk and rk[0] == "rest" and open_ and not beside:  # dispatch: ok (no riskiest step, or none held: none waits)
        wait = "inplace"
    elif rk and rk[0] == "hole" and rk[1] in open_ and len(open_) > 1:
        wait = str(int(rk[1] or 0) + 1)
    out: list[list[Any]] = []
    for r in rows:
        st = "task"
        if r.get("kind") != "lemma":
            st = "inplace"
        elif r.get("status") == "false":
            st = "false"
        elif r.get("status") == "proved":
            src = str(r.get("reused") or "")
            by = src if src.startswith(("prepass:", "formalpedia:")) else str(r.get("by") or "")
            if by.startswith("formalpedia:"):
                st = "known" + (f":{a}" if (a := _arg(by.split(":", 1)[1])) else "")
            elif by.startswith("prepass:"):
                st = "prepass" + (f":{a}" if (a := _arg(by.split(":", 1)[1])) else "")
            else:
                st = "reused"
        elif r.get("key") in kept:
            st = "busy"
        elif wait and rk and not (rk[0] == "hole" and r["index"] == rk[1]):
            st = f"wait:{wait}"
        out.append([int(r["index"]) + 1, st])

    def text() -> str:
        return " ".join(f"{n}={s}" for n, s in out)

    while len(text().encode()) > LABEL_MAX:
        named = [x for x in out if ":" in x[1] and not x[1].startswith("wait:")]
        if not named:
            return None
        x = max(named, key=lambda x: len(x[1]))
        x[1] = x[1].split(":", 1)[0]
    return text()


def with_hole_states(tasks: list[Json], spec: Spec, m: Mapping[str, Any]) -> list[Json]:
    """Every task of the outline `m` (its steps' tries, the in-place task, the assembly; not a next outline) gets the
    outline's `hole_states` label."""
    v: str | None = None
    for t in tasks:
        labels = ST.obj(t.get("labels"))
        if not isinstance(t.get("labels"), dict):
            continue
        if labels.get("outline") != str(int(m["gen"])) or len(labels) >= LABELS_MAX:
            continue
        v = v or hole_states(m, ST.scaffold_of(spec).lemmas_beside_inplace)
        if not v:
            return tasks
        labels[HOLE_STATES] = v
    return tasks


# ----------------------------------------------------------------------------- what earlier outlines found


def offered(
    led: Ledger, spec: Spec, leaf: str, carry: bool = False, skip_sigs: Iterable[str] = (), cap: int = 12
) -> Json:
    """What the leaf's earlier outlines found, for a new outline's prompt, offered and never required: {"proved":
    steps with a model's proof (or a reuse of one; not the pre-pass's), "false": steps disproved or said false, with
    their evidence, "notes": the reports of steps not proved}. This trial's outlines first, then (`carry`) every other
    trial's of the same leaf. Each list holds at most `cap` statements; `skip_sigs` (the steps of the `failed` list,
    shown there already) are left out of "false" and "notes"."""
    trial = str(spec["trial"])
    trials = [trial] + ([t for t in led.trials() if t != trial] if carry else [])
    skip = set(skip_sigs)
    out: Json = {"proved": [], "false": [], "notes": []}
    seen: set[tuple[str, str]] = set()
    for t in trials:
        for mm in led.manifests(t, leaf):
            for r in ST.rows_of(mm):
                if r.get("kind") != "lemma" or not r.get("sig") or not r.get("key"):
                    continue
                sig = str(r["sig"])
                at = "this trial" if t == trial else "trial " + t
                where = f"{at}, outline {mm.get('gen')}, step {int(r['index']) + 1}"
                if ST.model_proved(led, r):
                    if ("p", sig) not in seen and len(out["proved"]) < cap:
                        seen.add(("p", sig))
                        out["proved"].append({"sig": r["sig"], "where": where})
                    continue
                if sig in skip:
                    continue
                if ST.hole_status(led, r, 99)["status"] == "false" or ST.said_false(led, r):
                    if ("f", sig) not in seen and len(out["false"]) < cap:
                        seen.add(("f", sig))
                        out["false"].append({"sig": r["sig"], "where": where, **ST.false_evidence(led, r)})
                    continue
                said = ST.refused_said(led, r, fallback=True)
                if said and ("n", sig) not in seen and len(out["notes"]) < cap:
                    seen.add(("n", sig))
                    out["notes"].append({"sig": r["sig"], "where": where, "said": said})
    return out
