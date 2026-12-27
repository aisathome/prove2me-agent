# SPDX-License-Identifier: Apache-2.0
"""The stages of a prove2me task on this runner: what `task.run_task` calls, made from the package's modules.

`RunnerStages` implements `task.Stages`. Each method is a short join of the modules that do the work:

- the leaf: `leaf` (the selection's leaf, under the task's name, with what its role adds from the hole ledger; a leaf
  that pins platform imports goes back to the queue), `leaf_imports`, `pii_hits`;
- the statement index (`statement_index`): `index_commit`, `index_leaf` (the gate and the leaf's Formalpedia part);
- the Lean environment (`lean_env`): `warm`, `relink`, `remove`, and the check every stage runs (`check.verdict`,
  `check.outline`) on Lean in this host's jail, with the task's definitions from its selection's mirror;
- the session (`runner`, `prepare`): `wait_for_gateway`, `run_rounds` (prepare, the harness's session in its
  sandbox, our check as each round's verdict), `drop_sandbox`, `stop_sandbox`;
- the holes (`holes.after`): `closed_hole`, `after_run` (with the step pre-check through the task's endpoint),
  `assemble`, on a `World` of the ledger, the gateway's queue, its task record and the model capacity;
- the records (`leafrow`): `leaf_row`, `outline_cost`; and `recheck`, our full check again before a submit.

`RunnerStages.from_env` builds it from the configuration; the tests build it with a fake Lean, a fake host and the
gateway fake (tests/unit/test_runtime_stages.py runs one leaf from its outline to the submit task through it).
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, assert_never

from aisathome_harness import loop_guard
from aisathome_harness import slotgate as SG
from aisathome_harness.host import Host as HarnessHost
from aisathome_harness.lean.toolchain import LeanToolchain
from aisathome_harness.sandbox import container

from prove2me_agent.runtime import config, leafrow, lean_env, prepare, prompts, release, runner
from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import index as PI
from prove2me_agent.runtime import leaf as LF
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime import statement_index as SI
from prove2me_agent.runtime import store as S
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.check import outline as O
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.holes import after as HA
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes import ledger as HL
from prove2me_agent.runtime.holes import precheck as PC
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as HT
from prove2me_agent.runtime.scaffold import Scaffold
from prove2me_agent.runtime.task import Endpoint

Json = dict[str, Any]
Log = Callable[[str], None]

# the round-1 caps the PII screen renders the first prompt with (the screen looks at its text, not at the caps)
PII_STEPS, PII_MINUTES = 30, 30
LOCAL_LEDGER = "holes-local"  # the hole ledger's folder under the work folder on a host without a store


class LeanEnv(prepare.Host, Protocol):
    """What the stages need from this host's Lean environment (`lean_env.LeanHost`): prepare's shell, fresh
    workspaces and state removal, and a restored tree's packages linked again."""

    def relink(self, tree: Path) -> None: ...


class TaskSandbox(Protocol):
    """A task's sandbox as cleanup and checkpoints see it (the harness's `container.Sandbox`)."""

    def drop(self) -> None: ...

    def stop(self) -> None: ...


def _queue(q: G.Queue) -> B.Queue:
    """The gateway's queue as the holes read it (the type checker holds the two to each other)."""
    return q


RECORD: HT.TaskRecord = G.task_record  # the holes' task record is the gateway's


@dataclass(frozen=True, kw_only=True)
class RunnerStages:
    """`task.Stages` on this runner (the module's docstring). Each task runs the scaffold its spec names
    (`scaffold`). `lean_of(mirror)` is the check's Lean for a task whose definitions are in `mirror`;
    `sandbox_of(lf, tree, home, state)` the task's sandbox for cleanup; `ask_of(endpoint, spec)` the step pre-check's
    model call for the task of `spec`; `probe_of(endpoint)` the endpoint's probe. `index_path` is None on a host
    without the model worker's part of the configuration (the submit worker: its recheck reads no index)."""

    env: Mapping[str, str]
    work: Path
    lean_env: LeanEnv
    lean_of: Callable[[Path], L.Lean]
    warm_mathlib: Callable[[Log], object]
    ledger_store: HL.Store
    index_path: Path | None
    image: str
    toolchain: LeanToolchain
    harness_host: HarnessHost
    sandbox_of: Callable[[Json, Path, Path, Path], TaskSandbox]
    ask_of: Callable[[Endpoint, T.ModelRun], PC.Ask]
    probe_of: Callable[[Endpoint], Callable[[], bool]]
    export_get: SI.Get | None = None  # the Formalpedia export's fetch (None: the public repository)
    check_direct: bool = False  # the sandbox's `p2m-check` builds without Lake's walk (config, P2M_CHECK_DIRECT)
    log: Log = print
    _ctx: dict[str, SI.Ctx | None] = field(default_factory=dict[str, "SI.Ctx | None"])

    # ------------------------------------------------------------------------- built from the configuration

    @staticmethod
    def from_env(env: Mapping[str, str], log: Log = print, *, submit: bool = False) -> RunnerStages:
        """The stages of this runner's configuration (config.ConfigError when a part is missing or malformed). A
        submit task's child (`submit`) reads no lane part: its recheck needs the host's Lean only, not an index."""
        host = config.host(env)
        index_path = None if submit else config.lanes(env).statement_index
        lh = lean_env.LeanHost.from_env(env)
        work = host.work

        def fp_writer(ws: Path, fp: Json) -> list[str]:
            return SI.write_ws(ws, fp, work)

        def lean_of(mirror: Path) -> L.Lean:
            return lean_env.HarnessLean(lh=lh, mirror=mirror, fp_writer=fp_writer)

        def warm(say: Log) -> object:
            return lean_env.warm_mathlib(lh, say)

        has_store = bool(config.tuning(env, "P2M_S3_DIR") or env.get("P2M_S3_BUCKET", "").strip())
        st: HL.Store = S.open_store(env) if has_store else HL.DirStore(work / LOCAL_LEDGER)

        def sandbox_of(lf: Json, tree: Path, home: Path, state: Path) -> TaskSandbox:
            rec = container.Recipe(image=host.image, knowledge=runner.KNOWLEDGE)
            return container.Sandbox(rec, lh.host, runner.sandbox_key(lf), tree, home, state, "", None, "")

        def ask_of(ep: Endpoint, spec: T.ModelRun) -> PC.Ask:
            cfg = ST.scaffold_of(spec).step_precheck
            return PC.ask_gateway(ep.base_url, ep.key_file, ep.model, cfg, G.task_headers(str(spec["task"])))

        def probe_of(ep: Endpoint) -> Callable[[], bool]:
            return lambda: runner.gateway_probe(ep.base_url, ep.key_file, ep.model)

        return RunnerStages(
            env=env,
            work=work,
            lean_env=lh,
            lean_of=lean_of,
            warm_mathlib=warm,
            ledger_store=st,
            index_path=index_path,
            image=host.image,
            toolchain=lh.toolchain,
            harness_host=lh.host,
            sandbox_of=sandbox_of,
            ask_of=ask_of,
            probe_of=probe_of,
            check_direct=lh.check_direct,
            log=log,
        )

    # ------------------------------------------------------------------------- the task's places and parts

    def paths(self, spec: T.ModelRun) -> S.Paths:
        return S.Paths.of(self.work, str(spec["task"]), str(spec["date"]))

    def raw_ref(self, raw: Path) -> str:
        return str(raw.relative_to(self.work)) if raw.is_relative_to(self.work) else str(raw)

    def mirror(self, selection: str) -> Path:
        """The selection's definitions (raw/<selection>/mirror, from its bundle)."""
        return S.raw_root(self.work) / selection / "mirror"

    def ledger(self, spec: T.ModelRun) -> HL.Ledger:
        return HL.Ledger(self.ledger_store, lean_env.env_key(), prefix=HL.prefix_of(spec))

    def scaffold(self, spec: T.ModelRun) -> Scaffold:
        """The scaffold the task runs: the one its spec names (ScaffoldError for one this package does not know)."""
        return ST.scaffold_of(spec)

    def ctx(self) -> SI.Ctx | None:
        """The statement index on this host (opened once), or None."""
        if self.index_path is None:
            return None
        key = str(self.index_path)
        if key not in self._ctx:
            self._ctx[key] = SI.context(self.work, self.index_path, self.export_get)
        return self._ctx[key]

    def index(self, spec: T.ModelRun) -> PI.Index:
        """The index the check's and the holes' lookups use: the published one for a spec with `index`, when here."""
        ctx = self.ctx() if spec.get("index") else None
        return SI.PublishedIndex(ctx) if ctx is not None else PI.NoIndex()

    def checker(self, spec: T.ModelRun) -> V.Checker:
        """The check of the task's files: its selection's definitions, its scaffold's limits."""
        return lean_env.checker(self.lean_of(self.mirror(str(spec["selection"]))), self.work, self.scaffold(spec))

    def ops(self, spec: T.ModelRun) -> X.Ops:
        return O.checker_ops(self.checker(spec))

    def capacity(self, queue: G.Queue | None) -> Callable[[ST.Spec], Json | None]:
        """The model capacity an outline's first tasks would meet (holes.decide.spare_release), or None when it
        cannot be read: this worker's slot settings over the gateway's stats and this project's tasks."""

        def cap(spec: ST.Spec) -> Json | None:
            if queue is None:
                return None
            try:
                wc = config.worker(self.env, "")
            except config.ConfigError:
                return None
            idle = wc.slot_idle_s
            got = SG.spare_capacity(
                queue,
                queue.stats,
                per_slot=wc.per_slot or 1,
                idle_s=idle,
                max_per_slot=wc.slot_max_per_slot if idle is not None else 0,
                startup_s=wc.slot_startup_s if idle is not None else SG.STARTUP_S,
                uses_model=G.uses_model,
                exclude=str(spec.get("task") or "") or None,
                **G.harness_kwargs(SG.spare_capacity, model=spec.get("model"), default_model=G.default_model(self.env)),
            )
            return dict(got) if got is not None else None

        return cap

    def world(self, spec: T.ModelRun, queue: G.Queue | None, log: Log) -> HA.World:
        ck = self.checker(spec)
        ops = O.checker_ops(ck)
        led = self.ledger(spec)
        index = self.index(spec)

        def extract(sp: T.ModelRun, lf: Json, text: str, out: Path) -> Json:
            """The outline's extraction at its task's end, when its rounds left no manifest of this text: the
            scaffold's extraction features as in a round, and as after the last round (no round is left to fix a
            text the hypothesis carry would send back)."""
            v5 = ST.obj(sp.get("v5"))
            limits = ST.scaffold_of(sp).outline
            o = X.Outline(
                lf=lf,
                ops=ops,
                led=led,
                index=index,
                out=out,
                trial=str(sp["trial"]),
                gen=int(v5.get("gen") or 1),
                task=str(sp["task"]),
                min_holes=int(sp["outline_min_holes"]),
                clock=ck.clock,
                source=limits.source_extract,
                hyp_carry=limits.hyp_carry,
                round_at=X.RoundAt(round=None, last=True),
            )
            return X.outline(o, text)

        return HA.World(
            led=led,
            queue=_queue(queue) if queue is not None else None,
            record=RECORD,
            ops=ops,
            extract=extract,
            capacity=self.capacity(queue),
            release=release.release().get("commit"),
            safe_text=G.safe_text,
            log=log,
            defs=lambda lf: LF.def_texts(lf, self.mirror(str(spec["selection"]))),
        )

    def round_check(self, spec: T.ModelRun, lf: Json, tree: Path, raw: Path, at: X.RoundAt) -> Json:
        """Our check of the model's tree as it is (a round's verdict), with the leaf as prepare left it; `at`: the
        round's number and whether it is the task's last."""
        v5 = ST.obj(spec.get("v5"))
        rd = O.Round(
            ck=self.checker(spec),
            lf=V.Leaf.from_json(lf),
            tree=tree,
            raw=raw,
            limits=self.scaffold(spec).outline,
            min_holes=int(spec["outline_min_holes"]),
            led=self.ledger(spec),
            index=self.index(spec),
            trial=str(spec["trial"]),
            task=str(lf["id"]),
            gen=int(v5.get("gen") or 1),
            at=at,
        )
        return O.check_round(rd)

    # ------------------------------------------------------------------------- task.Stages

    def leaf(self, spec: T.ModelRun, full: bool) -> Json:
        base = LF.selection_leaf(S.raw_root(self.work), str(spec["selection"]), str(spec["leaf"]))
        lf = LF.task_leaf(spec, base, self.ledger(spec) if full else None, full)
        if full:
            LF.refuse_platform_imports(lf)
        return lf

    def index_commit(self) -> str | None:
        ctx = self.ctx()
        if ctx is None:
            return None
        commit = ctx.idx.meta.get("commit")
        return str(commit) if commit else None

    def warm(self, log: Log) -> None:
        self.warm_mathlib(log)

    def relink(self, tree: Path) -> None:
        self.lean_env.relink(tree)

    def remove(self, path: Path) -> None:
        self.lean_env.remove_state(path)

    def pii_hits(self, spec: T.ModelRun, lf: Json) -> int:
        raw = self.paths(spec).raw
        text = prompts.first_prompt(self.scaffold(spec), LF.prompt_leaf(lf, raw), PII_STEPS, PII_MINUTES).text
        return len(LF.pii_hits(lf, self.mirror(str(spec["selection"])), text))

    def closed_hole(self, spec: T.ModelRun, client: G.Queue | None, log: Log) -> Json | None:
        raw = self.paths(spec).raw
        return HA.closed_hole(spec, raw, self.raw_ref(raw), self.world(spec, client, log))

    def index_leaf(self, spec: T.ModelRun, lf: Json, raw: Path, raw_ref: str, log: Log) -> tuple[Json | None, Json]:
        if not spec.get("index"):
            return None, lf
        pinned = bool(ST.obj(spec.get("pins")).get("statement_index"))
        return SI.index_leaf(spec, lf, raw, raw_ref, self.ctx(), self.ops(spec), log, pinned)

    def adopt_outline(self, spec: T.ModelRun, lf: Json, client: G.Queue | None, log: Log) -> Json | None:
        raw = self.paths(spec).raw
        return HA.adopt_outline(spec, lf, raw, self.raw_ref(raw), self.world(spec, client, log))

    def leaf_imports(self, lf: Json, raw: Path) -> Json:
        return LF.leaf_imports(lf, raw)

    def wait_for_gateway(self, ep: Endpoint) -> None:
        runner.wait_for_gateway(self.probe_of(ep))

    def task_run(
        self, spec: T.ModelRun, lf: Json, raw: Path, ep: Endpoint, room: Callable[[], object] | None, log: Log
    ) -> runner.TaskRun:
        """The session's run of a model task: the first prompt from the leaf as prepare leaves it (its seed, its
        imports), prepare, our check of each round, and the task's folders."""
        p = self.paths(spec)
        home, state = p.run / "home", p.run / "state"
        mirror = self.mirror(str(spec["selection"]))
        sc = self.scaffold(spec)

        def prompt(steps: int, minutes: int) -> str:
            # the harness passes round 1's model-time cap: v28's is the time backstop, its text states the budget
            budget = minutes if sc.budget_unit is None else minutes // sc.budget_unit.time_backstop
            return prompts.first_prompt(sc, LF.prompt_leaf(lf, raw), steps, budget).text

        def fp_writer(ws: Path, fp: Json) -> list[str]:
            return SI.write_ws(ws, fp, self.work, self.export_get)

        def prep() -> None:
            prepare.prepare(
                prepare.Prep(
                    lf=lf,
                    raw=raw,
                    tree=p.tree,
                    home=home,
                    state=state,
                    mirror=mirror,
                    host=self.lean_env,
                    ops=self.ops(spec),
                    fp_writer=fp_writer,
                    drop_sandbox=lambda: self.drop_sandbox(spec, lf),
                    log=log,
                )
            )

        def check(at: X.RoundAt) -> Json:
            return self.round_check(spec, lf, p.tree, raw, at)

        def env_stop(detail: str) -> Json:
            return prepare.env_stop_state(raw, detail, log)

        return runner.TaskRun(
            spec=spec,
            lf=lf,
            prompt=prompt,
            sc=sc,
            role=LF.prompt_role(lf),
            raw=raw,
            tree=p.tree,
            home=home,
            state=state,
            work=self.work,
            base_url=ep.base_url,
            key_file=ep.key_file,
            model=ep.model,
            headers=G.task_headers(str(spec["task"])),
            image=self.image,
            toolchain=self.toolchain,
            host=self.harness_host,
            prepare=prep,
            check=check,
            env_stop=env_stop,
            probe=self.probe_of(ep),
            room=room,
            log=log,
            check_direct=self.check_direct,
        )

    def run_rounds(
        self, spec: T.ModelRun, lf: Json, raw: Path, ep: Endpoint, room: Callable[[], object], log: Log
    ) -> Json:
        return runner.run_rounds(self.task_run(spec, lf, raw, ep, room, log))

    def after_run(
        self, spec: T.ModelRun, lf: Json, raw: Path, state: Json, client: G.Queue | None, ep: Endpoint, log: Log
    ) -> Json | None:
        ask = self.ask_of(ep, spec)
        return HA.after_run(spec, lf, raw, state, self.world(spec, client, log), ask=ask)

    def leaf_row(self, spec: T.ModelRun, lf: Json, raw: Path, state: Json) -> tuple[Json, str]:
        return leafrow.leaf_row(lf, raw)

    def outline_cost(self, raw: Path) -> Json | None:
        return leafrow.outline_cost(raw, loop_guard.is_edit)

    def assemble(self, spec: T.ModelRun, lf: Json, raw: Path, client: G.Queue | None, log: Log) -> Json:
        return HA.assemble(spec, lf, raw, self.world(spec, client, log))

    def _sandbox(self, spec: T.ModelRun, lf: Json) -> TaskSandbox:
        p = self.paths(spec)
        return self.sandbox_of(lf, p.tree, p.run / "home", p.run / "state")

    def drop_sandbox(self, spec: T.ModelRun, lf: Json) -> None:
        self._sandbox(spec, lf).drop()

    def stop_sandbox(self, spec: T.ModelRun, lf: Json) -> None:
        self._sandbox(spec, lf).stop()

    def recheck(self, leaf: Mapping[str, Any], solution: Path, out: Path, kind: L.Kind) -> Mapping[str, Any]:
        """Our full check of a proof folder's solution file before its POST (submit.Recheck): {"outcome": "error"}
        when this host has no Lean environment or not the leaf's definitions (nothing is posted then). kind "Neg":
        the file is a disproof as prove2me takes it, judged against the negated statement (`check_posted_disproof`)."""
        lf = dict(leaf)
        if not lean_env.env_ready(lean_env.env_dir(self.work)):
            return {"outcome": "error", "detail": "no Lean environment on this host to run our check again"}
        mirror = self.mirror(str(lf.get("selection") or ""))
        extra = ST.obj(lf.get("extra_defs"))
        missing = [
            s
            for s in ST.strs(lf.get("closure"))
            if s not in extra and not (mirror / "Definitions" / f"Def_{s}.lean").exists()
        ]
        if missing:
            return {
                "outcome": "error",
                "detail": "the leaf's definitions are not on this host: " + ", ".join(f"Def_{s}.lean" for s in missing),
            }
        ck = lean_env.checker(self.lean_of(mirror), self.work, recheck_scaffold())
        ws = ck.ws(f"{solution.parent.name}-submit")
        if ws.parent.exists():
            shutil.rmtree(ws.parent, ignore_errors=True)
        out.mkdir(parents=True, exist_ok=True)
        match kind:
            case "Sol":
                return V.check(ck, V.Leaf.from_json(lf), None, out, text=solution.read_text(), ws=ws)
            case "Neg":
                return V.check_posted_disproof(ck, V.Leaf.from_json(lf), out, text=solution.read_text(), ws=ws)
            case _:
                assert_never(kind)


def recheck_scaffold() -> Scaffold:
    """The check limits of the recheck before a submit (a proof folder names no scaffold): the release's scaffold that
    allows the longest compile."""
    from prove2me_agent.runtime import scaffold

    return max((scaffold.load(n) for n in release.SCAFFOLDS), key=lambda sc: sc.check.build_timeout_s)
