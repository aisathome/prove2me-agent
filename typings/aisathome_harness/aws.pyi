# SPDX-License-Identifier: Apache-2.0
import threading
from collections.abc import Callable, Mapping
from pathlib import Path

IMDS: str

class Credentials:
    def __init__(self, imds: str = ..., env: Mapping[str, str] | None = None) -> None: ...
    def get(self) -> tuple[str, str, str | None]: ...

class S3Store:
    bucket: str
    region: str
    endpoint: str
    def __init__(
        self,
        bucket: str,
        region: str,
        endpoint: str | None = None,
        creds: Credentials | None = None,
        timeout: float = 60,
        retries: int = ...,
        retry_wait_s: float = ...,
    ) -> None: ...
    def _request(
        self,
        method: str,
        key: str = "",
        query: dict[str, str] | None = None,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        out: Path | None = None,
    ) -> bytes: ...
    def put_file(self, key: str, path: Path) -> None: ...
    def put(self, key: str, data: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...
    def get_file(self, key: str, path: Path) -> None: ...
    def copy(self, src: str, dst: str) -> None: ...
    def list(self, prefix: str) -> list[str]: ...

class NoticeWatch(threading.Thread):
    def __init__(
        self, on_notice: Callable[[str], None], base: str = ..., every_s: float = 5, log: Callable[[str], None] = ...
    ) -> None: ...
    def check(self) -> str | None: ...
    def stop(self) -> None: ...
