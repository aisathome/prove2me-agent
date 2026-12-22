# SPDX-License-Identifier: Apache-2.0
"""One model task's session and rounds on this host: the harness's session in its sandbox, our check as each round's
verdict, our fix message between rounds.

`run_rounds(TaskRun)` runs a prepared task to its end: round 1 (prepare, then the session), then fix rounds in the same
session while our check's verdict is fixable, a round the endpoint consumed run again once, and a round that waited for
the endpoint as long as it may given back (`worker.Pause`). It is idempotent: the state is the task's evidence folder
(`rounds.json`, `run.json`, the watches' files), so the same call continues after a stop. The harness drives it:

- `loop.run_session` runs opencode in the sandbox (`sandbox.container`), in segments, and sends the session's
  messages. `TaskLoopSession` is the harness's `Session` with the task's hooks: a fresh `session.TaskSession` per call
  holds the round-1 watch, the segment wrapper and the texts, and `LivePrompts` hands the harness those texts as they
  are at the moment it reads them (a watch swaps them while a segment runs).
- `rounds.run_rounds` is the round engine: it asks for each round's verdict (`rounds.verdict` in this package) and
  the next round's message (`rounds.feedback`).

What the task's files and the harness's helpers mean to the package's watches and verdicts comes through three small
adapters: `FilesHost` (`watches.Host`: the model's tree and HOME, read without following links), `CheckRules`
(`watches.OutlineRules`: the outline check's size and data rules) and `ResearchRoundHost` (`rounds.RoundHost`: the
harness's measures of a round and the check's helpers). The sandbox's knowledge mount (`data/sandbox/knowledge`:
`p2m-check`, its scan and the playbook) is mounted read-only at ~/knowledge. RULES.md (part "Runtime") gives the
reasons for the rules this module applies.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, assert_never, cast

from aisathome_harness import behaviour as HB
from aisathome_harness import evidence, loop, loop_guard, safefs
from aisathome_harness import rounds as HR
from aisathome_harness import worker as HW
from aisathome_harness.host import Host as HarnessHost
from aisathome_harness.hostgit import TreeGit
from aisathome_harness.lean.toolchain import LeanToolchain
from aisathome_harness.sandbox import container

from prove2me_agent.common import pii
from prove2me_agent.runtime import (
    compactions,
    lean_text,
    meter,
    prepare,
    prompts,
    rounds,
    scaffold,
    session,
    steps,
    watches,
)
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.check import outline as O
from prove2me_agent.runtime.check import scan as S
from prove2me_agent.runtime.holes import budget
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes import record as HRec
from prove2me_agent.runtime.holes import state as HST
from prove2me_agent.runtime.prepare import env_check_error
from prove2me_agent.runtime.prompts import Role
from prove2me_agent.runtime.scaffold import Scaffold
from prove2me_agent.runtime.session import SessionPlan, TaskSession
from prove2me_agent.runtime.spec import Caps

Json = dict[str, Any]
Log = Callable[[str], None]

# the sandbox's knowledge mount (~/knowledge, read-only): p2m-check and its helpers on the model's PATH, the playbook
KNOWLEDGE = Path(__file__).resolve().parent / "data" / "sandbox" / "knowledge"
KNOWLEDGE_NAME = (
    "knowledge-v17"  # the mount's name in a task's trial.json (the research runtime's folder of these files)
)
CHECK_SCRIPT = "bin/p2m-check"
SCAN_SCRIPT = "bin/p2m-scan.awk"
TRIAL_JSON = "trial.json"
CHECK_JSON = "check.json"
SKELETON_JSON = "skeleton.json"
# what a round-1 try moved aside after the endpoint consumed it leaves in place (rounds.json is the engine's own)
KEEP_ON_RETRY = ("leaf.json", TRIAL_JSON, "prepare.log")
# the gateway's answer when its personal-data filter keeps a request from untrusted nodes: the round is not scored
PII_REFUSAL = pii.REFUSAL
PII_REFUSED = "gateway_refused_pii"
# the round's measures: a write to the solution file, and the model's own `p2m-check` runs
SOLUTION_TARGET = "Solutions/Sol_"
SOLUTION_CMD = r"Solutions/Sol_\S*\.lean"
_CHECK_CMD = re.compile(r"\bp2m-check\b")
PROBE_TIMEOUT_S = 600.0  # a probe queues behind another worker's step on a one-slot node, which can reason for minutes
GATEWAY_POLL_S = 300.0


def task_id(lf: Json) -> str:
    """The session's name in its records (run.json `task`, steps.jsonl)."""
    return f"p2m-{lf['id']}"


def sandbox_key(lf: Json) -> str:
    """The sandbox's key on this host: its container, network and volumes are named from it."""
    return f"prove2me/{lf['id']}"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stamp(clock: float) -> str:
    return time.strftime(watches.STAMP, time.localtime(clock))


def _json(path: Path) -> Json | None:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return cast(Json, doc) if isinstance(doc, dict) else None


# ----------------------------------------------------------------------------- the adapters


@dataclass(frozen=True, kw_only=True)
class FilesHost:
    """`watches.Host` over one task's tree and sandbox HOME: files read and written without following a link, a target
    compared with the tree's base snapshot, and the harness's loop guard and model-time rules."""

    tree: Path
    home: Path
    state: Path
    clock: Callable[[], float] = time.time

    def _root(self, root: watches.Root) -> Path:
        match root:
            case "tree":
                return self.tree
            case "home":
                return self.home
            case _:
                assert_never(root)

    def read(self, root: watches.Root, rel: str, limit: int | None = None) -> str | None:
        try:
            if limit is None:
                return safefs.read_text(self._root(root), rel)
            return safefs.read_text(self._root(root), rel, limit=limit)
        except (OSError, ValueError):
            return None

    def exists(self, root: watches.Root, rel: str) -> bool:
        return safefs.exists(self._root(root), rel)

    def write(self, root: watches.Root, rel: str, text: str) -> None:
        safefs.write_text(self._root(root), rel, text)

    def changed(self, targets: Sequence[str]) -> bool:
        # the harness's base snapshot (loop.snapshot_base): True when git cannot tell
        return loop.tree_changed(TreeGit(self.tree, self.state / "git"), list(targets))

    def is_edit(self, command: str) -> bool:
        return loop_guard.is_edit(command)

    def model_time_s(self, events: Path, start: int, now: float) -> float:
        return loop.model_time_s(events, start, now)

    def now(self) -> float:
        return self.clock()


@dataclass(frozen=True, kw_only=True)
class CheckRules:
    """`watches.OutlineRules`: the outline check's own size limits and its rule on data defined as `sorry`."""

    limits: scaffold.Outline

    def over_size(self, text: str) -> bool:
        return O.size(text, self.limits) is not None

    def sorry_in_data(self, text: str) -> bool:
        return bool(O.sorry_defs(text))


def behaviour(raw: Path, start: int, n: int) -> Json:
    """Round n's behaviour: the harness's measures (tool calls, library searches, builds, Lean queries, the first write
    to the solution file, long turns), plus how often the model ran Lean at all (`lean_runs`: its steps with compiler
    time in steps.jsonl) and its own `p2m-check` runs (`checks`)."""
    events, steps = raw / evidence.EVENTS, raw / evidence.STEPS
    b = HB.round_behaviour(events, start, steps, n, target=SOLUTION_TARGET, target_cmd=SOLUTION_CMD)
    runs = checks = 0
    if steps.exists():
        for line in steps.read_text().splitlines():
            try:
                row = rounds.obj(json.loads(line))
            except ValueError:
                continue
            runs += row.get("round") == n and (row.get("build_s") or 0) > 0
    try:
        with open(events, "rb") as fh:
            fh.seek(start)
            lines = fh.read().decode(errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        if '"tool_use"' not in line or "p2m-check" not in line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        cmd = rounds.obj(rounds.obj(rounds.obj(rounds.obj(ev).get("part")).get("state")).get("input")).get("command")
        checks += bool(_CHECK_CMD.search(str(cmd or "")))
    return {**b, "lean_runs": runs, "checks": checks}


@dataclass(frozen=True, kw_only=True)
class ResearchRoundHost:
    """`rounds.RoundHost` for one task: the harness's round rules and measures, and our check's helpers with the task's
    leaf (its offered imports, its statement) and its check workspaces (under `work`/checks, as `Checker.ws`)."""

    lf: Json
    work: Path
    error_lines: int
    clock: Callable[[], float] = time.time

    def classify(self, raw: Path, rm: Json, outcome: str) -> Json:
        c = HR.classify_round(
            raw,
            rm,
            "proved" if outcome == "disproved" else outcome,  # a disproof is the model's result too
            refusal=PII_REFUSAL,
            refused_kind=PII_REFUSED,
            infra_max_steps=HR.INFRA_MAX_STEPS,
        )
        return {
            "unscored": c["unscored"],
            "gateway_errors": c["gateway_errors"],
            "pii_refusals": c["refusals"],
            "round_steps": c["round_steps"],
        }

    def behaviour(self, raw: Path, rm: Json, n: int) -> Json:
        return behaviour(raw, int(rm.get("events_start") or 0), n)

    def scan_lines(self, text: str) -> Json:
        lf = self.lf
        fp = rounds.obj(lf.get("fp")) or None
        return dict(S.scan_lines(text, str(lf.get("preamble") or ""), str(lf.get("formal_statement") or ""), fp))

    def error_count(self, log: str) -> int:
        return HRec.error_count(log) or 0

    def lean_errors(self, log: str, neg: bool) -> list[str]:
        ws = self.work / "checks" / f"{self.lf['id']}{'_neg' if neg else ''}" / "ws"
        return L.lean_errors(log, ws, limit=self.error_lines)

    def env_check_error(self, check: Json) -> bool:
        return env_check_error(check)

    def model_s_from(self, raw: Path, rm: Json, start: int) -> float:
        raw_segs: list[object] = list(rm.get("segments") or [])
        segs: list[Json] = [rounds.obj(s) for s in raw_segs]
        return loop.model_used_s(raw / "events.jsonl", start, segs)

    def now(self) -> float:
        return self.clock()


# ----------------------------------------------------------------------------- the harness's session


class LivePrompts(loop.Prompts):
    """The harness's prompts for one session call, read from the task's session at the moment the harness reads them:
    a watch that swaps the first-edit or the loop text between two segments changes the next message. The harness's
    own texts (the step notes) are its defaults."""

    def __init__(self, task: TaskSession) -> None:  # not the dataclass's: the three texts below are properties
        self._task = task

    @property
    def resume(self) -> str:  # pyright: ignore[reportIncompatibleVariableOverride] - a live field
        return self._task.prompts.resume.text

    @property
    def first_edit(self) -> str:  # pyright: ignore[reportIncompatibleVariableOverride] - a live field
        return self._task.prompts.first_edit.text

    @property
    def loop(self) -> str:  # pyright: ignore[reportIncompatibleVariableOverride] - a live field
        return self._task.prompts.loop


@dataclass(kw_only=True)
class TaskLoopSession(loop.Session):
    """The harness's session with the task's hooks, for one `run_session` call: the round-1 watch and the segment
    wrapper are the task's session's (`task`), and so are the texts (`LivePrompts`). `inner` runs one segment (default:
    the harness's `run_segment` with this session's timing)."""

    task: TaskSession
    inner: session.Segment | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        self.prompts = LivePrompts(self.task)
        self.segment = self.task.segment(self.inner or self.run_segment)

    def run_segment(self, cmd: list[str], raw: Path, left: float, /, **kw: Any) -> Json:
        return loop.run_segment(
            cmd, raw, left, timing=self.timing, before=self.before, stop=self.stop, log=self.say, **kw
        )

    def first_edit_watcher(  # pyright: ignore[reportIncompatibleMethodOverride] - polled by its attributes, as the harness's
        self, events: Path, step: int
    ) -> watches.FirstEditWatch:
        return self.task.first_edit_watcher(events, step)


# ----------------------------------------------------------------------------- one task


@dataclass(frozen=True, kw_only=True)
class TaskRun:
    """One prepared model task: its spec and run leaf (`lf`, leaf.json's record with its imports for this run), the
    first prompt (`prompt(steps, minutes)`), the scaffold and role, its folders (evidence `raw`, the model's `tree` and
    `home`, the host-only `state`, the check workspaces' `work`), the endpoint and the headers of every model request,
    the sandbox's image, Lean toolchain and host limits, and the task's stages: `prepare` (a fresh tree, HOME and
    state; may raise prepare.EnvStop), `check(at)` (our check of the tree as it is in round `at`:
    check.outline.check_round), and
    `env_stop(detail)` (the state of a task stopped before the model). `probe` says whether the endpoint answers, `room`
    runs before each fix round (the task's checkpoint)."""

    spec: T.ModelRun
    lf: Json
    prompt: Callable[[int, int], str]
    sc: Scaffold
    role: Role
    raw: Path
    tree: Path
    home: Path
    state: Path
    work: Path
    base_url: str
    key_file: Path
    model: str
    headers: dict[str, str]
    image: str
    toolchain: LeanToolchain
    host: HarnessHost
    prepare: Callable[[], None]
    check: Callable[[X.RoundAt], Json]
    env_stop: Callable[[str], Json]
    probe: Callable[[], bool] | None
    room: Callable[[], object] | None
    log: Log


def caps_of(spec: T.ModelRun) -> Caps:
    """The spec's round caps."""
    c = spec["caps"]
    return Caps(
        steps=c["steps"],
        minutes=c["minutes"],
        fix_rounds=c["fix_rounds"],
        fix_steps=c["fix_steps"],
        fix_minutes=c["fix_minutes"],
    )


def round_plan(t: TaskRun) -> rounds.RoundPlan:
    """The task's fix rounds (rounds.round_plan); a funded task's (the spec's `reserve_min`) fitted to its reserve, with
    no retry of a round the endpoint consumed (rounds.funded_plan, which the budget table reads too)."""
    return rounds.funded_plan(t.sc, caps_of(t.spec), t.role, t.spec.get("reserve_min"))  # optional by design


def seed_text(lf: Json, raw: Path) -> str | None:
    """The file the task starts from: an in-place task's seed, else the verified skeleton prepare seeded
    (skeleton.json), else None."""
    if lf.get("seed_text"):
        return str(lf["seed_text"])
    try:
        sk = _json(raw / SKELETON_JSON) or {}
        if not sk.get("seeded"):
            return None
        return lean_text.skeleton(str(lf.get("preamble") or ""), str(lf.get("formal_statement") or ""), sk["form"])
    except (KeyError, ValueError):
        return None


def session_plan(t: TaskRun) -> SessionPlan:
    """The session's plan for this call (after prepare: the seeded file is part of it). A hole task whose statement was
    claimed false before (the leaf's `v15_claim_exit` false) gets no claimed-false exit."""
    return session.plan(
        t.sc,
        role=t.role,
        slug=str(t.lf["slug"]),
        claim_exit=t.lf.get("v15_claim_exit") is not False,
        seed_text=seed_text(t.lf, t.raw),
        thinking_budget=t.spec["thinking_budget"],
        preserve_thinking=preserve_thinking(t.spec),
    )


def preserve_thinking(spec: T.ModelRun) -> bool:
    """The spec's bench arm that keeps earlier turns' thinking in the prompt (optional by design: off when absent)."""
    return spec.get("preserve_thinking") is True


def continuation_caps(t: TaskRun, rec: Json) -> steps.ContinuationCaps | None:
    """v24: the continuation round's caps after round 1 (`rec`): what the task's budget leaves (the leaf's budget rules,
    `holes.budget.full_cap_min`: round 1 and its rounds, or the funded reserve when lower) after round 1's model
    minutes, at most `steps.CONTINUE_MAX_MIN`; None under the reserve's smallest task."""
    caps = caps_of(t.spec)
    return steps.continuation_caps(
        budget.full_cap_min(t.spec),
        float(rec.get("model_min") or 0),
        caps.steps,
        caps.minutes,
        float(t.sc.reserve_min_task_min),
    )


def recipe(t: TaskRun, plan: SessionPlan) -> container.Recipe:
    """The sandbox's recipe: the image, the knowledge mount, the hosts it cannot reach, the toolchain's mounts and
    build slots, the session's PATH entries and environment, opencode 2.4's environment, and the forwarder's hold after
    a preemption."""
    rp = plan.recipe
    r = container.Recipe(image=t.image, knowledge=KNOWLEDGE, sinkhole=list(rp.sinkhole)).merged(
        **t.toolchain.recipe_parts(t.tree)
    )
    r = r.merged(path=[f"{container.HOME}/{p}" for p in rp.path_in_home], env=dict(rp.env))
    r = r.merged(env=dict(loop.OPENCODE24_ENV))
    r.hold_preempted = rp.hold_preempted
    return r


def sandbox(t: TaskRun, plan: SessionPlan) -> container.Sandbox:
    return container.Sandbox(
        recipe(t, plan), t.host, sandbox_key(t.lf), t.tree, t.home, t.state, t.base_url, str(t.key_file), t.model
    )


def files_host(t: TaskRun) -> FilesHost:
    return FilesHost(tree=t.tree, home=t.home, state=t.state)


def session_compactions(t: TaskRun) -> Callable[[str], list[compactions.Compaction] | None]:
    """v29: the session's compactions, read live from opencode's database in the task's sandbox HOME without following
    a link (`compactions.from_db`, copied under the task's state folder)."""

    def read(rel: str) -> bytes:
        return safefs.read_bytes(t.home, rel)

    def of(session_id: str) -> list[compactions.Compaction] | None:
        return compactions.from_db(read, session_id, t.state / "compactions")

    return of


def loop_session(t: TaskRun, plan: SessionPlan, sb: object, minutes: int, retry: bool = False) -> TaskLoopSession:
    """The harness's session for one call of a round of `minutes` (model minutes; v28: budget-minutes, the round's
    model-time cap its time backstop, `meter.wall_min`), with a fresh task session (its state lives in the evidence
    folder) holding v28's token cap (`meter.token_cap`; `retry`: the call runs a consumed round again). Its awake
    ceiling is the scaffold's for its model-time cap (`session.awake_ceiling`)."""
    ts = TaskSession(
        plan=plan,
        raw=t.raw,
        host=files_host(t),
        rules=CheckRules(limits=t.sc.outline),
        log=t.log,
        token_cap=meter.token_cap(t.sc, minutes),
        retry=retry,
        compactions=session_compactions(t),
    )
    wall = meter.wall_min(t.sc, minutes)
    tid = task_id(t.lf)
    keep = plan.keep_tokens

    def say(msg: str) -> None:
        t.log(f"[{tid}] {msg}")

    def config_extra(ctx: int) -> Json:
        return loop.opencode24_config(ctx, keep_tokens=keep)

    def meta() -> Json:
        return dict(plan.meta)

    return TaskLoopSession(
        task_id=tid,
        tree=t.tree,
        raw=t.raw,
        home=t.home,
        state=t.state,
        prompt=t.prompt,
        sandbox=sb,
        timing=loop.Timing(preempt_wait_cap_s=plan.preempt_wait_cap_s, awake_ceiling=session.awake_ceiling(t.sc, wall)),
        model_options=dict(plan.model_options),
        first_edit_step=plan.first_edit_step,
        first_edit_targets=list(plan.targets),
        first_edit_again=plan.first_edit_again,
        loop_guard=plan.loop_guard,
        collect=plan.collect,
        meta=meta,
        headers=dict(t.headers) if t.headers else None,
        config_extra=config_extra,
        log=say,
        task=ts,
    )


def write_trial_json(t: TaskRun, rp: rounds.RoundPlan) -> bool:
    """raw/trial.json, once per task: the scaffold's declaration as the task ran it (its model options with the spec's
    thinking budget, the round plan, the spec's index settings), the knowledge mount's name and file hashes, the
    selection, round 1's caps, the start, and the first-edit and resume texts. False when it was there already."""
    f = t.raw / TRIAL_JSON
    if f.exists():
        return False
    caps = caps_of(t.spec)
    slug = str(t.lf["slug"])
    doc: Json = {
        **scaffold.declaration(t.sc.scaffold),
        "model_options": session.model_options(t.sc, t.spec["thinking_budget"], preserve_thinking(t.spec)),
        "fix_rounds": rp.fix_rounds,
        **({"fix_rounds_base": rp.base} if rp.base is not None else {}),
        "fix_steps": rp.fix_steps,
        "fix_minutes": rp.fix_minutes,
        "infra_retry": rp.infra_retry,
        "index": t.spec["index"],
        "outline_min_holes": t.spec["outline_min_holes"],
        "knowledge": KNOWLEDGE_NAME,
        "p2m_check_sha256": _sha256(KNOWLEDGE / CHECK_SCRIPT),
        "p2m_scan_sha256": _sha256(KNOWLEDGE / SCAN_SCRIPT),
        "snapshot": t.spec["selection"],
        "steps": caps.steps,
        "minutes": caps.minutes,
        "started_at": _stamp(time.time()),
        "playbook_sha256": _sha256(KNOWLEDGE / "playbooks" / f"{session.PLAYBOOK}.md"),
        "first_edit_message": prompts.first_edit(t.sc, slug).text,
        "resume_message": prompts.resume(t.sc, "machine_stop").text,
    }
    t.raw.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    return True


def task_facts(t: TaskRun) -> rounds.TaskFacts:
    lf = t.lf
    return rounds.TaskFacts(
        role=t.role,
        slug=str(lf["slug"]),
        preamble=str(lf.get("preamble") or ""),
        offered_imports=bool(rounds.obj(lf.get("fp")).get("imports")),
        repair=bool(lf.get("v13_repair")),
        sorry_fix_stop=t.sc.sorry_fix_stop and t.role in ("hole", "rest") and HST.moderate_hard(t.spec),
    )


def require_opencode(sb: container.Sandbox) -> None:
    """The sandbox's opencode is the scaffold's series, or the task goes back (the image is the host's)."""
    try:
        session.require_opencode(sb.opencode_version())
    except session.SessionError as e:
        raise HW.GiveBack(str(e)) from None


def gateway_probe(base_url: str, key_file: Path, model: str) -> bool:
    """One tiny agent-shaped request to the endpoint: True when it answers."""
    return HR.gateway_probe(base_url, str(key_file), model, PROBE_TIMEOUT_S)


def wait_for_gateway(
    probe: Callable[[], bool], *, poll_s: float = GATEWAY_POLL_S, sleep: Callable[[float], object] = time.sleep
) -> bool:
    """Until the endpoint answers, with no limit: an outage longer than any limit would otherwise end a round the
    outage consumed as `infra` instead of waiting for it."""
    while not probe():
        print(f"gateway does not answer; trying again in {poll_s:.0f} s", flush=True)
        sleep(poll_s)
    return True


@dataclass
class Calls:
    """The engine's callables for one task (Rounds.start, resume, retry, followup, check, feedback)."""

    t: TaskRun
    rp: rounds.RoundPlan
    host: ResearchRoundHost
    facts: rounds.TaskFacts = field(init=False)
    cont: steps.ContinuationCaps | None = field(init=False, default=None)  # v24: set when round 1's message is made

    def __post_init__(self) -> None:
        self.facts = task_facts(self.t)

    def _run(self, minutes: int, steps: int, *, first: bool = False, **kw: Any) -> None:
        t = self.t
        plan = session_plan(t)
        sb = sandbox(t, plan)
        if first:
            require_opencode(sb)
            t.prepare()
            plan = session_plan(t)  # the seeded file is prepare's
        if kw.get("resume"):  # the harness takes a resumed round's caps from its record: so does its token cap
            minutes = meter.recorded_minutes(t.sc, t.raw, minutes)
        ls = loop_session(t, plan, sb, minutes, retry=kw.get("retry") is True)
        loop.run_session(ls, t.base_url, str(t.key_file), t.model, meter.wall_min(t.sc, minutes), steps, **kw)

    def start(self) -> None:
        caps = caps_of(self.t.spec)
        self._run(caps.minutes, caps.steps, first=True)

    def resume(self) -> None:
        caps = caps_of(self.t.spec)
        self._run(caps.minutes, caps.steps, resume=True)

    def retry(self) -> None:
        caps = caps_of(self.t.spec)
        self._run(caps.minutes, caps.steps, resume=True, retry=True)

    def followup(self, msg: str) -> None:
        if self.cont is not None:  # v24: the continuation, at the caps its message names
            self._run(self.cont.minutes, self.cont.steps, followup=msg)
            return
        self._run(self.rp.fix_minutes, self.rp.fix_steps, followup=msg)

    def check(self, rm: Json, n: int) -> Json:
        t = self.t
        # a round that waited for the endpoint as long as it may is not checked: the verdict gives it back first
        # no fix round can follow the plan's last (an outline's plan is the spec's fix rounds, nothing beyond)
        at = X.RoundAt(round=n, last=n >= 1 + self.rp.fix_rounds)
        res = {} if rm.get("preempt_wait_exhausted") else t.check(at)
        try:
            v = rounds.verdict(t.raw, rm, res, n, t.sc, self.host)
        except rounds.Pause as e:
            raise HW.Pause(str(e)) from None
        # a follow-up that made no tool call never ran: a tooling problem, not the model's result
        out = {"round": n, **v.record(), "no_tool_calls": bool(rm.get("followup_no_tool_calls"))}
        if self.rp.continuation and n >= 2:  # v24: the continuation round, at the caps it ran with
            out["continuation"] = {"minutes": rm.get("wall_cap_min"), "steps": rm.get("step_cap")}
        return out

    def feedback(self, rec: Json, n: int, total: int) -> str | None:
        t = self.t
        rp = self.rp
        if rp.continuation and n == 1 and steps.continuation_due(rec):
            cc = continuation_caps(t, rec)
            if cc is None:
                t.log(f"[{t.raw.name}] no continuation: the task's budget has less than a task's minimum left")
                return None
            self.cont = cc
            rp = dataclasses.replace(rp, fix_steps=cc.steps, fix_minutes=cc.minutes)
        if rounds.sorry_stop(t.raw, rec, self.facts, t.sc):
            t.log(f"[{t.raw.name}] no fix round: round {n} left only `sorry` and claims nothing false")
        msg = rounds.feedback(t.raw, rec, n, t.sc, rp, self.facts, self.host)
        return msg.text if msg is not None else None

    def room(self) -> None:
        if self.t.room is not None:
            self.t.room()


def hyp_carried(raw: Path, st: Json) -> bool:
    """v23: the hypothesis carry accepted the outline of the task's last round (raw/outline/hyp_carry.json)."""
    rs: list[object] = list(st.get("rounds") or [])
    last = rs[-1] if rs else None
    return isinstance(last, dict) and X.hyp_accepted(raw / "outline", cast(Json, last).get("round"))


def run_rounds(t: TaskRun) -> Json:
    """The task's rounds to their end (see the module's docstring); returns rounds.json's content, its `final` adjusted
    for a fix round that changed nothing (`no-progress`) and for a verdict our check could not give (`check_error`,
    not scored), and the state `env_stop` makes when prepare found the leaf not compiling here."""
    raw = t.raw
    rp = round_plan(t)
    write_trial_json(t, rp)
    host = ResearchRoundHost(lf=t.lf, work=t.work, error_lines=t.sc.check.error_lines)
    calls = Calls(t=t, rp=rp, host=host)

    def archive(k: int) -> Path:
        return evidence.archive_try(raw, k, keep=(evidence.ROUNDS, *KEEP_ON_RETRY))

    engine = HR.Rounds(
        raw=raw,
        fix_rounds=rp.fix_rounds,
        infra_retry=rp.infra_retry,
        start=calls.start,
        resume=calls.resume,
        retry=calls.retry,
        followup=calls.followup,
        check=calls.check,
        feedback=calls.feedback,
        probe=t.probe,
        room=calls.room if t.room is not None else None,
        wait=wait_for_gateway,
        label=str(t.lf["id"]),
        archive=archive,
    )
    try:
        with loop.task_lock(raw):
            st = HR.run_rounds(engine)
        if rounds.mark_no_progress(st, rp, carried=hyp_carried(raw, st)):
            evidence.save_rounds(raw, st)
            t.log(f"[{raw.name}] no progress in round {st['final']['rounds']}: fix rounds left unused")
    except prepare.EnvStop as e:
        st = t.env_stop(e.detail)
    kind = rounds.unscore_check_error(st, t.role, _json(raw / CHECK_JSON), host)
    if kind is not None:
        evidence.save_rounds(raw, st)
        t.log(f"[{raw.name}] check_error ({kind}): our check failed, not the model; not scored")
    return st
