# SPDX-License-Identifier: Apache-2.0
"""The headless run on trial 32's recorded inputs: the same choice as the replay, a dry-run proposal with its cost,
and a resume after a crash that reads only what was not read yet."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fakes import FakeClient
from recordings import expected, recorded_settings, settings_file, trial

from prove2me_agent.selection import cli, headless, readers
from prove2me_agent.selection.cache import Cache
from prove2me_agent.selection.settings import Settings
from prove2me_agent.selection.shapes import Readings
from prove2me_agent.selection.state import State
from prove2me_agent.selection.store import read_json


def fx() -> Path:
    """Trial 32's recording: every test here needs it, and skips without it."""
    return trial("t32")


def inputs() -> tuple[Settings, State, FakeClient, Cache, dict[str, Any]]:
    s = recorded_settings(fx())
    api = read_json(fx() / "api.json.gz")
    client = FakeClient({"all": {**api["lookups"], **api["recheck"]}}, api["definitions"])
    cache = Cache(s.rule, None, read_json(fx() / "cache.json.gz"))
    return s, State.load(fx()), client, cache, expected("t32")


def go(out: Path, reader: readers.ReaderBackend) -> dict[str, Any]:
    s, st, client, cache, exp = inputs()
    return headless.run(s, st, client, reader, cache, out, budget=10**6, now=exp["start"], log=lambda _m: None)


class Crashing(readers.RecordedReader):
    """Recorded readings, until the `after`-th batch: then the gateway is gone."""

    def __init__(self, recorded: Readings, after: int):
        super().__init__(recorded)
        self.after = after

    def read(self, kind: readers.Kind, batch: str, names: list[str]) -> Readings:
        if sum(self.requests.values()) >= self.after:
            raise readers.ReaderUnavailable("the gateway stayed busy for 1800 s")
        return super().read(kind, batch, names)


class Dropping(readers.RecordedReader):
    """Recorded readings, but one name's output cannot be read."""

    def __init__(self, recorded: Readings, drop: str):
        super().__init__(recorded)
        self.drop, self.unreadable = drop, {}

    def read(self, kind: readers.Kind, batch: str, names: list[str]) -> Readings:
        out = super().read(kind, batch, names)
        self.unreadable = {self.drop: "unreadable after one repair: no JSON"} if self.drop in out else {}
        return {n: v for n, v in out.items() if n != self.drop}


def test_headless_run_writes_the_dry_run_proposal_with_its_cost(tmp_path: Path) -> None:
    exp = expected("t32")
    sel = go(tmp_path, readers.RecordedReader(read_json(fx() / "readings.json")))
    assert [x["theorem_name"] for x in sel["leaves"]] == exp["lane"]
    assert [x["theorem_name"] for x in sel["moderate_hard"]] == exp["moderate_hard"]
    assert sel["mode"].startswith("dry run")
    run = sel["run"]
    assert run["reader"]["calls"] == {"first readings": 2, "check readings": 1} and run["attempts"] == 1
    assert set(run["seconds"]) <= set(headless.STAGES) and run["wall_s"] >= 0
    md = (tmp_path / "dry-run" / "proposal.md").read_text()
    assert "## Run" in md and "| first readings |" in md
    assert (tmp_path / "dry-run" / "plans" / "t32.json").exists()
    assert read_json(tmp_path / "dry-run" / "selection.json")["run"]["requests"] == run["requests"]
    assert read_json(tmp_path / headless.PROGRESS)["status"] == "done"


def test_a_crashed_run_resumes_without_reading_again(tmp_path: Path) -> None:
    rec = read_json(fx() / "readings.json")
    first = Crashing(rec, after=1)
    with pytest.raises(readers.ReaderUnavailable):
        go(tmp_path, first)
    p = read_json(tmp_path / headless.PROGRESS)
    assert p["status"] == "stopped" and "ReaderUnavailable" in p["attempts"][0]["error"]
    done = set(read_json(tmp_path / "readings.json"))
    assert done == set(first.asked["first"]) and len(done) == 12
    again = readers.RecordedReader(rec)
    sel = go(tmp_path, again)
    assert not done & set(again.asked["first"])
    exp = expected("t32")
    assert [x["theorem_name"] for x in sel["leaves"]] == exp["lane"]
    assert [x["theorem_name"] for x in sel["moderate_hard"]] == exp["moderate_hard"]
    assert sel["run"]["attempts"] == 2 and sel["run"]["reader"]["calls"]["first readings"] == 2
    p = read_json(tmp_path / headless.PROGRESS)
    assert p["requests"] == sum(a["requests"] for a in p["attempts"])


def test_unreadable_is_recorded_and_not_asked_again(tmp_path: Path) -> None:
    rec = read_json(fx() / "readings.json")
    name = next(n for n in rec if not rec[n].get("checked_by"))
    sel = go(tmp_path, Dropping(rec, name))
    assert read_json(tmp_path / "unreadable.json")["first"] == {name: "unreadable after one repair: no JSON"}
    assert sel["run"]["unreadable"] == {"first": 1, "check": 0}
    assert name not in read_json(tmp_path / "readings.json")
    again = readers.RecordedReader(rec)
    go(tmp_path, again)
    assert name not in again.asked["first"]


def test_cli_run_takes_out_and_needs_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("P2M_STATE_DIR", raising=False)
    with pytest.raises(SystemExit, match="give --settings"):
        cli.main(["run", "--out", str(tmp_path), "--state", str(fx())])
    monkeypatch.setenv("P2M_API_KEY", "")
    monkeypatch.setenv("P2M_QWEN_API_KEY", "")
    with pytest.raises(SystemExit, match="P2M_QWEN_API_KEY"):
        cli.main(
            [
                "run",
                "--settings",
                str(settings_file(fx(), tmp_path / "settings")),
                "--out",
                str(tmp_path),
                "--state",
                str(fx()),
            ]
        )
