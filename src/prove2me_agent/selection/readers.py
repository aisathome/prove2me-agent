# SPDX-License-Identifier: Apache-2.0
"""Readings: a model reads each readable candidate against the rubric (`data/rubric.md`).

A first reading sees the definitions cut at 6,000 characters; every easy or moderate first reading is then checked by
a second reader who sees them in full together with the first reading. A check always wins (the first reading is kept
beside it when the signals differ); a first reading never replaces a reading the theorem already has.

A reader backend turns one batch text and its names into readings. `QwenReader` asks an OpenAI-compatible chat API
(by default our own model on the AIs@home gateway) one candidate at a time; `ClaudeCodeReader` runs the Claude Code
command line on the operator's own machine, with the account it is logged in with; `AnthropicReader` calls the Claude
API; `RecordedReader` answers from saved readings (replays and tests). `ByRole` puts one backend on first readings
and another on checks. Keys come from the environment and are never stored in a record or printed.

A backend may leave a name out of its answer when the reader's output could not be read (`QwenReader`: malformed
after one repair re-ask). It then says why in `unreadable` ({name: why}); the run records the name as unreadable and
does not ask again. A backend that cannot reach its model at all raises `ReaderUnavailable`: the run stops there and
can be resumed.
"""

from __future__ import annotations

import concurrent.futures
import http.client
import importlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Literal, Protocol, assert_never, cast

from prove2me_agent.common import pii

from . import rubric
from .config import ClaudeCodeConfig, QwenConfig
from .shapes import Defs, Readable, ReadingRecord, Readings, is_list, is_obj, or_empty, or_list

Kind = Literal["first", "check"]
FIRST_DEF_CHARS = 6000
NL_CHARS, PREAMBLE_CHARS, STATEMENT_CHARS = 1200, 3000, 2000
WITHHELD = "[withheld: the personal-data filter]"


def brief_file(kind: Kind) -> str:
    """The data file that briefs a reader of this kind."""
    match kind:
        case "first":
            return "first-brief.md"
        case "check":
            return "check-brief.md"
        case _:
            assert_never(kind)


def def_chars(kind: Kind) -> int | None:
    """How much of each definition a reader of this kind sees (None: all of it)."""
    match kind:
        case "first":
            return FIRST_DEF_CHARS
        case "check":
            return None
        case _:
            assert_never(kind)


class ReaderBackend(Protocol):
    name: str

    def read(self, kind: Kind, batch: str, names: list[str]) -> Readings: ...


def _quiet(_m: str) -> None:
    """The log of a reader that was given none."""


class ReadingError(ValueError):
    pass


class ReaderUnavailable(RuntimeError):
    """The reader's model could not be reached (a busy gateway past the wait cap, a refused key, repeated transport
    failures). Not a reading: the run stops and can be resumed."""


def batch_text(items: Iterable[Readable], defs: Defs, kind: Kind) -> str:
    """The batch the readers get: per candidate its name, title (withheld if it holds personal data), informal
    statement, preamble and statement, the definitions it imports (cut for a first reading), and for a check the first
    reading."""
    lines: list[str] = []
    for x in items:
        r = x["row"]
        title = WITHHELD if pii.hits(str(r.get("theorem_title") or "")) else r.get("theorem_title")
        lines.append("=" * 80)
        lines.append(
            f"NAME: {r['theorem_name']}\nTITLE: {title}\nNL: {(r.get('natural_language_statement') or '')[:NL_CHARS]}\n"
            f"PREAMBLE+STATEMENT:\n{(r.get('preamble') or '')[:PREAMBLE_CHARS]}\n"
            f"{r['formal_statement'][:STATEMENT_CHARS]}"
        )
        for d in x["closure"]:
            t = (defs.get(d) or {}).get("definition") or ""
            lines.append(f"--- DEF {d}\n{t[: def_chars(kind)]}")
        if kind == "check" and x["reading"]:
            rd = x["reading"]
            lines.append(
                f"--- FIRST READING ({rd['reader']}): class {rd['class']}, signals {rd['signals']}, "
                f"trivial {rd['trivial']}, uncertain {rd['uncertain']}, false_risk {rd['false_risk']}\n"
                f"note: {rd['note']}"
            )
    return "\n".join(lines) + "\n"


def validate(out: Any, names: list[str]) -> Readings:
    """A reader's answer, checked: an entry for every name, known signals only, booleans where booleans belong."""
    if not is_obj(out):
        raise ReadingError("the answer is not a JSON object")
    missing = [n for n in names if n not in out]
    if missing:
        raise ReadingError(f"no reading for {', '.join(missing)}")
    res: Readings = {}
    for n in names:
        x = out[n]
        if not is_obj(x) or not is_list(x.get("signals")):
            raise ReadingError(f"{n}: no signals list")
        try:
            rubric.classify(x["signals"])
        except ValueError as e:
            raise ReadingError(f"{n}: {e}") from e
        for k in ("trivial", "uncertain", "false_risk", "recursive_def"):
            if k in x and not isinstance(x[k], bool):
                raise ReadingError(f"{n}: {k} is not true or false")
        rec: ReadingRecord = {
            "signals": sorted(set(x["signals"])),
            "note": str(x.get("note") or "")[:400],
            "trivial": bool(x.get("trivial")),
            "uncertain": bool(x.get("uncertain")),
            "false_risk": bool(x.get("false_risk")),
        }
        if "recursive_def" in x:
            rec["recursive_def"] = x["recursive_def"]
        if "recursive_note" in x:
            rec["recursive_note"] = x["recursive_note"]
        res[n] = rec
    return res


def merge_first(readings: Readings, out: Readings, reader: str) -> list[str]:
    """First readings into `readings`, never over an existing one. Returns the names added."""
    added: list[str] = []
    for n, x in out.items():
        if n in readings:
            continue
        readings[n] = {**x, "reader": reader}
        added.append(n)
    return added


def merge_check(readings: Readings, out: Readings, reader: str) -> list[str]:
    """Check readings into `readings`: the check wins; when it changes the signals the first reading is kept beside it
    (`first_reading`)."""
    for n, x in out.items():
        old = readings.get(n)
        rec: dict[str, Any] = dict(old) if old else {}
        if rec.get("signals") is not None and sorted(rec["signals"]) != x["signals"]:
            rec["first_reading"] = {k: rec[k] for k in ("signals", "note", "reader") if k in rec}
        rec["signals"] = x["signals"]
        note = x.get("note")
        if note:
            rec["note"] = note
        rec.update({k: v for k, v in x.items() if k not in ("signals", "note")})
        rec.setdefault("reader", reader)
        rec["checked_by"] = reader
        readings[n] = cast(ReadingRecord, rec)  # built key by key, so the file keeps its key order
    return list(out)


# ----------------------------------------------------------------------------- backends


class NoReader:
    """The reader of a run that reads nothing (a selection from the catalog, `selection.source` "catalog"): a call
    is a fault in the run, not a busy reader, so it raises instead of reading."""

    name = "none"

    def read(self, kind: Kind, batch: str, names: list[str]) -> Readings:
        raise RuntimeError(f"a selection from the catalog reads nothing, but a {kind} reading of {names} was asked")


class RecordedReader:
    """Answers from saved readings (a selection's readings.json): a first reading as it was before its check, a
    check as the final reading. A name with no saved reading is an error."""

    name = "recorded"

    def __init__(self, readings: Readings):
        self.readings = readings
        self.asked: dict[str, list[str]] = {"first": [], "check": []}
        self.requests: Counter[str] = Counter()

    def read(self, kind: Kind, batch: str, names: list[str]) -> Readings:
        self.requests[kind] += 1
        out: dict[str, Any] = {}
        for n in names:
            if n not in self.readings:
                raise ReadingError(f"no recorded reading for {n}")
            x = self.readings[n]
            fr = x.get("first_reading")
            if kind == "first" and fr:
                x: ReadingRecord = {**x, "signals": fr["signals"], "note": fr.get("note", "")}
            out[n] = {k: v for k, v in x.items() if k not in ("checked_by", "first_reading", "reader")}
            self.asked[kind].append(n)
        return validate(out, names)


class AnthropicReader:
    """Reads through the Claude API. The key comes from the environment (ANTHROPIC_API_KEY, or a credential the SDK
    finds by itself); nothing here stores or prints it. Server-side refusal fallbacks are on: if the model declines a
    batch, the API runs the same request on a fallback model."""

    name = "anthropic"
    FALLBACK_BETA = "server-side-fallback-2026-07-01"

    def __init__(self, model: str | None = None, effort: str = "high", max_tokens: int = 64000, client: Any = None):
        self.model = model or os.environ.get("P2M_READER_MODEL", "claude-opus-5-5")
        self.effort, self.max_tokens = effort, max_tokens
        self.requests: Counter[str] = Counter()
        if client is None:
            try:
                anthropic: Any = importlib.import_module("anthropic")  # the optional extra
            except ImportError as e:  # pragma: no cover - depends on the optional extra
                raise SystemExit("the Anthropic reader needs the `anthropic` extra: uv sync --extra anthropic") from e
            client = anthropic.Anthropic()
        self.client: Any = client

    def system(self, kind: Kind) -> str:
        brief = rubric.prompt_text(brief_file(kind))
        return brief + "\n\n" + rubric.prompt_text("rubric.md")

    def read(self, kind: Kind, batch: str, names: list[str]) -> Readings:
        self.requests[kind] += 1
        with self.client.beta.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            system=self.system(kind),
            messages=[{"role": "user", "content": f"The batch ({len(names)} candidates):\n\n{batch}"}],
            output_config={"effort": self.effort},
            betas=[self.FALLBACK_BETA],
            extra_body={"fallbacks": "default"},
        ) as stream:
            msg = stream.get_final_message()
        if msg.stop_reason == "refusal":
            raise ReadingError("the model declined the batch")
        if msg.stop_reason == "max_tokens":
            raise ReadingError("the answer was cut at max_tokens")
        text = "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise ReadingError("no JSON object in the answer")
        return validate(json.loads(m.group(0)), names)


SEP = "=" * 80

# Thinking control per role, as extra fields of the request body.
THINKING = {
    "default": {},
    "low": {"reasoning_effort": "low"},
    "budget1k": {"thinking_budget_tokens": 1024},
    "off": {"chat_template_kwargs": {"enable_thinking": False}},
}
RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 522, 524})
BUSY_STEP_MAX_S = 60.0  # the longest single wait for a busy gateway
BACKOFF_429_S = 30.0  # a per-key concurrency refusal: wait for a slot to free up
USER_AGENT = "prove2me-selection/0.1 (reader)"

ANSWER = {
    "first": '{"signals": ["finite", "short_chain"], "note": "...", "trivial": false, "uncertain": false, '
    '"false_risk": false}',
    "check": '{"signals": ["finite", "short_chain"], "note": "...", "trivial": false, "uncertain": false, '
    '"false_risk": false, "recursive_def": false, "recursive_note": "none"}',
}
REPAIR = (
    "Your answer could not be read ({why}). Reply with only the JSON object for your reading of the candidate, in the "
    "form given, and nothing else."
)


def split_batch(batch: str) -> dict[str, str]:
    """{name: candidate block} of a batch text (`batch_text`): each block starts with NAME."""
    out: dict[str, str] = {}
    for block in batch.split(SEP + "\n"):
        m = re.match(r"NAME: (.+)", block)
        if m:
            out[m.group(1).strip()] = block.rstrip("\n")
    return out


def strip_thinking(answer: str) -> str:
    """The answer without its thinking: `<think>...</think>` dropped, or everything before a lone `</think>`; an
    unclosed `<think>` drops the rest."""
    if "</think>" in answer and "<think>" not in answer.split("</think>")[0]:
        answer = answer.rsplit("</think>", 1)[1]
    answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.S)
    if "<think>" in answer:
        answer = answer.split("<think>", 1)[0]
    return answer.strip()


def parse_one(answer: str, name: str) -> ReadingRecord:
    """The reading of one candidate in a model's answer, validated (`validate`): the last JSON object with a
    `signals` list (or one keyed by the candidate's name). ReadingError when there is none or it breaks the rubric."""
    text = re.sub(r"```(?:json)?", "", strip_thinking(answer))
    dec = json.JSONDecoder()
    found = None
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if is_obj(obj) and is_obj(obj.get(name)) and "signals" in obj[name]:
            found = obj[name]
        elif is_obj(obj) and "signals" in obj:
            found = obj
    if found is None:
        raise ReadingError("no JSON object with a signals list in the answer")
    sig = found.get("signals")
    if not is_list(sig) or not all(isinstance(x, str) for x in sig):
        raise ReadingError("signals is not a list of names")
    found = {**found, "signals": [x.strip().strip("`").lower() for x in sig]}
    return validate({name: found}, [name])[name]


def one_prompt(kind: Kind, block: str) -> str:
    """The prompt for one candidate: the role's brief (its batch answer format replaced by a one-object answer), the
    rubric, the candidate."""
    brief = rubric.prompt_text(brief_file(kind)).strip()
    brief = brief.split("\nAnswer with one JSON object")[0].rstrip()
    rub = rubric.prompt_text("rubric.md").strip()
    answer = (
        "This request holds one candidate. Answer with exactly one JSON object for it and nothing after it, in this "
        f"form:\n{ANSWER[kind]}\n`signals` holds only names from: {', '.join(rubric.SIGNALS)}."
    )
    return (
        f"{brief}\n\n===== RUBRIC =====\n{rub}\n\n===== CANDIDATE =====\n{SEP}\n{block.strip()}\n"
        f"===== END OF CANDIDATE =====\n\n{answer}\n"
    )


class _Retry(Exception):
    def __init__(self, msg: str, after: str | None = None):
        super().__init__(msg)
        self.after = after


class _Refused(Exception):
    """The gateway refused this candidate's request for its content (HTTP 400, personal data): asking again changes
    nothing, but the other candidates are unaffected."""


class _Busy(_Retry):
    """The gateway refused the request because every node is busy (it reached no node) and said to come back."""


def busy_refusal(code: int, reason: str, after: str | None) -> bool:
    """An HTTP 503 with Retry-After or "try again" ("all nodes serving ... are busy; try again shortly")."""
    return code == 503 and (bool(after) or "try again" in (reason or "").lower())


def _reason(e: urllib.error.HTTPError) -> str:
    """The gateway's error message (JSON `error.message`), never a header."""
    try:
        err = json.loads(e.read(2048).decode("utf-8", "replace")).get("error")
        return str(err.get("message") if is_obj(err) else err)[:160]
    except Exception:  # noqa: BLE001 - a body that cannot be read just has no message
        return ""


class QwenReader:
    """Reads through an OpenAI-compatible chat completions API, one candidate a request, streamed.

    - The key is read from the environment variable the configuration names, kept in this object only, and sent only
      in the Authorization header; it is never logged or put in an error.
    - Thinking is set per role (`QwenConfig.thinking`: first reading and check) by extra body fields (`THINKING`).
    - A busy gateway (HTTP 503 "all nodes ... are busy; try again") is waited out with a growing back-off (Retry-After
      honoured, at most BUSY_STEP_MAX_S a wait) for at most `busy_wait_s` seconds per request; past that the reader
      raises ReaderUnavailable. Other transient failures (429, 5xx, a broken stream) are retried `retries` times.
    - An answer that does not parse into a valid reading gets one repair re-ask; if that fails too the candidate is
      unreadable (`unreadable`), never given a default reading.
    - A candidate the gateway refuses for its content (HTTP 400, it looks like personal data) is unreadable too
      (`refused` counts them); the run goes on with the others.
    - `jobs` candidates are read at once.

    `requests` counts the requests that reached the gateway per role (repairs included, busy refusals not: those are
    `busy`)."""

    name = "qwen"

    def __init__(
        self,
        cfg: QwenConfig | None = None,
        *,
        api_key: str | None = None,
        env: Mapping[str, str] | None = None,
        opener: Callable[..., Any] = urllib.request.urlopen,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] | None = None,
        max_tokens: int = 16384,
        temperature: float = 0.2,
        timeout: float = 900,
        retries: int = 2,
        backoff_s: float = 10.0,
    ):
        self.cfg = cfg or QwenConfig()
        key = api_key if api_key is not None else (os.environ if env is None else env).get(self.cfg.key_env)
        if not key:
            raise ReaderUnavailable(f"the Qwen reader needs an API key in ${self.cfg.key_env}")
        for kind in ("first", "check"):
            if self.cfg.thinking.get(kind) not in THINKING:
                raise ValueError(f"thinking for {kind}: {self.cfg.thinking.get(kind)!r}, one of {', '.join(THINKING)}")
        self._key = key
        self.url = self.cfg.base_url.rstrip("/") + "/chat/completions"
        self.opener, self.sleep, self.clock, self.log = opener, sleep, clock, log or _quiet
        self.max_tokens, self.temperature, self.timeout = max_tokens, temperature, timeout
        self.retries, self.backoff_s = retries, backoff_s
        self.requests: Counter[str] = Counter()
        self.busy: Counter[str] = Counter()
        self.repairs: Counter[str] = Counter()
        self.refused: Counter[str] = Counter()
        self.errors: Counter[str] = Counter()
        self.usage: Counter[str] = Counter()
        self.busy_waited_s = 0.0
        self.unreadable: dict[str, str] = {}
        self._lock = threading.Lock()

    def __repr__(self) -> str:  # never show the key
        return f"QwenReader(url={self.url!r}, model={self.cfg.model!r}, thinking={self.cfg.thinking!r})"

    # ------------------------------------------------------------------ the API

    def body(self, kind: Kind, messages: list[dict[str, str]]) -> dict[str, Any]:
        return {
            "model": self.cfg.model,
            "messages": messages,
            "stream": True,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "stream_options": {"include_usage": True},
            **THINKING[self.cfg.thinking[kind]],
        }

    def _post(self, kind: Kind, body: dict[str, Any]) -> tuple[str, str | None, dict[str, Any]]:
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "text/event-stream", "User-Agent": USER_AGENT},
        )
        req.add_unredirected_header("Authorization", "Bearer " + self._key)
        try:
            resp = self.opener(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            reason, after = _reason(e), (e.headers.get("Retry-After") if e.headers else None)
            if busy_refusal(e.code, reason, after):
                with self._lock:
                    self.busy[kind] += 1
                raise _Busy(f"HTTP {e.code}: {reason}", after) from None
            with self._lock:
                self.requests[kind] += 1
            if "daily token budget" in reason.lower():
                raise ReaderUnavailable(f"the gateway refused the request: {reason}") from None
            if e.code in RETRY_STATUS:
                raise _Retry(f"HTTP {e.code}: {reason}", after) from None
            if e.code == 400 and "personal data" in reason.lower():
                raise _Refused(f"HTTP 400: {reason}") from None
            if e.code in (401, 403):
                raise ReaderUnavailable(
                    f"the gateway refused the API key (HTTP {e.code}); check ${self.cfg.key_env}"
                ) from None
            raise ReaderUnavailable(f"the gateway answered HTTP {e.code}: {reason}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http.client.HTTPException) as e:
            with self._lock:
                self.requests[kind] += 1
            raise _Retry(f"no answer: {type(e).__name__}") from None
        with self._lock:
            self.requests[kind] += 1
        try:
            return _read_response(resp)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http.client.HTTPException) as e:
            raise _Retry(f"the stream broke: {type(e).__name__}") from None

    def ask(self, kind: Kind, messages: list[dict[str, str]]) -> tuple[str, str | None, dict[str, Any]]:
        """One answer: busy refusals waited out up to the cap, other transient failures retried."""
        body = self.body(kind, messages)
        attempt, busy_n, busy_since = 0, 0, None
        while True:
            try:
                content, finish, usage = self._post(kind, body)
                with self._lock:
                    self.usage.update({k: v for k, v in usage.items() if isinstance(v, int)})
                return content, finish, usage
            except _Retry as r:
                msg = r.args[0]
                with self._lock:
                    self.errors[msg.split(":")[0]] += 1
                after = min(float(r.after), 300.0) if r.after and str(r.after).isdigit() else 0.0
                if isinstance(r, _Busy):
                    now = self.clock()
                    busy_since = now if busy_since is None else busy_since
                    left = self.cfg.busy_wait_s - (now - busy_since)
                    if left <= 0:
                        raise ReaderUnavailable(
                            f"the gateway stayed busy for {self.cfg.busy_wait_s:g} s ({msg}); the run stops here and "
                            "can be resumed"
                        ) from None
                    wait = min(max(after, min(self.backoff_s * 2**busy_n, BUSY_STEP_MAX_S)), left)
                    busy_n += 1
                    self.log(f"reader: {msg}; the gateway is busy, again in {wait:g} s")
                    with self._lock:
                        self.busy_waited_s += wait
                    self.sleep(wait)
                    continue
                if attempt >= self.retries:
                    raise ReaderUnavailable(f"{msg} (gave up after {attempt + 1} tries)") from None
                wait = self.backoff_s * 2**attempt
                if msg.startswith("HTTP 429"):
                    wait = max(wait, BACKOFF_429_S)
                wait = max(wait, after)
                attempt += 1
                self.log(f"reader: {msg}; again in {wait:g} s")
                self.sleep(wait)

    # ------------------------------------------------------------------ readings

    def read_one(self, kind: Kind, name: str, block: str) -> tuple[ReadingRecord | None, str | None]:
        """(reading, None), or (None, why) when the answer and its one repair could not be read."""
        msgs = [{"role": "user", "content": one_prompt(kind, block)}]
        try:
            ans, finish, _ = self.ask(kind, msgs)
        except _Refused as e:
            with self._lock:
                self.refused[kind] += 1
            return None, f"refused by the gateway: {e}"
        try:
            return parse_one(ans, name), None
        except ReadingError as e:
            why = f"{e}{' (cut at max_tokens)' if finish == 'length' else ''}"
        with self._lock:
            self.repairs[kind] += 1
        shown = strip_thinking(ans)
        if shown:
            msgs = [
                *msgs,
                {"role": "assistant", "content": shown[-6000:]},
                {"role": "user", "content": REPAIR.format(why=why)},
            ]
        try:
            ans2, finish2, _ = self.ask(kind, msgs)
        except _Refused as e:
            with self._lock:
                self.refused[kind] += 1
            return None, f"refused by the gateway: {e}"
        try:
            return parse_one(ans2, name), None
        except ReadingError as e:
            return None, f"unreadable after one repair: {e}{' (cut at max_tokens)' if finish2 == 'length' else ''}"

    def read(self, kind: Kind, batch: str, names: list[str]) -> Readings:
        blocks = split_batch(batch)
        missing = [n for n in names if n not in blocks]
        if missing:
            raise ReadingError(f"not in the batch text: {', '.join(missing)}")
        self.unreadable = {}
        out: Readings = {}
        stop = threading.Event()

        def one(n: str) -> tuple[ReadingRecord | None, str | None]:
            if stop.is_set():
                return None, "not asked: the reader stopped"
            try:
                return self.read_one(kind, n, blocks[n])
            except ReaderUnavailable:
                stop.set()
                raise

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, self.cfg.jobs)) as ex:
            futs = {n: ex.submit(one, n) for n in names}
            first_error = None
            for n, f in futs.items():
                try:
                    reading, why = f.result()
                except ReaderUnavailable as e:
                    first_error = first_error or e
                    continue
                if reading is not None:
                    out[n] = reading
                elif not stop.is_set():
                    self.unreadable[n] = why or "unreadable"
        if first_error is not None:
            raise first_error
        return out

    def stats(self) -> dict[str, Any]:
        return {
            "requests": dict(self.requests),
            "busy_refusals": dict(self.busy),
            "busy_waited_s": round(self.busy_waited_s, 1),
            "repairs": dict(self.repairs),
            "refused": dict(self.refused),
            "errors": dict(self.errors),
            "usage": dict(self.usage),
        }


def _read_response(resp: Any) -> tuple[str, str | None, dict[str, Any]]:
    """(content, finish_reason, usage) of a streamed (server-sent events) or a plain JSON answer."""
    content: list[str] = []
    finish: str | None = None
    usage: dict[str, Any] = {}
    with resp:
        if "event-stream" not in (resp.headers.get("Content-Type") or ""):
            doc = json.loads(resp.read().decode("utf-8", "replace"))
            if "error" in doc:
                raise _Retry(f"gateway error: {str(doc['error'])[:200]}")
            choices: list[dict[str, Any]] = doc.get("choices") or [{}]
            ch = choices[0]
            return or_empty(ch.get("message")).get("content") or "", ch.get("finish_reason"), or_empty(doc.get("usage"))
        done = False
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                done = True
                break
            try:
                ev = json.loads(payload)
            except ValueError:
                continue
            if "error" in ev:
                raise _Retry(f"the gateway ended the answer: {str(ev['error'])[:200]}")
            usage = ev.get("usage") or usage
            for ch in or_list(ev.get("choices")):
                piece = or_empty(ch.get("delta")).get("content")
                if piece:
                    content.append(piece)
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
        if not done and finish is None:
            raise _Retry("the stream ended early")
    return "".join(content), finish, usage


# ----------------------------------------------------------------------------- Claude Code (local)

CI_VARS = ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "JENKINS_URL", "TF_BUILD")
LIMIT_WORDS = re.compile(r"(?i)usage limit|rate limit|limit reached|overloaded|credit balance|not logged in|log in")


def interactive_problem(env: Mapping[str, str] | None = None, tty: bool | None = None) -> str | None:
    """Why this process is not an interactive session on someone's own machine (None when it is): a CI variable is
    set, or no terminal is attached."""
    e = os.environ if env is None else env
    ci = [v for v in CI_VARS if e.get(v)]
    if ci:
        return f"{ci[0]} is set (a CI or automated environment)"
    if not (sys.stdin.isatty() if tty is None else tty):
        return "no terminal is attached"
    return None


def batch_prompt(kind: Kind, batch: str, names: list[str]) -> str:
    brief = rubric.prompt_text(brief_file(kind))
    rub = rubric.prompt_text("rubric.md")
    return f"{brief}\n\n{rub}\n\nThe batch ({len(names)} candidates):\n\n{batch}"


def parse_batch(text: str, names: list[str]) -> tuple[Readings, dict[str, str]]:
    """(valid readings, {name: why}) of a batch answer: the last JSON object keyed by the candidates' names; each
    entry is validated on its own, so one bad entry does not lose the others."""
    text = re.sub(r"```(?:json)?", "", strip_thinking(text))
    dec = json.JSONDecoder()
    found = None
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if is_obj(obj) and any(n in obj for n in names):
            found = obj
    if found is None:
        return {}, dict.fromkeys(names, "no JSON object keyed by the candidates' names in the answer")
    good: Readings = {}
    bad: dict[str, str] = {}
    for n in names:
        if n not in found:
            bad[n] = "no entry for it in the answer"
            continue
        try:
            good[n] = validate({n: found[n]}, [n])[n]
        except ReadingError as e:
            bad[n] = str(e)
    return good, bad


class ClaudeCodeReader:
    """Reads through the Claude Code command line on the operator's own machine, with the account it is logged in
    with (`claude -p`, the prompt on stdin, JSON output); no API key is used: ANTHROPIC_API_KEY is removed from the
    command's environment. A batch is one invocation; entries that do not validate are asked once more in a batch of
    their own, then counted unreadable. It runs in an empty temporary folder with no tools.

    It refuses to start in an automated environment (a CI variable set, or no terminal attached) unless `local` is
    given: it is meant for a person running a selection on their own computer."""

    name = "claude-code"

    def __init__(
        self,
        model: str = "claude-opus-5-5",
        effort: str = "high",
        exe: str = "claude",
        timeout: float = 3600,
        *,
        local: bool = False,
        env: Mapping[str, str] | None = None,
        tty: bool | None = None,
        run: Callable[..., Any] | None = None,
        log: Callable[[str], None] | None = None,
    ):
        why = interactive_problem(env, tty)
        if why and not local:
            raise ReaderUnavailable(
                f"the Claude Code reader runs only in an interactive session on your own machine, and {why}; "
                "pass --local to run it here anyway"
            )
        import shutil
        import subprocess

        path = shutil.which(exe, path=(os.environ if env is None else env).get("PATH"))
        if path is None:
            raise ReaderUnavailable(f"no `{exe}` command on PATH (the Claude Code command line)")
        self.exe, self.model, self.effort, self.timeout = path, model, effort, timeout
        self.env = {k: v for k, v in (os.environ if env is None else env).items() if k != "ANTHROPIC_API_KEY"}
        self.run = run or subprocess.run
        self.log = log or _quiet
        self.requests: Counter[str] = Counter()
        self.repairs: Counter[str] = Counter()
        self.cost_usd = 0.0
        self.unreadable: dict[str, str] = {}

    def command(self) -> list[str]:
        return [
            self.exe,
            "-p",
            "--output-format",
            "json",
            "--model",
            self.model,
            "--effort",
            self.effort,
            "--tools",
            "",
            "--no-session-persistence",
        ]

    def ask(self, kind: Kind, prompt: str) -> str:
        import subprocess
        import tempfile

        self.requests[kind] += 1
        with tempfile.TemporaryDirectory(prefix="p2m-reader-") as cwd:
            try:
                p = self.run(
                    self.command(),
                    input=prompt,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    cwd=cwd,
                    env=self.env,
                )
            except subprocess.TimeoutExpired:
                raise ReaderUnavailable(f"claude did not answer within {self.timeout:g} s") from None
        out = (p.stdout or "").strip()
        try:
            doc = json.loads(out)
        except ValueError:
            doc = None
        if p.returncode != 0 or not is_obj(doc) or doc.get("is_error"):
            detail = (doc or {}).get("result") if is_obj(doc) else None
            detail = str(detail or (p.stderr or out or "").strip())[-300:]
            raise ReaderUnavailable(f"claude failed (exit {p.returncode}): {detail}")
        self.cost_usd += float(doc.get("total_cost_usd") or 0.0)
        return str(doc.get("result") or "")

    def read(self, kind: Kind, batch: str, names: list[str]) -> Readings:
        self.unreadable = {}
        good, bad = parse_batch(self.ask(kind, batch_prompt(kind, batch, names)), names)
        if bad:
            self.repairs[kind] += 1
            blocks = split_batch(batch)
            again = [n for n in names if n in bad and n in blocks]
            sub = "".join(SEP + "\n" + blocks[n] + "\n" for n in again)
            good2, bad2 = parse_batch(self.ask(kind, batch_prompt(kind, sub, again)), again) if again else ({}, bad)
            good.update(good2)
            self.unreadable = {n: f"unreadable after one repair: {bad2.get(n, bad[n])}" for n in bad if n not in good}
        return good

    def stats(self) -> dict[str, Any]:
        return {"requests": dict(self.requests), "repairs": dict(self.repairs), "cost_usd": round(self.cost_usd, 4)}


class ByRole:
    """One backend for first readings and another for checks."""

    def __init__(self, first: ReaderBackend, check: ReaderBackend):
        self.roles: dict[Kind, ReaderBackend] = {"first": first, "check": check}
        self.name = first.name if first is check else f"{first.name}/{check.name}"
        self.unreadable: dict[str, str] = {}

    def label(self, kind: Kind) -> str:
        return f"{self.roles[kind].name}-{kind}"

    @property
    def requests(self) -> Counter[str]:
        return Counter({k: getattr(b, "requests", Counter()).get(k, 0) for k, b in self.roles.items()})

    def read(self, kind: Kind, batch: str, names: list[str]) -> Readings:
        b = self.roles[kind]
        out = b.read(kind, batch, names)
        self.unreadable = dict(getattr(b, "unreadable", None) or {})
        return out

    def stats(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, b in self.roles.items():
            s: Callable[[], dict[str, Any]] | None = getattr(b, "stats", None)
            out[k] = {"backend": b.name, **(s() if callable(s) else {})}
        return out


def label(reader: ReaderBackend, kind: Kind) -> str:
    """The `reader` / `checked_by` name a reading records."""
    f: Callable[[Kind], str] | None = getattr(reader, "label", None)
    return f(kind) if callable(f) else f"{reader.name}-{kind}"


def backend(
    name: str,
    recorded: Readings | None = None,
    qwen: QwenConfig | None = None,
    claude: ClaudeCodeConfig | None = None,
    **kw: Any,
) -> ReaderBackend:
    """One backend by name. `claude` is the ClaudeCodeConfig; `kw` goes to the Qwen or Claude Code reader."""
    if name == "qwen":
        return QwenReader(qwen, **{k: v for k, v in kw.items() if k in ("api_key", "env", "opener", "log")})
    if name == "claude-code":
        c = claude
        args: dict[str, Any] = {"model": c.model, "effort": c.effort, "exe": c.exe, "timeout": c.timeout} if c else {}
        return ClaudeCodeReader(**args, **{k: v for k, v in kw.items() if k in ("local", "env", "tty", "run", "log")})
    if name == "anthropic":
        return AnthropicReader()
    if name == "recorded":
        return RecordedReader(recorded or {})
    raise ValueError(f"reader {name!r}: qwen, claude-code, anthropic or recorded")


def for_roles(first: str, check: str, recorded: Readings | None = None, **kw: Any) -> ReaderBackend:
    """The run's reader: `first` for first readings, `check` for checks (one backend when they are the same)."""
    a = backend(first, recorded, **kw)
    if check == first:
        return a
    return ByRole(a, backend(check, recorded, **kw))
