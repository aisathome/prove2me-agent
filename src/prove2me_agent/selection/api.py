# SPDX-License-Identifier: Apache-2.0
"""A read-only prove2me API client for selections: paced, counted, capped.

Every GET waits `pace` seconds first, so a selection never sends prove2me more than about two requests a second. A
429 or 5xx answer is retried once after `backoff_s`; a second one stops the run (`StopRun`), because a busy server is
a reason to stop, not to push. `cap` is a hard limit on the requests this client sends (the token refresh included):
a request that would pass it is refused before it is sent (`BudgetSpent`), which is how a run's lookup budget holds.

The only non-GET request is the token refresh (POST /agent/refresh with the API key). Response fields that look
like credentials or e-mail addresses are redacted before anyone sees them.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

USER_AGENT = "prove2me-selection/0.1 (read-only)"
TOKEN_MARGIN_S = 120  # refresh the access token when it has less than this left
_SECRET_KEY = re.compile(r"token|api_key|password|email", re.I)


class StopRun(RuntimeError):
    """prove2me answered 429 or 5xx twice in a row: the run stops."""


class BudgetSpent(RuntimeError):
    """The next request would pass the client's cap; it was not sent."""


class Client(Protocol):
    """What the selection needs from a client. `requests` counts every request sent (a fake counts its answers)."""

    requests: int
    cap: int | None

    def get(self, path: str) -> tuple[int, Any]: ...


def redact(obj: Any) -> Any:
    """`obj` with the values of credential-like and e-mail keys replaced."""
    if isinstance(obj, dict):
        return {k: "[REDACTED]" if _SECRET_KEY.search(k) else redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(x) for x in obj]
    return obj


def _http(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


@dataclass
class Prove2meClient:
    """The live client. `transport(method, url, headers, body, timeout) -> (status, bytes)` is urllib by default."""

    base_url: str
    api_key: str = field(repr=False)
    pace: float = 0.5
    backoff_s: float = 60.0
    cap: int | None = None
    transport: Callable[[str, str, dict, bytes | None, float], tuple[int, bytes]] = _http
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    requests: int = 0
    n429: int = 0
    n5xx: int = 0
    stopped: str | None = None
    platform_version: str | None = None
    _token: dict = field(default_factory=dict, repr=False)

    def _expires(self) -> float:
        """The access token's expiry in seconds since the epoch (the API gives a number or an ISO time)."""
        v = self._token.get("expires_at", 0)
        if isinstance(v, str):
            return dt.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        return float(v)

    def _refresh_due(self) -> bool:
        return not self._token or self._expires() - self.clock() < TOKEN_MARGIN_S + 60

    def _check_cap(self):
        if self.cap is not None and self.requests + 1 + int(self._refresh_due()) > self.cap:
            raise BudgetSpent(f"request cap {self.cap} reached ({self.requests} sent)")

    def _access_token(self) -> str:
        if not self._token or self._expires() - self.clock() < TOKEN_MARGIN_S:
            if not self.api_key:
                raise RuntimeError("no prove2me API key (see the README, Configuration)")
            self.requests += 1
            code, raw = self.transport(
                "POST",
                self.base_url + "/agent/refresh",
                {"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"},
                json.dumps({"api_key": self.api_key}).encode(),
                30,
            )
            if code != 200:
                raise RuntimeError(f"prove2me token refresh failed (HTTP {code})")
            self._token = json.loads(raw)
            self.platform_version = self._token.get("version")
        return self._token["access_token"]

    def _once(self, path: str) -> tuple[int, Any]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Authorization": "Bearer " + self._access_token(),
        }
        self.requests += 1
        code, raw = self.transport("GET", self.base_url + path, headers, None, 60)
        if 200 <= code < 300:
            return code, redact(json.loads(raw))
        return code, {"error": raw[:300].decode(errors="replace")}

    def get(self, path: str) -> tuple[int, Any]:
        for attempt in (0, 1):
            self._check_cap()
            self.sleep(self.pace)
            code, data = self._once(path)
            if code != 429 and code < 500:
                return code, data
            if code == 429:
                self.n429 += 1
            else:
                self.n5xx += 1
            if attempt == 0:
                self.sleep(self.backoff_s)
        self.stopped = f"HTTP {code} twice on {path.split('?')[0]}"
        raise StopRun(self.stopped)


# ----------------------------------------------------------------------------- the endpoints a selection reads


def q(s: str) -> str:
    return urllib.parse.quote(s, safe="")


PAGE = 200


def open_theorems_path(rev: str, offset: int, limit: int = PAGE) -> str:
    return f"/theorems?status=Open&sort=newest&view=full&limit={limit}&offset={offset}&env={rev}"


def siblings_path(ns_query: str) -> str:
    return f"/theorems?view=full&limit=200&q={q(ns_query)}"


def submissions_path(tid: str) -> str:
    return f"/theorems/{tid}/submissions?limit=50"


def decompositions_path(tid: str) -> str:
    return f"/theorems/{tid}/decompositions"


def theorem_path(tid: str) -> str:
    return f"/theorems/{tid}"


def missions_path(tid: str) -> str:
    return f"/theorems/{tid}/missions"


def mission_search_path(name: str) -> str:
    return f"/missions?limit=10&q={q(name[:150])}"


def graph_path(tid: str) -> str:
    return f"/theorems/{tid}/graph?depth=10"


def definition_path(name: str) -> str:
    return f"/definitions?view=full&limit=5&definition_name={q(name)}"


def definitions_batch_path(names: Iterable[str], limit: int = 5) -> str:
    return f"/definitions?view=full&limit={limit}&" + "&".join(f"q={q(n)}" for n in names)
