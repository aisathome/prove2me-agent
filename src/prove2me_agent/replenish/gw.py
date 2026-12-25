# SPDX-License-Identifier: Apache-2.0
"""The gateway, as the replenisher reads and writes it.

Public reads (no key): the task list (`selection.tasklist.fetch`), the project's campaigns (`GET
/v1/projects/{project}/campaigns`, paged by `next`) and `/v1/stats/pressure?range=7d` (hourly buckets). Writes take
the project's key (P2M_QUEUE_KEY, the file that holds it): a campaign's PUT, PATCH and DELETE, its priority, and the
replenisher's heartbeat. Each call returns (status, body); a network failure raises OSError.

Environment: P2M_GATEWAY (default the public gateway), P2M_QUEUE_PROJECT (default prove2me), P2M_QUEUE_KEY.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from prove2me_agent.selection import tasklist

Json = dict[str, Any]
USER_AGENT = "prove2me-replenish/0.1"
PRESSURE_RANGE = "7d"
CAMPAIGN_PAGE = 200
MAX_PAGES = 50


class Api(Protocol):
    """What the replenisher calls: `get` a public path (`/v1/...`), `call` a project path (`/campaigns/...`), with the
    key unless `auth` is False."""

    @property
    def base(self) -> str: ...

    @property
    def project(self) -> str: ...

    @property
    def keyed(self) -> bool: ...

    def get(self, path: str) -> Json: ...

    def call(
        self,
        method: str,
        path: str,
        body: Json | None = None,
        auth: bool = True,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, Json]: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise urllib.error.HTTPError(req.full_url, code, f"redirect refused ({code})", headers, fp)


class Client:
    def __init__(self, base: str, project: str, key_file: Path | None, timeout: float = 30) -> None:
        self._base, self._project, self.key_file, self.timeout = base.rstrip("/"), project, key_file, timeout
        self._key: str | None = None
        self._open = urllib.request.build_opener(_NoRedirect()).open

    @property
    def base(self) -> str:
        return self._base

    @property
    def project(self) -> str:
        return self._project

    @property
    def keyed(self) -> bool:
        return self.key_file is not None and self.key_file.is_file()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Client:
        e = os.environ if env is None else env
        key = e.get("P2M_QUEUE_KEY", "").strip()
        return cls(
            e.get("P2M_GATEWAY", "").strip() or tasklist.GATEWAY,
            e.get("P2M_QUEUE_PROJECT", "").strip() or tasklist.PROJECT,
            Path(key).expanduser() if key else None,
        )

    def _send(self, req: urllib.request.Request) -> tuple[int, Json]:
        try:
            with self._open(req, timeout=self.timeout) as r:
                raw = r.read()
                return r.status, cast(Json, json.loads(raw)) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                body: object = json.loads(raw) if raw else {}
            except ValueError:
                body = {"error": raw[:200].decode("utf-8", "replace")}
            return e.code, cast(Json, body) if isinstance(body, dict) else {}

    def get(self, path: str) -> Json:
        req = urllib.request.Request(
            self._base + path, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        code, body = self._send(req)
        if code != 200:
            raise OSError(f"GET {path}: HTTP {code} {body.get('error', '')}")
        return body

    def call(
        self,
        method: str,
        path: str,
        body: Json | None = None,
        auth: bool = True,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, Json]:
        url = f"{self._base}/v1/projects/{urllib.parse.quote(self._project, safe='')}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            url, data=data, method=method, headers={"Content-Type": "application/json", "User-Agent": USER_AGENT}
        )
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        if auth:
            if not self.keyed or self.key_file is None:
                raise OSError("no project key (P2M_QUEUE_KEY): a write needs it")
            if self._key is None:
                self._key = self.key_file.read_text().strip()
            req.add_unredirected_header("Authorization", "Bearer " + self._key)
        return self._send(req)


def tasks(api: Api, now: str) -> tasklist.TaskList:
    return tasklist.fetch(now, api.base, api.project, get=lambda url: api.get(url[len(api.base) :]))


def campaigns(api: Api) -> list[Json]:
    """Every campaign of the project, newest first."""
    out: list[Json] = []
    after: str | None = None
    for _ in range(MAX_PAGES):
        q = f"?limit={CAMPAIGN_PAGE}" + (f"&after={urllib.parse.quote(after, safe='')}" if after else "")
        page = api.get(f"/v1/projects/{urllib.parse.quote(api.project, safe='')}/campaigns{q}")
        raw = page.get("campaigns")
        if not isinstance(raw, list):
            raise ValueError("the campaign list holds no list of campaigns")
        out.extend(cast(Json, c) for c in cast(list[Any], raw) if isinstance(c, dict))
        nxt = page.get("next")
        if not nxt:
            return out
        after = str(nxt)
    raise ValueError(f"the campaign list needs more than {MAX_PAGES} pages")


def pressure(api: Api) -> Json:
    return api.get(f"/v1/stats/pressure?range={PRESSURE_RANGE}")
