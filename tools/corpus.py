# SPDX-License-Identifier: Apache-2.0
"""The test corpus: one versioned release asset, kept out of git (tests/regression/README.md).

    uv run python tools/corpus.py build vN             # build and check corpus-vN from the private recordings
    uv run python tools/corpus.py publish vN           # build, then release it and write tests/corpus.lock
    uv run python tools/corpus.py check [DIR]          # the pseudonym and denylist checks (default: the locked corpus)
    uv run python tools/corpus.py update-expected      # replay the corpus, rewrite the summaries in tests/expected/

`build`, `publish` and `check` read the private recordings (`--from`, default work/recordings/: the selection's
trials as the research code exported them, one folder each, and `runtime/`, research v22's rendered messages and,
from v4, the check's recorded rounds and the session and rounds traces of the research replay with this package's
runtime). They are the only steps that see the creators' real names, and nothing they write into the repository
holds one.
"""

# The corpus builder rewrites recorded JSON of no fixed shape (pseudonyms, pruning), so the checks on values of
# unknown type are off here. Every other strict rule holds.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false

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
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
sys.path.insert(0, str(TESTS))

import recordings as R  # noqa: E402
import runtime_after_corpus as RAC  # noqa: E402
import runtime_check_corpus as RCC  # noqa: E402
import runtime_corpus as RC  # noqa: E402
import runtime_replay as RT  # noqa: E402

from prove2me_agent.common import pii  # noqa: E402
from prove2me_agent.selection import lean, screens  # noqa: E402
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
# the tests that replay the selection (traced to prune its recordings), and all that read the corpus
SELECTION_TESTS = ["tests/regression/test_replay.py", "tests/regression/test_headless.py"]
REGRESSION_TESTS = ["tests/regression"]
# the runtime's private export, in `--from`/runtime/: the recorded tasks and the perturbed inputs, with research's texts
RUNTIME_SOURCE = ("recorded.json", "synthetic.json")
# the runtime's session and rounds traces (from corpus v4): the private export's file -> the corpus's
RUNTIME_TRACES = {"sessions.json": RT.SESSIONS, "rounds.json": RT.ROUNDS}
# and the check's: the recorded rounds with their Lean tape, ledger, index answers and research's verdicts
CHECK_SOURCE = "check.json"
# and the holes': what followed each recorded task, with its ledger, gateway, pre-check answer and assembly Lean tape
AFTER_SOURCE = "after.json"
# and from corpus v6, the same for the later trials' runs, from their evidence, ledger and the gateway's task list
RUNS_SOURCE = "after-runs.json"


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
    """The selection's recordings in `folder` (one subfolder per trial)."""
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
    settings = Settings.from_dict(R.converted(files["settings.json"]))
    keep = set(settings.in_hand) | set(settings.mh_in_hand) | settings.platform_broken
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


def markers(text: str | None, *rxs: re.Pattern[str]) -> str | None:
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
    "natural_language_statement": (screens.PORT, screens.TEXTBOOK),
    "theorem_title": (screens.TEXTBOOK,),
    "source": (screens.PORT,),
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

    def defs(o: Any) -> Any:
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

    def ids(o: Any) -> None:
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

    def renumber(o: Any) -> Any:
        if isinstance(o, dict):
            return {sub(k): renumber(v) for k, v in o.items()}
        if isinstance(o, list):
            return [renumber(v) for v in o]
        return sub(o) if isinstance(o, str) else o

    return {f: (o if f == "settings.json" else renumber(o)) for f, o in out.items()}


# ----------------------------------------------------------------------------- trace and prune: what they do read


def run_tests(
    corpus: Path, expected: Path, extra: list[str], tests: list[str], env: dict[str, str] | None = None
) -> None:
    """The regression tests `tests` on the corpus folder `corpus` against `expected`; they must pass, none skipped."""
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rs", *extra, *tests]
    e = {**os.environ, R.ENV: str(corpus), "P2M_EXPECTED": str(expected), R.REQUIRED: "1"}
    e.update(env or {})
    p = subprocess.run(cmd, cwd=ROOT, env=e, capture_output=True, text=True)
    if p.returncode != 0 or " skipped" in p.stdout:
        sys.stderr.write(p.stdout[-4000:] + p.stderr[-2000:])
        raise SystemExit(f"the regression tests do not pass on {corpus}")


def trace(corpus: Path, expected: Path) -> dict[str, set[Any]]:
    """Run the selection's replay tests on the corpus folder `corpus` with tools/corpus_trace.py: the paths they
    read."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "trace.pickle"
        env = {
            "P2M_TRACE_OUT": str(out),
            "PYTHONPATH": os.pathsep.join([str(ROOT / "tools"), os.environ.get("PYTHONPATH", "")]),
        }
        run_tests(corpus, expected, ["-p", "corpus_trace"], SELECTION_TESTS, env)
        with open(out, "rb") as f:
            return pickle.load(f)


def prune(o: Any, p: tuple[Any, ...], t: dict[str, set[Any]]) -> Any:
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


def prune_bundle(bundle: dict[str, dict[str, Any]], t: dict[str, set[Any]]) -> dict[str, dict[str, Any]]:
    # settings are read through Settings.load (not traced): kept whole
    return {
        tr: {f: (o if f == "settings.json" else prune(o, (f"{R.SELECTION}/{tr}/{f}",), t)) for f, o in files.items()}
        for tr, files in bundle.items()
    }


# ----------------------------------------------------------------------------- pseudonyms

NAME_KEYS = ("created_by_username", "username", "reviewer_username", "creator")
ID_KEYS = ("reviewer_id", "created_by", "deprecated_by", "user_id", "creator_id")
CODE = re.compile(r"^creator-\d{3}$")
MIN_WORD = 4  # shorter names are matched only as whole values: as words they would match ordinary Lean identifiers


def originals(src: Path) -> tuple[set[str], dict[str, str | None]]:
    """The creator names and account ids in the full recordings, and the people their texts name (`people`):
    ({name}, {id: the name it goes with, or None})."""
    names: set[str] = set()
    ids: dict[str, str | None] = {}

    def walk(o: Any) -> Any:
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
                names.update(people(strings(o)))
                if f == "yields.json":
                    names.update(o["counts"])
    for f in (*RUNTIME_SOURCE, *RUNTIME_TRACES, CHECK_SOURCE, AFTER_SOURCE, RUNS_SOURCE):
        if (src / "runtime" / f).exists():
            o = read(src / "runtime" / f)
            walk(o)  # an account id or name field in a runtime trace is scrubbed and checked like the trials'
            names.update(people(strings(o)))
            # a platform theorem's author (`fp.imports[].author`, `@name`), the platform's bots excepted
            names.update(a.removeprefix("@") for a in authors(o) if not BOT.fullmatch(a))
    names.discard("?")
    names.discard("")
    return names, ids


# where a text names a person: a proof's author or copyright line, a mention, a GitHub account
PEOPLE = (
    re.compile(r"\bby @([A-Za-z][\w-]+)"),
    re.compile(r"(?m)^[\s-]*Authors?:\s*([^\n.]+)"),
    re.compile(r"Copyright \(c\) \d{4} ([^\n.]+)\."),
    re.compile(r"github\.com/([\w-]+)/"),
)


# a platform bot's account, which stays as it is (in an `author` field)
BOT = re.compile(r"@?community-bot-\d+")
# what an `author` field may hold in the corpus: a creator's code or a platform bot
AUTHOR_OK = re.compile(r"@(?:c\d{3}x*|community-bot-\d+)")


def authors(o: Any) -> list[str]:
    """Every string value of an `author` field in a JSON value (a platform theorem's author, `@name`)."""
    if isinstance(o, dict):
        return [x for k, v in o.items() for x in ([v] if k == "author" and isinstance(v, str) else authors(v))]
    if isinstance(o, list):
        return [x for v in o for x in authors(v)]
    return []


# organisations those places name, which stay as they are
ORGANISATIONS = {"Anthropic", "PBC", "openai", "leanprover-community", "sigact-stoc", "LeanLevy Contributors"}


def people(texts: list[str]) -> set[str]:
    """The names a text gives for people (PEOPLE), one entry per name in a list of authors."""
    out: set[str] = set()
    for t in texts:
        for rx in PEOPLE:
            for m in rx.finditer(t):
                out.update(n.strip() for n in re.split(r",| and ", m.group(1)) if n.strip())
    return out - ORGANISATIONS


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


# Names matched only as whole values and as mentions (`@name`), not as words: an account whose name is also a word the
# corpus's own notes use. They are read from `--from`/mention-only.txt, one per line, so they are never in the
# repository.
MENTION_ONLY = "mention-only.txt"


def mention_only(src: Path) -> frozenset[str]:
    path = src / MENTION_ONLY
    if not path.exists():
        return frozenset()
    return frozenset(w.strip() for w in path.read_text(encoding="utf-8").splitlines() if w.strip())


def _words(names: Iterable[str], exempt: frozenset[str] = frozenset()) -> re.Pattern[str] | None:
    long = sorted((n for n in names if len(n) >= MIN_WORD and n not in exempt), key=len, reverse=True)
    if not long:
        return None
    alt = "|".join(re.escape(n) for n in long)
    # a whole word, case-insensitive: not inside a longer run of letters or digits (a camelCase hump starts a word)
    return re.compile(rf"(?<![A-Za-z0-9])(?i:{alt})(?![a-z0-9])")


def _mentions(names: Iterable[str], exempt: frozenset[str] = frozenset()) -> re.Pattern[str] | None:
    """A name not matched as a word (shorter than MIN_WORD, or in `exempt`: mention-only.txt) as a mention, `@name`:
    an author in an index answer's JSON text."""
    short = sorted((n for n in names if 0 < len(n) < MIN_WORD or n in exempt), key=len, reverse=True)
    if not short:
        return None
    return re.compile(r"(?<![\w@])@(?i:" + "|".join(re.escape(n) for n in short) + r")(?![\w-])")


def scrub(o: Any, code: dict[str, str], ids: dict[str, str | None], exempt: frozenset[str] = frozenset()) -> Any:
    """Every creator name and account id to its code: whole values in the name and id fields and as keys to
    creator-NNN, and as a whole word in any text to cNNN padded with `x` to the word's length (so no length or offset
    the screens and the pre-rank measure moves)."""
    lower = {n.lower(): c for n, c in code.items()}
    words = _words(code, exempt)
    mentions = _mentions(code, exempt)

    def id_code(v: str) -> str:
        n = ids.get(v)
        return code[n] if n in code else "creator-id-" + hashlib.sha256(v.encode()).hexdigest()[:8]

    def text(s: str) -> str:
        if s in code:
            return code[s]
        if mentions is not None:  # a short name's mention, `@ab` -> `@c017`: its code whole (no word to pad)
            s = mentions.sub(lambda m: "@c" + lower[m.group(0)[1:].lower()].rsplit("-", 1)[1], s)
        if words is None:
            return s

        def sub(m: re.Match[str]) -> str:
            w = m.group(0)
            return ("c" + lower[w.lower()].rsplit("-", 1)[1] + "x" * len(w))[: len(w)]  # creator-017 -> c017xx...

        return words.sub(sub, s)

    def walk(o: Any, key: str | None = None) -> Any:
        if isinstance(o, dict):
            return {text(k): (walk(v, k)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v, key) for v in o]
        if isinstance(o, str):
            if key in NAME_KEYS:
                return code.get(o, o)
            if key in ID_KEYS and o in ids:
                return id_code(o)
            t = text(o)
            if key == "author" and not AUTHOR_OK.fullmatch(t) and o.removeprefix("@") in code:
                return "@c" + code[o.removeprefix("@")].rsplit("-", 1)[1]  # a name too short to pad: its code whole
            return t
        return o

    return walk(o)


def check_objects(
    objs: dict[str, Any], names: set[str], ids: dict[str, str | None], exempt: frozenset[str] = frozenset()
) -> list[str]:
    """Where an original name, account id or an e-mail address is still found (as `file: what`; no name printed)."""
    words = _words(names, exempt)
    mentions = _mentions(names, exempt)
    exact = set(names)
    idset = set(ids)
    hits: list[str] = []

    def walk(o: Any, where: str, key: str | None = None) -> None:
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

    def look(s: str, where: str, key: str | None) -> None:
        if s in exact:
            hits.append(f"{where}: a whole value ({key}) is a creator name")
        elif words is not None and words.search(s):
            hits.append(f"{where}: a creator name inside {key}")
        elif mentions is not None and mentions.search(s):
            hits.append(f"{where}: a creator's mention (@name) inside {key}")
        if any(i in s for i in idset):
            hits.append(f"{where}: an account id inside {key}")
        if pii.EMAIL.search(s):
            hits.append(f"{where}: an e-mail address inside {key}")

    for where, o in objs.items():
        walk(o, where)
    return hits


def check_names(folders: list[Path], src: Path) -> list[str]:
    """The pseudonym check over every JSON file under `folders`."""
    names, ids = originals(src)
    objs = {}
    for folder in folders:
        for p in sorted(folder.rglob("*.json*")):
            objs[str(p.relative_to(folder.parent))] = read(p)
    return check_objects(objs, names, ids, mention_only(src))


# ----------------------------------------------------------------------------- the denylist

# What no file of the corpus may hold, whatever its source: e-mail addresses, private paths, cloud storage and
# account ids, and the research code's task ids (`t31-p2m-1a2b3c-s1`, `bench-...`, case ids derived from them).
# Private words (names, hosts, bucket names) are read from `--from`/denylist.txt, one per line, so they are never in
# the repository; a hit prints the word's line number in that file, not the word.
DENY = {
    "an e-mail address": pii.EMAIL,
    "a home directory path": re.compile(r"/home/|/Users/|/root/|[A-Za-z]:\\\\Users"),
    "a private path": re.compile(r"~/(?!NOTES\.md|knowledge\b)[\w.-]+|/tmp/"),
    "a cloud storage address": re.compile(r"\b(?:s3|gs)://|arn:aws:|amazonaws\.com|cloudflarestorage\.com"),
    "an account id": re.compile(r"(?<![\w.-])\d{12}(?![\w.-])"),
    "a research task id": re.compile(
        r"\b(?:t\d+|bench)-[\w-]*?p2m-[0-9a-f]{6}|\bp2m-(?!0000\d\d-|000000\d\d-)[0-9a-f]{6}-(?:s\d|submit)"
    ),
    "a hashed case id": re.compile(r"^c[0-9a-f]{10}$"),
    "a prove2me submission link": re.compile(r"prove2\.me/submissions/(?!0{8}-0{4}-0{4}-0{4}-)"),
    "a GitHub account": re.compile(r"github\.com/(?!aisathome/|leanprover-community/|c\d{3}x*/)[\w-]+"),
    "a named author": re.compile(
        r"\bby @(?!c\d{3}x*\b)\w|(?i:authors?:)\s*(?!c\d{3}x*\b)[A-Z]|\(c\) \d{4} (?!c\d{3}|(?:"
        + "|".join(re.escape(o) for o in sorted(ORGANISATIONS))
        + r")\b)"
    ),
}


def private_words(src: Path) -> list[tuple[int, str]]:
    path = src / "denylist.txt"
    if not path.exists():
        return []
    lines = path.read_text().splitlines()
    return [(n, w.strip().lower()) for n, w in enumerate(lines, 1) if w.strip() and not w.startswith("#")]


def strings(o: Any) -> list[str]:
    """Every string in a JSON value, its keys included."""
    if isinstance(o, dict):
        return [x for k, v in o.items() for x in [str(k), *strings(v)]]
    if isinstance(o, list):
        return [x for v in o for x in strings(v)]
    return [o] if isinstance(o, str) else []


def check_denylist(folders: list[Path], src: Path) -> list[str]:
    """Where a denied pattern or a private word occurs in any file under `folders` (as `file: what`)."""
    words = private_words(src)
    hits: list[str] = []
    for folder in folders:
        for p in sorted(x for x in folder.rglob("*") if x.is_file() and not x.name.startswith(".")):
            where = str(p.relative_to(folder.parent))
            obj = read(p) if ".json" in p.name else p.read_text()
            texts = strings(obj)
            for what, rx in DENY.items():
                if any(rx.search(t) for t in texts):
                    hits.append(f"{where}: {what}")
            if any(not AUTHOR_OK.fullmatch(a) for a in authors(obj)):
                hits.append(f"{where}: an author field that is neither a creator's code nor a platform bot")
            low = [t.lower() for t in texts]
            hits += [f"{where}: private word {n} of denylist.txt" for n, w in words if any(w in t for t in low)]
    return hits


def check_fields(folders: list[Path]) -> list[str]:
    """Where the check part holds a field outside runtime_check_corpus's lists."""
    hits: list[str] = []
    for folder in folders:
        if (folder / RCC.FILE).exists():
            extra = RCC.extra_fields(read(folder / RCC.FILE))
            hits += [f"{RCC.FILE}: field {f} is not in the allowlist" for f in extra]
    return hits


def check(folders: list[Path], src: Path) -> list[str]:
    """The checks: the pseudonyms, the denylist and the check part's fields."""
    return check_names(folders, src) + check_denylist(folders, src) + check_fields(folders)


# ----------------------------------------------------------------------------- the runtime's messages


def runtime_doc(src: Path) -> dict[str, Any]:
    """The runtime part from the private export in `src`/runtime/: the recorded cases renamed `<role>-NN` in their
    order (the export's ids are derived from task ids), a research task id quoted in a repair prompt replaced by
    `outline-task-g<gen>` in the input and the text alike, and only the fields the tests read."""
    missing = [f for f in RUNTIME_SOURCE if not (src / "runtime" / f).exists()]
    if missing:
        raise SystemExit(f"{src / 'runtime'}: missing {', '.join(missing)}")
    rec, syn = (read(src / "runtime" / f) for f in RUNTIME_SOURCE)
    n: dict[str, int] = {}
    recorded = []
    for c in rec["cases"]:
        role = c["leaf"]["task"]["role"]
        n[role] = n.get(role, 0) + 1
        prompt = c["prompt"]
        rep = c["leaf"]["task"].get("repair")
        if rep and rep.get("from_task"):
            tid, code = rep["from_task"], f"outline-task-g{rep['from_gen']}"
            if prompt.count(tid) != 1 or tid in json.dumps(c["followups"]):
                raise SystemExit(f"case {role}-{n[role]:02d}: the repaired task's id is not quoted once in the prompt")
            rep["from_task"], prompt = code, prompt.replace(tid, code)
        recorded.append(
            {
                "case": f"{role}-{n[role]:02d}",
                "leaf": c["leaf"],
                "steps": c["steps"],
                "minutes": c["minutes"],
                "prompt": prompt,
                "followups": [{k: m[k] for k in ("why", "kind", "params", "text")} for m in c["followups"]],
            }
        )

    def keep(cases: list[dict[str, Any]], keys: tuple[str, ...]) -> list[dict[str, Any]]:
        return [{k: c[k] for k in keys} for c in cases]

    perturbed = {
        "prompts": keep(syn["prompts"], ("case", "leaf", "steps", "minutes", "prompt")),
        "fixes": keep(syn["fixes"], ("case", "fix", "text")),
        "nudges": keep(syn["nudges"], ("case", "kind", "slug", "params", "text")),
    }
    return relink({"scaffold": "v22", "recorded": recorded, "perturbed": perturbed})


def runtime_traces(src: Path) -> dict[str, Any]:
    """The runtime's traces from the private export in `src`/runtime/ (both or neither): {path in the corpus: doc},
    without the export's task ids and replay statistics (the cases are already named `<role>-NN`)."""
    have = [f for f in RUNTIME_TRACES if (src / "runtime" / f).exists()]
    if not have:
        return {}
    if len(have) != len(RUNTIME_TRACES):
        raise SystemExit(f"{src / 'runtime'}: {', '.join(have)} without the other trace")
    out: dict[str, Any] = {}
    for f, path in RUNTIME_TRACES.items():
        doc = read(src / "runtime" / f)
        for c in doc["cases"]:
            c.pop("task", None)
            c.pop("stats", None)
        out[path] = relink(doc)
    return out


def write_replay_expected(traces: dict[str, Any], folder: Path) -> dict[str, Any]:
    summary = {
        "scaffold": "v22",
        "sessions": RT.session_counts(traces[RT.SESSIONS]),
        "rounds": RT.rounds_counts(traces[RT.ROUNDS]),
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / RT.SUMMARY).write_text(R.dump(summary))
    return summary


SUBMISSION = re.compile(r"(?<=prove2\.me/submissions/)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def relink(doc: Any, new: dict[str, str] | None = None) -> Any:
    """Every prove2me submission id in a text (it leads to the submitter) replaced by a counter of the same length,
    in the inputs and the texts alike. `new`: the counters given already (another part's), kept and added to."""
    new = {} if new is None else new
    found = sorted({m for t in strings(doc) for m in SUBMISSION.findall(t)} - set(new))
    new.update({u: f"00000000-0000-0000-0000-{k:012d}" for k, u in enumerate(found, len(new) + 1)})

    def walk(o: Any) -> Any:
        if isinstance(o, dict):
            return {walk(k): walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return SUBMISSION.sub(lambda m: new[m.group(0)], o) if isinstance(o, str) else o

    return walk(doc)


def write_runtime_expected(doc: dict[str, Any], folder: Path) -> dict[str, Any]:
    summary = RC.summary(doc)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / RC.SUMMARY).write_text(R.dump(summary))
    return summary


# ----------------------------------------------------------------------------- the check's rounds

# a research task id in full (`t31-p2m-1a2b3c-s1-h05`, `bench-<name>-p2m-1a2b3c-s2-rest`); the denylist matches
# its start
TASK_ID = re.compile(r"\b(?:t\d+[a-z]*|bench-[\w.-]+?)-p2m-[0-9a-f]{6}(?:-(?:s\d+|submit))?(?:-(?:h\d+|rest|asm))?\b")


def check_doc(src: Path) -> dict[str, Any]:
    """The check part from the private export in `src`/runtime/check.json: each case renamed `<role>-NN` in its order,
    every research task id in any text (the case's own, and other tasks' in its ledger entries) replaced by its case
    name or `task-NNN`, and each trial's name by `trial-NN`, in the inputs and the expectations alike. A case keeps
    only the fields in runtime_check_corpus's lists (`allowed_fields`)."""
    path = src / "runtime" / CHECK_SOURCE
    if not path.exists():
        raise SystemExit(f"{path}: missing (the check's export of the recorded rounds)")
    raw = read(path)
    names: dict[str, str] = {}
    n: dict[str, int] = {}
    for c in raw["cases"]:
        n[c["role"]] = n.get(c["role"], 0) + 1
        names[c["task"]] = f"{c['role']}-{n[c['role']]:02d}"
    trials = sorted(
        {str(c["leaf"].get("trial")) for c in raw["cases"] if c["leaf"].get("trial")}, key=len, reverse=True
    )
    others: dict[str, str] = {}

    def task(m: re.Match[str]) -> str:
        t = m.group(0)
        if t not in names and t not in others:
            others[t] = f"task-{len(others) + 1:03d}"
        return names.get(t) or others[t]

    trial_rx = re.compile(r"(?<![\w.-])(" + "|".join(map(re.escape, trials)) + r")(?![\w.])") if trials else None
    trial_code = {t: f"trial-{k:02d}" for k, t in enumerate(sorted(trials), 1)}

    def text(s: str) -> str:
        s = TASK_ID.sub(task, s)
        return trial_rx.sub(lambda m: trial_code[m.group(1)], s) if trial_rx else s

    def walk(o: Any) -> Any:
        if isinstance(o, dict):
            return {text(k): walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return text(o) if isinstance(o, str) else o

    cases = []
    for c in raw["cases"]:
        # only the fields the replay reads (an allowlist): anything else the export holds stays private
        case = RCC.allowed_fields({"case": names[c["task"]], **{k: v for k, v in c.items() if k != "task"}})
        cases.append(walk(case))
    return relink({"scaffold": raw["scaffold"], "cases": cases})


# the trial of a task id a text names (`t29-p2m-1a2b3c-s1-h01`: a proof an earlier trial left in the ledger)
TRIAL_OF_TASK = re.compile(r"(?<![\w.-])(t\d+[a-z]*)-p2m-[0-9a-f]{6}\b")


# the model's paths the checks refuse (its sandbox home, a temporary file, `~/x`) and a runner's, respelled at the same
# length, as in the sessions part, so no length or offset the holes read moves
def _account(top: str) -> Callable[[re.Match[str]], str]:
    """`/home/<name>` to `/hxme/xxxx`: the account's name masked to its length (the sandbox's own, `sbx`, kept)."""
    return lambda m: top + (m.group(1) if m.group(1) == "sbx" else "x" * len(m.group(1)))


MODEL_PATHS: tuple[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]], ...] = (
    (re.compile(r"/home/([\w.-]*)"), _account("/hxme/")),
    (re.compile(r"/Users/([\w.-]*)"), _account("/Uxers/")),
    (re.compile(r"/root/"), "/rxot/"),
    (re.compile(r"/tmp/"), "/txp/"),
    (re.compile(r"/srv/"), "/sxv/"),  # a runner's own folders
    (re.compile(r"~/(?!NOTES\.md|knowledge\b)(?=[\w.-])"), "~_"),
)
# a leaf id (`p2m-1a2b3c`, or eight digits)
LEAF_ID = re.compile(r"\bp2m-([0-9a-f]{6}(?:[0-9a-f]{2})?)\b")


def after_doc(src: Path) -> dict[str, dict[str, Any]]:
    """The holes parts from the private exports in `src`/runtime/ (after.json; from v6 after-runs.json too), {corpus
    path: part}, without them {}: each case named `<role>-NN` in its order, numbered on across the parts; each leaf id
    replaced by a counter of the same length (`p2m-000001`) and each trial's name by `trial-NN`, in every text and key,
    the same in every part. Task ids keep their shape (`trial-01-p2m-000001-s1-h02`): the holes derive a task's
    children's ids from its own, so they are renamed by their parts, not replaced whole."""
    raws = {
        p: read(src / "runtime" / f)
        for f, p in ((AFTER_SOURCE, RAC.FILE), (RUNS_SOURCE, RAC.RUNS_FILE))
        if (src / "runtime" / f).exists()
    }
    if not raws:
        return {}
    # each part's trials in order, then the earlier trials its texts name (a reused proof's task)
    order: list[str] = []
    for raw in raws.values():
        named = {str(c["spec"]["trial"]) for c in raw["cases"]}
        named |= {m for t in strings(raw) for m in TRIAL_OF_TASK.findall(t)} if order else set()
        order += sorted(named - set(order))
    trial_code = {t: f"trial-{k:02d}" for k, t in enumerate(order, 1)}
    trial_rx = re.compile(
        r"(?<![\w.-])(" + "|".join(map(re.escape, sorted(order, key=len, reverse=True))) + r")(?![\w.])"
    )
    leaves: dict[str, str] = {}

    def leaf(m: re.Match[str]) -> str:
        h = m.group(1)
        if h not in leaves:
            leaves[h] = str(len(leaves) + 1).zfill(len(h))
        return "p2m-" + leaves[h]

    def text(t: str) -> str:
        for rx, to in MODEL_PATHS:
            t = rx.sub(to, t)
        return trial_rx.sub(lambda m: trial_code[m.group(1)], LEAF_ID.sub(leaf, t))

    def walk(o: Any) -> Any:
        if isinstance(o, dict):
            return {text(k): walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return text(o) if isinstance(o, str) else o

    n: dict[str, int] = {}
    out: dict[str, dict[str, Any]] = {}
    for path, raw in raws.items():
        cases = []
        for c in raw["cases"]:
            n[c["role"]] = n.get(c["role"], 0) + 1
            cases.append(
                {"case": f"{c['role']}-{n[c['role']]:02d}", **walk({k: v for k, v in c.items() if k != "task"})}
            )
        out[path] = {"scaffold": raw["scaffold"], "cases": cases}
    subs: dict[str, str] = {}  # a submission keeps one counter in every part
    return {p: relink(d, subs) for p, d in out.items()}


AFTER_SUMMARIES = {RAC.FILE: RAC.SUMMARY, RAC.RUNS_FILE: RAC.RUNS_SUMMARY}


def write_after_expected(doc: dict[str, Any], folder: Path, path: str = RAC.FILE) -> dict[str, Any]:
    """A holes part's summary from the package's replay of it (`path`: the part's file in the corpus)."""
    with tempfile.TemporaryDirectory() as tmp:
        res = RAC.results(doc, Path(tmp))
    summary = RAC.summary(doc, res)
    if summary["same_as_research"] != summary["counts"]["cases"]:
        raise SystemExit(f"{path} does not replay to what the runs left:\n" + RAC.explain(res))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / AFTER_SUMMARIES[path]).write_text(R.dump(summary))
    return summary


def write_check_expected(doc: dict[str, Any], folder: Path) -> dict[str, Any]:
    """The check part's summary from the package's replay of it."""
    with tempfile.TemporaryDirectory() as tmp:
        res = RCC.results(doc, Path(tmp))
    summary = RCC.summary(doc, res)
    if summary["same_as_research"] != summary["counts"]["cases"]:
        raise SystemExit("the check part does not replay to the recorded verdicts:\n" + RCC.explain(doc, res))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / RCC.SUMMARY).write_text(R.dump(summary))
    return summary


# ----------------------------------------------------------------------------- expected decisions


def decisions(selection: Path, starts: dict[str, str]) -> dict[str, dict[str, Any]]:
    """The selection replays' decisions on the recordings in `selection` (one subfolder per trial)."""
    out = {}
    for t in R.TRIALS:
        res, run, _, _ = R.replay(t, selection / t, starts[t])
        out[t] = R.decisions(res, run)
    return out


def write_expected(dec: dict[str, dict[str, Any]], folder: Path, detail: Path | None = None) -> None:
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


def update_expected(args: argparse.Namespace) -> None:
    try:
        corpus = R.root()
    except R.Unavailable as e:
        raise SystemExit(f"no test corpus: {e}") from e
    dec = decisions(corpus / R.SELECTION, starts())
    for t in R.TRIALS:  # what changed in the long lists, against the detail of the summary in place
        old = R.expected(t)
        for k in R.DIGESTED if "digests" in old else ():
            msg = R.mismatch(t, k, dec[t], old)
            if msg:
                print(msg)
    to = Path(args.detail)
    write_expected(dec, R.EXPECTED, to)
    doc = json.loads((corpus / RC.FILE).read_text(encoding="utf-8"))
    if (R.EXPECTED / RC.SUMMARY).exists():
        old = RC.expected()
        for which in RC.SETS:
            print(RC.explain(doc, which, old))
    write_runtime_expected(doc, R.EXPECTED)
    if all((corpus / p).exists() for p in RUNTIME_TRACES.values()):
        write_replay_expected({p: read(corpus / p) for p in RUNTIME_TRACES.values()}, R.EXPECTED)
    if (corpus / RCC.FILE).exists():
        write_check_expected(json.loads((corpus / RCC.FILE).read_text(encoding="utf-8")), R.EXPECTED)
    for path in AFTER_SUMMARIES:
        if (corpus / path).exists():
            write_after_expected(json.loads((corpus / path).read_text(encoding="utf-8")), R.EXPECTED, path)
    print(
        f"rewrote the summaries in {R.EXPECTED}/ from the corpus in {corpus}; "
        f"the selection's full decisions are in {to}/"
    )


# ----------------------------------------------------------------------------- build and publish


def build(src: Path, out: Path, expected: Path) -> dict[str, Any]:
    """The corpus from the private recordings in `src`, into the folder `out`: the selection's recordings trimmed,
    pruned to what the replay tests read, scrubbed, with the full expected decisions in selection/expected-detail/;
    the runtime's messages renamed and scrubbed. Both checks run on the result and the regression tests must pass on
    it with nothing skipped. The summaries go into `expected`. Returns the steps' sizes."""
    for t in R.TRIALS:
        missing = [f for f in FILES if not (src / t / f).exists()]
        if missing:
            raise SystemExit(f"{src / t}: missing {', '.join(missing)}")
    sel = out / R.SELECTION
    sizes = {"recordings": sum(size(src / t) for t in R.TRIALS) + size(src / "runtime")}
    names, ids = originals(src)
    code = codes(src, names)
    exempt = mention_only(src)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        print("replaying the selection's full recordings ...")
        full = decisions(src, starts())
        full_files = read_bundle(src)
        trimmed = {t: reduce(trim(full_files[t])) for t in R.TRIALS}
        write_bundle(tmp / "trimmed" / R.SELECTION, trimmed)
        if decisions(tmp / "trimmed" / R.SELECTION, starts()) != full:
            raise SystemExit("the trimmed and reduced recordings do not replay to the same decisions")
        sizes["selection trimmed"] = size(tmp / "trimmed")
        print("tracing what the replay tests read ...")
        write_expected(full, tmp / "expected")  # real names: only in this temporary folder
        pruned = prune_bundle(trimmed, trace(tmp / "trimmed", tmp / "expected"))
    write_bundle(sel, {t: {f: scrub(o, code, ids, exempt) for f, o in files.items()} for t, files in pruned.items()})
    dec = {t: scrub(d, code, ids, exempt) for t, d in full.items()}
    write_expected(dec, expected, sel / R.DETAIL)  # the summaries for git, the full decisions into the corpus
    sizes["selection"] = size(sel)
    doc = scrub(runtime_doc(src), code, ids, exempt)
    write(out / RC.FILE, doc)
    runtime = write_runtime_expected(doc, expected)
    traces = {p: scrub(d, code, ids, exempt) for p, d in runtime_traces(src).items()}
    for p, d in traces.items():
        write(out / p, d)
    if traces:
        replay = write_replay_expected(traces, expected)
        print(f"runtime traces: {replay['sessions']['tasks']} sessions, {replay['rounds']['rounds']} rounds")
    print("replaying the check's recorded rounds ...")
    cdoc = scrub(check_doc(src), code, ids, exempt)
    write(out / RCC.FILE, cdoc)
    checked = write_check_expected(cdoc, expected)
    after: dict[str, dict[str, Any]] = {}
    for path, adoc in after_doc(src).items():  # from corpus-v5 on; the runs part from v6
        print(f"replaying what followed each recorded task ({path}) ...")
        adoc = scrub(adoc, code, ids, exempt)
        write(out / path, adoc)
        after[path] = write_after_expected(adoc, expected, path)
    sizes["runtime"] = size(out / "runtime")
    hits = check([out, expected], src)
    if hits:
        raise SystemExit("corpus check failed:\n  " + "\n  ".join(sorted(set(hits))))
    print(
        "checks: no creator name, account id, e-mail address, private path or word, cloud id or task id, "
        "and no field outside the allowlist"
    )
    print("replaying the corpus ...")
    if decisions(sel, starts()) != dec:
        raise SystemExit("the corpus does not replay to the recorded decisions")
    print(
        f"runtime: {runtime['same_as_research']} of {[c['messages'] for c in runtime['counts'].values()]} "
        "messages byte-identical to research v22"
    )
    print(
        f"check: {checked['same_as_research']} of {checked['counts']['cases']} recorded cases judged as research v22 "
        "did"
    )
    for path, a in after.items():
        print(f"holes ({path}): {a['same_as_research']} of {a['counts']['cases']} recorded tasks decided as they ran")
    for f in sorted(R.EXPECTED.iterdir()):  # the committed files the build does not write: the v23 digests, budget
        if f.is_file() and not (expected / f.name).exists():  # reports (a reviewed diff each, made by their tools)
            shutil.copyfile(f, expected / f.name)
    run_tests(out, expected, [], REGRESSION_TESTS)
    return sizes


def tarball(folder: Path, tar: Path) -> None:
    """`folder`'s files as a gzipped tar with fixed times and owners: the same content gives the same bytes."""
    with (
        open(tar, "wb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=9, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as tf,
    ):
        for p in sorted(folder.rglob("*")):
            info = tf.gettarinfo(str(p), p.relative_to(folder).as_posix())
            info.mtime, info.uid, info.gid, info.uname, info.gname = 0, 0, 0, "", ""
            info.mode = 0o755 if p.is_dir() else 0o644
            if p.is_file():
                with open(p, "rb") as f:
                    tf.addfile(info, f)
            else:
                tf.addfile(info)


def build_cmd(args: argparse.Namespace) -> tuple[Path, Path, str, int]:
    """Build corpus-`version` into work/corpus/`version`/ (git-ignored): (the tarball, the summaries' folder, its
    sha256, its size)."""
    version = args.version
    if not re.fullmatch(r"v\d+", version):
        raise SystemExit("the version is v3, v4, ...")
    work = ROOT / "work" / "corpus" / version
    if work.exists():
        shutil.rmtree(work)
    sizes = build(Path(args.src), work / "corpus", work / "expected")
    tar = work / f"corpus-{version}.tar.gz"
    tarball(work / "corpus", tar)
    sizes["tarball"] = tar.stat().st_size
    for k, v in sizes.items():
        print(f"{k:>20}: {v / 1e6:6.2f} MB")
    digest = R.sha256(tar)
    print(f"built {tar.relative_to(ROOT)} (sha256 {digest}); summaries in {(work / 'expected').relative_to(ROOT)}/")
    return tar, work / "expected", digest, sizes["tarball"]


def publish(args: argparse.Namespace) -> None:
    tar, expected, digest, nbytes = build_cmd(args)
    tag = f"corpus-{args.version}"
    notes = (
        f"Test corpus {args.version}: the recorded inputs of two selections, the research runtime's v22 messages, "
        "its check's recorded rounds and its session and rounds traces, pseudonymised (creators are creator-NNN "
        "codes) and trimmed to what the regression tests read. Used by tests/recordings.py through "
        "tests/corpus.lock; see tests/regression/README.md."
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
        f"Test corpus {args.version}",
    ]
    subprocess.run([*cmd, "--notes", notes], check=True)
    for p in sorted(expected.glob("*.json")):
        (R.EXPECTED / p.name).write_text(p.read_text())
    lk = {"version": args.version, "repo": REPO, "tag": tag, "asset": tar.name, "sha256": digest, "size": nbytes}
    R.LOCK.write_text(json.dumps(lk, indent=1) + "\n")
    print(f"released {tag}; wrote {R.LOCK.relative_to(ROOT)} and {R.EXPECTED.relative_to(ROOT)}/")


def check_cmd(args: argparse.Namespace) -> None:
    folder = Path(args.dir) if args.dir else R.root()
    hits = check([folder, R.EXPECTED], Path(args.src))
    if hits:
        print("\n".join(sorted(set(hits))))
        raise SystemExit(f"corpus check failed: {len(hits)} finding(s)")
    print(
        f"checks: {folder} and tests/expected hold no creator name, account id, e-mail address, private path or "
        "word, cloud id or task id, and no field outside the allowlist"
    )


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    src_help = "the private recordings (default work/recordings)"
    p = sub.add_parser("build", help="build and check a corpus version from the private recordings, release nothing")
    p.add_argument("version", help="v3, v4, ...")
    p.add_argument("--from", dest="src", default=str(SOURCE), help=src_help)
    p.set_defaults(fn=build_cmd)
    p = sub.add_parser("publish", help="build, release as a pre-release, write tests/corpus.lock and tests/expected/")
    p.add_argument("version", help="v3, v4, ...")
    p.add_argument("--from", dest="src", default=str(SOURCE), help=src_help)
    p.set_defaults(fn=publish)
    p = sub.add_parser("check", help="the pseudonym and denylist checks on a corpus folder (default: the locked one)")
    p.add_argument("dir", nargs="?")
    p.add_argument("--from", dest="src", default=str(SOURCE), help=src_help)
    p.set_defaults(fn=check_cmd)
    p = sub.add_parser("update-expected", help="replay the corpus, rewrite the summaries in tests/expected/")
    p.add_argument(
        "--detail",
        default=str(R.LOCAL_DETAIL),
        help="where to write the selection's full decisions (default work/recordings/expected-detail)",
    )
    p.set_defaults(fn=update_expected)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
