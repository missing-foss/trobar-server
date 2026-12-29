# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The production web server: waitress, with Trobar's limits.

waitress stops accepting connections once CONNECTION_LIMIT are open, idle ones
included, and closes an idle one only after CHANNEL_TIMEOUT. A client that
opens connections and never closes them can so shut everyone else out while
every worker thread sits idle: nothing is slow, nothing is locked, and new
clients are simply never answered. The limits below leave room for many such
connections and give them back within minutes, and the warning waitress logs
at the limit says who holds them.
"""
import logging
import time
from collections import Counter
from typing import Any

from waitress import create_server

_log = logging.getLogger(__name__)

THREADS = 8

# How long a connection may stay open with no request under way and no byte
# moving. A request being worked on (a transcode, a long query) is never cut by
# this: waitress only closes a connection that has none. A file download counts
# as none once the file is queued, so one whose client reads nothing for this
# long is cut. Longer than the time
# common reverse proxies keep an unused connection to the server (one to two
# minutes), so the proxy closes first and never sends a request into a
# connection the server is closing.
CHANNEL_TIMEOUT_SECONDS = 300

# waitress's own default is 100. poll() rather than select() (see create): an
# open file numbered 1024 or more makes select() fail.
CONNECTION_LIMIT = 500

# At the limit, every connection closed lets one more in and logs the warning
# again: hundreds of identical lines in a few minutes.
_WARN_EVERY_SECONDS = 60.0
_LIMIT_MESSAGE = "total open connections reached the connection limit"


class _LimitReport(logging.Filter):
    """Adds who holds the connections to waitress's warning, and lets it
    through once a minute at most."""

    def __init__(self, server: Any) -> None:
        super().__init__()
        self._server = server
        self._last: float | None = None

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.getMessage().startswith(_LIMIT_MESSAGE):
            return True
        now = time.monotonic()
        if self._last is not None and now - self._last < _WARN_EVERY_SECONDS:
            return False
        self._last = now
        record.msg = f"{record.getMessage()} ({self._holders()})"
        record.args = ()
        return True

    def _holders(self) -> str:
        channels = list(self._server.active_channels.values())
        # A file is queued whole and its request dropped at once: for most of a
        # download only the bytes left to send show that it is under way.
        busy = sum(1 for channel in channels if channel.requests or channel.total_outbufs_len)
        peers = Counter(str(channel.addr[0]) for channel in channels)
        top = ", ".join(f"{peer}: {count}" for peer, count in peers.most_common(3))
        return f"{len(channels)} open, {busy} with a request under way; most from {top}"


def create_direct(app: Any, port: int, **overrides: Any) -> Any:
    """The server for a port no proxy stands in front of, ready for run().
    It trusts no proxy, so waitress drops any forwarded header itself. It
    keeps waitress's own connection limit: it is there for one sign-in."""
    options: dict[str, Any] = {
        "host": "0.0.0.0", "port": port, "threads": 4, "ident": "trobar",
        "channel_timeout": CHANNEL_TIMEOUT_SECONDS, "asyncore_use_poll": True,
        **overrides,
    }
    return create_server(app, **options)


def create(app: Any, trusted_proxy: str, **overrides: Any) -> Any:
    """The server, ready for run(). `overrides` are waitress settings, for
    tests."""
    options: dict[str, Any] = {
        "host": "0.0.0.0", "port": 5000, "threads": THREADS, "ident": "trobar",
        "channel_timeout": CHANNEL_TIMEOUT_SECONDS,
        "connection_limit": CONNECTION_LIMIT,
        "asyncore_use_poll": True,
        "trusted_proxy": trusted_proxy,
        "trusted_proxy_headers": "x-forwarded-for x-forwarded-host x-forwarded-proto",
        **overrides,
    }
    server = create_server(app, **options)
    logging.getLogger("waitress").addFilter(_LimitReport(server))
    _log.info("web server: at most %d connections, an unused one closed after %d s",
              server.adj.connection_limit, server.adj.channel_timeout)
    return server
