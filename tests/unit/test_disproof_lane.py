# SPDX-License-Identifier: Apache-2.0
"""The disproof lane (`selection.disproof_lane`): a selection that takes only the catalog's shortlist of statements a
check judged false with a counterexample, while every other selection keeps leaving out every reading with
false-statement risk."""

from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
from typing import Any, cast

import pytest
from test_catalog import D0, EASY, REV, T0, ListClient, entry, newest_first, row, run_setup, settings, write_readings
from test_units import cand, names, settings_dict

from prove2me_agent.selection import api, catalog, checks, choose, cli, lean, proposal
from prove2me_agent.selection.settings import Settings, SettingsError
from prove2me_agent.selection.shapes import Candidate, FalseRiskCheck

HARD = ["analysis", "long_chain"]
MH = ["long_chain", "standard"]
RESEARCH = ["research"]


def check(**kw: Any) -> FalseRiskCheck:
    c: dict[str, Any] = {
        "reader": "check-reader",
        "at": "2030-01-05T00:00:00Z",
        "false": True,
        "uncertain": False,
        "counterexample": "n = 0",
        "slip": True,
        "note": "a hypothesis is missing",
    }
    return cast(FalseRiskCheck, {**c, **kw})


def risky(r: dict[str, Any], signals: list[str], **kw: Any) -> dict[str, Any]:
    """A catalog entry whose reading has false-statement risk; `kw` are the entry's other keys."""
    rd = {"signals": signals, "trivial": False, "false_risk": True, "uncertain": False, "reader": "r"}
    rd["checked_by"] = "c"
    return entry(r, reading=rd, **kw)


def with_check(x: Candidate, **kw: Any) -> Candidate:
    """`x` with false-statement risk and a check beside its reading."""
    rd = cast(dict[str, Any], x["reading"])
    rd["false_risk"] = True
    rd["false_risk_check"] = check(**kw)
    return x


# ---------------------------------------------------------------------- off: the four exclusions hold


def test_off_the_backlog_leaves_out_a_false_risk_reading_even_with_a_check(tmp_path: Path) -> None:
    rows = [row(k) for k in range(3)]
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())
    cat.save()
    write_readings(
        tmp_path,
        [
            risky(rows[0], MH, false_risk_check=check()),
            risky(rows[1], EASY, false_risk_check=check()),
            entry(rows[2], reading={"signals": EASY, "checked_by": "c"}),
        ],
    )
    cat = catalog.Catalog.load(tmp_path)
    assert set(cat.false_checks) == {"t0000", "t0001"}
    by_id = {r["theorem_id"]: r for r in rows}
    assert [e["theorem_id"] for e in catalog.backlog(cat, {}, by_id, set(), 10, max_closure=4)] == ["t0002"]


def test_off_the_candidate_checks_and_the_fill_leave_out_a_false_risk_reading_even_with_a_check() -> None:
    easy = with_check(cand("e", "E"))
    mh = with_check(cand("h", "H", "moderate-hard"))
    assert not checks.eligible(easy) and not checks.usable(easy)
    assert choose.mh_candidates([mh]) == []
    assert not choose.yield_usable(easy)
    f = choose.fill([easy, mh, cand("ok", "O")], size=3, reserves=1, per_source=1)
    assert names(f["default"]) == ["ok"] and f["moderate_hard"] == [] and f["reserves"] == []


def test_off_a_selection_is_the_same_with_checks_in_the_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fakes import FakeClient

    def once(folder: Path, extra: bool, **sel: Any) -> tuple[bytes, dict[str, Any], dict[str, bytes]]:
        folder.mkdir()
        run, _, rows, answers = run_setup(folder, monkeypatch, source="catalog", backlog=5, **sel)
        if extra:  # a checked false_risk reading for a theorem the fixture left unread
            write_readings(folder / "catalog", [risky(rows[4], EASY, false_risk_check=check())], "2030-02-1.jsonl")

        def client(_cfg: Any, cap: int | None) -> FakeClient:
            return FakeClient({"all": answers}, [D0], cap=cap)

        monkeypatch.setattr(cli, "_client", client)
        cli.main(["run", "--settings", str(folder / "s.json"), "--run", str(run)])
        sel_ = json.loads((run / "dry-run" / "selection.json").read_text())
        for k in ("asof", "run"):
            sel_.pop(k)
        plans = {p.name: p.read_bytes() for p in (run / "dry-run" / "plans").iterdir()}
        return gzip.decompress((run / "result.json.gz").read_bytes()), sel_, plans

    before = once(tmp_path / "a", extra=False)
    assert [x["theorem_id"] for x in before[1]["leaves"]] == ["t0000", "t0001"]
    assert once(tmp_path / "b", extra=True) == before
    assert once(tmp_path / "c", extra=True, disproof_lane=False) == before
    assert "disproof_lane" not in json.loads(before[0])
    assert "disproof_lane" not in before[1]["rules"] and before[1]["rules"]["fill_order"] == [
        "easy",
        "moderate",
        "moderate-hard",
    ]


# ---------------------------------------------------------------------- on: the shortlist only


def test_the_disproof_shortlist_takes_only_checked_false_statements_not_uncertain_first(tmp_path: Path) -> None:
    rows = [row(k) for k in range(14)]
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows[1:])), REV, T0, frozenset())  # t0000 is not open
    cat.save()
    write_readings(
        tmp_path,
        [
            risky(rows[0], HARD, false_risk_check=check()),  # not open
            risky(rows[1], HARD, false_risk_check=check(uncertain=True)),  # uncertain: after the others
            risky(rows[2], HARD, false_risk_check=check()),
            risky(rows[3], EASY, false_risk_check=check()),
            risky(rows[4], HARD, false_risk_check=check(false=False)),  # judged true after all
            risky(rows[5], HARD, false_risk_check=check(counterexample=" \n")),  # no counterexample
            risky(rows[6], HARD),  # no check
            risky(rows[7], RESEARCH, false_risk_check=check()),  # no lane runs a research-level leaf
            entry(rows[8], HARD, false_risk_check=check()),  # a reading with no false-statement risk
            risky(rows[9], HARD, false_risk_check=check()),  # taken
            risky(rows[10], HARD, false_risk_check=check(), tried={"leaf": "x"}),  # a trial took it
            risky(rows[11], HARD, false_risk_check={"false": "yes", "counterexample": "n = 0"}),  # not a check
            risky(rows[12], HARD, false_risk_check=check()),
            risky(rows[13], MH, false_risk_check=check()),
        ],
    )
    # a later line replaces the earlier one, its check included
    write_readings(tmp_path, [risky(rows[12], HARD)], name="2030-02-1.jsonl")
    cat = catalog.Catalog.load(tmp_path)
    by_id = {r["theorem_id"]: r for r in rows}
    got = catalog.disproof_backlog(cat, by_id, {"t0009"}, 10, max_closure=4)
    assert [e["theorem_id"] for e in got] == ["t0003", "t0013", "t0002", "t0001"]
    assert [e["reading_class"] for e in got] == ["easy", "moderate-hard", "hard", "hard"]
    assert [e["uncertain"] for e in got] == [False, False, False, True]
    assert got[0].get("false_risk_check") == check()
    assert catalog.disproof_backlog(cat, by_id, {"t0009"}, 2, max_closure=4) == got[:2]
    cat.status["t0003"]["screen"] = "created by our account"  # a screen it fails now keeps it out
    assert "t0003" not in [e["theorem_id"] for e in catalog.disproof_backlog(cat, by_id, set(), 10, max_closure=4)]
    # the normal backlog takes none of them
    assert catalog.backlog(cat, {}, by_id, set(), 10, max_closure=4) == []


def test_the_disproof_fill_takes_only_checked_false_statements_and_the_uncertain_last() -> None:
    xs = [
        with_check(cand("unsure", "U", "hard"), uncertain=True),
        with_check(cand("h1", "H", "hard")),
        cand("plain", "P"),  # no false-statement risk: never a disproof leaf
        with_check(cand("true", "T"), false=False),
        with_check(cand("bare", "B"), counterexample=""),
        with_check(cand("proved", "R")),
        with_check(cand("e1", "E")),
        with_check(cand("e2", "E", "moderate")),  # a second one of source E
        with_check(cand("mh", "M", "moderate-hard")),
        with_check(cand("deep", "D", "hard")),
    ]
    xs[5]["flags"] = ["status now Proved"]  # the live recheck found it closed
    risk_only = cand("nocheck", "N")
    cast(dict[str, Any], risk_only["reading"])["false_risk"] = True
    research = with_check(cand("res", "Z"))
    cast(dict[str, Any], research["reading"])["class"] = "research-level"
    f = choose.disproof_fill([*xs, risk_only, research], size=4, reserves=2, per_source=1)
    assert names(f["default"]) == ["e1"] and names(f["moderate_hard"]) == ["h1", "mh", "deep"]
    assert names(f["reserves"]) == ["unsure"] and f["shortfall"] == 0
    two = choose.disproof_fill(xs, size=10, reserves=0, per_source=2)
    assert names(two["default"]) == ["e1", "e2"] and two["shortfall"] == 4
    # the normal fill takes none of the checked ones
    assert names(choose.fill(xs, size=10, reserves=0, per_source=2)["default"]) == ["plain"]
    # the limit per source counts every class alike: a moderate-hard leaf need not be its source's only one
    pair = [with_check(cand("e3", "S")), with_check(cand("m3", "S", "moderate-hard"))]
    assert choose.over_limit(pair, 2, disproof=True) == [] and choose.over_limit(pair, 2) == ["S"]
    assert choose.over_limit(pair, 1, disproof=True) == ["S"]


def test_the_shortlist_and_the_fill_rank_by_effort_then_certainty(tmp_path: Path) -> None:
    rows = [row(k) for k in range(7)]
    cat = catalog.Catalog(tmp_path)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())
    cat.save()
    efforts: list[dict[str, Any]] = [
        {},  # no effort: last
        {"effort": "long"},
        {"effort": "medium", "uncertain": True},
        {"effort": "short", "uncertain": True},
        {"effort": "medium"},
        {"effort": "short", "effort_note": "decide on Fin 2"},
        {"effort": "huge"},  # not a known effort: ranked as none, still taken
    ]
    write_readings(tmp_path, [risky(r, HARD, false_risk_check=check(**e)) for r, e in zip(rows, efforts, strict=True)])
    cat = catalog.Catalog.load(tmp_path)
    by_id = {r["theorem_id"]: r for r in rows}
    got = [e["theorem_id"] for e in catalog.disproof_backlog(cat, by_id, set(), 10, max_closure=4)]
    assert got == ["t0005", "t0003", "t0004", "t0002", "t0001", "t0000", "t0006"]
    xs = [with_check(cand(f"x{k}", f"S{k}", "hard"), **e) for k, e in enumerate(efforts)]
    f = choose.disproof_fill(xs, size=7, reserves=0, per_source=1)
    assert names(f["moderate_hard"]) == ["x5", "x3", "x4", "x2", "x1", "x0", "x6"]


def test_a_disproof_selection_needs_the_catalog_and_no_leaves_in_hand(tmp_path: Path) -> None:
    assert not settings(tmp_path, 1).disproof_lane  # off when left out
    assert settings(tmp_path, 1, source="catalog", disproof_lane=True, in_hand={}, mh_in_hand={}).disproof_lane
    with pytest.raises(SettingsError, match='give selection/source "catalog"'):
        settings(tmp_path, 1, disproof_lane=True, in_hand={}, mh_in_hand={})
    with pytest.raises(SettingsError, match="in_hand and selection/mh_in_hand must be"):
        settings(tmp_path, 1, source="catalog", disproof_lane=True)  # the example holds leaves in hand
    with pytest.raises(SettingsError, match="disproof_lane"):
        settings(tmp_path, 1, disproof_lane="yes")


def test_a_disproof_run_takes_the_shortlist_rechecked_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fakes import FakeClient

    run, _, rows, answers = run_setup(tmp_path, monkeypatch, source="catalog", backlog=5, disproof_lane=True)
    cdir = tmp_path / "catalog"
    rows.append(row(5))
    rows.append(row(6))
    cat = catalog.Catalog.load(cdir)
    cat.refresh(ListClient(newest_first(rows)), REV, "2030-01-03T00:00:00", frozenset())
    cat.save()
    write_readings(
        cdir,
        [
            risky(rows[4], HARD, false_risk_check=check(uncertain=True)),
            risky(rows[5], EASY, false_risk_check=check(counterexample="x = 1 | y = 2")),
            risky(rows[6], EASY, false_risk_check=check()),  # proved since the catalog's refresh
        ],
        "2030-02-1.jsonl",
    )
    for r in rows[5:]:
        t = r["theorem_id"]
        answers[api.siblings_path(lean.ns_query(lean.namespace(r["theorem_name"])))] = {"theorems": [], "total": 0}
        answers.update(
            {
                f"/theorems/{t}": {"status": "Open", "audits": [], "visibility": "public"},
                f"/theorems/{t}/submissions?limit=50": {"submissions": []},
                f"/theorems/{t}/decompositions": {"decompositions": []},
                f"/theorems/{t}/missions": {"missions": []},
            }
        )
    answers[f"/theorems/{rows[6]['theorem_id']}"]["status"] = "Proved"
    clients: list[FakeClient] = []

    def client(_cfg: Any, cap: int | None) -> FakeClient:
        clients.append(FakeClient({"all": answers}, [D0], cap=cap))
        return clients[-1]

    monkeypatch.setattr(cli, "_client", client)
    settings_file = str(tmp_path / "s.json")
    cli.main(["run", "--settings", settings_file, "--run", str(run)])
    (c,) = clients
    assert not c.misses  # every request, the namespace lookups included, had a recorded answer
    asked = {p.split("/")[2].split("?")[0] for p in c.paths if p.startswith("/theorems/")}
    assert asked == {"t0004", "t0005", "t0006"}  # the shortlist only: none of the easy readings the fixture has
    assert json.loads(gzip.decompress((run / "result.json.gz").read_bytes()))["disproof_lane"] is True
    saved = json.loads((run / "backlog.json").read_text())
    assert saved["disproof_lane"] is True and [e["theorem_id"] for e in saved["entries"]] == ["t0005", "t0006", "t0004"]
    sel = json.loads((run / "dry-run" / "selection.json").read_text())
    assert [x["theorem_id"] for x in sel["leaves"]] == ["t0005"]  # t0006 is not open any more
    assert [x["theorem_id"] for x in sel["moderate_hard"]] == ["t0004"] and sel["shortfall"] == 0
    assert sel["rules"]["disproof_lane"] is True and sel["rules"]["fill_order"] == ["shortlist"]
    assert sel["filled"] == {"easy": 1, "moderate": 0, "moderate-hard": 0, "hard": 1}
    assert sel["leaves"][0]["reading"]["false_risk_check"]["counterexample"] == "x = 1 | y = 2"
    md = (run / "dry-run" / "proposal.md").read_text()
    assert "Disproof lane: only the catalog's shortlist" in md and "x = 1 \\| y = 2" in md
    plans = {p.name: json.loads(p.read_text()) for p in (run / "dry-run" / "plans").iterdir()}
    main, hard = plans["t99.json"], plans["t99-mh.json"]
    assert main["blocks"][0]["group"] == "calibration"  # the calibration leaf runs first, as in any trial
    assert "judged false (the disproof lane)" in main["text"]
    assert hard["blocks"][0]["classes"] == {sel["moderate_hard"][0]["leaf_id"]: "hard"}
    assert "disproof-lane leaves with a moderate-hard or hard reading (1)" in hard["text"]
    # a resume under settings that no longer say disproof is refused: the backlog was taken for the lane
    d = json.loads((tmp_path / "s.json").read_text())
    d["selection"]["disproof_lane"] = False
    off = Settings.from_dict(d)
    with pytest.raises(SystemExit, match="taken for the disproof lane"):
        cli._from_catalog(argparse.Namespace(run=run, catalog=cdir), off, None)  # pyright: ignore[reportPrivateUsage, reportArgumentType]


def test_a_disproof_proposal_keeps_every_other_selection_as_it_was() -> None:
    x = with_check(cand("e", "E"))
    x["row"] = {"theorem_id": "e"}
    x["created_by"] = "c"
    res: Any = {
        "stopped": "catalog",
        "ranking": {"eligible": 0, "prescreened": {}},
        "ranked": [],
        "lookups": {},
        "requests": 0,
        "items": [],
        "usable": [],
        "assign": {"default": [x], "reserves": [], "shortfall": 0},
        "moderate_hard": [],
    }
    d = settings_dict()
    d["selection"] |= {"leaves": 1, "reserves": 0}
    off = proposal.selection_record(Settings.from_dict(d), res, {}, "2030-01-01T00:00:00", True)
    assert "disproof_lane" not in off["rules"] and set(off["filled"]) == {"easy", "moderate", "moderate-hard"}
    assert "## Counterexamples" not in proposal.markdown(off)
    assert proposal.reserve_lane(cand("r", "R", "hard")) == "hard-reserve"
    assert proposal.reserve_lane(cand("r", "R", "moderate")) == "default-reserve"


# ---------------------------------------------------------------------- the review's fixes


def disproof_settings_dict() -> dict[str, Any]:
    d = settings_dict()
    d["environment"]["mathlib_rev"] = REV
    d["selection"] |= {"source": "catalog", "backlog": 3, "disproof_lane": True, "in_hand": {}, "mh_in_hand": {}}
    return d


@pytest.mark.parametrize("chosen_with", [True, False])
def test_write_refuses_a_choice_made_under_the_other_lane(tmp_path: Path, chosen_with: bool) -> None:
    from prove2me_agent.selection.store import write_json

    res: dict[str, Any] = {"assign": {"default": [], "reserves": [], "shortfall": 0}, "moderate_hard": []}
    if chosen_with:
        res["disproof_lane"] = True
    write_json(tmp_path / "run" / "result.json.gz", res, indent=None)
    d = settings_dict() if chosen_with else disproof_settings_dict()
    (tmp_path / "s.json").write_text(json.dumps(d))
    args = ["write", "--settings", str(tmp_path / "s.json"), "--run", str(tmp_path / "run"), "--state", str(tmp_path)]
    with pytest.raises(SystemExit, match=r"the run chose (with|without) the disproof lane"):
        cli.main([*args, "--dry-run"])
    assert not (tmp_path / "run" / "dry-run").exists()


def test_an_all_hard_disproof_selection_gets_a_calibration_plan_the_poster_can_read(tmp_path: Path) -> None:
    from prove2me_agent.runtime.post import plan as P

    x = with_check(cand("h", "H", "hard"))
    x["row"] = {"theorem_id": "h"}
    x["created_by"] = "c"
    res: Any = {
        "stopped": "catalog",
        "ranking": {"eligible": 0, "prescreened": {}},
        "ranked": [],
        "lookups": {},
        "requests": 0,
        "items": [],
        "usable": [],
        "assign": {"default": [], "reserves": [], "shortfall": 0},
        "moderate_hard": [x],
        "disproof_lane": True,
    }
    s = Settings.from_dict(disproof_settings_dict() | {"date": "2030-01-01"})
    sel = proposal.selection_record(s, res, {}, "2030-01-01T00:00:00", True)
    plans = proposal.plans(s, sel)
    main = plans[f"t{s.trial}.json"]
    assert [b["group"] for b in main["blocks"]] == ["calibration"]  # no block for the selection no one writes
    assert main["campaign_part"] == "calibration leaf" and plans[f"t{s.trial}-mh.json"]["blocks"][0]["leaves"]
    # the poster reads every block's selection, an empty block's too: with one, a calibration plan fails
    root = tmp_path / "trial"
    import shutil

    shutil.copytree(Path(__file__).resolve().parent.parent / "fixtures" / "post" / "root", root)
    cal_only: dict[str, Any] = json.loads((root / "plans" / "t35.json").read_text())
    assert [b["group"] for b in cal_only["blocks"]] == ["calibration"]
    assert [t["spec"]["group"] for t in P.tasks(cal_only, root).tasks] == ["calibration"]
    empty: dict[str, Any] = {
        "group": "open",
        "lane": "default",
        "selection": "2030-01-01-t35",
        "leaves": [],
        "order": 1,
    }
    with pytest.raises(P.PlanError, match="does not read"):
        P.tasks({**cal_only, "blocks": [*cal_only["blocks"], empty]}, root)


def _disproof_plans(**plan: Any) -> dict[str, dict[str, Any]]:
    """The plans a disproof selection with one easy and one hard leaf writes, under settings whose `plan` has `plan`."""
    e, h = with_check(cand("e", "E", "easy")), with_check(cand("h", "H", "hard"))
    for x in (e, h):
        x["row"] = {"theorem_id": x["theorem_id"]}
        x["created_by"] = "c"
    res: Any = {
        "stopped": "catalog",
        "ranking": {"eligible": 0, "prescreened": {}},
        "ranked": [],
        "lookups": {},
        "requests": 0,
        "items": [],
        "usable": [],
        "assign": {"default": [e], "reserves": [], "shortfall": 0},
        "moderate_hard": [h],
        "disproof_lane": True,
    }
    d: dict[str, Any] = disproof_settings_dict() | {"date": "2030-01-01"}
    d["plan"] |= plan
    s = Settings.from_dict(d)
    return proposal.plans(s, proposal.selection_record(s, res, {}, "2030-01-01T00:00:00", True))


def test_submit_disproofs_goes_into_every_plan_and_the_poster_approves_it(tmp_path: Path) -> None:
    from prove2me_agent.runtime.post import approval as A
    from prove2me_agent.runtime.post import plan as P

    plans = _disproof_plans(submit_disproofs=True)
    assert sorted(plans) == ["t32-mh.json", "t32.json"]
    assert all(p["submit"] == "auto" and p["submit_disproofs"] is True and not P.errors(p) for p in plans.values())
    d = disproof_settings_dict()
    d["plan"]["submit_disproofs"] = True
    d["approved"] = "approved: a test"
    (tmp_path / "t32.json").write_text(json.dumps(d))
    assert all(A.unapproved(p, tmp_path / "t32.json") is None for p in plans.values())
    d["plan"]["submit_disproofs"] = False  # the same plans under settings that do not approve disproofs
    (tmp_path / "t32.json").write_text(json.dumps(d))
    assert all("do not approve" in str(A.unapproved(p, tmp_path / "t32.json")) for p in plans.values())


def test_submit_disproofs_off_or_absent_writes_the_plans_as_before(tmp_path: Path) -> None:
    from prove2me_agent.runtime.post import approval as A

    absent = _disproof_plans()
    assert json.dumps(_disproof_plans(submit_disproofs=False)) == json.dumps(absent)
    assert "submit_disproofs" not in json.dumps(absent)
    d: dict[str, Any] = disproof_settings_dict() | {"approved": "approved: a test"}
    d["plan"]["submit_disproofs"] = False  # off said in so many words: the plans that do not name it still pass
    (tmp_path / "t32.json").write_text(json.dumps(d))
    assert all(A.unapproved(p, tmp_path / "t32.json") is None for p in absent.values())


def test_submitting_disproofs_needs_submit_auto() -> None:
    d = disproof_settings_dict()
    d["plan"] |= {"submit": "manual", "submit_disproofs": True}
    with pytest.raises(SettingsError, match='submitted only with plan/submit "auto"'):
        Settings.from_dict(d)
    d["plan"]["submit_disproofs"] = False
    Settings.from_dict(d)


def test_a_resumed_run_drops_what_was_taken_or_marked_tried_since(tmp_path: Path) -> None:
    from prove2me_agent.selection.state import State

    rows = [row(k) for k in range(3)] + [row(3, theorem_id="00000000-0000-0000-0000-000000000003")]
    cdir, run = tmp_path / "catalog", tmp_path / "run"
    run.mkdir()
    cat = catalog.Catalog(cdir)
    cat.refresh(ListClient(newest_first(rows)), REV, T0, frozenset())
    cat.save()
    entries = [
        {"theorem_id": r["theorem_id"], "theorem_name": r["theorem_name"], "reading_class": "hard", "checked": True}
        | {"uncertain": False, "defs": 0, "false_risk_check": check()}
        for r in rows
    ]
    saved: dict[str, Any] = {"catalog_asof": T0, "entries": entries, "rows": {}, "readings": {}, "disproof_lane": True}
    (run / "backlog.json").write_text(json.dumps(saved))
    write_readings(cdir, [risky(rows[2], HARD, tried={"leaf": "x"})])  # a trial took it since: marked tried
    st = State([], {}, {"t0001"}, {}, {}, {}, tmp_path / "state")  # another trial took this one
    d = disproof_settings_dict()
    d["selection"]["platform_broken"] = {rows[3]["theorem_id"]: rows[3]["theorem_name"]}
    s = Settings.from_dict(d)
    _, held, _, _ = cli._from_catalog(argparse.Namespace(run=run, catalog=cdir), s, st)  # pyright: ignore[reportPrivateUsage]
    assert held == ["t0000"]
    # without the catalog a resume still drops what a trial took
    _, held2, _, _ = cli._from_catalog(argparse.Namespace(run=run, catalog=None), s, st)  # pyright: ignore[reportPrivateUsage]
    assert held2 == ["t0000", "t0002"]


# ---------------------------------------------------------------------- the second review's fixes


def test_two_shortlisted_theorems_with_one_name_keep_their_own_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fakes import FakeClient

    run, _, rows, answers = run_setup(
        tmp_path, monkeypatch, source="catalog", backlog=5, disproof_lane=True, per_source=2
    )
    cdir = tmp_path / "catalog"
    twins = [row(5, theorem_name="Twin.lemma"), row(6, theorem_name="Twin.lemma")]
    cat = catalog.Catalog.load(cdir)
    cat.refresh(ListClient(newest_first(rows + twins)), REV, "2030-01-03T00:00:00", frozenset())
    cat.save()
    write_readings(
        cdir,
        [
            risky(twins[0], EASY, false_risk_check=check(counterexample="first: n = 0")),
            risky(twins[1], EASY, false_risk_check=check(counterexample="second: n = 1")),
        ],
        "2030-02-1.jsonl",
    )
    answers[api.siblings_path(lean.ns_query("Twin"))] = {"theorems": [], "total": 0}
    for r in twins:
        t = r["theorem_id"]
        answers[f"/theorems/{t}"] = {"status": "Open", "audits": [], "visibility": "public"}
        answers[f"/theorems/{t}/submissions?limit=50"] = {"submissions": []}
        answers[f"/theorems/{t}/decompositions"] = {"decompositions": []}
        answers[f"/theorems/{t}/missions"] = {"missions": []}

    def client(_cfg: Any, cap: int | None) -> FakeClient:
        return FakeClient({"all": answers}, [D0], cap=cap)

    monkeypatch.setattr(cli, "_client", client)
    cli.main(["run", "--settings", str(tmp_path / "s.json"), "--run", str(run)])
    sel = json.loads((run / "dry-run" / "selection.json").read_text())
    got = {x["theorem_id"]: x["reading"]["false_risk_check"]["counterexample"] for x in sel["leaves"]}
    assert got == {"t0005": "first: n = 0", "t0006": "second: n = 1"}


def test_write_refuses_leaves_taken_or_marked_tried_since_the_run(tmp_path: Path) -> None:
    from prove2me_agent.selection.state import State
    from prove2me_agent.selection.store import write_json

    taken, tried, fine = (with_check(cand(n, n.upper())) for n in ("a", "b", "c"))
    res: dict[str, Any] = {
        "assign": {"default": [taken, tried, fine], "reserves": [], "shortfall": 0},
        "moderate_hard": [],
        "disproof_lane": True,
    }
    write_json(tmp_path / "run" / "result.json.gz", res, indent=None)
    (tmp_path / "s.json").write_text(json.dumps(disproof_settings_dict()))
    State([], {}, {"a"}, {}, {}, {}, tmp_path / "state").save()  # another trial took "a" after the run
    cdir = tmp_path / "catalog"
    write_readings(cdir, [{"theorem_id": "b", "theorem_name": "b", "tried": {"leaf": "x"}}])
    args = ["write", "--settings", str(tmp_path / "s.json"), "--run", str(tmp_path / "run")]
    args += ["--state", str(tmp_path / "state"), "--catalog", str(cdir), "--dry-run"]
    with pytest.raises(SystemExit, match=r"write: 2 chosen leaves were taken .* since the run \(a, b\)"):
        cli.main(args)
    assert not (tmp_path / "run" / "dry-run").exists()
    # a leaf in hand is a retry: taken by an earlier trial on purpose
    held = Settings.from_dict(settings_dict() | {"selection": settings_dict()["selection"] | {"in_hand": {}}})
    hand = next(iter(held.mh_in_hand))
    st = State([], {}, {hand}, {}, {}, {}, tmp_path / "state2")
    a = argparse.Namespace(catalog=None)
    assert cli._taken_since(a, held, st, [hand, "a"]) == []  # pyright: ignore[reportPrivateUsage]


def test_a_check_keeps_only_its_known_fields_and_no_personal_data(tmp_path: Path) -> None:
    rows = [row(k) for k in range(3)]
    raw = {
        **check(note="ask someone@example.org", effort="short", effort_note="two lines"),
        "extra": "not kept",
    }
    write_readings(
        tmp_path,
        [
            risky(rows[0], HARD, false_risk_check=raw),
            risky(rows[1], HARD, false_risk_check=check(counterexample="see someone@example.org")),
            risky(rows[2], HARD, false_risk_check=check(effort="huge", slip="yes")),
        ],
    )
    _, _, got = catalog.read_readings(tmp_path)
    assert got["t0000"] == {
        "false": True,
        "uncertain": False,
        "counterexample": "n = 0",
        "reader": "check-reader",
        "at": "2030-01-05T00:00:00Z",
        "slip": True,
        "effort": "short",
        "effort_note": "two lines",
    }  # the note with an address is dropped, and the extra field
    assert got["t0001"]["counterexample"] == "" and not catalog.disproof_ready(got["t0001"])
    assert "effort" not in got["t0002"] and "slip" not in got["t0002"]
