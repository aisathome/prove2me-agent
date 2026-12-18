# SPDX-License-Identifier: Apache-2.0
"""Scaffold v25: v23 with two of v24's features on, the resume from the ledger (`resume`) and a leaf's follow-ups at its
trial's band (`depth_first`), and every other key v23's. Its texts, messages, caps and budget are v23's
(`tests/snapshots`: its budget table is v23's; `test_runtime_prompts`: it renders v23's messages), and it is posted
alone or as an A/B arm against v23."""

from __future__ import annotations

import copy
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import release, scaffold, spec
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.post import approval as A
from prove2me_agent.runtime.post import command as PC
from prove2me_agent.runtime.post import plan as P

Json = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "post"
V25_KEYS = {"resume", "depth_first"}  # what v25 takes from v24


def test_v25_is_v23_with_resume_and_depth_first() -> None:
    d23, d24, d25 = (scaffold.declaration(n) for n in ("v23", "v24", "v25"))
    assert set(d25) == set(d23)
    assert {k for k in d23 if d23[k] != d25[k]} == {"scaffold"} | V25_KEYS
    assert {k: d25[k] for k in V25_KEYS} == {k: d24[k] for k in V25_KEYS}
    v23, v25 = scaffold.load("v23"), scaffold.load("v25")
    assert v25.scaffold == "v25" and v25.claim_kind == v23.claim_kind
    assert v25.texts.by_name == v23.texts.by_name and v25.messages == v23.messages
    # none of v24's other rules: no stop-loss, box, continuation, sibling reserve, new caps, exit message, stray watch
    assert (v25.stop_loss, v25.step_continuation, v25.sibling_reserve_min, v25.outline_cap) == (False, False, 0, None)
    assert (v25.budget_exit_message, v25.stray_action_watch, v25.step_order) == (False, False, "outline")
    assert v25.extension == v23.extension and v25.post == v23.post and v25.second_try == v23.second_try


def test_v25s_budget_is_v23s() -> None:
    rg = BT.regime_from_settings(json.loads((ROOT / "examples" / "settings.json").read_text()), "moderate_hard")
    v23, v25 = scaffold.load("v23"), scaffold.load("v25")
    assert BT.first_try_delta(v23, v25, rg) == [] and BT.delta(v23, v25, rg) == []
    assert BT.violations(BT.rows(v25, rg)) == []


def test_v25_is_claimed_as_v23_is() -> None:
    assert release.scaffold_kinds("v25") == release.scaffold_kinds("v23") == ["p2m-v17", release.CANARY_KIND]
    assert "v25" in release.eligibility()["scaffolds"]


def test_a_task_spec_may_name_v25() -> None:
    from test_runtime_units import SPECS

    doc = copy.deepcopy(SPECS["hole"])
    doc["scaffold"] = "v25"
    doc["pins"]["scaffold"] = "v25"
    assert spec.check(doc).scaffold == "v25"


def test_v25_claims_follow_ups_at_the_trials_band_and_starts_steps_in_v23s_order(tmp_path: Path) -> None:
    """`depth_first` as v24 has it; the steps' order (`step_order`) and the siblings' funding v23's."""
    from test_runtime_v24_rules import manifest, record
    from test_runtime_v24_rules import spec_ as spec24

    led = Ledger(DirStore(tmp_path / "bucket"), "env")
    m = manifest(led, n=3)
    for sc, order in (("v23", 9004), ("v24", 9000), ("v25", 9000)):
        assert TK.child_order(spec24(sc=sc), 9004) == order, sc
    rows = {sc: [r["index"] for r in TK.step_rows(spec24(sc=sc), m, ST.rows_of(m))] for sc in ("v23", "v24", "v25")}
    assert rows["v25"] == rows["v23"] == [0, 1, 2] != rows["v24"]
    tasks = TK.next_tasks(spec24(sc="v25"), m, {"next": "start", "holes": [0, 2]}, led, 9004, record)
    assert [t["order"] for t in tasks] == [9000, 9000]


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "trial"
    shutil.copytree(FIXTURE / "root", root)
    return root


def _edit(path: Path, change: Callable[[Json], object]) -> None:
    doc: Json = json.loads(path.read_text())
    change(doc)
    path.write_text(json.dumps(doc, indent=1) + "\n")


def _opts(plan: Path, **kw: Any) -> PC.Options:
    base: Json = {"trial_file": None, "root": None, "allow_pii": False, "no_bundle": True, "show_spec": False}
    return PC.Options(plan=plan, dry_run=True, json_out=None, **{**base, **kw})


def _services() -> PC.Services:
    def fail() -> Any:
        raise AssertionError("a dry run reaches no service")

    return PC.Services(queue=fail, store=fail, campaigns=fail)


def test_v25_is_posted_alone_on_the_canary_kind(tmp_path: Path) -> None:
    root = _root(tmp_path)
    plan, settings = root / "plans" / "t35-mh.json", root / "trials" / "t35.json"
    _edit(plan, lambda d: d.update(scaffold="v25", pins={**d["pins"], "scaffold": "v25"}))
    _edit(settings, lambda d: d["lanes"]["moderate_hard"].update(scaffold="v25", pins={"scaffold": "v25"}))
    lines: list[str] = []
    assert PC.run(_opts(plan, kind=release.CANARY_KIND), _services(), lines.append) == 0
    adds = [x for x in lines if x.startswith("would add ")]
    assert len(adds) == 20 and all("  v25  " in x and x.endswith(f"kind {release.CANARY_KIND}") for x in adds)
    assert any(x.startswith("budget table: scaffold v25") for x in lines)
    tasks = P.tasks(P.load(plan), root).tasks
    assert {t["spec"]["scaffold"] for t in tasks} == {"v25"}
    assert all(t["spec"]["caps"] == {**t["spec"]["caps"], "minutes": 110, "fix_rounds": 1} for t in tasks)
    assert all("leaf_caps" not in t["spec"] for t in tasks)  # no outline cap: the plan's caps, as v23's


def test_v25_is_an_ab_arm_against_v23(tmp_path: Path) -> None:
    root = _root(tmp_path)
    plan, settings = root / "plans" / "t35-mh.json", root / "trials" / "t35.json"
    ids = [str(b["leaves"][0]) for b in P.load(plan)["blocks"]]
    strata = {lid: ("failed-before" if k < 10 else "new") for k, lid in enumerate(ids)}
    _edit(plan, lambda d: d.update(ab={"scaffold": "v25", "seed": "ab-1", "strata": strata}))
    _edit(settings, lambda d: d["lanes"]["moderate_hard"].update(ab={"scaffold": "v25"}))
    assert A.unapproved(P.load(plan), settings) is None
    out = P.tasks(P.load(plan), root).tasks
    arms = [t["spec"]["ab"] for t in out]
    for stratum in ("failed-before", "new"):
        mine = [a for a in arms if a["stratum"] == stratum]
        assert len(mine) == 10 and sum(a["arm"] == "ab" for a in mine) == 5
    for t in out:
        sp, a = t["spec"], t["spec"]["ab"]
        assert sp["scaffold"] == sp["pins"]["scaffold"] == a["scaffold"] == ("v25" if a["arm"] == "ab" else "v23")
        assert sp["caps"]["minutes"] == 110 and sp["case_cap"]["gpu_h"] == 2.5  # each arm the same caps
    lines: list[str] = []
    assert PC.run(_opts(plan, kind=release.CANARY_KIND), _services(), lines.append) == 0
    tables = [x.splitlines()[0] for x in lines if x.startswith("budget table: ")]
    assert tables == ["budget table: scaffold v23", "budget table: scaffold v25"]
