# SPDX-License-Identifier: Apache-2.0
"""The per-phase memory line (common/mem.py), against a made-up /proc and cgroup tree."""

from __future__ import annotations

from pathlib import Path

from prove2me_agent.common import mem

STATUS = "Name:\tpython\nVmPeak:\t  999999 kB\nVmHWM:\t  204800 kB\nVmRSS:\t  102400 kB\nThreads:\t1\n"
STAT = "anon 52428800\nfile 10485760\nkernel 4096\nanon_thp 0\nfile_mapped 1\n"


def world(tmp_path: Path, *, cgroup: str | None = "0::/system.slice/job.service\n") -> tuple[Path, Path]:
    proc, root = tmp_path / "proc", tmp_path / "cg"
    proc.mkdir(parents=True)
    (proc / "status").write_text(STATUS)
    if cgroup is not None:
        (proc / "cgroup").write_text(cgroup)
        job = root / "system.slice" / "job.service"
        job.mkdir(parents=True)
        (job / "memory.stat").write_text(STAT)
        (job / "memory.peak").write_text("157286400\n")
    return proc, root


def line(proc: Path, root: Path, extra: dict[str, int | str | None] | None = None) -> list[str]:
    said: list[str] = []
    mem.log(said.append, "replenish", "trigger", extra, proc=proc, cgroup_root=root)
    return said


def test_the_line_names_the_phase_and_every_number(tmp_path: Path) -> None:
    proc, root = world(tmp_path)
    assert line(proc, root) == [
        "replenish: mem phase=trigger rss_mb=100.0 hwm_mb=200.0 cg_anon_mb=50.0 cg_file_mb=10.0 cg_peak_mb=150.0"
    ]
    got = line(proc, root, {"lookup_cache_bytes": 12, "definitions_bytes": None})
    assert got[0].endswith("cg_peak_mb=150.0 lookup_cache_bytes=12")  # an extra that is None is left out


def test_a_number_that_cannot_be_read_is_left_out(tmp_path: Path) -> None:
    proc, root = world(tmp_path)
    (root / "system.slice" / "job.service" / "memory.peak").unlink()  # an older kernel has none
    assert line(proc, root) == [
        "replenish: mem phase=trigger rss_mb=100.0 hwm_mb=200.0 cg_anon_mb=50.0 cg_file_mb=10.0"
    ]
    (root / "system.slice" / "job.service" / "memory.stat").write_text("anon many\nfile\n")
    assert line(proc, root) == ["replenish: mem phase=trigger rss_mb=100.0 hwm_mb=200.0"]
    (proc / "cgroup").write_text("12:memory:/job\n1:name=systemd:/job\n")  # cgroup v1: no `0::` line
    assert line(proc, root) == ["replenish: mem phase=trigger rss_mb=100.0 hwm_mb=200.0"]
    (proc / "status").write_text("VmRSS:\tunknown\nVmHWM:\t204800 kB\n")
    assert line(proc, root) == ["replenish: mem phase=trigger hwm_mb=200.0"]


def test_without_any_number_nothing_is_said_and_nothing_fails(tmp_path: Path) -> None:
    assert line(tmp_path / "no-proc", tmp_path / "no-cgroup") == []  # not Linux
    proc, root = world(tmp_path, cgroup=None)
    (proc / "status").write_bytes(b"\xff\xfe\x00 not a status file")
    assert line(proc, root) == []

    def broken(_m: str) -> None:
        raise OSError("the log is gone")

    proc, root = world(tmp_path / "again")
    mem.log(broken, "replenish", "trigger", proc=proc, cgroup_root=root)  # a measurement never fails the run


def test_this_process_has_numbers_on_linux(tmp_path: Path) -> None:
    got = mem.numbers()
    if Path("/proc/self/status").is_file():
        assert float(got["rss_mb"]) > 0 and float(got["hwm_mb"]) >= float(got["rss_mb"]) * 0.5
    else:
        assert got == {}
    f = tmp_path / "f"
    f.write_bytes(b"12345")
    assert mem.size(f) == 5 and mem.size(tmp_path / "none") is None
