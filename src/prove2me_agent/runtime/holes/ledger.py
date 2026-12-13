# SPDX-License-Identifier: Apache-2.0
"""The hole ledger: every extracted statement, its first checked proof and every attempt, in a store under `holes/`.

    holes/<env>/<key>/statement.json         the statement and its context (written once)
    holes/<env>/<key>/proof.json             the first checked proof (written once)
    holes/<env>/<key>/attempts/<task>.json   one per attempt
    holes/<env>/by-sig/<sig key>/<key>       the same statement in other contexts

The layout and the records are the research runtime's, unchanged: tasks of either runtime read each other's
entries. This module holds the part the check uses (the outline gate reads proofs and attempts, and writes the
statements, the pre-pass's proofs and plausible's counterexamples); the decisions on top of it are elsewhere.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

Json = dict[str, Any]
PREFIX = "holes/"


class Store(Protocol):
    """An object store: S3 on a runner, a folder or a dict in the tests."""

    def get(self, key: str) -> bytes: ...

    def put(self, key: str, data: bytes) -> None: ...

    def list(self, prefix: str) -> list[str]: ...


class DirStore:
    """A store in a local folder (one file per key)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def get(self, key: str) -> bytes:
        return (self.root / key).read_bytes()

    def put(self, key: str, data: bytes) -> None:
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def list(self, prefix: str) -> list[str]:
        if not self.root.exists():
            return []
        keys = (str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file())
        return sorted(k for k in keys if k.startswith(prefix))


def _dumps(rec: Json) -> bytes:
    return (json.dumps(rec, ensure_ascii=False, indent=1) + "\n").encode()


class Ledger:
    """The hole ledger of one environment over a store."""

    def __init__(self, store: Store, env: str, prefix: str = PREFIX) -> None:
        self.st, self.env, self.prefix = store, env, prefix

    def _k(self, *parts: str) -> str:
        return self.prefix + "/".join(parts)

    def _exists(self, key: str) -> bool:
        return key in self.st.list(key)

    def _get(self, key: str) -> Json | None:
        if not self._exists(key):
            return None
        rec: Json = json.loads(self.st.get(key))
        return rec

    def _put_once(self, key: str, rec: Json) -> bool:
        if self._exists(key):
            return False
        self.st.put(key, _dumps(rec))
        return True

    def put_statement(self, key: str, rec: Json) -> bool:
        ok = self._put_once(self._k(self.env, key, "statement.json"), rec)
        if rec.get("sig_key"):
            self._put_once(self._k(self.env, "by-sig", str(rec["sig_key"]), key), {"key": key})
        return ok

    def statement(self, key: str) -> Json | None:
        return self._get(self._k(self.env, key, "statement.json"))

    def proof(self, key: str) -> Json | None:
        return self._get(self._k(self.env, key, "proof.json"))

    def put_proof(self, key: str, rec: Json) -> bool:
        """The first checked proof stays; a later one is not written (any checked proof will do)."""
        return self._put_once(self._k(self.env, key, "proof.json"), rec)

    def add_attempt(self, key: str, task: str, rec: Json) -> None:
        self.st.put(self._k(self.env, key, "attempts", f"{task}.json"), _dumps(rec))

    def attempts(self, key: str) -> list[Json]:
        pre = self._k(self.env, key, "attempts") + "/"
        return [json.loads(self.st.get(k)) for k in self.st.list(pre) if k.endswith(".json")]

    def same_statement(self, sig_key: str) -> list[str]:
        """Keys of the same statement in any context."""
        pre = self._k(self.env, "by-sig", sig_key) + "/"
        return [k[len(pre) :] for k in self.st.list(pre)]
