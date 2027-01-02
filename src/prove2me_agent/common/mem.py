# SPDX-License-Identifier: Apache-2.0
"""One line of the process's memory at a phase boundary, so a run on a memory-capped host shows which phase sets its
peak:

    <who>: mem phase=<name> rss_mb=<n> hwm_mb=<n> cg_anon_mb=<n> cg_file_mb=<n> cg_peak_mb=<n> [<key>=<value> ...]

`rss_mb` and `hwm_mb` are the process's resident set now and its high-water mark (`/proc/self/status`: VmRSS, VmHWM).
`cg_anon_mb`, `cg_file_mb` and `cg_peak_mb` are its cgroup's (cgroup v2: `memory.stat`'s anon and file, and
`memory.peak`), which is what a cap on the cgroup counts: the page cache of the files the run reads and writes is in
`cg_file_mb` and not in `rss_mb`. A number that cannot be read is left out; with none to give (not Linux, no /proc)
nothing is printed. It never fails a run.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping
from pathlib import Path

PROC = Path("/proc/self")
CGROUP_ROOT = Path("/sys/fs/cgroup")
MB = 1 << 20


def _mb(n: int) -> str:
    return f"{n / MB:.1f}"


def _status(proc: Path) -> dict[str, str]:
    """VmRSS and VmHWM, which the kernel gives in kB."""
    out: dict[str, str] = {}
    names = {"VmRSS": "rss_mb", "VmHWM": "hwm_mb"}
    for line in (proc / "status").read_text(encoding="ascii", errors="replace").splitlines():
        key, _, rest = line.partition(":")
        words = rest.split()
        if key in names and words and words[0].isdigit():
            out[names[key]] = _mb(int(words[0]) << 10)
    return {k: out[k] for k in names.values() if k in out}


def _cgroup(proc: Path, root: Path) -> dict[str, str]:
    """The process's own cgroup (v2: the `0::<path>` line) and its counters, each one that is there."""
    rel = next(
        (
            line[3:]
            for line in (proc / "cgroup").read_text(encoding="utf-8", errors="replace").splitlines()
            if line.startswith("0::")
        ),
        None,
    )
    if rel is None:
        return {}
    folder = root / rel.strip().lstrip("/")
    out: dict[str, str] = {}
    with contextlib.suppress(OSError, ValueError):
        names = {"anon": "cg_anon_mb", "file": "cg_file_mb"}
        for line in (folder / "memory.stat").read_text(encoding="ascii", errors="replace").splitlines():
            words = line.split()
            if len(words) == 2 and words[0] in names and words[1].isdigit():
                out[names[words[0]]] = _mb(int(words[1]))
    with contextlib.suppress(OSError, ValueError):
        out["cg_peak_mb"] = _mb(int((folder / "memory.peak").read_text(encoding="ascii").strip()))
    return {k: out[k] for k in ("cg_anon_mb", "cg_file_mb", "cg_peak_mb") if k in out}


def numbers(proc: Path = PROC, cgroup_root: Path = CGROUP_ROOT) -> dict[str, str]:
    """The line's numbers, in megabytes, each one that can be read (none off Linux)."""
    out: dict[str, str] = {}
    for read in (lambda: _status(proc), lambda: _cgroup(proc, cgroup_root)):
        with contextlib.suppress(Exception):
            out.update(read())
    return out


def size(path: Path) -> int | None:
    """A file's size in bytes for a line's extras; None when there is none."""
    try:
        return path.stat().st_size
    except OSError:
        return None


def log(
    say: Callable[[str], None],
    who: str,
    phase: str,
    extra: Mapping[str, int | str | None] | None = None,
    *,
    proc: Path = PROC,
    cgroup_root: Path = CGROUP_ROOT,
) -> None:
    """Say the phase's line (see the module text); `extra` adds `key=value` words (a None is left out). Nothing is
    said when no number can be read, and no error leaves here: the line is a measurement, never a step of the run."""
    try:
        got = numbers(proc, cgroup_root)
        if not got:
            return
        words = [f"{k}={v}" for k, v in got.items()] + [f"{k}={v}" for k, v in (extra or {}).items() if v is not None]
        say(f"{who}: mem phase={phase} {' '.join(words)}")
    except Exception:  # noqa: BLE001  (a measurement never fails the run, whatever the platform or the sink does)
        return
