# SPDX-License-Identifier: Apache-2.0
"""The poster (`p2m-runtime post`, runtime/post/): a plan made into the research poster's tasks, byte for byte.

`tests/fixtures/post/root/` is a synthetic trial in the research layout (plans/, trials/, raw/, leaves.jsonl): a
calibration leaf on v22 under a block cap, and 20 moderate-hard leaves on v27 from four selections, as a real trial's
two plans are made. Its leaves, statements and settings are invented. `expected/` holds what the research runtime's
poster (`p2m_queue.py add --dry-run`, its tasks and the lines it printed) made from these files; the package must make
the same bytes."""

from __future__ import annotations

import dataclasses
import hashlib
import http.client
import json
import re
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from aisathome_harness.queue import Reply

from prove2me_agent.runtime import cli, scaffold
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.post import approval as A
from prove2me_agent.runtime.post import bundle as B
from prove2me_agent.runtime.post import busy as BZ
from prove2me_agent.runtime.post import campaign as C
from prove2me_agent.runtime.post import command as PC
from prove2me_agent.runtime.post import plan as P
from prove2me_agent.runtime.post.registry import Registry, RegistryError
from prove2me_agent.runtime.store import BundleError, DirStore

Json = dict[str, Any]
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "post"
PLANS = ("t35", "t35-mh")


class FakeQueue:
    """The queue: 201 for a new id, 200 for one it has (the gateway's idempotent create)."""

    def __init__(self) -> None:
        self.tasks: dict[str, Json] = {}
        self.calls = 0

    def create(self, task: Json) -> Reply:
        self.calls += 1
        if task["id"] in self.tasks:
            return Reply(200, {"task": self.tasks[task["id"]]})
        self.tasks[task["id"]] = task
        return Reply(201, {"task": task})


class FakeCampaigns:
    """The campaign endpoints: a campaign store and the priority records."""

    def __init__(self) -> None:
        self.campaigns: dict[str, Json] = {}
        self.priority: dict[str, Json] = {}
        self.calls: list[tuple[str, str]] = []

    def call(self, method: str, path: str, body: Json | None = None, auth: bool = True) -> tuple[int, Json]:
        self.calls.append((method, path))
        parts = path.split("/")
        cid = parts[2]
        if len(parts) == 4:  # /campaigns/<id>/priority
            if method == "GET":
                return 200, {"priority": self.priority.get(cid, {"campaign": cid, "source": "none"})}
            self.priority[cid] = {**(body or {}), "source": "p2m"}
            return 200, {"priority": self.priority[cid]}
        if method == "GET":
            return (200, {"campaign": self.campaigns[cid]}) if cid in self.campaigns else (404, {"error": "none"})
        code = 200 if cid in self.campaigns else 201
        self.campaigns[cid] = dict(body or {})
        return code, {"campaign": self.campaigns[cid]}


def copy_root(tmp_path: Path) -> Path:
    root = tmp_path / "trial"
    shutil.copytree(FIXTURE / "root", root)
    return root


def opts(plan: Path, **kw: Any) -> PC.Options:
    base: Json = {
        "trial_file": None,
        "root": None,
        "dry_run": True,
        "allow_pii": False,
        "no_bundle": False,
        "show_spec": False,
        "json_out": None,
    }
    return PC.Options(plan=plan, **{**base, **kw})


def services(q: FakeQueue, st: DirStore, gw: FakeCampaigns) -> PC.Services:
    return PC.Services(queue=lambda: q, store=lambda: st, campaigns=lambda: gw, tasks=list)


def no_services() -> PC.Services:
    def fail() -> Any:
        raise AssertionError("a dry run or a refused post reaches no service")

    return PC.Services(queue=fail, store=fail, campaigns=fail, tasks=list)


def edit(path: Path, change: Callable[[Json], object]) -> None:
    doc: Json = json.loads(path.read_text())
    change(doc)
    path.write_text(json.dumps(doc, indent=1) + "\n")


# ----------------------------------------------------------------------------- the research poster's bytes


@pytest.mark.parametrize("name", PLANS)
def test_a_dry_run_makes_the_research_posters_tasks_and_lines(tmp_path: Path, name: str) -> None:
    lines: list[str] = []
    out = tmp_path / "tasks.json"
    rc = PC.run(opts(FIXTURE / "root" / "plans" / f"{name}.json", json_out=out), no_services(), lines.append)
    assert rc == 0
    assert out.read_bytes() == (FIXTURE / "expected" / f"{name}.tasks.json").read_bytes()
    # the research poster's lines, then the budget table of each scaffold the plan runs (ours alone)
    cut = next(i for i, x in enumerate(lines) if x.startswith("budget table: "))
    assert "".join(x + "\n" for x in lines[:cut]) == (FIXTURE / "expected" / f"{name}.stdout.txt").read_text()
    plan = json.loads((FIXTURE / "root" / "plans" / f"{name}.json").read_text())
    # then the plan's compute, in GPU-h for these minute scaffolds
    assert [x.splitlines()[0] for x in lines[cut:]] == [
        f"budget table: scaffold {plan['scaffold']}",
        "compute: plan t35",
    ]
    assert "invariants: ok" in lines[-2]
    assert "completion tokens expected" not in lines[-1] and " GPU-h expected (every leaf at its case cap)" in lines[-1]


def test_the_calibration_leaf_is_cut_to_its_block_cap() -> None:
    root = FIXTURE / "root"
    t = P.tasks(P.load(root / "plans" / "t35.json"), root).tasks[0]
    # 1.5 GPU-h = 90 min: the 10-minute step pre-check and the 20-minute fix round leave round 1 60 minutes
    assert t["spec"]["caps"]["minutes"] == 60
    assert t["spec"]["reserve_min"] == 90
    assert (t["id"], t["kind"], t["order"]) == ("t35-p2m-a6ee9d-s1", "p2m-v17", 35001)


PLAN_CAPS: Json = {"steps": 110, "minutes": 110, "fix_rounds": 1, "fix_steps": 20, "fix_minutes": 20}  # production


def first_outline_spec(name: str) -> Json:
    """A leaf's first outline before its case cap, with the production plan's caps."""
    return {"scaffold": name, "caps": dict(PLAN_CAPS), "v5": {"role": "skeleton", "gen": 1, "task": "t1-p2m-0b0d9e-s1"}}


def keeping_plan_caps(sc: scaffold.Scaffold) -> scaffold.Scaffold:
    """The scaffold with `post.cut_keeps_plan_caps` on (no running scaffold turns it on yet)."""
    d = scaffold.declaration(sc.scaffold)
    d["post"]["cut_keeps_plan_caps"] = True
    return scaffold.from_dict(d)


def test_a_cut_drops_the_fix_round_when_round_one_would_fall_under_the_floor() -> None:
    sc = scaffold.load("v22")
    out = P.within_case_cap(first_outline_spec("v22"), {"gpu_h": 0.5}, sc)  # 30 - 10 (pre-check) - 20 (fix) < 15
    assert out["caps"]["minutes"] == 20
    assert out["caps"]["fix_rounds"] == 0
    assert out["reserve_min"] == 30
    big = P.within_case_cap(first_outline_spec("v22"), {"gpu_h": 10.0}, sc)
    assert big["caps"] == PLAN_CAPS and "reserve_min" not in big and "leaf_caps" not in big


@pytest.mark.parametrize("name", scaffold.SCAFFOLDS)
def test_a_cut_first_outline_keeps_the_plan_caps_only_when_its_scaffold_says_so(name: scaffold.ScaffoldName) -> None:
    sc = scaffold.load(name)
    assert not sc.post.cut_keeps_plan_caps  # every running scaffold keeps the cut it ran with
    # the default lane's 2.0 GPU-h (120 min) under 110 + 1 x 20 + the 10-minute pre-check: round 1 gets 90
    cut_caps = {**PLAN_CAPS, "minutes": 90}
    off = P.within_case_cap(first_outline_spec(name), {"gpu_h": 2.0}, sc)
    assert off == {
        **first_outline_spec(name),
        "case_cap": {"gpu_h": 2.0, "from_gen": 1},
        "caps": cut_caps,
        "reserve_min": 120,
    }
    assert list(off) == ["scaffold", "caps", "v5", "case_cap", "reserve_min"]  # the spec's keys, in the poster's order
    assert TK.child_spec(cast(T.Spec, off), "hole", "t1-p2m-0b0d9e-s1-h0")["caps"] == cut_caps  # its children start cut

    on = P.within_case_cap(first_outline_spec(name), {"gpu_h": 2.0}, keeping_plan_caps(sc))
    assert on == {**off, "leaf_caps": PLAN_CAPS}  # the same cut, the plan's caps kept
    # its children start from the plan's caps
    assert TK.child_spec(cast(T.Spec, on), "hole", "t1-p2m-0b0d9e-s1-h0")["caps"] == PLAN_CAPS
    # the moderate-hard lane's 2.5 GPU-h (150 min) covers the outline's 140: no cut either way
    whole = P.within_case_cap(first_outline_spec(name), {"gpu_h": 2.5}, keeping_plan_caps(sc))
    assert whole == {**first_outline_spec(name), "case_cap": {"gpu_h": 2.5, "from_gen": 1}}


# ----------------------------------------------------------------------------- a real post


def test_a_post_publishes_the_bundles_creates_the_tasks_and_puts_the_campaign(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    q, st, gw = FakeQueue(), DirStore(tmp_path / "store"), FakeCampaigns()
    lines: list[str] = []
    for name in PLANS:
        assert PC.run(opts(root / "plans" / f"{name}.json", dry_run=False), services(q, st, gw), lines.append) == 0
    assert len(q.tasks) == 21
    assert sum(x.startswith("added ") for x in lines) == 21
    assert sum(x.endswith("(uploaded)") for x in lines) == 5
    bundles = {t["spec"]["bundle"] for t in q.tasks.values()}
    for bid in bundles:
        tar = st.get(f"env/trial/{bid}/bundle.tar")
        assert "sha256-" + hashlib.sha256(tar).hexdigest() == bid
        manifest = json.loads(st.get(f"env/trial/{bid}/manifest.json"))
        assert (manifest["id"], manifest["trial"], manifest["format"]) == (bid, "t35", 1)
    camp = gw.campaigns["t35"]
    assert camp["title"] == "Trial 35"
    assert camp["status"] == "running"
    assert camp["labels"]["scaffold"] == "v22 (moderate-hard leaf: v27)"
    assert len(camp["items"]) == 21
    assert camp["text"].split("\n\n") == [
        "Trial 35 runs the calibration leaf on scaffold v22.",
        "Trial 35's 20 moderate-hard leaves on scaffold v27.",
    ]
    assert gw.priority["t35"]["class"] == "trial"

    again: list[str] = []
    for name in PLANS:
        assert PC.run(opts(root / "plans" / f"{name}.json", dry_run=False), services(q, st, gw), again.append) == 0
    assert len(q.tasks) == 21
    assert sum(x.startswith("exists ") for x in again) == 21
    assert sum(x.endswith("(already there)") for x in again) == 5
    assert len(gw.campaigns["t35"]["items"]) == 21


def test_a_refused_create_stops_the_post(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    class Refusing(FakeQueue):
        def create(self, task: Json) -> Reply:
            return Reply(400, {"error": {"message": "labels: bad"}})

    root = copy_root(tmp_path)
    gw = FakeCampaigns()
    rc = PC.run(
        opts(root / "plans" / "t35.json", dry_run=False, no_bundle=True),
        services(Refusing(), DirStore(tmp_path / "s"), gw),
        lambda _: None,
    )
    assert rc == 1
    assert "HTTP 400 labels: bad" in capsys.readouterr().err
    assert gw.calls == []


def test_a_bundle_upload_cut_short_stops_the_post_before_any_task(tmp_path: Path) -> None:
    class CutShort(DirStore):
        def put(self, key: str, data: bytes) -> None:  # a response cut short while the tar is written
            raise http.client.IncompleteRead(b"")

    root = copy_root(tmp_path)
    q, gw = FakeQueue(), FakeCampaigns()
    with pytest.raises(SystemExit, match=r"post \(no task posted\): bundle .*IncompleteRead"):
        PC.run(opts(root / "plans" / "t35.json", dry_run=False), services(q, CutShort(tmp_path / "s"), gw), print)
    assert q.tasks == {} and gw.calls == []


def test_a_tar_in_the_store_that_is_not_its_id_is_refused(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    st = DirStore(tmp_path / "store")
    b = B.build("2000-01-01", root, trial="t35", tooling_commit=None, now="2000-01-06T00:00:00Z")
    assert B.upload(st, b) is True
    assert B.upload(st, b) is False
    st.put(f"env/trial/{b.id}/bundle.tar", b"changed")
    with pytest.raises(BundleError, match="does not match its id"):
        B.upload(st, b)


def test_a_bundle_never_takes_a_symlink(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    (root / "raw" / "2000-01-01" / "mirror" / "link.lean").symlink_to(root / "leaves.jsonl")
    with pytest.raises(BundleError, match="is a symlink"):
        B.files("2000-01-01", root)


# ----------------------------------------------------------------------------- refusals


def test_an_unapproved_trial_is_refused_and_a_dry_run_says_so(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    edit(root / "trials" / "t35.json", lambda d: d.update(approved=None))
    plan = root / "plans" / "t35.json"
    with pytest.raises(SystemExit, match=r"t35\.json has no approval line"):
        PC.run(opts(plan, dry_run=False), no_services(), lambda _: None)
    lines: list[str] = []
    assert PC.run(opts(plan), no_services(), lines.append) == 0
    assert lines[0].startswith("note: t35.json has no approval line") and lines[0].endswith("a real post refuses")


def test_a_plan_not_made_from_the_settings_is_refused(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    edit(root / "plans" / "t35-mh.json", lambda d: d.update(steps=100, case_cap={"gpu_h": 3.0}))
    why = A.unapproved(P.load(root / "plans" / "t35-mh.json"), root / "trials" / "t35.json")
    assert why is not None
    assert "steps: plan 100, settings 110" in why
    assert "scaffold v27 cap 3.0: neither the lane's" in why


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"trial": "bench-v29"}, "posts trials t<N>"),
        ({"trial": "t20"}, "posts trials t<N>"),
        ({"trial": "bench-t35-v27"}, "a paired run's bench"),
        ({"paired_with": "t35"}, "a paired run's bench"),
        ({"trial": "t36"}, "no trial settings file t36.json"),
    ],
)
def test_only_an_approved_trial_is_posted(tmp_path: Path, change: Json, says: str) -> None:
    root = copy_root(tmp_path)
    edit(root / "plans" / "t35.json", lambda d: d.update(change))
    with pytest.raises(SystemExit, match=says):
        PC.run(opts(root / "plans" / "t35.json", dry_run=False), no_services(), lambda _: None)


def test_a_settings_file_of_another_trial_or_shape_is_refused(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    edit(root / "trials" / "t35.json", lambda d: d.update(trial=34))
    with pytest.raises(A.ApprovalError, match="trial 34, the plan's is 35"):
        A.load(root / "trials" / "t35.json", 35)
    edit(root / "trials" / "t35.json", lambda d: d.update(trial=35, plan={}))
    with pytest.raises(A.ApprovalError, match="'submit' is a required property"):
        A.load(root / "trials" / "t35.json", 35)
    (root / "trials" / "t35.json").write_text("{")
    with pytest.raises(A.ApprovalError, match="not JSON"):
        A.load(root / "trials" / "t35.json", 35)


def test_a_split_arm_must_be_marked(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    split = {"candidate": "v27", "share": 0.5, "seed": "t35"}
    edit(root / "trials" / "t35.json", lambda d: d["lanes"]["default"].update(split=split))
    plan = P.load(root / "plans" / "t35.json")
    plan["blocks"].append({"group": "open", "lane": "default", "selection": "2000-01-01", "leaves": []})
    why = A.unapproved(plan, root / "trials" / "t35.json")
    assert why is not None and "the split's control plan" in why
    plan["blocks"][-1]["arm"] = "control"
    assert A.unapproved(plan, root / "trials" / "t35.json") is None
    cand = {**plan, "scaffold": "v27", "pins": A.candidate_pins("v27"), "campaign_part": "candidate arm"}
    cand["blocks"] = [{**plan["blocks"][-1], "arm": "candidate"}]
    assert A.unapproved(cand, root / "trials" / "t35.json") is None
    assert A.candidate_pins("v21") is None
    why = A.unapproved({**cand, "ab": {"scaffold": "v29", "seed": "s"}}, root / "trials" / "t35.json")
    assert why is not None and "ab: plan 'v29', settings None" in why  # the candidate arm's A/B is not approved


def test_a_task_that_breaks_the_spec_contract_is_never_posted(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    edit(root / "plans" / "t35.json", lambda d: d.update(thinking_budget=-1))  # the gateway's; the runtime takes >= 0
    with pytest.raises(
        SystemExit, match=r"(?s)breaks the spec contract\nt35-p2m-a6ee9d-s1: .*thinking_budget: -1 is less"
    ):
        PC.run(opts(root / "plans" / "t35.json", dry_run=False), no_services(), lambda _: None)


def test_a_leaf_the_gateway_would_take_for_personal_data_is_left_out(tmp_path: Path) -> None:
    root = copy_root(tmp_path)

    def mail(d: Json) -> None:
        d["leaves"][0]["natural_language_statement"] += " Write to someone@example.com."

    edit(root / "raw" / "2000-01-01" / "selection.json", mail)
    plan = P.load(root / "plans" / "t35.json")
    out = P.tasks(plan, root)
    assert out.tasks == []
    assert out.left == ["C01: the gateway would refuse it as personal data (1 hits, e.g. email in prompt)"]
    assert P.tasks(plan, root, allow_pii=True).tasks[0]["spec"]["allow_pii"] is True


@pytest.mark.parametrize(
    ("top", "block", "says"),
    [
        ({"scaffold": "v21"}, {}, r"is not a scaffold of this package \(it runs v22, v27"),
        ({"bogus": 1}, {}, "'bogus' does not match"),
        ({}, {"order": 999}, "order 999: 0-998 within a trial's band"),
        ({}, {"group": "open"}, "the calibration lane is the calibration group"),
        ({}, {"classes": {"p2m-ffffff": "easy"}}, "classes must map the block's leaves"),
        ({}, {"rubric": "xyz"}, "the rubric's 12-hex id"),
        ({}, {"skeletons": 0}, "skeletons"),
        ({"pins": {"statement_index": "0123456789ab"}}, {}, "but scaffold v22 runs on 627eb1723e31"),
        ({"pins": {"scaffold": "v27"}}, {}, "but the plan runs 'v22'"),
        ({"pins": {}}, {}, "the index is on, so pin its export"),
        ({"ledger_isolate": True}, {}, "ledger_isolate is for benches"),
        ({}, {"leaves": ["C99"]}, r"unknown leaf id\(s\) \['C99'\]"),
        ({}, {"leaves": ["p2m-ffffff"]}, "p2m-ffffff: not in selection 2000-01-01"),
        ({}, {"leaves": ["C01", "C01"]}, "leaf C01 twice"),
        ({}, {"thinking_budget": 40000}, r"thinking_budget must be -1 or 0\.\.32768"),
    ],
)
def test_a_plan_the_poster_refuses(tmp_path: Path, top: Json, block: Json, says: str) -> None:
    root = copy_root(tmp_path)
    plan = root / "plans" / "t35.json"

    def change(d: Json) -> None:
        d.update(top)
        d["blocks"][0].update(block)

    edit(plan, change)
    with pytest.raises(SystemExit, match=says):
        PC.run(opts(plan, trial_file=root / "missing.json"), no_services(), lambda _: None)


def test_a_plan_outside_plans_needs_the_root(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    plan = tmp_path / "t35.json"
    shutil.copy(root / "plans" / "t35.json", plan)
    with pytest.raises(SystemExit, match="--root"):
        PC.run(opts(plan), no_services(), lambda _: None)
    lines: list[str] = []
    rc = PC.run(opts(plan, root=root, trial_file=root / "trials" / "t35.json"), no_services(), lines.append)
    assert rc == 0
    assert [x for x in lines if x.startswith("would add ")][-1].startswith("would add t35-p2m-a6ee9d-s1")


# ----------------------------------------------------------------------------- the parts


def test_the_registry_refuses_a_theorem_with_two_ids(tmp_path: Path) -> None:
    f = tmp_path / "leaves.jsonl"
    tid = "12345678-1234-1234-1234-123456789abc"
    f.write_text(
        json.dumps({"id": "p2m-123456", "theorem_id": tid})
        + "\n"
        + json.dumps({"id": "p2m-999999", "theorem_id": tid})
        + "\n"
    )
    with pytest.raises(RegistryError, match="has two ids"):
        Registry(f)
    f.write_text(json.dumps({"id": "p2m-123456", "theorem_id": "not-a-uuid"}) + "\n")
    with pytest.raises(RegistryError, match="is not a UUID"):
        Registry(f)
    with pytest.raises(RegistryError, match=r"is not in leaves\.jsonl"):
        Registry(tmp_path / "leaves.jsonl.none").leaf_ref({"id": "X", "theorem_id": tid}, "s")


def test_order_notes_flag_a_hard_block_after_the_default_lane() -> None:
    plan: Json = {"blocks": [{"lane": "default", "leaves": ["a"]}, {"lane": "hard", "leaves": ["b"], "order": 3}]}
    assert P.order_notes(plan) == [
        "hard block b (order 3) comes after the default lane (order 0): put the long leaves first"
    ]
    assert P.order_notes({"blocks": [{"lane": "hard", "leaves": ["b"]}]}) == []


def test_a_campaign_part_with_a_colon_is_put_as_the_trials_own(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    plan = P.load(root / "plans" / "t35-mh.json")
    tasks = P.tasks(plan, root).tasks
    gw, logs = FakeCampaigns(), list[str]()
    assert C.after_post(
        {**plan, "campaign_part": "a: b"}, tasks, gw, Registry(root / "leaves.jsonl"), root, logs.append
    )
    assert gw.campaigns["t35"]["labels"]["scaffold"] == "v27"
    assert gw.campaigns["t35"]["labels"]["budget"] == (
        "one round of 110 steps / 110 min for the outline and for each hole, then one fix round of 20 / 20; "
        "up to 2 tries per task"
    )
    assert not C.after_post({**plan, "trial": "t2"}, tasks, gw, Registry(root / "leaves.jsonl"), root, logs.append)
    assert any("not a trial" in x for x in logs)


def test_a_failing_campaign_never_fails_the_post(tmp_path: Path) -> None:
    class Down(FakeCampaigns):
        def call(self, method: str, path: str, body: Json | None = None, auth: bool = True) -> tuple[int, Json]:
            raise OSError("unreachable")

    root = copy_root(tmp_path)
    plan = P.load(root / "plans" / "t35.json")
    logs: list[str] = []
    ok = C.after_post(plan, P.tasks(plan, root).tasks, Down(), Registry(root / "leaves.jsonl"), root, logs.append)
    assert not ok
    assert logs == ["after post: OSError: unreachable (the trial goes on)"]


def test_an_operators_priority_record_is_kept() -> None:
    gw = FakeCampaigns()
    gw.priority["t35"] = {"class": "bench", "priority": 5, "source": "operator"}
    logs: list[str] = []
    assert C.set_class(gw, "t35", "trial", "why", logs.append) == "kept"
    assert gw.priority["t35"]["class"] == "bench"


def test_the_command_line_posts_a_dry_run(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["post", str(FIXTURE / "root" / "plans" / "t35.json"), "--dry-run", "--show-spec"]) == 0
    out = capsys.readouterr().out
    assert "would add t35-p2m-a6ee9d-s1" in out
    spec = out[out.index("\n{") : out.index("budget table: ")]
    assert json.loads(spec)["id"] == "t35-p2m-a6ee9d-s1"
    assert "budget table: scaffold v22" in out


# ----------------------------------------------------------------------------- what the approval covers


def test_a_block_or_lane_entry_may_not_change_an_approved_setting(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    settings = root / "trials" / "t35.json"
    plan = P.load(root / "plans" / "t35-mh.json")
    assert A.unapproved(plan, settings) is None
    plan["blocks"][0]["minutes"] = 300
    plan["blocks"][1]["outline_min_holes"] = 0
    plan["lanes"] = {"hard": {"fix_rounds": 3}}
    why = A.unapproved(plan, settings)
    assert why is not None
    assert "block 0: minutes 300, settings 110" in why
    assert "block 1: outline_min_holes 0, settings 1" in why
    assert "lanes.hard.fix_rounds: 3, settings 1" in why


def test_disproofs_are_submitted_only_when_the_plan_and_its_approved_settings_say_so(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    settings = root / "trials" / "t35.json"
    plan = P.load(root / "plans" / "t35.json")
    assert all("submit_disproofs" not in t["spec"] for t in P.tasks(plan, root).tasks)  # off by default
    on = {**plan, "submit_disproofs": True}
    why = A.unapproved(on, settings)
    assert why is not None and "submit_disproofs: plan True, but the settings do not approve" in why
    edit(settings, lambda d: d["plan"].update(submit_disproofs=True))
    assert A.unapproved(on, settings) is None
    why = A.unapproved(plan, settings)  # the approved plan says so too
    assert why is not None and "submit_disproofs: plan None, settings True" in why
    specs = [t["spec"] for t in P.tasks(on, root).tasks]
    assert specs and all(sp["submit"] == "auto" and sp["submit_disproofs"] is True for sp in specs)
    with pytest.raises(P.PlanError, match='only with "submit": "auto"'):
        P.tasks({**on, "submit": "off"}, root)


def test_settings_that_say_submit_disproofs_false_approve_a_plan_that_does_not_name_it(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    settings = root / "trials" / "t35.json"
    plan = P.load(root / "plans" / "t35.json")
    edit(settings, lambda d: d["plan"].update(submit_disproofs=False))
    assert A.unapproved(plan, settings) is None
    assert A.unapproved({**plan, "submit_disproofs": False}, settings) is None
    why = A.unapproved({**plan, "submit_disproofs": True}, settings)
    assert why is not None and "submit_disproofs: plan True, settings False" in why


def test_a_blocks_own_case_cap_may_only_be_tighter(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    settings = root / "trials" / "t35.json"
    plan = P.load(root / "plans" / "t35.json")  # the calibration block's 1.5 under the lane's 2.0
    assert plan["blocks"][0]["case_cap"] == {"gpu_h": 1.5}
    assert A.unapproved(plan, settings) is None
    for looser in ({"gpu_h": 4.0}, {"outlines": 3}, None):
        plan["blocks"][0]["case_cap"] = looser
        why = A.unapproved(plan, settings)
        assert why is not None and "looser than the approved 2.0 GPU-h" in why


def v28_mh(root: Path) -> Json:
    """The fixture's moderate-hard plan and settings on scaffold v28, which counts its caps in completion tokens."""
    pins = A.candidate_pins("v28")
    edit(root / "trials" / "t35.json", lambda d: d["lanes"]["moderate_hard"].update(scaffold="v28", pins=pins))
    edit(root / "plans" / "t35-mh.json", lambda d: d.update(scaffold="v28", pins=pins))
    return P.load(root / "plans" / "t35-mh.json")


def test_a_token_scaffolds_cap_is_stated_in_tokens_where_the_approval_refuses(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    settings = root / "trials" / "t35.json"
    plan = v28_mh(root)
    assert A.unapproved(plan, settings) is None
    plan["blocks"][0]["case_cap"] = {"gpu_h": 4.0}
    why = A.unapproved(plan, settings)
    assert why is not None and "looser than the approved 2.5 GPU-h (450,000 completion tokens under v28)" in why
    plan["blocks"][0].pop("case_cap")
    plan["case_cap"] = {"gpu_h": 3.0}
    why = A.unapproved(plan, settings)
    assert why is not None
    assert "scaffold v28 cap 3.0 (540,000 completion tokens under v28): neither the lane's (v22, 2.0, its pins)" in why
    assert "the moderate-hard leaves' (v28, 2.5 (450,000 completion tokens under v28))" in why


def test_a_dry_run_states_a_token_scaffolds_compute_in_tokens(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    v28_mh(root)
    lines: list[str] = []
    assert PC.run(opts(root / "plans" / "t35-mh.json"), no_services(), lines.append) == 0
    assert not any(x.startswith("note: ") and "a real post refuses" in x for x in lines)
    compute = lines[-1].splitlines()
    assert compute[0] == "compute: plan t35"
    assert compute[1] == (
        "- open-hard: 20 leaves on v28, case cap 2.5 GPU-h read as 450,000 completion tokens (630,000 with the "
        "extension to 3.5 GPU-h); time backstop 5.0 GPU-h of model time (7.0 with the extension)"
    )
    assert compute[2] == (
        "- total, 20 leaves: about 9,000,000 completion tokens expected (every leaf at its case cap), at most "
        "12,600,000 completion tokens (every leaf at its extension; a round may end a step past its token cap); model "
        "time at most 140.0 GPU-h (the time backstop)"
    )
    assert compute[3].startswith("- the bench budget, 2,700,000 completion tokens (15 GPU-h at 3,000 a model-minute)")


def test_the_selections_own_settings_file_approves_the_plans_it_writes(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    d: Json = json.loads((Path(__file__).resolve().parents[2] / "examples" / "settings.json").read_text())
    d.update(trial=35, approved="approved: a synthetic trial for the tests")
    for lane, sc in (("default", "v22"), ("moderate_hard", "v27")):
        d["lanes"][lane]["scaffold"] = sc
        d["lanes"][lane]["pins"] = {"scaffold": sc, "harness_min": "0.4.1", "statement_index": "627eb1723e31"}
    f = root / "trials" / "selection-t35.json"
    f.write_text(json.dumps(d))
    plan = P.load(root / "plans" / "t35.json")
    assert A.unapproved(plan, f) is None
    # the limit per source is checked for a plan with default-lane leaves, against the settings' own
    with_leaves = {**plan, "blocks": [{"lane": "default"}]}
    assert plan["per_source"] == 2 and d["selection"]["per_source"] == 1
    assert A.plan_mismatch(with_leaves, A.load(f, 35)) == ["per_source: plan 2, settings 1"]
    d["selection"]["per_source"] = 2
    f.write_text(json.dumps(d))
    assert A.plan_mismatch(with_leaves, A.load(f, 35)) == [] and A.unapproved(plan, f) is None
    assert A.unapproved(P.load(root / "plans" / "t35-mh.json"), f) is None
    d["approved"] = None
    f.write_text(json.dumps(d))
    assert A.unapproved(plan, f) == "selection-t35.json has no approval line (`approved`): the trial is not approved"
    d["lanes"]["default"]["bogus"] = 1
    f.write_text(json.dumps(d))
    with pytest.raises(A.ApprovalError, match="bogus"):
        A.load(f, 35)


def test_earlier_two_lane_settings_approve_one_leaf_per_source(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    d: Json = json.loads((Path(__file__).resolve().parents[2] / "examples" / "settings.json").read_text())
    d.update(trial=35, approved="approved: a synthetic trial for the tests")
    del d["selection"]["leaves"], d["selection"]["per_source"]
    d["selection"]["lane"], d["lanes"]["moderate_hard"]["leaves"] = 14, 8
    f = root / "trials" / "selection-t35.json"
    f.write_text(json.dumps(d))
    assert A.load(f, 35)["selection"] == {"per_source": 1}
    d["selection"]["per_source"] = 2  # the key came with the one trial size: a file mixing the two is refused
    f.write_text(json.dumps(d))
    with pytest.raises(A.ApprovalError, match="selection: False schema does not allow 2"):
        A.load(f, 35)


def test_a_selection_whose_bundle_would_carry_a_leaf_left_out_is_not_published(tmp_path: Path) -> None:
    root = copy_root(tmp_path)

    def mail(d: Json) -> None:
        d["leaves"][0]["natural_language_statement"] += " Write to someone@example.com."

    edit(root / "raw" / "2000-01-05-t35mh" / "selection.json", mail)
    plan = root / "plans" / "t35-mh.json"
    with pytest.raises(SystemExit, match=r"would carry a leaf left out as personal data: N316 \(selection 2000-01-05"):
        PC.run(opts(plan), no_services(), lambda _: None)
    lines: list[str] = []
    assert PC.run(opts(plan, no_bundle=True), no_services(), lines.append) == 0
    assert sum(x.startswith("would add ") for x in lines) == 19
    lines.clear()
    assert PC.run(opts(plan, allow_pii=True), no_services(), lines.append) == 0
    assert sum(x.startswith("would add ") for x in lines) == 20


# ----------------------------------------------------------------------------- a plan's A/B


def test_an_ab_splits_the_plans_leaves_within_their_strata(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    plan = P.load(root / "plans" / "t35-mh.json")
    ids = [str(b["leaves"][0]) for b in plan["blocks"]]
    strata = {lid: ("retried" if k < 8 else "new") for k, lid in enumerate(ids)}
    plan["ab"] = {"scaffold": "v22", "seed": "t35-ab", "strata": strata}
    out = P.tasks(plan, root).tasks
    arms = [t["spec"]["ab"] for t in out]
    assert len(out) == 20 and sum(a["arm"] == "ab" for a in arms) == 10
    for stratum, n in (("retried", 8), ("new", 12)):
        mine = [a for a in arms if a["stratum"] == stratum]
        assert len(mine) == n and sum(a["arm"] == "ab" for a in mine) == n // 2
    for t in out:
        sp, a = t["spec"], t["spec"]["ab"]
        assert sp["scaffold"] == sp["pins"]["scaffold"] == a["scaffold"] == ("v22" if a["arm"] == "ab" else "v27")
        assert a["seed"] == "t35-ab"
    again = P.tasks(plan, root).tasks
    assert [t["spec"]["ab"] for t in again] == arms  # seeded: the same split every time
    other = P.tasks({**plan, "ab": {**plan["ab"], "seed": "t35-ab-2"}}, root).tasks
    assert [t["spec"]["ab"]["arm"] for t in other] != [a["arm"] for a in arms]
    plain = P.tasks(P.load(root / "plans" / "t35-mh.json"), root).tasks
    assert all("ab" not in t["spec"] for t in plain)


def test_the_arms_differ_by_at_most_one_leaf() -> None:
    leaves = [(f"p2m-{k:06x}", "abc"[k % 3]) for k in range(13)]
    arms = P.ab_arms(leaves, "s")
    assert abs(sum(a == "ab" for a in arms.values()) - sum(a == "main" for a in arms.values())) <= 1
    for st in "abc":
        mine = [arms[lid] for lid, s in leaves if s == st]
        assert abs(mine.count("ab") - mine.count("main")) <= 1
    assert P.ab_arms([], "s") == {}


def test_an_ab_needs_another_scaffold_and_the_settings_approval(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    plan = P.load(root / "plans" / "t35-mh.json")
    with pytest.raises(P.PlanError, match="is the plan's own"):
        P.plan_settings({**plan, "ab": {"scaffold": "v27", "seed": "s"}})
    with pytest.raises(P.PlanError, match="is not a scaffold of this package"):
        P.plan_settings({**plan, "ab": {"scaffold": "v9", "seed": "s"}})
    with pytest.raises(P.PlanError, match="scaffold 'v24' is retired"):
        P.plan_settings({**plan, "ab": {"scaffold": "v24", "seed": "s"}})
    ab_plan = {**plan, "ab": {"scaffold": "v22", "seed": "s"}}
    settings = root / "trials" / "t35.json"
    why = A.unapproved(ab_plan, settings)
    assert why is not None and "ab: plan 'v22', settings None" in why
    edit(settings, lambda d: d["lanes"]["moderate_hard"].update(ab={"scaffold": "v22"}))
    assert A.unapproved(ab_plan, settings) is None
    why = A.unapproved(plan, settings)  # the settings split the lane: a plan without its A/B is refused
    assert why is not None and "ab: plan None, settings 'v22'" in why


def test_the_calibration_lane_is_never_split() -> None:
    plan: Json = {"trial": "t35", "scaffold": "v27", "blocks": [], "pins": {"statement_index": "627eb1723e31"}}
    ps = P.plan_settings(plan)
    cal = P.block_settings(
        plan, ps, 0, {"group": "calibration", "lane": "calibration", "selection": "2000-01-01", "leaves": []}
    )
    lane = P.block_settings(plan, ps, 1, {"group": "open", "lane": "default", "selection": "2000-01-01", "leaves": []})
    assert not P.ab_split(cal) and P.ab_split(lane)


def test_preserve_thinking_is_a_bench_arm_a_plan_may_set() -> None:
    """Off unless the plan, a lane or a block says so; a spec carries it only when on (the task spec's schema takes
    it), so a plan without it makes the same specs as before."""
    root = FIXTURE / "root"
    plan = P.load(root / "plans" / "t35.json")
    plain = P.tasks(plan, root).tasks[0]["spec"]
    assert "preserve_thinking" not in plain
    on = P.tasks({**plan, "preserve_thinking": True}, root).tasks[0]["spec"]
    assert on["preserve_thinking"] is True and {k: v for k, v in on.items() if k != "preserve_thinking"} == plain


# ----------------------------------------------------------------------------- a paired run's two benches

PAIRED = ("bench-t35-v22", "bench-t35-v27")


def paired_root(tmp_path: Path, arms: tuple[str, ...] = ("v22", "v27"), listed: bool = False) -> Path:
    """The fixture with trial 35 paired: its settings name a bench per arm (v22, the lane's scaffold, then the
    candidates: `candidate` for one, or the `candidates` list when `listed` or there are more), and each arm's plan
    runs the same two leaves under the trial's settings, submit off, its own ledger."""
    root = copy_root(tmp_path)
    benches = [f"bench-t35-{sc}" for sc in arms]
    ctl, *cs = arms
    cands: Json = {"candidates": cs} if listed or len(cs) > 1 else {"candidate": cs[0]}
    pairing = {"control": ctl, **cands, "benches": benches, "why": "synthetic"}
    edit(root / "trials" / "t35.json", lambda d: d["lanes"]["default"].update(paired=pairing))
    lane = json.loads((root / "plans" / "t35.json").read_text())
    mh = json.loads((root / "plans" / "t35-mh.json").read_text())
    blocks = [{**b, "group": "open", "lane": "default", "order": i + 1} for i, b in enumerate(mh["blocks"][:2])]
    settings = {k: lane[k] for k in json.loads((root / "trials" / "t35.json").read_text())["plan"]}
    for bench, sc in zip(benches, arms, strict=True):
        plan = {
            "trial": bench,
            "scaffold": sc,
            **settings,
            "submit": "off",
            "case_cap": {"gpu_h": 2.0},
            "ledger_isolate": True,
            "paired_with": "t35",
            "pins": lane["pins"] if sc == "v22" else A.candidate_pins(sc),
            "text": f"Trial 35's {sc} arm.",
            "_notes": ["synthetic"],
            "blocks": blocks,
        }
        (root / "plans" / f"{bench}.json").write_text(json.dumps(plan, indent=1) + "\n")
    return root


def test_a_paired_runs_two_benches_are_posted_under_the_trials_approval(tmp_path: Path) -> None:
    root = paired_root(tmp_path)
    q, st, gw = FakeQueue(), DirStore(tmp_path / "store"), FakeCampaigns()
    for bench in PAIRED:
        assert (
            A.unapproved(P.load(root / "plans" / f"{bench}.json"), root / "trials" / "t35.json", root / "plans") is None
        )
        assert PC.run(opts(root / "plans" / f"{bench}.json", dry_run=False), services(q, st, gw), lambda _: None) == 0
    arms = {b: [t for t in q.tasks.values() if t["spec"]["trial"] == b] for b in PAIRED}
    assert [len(ts) for ts in arms.values()] == [2, 2]
    for bench, sc in zip(PAIRED, ("v22", "v27"), strict=True):
        for t in arms[bench]:
            sp = t["spec"]
            assert t["id"] == f"{bench}-{sp['leaf_id']}-s1" and sp["scaffold"] == sc
            assert sp["ledger_isolate"] is True and "submit" not in sp and sp["band"] == 35000

    # the same leaves in the same orders (the trial's band), the same kind: the arms interleave in the claim order
    def by_leaf(b: str) -> dict[str, tuple[int, str]]:
        return {t["spec"]["leaf_id"]: (t["order"], t["kind"]) for t in arms[b]}

    assert by_leaf(PAIRED[0]) == by_leaf(PAIRED[1])
    assert gw.campaigns == {} and gw.priority == {}  # a bench has no campaign and no priority record of its own


def paired_refusal(
    tmp_path: Path, plan_change: Json | None = None, settings: Callable[[Json], object] | None = None
) -> str:
    root = paired_root(tmp_path)
    if settings is not None:
        edit(root / "trials" / "t35.json", settings)
    if plan_change is not None:

        def change(d: Json) -> None:  # None: the key left out
            for k, v in plan_change.items():
                d.pop(k, None) if v is None else d.update({k: v})

        edit(root / "plans" / f"{PAIRED[1]}.json", change)
    with pytest.raises(SystemExit) as e:
        PC.run(opts(root / "plans" / f"{PAIRED[1]}.json", dry_run=False), no_services(), lambda _: None)
    return str(e.value)


def _unapproved(d: Json) -> None:
    d["approved"] = None


def _without_pairing(d: Json) -> None:
    del d["lanes"]["default"]["paired"]


def _other_bench(d: Json) -> None:
    d["lanes"]["default"]["paired"]["benches"] = ["bench-t35-v22", "bench-t35-v29"]
    d["lanes"]["default"]["paired"]["candidate"] = "v29"


def _research_pairing(d: Json) -> None:  # one bench beside the trial's own arm: not a pairing of benches
    d["lanes"]["default"]["paired"] = {"candidate": "v27", "bench": "bench-t35-v27", "why": "synthetic"}


@pytest.mark.parametrize(
    ("plan_change", "settings", "says"),
    [
        (None, _unapproved, r"t35\.json has no approval line"),
        (None, _without_pairing, "no pairing of benches"),
        (None, _research_pairing, "no pairing of benches"),
        (None, _other_bench, "does not name bench-t35-v27"),
        ({"ledger_isolate": False}, None, "ledger_isolate: plan False, want True"),
        ({"submit": "auto"}, None, "submit: plan 'auto', want 'off'"),
        ({"submit": None}, None, "submit: plan None, want 'off'"),
        ({"paired_with": "t34"}, None, "names its trial t35 in `paired_with`"),
        ({"trial": "bench-t34-v27"}, None, "names its trial t34 in `paired_with`"),
        ({"trial": "bench-t35-v29"}, None, "does not name bench-t35-v29"),
        ({"trial": "bench-35-v27"}, None, "not a paired run's bench id"),
        ({"trial": "bench-t1000-v27", "paired_with": "t1000"}, None, "of a trial from 21 to 999"),
        ({"scaffold": "v22", "pins": None}, None, "scaffold: plan 'v22', want 'v27'"),
        ({"steps": 100}, None, "steps: plan 100, settings 110"),
        ({"case_cap": {"gpu_h": 3.0}}, None, r"case_cap: plan \{'gpu_h': 3\.0\}, want \{'gpu_h': 2\.0\}"),
        ({"thinking_budget": 4096}, None, r"keys a paired bench may not set: \['thinking_budget'\]"),
    ],
)
def test_a_paired_bench_is_refused_unless_the_trial_approved_it(
    tmp_path: Path, plan_change: Json | None, settings: Callable[[Json], object] | None, says: str
) -> None:
    assert re.search(says, paired_refusal(tmp_path, plan_change, settings))


def test_a_trial_file_missing_refuses_its_benches(tmp_path: Path) -> None:
    root = paired_root(tmp_path)
    (root / "trials" / "t35.json").unlink()
    with pytest.raises(SystemExit, match=r"needs its trial's settings: no trial settings file t35\.json"):
        PC.run(opts(root / "plans" / f"{PAIRED[1]}.json", dry_run=False), no_services(), lambda _: None)


def test_both_arms_must_run_the_same_blocks(tmp_path: Path) -> None:
    root = paired_root(tmp_path)
    edit(root / "plans" / f"{PAIRED[0]}.json", lambda d: d["blocks"].pop())
    for bench in PAIRED:
        with pytest.raises(SystemExit, match="blocks: not those of bench-t35-v2"):
            PC.run(opts(root / "plans" / f"{bench}.json", dry_run=False), no_services(), lambda _: None)
    (root / "plans" / f"{PAIRED[0]}.json").unlink()
    with pytest.raises(SystemExit, match=r"plans/bench-t35-v22\.json, the plan of another arm, is not beside it"):
        PC.run(opts(root / "plans" / f"{PAIRED[1]}.json", dry_run=False), no_services(), lambda _: None)


def test_a_paired_bench_runs_no_calibration_leaf(tmp_path: Path) -> None:
    root = paired_root(tmp_path)
    cal = json.loads((root / "plans" / "t35.json").read_text())["blocks"][0]
    for bench in PAIRED:
        edit(root / "plans" / f"{bench}.json", lambda d: d["blocks"].append({**cal, "case_cap": {"gpu_h": 1.5}}))
    with pytest.raises(SystemExit, match="the calibration leaf runs in the trial, not in its benches"):
        PC.run(opts(root / "plans" / f"{PAIRED[1]}.json", dry_run=False), no_services(), lambda _: None)


def test_a_bench_plan_never_submits(tmp_path: Path) -> None:
    root = paired_root(tmp_path)
    plan = P.load(root / "plans" / f"{PAIRED[0]}.json")
    for change in ({"submit": "auto"}, {"trial": "bench-x", "paired_with": None, "submit": "auto"}):
        with pytest.raises(P.PlanError, match="submit must be off"):
            P.tasks({**plan, **change}, root)


def test_the_other_arms_plan_must_pass_too(tmp_path: Path) -> None:
    root = paired_root(tmp_path)
    other = root / "plans" / f"{PAIRED[0]}.json"
    blocks = json.loads(other.read_text())["blocks"]
    other.write_text(json.dumps({"blocks": blocks}))  # its blocks alone: no plan
    with pytest.raises(SystemExit, match=r"plans/bench-t35-v22\.json: not a plan of bench-t35-v22"):
        PC.run(opts(root / "plans" / f"{PAIRED[1]}.json", dry_run=False), no_services(), lambda _: None)
    paired_root(tmp_path / "again")
    root = tmp_path / "again" / "trial"
    edit(root / "plans" / f"{PAIRED[0]}.json", lambda d: d.update(submit="auto"))
    with pytest.raises(SystemExit, match=r"the other arm's plan \(bench-t35-v22\) differs .*submit: plan 'auto'"):
        PC.run(opts(root / "plans" / f"{PAIRED[1]}.json", dry_run=False), no_services(), lambda _: None)


def test_a_paired_benchs_blocks_set_nothing_the_approval_does_not_name(tmp_path: Path) -> None:
    root = paired_root(tmp_path)
    for bench in PAIRED:  # the same in both arms, still not approved: outline probes only
        edit(root / "plans" / f"{bench}.json", lambda d: d["blocks"][0].update(probe=True))
    with pytest.raises(SystemExit, match=r"block 0: keys a paired bench may not set: \['probe'\]"):
        PC.run(opts(root / "plans" / f"{PAIRED[1]}.json", dry_run=False), no_services(), lambda _: None)


# ----------------------------------------------------------------------------- a paired run with more candidates

ARMS3 = ("v22", "v27", "v28")  # the control and two candidates, one of them with a token budget


def test_a_paired_run_with_two_candidates_posts_all_three_benches(tmp_path: Path) -> None:
    root = paired_root(tmp_path, ARMS3)
    q, st, gw = FakeQueue(), DirStore(tmp_path / "store"), FakeCampaigns()
    benches = [f"bench-t35-{sc}" for sc in ARMS3]
    for bench in benches:
        f = root / "plans" / f"{bench}.json"
        assert A.unapproved(P.load(f), root / "trials" / "t35.json", root / "plans") is None
        assert PC.run(opts(f, dry_run=False), services(q, st, gw), lambda _: None) == 0
    arms = {b: [t for t in q.tasks.values() if t["spec"]["trial"] == b] for b in benches}
    assert [len(ts) for ts in arms.values()] == [2, 2, 2]
    for bench, sc in zip(benches, ARMS3, strict=True):
        for t in arms[bench]:
            sp = t["spec"]
            assert sp["scaffold"] == sc and sp["ledger_isolate"] is True and "submit" not in sp
            assert sp["band"] == 35000 and (sc == "v22" or (A.candidate_pins(sc) or {}).items() <= sp["pins"].items())
            assert sp["case_cap"]["gpu_h"] == 2.0  # as written; a token-capped scaffold reads it in budget-minutes
    orders = [sorted((t["spec"]["leaf_id"], t["order"]) for t in arms[b]) for b in benches]
    assert orders[0] == orders[1] == orders[2]


def test_one_candidate_as_a_list_is_the_two_arm_form(tmp_path: Path) -> None:
    root = paired_root(tmp_path, listed=True)
    for sc in ("v22", "v27"):
        plan = P.load(root / "plans" / f"bench-t35-{sc}.json")
        assert A.unapproved(plan, root / "trials" / "t35.json", root / "plans") is None


def test_every_arms_plan_must_be_beside_it(tmp_path: Path) -> None:
    root = paired_root(tmp_path, ARMS3)
    (root / "plans" / "bench-t35-v27.json").unlink()
    for sc in ("v22", "v28"):
        with pytest.raises(SystemExit, match=r"plans/bench-t35-v27\.json, the plan of another arm, is not beside it"):
            PC.run(opts(root / "plans" / f"bench-t35-{sc}.json", dry_run=False), no_services(), lambda _: None)


@pytest.mark.parametrize("changed", ARMS3)
def test_blocks_differing_in_any_arm_refuse_every_arm(tmp_path: Path, changed: str) -> None:
    root = paired_root(tmp_path, ARMS3)
    edit(root / "plans" / f"bench-t35-{changed}.json", lambda d: d["blocks"].pop())
    for sc in ARMS3:
        with pytest.raises(SystemExit, match="blocks: not those of bench-t35-v2"):
            PC.run(opts(root / "plans" / f"bench-t35-{sc}.json", dry_run=False), no_services(), lambda _: None)


def test_a_third_arms_plan_must_pass_too(tmp_path: Path) -> None:
    root = paired_root(tmp_path, ARMS3)
    edit(root / "plans" / "bench-t35-v28.json", lambda d: d.update(submit="auto"))
    with pytest.raises(SystemExit, match=r"the other arm's plan \(bench-t35-v28\) differs .*submit: plan 'auto'"):
        PC.run(opts(root / "plans" / "bench-t35-v22.json", dry_run=False), no_services(), lambda _: None)


def _paired(change: Callable[[Json], None]) -> Callable[[Json], None]:
    return lambda d: change(d["lanes"]["default"]["paired"])


@pytest.mark.parametrize(
    ("settings", "says"),
    [
        (_paired(lambda p: p.update(candidates=["v27", "v27"])), r"\['v27'\] named more than once"),
        (_paired(lambda p: p.update(candidates=["v22", "v27"])), r"candidates: 'v22', not another scaffold"),
        (_paired(lambda p: p.update(candidates=["v27", "v99"])), r"candidates: 'v99', not another scaffold"),
        (_paired(lambda p: p.update(candidate="v27")), "at most one of `candidate` .* and `candidates`"),
        (_paired(lambda p: p.pop("candidates")), "no arm besides the control"),
        (_paired(lambda p: p.update(benches=p["benches"][:2])), r"benches: .*, not the arms"),
        (_paired(lambda p: p.update(benches=[*p["benches"], "bench-t35-v29"])), r"benches: .*, not the arms"),
        (_paired(lambda p: p.update(candidates=[])), r"paired/candidates: \[\] should be non-empty"),
    ],
)
def test_a_pairings_candidates_are_checked(tmp_path: Path, settings: Callable[[Json], object], says: str) -> None:
    root = paired_root(tmp_path, ARMS3)
    edit(root / "trials" / "t35.json", settings)
    with pytest.raises(SystemExit) as e:
        PC.run(opts(root / "plans" / "bench-t35-v27.json", dry_run=False), no_services(), lambda _: None)
    assert re.search(says, str(e.value)), str(e.value)


def test_a_pairing_without_benches_is_not_checked_for_a_trials_own_plan(tmp_path: Path) -> None:
    root = copy_root(tmp_path)  # an older note of a pairing (no `benches`): the trial's own plan still posts
    note = {"candidate": None, "bench": "bench-t35-v27", "why": "synthetic"}
    edit(root / "trials" / "t35.json", lambda d: d["lanes"]["default"].update(paired=note))
    assert A.unapproved(P.load(root / "plans" / "t35.json"), root / "trials" / "t35.json") is None


# ----------------------------------------------------------------------------- leaves other open trials hold

HELD = "p2m-35ed0b"  # a leaf of t35-mh
CALIBRATION = "p2m-a6ee9d"  # t35.json's calibration block's leaf


def listed(tid: str, trial: str, leaf: str, state: str = "queued", **kw: Any) -> Json:
    return {"id": tid, "state": state, "labels": {"trial": trial, "leaf": leaf}, **kw}


def held_services(tasks: list[Json]) -> tuple[PC.Services, list[str]]:
    """Services whose queue, store and campaigns must not be reached, and the gateway's task list `tasks`."""
    reached: list[str] = []

    def fail() -> Any:
        reached.append("a service")
        raise AssertionError("a refused post reaches no service")

    return PC.Services(queue=fail, store=fail, campaigns=fail, tasks=lambda: list(tasks)), reached


def test_a_leaf_another_open_trial_holds_refuses_the_whole_post_and_the_dry_run(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    plan = root / "plans" / "t35-mh.json"
    tasks = [
        listed("t40-p2m-35ed0b-s2", "t40", HELD),  # a retried outline: the same leaf
        listed("t40-p2m-35ed0b-s1", "t40", HELD, "failed"),
        listed("t41-p2m-2ae16f-s1", "t41", "p2m-2ae16f", "done"),  # finished, but t41 still runs another leaf
        listed("t41-p2m-ffffff-s1", "t41", "p2m-ffffff", "leased"),
    ]
    sv, reached = held_services(tasks)
    for dry in (False, True):
        with pytest.raises(PC.SharedLeaves) as e:
            PC.run(opts(plan, dry_run=dry), sv, lambda _: None)
        assert e.value.held == {HELD: ["t40"], "p2m-2ae16f": ["t41"]}
        msg = str(e.value.code)
        assert msg.startswith("post (nothing posted): 2 leaves of t35 are in other open trials: ")
        assert f"{HELD} (t40), p2m-2ae16f (t41)" in msg and "--allow-shared-leaves" in msg
    assert reached == []  # no bundle, no task, no campaign


@pytest.mark.parametrize(
    "tasks",
    [
        [listed("t40-p2m-35ed0b-s1", "t40", HELD, "failed")],  # a trial with no open task: its leaves are free
        [listed("t35-p2m-35ed0b-s1", "t35", HELD)],  # the plan's own trial (a repeat post)
        [  # a submit task is no leaf's: it waits on prove2me, so it keeps no trial open
            listed("t40-p2m-35ed0b-s1", "t40", HELD, "done"),
            listed("t40-p2m-35ed0b-submit-0a1b", "t40", HELD, kind="p2m-submit", role="submit"),
        ],
        [listed("t40-p2m-0a0a0a-s1", "t40", "p2m-0a0a0a")],  # another leaf
    ],
)
def test_leaves_no_other_open_trial_holds_post(tmp_path: Path, tasks: list[Json]) -> None:
    root = copy_root(tmp_path)
    q, st, gw = FakeQueue(), DirStore(tmp_path / "store"), FakeCampaigns()
    sv = PC.Services(queue=lambda: q, store=lambda: st, campaigns=lambda: gw, tasks=lambda: list(tasks))
    assert PC.run(opts(root / "plans" / "t35-mh.json", dry_run=False), sv, lambda _: None) == 0
    assert len(q.tasks) == 20


def test_the_calibration_leaf_is_shared_by_every_trial(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    q, st, gw = FakeQueue(), DirStore(tmp_path / "store"), FakeCampaigns()
    tasks = [listed("t34-p2m-a6ee9d-s1", "t34", CALIBRATION, "leased")]
    sv = PC.Services(queue=lambda: q, store=lambda: st, campaigns=lambda: gw, tasks=lambda: list(tasks))
    assert PC.run(opts(root / "plans" / "t35.json", dry_run=False), sv, lambda _: None) == 0
    assert list(q.tasks) == ["t35-p2m-a6ee9d-s1"]
    # the exemption is the plan's calibration block, not the id: the same leaf in another block is held
    edit(root / "plans" / "t35.json", lambda d: d["blocks"][0].update(group="cal-other", lane="default"))
    got, cal = BZ.plan_leaves(P.tasks(P.load(root / "plans" / "t35.json"), root).tasks)
    assert got == [CALIBRATION] and cal == set()
    assert BZ.held(tasks, "t35", got, exempt=cal) == {CALIBRATION: ["t34"]}


def test_allow_shared_leaves_posts_them_and_says_so(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    q, st, gw = FakeQueue(), DirStore(tmp_path / "store"), FakeCampaigns()
    tasks = [listed("bench-t35-v27-p2m-35ed0b-s1", "bench-t35-v27", HELD)]
    sv = PC.Services(queue=lambda: q, store=lambda: st, campaigns=lambda: gw, tasks=lambda: list(tasks))
    lines: list[str] = []
    o = opts(root / "plans" / "t35-mh.json", dry_run=False, allow_shared_leaves=True)
    assert PC.run(o, sv, lines.append) == 0
    assert len(q.tasks) == 20
    assert f"note: --allow-shared-leaves: {HELD} is also in open trial bench-t35-v27 (posted anyway)" in lines


@pytest.mark.parametrize(
    "error", [OSError("gateway down"), http.client.IncompleteRead(b"gateway down"), ValueError("gateway down")]
)
def test_a_task_list_that_cannot_be_read_refuses_a_post_and_is_a_note_in_a_dry_run(
    tmp_path: Path, error: Exception
) -> None:
    root = copy_root(tmp_path)
    plan = root / "plans" / "t35-mh.json"

    def down() -> list[Json]:
        raise error

    sv = dataclasses.replace(no_services(), tasks=down)
    with pytest.raises(
        SystemExit, match=r"\(nothing posted\): the gateway's task list was not read .*(gateway down|IncompleteRead)"
    ):
        PC.run(opts(plan, dry_run=False), sv, lambda _: None)
    lines: list[str] = []
    assert PC.run(opts(plan), sv, lines.append) == 0
    assert any(
        x.startswith("note: the gateway's task list was not read") and x.endswith("a real post refuses") for x in lines
    )


def test_the_command_line_takes_allow_shared_leaves(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = FIXTURE / "root" / "plans" / "t35-mh.json"

    def one(env: Mapping[str, str]) -> list[Json]:
        return [listed("t40-p2m-35ed0b-s1", "t40", HELD)]

    monkeypatch.setattr(BZ, "public_tasks", one)
    with pytest.raises(PC.SharedLeaves):
        cli.main(["post", str(plan), "--dry-run", "--no-bundle"])
    assert cli.main(["post", str(plan), "--dry-run", "--no-bundle", "--allow-shared-leaves"]) == 0


# ----------------------------------------------------------------------------- a paired run's model arm

MODEL_BENCHES = ("bench-t35-v22", "bench-t35-mu")


def model_root(tmp_path: Path) -> Path:
    """Trial 35 paired with a model arm: the control (v22 on the runners' model) and `mu`, v22 with the lane's pins on
    the model `new-model`, the same leaves."""
    root = paired_root(tmp_path)
    (root / "plans" / "bench-t35-v27.json").unlink()
    pairing = {"control": "v22", "models": {"mu": "new-model"}, "benches": list(MODEL_BENCHES), "why": "synthetic"}
    edit(root / "trials" / "t35.json", lambda d: d["lanes"]["default"].update(paired=pairing))
    ctl = json.loads((root / "plans" / "bench-t35-v22.json").read_text())
    arm = {**ctl, "trial": "bench-t35-mu", "model": "new-model", "text": "Trial 35's model arm."}
    (root / "plans" / "bench-t35-mu.json").write_text(json.dumps(arm, indent=1) + "\n")
    return root


def test_a_model_arm_is_posted_with_its_control_under_the_trials_approval(tmp_path: Path) -> None:
    root = model_root(tmp_path)
    q, st, gw = FakeQueue(), DirStore(tmp_path / "store"), FakeCampaigns()
    for bench in MODEL_BENCHES:
        f = root / "plans" / f"{bench}.json"
        assert A.unapproved(P.load(f), root / "trials" / "t35.json", root / "plans") is None
        assert PC.run(opts(f, dry_run=False, release="rel-new"), services(q, st, gw), lambda _: None) == 0
    arms = {b: [t for t in q.tasks.values() if t["spec"]["trial"] == b] for b in MODEL_BENCHES}
    assert [len(ts) for ts in arms.values()] == [2, 2]
    for t in arms["bench-t35-mu"]:
        sp = t["spec"]
        assert sp["model"] == "new-model" and sp["scaffold"] == "v22" and sp["release"] == "rel-new" and sp["v"] == 3
    assert all("model" not in t["spec"] for t in arms["bench-t35-v22"])  # the control: the runners' own model
    lane_pins = {t["spec"]["leaf_id"]: t["spec"]["pins"] for t in arms["bench-t35-v22"]}
    assert {t["spec"]["leaf_id"]: t["spec"]["pins"] for t in arms["bench-t35-mu"]} == lane_pins


def test_a_model_plan_is_posted_only_on_a_named_release(tmp_path: Path) -> None:
    root = model_root(tmp_path)
    with pytest.raises(SystemExit, match=r"names a model \(new-model\): post it with --release"):
        PC.run(opts(root / "plans" / "bench-t35-mu.json"), no_services(), lambda _: None)


def test_a_model_that_reads_like_a_key_is_refused_before_anything_is_posted(tmp_path: Path) -> None:
    root = model_root(tmp_path)
    edit(root / "plans" / "bench-t35-mu.json", lambda d: d.update(model="sk-model"))
    with pytest.raises(SystemExit, match=r"the plan's model reads like a key") as e:
        PC.run(opts(root / "plans" / "bench-t35-mu.json", release="rel-new"), no_services(), lambda _: None)
    assert "sk-model" not in str(e.value)
    edit(root / "plans" / "bench-t35-mu.json", lambda d: d.update(model="xnt-n-0123abcd.x"))
    with pytest.raises(SystemExit, match=r"the plan's model reads like a key"):
        PC.run(opts(root / "plans" / "bench-t35-mu.json", release="rel-new"), no_services(), lambda _: None)


def _model_pairing(change: Callable[[Json], None]) -> Callable[[Json], None]:
    return lambda d: change(d["lanes"]["default"]["paired"])


@pytest.mark.parametrize(
    ("plan_change", "settings", "says"),
    [
        ({"model": "other-model"}, None, r"model: plan 'other-model', want 'new-model'"),
        ({"model": None}, None, r"model: plan None, want 'new-model'"),
        ({"scaffold": "v27", "pins": None}, None, r"scaffold: plan 'v27', want 'v22'"),
        ({"trial": "bench-t35-xx"}, None, "does not name bench-t35-xx"),
        (None, _model_pairing(lambda p: p.update(models={"v28": "new-model"})), r"arm 'v28', not 1-5 of a-z"),
        (None, _model_pairing(lambda p: p.update(models={"mu": "a", "mv": "a"})), r"model 'a' on more than one arm"),
        (None, _model_pairing(lambda p: p.update(benches=["bench-t35-mu"])), "not the arms"),
    ],
)
def test_a_model_arm_is_refused_unless_the_trial_approved_it(
    tmp_path: Path, plan_change: Json | None, settings: Callable[[Json], object] | None, says: str
) -> None:
    root = model_root(tmp_path)
    if settings is not None:
        edit(root / "trials" / "t35.json", settings)
    if plan_change is not None:

        def change(d: Json) -> None:  # None: the key left out
            for k, v in plan_change.items():
                d.pop(k, None) if v is None else d.update({k: v})

        edit(root / "plans" / "bench-t35-mu.json", change)
    with pytest.raises(SystemExit) as e:
        PC.run(opts(root / "plans" / "bench-t35-mu.json", dry_run=False, release="rel-new"), no_services(), print)
    assert re.search(says, str(e.value)), str(e.value)


def test_a_control_arm_may_not_name_a_model(tmp_path: Path) -> None:
    root = model_root(tmp_path)
    edit(root / "plans" / "bench-t35-v22.json", lambda d: d.update(model="new-model"))
    why = A.unapproved(P.load(root / "plans" / "bench-t35-v22.json"), root / "trials" / "t35.json", root / "plans")
    assert why is not None and "model: plan 'new-model', want None" in why


def test_a_trials_plan_may_not_name_a_model(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    plan = P.load(root / "plans" / "t35.json")
    assert A.unapproved(plan, root / "trials" / "t35.json") is None
    why = A.unapproved({**plan, "model": "new-model"}, root / "trials" / "t35.json")
    assert why is not None and "a trial runs the runners' model" in why


def test_a_plans_model_goes_into_every_spec_and_none_without_it() -> None:
    root = FIXTURE / "root"
    plan = P.load(root / "plans" / "t35.json")
    plain = P.tasks(plan, root).tasks
    assert all("model" not in t["spec"] for t in plain)
    named = P.tasks({**plan, "model": "new-model"}, root).tasks
    for a, b in zip(plain, named, strict=True):
        assert b["spec"] == {**a["spec"], "model": "new-model"} and b["labels"] == {**a["labels"], "model": "new-model"}
        assert "model" not in a["labels"]


# ----------------------------------------------------------------------------- a model bench on earlier control results

RESULTS = {"p2m-35ed0b": "t30", "p2m-2ae16f": ["t30", "t31"]}  # the model arm's two leaves


def results_root(tmp_path: Path) -> Path:
    """Trial 35's model arm alone: its control the leaves' earlier runs on v22 (t30, t31), whose plans are beside it."""
    root = model_root(tmp_path)
    (root / "plans" / "bench-t35-v22.json").unlink()
    pairing = {
        "control": "v22",
        "control_results": RESULTS,
        "models": {"mu": "new-model"},
        "benches": ["bench-t35-mu"],
        "why": "synthetic",
    }
    edit(root / "trials" / "t35.json", lambda d: d["lanes"]["default"].update(paired=pairing))
    mh = json.loads((root / "plans" / "t35-mh.json").read_text())
    for n in (30, 31):
        earlier = {**mh, "trial": f"t{n}", "scaffold": "v22"}
        name = f"t{n}.json" if n == 30 else f"t{n}-mh.json"
        (root / "plans" / name).write_text(json.dumps(earlier, indent=1) + "\n")
    return root


def ran(trial: str, leaf: str, state: str = "done", scaffold: str = "v22", suffix: str = "-s1") -> Json:
    return {
        "id": f"{trial}-{leaf}{suffix}",
        "state": state,
        "outcome": "unfinished" if state == "done" else None,
        "labels": {"trial": trial, "leaf": leaf, "scaffold": scaffold},
    }


def baselines() -> list[Json]:
    return [ran("t30", "p2m-35ed0b"), ran("t30", "p2m-2ae16f"), ran("t31", "p2m-2ae16f")]


def post_results(root: Path, tasks: list[Json], dry_run: bool = False) -> tuple[FakeQueue, list[str]]:
    q, st, gw = FakeQueue(), DirStore(root.parent / "store"), FakeCampaigns()
    sv = PC.Services(queue=lambda: q, store=lambda: st, campaigns=lambda: gw, tasks=lambda: list(tasks))
    lines: list[str] = []
    # a dry run lets a still-open earlier leaf through the shared-leaves check, to show the control results' note
    o = opts(root / "plans" / "bench-t35-mu.json", dry_run=dry_run, release="rel-new", allow_shared_leaves=dry_run)
    PC.run(o, sv, lines.append)
    return q, lines


def test_a_model_bench_on_earlier_control_results_is_posted_alone(tmp_path: Path) -> None:
    root = results_root(tmp_path)
    f = root / "plans" / "bench-t35-mu.json"
    assert A.unapproved(P.load(f), root / "trials" / "t35.json", root / "plans") is None
    q, _ = post_results(root, baselines())
    assert sorted(t["spec"]["leaf_id"] for t in q.tasks.values()) == ["p2m-2ae16f", "p2m-35ed0b"]
    for t in q.tasks.values():
        sp = t["spec"]
        assert sp["model"] == "new-model" and sp["scaffold"] == "v22" and "submit" not in sp
        assert sp["ledger_isolate"] is True
    # a submit task of the earlier run is no run of ours; a retried outline beside a finished one is the same leaf
    extra = [*baselines(), ran("t30", "p2m-35ed0b", "done", suffix="-submit-0a1b"), ran("t31", "p2m-2ae16f", "failed")]
    assert len(post_results(results_root(tmp_path / "again"), extra)[0].tasks) == 2


def _drop(leaf: str) -> Callable[[list[Json]], list[Json]]:
    return lambda ts: [t for t in ts if not (t["labels"]["leaf"] == leaf and t["labels"]["trial"] == "t31")]


def _same(ts: list[Json]) -> list[Json]:
    return ts


def _still_open(ts: list[Json]) -> list[Json]:
    return [*ts[:2], ran("t31", "p2m-2ae16f", "leased")]


def _cancelled(ts: list[Json]) -> list[Json]:
    return [*ts[:2], ran("t31", "p2m-2ae16f", "cancelled")]


def _other_scaffold(ts: list[Json]) -> list[Json]:
    return [ran("t30", "p2m-35ed0b", scaffold="v27"), *ts[1:]]


@pytest.mark.parametrize(
    ("settings", "tasks", "plans", "says"),
    [
        (None, _drop("p2m-2ae16f"), None, r"p2m-2ae16f in t31: no task of it on the gateway's task list"),
        (
            None,
            _still_open,
            None,
            r"p2m-2ae16f in t31: a task of it is still open",
        ),
        (
            None,
            _cancelled,
            None,
            r"p2m-2ae16f in t31: no task of it finished \(done\)",
        ),
        (
            None,
            _other_scaffold,
            None,
            r"p2m-35ed0b in t30: ran on \['v27'\], not the control v22 alone",
        ),
        (None, _same, "t31-mh.json", r"p2m-2ae16f in t31: no plan of t31 beside it"),
        (None, _same, "model", r"p2m-35ed0b in t30: its plan names a model"),
        (
            _model_pairing(lambda p: p["control_results"].pop("p2m-35ed0b")),
            _same,
            None,
            r"control_results: no entry for p2m-35ed0b, a leaf of the arm",
        ),
        (
            _model_pairing(lambda p: p["control_results"].update({"p2m-0a0a0a": "t30"})),
            _same,
            None,
            r"control_results: p2m-0a0a0a is not a leaf of the arm",
        ),
    ],
)
def test_a_model_bench_is_refused_when_a_control_result_is_missing(
    tmp_path: Path,
    settings: Callable[[Json], object] | None,
    tasks: Callable[[list[Json]], list[Json]],
    plans: str | None,
    says: str,
) -> None:
    root = results_root(tmp_path)
    if settings is not None:
        edit(root / "trials" / "t35.json", settings)
    if plans == "model":
        edit(root / "plans" / "t30.json", lambda d: d.update(model="other-model"))
    elif plans is not None:
        (root / "plans" / plans).unlink()
    listed_tasks = tasks(baselines())
    with pytest.raises(SystemExit) as e:
        post_results(root, listed_tasks)
    msg = str(e.value)
    assert msg.startswith("post (nothing posted): the model bench's control results"), msg
    assert re.search(says, msg), msg
    _, lines = post_results(root, listed_tasks, dry_run=True)  # a dry run says the same in a note
    assert any(x.startswith("note: the model bench's control results") and re.search(says, x) for x in lines)


@pytest.mark.parametrize(
    ("settings", "says"),
    [
        (  # a scaffold bench still posts its control arm
            _model_pairing(lambda p: p.update(candidate="v27", benches=["bench-t35-mu", "bench-t35-v27"])),
            r"control_results: only a model bench",
        ),
        (_model_pairing(lambda p: p.pop("models")), r"control_results: only a model bench"),
        (
            _model_pairing(lambda p: p["control_results"].update({"p2m-35ed0b": "t35"})),
            r"'t35', not a trial t<M> before",
        ),
        (
            _model_pairing(lambda p: p.update(benches=["bench-t35-v22", "bench-t35-mu"])),
            r"not the arms \['bench-t35-mu'\]",
        ),
        (
            _model_pairing(lambda p: p["control_results"].update({"p2m-35ed0b": []})),
            r"control_results/p2m-35ed0b: \[\] is not valid",
        ),
    ],
)
def test_control_results_are_for_model_benches_only(
    tmp_path: Path, settings: Callable[[Json], object], says: str
) -> None:
    root = results_root(tmp_path)
    edit(root / "trials" / "t35.json", settings)
    with pytest.raises(SystemExit) as e:
        post_results(root, baselines())
    assert re.search(says, str(e.value)), str(e.value)


def test_a_scaffold_bench_with_control_results_is_refused(tmp_path: Path) -> None:
    root = paired_root(tmp_path)  # control v22 and candidate v27, both posted
    edit(
        root / "trials" / "t35.json",
        lambda d: d["lanes"]["default"]["paired"].update(control_results={"p2m-35ed0b": "t30"}),
    )
    with pytest.raises(SystemExit, match=r"control_results: only a model bench"):
        PC.run(opts(root / "plans" / "bench-t35-v27.json", dry_run=False), no_services(), lambda _: None)


def test_a_task_list_that_cannot_be_read_refuses_a_model_bench_on_earlier_results(tmp_path: Path) -> None:
    root = results_root(tmp_path)

    def down() -> list[Json]:
        raise OSError("gateway down")

    sv = dataclasses.replace(no_services(), tasks=down)
    f = root / "plans" / "bench-t35-mu.json"
    with pytest.raises(SystemExit, match=r"task list was not read .* so the control results are unknown"):
        PC.run(opts(f, dry_run=False, release="rel-new"), sv, lambda _: None)
    lines: list[str] = []
    assert PC.run(opts(f, release="rel-new"), sv, lines.append) == 0
    assert any("so the control results are unknown; a real post refuses" in x for x in lines)


def test_an_earlier_plan_that_names_its_leaves_by_alias_runs_them(tmp_path: Path) -> None:
    root = results_root(tmp_path)
    reg = Registry(root / "leaves.jsonl")

    def by_alias(d: Json) -> None:
        for b in d["blocks"]:
            b["leaves"] = [reg.alias_in(x, b["selection"]) for x in b["leaves"]]

    edit(root / "plans" / "t30.json", by_alias)
    named = [x for b in json.loads((root / "plans" / "t30.json").read_text())["blocks"] for x in b["leaves"]]
    assert named and not any(x.startswith("p2m-") for x in named)
    assert len(post_results(root, baselines())[0].tasks) == 2
