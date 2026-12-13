# SPDX-License-Identifier: Apache-2.0
"""The check's part of the test corpus: recorded rounds of the research runtime, judged again by this package.

The corpus (tests/regression/README.md) holds `runtime/check-v22.json`: for every outline, hole and in-place task of
the recorded v21 and v22 runs that the research runtime's replay covers, the leaf as the check reads it, each round's
model files, the ledger entries the round read, the statement index's answers, and a tape of the round's Lean runs,
each with the answer Lean gave in the run (its command, the sha256 of the file it compiled, its exit, output and
seconds). `expected` is what the run recorded: each round's check.json and the files its last round kept (the check
files, the outline's extraction, pre-pass, plausible and dry-assembly records and its manifest, salvage), without
timings and with the check's mark normalised (`steady`).

`replay` runs the package's round check on a case with Lean answered from the tape (`Tape`: a run that is not the
next one on the tape, or compiles another file, fails at once with what differs), the ledger and the index from the
case. Git holds a summary, `tests/expected/runtime-check-v22.json`: the counts and a sha256 over the package's
results; on a mismatch `explain` names the cases and the first difference of each.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any, cast

import pytest
import recordings

from prove2me_agent.runtime import index, scaffold
from prove2me_agent.runtime.check import lean as L
from prove2me_agent.runtime.check import outline as O
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.holes import extract as X
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger

FILE = "runtime/check-v22.json"  # in the corpus
SUMMARY = "runtime-check-v22.json"  # in tests/expected/
FIRST_VERSION = 4  # the first corpus version with this part
MARK = re.compile(r"P2M_[0-9a-f]{16}")
# timings and stamps: the run's clock, not decisions
DROP = {"build_s", "over_platform_limit", "s", "base_s", "at", "checked_at", "seconds"}
LAST_FILES = re.compile(
    r"^(check_file(_neg)?\.lean|holes_copy\.lean|salvage\.json|PLAN\.md|"
    r"outline/(outline\.json|extract_copy\.lean|"
    r"(hole\d\d(-noimports|-prepass|-plausible|-reuse)?|dry\d|assembly)/.*\.(lean|json)|"
    r"hole\d\d-prepass/check-[^/]+/.*\.(lean|json))|"
    r"outline-verify/.*\.(lean|json)|salvage/pass\d+/.*\.(lean|json)|scratch-rescue/.*\.(lean|json|sha))$"
)
SHOWN = 3
# the only fields a case holds, at each level (tools/corpus.py keeps these from the private export and drops the
# rest): what `replay` reads, the leaf as the check reads it, and the expectations
CASE_FIELDS = ("case", "role", "leaf", "env", "min_holes", "skeleton", "rounds", "index", "expected")
LEAF_FIELDS = (
    *("id", "slug", "theorem_name", "preamble", "formal_statement", "closure", "extra_defs", "fp", "seed_text"),
    *("v5_role", "v5_blocks", "v5_gen", "natural_language_statement", "group", "leaf", "trial", "ledger_prefix"),
)
ROUND_FIELDS = ("round", "files", "ledger", "lean")
RUN_FIELDS = ("call", "cmd", "sha", "rc", "output", "s", "timed_out", "cpu_s", "allowed")

Json = dict[str, Any]


def only(d: Json, keys: tuple[str, ...]) -> Json:
    return {k: v for k, v in d.items() if k in keys}


def allowed_fields(case: Json) -> Json:
    """The case with only the fields above, at every level that has a list."""
    return {
        **only(case, CASE_FIELDS),
        "leaf": only(cast(Json, case["leaf"]), LEAF_FIELDS),
        "rounds": [
            {**only(r, ROUND_FIELDS), "lean": [only(x, RUN_FIELDS) for x in cast(list[Json], r["lean"])]}
            for r in cast(list[Json], case["rounds"])
        ],
    }


def extra_fields(doc: Json) -> list[str]:
    """`case: path` of every field a case holds outside the lists above."""
    out: list[str] = []
    for c in cast(list[Json], doc["cases"]):
        name = str(c.get("case"))
        out += [f"{name}: {k}" for k in c if k not in CASE_FIELDS]
        out += [f"{name}: leaf/{k}" for k in cast(Json, c.get("leaf") or {}) if k not in LEAF_FIELDS]
        for r in cast(list[Json], c.get("rounds") or []):
            out += [f"{name}: rounds/{k}" for k in r if k not in ROUND_FIELDS]
            for x in cast(list[Json], r.get("lean") or []):
                out += [f"{name}: rounds/lean/{k}" for k in x if k not in RUN_FIELDS]
    return sorted(set(out))


def norm(text: str) -> str:
    return MARK.sub("P2M_MARK", text)


def steady(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: steady(v) for k, v in cast(Json, x).items() if k not in DROP}
    if isinstance(x, list):
        return [steady(v) for v in cast(list[Any], x)]
    if isinstance(x, str):
        return norm(x)
    return x


def file_obs(rel: str, data: bytes) -> Any:
    t = data.decode("utf-8", errors="replace")
    if rel.endswith(".json"):
        try:
            return steady(json.loads(t))
        except ValueError:
            return norm(t)
    return norm(t)


def sha(text: str) -> str:
    return hashlib.sha256(norm(text).encode()).hexdigest()


def locked_version() -> int:
    return int(json.loads(recordings.LOCK.read_text())["version"].lstrip("v"))


def load() -> Json:
    """The check part of the corpus, or skip the calling test with the reason. A corpus version before
    FIRST_VERSION has no such part: the test skips then even where the corpus is required."""
    if locked_version() < FIRST_VERSION and not os.environ.get("P2M_CORPUS"):
        pytest.skip(f"the locked corpus predates the check part (corpus-v{FIRST_VERSION})")
    try:
        path = recordings.root() / FILE
        if not path.exists():
            raise recordings.Unavailable(f"no {FILE} in {path.parent.parent}")
    except recordings.Unavailable as e:
        msg = f"test corpus not available: {e} (see tests/regression/README.md)"
        if os.environ.get(recordings.REQUIRED) == "1" and locked_version() >= FIRST_VERSION:
            pytest.fail(msg)
        pytest.skip(msg)
    return cast(Json, json.loads(path.read_text(encoding="utf-8")))


def expected() -> Json:
    return cast(Json, json.loads((recordings.EXPECTED / SUMMARY).read_text(encoding="utf-8")))


class TapeMismatch(AssertionError):
    pass


class Tape:
    """The check's Lean interface answered from a round's tape, in order."""

    def __init__(self, calls: list[Json], clock: list[float]) -> None:
        self.calls, self.k, self.clock = calls, 0, clock

    def _next(self, call: str, cmd: str, text: str, args: Json) -> Json:
        """The next recorded run, which must be this one: the same command and file, and the same value of each of
        `args` the run recorded (a build's `cpu_s`, the kernel's `allowed` axioms)."""
        if self.k >= len(self.calls):
            raise TapeMismatch(f"Lean run {self.k + 1} ({call} `{cmd}`) is past the end of the recorded runs")
        rec = self.calls[self.k]
        self.k += 1
        if (rec["call"], rec["cmd"]) != (call, cmd):
            raise TapeMismatch(f"Lean run {self.k}: `{cmd}`, recorded `{rec['cmd']}`")
        if rec["sha"] is not None and rec["sha"] != sha(text):
            raise TapeMismatch(f"Lean run {self.k} (`{cmd}`) compiled another file than the run did")
        for k, v in args.items():
            if k in rec and rec[k] != v:
                raise TapeMismatch(f"Lean run {self.k} (`{cmd}`): {k} {v!r}, recorded {rec[k]!r}")
        self.clock[0] += float(rec["s"])
        return rec

    def _log(self, log: Path | None, cmd: str, rec: Json, out: str) -> None:
        if log is not None:
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a") as f:
                to = ", timed out" if rec["timed_out"] else ""
                f.write(f"$ {cmd}\n{out}\n[exit {rec['rc']}, {rec['s']}s{to}]\n")

    def workspace(
        self,
        ws: Path,
        closure: list[str],
        *,
        extra: dict[str, str] | None,
        fp: Json | None,
        targets: dict[str, str] | None,
    ) -> list[str]:
        if ws.exists():
            shutil.rmtree(ws)
        (ws / "Definitions").mkdir(parents=True)
        (ws / "Solutions").mkdir()
        for name in closure:
            (ws / "Definitions" / f"Def_{name}.lean").write_text((extra or {}).get(name, ""))
        done: list[str] = []
        if fp and fp.get("imports"):
            for d in cast(list[Json], fp.get("defs") or []):
                f = ws / "Definitions" / f"Def_{d['slug']}.lean"
                if not f.exists():
                    f.write_text("")
            for i in cast(list[Json], fp["imports"]):
                p = ws / ("Theorems/" + str(i["module"]).removeprefix("Theorems.") + ".lean")
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("")
                done.append(str(i["module"]))
        for mod, text in (targets or {}).items():
            p = ws / (mod.replace(".", "/") + ".lean")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        return done

    def build(self, cmd: str, ws: Path, *, timeout: float, log: Path | None, cpu_s: int | None) -> L.Run:
        m = re.search(r"lake build (Solutions\.\S+)$", cmd)
        text = (ws / (m.group(1).replace(".", "/") + ".lean")).read_text() if m else ""
        rec = self._next("build", cmd, text, {"cpu_s": cpu_s})
        self._log(log, L.cpu_limited(cmd, cpu_s), rec, rec["output"])
        if rec["timed_out"]:
            raise L.LeanTimeout(cmd, timeout, rec["output"])
        return L.Run(rec["rc"], rec["output"])

    def snapshot(self, ws: Path) -> None:
        return None

    def kernel(
        self,
        ws: Path,
        *,
        module: str,
        decl: str,
        target: str,
        target_module: str,
        mark: str,
        allowed: tuple[str, ...],
        timeout: float,
        cpu_s: int | None,
        log: Path | None,
    ) -> L.Run:
        text = (ws / (module.replace(".", "/") + ".lean")).read_text()
        rec = self._next("kernel", f"{module} {decl} {target} {target_module}", text, {"allowed": list(allowed)})
        out = str(rec["output"]).replace("P2M_MARK", mark)
        self._log(log, f"lean --run replay {target} {decl} {target_module} {mark}", rec, out)
        return L.Run(rec["rc"], out)


class Index:
    def __init__(self, answers: Json) -> None:
        self.answers = answers

    def enrich_hole(self, hl: Json, lf: Json, *, own_paper: bool, plain_only: bool) -> Json:
        fp = cast(Json | None, self.answers[hl["hole"]["key"]])
        out = {**hl, "fp": fp}
        if fp and fp.get("imports"):
            have = str(hl["preamble"])
            mods = [str(i["module"]) for i in cast(list[Json], fp["imports"])]
            out["preamble"] = index.with_imports(have, mods)
        return out


def replay(case: Json, tmp: Path) -> Json:
    """The package's results on a case: {"rounds": [{"round", "verdict"}], "last_files": {path: content}}."""
    lf = cast(Json, case["leaf"])
    clock = [1.8e9]
    work, raw, tree, bucket = (tmp / x for x in ("work", "raw", "tree", "bucket"))
    raw.mkdir(parents=True)
    if case.get("skeleton") is not None:
        (raw / "skeleton.json").write_text(json.dumps(case["skeleton"]))
    leaf = V.Leaf.from_json(lf)
    store = DirStore(bucket)
    led = Ledger(store, str(lf.get("ledger_env") or case["env"]), prefix=str(lf.get("ledger_prefix") or "holes/"))
    stamps = itertools.count()
    rounds: list[Json] = []
    for rnd in cast(list[Json], case["rounds"]):
        tape = Tape(cast(list[Json], rnd["lean"]), clock)
        ck = V.Checker(
            lean=tape,
            work=work,
            env_key=str(case["env"]),
            build_timeout_s=scaffold.load("v22").check.build_timeout_s,
            clock=lambda: clock[0],
            stamp=lambda: f"stamp-{next(stamps)}",
        )
        if bucket.exists():
            shutil.rmtree(bucket)
        for key, rec in cast(Json, rnd["ledger"]).items():
            store.put(key, (json.dumps(rec, ensure_ascii=False, indent=1) + "\n").encode())
        if tree.exists():
            shutil.rmtree(tree)
        (tree / "Solutions").mkdir(parents=True)
        for rel, text in cast(dict[str, str], rnd["files"]).items():
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            (tree / rel).write_text(text)
        rd = O.Round(
            ck=ck,
            lf=leaf,
            tree=tree,
            raw=raw,
            limits=scaffold.load("v22").outline,
            min_holes=int(case["min_holes"]),
            led=led,
            index=Index(cast(Json, case["index"])),
            trial=str(lf.get("trial") or ""),
            task=leaf.id,
            gen=int(lf.get("v5_gen") or 1),
            at=X.RoundAt(round=int(rnd["round"]), last=False),  # v22 reads neither (no hypothesis carry)
        )
        res = O.check_round(rd)
        if tape.k != len(tape.calls):
            raise TapeMismatch(f"round {rnd['round']}: {len(tape.calls) - tape.k} recorded Lean run(s) not made")
        rounds.append({"round": rnd["round"], "verdict": steady(json.loads(json.dumps(res)))})
    files = {
        str(f.relative_to(raw)): file_obs(str(f.relative_to(raw)), f.read_bytes())
        for f in sorted(raw.rglob("*"))
        if f.is_file() and LAST_FILES.match(str(f.relative_to(raw)))
    }
    return {"rounds": rounds, "last_files": files}


def first_difference(a: Any, b: Any, path: str = "") -> str | None:
    if isinstance(a, dict) and isinstance(b, dict):
        da, db = cast(Json, a), cast(Json, b)
        for k in sorted(set(da) | set(db)):
            if k not in da or k not in db:
                return f"{path}/{k}: only in {'the recorded run' if k in da else 'the replay'}"
            d = first_difference(da[k], db[k], f"{path}/{k}")
            if d:
                return d
        return None
    if isinstance(a, list) and isinstance(b, list):
        la, lb = cast(list[Any], a), cast(list[Any], b)
        if len(la) != len(lb):
            return f"{path}: {len(la)} items recorded, {len(lb)} replayed"
        for i, (x, y) in enumerate(zip(la, lb, strict=True)):
            d = first_difference(x, y, f"{path}/{i}")
            if d:
                return d
        return None
    sa, sb = str(cast(object, a)), str(cast(object, b))
    return None if a == b else f"{path}: recorded {sa[:200]!r}, replayed {sb[:200]!r}"


def results(doc: Json, tmp: Path) -> dict[str, Json | str]:
    """case -> the package's results, or the tape mismatch that stopped it."""
    out: dict[str, Json | str] = {}
    for c in cast(list[Json], doc["cases"]):
        try:
            out[str(c["case"])] = replay(c, tmp / str(c["case"]))
        except TapeMismatch as e:
            out[str(c["case"])] = f"tape: {e}"
    return out


def digest(res: dict[str, Json | str]) -> str:
    return hashlib.sha256(json.dumps(res, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def summary(doc: Json, res: dict[str, Json | str]) -> Json:
    cases = cast(list[Json], doc["cases"])
    outcomes: Counter[str] = Counter()
    for c in cases:
        for r in cast(list[Json], cast(Json, c["expected"])["rounds"]):
            v = cast(Json, r["verdict"] or {})
            outcomes[str(v.get("outcome"))] += 1
    same = sum(res[str(c["case"])] == c["expected"] for c in cases)
    return {
        "scaffold": doc["scaffold"],
        "counts": {
            "cases": len(cases),
            "roles": dict(sorted(Counter(str(c["role"]) for c in cases).items())),
            "rounds": sum(len(cast(list[Any], c["rounds"])) for c in cases),
            "lean_runs": sum(len(cast(list[Any], r["lean"])) for c in cases for r in cast(list[Json], c["rounds"])),
            "outcomes": dict(sorted(outcomes.items())),
        },
        "same_as_research": same,
        "digest": digest(res),
    }


def explain(doc: Json, res: dict[str, Json | str]) -> str:
    bad = [c for c in cast(list[Json], doc["cases"]) if res[str(c["case"])] != c["expected"]]
    lines = [f"{len(bad)} of {len(doc['cases'])} cases differ from the recorded run:"]
    for c in bad[:SHOWN]:
        r = res[str(c["case"])]
        lines.append(f"  {c['case']}: " + (r if isinstance(r, str) else str(first_difference(c["expected"], r))))
    return "\n".join(lines)
