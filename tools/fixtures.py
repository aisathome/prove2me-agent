# SPDX-License-Identifier: Apache-2.0
"""The replay recordings, kept out of git (tests/fixtures/README.md).

    uv run python tools/fixtures.py update-expected      # re-run the replays, rewrite the summaries in tests/expected/
    uv run python tools/fixtures.py publish vN           # build, scrub, check, release, write tests/fixtures.lock
    uv run python tools/fixtures.py check [DIR]          # the pseudonym check alone (default: the locked bundle)

`publish` and `check` read the full local recordings (`--from`, default work/recordings/: one folder per trial as
the research code exported it). They are the only steps that see the creators' real names, and nothing they write
into the repository holds one.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import pickle
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
sys.path.insert(0, str(TESTS))

import recordings as R  # noqa: E402

from prove2me_agent.selection import lean, pii, screens  # noqa: E402
from prove2me_agent.selection.checks import ns_key  # noqa: E402
from prove2me_agent.selection.settings import Settings  # noqa: E402
from prove2me_agent.selection.state import State  # noqa: E402

SOURCE = ROOT / "work" / "recordings"
REPO = "aisathome/prove2me-agent"
FILES = (
    "settings.json",
    "pool.json.gz",
    "history.json.gz",
    "yields.json",
    "definitions.json.gz",
    "cache.json.gz",
    "api.json.gz",
    "readings.json",
)
# the tests that read the recordings
REPLAY_TESTS = ["tests/test_replay.py", "tests/test_headless.py", "tests/test_units.py"]


# ----------------------------------------------------------------------------- files


def read(path: Path) -> Any:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    return json.loads(path.read_text())


def write(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"  # key order is data (settings)
    if path.suffix == ".gz":
        # mtime 0: the same content gives the same bytes
        with open(path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0) as f:
            f.write(text.encode())
    else:
        path.write_text(text)


def read_bundle(folder: Path) -> dict[str, dict[str, Any]]:
    return {t: {f: read(folder / t / f) for f in FILES if (folder / t / f).exists()} for t in R.TRIALS}


def write_bundle(folder: Path, bundle: dict[str, dict[str, Any]]) -> None:
    for t, files in bundle.items():
        for f, obj in files.items():
            write(folder / t / f, obj)


def size(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


# ----------------------------------------------------------------------------- trim: what no replay can reach


def trim(files: dict[str, Any]) -> dict[str, Any]:
    """Drop what the replays cannot reach whatever they do: pool rows that are not eligible (looked up or taken by an
    earlier selection, or past their namespace's cap) unless a leaf in hand; earlier lookups, readings and taken ids
    outside the remaining rows' namespaces; the lookup cache's siblings queries of other namespaces."""
    settings = Settings.from_dict(files["settings.json"])
    s = files["settings.json"]["selection"]
    keep = set(s.get("in_hand", {})) | set(s.get("mh_in_hand", {})) | set(s.get("platform_broken", {}))
    hist = files["history.json.gz"]
    state = State(files["pool.json.gz"], hist["looked"], set(hist["taken"]), hist["readings"], {}, {})
    eligible = {r["theorem_id"] for r in state.eligible(settings.per_ns, settings.per_ns_proven, settings.in_hand)}
    pool = [r for r in files["pool.json.gz"] if r["theorem_id"] in eligible | keep]
    ids = {r["theorem_id"] for r in pool}
    keys = {ns_key(r["theorem_name"]) for r in pool}
    nss = {lean.namespace(r["theorem_name"]) for r in pool}
    out = dict(files)
    out["pool.json.gz"] = pool
    out["history.json.gz"] = {
        **hist,
        "looked": {k: v for k, v in hist["looked"].items() if k in ids or (v and ns_key(v) in keys)},
        "taken": [t for t in hist["taken"] if t in ids],
        "readings": {n: x for n, x in hist["readings"].items() if ns_key(n) in keys},
    }
    cache = files["cache.json.gz"]
    out["cache.json.gz"] = {**cache, "ns": {k: v for k, v in cache["ns"].items() if k in nss}}
    return out


def skeleton(text: str) -> str:
    """A definition's text reduced to what the package reads from it: its imports, a `module` line, the first
    opaque/axiom declaration and whether `sorry` occurs (all outside comments). The reader prompts that quote the
    body are answered from recorded readings in the replays, so the body itself is never looked at."""
    if pii.has_pii(text):  # the personal-data flag reads the whole text: keep it as it is (the check sees it)
        return text
    s = lean.strip_comments(text)
    lines = ["-- body left out: imports and markers only"]
    lines += [m.group(0).strip() for m in lean.IMPORT_RE.finditer(s)]
    if lean.MODULE_RE.search(s):
        lines.append("module")
    m = lean.OPAQUE_RE.search(s)
    if m:
        lines.append(f"{m.group(1)} {m.group(2)}")
    if "sorry" in s:
        lines.append("sorry")
    return "\n".join(lines) + "\n"


def markers(text: str | None, *rxs: re.Pattern) -> str | None:
    """A text reduced to what the package reads from it in the replays: the matches of the pre-rank's regexes `rxs`
    (the reader prompts that quote it are answered from recorded readings). A text the personal-data filter flags is
    kept whole (the pseudonym check sees it)."""
    if not text or pii.has_pii(text):
        return text
    return " ".join(m.group(0) for rx in rxs for m in rx.finditer(text))


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
DEF_DROP = ("definition_id", "definition_title", "source", "created_at")  # copied along, never looked at
# pool row texts the replays read only through the pre-rank's regexes (and quote to readers)
TEXT_MARKERS = {
    "natural_language_statement": (screens._PORT, screens._TEXTBOOK),
    "theorem_title": (screens._TEXTBOOK,),
    "source": (screens._PORT,),
}


def preamble(text: str | None) -> str | None:
    """The preamble of a row the replays never look up, reduced to what the ranking reads: its import, namespace
    and module lines (outside comments)."""
    if not text:
        return text
    keep = (lean.IMPORT_RE, re.compile(r"^namespace "), lean.MODULE_RE)
    return "\n".join(ln for ln in lean.strip_comments(text).splitlines() if any(rx.match(ln) for rx in keep)) + "\n"


def reduce(files: dict[str, Any]) -> dict[str, Any]:
    """Text the replays only quote to a reader (answered from recorded readings) or carry along, reduced to what they
    decide on: definition bodies (`skeleton`) and their titles and sources, the informal statements, titles and
    sources of pool rows (`markers`), the preambles of rows never looked up (`preamble`), the readers' notes; and
    every id that is not a pool row's or a leaf in hand's (only ever compared with other ids) renumbered."""

    def defs(o):
        if isinstance(o, dict):
            if "definition" in o and isinstance(o["definition"], str):
                return {k: (skeleton(v) if k == "definition" else v) for k, v in o.items() if k not in DEF_DROP}
            return {k: defs(v) for k, v in o.items()}
        if isinstance(o, list):
            return [defs(v) for v in o]
        return o

    texts = ("definitions.json.gz", "api.json.gz", "cache.json.gz")
    out = {f: (defs(o) if f in texts else o) for f, o in files.items()}
    pool = []
    for r in files["pool.json.gz"]:
        r = dict(r)
        for k, rxs in TEXT_MARKERS.items():
            if isinstance(r.get(k), str):
                r[k] = markers(r[k], *rxs)
        if "formal_statement" not in r and "preamble" in r:
            r["preamble"] = preamble(r["preamble"])
        pool.append(r)
    out["pool.json.gz"] = pool
    # the readers' notes are carried along into the result, never decided on
    out["readings.json"] = {
        n: {
            **{k: v for k, v in x.items() if k != "note"},
            **(
                {"first_reading": {k: v for k, v in x["first_reading"].items() if k != "note"}}
                if "first_reading" in x
                else {}
            ),
        }
        for n, x in files["readings.json"].items()
    }
    s = files["settings.json"]
    keep = {r["theorem_id"] for r in pool} | set(UUID.findall(json.dumps(s)))
    found: set[str] = set()

    def ids(o):
        if isinstance(o, dict):
            for k, v in o.items():
                found.update(UUID.findall(k))
                ids(v)
        elif isinstance(o, list):
            for v in o:
                ids(v)
        elif isinstance(o, str):
            found.update(UUID.findall(o))

    for f, o in out.items():
        if f != "settings.json":
            ids(o)
    short = {u: f"id-{k:x}" for k, u in enumerate(sorted(found - keep), 1)}

    def sub(x: str) -> str:
        return UUID.sub(lambda m: short.get(m.group(0), m.group(0)), x) if "-" in x else x

    def renumber(o):
        if isinstance(o, dict):
            return {sub(k): renumber(v) for k, v in o.items()}
        if isinstance(o, list):
            return [renumber(v) for v in o]
        return sub(o) if isinstance(o, str) else o

    return {f: (o if f == "settings.json" else renumber(o)) for f, o in out.items()}


# ----------------------------------------------------------------------------- trace and prune: what they do read


def run_tests(bundle: Path, expected: Path, extra: list[str], env: dict[str, str] | None = None) -> None:
    """The replay tests on `bundle` against `expected`; they must pass, none skipped."""
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rs", *extra, *REPLAY_TESTS]
    e = {**os.environ, "P2M_RECORDINGS": str(bundle), "P2M_EXPECTED": str(expected), "P2M_RECORDINGS_REQUIRED": "1"}
    e.update(env or {})
    p = subprocess.run(cmd, cwd=ROOT, env=e, capture_output=True, text=True)
    if p.returncode != 0 or " skipped" in p.stdout:
        sys.stderr.write(p.stdout[-4000:] + p.stderr[-2000:])
        raise SystemExit(f"the replay tests do not pass on {bundle}")


def trace(bundle: Path, expected: Path) -> dict[str, set]:
    """Run the replay tests on `bundle` with tools/fixtures_trace.py: the paths they read."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "trace.pickle"
        env = {
            "P2M_TRACE_OUT": str(out),
            "PYTHONPATH": os.pathsep.join([str(ROOT / "tools"), os.environ.get("PYTHONPATH", "")]),
        }
        run_tests(bundle, expected, ["-p", "fixtures_trace"], env)
        with open(out, "rb") as f:
            return pickle.load(f)


def prune(o: Any, p: tuple, t: dict[str, set]) -> Any:
    """Keep what was read. A dict or list whose size or keys were taken keeps all its keys or items (an unread value
    becomes null); else only what was read."""
    read, whole = t["read"], t["whole"]
    if isinstance(o, dict):
        ks = list(o) if p in whole else [k for k in o if (*p, k) in read]
        return {k: prune(o[k], (*p, k), t) if (*p, k) in read else None for k in ks}
    if isinstance(o, list):
        n = len(o) if p in whole else max((i + 1 for i in range(len(o)) if (*p, i) in read), default=0)
        return [prune(o[i], (*p, i), t) if (*p, i) in read else None for i in range(n)]
    return o


def prune_bundle(bundle: dict[str, dict[str, Any]], t: dict[str, set]) -> dict[str, dict[str, Any]]:
    # settings are read through Settings.load (not traced): kept whole
    return {
        tr: {f: (o if f == "settings.json" else prune(o, (f"{tr}/{f}",), t)) for f, o in files.items()}
        for tr, files in bundle.items()
    }


# ----------------------------------------------------------------------------- pseudonyms

NAME_KEYS = ("created_by_username", "username", "reviewer_username", "creator")
ID_KEYS = ("reviewer_id", "created_by", "deprecated_by", "user_id", "creator_id")
CODE = re.compile(r"^creator-\d{3}$")
MIN_WORD = 4  # shorter names are matched only as whole values: as words they would match ordinary Lean identifiers


def originals(src: Path) -> tuple[set[str], dict[str, str | None]]:
    """The creator names and account ids in the full recordings: ({name}, {id: the name it goes with, or None})."""
    names: set[str] = set()
    ids: dict[str, str | None] = {}

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in NAME_KEYS and isinstance(v, str):
                    names.add(v)
                if k in ID_KEYS and isinstance(v, str):
                    ids.setdefault(v, None)
                walk(v)
            if isinstance(o.get("reviewer_id"), str) and isinstance(o.get("reviewer_username"), str):
                ids[o["reviewer_id"]] = o["reviewer_username"]
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for t in R.TRIALS:
        for f in FILES:
            if (src / t / f).exists():
                o = read(src / t / f)
                walk(o)
                if f == "yields.json":
                    names.update(o["counts"])
    names.discard("?")
    names.discard("")
    return names, ids


def codes(src: Path, names: set[str]) -> dict[str, str]:
    """name -> creator-NNN, kept in `src`/pseudonyms.json (local, never published) so a code stays the same from one
    version to the next. New names get unused codes in random order, so a code says nothing about the name."""
    path = src / "pseudonyms.json"
    have: dict[str, str] = json.loads(path.read_text()) if path.exists() else {}
    free = [f"creator-{k:03d}" for k in range(1, 1000) if f"creator-{k:03d}" not in set(have.values())]
    secrets.SystemRandom().shuffle(free)
    for n in sorted(names - set(have)):
        have[n] = free.pop()
    path.write_text(json.dumps(have, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    os.chmod(path, 0o600)
    return have


def _words(names) -> re.Pattern | None:
    long = sorted((n for n in names if len(n) >= MIN_WORD), key=len, reverse=True)
    if not long:
        return None
    alt = "|".join(re.escape(n) for n in long)
    # a whole word, case-insensitive: not inside a longer run of letters or digits (a camelCase hump starts a word)
    return re.compile(rf"(?<![A-Za-z0-9])(?i:{alt})(?![a-z0-9])")


def scrub(o: Any, code: dict[str, str], ids: dict[str, str | None]) -> Any:
    """Every creator name and account id to its code: whole values in the name and id fields and as keys to
    creator-NNN, and as a whole word in any text to cNNN padded with `x` to the word's length (so no length or offset
    the screens and the pre-rank measure moves)."""
    lower = {n.lower(): c for n, c in code.items()}
    words = _words(code)

    def id_code(v: str) -> str:
        n = ids.get(v)
        return code[n] if n in code else "creator-id-" + hashlib.sha256(v.encode()).hexdigest()[:8]

    def text(s: str) -> str:
        if s in code:
            return code[s]
        if words is None:
            return s

        def sub(m):
            w = m.group(0)
            return ("c" + lower[w.lower()].rsplit("-", 1)[1] + "x" * len(w))[: len(w)]  # creator-017 -> c017xx...

        return words.sub(sub, s)

    def walk(o, key=None):
        if isinstance(o, dict):
            return {text(k): (walk(v, k)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v, key) for v in o]
        if isinstance(o, str):
            if key in NAME_KEYS:
                return code.get(o, o)
            if key in ID_KEYS and o in ids:
                return id_code(o)
            return text(o)
        return o

    return walk(o)


def check_objects(objs: dict[str, Any], names: set[str], ids: dict[str, str | None]) -> list[str]:
    """Where an original name, account id or an e-mail address is still found (as `file: what`; no name printed)."""
    words = _words(names)
    exact = set(names)
    idset = set(ids)
    hits: list[str] = []

    def walk(o, where, key=None):
        if isinstance(o, dict):
            for k, v in o.items():
                look(k, where, "a key")
                walk(v, where, k)
        elif isinstance(o, list):
            for v in o:
                walk(v, where, key)
        elif isinstance(o, str):
            look(o, where, key)
            if key in NAME_KEYS and not (CODE.match(o) or o == "?"):
                hits.append(f"{where}: field {key} holds no pseudonym")

    def look(s: str, where, key):
        if s in exact:
            hits.append(f"{where}: a whole value ({key}) is a creator name")
        elif words is not None and words.search(s):
            hits.append(f"{where}: a creator name inside {key}")
        if any(i in s for i in idset):
            hits.append(f"{where}: an account id inside {key}")
        if pii.EMAIL.search(s):
            hits.append(f"{where}: an e-mail address inside {key}")

    for where, o in objs.items():
        walk(o, where)
    return hits


def check(folders: list[Path], src: Path) -> list[str]:
    names, ids = originals(src)
    objs = {}
    for folder in folders:
        for p in sorted(folder.rglob("*.json*")):
            objs[str(p.relative_to(folder.parent))] = read(p)
    return check_objects(objs, names, ids)


# ----------------------------------------------------------------------------- expected decisions


def decisions(bundle: Path, starts: dict[str, str]) -> dict[str, dict]:
    out = {}
    for t in R.TRIALS:
        res, run, _, _ = R.replay(t, bundle / t, starts[t])
        out[t] = R.decisions(res, run)
    return out


def write_expected(dec: dict[str, dict], folder: Path, detail: Path | None = None) -> None:
    """`folder`/<trial>.json: the summary of the decisions, with `start` and any recorded notes (such as trial 32's
    `recorded_skips`) from tests/expected; and with `detail`, the full decisions as `detail`/<trial>.json."""
    folder.mkdir(parents=True, exist_ok=True)
    for t, d in dec.items():
        old = json.loads((R.EXPECTED / f"{t}.json").read_text())
        summary = R.summary(d)
        digests = summary.pop("digests")
        notes = {k: v for k, v in old.items() if k not in summary and k not in d and k not in ("start", "digests")}
        new = {"start": old["start"], **summary, **notes, "digests": digests}
        (folder / f"{t}.json").write_text(R.dump(new))
        if detail is not None:
            detail.mkdir(parents=True, exist_ok=True)
            full = {"start": old["start"], **d}
            (detail / f"{t}.json").write_text(json.dumps(full, ensure_ascii=False, indent=1) + "\n")


def starts() -> dict[str, str]:
    return {t: R.expected(t)["start"] for t in R.TRIALS}


def update_expected(args) -> None:
    try:
        bundle = R.root()
    except R.Unavailable as e:
        raise SystemExit(f"no recordings: {e}") from e
    dec = decisions(bundle, starts())
    for t in R.TRIALS:  # what changed in the long lists, against the detail of the summary in place
        old = R.expected(t)
        for k in R.DIGESTED if "digests" in old else ():
            msg = R.mismatch(t, k, dec[t], old)
            if msg:
                print(msg)
    to = Path(args.detail)
    write_expected(dec, R.EXPECTED, to)
    print(f"rewrote the summaries in {R.EXPECTED}/ from the replays on {bundle}; the full decisions are in {to}/")


# ----------------------------------------------------------------------------- publish


def build(src: Path, out: Path, expected: Path) -> dict:
    """The bundle from the full recordings in `src`, into `out`: trimmed, pruned to what the replay tests read,
    scrubbed and checked, with the full expected decisions in `out`/expected-detail/; and their summaries into
    `expected`. Returns the steps' sizes."""
    for t in R.TRIALS:
        missing = [f for f in FILES if not (src / t / f).exists()]
        if missing:
            raise SystemExit(f"{src / t}: missing {', '.join(missing)}")
    sizes = {"recordings": sum(size(src / t) for t in R.TRIALS)}
    names, ids = originals(src)
    code = codes(src, names)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        print("replaying the full recordings ...")
        full = decisions(src, starts())
        full_files = read_bundle(src)
        trimmed = {t: reduce(trim(full_files[t])) for t in R.TRIALS}
        write_bundle(tmp / "trimmed", trimmed)
        if decisions(tmp / "trimmed", starts()) != full:
            raise SystemExit("the trimmed and reduced recordings do not replay to the same decisions")
        sizes["trimmed"] = size(tmp / "trimmed")
        print("tracing what the replay tests read ...")
        write_expected(full, tmp / "expected")  # real names: only in this temporary folder
        pruned = prune_bundle(trimmed, trace(tmp / "trimmed", tmp / "expected"))
    write_bundle(out, {t: {f: scrub(o, code, ids) for f, o in files.items()} for t, files in pruned.items()})
    sizes["pruned and scrubbed"] = size(out)
    dec = {t: scrub(d, code, ids) for t, d in full.items()}
    write_expected(dec, expected, out / R.DETAIL)  # the summaries for git, the full decisions into the bundle
    sizes["expected detail"] = size(out / R.DETAIL)
    hits = check([out / t for t in R.TRIALS] + [out / R.DETAIL, expected], src)
    if hits:
        raise SystemExit("pseudonym check failed:\n  " + "\n  ".join(sorted(set(hits))))
    print("pseudonym check: no creator name, account id or e-mail address left")
    print("replaying the bundle ...")
    if decisions(out, starts()) != dec:
        raise SystemExit("the bundle does not replay to the recorded decisions")
    run_tests(out, expected, [])
    return sizes


def publish(args) -> None:
    version = args.version
    if not re.fullmatch(r"v\d+", version):
        raise SystemExit("the version is v1, v2, ...")
    tag, asset = f"fixtures-{version}", f"fixtures-{version}.tar.gz"
    work = ROOT / "work" / "fixtures" / version  # the build folder (git-ignored)
    if work.exists():
        shutil.rmtree(work)
    bundle = work / "bundle"
    sizes = build(Path(args.src), bundle, work / "expected")
    tar = work / asset
    with tarfile.open(tar, "w:gz", compresslevel=9) as tf:
        for p in sorted(bundle.rglob("*")):
            info = tf.gettarinfo(str(p), p.relative_to(bundle).as_posix())
            info.mtime, info.uid, info.gid, info.uname, info.gname = 0, 0, 0, "", ""
            info.mode = 0o755 if p.is_dir() else 0o644
            if p.is_file():
                with open(p, "rb") as f:
                    tf.addfile(info, f)
            else:
                tf.addfile(info)
    sizes["tarball"] = tar.stat().st_size
    digest = R.sha256(tar)
    for k, v in sizes.items():
        print(f"{k:>20}: {v / 1e6:6.2f} MB")
    if args.dry_run:
        print(f"dry run: {tar} (sha256 {digest}) not released; tests/expected and {R.LOCK.name} not written")
        return
    notes = (
        f"Replay recordings {version}: test recordings, pseudonymised (creators are creator-NNN codes) and trimmed to "
        "what the replay tests read. Used by tests/recordings.py through tests/fixtures.lock; see "
        "tests/fixtures/README.md."
    )
    cmd = [
        "gh",
        "release",
        "create",
        tag,
        str(tar),
        "-R",
        REPO,
        "--prerelease",
        "--title",
        f"Test recordings {version}",
    ]
    subprocess.run([*cmd, "--notes", notes], check=True)
    for p in sorted((work / "expected").glob("*.json")):
        (R.EXPECTED / p.name).write_text(p.read_text())
    lk = {"version": version, "repo": REPO, "tag": tag, "asset": asset, "sha256": digest, "size": sizes["tarball"]}
    R.LOCK.write_text(json.dumps(lk, indent=1) + "\n")
    print(f"released {tag}; wrote {R.LOCK.relative_to(ROOT)}")


def check_cmd(args) -> None:
    folder = Path(args.dir) if args.dir else R.root()
    folders = [folder / t for t in R.TRIALS] + [folder / R.DETAIL] * (folder / R.DETAIL).is_dir() + [R.EXPECTED]
    hits = check(folders, Path(args.src))
    if hits:
        print("\n".join(sorted(set(hits))))
        raise SystemExit(f"pseudonym check failed: {len(hits)} finding(s)")
    print(f"pseudonym check: {folder} and tests/expected hold no creator name, account id or e-mail address")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("update-expected", help="re-run the replays, rewrite the summaries in tests/expected/")
    p.add_argument(
        "--detail",
        default=str(R.LOCAL_DETAIL),
        help="where to write the full decisions (default work/recordings/expected-detail)",
    )
    p.set_defaults(fn=update_expected)
    p = sub.add_parser("publish", help="build from the local recordings, check, release, write the lock")
    p.add_argument("version", help="v1, v2, ...")
    p.add_argument(
        "--from", dest="src", default=str(SOURCE), help="the full local recordings (default work/recordings)"
    )
    p.add_argument("--dry-run", action="store_true", help="build and check, but release nothing")
    p.set_defaults(fn=publish)
    p = sub.add_parser("check", help="the pseudonym check on a bundle folder (default: the locked bundle)")
    p.add_argument("dir", nargs="?")
    p.add_argument(
        "--from", dest="src", default=str(SOURCE), help="the full local recordings (default work/recordings)"
    )
    p.set_defaults(fn=check_cmd)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
