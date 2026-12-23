# SPDX-License-Identifier: Apache-2.0
"""A lane on another release (runtime/worker.py `Lane.code`, release.py `runs_at`, the RELEASE.json feature
`lane_code`): the lane table's `code`, what such a lane claims and how its tasks' pins are checked, the children it
starts (a real child process on the lane's tree), and the poster's `--kind` and `--only`. No gateway, no network."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from prove2me_agent.runtime import cli
from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import release as R
from prove2me_agent.runtime import worker as W
from prove2me_agent.runtime.post import command as PC
from prove2me_agent.runtime.post import plan as P

Json = dict[str, Any]
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "post"
PINS = {"scaffold": "v22", "kind": "p2m-v17", "spec": 2, "harness_min": "0.4.1"}
# what the stand-in release's child writes: the module it ran, its arguments, its lane and its import path
PROBE = """import json, os, sys
from pathlib import Path
Path(os.environ["LANE_PROBE"]).write_text(json.dumps({"file": __file__, "argv": sys.argv[1:],
    "lane": os.environ.get("P2M_LANE"), "path": os.environ.get("PYTHONPATH")}))
"""


def NOLOG(_m: object) -> None:
    """A log that drops what it is given."""


def lane_tree(d: Path, commit: str = "b" * 40, extra: str | None = "v99", rel: Json | None = None) -> Path:
    """A package release as a runner holds it: RELEASE.json (this release's, plus scaffold `extra` claimed as
    p2m-v17), a stand-in child (`__main__.py`, PROBE) and deploy/site."""
    r: Json = rel if rel is not None else {**R.make(commit), "layout": "package"}
    if extra and rel is None:
        r["scaffolds"][extra] = {**r["scaffolds"]["v22"]}
        r["eligibility"]["scaffolds"].append(extra)
    (d / "src" / "prove2me_agent" / "runtime").mkdir(parents=True)
    (d / "src" / "prove2me_agent" / "__init__.py").write_text("")
    (d / "src" / "prove2me_agent" / "runtime" / "__init__.py").write_text("")
    (d / "src" / "prove2me_agent" / "runtime" / "__main__.py").write_text(PROBE)
    (d / "deploy" / "site").mkdir(parents=True)
    (d / "RELEASE.json").write_text(json.dumps(r))
    return d


def table(tmp: Path, *lanes: Json) -> Path:
    f = tmp / "lanes.json"
    f.write_text(json.dumps({"format": 1, "lanes": list(lanes)}))
    return f


def lane(name: str, kinds: str, code: Path | str | None = None) -> Json:
    out: Json = {"name": name, "image": f"img/p2m:{name}", "statement_index": None, "claim_kinds": kinds}
    if code is not None:
        out["code"] = str(code)
    return out


def two_lanes(tmp: Path, log: W.Log = NOLOG, harness: str = "0.4.2") -> W.LaneTable:
    """Lane v17 on the worker's own release (p2m-v17), lane canary on the release at tmp/rel (p2m-v18)."""
    code = lane_tree(tmp / "rel")
    f = table(tmp, lane("v17", "p2m-v17"), lane("canary", "p2m-v18", code))
    return W.read_lane_table(f, tmp, log=log, harness_version=harness)


# ----------------------------------------------------------------------------- the release a lane runs


def test_runs_reads_a_trees_release_as_this_release_has_it(tmp_path: Path) -> None:
    own = R.runs()
    assert own.scaffolds == {name: tuple(R.scaffold_kinds(name)) for name in R.SCAFFOLDS}
    assert (own.model_kinds, own.spec_versions, own.harness_min) == (tuple(R.model_kinds()), (2,), R.harness_min())
    got = R.runs_at(lane_tree(tmp_path / "a", extra=None))
    assert (got.scaffolds, got.model_kinds, got.opt_in_kinds) == (own.scaffolds, own.model_kinds, own.opt_in_kinds)
    assert (got.commit, got.harness_min, got.spec_versions) == ("b" * 40, R.harness_min(), (2,))
    assert "lane_code" in R.make("0" * 40)["features"]
    # a release from before the scaffolds listed their kinds: the claim kind, then the kinds no scaffold owns
    old: Json = {**R.make("c" * 40), "layout": "package"}
    for v in old["scaffolds"].values():
        del v["kinds"]
    assert R.runs_at(lane_tree(tmp_path / "old", rel=old)).scaffolds == own.scaffolds


BROKEN: list[tuple[Callable[[Json], object], str]] = [
    (lambda r: r.pop("layout"), "layout None, not package"),
    (lambda r: r.pop("eligibility"), "no eligibility"),
    (lambda r: r["eligibility"].update(model_kinds="p2m-v17"), "model_kinds is not a list"),
    (lambda r: r["eligibility"].update(spec_versions=[]), "spec_versions"),
    (lambda r: r.update(scaffolds={}), "lists no scaffolds"),
    (lambda r: r["scaffolds"]["v22"].update(kind="p2m-v99"), "is not a model kind"),
    (lambda r: r.update(harness_min="new"), "N.N or N.N.N"),
]


@pytest.mark.parametrize(("change", "says"), BROKEN)
def test_a_tree_that_is_not_a_package_release_does_not_load(
    tmp_path: Path, change: Callable[[Json], object], says: str
) -> None:
    r: Json = {**R.make("c" * 40), "layout": "package"}
    change(r)
    with pytest.raises(ValueError, match=says):
        R.runs_at(lane_tree(tmp_path / "t", rel=r))


def test_a_tree_without_its_files_does_not_load(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"no readable RELEASE\.json"):
        R.runs_at(tmp_path)
    (tmp_path / "RELEASE.json").write_text(json.dumps({**R.make("c" * 40), "layout": "package"}))
    with pytest.raises(ValueError, match=r"__main__\.py"):
        R.runs_at(tmp_path)
    (tmp_path / "RELEASE.json").write_text("[]")
    with pytest.raises(ValueError, match="not an object"):
        R.runs_at(tmp_path)


# ----------------------------------------------------------------------------- the lane table's `code`


def test_each_lane_claims_and_checks_by_its_own_release(tmp_path: Path) -> None:
    t = two_lanes(tmp_path)
    v17, canary = t.lanes
    assert (v17.code, v17.runs, v17.kinds) == (None, None, ("p2m-v17",))
    assert canary.code == tmp_path / "rel" and canary.kinds == ("p2m-v18",)
    assert canary.runs is not None and "v99" in canary.runs.scaffolds and canary.runs.commit == "b" * 40
    assert t.kinds == ["p2m-v17", "p2m-v18"]
    assert t.runs_for("p2m-v18") is canary.runs and t.runs_for("p2m-v17") is R.runs() and t.runs_for(None) is R.runs()
    # a v99 task (a scaffold only the canary's release has) passes on the canary lane, not on the worker's own
    spec = {"v": 2, "scaffold": "v99", "pins": {**PINS, "scaffold": "v99", "kind": "p2m-v18"}}
    assert W.pin_misses(spec, "0.4.2", t.runs_for("p2m-v18")) == []
    assert "scaffold 'v99' is not registered" in W.pin_misses(spec, "0.4.2", t.runs_for("p2m-v17"))[0]
    assert "scaffold 'v99' is not registered" in W.pin_misses(spec, "0.4.2")[0]
    # the slot gate's label check, by the kind's lane
    lab = {"labels": {"scaffold": "v99"}}
    assert W.runnable_label({**lab, "kind": "p2m-v18"}, tmp_path, t) is None
    assert W.runnable_label({**lab, "kind": "p2m-v17"}, tmp_path, t) == "scaffold v99 is not in this release"
    assert W.runnable_label({**lab, "kind": "p2m-v18"}, tmp_path) == "scaffold v99 is not in this release"


def test_a_lane_whose_release_does_not_load_is_left_out_and_the_others_stay(tmp_path: Path) -> None:
    logs: list[str] = []
    bad = tmp_path / "missing"
    t = W.read_lane_table(
        table(tmp_path, lane("v17", "p2m-v17"), lane("canary", "p2m-v18", bad)), tmp_path, log=logs.append
    )
    assert [ln.name for ln in t.lanes] == ["v17"] and t.kinds == ["p2m-v17"]
    why = "no readable RELEASE.json (FileNotFoundError)"
    assert logs == [f"lane table: lane canary: the release at {bad} does not load ({why}); left out"]
    logs.clear()
    t = two_lanes(tmp_path / "h", log=logs.append, harness="0.3.0")  # a release that needs a newer harness
    assert [ln.name for ln in t.lanes] == ["v17"]
    assert "it needs harness" in logs[0] and "this runner has 0.3.0" in logs[0]
    # every lane out: the table is not usable
    with pytest.raises(ValueError, match="no lane of the table claims"):
        W.read_lane_table(table(tmp_path, lane("canary", "p2m-v18", bad)), tmp_path, log=NOLOG)
    # a lane that claims nothing its release has
    logs.clear()
    code = lane_tree(tmp_path / "rel2")
    t = W.read_lane_table(
        table(tmp_path, lane("v17", "p2m-v17"), lane("c", "p2m-v99", code)), tmp_path, log=logs.append
    )
    assert [ln.name for ln in t.lanes] == ["v17"] and "lane c claims nothing in its release" in logs[0]


def test_the_lane_tables_code_field(tmp_path: Path) -> None:
    for bad in ("relative/tree", 5, "/x\n/y", "/" + "x" * 400):
        with pytest.raises(ValueError, match="code"):
            W.read_lane_table(table(tmp_path, lane("v17", "p2m-v17", bad)), tmp_path, log=NOLOG)  # pyright: ignore[reportArgumentType] - the bad values are the test
    # the worker's own tree named as a lane's code: the worker's own release, no other path
    t = W.read_lane_table(table(tmp_path, lane("v17", "p2m-v17", R.CODE_ROOT)), tmp_path, log=NOLOG)
    assert t.lanes[0].code is None and "PYTHONPATH" not in t.env(t.lanes[0])


def test_a_lane_releases_children_import_its_tree_and_the_runners_harness(tmp_path: Path) -> None:
    code = tmp_path / "rel"
    lane_tree(code)
    own = R.CODE_ROOT
    inherited = os.pathsep.join([f"{own}/src", f"{own}/deploy/site", "/h/harness"])
    assert W.lane_path(code, inherited).split(os.pathsep) == [f"{code}/src", f"{code}/deploy/site", "/h/harness"]
    (code / "deploy" / "site").rmdir()  # a tree without locked dependencies: its src/ only
    assert W.lane_path(code, None) == f"{code}/src"
    t = two_lanes(tmp_path / "t")
    env = t.env(t.lanes[1], inherited)
    assert env["PYTHONPATH"].startswith(f"{tmp_path / 't' / 'rel'}/src{os.pathsep}") and env["P2M_LANE"] == "canary"
    assert "PYTHONPATH" not in t.env(t.lanes[0], inherited)


def test_the_worker_runs_a_canary_tasks_child_from_the_lanes_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real child: the harness's checkpoint-task, as a give-back starts it, under the worker's own command line
    (child_command), on the lane's tree: the stand-in release's __main__ answers, with its lane and its path."""
    t = two_lanes(tmp_path)
    probe = tmp_path / "probe.json"
    monkeypatch.setenv("LANE_PROBE", str(probe))
    monkeypatch.delenv("PYTHONPATH", raising=False)
    w = W.Worker(
        object(),
        "w-1",
        tmp_path / "state",
        work=tmp_path / "work",
        child=W.child_command(),
        submit=False,
        lanes=t,
        store=None,
        harness_version="0.4.2",
        log=NOLOG,
    )
    assert w.kinds == ["p2m-v17", "p2m-v18"]
    spec = {"v": 2, "leaf": "N01", "trial": "t90", "scaffold": "v99", "pins": {**PINS, "kind": "p2m-v18"}}
    w.spec_of({"id": "t90-a", "kind": "p2m-v18", "spec": spec})
    w.checkpoint({"task": "t90-a", "spec": spec})
    got = json.loads(probe.read_text())
    assert got["file"] == str(tmp_path / "rel" / "src" / "prove2me_agent" / "runtime" / "__main__.py")
    assert got["argv"][0] == "checkpoint-task" and got["lane"] == "canary"
    assert got["path"].split(os.pathsep)[:2] == [f"{tmp_path}/rel/src", f"{tmp_path}/rel/deploy/site"]
    assert sys.executable == W.child_command()[0]


def test_spec_of_and_start_read_the_lanes_release(tmp_path: Path) -> None:
    class Client:
        def __init__(self) -> None:
            self.fails: list[tuple[Any, ...]] = []

        def fail(self, *a: Any, **_k: Any) -> tuple[int, Json]:
            self.fails.append(a)
            return 200, {"state": "queued"}

    c = Client()
    w = W.Worker(
        c,
        "w-1",
        tmp_path / "state",
        work=tmp_path / "work",
        child=["true"],
        submit=False,
        lanes=two_lanes(tmp_path),
        store=None,
        harness_version="0.4.2",
        log=NOLOG,
    )
    v99: Json = {"v": 2, "leaf": "N01", "trial": "t90", "scaffold": "v99", "pins": {**PINS, "scaffold": "v99"}}
    # claimed as p2m-v17 (the worker's own lane): this release has no v99, so it is given back
    w.start({"id": "t1", "kind": "p2m-v17", "spec": v99}, "l1")
    assert c.fails and "scaffold 'v99' is not registered" in c.fails[0][3]
    # the lane's release's spec versions decide what the worker hands its child
    assert w.spec_of({"id": "t2", "kind": "p2m-v18", "spec": {**v99, "pins": {**v99["pins"], "kind": "p2m-v18"}}})


def test_a_held_canary_task_whose_lane_is_gone_is_given_back_never_run_on_another_release(tmp_path: Path) -> None:
    """After a restart the claimed kind is lost: a held task pinned p2m-v18, on a table without the canary lane, has no
    lane (never the scaffold's own kind's lane), and is given back without a child run or a new checkpoint."""
    only_v17 = W.read_lane_table(table(tmp_path, lane("v17", "p2m-v17")), tmp_path, log=NOLOG, harness_version="0.4.2")
    spec: Json = {"v": 2, "leaf": "N01", "trial": "t90", "scaffold": "v22", "pins": {**PINS, "kind": "p2m-v18"}}
    assert only_v17.lane_of(None, spec) is None
    assert only_v17.lane_of(None, {**spec, "pins": PINS}) is only_v17.lanes[0]
    assert only_v17.lane_of(None, {k: v for k, v in spec.items() if k != "pins"}) is only_v17.lanes[0]

    class Client:
        def __init__(self) -> None:
            self.fails: list[tuple[Any, ...]] = []

        def fail(self, *a: Any, **k: Any) -> tuple[int, Json]:
            self.fails.append((*a, k))
            return 200, {"state": "queued"}

    c, runs = Client(), list[list[str]]()
    w = W.Worker(
        c,
        "w-1",
        tmp_path / "state",
        work=tmp_path / "work",
        child=["false"],
        submit=False,
        lanes=only_v17,
        store=None,
        harness_version="0.4.2",
        log=NOLOG,
    )

    def no_child(cmd: list[str], **_k: Any) -> Any:
        runs.append(cmd)
        raise AssertionError("a child ran")

    w.popen = no_child

    def child_run(cmd: list[str], **_k: Any) -> Any:
        runs.append(cmd)
        return type("R", (), {"returncode": 0})()

    w.run = child_run
    rec: Json = {"task": "t90-a", "lease": "l1", "spec": spec, "phase": "running"}
    w.hold(rec)
    w.execute(rec)
    assert [(f[0], f[2], f[-1]) for f in c.fails] == [("t90-a", "l1", {"requeue": True})]
    assert [cmd[-2] for cmd in runs] == ["cleanup-task"]  # no run-task, no checkpoint-task
    assert w.held() == []


# ----------------------------------------------------------------------------- the poster's kind and smoke set


def post(tmp_path: Path, **kw: Any) -> tuple[list[Json], list[str]]:
    out = tmp_path / "tasks.json"
    lines: list[str] = []
    o = PC.Options(
        plan=FIXTURE / "root" / "plans" / "t35-mh.json",
        trial_file=None,
        root=None,
        dry_run=True,
        allow_pii=False,
        no_bundle=True,
        show_spec=False,
        json_out=out,
        **kw,
    )

    def fail() -> Any:
        raise AssertionError("a dry run reaches no service")

    assert PC.run(o, PC.Services(queue=fail, store=fail, campaigns=fail), lines.append) == 0
    return json.loads(out.read_text()), lines


def test_post_kind_pins_every_task_and_its_follow_ups_keep_it(tmp_path: Path) -> None:
    plain, _ = post(tmp_path)
    tasks, lines = post(tmp_path, kind=R.CANARY_KIND)
    assert len(tasks) == len(plain) == 20
    assert {t["kind"] for t in plain} == {"p2m-v17"} and {t["kind"] for t in tasks} == {R.CANARY_KIND}
    for a, b in zip(plain, tasks, strict=True):
        assert b["spec"]["pins"] == {**a["spec"]["pins"], "kind": R.CANARY_KIND}
        assert list(b["spec"]) == list(a["spec"])  # the spec's keys in the research poster's order
        assert {k: v for k, v in b.items() if k not in ("kind", "spec")} == {
            k: v for k, v in a.items() if k not in ("kind", "spec")
        }
    assert all(x.endswith(f"  kind {R.CANARY_KIND}") for x in lines if x.startswith("would add "))
    # a follow-up task of the leaf (made by the child from the first task's spec) keeps the canary kind
    follow = G.task_record(tasks[0]["spec"], "t35-x-h1", "a hole", 1, "hole", gen=1, parent=tasks[0]["id"])
    assert follow["kind"] == R.CANARY_KIND
    with pytest.raises(SystemExit, match="--kind p2m-v99: a task of scaffold v27 is claimed as p2m-v17 or p2m-v18"):
        post(tmp_path, kind="p2m-v99")


def test_post_only_posts_a_smoke_set(tmp_path: Path) -> None:
    plain, _ = post(tmp_path)
    first = [str(t["spec"]["leaf_id"]) for t in plain[:2]]
    by_name = str(plain[2]["spec"]["leaf"])
    tasks, lines = post(tmp_path, only=(*first, by_name), kind=R.CANARY_KIND)
    assert [t["id"] for t in tasks] == [t["id"] for t in plain[:3]]
    assert sum(x.startswith("would add ") for x in lines) == 3
    with pytest.raises(SystemExit, match="--only: no task of the plan for p2m-000000"):
        post(tmp_path, only=("p2m-000000",))
    assert P.PlanError.__name__ == "PlanError"


def test_the_command_line_takes_kind_and_only(capsys: pytest.CaptureFixture[str]) -> None:
    plan = FIXTURE / "root" / "plans" / "t35.json"
    args = ["--dry-run", "--no-bundle", "--kind", R.CANARY_KIND, "--only", "p2m-a6ee9d"]
    assert cli.main(["post", str(plan), *args]) == 0
    out = capsys.readouterr().out
    assert "would add t35-p2m-a6ee9d-s1" in out and f"kind {R.CANARY_KIND}" in out
