# SPDX-License-Identifier: Apache-2.0
"""The operator's side of a trial's campaign on the gateway: finish it, and read or set its claim priority.

`finish` marks the campaign finished (`ended_at` now, or the time given). The gateway finishes a campaign by itself
when its tasks have ended; this is the override, e.g. for a trial stopped early. A later post of the same trial puts it
running again.

`priority` (the gateway's campaign priority; higher is claimed first, then a task's order): with no value it shows the
record; N sets a number (-1000..1000); `trial`, `bench` or `probe` ranks the campaign as that class with the class's
number; `default` keeps the class and drops the number; `clear` drops the record. The poster sets a new trial's class
to `trial` unless an operator set one (post/campaign.py). A gateway without the endpoints (404 or 405 with no JSON
error) is a warning: nothing changed, exit 0.
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable
from typing import Any

from prove2me_agent.runtime.post.campaign import Gateway, is_campaign
from prove2me_agent.runtime.results import err_of, to_z

Json = dict[str, Any]
Out = Callable[[str], None]
CLASSES = ("trial", "bench", "probe")
REASON_MAX = 200
PRIORITY_RANGE = (-1000, 1000)


def path(cid: str) -> str:
    return "/campaigns/" + urllib.parse.quote(cid, safe="")


def finish(gw: Gateway, cid: str, at: str | None, out: Out, err: Out) -> int:
    if not is_campaign(cid):
        err(f"{cid}: not a campaign (t<N> or t<N>p, N >= 4)")
        return 2
    body: Json = {"status": "finished"}
    if at:
        body["ended_at"] = to_z(at)
    code, r = gw.call("PATCH", path(cid), body)
    if code != 200:
        err(f"PATCH campaign {cid}: HTTP {code} {err_of(r)}")
        return 1
    c: Json = r.get("campaign") or r
    out(f"campaign {cid}: {c.get('status')} (ended_at {c.get('ended_at')})")
    return 0


def no_priority_api(code: int, body: object) -> bool:
    """A gateway without campaign priority: the route is unknown (a plain 404/405, no JSON error)."""
    return code in (404, 405) and not (isinstance(body, dict) and body.get("error"))  # pyright: ignore[reportUnknownMemberType] - JSON


def gateway_answer(what: str, code: int, body: Json, out: Out, err: Out) -> int:
    if code == 200:
        out(json.dumps(body, ensure_ascii=False, indent=1))
        return 0
    if no_priority_api(code, body):
        out(f"warning: {what}: the gateway has no campaign priority yet (HTTP {code}); nothing changed")
        return 0
    err(f"{what}: HTTP {code} {err_of(body)}")
    return 1


def priority_request(value: str | None, by: str, reason: str | None) -> tuple[str, Json | None]:
    """The method and body of `priority CAMPAIGN [VALUE]`; ValueError for a value it does not take."""
    who: Json = {"by": by, **({"reason": reason[:REASON_MAX]} if reason else {})}
    if value is None:
        return "GET", None
    if value == "clear":
        return "DELETE", who
    if value == "default":
        return "PUT", {"priority": None, **who}
    if value in CLASSES:
        return "PUT", {"class": value, "priority": None, **who}
    try:
        n = int(value)
    except ValueError:
        n = None
    if n is None or not PRIORITY_RANGE[0] <= n <= PRIORITY_RANGE[1]:
        raise ValueError(
            f"priority: {value!r}: a number ({PRIORITY_RANGE[0]}..{PRIORITY_RANGE[1]}, higher first), "
            f"{', '.join(CLASSES)}, default or clear"
        )
    return "PUT", {"priority": n, **who}


def priority(gw: Gateway, cid: str, value: str | None, by: str, reason: str | None, out: Out, err: Out) -> int:
    try:
        method, body = priority_request(value, by, reason)
    except ValueError as e:
        err(str(e))
        return 2
    code, r = gw.call(method, path(cid) + "/priority", body)
    return gateway_answer(f"priority {cid}", code, r, out, err)
