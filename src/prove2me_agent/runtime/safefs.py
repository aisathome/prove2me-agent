# SPDX-License-Identifier: Apache-2.0
"""File access inside a directory the model can write (the task's tree): the model controls every name there, and
any file or directory may be a symlink to a host path. Every function walks from the trusted root one component at a
time with O_NOFOLLOW, so a symlink anywhere on the way is an error (`UnsafePath`), never followed; a write goes to a
new temporary file in the same directory and is renamed over the target. `rel` is relative to `root`, with no `..`.

The same rules as the harness's `aisathome_harness.safefs` (release 0.4.2); the check's verdict names the error's
class (`UnsafePath`), so the class name is part of the contract. POSIX only.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC


class UnsafePath(OSError):
    """A path under an untrusted root is a symlink or not the kind of file expected."""


def _parts(rel: str | Path) -> list[str]:
    parts = [p for p in Path(rel).parts if p not in ("", ".")]
    if not parts or Path(rel).is_absolute() or ".." in parts:
        raise ValueError(f"not a relative path inside the root: {rel}")
    return parts


@contextmanager
def _dir(root: Path, parts: list[str], *, create: bool) -> Generator[int]:
    """A file descriptor of root/parts..., each component opened without following symlinks."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | _CLOEXEC)
    try:
        for name in parts:
            try:
                nfd = os.open(name, _DIR, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(name, 0o755, dir_fd=fd)
                nfd = os.open(name, _DIR, dir_fd=fd)
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise UnsafePath(f"{name} under {root} is a symlink or not a directory") from None
                raise
            os.close(fd)
            fd = nfd
        yield fd
    finally:
        os.close(fd)


def read_bytes(root: Path, rel: str | Path, limit: int = 256 * 2**20) -> bytes:
    """A regular file's bytes (at most `limit`); a symlink, a non-regular file or a larger one is UnsafePath."""
    parts = _parts(rel)
    with _dir(root, parts[:-1], create=False) as d:
        try:
            fd = os.open(parts[-1], os.O_RDONLY | _NONBLOCK | os.O_NOFOLLOW | _CLOEXEC, dir_fd=d)
        except OSError as e:
            if e.errno == errno.ELOOP:
                raise UnsafePath(f"{rel} under {root} is a symlink") from None
            raise
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise UnsafePath(f"{rel} under {root} is not a regular file")
            out: list[bytes] = []
            n = 0
            while n <= limit:
                b = os.read(fd, 1 << 20)
                if not b:
                    break
                out.append(b)
                n += len(b)
            if n > limit:
                raise UnsafePath(f"{rel} under {root} is larger than {limit} bytes")
            return b"".join(out)
        finally:
            os.close(fd)


def read_text(root: Path, rel: str | Path, limit: int = 256 * 2**20) -> str:
    return read_bytes(root, rel, limit).decode(errors="replace")


def write_text(root: Path, rel: str | Path, text: str, mode: int = 0o644) -> None:
    """Write root/rel atomically: a new temporary file in the same (real) directory, renamed over the target. A
    symlink at the target is replaced, never followed; missing parents are created."""
    parts = _parts(rel)
    data = text.encode()
    with _dir(root, parts[:-1], create=True) as d:
        tmp = f".{parts[-1]}.{os.getpid()}.tmp"
        with suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=d)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=d)
        try:
            try:
                view = memoryview(data)
                while view:
                    n = os.write(fd, view)
                    if n <= 0:
                        raise OSError(errno.ENOSPC, f"short write: {len(view)} of {len(data)} bytes not written")
                    view = view[n:]
                os.fchmod(fd, mode)
            finally:
                os.close(fd)
        except BaseException:
            os.unlink(tmp, dir_fd=d)  # the target stays as it was
            raise
        os.rename(tmp, parts[-1], src_dir_fd=d, dst_dir_fd=d)
