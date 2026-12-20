# SPDX-License-Identifier: Apache-2.0
"""Round 1's watches: what a session's events and files say while the model works, and when to step in.

The harness runs the model's session in segments and polls a watch while a segment runs (`poll()`, every few seconds;
faster once `near` is true). A poll that returns True stops the segment between two steps (or `GRACE` steps later, in
the middle of one); the harness then resumes the session with the message the watch set in the session's `Prompts`.

- `DropWatch` (hole and in-place tasks): the first-edit nudge, the progress nudge and the drop switch.
- `OutlineWatch` (the outline task): the plan nudge, the outline nudge, the write nudge again, the churn guard, and
  the round's end at the first `p2m-check` that passes as an outline (`check_green`).
- `FalseClaimWatch` (hole tasks): the claimed-false exit.
- `RereadWatch` (every task): the re-read nudge, sent in the loop message's place.
- `Gate`: the first-edit watch plus the other watches, as the one watch the harness polls.

Every watch keeps its state in a JSON file in the task's evidence folder, in the same format as the research runtime's,
so a resumed round goes on where it stopped (on either runtime). The texts are `prompts.py`'s; the numbers are the
scaffold's; RULES.md (part "Runtime") gives the reasons. What a watch reads of the model's tree and HOME, and the
harness's own helpers, come through `Host`.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, assert_never, cast

from prove2me_agent.runtime import lean_text, prompts
from prove2me_agent.runtime.prompts import Message
from prove2me_agent.runtime.scaffold import ClaimNotes, Scaffold

Root = Literal["tree", "home"]
Reason = Literal[
    "first_edit", "no_progress", "context_drop", "plan", "write_again", "churn", "outline_green", "green_moved"
]

GRACE = 2  # steps after a watch is due before it stops a step in the middle (the harness's first-edit grace)
STAMP = "%Y-%m-%dT%H:%M:%S%z"
NOTES = "NOTES.md"
PLAN_FILE = "PLAN.md"
READ_LIMIT = 1 << 20  # what the false-claim and outline watches read of a file
CLAIM_MIN = 20  # characters of the reason after `FALSE:`
CEX_MIN = 10  # characters of the counterexample
CLAIM_LINES = 40  # the COUNTEREXAMPLE line within the note's first lines
CLAIM_MAX = 1500  # what the evidence keeps of the claim and the counterexample
CHECK_DIR = ".lake/p2m-check"  # p2m-check's record of its last build per module: <module>.sha, <module>.rc
SOL = "Solutions/Sol_"
WRITE_TOOLS = ("edit", "write", "patch", "apply_patch", "multiedit")

# the state files, in the task's evidence folder (the research runtime's names and formats)
PROGRESS_STATE = "progress_watch.json"
PROGRESS_FIRED = "progress_nudge.json"
DROP_STATE = "drop_watch.json"
DROP_FIRED = "drop_switch.json"
PLAN_STATE = "plan_watch.json"
PLAN_FIRED = "plan_nudge.json"
OUTLINE_STATE = "outline_watch.json"
GREEN = "outline_green.json"
FALSE_STATE = "false_exit.json"
STATE_FILES = (
    OUTLINE_STATE,
    GREEN,
    PLAN_STATE,
    PLAN_FIRED,
    PROGRESS_STATE,
    PROGRESS_FIRED,
    DROP_STATE,
    DROP_FIRED,
    FALSE_STATE,
)

_STEP_TS = re.compile(rb'^\{"type":"(step_start|step_finish)","timestamp":(\d+)', re.M)
_PROMPT_TOKENS = re.compile(rb'"tokens":\{"input":(\d+),"output":\d+,"reasoning":\d+,"cache":\{"read":(\d+)')
_SORRY = re.compile(r"(?<![\w.'])sorry(?![\w'])")
_FALSE_LINE = re.compile(r"^\s*(?:\*\*)?FALSE(?:\*\*)?\s*:(?:\*\*)?\s*(.*?)\s*$")
_CEX_LINE = re.compile(r"^\s*(?:\*\*)?COUNTEREXAMPLE(?:\*\*)?\s*:(?:\*\*)?\s*(.*?)\s*$")
_HEDGE = re.compile(
    r"\?|\b(?:probably|maybe|perhaps|possibly|presumably|likely|might|seems?|apparently|i think|"
    r"i believe|i suspect|not sure|unsure|unverified|not verified|to be (?:verified|checked|confirmed)|"
    r"needs? (?:checking|to be checked|verification|to be verified)|should be checked|double[- ]check|"
    r"candidate|tentative(?:ly)?)\b",
    re.I,
)
_CAT = re.compile(r"^\s*cat\s+(['\"]?)([^\s|;&<>'\"]+)\1\s*$")
_WOULD_BE = re.compile(r"would be: ([^\n]*)")
_GREEN_VERDICT = re.compile(r"refused \(sorry ×(\d+)\)")
_BUILD_OK = re.compile(r"^build: ok\b", re.M)
_CHECK_HEAD = re.compile(r"^p2m-check (?:\S*/)?(Solutions/Sol_\S+\.lean)\b", re.M)
# a shell command that runs Lean: lake, lean or p2m-check, also behind `timeout`, `env` and the like
_LEAN_CMD = re.compile(
    r"(?:^|[;&|(`\n]\s*|\b(?:timeout\s+[-\w.]+|env|nice|time|exec|command)\s+)(?:\w+=\S*\s+)*(?:\S*/)?"
    r"(?:lake|lean|p2m-check)(?=\s|$|[;&|)`])"
)

Json = dict[str, Any]


class Host(Protocol):
    """What the watches need from the session's host: the model's tree and HOME (read without following links, as the
    harness's `safefs` does), whether a target file differs from the task's base, and two of the harness's helpers."""

    def read(self, root: Root, rel: str, limit: int | None = None) -> str | None:
        """The file's text, None when it is absent or unreadable."""
        ...

    def exists(self, root: Root, rel: str) -> bool: ...

    def write(self, root: Root, rel: str, text: str) -> None: ...

    def changed(self, targets: Sequence[str]) -> bool:
        """A target differs from the task's base (True when that cannot be told: never nudge on a doubt)."""
        ...

    def is_edit(self, command: str) -> bool:
        """A shell command that writes files (the harness's loop guard's rule)."""
        ...

    def model_time_s(self, events: Path, start: int, now: float) -> float:
        """The model's own time in the events from byte `start`, a step still open counted up to `now`."""
        ...

    def now(self) -> float: ...


class OutlineRules(Protocol):
    """The outline check's rules the green finish needs (the check's own module holds them)."""

    def over_size(self, text: str) -> bool:
        """The outline is over its line or hole limits."""
        ...

    def sorry_in_data(self, text: str) -> bool:
        """A data declaration (a `def`, a `structure`, ...) has a `sorry` in it."""
        ...


@dataclass
class Prompts:
    """The texts the harness sends when it resumes the session: after an interruption, after a watch's stop (a watch
    swaps `first_edit`), and after the loop watch's stop (`loop`, a template the harness fills with the command's
    signature and count; the re-read nudge swaps it for one message)."""

    resume: Message
    first_edit: Message
    loop: str


@dataclass(frozen=True, kw_only=True)
class Texts:
    """What a watch renders its messages with."""

    sc: Scaffold
    slug: str


def stamp(clock: float) -> str:
    return time.strftime(STAMP, time.localtime(clock))


def _load(path: Path) -> Json:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return cast(Json, doc) if isinstance(doc, dict) else {}


def _save(path: Path, doc: Json) -> None:
    path.write_text(json.dumps(doc) + "\n")


def sorry_lines(text: str) -> list[int]:
    """The lines (1-based) of the `sorry`s in the code of a Lean file (not in comments or strings)."""
    code = lean_text.code_mask(text, literals=True)
    return [code.count("\n", 0, m.start()) + 1 for m in _SORRY.finditer(code)]


def code_of(text: str) -> str:
    """A Lean file's code for comparison: comments blanked, whitespace runs collapsed."""
    return " ".join(lean_text.blank_comments(text).split())


def prompt_tokens(line: bytes) -> int | None:
    """The prompt size of a step from its step_finish event (input plus cache-read tokens), or None."""
    m = _PROMPT_TOKENS.search(line)
    return int(m.group(1)) + int(m.group(2)) if m else None


def _d(x: object) -> Json:
    """A JSON object of an event, or {} for anything else."""
    return cast(Json, x) if isinstance(x, dict) else {}


def turn_tokens(ev: Json) -> int:
    """A step_finish event's completion tokens (output plus reasoning), 0 when it has none."""
    t = _d(_d(ev.get("part")).get("tokens") or ev.get("tokens"))
    try:
        return int(t.get("output") or 0) + int(t.get("reasoning") or 0)
    except (TypeError, ValueError):
        return 0


def step_usage(ev: Json) -> tuple[int, int] | None:
    """A step_finish event's usage as the endpoint reported it: (completion tokens, output plus reasoning, as
    `turn_tokens` counts them; prompt tokens, input plus cache read and write, as the harness's steps.jsonl counts
    them). None when the step reports none: no token counts, a count that is no number, or every count 0 (a request
    that was answered always has a prompt, so all zeros means the endpoint sent no usage)."""
    t = _d(_d(ev.get("part")).get("tokens") or ev.get("tokens"))
    cache = _d(t.get("cache"))
    try:
        out = int(t.get("output") or 0) + int(t.get("reasoning") or 0)
        prompt = int(t.get("input") or 0) + int(cache.get("read") or 0) + int(cache.get("write") or 0)
    except (TypeError, ValueError):
        return None
    return (out, prompt) if out or prompt else None


def _tool(ev: Json) -> tuple[str, Json, str]:
    """(tool, input, output) of a tool_use event; ("", {}, "") when it is not one."""
    part = _d(ev.get("part"))
    st = _d(part.get("state"))
    out = st.get("output")
    return str(part.get("tool") or ""), _d(st.get("input")), out if isinstance(out, str) else ""


def _path(inp: Json) -> str:
    return str(inp.get("filePath") or inp.get("path") or inp.get("file_path") or "")


def runs_lean(command: str) -> bool:
    return bool(command and _LEAN_CMD.search(command))


def green_of(out: str, sol: str | None = None) -> int | None:
    """N when a tool output is p2m-check's on the solution file (`sol` when given) with `build: ok` and its last
    verdict `refused (sorry ×N)` and nothing else: the outline compiles with N holes. None otherwise."""
    if not out or not _BUILD_OK.search(out):
        return None
    heads = _CHECK_HEAD.findall(out)
    if not heads or (sol is not None and heads[-1] != sol):
        return None
    said = _WOULD_BE.findall(out)
    m = _GREEN_VERDICT.fullmatch(said[-1].strip()) if said else None
    return int(m.group(1)) if m else None


def module_of(sol: str) -> str:
    return sol[: -len(".lean")].replace("/", ".") if sol.endswith(".lean") else sol.replace("/", ".")


def _parse(line: bytes) -> Json | None:
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    return cast(Json, ev) if isinstance(ev, dict) else None


# ----------------------------------------------------------------------------- the first-edit watch


class FirstEditWatch:
    """The events of round 1 from the file's start: `poll` is True at the first moment after `step` finished steps
    with no target changed, when no step is open (the last event is a step_finish), or `GRACE` steps later. The
    harness's own first-edit watch, which the task's watches extend."""

    def __init__(self, events: Path, step: int, targets: Sequence[str], host: Host):
        self.events, self.step, self.targets, self.host = events, step, list(targets), host
        self.grace = GRACE
        self.offset: int = 0
        self.steps: int = 0
        self.last: bytes | None = None
        self.edited = False

    def changed(self) -> bool:
        return self.host.changed(self.targets)

    def read(self) -> None:
        try:
            with open(self.events, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
        except OSError:
            return
        end = data.rfind(b"\n") + 1
        self.offset += end
        for m in _STEP_TS.finditer(data[:end]):
            self.last = m.group(1)
            self.steps += m.group(1) == b"step_finish"

    @property
    def near(self) -> bool:
        return not self.edited and self.steps >= self.step

    def again(self) -> bool:
        """Asked after it fired: whether it may stop the round once more (for another reason)."""
        return False

    def poll(self) -> bool:
        if self.edited:
            return False
        self.read()
        if self.steps < self.step:
            return False
        if self.changed():
            self.edited = True
            return False
        return self.last == b"step_finish" or self.steps >= self.step + self.grace


# ----------------------------------------------------------------------------- hole and in-place tasks


class ProgressWatch(FirstEditWatch):
    """The first-edit nudge until the solution file changed; then the progress nudge when `stall` finished steps have
    passed since round 1 began or since the file's `sorry` count last fell, with `sorry`s left. Each fires at most
    once. State in progress_watch.json, so a resumed round 1 keeps it."""

    def __init__(
        self,
        events: Path,
        step: int,
        stall: int,
        *,
        raw: Path,
        host: Host,
        prompts_: Prompts,
        texts: Texts,
        targets: Sequence[str],
    ):
        super().__init__(events, step, targets, host)
        self.raw, self.prompts, self.texts, self.stall, self.sol = raw, prompts_, texts, stall, self.targets[0]
        self.state_file = raw / PROGRESS_STATE
        st = _load(self.state_file)
        self.holes: int | None = st.get("holes")
        self.last_drop: int = st.get("last_drop", 0)
        self.first_fired = bool(st.get("first_edit_fired"))
        self.progress_fired = bool(st.get("progress_fired")) or (raw / PROGRESS_FIRED).exists()
        self.reason: Reason | None = None

    def save(self) -> None:
        _save(
            self.state_file,
            {
                "holes": self.holes,
                "last_drop": self.last_drop,
                "first_edit_fired": self.first_fired,
                "progress_fired": self.progress_fired,
            },
        )

    def hole_count(self) -> int | None:
        text = self.host.read("tree", self.sol)
        return None if text is None else len(sorry_lines(text))

    def sample(self) -> None:
        k = self.hole_count()
        if k is None:
            return
        if self.holes is not None and k < self.holes:
            self.last_drop = self.steps
        if k != self.holes or not self.state_file.exists():
            self.holes = k
            self.save()

    def again(self) -> bool:
        return not self.progress_fired

    @property
    def near(self) -> bool:
        return super().near or (self.edited and self.steps >= self.last_drop + self.stall)

    def poll(self) -> bool:
        if not self.edited and self.first_fired:
            self.read()  # the first-edit nudge was sent: only watch for the edit now
            if self.steps >= self.step and self.changed():
                self.edited = True
        elif not self.edited:
            if super().poll():
                self.reason, self.first_fired = "first_edit", True
                self.save()
                return True
        else:
            self.read()
        self.sample()
        if self.progress_fired or not self.edited or not self.holes or self.steps < self.last_drop + self.stall:
            return False
        if self.last == b"step_finish" or self.steps >= self.last_drop + self.stall + self.grace:
            self.reason = "no_progress"
            self.prompts.first_edit = prompts.progress_nudge(
                self.texts.sc, self.texts.slug, self.steps - self.last_drop, self.holes
            )
            _save(
                self.raw / PROGRESS_FIRED,
                {
                    "fired": True,
                    "at_step": self.steps,
                    "last_drop_step": self.last_drop,
                    "holes": self.holes,
                    "stall": self.stall,
                    "at": stamp(self.host.now()),
                },
            )
            self.progress_fired = True
            self.save()
            return True
        return False


class DropWatch(ProgressWatch):
    """ProgressWatch plus one nudge at the first context drop: a step's prompt (input plus cache-read tokens) falls by
    more than `fall` from at least `min_tokens` (opencode compacted the session). State in drop_watch.json, so a
    resumed round 1 keeps it; drop_switch.json records the firing."""

    def __init__(
        self,
        events: Path,
        step: int,
        stall: int,
        *,
        min_tokens: int,
        fall: float,
        raw: Path,
        host: Host,
        prompts_: Prompts,
        texts: Texts,
        targets: Sequence[str],
    ):
        super().__init__(events, step, stall, raw=raw, host=host, prompts_=prompts_, texts=texts, targets=targets)
        self.min_tokens, self.fall = min_tokens, fall
        self.drop_file = raw / DROP_STATE
        st = _load(self.drop_file)
        self.tok_off = int(st.get("tok_off") or 0)
        self.prev: int | None = st.get("prev")
        self.drop_at: int | None = st.get("drop_at")
        self.drop_fired = bool(st.get("drop_fired"))
        self.tok_steps = int(st.get("tok_steps") or 0)

    def save_drop(self) -> None:
        _save(
            self.drop_file,
            {
                "tok_off": self.tok_off,
                "prev": self.prev,
                "drop_at": self.drop_at,
                "drop_fired": self.drop_fired,
                "tok_steps": self.tok_steps,
            },
        )

    def scan(self) -> None:
        try:
            with open(self.events, "rb") as fh:
                fh.seek(self.tok_off)
                data = fh.read()
        except OSError:
            return
        end = data.rfind(b"\n") + 1
        self.tok_off += end
        for line in data[:end].splitlines():
            if not line.startswith(b'{"type":"step_finish"'):
                continue
            self.tok_steps += 1
            cur = prompt_tokens(line)
            if cur is None:
                continue
            if (
                self.drop_at is None
                and self.prev is not None
                and self.prev >= self.min_tokens
                and cur < self.prev * (1 - self.fall)
            ):
                self.drop_at = self.tok_steps
            self.prev = cur
        self.save_drop()

    def again(self) -> bool:
        return super().again() or not self.drop_fired

    @property
    def near(self) -> bool:
        return super().near or (self.drop_at is not None and not self.drop_fired)

    def poll(self) -> bool:
        if super().poll():
            return True
        if self.drop_fired:
            return False
        self.scan()
        if self.drop_at is None or not (self.last == b"step_finish" or self.steps >= self.drop_at + self.grace):
            return False
        self.reason, self.drop_fired = "context_drop", True
        self.prompts.first_edit = prompts.drop_switch(self.texts.sc, self.texts.slug)
        _save(
            self.raw / DROP_FIRED,
            {
                "fired": True,
                "at_step": self.steps,
                "drop_at_step": self.drop_at,
                "prompt_tokens": self.prev,
                "at": stamp(self.host.now()),
            },
        )
        self.save_drop()
        return True


# ----------------------------------------------------------------------------- the outline task


class PlanWatch(FirstEditWatch):
    """The outline task's first phase: at `plan_step` finished steps without PLAN.md, the plan nudge; then the outline
    nudge at the first-edit step with the outline file unchanged (counted from the plan nudge when it fired). Each at
    most once. State in plan_watch.json, so a resumed round 1 keeps it."""

    def __init__(
        self,
        events: Path,
        step: int,
        plan_step: int,
        *,
        raw: Path,
        host: Host,
        prompts_: Prompts,
        texts: Texts,
        targets: Sequence[str],
    ):
        super().__init__(events, step, targets, host)
        self.raw, self.prompts, self.texts, self.plan_step = raw, prompts_, texts, plan_step
        self.first_edit_text = prompts_.first_edit
        self.state_file = raw / PLAN_STATE
        st = _load(self.state_file)
        self.plan_fired, self.plan_at = bool(st.get("plan_fired")), cast(int | None, st.get("plan_at"))
        self.plan_seen, self.first_fired = bool(st.get("plan_seen")), bool(st.get("first_edit_fired"))
        self.edited = bool(st.get("edited"))
        self.reason: Reason | None = None

    def planned(self) -> bool:
        return self.host.changed([PLAN_FILE])

    def save(self) -> None:
        _save(
            self.state_file,
            {
                "plan_fired": self.plan_fired,
                "plan_at": self.plan_at,
                "plan_seen": self.plan_seen,
                "first_edit_fired": self.first_fired,
                "edited": self.edited,
            },
        )

    @property
    def edit_step(self) -> int:
        return self.step + (self.plan_at or 0) if self.plan_fired else self.step

    @property
    def plan_done(self) -> bool:
        return self.plan_fired or self.plan_seen

    @property
    def near(self) -> bool:
        return (not self.plan_done and self.steps >= self.plan_step) or (
            not self.first_fired and not self.edited and self.steps >= self.edit_step
        )

    def again(self) -> bool:
        return not self.plan_done or not (self.first_fired or self.edited)

    def _due(self, at: int) -> bool:
        return self.last == b"step_finish" or self.steps >= at + self.grace

    def poll(self) -> bool:
        self.read()
        if not self.plan_done and self.steps >= self.plan_step:
            if self.planned():
                self.plan_seen = True
                self.save()
            elif self._due(self.plan_step):
                self.reason, self.plan_fired, self.plan_at = "plan", True, self.steps
                self.prompts.first_edit = prompts.plan_nudge(self.texts.sc, self.texts.slug)
                _save(
                    self.raw / PLAN_FIRED,
                    {"fired": True, "at_step": self.steps, "plan_step": self.plan_step, "at": stamp(self.host.now())},
                )
                self.save()
                return True
            else:
                return False
        if self.first_fired or self.edited or self.steps < self.edit_step:
            return False
        if self.changed():
            self.edited = True
            self.save()
            return False
        if self._due(self.edit_step):
            self.reason, self.first_fired = "first_edit", True
            self.prompts.first_edit = self.first_edit_text
            self.save()
            return True
        return False


@dataclass(frozen=True, kw_only=True)
class Finish:
    """The round's end at the first green outline check: the rules a file must still pass, and the seeded file's code
    (a file that is still the seed is no outline)."""

    max_holes: int
    rules: OutlineRules
    seed_code: str | None


def write_of(ev: Json, is_edit: Host) -> tuple[bool, bool, bool]:
    """(a write or edit, it may touch the solution file, it writes PLAN.md only) of a tool call. A shell command
    counts as a write when the host's `is_edit` says so; it may touch the solution file when it names one."""
    tool, inp, _ = _tool(ev)
    if tool in WRITE_TOOLS:
        p = _path(inp)
        return True, (SOL in p) if p else True, p.endswith(PLAN_FILE)
    cmd = str(inp.get("command") or "")
    if cmd and is_edit.is_edit(cmd):
        return True, "Sol_" in cmd, False
    return False, False, False


class OutlineWatch(PlanWatch):
    """The outline task's round 1: PlanWatch (the plan nudge and the outline nudge), then the outline nudge again every
    `every` steps until the outline file is first written, the churn guard (`turns` turns in a row of at least
    `tokens` completion tokens that only read: a firm write-now message, at most `max` times), and the round's end at
    the first green outline check (`finish`). The harness sends `prompts.first_edit` when `poll` is True and keeps the
    watch while `again()`; the session's segment turns the finish into the round's end. State in outline_watch.json
    (the firings, the next due step, whether the file was written), so a resumed round 1 keeps it; what the events say
    (the turns, the green check) is read again from their start."""

    def __init__(
        self,
        events: Path,
        step: int,
        plan_step: int,
        *,
        every: int,
        churn_turns: int,
        churn_tokens: int,
        churn_max: int,
        finish: Finish | None,
        raw: Path,
        host: Host,
        prompts_: Prompts,
        texts: Texts,
        targets: Sequence[str],
    ):
        super().__init__(events, step, plan_step, raw=raw, host=host, prompts_=prompts_, texts=texts, targets=targets)
        self.every: int | None = every or None
        self.churn_turns, self.churn_tokens, self.churn_max = churn_turns, churn_tokens, churn_max
        self.finish = finish
        self.sol = self.targets[0]
        self.v21_file = raw / OUTLINE_STATE
        st = _load(self.v21_file)
        self.wrote = bool(st.get("wrote"))
        self.next_due: int | None = st.get("next_due")
        self.quiet_until: int = int(st.get("quiet_until") or 0)
        self.churn_fired = int(st.get("churn_fired") or 0)
        self.log: list[Json] = list(st.get("log") or [])
        self.busy = False
        self.turns: list[bool] = []  # per finished step: a churn turn (long, only reads)
        self.green: Json | None = None  # {"holes", "step"}: the last green check with no write to the file since
        self.green_record: Json | None = None
        self.done = False  # the finish fired: the round ends; nothing more from this watch

    def save_v21(self) -> None:
        _save(
            self.v21_file,
            {
                "wrote": self.wrote,
                "next_due": self.next_due,
                "quiet_until": self.quiet_until,
                "churn_fired": self.churn_fired,
                "log": self.log,
            },
        )

    def read(self) -> None:
        try:
            with open(self.events, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
        except OSError:
            return
        end = data.rfind(b"\n") + 1
        self.offset += end
        for line in data[:end].splitlines():
            m = _STEP_TS.match(line)
            if m:
                self.last = m.group(1)
                if m.group(1) == b"step_start":
                    self.busy = False
                    continue
                self.steps += 1
                ev = _parse(line)
                tok = turn_tokens(ev) if ev is not None else 0
                self.turns.append(tok >= self.churn_tokens and not self.busy)
                self.busy = False
                continue
            if b'"tool_use"' not in line:
                continue
            ev = _parse(line)
            if ev is None:
                continue
            wr, sol, plan_only = write_of(ev, self.host)
            if (wr and not plan_only) or runs_lean(str(_tool(ev)[1].get("command") or "")):
                self.busy = True
            if wr and sol:
                self.green = None  # the file changed after the check: not that outline any more
            n = green_of(_tool(ev)[2], self.sol)
            if n is not None:
                self.green = {"holes": n, "step": self.steps + 1}

    @property
    def edit_step(self) -> int:
        # a plan nudge counts as the first nudge: the outline nudge comes `every` steps after it
        if self.every and self.plan_fired:
            return int(self.plan_at or 0) + self.every
        return super().edit_step

    def churn_run(self) -> int:
        k = 0
        for i in range(len(self.turns) - 1, self.quiet_until - 1, -1):
            if not self.turns[i]:
                break
            k += 1
        return k

    def churn_due(self) -> bool:
        k = self.churn_run()
        return bool(
            self.churn_turns
            and self.churn_fired < self.churn_max
            and self.steps >= self.plan_step
            and k >= self.churn_turns
            and (self.last == b"step_finish" or k >= self.churn_turns + GRACE)
        )

    def _fired(self, reason: Reason, text: Message | None = None) -> None:
        self.reason = reason
        if text is not None:
            self.prompts.first_edit = text
        self.quiet_until = self.steps
        self.log.append({"reason": reason, "at_step": self.steps, "at": stamp(self.host.now())})
        self.save_v21()

    def green_due(self) -> bool:
        return bool(
            self.finish
            and self.green is not None
            and (self.last == b"step_finish" or self.steps >= int(self.green["step"]) + GRACE)
        )

    def file_problem(self, text: str | None, holes: int, built: tuple[str | None, str | None]) -> str | None:
        """Why the solution file as it is now is not the green outline p2m-check reported (None: it is). `built`:
        p2m-check's record of its last build (the .sha file's text, the .rc file's text)."""
        fin = self.finish
        assert fin is not None
        if text is None:
            return "no file"
        sha, rc = (x.strip() if isinstance(x, str) else None for x in built)
        if not sha or sha != hashlib.sha256(text.encode()).hexdigest()[:16]:
            return "p2m-check's last build was of another version of the file"
        if rc != "0":
            return "p2m-check's last build did not succeed"
        n = len(sorry_lines(text))
        if n != holes or not 1 <= n <= fin.max_holes:
            return f"{n} `sorry`s now, {holes} at the check"
        if fin.rules.over_size(text):
            return "over the outline's size limits"
        if fin.seed_code is not None and code_of(text) == fin.seed_code:
            return "the seeded skeleton, unchanged"
        if fin.rules.sorry_in_data(text):
            return "a `sorry` in a data declaration"
        return None

    def check_green(self) -> bool:
        """The green check's file as it is now; True when the round may end."""
        assert self.green is not None
        mod = module_of(self.sol)
        why = self.file_problem(
            self.host.read("tree", self.sol, READ_LIMIT),
            int(self.green["holes"]),
            (
                self.host.read("tree", f"{CHECK_DIR}/{mod}.sha", READ_LIMIT),
                self.host.read("tree", f"{CHECK_DIR}/{mod}.rc", READ_LIMIT),
            ),
        )
        if why:
            self.log.append({"reason": "green_not_taken", "at_step": self.steps, "why": why})
            self.save_v21()
            self.green = None
            return False
        return True

    def still_green(self) -> bool:
        """After the segment stopped: the file the finish ended the round on is still the one p2m-check built. False:
        the green record is withdrawn and the watch goes on."""
        rec = self.green_record or {}
        self.green = {"holes": rec.get("holes"), "step": rec.get("check_step")}
        if self.check_green():
            self.green = None
            return True
        self.done, self.green_record, self.reason = False, None, "green_moved"
        (self.raw / GREEN).unlink(missing_ok=True)
        self.log.append({"reason": "green_moved", "at_step": self.steps})
        self.save_v21()
        return False

    def final_green(self) -> bool:
        """The segment ended on its own (the model's exit) before a poll saw the green check: the events read to their
        end and the check made now (the round ends either way; this gives it the finish's cap and report)."""
        if self.done or not self.finish:
            return False
        self.read()
        if self.green is None or not self.check_green():
            return False
        self._green_fire()
        return True

    def _green_fire(self) -> None:
        assert self.green is not None
        self.green_record = {
            "fired": True,
            "at_step": self.steps,
            "check_step": self.green["step"],
            "holes": self.green["holes"],
            "at": stamp(self.host.now()),
        }
        _save(self.raw / GREEN, self.green_record)
        self.done = True
        self._fired("outline_green")

    @property
    def near(self) -> bool:
        return (
            super().near
            or (self.finish is not None and self.green is not None)
            or bool(
                self.every
                and self.first_fired
                and not self.wrote
                and self.next_due is not None
                and self.steps >= self.next_due
            )
            or bool(self.churn_turns and self.churn_run() >= self.churn_turns)
        )

    def again(self) -> bool:
        if self.done:
            return False
        return (
            bool(self.finish)
            or super().again()
            or bool(self.every and not self.wrote)
            or self.churn_fired < self.churn_max
        )

    def poll(self) -> bool:
        if self.done:
            return False
        self.read()
        if self.green_due() and self.check_green():
            self._green_fire()
            return True
        was_first = self.first_fired
        if super().poll():  # the plan nudge or the outline nudge
            if self.reason == "first_edit" and not was_first and self.every:
                self.next_due = self.steps + self.every
            assert self.reason is not None
            self._fired(self.reason)
            return True
        if self.edited and not self.wrote:  # the file was written before the outline nudge
            self.wrote = True
            self.save_v21()
        if (
            self.every
            and self.first_fired
            and not self.wrote
            and self.next_due is not None
            and self.steps >= self.next_due
        ):
            if self.changed():
                self.wrote = True
                self.save_v21()
            elif self._due(self.next_due):
                self.next_due = self.steps + self.every
                self._fired("write_again", prompts.write_again(self.texts.sc, self.texts.slug, self.steps))
                return True
        if self.churn_due():
            self.churn_fired += 1
            self._fired("churn", prompts.churn(self.texts.sc, self.texts.slug, self.churn_run()))
            return True
        return False


# ----------------------------------------------------------------------------- the claimed-false exit


def parse_claim(notes: str | None) -> dict[str, str] | None:
    """{"claim", "counterexample"} when the note starts with the structured claim: the first line that is not empty
    and not a markdown heading is `FALSE: <why>` (at least CLAIM_MIN characters), and a line `COUNTEREXAMPLE: <values>`
    (at least CEX_MIN characters) follows within CLAIM_LINES lines. Free text never counts."""
    if not notes:
        return None
    lines = notes.splitlines()
    first = next((i for i, ln in enumerate(lines) if ln.strip() and not ln.lstrip().startswith("#")), None)
    if first is None:
        return None
    m = _FALSE_LINE.match(lines[first])
    if not m or len(m.group(1)) < CLAIM_MIN:
        return None
    for ln in lines[first + 1 : first + CLAIM_LINES]:
        c = _CEX_LINE.match(ln)
        if c and len(c.group(1)) >= CEX_MIN:
            return {"claim": m.group(1)[:CLAIM_MAX], "counterexample": c.group(1)[:CLAIM_MAX]}
    return None


_VERDICT_FALSE = re.compile(
    r"(?i)\bverdict\b[^:\n]{0,40}:\s*(?:\*\*|__)?\s*FALSE\b(?:\*\*|__)?\s*[.:;,—-]*\s*(.*?)\s*$"
)


_VERDICT_ANY = re.compile(r"(?i)^(.*?)\bverdict\b([^:\n]{0,40}):\s*(?:\*\*|__)?\s*([A-Za-z]+)")
# a verdict line about an earlier verdict, not the note's current one
_STALE_VERDICT = re.compile(r"(?i)\b(?:previous|earlier|old|former|initial|first|was|withdrawn|retracted|superseded)\b")


def _current_verdict(lines: list[str]) -> tuple[int, str] | None:
    """(line, word upper-cased) of the note's last verdict line that is not about an earlier verdict, or None."""
    out: tuple[int, str] | None = None
    for i, ln in enumerate(lines):
        v = _VERDICT_ANY.search(ln)
        if v and not _STALE_VERDICT.search(v.group(1) + v.group(2)):
            out = (i, v.group(3).upper())
    return out


def parse_claim_anywhere(notes: str | None) -> dict[str, str] | None:
    """v23 (`false_claim_notes: anywhere`): {"claim", "counterexample"} when any line of the note is `FALSE: <why>` (at
    least CLAIM_MIN characters, markdown bold allowed) or a verdict line `Verdict: FALSE ...`, so a claim survives a
    note rewritten after a compaction (a heading or a summary above it). The counterexample is the first
    `COUNTEREXAMPLE:` line anywhere, or empty (the watch needs the negation file in the tree anyway). The structured
    claim first, then the verdict line. A note whose current verdict line (the last one not about an earlier
    verdict: "Previous verdict: ...") says anything but FALSE claims nothing: the model withdrew it."""
    if not notes:
        return None
    lines = notes.splitlines()
    cur = _current_verdict(lines)
    if cur is not None and cur[1] != "FALSE":
        return None
    cex = ""
    for ln in lines:
        c = _CEX_LINE.match(ln)
        if c and len(c.group(1)) >= CEX_MIN:
            cex = c.group(1)[:CLAIM_MAX]
            break
    for ln in lines:
        m = _FALSE_LINE.match(ln)
        if m and len(m.group(1)) >= CLAIM_MIN:
            return {"claim": m.group(1)[:CLAIM_MAX], "counterexample": cex}
    for i, ln in enumerate(lines):
        v = _VERDICT_FALSE.search(ln)
        if v and cur is not None and i == cur[0]:
            rest = v.group(1) or next((x.strip() for x in lines[i + 1 : i + 4] if x.strip()), "")
            return {"claim": ("FALSE. " + rest).strip()[:CLAIM_MAX], "counterexample": cex}
    return None


def claim_reader(notes: ClaimNotes) -> Callable[[str | None], dict[str, str] | None]:
    """The scaffold's reading of NOTES.md for a claim that the step is false (`false_claim_notes`)."""
    match notes:
        case "first_line":
            return parse_claim
        case "anywhere":
            return parse_claim_anywhere
        case _:
            assert_never(notes)


def hedges(claim: dict[str, str]) -> list[str]:
    """The hedges in a claim's two lines (`?`, "probably", "needs checking", ...), lower-cased, in order."""
    text = f"{claim.get('claim') or ''}\n{claim.get('counterexample') or ''}"
    return list(dict.fromkeys(m.group(0).lower() for m in _HEDGE.finditer(text)))


class FalseClaimWatch:
    """A hole task's claim that its step is false: NOTES.md's structured claim (`parse_claim`, not hedged) and the
    negation file in the tree, both present. From the step it first sees both, the model has `steps` steps and
    `minutes` model minutes (v28: `tokens` completion tokens, counted by `count` from the claim's offset); then `poll`
    is True (at a step's end, or GRACE steps later) and the session's segment ends the session. A claim deleted
    before then stops the clock; a new one starts it again. State in false_exit.json, so a resumed session keeps the
    clock; it fires at most once per task."""

    def __init__(
        self,
        raw: Path,
        events: Path,
        neg: str | None,
        steps: int,
        minutes: float,
        host: Host,
        read: Callable[[str | None], dict[str, str] | None] = parse_claim,
        tokens: int | None = None,
        count: Callable[[int], int] | None = None,
    ):
        self.raw, self.events, self.neg, self.host = raw, events, neg, host
        self.max_tokens, self.count = tokens, count
        if tokens is not None and count is None:
            raise ValueError("a false-claim exit counted in tokens needs the token count")
        self.read_claim = read  # parse_claim, or v23's parse_claim_anywhere (`claim_reader`)
        self.max_steps, self.max_s = int(steps), float(minutes) * 60
        self._hedged_seen: list[str] | None = None
        st = _load(raw / FALSE_STATE)
        self.offset, self.steps = int(st.get("offset") or 0), int(st.get("steps") or 0)
        self.last: bytes | None = None
        self.seen: Json | None = st.get("seen")
        self.fired: Json | None = st.get("fired")
        self.history: list[Json] = list(st.get("history") or [])
        self.checked_at = -1

    def save(self) -> None:
        (self.raw / FALSE_STATE).write_text(
            json.dumps(
                {
                    "offset": self.offset,
                    "steps": self.steps,
                    "seen": self.seen,
                    "fired": self.fired,
                    "history": self.history,
                    "limits": {
                        "steps": self.max_steps,
                        "minutes": self.max_s / 60,
                        **({"tokens": self.max_tokens} if self.max_tokens is not None else {}),
                    },
                },
                ensure_ascii=False,
                indent=1,
            )
            + "\n"
        )

    def read(self) -> None:
        try:
            if self.events.stat().st_size < self.offset:  # a fresh start emptied the events: so is the clock
                self.offset, self.steps, self.seen, self.checked_at = 0, 0, None, -1
            with open(self.events, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
        except OSError:
            return
        end = data.rfind(b"\n") + 1
        self.offset += end
        for m in _STEP_TS.finditer(data[:end]):
            self.last = m.group(1)
            self.steps += m.group(1) == b"step_finish"

    def claim(self) -> dict[str, str] | None:
        c = self.read_claim(self.host.read("home", NOTES, READ_LIMIT))
        if not c:
            return None
        hd = hedges(c)
        if hd:
            if hd != self._hedged_seen:
                self._hedged_seen = hd
                self.history.append({"event": "hedged", "step": self.steps, "hedges": hd[:6]})
                self.save()
            return None
        try:
            if not (bool(self.neg) and self.host.exists("tree", self.neg or "")):
                return None  # the claim needs its negation written (an attempt at the disproof)
        except (OSError, ValueError):
            return None
        return c

    @property
    def near(self) -> bool:
        return self.seen is not None and not self.fired

    def model_s(self) -> float:
        assert self.seen is not None
        return self.host.model_time_s(self.events, int(self.seen["offset"]), self.host.now())

    def due(self) -> bool:
        if self.seen is None:
            return False
        if self.steps - int(self.seen["step"]) >= self.max_steps:
            return True
        if self.max_tokens is not None:  # v28: the claim's budget in completion tokens
            return self.tokens() >= self.max_tokens
        return self.model_s() >= self.max_s

    def tokens(self) -> int:
        assert self.seen is not None and self.count is not None
        return self.count(int(self.seen["offset"]))

    def poll(self) -> bool:
        if self.fired:
            return False
        self.read()
        if self.steps != self.checked_at:  # the files are read once per finished step
            self.checked_at = self.steps
            c = self.claim()
            at = stamp(self.host.now())
            if c and self.seen is None:
                self.seen = {"step": self.steps, "offset": self.offset, "at": at, **c}
                self.history.append({"event": "claimed", "step": self.steps, "at": at})
                self.save()
            elif c is None and self.seen is not None:
                self.history.append({"event": "withdrawn", "step": self.steps, "at": at})
                self.seen = None
                self.save()
            elif (
                c
                and self.seen is not None
                and (c["claim"], c["counterexample"]) != (self.seen["claim"], self.seen["counterexample"])
            ):
                self.seen.update(c)  # the same claim, reworded: the clock keeps running
                self.save()
        if not self.due():
            return False
        assert self.seen is not None
        if self.last == b"step_finish" or self.steps >= int(self.seen["step"]) + self.max_steps + GRACE:
            used = self.model_s()
            at = stamp(self.host.now())
            self.fired = {
                "step": self.steps,
                "steps_after_claim": self.steps - int(self.seen["step"]),
                "model_min_after_claim": round(used / 60, 1),
                **({"tokens_after_claim": self.tokens()} if self.max_tokens is not None else {}),
                "at": at,
            }
            self.history.append({"event": "ended", "step": self.steps, "at": at})
            self.save()
            return True
        return False


def false_exit_record(raw: Path) -> Json | None:
    """What the round's record keeps of a claimed-false exit (false_exit.json, when the exit fired): the claim, the
    counterexample, when it was made and when the session ended. The claim is never verified here."""
    st = _load(raw / FALSE_STATE)
    seen, fired = st.get("seen"), st.get("fired")
    if not fired or not seen:
        return None
    lim = _d(st.get("limits"))
    max_steps, max_s = int(lim.get("steps") or 0), float(lim.get("minutes") or 0) * 60
    return {
        "claim": seen["claim"],
        "counterexample": seen["counterexample"],
        "claimed_at_step": seen["step"],
        **{k: fired[k] for k in ("step", "steps_after_claim", "model_min_after_claim")},
        **({"tokens_after_claim": fired["tokens_after_claim"]} if "tokens_after_claim" in fired else {}),
        "limits": {
            "steps": max_steps,
            "minutes": round(max_s / 60, 1),
            **({"tokens": lim["tokens"]} if "tokens" in lim else {}),
        },
        "verified": False,
    }


# ----------------------------------------------------------------------------- the re-read nudge


def read_target(ev: Json) -> str | None:
    """What a tool call reads, as a signature: opencode's `read` tool (its path, and the offset and limit when given)
    or a shell `cat <file>` alone; None for anything else."""
    tool, inp, _ = _tool(ev)
    if tool == "read" and inp.get("filePath"):
        extra = "".join(f" {k}={inp[k]}" for k in ("offset", "limit") if inp.get(k) is not None)
        return f"read {inp['filePath']}{extra}"
    if tool == "bash":
        m = _CAT.match(str(inp.get("command") or ""))
        if m:
            return f"read {m.group(2)}"
    return None


def is_write(ev: Json, host: Host) -> bool:
    tool, inp, _ = _tool(ev)
    cmd = str(inp.get("command") or "")
    return tool in WRITE_TOOLS or bool(cmd and host.is_edit(cmd))


class RereadWatch:
    """The same file read `repeats` times with no write in between (any write starts the counts again). `poll` is True
    at a step's end once that happened (or GRACE steps later); the session's segment then sends it as the round's
    loop message. Follows the events from `offset` (where the session's call started)."""

    def __init__(self, events: Path, repeats: int, offset: int, host: Host):
        self.events, self.repeats, self.offset, self.host = events, int(repeats), offset, host
        self.counts: dict[str, int] = {}
        self.steps: int = 0
        self.hit_at: int = 0
        self.last: bytes | None = None
        self.signature: str | None = None

    def read(self) -> None:
        try:
            if self.events.stat().st_size < self.offset:  # the session's fresh start emptied the events
                self.offset = 0
            with open(self.events, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
        except OSError:
            return
        end = data.rfind(b"\n") + 1
        self.offset += end
        for line in data[:end].splitlines():
            m = _STEP_TS.match(line)
            if m:
                self.last = m.group(1)
                self.steps += m.group(1) == b"step_finish"
                continue
            if self.signature is not None or b'"tool_use"' not in line:
                continue
            ev = _parse(line)
            if ev is None:
                continue
            if is_write(ev, self.host):
                self.counts.clear()
                continue
            sig = read_target(ev)
            if sig:
                self.counts[sig] = self.counts.get(sig, 0) + 1
                if self.counts[sig] >= self.repeats:
                    self.signature, self.hit_at = sig, self.steps

    @property
    def near(self) -> bool:
        return self.signature is not None

    def poll(self) -> bool:
        self.read()
        return self.near and (self.last == b"step_finish" or self.steps >= self.hit_at + GRACE)

    def record(self) -> Json:
        return {"fired": True, "signature": self.signature, "count": self.repeats, "at_step": self.steps}


# ----------------------------------------------------------------------------- the gate


class Watch(Protocol):
    @property
    def near(self) -> bool: ...

    def poll(self) -> bool: ...


class Gate:
    """Stands in for the first-edit watch the harness polls: `inner` (the first-edit watch, or None) plus the other
    watches, polled first. `fired` is the other watch that stopped the segment (None: the inner one did, or none)."""

    def __init__(self, inner: Watch | None, watches: Sequence[Watch]):
        self.inner, self.watches = inner, list(watches)
        self.fired: Watch | None = None

    @property
    def near(self) -> bool:
        return bool(self.inner is not None and self.inner.near) or any(w.near for w in self.watches)

    def poll(self) -> bool:
        for w in self.watches:
            if w.poll():
                self.fired = w
                return True
        return bool(self.inner is not None and self.inner.poll())
