# SPDX-License-Identifier: Apache-2.0
"""`p2m-select auto` against real trials' selections: local only (the records are private).

`P2M_REPLAY_ROOT` names the trial folder of a research-layout git checkout (raw/, plans/, trials/, catalog/,
leaves.jsonl); `P2M_REPLAY_TASKS` a saved task list of the gateway (`p2m-select fetch-tasks`) taken after the trials;
`P2M_REPLAY_TRIALS` the trials (default 52,53,54). A trial's hand-run selection is the folder `raw/*/t<N>-selection`
whose `post/picks.json` the checkout holds; its commit is the one that added that file.

For each trial the test rebuilds the inputs its hand-run selection read, by git ref only (the checkout is not
changed): the catalog and the leaf register as of the commit before the selection's, the attempted catalog as of the
selection's (it was refreshed for the retry ranking), every earlier `selection.json`, the definitions the selection
fetched, the task list as it stood when the selection fetched it (tasks created later left out, a task finished later
counted open), and the live recheck's recorded results. It runs `auto` with the rules of `examples/auto-rules.json`
(the trial's `platform_broken`), and compares the picks, the reserves, the retry order and the plans' blocks with the
committed ones (`post/picks.json`, `failed/retry-order.json`, `plans/tN*.json`). Without `P2M_REPLAY_TASKS` only the
new half is compared. Without `P2M_REPLAY_ROOT` the test skips.

Two inputs of the hand path are its own, and the replay gives them as it had them: a leaf the attempted catalog's
outcome table marked `running` counts as running in its last trial (the table was built before some of those trials
finished; `auto` reads running from the task list), and a leaf of the hand order that `auto` leaves out as not open
(the main catalog's newer status) is accepted only when the hand path's own live recheck found it not Open.

The static screen is the catalog status' recorded one (`screen`): the replay does not depend on the screens' current
limits."""

from __future__ import annotations

import gzip
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.selection import cli

Json = dict[str, Any]
ROOT_ENV = "P2M_REPLAY_ROOT"
TASKS_ENV = "P2M_REPLAY_TASKS"
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "auto-rules.json"
ENDED = ("done", "failed", "cancelled")

TRIALS_ENV = "P2M_REPLAY_TRIALS"
TRIALS = [int(x) for x in (os.environ.get(TRIALS_ENV) or "52,53,54").split(",") if x.strip()]


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def _extract(repo: Path, ref: str, paths: list[str], dest: Path, strip: str) -> None:
    """`paths` at `ref` into `dest`, the leading `strip` removed (git archive: nothing in the checkout changes)."""
    data = _git(repo, "archive", "--format=tar", ref, *paths)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        for m in tf.getmembers():
            if not m.name.startswith(strip) or not m.isfile():
                continue
            out = dest / m.name[len(strip) :]
            out.parent.mkdir(parents=True, exist_ok=True)
            f = tf.extractfile(m)
            assert f is not None
            out.write_bytes(f.read())


def _find(repo: Path, base: str, trial: int) -> tuple[str, str, list[str]]:
    """A trial's hand-run selection in the checkout: the commit that added its picks, its work folder
    (`raw/<date>/t<N>-selection`), and its recheck files (`post/recheck*.json`, `recheck.json` last: it holds all)."""
    names = _git(repo, "ls-tree", "-r", "--name-only", "HEAD", "--", base + "raw").decode().splitlines()
    picks = [n for n in names if n.endswith(f"/t{trial}-selection/post/picks.json")]
    if len(picks) != 1:
        pytest.skip(f"t{trial}: no single hand-run selection with picks in the checkout")
    work = picks[0][len(base) : -len("/post/picks.json")]
    added = _git(repo, "log", "--diff-filter=A", "--format=%H", "--", picks[0]).decode().split()
    rcs = sorted(
        n[len(base + work) + 1 :]
        for n in names
        if re.fullmatch(rf"{re.escape(base + work)}/post/recheck[^/]*\.json", n)
    )
    if not added or "post/recheck.json" not in rcs:
        pytest.skip(f"t{trial}: its selection has no recorded recheck")
    return added[-1], work, [*(r for r in rcs if r != "post/recheck.json"), "post/recheck.json"]


def _show(repo: Path, ref: str, path: str) -> Json:
    return cast(Json, json.loads(_git(repo, "show", f"{ref}:{path}")))


def _as_of(tasks: list[Json], at: str, running: dict[str, str]) -> list[Json]:
    """The task list as it stood at `at`: tasks created later left out, a task finished later still open, and the
    tasks of `running`'s leaves in its trial (leaf id -> trial) open."""
    out: list[Json] = []
    for t in tasks:
        if str(t.get("created_at") or "") > at:
            continue
        fin = str(t.get("finished_at") or "")
        lb: Json = t.get("labels") or {}
        held = running.get(str(lb.get("leaf"))) == lb.get("trial")
        if t.get("state") in ENDED and ((fin and fin > at) or held):
            t = {**t, "state": "leased", "outcome": None}
        out.append(t)
    return out


@pytest.mark.skipif(not os.environ.get(ROOT_ENV), reason=f"{ROOT_ENV} not set (a research checkout)")
@pytest.mark.parametrize("trial", TRIALS, ids=[f"t{n}" for n in TRIALS])
def test_auto_chooses_what_the_hand_selection_chose(trial: int, tmp_path: Path) -> None:
    start = Path(os.environ[ROOT_ENV])
    repo = Path(_git(start, "rev-parse", "--show-toplevel").decode().strip())
    base = _git(start, "rev-parse", "--show-prefix").decode().strip()
    sha, work, rechecks = _find(repo, base, trial)
    before = f"{sha}^"
    inp = tmp_path / "in"
    _extract(repo, before, [base + "catalog", base + "leaves.jsonl", f":(glob){base}raw/*/selection.json"], inp, base)
    _extract(repo, sha, [base + "catalog/attempted"], inp / "attempted-new", base + "catalog/attempted/")
    att = inp / "catalog" / "attempted"
    if att.exists():
        shutil.rmtree(att)
    (inp / "attempted-new").rename(att)
    _extract(repo, sha, [base + work + "/post/definitions.json.gz"], tmp_path / "cache", base + work + "/post/")
    for f in rechecks:
        _extract(repo, sha, [base + work + "/" + f], tmp_path / "rc", base + work + "/post/")
    picks = _show(repo, sha, base + work + "/post/picks.json")
    rc = _show(repo, sha, base + work + "/post/recheck.json")

    rules = cast(Json, json.loads(EXAMPLE.read_text(encoding="utf-8")))
    prev = _show(repo, sha, f"{base}trials/t{trial - 1}.selection.json")
    rules["platform_broken"] = prev["selection"]["platform_broken"]
    (tmp_path / "rules.json").write_text(json.dumps(rules), encoding="utf-8")

    tasks_file = os.environ.get(TASKS_ENV)
    if tasks_file:
        with gzip.open(tasks_file, "rt", encoding="utf-8") if tasks_file.endswith(".gz") else open(tasks_file) as fh:
            tl = cast(Json, json.load(fh))
        table = (inp / "catalog" / "attempted" / "outcomes.jsonl").read_text(encoding="utf-8").splitlines()
        running = {
            str(o["leaf"]): str(o["trials"][-1]) for o in map(json.loads, table) if o.get("outcome") == "running"
        }
        tasks = _as_of(cast(list[Json], tl["tasks"]), str(picks["tasks_asof"]), running)
    else:
        tasks = []
    (tmp_path / "tasks.json").write_text(json.dumps({"fetched": picks.get("tasks_asof"), "tasks": tasks}))

    out = tmp_path / "out"
    argv = [
        "auto", "--rules", str(tmp_path / "rules.json"), "--catalog", str(inp / "catalog"),
        "--tasks", str(tmp_path / "tasks.json"), "--out", str(out), "--registry", str(inp / "leaves.jsonl"),
        "--selections", str(inp / "raw"), "--cache", str(tmp_path / "cache"), "--trial", str(trial),
        "--now", str(rc["asof"]) + "Z", "--replay",
    ]  # fmt: skip
    for f in rechecks:
        argv += ["--recheck-from", str(tmp_path / "rc" / Path(f).name)]
    code = cli.main(argv)
    auto = cast(Json, json.loads((out / "auto.json").read_text(encoding="utf-8")))

    new = [x["leaf"] for x in auto["new"]]
    assert new == [*picks["lane"], *picks["new"]], "the new half"
    assert [x["leaf"] for x in auto["new_reserves"]] == list(picks["new_reserves"]), "the new half's reserves"
    if not tasks_file:
        return
    assert code == 0, auto.get("reason")
    order = _show(repo, sha, base + work + "/failed/retry-order.json")["order"]
    seen: dict[str, Json] = {str(x["leaf_id"]): x for x in cast(list[Json], rc["items"])}
    closed = {
        o["leaf"]
        for o in order
        if cast(Json, auto["retry_out"]).get(o["leaf"]) == "not open"
        and (seen.get(o["leaf"]) or {}).get("status") != "Open"
    }
    assert [o["leaf"] for o in auto["retry_order"]] == [o["leaf"] for o in order if o["leaf"] not in closed], "order"
    assert [x["leaf"] for x in auto["retries"]] == list(picks["failed"]), "the retries"
    assert [x["leaf"] for x in auto["retry_reserves"]] == list(picks["failed_reserves"]), "the retries' reserves"
    assert auto["retry_skipped"] == picks["failed_skipped"]
    for name in (f"t{trial}-mh", f"t{trial}"):
        mine = cast(Json, json.loads((out / "plans" / f"{name}.json").read_text(encoding="utf-8")))
        theirs = _show(repo, "HEAD", f"{base}plans/{name}.json")
        assert mine["blocks"] == theirs["blocks"], f"plans/{name}.json: the blocks"
        keep = set(mine) - {"text", "_notes"}
        assert {k: mine[k] for k in keep} == {k: theirs[k] for k in keep if k in theirs}, f"plans/{name}.json"
        assert set(mine) == set(theirs), f"plans/{name}.json: the keys"
