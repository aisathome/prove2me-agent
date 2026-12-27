# SPDX-License-Identifier: Apache-2.0
"""`p2m-runtime post`: the steps in order (see the package's docstring), and what each prints.

Nothing reaches the gateway or the store before every check has passed: the approval, the plan, every task's spec. A
dry run makes the same tasks and bundles and posts nothing (it needs no configuration); `--json FILE` writes the tasks
as they would be sent. The lines it prints are the research poster's (`would add ...`, `added ...`, `exists ...`); a dry
run then prints the budget table of each scaffold the plan runs, at the plan's caps (`budget_table`), and the plan's
compute (`compute`: each leaf's case cap, in completion tokens under a token scaffold, the totals and the bench budget).

Routing (runners with a lane per release): `--kind K` queues and pins every task as K, one of the kinds its scaffold
may be claimed as (its claim kind or the canary kind), so the lane that claims K, and the release that lane runs, takes
it; its follow-up tasks keep the spec's pinned kind. A post is always the whole plan. The kind does not change what the
approval covers: the approval is the plan's, the kind only where it runs. `--release ID` (an opaque id: the runner's
set-up decides what it names, today a runner package) names the release that runs every task: each spec gets `release`
and spec version 3 (`v` and its pin) and each task the public label `release`; its follow-up tasks copy all three,
and the leaf's submit task records the id. A runner that has that
package unpacked runs the task from it, on the lane of the task's kind; one that has not gives it back, and a worker
that does not read version 3 gives it back too. Like the kind, it does not change what the approval covers.

`--policy POLICY.json` (the replenisher's standing policy, `replenish/policy.py`) takes the place of the trial file's
approval line: the plan must be what the policy's selection rules make, and the policy's approval must hold; the
trial file's line is then written as `standing approval <policy sha256[:12]>: <approved>` (a dry run writes a copy),
and the plan is checked against the trial file as without it. Without `--kind`, the policy's kind is used.

A leaf that another open trial holds (`busy.py`: a trial with an open task, its leaves by the `trial` and `leaf`
labels; the calibration leaf and the plan's own trial exempt) refuses the whole post before anything is written (no
bundle, no task, no campaign: no trial with holes), naming each leaf and the trial that holds it (`SharedLeaves`). A
dry run reads the same public task list and refuses the same way; a list it cannot read is a note there (a real post
refuses). `--allow-shared-leaves` posts them anyway, for a paired design that runs a leaf in two trials on purpose,
and says so in a `note:` line for each.

A model bench whose control is earlier trials' results (`lanes.default.paired.control_results`) is checked against
the same task list and the plans beside it (`approval.baseline_errors`) before anything is written: a result that is
not there refuses a real post and is a note in a dry run, as is a list that cannot be read.
"""

from __future__ import annotations

import dataclasses
import functools
import http.client
import json
import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from prove2me_agent.runtime import config, gateway, release, spec
from prove2me_agent.runtime.holes.tasks import LABEL_BAD
from prove2me_agent.runtime.post import approval as A
from prove2me_agent.runtime.post import bundle as B
from prove2me_agent.runtime.post import busy as BZ
from prove2me_agent.runtime.post import campaign as C
from prove2me_agent.runtime.post import plan as P
from prove2me_agent.runtime.post.registry import Registry, RegistryError
from prove2me_agent.runtime.store import BundleError, StoreError

if TYPE_CHECKING:
    from aisathome_harness.checkpoint import Store
    from aisathome_harness.queue import Reply

Json = dict[str, Any]
Out = Callable[[str], None]


T = TypeVar("T")


class Queue(Protocol):
    """What the poster calls on the queue (`gateway.Queue` is one)."""

    def create(self, task: Json) -> Reply: ...


@dataclass(frozen=True, kw_only=True)
class Options:
    plan: Path
    trial_file: Path | None
    root: Path | None
    dry_run: bool
    allow_pii: bool
    no_bundle: bool
    show_spec: bool
    json_out: Path | None
    kind: str | None = None
    release: str | None = None  # the runner package (its key) that runs every task, in place of its lane's release
    policy: Path | None = None  # a standing policy in place of the trial file's approval line (replenish/policy.py)
    approval: Path | None = None  # the policy whose approval posts, when not `policy` (a resumed trial: the current)
    campaign: bool = True  # False: leave the campaign to the caller (the replenisher puts it after its read-back)
    allow_shared_leaves: bool = False  # post leaves another open trial holds (a paired design), with a note for each


@dataclass(frozen=True, kw_only=True)
class Services:
    """Where a real post goes, each made only when it is needed (a dry run makes none)."""

    queue: Callable[[], Queue]
    store: Callable[[], Store]
    campaigns: Callable[[], C.Gateway]
    # the gateway's tasks, for the open trials' leaves (a dry run reads them too); by default its public list
    tasks: Callable[[], list[Json]] = lambda: BZ.public_tasks(os.environ)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Services:
        from prove2me_agent.runtime import results, store

        return cls(
            queue=lambda: gateway.Queue.from_env(env),
            store=lambda: store.open_store(env),
            campaigns=lambda: results.Results.from_env(env),
            tasks=lambda: BZ.public_tasks(env),
        )


class SharedLeaves(SystemExit):
    """The refusal of a plan with leaves other open trials hold: `held`, {leaf: those trials}. Nothing was written."""

    def __init__(self, trial: str, held: dict[str, list[str]]) -> None:
        self.trial = trial
        self.held = held
        super().__init__(
            f"post (nothing posted): {len(held)} leaves of {trial} are in other open trials: {BZ.text(held)}; post "
            "them once those trials have no open task, or with --allow-shared-leaves for a paired design"
        )


def _print(msg: str) -> None:
    print(msg, flush=True)


def root_of(o: Options) -> Path:
    """The folder of the trial's inputs: --root, else the plan's folder's parent when the plan is in plans/."""
    if o.root is not None:
        return o.root
    p = o.plan.resolve().parent
    if p.name != "plans":
        raise P.PlanError("--root: the folder that holds raw/ and leaves.jsonl (the plan is not in a plans/ folder)")
    return p.parent


def settings_file(o: Options, root: Path, plan: Json) -> Path:
    if o.trial_file is not None:
        return o.trial_file
    n = A.settings_trial(plan)  # a paired bench's: its trial's
    return root / "trials" / (f"t{n}.json" if n is not None else "none.json")


# a node token inside a word, which the gateway refuses in a label as well (LABEL_BAD needs `nt-` at a word's start)
NODE_TOKEN = re.compile(r"(?i)nt-[an]-[0-9a-f]{8}\.")


def run(o: Options, services: Services, out: Out = _print) -> int:
    """Post (or with `dry_run`, show) the plan's tasks; SystemExit for a refusal (nothing posted)."""
    try:
        return _run(o, services, out)
    except (P.PlanError, RegistryError, BundleError) as e:
        raise SystemExit(f"post (nothing posted): {e}") from None


def _run(o: Options, services: Services, out: Out) -> int:
    plan = P.load(o.plan)
    if plan.get("model") is not None and o.release is None:
        raise SystemExit(
            f"post (nothing posted): the plan names a model ({plan['model']}): post it with --release, a release whose "
            "RELEASE.json lists the feature task_model (a runtime from before the field would run the runners' model)"
        )
    m = plan.get("model")
    if isinstance(m, str) and (LABEL_BAD.search(m) or NODE_TOKEN.search(m)):  # the model is a public label too
        raise SystemExit(  # without the value: it may be a pasted key
            "post (nothing posted): the plan's model reads like a key (a prefix such as sk- or nt-), and the gateway "
            "refuses such a public label: name it otherwise"
        )
    root = root_of(o)
    sf = own_sf = settings_file(o, root, plan)
    if o.policy is not None:
        from prove2me_agent.replenish import policy as RP

        try:  # checked on a copy: the line goes into the trial's own file only once every check below passed
            sf = RP.apply(
                o.policy, plan, sf, kind=o.kind, dry_run=o.dry_run, root=root, approval_file=o.approval, out=out
            )
        except RP.PolicyError as e:
            raise SystemExit(f"post (nothing posted): {e}") from None
    why = A.unapproved(plan, sf, plans_dir=o.plan.resolve().parent)
    if why:
        if not o.dry_run:
            raise SystemExit(f"post (nothing posted): {why}")
        out(f"note: {why}; a real post refuses")
    built = P.tasks(plan, root, allow_pii=o.allow_pii)
    tasks = built.tasks
    if o.kind is not None:
        tasks = pin_kind(tasks, o.kind)
    if o.release is not None:
        tasks = pin_release(tasks, o.release)
    bundles: dict[str, B.Built] = {}
    if not o.no_bundle:
        # the trial's data travel as bundles (by content hash), not in the runner's release; a bundle holds its whole
        # selection, so one with a leaf left out as personal data is not published
        used = {str(t["spec"]["selection"]) for t in tasks}
        held = [f"{leaf} (selection {snap})" for snap, leaf in built.pii if snap in used]
        if held:
            raise SystemExit(
                "post (nothing posted): the bundle of a selection would carry a leaf left out as personal data: "
                + ", ".join(held)
                + "; take it out of the selection, or post with --allow-pii"
            )
        commit = B.tooling_commit(root)
        for snap in dict.fromkeys(str(t["spec"]["selection"]) for t in tasks):
            bundles[snap] = B.build(snap, root, trial=str(plan["trial"]), tooling_commit=commit)
        for t in tasks:
            b = bundles[str(t["spec"]["selection"])]
            t["spec"]["bundle"] = b.id
            t["labels"]["bundle"] = gateway.bundle_label(b.id)
    bad: list[str] = []
    for t in tasks:  # the runtime's own contract: a task a runner would refuse is never posted
        try:
            spec.check(t["spec"])
        except spec.SpecError as e:
            bad.append(f"{t['id']}: {e}")
    if bad:
        raise SystemExit("post (nothing posted): a task breaks the spec contract\n" + "\n".join(bad))
    services = dataclasses.replace(services, tasks=functools.cache(services.tasks))  # one read for both checks
    pr = A.results_pairing(plan, sf)
    if pr is not None and tasks:  # a model bench whose control is earlier trials' results: each must be there
        control_baselines(o, pr, tasks, services, out, Registry(root / "leaves.jsonl"))
    if tasks:  # the last check, right before the first write (a bundle upload): leaves other open trials hold
        shared_leaves(o, str(plan["trial"]), tasks, services, out)
    if bundles:
        st = None if o.dry_run else _open(services.store, "the bundle store")
        for snap, b in bundles.items():
            if st is None:
                out(f"would bundle {snap}: {b.id} (built)")
                continue
            try:
                new = B.upload(st, b)
            except (StoreError, OSError, http.client.HTTPException) as e:  # a response cut short: HTTPException
                raise SystemExit(f"post (no task posted): bundle {snap}: {e or type(e).__name__}") from None
            out(f"bundle {snap}: {b.id} ({'uploaded' if new else 'already there'})")
    for x in P.order_notes(plan):
        out(f"note: {x}")
    if any(t["spec"].get("index") for t in tasks):
        out(f"note: {P.INDEX_NOTE}")
    for x in built.left:
        out(f"left out: {x}")
    if o.json_out is not None:
        o.json_out.write_text(json.dumps(tasks, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    q = None if o.dry_run or not tasks else _open(services.queue, "the queue")
    if o.policy is not None and q is not None:
        from prove2me_agent.replenish import policy as RP

        RP.write_line(sf, own_sf, out)  # every check passed: the standing line, before the first task
    for t in tasks:
        line = P.line(t) + (f"  kind {t['kind']}" if o.kind is not None else "")
        line += f"  release {o.release}" if o.release is not None else ""
        if q is None:
            out("would add " + line)
            continue
        r = q.create(t)
        if r.status not in (200, 201):
            print(f"{t['id']}: HTTP {r.status} {gateway.error_text(r.body)}", file=sys.stderr)
            return 1
        out(("added " if r.status == 201 else "exists ") + line)
    if tasks and o.dry_run and o.show_spec:
        out(json.dumps(tasks[0], ensure_ascii=False, indent=1))
    if tasks and o.dry_run:  # what time and rounds the plan's tasks get (budget_table), after the research lines
        from prove2me_agent.runtime import budget_table as BT

        for sc, rg in BT.plan_regimes(plan):
            out(BT.render(sc, rg).rstrip("\n"))
        out(compute_text(plan, tasks))
    if tasks and not o.dry_run and o.campaign:
        C.after_post(plan, tasks, _open(services.campaigns, "the campaigns"), Registry(root / "leaves.jsonl"), root)
    return 0


def control_baselines(
    o: Options, pr: Json, tasks: list[Json], services: Services, out: Out, registry: Registry
) -> None:
    """Refuse a model bench whose earlier control results (`control_results`) are not all there
    (`approval.baseline_errors`); a dry run says so in a note. A task list that cannot be read refuses a real post."""
    try:
        listed = services.tasks()
    except (OSError, ValueError, http.client.HTTPException) as e:  # a response cut short is HTTPException
        why = f"the gateway's task list was not read ({type(e).__name__}: {e}), so the control results are unknown"
        if not o.dry_run:
            raise SystemExit(f"post (nothing posted): {why}") from None
        out(f"note: {why}; a real post refuses")
        return
    leaves, _ = BZ.plan_leaves(tasks)
    bad = A.baseline_errors(pr, leaves, listed, o.plan.resolve().parent, registry)
    if not bad:
        return
    why = "the model bench's control results (lanes.default.paired.control_results) are not all there: " + "; ".join(
        bad
    )
    if not o.dry_run:
        raise SystemExit(f"post (nothing posted): {why}")
    out(f"note: {why}; a real post refuses")


def shared_leaves(o: Options, trial: str, tasks: list[Json], services: Services, out: Out) -> None:
    """SharedLeaves when another open trial holds a leaf of `tasks` (busy.py); with --allow-shared-leaves a note for
    each such leaf instead. A task list that cannot be read refuses a real post and is a note in a dry run or under
    --allow-shared-leaves."""
    try:
        listed = services.tasks()
    except (OSError, ValueError, http.client.HTTPException) as e:  # a response cut short is HTTPException
        why = f"the gateway's task list was not read ({type(e).__name__}: {e}), so the open trials' leaves are unknown"
        if not (o.dry_run or o.allow_shared_leaves):
            raise SystemExit(f"post (nothing posted): {why}") from None
        out(f"note: {why}; a real post refuses" if not o.allow_shared_leaves else f"note: {why}")
        return
    leaves, cal = BZ.plan_leaves(tasks)
    h = BZ.held(listed, trial, leaves, exempt=cal)
    if not h:
        return
    if not o.allow_shared_leaves:
        raise SharedLeaves(trial, h)
    for leaf, ts in h.items():
        out(f"note: --allow-shared-leaves: {leaf} is also in open trial {', '.join(ts)} (posted anyway)")


def compute_text(plan: Json, tasks: list[Json]) -> str:
    """The plan's compute (`compute.lines`): its leaves' caps, in completion tokens under a token scaffold, the totals
    and the bench budget, for the approval text."""
    from prove2me_agent.runtime import compute

    return "\n".join([f"compute: plan {plan['trial']}", *compute.lines(compute.plan_parts(tasks))])


def pin_kind(tasks: list[Json], kind: str) -> list[Json]:
    """Each task queued and pinned as `kind`; PlanError when a task's scaffold may not be claimed as it."""
    out: list[Json] = []
    for t in tasks:
        sp: Json = t["spec"]
        sc = release.scaffold_of(sp.get("scaffold"))
        kinds = release.scaffold_kinds(sc) if sc is not None else []
        if kind not in kinds:
            may = " or ".join(kinds) or "no kind of this release"
            raise P.PlanError(f"--kind {kind}: a task of scaffold {sp.get('scaffold')} is claimed as {may}")
        out.append({**t, "kind": kind, "spec": {**sp, "pins": {**sp["pins"], "kind": kind}}})
    return out


def pin_release(tasks: list[Json], key: str) -> list[Json]:
    """Each task naming the release `key` that runs it: in its spec (with spec version 3, in `v` and in the pins) and
    as its public label; PlanError for a key that is not a release id."""
    if not release.RELEASE_ID_RE.fullmatch(key):
        raise P.PlanError(f"--release {key[:70]!r}: a release id is 3-63 of a-z, 0-9 and '-', not '-' first")
    if LABEL_BAD.search(key):  # the id is a public label: the gateway refuses a task whose label looks like a key
        raise P.PlanError(
            f"--release {key[:70]!r}: it reads like a key (a prefix such as sk- or nt-); name it otherwise"
        )
    v = release.RELEASE_SPEC_VERSION
    return [
        {
            **t,
            "labels": {**t["labels"], "release": key},
            "spec": {**t["spec"], "v": v, "pins": {**t["spec"]["pins"], "spec": v}, "release": key},
        }
        for t in tasks
    ]


def _open(make: Callable[[], T], what: str) -> T:
    try:
        return make()
    except config.ConfigError as e:
        raise SystemExit(f"post: {what}: {e}") from None
