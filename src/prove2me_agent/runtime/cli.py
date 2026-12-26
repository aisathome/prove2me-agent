# SPDX-License-Identifier: Apache-2.0
"""p2m-runtime: run prove2me tasks from the queue.

p2m-runtime worker [--submit] [--once]    the queue worker (instance `submit` or --submit: p2m-submit tasks only)
p2m-runtime run-task SPEC OUT ERR         the worker's child: one task to its end (also cleanup-task, checkpoint-task)
p2m-runtime reconcile [--since DATE]      the submit tasks' results against the gateway's (exit 1: some left wrong)
p2m-runtime release write DIR --commit C  DIR/RELEASE.json (also: release claims, release show, release package)
p2m-runtime statement-index build ...     the statement index from a checkout of the export (also: inputs, digest)
p2m-runtime scaffold show|file [NAME]     a scaffold's declaration, resolved and checked (file: as written)
p2m-runtime spec check FILE...            check task specs against the contract (exit 1 on any error; spec schema)
p2m-runtime release check FILE            check a RELEASE.json against its schema (also: release schema, eligible)
p2m-runtime lane-table check FILE         check a runner's lane table against its schema (also: lane-table schema)
p2m-runtime post PLAN [--dry-run]         a trial's plan as tasks on the queue (post/: approval, specs, bundles)
p2m-runtime trial write FILE --root ROOT  a trial's posting files: its selection, settings, plans, registry lines
p2m-runtime budget-table --settings FILE  the minutes and rounds each task gets per scaffold (or --plan PLAN)
p2m-runtime simulate [--scaffold S]      expected proofs and GPU-h per 20 moderate-hard leaves, and the gate
p2m-runtime render prompt LEAF.json       a task's first prompt (--steps, --minutes: its round-1 caps)
p2m-runtime render fix FIX.json           a fix-round message
p2m-runtime render nudge KIND [--slug S]  a nudge or the resume text, with sample values (--scaffold v22..v28)
p2m-runtime env                           which configuration variables are set (never their values)
p2m-runtime tasks|campaign|key|evidence  the operator's commands (ops/: list, summary, cancel, resubmit, ...)

A model task runs through stages.RunnerStages: the leaf, the Lean check in this host's jail, the harness's session in
its sandbox, and the holes.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, assert_never, cast, get_args

from prove2me_agent.runtime import config, ops, prompts, release, scaffold, spec, statement_keys

if TYPE_CHECKING:
    from collections.abc import Callable

    from prove2me_agent.runtime import contracts as CT
    from prove2me_agent.runtime import task

Nudge = Literal[
    "first-edit",
    "resume",
    "resume-gateway",
    "loop",
    "progress-nudge",
    "outline-first-edit",
    "plan-nudge",
    "drop-switch",
    "reread-nudge",
    "write-again",
    "churn-nudge",
    "go-on",
]
NUDGES: tuple[Nudge, ...] = get_args(Nudge)
CHILD_COMMANDS = ("run-task", "cleanup-task", "checkpoint-task")
SAMPLE_SIGNATURE = "read Definitions/Def_Example.lean"


def nudge(sc: scaffold.Scaffold, kind: Nudge, slug: str) -> prompts.Message:
    """A nudge with sample values (the count and step numbers a session would fill in)."""
    match kind:
        case "first-edit":
            return prompts.first_edit(sc, slug)
        case "resume":
            return prompts.resume(sc, "machine_stop")
        case "resume-gateway":
            return prompts.resume(sc, "gateway_error")
        case "loop":
            return prompts.loop(sc, SAMPLE_SIGNATURE, 3)
        case "progress-nudge":
            return prompts.progress_nudge(sc, slug, sc.session.progress_steps, 2)
        case "outline-first-edit":
            return prompts.outline_first_edit(sc, slug)
        case "plan-nudge":
            return prompts.plan_nudge(sc, slug)
        case "drop-switch":
            return prompts.drop_switch(sc, slug)
        case "reread-nudge":
            return prompts.reread(sc, SAMPLE_SIGNATURE, sc.reread_repeats)
        case "write-again":
            return prompts.write_again(sc, slug, sc.write_nudge.every * 4)
        case "churn-nudge":
            return prompts.churn(sc, slug, sc.write_nudge.churn.turns)
        case "go-on":
            return prompts.go_on(sc, slug)
        case _:
            assert_never(kind)


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def cmd_scaffold(a: argparse.Namespace) -> int:
    n = scaffold.name(a.name)
    scaffold.load(n)  # loads and checks it
    match a.action:
        case "show":
            print(json.dumps(scaffold.declaration(n), indent=2, ensure_ascii=False))
        case "file":
            print(json.dumps(scaffold.written(n), indent=2, ensure_ascii=False))
        case _:
            raise ValueError(f"scaffold: no action {a.action!r}")
    return 0


def cmd_spec(a: argparse.Namespace) -> int:
    if a.action == "schema":  # dispatch: ok (argparse's choices are check and schema)
        print(json.dumps(spec.schema(), indent=2, ensure_ascii=False))
        return 0
    if not a.files:
        print("spec check: name the spec files", file=sys.stderr)
        return 2
    bad = 0
    for f in a.files:
        try:
            s = spec.check(_read_json(f))
        except (spec.SpecError, json.JSONDecodeError) as e:
            bad += 1
            print(f"{f}: {e}", file=sys.stderr)
            continue
        print(f"{f}: ok ({s.role}, {s.trial}, {s.leaf_id})")
    return 1 if bad else 0


def contract_schema(name: CT.Contract) -> int:
    from prove2me_agent.runtime import contracts

    print(json.dumps(contracts.schema(name), indent=2, ensure_ascii=False))
    return 0


def contract_check(name: CT.Contract, file: Path | None) -> int:
    """`release check`, `lane-table check`: 0 and one line when FILE keeps the contract, else 1 and why on stderr."""
    from prove2me_agent.runtime import contracts

    if file is None:
        print(f"{name} check FILE", file=sys.stderr)
        return 2
    try:
        bad = contracts.errors(name, contracts.read(file))
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    for line in bad:
        print(f"{file}: {line}", file=sys.stderr)
    if not bad:
        print(f"{file}: ok ({contracts.schema_file(name)})")
    return 1 if bad else 0


def release_eligible(a: argparse.Namespace) -> int:
    """`release eligible`: for each task of a gateway task list, why a runner of a release would not take it (null: it
    would), by the release's own rule (`release.eligible`) over a RELEASE.json's eligibility (default: this code's)."""
    from prove2me_agent.runtime import contracts

    try:
        e: object = release.eligibility()
        if a.dir is not None:
            rel = contracts.read(Path(a.dir))
            e = cast(dict[str, Any], rel).get("eligibility") if isinstance(rel, dict) else None
            if bad := contracts.eligibility_errors(e):
                raise ValueError(f"{a.dir}: eligibility: {'; '.join(bad)}")
        doc = json.loads(sys.stdin.read()) if str(a.tasks) == "-" else contracts.read(a.tasks)
        if isinstance(doc, dict):
            doc = cast(dict[str, Any], doc).get("tasks")
        ts: list[object] = cast(list[object], doc) if isinstance(doc, list) else [None]
        if not all(isinstance(t, dict) and isinstance(cast(dict[str, Any], t).get("labels") or {}, dict) for t in ts):
            raise ValueError(f"{a.tasks}: not a list of tasks (or an object with one under `tasks`)")
    except ValueError as err:
        print(f"release eligible: {err}", file=sys.stderr)
        return 1
    rows: list[dict[str, Any]] = []
    for t in cast(list[dict[str, Any]], doc):
        why = release.eligible(
            cast(dict[str, Any], e), t, a.claim_kinds, not a.no_model_workers, not a.no_submit_worker
        )
        rows.append({"id": t.get("id"), "kind": t.get("kind"), "why": why})
    print(json.dumps({"eligible": sum(r["why"] is None for r in rows), "tasks": rows}))
    return 0


def cmd_lane_table(a: argparse.Namespace) -> int:
    match a.action:
        case "schema":
            return contract_schema("lane-table")
        case "check":
            return contract_check("lane-table", a.file)
        case other:
            raise SystemExit(f"lane-table: schema or check; not {other!r}")


def cmd_post(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime.post import command as PC

    kind = a.kind
    if a.policy is not None and kind is None:
        from prove2me_agent.replenish import policy as RP

        try:
            kind = RP.load(a.policy).rules.kind
        except RP.PolicyError as e:
            raise SystemExit(f"post (nothing posted): {e}") from None
    o = PC.Options(
        plan=a.plan,
        trial_file=a.trial_file,
        root=a.root,
        dry_run=a.dry_run,
        allow_pii=a.allow_pii,
        no_bundle=a.no_bundle,
        show_spec=a.show_spec,
        json_out=a.json,
        kind=kind,
        release=a.release,
        policy=a.policy,
        allow_shared_leaves=a.allow_shared_leaves,
    )
    return PC.run(o, PC.Services.from_env(os.environ))


def cmd_budget_table(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime import budget_table as BT

    try:
        if a.plan is not None:
            from prove2me_agent.runtime.post import plan as P

            pairs = BT.plan_regimes(P.load(a.plan))
        elif a.settings is not None:
            doc = _read_json(a.settings)
            if not isinstance(doc, dict):
                raise BT.TableError(f"{a.settings.name}: not a settings object")
            rg = BT.regime_from_settings(cast(dict[str, Any], doc), a.lane, f"{a.settings.name}, lane {a.lane}")
            pairs = [(scaffold.load(n), rg) for n in (a.scaffold or scaffold.SCAFFOLDS)]
        else:
            raise BT.TableError("name the trial's settings (--settings FILE) or a plan (--plan FILE)")
    except (BT.TableError, ValueError, OSError) as e:
        print(f"budget-table: {e}", file=sys.stderr)
        return 2
    if a.scaffold:
        pairs = [(sc, rg) for sc, rg in pairs if sc.scaffold in a.scaffold]
    bad = 0
    for sc, rg in pairs:
        if a.against is not None:
            lines = BT.delta(scaffold.load(a.against), sc, rg)
            print(f"budget delta {a.against} -> {sc.scaffold} ({rg.line()}): " + ("none" if not lines else ""))
            print("".join(f"  {x}\n" for x in lines), end="")
            continue
        print(BT.render(sc, rg))
        bad += bool(BT.violations(BT.rows(sc, rg)))
    return 1 if bad and a.strict else 0


def cmd_simulate(a: argparse.Namespace) -> int:
    import dataclasses

    from prove2me_agent.runtime import outcome as O
    from prove2me_agent.runtime import simulate as SIM

    try:
        st = SIM.load_settings()
        if a.settings is not None:
            from prove2me_agent.runtime import budget_table as BT

            doc = _read_json(a.settings)
            if not isinstance(doc, dict):
                raise SIM.SimError(f"{a.settings.name}: not a settings object")
            rg = BT.regime_from_settings(cast(dict[str, Any], doc), a.lane, f"{a.settings.name}, lane {a.lane}")
            st = dataclasses.replace(st, regime=dataclasses.replace(rg, rubric_class=st.regime.rubric_class))
        st = dataclasses.replace(
            st,
            leaves=a.leaves or st.leaves,
            draws=a.draws or st.draws,
            seed=st.seed if a.seed is None else a.seed,
        )
        decls: dict[str, dict[str, Any]] = {}
        pairs: list[tuple[str, str]] = []
        if a.scaffold_file is not None:
            d = _read_json(a.scaffold_file)
            if not isinstance(d, dict):
                raise SIM.SimError(f"{a.scaffold_file.name}: not a scaffold declaration")
            raw = cast(dict[str, Any], d)
            # a scaffold's file (its base and changes, data/scaffold-delta.schema.json) or a complete declaration
            decl = scaffold.resolve(raw) if "base" in raw else raw  # dispatch: ok (only a scaffold's file has a base)
            scaffold.from_dict(decl)  # it loads, or it says why not
            label = f"{a.scaffold_file.name} ({decl['scaffold']})"
            decls[label] = decl
            base = str(raw.get("base") or scaffold.ROOT)  # dispatch: ok (as above)
            own = None if base == scaffold.ROOT else base
            pairs.append((label, a.against or own or st.against.get(str(decl["scaffold"])) or str(decl["scaffold"])))
        want = set(a.scaffold or ([] if a.scaffold_file is not None else st.against))
        chosen: list[scaffold.ScaffoldName] = [k for k in scaffold.SCAFFOLDS if str(k) in want]
        for n in chosen:
            decls[n] = scaffold.declaration(n)
            p = a.against or st.against.get(n)
            if p is not None and p != n:
                pairs.append((n, p))
        for _, p in pairs:
            decls.setdefault(p, scaffold.declaration(scaffold.name(p)))
    except (SIM.SimError, scaffold.ScaffoldError, ValueError, OSError) as e:
        print(f"simulate: {e}", file=sys.stderr)
        return 2
    rg = st.regime
    print(
        f"simulate: {st.leaves} leaves (half new, half retried) x {st.draws} posterior draws, seed {st.seed}; "
        f"{rg.line()}; scaled to 20 leaves"
    )
    rs = SIM.runs(decls, st, a.workers)
    print(SIM.table([dataclasses.replace(r, scaffold=k) for k, r in rs.items()]), end="")
    failed = 0
    for n, p in pairs:
        v = SIM.gate(rs[n], rs[p], st)
        if n not in scaffold.SCAFFOLDS:  # a draft: the registered scaffold's override is not its own
            v = dataclasses.replace(v, override=None)
        print(SIM.verdict_text(dataclasses.replace(v, scaffold=n), st))
        failed += not v.passes
    recorded = O.load().recorded()
    for k, r in rs.items():
        if k in recorded:
            print(SIM.calibration_text(SIM.calibration(r, recorded[k])))
    return 1 if failed and a.strict else 0


def cmd_render(a: argparse.Namespace) -> int:
    sc = scaffold.load(a.scaffold)
    match a.what:
        case "prompt":
            m = prompts.first_prompt(sc, prompts.leaf_from_json(_read_json(Path(a.arg))), a.steps, a.minutes)
        case "fix":
            m = prompts.fix_message(sc, prompts.fix_from_json(_read_json(Path(a.arg))))
        case "nudge":
            if a.arg not in NUDGES:
                raise SystemExit(f"render nudge: one of {', '.join(NUDGES)}; not {a.arg!r}")
            m = nudge(sc, a.arg, a.slug)
        case other:
            raise SystemExit(f"render: prompt, fix or nudge; not {other!r}")
    print(f"# {m.kind} ({m.template})", file=sys.stderr)
    print(m.text)
    return 0


def cmd_env(_a: argparse.Namespace) -> int:
    for part, vars_ in config.status(os.environ).items():
        for var, ok in vars_.items():
            default = " (default)" if ok and var in config.DEFAULTS and not os.environ.get(var) else ""
            print(f"{part:8} {var:22} {'set' if ok else 'NOT SET'}{default}")
    return 0


def stages(submit: bool = False) -> task.Stages:
    """The stages the child runs (the leaf, the Lean check, the session, the holes): this runner's
    (stages.RunnerStages, from the configuration). A submit task's child (`submit`) runs only the recheck, so it does
    not read the model worker's lanes (P2M_STATEMENT_INDEX, P2M_LANE_TABLE)."""
    from prove2me_agent.runtime import stages as STG

    return STG.RunnerStages.from_env(os.environ, submit=submit)


def warmer() -> Callable[[], object]:
    """The worker's periodic Mathlib warm-up: this runner's stages, built on the first call."""
    from prove2me_agent.runtime import worker

    built: list[task.Stages] = []

    def warm() -> object:
        if not built:
            built.append(stages())
        built[0].warm(worker.stamped)
        return None

    return warm


def cmd_trial(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime.post import trialwrite

    return trialwrite.main(a.action, a.file, a.root, a.today, a.dry_run)


def cmd_worker(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime import worker

    try:
        w = worker.build(os.environ, submit=a.submit, once=a.once, keep_trees=a.keep_trees, warm=warmer())
    except config.ConfigError as e:
        print(f"worker: {e}", file=sys.stderr)
        return 2
    return w.run_forever(once=a.once)


def cmd_child(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime import submit as SU
    from prove2me_agent.runtime import task

    env = os.environ
    c = task.child(env, stages(submit=a.spec_role_submit))
    submit = None
    if a.spec_role_submit:
        sc = config.submit(env)
        region = config.store(env).region
        key = SU.ssm_key(sc.submit_key_ssm, region)
        submit = task.submit_runner(c, SU.ssm_switch(sc.status_ssm, sc.agreement_ssm, region), sc.api_base, key)
    return task.child_main([a.command, *a.args], c, submit)


def cmd_reconcile(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime import results as R
    from prove2me_agent.runtime import store
    from prove2me_agent.runtime import submit as SU

    env = os.environ
    host = config.host(env)
    gw = R.Results.from_env(env)
    verdict = None
    if not a.no_verdicts:
        sc = config.submit(env)
        key = SU.ssm_key(sc.submit_key_ssm, config.store(env).region)
        verdict = R.prove2me_verdict(SU.client_factory(sc.api_base, key)())
    st = store.open_store(env)
    res = R.reconcile(
        gw, since=a.since or R.recent(), fetch=R.store_fetch(st, R.evidence_dir(host.work)), verdict=verdict
    )
    return 1 if res["bad"] else 0


def cmd_release(a: argparse.Namespace) -> int:
    match a.action:
        case "claims":
            try:
                print(json.dumps({"kinds": release.claims(release.eligibility(), a.claim_kinds)}))
            except ValueError as e:
                print(str(e), file=sys.stderr)
                return 3
            return 0
        case "schema":
            return contract_schema("release")
        case "check":
            return contract_check("release", Path(a.dir) if a.dir else None)
        case "eligible":
            if a.tasks is None:
                print("release eligible [RELEASE.json] --tasks FILE [--claim-kinds K]", file=sys.stderr)
                return 2
            return release_eligible(a)
        case "write":
            if not release.COMMIT_RE.fullmatch(a.commit or ""):
                print("--commit: 40 hex", file=sys.stderr)
                return 2
            r = release.make(a.commit, a.ref, a.date)
            (Path(a.dir) / "RELEASE.json").write_text(json.dumps(r, indent=1) + "\n")
            print(json.dumps({k: r[k] for k in ("commit", "harness_min", "kinds")}))
            return 0
        case "package":
            if not (a.tree and a.out):
                print("release package --tree T --out O --commit C [--lake-manifest FILE]", file=sys.stderr)
                return 2
            manifest = Path(a.lake_manifest) if a.lake_manifest else None
            try:
                r = release.package(Path(a.tree), Path(a.out), a.commit or "", manifest, a.ref, a.date)
            except (ValueError, OSError) as e:
                print(e, file=sys.stderr)
                return 1
            print(json.dumps({k: r[k] for k in release.MANIFEST_KEYS}))
            return 0
        case "show":
            f = Path(a.dir or release.CODE_ROOT) / "RELEASE.json"
            print(
                f.read_text() if f.exists() else json.dumps(release.release(Path(a.dir or release.CODE_ROOT)), indent=1)
            )
            return 0
        case other:
            raise SystemExit(f"release: claims, write, package or show; not {other!r}")


def cmd_statement_index(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime import statement_index_build as B

    match a.action:
        case "inputs":
            print(json.dumps(B.inputs(), indent=1))
            return 0
        case "build":
            if not release.COMMIT_RE.fullmatch(a.commit):
                print("--commit: 40 hex (the export's commit)", file=sys.stderr)
                return 2
            if not B.DATE_RE.fullmatch(a.date):
                print("--date: YYYY-MM-DD (the export's snapshot day)", file=sys.stderr)
                return 2
            if not a.src.is_dir() or not any(a.src.glob("index-*.jsonl")):
                print(f"--src {a.src}: no index-*.jsonl (the export's environment folder)", file=sys.stderr)
                return 1
            st = B.build(a.src, a.commit, a.date, a.out, a.key_env, a.limit)
            print(json.dumps({k: v for k, v in st.items() if k != "examples"}, indent=1, ensure_ascii=False))
            return 0
        case "digest":
            try:
                print(json.dumps(B.digest(a.path), indent=1, ensure_ascii=False))
            except (ValueError, OSError, sqlite3.Error) as e:
                print(e, file=sys.stderr)
                return 1
            return 0
        case other:
            raise SystemExit(f"statement-index: inputs, build or digest; not {other!r}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="p2m-runtime",
        description=(__doc__ or "").split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("scaffold", help="the scaffold declaration")
    p.add_argument("action", choices=("show", "file"), help="show: resolved and complete; file: as written")
    p.add_argument("name", nargs="?", choices=scaffold.SCAFFOLDS, default="v22")
    p.set_defaults(fn=cmd_scaffold)
    p = sub.add_parser("spec", help="check task specs, or print the contract")
    p.add_argument("action", choices=("check", "schema"))
    p.add_argument("files", nargs="*", type=Path)
    p.set_defaults(fn=cmd_spec)
    p = sub.add_parser("lane-table", help="a runner's lane table: its schema, a file checked against it")
    p.add_argument("action", choices=("schema", "check"))
    p.add_argument("file", nargs="?", type=Path, help="check: the lane table (data/lane-table.schema.json)")
    p.set_defaults(fn=cmd_lane_table)
    p = sub.add_parser("post", help="post a trial's plan as tasks (each leaf's first outline task)")
    p.add_argument("plan", type=Path, help="the plan (data/plan.schema.json)")
    p.add_argument("--trial-file", type=Path, help="the trial's settings file (default: ROOT/trials/t<N>.json)")
    p.add_argument("--root", type=Path, help="the folder of raw/ and leaves.jsonl (default: the plan's plans/ parent)")
    p.add_argument("--dry-run", action="store_true", help="build and check everything, post nothing")
    p.add_argument("--allow-pii", action="store_true", help="post leaves the gateway would take for personal data")
    p.add_argument(
        "--no-bundle", action="store_true", help="no bundles: the runners need the selections in their release"
    )
    p.add_argument("--show-spec", action="store_true", help="dry run: print the first task in full")
    p.add_argument("--json", type=Path, help="write the tasks, as they would be sent, to this file")
    p.add_argument(
        "--kind", help="queue and pin every task as this kind (a lane's claim kind, e.g. the canary kind p2m-v18)"
    )
    p.add_argument(
        "--release",
        metavar="ID",
        help="the release that runs every task (an id the runners' set-up lists), in place of its lane's release",
    )
    p.add_argument(
        "--policy", type=Path, help="a standing policy (p2m-replenish-policy/1) in place of the trial file's approval"
    )
    p.add_argument(
        "--allow-shared-leaves",
        action="store_true",
        help="post leaves that another open trial holds (a paired design); each is named in a note",
    )
    p.set_defaults(fn=cmd_post)
    p = sub.add_parser("trial", help="write a trial's posting files (post/trialwrite.py)")
    p.add_argument("action", choices=("write", "sync-ids"))
    p.add_argument("file", nargs="?", type=Path, help="write: the write file (data/trial-write.schema.json)")
    p.add_argument("--root", type=Path, required=True, help="the folder of raw/, plans/, trials/ and leaves.jsonl")
    p.add_argument("--today", help="the registry lines' `added` date (default: today)")
    p.add_argument("--dry-run", action="store_true", help="build and check everything, write nothing")
    p.set_defaults(fn=cmd_trial)
    p = sub.add_parser("budget-table", help="the minutes and rounds each task gets, per scaffold")
    p.add_argument("--settings", type=Path, help="the trial's settings file (its plan's caps and the lane's case cap)")
    p.add_argument("--lane", default="moderate_hard", help="--settings: the lane whose case cap the leaf has")
    p.add_argument("--plan", type=Path, help="a plan: each scaffold and caps its blocks run with")
    p.add_argument("--scaffold", action="append", choices=scaffold.SCAFFOLDS, help="only this scaffold (repeatable)")
    p.add_argument("--against", choices=scaffold.SCAFFOLDS, help="print what differs from this scaffold's table")
    p.add_argument("--strict", action="store_true", help="exit 1 when a table breaks an invariant")
    p.set_defaults(fn=cmd_budget_table)
    p = sub.add_parser("simulate", help="a scaffold's expected proofs and GPU-h on moderate-hard leaves, and its gate")
    p.add_argument("--scaffold", action="append", choices=scaffold.SCAFFOLDS, help="this scaffold (repeatable)")
    p.add_argument(
        "--scaffold-file", type=Path, help="a draft: a scaffold file (gated against its base) or a declaration"
    )
    p.add_argument("--against", choices=scaffold.SCAFFOLDS, help="the gate against this scaffold (default: its own)")
    p.add_argument("--leaves", type=int, help="leaves per draw (default: data/simulate.json's)")
    p.add_argument("--draws", type=int, help="posterior draws (default: data/simulate.json's)")
    p.add_argument("--seed", type=int, help="the seed (default: data/simulate.json's)")
    p.add_argument("--workers", type=int, default=1, help="processes, one scaffold each")
    p.add_argument("--settings", type=Path, help="a trial's settings file instead of data/simulate.json's regime")
    p.add_argument("--lane", default="moderate_hard", help="--settings: the lane whose case cap the leaf has")
    p.add_argument("--strict", action="store_true", help="exit 1 when a scaffold fails its gate without an override")
    p.set_defaults(fn=cmd_simulate)
    p = sub.add_parser("render", help="render a message")
    p.add_argument("what", choices=("prompt", "fix", "nudge"))
    p.add_argument("arg", help="the input file (prompt, fix) or the nudge kind")
    p.add_argument("--steps", type=int, default=110, help="prompt: round 1's steps")
    p.add_argument("--minutes", type=int, default=110, help="prompt: round 1's minutes")
    p.add_argument("--slug", default="Example_lemma", help="nudge: the leaf's file slug")
    p.add_argument("--scaffold", choices=scaffold.SCAFFOLDS, default="v22", help="the scaffold whose texts render it")
    p.set_defaults(fn=cmd_render)
    p = sub.add_parser("env", help="which configuration variables are set")
    p.set_defaults(fn=cmd_env)
    p = sub.add_parser("worker", help="the queue worker")
    p.add_argument("--submit", action="store_true", help="claim p2m-submit tasks only")
    p.add_argument("--once", action="store_true", help="stop when there is nothing to do")
    p.add_argument("--keep-trees", action="store_true", help="keep a finished task's work folders")
    p.set_defaults(fn=cmd_worker)
    for name in CHILD_COMMANDS:
        p = sub.add_parser(name, help="the worker's child")
        p.add_argument("args", nargs="*")
        p.set_defaults(fn=cmd_child)
    p = sub.add_parser("reconcile", help="the submit tasks' results against the gateway's")
    p.add_argument("--since", help="the first day (default: a week ago)")
    p.add_argument("--no-verdicts", action="store_true", help="do not ask prove2me for pending verdicts")
    p.set_defaults(fn=cmd_reconcile)
    p = sub.add_parser("release", help="RELEASE.json, the claim rule, the runner package")
    p.add_argument("action", choices=("write", "claims", "show", "package", "schema", "check", "eligible"))
    p.add_argument("dir", nargs="?", help="write, show: the folder of RELEASE.json; check, eligible: the file")
    p.add_argument("--commit")
    p.add_argument("--ref")
    p.add_argument("--date")
    p.add_argument("--claim-kinds", default="", help="claims, eligible: a lane's P2M_CLAIM_KINDS")
    p.add_argument("--tasks", type=Path, help="eligible: a gateway task list (a file, or - for standard input)")
    p.add_argument("--no-model-workers", action="store_true", help="eligible: the runner runs no model worker")
    p.add_argument("--no-submit-worker", action="store_true", help="eligible: the runner runs no submit worker")
    p.add_argument("--tree", help="package: the commit's tree (git archive)")
    p.add_argument("--out", help="package: the empty output folder")
    p.add_argument(
        "--lake-manifest",
        help="package: a lake-manifest.json that must give the tree's own environment key (default: the tree's own)",
    )
    p.set_defaults(fn=cmd_release)
    p = sub.add_parser("statement-index", help="build the statement index from a checkout of the export")
    acts = p.add_subparsers(dest="action", required=True)
    acts.add_parser("inputs", help="the export selection a build reads (repo, branch, sparse paths, env folder)")
    q = acts.add_parser("build", help="OUT/index.sqlite and OUT/build.json; prints the counts")
    q.add_argument("--src", type=Path, required=True, help="the export's environment folder: <checkout>/<env_dir>")
    q.add_argument("--commit", required=True, help="the export's commit (40 hex)")
    q.add_argument("--date", required=True, help="the export's snapshot day, YYYY-MM-DD")
    q.add_argument("--out", type=Path, required=True, help="the output folder")
    q.add_argument("--key-env", default=statement_keys.KEY_ENV, help="the key environment (default: the ledger's)")
    q.add_argument("--limit", type=int, help="stop after this many theorems (a trial build)")
    q = acts.add_parser("digest", help="an index's content digest: equal for two builds of the same export")
    q.add_argument("path", type=Path, help="an index.sqlite")
    p.set_defaults(fn=cmd_statement_index)
    ops.register(sub)
    a = ap.parse_args(argv)
    if a.fn is cmd_child:
        a.spec_role_submit = _spec_is_submit(a.args)
    return a.fn(a)


def _spec_is_submit(args: list[str]) -> bool:
    """Whether the child's spec file is a submit task's (the submit child reads the submit part of the config)."""
    try:
        doc = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    except (IndexError, OSError, ValueError):
        return False
    return isinstance(doc, dict) and cast(dict[str, Any], doc).get("role") == "submit"


if __name__ == "__main__":
    sys.exit(main())
