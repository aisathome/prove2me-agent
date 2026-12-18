# SPDX-License-Identifier: Apache-2.0
"""`key check`: does prove2me take our API key? One token refresh, nothing else; the key and the token stay in this
process's memory and are never printed.

The key comes from a file (`--key-file`, else P2M_API_KEY_FILE: the operator's copy) or from the SSM SecureString the
submit task reads (`--ssm`, the parameter P2M_SUBMIT_KEY_SSM names, in P2M_S3_REGION, with the caller's AWS
credentials). The answer is one line: `ok`, `expired or revoked` (HTTP 401 on the refresh) or `error` with the HTTP
status or the error's type. prove2me's keys last 30 days and its refresh does not say when ours ends, so the line adds
an estimate: 30 days from when the copy was last written (the file's mtime, the parameter's LastModifiedDate). A key
copied some days after it was made ends that much earlier than the estimate.

Exit status: 0 ok, 1 refused or an error, 2 a configuration missing.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from prove2me_agent.common.prove2me import (
    KeyRejected,
    Prove2meClient,
    Transport,
    no_redirect_transport,
)
from prove2me_agent.runtime import config

KEY_DAYS = 30  # how long prove2me's API keys last
USER_AGENT = "prove2me-agent-key-check/0.1"
Out = Callable[[str], None]


@dataclass(frozen=True, kw_only=True)
class Source:
    what: str  # "file" or "ssm <name>", for the line
    key: Callable[[], str]  # read when the token is first needed
    written: Callable[[], dt.datetime | None]  # when the copy was last written, if known


def file_source(path: Path) -> Source:
    def written() -> dt.datetime | None:
        try:
            return dt.datetime.fromtimestamp(path.stat().st_mtime, dt.UTC)
        except OSError:
            return None

    return Source(what="file", key=lambda: path.read_text().strip(), written=written)


def ssm_source(name: str, region: str, get: Callable[..., dict[str, object]] | None = None) -> Source:
    """The SSM parameter, read once on the first call (the value kept in memory only, with its LastModifiedDate)."""
    if get is None:
        from prove2me_agent.runtime.submit import ssm_parameter as get_param

        get = get_param
    got: list[dict[str, object]] = []

    def param() -> dict[str, object]:
        if not got:
            got.append(get(name, region))
        return got[0]

    def written() -> dt.datetime | None:
        v = param().get("LastModifiedDate") if got else None
        return dt.datetime.fromtimestamp(float(v), dt.UTC) if isinstance(v, int | float) else None

    return Source(what=f"ssm {name}", key=lambda: str(param()["Value"]).strip(), written=written)


def source_of(env: Mapping[str, str], key_file: Path | None, ssm: str | None) -> Source:
    """The key's source from the arguments and the environment; ConfigError naming what is missing."""
    if ssm is not None:
        name = ssm or env.get("P2M_SUBMIT_KEY_SSM", "").strip()
        region = env.get("P2M_S3_REGION", "").strip()
        missing = [v for v, x in (("P2M_SUBMIT_KEY_SSM (or --ssm NAME)", name), ("P2M_S3_REGION", region)) if not x]
        if missing:
            raise config.ConfigError(f"key check --ssm: not set: {', '.join(missing)}")
        return ssm_source(name, region)
    f = key_file or (Path(env["P2M_API_KEY_FILE"]) if env.get("P2M_API_KEY_FILE", "").strip() else None)
    if f is None:
        raise config.ConfigError("key check: name the key file (--key-file, or P2M_API_KEY_FILE) or --ssm")
    return file_source(f.expanduser())


def check(
    src: Source,
    api_base: str,
    out: Out,
    transport: Transport = no_redirect_transport,
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
) -> int:
    """One token refresh with the key; one line, never the key."""
    c = Prove2meClient(api_base, src.key, user_agent=USER_AGENT, transport=transport)
    try:
        c.token()
    except KeyRejected:
        out(f"prove2me key ({src.what}): expired or revoked (HTTP 401 on the token refresh)")
        return 1
    except (OSError, ValueError, KeyError, RuntimeError) as e:
        msg = str(e) if isinstance(e, RuntimeError) and str(e).startswith(("prove2me", "SSM", "no prove2me")) else ""
        out(f"prove2me key ({src.what}): error ({type(e).__name__}{': ' + msg[:200] if msg else ''})")
        return 1
    finally:
        c.close()
    w = src.written()
    due = ""
    if w is not None:
        end = w + dt.timedelta(days=KEY_DAYS)
        days = (end - now()).days
        due = f"; written {w:%Y-%m-%d}, so it lasts until about {end:%Y-%m-%d} ({days} days)"
    out(f"prove2me key ({src.what}): ok (platform version {c.platform_version}){due}")
    return 0


def api_base(env: Mapping[str, str]) -> str:
    return (env.get("P2M_API_BASE", "").strip() or config.DEFAULT_API_BASE).rstrip("/")


def run(env: Mapping[str, str], key_file: Path | None, ssm: str | None, out: Out, err: Out) -> int:
    try:
        src = source_of(env, key_file, ssm)
    except config.ConfigError as e:
        err(str(e))
        return 2
    return check(src, api_base(env), out)
