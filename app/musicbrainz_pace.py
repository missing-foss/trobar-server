# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""One pace for every request this process sends to musicbrainz.org.

MusicBrainz allows one request a second per client. The background jobs
that ask it (album lookup, fingerprint ISRCs) share a lane, so they never
overlap each other; the artist lookup behind similar artists runs while a
page loads, outside that lane. Every caller waits here instead, so the
rule holds across all of them.
"""

from __future__ import annotations

import logging
import threading
import time

_log = logging.getLogger(__name__)

INTERVAL_SECONDS = 1.0

_lock = threading.Lock()
_last = float("-inf")


def wait() -> None:
    """Block until a request may go out, and count it as sent now."""
    global _last
    with _lock:
        delay = _last + INTERVAL_SECONDS - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _last = time.monotonic()


def _reset_for_tests() -> None:
    global _last
    with _lock:
        _last = float("-inf")
