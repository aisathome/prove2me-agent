# SPDX-License-Identifier: Apache-2.0
"""v29 (`budget_unit.compactions`): opencode's compaction requests, the model work no step event reports.

When a session's context nears the window, opencode 2.4 asks the model for a summary of the conversation and goes on
from it. That request's completion tokens are billed by the endpoint like any other, but `run --format json` writes
no event for it: the step events (`step_finish`), which the token meter counts (`meter.meter`), leave it out. The
session itself keeps each compaction as a message of type `compaction` with its usage, which reaches us two ways:

- `from_export(doc)`: the session export (`session.json`, which the harness writes at the end of each session call);
  exact, after the call. A round's record reads it (`meter.round_fields`).
- `from_db(read, session)`: opencode's session database in the sandbox HOME, while the session runs: the live token
  watch reads it (`meter.TokenWatch`). The HOME is the model's, so the database and its -wal file are read without
  following links (`read`: the harness's `safefs.read_bytes` on the HOME) into a host-only folder, and SQLite opens
  only that copy, never a path in the HOME (as the harness's own step-notice reader does). A copy taken while
  opencode writes may be torn: any SQLite or JSON error is None (not read), and the watch reads again later.

`in_window(cs, after_ms, until_ms)`: the compactions a round owns, by their creation time: after the round's
previous event (a compaction between two rounds is the later round's: it is the later round's message that grew the
context past the limit) and, for a finished round, at most its last event (one after it is the next round's).
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

Json = dict[str, Any]

DB = ".local/share/opencode/opencode.db"  # opencode's session database, relative to the sandbox HOME (the harness's)
COMPACTION = "compaction"  # the message type of a compaction, in the export and in the database
SNAPSHOT_TRIES = 3  # reads of the database that changed while it was read, before the read counts as failed
_QUERY = "SELECT time_created, data FROM session_message WHERE type = ? AND session_id = ?"


@dataclass(frozen=True, kw_only=True)
class Compaction:
    """One compaction: when it was created (ms, the event clock) and its completion tokens (output plus reasoning, as
    `watches.step_usage` counts a step's; 0 while it runs or when it reports no usage)."""

    created_ms: int
    tokens: int


def _int(x: object) -> int:
    return x if isinstance(x, int) and not isinstance(x, bool) and x > 0 else 0


def _obj(x: object) -> Json:
    return cast(Json, x) if isinstance(x, dict) else {}


def _info(msg: object) -> Json:
    """A message's own fields: its `info` when the export nests them, else the message."""
    m = _obj(msg)
    return _obj(m.get("info")) or m


def _usage(info: Mapping[str, Any], created: object = None) -> Compaction | None:
    """A compaction message's creation time and tokens; None when it has no creation time."""
    tk = _obj(info.get("tokens"))
    when = _int(_obj(info.get("time")).get("created")) or _int(created)
    if not when:
        return None
    return Compaction(created_ms=when, tokens=_int(tk.get("output")) + _int(tk.get("reasoning")))


def from_export(doc: object) -> list[Compaction]:
    """The compactions of a session export (opencode 2.4: each a message of type `compaction` with its `tokens`)."""
    msgs: list[object] = list(_obj(doc).get("messages") or [])
    infos = [i for i in (_info(m) for m in msgs) if i.get("type") == COMPACTION]
    return [c for c in (_usage(i) for i in infos) if c is not None]


def read_export(path: Path) -> list[Compaction] | None:
    """`from_export` of the export file; None when it is missing or not JSON."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return from_export(cast(object, doc))


def _snapshot(read: Callable[[str], bytes]) -> dict[str, bytes] | None:
    """The database with its -wal and -shm files, read so that no checkpoint fell between them: the database file is
    read again after the others, and the read is repeated when it changed (a checkpoint moves the -wal file's pages
    into it and starts the -wal file again, and the copy would hold neither); None after `SNAPSHOT_TRIES` changes,
    or when the database cannot be read."""
    for _ in range(SNAPSHOT_TRIES):
        try:
            files = {"": read(DB)}
            for ext in ("-wal", "-shm"):
                with contextlib.suppress(FileNotFoundError):  # no -wal: everything is in the database file
                    files[ext] = read(DB + ext)
            if read(DB) == files[""]:
                return files
        except (OSError, ValueError):
            return None
    return None


def from_db(read: Callable[[str], bytes], session: str, work: Path | None = None) -> list[Compaction] | None:
    """The session's compactions in opencode's database (`read(rel)`: a file of the sandbox HOME, read without
    following links), copied with its -wal and -shm files (`_snapshot`) into a temporary folder under `work`; None
    when it cannot be read (absent, changing, torn, another schema)."""
    files = _snapshot(read)
    if files is None:
        return None
    work = work if work is not None else Path(tempfile.gettempdir())
    try:
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as d:
            db = Path(d) / "opencode.db"
            for ext, data in files.items():
                (Path(d) / f"opencode.db{ext}").write_bytes(data)
            con = sqlite3.connect(db, timeout=1)
            try:
                rows: list[tuple[object, object]] = con.execute(_QUERY, (COMPACTION, session)).fetchall()
            finally:
                con.close()
    except (OSError, ValueError, sqlite3.Error):
        return None
    out: list[Compaction] = []
    for created, raw in rows:
        try:
            msg = json.loads(str(raw))
        except ValueError:
            return None
        c = _usage(_info(msg), created)
        if c is not None:
            out.append(c)
    return out


def in_window(cs: Iterable[Compaction], after_ms: int, until_ms: int | None = None) -> list[Compaction]:
    """The compactions created after `after_ms` and, with `until_ms`, at most at it."""
    return [c for c in cs if c.created_ms > after_ms and (until_ms is None or c.created_ms <= until_ms)]
