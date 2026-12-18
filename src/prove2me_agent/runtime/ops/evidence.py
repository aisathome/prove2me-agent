# SPDX-License-Identifier: Apache-2.0
"""`evidence fetch`: tasks' evidence from the store to a local folder, for results analysis, without a runner.

The runners upload each task's evidence folder after every round and at its end (`evidence/<task>/`, its
`_index.json` last; store.py). A task goes to `<to>/<date>/<task>/` (the date of its first claim, from the index), the
layout of the research repository's `raw/`; only files whose sha256 differs are fetched. `--trial T` takes every task
whose evidence index is under `evidence/T-`.

`--ledger PREFIX --ledger-to DIR` copies the hole ledger's objects under PREFIX (`holes/...`: statements, proofs,
attempts, manifests) to DIR/<key>, for a recorded replay's ledger snapshot; an object whose bytes are the same is not
written again. Both read the store only.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from aisathome_harness.checkpoint import StoreError

from prove2me_agent.runtime import store as S

Out = Callable[[str], None]
LEDGER_PREFIX = "holes/"


class Store(Protocol):
    def list(self, prefix: str) -> list[str]: ...

    def get(self, key: str) -> bytes: ...


def tasks_of_trial(st: Store, trial: str) -> list[str]:
    """The tasks of `trial` with evidence in the store (an index under evidence/<trial>-...)."""
    keys = st.list(f"evidence/{trial}-")  # store.evidence_prefix of the trial's tasks
    return sorted({k.split("/")[1] for k in keys if k.endswith("/_index.json") and k.count("/") == 2})


def fetch(st: S.Store, tasks: list[str], to: Path, out: Out, err: Out) -> int:
    """Each task's evidence to `to`/<date>/<task>/; exit 1 when one failed."""
    bad = 0
    for t in tasks:
        try:
            r = S.fetch_evidence(st, t, to, log=out)
        except (StoreError, OSError) as e:
            err(f"{t}: {e}")
            bad += 1
            continue
        if r is None:
            out(f"{t}: no evidence in the store")
            continue
        d, n = r
        out(f"{t}: {n} file(s) fetched to {d}")
    return 1 if bad else 0


def fetch_ledger(st: Store, prefixes: list[str], dest: Path, out: Out) -> int:
    """Every object under each hole-ledger prefix to dest/<key>; ValueError for a prefix that is not the ledger's.
    Returns the number of objects written."""
    n = 0
    for pre in prefixes:
        if not pre.startswith(LEDGER_PREFIX) or ".." in pre.split("/"):
            raise ValueError(f"--ledger {pre!r}: not a hole-ledger prefix ({LEDGER_PREFIX}...)")
        keys = st.list(pre)
        for k in keys:
            if k.startswith("/") or ".." in k.split("/") or not k.startswith(LEDGER_PREFIX):
                out(f"skipped {k!r}: not a relative ledger key")
                continue
            body = st.get(k)
            f = dest / k
            if f.is_file() and f.read_bytes() == body:
                continue
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(body)
            n += 1
        out(f"{pre}: {len(keys)} object(s), {n} written so far to {dest}")
    return n
