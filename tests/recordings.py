# SPDX-License-Identifier: Apache-2.0
"""The test corpus: where the tests find it, and the selection's replay.

The corpus is not in git. It is one versioned release asset of this repository (pseudonymised and trimmed to what the
tests read); `tests/corpus.lock` names its version and sha256. On first use it is downloaded (from the public release,
else with `GH_TOKEN`/`GITHUB_TOKEN` or an authenticated `gh`), checked against the sha256 and unpacked into
`tests/regression/cache/` (git-ignored). `P2M_CORPUS=DIR` uses an unpacked corpus folder instead. Without it the tests
that need it skip and say why; with `P2M_CORPUS_REQUIRED=1` (CI) they fail instead.

The selection's part is `selection/<trial>/`, the recorded inputs of each selection. What the replays must decide is
summed up in git, `tests/expected/<trial>.json`: the lane and moderate-hard leaves by name, the stage counts, the
pre-screen and skip counts, and a sha256 of each long list (eligible pool, lookup order, candidates). The lists
themselves are in the corpus, `selection/expected-detail/<trial>.json`; when a digest no longer matches, the tests
diff the replay against them. The runtime's part is tests/runtime_corpus.py. See tests/regression/README.md.
"""

# The replay's decisions, digests and diffs are JSON this file only walks (no fixed shape), so the checks on values
# of unknown type are off here. Every other strict rule holds.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

import contextlib
import difflib
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeClient

from prove2me_agent.selection import checks
from prove2me_agent.selection.cache import Cache
from prove2me_agent.selection.pipeline import Result, Run, skip_counts
from prove2me_agent.selection.readers import RecordedReader
from prove2me_agent.selection.settings import Settings
from prove2me_agent.selection.shapes import Candidate
from prove2me_agent.selection.state import State
from prove2me_agent.selection.store import read_json

TESTS = Path(__file__).parent
LOCK = TESTS / "corpus.lock"
CACHE = TESTS / "regression" / "cache"
ENV = "P2M_CORPUS"  # an unpacked corpus folder to use instead of the download
REQUIRED = "P2M_CORPUS_REQUIRED"  # "1": a test that needs the corpus fails instead of skipping (CI)
SELECTION = "selection"  # the selection's folder in the corpus
EXPECTED = Path(os.environ.get("P2M_EXPECTED") or TESTS / "expected")
TRIALS = ("t31", "t32")
API = "https://api.github.com"
DETAIL = "expected-detail"  # the folder of the full decisions, in the corpus's selection/
LOCAL_DETAIL = TESTS.parent / "work" / "recordings" / DETAIL  # where update-expected writes them (git-ignored)
DIGESTED = ("eligible", "ranked", "items")  # the long lists: only their sha256 is in git
FIRST = 10  # a digest mismatch lists this many of each kind of difference
# Settings keys made required after trials 31 and 32 were recorded, with the value each recorded run used. Their
# settings held no `own_accounts`, and their decisions were reproduced with none, so the list is empty; both took one
# leaf per source. The replays add these keys to the recorded settings (`converted`); the package itself has no default
# for any of them.
ADDED_SINCE_RECORDED: dict[str, object] = {"own_accounts": [], "per_source": 1}
# Trials 31 and 32 were recorded with two separately sized lanes (`selection.lane`, `lanes.moderate_hard.leaves`); a
# trial has one size now. Each recording gets the number of leaves its run took: both ran out of rows with the
# easy/moderate lane short, so the replay looks up what the run did and its moderate-hard leaves fill the same places.
RECORDED_SIZE = {31: 12, 32: 10}


class Unavailable(Exception):
    """The corpus cannot be had here (offline, no access, no lock)."""


def lock() -> dict[str, Any]:
    return json.loads(LOCK.read_text())


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _token() -> str | None:
    return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or None


def _get(url: str, token: str, accept: str) -> bytes:
    req = urllib.request.Request(url, headers={"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"})
    # not sent on to the storage host the asset download redirects to
    req.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def _download(lk: dict[str, Any], dest: Path) -> None:
    """The release asset into `dest`: from the public release, else over the API with a token, else with `gh`."""
    token = _token()
    try:
        try:
            url = f"https://github.com/{lk['repo']}/releases/download/{lk['tag']}/{lk['asset']}"
            with urllib.request.urlopen(url, timeout=60) as r:
                dest.write_bytes(r.read())
            return
        except urllib.error.HTTPError:
            if not (token or shutil.which("gh")):
                raise
        if token:
            rel = json.loads(_get(f"{API}/repos/{lk['repo']}/releases/tags/{lk['tag']}", token, "application/json"))
            asset = next((a for a in rel.get("assets", []) if a["name"] == lk["asset"]), None)
            if asset is None:
                raise Unavailable(f"release {lk['tag']} of {lk['repo']} has no asset {lk['asset']}")
            dest.write_bytes(_get(asset["url"], token, "application/octet-stream"))
            return
        if shutil.which("gh"):
            cmd = ["gh", "release", "download", lk["tag"], "-R", lk["repo"], "-p", lk["asset"], "-D", str(dest.parent)]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if p.returncode != 0:
                raise Unavailable(f"gh release download {lk['tag']} failed: {p.stderr.strip()[:300]}")
            (dest.parent / lk["asset"]).replace(dest)
            return
    except urllib.error.HTTPError as e:
        raise Unavailable(f"GitHub answered {e.code} for release {lk['tag']} of {lk['repo']}") from e
    except (urllib.error.URLError, OSError, subprocess.TimeoutExpired) as e:
        raise Unavailable(f"could not reach GitHub for release {lk['tag']}: {e}") from e
    raise Unavailable("no GitHub access")


def fetch() -> Path:
    """The unpacked corpus of the locked version, downloaded and checked on first use."""
    if not LOCK.exists():
        raise Unavailable(f"no {LOCK.name}")
    lk = lock()
    folder = CACHE / lk["version"]
    if _current(folder, lk):
        return folder
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(CACHE / ".lock", "w") as held:  # parallel test processes: one downloads, the others wait for it
        fcntl.flock(held, fcntl.LOCK_EX)
        if not _current(folder, lk):
            _unpack(lk, folder)
    return folder


def _current(folder: Path, lk: dict[str, Any]) -> bool:
    mark = folder / ".sha256"
    return mark.exists() and mark.read_text().strip() == lk["sha256"]


def _unpack(lk: dict[str, Any], folder: Path) -> None:
    """The locked corpus, downloaded, checked and unpacked as `folder`."""
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        tar = Path(tmp) / "download" / lk["asset"]
        tar.parent.mkdir()
        _download(lk, tar)
        got = sha256(tar)
        if got != lk["sha256"]:
            raise Unavailable(f"{lk['asset']} has sha256 {got}, {LOCK.name} says {lk['sha256']}")
        out = Path(tmp) / "out"
        with tarfile.open(tar, "r:gz") as tf:
            if hasattr(tarfile, "data_filter"):
                tf.extractall(out, filter="data")
            else:  # Python before 3.11.4: no extraction filters; refuse anything but plain files and folders
                if any(not (m.isfile() or m.isdir()) or m.name.startswith(("/", "..")) or "/../" in m.name for m in tf):
                    raise Unavailable(f"{lk['asset']} holds a link or a path outside its folder")
                tf.extractall(out)
        (out / ".sha256").write_text(lk["sha256"] + "\n")
        if folder.exists():
            shutil.rmtree(folder)
        out.replace(folder)


_root: Path | Unavailable | None = None


def root() -> Path:
    """The corpus folder (`selection/`, `runtime/`); raises Unavailable (remembered for the session)."""
    global _root
    if _root is None:
        env = os.environ.get(ENV)
        try:
            _root = Path(env) if env else fetch()
        except Unavailable as e:
            _root = e
    if isinstance(_root, Unavailable):
        raise _root
    return _root


def trial(name: str) -> Path:
    """The folder of trial `name`'s recording, or skip the calling test with the reason (fail in CI)."""
    try:
        folder = root() / SELECTION / name
        if not (folder / "settings.json").exists():
            raise Unavailable(f"no recording {name} in {folder.parent}")
    except Unavailable as e:
        msg = f"test corpus not available: {e} (see tests/regression/README.md)"
        if os.environ.get(REQUIRED) == "1":
            pytest.fail(msg)
        pytest.skip(msg)
    return folder


def expected(name: str) -> dict[str, Any]:
    """The summary of what the replay of trial `name` must decide (in git)."""
    return read_json(EXPECTED / f"{name}.json")


def converted(recorded: dict[str, Any]) -> dict[str, Any]:
    """A recording's settings in the current schema: the keys made required since it was recorded are added with
    the values the recorded run used (`ADDED_SINCE_RECORDED`), and the two lane sizes become the trial's one size. A
    key the recording does hold is otherwise kept as it is."""
    d = json.loads(json.dumps(recorded))
    for key, value in ADDED_SINCE_RECORDED.items():
        if key not in d["selection"]:
            d["selection"][key] = json.loads(json.dumps(value))
    if "lane" in d["selection"]:
        del d["selection"]["lane"], d["lanes"]["moderate_hard"]["leaves"]
        d["selection"]["leaves"] = RECORDED_SIZE[d["trial"]]
    return d


def recorded_settings(folder: Path) -> Settings:
    """A trial's recorded settings, converted to the current schema and checked."""
    return Settings.from_dict(converted(read_json(folder / "settings.json")))


def settings_file(folder: Path, dest: Path) -> Path:
    """The converted settings of a trial written to `dest/settings.json`, for the command-line tests."""
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / "settings.json"
    path.write_text(json.dumps(converted(read_json(folder / "settings.json")), indent=1) + "\n")
    return path


def load(folder: Path, start: str) -> tuple[Run, FakeClient, RecordedReader]:
    """A run on a trial's recorded inputs: (run, client, reader)."""
    settings = recorded_settings(folder)
    api = read_json(folder / "api.json.gz")
    cache = Cache(settings.rule, None, read_json(folder / "cache.json.gz"))
    client = FakeClient({"recheck": api["recheck"], "lookups": api["lookups"]}, api["definitions"])
    reader = RecordedReader(read_json(folder / "readings.json"))
    run = Run(settings, State.load(folder), client, reader, cache, now=start, budget=10**6, log=lambda _m: None)
    return run, client, reader


def replay(name: str, folder: Path, start: str) -> tuple[Result, Run, FakeClient, RecordedReader]:
    """The recorded selection run again: (result, run, client, reader)."""
    run, client, reader = load(folder, start)
    client.phase = "recheck"
    run.recheck()
    client.phase = "lookups"
    run.rank()
    stopped = run.lookups()
    # the recorded trial 31 run parent-checked its three best moderate-hard candidates from the lookups; trial 32's
    # none (its moderate-hard leaves came from the leaves in hand)
    if name == "t31":
        run.mh_parent(3)
    return run.result(stopped), run, client, reader


def item_summary(x: Candidate) -> dict[str, Any]:
    """What the detail keeps of a candidate: its reading's outcome and the flags, no row text."""
    rd = x["reading"]
    return {
        "checked": bool(rd and rd["checked_by"]),
        "class": rd["class"] if rd else None,
        "flags": x["flags"],
        "orphan": x["orphan"],
        "parent_checked": x["parent_checked"],
        "readable": checks.readable(x),
        "theorem_id": x["theorem_id"],
        "theorem_name": x["theorem_name"],
        "usable": checks.usable(x),
    }


def decisions(res: Result, run: Run) -> dict[str, Any]:
    """A replay's decisions in full: the content of the corpus's expected-detail/<trial>.json (without `start`)."""
    rows = run.state.eligible(run.settings.per_ns, run.settings.per_ns_proven, run.settings.in_hand)
    return {
        "eligible": [r["theorem_id"] for r in rows],
        "items": [item_summary(x) for x in res["items"]],
        "lane": [x["theorem_name"] for x in res["assign"]["default"]],
        "looked_up": len(run.looked),
        "moderate_hard": [x["theorem_name"] for x in res["moderate_hard"]],
        "prescreened": res["ranking"]["prescreened"],
        "ranked": res["ranked"],
        "skips": skip_counts(res["lookups"]),
    }


# ----------------------------------------------------------------------------- the summary in git


def canonical(key: str, value: Any) -> bytes:
    """The serialisation a digest is taken of: compact JSON, keys sorted, UTF-8; the candidates sorted by id (their
    order is the lookup order, which `ranked` already pins down)."""
    if key == "items":
        value = sorted(value, key=lambda x: x["theorem_id"])
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(key: str, value: Any) -> str:
    return hashlib.sha256(canonical(key, value)).hexdigest()


def counts(dec: dict[str, Any]) -> dict[str, Any]:
    """The stage counts of a replay's decisions."""
    its = dec["items"]
    read = [x for x in its if x["class"]]
    return {
        "eligible": len(dec["eligible"]),
        "ranked": len(dec["ranked"]),
        "looked_up": dec["looked_up"],
        "candidates": len(its),
        "read": len(read),
        "classes": dict(sorted(Counter(x["class"] for x in read).items())),
        "checked": sum(x["checked"] for x in its),
        "parent_checked": sum(x["parent_checked"] for x in its),
        "orphan": sum(x["orphan"] for x in its),
        "usable": sum(x["usable"] for x in its),
    }


def summary(dec: dict[str, Any]) -> dict[str, Any]:
    """What tests/expected/<trial>.json holds of a replay's decisions (besides `start` and recorded notes)."""
    return {
        "lane": dec["lane"],
        "moderate_hard": dec["moderate_hard"],
        "counts": counts(dec),
        "prescreened": dict(sorted(dec["prescreened"].items())),
        "skips": dict(sorted(dec["skips"].items())),
        "digests": {k: digest(k, dec[k]) for k in DIGESTED},
    }


def dump(o: Any, width: int = 100) -> str:
    """JSON, one entry per line, except that a list or dict of plain values that fits on its line stays on it."""

    def fmt(o: Any, level: int, used: int) -> str:
        one = json.dumps(o, ensure_ascii=False)
        if not isinstance(o, dict | list) or not o:
            return one
        vals = o.values() if isinstance(o, dict) else o
        if not any(isinstance(v, dict | list) for v in vals) and level + used + len(one) <= width:
            return one
        pad = " " * (level + 1)
        if isinstance(o, dict):
            parts = []
            for k, v in o.items():
                key = json.dumps(k, ensure_ascii=False) + ": "
                parts.append(pad + key + fmt(v, level + 1, len(key)))
            return "{\n" + ",\n".join(parts) + "\n" + " " * level + "}"
        return "[\n" + ",\n".join(pad + fmt(v, level + 1, 0) for v in o) + "\n" + " " * level + "]"

    return fmt(o, 0, 0) + "\n"


# ----------------------------------------------------------------------------- a digest mismatch, in detail


def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(TESTS.parent))
    except ValueError:
        return str(p)


def detail(name: str, key: str, want: str) -> tuple[dict[str, Any] | None, str]:
    """The full decisions of trial `name` whose `key` has the digest `want`, and where they are from: the corpus's
    expected-detail/, else update-expected's local copy. A detail with another digest is used if nothing better is
    there (and said so); (None, why) if there is none."""
    places = []
    with contextlib.suppress(Unavailable):
        places.append(root() / SELECTION / DETAIL / f"{name}.json")
    places.append(LOCAL_DETAIL / f"{name}.json")
    other = None
    for f in places:
        if f.exists():
            d = read_json(f)
            if key in d and digest(key, d[key]) == want:
                return d, _rel(f)
            other = other or (d, f)
    if other:
        d, f = other
        return d, f"{_rel(f)}, whose {key} is not the one the summary names either"
    return None, f"no {DETAIL}/{name}.json in the corpus or in {_rel(LOCAL_DETAIL)}"


def _first(lines: list[str], what: str, entries: list[str], n: int) -> None:
    if entries:
        lines.append(f"{what} ({len(entries)}{f', the first {n}' if len(entries) > n else ''}):")
        lines += ["  " + e for e in entries[:n]]


def diff_ids(got: list[str], want: list[str], names: dict[str, str] | None = None, n: int = FIRST) -> list[str]:
    """How id list `got` differs from `want`: the ids that entered or left, and those that moved among the rest
    (positions count from 1)."""
    names = names or {}
    gs, ws = set(got), set(want)
    pg = {t: i for i, t in enumerate(got, 1)}
    pw = {t: i for i, t in enumerate(want, 1)}

    def nm(t: str) -> str:
        return f"{t} {names[t]}" if t in names else t

    entered = [t for t in got if t not in ws]
    left = [t for t in want if t not in gs]
    cg = [t for t in got if t in ws]
    cw = [t for t in want if t in gs]
    # the ids outside the longest runs both orders share: those that moved, not the ones they pushed along
    kept = {
        t
        for b in difflib.SequenceMatcher(None, cw, cg, autojunk=False).get_matching_blocks()
        for t in cg[b.b : b.b + b.size]
    }
    moved = [t for t in cg if t not in kept]
    lines = [f"{len(want)} ids expected, {len(got)} now: {len(entered)} entered, {len(left)} left, {len(moved)} moved"]
    _first(lines, "entered", [f"{nm(t)} at {pg[t]}" for t in entered], n)
    _first(lines, "left", [f"{nm(t)} was at {pw[t]}" for t in left], n)
    _first(lines, "moved", [f"{nm(t)} {pw[t]} -> {pg[t]}" for t in moved], n)
    return lines


def diff_items(got: list[dict[str, Any]], want: list[dict[str, Any]], n: int = FIRST) -> list[str]:
    """How candidate list `got` differs from `want`, by id: who entered or left, whose fields changed (and how often
    each field did)."""
    g = {x["theorem_id"]: x for x in got}
    w = {x["theorem_id"]: x for x in want}
    entered = [t for t in g if t not in w]
    left = [t for t in w if t not in g]
    changed = {t: [k for k in sorted(g[t].keys() | w[t].keys()) if g[t].get(k) != w[t].get(k)] for t in g if t in w}
    changed = {t: ks for t, ks in changed.items() if ks}
    lines = [
        f"{len(w)} candidates expected, {len(g)} now: {len(entered)} entered, {len(left)} left, {len(changed)} changed"
    ]
    if changed:
        per = Counter(k for ks in changed.values() for k in ks)
        lines.append("fields changed: " + ", ".join(f"{k} {c}" for k, c in per.most_common()))

    def brief(x: dict[str, Any]) -> str:
        return f"{x['theorem_id']} {x['theorem_name']} (class {x['class']}, usable {x['usable']})"

    _first(lines, "entered", [brief(g[t]) for t in entered], n)
    _first(lines, "left", [brief(w[t]) for t in left], n)
    _first(
        lines,
        "changed",
        [
            f"{t} {g[t]['theorem_name']}: " + "; ".join(f"{k} {w[t].get(k)!r} -> {g[t].get(k)!r}" for k in ks)
            for t, ks in changed.items()
        ],
        n,
    )
    return lines


def diff_summary(got: dict[str, Any], want: dict[str, Any], at: str = "") -> list[str]:
    """How summary `got` differs from `want`, one line per changed value (`counts.classes.easy: 4 -> 5`); a list of
    names as the names that entered and left, or the new order."""
    lines = []
    for k in [*want, *(k for k in got if k not in want)]:
        g, w, key = got.get(k), want.get(k), f"{at}{k}"
        if g == w:
            continue
        if isinstance(g, dict) and isinstance(w, dict):
            lines += diff_summary(g, w, key + ".")
        elif isinstance(g, list) and isinstance(w, list):
            entered, left = [x for x in g if x not in w], [x for x in w if x not in g]
            lines.append(
                f"{key}: "
                + (
                    "; ".join(
                        [f"+ {', '.join(map(str, entered))}"] * bool(entered)
                        + [f"- {', '.join(map(str, left))}"] * bool(left)
                    )
                    or f"new order {g}"
                )
            )
        else:
            lines.append(f"{key}: {w!r} -> {g!r}")
    return lines


def mismatch(name: str, key: str, dec: dict[str, Any], exp: dict[str, Any]) -> str | None:
    """None if the replay's `key` has the digest the summary names; else what differs, from the detail if found."""
    want, got = exp["digests"][key], digest(key, dec[key])
    if got == want:
        return None
    lines = [f"{name} {key}: the replay's sha256 is {got[:12]}..., tests/expected/{name}.json says {want[:12]}..."]
    d, where = detail(name, key, want)
    if d is None:
        return "\n".join([*lines, f"no list to compare with: {where}"])
    lines.append(f"compared with {where}:")
    if key == "items":
        body = diff_items(dec[key], d[key])
    else:
        names = {x["theorem_id"]: x["theorem_name"] for x in d.get("items", []) + dec["items"]}
        body = diff_ids(dec[key], d[key], names)
    return "\n".join(lines + ["  " + ln for ln in body])
