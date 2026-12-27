# SPDX-License-Identifier: Apache-2.0
"""A task that names the release that runs it (spec version 3, `release`, and the public label `release`; the
RELEASE.json feature `task_release`): the runner's list of unpacked releases, the lane such a task runs on, a release
that is not listed yet against one that needs a new runner (runtime/worker.py `read_releases`, `Releases`,
`pinned_lane`, `Worker.start`), the children it starts (real child processes), a resume after a restart, what the slot
gate passes over from the label without a claim, and the poster's `--release` with what its follow-up tasks and the
submit task keep. No gateway, no network."""

from __future__ import annotations

import dataclasses
import inspect
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from prove2me_agent.runtime import cli, spec
from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import release as R
from prove2me_agent.runtime import submit as SU
from prove2me_agent.runtime import worker as W
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.post import command as PC

Json = dict[str, Any]
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "post"
KEY = "code-prove2me-agent-0123456789ab"
OTHER = "code-prove2me-agent-ba9876543210"
COMMIT = "b" * 40
SHA = "5" * 64
PINS = {"scaffold": "v22", "kind": "p2m-v17", "spec": 3, "harness_min": "0.4.1"}
# the stand-in release's child: one line per call (its verb, its module, its lane and its import path), and for
# `run-task` a result
CHILD = """import json, os, sys
with open(os.environ["RELEASE_PROBE"], "a") as fh:
    fh.write(json.dumps({"verb": sys.argv[1], "file": __file__, "lane": os.environ.get("P2M_LANE"),
        "image": os.environ.get("P2M_IMAGE"), "path": os.environ.get("PYTHONPATH"),
        "release": os.environ.get("P2M_RELEASE_ID"), "sha256": os.environ.get("P2M_RELEASE_SHA256")}) + "\\n")
if sys.argv[1] == "run-task":
    open(sys.argv[3], "w").write(json.dumps({"outcome": "proved"}))
"""


def tree(
    d: Path, commit: str = COMMIT, extra: str | None = "v99", change: Callable[[Json], object] | None = None
) -> Path:
    """A runner package as a host holds it unpacked: RELEASE.json (this release's, with this release's Lean
    environment, plus scaffold `extra`), the stand-in child and deploy/site."""
    r: Json = {**R.make(commit), "layout": "package", "env_key": R.own_env_key()}
    if extra:
        r["scaffolds"][extra] = {**r["scaffolds"]["v22"]}
        r["eligibility"]["scaffolds"].append(extra)
    if change is not None:
        change(r)
    pkg = d / "src" / "prove2me_agent"
    (pkg / "runtime").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "runtime" / "__init__.py").write_text("")
    (pkg / "runtime" / "__main__.py").write_text(CHILD)
    (d / "deploy" / "site").mkdir(parents=True)
    (d / "RELEASE.json").write_text(json.dumps(r))
    return d


def listing(tmp: Path, releases: Json | None = None, **doc: Any) -> Path:
    """The runner's list, written as its set-up writes it: a new file moved into place."""
    f = tmp / "releases.json"
    new = tmp / "releases.json.new"
    new.write_text(json.dumps({"v": 1, "releases": releases or {}, **doc}))
    new.replace(f)
    return f


def entry(d: Path, commit: str = COMMIT, sha: str = SHA) -> Json:
    return {"dir": str(d), "commit": commit, "sha256": sha}


def task(tid: str, spec: Json, kind: str = "p2m-v17") -> Json:
    """A claimed task: its public label `release` is its spec's."""
    labels = {"release": spec["release"]} if spec.get("release") is not None else {}
    return {"id": tid, "kind": kind, "spec": spec, "labels": labels}


def lanes(tmp: Path) -> W.LaneTable:
    f = tmp / "lanes.json"
    lane = {"name": "v17", "image": "img/p2m:v17", "statement_index": "/idx/a/index.sqlite", "claim_kinds": "p2m-v17"}
    f.write_text(json.dumps({"format": 1, "lanes": [lane]}))
    return W.read_lane_table(f, tmp, log=lambda _m: None, harness_version="0.4.2")


def lanes18(tmp: Path) -> W.LaneTable:
    f = tmp / "lanes18.json"
    lane = {"name": "canary", "image": "img/p2m:c", "statement_index": None, "claim_kinds": "p2m-v18"}
    f.write_text(json.dumps({"format": 1, "lanes": [lane]}))
    return W.read_lane_table(f, tmp, log=lambda _m: None, harness_version="0.4.2")


def stamped(scaffold: str = "v22", key: object = KEY, **kw: Any) -> Json:
    pins = {**PINS, "scaffold": scaffold}
    return {"v": 3, "leaf": "N01", "trial": "t90", "scaffold": scaffold, "pins": pins, "release": key, **kw}


class Client:
    """The queue as the worker calls it."""

    def __init__(self) -> None:
        self.fails: list[tuple[Any, ...]] = []
        self.done: list[str] = []

    def fail(self, *a: Any, **k: Any) -> tuple[int, Json]:
        self.fails.append((*a, k))
        return 200, {"state": "queued"}

    def complete(self, tid: str, *_a: Any) -> tuple[int, Json]:
        self.done.append(tid)
        return 200, {}

    def heartbeat(self, *_a: Any) -> tuple[int, Json]:
        return 200, {}

    def stats(self) -> Json:
        return {}


def worker(tmp: Path, releases: Path | None, logs: list[str] | None = None, **kw: Any) -> tuple[W.Worker, Client]:
    c = Client()
    w = W.Worker(
        c,
        "w-1",
        tmp / "state",
        work=tmp / "work",
        child=W.child_command(),
        submit=False,
        lanes=lanes(tmp),
        store=None,
        harness_version="0.4.2",
        releases=releases,
        log=(logs if logs is not None else []).append,
        **kw,
    )
    return w, c


@pytest.fixture
def probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], list[Json]]:
    f = tmp_path / "probe.jsonl"
    monkeypatch.setenv("RELEASE_PROBE", str(f))
    monkeypatch.delenv("PYTHONPATH", raising=False)
    return lambda: [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


# ----------------------------------------------------------------------------- the list of unpacked releases


def test_the_list_of_unpacked_releases_is_read_and_its_malformed_entries_left_out(tmp_path: Path) -> None:
    good = entry(tmp_path / "a")
    f = listing(
        tmp_path,
        {
            KEY: good,
            "any-opaque-id": good,  # an id is not parsed: whatever the set-up names
            "no": good,  # too short for an id
            "Upper-case": good,
            "-dash-first": good,
            "x" * 64: good,
            "relative": {**good, "dir": "relative/tree"},
            "short-commit": {**good, "commit": "short"},
            "no-sha256": {"dir": "/x", "commit": COMMIT},
            "bad-sha256": {**good, "sha256": "5" * 63},
            "a-string": "a string",
            "two-lines": {**good, "dir": "/x\n/y"},
            OTHER: {"refused": "its signature  did not\nverify"},
            "refused-empty": {"refused": " "},
        },
        later="a key this reader does not know",
    )
    unpacked = W.Unpacked(tmp_path / "a", COMMIT, SHA)
    assert W.read_releases(f) == {
        KEY: unpacked,
        "any-opaque-id": unpacked,
        OTHER: W.Refused("its signature did not verify"),
    }
    assert W.read_releases(str(f)) == W.read_releases(f)
    for path, why in ((None, "has no list"), ("", "has no list"), (tmp_path / "none.json", "unreadable")):
        with pytest.raises(W.NotListed, match=why):
            W.read_releases(path)
    for text in ("{", "[]", '{"v": 2, "releases": {}}', '{"v": true, "releases": {}}', '{"v": 1, "releases": []}'):
        f.write_text(text)
        with pytest.raises(W.NotListed, match=r"unreadable|not format 1"):
            W.read_releases(f)
    assert W.releases_file({"P2M_RELEASES": f" {f} "}) == str(f) and W.releases_file({}) is None


def test_the_list_is_read_again_only_when_the_file_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[object] = []
    real = W.read_releases

    def counted(path: Any) -> Any:
        reads.append(path)
        return real(path)

    monkeypatch.setattr(W, "read_releases", counted)
    f = listing(tmp_path)
    rels = W.Releases(f, "0.4.2")
    assert rels.listed() == {} == rels.listed() and len(reads) == 1
    listing(tmp_path, {KEY: entry(tmp_path / "a")})
    os.utime(f, ns=(1, 1))  # a rewrite within one clock tick still shows: the size and the inode are read too
    assert list(rels.listed()) == [KEY] and list(rels.listed()) == [KEY] and len(reads) == 2
    f.write_text("{")
    for _ in range(2):
        with pytest.raises(W.NotListed, match="unreadable"):
            rels.listed()
    assert len(reads) == 3
    f.unlink()
    with pytest.raises(W.NotListed, match="unreadable"):
        rels.listed()
    listing(tmp_path, {KEY: entry(tmp_path / "a")})
    assert list(rels.listed()) == [KEY]
    with pytest.raises(W.NotListed, match="has no list"):
        W.Releases(None, "0.4.2").listed()


def test_the_release_names_the_feature_and_reads_version_3() -> None:
    made = R.make("0" * 40)
    assert (
        "task_release" in made["features"] and made["spec_versions"] == [2, 3] == made["eligibility"]["spec_versions"]
    )
    assert {v["spec"] for v in made["scaffolds"].values()} == {2}  # what a task is posted with, unless it names one
    assert R.runs().spec_versions == (2, 3) and R.own_env_key()


# ----------------------------------------------------------------------------- the lane of a task's own release


def test_a_tasks_release_runs_it_on_its_kinds_lane_with_that_releases_tree_and_rules(tmp_path: Path) -> None:
    base = lanes(tmp_path).lanes[0]
    code = tree(tmp_path / "rel")
    got = W.pinned_lane(base, KEY, W.Unpacked(code, COMMIT, SHA), "0.4.2")
    assert (got.name, got.image, got.statement_index, got.claim_kinds, got.kinds) == (
        base.name,
        base.image,
        base.statement_index,
        base.claim_kinds,
        base.kinds,
    )
    assert got.code == code and got.runs is not None and got.runs.commit == COMMIT and "v99" in got.runs.scaffolds
    assert (got.runs.env_key, got.runs.bundles) == (R.own_env_key(), R.BUNDLE_FORMAT)
    assert (got.release_id, got.sha256) == (KEY, SHA)
    env = lanes(tmp_path).env(got, None)
    assert (env["P2M_RELEASE_ID"], env["P2M_RELEASE_SHA256"]) == (KEY, SHA) and env["PYTHONPATH"].startswith(str(code))
    assert "P2M_RELEASE_ID" not in lanes(tmp_path).env(base, None)
    # the worker's own tree named as a task's release: its own release, no other path, when the entry is that commit
    mine = R.release().get("commit")
    own = W.pinned_lane(base, KEY, W.Unpacked(R.CODE_ROOT, cast(str, mine), SHA), "0.4.2")
    assert (own.code, own.runs, own.image, own.release_id) == (None, None, base.image, KEY)
    # an entry of another commit that points at it never lends its archive's digest to this tree's runs
    with pytest.raises(W.Unusable, match=f"is commit {str(mine)[:12]}, the list says bbbbbbbbbbbb"):
        W.pinned_lane(base, KEY, W.Unpacked(R.CODE_ROOT, COMMIT, SHA), "0.4.2")
    # the list's Releases: the same lane while the entry stays the same, another once it changes
    f = listing(tmp_path, {KEY: entry(code)})
    rels = W.Releases(f, "0.4.2")
    assert rels.lane(base, KEY) is rels.lane(base, KEY)
    listing(tmp_path, {KEY: entry(code, sha="6" * 64)})
    assert rels.lane(base, KEY).sha256 == "6" * 64


def test_the_run_record_names_the_release_and_its_archive() -> None:
    prov = R.provenance({"P2M_RELEASE_ID": KEY, "P2M_RELEASE_SHA256": SHA})
    assert (prov["research"]["release_id"], prov["research"]["archive_sha256"]) == (KEY, SHA)
    assert prov["research"]["commit"] == R.release()["commit"]
    plain = R.provenance({})
    assert "release_id" not in plain["research"] and "archive_sha256" not in plain["research"]
    assert R.pinned_release({"P2M_RELEASE_ID": KEY}) == {"release_id": KEY, "archive_sha256": None}


def wheel(site: Path, name: str, *tags: str) -> None:
    d = site / f"{name}.dist-info"
    d.mkdir(parents=True)
    (d / "WHEEL").write_text("Wheel-Version: 1.0\n" + "".join(f"Tag: {t}\n" for t in tags))


UNUSABLE: list[tuple[str, Callable[[Path], Json], str]] = [
    ("no tree", lambda d: entry(d / "gone"), r"does not load \(no readable RELEASE.json"),
    ("not a package", lambda d: entry(tree(d, change=lambda r: r.pop("layout"))), r"layout None, not package\)"),
    ("no scaffolds", lambda d: entry(tree(d, change=lambda r: r.update(scaffolds={}))), "lists no scaffolds"),
    ("another commit", lambda d: entry(tree(d), "c" * 40), "is commit bbbbbbbbbbbb, the list says cccccccccccc"),
    (
        "a newer harness",
        lambda d: entry(tree(d, change=lambda r: r.update(harness_min="9.0.0"))),
        r"does not load \(it needs harness 9.0.0, this runner has 0.4.2\)",
    ),
    (
        "from before version 3",
        lambda d: entry(tree(d, change=lambda r: r["eligibility"].update(spec_versions=[2]))),
        r"it reads spec versions \[2\], not 3",
    ),
    (
        "another Lean environment",
        lambda d: entry(tree(d, change=lambda r: r.update(env_key="f" * 64))),
        "its Lean environment is ffffffffffffffff, lane v17's is",
    ),
    (
        "no Lean environment named",
        lambda d: entry(tree(d, change=lambda r: r.pop("env_key"))),
        "its Lean environment is None",
    ),
    (
        "another bundle format",
        lambda d: entry(tree(d, change=lambda r: r["eligibility"].update(bundles=2))),
        "it reads bundle format 2, this worker fetches 1",
    ),
    ("refused by the set-up", lambda d: {"refused": "not signed"}, "the runner's set-up refused it: not signed"),
]


@pytest.mark.parametrize(("_name", "listed", "says"), UNUSABLE, ids=[x[0] for x in UNUSABLE])
def test_a_listed_release_that_fails_the_check_is_unusable_until_the_worker_restarts(
    tmp_path: Path, _name: str, listed: Callable[[Path], Json], says: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Said once, loudly, and never checked again: not when asked again, not when the list changes."""
    base = lanes(tmp_path).lanes[0]
    logs: list[str] = []
    f = listing(tmp_path, {KEY: listed(tmp_path / "rel")})
    rels = W.Releases(f, "0.4.2", logs.append)
    with pytest.raises(W.Unusable, match=says):
        rels.lane(base, KEY)
    assert len(logs) == 1 and logs[0].startswith(f"RELEASE UNUSABLE: release {KEY} cannot run tasks on lane v17")
    assert "needs a new runner" in logs[0] and "until this worker restarts" in logs[0]

    def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("an unusable release was checked again")

    monkeypatch.setattr(W, "pinned_lane", never)
    monkeypatch.setattr(R, "runs_at", never)
    listing(tmp_path, {KEY: entry(tree(tmp_path / "good"))})  # even a good entry now
    for _ in range(3):
        with pytest.raises(W.Unusable, match=says):
            rels.lane(base, KEY)
    assert len(logs) == 1 and rels.unusable == {(KEY, "v17"): rels.unusable[(KEY, "v17")]}
    # a worker started anew has no such memory
    monkeypatch.undo()
    assert W.Releases(f, "0.4.2").lane(base, KEY).code == tmp_path / "good"


def test_a_release_not_listed_yet_heals_when_it_is_listed(tmp_path: Path) -> None:
    base = lanes(tmp_path).lanes[0]
    logs: list[str] = []
    rels = W.Releases(listing(tmp_path, {OTHER: entry(tmp_path / "o")}), "0.4.2", logs.append)
    for _ in range(2):
        with pytest.raises(W.NotListed, match="it is not in this runner's list of unpacked releases"):
            rels.lane(base, KEY)
    assert rels.unusable == {} and logs == []
    code = tree(tmp_path / "rel")
    listing(tmp_path, {KEY: entry(code)})
    assert rels.lane(base, KEY).code == code
    for bad in ("Not-An-Id", 5, "", ["x"], "ab", "x" * 64):
        with pytest.raises(W.Unusable, match="not a release id"):
            rels.lane(base, bad)
    assert rels.unusable == {}  # nothing is remembered under a value that is no id


def test_a_releases_libraries_built_for_another_interpreter_need_a_new_runner(tmp_path: Path) -> None:
    base = lanes(tmp_path).lanes[0]
    code = tree(tmp_path / "rel")
    got = W.Unpacked(code, COMMIT, SHA)
    site = code / "deploy" / "site"
    me, machine = f"cp{sys.version_info[0]}{sys.version_info[1]}", os.uname().machine
    plat = f"manylinux_2_17_{machine}" if sys.platform.startswith("linux") else f"other_{machine}"
    wheel(site, "pure-1.0", "py3-none-any")
    wheel(site, "both-1.0", "py2-none-any", "py3-none-any")
    wheel(site, "mine-1.0", f"{me}-{me}-{plat}")
    wheel(site, "stable-1.0", f"cp{sys.version_info[0]}2-abi3-{plat}")
    wheel(site, "untagged-1.0")
    wheel(site, "odd-1.0", "not a tag")
    assert W.site_misfit(site) is None and W.pinned_lane(base, KEY, got, "0.4.2").code == code
    assert W.site_misfit(tmp_path / "no-site") is None
    wheel(site, "zz_native-2.0", f"cp{sys.version_info[0]}1-cp{sys.version_info[0]}1-{plat}")
    with pytest.raises(W.Unusable, match=r"its library zz_native-2\.0 is built for cp31-cp31-"):
        W.pinned_lane(base, KEY, got, "0.4.2")
    for tag in (f"{me}-{me}-manylinux_2_17_other", f"{me}-{me}-win_{machine}" if plat.startswith("many") else "x-y-z"):
        other = tmp_path / tag
        wheel(other, "native-1.0", tag)
        assert ("is built for " + tag) in (W.site_misfit(other) or "") or tag == "x-y-z"


def test_a_library_is_matched_by_its_python_abi_machine_and_c_library() -> None:
    me = W.Interpreter(major=3, minor=12, cpython=True, abi="cp312", linux=True, machine="x86_64", glibc=(2, 35))
    fits = [
        "py3-none-any",
        "py2.py3-none-any",
        "py312-none-any",
        "py310-none-any",
        "cp312-cp312-linux_x86_64",
        "cp312-none-any",
        "cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64",
        "cp312-cp312-manylinux_2_35_x86_64",
        "cp312-cp312-manylinux2014_x86_64",
        "cp312-cp312-manylinux2010_x86_64",
        "cp312-cp312-manylinux1_x86_64",
        "cp38-abi3-manylinux_2_28_x86_64",
        "cp312-abi3-manylinux_2_28_x86_64",
        "cp38-abi3.cp312-manylinux_2_28_x86_64",
        "py3-none-manylinux_2_28_x86_64",
        "not a tag",
    ]
    misfits = [
        "py313-none-any",  # a newer Python
        "py3-abi3-any",
        "cp311-cp311-manylinux_2_17_x86_64",  # another Python's ABI
        "cp312-cp311-manylinux_2_17_x86_64",
        "cp312-cp312t-manylinux_2_17_x86_64",  # the free-threaded build's
        "cp311-none-any",
        "cp313-abi3-manylinux_2_17_x86_64",  # the stable ABI of a newer Python
        "cp312-cp312-manylinux_2_36_x86_64",  # a newer C library
        "cp312-cp312-manylinux_3_0_x86_64",
        "cp312-cp312-manylinux_2_17_aarch64",  # another machine
        "cp312-cp312-manylinux_2_17_x86_64_v2",  # the machine exactly, never a part of the name
        "cp312-cp312-manylinux2014_i686",
        "cp312-cp312-linux_x86",
        "cp312-cp312-musllinux_1_2_x86_64",  # another C library
        "cp312-cp312-win_amd64",
        "cp312-cp312-macosx_11_0_x86_64",
        "pp312-pypy312_pp73-manylinux_2_17_x86_64",  # another interpreter
    ]
    assert [t for t in fits if not W._tag_fits(t, me)] == []  # pyright: ignore[reportPrivateUsage]
    assert [t for t in misfits if W._tag_fits(t, me)] == []  # pyright: ignore[reportPrivateUsage]
    musl = W.Interpreter(major=3, minor=12, cpython=True, abi="cp312", linux=True, machine="x86_64", glibc=None)
    for tag, ok in (
        ("cp312-cp312-musllinux_1_2_x86_64", True),
        ("cp312-cp312-musllinux_1_2_aarch64", False),
        ("cp312-cp312-manylinux_2_17_x86_64", False),
        ("cp312-abi3-linux_x86_64", True),
    ):
        assert W._tag_fits(tag, musl) is ok  # pyright: ignore[reportPrivateUsage]
    free = W.Interpreter(major=3, minor=13, cpython=True, abi="cp313t", linux=True, machine="aarch64", glibc=(2, 39))
    assert W._tag_fits("cp313-cp313t-manylinux_2_17_aarch64", free)  # pyright: ignore[reportPrivateUsage]
    assert not W._tag_fits("cp313-cp313-manylinux_2_17_aarch64", free)  # pyright: ignore[reportPrivateUsage]
    assert not W._tag_fits("cp39-abi3-manylinux_2_17_aarch64", free)  # pyright: ignore[reportPrivateUsage]
    other = W.Interpreter(major=3, minor=12, cpython=False, abi="cp312", linux=False, machine="arm64", glibc=None)
    assert W._tag_fits("py3-none-macosx_11_0_arm64", other)  # pyright: ignore[reportPrivateUsage]
    assert not W._tag_fits("py3-none-manylinux_2_17_arm64", other)  # pyright: ignore[reportPrivateUsage]
    assert not W._tag_fits("cp312-cp312-macosx_11_0_arm64", other)  # pyright: ignore[reportPrivateUsage]
    here = W.interpreter()
    assert (here.major, here.minor) == sys.version_info[:2] and here.machine == os.uname().machine.lower()
    assert here.glibc == W.glibc_version() or not here.linux
    assert str(me) == "Python 3.12 (cp312) on linux x86_64, glibc 2.35" and "no glibc" in str(musl)


# ----------------------------------------------------------------------------- the claim


def test_a_stamped_task_runs_checkpoints_and_cleans_up_from_its_release(
    tmp_path: Path, probe: Callable[[], list[Json]]
) -> None:
    """Real children under the worker's own command line: run-task, then checkpoint-task and cleanup-task, each from
    the task's release's tree with the lane's image; a scaffold only that release has passes the pin check."""
    code = tree(tmp_path / "rel")
    logs: list[str] = []
    w, c = worker(tmp_path, listing(tmp_path, {KEY: entry(code)}), logs)
    w.start(task("t90-a", stamped("v99")), "l1")
    assert c.fails == [] and c.done == ["t90-a"]
    main = str(code / "src" / "prove2me_agent" / "runtime" / "__main__.py")
    got = probe()
    assert [(x["verb"], x["file"], x["lane"], x["image"]) for x in got] == [
        ("run-task", main, "v17", "img/p2m:v17"),
        ("cleanup-task", main, "v17", "img/p2m:v17"),
    ]
    assert all(x["path"].split(os.pathsep)[:2] == [f"{code}/src", f"{code}/deploy/site"] for x in got)
    assert all((x["release"], x["sha256"]) == (KEY, SHA) for x in got)  # for the run's record
    assert f"[t90-a] release {KEY}: commit {COMMIT}, sha256 {SHA}, {code}, on lane v17" in logs
    assert any(f"release {COMMIT[:12]} ({code})" in x and "lane v17" in x for x in logs)
    assert w.pinned == {} and w.held() == []  # the task is done: nothing of it stays
    # the record a child of that tree writes names that release, not the worker's own
    assert R.release(code)["commit"] == COMMIT != R.release()["commit"]
    # a give-back's checkpoint: the same tree
    rec = {"task": "t90-b", "lease": "l2", "spec": stamped("v99")}
    w.checkpoint(rec)
    assert [(x["verb"], x["file"]) for x in probe()[2:]] == [("checkpoint-task", main)]


def test_an_unstamped_task_is_run_as_before_whatever_the_list_says(
    tmp_path: Path, probe: Callable[[], list[Json]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the list was read for a task that names no release")

    monkeypatch.setattr(W, "read_releases", never)
    monkeypatch.setattr(W, "pinned_lane", never)
    seen: list[Json] = []
    w, c = worker(tmp_path, tmp_path / "none.json")
    w.execute = lambda rec: seen.append(rec)  # the worker's own release has no stand-in child
    plain = {"v": 2, "leaf": "N01", "trial": "t90", "scaffold": "v22", "pins": {**PINS, "spec": 2}}
    w.start({"id": "t90-a", "kind": "p2m-v17", "spec": plain}, "l1")  # no labels at all: as a task of today
    w.start({"id": "t90-c", "kind": "p2m-v17", "spec": plain, "labels": {"scaffold": "v22"}}, "l1")
    assert c.fails == [] and [x["task"] for x in seen] == ["t90-a", "t90-c"] and w.pinned == {}
    assert "release" not in seen[0]["spec"] and w.task_lane(seen[0]) is w.lanes.lanes[0]  # pyright: ignore[reportOptionalMemberAccess]
    env = w.task_env(seen[0])
    assert env is not None and "PYTHONPATH" not in env and "P2M_RELEASE_ID" not in env
    # a scaffold only another release has is still a pin miss for a task that names none
    w.start({"id": "t90-b", "kind": "p2m-v17", "spec": {**plain, "scaffold": "v99"}}, "l2")
    assert "scaffold 'v99' is not registered" in c.fails[0][3] and probe() == []
    # and the slot gate, with a list configured, still rules it out from its labels: no waiver
    rels = W.Releases(tmp_path / "none.json", "0.4.2")
    lab = {"kind": "p2m-v17", "labels": {"scaffold": "v99"}}
    assert W.runnable_label(lab, tmp_path, w.lanes, rels) == "scaffold v99 is not in this release"


def test_a_claim_whose_release_left_the_list_meanwhile_is_given_back_for_a_short_while(
    tmp_path: Path, probe: Callable[[], list[Json]]
) -> None:
    """The race the label check cannot close (the list changed between the gate's look and the claim): the task is
    given back and passed over for ten minutes, never run on the lane's release; once the set-up has listed the
    release the next claim runs it."""
    code = tree(tmp_path / "rel")
    f = listing(tmp_path)
    logs: list[str] = []
    w, c = worker(tmp_path, f, logs)
    t = task("t90-a", stamped())
    w.start(t, "l1")
    assert probe() == [] and c.done == [] and w.pinned == {} and w.held() == []
    assert [(x[0], x[2], x[-1]) for x in c.fails] == [("t90-a", "l1", {"requeue": True})]
    # the gateway's reason names a long id by its end (its text rule takes a long id for a secret); the log has all
    why = "release …0123456789ab: it is not in this runner's list of unpacked releases"
    assert c.fails[0][3] == f"skipped: this release cannot run it ({why})"
    assert f"[t90-a] release {KEY}: not usable here (it is not in this runner's list of unpacked releases)" in logs
    assert w.releases.unusable == {}
    listing(tmp_path, {KEY: entry(code)})
    w.start(t, "l2")
    assert c.done == ["t90-a"] and [x["verb"] for x in probe()] == ["run-task", "cleanup-task"]
    # a list that became malformed: the next task is passed over again, for a short while
    f.write_text("{")
    w.start({**t, "id": "t90-b"}, "l3")
    assert c.fails[-1][0] == "t90-b" and "unreadable" in c.fails[-1][3] and c.done == ["t90-a"]


class Clock:
    def time(self) -> float:
        return 1000.0

    def monotonic(self) -> float:
        return 1000.0


def gated(tmp_path: Path, f: Path, logs: list[str] | None = None) -> tuple[W.Worker, Client, Any]:
    from aisathome_harness import slotgate as SG

    gate = SG.SlotGate(Client(), 1, stats=dict, worker="w-1", kinds=["p2m-v17"])
    w, c = worker(tmp_path, f, logs, gate=gate, clock=Clock())
    return w, c, gate


def test_how_long_a_given_back_claim_is_passed_over(tmp_path: Path) -> None:
    logs: list[str] = []
    bad = tree(tmp_path / "bad", change=lambda r: r.update(env_key="f" * 64))
    w, c, gate = gated(tmp_path, listing(tmp_path, {OTHER: entry(bad)}), logs)
    w.start(task("t-soon", stamped()), "l1")  # not listed (yet): ten minutes
    w.start(task("t-never", stamped(key=OTHER)), "l2")  # listed, unusable: long, and remembered
    w.start({**task("t-odd", stamped()), "labels": {"release": OTHER}}, "l3")  # label and spec disagree
    w.start({**task("t-bare", stamped()), "labels": {}}, "l4")  # a release in the spec only
    plain = {"v": 2, "leaf": "N01", "trial": "t90", "scaffold": "v22", "pins": {**PINS, "spec": 2}}
    w.start({"id": "t-lab", "kind": "p2m-v17", "spec": plain, "labels": {"release": KEY}}, "l5")  # in the label only
    assert gate.skip == {
        "t-soon": 1000.0 + W.SKIP_RELEASE_S,
        "t-never": 1000.0 + W.SKIP_SELECTION_S,
        "t-odd": 1000.0 + W.SKIP_SELECTION_S,
        "t-bare": 1000.0 + W.SKIP_SELECTION_S,
        "t-lab": 1000.0 + W.SKIP_SELECTION_S,
    }
    assert (W.SKIP_RELEASE_S, W.SKIP_SELECTION_S) == (600.0, 12 * 3600.0)
    reasons = [x[3] for x in c.fails]
    assert "needs a new runner: its Lean environment is ffffffffffffffff" in reasons[1]
    assert "a bad task: its label names release …ba9876543210, its spec …0123456789ab" in reasons[2]
    assert "a bad task: its label names release None, its spec …0123456789ab" in reasons[3]
    assert "a bad task: its label names release …0123456789ab, its spec None" in reasons[4]
    assert all(x[-1] == {"requeue": True} for x in c.fails) and c.done == [] and w.pinned == {}
    assert sum(x.startswith("RELEASE UNUSABLE") for x in logs) == 1
    assert sum("a bad task" in x for x in logs) >= 3


def test_the_pins_are_checked_against_the_tasks_release_never_the_lanes(tmp_path: Path) -> None:
    code = tree(tmp_path / "rel", extra=None)  # usable, and without scaffold v99
    w, c = worker(tmp_path, listing(tmp_path, {KEY: entry(code)}))
    w.execute = lambda rec: pytest.fail("the task ran")
    w.start(task("t1", stamped("v99")), "l1")
    assert "scaffold 'v99' is not registered" in c.fails[0][3] and w.pinned == {}
    # a spec whose version and release do not go together never runs
    w.start(task("t2", {**stamped(), "v": 2, "pins": {**PINS, "spec": 2}}), "l2")
    assert "spec version 2 names a release" in c.fails[1][3]
    plain = {k: v for k, v in stamped().items() if k != "release"}
    w.start(task("t3", plain), "l3")
    assert "spec version 3 names no release" in c.fails[2][3]
    w.start(task("t4", stamped(key=5)), "l4")
    assert "release 5: needs a new runner: not a release id" in c.fails[3][3]
    assert all(x[-1] == {"requeue": True} for x in c.fails)
    assert W.release_misses({"v": 2}) == [] == W.release_misses(stamped())


def test_a_worker_from_before_version_3_gives_a_stamped_task_back(tmp_path: Path) -> None:
    """What an older worker does with such a task: its pin check, against a release that reads version 2 only, names
    the version, so the task is given back and never run on that worker's lane release."""
    old = R.Runs(
        commit=None,
        spec_versions=(2,),
        scaffolds=R.runs().scaffolds,
        model_kinds=R.runs().model_kinds,
        opt_in_kinds=R.runs().opt_in_kinds,
        harness_min=R.harness_min(),
    )
    assert W.pin_misses(stamped(), "0.4.2", old) == ["spec version 3 unknown to this release"]
    assert W.pin_misses(stamped(), "0.4.2") == []
    assert W.pin_misses({**stamped(), "v": 2}, "0.4.2") == ["spec version 3 in the pins"]


# ----------------------------------------------------------------------------- a held task, after a restart


def test_a_held_task_resumes_on_its_release_and_is_given_back_when_that_is_gone(
    tmp_path: Path, probe: Callable[[], list[Json]]
) -> None:
    """A new worker process (nothing remembered) with a held stamped task: it resolves the release again from the
    list and runs the task from that tree; when the release is no longer listed it gives the task back without a
    run or a checkpoint on the lane's release."""
    code = tree(tmp_path / "rel")
    f = listing(tmp_path, {KEY: entry(code)})
    rec: Json = {"task": "t90-a", "lease": "l1", "spec": stamped("v99"), "phase": "interrupted"}
    w, c = worker(tmp_path, f)
    w.hold(rec)
    w.execute(rec)
    main = str(code / "src" / "prove2me_agent" / "runtime" / "__main__.py")
    assert c.done == ["t90-a"] and [(x["verb"], x["file"]) for x in probe()] == [
        ("run-task", main),
        ("cleanup-task", main),
    ]
    # kept for as long as the task is here, whatever the list says meanwhile
    w.hold(rec)
    assert w.task_lane(rec) is w.pinned["t90-a"]
    listing(tmp_path)
    lane = w.task_lane(rec)
    assert lane is not None and lane.code == code
    # a restart, and the release is gone from the list
    logs: list[str] = []
    w2, c2 = worker(tmp_path, f, logs)
    w2.checkpoints = True  # a give-back would take a checkpoint first
    before = len(probe())
    w2.execute(rec)
    assert [(x[0], x[2], x[-1]) for x in c2.fails] == [("t90-a", "l1", {"requeue": True})] and c2.done == []
    after = probe()[before:]
    assert after == [] or [x["verb"] for x in after] == ["cleanup-task"]  # never run-task, never checkpoint-task
    assert all(x["file"] != main for x in after)
    assert w2.held() == [] and any("given back without running it" in x and KEY in x for x in logs)
    w2.checkpoint(rec)
    assert len(probe()) == before + len(after) and any("no checkpoint is taken on another release" in x for x in logs)


def test_a_give_back_the_gateway_did_not_take_keeps_the_held_task_and_its_folders(
    tmp_path: Path, probe: Callable[[], list[Json]]
) -> None:
    """The release of a held task is not listed and the give-back is refused, or the gateway cannot be reached: the
    record and the task's folders stay (no cleanup), and the next step asks again; by then the release may be back,
    and the task runs on from what is here."""
    code = tree(tmp_path / "rel")
    f = listing(tmp_path)
    rec: Json = {"task": "t90-a", "lease": "l1", "spec": stamped("v99"), "phase": "running"}
    logs: list[str] = []
    w, c = worker(tmp_path, f, logs, poll_s=0)
    answers: list[Any] = [(409, {"error": "lease lost"}), OSError("down"), (503, {"error": "busy"})]

    def fail(*a: Any, **k: Any) -> tuple[int, Json]:
        c.fails.append((*a, k))
        x = answers.pop(0)
        if isinstance(x, BaseException):
            raise x
        return x

    c.fail = fail
    w.hold(rec)
    for n in (1, 2, 3):
        w.execute(rec)
        assert len(c.fails) == n and [r["task"] for r in w.held()] == ["t90-a"] and probe() == []
        assert w.held()[0]["phase"] == "interrupted"
    assert sum("it stays held and is tried again" in x for x in logs) == 3
    # the release is listed again before the gateway takes the give-back: the task runs here after all
    listing(tmp_path, {KEY: entry(code)})
    w.execute(rec)
    assert c.done == ["t90-a"] and len(c.fails) == 3 and w.held() == []
    assert [x["verb"] for x in probe()] == ["run-task", "cleanup-task"]


# ----------------------------------------------------------------------------- the list's labels: before any claim


def test_a_labelled_task_is_runnable_only_while_its_release_is_listed_and_usable(tmp_path: Path) -> None:
    """The slot gate's check, from the public labels: a task whose release is not here is passed over without a
    claim, and its scaffold and kind are checked against its release, not the lane's."""
    t = lanes(tmp_path)
    logs: list[str] = []
    f = listing(tmp_path)
    rels = W.Releases(f, "0.4.2", logs.append)

    def why(scaffold: str = "v99", key: str = KEY, kind: str = "p2m-v17", **labels: str) -> str | None:
        lab = {"scaffold": scaffold, "release": key, **labels}
        return W.runnable_label({"kind": kind, "labels": lab}, tmp_path, t, rels)

    assert why() == f"release {KEY}: it is not in this runner's list of unpacked releases"
    code = tree(tmp_path / "rel")
    listing(tmp_path, {KEY: entry(code)})
    assert why() is None  # listed now: v99 is the release's scaffold, though not the lane's
    assert why("v22") is None
    assert why("v77") == f"scaffold v77 is not in release {KEY}"
    assert why(selection="s-gone") == "selection s-gone is not in this release"  # every other reason stays
    assert why(selection="s-gone", bundle="b") is None
    # a release that needs a new runner, and one the set-up refused: never runnable, said once each
    bad = tree(tmp_path / "bad", change=lambda r: r.update(harness_min="9.0.0"))
    listing(tmp_path, {KEY: entry(code), OTHER: entry(bad), "refused-one": {"refused": "not signed"}})
    for _ in range(3):
        assert "it needs harness 9.0.0" in (why(key=OTHER) or "")
        assert why(key="refused-one") == "release refused-one: the runner's set-up refused it: not signed"
    assert [x.split(" cannot ")[0] for x in logs] == [
        f"RELEASE UNUSABLE: release {OTHER}",
        "RELEASE UNUSABLE: release refused-one",
    ]
    assert why() is None  # the usable one is untouched
    # a kind its release does not run the scaffold as; a worker without a list or a lane for the kind
    one = tree(tmp_path / "one", change=lambda r: r["scaffolds"]["v22"].update(kinds=["p2m-v17"]))
    t18 = lanes18(tmp_path)
    listing(tmp_path, {KEY: entry(one)})
    lab = {"kind": "p2m-v18", "labels": {"scaffold": "v22", "release": KEY}}
    assert W.runnable_label(lab, tmp_path, t18, rels) == f"release {KEY} does not run scaffold v22 as kind p2m-v18"
    none = f"release {KEY}: this worker takes no task that names its release"
    assert W.runnable_label(lab, tmp_path, t, rels) == none  # no lane here claims p2m-v18
    assert W.runnable_label({**lab, "kind": "p2m-v17"}, tmp_path, t, None) == none
    assert W.runnable_label({**lab, "kind": "p2m-v17"}, tmp_path, None, rels) == none


def test_the_slot_gate_never_offers_a_task_whose_release_is_not_here(tmp_path: Path) -> None:
    """Through the harness's gate, as the worker builds it: such a task is not among what the gate would claim, so
    it is never claimed and given back (a give-back counts against the task at the gateway)."""
    from prove2me_agent.runtime import config

    t = lanes(tmp_path)
    rels = W.Releases(listing(tmp_path), "0.4.2")
    wc = config.worker({}, "h")
    gate: Any = W.slot_gate(cast(Any, Client()), wc, "w-1", list(t.kinds), tmp_path, None, t, rels)
    stamped_task = {"id": "t-a", "kind": "p2m-v17", "labels": {"scaffold": "v22", "release": KEY}}
    plain_task = {"id": "t-b", "kind": "p2m-v17", "labels": {"scaffold": "v22"}}
    assert gate.runnable(stamped_task) and gate.runnable(plain_task) is None
    listing(tmp_path, {KEY: entry(tree(tmp_path / "rel"))})
    assert gate.runnable(stamped_task) is None


def test_with_a_list_of_releases_a_new_claim_is_only_ever_the_gates_pick(tmp_path: Path) -> None:
    """The gate saw nothing queued (or could not read the list): the harness would claim by kind and could be handed
    a task posted since, whose release nobody judged. With a list of releases that claim is not sent."""
    from aisathome_harness import slotgate as SG

    class Queue(Client):
        def __init__(self) -> None:
            super().__init__()
            self.claims: list[Json] = []

        def claim(self, worker: str, lease_seconds: int = 600, **kw: Any) -> tuple[int, Json]:
            self.claims.append(kw)
            return 204, {}

    for f, sent in ((listing(tmp_path), 0), (None, 1)):
        q = Queue()
        gate = SG.SlotGate(q, 1, stats=dict, worker="w-1", kinds=["p2m-v17"])
        w, _c = worker(tmp_path, f, gate=gate, clock=Clock())
        w.c = W.Picked(q, gate, w.releases)
        assert isinstance(worker(tmp_path, f, gate=gate, clock=Clock())[0].c, W.Picked)
        gate.pick = None
        assert w.c.claim("w-1", 600, kinds=["p2m-v17"]) == (204, {}) and len(q.claims) == sent
        gate.pick = "t-a"  # the gate's pick, by id; and a held task taken back by id
        w.c.claim("w-1", 600, kinds=["p2m-v17"])
        w.c.claim("w-1", 600, task="t-b")
        assert [x.get("task") for x in q.claims[sent:]] == ["t-a", "t-b"] and gate.pick is None


# ----------------------------------------------------------------------------- the poster's release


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

    assert PC.run(o, PC.Services(queue=fail, store=fail, campaigns=fail, tasks=list), lines.append) == 0
    return json.loads(out.read_text()), lines


def test_post_release_stamps_every_task_and_its_follow_ups_and_submit_task_keep_it(tmp_path: Path) -> None:
    plain, plain_lines = post(tmp_path)
    tasks, lines = post(tmp_path, release=KEY, kind=R.CANARY_KIND)
    assert len(tasks) == len(plain) == 20
    for a, b in zip(plain, tasks, strict=True):
        # a task that names no release is what it was: version 2, no label
        assert "release" not in a["spec"] and a["spec"]["v"] == 2 == a["spec"]["pins"]["spec"]
        assert "release" not in a["labels"]
        assert b["spec"] == {
            **a["spec"],
            "v": 3,
            "pins": {**a["spec"]["pins"], "spec": 3, "kind": R.CANARY_KIND},
            "release": KEY,
        }
        assert list(b["spec"]) == [*a["spec"], "release"]
        assert b["labels"] == {**a["labels"], "release": KEY} == G.labels(b["spec"], gen=1)
        assert {k: v for k, v in b.items() if k not in ("kind", "spec", "labels")} == {
            k: v for k, v in a.items() if k not in ("kind", "spec", "labels")
        }
        assert W.label_misses(b) == [] == W.label_misses(a)
        spec.check(b["spec"])
    assert all(x.endswith(f"  kind {R.CANARY_KIND}  release {KEY}") for x in lines if x.startswith("would add "))
    assert not any("release" in x for x in plain_lines if x.startswith("would add "))
    # a follow-up task of the leaf (made by the child from its task's spec as run) keeps the release, in its spec and
    # as its label, and the version
    ran: Json = {**tasks[0]["spec"], "task": tasks[0]["id"], "date": "2030-01-01", "worker": "w-1"}
    child = TK.child_spec(
        cast(Any, ran), "hole", "t35-p2m-35ed0b-h1", gen=1, index=0, attempt=1, key="a" * 64, parent=tasks[0]["id"]
    )
    assert (child["release"], child["v"], child["pins"]["spec"]) == (KEY, 3, 3)
    follow = G.task_record(child, "t35-p2m-35ed0b-h1", "a hole", 1, "hole", gen=1, parent=tasks[0]["id"])
    assert follow["spec"]["release"] == KEY == follow["labels"]["release"] and follow["kind"] == R.CANARY_KIND
    assert W.label_misses(follow) == []
    spec.check(follow["spec"])
    # the submit task: version 2 (any runner's submit worker reads it), with the release as a record and a label
    proof = tmp_path / "proof"
    proof.mkdir()
    (proof / "solution.lean").write_text("theorem x : True := trivial\n")
    (proof / "explanation.md").write_text("why\n")
    sub = SU.task_record({**ran, "bundle": "sha256-" + "0" * 64}, proof, proof)
    assert (sub["spec"]["v"], sub["spec"]["release"], sub["kind"]) == (2, KEY, R.SUBMIT_KIND)
    assert sub["labels"] == {"leaf": ran["leaf_id"], "campaign": "t35", "release": KEY}
    spec.check(sub["spec"])
    assert SU.skip_reason({**ran, "submit": "auto"}) is None
    unstamped = SU.task_record({**plain[0]["spec"], "task": "t", "date": "2030-01-01"}, proof, proof)
    assert "release" not in unstamped["spec"] and unstamped["spec"]["v"] == 2 and "release" not in unstamped["labels"]


def test_the_fullest_task_keeps_within_the_gateways_label_limit(tmp_path: Path) -> None:
    """The gateway takes 16 labels. With every optional label a spec can give, the release and the model make 16; a
    real task is never both a hole and an assembly repair, so the fullest real one, a hole task, makes 15, which leaves
    the outline's `hole_states` its place."""
    from prove2me_agent.runtime import budget_label as BL

    tasks, _ = post(tmp_path, release=KEY)
    full: Json = {
        **tasks[0]["spec"],
        "lane": "hard",
        "rubric_class": "moderate-hard",
        "rubric": "r1",
        "selection_label": True,
        "bundle": "sha256-" + "0" * 64,
        "v5": {"role": "asm", "gen": 3, "task": "t35-p2m-35ed0b-a3", "asm_repair": True},
        "model": "new-model",
    }
    labels = G.labels(cast(Any, full), gen=3, hole_index=2)
    labels.setdefault(BL.LABEL, "1")  # a token scaffold's funded cap, whatever this spec's scaffold is
    assert sorted(labels) == sorted(
        [
            "trial",
            "leaf",
            "alias",
            "group",
            "scaffold",
            "lane",
            "rubric_class",
            "rubric",
            "selection",
            "bundle",
            "release",
            "model",
            BL.LABEL,
            "outline",
            "hole",
            "repair",
        ]
    )
    assert len(labels) == 16 == TK.LABELS_MAX
    assert labels["release"] == KEY and labels["model"] == "new-model"
    hole = G.labels(cast(Any, {**full, "v5": {}}), gen=3, hole_index=2)
    hole.setdefault(BL.LABEL, "1")
    assert len(hole) == 15 and len({**hole, TK.HOLE_STATES: "x"}) == 16


def test_the_contract_ties_the_release_to_version_3_and_takes_any_id(tmp_path: Path) -> None:
    tasks, _ = post(tmp_path, release=KEY)
    good = tasks[0]["spec"]
    for bad in (
        {**good, "v": 2},
        {**good, "pins": {**good["pins"], "spec": 2}},
        {k: v for k, v in good.items() if k != "release"},
        {**good, "release": "Not-An-Id"},
        {**good, "release": "ab"},
        {**good, "release": None},
    ):
        with pytest.raises(spec.SpecError):
            spec.check(bad)
    # the id is opaque: whatever the runners' set-up names, not one artifact's naming
    for key in ("abc", "model-weights-2", "x" * 63, "0-9"):
        other, _ = post(tmp_path, release=key)
        assert {(t["spec"]["release"], t["labels"]["release"]) for t in other} == {(key, key)}
    for key in ("ab", "Upper", "-first", "x" * 64, KEY + "\n", "with space"):
        with pytest.raises(SystemExit, match=r"--release .*a release id is 3-63 of a-z, 0-9 and '-'"):
            post(tmp_path, release=key)
    # the id is a public label, and the gateway takes no label that reads like a key: refused here, in a dry run too
    for key in ("sk-example1", "nt-a-0123abcd", "pc-0123456789ab", "release-ghp-abcdefgh", "bearer-1"):
        with pytest.raises(SystemExit, match=r"--release .*it reads like a key"):
            post(tmp_path, release=key)


def test_the_command_line_takes_release(capsys: pytest.CaptureFixture[str]) -> None:
    plan = FIXTURE / "root" / "plans" / "t35-mh.json"
    assert cli.main(["post", str(plan), "--dry-run", "--no-bundle", "--release", KEY]) == 0
    added = [x for x in capsys.readouterr().out.splitlines() if x.startswith("would add ")]
    assert len(added) == 20 and all(x.endswith(f"  release {KEY}") for x in added)


def test_a_task_that_names_its_model_runs_only_on_a_release_that_reads_it() -> None:
    """A release without the feature `task_model` would ignore the spec's `model` and run the runner's model: the
    worker gives such a task back at its pin check; a task without `model` is not asked for it."""
    assert "task_model" in R.FEATURES and "task_model" in R.runs().features
    sp = stamped(model="new-model")
    assert W.pin_misses(sp, "0.4.2") == []
    older = dataclasses.replace(R.runs(), features=tuple(f for f in R.FEATURES if f != "task_model"))
    assert W.pin_misses(sp, "0.4.2", older) == [
        "the spec names its model; this release does not read it (no feature task_model)"
    ]
    assert W.pin_misses(stamped(), "0.4.2", older) == []


# ----------------------------------------------------------------------------- the model label


def test_a_task_that_names_a_model_carries_it_as_a_label_and_its_follow_ups_too(tmp_path: Path) -> None:
    tasks, _ = post(tmp_path, release=KEY)
    assert all("model" not in t["labels"] for t in tasks)  # no model in the spec: no label
    named: list[Json] = [{**t, "spec": {**t["spec"], "model": "agent-muse"}} for t in tasks]
    for t in named:
        rec = G.task_record(t["spec"], t["id"], t["title"], t["order"], "skeleton", gen=1)
        assert rec["labels"] == {**t["labels"], "model": "agent-muse"} == G.labels(rec["spec"], gen=1)
        assert W.label_misses(rec) == []
        spec.check(rec["spec"])
    ran: Json = {**named[0]["spec"], "task": named[0]["id"], "date": "2030-01-01", "worker": "w-1"}
    child = TK.child_spec(
        cast(Any, ran), "hole", "t35-p2m-35ed0b-h1", gen=1, index=0, attempt=1, key="a" * 64, parent=named[0]["id"]
    )
    follow = G.task_record(child, "t35-p2m-35ed0b-h1", "a hole", 1, "hole", gen=1, parent=named[0]["id"])
    assert follow["spec"]["model"] == "agent-muse" == follow["labels"]["model"]
    assert W.label_misses(follow) == []
    # the submit task runs no model: no model label, as before
    proof = tmp_path / "proof"
    proof.mkdir()
    (proof / "solution.lean").write_text("theorem x : True := trivial\n")
    (proof / "explanation.md").write_text("By trivial.")
    sub = SU.task_record({**ran, "task": named[0]["id"]}, proof, proof)
    assert "model" not in sub["labels"] and "model" not in sub["spec"]


@pytest.mark.parametrize(
    ("label", "named", "bad"),
    [
        ("agent-muse", "agent-muse", False),
        (None, None, False),
        (None, "agent-muse", False),  # made by a release from before the label
        ("agent-muse", "other-model", True),
        ("agent-muse", None, True),
    ],
)
def test_a_claimed_task_whose_model_label_and_spec_disagree_is_given_back(
    tmp_path: Path, label: str | None, named: str | None, bad: bool
) -> None:
    tasks, _ = post(tmp_path, release=KEY)
    t = tasks[0]
    sp = {**t["spec"], **({"model": named} if named else {})}
    lab = {**t["labels"], **({"model": label} if label else {})}
    why = W.label_misses({**t, "spec": sp, "labels": lab})
    assert bool(why) == bad
    if bad:
        assert why == [f"a bad task: its label names a model, its spec {'another' if named else 'none'}"]


def test_a_claimed_task_whose_model_label_disagrees_is_given_back_and_passed_over(tmp_path: Path) -> None:
    w, c, gate = gated(tmp_path, listing(tmp_path, {}))
    w.execute = lambda rec: pytest.fail("the task ran")
    w.start({**task("t-model", stamped()), "labels": {"release": KEY, "model": "other-model"}}, "l1")
    assert gate.skip == {"t-model": 1000.0 + W.SKIP_SELECTION_S}
    (reason,) = [x[3] for x in c.fails]
    assert "a bad task: its label names a model, its spec none" in reason and "other-model" not in reason
    assert all(x[-1] == {"requeue": True} for x in c.fails) and c.done == []


def test_a_409_tries_the_form_without_the_model_label_first(tmp_path: Path) -> None:
    tasks, _ = post(tmp_path, release=KEY)
    rec = G.task_record({**tasks[0]["spec"], "model": "agent-muse"}, tasks[0]["id"], "t", 1, "skeleton", gen=1)
    forms = G.legacy_forms(rec)
    assert forms[0]["labels"] == {k: v for k, v in rec["labels"].items() if k != "model"}
    assert all("model" not in f["labels"] for f in forms)
    assert forms[1:] == G.legacy_forms(forms[0])


# ----------------------------------------------------------------------------- the per-model slot gate


def test_the_default_model_is_the_runners_model_when_it_is_a_role() -> None:
    assert G.default_model({"P2M_MODEL": "agent"}) == "agent"
    assert G.default_model({"P2M_MODEL": " agent-muse "}) == "agent-muse"
    assert G.default_model({"P2M_MODEL": "Qwen/Qwen3-8B"}) is None
    assert G.default_model({}) is None


def test_the_per_model_arguments_go_only_to_a_harness_that_takes_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisathome_harness import slotgate as SG

    from prove2me_agent.runtime import config

    def old(a: int, b: int = 0) -> None: ...

    def new(a: int, default_model: str | None = None, model: str | None = None) -> None: ...

    assert G.harness_kwargs(old, default_model="agent", model="m") == {}
    assert G.harness_kwargs(new, default_model="agent", model=None) == {"default_model": "agent", "model": None}
    t = lanes(tmp_path)
    wc = config.worker({}, "h")
    # the installed harness, whichever it is: the gate is built either way
    gate: Any = W.slot_gate(cast(Any, Client()), wc, "w-1", list(t.kinds), tmp_path, None, t, None, "agent")
    takes = "default_model" in inspect.signature(SG.SlotGate).parameters
    assert getattr(gate, "default_model", None) == ("agent" if takes else None)
    seen: list[dict[str, Any]] = []

    class Newer:
        def __init__(self, *a: Any, default_model: str | None = None, **kw: Any) -> None:
            seen.append({"default_model": default_model})

    class Older:
        def __init__(self, *a: Any, uses_model: Any = None, **kw: Any) -> None:
            assert "default_model" not in kw
            seen.append(kw)

    monkeypatch.setattr(SG, "SlotGate", Newer)
    W.slot_gate(cast(Any, Client()), wc, "w-1", list(t.kinds), tmp_path, None, t, None, "agent")
    assert seen[-1] == {"default_model": "agent"}
    monkeypatch.setattr(SG, "SlotGate", Older)
    W.slot_gate(cast(Any, Client()), wc, "w-1", list(t.kinds), tmp_path, None, t, None, "agent")
    assert "default_model" not in seen[-1]
