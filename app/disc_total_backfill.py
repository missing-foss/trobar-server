#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A one-time pass that fills tracks.disc_total, how many discs an album
has, for files scanned before that column existed. A disc-1 track's name
on a device depends on it (device_store._device_path): until this pass reads
it, such a track keeps the name it had before.

The same shape as artist_mbid_backfill.py: the scanner only re-reads a file
whose size or modification time changed, so this pass reads the tags of every
library track whose disc total is still unread, once, and records that it ran
in app_config. A file whose tags can't be read keeps NULL, and so its name.

It runs in the long job lane (never beside a library scan), with progress in
the Background jobs panel. Reading tags is local file I/O only: no audio
decoding, no network."""

import logging
from datetime import datetime, timezone

import db
import jobs
import scanner

_log = logging.getLogger(__name__)

JOB_TYPE = "disc_total_backfill"
DONE_KEY = "disc_total_backfill_done_at"
FAILURES_KEY = "disc_total_backfill_failures"
MAX_FAILURES = 3
BATCH = 50


def maybe_queue() -> None:
    """jobs.on_idle hook: queue the pass until it has run once, as
    artist_mbid_backfill.maybe_queue does."""
    conn = db.get_conn()
    try:
        if db.get_config(conn, DONE_KEY):
            return
        if int(db.get_config(conn, FAILURES_KEY) or 0) >= MAX_FAILURES:
            return
        if jobs.cancelled_this_run(JOB_TYPE):
            return
        # A music folder that isn't there (a share not mounted yet) isn't a
        # failure of this pass: wait for it, however long, as a scan does.
        if not db.get_music_root().is_dir():
            return
        jobs.enqueue(conn, JOB_TYPE, dedupe_key=JOB_TYPE)
    finally:
        conn.close()


def run_job(_payload: dict | None = None, report=None) -> dict:
    """Job handler: reads the disc total from the tags of every library
    track that has none recorded, records it, and marks the pass done.
    Returns counts for the jobs panel."""
    root = db.get_music_root()
    if not root.is_dir():
        # Queued while it was there, gone since: not an attempt used up.
        # The next idle tick queues the pass again once the folder is back.
        _log.warning("Disc-total pass waits: the music folder %s isn't there. Is it mounted?", root)
        return {"checked": 0, "multi_disc": 0, "unreadable": 0}
    conn = db.get_conn()
    try:
        return _run(conn, root, report)
    except Exception:
        conn.rollback()
        failures = int(db.get_config(conn, FAILURES_KEY) or 0) + 1
        db.set_config(conn, FAILURES_KEY, str(failures))
        conn.commit()
        _log.warning("Disc-total pass failed (%d of %d attempts)%s", failures, MAX_FAILURES,
                     "; giving up until the failure is cleared from app_config" if failures >= MAX_FAILURES else "",
                     exc_info=True)
        raise
    finally:
        conn.close()


def _write(conn, pending: list[tuple[int, int]]) -> None:
    """One short transaction for the totals read so far; none, no
    transaction. A total the scanner has filled meanwhile is kept."""
    if not pending:
        return
    with db.write(conn):
        conn.executemany("UPDATE tracks SET disc_total = COALESCE(disc_total, ?) WHERE id = ?", pending)


class NothingRead(RuntimeError):
    """The music folder is there but the pass could read none of its files.
    Not done: run_job counts it as a failed attempt, so a later idle tick
    tries again, MAX_FAILURES times. (A missing folder isn't an attempt.)"""


def _run(conn, root, report) -> dict:
    rows = conn.execute(
        "SELECT id, relative_path FROM tracks WHERE deleted_at IS NULL AND disc_total IS NULL ORDER BY id"
    ).fetchall()
    total = len(rows)
    multi = unreadable = 0
    pending: list[tuple[int, int]] = []
    for done, row in enumerate(rows):
        if done % BATCH == 0:
            _write(conn, pending)
            pending = []
            if report is not None:
                report(done, total)
        path = root / row["relative_path"]
        # The scanner's own reader, so a format tinytag can't read (WavPack,
        # Monkey's Audio, Musepack: ffprobe) gives the same answer a scan would.
        # None: the file is missing or its tags can't be read, so it keeps NULL.
        disc_total = scanner._read_tags(path)["disc_total"] if path.is_file() else None
        if disc_total is None:
            unreadable += 1
            continue
        pending.append((disc_total, row["id"]))
        if disc_total > 1:
            multi += 1
    _write(conn, pending)
    if total and unreadable == total:
        conn.commit()
        raise NothingRead(f"none of the {total} files could be read: is the music folder mounted?")
    db.set_config(conn, DONE_KEY, datetime.now(timezone.utc).isoformat(timespec="seconds"))
    conn.commit()
    if report is not None:
        report(total, total)
    _log.info("Disc totals: read for %d files, %d of several discs (%d unreadable)", total - unreadable, multi, unreadable)
    return {"checked": total, "multi_disc": multi, "unreadable": unreadable}
