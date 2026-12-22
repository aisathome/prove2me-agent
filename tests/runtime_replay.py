# SPDX-License-Identifier: Apache-2.0
"""The runtime's sessions and rounds, replayed from the test corpus: the same decisions as the research runtime's
scaffold v22, call for call.

The corpus (tests/regression/README.md) holds two traces of the recorded model tasks, made by the research runtime's
replay of their evidence with this package's session, watches and rounds in place of research's (that replay matches
research's own on every task):

- `runtime/sessions-v22.json`, per task: every call the harness made into the session (a session per call of the
  harness's session, the round-1 watch, each segment, each poll of the watches and its answer, each snapshot the replay
  took and restored, the prompts it read) and every call the session made to its host (the model's files, the clock,
  the shell-edit test, the outline rules) with the host's answer, in order; the events stream as the watches read it
  (each line reduced to what they read and padded to its length, so every offset is the run's); and the task's firings
  and final state files.
- `runtime/rounds-v22.json`, per task: each round's inputs (the run record, the round's events reduced to their type,
  stamp and markers, the round files) with the host's answers, research's verdict and its fix message (or none) on the
  recorded round, and the task's final adjustments.

`replay_session` drives a `session.TaskSession` through a task's calls with a scripted host: a call the package makes
that the trace does not hold at that point, an argument that differs, or an answer that differs fails with the case
and the call's index. Git holds a summary (`tests/expected/runtime-replay-v22.json`): the counts of tasks, calls,
firings and messages, which the corpus must match.
"""

from __future__ import annotations

import copy
import json
import os
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NoReturn, cast

import pytest
import recordings

from prove2me_agent.runtime import prompts, rounds, scaffold, session, watches

SESSIONS = "runtime/sessions-v22.json"  # in the corpus
ROUNDS = "runtime/rounds-v22.json"
SUMMARY = "runtime-replay-v22.json"  # in tests/expected/
FIRST_CORPUS = 4  # the first corpus version with the traces; an older locked corpus skips their tests
VOLATILE = {"at", "started_at", "finished_at", "run_finished_at", "checked_at", "s", "base_s", "build_s"}

Json = dict[str, Any]
Op = list[Any]


def load(name: str) -> Json:
    """A trace file of the corpus. Skips the calling test when the corpus is not available (fails when it is required)
    and when the locked corpus predates the traces."""
    try:
        path = recordings.root() / name
    except recordings.Unavailable as e:
        msg = f"test corpus not available: {e} (see tests/regression/README.md)"
        if os.environ.get(recordings.REQUIRED) == "1":
            pytest.fail(msg)
        pytest.skip(msg)
    if not path.exists():
        lk = cast(Json, json.loads(recordings.LOCK.read_text()))
        version = str(lk.get("version", ""))
        if version.startswith("v") and version[1:].isdigit() and int(version[1:]) < FIRST_CORPUS:
            pytest.skip(f"corpus {version} has no {name}: it comes with corpus v{FIRST_CORPUS}")
        pytest.fail(f"no {name} in {path.parent.parent}")
    return cast(Json, json.loads(path.read_text(encoding="utf-8")))


def expected() -> Json:
    return cast(Json, json.loads((recordings.EXPECTED / SUMMARY).read_text(encoding="utf-8")))


def steady(x: Any) -> Any:
    """A record without its wall-clock stamps (they are local time: the replay's machine decides them)."""
    if isinstance(x, dict):
        return {k: steady(v) for k, v in cast(Json, x).items() if k not in VOLATILE}
    if isinstance(x, list):
        return [steady(v) for v in cast(list[Any], x)]
    return x


def unadded(rec: Any) -> Any:
    """A verdict record without what this package's record adds to research's: the round's token counts
    (`rounds.TOKEN_KEYS`, a record no decision reads)."""
    if not isinstance(rec, dict):
        return rec
    return {k: v for k, v in cast(Json, rec).items() if k not in rounds.TOKEN_KEYS}


def step_finishes(rnd: Json) -> int:
    """The round's step_finish events from its `events_start` (the trace keeps each event's type, not its usage)."""
    start = int(cast(Json, rnd["rm"]).get("events_start") or 0)
    off, n = 0, 0
    for ln in cast(list[str], rnd["events"]):
        n += off >= start and ln.startswith('{"type":"step_finish"')
        off += len(ln.encode()) + 1
    return n


def sc() -> scaffold.Scaffold:
    return scaffold.load("v22")


class Mismatch(AssertionError):
    pass


class Script:
    """A case's calls in order, consumed by the driver (the harness's side) and the scripted host (the session's)."""

    def __init__(self, case: Json):
        self.name = str(case["case"])
        self.ops: list[Op] = case["ops"]
        self.texts: list[str] = case["texts"]
        self.i = 0

    def fail(self, msg: str) -> NoReturn:
        raise Mismatch(f"{self.name}, call {self.i}: {msg}")

    def next(self, *kinds: str) -> Op:
        if self.i >= len(self.ops):
            self.fail(f"the package went on ({' or '.join(kinds)}) after the trace's last call")
        op = self.ops[self.i]
        if kinds and op[0] not in kinds:
            self.fail(f"the trace has {op[:4]!r} here, the package made a {' or '.join(kinds)} call")
        self.i += 1
        return op

    def text(self, tid: int | None) -> str | None:
        return None if tid is None else self.texts[tid]

    def same(self, what: str, got: object, want: object) -> None:
        if got != want:
            self.fail(f"{what}: the package has {str(got)[:300]!r}, the trace {str(want)[:300]!r}")


class ScriptHost:
    """`watches.Host` and `watches.OutlineRules` answering from the trace, checking each call's arguments."""

    def __init__(self, script: Script):
        self.s = script

    def _call(self, method: str) -> Op:
        op = self.s.next("h")
        self.s.same("host call", method, op[1])
        return op

    def read(self, root: watches.Root, rel: str, limit: int | None = None) -> str | None:
        op = self._call("read")
        self.s.same("read", [root, rel, limit], op[2:5])
        return self.s.text(op[5])

    def exists(self, root: watches.Root, rel: str) -> bool:
        op = self._call("exists")
        self.s.same("exists", [root, rel], op[2:4])
        return bool(op[4])

    def write(self, root: watches.Root, rel: str, text: str) -> None:
        op = self._call("write")
        self.s.same("write", [root, rel, text], [op[2], op[3], self.s.text(op[4])])

    def changed(self, targets: Sequence[str]) -> bool:
        op = self._call("changed")
        self.s.same("changed", list(targets), op[2])
        return bool(op[3])

    def is_edit(self, command: str) -> bool:
        op = self._call("is_edit")
        self.s.same("is_edit", command, self.s.text(op[2]))
        return bool(op[3])

    def model_time_s(self, events: Path, start: int, now: float) -> float:
        op = self._call("model_time_s")
        self.s.same("model_time_s", [start, now], op[2:4])
        return float(op[4])

    def now(self) -> float:
        return float(self._call("now")[2])

    def over_size(self, text: str) -> bool:
        op = self._call("over_size")
        self.s.same("over_size", text, self.s.text(op[2]))
        return bool(op[3])

    def sorry_in_data(self, text: str) -> bool:
        op = self._call("sorry_in_data")
        self.s.same("sorry_in_data", text, self.s.text(op[2]))
        return bool(op[3])


class Events:
    """The events file as the trace says it was at each call: the reduced lines padded to their lengths."""

    def __init__(self, path: Path, lines: list[list[Any]]):
        self.path = path
        parts: list[bytes] = []
        for text, n in lines:
            b = str(text).encode()
            parts.append(b + b" " * (int(n) - len(b)) + b"\n")
        self.data = b"".join(parts)
        self.size = 0
        path.write_bytes(b"")

    def set(self, size: int) -> None:
        if size > self.size:
            with open(self.path, "ab") as fh:
                fh.write(self.data[self.size : size])
        elif size < self.size:
            with open(self.path, "r+b") as fh:
                fh.truncate(size)
        self.size = size


class FakeLoop:
    """The harness's loop watch: its polls are the trace's; the segment reads and sets these fields."""

    def __init__(self, signature: str | None, hit_at: int, repeats: int, steps: int):
        self.signature, self.hit_at, self.repeats, self.steps = signature, hit_at, repeats, steps


Snap = tuple[list[tuple[object, Json]], dict[str, bytes | None]]


class World:
    """What a poll may change, saved and restored in place as the research replay did: the watches' and the session's
    attributes (containers copied, the tracked objects kept as themselves) and the watches' state files."""

    def __init__(self, ts: session.TaskSession, raw: Path, objs: Sequence[object | None]):
        self.ts, self.raw = ts, raw
        out: list[object] = []
        seen: set[int] = set()
        stack: list[object | None] = list(objs)
        while stack:
            o = stack.pop()
            if o is None or id(o) in seen:
                continue
            seen.add(id(o))
            out.append(o)
            for k in ("inner", "watches"):
                v: object = getattr(o, k, None)
                stack += cast(list[object | None], v) if isinstance(v, list) else [v]
        for o in (ts, ts.prompts, ts.false_watch, ts.reread_watch):
            if o is not None and id(o) not in seen:
                seen.add(id(o))
                out.append(o)
        self.objs = out

    def _memo(self) -> dict[int, Any]:
        return {id(o): o for o in self.objs}

    @staticmethod
    def _copy(v: object, memo: dict[int, Any]) -> object:
        if isinstance(v, dict | list | set | tuple):
            return cast(object, copy.deepcopy(cast(Any, v), memo))
        return v

    def save(self) -> Snap:
        memo = self._memo()
        objs = [(o, {k: self._copy(v, memo) for k, v in vars(o).items()}) for o in self.objs]
        files = {n: (self.raw / n).read_bytes() if (self.raw / n).exists() else None for n in watches.STATE_FILES}
        return objs, files

    def load(self, snap: Snap) -> None:
        objs, files = snap
        memo = self._memo()
        for o, d in objs:
            vars(o).clear()
            vars(o).update({k: self._copy(v, memo) for k, v in d.items()})
        for n, b in files.items():
            if b is None:
                (self.raw / n).unlink(missing_ok=True)
            else:
                (self.raw / n).write_bytes(b)


def state_files(raw: Path) -> Json:
    out: Json = {}
    for name in watches.STATE_FILES:
        f = raw / name
        if f.exists():
            rec = steady(json.loads(f.read_text()))
            if name == watches.FALSE_STATE and isinstance(rec.get("fired"), dict):
                fired = cast(Json, rec["fired"])
                rec["fired"] = {k: v for k, v in fired.items() if k != "model_min_after_claim"}
            out[name] = rec
    return out


def _prompt(ts: session.TaskSession, which: str) -> str:
    match which:
        case "first_edit":
            return ts.prompts.first_edit.text
        case "loop":
            return ts.prompts.loop
        case "resume":
            return ts.prompts.resume.text
        case "resume_gateway":
            return prompts.resume(ts.plan.sc, "gateway_error").text
        case _:
            raise Mismatch(f"the trace reads a prompt this package does not have: {which}")


def replay_session(case: Json, tmp: Path) -> Json:
    """Drive the package through a task's recorded calls (module docstring); returns its final state files."""
    s = Script(case)
    host = ScriptHost(s)
    raw = tmp / "raw"
    raw.mkdir(parents=True)
    ev = Events(raw / "events.jsonl", case["events"])
    ts: session.TaskSession | None = None
    watch: watches.FirstEditWatch | None = None
    snaps: dict[int, Snap] = {}

    def need_ts() -> session.TaskSession:
        if ts is None:
            s.fail("a call before the session was made")
        return ts

    def fake_run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        s.next("r")
        t = need_ts()
        gate: Any = kw.get("nudge")
        loop = cast(FakeLoop | None, kw.get("loop"))
        world = World(t, raw_, [gate, loop])
        while True:
            op = s.next("e", "S", "L", "p", "n", "lp", "ln", "R")
            match op[0]:
                case "e":
                    ev.set(int(op[1]))
                case "S":
                    snaps[int(op[1])] = world.save()
                case "L":
                    world.load(snaps[int(op[1])])
                case "p":
                    got = bool(gate.poll())
                    s.same("poll", got, s.next("=")[1])
                case "n":
                    got = bool(gate.near)
                    s.same("near", got, s.next("=")[1])
                case "lp" | "ln":
                    pass  # the harness's loop watch: not this package's
                case "R":  # the segment as the harness's runner returned it
                    if loop is not None and op[2] is not None:
                        for k, v in cast(Json, op[2]).items():
                            setattr(loop, k, v)
                    return cast(Json, copy.deepcopy(op[1]))
                case _:
                    raise Mismatch(f"{s.name}: an unknown call {op[0]!r} in a segment")

    while s.i < len(s.ops):
        op = s.next()
        match op[0]:
            case "e":
                ev.set(int(op[1]))
            case "s":
                a = cast(Json, op[1])
                plan = session.plan(
                    sc(),
                    role=a["role"],
                    slug=a["slug"],
                    claim_exit=bool(a["claim_exit"]),
                    seed_text=s.text(a["seed"]),
                    thinking_budget=None,
                )
                ts = session.TaskSession(plan, raw, host, rules=host, log=lambda m: None)
            case "w":
                watch = need_ts().first_edit_watcher(raw / "events.jsonl", int(op[1]))
            case "a":
                if watch is None:
                    s.fail("again() before a watch")
                got = watch.again()
                want = s.next("=")
                s.same("again", [got, watch.step, watch.steps], want[1:4])
            case "g":
                has_nudge, la, keys = bool(op[1]), cast(Json | None, op[2]), cast(list[str], op[3])
                loop = FakeLoop(**la) if la is not None else None
                kw: Json = dict.fromkeys(keys, 1e9)
                run: Callable[..., Json] = need_ts().segment(fake_run)
                seg = run([], raw, 1e9, nudge=watch if has_nudge else None, loop=loop, **kw)
                s.same("segment", steady(seg), steady(s.next("G")[1]))
            case "P":
                s.same(f"prompt {op[1]}", _prompt(need_ts(), str(op[1])), s.text(op[2]))
            case _:
                raise Mismatch(f"{s.name}, call {s.i}: the trace has {op[:3]!r} here, the package made no such call")
    files = state_files(raw)
    s.same("final state files", files, case["files"])
    return files


def session_counts(doc: Json) -> Json:
    """What the summary holds of the sessions trace."""
    ops: Counter[str] = Counter()
    fires: Counter[str] = Counter()
    roles: Counter[str] = Counter()
    for c in doc["cases"]:
        roles[str(c["case"]).rsplit("-", 1)[0]] += 1
        ops.update(str(o[0]) if o[0] != "h" else f"h.{o[1]}" for o in c["ops"])
        fires.update(str(f["fired"]) for f in c["fires"] if f["fired"])
    return {
        "tasks": dict(sorted(roles.items())),
        "calls": sum(ops.values()),
        "polls": ops["p"],
        "segments": ops["g"],
        "sessions": ops["s"],
        "prompts_read": ops["P"],
        "host_calls": sum(v for k, v in ops.items() if k.startswith("h.")),
        "fires": dict(sorted(fires.items())),
    }


# ----------------------------------------------------------------------------- rounds


class ScriptRoundHost:
    """`rounds.RoundHost` answering from a recorded call list, checking the argument the trace keeps."""

    def __init__(self, name: str, calls: list[Op]):
        self.name, self.calls, self.i = name, calls, 0

    def _call(self, method: str, arg: object) -> Any:
        if self.i >= len(self.calls):
            raise Mismatch(f"{self.name}: a {method} call the trace does not hold")
        m, want, ans = self.calls[self.i]
        self.i += 1
        if m != method or want != arg:
            raise Mismatch(f"{self.name}: call {self.i}: {method}({arg!r}), the trace has {m}({want!r})")
        return ans

    def classify(self, raw: Path, rm: Json, outcome: str) -> Json:
        return cast(Json, self._call("classify", outcome))

    def behaviour(self, raw: Path, rm: Json, n: int) -> Json:
        return cast(Json, self._call("behaviour", n))

    def scan_lines(self, text: str) -> Json:
        return cast(Json, self._call("scan_lines", sha(text)))

    def error_count(self, log: str) -> int:
        return int(self._call("error_count", log.removeprefix("sha:")))

    def lean_errors(self, log: str, neg: bool) -> list[str]:
        return cast(list[str], self._call("lean_errors", [log.removeprefix("sha:"), neg]))

    def env_check_error(self, check: Json) -> bool:
        return bool(self._call("env_check_error", check.get("outcome")))

    def model_s_from(self, raw: Path, rm: Json, start: int) -> float:
        raise Mismatch(f"{self.name}: a recorded round of a scaffold before v29 never asks for a retry's own minutes")

    def now(self) -> float:
        return 0.0

    def done(self) -> None:
        if self.i != len(self.calls):
            raise Mismatch(f"{self.name}: {len(self.calls) - self.i} recorded calls the package did not make")


def sha(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()[:16]


def round_dir(tmp: Path, rnd: Json) -> Path:
    """The round's raw folder: its events, round files and state files, the check's files as the check left them."""
    raw = tmp / f"round{rnd['round']}"
    raw.mkdir(parents=True)
    (raw / "events.jsonl").write_text("".join(f"{ln}\n" for ln in rnd["events"]))
    for name, v in cast(Json, rnd["files"]).items():
        (raw / name).write_text(v if isinstance(v, str) else json.dumps(v))
    n = int(rnd["round"])
    for name, to in rounds.ROUND_FILES:
        src = raw / to.format(n=n)
        if src.exists():
            (raw / name).write_bytes(src.read_bytes())
    return raw


def round_plan(c: Json) -> rounds.RoundPlan:
    p = cast(Json, c["plan"])
    return rounds.RoundPlan(
        fix_rounds=p["fix_rounds"],
        base=p["base"],
        fix_steps=p["fix_steps"],
        fix_minutes=p["fix_minutes"],
        infra_retry=p["infra_retry"],
    )


def facts(c: Json) -> rounds.TaskFacts:
    f = cast(Json, c["facts"])
    return rounds.TaskFacts(
        role=c["role"], slug=f["slug"], preamble=f["preamble"], offered_imports=f["offered_imports"], repair=f["repair"]
    )


def replay_round(c: Json, rnd: Json, tmp: Path) -> None:
    """One round: the verdict and the fix message (or none) as research's."""
    name = f"{c['case']} round {rnd['round']}"
    raw = round_dir(tmp, rnd)
    n = int(rnd["round"])
    vh = ScriptRoundHost(f"{name} verdict", rnd["verdict"]["calls"])
    try:
        got: list[Any] = [
            "ok",
            rounds.verdict(raw, rnd["rm"], rnd["files"][f"check.round{n}.json"], n, sc(), vh).record(),
        ]
    except rounds.Pause as e:
        got = ["Pause", str(e)]
    want = rnd["verdict"]["expect"]
    if got[0] == "ok":
        rec = cast(Json, got[1])
        tokens = {k: rec.get(k) for k in rounds.TOKEN_KEYS}
        if tokens != {"completion_tokens": 0, "prompt_tokens": 0, "steps_without_usage": step_finishes(rnd)}:
            raise Mismatch(f"{name}: token counts {tokens}, {step_finishes(rnd)} steps without usage in the trace")
        got = ["ok", unadded(rec)]
    if steady(got) != steady(want):
        raise Mismatch(f"{name}: verdict {json.dumps(steady(got))[:1500]}\nresearch {json.dumps(steady(want))[:1500]}")
    vh.done()
    restart = (raw / rounds.RESTART).exists()
    if restart != rnd["verdict"]["restart"]:
        raise Mismatch(f"{name}: context restart marker {restart}, research {rnd['verdict']['restart']}")
    fh = ScriptRoundHost(f"{name} feedback", rnd["feedback"]["calls"])
    msg = rounds.feedback(raw, rnd["feedback"]["record"], n, sc(), round_plan(c), facts(c), fh)
    text = msg.text if msg is not None else None
    if ["ok", text] != rnd["feedback"]["expect"]:
        raise Mismatch(f"{name}: fix message {text!r:.600}\nresearch {rnd['feedback']['expect']!r:.600}")
    fh.done()


def replay_final(c: Json) -> None:
    f = cast(Json, c["final"])
    st = copy.deepcopy(cast(Json, f["st"]))
    h = ScriptRoundHost(f"{c['case']} final", f["calls"])
    rounds.mark_no_progress(st, round_plan(c))
    rounds.unscore_check_error(st, c["role"], f["check"], h)
    h.done()
    if st.get("final") != f["expect"]:
        raise Mismatch(f"{c['case']}: final {st.get('final')}, research {f['expect']}")


def rounds_counts(doc: Json) -> Json:
    rs = [r for c in doc["cases"] for r in c["rounds"]]
    fixes = sum(1 for r in rs if r["feedback"]["expect"][1] is not None)
    unscored = Counter(str(r["verdict"]["expect"][1].get("unscored")) for r in rs if r["verdict"]["expect"][0] == "ok")
    return {
        "tasks": len(doc["cases"]),
        "rounds": len(rs),
        "fix_messages": fixes,
        "stops": len(rs) - fixes,
        "unscored": dict(sorted(unscored.items())),
    }
