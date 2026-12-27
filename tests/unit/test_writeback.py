# SPDX-License-Identifier: Apache-2.0
"""`p2m-select writeback` (replenish/writeback.py): an automatic trial's records from its replenisher bundle, written
into a records folder. The bundle is synthetic: a register of two earlier leaves, one earlier selection, and trial t7's
own selection with two new leaves; no real theorem data. Nothing here needs the harness or a network."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import tarfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.replenish import gw
from prove2me_agent.replenish import policy as RP
from prove2me_agent.replenish import run as R
from prove2me_agent.replenish import writeback as WB
from prove2me_agent.selection import auto_cli
from prove2me_agent.selection import catalog_store as CS
from prove2me_agent.selection import cli as select_cli

Json = dict[str, Any]
OLD = "2000-01-01"
NEW = "2000-01-05-t7mh"
APPROVED = "Standing approval: a test policy."


def uuid(n: int) -> str:
    h = f"{n:02x}" * 16
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def line(n: int, alias: str, selection: str) -> Json:
    t = uuid(n)
    return {
        "id": "p2m-" + t[:6],
        "theorem_id": t,
        "theorem": f"Synthetic.thm_{n}",
        "alias": alias,
        "selection": selection,
        "group": "open",
        "origin": "a synthetic selection",
        "first_seen": selection[:10],
        "added": selection[:10],
    }


def jsonl(lines: list[Json]) -> str:
    return "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines)


EARLIER = [line(0x11, "N1", OLD), line(0x22, "N2", OLD)]
ADDED = [line(0x33, "N3", NEW), line(0x44, "N4", NEW)]


def put(p: Path, text: str | bytes) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text, encoding="utf-8")


def policy_bytes(approved: str | None = APPROVED) -> bytes:
    doc = {"schema": RP.SCHEMA, "approval": {"approved": approved, "by": "maintainer", "expires": "2000-02-01"}}
    return (json.dumps(doc, indent=1) + "\n").encode()


def selection(root: Path, name: str, lines: list[Json]) -> None:
    leaves = [{"id": x["alias"], "theorem_id": x["theorem_id"], "theorem_name": x["theorem"]} for x in lines]
    put(root / "raw" / name / "selection.json", json.dumps({"asof": name[:10], "leaves": leaves}, indent=1) + "\n")
    for x in lines:
        put(root / "raw" / name / "mirror" / "Theorems" / f"{x['alias']}.lean", f"theorem t_{x['alias']} : True\n")


def make_root(
    root: Path, *, policy: bytes | None = None, trial_approved: str | None = None, without: str | None = None
) -> Path:
    put(root / "auto.json", json.dumps({"schema": "p2m-auto/1", "trial": "t7", "new": []}, indent=1) + "\n")
    put(root / "leaves.jsonl", jsonl(EARLIER + ADDED))
    put(root / "leaves.jsonl.lock", "")
    put(root / "plans" / "t7.json", json.dumps({"trial": 7, "blocks": [{"selection": OLD}]}) + "\n")
    put(root / "plans" / "t7-mh.json", json.dumps({"trial": 7, "blocks": [{"selection": NEW}]}) + "\n")
    if without:
        (root / "plans" / without).unlink()
    trial: Json = {
        "schema": "p2m-trial/1",
        "trial": 7,
        "date": "2000-01-05",
        "approved": trial_approved,
        "decisions": [],
    }
    put(root / "trials" / "t7.json", json.dumps(trial, indent=2) + "\n")
    put(root / R.POLICY_COPY, policy if policy is not None else policy_bytes())
    selection(root, OLD, EARLIER)
    selection(root, NEW, ADDED)
    return root


def bundle(tmp: Path, **kw: Any) -> tuple[str, bytes]:
    """The root as the replenisher stores it (`run.pack_root`'s gzip'd tar and key; packed here without the harness
    that its tar writer imports)."""
    data = CS.pack(R.root_files(make_root(tmp / "root", **kw)))
    return f"{R.BUNDLE_PREFIX}sha256-{hashlib.sha256(data).hexdigest()}/{R.ROOT_TAR}", data


@pytest.fixture
def records(tmp_path: Path) -> Path:
    """A records folder that holds the earlier selection and its register lines, and nothing of t7."""
    d = tmp_path / "records"
    put(d / "leaves.jsonl", jsonl(EARLIER))
    selection(d, OLD, EARLIER)
    put(d / "raw" / OLD / "notes.md", "a file the bundle does not have\n")
    return d


def tree(d: Path) -> dict[str, bytes]:
    """The records folder's files, but the register's lock file (every register writer takes it; empty)."""
    return {
        p.relative_to(d).as_posix(): p.read_bytes()
        for p in sorted(d.rglob("*"))
        if p.is_file() and p.name != "leaves.jsonl.lock"
    }


def src(data: bytes) -> WB.Source:
    return WB.Source(data, None, "test")


def test_a_bundle_is_written_back(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    plan = WB.writeback(src(data), records, "t7", dry_run=False)
    got = tree(records)
    pol = policy_bytes()
    want_line = f"standing approval {hashlib.sha256(pol).hexdigest()[:12]}: {APPROVED}"
    assert RP.standing_line(pol) == want_line
    trial = json.loads(got["trials/t7.json"])
    assert trial["approved"] == want_line
    # the entry the poster adds for the line (policy.apply), on the trial file's date without an approval label
    assert trial["decisions"] == [{"on": "2000-01-05", "by": RP.STANDING, "text": want_line}]
    assert got["plans/t7.json"] == (tmp_path / "root" / "plans" / "t7.json").read_bytes()
    assert "plans/t7-mh.json" in got
    assert f"raw/{NEW}/selection.json" in got
    assert f"raw/{NEW}/mirror/Theorems/N3.lean" in got
    assert got["raw/2000-01-05/t7-selection/auto.json"] == (tmp_path / "root" / "auto.json").read_bytes()
    assert got["raw/2000-01-05/t7-selection/replenish-policy.json"] == pol
    assert got[f"raw/{OLD}/notes.md"] == b"a file the bundle does not have\n"
    # the register: the new leaves' lines appended, in the bundle's order, the earlier ones untouched
    assert got["leaves.jsonl"].decode() == jsonl(EARLIER + ADDED)
    assert [x["id"] for x in plan.lines] == [x["id"] for x in ADDED]
    assert plan.lines_there == 2
    assert f"raw/{OLD}/selection.json" in plan.same
    assert plan.left_out == []
    out = WB.summary(plan, dry_run=False)
    assert out[-1].startswith("writeback: t7: 8 files written, 3 already there; 2 register lines added")


def test_a_second_run_changes_nothing_and_says_so(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    WB.writeback(src(data), records, "t7", dry_run=False)
    before = tree(records)
    plan = WB.writeback(src(data), records, "t7", dry_run=False)
    assert plan.empty
    assert tree(records) == before
    assert WB.summary(plan, dry_run=False) == [
        "writeback: t7: nothing to write: the records already hold it (11 files, 4 register lines)"
    ]


def test_a_dry_run_lists_and_writes_nothing(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    before = tree(records)
    plan = WB.writeback(src(data), records, "t7", dry_run=True)
    assert tree(records) == before
    assert not (records / "leaves.jsonl.lock").exists()
    out = WB.summary(plan, dry_run=True)
    assert "writeback: would write trials/t7.json" in out
    assert "writeback: would write raw/2000-01-05/t7-selection/auto.json" in out
    assert out[-1].startswith("writeback: t7 (dry run): 8 files to write, 3 already there; 2 register lines to add")


@pytest.mark.parametrize(
    "rel",
    ["plans/t7.json", "trials/t7.json", f"raw/{OLD}/selection.json", "raw/2000-01-05/t7-selection/auto.json"],
)
def test_an_existing_file_with_other_bytes_is_refused_and_nothing_is_written(
    tmp_path: Path, records: Path, rel: str
) -> None:
    _, data = bundle(tmp_path)
    put(records / rel, "something else\n")
    before = tree(records)
    with pytest.raises(WB.WritebackError, match=re.escape(rel)):
        WB.writeback(src(data), records, "t7", dry_run=False)
    assert tree(records) == before


def test_a_register_line_that_differs_is_refused(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    other = {**ADDED[0], "alias": "N99"}  # the same leaf id, another line
    put(records / "leaves.jsonl", jsonl([*EARLIER, other]))
    before = tree(records)
    with pytest.raises(WB.WritebackError, match=re.escape("register: p2m-333333 is in the records' leaves.jsonl")):
        WB.writeback(src(data), records, "t7", dry_run=False)
    assert tree(records) == before


def test_a_theorem_the_register_has_under_another_id_is_refused(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    same_theorem = {**ADDED[1], "id": "p2m-44444444", "alias": "N98"}
    put(records / "leaves.jsonl", jsonl([*EARLIER, same_theorem]))
    before = tree(records)
    with pytest.raises(WB.WritebackError, match="two ids"):
        WB.writeback(src(data), records, "t7", dry_run=False)
    assert tree(records) == before


def test_a_policy_without_approval_text_gives_no_line_and_is_refused(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path, policy=policy_bytes(None))
    with pytest.raises(WB.WritebackError, match="approval line cannot be computed"):
        WB.writeback(src(data), records, "t7", dry_run=False)
    assert not (records / "trials").exists()


def test_a_trial_file_with_another_approval_line_is_refused(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path, trial_approved="approved by hand")
    with pytest.raises(WB.WritebackError, match="another approval line"):
        WB.writeback(src(data), records, "t7", dry_run=False)


@pytest.mark.parametrize("missing", ["t7.json", "t7-mh.json"])
def test_a_bundle_without_one_of_the_trials_two_plans_is_refused(tmp_path: Path, records: Path, missing: str) -> None:
    _, data = bundle(tmp_path, without=missing)
    with pytest.raises(WB.WritebackError, match=re.escape(f"the bundle holds no plans/{missing}")):
        WB.writeback(src(data), records, "t7", dry_run=False)
    assert not (records / "trials").exists()


def test_the_standing_line_is_the_policys_own() -> None:
    example = Path(__file__).resolve().parents[2] / "examples" / "replenish-policy.json"
    raw = json.loads(example.read_text())
    raw["approval"] = {"approved": APPROVED, "by": "maintainer", "expires": "2000-02-01"}
    data = (json.dumps(raw, indent=1) + "\n").encode()
    assert RP.from_bytes(data).line() == RP.standing_line(data)


def test_a_folder_without_a_register_or_the_wrong_trial_is_refused(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    with pytest.raises(WB.WritebackError, match=re.escape("no leaves.jsonl")):
        WB.writeback(src(data), tmp_path / "elsewhere", "t7", dry_run=False)
    with pytest.raises(WB.WritebackError, match="trial 't7', not t8"):
        WB.writeback(src(data), records, "t8", dry_run=False)
    with pytest.raises(WB.WritebackError, match="is not a trial"):
        WB.writeback(src(data), records, "../t7", dry_run=False)


def test_an_unsafe_bundle_is_refused(tmp_path: Path, records: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        ti = tarfile.TarInfo("plans")
        ti.type, ti.linkname = tarfile.SYMTYPE, "/etc"
        tf.addfile(ti)
    before = tree(records)
    with pytest.raises(WB.WritebackError, match="does not unpack"):
        WB.writeback(src(gzip.compress(buf.getvalue())), records, "t7", dry_run=False)
    assert tree(records) == before


def test_a_link_in_the_records_folder_is_refused(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    (tmp_path / "outside").mkdir()
    (records / "plans").symlink_to(tmp_path / "outside", target_is_directory=True)
    with pytest.raises(WB.WritebackError, match="plans in the records folder is a link"):
        WB.writeback(src(data), records, "t7", dry_run=False)
    assert not any((tmp_path / "outside").iterdir())


def label_line(x: Json) -> Json:
    """`x` as a later selection rebuilds it from the campaign's item labels (`campaignreg.lines`)."""
    return {**x, "origin": None, "first_seen": None}


T8 = "2000-01-06-t8mh"
T8_LINE = line(0x55, "N5", T8)


def make_t8(root: Path) -> Path:
    """Trial t8, selected before t7 was written back: its register holds t7's leaves rebuilt from the gateway's
    labels, and its raw/ t7's selection (from t7's bundle)."""
    make_root(root)
    put(root / "auto.json", json.dumps({"schema": "p2m-auto/1", "trial": "t8", "new": []}, indent=1) + "\n")
    put(root / "leaves.jsonl", jsonl([*EARLIER, *(label_line(x) for x in ADDED), T8_LINE]))
    for f in ("plans/t7.json", "plans/t7-mh.json", "trials/t7.json"):
        (root / f).unlink()
    put(root / "plans" / "t8.json", json.dumps({"trial": 8, "blocks": [{"selection": OLD}]}) + "\n")
    put(root / "plans" / "t8-mh.json", json.dumps({"trial": 8, "blocks": [{"selection": T8}]}) + "\n")
    trial: Json = {"schema": "p2m-trial/1", "trial": 8, "date": "2000-01-06", "approved": None, "decisions": []}
    put(root / "trials" / "t8.json", json.dumps(trial, indent=2) + "\n")
    selection(root, T8, [T8_LINE])
    return root


@pytest.mark.parametrize("t7_first", [True, False])
def test_two_trials_write_back_in_either_order(tmp_path: Path, records: Path, t7_first: bool) -> None:
    _, t7 = bundle(tmp_path)
    t8 = CS.pack(R.root_files(make_t8(tmp_path / "root8")))
    order = [("t7", t7), ("t8", t8)] if t7_first else [("t8", t8), ("t7", t7)]
    plans = [WB.writeback(src(data), records, cid, dry_run=False) for cid, data in order]
    by = dict(zip([cid for cid, _ in order], plans, strict=True))
    lines = [json.loads(x) for x in (records / "leaves.jsonl").read_text().splitlines()]
    # every line is a full one: the label-rebuilt copies of t7's leaves were never written
    assert sorted(x["id"] for x in lines) == sorted(x["id"] for x in [*EARLIER, *ADDED, T8_LINE])
    assert all(x["first_seen"] for x in lines)
    if t7_first:
        assert by["t8"].from_labels == [] and by["t8"].lines_there == 4
    else:
        assert by["t8"].from_labels == [x["id"] for x in ADDED]
        assert any("left to their own trial's writeback" in x for x in WB.summary(by["t8"], dry_run=False))
    for cid, data in order:  # and both are idempotent
        assert WB.writeback(src(data), records, cid, dry_run=False).empty


def test_a_label_line_that_disagrees_with_the_register_is_refused(tmp_path: Path, records: Path) -> None:
    _, t7 = bundle(tmp_path)
    WB.writeback(src(t7), records, "t7", dry_run=False)
    root = make_t8(tmp_path / "root8")
    put(root / "leaves.jsonl", jsonl([*EARLIER, label_line({**ADDED[0], "alias": "N97"}), T8_LINE]))
    with pytest.raises(WB.WritebackError, match="rebuilt from the gateway's labels"):
        WB.writeback(src(CS.pack(R.root_files(root))), records, "t8", dry_run=False)


def test_a_linked_register_or_lock_is_refused(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("keep\n")
    (records / "leaves.jsonl.lock").symlink_to(outside)
    with pytest.raises(WB.WritebackError, match=re.escape("leaves.jsonl.lock in the records folder is a link")):
        WB.writeback(src(data), records, "t7", dry_run=False)
    assert outside.read_text() == "keep\n"
    (records / "leaves.jsonl.lock").unlink()
    (records / "leaves.jsonl").rename(tmp_path / "reg.jsonl")
    (records / "leaves.jsonl").symlink_to(tmp_path / "reg.jsonl")
    with pytest.raises(WB.WritebackError, match=re.escape("leaves.jsonl in the records folder is a link")):
        WB.writeback(src(data), records, "t7", dry_run=True)


def test_a_file_where_a_folder_is_needed_is_refused_by_the_dry_run_too(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    put(records / "trials", "a file\n")
    before = tree(records)
    for dry in (True, False):
        with pytest.raises(WB.WritebackError, match="trials in the records folder is not a folder"):
            WB.writeback(src(data), records, "t7", dry_run=dry)
    assert tree(records) == before


def test_a_corrupt_bundle_is_refused(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    broken = data[:20] + bytes(b ^ 0xFF for b in data[20:200]) + data[200:]
    with pytest.raises(WB.WritebackError, match="does not unpack"):
        WB.writeback(src(broken), records, "t7", dry_run=False)


# ---------------------------------------------------------------------------------------------- from the gateway


class Api:
    """The gateway's public campaign list (gw.Api); nothing is written."""

    def __init__(self, camps: list[Json]) -> None:
        self.camps = camps

    @property
    def base(self) -> str:
        return "https://gateway.invalid"

    @property
    def project(self) -> str:
        return "prove2me"

    @property
    def keyed(self) -> bool:
        return False

    def get(self, path: str) -> Json:
        assert "/campaigns" in path
        return {"campaigns": self.camps}

    def call(
        self,
        method: str,
        path: str,
        body: Json | None = None,
        auth: bool = True,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, Json]:
        raise AssertionError("writeback writes nothing to the gateway")


class Store:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects

    def get_or_none(self, key: str) -> bytes | None:
        return self.objects.get(key)

    def put_new(self, key: str, data: bytes) -> bool:
        raise AssertionError("writeback writes nothing to the store")


def camp(key: str, sha: str, **labels: str) -> Json:
    return {
        "id": "t7",
        "status": "running",
        "labels": {"posted_by": R.POSTED_BY, "run": "1", "bundle": key, "plan_sha256": sha, **labels},
    }


def plans_sha(tmp_path: Path) -> str:
    root = tmp_path / "root"
    return R.plan_sha256(root, R.plans_of(root, "t7"))


def test_a_bundle_from_the_store_by_the_campaigns_label(tmp_path: Path, records: Path) -> None:
    key, data = bundle(tmp_path)
    s = WB.from_gateway(Api([camp(key, plans_sha(tmp_path))]), lambda: Store({key: data}), "t7")
    assert s.where == key
    plan = WB.writeback(s, records, "t7", dry_run=False)
    assert len(plan.lines) == 2


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"labels": {"posted_by": "someone"}}, "not posted by the replenisher"),
        ({"labels": {"voided": "2"}}, "was voided"),
        ({"status": R.C_PREPARING}, "still preparing"),
        ({"labels": {"bundle": "env/trial/x/bundle.tar"}}, "not a replenisher bundle key"),
        ({"id": "t6"}, "no campaign t7"),
    ],
)
def test_a_campaign_not_the_replenishers_or_voided_is_refused(tmp_path: Path, change: Json, why: str) -> None:
    key, data = bundle(tmp_path)
    c = camp(key, plans_sha(tmp_path))
    c = {**c, **{k: v for k, v in change.items() if k != "labels"}}
    c["labels"] = {**c["labels"], **change.get("labels", {})}

    def no_store() -> Store:
        raise AssertionError("the store is opened only for a campaign that passed")

    with pytest.raises(WB.WritebackError, match=why):
        WB.from_gateway(Api([c]), no_store, "t7")
    assert data


def test_a_store_object_that_is_not_its_key_or_plans_not_the_campaigns_are_refused(
    tmp_path: Path, records: Path
) -> None:
    key, data = bundle(tmp_path)
    with pytest.raises(WB.WritebackError, match="does not hash to its key"):
        WB.from_gateway(Api([camp(key, plans_sha(tmp_path))]), lambda: Store({key: data + b"x"}), "t7")
    with pytest.raises(WB.WritebackError, match="is not in the store"):
        WB.from_gateway(Api([camp(key, plans_sha(tmp_path))]), lambda: Store({}), "t7")
    s = WB.from_gateway(Api([camp(key, "0" * 64)]), lambda: Store({key: data}), "t7")
    with pytest.raises(WB.WritebackError, match="plan_sha256"):
        WB.writeback(s, records, "t7", dry_run=False)
    assert not (records / "trials").exists()


# ------------------------------------------------------------------------------------------------------ the command


def test_the_command_writes_back_a_local_bundle(
    tmp_path: Path, records: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, data = bundle(tmp_path)
    f = tmp_path / "root.tar.gz"
    f.write_bytes(data)
    argv = ["writeback", "--campaign", "t7", "--records", str(records), "--bundle", str(f)]
    assert select_cli.main([*argv, "--dry-run"]) == 0
    assert "8 files to write" in capsys.readouterr().out
    assert not (records / "trials").exists()
    assert select_cli.main(argv) == 0
    cap = capsys.readouterr()
    assert "8 files written" in cap.out
    assert "catalog-mark tried" in cap.err
    assert select_cli.main(argv) == 0
    assert "nothing to write" in capsys.readouterr().out
    put(records / "plans" / "t7.json", "changed\n")
    with pytest.raises(
        SystemExit, match=re.escape("writeback: plans/t7.json is in the records folder with other bytes")
    ):
        select_cli.main(argv)


def test_the_command_fetches_the_campaigns_bundle_from_the_store(
    tmp_path: Path, records: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key, data = bundle(tmp_path)
    api = Api([camp(key, plans_sha(tmp_path))])

    def from_env(env: Mapping[str, str] | None = None) -> Api:
        return api

    monkeypatch.setattr(gw.Client, "from_env", staticmethod(from_env))
    monkeypatch.setattr(auto_cli, "_open_store", lambda: Store({key: data}))
    assert select_cli.main(["writeback", "--campaign", "t7", "--records", str(records)]) == 0
    cap = capsys.readouterr()
    assert f"from {key}" in cap.err
    assert "2 register lines added" in cap.out
    api.camps[0]["labels"]["voided"] = "9"
    with pytest.raises(SystemExit, match="writeback: t7 was voided"):
        select_cli.main(["writeback", "--campaign", "t7", "--records", str(records)])


# ------------------------------------------------------------------------------------------- the approving policy


def sha12(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def test_the_campaigns_approval_label_gives_the_entrys_day(tmp_path: Path, records: Path) -> None:
    key, data = bundle(tmp_path)
    pol = policy_bytes()
    c = camp(key, plans_sha(tmp_path), approval=f"{sha12(pol)} 2000-01-06")
    s = WB.from_gateway(Api([c]), lambda: Store({key: data}), "t7")
    assert s.approval == (sha12(pol), "2000-01-06")
    WB.writeback(s, records, "t7", dry_run=False)
    trial = json.loads((records / "trials" / "t7.json").read_text())
    assert trial["approved"] == RP.standing_line(pol)
    assert trial["decisions"] == [{"on": "2000-01-06", "by": RP.STANDING, "text": RP.standing_line(pol)}]
    assert not (records / "raw" / "2000-01-05" / "t7-selection" / WB.APPROVAL_POLICY).exists()


def test_a_trial_resumed_under_a_later_policy_carries_that_policys_line(tmp_path: Path, records: Path) -> None:
    key, data = bundle(tmp_path)
    later = policy_bytes("Standing approval: renewed.")
    c = camp(key, plans_sha(tmp_path), approval=f"{sha12(later)} 2000-01-09")
    s = WB.from_gateway(Api([c]), lambda: Store({key: data}), "t7")
    before = tree(records)
    with pytest.raises(WB.WritebackError, match=f"approved under the policy {sha12(later)}.*give that policy"):
        WB.writeback(s, records, "t7", dry_run=False)
    with pytest.raises(WB.WritebackError, match=f"the one given is {sha12(policy_bytes())}"):
        WB.writeback(s, records, "t7", dry_run=False, policy=policy_bytes())
    assert tree(records) == before
    WB.writeback(s, records, "t7", dry_run=False, policy=later)
    trial = json.loads((records / "trials" / "t7.json").read_text())
    assert trial["approved"] == RP.standing_line(later) != RP.standing_line(policy_bytes())
    assert trial["decisions"] == [{"on": "2000-01-09", "by": RP.STANDING, "text": RP.standing_line(later)}]
    record = records / "raw" / "2000-01-05" / "t7-selection"
    assert (record / WB.APPROVAL_POLICY).read_bytes() == later
    assert (record / R.POLICY_COPY).read_bytes() == policy_bytes()  # the copy the plans were checked against


def test_a_policy_with_nothing_to_approve_or_a_bad_label_is_refused(tmp_path: Path, records: Path) -> None:
    key, data = bundle(tmp_path)
    with pytest.raises(WB.WritebackError, match="--policy: t7 names no approving policy"):
        WB.writeback(src(data), records, "t7", dry_run=True, policy=policy_bytes())
    for bad in ("someone 2000-01-06", f"{sha12(policy_bytes())} 2000-02-30"):
        c = camp(key, plans_sha(tmp_path), approval=bad)
        with pytest.raises(WB.WritebackError, match="its approval label"):
            WB.from_gateway(Api([c]), lambda: Store({key: data}), "t7")
    f = tmp_path / "root.tar.gz"
    f.write_bytes(data)
    plain = policy_bytes("Standing approval: renewed, ask jane.doe@example.org.")
    escaped = plain.replace(b"@", b"\\u0040")  # JSON decodes it back to the address
    assert b"@" not in escaped and json.loads(escaped) == json.loads(plain)
    for later in (plain, escaped):
        s = WB.from_file(f, f"{sha12(later)} 2000-01-09")
        with pytest.raises(WB.WritebackError, match=r"--policy: it holds personal data \(email\)"):
            WB.writeback(s, records, "t7", dry_run=True, policy=later)
    assert not (records / "trials").exists()


def test_a_local_bundle_takes_its_campaigns_label_with_approval(tmp_path: Path, records: Path) -> None:
    _, data = bundle(tmp_path)
    later = policy_bytes("Standing approval: renewed.")
    f = tmp_path / "root.tar.gz"
    f.write_bytes(data)
    with pytest.raises(WB.WritebackError, match="--approval"):
        WB.from_file(f, "not a label")
    WB.writeback(WB.from_file(f, f"{sha12(later)} 2000-01-09"), records, "t7", dry_run=False, policy=later)
    trial = json.loads((records / "trials" / "t7.json").read_text())
    assert trial["decisions"] == [{"on": "2000-01-09", "by": RP.STANDING, "text": RP.standing_line(later)}]


def test_the_command_takes_the_approving_policy(
    tmp_path: Path, records: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key, data = bundle(tmp_path)
    later = policy_bytes("Standing approval: renewed.")
    api = Api([camp(key, plans_sha(tmp_path), approval=f"{sha12(later)} 2000-01-09")])

    def from_env(env: Mapping[str, str] | None = None) -> Api:
        return api

    monkeypatch.setattr(gw.Client, "from_env", staticmethod(from_env))
    monkeypatch.setattr(auto_cli, "_open_store", lambda: Store({key: data}))
    argv = ["writeback", "--campaign", "t7", "--records", str(records)]
    with pytest.raises(SystemExit, match="give that policy with --policy"):
        select_cli.main(argv)
    (tmp_path / "later.json").write_bytes(later)
    assert select_cli.main([*argv, "--policy", str(tmp_path / "later.json")]) == 0
    assert "9 files written" in capsys.readouterr().out


def test_personal_data_hidden_by_json_escapes_is_refused_in_either_policy(tmp_path: Path, records: Path) -> None:
    card = policy_bytes("Standing approval.\n4111111111111111")  # after an escaped newline: no word boundary raw
    assert b"\\n4111111111111111" in card
    email = policy_bytes("Standing approval: ask jane.doe@example.org.").replace(b"@", b"\\u0040")
    for i, pol in enumerate((card, email)):
        _, data = bundle(tmp_path / f"b{i}", policy=pol)
        with pytest.raises(WB.WritebackError, match=r"the bundle's replenish-policy.json: it holds personal data"):
            WB.writeback(src(data), records, "t7", dry_run=True)
        key, plain = bundle(tmp_path / f"c{i}")
        s = WB.Source(plain, None, "test", (sha12(pol), "2000-01-09"))
        with pytest.raises(WB.WritebackError, match=r"--policy: it holds personal data"):
            WB.writeback(s, records, "t7", dry_run=True, policy=pol)
        assert key
    assert not (records / "trials").exists()
