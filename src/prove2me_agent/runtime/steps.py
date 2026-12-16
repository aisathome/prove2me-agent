# SPDX-License-Identifier: Apache-2.0
"""Scaffold v24's step execution: what a session does at a thinking-budget cut, the step box, and the continuation.

Three of the scaffold's switches (each off in v22 and v23, so their tasks run exactly as before) turn it on:

- `budget_exit_message`: every model request carries our own `reasoning_budget_message`, the text the node forces
  before `</think>` when the thinking budget runs out (`budget_message`): first person, on a new paragraph, telling
  the model to take the next step of its plan from the thinking so far, and ending in a newline so the close is
  `\\n</think>` as the chat template writes it. The node's own text (`NODE_BUDGET_MESSAGE`) is third person, glued
  onto the cut word, and says "answering", which an agent reads as "reply to the user".
- `stray_action_watch`: a step whose thinking was cut (its completion reached the request's thinking budget) and that
  then made an off-task tool call (`stray_action`: a question to a user who is not there, a skill or model-list probe,
  a node `fs` probe, a shell profile, proxy or git-config edit, a write under HOME other than `~/NOTES.md`, a bare
  `echo`) gets one short message naming the task's goal (`StrayWatch`). Every detection is recorded.
- `step_continuation`: round 1 of a hole or in-place task is boxed at `BOX_MIN` model minutes, extended by
  `EXTEND_MIN` at a time while the solution file's `sorry` count fell in the last `EXTEND_MIN` (`BoxWatch`). A round
  that ends with a compiling file and `sorry`s left gets one continuation round from that file, with Lean's goal at
  each `sorry` (`continuation_due`), of at most `CONTINUE_MAX_MIN` and what the task's budget has left
  (`continuation_caps`, from `holes.budget.full_cap_min`); it replaces the fix rounds and the second try.

Per step, `step_records` writes what the measurement plan reads (`step_budget.json` in the evidence): whether the
thinking was cut, which exit message the node forced, the stray watch's detections, and the node's tier when the
gateway reports one. The numbers below are v24's; RULES.md (part "Scaffold v24") gives the reasons.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from prove2me_agent.runtime import watches
from prove2me_agent.runtime.scaffold import Scaffold

Json = dict[str, Any]

# the step box and the continuation (model minutes)
BOX_MIN = 50  # round 1 of a hole or in-place task
EXTEND_MIN = 20  # each extension, while the `sorry` count fell over the last EXTEND_MIN
BOX_GRACE_MIN = 5  # past the box, the round waits this long for a step that ran Lean, so the file was just checked
CONTINUE_MAX_MIN = 45  # the continuation round at most
# the thinking budget and its exit as the node sets them when a request sets neither (llama-server's flags)
NODE_BUDGET_TOKENS = 8192
NODE_BUDGET_MESSAGE = "(Thinking budget reached; answering now.)"
MAX_BUDGET_MESSAGE = 512  # the gateway's limit for `reasoning_budget_message`, in bytes
BUDGET_TEXT = "budget-exit"  # the pinned text of our exit message

BOX_STATE = "box_watch.json"
STRAY_STATE = "stray_watch.json"
STEP_BUDGET = "step_budget.json"
STEPS = "steps.jsonl"  # the harness's per-step metrics
SESSION = "session.json"  # the session's export (the reasoning text of each step)
ACTION_MAX = 80  # characters of the stray action quoted back to the model

StrayPattern = Literal["question", "skill", "model_probe", "node_probe", "shell_config", "home_write", "bare_probe"]


@dataclass(frozen=True, kw_only=True)
class Switches:
    """The scaffold's three step-execution switches (v24)."""

    budget_exit: bool
    stray_watch: bool
    continuation: bool

    @property
    def any(self) -> bool:
        return self.budget_exit or self.stray_watch or self.continuation


def switches(sc: Scaffold) -> Switches:
    """The scaffold's switches `budget_exit_message`, `stray_action_watch` and `step_continuation` (v22 and v23
    declare each one off)."""
    return Switches(
        budget_exit=sc.budget_exit_message, stray_watch=sc.stray_action_watch, continuation=sc.step_continuation
    )


class StepError(ValueError):
    """A step-execution setting the gateway would refuse (an exit message it does not take)."""


def budget_message(sc: Scaffold) -> str | None:
    """Our exit message for the request's `reasoning_budget_message` (`budget_exit_message` on), else None: the pinned
    text on a new paragraph, then a newline, so the node forces `\\n\\n<text>\\n</think>`. The gateway takes plain
    text of at most 512 bytes without `<`; anything else raises StepError."""
    if not switches(sc).budget_exit:
        return None
    msg = f"\n\n{sc.texts.text(BUDGET_TEXT)}\n"
    if len(msg.encode()) > MAX_BUDGET_MESSAGE or "<" in msg or any(c < " " and c not in "\n\t" for c in msg):
        raise StepError(f"the thinking budget's exit message is not one the gateway takes: {msg!r}")
    return msg


def budget_tokens(thinking_budget: int | None) -> int | None:
    """The thinking budget a request runs with: the spec's, or the node's own (None or -1); None when thinking is off
    (0), so no step can be cut."""
    if thinking_budget is None or thinking_budget == -1:
        return NODE_BUDGET_TOKENS
    return thinking_budget if thinking_budget > 0 else None


# ----------------------------------------------------------------------------- the stray action


HOME = "/home/sbx"  # the sandbox's HOME, as the model's tools see it
_H = r"(?:~|\$HOME|\$\{HOME\}|" + re.escape(HOME) + r")"
# a shell write to a file under HOME: a redirection, tee, touch or mkdir
_HOME_WRITE = re.compile(
    r"(?:>{1,2}|\btee\s+(?:-a\s+)?|\btouch\s+|\bmkdir\s+(?:-p\s+)?)\s*[\"']?" + _H + r"/([^\s\"';&|)]+)"
)
_CONFIG = re.compile(
    r"\.(?:profile|bashrc|bash_profile|zshrc|zprofile|gitconfig|netrc)\b|\bprofile\.d\b|\bgit\s+config\b|proxy", re.I
)
_MODELS = re.compile(
    r"\bopencode\s*\.\s*models\b|\bopencode\s+(?:models|auth|providers?)\b|/v1/models\b|api\.(?:anthropic|openai)\.com"
)
_NODE = re.compile(
    r"\b(?:import|require)\s*\(\s*[\"'](?:node:)?(?:fs|child_process|os|net|http|https)[\"']\s*\)|\bfetch\s*\("
)
_BARE = frozenset(
    ("echo", "printf", "whoami", "id", "pwd", "hostname", "env", "printenv", "true", ":", "date", "uname")
)
_PIECES = re.compile(r"\|\||&&|[;|\n]")


def _bare(command: str) -> bool:
    """A shell command made only of `echo`, `whoami` and the like, with no redirection: it reads nothing and writes
    nothing."""
    if ">" in command or "<" in command:
        return False
    pieces = [p.strip() for p in _PIECES.split(command) if p.strip()]
    return bool(pieces) and all(p.split()[0] in _BARE for p in pieces)


def _home_file(path: str) -> str | None:
    """The path below HOME of a file path under it, None for any other path."""
    for pre in (HOME + "/", "~/"):
        if path.startswith(pre):
            return path[len(pre) :]
    return None


def stray_action(tool: str, inp: Mapping[str, Any]) -> StrayPattern | None:
    """The off-task pattern of one tool call (opencode's tool name and input), or None for work on the task. Only
    calls nothing in the task asks for: no user answers a question, no skill or model list helps a proof, the shell's
    profile, proxy and git configuration are not the task's, and the only file of the task under HOME is
    `~/NOTES.md` (the workspace is not under HOME). A bare `echo` is a probe of the session, not a step of the work."""
    match tool:
        case "question":
            return "question"
        case "skill":
            return "skill"
        case "execute":
            code = str(inp.get("code") or "")
            if _MODELS.search(code):
                return "model_probe"
            return "node_probe" if _NODE.search(code) else None
        case "write" | "edit":
            rel = _home_file(str(inp.get("filePath") or inp.get("path") or ""))
            return "home_write" if rel is not None and rel != watches.NOTES else None
        case "shell" | "bash":
            cmd = str(inp.get("command") or "")
            if _CONFIG.search(cmd):
                return "shell_config"
            if _MODELS.search(cmd):
                return "model_probe"
            if any(m.group(1) != watches.NOTES for m in _HOME_WRITE.finditer(cmd)):
                return "home_write"
            return "bare_probe" if _bare(cmd) else None
        case _:  # dispatch: ok (an open set: opencode's other tools are the work)
            return None


def action_text(tool: str, inp: Mapping[str, Any]) -> str:
    """The tool call as the stray message quotes it: the tool and its command, code or path, on one line, cut."""
    body = str(inp.get("command") or inp.get("code") or inp.get("filePath") or inp.get("path") or inp.get("id") or "")
    if tool == "question":
        body = ""
    one = " ".join(f"{tool} {body}".split()).replace("`", "'")
    return one if len(one) <= ACTION_MAX else one[: ACTION_MAX - 3] + "..."


def _load(path: Path) -> Json:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return cast(Json, doc) if isinstance(doc, dict) else {}


def _save(path: Path, doc: Json) -> None:
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")


def _d(x: object) -> Json:
    return cast(Json, x) if isinstance(x, dict) else {}


class StrayWatch:
    """The stray-action watch (`stray_action_watch`): follows the session's events from `offset` (where the session's
    call started); a step whose completion reached `budget` tokens (its thinking was cut) and that made an off-task
    tool call (`stray_action`) is a detection. `poll` is True at that step's end when `send` (the session's segment
    then sends `message` once, in the loop message's place); every detection is recorded in stray_watch.json, sent or
    not, with the step's message id (steps.jsonl and the session export join on it)."""

    def __init__(self, raw: Path, events: Path, offset: int, budget: int | None, *, send: bool, now: float):
        self.raw, self.events, self.offset, self.budget, self.send = raw, events, offset, budget, send
        self.state = raw / STRAY_STATE
        self.hits: list[Json] = list(_load(self.state).get("hits") or [])
        self.step_hit: Json | None = None  # the open step's first off-task call
        self.steps = 0
        self.last: bytes | None = None
        self.hit: Json | None = None  # the detection this call sends
        self.started = now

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
            if line.startswith(b'{"type":"step_start"'):
                self.last, self.step_hit = b"step_start", None
            elif line.startswith(b'{"type":"tool_use"') and self.step_hit is None:
                ev = _parse(line)
                part = _d(ev.get("part")) if ev else {}
                tool, inp = str(part.get("tool") or ""), _d(_d(part.get("state")).get("input"))
                pat = stray_action(tool, inp)
                if pat is not None:
                    self.step_hit = {"pattern": pat, "tool": tool, "action": action_text(tool, inp)}
            elif line.startswith(b'{"type":"step_finish"'):
                self.last = b"step_finish"
                self.steps += 1
                ev = _parse(line) or {}
                out = watches.turn_tokens(ev)
                if self.step_hit is not None and self.budget is not None and out >= self.budget:
                    self._detected(ev, out)
                self.step_hit = None

    def _detected(self, ev: Json, out: int) -> None:
        assert self.step_hit is not None
        sent = self.send and self.hit is None
        rec: Json = {
            **self.step_hit,
            "message_id": _d(ev.get("part")).get("messageID"),
            "call_step": self.steps,
            "completion_tokens": out,
            "budget": self.budget,
            "sent": sent,
        }
        self.hits.append(rec)
        _save(self.state, {"hits": self.hits})
        if sent:
            self.hit = rec

    @property
    def near(self) -> bool:
        return self.hit is not None

    def poll(self) -> bool:
        if self.hit is not None:
            return False  # sent once per session call
        self.read()
        return self.hit is not None and self.last == b"step_finish"

    def record(self) -> Json:
        assert self.hit is not None
        return {"fired": True, **self.hit}


def _parse(line: bytes) -> Json | None:
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    return cast(Json, ev) if isinstance(ev, dict) else None


# ----------------------------------------------------------------------------- the step box


RUN = "run.json"  # the harness's run record: a follow-up round's names its round (`followup_round`)


def round_of(raw: Path) -> int:
    """The round the session's call is in, once the harness has put it on record: 1 + run.json's `followup_round`
    (the harness writes it before a follow-up round's first segment; round 1 and its resumes have none)."""
    n = _load(raw / RUN).get("followup_round")
    return 1 + n if isinstance(n, int) and not isinstance(n, bool) else 1


class BoxWatch:
    """Round 1's box (`step_continuation`): at `BOX_MIN` model minutes the round ends, unless the solution file's
    `sorry` count fell over the last `EXTEND_MIN` minutes: then the box grows by `EXTEND_MIN`, as often as that holds.
    When it is due, `poll` is True at the end of a step that ran Lean (the file was just checked), or `BOX_GRACE_MIN`
    later at any step's end; the session's segment then ends the round as a cap reached (`box`). The file is sampled
    at each finished step; state in box_watch.json, so a resumed round 1 keeps its box, and the model minutes of an
    events file a fresh start replaced are carried over (`carried_min`)."""

    def __init__(self, raw: Path, events: Path, sol: str, host: watches.Host):
        self.raw, self.events, self.sol, self.host = raw, events, sol, host
        self.state = raw / BOX_STATE
        st = _load(self.state)
        self.box_min = float(st.get("box_min") or BOX_MIN)
        raw_samples: list[object] = list(st.get("samples") or [])
        self.samples: list[list[float]] = [
            [float(x) for x in cast(list[Any], s)] for s in raw_samples if isinstance(s, list)
        ]
        self.extensions: list[Json] = list(st.get("extensions") or [])
        self.fired: Json | None = st.get("fired")
        self.carried_min = float(st.get("carried_min") or 0)
        self.seen_min = float(st.get("seen_min") or 0)  # the model minutes of the events file last read
        size = events.stat().st_size if events.exists() else 0
        if size < int(st.get("events_size") or 0):  # a fresh start replaced the events: their minutes stay counted
            self.carried_min += self.seen_min
            self.seen_min = 0.0
        self.events_size = size
        self.offset = 0  # round 1's events from the file's start
        self.steps = 0
        self.last: bytes | None = None
        self.lean_step = False  # the last finished step ran Lean

    def save(self) -> None:
        _save(
            self.state,
            {
                "box_min": self.box_min,
                "samples": self.samples,
                "extensions": self.extensions,
                "fired": self.fired,
                "carried_min": self.carried_min,
                "seen_min": self.seen_min,
                "events_size": self.events_size,
            },
        )

    def read(self) -> bool:
        """The events since the last read; True when a step finished."""
        try:
            if self.events.stat().st_size < self.offset:
                self.offset = 0
                self.carried_min += self.seen_min
                self.seen_min = 0.0
            with open(self.events, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
        except OSError:
            return False
        end = data.rfind(b"\n") + 1
        self.offset += end
        self.events_size = self.offset
        finished, lean = False, False
        for line in data[:end].splitlines():
            if line.startswith(b'{"type":"step_start"'):
                self.last, lean = b"step_start", False
            elif line.startswith(b'{"type":"tool_use"'):
                ev = _parse(line) or {}
                inp = _d(_d(_d(ev.get("part")).get("state")).get("input"))
                lean = lean or watches.runs_lean(str(inp.get("command") or ""))
            elif line.startswith(b'{"type":"step_finish"'):
                self.last, finished = b"step_finish", True
                self.steps += 1
                self.lean_step = lean
        return finished

    def model_min(self) -> float:
        self.seen_min = self.host.model_time_s(self.events, 0, self.host.now()) / 60
        return self.carried_min + self.seen_min

    def holes(self) -> int | None:
        text = self.host.read("tree", self.sol)
        return None if text is None else len(watches.sorry_lines(text))

    def sample(self, at: float) -> None:
        k = self.holes()
        if k is not None and (not self.samples or self.samples[-1][1] != k):
            self.samples.append([round(at, 2), float(k)])
        self.save()  # each finished step: the minutes seen so far stay on record for a fresh start

    def holes_at(self, t: float) -> float | None:
        """The `sorry` count at model minute `t` (the last sample at or before it; the first one when none is)."""
        if not self.samples:
            return None
        before = [s for s in self.samples if s[0] <= t]
        return (before[-1] if before else self.samples[0])[1]

    def falling(self, now: float) -> bool:
        if not self.samples:
            return False
        was = self.holes_at(now - EXTEND_MIN)
        return was is not None and self.samples[-1][1] < was

    @property
    def near(self) -> bool:
        return False

    def poll(self) -> bool:
        if self.fired:
            return False
        if not self.read():
            return False
        now = self.model_min()
        self.sample(now)
        while now >= self.box_min and self.falling(self.box_min):
            self.extensions.append({"at_min": round(now, 1), "box_min": self.box_min + EXTEND_MIN})
            self.box_min += EXTEND_MIN
            self.save()
        if now < self.box_min or not (self.lean_step or now >= self.box_min + BOX_GRACE_MIN):
            return False
        self.fired = {
            "at_min": round(now, 1),
            "box_min": self.box_min,
            "holes": self.samples[-1][1] if self.samples else None,
            "lean_step": self.lean_step,
        }
        self.save()
        return True


def box_record(raw: Path) -> Json | None:
    """What round 1's record keeps of its box: where it stood, its extensions, and where it ended the round."""
    st = _load(raw / BOX_STATE)
    if not st:
        return None
    return {"box_min": st.get("box_min"), "extensions": st.get("extensions") or [], "fired": st.get("fired")}


# ----------------------------------------------------------------------------- the continuation


@dataclass(frozen=True, kw_only=True)
class ContinuationCaps:
    steps: int
    minutes: int


def continuation_due(rec: Mapping[str, Any]) -> bool:
    """Round 1 ended with a compiling file and `sorry`s left: refused for `sorry` alone, our check's copy with a goal
    stand-in at each `sorry` built and printed the goals, and no claimed-false exit."""
    if rec.get("outcome") != "refused" or rec.get("false_exit") or rec.get("file") == "neg":
        return False
    why = _d(rec.get("refused_lines"))
    if set(why) != {"sorry"}:
        return False
    hg = _d(rec.get("holes"))
    goals: Sequence[object] = list(hg.get("holes") or [])
    if not goals or hg.get("errors") or hg.get("timeout"):
        return False  # the copy with the goal stand-ins did not build: the file does not compile as it is
    return int(_d(rec.get("progress")).get("holes_left") or 0) > 0


def continuation_caps(
    full_cap_min: float, used_min: float, round1_steps: int, round1_minutes: int, floor_min: float
) -> ContinuationCaps | None:
    """The continuation's caps: at most CONTINUE_MAX_MIN and what the task's budget (`full_cap_min`: the leaf's budget
    rules, holes.budget) has left after round 1's `used_min`, with round 1's steps per minute; None when that leaves
    under `floor_min` (the reserve's smallest task)."""
    minutes = min(float(CONTINUE_MAX_MIN), full_cap_min - used_min)
    if minutes < floor_min:
        return None
    m = int(minutes)
    steps = max(1, round(m * round1_steps / max(round1_minutes, 1)))
    return ContinuationCaps(steps=steps, minutes=m)


# ----------------------------------------------------------------------------- the per-step record


def _rows(path: Path) -> list[Json]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    out: list[Json] = []
    for ln in lines:
        try:
            doc = json.loads(ln)
        except ValueError:
            continue
        if isinstance(doc, dict):
            out.append(cast(Json, doc))
    return out


def _reasoning(raw: Path) -> dict[str, str]:
    """The reasoning text of each assistant message in the session's export, by message id."""
    doc = _load(raw / SESSION)
    out: dict[str, str] = {}
    msgs: list[object] = list(doc.get("messages") or [])
    for m in msgs:
        md = _d(m)
        if md.get("type") != "assistant" or not md.get("id"):
            continue
        parts: list[object] = list(md.get("content") or md.get("parts") or [])
        out[str(md["id"])] = "".join(str(_d(p).get("text") or "") for p in parts if _d(p).get("type") == "reasoning")
    return out


ExitMessage = Literal["ours", "node"]


def exit_message(reasoning: str, ours: str | None) -> ExitMessage | None:
    """Which exit message the node forced at the end of a step's thinking, or None: the thinking ended by itself."""
    if ours is not None and ours.strip() and reasoning.rstrip().endswith(ours.strip()):
        return "ours"
    return "node" if NODE_BUDGET_MESSAGE in reasoning else None


def step_records(raw: Path, ours: str | None, budget: int | None) -> list[Json]:
    """One record per step of the task so far (steps.jsonl), joined with the session's export on the message id:
    `cut` (the thinking ran into the budget: the forced message is in the step's reasoning, or, without the export,
    its completion reached the budget), `exit` (which message the node forced), the stray watch's detection, and the
    node's tier when the gateway reported one (`node`)."""
    reasoning = _reasoning(raw)
    hits: list[object] = list(_load(raw / STRAY_STATE).get("hits") or [])
    stray = {str(_d(h).get("message_id")): _d(h) for h in hits}
    out: list[Json] = []
    for r in _rows(raw / STEPS):
        mid = str(r.get("message_id") or "")
        tokens = int(r.get("completion_tokens") or 0)
        text = reasoning.get(mid)
        ex = exit_message(text, ours) if text is not None else None
        cut = ex is not None if text is not None else (budget is not None and tokens >= budget)
        h = stray.get(mid) or {}
        out.append(
            {
                "round": r.get("round"),
                "step": r.get("step"),
                "message_id": mid or None,
                "completion_tokens": tokens,
                "cut": cut,
                "cut_from": "reasoning" if text is not None else "tokens",
                "exit": ex,
                **({"stray": {k: h.get(k) for k in ("pattern", "action", "sent")}} if h else {}),
                **({"node": r["node"]} if r.get("node") else {}),
            }
        )
    return out


def round_summary(rows: Sequence[Mapping[str, Any]], n: int) -> Json:
    """Round n's step records counted: steps, cut steps, the exit messages seen, stray detections and sends, and the
    node tiers that answered."""
    mine = [r for r in rows if r.get("round") == n]
    exits = sorted({str(r["exit"]) for r in mine if r.get("exit")})
    nodes = sorted({str(r["node"]) for r in mine if r.get("node")})
    stray = [_d(r.get("stray")) for r in mine if r.get("stray")]
    return {
        "steps": len(mine),
        "cut": sum(1 for r in mine if r.get("cut")),
        "exits": exits,
        "stray": len(stray),
        "stray_sent": sum(1 for s in stray if s.get("sent")),
        **({"nodes": nodes} if nodes else {}),
    }


def write_step_records(raw: Path, ours: str | None, budget: int | None, n: int) -> Json:
    """step_budget.json (every step of the task so far) and round n's summary of it."""
    rows = step_records(raw, ours, budget)
    _save(raw / STEP_BUDGET, {"exit_message": ours, "budget": budget, "steps": rows})
    return round_summary(rows, n)
