# SPDX-License-Identifier: Apache-2.0
"""The Qwen reader against a fake transport and a local fake server: no request leaves the machine."""

from __future__ import annotations

import email.message
import io
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

import pytest

from prove2me_agent.selection import readers
from prove2me_agent.selection.config import QwenConfig

KEY = "sk-test-not-a-real-key"
BATCH = (
    readers.SEP
    + "\nNAME: P.a\nTITLE: t\nNL: x\nPREAMBLE+STATEMENT:\ntheorem a : True := sorry\n"
    + readers.SEP
    + "\nNAME: P.b\nTITLE: t\nNL: y\nPREAMBLE+STATEMENT:\ntheorem b : True := sorry\n"
)
GOOD = json.dumps(
    {"signals": ["finite", "short_chain", "standard"], "note": "simp", "trivial": False, "uncertain": False}
    | {"false_risk": False}
)


def sse(*pieces: str, finish: str = "stop") -> list[bytes]:
    lines = [
        b"data: " + json.dumps({"choices": [{"delta": {"content": p}, "finish_reason": None}]}).encode() + b"\n\n"
        for p in pieces
    ]
    lines.append(b"data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}).encode() + b"\n\n")
    lines.append(b"data: " + json.dumps({"choices": [], "usage": {"completion_tokens": 7}}).encode() + b"\n\n")
    lines.append(b"data: [DONE]\n\n")
    return lines


class Resp:
    def __init__(self, lines: list[bytes]):
        self.lines = lines
        self.headers = {"Content-Type": "text/event-stream"}

    def __enter__(self):
        return self

    def __exit__(self, *a: Any):
        return False

    def __iter__(self):
        return iter(self.lines)


def http_error(code: int, message: str, retry_after: str | None = None) -> urllib.error.HTTPError:
    hdrs = email.message.Message()
    if retry_after:
        hdrs["Retry-After"] = retry_after
    body = io.BytesIO(json.dumps({"error": {"message": message}}).encode())
    return urllib.error.HTTPError("http://fake/v1/chat/completions", code, message, hdrs, body)


class Fake:
    """An opener that plays a script: each item is a list of SSE lines (an answer) or an HTTPError (raised)."""

    def __init__(self, *script: Any):
        self.script = list(script)
        self.bodies: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.lock = threading.Lock()

    def __call__(self, req: urllib.request.Request, timeout: float) -> Resp:
        with self.lock:
            self.bodies.append(json.loads(cast(bytes, req.data)))
            self.headers.append({**req.headers, **req.unredirected_hdrs})
            item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return Resp(item)


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept: list[float] = []

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s

    def __call__(self) -> float:
        return self.t


def reader(fake: Fake, cfg: QwenConfig | None = None, clock: Clock | None = None, **kw: Any) -> readers.QwenReader:
    clock = clock or Clock()
    return readers.QwenReader(cfg or QwenConfig(), api_key=KEY, opener=fake, sleep=clock.sleep, clock=clock, **kw)


def test_prompt_is_one_candidate_with_the_rubric() -> None:
    p = readers.one_prompt("check", "NAME: P.a\nTITLE: t")
    assert "entry for every candidate" not in p and "This request holds one candidate" in p
    assert '"recursive_def": false' in p and "## Signals" in p and "NAME: P.a" in p
    assert "SPDX" not in p
    assert '"recursive_def"' not in readers.one_prompt("first", "NAME: P.a")


def test_request_shape_and_thinking_per_role() -> None:
    fake = Fake(sse("<think>hm</think>", GOOD), sse(GOOD))
    r = reader(fake)
    assert set(r.read("first", BATCH, ["P.a"])) == {"P.a"}
    r.read("check", BATCH, ["P.b"])
    first, check = fake.bodies
    assert first["model"] == "qwen3.8-27b-q3" and first["stream"] is True and first["temperature"] == 0.2
    assert first["max_tokens"] == 16384 and first["stream_options"] == {"include_usage": True}
    assert first["thinking_budget_tokens"] == 1024 and "thinking_budget_tokens" not in check
    assert set(check) == {"model", "messages", "stream", "max_tokens", "temperature", "stream_options"}
    assert first["messages"][0]["role"] == "user" and "NAME: P.a" in first["messages"][0]["content"]
    h = {k.lower(): v for k, v in fake.headers[0].items()}
    assert h["authorization"] == "Bearer " + KEY and h["accept"] == "text/event-stream"
    assert KEY not in repr(r) and r.requests == {"first": 1, "check": 1}
    off_fake = Fake(sse(GOOD))
    off = reader(off_fake, QwenConfig(thinking={"first": "off", "check": "low"}))
    off.read("first", BATCH, ["P.a"])
    assert off_fake.bodies[0]["chat_template_kwargs"] == {"enable_thinking": False}


def test_parsing_is_strict_and_accepts_a_keyed_object() -> None:
    assert readers.parse_one("<think>{x}</think>```json\n" + GOOD + "\n```", "P.a")["signals"] == [
        "finite",
        "short_chain",
        "standard",
    ]
    assert readers.parse_one('{"P.a": ' + GOOD + "}", "P.a").get("note") == "simp"
    for bad in ("no json here", '{"signals": ["easy"]}', '{"signals": "finite"}', '{"signals": [], "trivial": "no"}'):
        with pytest.raises(readers.ReadingError):
            readers.parse_one(bad, "P.a")


def test_a_malformed_answer_gets_one_repair() -> None:
    fake = Fake(sse("I think it is easy."), sse(GOOD))
    r = reader(fake)
    out = r.read("first", BATCH, ["P.a"])
    assert out["P.a"]["signals"] == ["finite", "short_chain", "standard"] and r.unreadable == {}
    assert r.repairs == {"first": 1} and r.requests == {"first": 2}
    msgs = fake.bodies[1]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"] and "could not be read" in msgs[2]["content"]


def test_twice_malformed_is_unreadable_never_a_default() -> None:
    fake = Fake(sse('{"signals": ["easy"]}'), sse("still no"), sse(GOOD))
    r = reader(fake)
    out = r.read("first", BATCH, ["P.a", "P.b"])
    assert list(out) == ["P.b"] and "unreadable after one repair" in r.unreadable["P.a"]


def test_busy_gateway_is_waited_out_then_read() -> None:
    busy = "all nodes serving qwen3.8-27b-q3 are busy; try again shortly"
    fake = Fake(http_error(503, busy, "5"), http_error(503, busy), sse(GOOD))
    clock = Clock()
    r = reader(fake, clock=clock)
    assert "P.a" in r.read("first", BATCH, ["P.a"])
    assert r.busy == {"first": 2} and r.requests == {"first": 1}
    assert clock.slept == [10.0, 20.0] and r.busy_waited_s == 30.0


def test_busy_past_the_cap_is_a_clear_error() -> None:
    busy = "all nodes serving qwen3.8-27b-q3 are busy; try again shortly"
    fake = Fake(*[http_error(503, busy) for _ in range(20)])
    clock = Clock()
    r = reader(fake, QwenConfig(busy_wait_s=100), clock=clock)
    with pytest.raises(readers.ReaderUnavailable, match="stayed busy for 100 s") as e:
        r.read("first", BATCH, ["P.a"])
    assert KEY not in str(e.value) and sum(clock.slept) == 100


def test_transient_errors_are_retried_then_given_up() -> None:
    r = reader(Fake(http_error(502, "bad gateway"), sse(GOOD)))
    assert "P.a" in r.read("first", BATCH, ["P.a"]) and r.errors == {"HTTP 502": 1}
    r2 = reader(Fake(*[http_error(500, "oops") for _ in range(3)]))
    with pytest.raises(readers.ReaderUnavailable, match="gave up after 3 tries"):
        r2.read("first", BATCH, ["P.a"])
    clock = Clock()
    r3 = reader(Fake(http_error(429, "too many concurrent requests"), sse(GOOD)), clock=clock)
    r3.read("first", BATCH, ["P.a"])
    assert clock.slept == [30.0]


def test_a_content_refusal_skips_the_candidate_not_the_run() -> None:
    pii = "This looks like personal data (a payment card number). Personal data isn't allowed in chats on AIs@home"
    r = reader(Fake(http_error(400, pii), sse(GOOD)))
    out = r.read("first", BATCH, ["P.a", "P.b"])
    assert list(out) == ["P.b"] and r.unreadable["P.a"].startswith("refused by the gateway: HTTP 400: This looks")
    assert r.refused == {"first": 1} and r.stats()["refused"] == {"first": 1}
    r2 = reader(Fake(sse("no json"), http_error(400, pii), sse(GOOD)))  # refused on the repair re-ask
    assert list(r2.read("first", BATCH, ["P.a", "P.b"])) == ["P.b"] and r2.refused == {"first": 1}
    with pytest.raises(readers.ReaderUnavailable, match="HTTP 400"):
        reader(Fake(http_error(400, "bad request"))).read("first", BATCH, ["P.a"])


def test_a_refused_key_names_the_variable_not_the_key() -> None:
    r = reader(Fake(http_error(401, "invalid key")))
    with pytest.raises(readers.ReaderUnavailable) as e:
        r.read("first", BATCH, ["P.a"])
    assert "P2M_QWEN_API_KEY" in str(e.value) and KEY not in str(e.value)
    with pytest.raises(readers.ReaderUnavailable, match="P2M_QWEN_API_KEY"):
        readers.QwenReader(QwenConfig(), env={})
    assert readers.QwenReader(QwenConfig(key_env="MY_KEY"), env={"MY_KEY": KEY})._key == KEY  # pyright: ignore[reportPrivateUsage] - the key the reader took is what is tested


def test_jobs_read_at_once() -> None:
    fake = Fake(sse(GOOD), sse(GOOD))
    r = reader(fake, QwenConfig(jobs=2))
    assert set(r.read("check", BATCH, ["P.a", "P.b"])) == {"P.a", "P.b"} and r.requests == {"check": 2}


def test_against_a_local_server() -> None:
    """The real urllib path: a streamed answer from a server on 127.0.0.1."""
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for line in sse("<think>route</think>", GOOD[:20], GOOD[20:]):
                self.wfile.write(line)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class names it
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        cfg = QwenConfig(base_url=f"http://127.0.0.1:{srv.server_address[1]}/v1")
        r = readers.QwenReader(cfg, api_key=KEY)
        out = r.read("first", BATCH, ["P.b"])
    finally:
        srv.shutdown()
    assert out["P.b"].get("note") == "simp" and seen["path"] == "/v1/chat/completions"
    assert seen["auth"] == "Bearer " + KEY and seen["body"]["thinking_budget_tokens"] == 1024
    assert r.usage["completion_tokens"] == 7


def test_config_readers_per_role_and_the_environment() -> None:
    from prove2me_agent.selection.config import Config

    c = Config.from_env({})
    assert (
        c.readers == {"first": "qwen", "check": "claude-code"}
        and c.qwen.base_url == "https://api.aisathome.org/v1"
        and c.qwen.jobs == 1
    )
    assert c.qwen.model == "qwen3.8-27b-q3" and c.qwen.thinking == {"first": "budget1k", "check": "default"}
    c = Config.from_env(
        {
            "P2M_QWEN_BASE_URL": "http://h/v1/",
            "P2M_QWEN_THINKING_CHECK": "low",
            "P2M_QWEN_JOBS": "2",
            "P2M_QWEN_BUSY_WAIT_S": "60",
            "P2M_QWEN_KEY_ENV": "K",
        }
    )
    assert (c.qwen.base_url, c.qwen.thinking["check"], c.qwen.jobs, c.qwen.busy_wait_s, c.qwen.key_env) == (
        "http://h/v1",
        "low",
        2,
        60.0,
        "K",
    )
    with pytest.raises(SystemExit):
        Config.from_env({"P2M_READER_CHECK": "gpt"})
    assert Config.from_env({"P2M_READER_FIRST": "claude-code"}).readers["first"] == "claude-code"
    with pytest.raises(ValueError, match="thinking"):
        readers.QwenReader(QwenConfig(thinking={"first": "lots", "check": "default"}), api_key=KEY)
    assert isinstance(readers.backend("qwen", qwen=QwenConfig(), api_key=KEY), readers.QwenReader)
