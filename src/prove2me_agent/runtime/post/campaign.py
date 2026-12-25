# SPDX-License-Identifier: Apache-2.0
"""The trial's campaign on the gateway after a post: running, with the leaves of the tasks just made, as the research
runtime's poster puts it (the same body, so the two posters keep one campaign).

A campaign is a trial t<N> (N >= 4; t<N>p: its outline probes). Its items are the plan's leaves (id, title, theorem
URL, role), merged onto the items it has; its labels name the scaffold and the caps in words. A plan with a
`campaign_part` (e.g. the moderate-hard leaves on another scaffold) adds to the trial's campaign: its scaffold goes into
the label as `(part: vN)` and its text is a paragraph after the trial's own. The campaign's priority class is set to
`trial` (or `probe`) unless an operator set it. Every step is logged and none fails the post.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, cast

from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.post.registry import LEAF_ID_RE, Registry, RegistryError
from prove2me_agent.runtime.results import cut, err_of

Json = dict[str, Any]
Log = Callable[[str], None]
SITE = "https://prove2.me"
CAMPAIGN_RE = re.compile(r"^t(?P<n>[0-9]+)(?P<probe>p?)$")
FIRST_CAMPAIGN = 4
ROLES = ("calibration", "comparison")  # a block's group; any other is "open"
PRIORITY_BY = "p2m"
_PART = re.compile(r"\s*\(([^():]+): ([^()]+)\)")


class Gateway(Protocol):
    """The project's campaign endpoints (`results.Results` is one): (status, body) per call."""

    def call(self, method: str, path: str, body: Json | None = None, auth: bool = True) -> tuple[int, Json]: ...


def _log(msg: str) -> None:
    print(f"campaign: {msg}", flush=True)


def now_z(now: dt.datetime | None = None) -> str:
    return (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_campaign(cid: str) -> bool:
    m = CAMPAIGN_RE.match(cid)
    return bool(m) and int(m["n"]) >= FIRST_CAMPAIGN


def title_of(cid: str) -> str:
    m = CAMPAIGN_RE.match(cid)
    if not m:
        raise ValueError(f"{cid!r} is not a campaign id")
    return f"Trial {m['n']} outline probes" if m["probe"] else f"Trial {m['n']}"


def budget(caps: Json, max_tries: int, holes: bool) -> str:
    """The caps in the page's words: round 1, the fix rounds, the tries."""
    out = f"one round of {caps['steps']} steps / {caps['minutes']} min" + (
        " for the outline and for each hole" if holes else ""
    )
    fr = int(caps.get("fix_rounds") or 0)
    if fr:
        rounds = "one fix round" if fr == 1 else f"{fr} fix rounds"
        out += f", then {rounds} of {caps['fix_steps']} / {caps['fix_minutes']}"
    if int(max_tries or 1) > 1:
        out += f"; up to {max_tries} tries per task"
    return out


def labels_of(cid: str, scaffold: str, budget_text: str) -> Json:
    m = CAMPAIGN_RE.match(cid)
    if not m:
        raise ValueError(f"{cid!r} is not a campaign id")
    out: Json = {"kind": "probes" if m["probe"] else "trial", "scaffold": scaffold, "budget": cut(budget_text, 200)}
    if m["probe"]:
        out["for"] = f"t{m['n']}"
    return out


def theorem_title(root: Path, selection: str, theorem_id: str) -> str | None:
    """The theorem's title on prove2me, from the selection's saved listing."""
    f = root / "raw" / selection / "selection.json"
    try:
        d: object = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        return None
    rows = ST.items(ST.obj(d).get("leaves")) if ST.obj(d) else ST.items(d)
    for r in map(ST.obj, rows):
        if r.get("theorem_id") == theorem_id:
            return str(r.get("title") or "") or None
    return None


def item_of(name: str, selection: str, group: str, reg: Registry, root: Path) -> Json:
    """A campaign item for a task's leaf (its id)."""
    if not LEAF_ID_RE.match(name):
        raise RegistryError(f"{name}: not a leaf id")
    x = reg.find(name)
    if not x:
        raise RegistryError(f"{name} ({selection}) is not in the leaf registry")
    labels: Json = {"alias": reg.alias_in(name, selection), "group": group or "open"}
    theorem = x.get("theorem")
    if theorem and len(str(theorem).encode()) <= 200:
        labels["theorem"] = theorem
    title = theorem_title(root, selection, str(x["theorem_id"])) or theorem or x["id"]
    return {
        "id": x["id"],
        "title": cut(str(title), 300),
        "url": f"{SITE}/theorems/{x['theorem_id']}",
        "role": group if group in ROLES else "open",
        "labels": labels,
    }


def task_items(tasks: list[Json], reg: Registry, root: Path) -> list[Json]:
    """The items of the tasks a post made (one outline task per leaf)."""
    out: list[Json] = []
    for t in tasks:
        sp = cast(T.ModelSpec, ST.obj(t.get("spec")))
        it = item_of(str(sp["leaf_id"]), str(sp["selection"]), str(sp["group"]), reg, root)
        if not any(o["id"] == it["id"] for o in out):
            out.append(it)
    return out


def merge_items(old: list[Json], new: list[Json]) -> list[Json]:
    """The campaign's items: those it has (a newer version of one replaces it), then the new ones."""
    by = {it["id"]: it for it in new}
    out = [by.pop(it["id"], it) for it in old]
    return out + [it for it in new if it["id"] in by]


def stored_item(it: Json) -> Json:
    return {k: it.get(k) or ({} if k == "labels" else "") for k in ("id", "title", "url", "role", "labels")}


def campaign_parts(old: Json) -> tuple[str | None, str | None, list[tuple[str, str, str]]]:
    """(the main plan's scaffold, its text, [(part, scaffold, text)]) of a campaign the gateway has."""
    label = str(ST.obj(old.get("labels")).get("scaffold") or "")
    anns: list[tuple[str, str]] = _PART.findall(label)
    main = _PART.sub("", label).strip() or None
    paras = [x for x in str(old.get("text") or "").split("\n\n") if x.strip()]
    k = len(anns)
    texts = paras[-k:] if k else []
    texts = [""] * (k - len(texts)) + texts
    main_text = "\n\n".join(paras[: len(paras) - k] if k else paras) or None
    return main, main_text, [(a, sc, t) for (a, sc), t in zip(anns, texts, strict=True)]


def compose(main: str | None, main_text: str | None, parts: list[tuple[str, str, str]]) -> tuple[str, str | None]:
    label = " ".join([main or ""] + [f"({a}: {sc})" for a, sc, _ in parts]).strip()
    text = "\n\n".join(t for t in [main_text] + [t for _, _, t in parts] if t)
    return label, text or None


def _path(cid: str) -> str:
    return "/campaigns/" + urllib.parse.quote(cid)


def put_campaign(
    gw: Gateway,
    cid: str,
    *,
    items: list[Json],
    scaffold: str,
    budget_text: str,
    text: str | None,
    part: str | None,
    now: dt.datetime | None = None,
    status: str = "running",
) -> tuple[int, Json]:
    """PUT the campaign (running, unless `status` says otherwise) onto the one the gateway has (its items, labels,
    text and start kept)."""
    code, body = gw.call("GET", _path(cid), auth=False)
    old: Json = {}
    if code == 200:
        old = ST.obj(body.get("campaign")) or body
    elif code != 404:
        raise RuntimeError(f"GET campaign {cid}: HTTP {code} {err_of(body)}")
    main, main_text, parts = campaign_parts(old)
    old_labels = ST.obj(old.get("labels"))
    if part is None:
        main, btext = scaffold, budget_text
        if text is not None:
            main_text = text
    else:
        ptext = " ".join((text or "").split("\n\n")).strip()
        parts = [x for x in parts if x[0] != part] + [(part, scaffold, ptext)]
        btext = str(old_labels["budget"]) if main and old_labels.get("budget") else budget_text
    label, txt = compose(main, main_text, parts)
    put: Json = {
        "title": title_of(cid),
        "status": status,
        "labels": {**old_labels, **labels_of(cid, label, btext)},
        "items": merge_items([stored_item(ST.obj(i)) for i in ST.items(old.get("items"))], items),
        "started_at": old.get("started_at") or now_z(now),
    }
    if txt:
        put["text"] = txt
    return gw.call("PUT", _path(cid), put)


def set_class(gw: Gateway, cid: str, cls: str, reason: str, log: Log = _log) -> str:
    """The campaign's priority class when it has no record yet (an operator's record is kept). Returns "set",
    "kept", "unsupported" (a gateway without campaign priority) or "failed: ..."; never raises."""
    path = "/campaigns/" + urllib.parse.quote(cid, safe="") + "/priority"
    try:
        code, body = gw.call("GET", path)
        view = ST.obj(body.get("priority"))
        if code == 200 and view.get("source") not in (None, "none"):
            log(
                f"campaign {cid}: priority record kept (class {view.get('class')}, priority {view.get('priority')}, "
                f"source {view.get('source')})"
            )
            return "kept"
        if code == 200:
            code, body = gw.call("PUT", path, {"class": cls, "by": PRIORITY_BY, "reason": reason[:200]})
    except (OSError, ValueError) as e:
        log(f"warning: campaign {cid}: priority class {cls} not set ({type(e).__name__}: {str(e)[:200]})")
        return f"failed: {e}"
    if code in (404, 405) and not body.get("error"):
        log(f"warning: campaign {cid}: the gateway has no campaign priority yet (HTTP {code}); class {cls} not set")
        return "unsupported"
    if code != 200:
        log(f"warning: campaign {cid}: priority class {cls} not set (HTTP {code} {err_of(body)})")
        return f"failed: HTTP {code}"
    view = ST.obj(body.get("priority"))
    log(
        f"campaign {cid}: priority class {view.get('class', cls)} (priority {view.get('priority')}, "
        f"source {view.get('source')})"
    )
    return "set"


def after_post(
    plan: Json, tasks: list[Json], gw: Gateway, reg: Registry, root: Path, log: Log = _log, status: str = "running"
) -> bool:
    """The plan's campaign is running (or `status`: the replenisher keeps it preparing until its items carry their
    register labels) and has the leaves of the tasks just made. Never raises."""
    try:
        return _after_post(plan, tasks, gw, reg, root, log, status)
    except Exception as e:  # noqa: BLE001 - logged; the tasks are posted, the campaign is a record
        log(f"after post: {type(e).__name__}: {e} (the trial goes on)")
        return False


def _after_post(
    plan: Json, tasks: list[Json], gw: Gateway, reg: Registry, root: Path, log: Log, status: str = "running"
) -> bool:
    cid = str(plan.get("trial") or "")
    if not tasks:
        return False
    if not is_campaign(cid):
        log(f"{cid}: not a trial (t<N>, t<N>p, N >= {FIRST_CAMPAIGN}); no campaign")
        return False
    t0 = next((t for t in tasks if ST.obj(t.get("spec")).get("group") != "calibration"), tasks[0])
    sp = cast(T.ModelSpec, ST.obj(t0.get("spec")))
    tries = int(t0.get("max_tries") or sp.get("max_tries") or plan.get("max_tries") or 1)
    btext = budget(ST.obj(sp.get("caps")), tries, True)  # every scaffold of this runtime runs outlines and holes
    part = plan.get("campaign_part")
    if part is not None and (not isinstance(part, str) or not part.strip() or set(part) & set("():")):
        log(f"{cid}: campaign_part {part!r} is not a label (no parentheses or colons); put as the trial's own")
        part = None
    text = plan.get("text")
    code, body = put_campaign(
        gw,
        cid,
        items=task_items(tasks, reg, root),
        scaffold=str(plan["scaffold"]),
        budget_text=btext,
        text=text.strip() if isinstance(text, str) and text.strip() else None,
        part=part,
        status=status,
    )
    if code not in (200, 201):
        log(f"PUT campaign {cid}: HTTP {code} {err_of(body)} (the trial goes on)")
        return False
    log(f"campaign {cid}: {'created' if code == 201 else 'put (it existed)'}")
    m = CAMPAIGN_RE.match(cid)
    set_class(gw, cid, "probe" if m and m["probe"] else "trial", "a trial: before the benches", log)
    return True
