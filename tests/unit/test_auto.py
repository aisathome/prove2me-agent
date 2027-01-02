# SPDX-License-Identifier: Apache-2.0
"""`p2m-select auto`: one trial from a synthetic catalog, task list, register and recorded recheck (no network)."""

from __future__ import annotations

import gzip
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.runtime import compute, release
from prove2me_agent.runtime.post import approval
from prove2me_agent.runtime.post import trialwrite as TW
from prove2me_agent.selection import api, auto, autorules, catalog, cli, recheck, retry, tasklist
from prove2me_agent.selection import taken as T
from prove2me_agent.selection.cache import Cache
from prove2me_agent.selection.failed_pool import ENDED
from prove2me_agent.selection.lookups import empty_snapshot
from prove2me_agent.selection.shapes import Row

Json = dict[str, Any]
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "auto-rules.json"
REV = str(TW.environment()["mathlib_rev"])
NOW = "2000-01-08T09:00:00Z"
EASY = ["few_defs", "short_chain", "standard"]
MODERATE = ["few_defs"]
MH = ["long_chain", "standard"]
CAL = "p2m-a6ee9d"  # the fixture register's calibration leaf (C01, selection 2000-01-01)
RETRY_SEL = "2000-01-05-t35mh"


def tid(k: int) -> str:
    return f"{k:06x}aa-0000-4000-8000-{k:012x}"


def row(k: int, source: str, **kw: Any) -> Row:
    name = f"{source}.lemma_{k}"
    r: Row = {
        "theorem_id": tid(k),
        "theorem_name": name,
        "theorem_title": f"A synthetic statement {k}",
        "status": "Open",
        "created_at": f"2000-01-01T00:00:{k % 60:02d}",
        "created_by_username": "creator-x",
        "tags": [],
        "preamble": "import Mathlib\n",
        "formal_statement": f"theorem {name} (n : Nat) : n + {k} = {k} + n := by\n  sorry\n",
        "natural_language_statement": "Addition commutes.",
        "source": None,
        "deprecated_at": None,
        "mathlib_rev": REV,
        "visibility": "public",
    }
    return {**r, **kw}


def entry(r: Row, signals: list[str], **kw: Any) -> Json:
    rd = {"signals": signals, "trivial": False, "false_risk": False, "uncertain": False, "reader": "r"}
    rd |= {"checked_by": "c", "note": "a synthetic reading"} | cast(Json, kw.pop("reading", {}))
    return {
        "theorem_id": r["theorem_id"],
        "theorem_name": r["theorem_name"],
        "origin": "catalog pass",
        "reading": rd,
    } | kw


def write_catalog(folder: Path, rows: list[Row], entries: list[Json], closed: frozenset[str] = frozenset()) -> None:
    (folder / "rows").mkdir(parents=True)
    with gzip.open(folder / "rows" / "2000-01-01-1.jsonl.gz", "wt", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
    (folder / "status").mkdir()
    (folder / "status" / "2000-01-1.jsonl").write_text(
        "".join(
            json.dumps(
                {
                    "theorem_id": r["theorem_id"],
                    "theorem_name": r["theorem_name"],
                    "created_at": r["created_at"],
                    "first_seen": "2000-01-07T00:00:00",
                    "closed_seen": None,
                    "open": r["theorem_id"] not in closed,
                    "screen": None,
                }
            )
            + "\n"
            for r in rows
        )
    )
    meta = {"asof": "2000-01-07T00:00:00", "complete": True, "rev": REV, "reached": None, "rows": len(rows)}
    (folder / "meta.json").write_text(json.dumps(meta))
    (folder / "readings").mkdir()
    (folder / "readings" / "2000-01-1.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries))


def task(tid_: str, state: str = "done", outcome: str | None = None, **labels: Any) -> Json:
    trial, leaf = tid_.split("-p2m-")[0], "p2m-" + tid_.split("-p2m-")[1][:6]
    return {
        "id": tid_,
        "state": state,
        "outcome": outcome,
        "model_min": 30.0,
        "created_at": "2000-01-05T00:00:00Z",
        "finished_at": None if state not in ENDED else "2000-01-06T00:00:00Z",
        "labels": {"trial": trial, "leaf": leaf, "selection": RETRY_SEL, "scaffold": "v28", **labels},
    }


def first_lines(root: Path) -> dict[str, Json]:
    out: dict[str, Json] = {}
    for line in (root / "leaves.jsonl").read_text().splitlines():
        x = json.loads(line)
        out.setdefault(x["id"], x)
    return out


def retry_tasks(root: Path) -> list[Json]:
    """t35 ran the fixture's t35mh leaves: the first closed 1 of 2 steps, the second 0 of 3, the third proved."""
    lids = [lid for lid, x in first_lines(root).items() if x["selection"] == RETRY_SEL]
    a, b, c = lids[0], lids[1], lids[2]
    return [
        task(f"t35-{a}-s1", outcome="outline", hole_states="1=open 2=open"),
        task(f"t35-{a}-s1-h01", outcome="proved"),
        task(f"t35-{a}-s1-h02", outcome="unfinished"),
        task(f"t35-{b}-s1", outcome="outline", hole_states="1=open 2=open 3=prepass"),
        task(f"t35-{b}-s1-h01", outcome="unfinished"),
        task(f"t35-{c}-s1", outcome="proved"),
        task(f"t35-{CAL}-s1", outcome="unfinished"),
    ]


def rules(tmp_path: Path, **over: Any) -> Path:
    r = cast(Json, json.loads(EXAMPLE.read_text()))
    r |= {"size": 4, "new": 2, "retries": 2, "reserves": {"new": 1, "retries": 1}, "platform_broken": {}}
    r["calibration"] |= {"leaf": CAL, "alias": "C01", "selection": "2000-01-01"}
    r["recheck"] = {"request_budget": 100, "new_window": 2, "new_max": 4, "retry_window": 2, "retry_max": 6}
    for k, v in over.items():
        r[k] = v
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(r))
    return p


def items_for(
    rows: list[Row], lids: dict[str, str], new: set[str], entries: list[Json], *, failed: frozenset[str] = frozenset()
) -> list[Json]:
    """Recorded recheck records: every row passes as the catalog shows it, but `failed` (leaf ids) are Proved."""
    readings = auto.readings_by_name({e["theorem_id"]: e for e in entries})
    chk = recheck.Unchecked({}, readings, "accepted_or_pending", frozenset(), 4)
    out: list[Json] = []
    for r in rows:
        lid = lids[r["theorem_id"]]
        half = "new easy" if r["theorem_id"] in new else "failed x"
        x = cast(Json, chk.check(r, lid, half))
        x["notes"] = []
        if lid in failed:
            x["status"] = "Proved"
        out.append(x)
    return out


class World:
    """The inputs of one run, in `tmp_path`."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.root = tmp_path / "root"
        shutil.copytree(FIXTURES / "post" / "root", self.root)
        self.new_rows = [
            row(1, "DemoA"),  # easy
            row(2, "DemoA"),  # easy, same source
            row(3, "DemoA"),  # easy, same source: over per_source 2
            row(4, "DemoB"),  # moderate
            row(5, "DemoC"),  # moderate-hard
            row(6, "DemoD"),  # moderate-hard
            row(7, "DemoE"),  # trivial
            row(8, "DemoF", preamble="import Mathlib\n\ndef g (n : Nat) : Nat := n\n"),  # declares a definition
        ]
        self.entries = [
            entry(self.new_rows[0], EASY),
            entry(self.new_rows[1], EASY),
            entry(self.new_rows[2], EASY),
            entry(self.new_rows[3], MODERATE),
            entry(self.new_rows[4], MH),
            entry(self.new_rows[5], MH),
            entry(self.new_rows[6], EASY, reading={"trivial": True}),
            entry(self.new_rows[7], EASY),
        ]
        write_catalog(self.catalog, self.new_rows, self.entries)
        self.tasks = retry_tasks(self.root)
        self.write_tasks()

    @property
    def catalog(self) -> Path:
        return self.tmp / "catalog"

    @property
    def out(self) -> Path:
        return self.tmp / "out"

    def write_tasks(self) -> None:
        (self.tmp / "tasks.json").write_text(json.dumps({"fetched": NOW, "tasks": self.tasks}))

    def retry_rows(self) -> list[Row]:
        sel = cast(Json, json.loads((self.root / "raw" / RETRY_SEL / "selection.json").read_text()))
        return [
            cast(Row, {**x, "created_by_username": None, "status": "Open", "mathlib_rev": REV})
            for x in cast(list[Json], sel["leaves"])
        ]

    def recorded(self, failed: frozenset[str] = frozenset()) -> Path:
        reg = first_lines(self.root)
        by_tid = {x["theorem_id"]: lid for lid, x in reg.items()}
        lids = {r["theorem_id"]: auto.leaf_of(r["theorem_id"]) for r in self.new_rows} | by_tid
        new = {r["theorem_id"] for r in self.new_rows}
        doc = {
            "asof": NOW,
            "items": items_for([*self.new_rows, *self.retry_rows()], lids, new, self.entries, failed=failed),
        }
        p = self.tmp / "recheck.json"
        p.write_text(json.dumps(doc))
        return p

    def argv(self, *extra: str, rules_path: Path | None = None) -> list[str]:
        return [
            "auto",
            "--rules",
            str(rules_path or rules(self.tmp)),
            "--catalog",
            str(self.catalog),
            "--tasks",
            str(self.tmp / "tasks.json"),
            "--out",
            str(self.out),
            "--registry",
            str(self.root / "leaves.jsonl"),
            "--selections",
            str(self.root / "raw"),
            "--now",
            NOW,
            *extra,
        ]

    def report(self) -> Json:
        return cast(Json, json.loads((self.out / "auto.json").read_text()))


@pytest.fixture
def w(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.delenv("P2M_API_KEY", raising=False)
    return World(tmp_path)


# ---------------------------------------------------------------------- the whole run


def test_a_run_writes_a_root_the_poster_takes(w: World) -> None:
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()))) == 0
    rep = w.report()
    assert rep["decision"] == "written" and rep["trial"] == "t36"
    new = [x["leaf"] for x in rep["new"]]
    assert new == [auto.leaf_of(tid(1)), auto.leaf_of(tid(2))]  # easy first, two from one source
    assert [x["leaf"] for x in rep["new_reserves"]] == [auto.leaf_of(tid(4))]  # the third DemoA is over per_source
    assert rep["pool"]["easy_moderate_out"] == {tid(7): "trivial", tid(8): "declares its own definitions"}
    reg = first_lines(w.root)
    lids = [lid for lid, x in reg.items() if x["selection"] == RETRY_SEL]
    assert rep["retry_out"][lids[2]] == "proved"
    assert [x["leaf"] for x in rep["retries"]][:1] == [lids[0]]  # half its steps closed: first
    assert rep["retries"][0]["class_source"] == "default" and rep["retries"][0]["frac"] == 0.5
    assert rep["rules_sha256"] and rep["supply"]["easy"] == {"non_orphan": 1, "orphan": 0, "unknown": 0}

    main = cast(Json, json.loads((w.out / "plans" / "t36-mh.json").read_text()))
    cal = cast(Json, json.loads((w.out / "plans" / "t36.json").read_text()))
    assert main["scaffold"] == "v28" and main["case_cap"] == {"gpu_h": 2.5} and main["per_source"] == 2
    lanes = [(b["lane"], b["selection"], b.get("case_cap")) for b in main["blocks"]]
    assert lanes[:2] == [("default", "2000-01-08-t36", {"gpu_h": 2.0})] * 2
    assert {x[0] for x in lanes[2:]} == {"continuation"} and {x[1] for x in lanes[2:]} == {RETRY_SEL}
    assert cal["campaign_part"] == "calibration leaf" and cal["blocks"][0]["leaves"] == [CAL]
    assert cal["blocks"][0]["case_cap"] == {"gpu_h": 1.5} and cal["scaffold"] == "v22"
    added = [x for x in first_lines(w.out).values() if x["selection"] == "2000-01-08-t36"]
    assert [x["id"] for x in added] == new
    assert (w.out / "raw" / RETRY_SEL / "selection.json").is_file()
    assert (w.out / "raw" / "2000-01-01" / "selection.json").is_file()

    settings = w.out / "trials" / "t36.json"
    assert json.loads(settings.read_text())["approved"] is None
    assert approval.unapproved(main, settings) is not None  # no approval line: not posted
    d = cast(Json, json.loads(settings.read_text()))
    d["approved"] = "a test approval"
    settings.write_text(json.dumps(d))
    assert approval.unapproved(main, settings) is None
    assert approval.unapproved(cal, settings) is None


def test_a_candidate_that_fails_the_recheck_is_replaced_by_the_next(w: World) -> None:
    gone = auto.leaf_of(tid(2))
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded(failed=frozenset({gone}))))) == 0
    rep = w.report()
    assert [x["leaf"] for x in rep["new"]] == [auto.leaf_of(tid(1)), auto.leaf_of(tid(3))]
    assert rep["recheck_out"][gone] == ["status Proved"]


def gone(*ks: int) -> frozenset[str]:
    return frozenset(auto.leaf_of(tid(k)) for k in ks)


def test_a_short_new_half_is_filled_with_retries_and_written(w: World) -> None:
    p = rules(w.tmp, size=4, new=3, retries=1)
    argv = w.argv("--replay", "--recheck-from", str(w.recorded(failed=gone(4, 5, 6))), rules_path=p)
    assert cli.main(argv) == 0
    rep = w.report()
    assert rep["decision"] == "written"
    assert rep["reason"] == "the new half is 1 short (2 of 3), 1 more retry fills it: 4 of 4 leaves"
    assert len(rep["new"]) == 2 and len(rep["retries"]) == 2 and len(rep["retry_reserves"]) == 1
    assert rep["shortfall"] == {"new": 1, "retries": 0, "trial": 0}
    assert rep["short"] | {"text": ""} == {
        "new": 1,
        "retries": 0,
        "retries_for_new": 1,
        "leaves": 4,
        "size": 4,
        "min_leaves": 2,
        "posts": True,
        "text": "",
    }
    main = cast(Json, json.loads((w.out / "plans" / "t36-mh.json").read_text()))
    assert [b["lane"] for b in main["blocks"]] == ["default", "default", "continuation", "continuation"]
    assert "Short of the rules' 3 new and 1 retries: the new half is 1 short (2 of 3)" in main["text"]
    settings = cast(Json, json.loads((w.out / "trials" / "t36.json").read_text()))
    assert settings["selection"]["chosen"] == {"new": 2, "retries": 2} and settings["selection"]["new"] == 3


def test_a_full_trial_names_no_shortage(w: World) -> None:
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()))) == 0
    rep = w.report()
    assert rep["short"] is None and "reason" not in rep and rep["shortfall"] == {"new": 0, "retries": 0, "trial": 0}
    main = cast(Json, json.loads((w.out / "plans" / "t36-mh.json").read_text()))
    assert "Short" not in main["text"]
    assert "chosen" not in json.loads((w.out / "trials" / "t36.json").read_text())["selection"]


def test_too_few_retries_as_well_writes_a_smaller_trial(w: World) -> None:
    p = rules(w.tmp, size=10, new=6, retries=4)  # the world has four retries: the four places more stay open
    argv = w.argv("--replay", "--recheck-from", str(w.recorded(failed=gone(4, 5, 6))), rules_path=p)
    assert cli.main(argv) == 0
    rep = w.report()
    assert rep["reason"] == "the new half is 4 short (2 of 6): 6 of 10 leaves"
    assert rep["short"]["posts"] and rep["shortfall"] == {"new": 4, "retries": 0, "trial": 4}
    assert (w.out / "plans" / "t36-mh.json").is_file()


def test_a_trial_under_half_its_size_writes_nothing_but_the_record(w: World) -> None:
    p = rules(w.tmp, size=12, new=10, retries=2)
    argv = w.argv("--replay", "--recheck-from", str(w.recorded(failed=gone(2, 3, 4, 5, 6))), rules_path=p)
    assert cli.main(argv) == auto_cli_short()
    rep = w.report()
    assert rep["decision"] == "short" and not rep["short"]["posts"]
    assert rep["reason"] == (
        "the new half is 9 short (1 of 10), 2 more retries fill part of it: 5 of 12 leaves; "
        "under the 6 a trial is written with"
    )
    assert sorted(p.name for p in w.out.iterdir()) == ["auto.json"]


def test_no_new_leaf_writes_nothing_but_the_record(w: World) -> None:
    p = rules(w.tmp, size=4, new=2, retries=2)
    argv = w.argv("--replay", "--recheck-from", str(w.recorded(failed=gone(1, 2, 3, 4, 5, 6))), rules_path=p)
    assert cli.main(argv) == auto_cli_short()
    rep = w.report()
    assert rep["decision"] == "short" and rep["new"] == [] and len(rep["retries"]) == 4
    assert rep["reason"].startswith("the new half is 2 short (0 of 2)") and "no new leaf" in rep["reason"]
    assert sorted(p.name for p in w.out.iterdir()) == ["auto.json"]


def test_the_record_counts_where_the_new_halfs_candidates_went(w: World) -> None:
    p = rules(w.tmp, size=6, new=4, retries=2)
    argv = w.argv("--replay", "--recheck-from", str(w.recorded(failed=gone(4, 5))), rules_path=p)
    assert cli.main(argv) == 0
    assert w.report()["new_half"] == {
        "wanted": 4,
        "pool": {"easy": 3, "moderate": 1, "moderate-hard": 2},
        "rechecked": 6,
        "failed": 2,
        "failed_by_cause": {"no longer open": 2},
        "passed": 4,
        "passed_orphans": 0,
        "chosen": 3,
        "reserves": 0,
        "passed_not_taken": {"its source gave its leaves already (per_source)": 1},
        "not_rechecked": {"no answer (budget spent, or no recorded result)": 0, "never reached": 0},
        "stopped": "every candidate was rechecked",
    }


def test_a_failed_candidate_has_one_cause() -> None:
    proved = ["status Proved", "status now Proved", "closure: closure of 5 definition modules (max 4)"]
    assert auto.cause(proved) == "no longer open"
    assert auto.cause(["closure: definition X not resolved"]) == "definitions closure"
    assert auto.cause(["1 accepted or pending submission(s) on prove2me"]) == "a submission on prove2me"
    assert auto.cause(["parent A.b is proved", "likely proved by reuse (proved siblings)"]) == (
        "parent proved or not checked"
    )
    assert auto.cause(["likely proved by reuse (proved siblings)"]) == "likely proved by reuse"
    assert auto.cause(["statement changed or not read"]) == "statement changed or not read"
    assert auto.cause(["a reviewer flagged the statement"]) == auto.OTHER_CAUSE
    assert auto.cause(["status None", "statement changed or not read"]) == "status not read"


def test_the_recheck_that_stops_at_new_max_says_so_and_counts_what_it_never_reached(w: World) -> None:
    p = rules(w.tmp, size=8, new=6, retries=2)
    r = cast(Json, json.loads(p.read_text()))
    r["recheck"] |= {"new_window": 1, "new_max": 1}
    p.write_text(json.dumps(r))
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()), rules_path=p)) == 0
    half = w.report()["new_half"]
    assert half["stopped"] == "the recheck's 1 moderate-hard candidates (new_max)"
    assert half["rechecked"] == 5 and half["not_rechecked"]["never reached"] == 1


def auto_cli_short() -> int:
    from prove2me_agent.selection import auto_cli

    return auto_cli.EXIT_SHORT


def test_a_theorem_only_the_old_state_took_is_refused_and_listed(w: World) -> None:
    seed = w.tmp / "seed.json"
    seed.write_text(json.dumps([tid(1)]))
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()), "--taken-seed", str(seed))) == 0
    rep = w.report()
    assert auto.leaf_of(tid(1)) not in [x["leaf"] for x in rep["new"]]
    assert rep["taken"]["only_in_old_state"] == [tid(1)]
    assert rep["pool"]["easy_moderate_out"][tid(1)] == "taken (state)"


def test_every_exclusion_of_the_new_half_is_named(w: World) -> None:
    extra = [row(k, f"DemoX{k}") for k in range(20, 28)]
    own = row(28, "DemoOwn", created_by_username="us")
    entries = [
        entry(extra[0], EASY, not_read=True),
        entry(extra[1], EASY, defs_shortened=True),
        entry(extra[2], EASY, reading={"false_risk": True}),
        entry(extra[3], EASY),  # platform_broken
        entry(extra[4], EASY, reading={"checked_by": None}),
        entry(extra[5], EASY, tried=True),
        entry(extra[6], ["research"]),  # research-level: no reason, no class it could take
        {"theorem_id": extra[7]["theorem_id"], "theorem_name": extra[7]["theorem_name"]},  # no reading at all
        entry(own, EASY),
    ]
    shutil.rmtree(w.catalog)
    write_catalog(w.catalog, [*w.new_rows, *extra, own], [*w.entries, *entries])
    st = w.catalog / "status" / "2000-01-1.jsonl"
    lines = [cast(Json, json.loads(x)) for x in st.read_text().splitlines()]
    lines[0]["screen"] = "a synthetic screen"
    st.write_text("".join(json.dumps(x) + "\n" for x in lines))
    p = rules(w.tmp, platform_broken={extra[3]["theorem_id"]: "x"}, own_accounts=["us"])
    assert cli.main(w.argv("--dry-run", rules_path=p)) == 0
    out = w.report()["pool"]["easy_moderate_out"]
    assert out == {
        tid(1): "static screen: a synthetic screen",
        tid(7): "trivial",
        tid(8): "declares its own definitions",
        tid(20): "not read",
        tid(21): "read from shortened definitions",
        tid(22): "false-statement risk",
        tid(23): "platform_broken",
        tid(24): "no check reading",
        tid(25): "taken (catalog)",
        tid(28): "one of our own accounts",
    }


def test_a_live_check_that_failed_only_for_good_keeps_a_theorem_out(w: World) -> None:
    extra = [row(k, f"DemoL{k}") for k in range(30, 36)]

    def mark(*out: str) -> Json:
        check = {"at": "2000-01-02T00:00:00", "by": "a check", "status": "Open", "out": list(out), "defs_failed": []}
        return {"live_check": check}

    entries = [
        entry(extra[0], EASY, **mark("closure: definition Demo_Defs not resolved")),
        entry(extra[1], EASY, **mark("closure: closure of 6 definition modules (max 4)")),
        entry(extra[2], EASY, **mark("closure: closure of 5 definition modules (max 4)")),  # the rules allow 5
        entry(extra[3], EASY, **mark("closure: definition Demo_Defs not resolved", "status now Proved")),
        entry(extra[4], EASY, **mark("1 accepted or pending submission(s) on prove2me")),
        entry(extra[5], EASY, **mark()),  # passed
    ]
    shutil.rmtree(w.catalog)
    write_catalog(w.catalog, [*w.new_rows, *extra], [*w.entries, *entries])
    assert cli.main(w.argv("--dry-run", rules_path=rules(w.tmp, max_closure=5))) == 0
    pool = w.report()["pool"]
    assert {k: v for k, v in pool["easy_moderate_out"].items() if k in {tid(k) for k in range(30, 36)}} == {
        tid(30): auto.PERMANENT_UNRESOLVED,
        tid(31): auto.PERMANENT_CLOSURE,
    }
    assert pool["out_by_reason"][auto.PERMANENT_UNRESOLVED] == 1 and pool["out_by_reason"][auto.PERMANENT_CLOSURE] == 1


@pytest.mark.parametrize(
    ("out", "failed", "limit", "why"),
    [
        (["closure: closure of more than 4 definition modules"], [], 4, auto.PERMANENT_CLOSURE),
        (["closure: closure of more than 4 definition modules"], [], 5, None),
        (["closure: closure of 6 definition modules (max 4)"], None, 4, auto.PERMANENT_CLOSURE),
        (["closure: definition X not resolved"], [], 4, auto.PERMANENT_UNRESOLVED),
        (["closure: definition X not resolved"], ["X"], 4, None),  # its lookup failed: it may resolve later
        (["closure: definition X not resolved"], None, 4, None),  # a mark that does not say
        (
            ["closure: definition X not resolved; closure of 5 definition modules (max 4)"],
            [],
            4,
            auto.PERMANENT_UNRESOLVED,
        ),
        (["closure: definition X not resolved; closure of 5 definition modules (max 4)"], [], 5, None),
        (["closure: definition X not resolved; closure of 5 definition modu"], [], 4, None),  # cut: unread part
        (["closure: import cycle at X"], [], 4, None),
        ([], [], 4, None),
    ],
)
def test_permanent_recheck_out_reads_the_flags(
    out: list[str], failed: list[str] | None, limit: int, why: str | None
) -> None:
    mark: Json = {"out": out} | ({} if failed is None else {"defs_failed": failed})
    assert auto.permanent_recheck_out(mark, limit) == why
    assert auto.permanent_recheck_out(None, limit) is None


def test_the_slim_catalog_chooses_what_the_whole_catalog_chooses(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A selection loads only the rows it can use (catalog.RowKeep): an open theorem without a reading, a closed one
    and a not-read one sharing no name with a reading are left out, and every choice, exclusion and count stays."""
    extra = [row(k, f"DemoY{k}") for k in range(40, 46)]
    named = row(46, "DemoY46", theorem_name=extra[0]["theorem_name"])  # unread, its name has a reading
    entries = [
        entry(extra[0], EASY),
        entry(extra[1], MODERATE),  # closed below
        entry(extra[2], EASY, not_read=True),
        {"theorem_id": extra[3]["theorem_id"], "theorem_name": extra[3]["theorem_name"]},  # no reading
        entry(extra[4], MH),
    ]  # extra[5]: no entry at all
    shutil.rmtree(w.catalog)
    closed = frozenset({extra[1]["theorem_id"], extra[4]["theorem_id"]})
    write_catalog(w.catalog, [*w.new_rows, *extra, named], [*w.entries, *entries], closed=closed)
    loads: list[catalog.Catalog] = []
    real = catalog.Catalog.load.__func__

    def spy(cls: type[catalog.Catalog], folder: Path, keep: catalog.RowKeep | None = None, rd: Any = None) -> Any:
        loads.append(real(cls, folder, keep, rd))
        return loads[-1]

    monkeypatch.setattr(catalog.Catalog, "load", classmethod(spy))
    assert cli.main(w.argv("--dry-run")) == 0
    slim = w.report()
    cat = next(c for c in loads if c.folder == w.catalog)
    assert cat.slim and tid(40) in cat.rows and tid(46) in cat.rows
    assert not {tid(41), tid(42), tid(43), tid(44), tid(45)} & cat.rows.keys()
    assert set(cat.status) == {r["theorem_id"] for r in [*w.new_rows, *extra, named]}
    assert set(cat.status[tid(41)]) == {"open", "created_at", "screen"} and not cat.status[tid(41)]["open"]
    with pytest.raises(ValueError, match="never saved"):
        cat.save()

    def whole(cls: type[catalog.Catalog], folder: Path, keep: catalog.RowKeep | None = None, rd: Any = None) -> Any:
        return real(cls, folder, None, rd)

    monkeypatch.setattr(catalog.Catalog, "load", classmethod(whole))
    shutil.rmtree(w.out)
    assert cli.main(w.argv("--dry-run")) == 0
    full = w.report()
    assert {k: v for k, v in slim.items() if k != "asof"} == {k: v for k, v in full.items() if k != "asof"}


def test_the_readings_are_read_once_for_the_catalog_and_the_entries(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reader that marks a theorem not read while a selection loads changes neither half alone: the catalog's
    readings and the selection's entries come from one read. A bad readings file is named."""
    reads: list[Path] = []
    real = catalog.readings_lines

    def once(folder: str | Path) -> list[dict[str, Any]]:
        reads.append(Path(folder))
        got = real(folder)
        f = w.catalog / "readings" / "2000-01-1.jsonl"  # a reader marks tid(1) not read right after
        f.write_text(f.read_text() + json.dumps({**entry(w.new_rows[0], EASY), "not_read": "too wide"}) + "\n")
        return got

    monkeypatch.setattr(catalog, "readings_lines", once)
    assert cli.main(w.argv("--dry-run")) == 0
    assert reads == [w.catalog]
    assert auto.leaf_of(tid(1)) in [x["leaf"] for x in w.report()["new"]]  # as the one read had it
    monkeypatch.setattr(catalog, "readings_lines", real)
    (w.catalog / "readings" / "2000-02-1.jsonl").write_text("{not json\n")
    shutil.rmtree(w.out)
    with pytest.raises(SystemExit, match=r"2000-02-1\.jsonl: not a readings file"):
        cli.main(w.argv("--dry-run"))


def test_a_refresh_begun_while_the_catalog_loads_is_seen(tmp_path: Path) -> None:
    """The meta is read last, as a save writes it first: a refresh that starts while the rows are read leaves the
    loaded catalog unfinished, which no run takes."""
    rows = [row(1, "DemoA")]
    write_catalog(tmp_path / "c", rows, [entry(rows[0], EASY)])
    meta = tmp_path / "c" / "meta.json"
    real = catalog._read_lines  # pyright: ignore[reportPrivateUsage]

    def lines(p: Path) -> Any:
        if p.parent.name == "rows":
            meta.write_text(json.dumps({**json.loads(meta.read_text()), "complete": False}))
        return real(p)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(catalog, "_read_lines", lines)
        cat = catalog.Catalog.load(tmp_path / "c", catalog.RowKeep())
    assert cat.meta is not None and cat.meta["complete"] is False


def test_a_dry_run_asks_nothing_and_writes_only_the_record(w: World) -> None:
    assert cli.main(w.argv("--dry-run")) == 0
    rep = w.report()
    assert rep["decision"] == "chosen (dry run)" and rep["recheck"]["requests"] == 0
    assert sorted(p.name for p in w.out.iterdir()) == ["auto.json"]
    assert rep["supply"]["easy"] == {"non_orphan": 0, "orphan": 0, "unknown": 1}
    assert "t36-mh" in "".join(rep["plans"])


def test_the_live_recheck_needs_the_key(w: World) -> None:
    with pytest.raises(SystemExit, match="P2M_API_KEY"):
        cli.main(w.argv())


def test_a_root_is_written_once(w: World) -> None:
    w.out.mkdir()
    (w.out / "x").write_text("")
    with pytest.raises(SystemExit, match="not empty"):
        cli.main(w.argv("--dry-run"))


def test_a_trial_already_on_the_gateway_is_refused(w: World) -> None:
    with pytest.raises(SystemExit, match="has tasks on the gateway"):
        cli.main(w.argv("--dry-run", "--trial", "35"))


def test_a_write_needs_the_register_and_the_earlier_selections(w: World) -> None:
    argv = w.argv("--replay", "--recheck-from", str(w.recorded()))
    i = argv.index("--selections")
    with pytest.raises(SystemExit, match="--selections"):
        cli.main(argv[:i] + argv[i + 2 :])
    j = argv.index("--registry")
    with pytest.raises(SystemExit, match="--registry"):
        cli.main(argv[:j] + argv[j + 2 :])


def test_a_stale_catalog_is_refused(w: World) -> None:
    m = cast(Json, json.loads((w.catalog / "meta.json").read_text()))
    (w.catalog / "meta.json").write_text(json.dumps(m | {"rev": "2" * 40}))
    with pytest.raises(SystemExit, match="environment"):
        cli.main(w.argv("--dry-run"))
    (w.catalog / "meta.json").write_text(json.dumps(m | {"complete": False}))
    with pytest.raises(SystemExit, match="no finished refresh"):
        cli.main(w.argv("--dry-run"))


def test_the_cache_may_not_be_the_state(w: World) -> None:
    with pytest.raises(SystemExit, match="state folder"):
        cli.main(w.argv("--dry-run", "--state", str(w.tmp), "--cache", str(w.tmp)))


def test_a_running_trials_leaves_are_not_retried(w: World) -> None:
    reg = first_lines(w.root)
    lid = [x for x, y in reg.items() if y["selection"] == RETRY_SEL][1]
    w.tasks.append(task(f"t35-{lid}-s2", state="queued"))
    w.write_tasks()
    assert cli.main(w.argv("--dry-run")) == 0
    rep = w.report()
    assert {k for k, v in rep["retry_out"].items() if v == "running"} >= {lid}
    assert not rep["retries"] or all(x["leaf"] != lid for x in rep["retries"])


# ---------------------------------------------------------------------- the rules


def _plan_with(**over: Any) -> Json:
    return {**cast(Json, json.loads(EXAMPLE.read_text()))["plan"], **over}


def _root_files(out: Path) -> dict[str, str]:
    return {str(p.relative_to(out)): p.read_text() for p in sorted(out.rglob("*.json")) if p.name != "auto.json"}


def test_submit_disproofs_goes_into_every_plan_and_the_settings_the_poster_approves(w: World) -> None:
    on = rules(w.tmp, plan=_plan_with(submit_disproofs=True))
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()), rules_path=on)) == 0
    plans = [cast(Json, json.loads(p.read_text())) for p in sorted((w.out / "plans").glob("t36*.json"))]
    assert len(plans) == 2 and all(p["submit"] == "auto" and p["submit_disproofs"] is True for p in plans)
    settings = w.out / "trials" / "t36.json"
    d = cast(Json, json.loads(settings.read_text()))
    assert d["plan"]["submit_disproofs"] is True
    d["approved"] = "a test approval"
    settings.write_text(json.dumps(d))
    assert all(approval.unapproved(p, settings) is None for p in plans)
    # the gate still holds: the same plans under settings that do not approve disproofs are refused
    d["plan"].pop("submit_disproofs")
    settings.write_text(json.dumps(d))
    assert all("do not approve submitting disproofs" in str(approval.unapproved(p, settings)) for p in plans)


def test_submit_disproofs_off_writes_what_absent_writes(w: World) -> None:
    recorded = str(w.recorded())
    assert cli.main(w.argv("--replay", "--recheck-from", recorded)) == 0
    absent_sha = w.report()["rules_sha256"]
    absent = _root_files(w.out)
    shutil.rmtree(w.out)
    off = rules(w.tmp, plan=_plan_with(submit_disproofs=False))
    assert cli.main(w.argv("--replay", "--recheck-from", recorded, rules_path=off)) == 0
    off_sha = w.report()["rules_sha256"]
    assert off_sha != absent_sha  # the rules file differs; every file but its digest is the same
    got = {
        k: v.replace(off_sha, absent_sha).replace(off_sha[:12], absent_sha[:12]) for k, v in _root_files(w.out).items()
    }
    assert got == absent
    assert not any("submit_disproofs" in v for k, v in absent.items() if k.startswith(("plans/", "trials/")))


def test_rules_that_submit_disproofs_without_submit_auto_are_refused() -> None:
    r = cast(Json, json.loads(EXAMPLE.read_text()))
    r["plan"] |= {"submit": "off", "submit_disproofs": True}
    with pytest.raises(autorules.RulesError, match='submitted only with plan/submit "auto"'):
        autorules.from_bytes(json.dumps(r).encode())
    r["plan"]["submit_disproofs"] = False
    assert "submit_disproofs" not in autorules.from_bytes(json.dumps(r).encode()).plan


def test_the_example_rules_hold() -> None:
    r = autorules.load(EXAMPLE)
    assert (r.size, r.new, r.retries, r.scaffold, r.kind) == (30, 15, 15, "v28", "p2m-v17")
    assert r.cap("easy") == 2.0 and r.cap("research-level") == 2.5 and r.plan_cap == 2.5


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"new": 14}, "is not size"),
        ({"pins": {"scaffold": "v28", "harness_min": "0.4.0", "statement_index": "627eb1723e31"}}, "stale"),
        ({"kind": "p2m-v99"}, "is claimed as"),
        ({"scaffold": "v1"}, "not one this package runs"),
        ({"case_cap_gpu_h": {"easy": 3.0, "moderate": 2.0, "moderate-hard": 2.5, "hard": 2.5}}, "over the"),
        ({"min_leaves": 20}, "Additional properties"),
        ({"fill_with_retries": True}, "Additional properties"),
        ({"new": 0, "retries": 30}, "new: 0 is less than the minimum of 1"),
        ({"kind": release.CANARY_KIND}, "the written plans carry no kind"),
    ],
)
def test_rules_that_do_not_hold_are_refused(change: Json, match: str) -> None:
    r = cast(Json, json.loads(EXAMPLE.read_text())) | change
    with pytest.raises(autorules.RulesError, match=match):
        autorules.from_bytes(json.dumps(r).encode())


def test_a_calibration_cap_over_its_lane_is_refused() -> None:
    r = cast(Json, json.loads(EXAMPLE.read_text()))
    r["calibration"]["case_cap_gpu_h"] = 3.0
    with pytest.raises(autorules.RulesError, match="calibration"):
        autorules.from_bytes(json.dumps(r).encode())


def test_rules_that_are_not_json_are_refused(tmp_path: Path) -> None:
    with pytest.raises(autorules.RulesError, match="not JSON"):
        autorules.from_bytes(b"{")
    with pytest.raises(autorules.RulesError):
        autorules.load(tmp_path / "missing.json")


# ---------------------------------------------------------------------- the retry ranking


def run(leaf: str, trial: str, holes: int, proved: int, gpu_h: float = 1.0, leaf_proved: bool = False) -> Json:
    return {
        "leaf": leaf,
        "trial": trial,
        "gpu_h": gpu_h,
        "proved": leaf_proved,
        "gens": {1: {"holes": holes, "proved": list(range(1, proved + 1))}},
    }


def test_the_retry_order_is_the_chance_of_a_proof() -> None:
    cands = [{"leaf": f"p2m-00000{i}", "theorem_id": f"T{i}", "name": f"S{i}.x"} for i in range(1, 9)]
    runs = [
        run("p2m-000001", "t30", 4, 1),  # 0.25, moderate-hard
        run("p2m-000002", "t30", 2, 1),  # 0.5, hard: half closed first
        run("p2m-000003", "t30", 4, 1),
        run("p2m-000003", "t31", 4, 1),  # 0.25, two trials: after 000001
        run("p2m-000004", "t30", 1, 0, leaf_proved=True),  # proved
        run("p2m-000005", "bench-t30-v1", 1, 0, leaf_proved=True),  # only a bench proved it: a candidate
        *(run("p2m-000006", f"t{n}", 1, 0) for n in range(30, 35)),  # five trials: the cap
        run("p2m-000007", "t30", 1, 0),
        run("p2m-000008", "t30", 1, 0),
    ]
    classes: dict[str, tuple[str, retry.ClassSource]] = {
        "T1": ("moderate-hard", "attempted"),
        "T2": ("hard", "catalog"),
        "T3": ("moderate-hard", "attempted"),
        "T7": ("research-level", "attempted"),
    }
    r = retry.rank(
        cands,
        runs,
        classes=classes,
        open_leaves={"p2m-000008": {"t30"}},
        closed=set(),
        rejected=set(),
        calibration="p2m-000009",
        max_trials=5,
        half_closed=0.5,
    )
    assert [x["leaf"] for x in r["order"]] == ["p2m-000002", "p2m-000001", "p2m-000003", "p2m-000005"]
    assert r["order"][3]["class_source"] == "default" and r["order"][3]["class_"] == "moderate-hard"
    assert r["out"] == {
        "p2m-000004": "proved",
        "p2m-000006": "run in 5+ trials",
        "p2m-000007": "research-level",
        "p2m-000008": "running",
    }


def test_closed_and_rejected_theorems_are_out() -> None:
    cands = [{"leaf": "p2m-000001", "theorem_id": "T1", "name": "A.x"}, {"leaf": "p2m-000002", "theorem_id": "T2"}]
    r = retry.rank(
        cands, [], classes={}, open_leaves={}, closed={"T1"}, rejected={"T2"}, calibration="c", max_trials=5,
        half_closed=0.5,
    )  # fmt: skip
    assert r["out"] == {"p2m-000001": "not open", "p2m-000002": "prove2me rejects proofs"}


def test_progress_reads_the_hole_states_and_the_hole_tasks() -> None:
    tasks = [
        task("t35-p2m-0000aa-s1", outcome="outline", hole_states="1=open 2=prepass 3=open"),
        task("t35-p2m-0000aa-s1-h01", outcome="proved"),
        task("t35-p2m-0000aa-s1-h03", outcome="unfinished"),
        task("t35-p2m-0000aa-s1-submit-abc", outcome="proved"),
        task("t36-p2m-0000aa-s1", outcome="unfinished"),
    ]
    p = retry.progress(tasks, ["p2m-0000aa"])["p2m-0000aa"]
    assert p["best"] == "2/3 (t35 g1)" and p["frac"] == 0.67 and p["runs"] == ["t35", "t36"]
    assert p["gens"][0]["prepass"] == [2] and p["gens"][0]["task_proved"] == [1]
    assert p["gpu_h"] == 2.0


def test_declares_definitions_reads_the_preamble_and_the_statement() -> None:
    assert retry.declares_definitions({"preamble": "import X\n\nnoncomputable def f := 1\n"})
    assert retry.declares_definitions({"formal_statement": "structure S where\n  x : Nat\ntheorem t : True"})
    assert not retry.declares_definitions({"preamble": "import X\n-- a def in a comment\n", "formal_statement": ""})


def test_class_of_reads_trivial_first() -> None:
    assert retry.class_of({"signals": EASY, "trivial": True}) == "trivial"
    assert retry.class_of({"signals": ["long_chain", "analysis"]}) == "hard"


# ---------------------------------------------------------------------- the task list


def test_fetch_pages_by_the_cursor_and_keeps_each_task_once() -> None:
    pages: dict[str, Json] = {
        "": {"tasks": [{"id": "a"}, {"id": "b"}], "next": "c1"},
        "&after=c1": {"tasks": [{"id": "b"}, {"id": "c"}, "junk"], "next": "c/2"},
        "&after=c%2F2": {"tasks": [], "next": None},
    }
    seen: list[str] = []

    def get(url: str) -> Json:
        seen.append(url)
        return pages[url.split("limit=500")[1]]

    tl = tasklist.fetch("now", "https://gw.example/", get=get)
    assert [t["id"] for t in tl["tasks"]] == ["a", "b", "c"] and tl["fetched"] == "now"
    assert seen[0] == "https://gw.example/v1/tasks?project=prove2me&limit=500"


def test_fetch_refuses_a_list_without_tasks_or_without_an_end(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="no list"):
        tasklist.fetch("now", get=lambda url: {"next": None})
    monkeypatch.setattr(tasklist, "MAX_PAGES", 2)
    with pytest.raises(ValueError, match="more than 2 pages"):
        tasklist.fetch("now", get=lambda url: {"tasks": [{"id": url}], "next": "x"})


def test_running_leaves_are_a_running_trials_and_a_submission_does_not_count() -> None:
    tasks: list[Json] = [
        task("t40-p2m-0000a1-s1", outcome="unfinished"),
        task("t40-p2m-0000a2-s1-h01", state="leased"),
        task("t41-p2m-0000b1-s1", outcome="unfinished"),
        {"id": "t41-p2m-0000b1-submit-abc", "state": "queued", "labels": {}},
    ]
    assert tasklist.running_leaves(tasks) == {"p2m-0000a1": {"t40"}, "p2m-0000a2": {"t40"}}
    assert tasklist.open_leaves(tasks) == {"p2m-0000a2": {"t40"}, "p2m-0000b1": {"t41"}}
    assert tasklist.trial_numbers(tasks) == {40, 41}
    assert tasklist.trial_numbers([*tasks, task("bench-t42-mu-p2m-0000c1-s1")]) == {40, 41, 42}


def test_a_leafs_selection_is_its_earliest_tasks() -> None:
    a = task("t40-p2m-0000a1-s1", selection="2000-01-02-t40") | {"created_at": "2000-01-02T00:00:00Z"}
    b = task("t41-p2m-0000a1-s1", selection="2000-01-01-t39") | {"created_at": "2000-01-01T00:00:00Z"}
    assert tasklist.selections([a, b]) == {"p2m-0000a1": "2000-01-01-t39"}


def test_fetch_tasks_writes_the_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tasklist.fetch

    def fetch(now: str, gateway: str = tasklist.GATEWAY) -> tasklist.TaskList:
        return real(now, gateway, get=lambda url: {"tasks": [{"id": "a"}], "next": None})

    monkeypatch.setattr(tasklist, "fetch", fetch)
    assert cli.main(["fetch-tasks", str(tmp_path / "t.json.gz")]) == 0
    with gzip.open(tmp_path / "t.json.gz", "rt") as fh:
        assert [t["id"] for t in json.load(fh)["tasks"]] == ["a"]


# ---------------------------------------------------------------------- taken


def test_taken_names_every_record_and_lists_the_old_states_own(tmp_path: Path) -> None:
    tk = T.derive({"p2m-abcdef": {"t1"}}, frozenset({"c1"}), [{"theorem_id": "r1"}], ["s1", "c1"])
    assert tk.sources("abcdef12-0000") == {"tasks"} and "abcdef12-0000" in tk
    assert tk.sources("c1") == {"catalog", "state"} and tk.only_in_state(["s1", "c1", "r1", "x"]) == ["s1"]
    assert "x" not in tk and 3 not in tk


def test_the_old_states_taken_is_exported_and_read_back(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    with gzip.open(state / "history.json.gz", "wt") as fh:
        json.dump({"taken": ["b", "a"], "looked": []}, fh)
    assert cli.main(["export-taken", "--state", str(state), str(tmp_path / "seed.json")]) == 0
    assert T.from_seed(tmp_path / "seed.json") == ["a", "b"] == T.from_state(state)
    (tmp_path / "bad.json").write_text("[1]")
    with pytest.raises(ValueError, match="not a JSON list"):
        T.from_seed(tmp_path / "bad.json")
    with pytest.raises(ValueError, match="not a selection state"):
        T.from_state(tmp_path)
    with gzip.open(state / "history.json.gz", "wt") as fh:
        json.dump({"looked": []}, fh)
    with pytest.raises(SystemExit, match="no `taken`"):
        cli.main(["export-taken", "--state", str(state), str(tmp_path / "seed.json")])


# ---------------------------------------------------------------------- the recheck


class Prove2me:
    """prove2me's answers for a few theorems, by path; `cap` requests at most."""

    def __init__(self, rows: list[Row], cap: int | None = None, status: str = "Open") -> None:
        self.by_id = {r["theorem_id"]: r for r in rows}
        self.cap, self.requests, self.status = cap, 0, status

    def get(self, path: str) -> tuple[int, Any]:
        if self.cap is not None and self.requests >= self.cap:
            raise api.BudgetSpent(path)
        self.requests += 1
        parts = path.split("?")[0].split("/")
        if path.startswith("/theorems?"):
            return 200, {"theorems": [], "total": 0}
        if path.startswith("/definitions"):
            return 200, {"definitions": []}
        r = self.by_id[parts[2]]
        match parts[3:]:
            case []:
                return 200, {**r, "status": self.status, "audits": [], "readback": None}
            case ["submissions"]:
                return 200, {"submissions": []}
            case ["decompositions"]:
                return 200, {"decompositions": []}
            case ["missions"]:
                return 200, {"missions": []}
            case _:
                raise AssertionError(f"no answer recorded for {path}")


def live(client: Prove2me) -> recheck.Live:
    return recheck.Live(client, Cache("accepted_or_pending"), {}, {}, REV, "accepted_or_pending", frozenset(), 4)


def test_the_live_recheck_reads_status_statement_and_parent() -> None:
    r = row(1, "DemoA")
    lv = live(Prove2me([r]))
    x = lv.check(r, "p2m-000000", "new easy")
    assert x is not None and x.get("status") == "Open" and x.get("statement_same") is True
    assert x.get("preamble_same") is True
    assert "candidate" in x and recheck.failed(x) == []
    y = live(Prove2me([r], status="Proved")).check(r, "p2m-000000", "failed 2000-01-01")
    assert y is not None and "candidate" not in y and recheck.failed(y)[0] == "status Proved"
    changed = cast(Row, {**r, "formal_statement": "theorem other : True := by\n  sorry\n"})
    z = lv.check(changed, "p2m-000000", "failed x")
    assert z is not None and "statement changed or not read" in recheck.failed(z)


def test_a_spent_budget_stops_the_live_recheck() -> None:
    r = row(1, "DemoA")
    lv = live(Prove2me([r], cap=1))
    assert lv.check(r, "p2m-000000", "new easy") is None and lv.spent
    assert lv.check(r, "p2m-000000", "new easy") is None and lv.requests == 1


def test_a_recorded_recheck_answers_only_its_own_rows(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text(json.dumps({"items": [{"leaf_id": "p2m-1", "half": "new easy", "status": "x"}]}))
    (tmp_path / "b.json").write_text(json.dumps({"items": [{"leaf_id": "p2m-1", "half": "new easy", "status": "y"}]}))
    rc = recheck.Recorded.load([tmp_path / "a.json", tmp_path / "b.json"])
    r = row(1, "DemoA")
    assert (rc.check(r, "p2m-1", "new easy") or {}).get("status") == "y"  # the later file wins
    assert rc.check(r, "p2m-1", "failed x") is None and rc.check(r, "p2m-2", "new easy") is None
    (tmp_path / "c.json").write_text("[]")
    with pytest.raises(ValueError, match="not a recheck record"):
        recheck.Recorded.load([tmp_path / "c.json"])


def test_a_failed_new_candidate_names_every_reason() -> None:
    x: Json = {"half": "new easy", "status": "Open", "flags": ["f"], "statement_same": None, "reuse_likely": True}
    assert recheck.failed(x) == [
        "f",
        "statement changed or not read",
        "parent check incomplete",
        "likely proved by reuse (proved siblings)",
    ]
    assert empty_snapshot()["detail"] == {}


# ---------------------------------------------------------------------- the review's fixes


def test_no_retry_reserves_still_picks_the_retries(w: World) -> None:
    p = rules(w.tmp, reserves={"new": 1, "retries": 0})
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()), rules_path=p)) == 0
    rep = w.report()
    assert len(rep["retries"]) == 2 and rep["retry_reserves"] == [] and rep["shortfall"]["retries"] == 0


def test_a_retry_whose_earlier_selection_is_missing_is_passed_over(w: World) -> None:
    raw = w.tmp / "raw-without-t35"
    shutil.copytree(w.root / "raw", raw)
    shutil.rmtree(raw / RETRY_SEL)
    argv = w.argv("--replay", "--recheck-from", str(w.recorded()))
    argv[argv.index("--selections") + 1] = str(raw)
    assert cli.main(argv) == 0  # both t35 retries are passed over: the retry half is short, the trial smaller
    rep = w.report()
    lids = [lid for lid, x in first_lines(w.root).items() if x["selection"] == RETRY_SEL]
    assert rep["retry_skipped"][lids[0]].startswith("earlier selection not found")
    assert rep["reason"] == "the retry half is 2 short (0 of 2): 2 of 4 leaves" and rep["retries"] == []
    assert rep["decision"] == "written" and (w.out / "plans" / "t36-mh.json").is_file()


def test_a_failed_write_leaves_no_half_root(w: World) -> None:
    raw = w.tmp / "raw-without-calibration"
    shutil.copytree(w.root / "raw", raw)
    shutil.rmtree(raw / "2000-01-01")  # the calibration leaf's selection: copied after the register is written
    argv = w.argv("--replay", "--recheck-from", str(w.recorded()))
    argv[argv.index("--selections") + 1] = str(raw)
    with pytest.raises(SystemExit, match="the root could not be written"):
        cli.main(argv)
    assert sorted(p.name for p in w.out.iterdir()) == ["auto.json"] and w.report()["decision"] == "error"
    assert not [p for p in w.tmp.iterdir() if p.name.startswith(".out.partial")]


# ---------------------------------------------------------------------- the second review's fixes

BLOCK_HARNESS = """
import importlib.abc, sys

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "aisathome_harness" or name.startswith("aisathome_harness."):
            raise ImportError("blocked: " + name)
        return None

sys.meta_path.insert(0, Block())
from prove2me_agent.selection import cli
code = cli.main(sys.argv[1:])
assert "aisathome_harness" not in sys.modules, "the harness was imported"
sys.exit(code)
"""


def without_harness(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", BLOCK_HARNESS, *argv], capture_output=True, text=True, check=False, timeout=120
    )


def test_choosing_needs_no_harness(w: World) -> None:
    r = without_harness("--help")
    assert r.returncode == 0 and "p2m-select" in r.stdout, r.stderr
    r = without_harness(*w.argv("--dry-run"))
    assert r.returncode == 0, r.stderr
    assert w.report()["decision"] == "chosen (dry run)"


def test_a_link_in_an_earlier_selection_is_refused(w: World) -> None:
    raw = w.tmp / "raw-with-link"
    shutil.copytree(w.root / "raw", raw)
    (w.tmp / "outside.txt").write_text("not the selection's")
    (raw / RETRY_SEL / "mirror").mkdir(exist_ok=True)
    (raw / RETRY_SEL / "mirror" / "x.lean").symlink_to(w.tmp / "outside.txt")
    argv = w.argv("--replay", "--recheck-from", str(w.recorded()))
    argv[argv.index("--selections") + 1] = str(raw)
    with pytest.raises(SystemExit, match=r"symbolic links are not copied: mirror/x\.lean"):
        cli.main(argv)
    assert sorted(p.name for p in w.out.iterdir()) == ["auto.json"] and w.report()["decision"] == "error"


def test_an_earlier_selection_folder_may_itself_be_a_link(w: World) -> None:
    raw = w.tmp / "raw-linked"
    raw.mkdir()
    for d in (w.root / "raw").iterdir():
        (raw / d.name).symlink_to(d, target_is_directory=True)
    argv = w.argv("--replay", "--recheck-from", str(w.recorded()))
    argv[argv.index("--selections") + 1] = str(raw)
    assert cli.main(argv) == 0
    copied = w.out / "raw" / RETRY_SEL
    assert copied.is_dir() and not copied.is_symlink() and (copied / "selection.json").is_file()


def inputs(w: World, argv: list[str]) -> auto.Inputs:
    from prove2me_agent.selection import auto_cli

    a = auto_cli._parser().parse_args(argv)  # pyright: ignore[reportPrivateUsage]
    return auto_cli.load_inputs(a, autorules.load(a.rules))[0]


def ranked(inp: auto.Inputs) -> list[retry.Ranked]:
    from prove2me_agent.selection import failed_pool

    trials = auto.counted_trials(tasklist.leaves(inp.tasks), inp.rules.retry["first_trial"])
    return auto.retry_order(inp, failed_pool.leaf_runs(inp.tasks, trials))[0]


def test_missing_selections_do_not_spend_the_retry_recheck_places(w: World) -> None:
    raw = w.tmp / "raw-t35-only"
    raw.mkdir()
    for name in (RETRY_SEL, "2000-01-01"):
        shutil.copytree(w.root / "raw" / name, raw / name)
    p = rules(w.tmp, recheck={"request_budget": 100, "new_window": 2, "new_max": 4, "retry_window": 2, "retry_max": 2})
    argv = w.argv(rules_path=p)
    argv[argv.index("--selections") + 1] = str(raw)
    inp = inputs(w, argv)
    reg = first_lines(w.root)
    order = ranked(inp)
    gone = [o for o in order if reg[o["leaf"]]["selection"] not in (RETRY_SEL, "2000-01-01")]
    order = [*gone, *(o for o in order if o not in gone)]  # the missing ones first: they used to fill the cap
    assert len(gone) >= 2
    ch = auto.Choice()
    chk = recheck.Recorded.load([w.recorded()])
    auto.choose_retries(inp, order, retry.progress(inp.tasks, [o["leaf"] for o in order]), chk, ch)
    assert len(ch.retries) == 2 and all(reg[x["leaf"]]["selection"] == RETRY_SEL for x in ch.retries)
    assert all(ch.skipped[o["leaf"]].startswith("earlier selection not found") for o in gone)


def test_a_trivial_retry_is_passed_over(w: World) -> None:
    inp = inputs(w, w.argv())
    order = ranked(inp)
    first = order[0]["leaf"]
    order[0]["class_"] = "trivial"
    ch = auto.Choice()
    chk = recheck.Recorded.load([w.recorded()])
    auto.choose_retries(inp, order, retry.progress(inp.tasks, [o["leaf"] for o in order]), chk, ch)
    assert ch.skipped[first] == "class trivial: the poster refuses it"
    assert first not in [x["leaf"] for x in [*ch.retries, *ch.retry_reserves]] and len(ch.retries) == 2


def test_a_taken_theorem_without_its_own_reading_is_never_new(w: World) -> None:
    taken = row(9, "DemoG")
    twin = {**row(10, "DemoH"), "theorem_name": taken["theorem_name"]}  # another theorem's reading, by the same name
    shutil.rmtree(w.catalog)
    write_catalog(
        w.catalog, [*w.new_rows, taken, twin], [*w.entries, entry(twin, MH)], closed=frozenset({twin["theorem_id"]})
    )
    seed = w.tmp / "seed.json"
    seed.write_text(json.dumps([taken["theorem_id"]]))
    argv = w.argv("--taken-seed", str(seed))
    pool = auto.new_pool(inputs(w, argv))
    assert taken["theorem_id"] not in pool.moderate_hard and taken["theorem_id"] in pool.only_state
    open_twin = auto.new_pool(inputs(w, w.argv()))  # untaken, the same row is a moderate-hard candidate
    assert taken["theorem_id"] in open_twin.moderate_hard


def test_recorded_rechecks_write_a_root_only_as_a_replay(w: World) -> None:
    assert cli.main(w.argv("--recheck-from", str(w.recorded()))) == 0
    rep = w.report()
    assert rep["decision"].startswith("chosen (recorded rechecks, no root")
    assert sorted(p.name for p in w.out.iterdir()) == ["auto.json"]
    with pytest.raises(SystemExit, match="give --recheck-from"):
        cli.main(w.argv("--replay"))
    with pytest.raises(SystemExit, match="give one of them"):
        cli.main(w.argv("--replay", "--dry-run", "--recheck-from", str(w.recorded())))


def test_the_record_is_in_the_root_before_it_is_in_place(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from prove2me_agent.selection.store import write_json as real

    target = "prove2me_agent.selection.auto_cli.write_json"

    def full(path: Path, doc: Any, **kw: Any) -> None:
        if ".partial-" in str(path):
            raise OSError("no space left")
        real(path, doc, **kw)

    monkeypatch.setattr(target, full)
    with pytest.raises(SystemExit, match="no space left"):
        cli.main(w.argv("--replay", "--recheck-from", str(w.recorded())))
    assert sorted(p.name for p in w.out.iterdir()) == ["auto.json"] and w.report()["decision"] == "error"
    assert not [p for p in w.tmp.iterdir() if p.name.startswith(".out.partial")]
    monkeypatch.setattr(target, real)
    shutil.rmtree(w.out)
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()))) == 0
    rep = w.report()
    assert rep["decision"] == "written" and "plans/t36-mh.json" in rep["files"]


@pytest.mark.parametrize("key", ["fix_steps", "fix_minutes"])
def test_fix_steps_and_minutes_of_zero_are_refused_before_any_recheck(key: str) -> None:
    r = cast(Json, json.loads(EXAMPLE.read_text()))
    r["plan"] = {**r["plan"], "fix_rounds": 0, key: 0}
    with pytest.raises(autorules.RulesError, match="0 is less than the minimum of 1"):
        autorules.from_bytes(json.dumps(r).encode())


# ---------------------------------------------------------------------- hard, the last class (`hard_fallback`)

HARD = ["analysis", "long_chain", "standard"]  # two hard signals and an easy marker: the summary's grade "hard"


def with_hard(w: World) -> None:
    """The world plus hard candidates: DemoH's, DemoI's and two of DemoK's qualify; DemoA's shares a source with the
    easy leaves; DemoV's is very hard; DemoS's was read from shortened definitions (checked with the full ones)."""
    extra = [row(50, "DemoH"), row(51, "DemoA"), row(52, "DemoV"), row(53, "DemoI")]
    extra += [row(55, "DemoK"), row(56, "DemoK"), row(57, "DemoS")]
    w.new_rows += extra
    w.entries += [
        entry(extra[0], HARD),
        entry(extra[1], HARD),
        entry(extra[2], ["analysis", "long_chain"]),
        entry(extra[3], HARD),
        entry(extra[4], HARD),
        entry(extra[5], HARD),
        entry(extra[6], HARD, defs_shortened=True, checked_full_defs=True),
    ]
    shutil.rmtree(w.catalog)
    write_catalog(w.catalog, w.new_rows, w.entries)


def hard_rules(w: World, **over: Any) -> Path:
    p = rules(w.tmp, hard_fallback=True, **{k: v for k, v in over.items() if k != "recheck"})
    if "recheck" in over:
        r = cast(Json, json.loads(p.read_text()))
        r["recheck"] |= over["recheck"]
        p.write_text(json.dumps(r))
    return p


def test_no_hard_leaf_is_rechecked_or_taken_while_the_lane_fills_the_half(w: World) -> None:
    with_hard(w)
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()), rules_path=hard_rules(w))) == 0
    rep = w.report()
    assert [x["leaf"] for x in rep["new"]] == [auto.leaf_of(tid(1)), auto.leaf_of(tid(2))]
    assert all(x["class"] != "hard" for x in [*rep["new"], *rep["new_reserves"]])
    assert rep["recheck"]["hard_rechecked"] == 0 and rep["new_half"]["chosen_hard"] == 0
    assert rep["pool"]["hard"] == 5 and rep["new_half"]["pool"]["hard"] == 5
    assert rep["supply"]["hard"] == {"non_orphan": 0, "orphan": 0, "unknown": 5}


@pytest.mark.parametrize(("new_max", "hard_rechecked"), [(2, 0), (3, 1)])
def test_hard_candidates_share_the_moderate_hard_windows_and_new_max(
    w: World, new_max: int, hard_rechecked: int
) -> None:
    with_hard(w)
    p = hard_rules(w, size=8, new=6, retries=2, recheck={"new_window": 1, "new_max": new_max})
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()), rules_path=p)) == 0
    rep = w.report()
    assert rep["recheck"]["moderate_hard_rechecked"] == 2  # both moderate-hard ones first
    assert rep["recheck"]["hard_rechecked"] == hard_rechecked
    assert rep["new_half"]["stopped"] == f"the recheck's {new_max} moderate-hard and hard candidates (new_max)"
    assert rep["new_half"]["chosen_hard"] == hard_rechecked  # DemoH's, when it was reached


def test_hard_leaves_come_after_moderate_hard_under_its_rules(w: World) -> None:
    with_hard(w)
    p = hard_rules(w, size=5, new=4, retries=1, reserves={"new": 2, "retries": 1}, recheck={"new_max": 10})
    argv = w.argv("--replay", "--recheck-from", str(w.recorded(failed=gone(4, 5, 6))), rules_path=p)
    assert cli.main(argv) == 0
    rep = w.report()
    assert rep["decision"] == "written" and rep["short"] is None
    assert [(x["leaf"], x["class"]) for x in rep["new"]] == [
        (auto.leaf_of(tid(1)), "easy"),
        (auto.leaf_of(tid(2)), "easy"),
        (auto.leaf_of(tid(50)), "hard"),
        (auto.leaf_of(tid(53)), "hard"),
    ]
    # one a source, only from a source that gives no other leaf: DemoA's and DemoK's second are passed over
    assert [x["leaf"] for x in rep["new_reserves"]] == [auto.leaf_of(tid(55))]
    half = rep["new_half"]
    assert half["passed_not_taken"] == {"its source gave its leaves already (per_source)": 3}  # 3rd DemoA, 51, 56
    assert half["pool"]["hard"] == 5 and half["chosen_hard"] == 2 and rep["pool"]["chosen_hard"] == 2
    assert rep["recheck"]["moderate_hard_rechecked"] == 2 and rep["recheck"]["hard_rechecked"] == 5
    assert half["stopped"] == "every candidate was rechecked"
    assert len(rep["retries"]) == 1

    # the hard leaves run in the hard lane, from the trial's moderate-hard selection, at the rules' hard cap
    main = cast(Json, json.loads((w.out / "plans" / "t36-mh.json").read_text()))
    hard = [b for b in main["blocks"] if b["lane"] == "hard"]
    assert [b["leaves"] for b in hard] == [[auto.leaf_of(tid(50))], [auto.leaf_of(tid(53))]]
    assert all(b["selection"] == "2000-01-08-t36mh" and b["group"] == "open-hard" for b in hard)
    assert all(next(iter(b["classes"].values())) == "hard" and "case_cap" not in b for b in hard)
    assert main["case_cap"] == {"gpu_h": 2.5} and ", then hard (2)" in main["text"]
    sel = cast(Json, json.loads((w.out / "raw" / "2000-01-08-t36mh" / "selection.json").read_text()))
    assert {(x["lane"], x["reading"]["class"]) for x in sel["leaves"]} == {("hard", "hard")}
    assert sel["rules"]["fill_order"] == ["easy", "moderate", "moderate-hard", "hard"]
    settings = w.out / "trials" / "t36.json"
    d = cast(Json, json.loads(settings.read_text()))
    assert set(d["selection"]["mh_in_hand"]) == {tid(50), tid(53)}
    d["approved"] = "a test approval"
    settings.write_text(json.dumps(d))
    assert approval.unapproved(main, settings) is None
    from prove2me_agent.replenish import policy as RP

    doc: Json = {
        "schema": RP.SCHEMA,
        "approval": {"approved": "a test approval", "by": "the maintainer", "expires": "2999-12-31"},
        "limits": {"lead_h": 12, "max_open_trials": 2, "max_posts_per_day": 2},
        "selection": json.loads(p.read_text()),
    }
    assert RP.plan_problems(main, RP.from_bytes(json.dumps(doc).encode()), "p2m-v17") == []
    cast(Json, doc["selection"]).pop("hard_fallback")  # rules without the flag never write a new hard leaf
    bad = RP.plan_problems(main, RP.from_bytes(json.dumps(doc).encode()), "p2m-v17")
    assert len(bad) == 2 and all("have no hard_fallback" in x for x in bad)
    # the class is checked against the saved selection's reading, not only the plan's label
    on = RP.from_bytes(json.dumps({**doc, "selection": json.loads(p.read_text())}).encode())
    off = RP.from_bytes(json.dumps(doc).encode())
    assert RP.selection_problems(main, on, w.out) == []
    assert len(RP.selection_problems(main, off, w.out)) == 2
    relabelled = {
        **main,
        "blocks": [
            {**b, "classes": dict.fromkeys(b["classes"], "moderate-hard")} if b["lane"] == "hard" else b
            for b in main["blocks"]
        ],
    }
    assert RP.plan_problems(relabelled, off, "p2m-v17") == []  # the label alone would pass
    got = RP.selection_problems(relabelled, off, w.out)
    assert len(got) == 2 and all("its saved reading's is 'hard'" in x for x in got)


def test_a_hard_reading_borrowed_by_name_is_not_a_hard_leaf(w: World) -> None:
    """A theorem the pool holds as easy whose name gives the recheck another entry's hard reading (one the hard pool
    refused: read from shortened definitions) is not taken as hard."""
    with_hard(w)
    easy = row(58, "DemoQ")
    twin = row(59, "DemoQ", theorem_name=easy["theorem_name"])
    w.new_rows += [easy, twin]
    w.entries += [entry(easy, EASY), entry(twin, HARD, defs_shortened=True)]  # the later one wins by name
    shutil.rmtree(w.catalog)
    write_catalog(w.catalog, w.new_rows, w.entries)
    p = hard_rules(w, size=5, new=4, retries=1, recheck={"new_max": 10})
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded(failed=gone(4, 5, 6))), rules_path=p)) == 0
    rep = w.report()
    assert auto.leaf_of(tid(58)) not in [x["leaf"] for x in [*rep["new"], *rep["new_reserves"]]]
    assert [x["class"] for x in rep["new"]] == ["easy", "easy", "hard", "hard"]


def test_a_lower_hard_cap_is_named_in_the_plan_text(w: World) -> None:
    with_hard(w)
    caps = {"easy": 2.0, "moderate": 2.0, "moderate-hard": 2.5, "hard": 2.0}
    p = hard_rules(w, size=5, new=4, retries=1, case_cap_gpu_h=caps, recheck={"new_max": 10})
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded(failed=gone(4, 5, 6))), rules_path=p)) == 0
    main = cast(Json, json.loads((w.out / "plans" / "t36-mh.json").read_text()))
    # easy, moderate-hard (the retry) and hard leaves: hard is named apart, at its own cap
    assert (
        "Case caps: 2 easy or moderate with a hard cap of 360,000 completion tokens a leaf and 1 moderate-hard with "
        "a hard cap of 450,000 and 2 hard with a hard cap of 360,000."
    ) in main["text"]
    assert all(b.get("case_cap") == {"gpu_h": 2.0} for b in main["blocks"] if b["lane"] == "hard")


def test_a_hard_reading_another_entry_shadows_by_name_is_not_a_candidate(w: World) -> None:
    with_hard(w)
    twin = row(54, "DemoJ", theorem_name=w.new_rows[8]["theorem_name"])  # DemoH's name, a very hard reading
    w.new_rows.append(twin)
    w.entries.append(entry(twin, ["analysis", "long_chain"]))
    shutil.rmtree(w.catalog)
    write_catalog(w.catalog, w.new_rows, w.entries)
    assert cli.main(w.argv("--dry-run", rules_path=hard_rules(w))) == 0
    assert w.report()["pool"]["hard"] == 4  # the recheck would read DemoH's as very hard


@pytest.mark.parametrize(
    ("kw", "ok"),
    [
        ({}, True),
        ({"defs_shortened": True}, False),
        ({"defs_shortened": True, "checked_full_defs": True}, False),  # as for every class (`_why_out`)
        ({"reading": {"checked_by": None}}, False),
        ({"too_wide_to_check": {"modules": 9, "chars": 1}}, False),
        ({"too_wide_to_reread": {"modules": 9, "chars": 1}}, False),
        ({"not_read": "too wide"}, False),
        ({"reading": {"trivial": True}}, False),
        ({"reading": {"false_risk": True}}, False),
        ({"reading": {"signals": ["analysis", "long_chain"]}}, False),  # very hard
        ({"reading": {"signals": ["analysis", "long_chain", "structure", "standard"]}}, False),  # extremely hard
        ({"reading": {"signals": ["research", "standard"]}}, False),
        ({"reading": {"signals": MH}}, False),
    ],
)
def test_only_a_check_read_hard_grade_is_a_hard_candidate(kw: Json, ok: bool) -> None:
    assert auto.hard_ready(entry(row(60, "DemoR"), HARD, **kw)) is ok


def test_the_fill_takes_a_hard_leaf_only_when_asked() -> None:
    from prove2me_agent.selection import choose

    r = row(70, "DemoZ")
    readings = auto.readings_by_name({r["theorem_id"]: entry(r, HARD)})
    x = recheck.Unchecked({}, readings, "accepted_or_pending", frozenset(), 4).check(r, "p2m-x", "new hard")
    cand = cast(Json, x)["candidate"]
    assert choose.fill([cand], 1, 0, 2)["moderate_hard"] == []
    assert choose.fill([cand], 1, 0, 2, hard=True)["moderate_hard"] == [cand]


def test_without_the_flag_no_hard_leaf_is_taken_and_the_record_is_as_before(w: World) -> None:
    recorded = str(w.recorded(failed=gone(4, 5, 6)))
    p = rules(w.tmp, size=5, new=4, retries=1)
    assert cli.main(w.argv("--replay", "--recheck-from", recorded, rules_path=p)) == 0
    before = {k: v for k, v in w.report().items() if k not in ("asof", "files")}
    shutil.rmtree(w.out)
    with_hard(w)
    recorded = str(w.recorded(failed=gone(4, 5, 6)))
    for flag in ({}, {"hard_fallback": False}):
        p = rules(w.tmp, size=5, new=4, retries=1, **flag)
        assert cli.main(w.argv("--replay", "--recheck-from", recorded, rules_path=p)) == 0
        rep = w.report()
        assert [x["class"] for x in rep["new"]] == ["easy", "easy"] and len(rep["retries"]) == 3
        assert "hard" not in rep["pool"] and "chosen_hard" not in rep["new_half"]
        assert "hard" not in rep["supply"] and "hard_rechecked" not in rep["recheck"]
        assert rep["new_half"] == before["new_half"] and rep["short"] == before["short"]
        shutil.rmtree(w.out)
    assert autorules.from_bytes(EXAMPLE.read_bytes()).hard_fallback is False


# ---------------------------------------------------------------------- the plan text's case caps (`caps_text`)


def cap_blocks(*leaves: tuple[str, float | None], first: int = 0) -> list[Json]:
    """A plan's blocks, one a leaf: its class and its block cap in GPU-h (None: the plan's). The leaves are numbered
    from `first`, so that blocks of two calls name different leaves."""
    return [
        {"leaves": [f"p2m-{i:06x}"], "classes": {f"p2m-{i:06x}": cls}, **({"case_cap": {"gpu_h": cap}} if cap else {})}
        for i, (cls, cap) in enumerate(leaves, first)
    ]


def tokens_of(name: str, gpu_h: float) -> str:
    """What the runtime's own arithmetic makes of a cap under scaffold `name` (`runtime/compute.py`)."""
    t = compute.leaf_cap(name, gpu_h).tokens()
    assert t is not None
    return f"{t:,}"


def test_one_cap_for_every_leaf_is_said_once_in_tokens() -> None:
    text = auto.caps_text("v28", 2.5, cap_blocks(("moderate-hard", None), ("hard", None), ("moderate-hard", None)))
    assert tokens_of("v28", 2.5) == "450,000"
    assert text.startswith("Case cap: all 3 leaves, each with a hard cap of 450,000 completion tokens.")
    assert "GPU-h" not in text and "easy" not in text and not re.search(r"\b0 ", text)
    one = auto.caps_text("v28", 2.5, cap_blocks(("moderate-hard", None)))
    assert one.startswith("Case cap: the leaf with a hard cap of 450,000 completion tokens.")


def test_caps_that_differ_by_class_get_a_clause_each() -> None:
    blocks = cap_blocks(("easy", 2.0), ("moderate", 2.0), ("moderate-hard", None), ("research-level", None))
    text = auto.caps_text("v28", 2.5, blocks)
    low, high = tokens_of("v28", 2.0), tokens_of("v28", 2.5)
    assert (low, high) == ("360,000", "450,000")
    assert text.startswith(
        f"Case caps: 2 easy or moderate with a hard cap of {low} completion tokens a leaf and 2 moderate-hard with a "
        f"hard cap of {high}."
    )
    # hard leaves at the moderate-hard cap are counted with them
    more = [*blocks, *cap_blocks(("hard", None), first=len(blocks))]
    assert len({lid for b in more for lid in b["leaves"]}) == 5
    text = auto.caps_text("v28", 2.5, more)
    assert f"and 3 moderate-hard or hard with a hard cap of {high}." in text


def test_a_class_without_a_leaf_is_not_named() -> None:
    # the rules cap easy and moderate lower, but the trial holds none: one cap, and no "0 easy or moderate"
    text = auto.caps_text("v28", 2.5, cap_blocks(("moderate-hard", None), ("moderate-hard", None)))
    assert text.startswith("Case cap: all 2 leaves, each with a hard cap of 450,000 completion tokens.")
    assert "easy" not in text and "moderate " not in text
    only_low = auto.caps_text("v28", 2.5, cap_blocks(("easy", 2.0)))
    assert only_low.startswith("Case cap: the leaf with a hard cap of 360,000 completion tokens.")
    assert "moderate-hard" not in only_low
    assert auto.caps_text("v28", 2.5, []) == ""


def test_the_extension_past_the_cap_is_named_from_the_scaffold() -> None:
    c = compute.leaf_cap("v28", 2.5)
    assert c.ext_gpu_h is not None
    text = auto.caps_text("v28", 2.5, cap_blocks(("easy", 2.0), ("moderate-hard", None)))
    assert text.endswith(f" A leaf close to a full proof may go on past its cap, to {c.tokens(c.ext_gpu_h):,} in all.")
    assert "go on past" not in auto.caps_text("v22", 2.5, cap_blocks(("moderate-hard", None)))  # v22 has none


def test_a_minute_scaffold_keeps_its_caps_in_gpu_h() -> None:
    assert compute.leaf_cap("v22", 2.5).tokens() is None
    assert auto.caps_text("v22", 2.5, cap_blocks(("moderate-hard", None), ("hard", None))) == (
        "Case cap: all 2 leaves, each with a hard 2.5 GPU-h cap."
    )
    assert auto.caps_text("v22", 2.5, cap_blocks(("easy", 2.0), ("moderate-hard", None))) == (
        "Case caps: 1 easy or moderate with a hard 2.0 GPU-h per-leaf cap and 1 moderate-hard with a hard 2.5 GPU-h "
        "cap."
    )


def test_the_written_plan_states_the_caps_its_blocks_apply(w: World) -> None:
    assert cli.main(w.argv("--replay", "--recheck-from", str(w.recorded()))) == 0
    main = cast(Json, json.loads((w.out / "plans" / "t36-mh.json").read_text()))
    caps = Counter(float(b.get("case_cap", main["case_cap"])["gpu_h"]) for b in main["blocks"])
    assert set(caps) == {2.0, 2.5}
    assert (
        f"Case caps: {caps[2.0]} easy or moderate with a hard cap of {tokens_of(main['scaffold'], 2.0)} completion "
        f"tokens a leaf and {caps[2.5]} moderate-hard with a hard cap of {tokens_of(main['scaffold'], 2.5)}."
    ) in main["text"]
    assert "GPU-h" not in main["text"]
    cal = cast(Json, json.loads((w.out / "plans" / "t36.json").read_text()))
    assert cal["scaffold"] == "v22" and " at 1.5 GPU-h, the control across trials." in cal["text"]
