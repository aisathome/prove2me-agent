# SPDX-License-Identifier: Apache-2.0
"""The hole ledger: every extracted statement, its first checked proof and every attempt, in a store under `holes/`.

    holes/<env>/<key>/statement.json         the statement and its context (written once)
    holes/<env>/<key>/proof.json             the first checked proof (written once)
    holes/<env>/<key>/attempts/<task>.json   one per attempt
    holes/<env>/by-sig/<sig key>/<key>       the same statement in other contexts
    holes/leaves/<trial>/<leaf>/gen<g>.json  an outline's manifest (its holes, keys, the dry assembly; written once)
    holes/leaves/<trial>/<leaf>/gen<g>-asm.json   its assembly's result (gen<g>-asm-a<n>.json: attempt n)
    holes/leaves/<trial>/<leaf>/runs/<task>.json  an outline task's end (its model minutes, accepted or not)
                                                  with its notes and, when not accepted, why (read by no decision)
    holes/leaves/<trial>/<leaf>/result.json  the leaf proved (or disproved) by an outline or in-place task itself

`<leaf>` is the leaf's id (`p2m-` and 6 hex). A bench or an isolated plan (`ledger_isolate`) has a ledger of its own
under `holes/bench/<trial>/` (`prefix_of`).

The layout and the records are the research runtime's, unchanged: tasks of either runtime read each other's
entries. Each object is written by one task only (attempts, outline runs) or written once (statement, proof,
manifest, assembly, result), so workers on several hosts never read-modify-write the same object. A write-once is
one atomic store call (`Store.put_new`: S3's conditional put, a local file's exclusive create): of two tasks writing
the same object, exactly one writes it, and the other is told so and reads what the first wrote.

Reads: an object is read with one store call where the store can tell a missing key from a refusal
(`Store.get_or_none`), never with a listing first. One task step (a decision at a task's start or end) reads the
ledger through a `Snapshot`: each object and each listing is fetched once, and the step's own writes keep it right.
What another host writes meanwhile is seen by the next step, or after `forget`, which a step calls after each of its
long waits (a Lean check, a model call). A write-once that lost its race is never answered from the snapshot: the
object is read from the store again, so the loser reads the winner's record as before.

Tries: a statement's attempts are kept per environment, whichever trial made them (`all_attempts`). What a leaf's
decisions read is `attempts`: the same list, unless the task's scaffold scopes tries to the trial (`try_scope`,
`TrialTries`), where another trial's try that neither proved the step nor showed or claimed it false is set aside.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

Json = dict[str, Any]
PREFIX = "holes/"
_GEN = re.compile(r"/gen(\d+)\.json$")
_TRIAL = re.compile(r"^[a-z0-9][a-z0-9.-]{0,15}$")
# the manifests of a leaf filed under its alias by a trial before leaves had ids: (trial, leaf id) -> those manifests
Legacy = Callable[["Ledger", str, str], list[Json]]


def prefix_of(spec: Mapping[str, Any]) -> str:
    """The ledger's prefix for a task: `holes/bench/<trial>/` for an isolated plan's task (`ledger_isolate`: a bench's
    arms share no proof with each other or with the trials), else `holes/`."""
    trial = str(spec.get("trial") or "")
    if spec.get("ledger_isolate") and _TRIAL.match(trial):
        return f"{PREFIX}bench/{trial}/"
    return PREFIX


class Store(Protocol):
    """An object store: S3 on a runner, a folder or a dict in the tests."""

    def get(self, key: str) -> bytes: ...

    def get_or_none(self, key: str) -> bytes | None:
        """The object, or None when the store has no such key. Anything else the store cannot answer raises, as in
        `get`: a refusal is never read as "not there"."""
        ...

    def put(self, key: str, data: bytes) -> None: ...

    def put_new(self, key: str, data: bytes) -> bool:
        """Write `key` only if it does not exist, atomically; False when it does (another writer was first)."""
        ...

    def list(self, prefix: str) -> list[str]: ...


TMP_SUFFIX = ".part"  # a file being written; a store's list leaves it out


def create_once(p: Path, data: bytes) -> bool:
    """Write the file `p` only if it does not exist, atomically (a whole temporary file, then a hard link, which fails
    when `p` exists): of two writers, exactly one gets True, and a reader never sees a half-written file."""
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.", suffix=TMP_SUFFIX)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        try:
            os.link(tmp, p)
        except FileExistsError:
            return False
        return True
    finally:
        os.unlink(tmp)


def list_dir(root: Path, prefix: str) -> list[str]:
    """The keys of a folder store under `prefix`, sorted, without the files being written. Only the directory the
    prefix names is walked (`a/b/c` walks `a/b` for names that start with `c`), not the whole store."""
    head = prefix.rpartition("/")[0]
    if prefix.startswith("/") or ".." in head.split("/"):
        return []  # no key starts like this
    top = root / head
    if not top.is_dir():
        return []
    files = (p for p in top.rglob("*") if p.is_file() and not p.name.endswith(TMP_SUFFIX))
    keys = (str(p.relative_to(root)) for p in files)
    return sorted(k for k in keys if k.startswith(prefix))


class DirStore:
    """A store in a local folder (one file per key)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def get(self, key: str) -> bytes:
        return (self.root / key).read_bytes()

    def get_or_none(self, key: str) -> bytes | None:
        try:
            return (self.root / key).read_bytes()
        except (FileNotFoundError, NotADirectoryError):  # no such file, or a file where the key has a folder
            return None

    def put(self, key: str, data: bytes) -> None:
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def put_new(self, key: str, data: bytes) -> bool:
        return create_once(self.root / key, data)

    def list(self, prefix: str) -> list[str]:
        return list_dir(self.root, prefix)


class Memo:
    """A store read through once: what `get`, `get_or_none` and `list` answered is kept (a missing key too) and
    answered again without a store call, until `forget`. A write goes to the store first and then corrects what is
    kept: the written bytes replace the object's, and every kept listing that would name the key is dropped. A
    `put_new` that lost (False) drops the object instead, so the next read fetches what the winner wrote."""

    def __init__(self, store: Store) -> None:
        self.st = store
        self._objects: dict[str, bytes | None] = {}
        self._lists: dict[str, list[str]] = {}

    def get(self, key: str) -> bytes:
        data = self._objects.get(key)
        if data is None:  # not read yet, or missing when it was read: the store answers (and raises as it does)
            data = self._objects[key] = self.st.get(key)
        return data

    def get_or_none(self, key: str) -> bytes | None:
        if key not in self._objects:
            self._objects[key] = self.st.get_or_none(key)
        return self._objects[key]

    def put(self, key: str, data: bytes) -> None:
        self.st.put(key, data)
        self._wrote(key, data)

    def put_new(self, key: str, data: bytes) -> bool:
        ok = self.st.put_new(key, data)
        self._wrote(key, data if ok else None)
        return ok

    def list(self, prefix: str) -> list[str]:
        if prefix not in self._lists:
            self._lists[prefix] = self.st.list(prefix)
        return list(self._lists[prefix])

    def _wrote(self, key: str, data: bytes | None) -> None:
        """`key` was written: with `data` by this task, or (None) by another one first."""
        if data is None:
            self._objects.pop(key, None)
        else:
            self._objects[key] = data
        for prefix in [p for p in self._lists if key.startswith(p)]:
            del self._lists[prefix]

    def forget(self) -> None:
        self._objects.clear()
        self._lists.clear()


def _dumps(rec: Json) -> bytes:
    return (json.dumps(rec, ensure_ascii=False, indent=1) + "\n").encode()


class Ledger:
    """The hole ledger of one environment over a store."""

    def __init__(self, store: Store, env: str, prefix: str = PREFIX, legacy: Legacy | None = None) -> None:
        self.st, self.env, self.prefix, self.legacy = store, env, prefix, legacy

    def _k(self, *parts: str) -> str:
        return self.prefix + "/".join(parts)

    def snapshot(self) -> Ledger:
        """This ledger read through a memo, for one task step (the module's docstring)."""
        return Snapshot(self)

    def forget(self) -> None:
        """Drop what a snapshot holds, so the next reads see what other hosts wrote meanwhile. A ledger that is not
        a snapshot holds nothing."""

    def _get(self, key: str) -> Json | None:
        data = self.st.get_or_none(key)
        if data is None:
            return None
        rec: Json = json.loads(data)
        return rec

    def _put_once(self, key: str, rec: Json) -> bool:
        """Write a write-once object; False when another task wrote it first (the caller reads that one)."""
        return self.st.put_new(key, _dumps(rec))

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

    def all_attempts(self, key: str) -> list[Json]:
        """Every attempt of the statement in this environment, whichever trial made it."""
        pre = self._k(self.env, key, "attempts") + "/"
        return [json.loads(self.st.get(k)) for k in self.st.list(pre) if k.endswith(".json")]

    def attempts(self, key: str) -> list[Json]:
        """The statement's attempts as a leaf's decisions read them: every one (`TrialTries` sets some aside)."""
        return self.all_attempts(key)

    def unscoped(self) -> Ledger:
        """This ledger with every trial's tries (itself; `TrialTries` gives the ledger it reads)."""
        return self

    def same_statement(self, sig_key: str) -> list[str]:
        """Keys of the same statement in any context."""
        pre = self._k(self.env, "by-sig", sig_key) + "/"
        return [k[len(pre) :] for k in self.st.list(pre)]

    # ------------------------------------------------------------------------- a leaf's folder

    def put_manifest(self, trial: str, leaf: str, gen: int, m: Json) -> bool:
        return self._put_once(self._k("leaves", trial, leaf, f"gen{gen}.json"), m)

    def _manifests_at(self, trial: str, leaf: str) -> list[Json]:
        pre = self._k("leaves", trial, leaf) + "/"
        found = sorted((int(g.group(1)), k) for k in self.st.list(pre) if (g := _GEN.search(k)))
        return [json.loads(self.st.get(k)) for _, k in found]

    def manifests(self, trial: str, leaf: str) -> list[Json]:
        """The leaf's manifests, oldest first. A leaf with nothing under its id may have been filed under its alias by
        a trial before leaves had ids: `legacy` finds those (the research runtime's leaf registry), else none."""
        ms = self._manifests_at(trial, leaf)
        if ms or self.legacy is None:
            return ms
        return self.legacy(self, trial, leaf)

    def manifests_under(self, trial: str, folder: str) -> list[Json]:
        """The manifests in one leaf folder, as they are (for `legacy`)."""
        return self._manifests_at(trial, folder)

    def trials(self) -> list[str]:
        """The trials with a leaf folder in the ledger."""
        pre = self._k("leaves") + "/"
        return sorted({k[len(pre) :].split("/")[0] for k in self.st.list(pre) if "/" in k[len(pre) :]})

    def put_outline_run(self, trial: str, leaf: str, task: str, rec: Json) -> None:
        """An outline task's end (a resumed task writes its own record again)."""
        self.st.put(self._k("leaves", trial, leaf, "runs", f"{task}.json"), _dumps(rec))

    def outline_runs(self, trial: str, leaf: str) -> list[Json]:
        pre = self._k("leaves", trial, leaf, "runs") + "/"
        return [json.loads(self.st.get(k)) for k in self.st.list(pre) if k.endswith(".json")]

    def put_result(self, trial: str, leaf: str, rec: Json) -> bool:
        """The leaf's result, written once; False when another task's is there (`result` reads it)."""
        return self._put_once(self._k("leaves", trial, leaf, "result.json"), rec)

    def result(self, trial: str, leaf: str) -> Json | None:
        return self._get(self._k("leaves", trial, leaf, "result.json"))

    def put_assembly(self, trial: str, leaf: str, gen: int, rec: Json, attempt: int = 1) -> bool:
        """The outline's assembly attempt, written once; False when another task's is there (`assembly_at`)."""
        return self._put_once(self._asm_key(trial, leaf, gen, attempt), {**rec, "attempt": attempt})

    def _asm_key(self, trial: str, leaf: str, gen: int, attempt: int) -> str:
        return self._k("leaves", trial, leaf, f"gen{gen}-asm" + (f"-a{attempt}" if attempt > 1 else "") + ".json")

    def assembly_at(self, trial: str, leaf: str, gen: int, attempt: int) -> Json | None:
        """One assembly attempt of the outline, or None."""
        return self._get(self._asm_key(trial, leaf, gen, attempt))

    def assembly(self, trial: str, leaf: str, gen: int) -> Json | None:
        """The newest assembly of the outline (its `attempt` set), or None."""
        pre = self._k("leaves", trial, leaf) + "/"
        pat = re.compile(rf"/gen{gen}-asm(?:-a(\d+))?\.json$")
        found = sorted((int(mt.group(1) or 1), k) for k in self.st.list(pre) if (mt := pat.search(k)))
        if not found:
            return None
        n, k = found[-1]
        rec: Json = json.loads(self.st.get(k))
        return {**rec, "attempt": n}


def env_wide(a: Mapping[str, Any]) -> bool:
    """An attempt every trial reads, whatever the scope of tries: a proof (a proved step is reused), a step shown
    false (a disproof our check accepted, plausible's counterexample) and a session that ended on the model's claim
    that the step is false (an outline with such a step is refused at its gate, in every trial)."""
    return (
        a.get("outcome") in ("proved", "rest_done", "disproved")
        or a.get("failure") == "false"
        or bool(a.get("claimed_false"))
    )


def of_trial(a: Mapping[str, Any], trial: str) -> bool:
    """The attempt is `trial`'s: by its `trial`; a record without one (none the package writes) by its task's id
    (`<trial>-<leaf>-...`), and one that names neither is taken as the trial's own."""
    t = a.get("trial")
    if t is not None:
        return str(t) == trial
    task = str(a.get("task") or "")
    return not task or task.startswith(trial + "-")


class TrialTries(Ledger):
    """A ledger as one trial's decisions read it under `try_scope: trial`: the same store, objects and writes, but
    `attempts` leaves out another trial's tries that are not `env_wide`: a step such a try failed is open again, on
    its first try, in this trial. Everything else of the environment stays: proofs, statements, the steps shown or
    claimed false, the manifests and records of every trial. `set_aside` names what was left out; `unscoped` is the
    ledger underneath (what a resume, the carry and the free-retry grant read)."""

    def __init__(self, led: Ledger, trial: str) -> None:
        base = led.unscoped()
        super().__init__(base.st, base.env, base.prefix, base.legacy)
        self._base, self.trial = base, trial

    def attempts(self, key: str) -> list[Json]:
        return [a for a in self.all_attempts(key) if of_trial(a, self.trial) or env_wide(a)]

    def set_aside(self, key: str) -> list[Json]:
        """The other trials' tries of the statement that `attempts` leaves out."""
        return [a for a in self.all_attempts(key) if not (of_trial(a, self.trial) or env_wide(a))]

    def unscoped(self) -> Ledger:
        return self._base

    def snapshot(self) -> Ledger:
        return TrialTries(self._base.snapshot(), self.trial)

    def forget(self) -> None:
        self._base.forget()


class Snapshot(Ledger):
    """A ledger read through a `Memo` for one task step: the same reads and writes, each object and listing fetched
    from the store at most once. It is made at the step's start and dropped at its end, never kept across steps:
    other hosts write to the ledger all the time."""

    def __init__(self, led: Ledger) -> None:
        self._memo = Memo(led.st)
        super().__init__(self._memo, led.env, led.prefix, led.legacy)

    def forget(self) -> None:
        self._memo.forget()
