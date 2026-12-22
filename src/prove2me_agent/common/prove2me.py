# SPDX-License-Identifier: Apache-2.0
"""The prove2me API client the selection and the runtime share: paced, counted, the token in memory only.

The key is exchanged for an access token (POST /agent/refresh) when one is needed; both stay in this process's
memory, nothing is written anywhere, and nothing here prints either. Response fields that look like credentials or
e-mail addresses are redacted before anyone sees them. Every request is counted in `requests` (the token refresh
included), and `cap` is a hard limit on them: a request that would pass it is refused before it is sent
(`BudgetSpent`).

How a GET that prove2me did not answer usefully (429, 5xx) is retried is the caller's `Policy`:

- `SELECTION` (the selection's read-only client, the default): wait `pace_before` (0.2 s) before every GET, retry
  once after 60 s (longer when a 429's Retry-After asks for it), then stop the run (`StopRun`): a busy server is a
  reason to stop, not to push. A network error is raised as it is.
- `SUBMIT` (the runtime's submit task): retry a GET, a network error or an unreadable answer included, after each of
  5, 20, 60, 180 and 300 s (a 429's Retry-After lengthens the wait), then raise `Transient`; a quarter second after
  every answered GET. The token refresh is retried the same way.

An API key that prove2me refuses (HTTP 401 on the token refresh: keys expire, and can be revoked) raises `KeyRejected`,
whose message begins "prove2me key expired or revoked", and the client's log gets the same line, under either policy:
it is never retried, and it reads the same in every log. A GET answered 401 with a token in hand is logged with those
words too, and answered to the caller as before.

`post` sends one request and never retries: the one POST of a proof is its caller's (runtime.submit), which must
tell "never sent" from "may have reached prove2me".

The transport is a parameter (`transport(method, url, headers, body, timeout)`, returning the status, the body and,
optionally, the Retry-After header), so tests never reach the network. `urllib_transport` follows redirects (the
selection's); `no_redirect_transport` answers a redirect with its status and never sends the token on (the
runtime's).
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, assert_never, cast

SELECTION_USER_AGENT = "prove2me-selection/0.1 (read-only)"
TOKEN_MARGIN_S = 120  # refresh the access token when it has less than this left
TOKEN_TTL_S = 3000  # an access token whose answer gives no expiry is taken to last this long
_SECRET_KEY = re.compile(r"token|api_key|password|email", re.I)

Exhausted = Literal["stop", "transient"]


class StopRun(RuntimeError):
    """prove2me answered 429 or 5xx on every try of a GET (policy `SELECTION`): the run stops."""


KEY_REJECTED = "prove2me key expired or revoked"


class KeyRejected(RuntimeError):
    """prove2me refused the API key (HTTP 401 on the token refresh)."""


class BudgetSpent(RuntimeError):
    """The next request would pass the client's cap; it was not sent."""


class Transient(RuntimeError):
    """prove2me did not answer usefully (the network, an unreadable answer, 429, 5xx) after every try (policy
    `SUBMIT`)."""


@dataclass(frozen=True, kw_only=True)
class Policy:
    """How a GET (and the token refresh) is retried; see the module docstring."""

    waits: tuple[float, ...]  # the waits between tries
    exhausted: Exhausted  # what a GET raises after its last try
    network: bool  # a network error or an unreadable answer is retried too (else raised as it is)
    retry_after: bool  # a 429's Retry-After lengthens the wait
    refresh_retries: bool  # the token refresh is retried as a GET
    pace_before: float  # seconds before every GET try
    pace_after: float  # seconds after every answered GET
    refresh_timeout: float


SELECTION = Policy(
    waits=(60.0,),
    exhausted="stop",
    network=False,
    retry_after=True,
    refresh_retries=False,
    pace_before=0.2,
    pace_after=0.0,
    refresh_timeout=30.0,
)
SUBMIT = Policy(
    waits=(5.0, 20.0, 60.0, 180.0, 300.0),
    exhausted="transient",
    network=True,
    retry_after=True,
    refresh_retries=True,
    pace_before=0.0,
    pace_after=0.25,
    refresh_timeout=60.0,
)

# a transport answers the status and the body, and may add the Retry-After header
Answer = tuple[int, bytes] | tuple[int, bytes, str | None]
Transport = Callable[[str, str, dict[str, str], bytes | None, float], Answer]


class Client(Protocol):
    """What the selection needs from a client. `requests` counts every request sent (a fake counts its answers)."""

    requests: int
    cap: int | None

    def get(self, path: str) -> tuple[int, Any]: ...


def redact(obj: Any) -> Any:
    """`obj` with the values of credential-like and e-mail keys replaced."""
    if isinstance(obj, dict):
        d = cast(dict[str, Any], obj)
        return {k: "[REDACTED]" if _SECRET_KEY.search(k) else redact(v) for k, v in d.items()}
    if isinstance(obj, list):
        return [redact(x) for x in cast(list[Any], obj)]
    return obj


def urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Answer:
    """urllib, following redirects (the selection's transport)."""
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), r.headers.get("Retry-After")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Retry-After")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a: Any, **_k: Any) -> None:
        return None


_OPEN = urllib.request.build_opener(_NoRedirect()).open


def no_redirect_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Answer:
    """urllib without redirects: a 3xx is an answer, and the token is never sent on to a redirect's target."""
    plain = {k: v for k, v in headers.items() if k.lower() != "authorization"}
    req = urllib.request.Request(url, data=body, headers=plain, method=method)
    for k, v in headers.items():
        if k.lower() == "authorization":
            req.add_unredirected_header(k, v)
    try:
        with _OPEN(req, timeout=timeout) as r:
            return r.status, r.read(), r.headers.get("Retry-After")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Retry-After")


def _retry_after(value: str | None) -> float:
    return float(value) if value is not None and value.strip().isdigit() else 0.0


@dataclass
class Prove2meClient:
    """The live client (see the module docstring). `api_key` is the key, or a callable that returns it when the
    token is first needed (the runtime's submit task reads its key from the key store only then)."""

    base_url: str
    api_key: str | Callable[[], str] = field(repr=False)
    policy: Policy = SELECTION
    user_agent: str = SELECTION_USER_AGENT
    cap: int | None = None
    transport: Transport = urllib_transport
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    log: Callable[[str], None] | None = None
    requests: int = 0
    n429: int = 0
    n5xx: int = 0
    stopped: str | None = None
    platform_version: str | None = None
    _token: dict[str, Any] = field(default_factory=dict[str, Any], repr=False)

    def _say(self, msg: str) -> None:
        if self.log is not None:
            self.log(msg)

    def _expires(self) -> float:
        """The access token's expiry in seconds since the epoch (the API gives a number or an ISO time)."""
        v = self._token.get("expires_at", 0)
        if isinstance(v, str):
            return dt.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        return float(v)

    def _refresh_due(self) -> bool:
        return not self._token or self._expires() - self.clock() < TOKEN_MARGIN_S + 60

    def _check_cap(self) -> None:
        if self.cap is not None and self.requests + 1 + int(self._refresh_due()) > self.cap:
            raise BudgetSpent(f"request cap {self.cap} reached ({self.requests} sent)")

    def _key(self) -> str:
        key = self.api_key() if callable(self.api_key) else self.api_key
        if not key:
            raise RuntimeError("no prove2me API key (see the README, Configuration)")
        return key.strip()

    def _headers(self, **extra: str) -> dict[str, str]:
        return {"User-Agent": self.user_agent, "Accept": "application/json", **extra}

    def _refresh_once(self) -> Answer:
        body = json.dumps({"api_key": self._key()}).encode()
        self.requests += 1
        return self.transport(
            "POST",
            self.base_url + "/agent/refresh",
            self._headers(**{"Content-Type": "application/json"}),
            body,
            self.policy.refresh_timeout,
        )

    def _refresh(self) -> None:
        p = self.policy
        tries = (*p.waits, None) if p.refresh_retries else (None,)
        for i, wait in enumerate(tries):
            try:
                ans = self._refresh_once()
                if ans[0] == 401:
                    msg = f"{KEY_REJECTED} (HTTP 401 on the token refresh)"
                    self._say(msg)
                    raise KeyRejected(msg)
                if ans[0] == 200:
                    d = json.loads(ans[1])
                    tok = {"access_token": d["access_token"], "expires_at": d.get("expires_at") or 0}
                    if not tok["expires_at"]:
                        tok["expires_at"] = self.clock() + TOKEN_TTL_S
                    self._token = tok
                    self.platform_version = d.get("version")
                    self._say(f"auth ok, platform version {self.platform_version}")
                    return
                if not p.refresh_retries:
                    raise RuntimeError(f"prove2me token refresh failed (HTTP {ans[0]})")
                if ans[0] != 429 and ans[0] < 500:
                    raise RuntimeError(f"prove2me auth: HTTP {ans[0]}")  # the submit task's words
                why = f"HTTP {ans[0]}"
            except (OSError, ValueError, KeyError) as e:
                if not p.refresh_retries:
                    raise
                why = type(e).__name__
            if wait is None:
                raise Transient(f"prove2me auth: {why} after {i + 1} tries")
            self._say(f"auth: {why}; again in {wait:g} s")
            self.sleep(wait)

    def token(self) -> str:
        """The access token (refreshed when it has less than TOKEN_MARGIN_S left)."""
        if not self._token or self._expires() - self.clock() < TOKEN_MARGIN_S:
            self._refresh()
        return str(self._token["access_token"])

    def get(self, path: str) -> tuple[int, Any]:
        p = self.policy
        tries = (*p.waits, None)
        code, why = 0, ""
        for wait in tries:
            self._check_cap()
            if p.pace_before:
                self.sleep(p.pace_before)
            headers = self._headers(Authorization="Bearer " + self.token())
            self.requests += 1
            try:
                ans = self.transport("GET", self.base_url + path, headers, None, 60)
                code = ans[0]
                if 200 <= code < 300:
                    out = code, redact(json.loads(ans[1]))
                    if p.pace_after:
                        self.sleep(p.pace_after)
                    return out
            except (OSError, ValueError) as e:
                if not p.network:
                    raise
                why = type(e).__name__
            else:
                if code != 429 and code < 500:
                    if code == 401:
                        self._say(f"GET {path.split('?')[0]}: HTTP 401 ({KEY_REJECTED}, or its token refused)")
                    return code, {"error": ans[1][:300].decode(errors="replace")}
                why = f"HTTP {code}"
                if code == 429:
                    self.n429 += 1
                    if p.retry_after and wait is not None and len(ans) == 3:
                        wait = max(wait, _retry_after(ans[2]))
                else:
                    self.n5xx += 1
            if wait is None:
                break
            self._say(f"GET {path.split('?')[0]}: {why}; again in {wait:g} s")
            self.sleep(wait)
        match p.exhausted:
            case "stop":
                times = "twice" if len(tries) == 2 else f"{len(tries)} times"
                self.stopped = f"HTTP {code} {times} on {path.split('?')[0]}"
                raise StopRun(self.stopped)
            case "transient":
                raise Transient(f"GET {path.split('?')[0]}: {why} after {len(tries)} tries")
            case _:
                assert_never(p.exhausted)

    def post(self, path: str, body: bytes, content_type: str, timeout: float) -> tuple[int, bytes]:
        """One POST with the token: (status, body). Never retried; a network error is raised as the transport raised
        it (the caller tells "never sent" from "may have reached prove2me")."""
        self._check_cap()
        headers = self._headers(**{"Content-Type": content_type, "Authorization": "Bearer " + self.token()})
        self.requests += 1
        ans = self.transport("POST", self.base_url + path, headers, body, timeout)
        return ans[0], ans[1]

    def close(self) -> None:
        """Forget the token."""
        self._token = {}
