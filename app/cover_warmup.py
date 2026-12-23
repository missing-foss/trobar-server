#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Re-fills the cover cache for the albums a normal library scan touched.

A scan drops the cached cover of every album that gained, lost or changed a
track (covers.invalidate), so the first browse of each such album would read
a track's picture over the music share again. This module keeps the list of
those albums and, from the job runner's idle hook, makes their covers again
one album at a time: covers.get_small_cover reads the picture and writes both
the full cover and the thumbnail.

What it deliberately does not do:
- warm after a forced rescan. That wipes the whole cache, and warming every
  album would write the full library's covers into the data folder at once.
  The cache fills as albums are browsed, as before.
- outlive a restart. The list is held in memory only: albums left in it when
  the server stops are made on their first browse, as before.
- delay a job. The hook gives up its turn as soon as any job is queued, and
  after WARM_BUDGET_SECONDS in any case; the rest waits for the next idle
  cycle. Only one thread warms at a time, though both worker lanes run the
  hook."""

import logging
import os
import threading
import time
from pathlib import Path

import covers
import db

_log = logging.getLogger(__name__)

# How long one idle-hook call may keep warming before it hands the lane
# back. One album is one picture read plus one downscale, well under this.
WARM_BUDGET_SECONDS = 2.0

_pending_lock = threading.Lock()
# Insertion-ordered set: a dict whose keys are (artist, album).
_pending: dict[tuple[str, str], None] = {}
# Held for a whole warming pass, so the two lanes never warm side by side.
_warming = threading.Lock()


def queue(albums) -> None:
    """Add (artist, album) pairs to warm. A pair already waiting keeps its
    place."""
    with _pending_lock:
        for key in albums:
            _pending.setdefault(key, None)


def forget_all() -> None:
    """Drop everything still waiting: a forced rescan wiped the cache, and
    its own albums are not warmed."""
    with _pending_lock:
        _pending.clear()


def pending_count() -> int:
    with _pending_lock:
        return len(_pending)


def _pop() -> tuple[str, str] | None:
    with _pending_lock:
        if not _pending:
            return None
        key = next(iter(_pending))
        del _pending[key]
        return key


def _source(conn, root: Path, artist: str, album: str) -> Path | None:
    """One live track of the album, found the way the cover route finds it
    (web_common._library_cover_row), or None when the album has none left
    or the stored path would leave the music folder."""
    row = conn.execute(
        "SELECT relative_path FROM tracks WHERE deleted_at IS NULL "
        "AND album = ? AND (album_artist = ? OR artist = ?) LIMIT 1",
        (album, artist, artist),
    ).fetchone()
    if row is None:
        return None
    base = os.path.normpath(str(root))
    full = os.path.normpath(os.path.join(base, row["relative_path"]))
    if not full.startswith(base + os.sep):
        return None
    return Path(full)


def _job_queued(conn) -> bool:
    return conn.execute("SELECT 1 FROM jobs WHERE state = 'queued' LIMIT 1").fetchone() is not None


def warm_some() -> int:
    """jobs.on_idle hook: warm waiting albums until none is left, a job is
    queued, or the time budget is spent. Returns how many albums it took off
    the list (for the tests)."""
    if not _pending or not _warming.acquire(blocking=False):
        return 0
    taken = 0
    try:
        deadline = time.monotonic() + WARM_BUDGET_SECONDS
        root = db.get_music_root()
        if not root.is_dir():
            # A share not mounted: keep the list for when it is back.
            return 0
        conn = db.get_conn()
        try:
            while time.monotonic() < deadline and not _job_queued(conn):
                key = _pop()
                if key is None:
                    break
                taken += 1
                artist, album = key
                source = _source(conn, root, artist, album)
                if source is None:
                    continue
                try:
                    covers.get_small_cover(artist, album, source)
                except Exception:
                    # One unreadable picture must not stop the rest; the
                    # album's first browse tries again, as before.
                    _log.warning("Cover warm-up skipped %r / %r", artist, album, exc_info=True)
        finally:
            conn.close()
    finally:
        _warming.release()
    return taken
