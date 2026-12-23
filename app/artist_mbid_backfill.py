#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A one-time pass that fills tracks.artist_mbid and tracks.album_artist_mbid,
the artists' MusicBrainz ids, for files scanned before those columns existed.

The same shape as mbid_backfill.py, for the same reason: the scanner only
re-reads a file whose size or modification time changed. This pass re-reads
the tags of every library track that has neither id yet, once, and records
that it ran in app_config, so a library whose files carry no artist ids isn't
re-read on every start.

It runs in the long job lane (never beside a library scan), with progress in
the Background jobs panel. Reading tags is local file I/O only: no audio
decoding, no network."""

import logging
from datetime import datetime, timezone

from tinytag import TinyTag

import db
import jobs
import scanner

_log = logging.getLogger(__name__)

JOB_TYPE = "artist_mbid_backfill"
DONE_KEY = "artist_mbid_backfill_done_at"
# A pass that fails is queued again on a later idle tick, up to this many
# times; then it stops and the log says why.
FAILURES_KEY = "artist_mbid_backfill_failures"
MAX_FAILURES = 3
# Tags are read with no transaction open, and written at this many files, in
# one short transaction, as in mbid_backfill.
BATCH = 50


def maybe_queue() -> None:
    """jobs.on_idle hook: queue the pass until it has run once, as
    mbid_backfill.maybe_queue does."""
    conn = db.get_conn()
    try:
        if db.get_config(conn, DONE_KEY):
            return
        if int(db.get_config(conn, FAILURES_KEY) or 0) >= MAX_FAILURES:
            return
        if jobs.cancelled_this_run(JOB_TYPE):
            return
        jobs.enqueue(conn, JOB_TYPE, dedupe_key=JOB_TYPE)
    finally:
        conn.close()


def run_job(_payload: dict | None = None, report=None) -> dict:
    """Job handler: reads both artist ids from the tags of every library
    track that has neither, records what it found, and marks the pass done.
    Returns counts for the jobs panel."""
    root = db.get_music_root()
    conn = db.get_conn()
    try:
        return _run(conn, root, report)
    except Exception:
        conn.rollback()
        failures = int(db.get_config(conn, FAILURES_KEY) or 0) + 1
        db.set_config(conn, FAILURES_KEY, str(failures))
        conn.commit()
        _log.warning("MusicBrainz artist-id pass failed (%d of %d attempts)%s", failures, MAX_FAILURES,
                     "; giving up until the failure is cleared from app_config" if failures >= MAX_FAILURES else "",
                     exc_info=True)
        raise
    finally:
        conn.close()


def _write(conn, pending: list[tuple[str | None, str | None, int]]) -> None:
    """One short transaction for the ids read so far; none, no transaction.
    A column the scanner has filled meanwhile is kept."""
    if not pending:
        return
    with db.write(conn):
        conn.executemany(
            "UPDATE tracks SET artist_mbid = COALESCE(artist_mbid, ?), "
            "album_artist_mbid = COALESCE(album_artist_mbid, ?) WHERE id = ?", pending)


def _run(conn, root, report) -> dict:
    rows = conn.execute(
        "SELECT id, relative_path FROM tracks WHERE deleted_at IS NULL "
        "AND artist_mbid IS NULL AND album_artist_mbid IS NULL ORDER BY id"
    ).fetchall()
    total = len(rows)
    found = unreadable = 0
    pending: list[tuple[str | None, str | None, int]] = []
    for done, row in enumerate(rows):
        if done % BATCH == 0:
            _write(conn, pending)
            pending = []
            if report is not None:
                report(done, total)
        try:
            tag = TinyTag.get(root / row["relative_path"])
        except Exception:
            unreadable += 1
            continue
        artist_mbid, album_artist_mbid = scanner._artist_mbids(tag.other)
        if artist_mbid or album_artist_mbid:
            pending.append((artist_mbid, album_artist_mbid, row["id"]))
            found += 1
    _write(conn, pending)
    db.set_config(conn, DONE_KEY, datetime.now(timezone.utc).isoformat(timespec="seconds"))
    conn.commit()
    if report is not None:
        report(total, total)
    _log.info("MusicBrainz artist ids: found in %d of %d files (%d unreadable)", found, total, unreadable)
    return {"checked": total, "found": found, "unreadable": unreadable}
