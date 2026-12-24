#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for sync_state.py's recompute core (#41's own highest-value
target): required_track_ids_for_device, recompute_device_state, and
delete_selection. This is the central, non-trivial logic every device
sync flows through — and the mechanism #74's playlist-unshare revocation
leans on (delete selection -> recompute -> device_track_state flips to
'removed' -> the device is told to delete the files) — so a silent
regression here hurts users directly.

    python3 -m unittest test_sync_state -v      # from app/

In-memory SQLite (db.SCHEMA + db._run_migrations()), no Flask — same
harness pattern as test_selections.py / test_playlist_sync.py.
"""
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db
import device_store
import selection_store
import sync_state


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(db.SCHEMA)
    db._run_migrations(conn)
    db._migrate_device_own_files(conn)
    db._migrate_device_own_coverage(conn)
    db._migrate_devices_player_profile(conn)
    db._migrate_tracks_disc_total(conn)
    db._migrate_devices_last_sync_completed_at(conn)
    db._migrate_devices_last_ack_at(conn)
    return conn


def _make_user(conn: sqlite3.Connection, username: str = "alice") -> int:
    cur = conn.execute("INSERT INTO users (username) VALUES (?)", (username,))
    conn.commit()
    return sync_state._new_id(cur)


def _make_track(conn: sqlite3.Connection, artist: str, album: str, title: str,
                relative_path: str, deleted: bool = False,
                track_no: int | None = None, disc_no: int | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO tracks (relative_path, artist, album, title, track_no, disc_no, "
        "size, mtime, deleted_at) VALUES (?, ?, ?, ?, ?, ?, 1000, 0, ?)",
        (relative_path, artist, album, title, track_no, disc_no,
         "2026-01-01" if deleted else None),
    )
    conn.commit()
    return sync_state._new_id(cur)


def _status(conn: sqlite3.Connection, device_id: int, track_id: int) -> str | None:
    row = conn.execute(
        "SELECT status FROM device_track_state WHERE device_id = ? AND track_id = ?",
        (device_id, track_id),
    ).fetchone()
    return row["status"] if row else None


class RequiredTrackIdsTests(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")

    def test_artist_selection_resolves_all_that_artists_tracks(self):
        t1 = _make_track(self.conn, "Aphelion", "Event Horizon", "Singularity", "a/1.flac")
        t2 = _make_track(self.conn, "Aphelion", "Parallax", "Redshift", "a/2.flac")
        _make_track(self.conn, "Other", "X", "Y", "b/1.flac")  # different artist, excluded
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {t1, t2})

    def test_an_artist_selection_takes_the_albums_it_is_the_album_artist_of(self):
        # "Various Artists" selects every compilation; an artist's guest track
        # on their own album joins.
        comp = _make_track(self.conn, "Performer A", "Now 42", "One", "now/1.flac")
        guest = _make_track(self.conn, "Aphelion feat. Cinder", "Event Horizon", "B", "a/2.flac")
        own = _make_track(self.conn, "Aphelion", "Event Horizon", "A", "a/1.flac")
        self.conn.execute("UPDATE tracks SET album_artist = 'Various Artists' WHERE id = ?", (comp,))
        self.conn.execute("UPDATE tracks SET album_artist = 'Aphelion' WHERE id IN (?, ?)", (guest, own))
        self.conn.commit()
        sync_state.create_selection(self.conn, "artist", "Various Artists", self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {comp})
        other, _ = sync_state.create_device(self.conn, self.user, "player")
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [other])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, other), {own, guest})

    def test_album_selection_resolves_only_that_album(self):
        t1 = _make_track(self.conn, "Aphelion", "Event Horizon", "Singularity", "a/1.flac")
        _make_track(self.conn, "Aphelion", "Parallax", "Redshift", "a/2.flac")  # other album
        sync_state.create_selection(self.conn, "album", "Aphelion||Event Horizon", self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {t1})

    def _compilation(self):
        a = _make_track(self.conn, "Performer A", "Now 42", "One", "now/1.flac")
        b = _make_track(self.conn, "Performer B", "Now 42", "Two", "now/2.flac")
        self.conn.execute("UPDATE tracks SET album_artist = 'Various Artists' WHERE album = 'Now 42'")
        self.conn.commit()
        return a, b

    def test_an_album_selected_by_its_album_artist_is_the_whole_album(self):
        a, b = self._compilation()
        sync_state.create_selection(self.conn, "album", "Various Artists||Now 42", self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {a, b})

    def test_an_album_selected_by_a_track_artist_is_that_artists_tracks_on_it(self):
        # What every selection made before the album-artist grouping is, kept
        # exactly: no migration.
        a, _b = self._compilation()
        sync_state.create_selection(self.conn, "album", "Performer A||Now 42", self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {a})

    def test_a_track_whose_album_artist_is_not_read_yet_counts_as_its_artists(self):
        a, _b = self._compilation()
        self.conn.execute("UPDATE tracks SET album_artist = NULL")
        sync_state.create_selection(self.conn, "album", "Various Artists||Now 42", self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), set())
        sync_state.create_selection(self.conn, "album", "Performer A||Now 42", self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {a})

    def test_a_guest_track_joins_its_albums_selection(self):
        # The one change for an existing selection: a track crediting another
        # artist but tagged with the album's artist belongs to the album.
        own = _make_track(self.conn, "Aphelion", "Event Horizon", "A", "a/1.flac")
        guest = _make_track(self.conn, "Aphelion feat. Cinder", "Event Horizon", "B", "a/2.flac")
        self.conn.execute("UPDATE tracks SET album_artist = 'Aphelion'")
        self.conn.commit()
        sync_state.create_selection(self.conn, "album", "Aphelion||Event Horizon", self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {own, guest})

    def test_deleted_tracks_are_excluded(self):
        live = _make_track(self.conn, "Aphelion", "Event Horizon", "A", "a/1.flac")
        _make_track(self.conn, "Aphelion", "Event Horizon", "B", "a/2.flac", deleted=True)
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {live})

    def test_playlist_selection_uses_matched_tracks_only(self):
        t1 = _make_track(self.conn, "Aphelion", "Event Horizon", "A", "a/1.flac")
        cur = self.conn.execute(
            "INSERT INTO playlists (title, source_provider) VALUES ('Mix', 'roon')")
        pl_id = sync_state._new_id(cur)
        self.conn.execute(
            "INSERT INTO playlist_tracks (playlist_id, position, artist, title, matched_track_id) "
            "VALUES (?, 0, 'Aphelion', 'A', ?)", (pl_id, t1))
        # An unmatched playlist entry (no local file) must contribute nothing.
        self.conn.execute(
            "INSERT INTO playlist_tracks (playlist_id, position, artist, title, matched_track_id) "
            "VALUES (?, 1, 'Ghost', 'Nowhere', NULL)", (pl_id,))
        self.conn.commit()
        sync_state.create_selection(self.conn, "playlist", str(pl_id), self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {t1})

    def test_union_across_selections_dedups_a_shared_track(self):
        # A track in both an artist selection and a playlist selection is
        # required exactly once — the union-dedup guarantee the whole
        # recompute model rests on.
        shared = _make_track(self.conn, "Aphelion", "Event Horizon", "A", "a/1.flac")
        cur = self.conn.execute("INSERT INTO playlists (title, source_provider) VALUES ('Mix', 'roon')")
        pl_id = sync_state._new_id(cur)
        self.conn.execute(
            "INSERT INTO playlist_tracks (playlist_id, position, artist, title, matched_track_id) "
            "VALUES (?, 0, 'Aphelion', 'A', ?)", (pl_id, shared))
        self.conn.commit()
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        sync_state.create_selection(self.conn, "playlist", str(pl_id), self.user, [self.device])
        self.assertEqual(sync_state.required_track_ids_for_device(self.conn, self.device), {shared})

    def test_exclude_autofit_flag(self):
        manual = _make_track(self.conn, "Aphelion", "Event Horizon", "A", "a/1.flac")
        auto = _make_track(self.conn, "Beacon", "Drift", "B", "b/1.flac")
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        auto_sel = sync_state.create_autofit_selection(self.conn, self.device, self.user)
        self.conn.execute(
            "INSERT INTO autofit_tracks (selection_id, track_id) VALUES (?, ?)", (auto_sel, auto))
        self.conn.commit()
        self.assertEqual(
            sync_state.required_track_ids_for_device(self.conn, self.device), {manual, auto})
        self.assertEqual(
            sync_state.required_track_ids_for_device(self.conn, self.device, exclude_autofit=True),
            {manual})


class RecomputeDeviceStateTests(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.t1 = _make_track(self.conn, "Aphelion", "Event Horizon", "A", "a/1.flac")
        self.t2 = _make_track(self.conn, "Aphelion", "Event Horizon", "B", "a/2.flac")

    def test_newly_required_track_becomes_pending(self):
        # create_selection already calls recompute internally.
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.assertEqual(_status(self.conn, self.device, self.t1), "pending")
        self.assertEqual(_status(self.conn, self.device, self.t2), "pending")

    def test_downloaded_and_excluded_tracks_still_required_are_not_requeued(self):
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        # Simulate the device having reported one downloaded, and the user
        # having deleted the other on-device (excluded).
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded' WHERE device_id=? AND track_id=?",
            (self.device, self.t1))
        self.conn.execute(
            "UPDATE device_track_state SET status='excluded' WHERE device_id=? AND track_id=?",
            (self.device, self.t2))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        # Both still required, so neither is flipped back to pending.
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")
        self.assertEqual(_status(self.conn, self.device, self.t2), "excluded")

    def test_track_no_longer_required_is_marked_removed(self):
        sel = sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded' WHERE device_id=?", (self.device,))
        self.conn.commit()
        # Unassign the device from the selection, then recompute.
        self.conn.execute(
            "DELETE FROM selection_devices WHERE selection_id=? AND device_id=?", (sel, self.device))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(_status(self.conn, self.device, self.t1), "removed")
        self.assertEqual(_status(self.conn, self.device, self.t2), "removed")

    def test_device_sourced_device_is_never_pruned(self):
        # #63: with source_of_truth='device', unrequired downloaded tracks are
        # NOT marked removed — the device keeps them (survives a server-DB loss).
        sel = sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded' WHERE device_id=?", (self.device,))
        self.conn.execute(
            "UPDATE devices SET source_of_truth='device' WHERE id=?", (self.device,))
        self.conn.execute(
            "DELETE FROM selection_devices WHERE selection_id=? AND device_id=?", (sel, self.device))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")
        self.assertEqual(_status(self.conn, self.device, self.t2), "downloaded")

    def test_device_sourced_still_downloads_newly_required(self):
        # #63: the switch is deletion-only — the server can still ADD content.
        self.conn.execute(
            "UPDATE devices SET source_of_truth='device' WHERE id=?", (self.device,))
        self.conn.commit()
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.assertEqual(_status(self.conn, self.device, self.t1), "pending")
        self.assertEqual(_status(self.conn, self.device, self.t2), "pending")

    def test_flipping_back_to_server_re_prunes(self):
        # #63: 'device' -> 'server' re-enables pruning on the next recompute.
        sel = sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded' WHERE device_id=?", (self.device,))
        self.conn.execute(
            "UPDATE devices SET source_of_truth='device' WHERE id=?", (self.device,))
        self.conn.execute(
            "DELETE FROM selection_devices WHERE selection_id=? AND device_id=?", (sel, self.device))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")  # protected
        self.conn.execute(
            "UPDATE devices SET source_of_truth='server' WHERE id=?", (self.device,))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(_status(self.conn, self.device, self.t1), "removed")  # now pruned
        self.assertEqual(_status(self.conn, self.device, self.t2), "removed")

    def test_removed_track_that_becomes_required_again_is_requeued(self):
        sel = sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.conn.execute(
            "DELETE FROM selection_devices WHERE selection_id=? AND device_id=?", (sel, self.device))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(_status(self.conn, self.device, self.t1), "removed")
        # Re-assign — the 'removed' row must flip back to 'pending', not stay removed.
        self.conn.execute(
            "INSERT INTO selection_devices (selection_id, device_id) VALUES (?, ?)", (sel, self.device))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(_status(self.conn, self.device, self.t1), "pending")

    def test_already_removed_and_still_not_required_is_left_alone(self):
        # No selection at all — an existing 'removed' row must stay
        # 'removed' AND not be re-touched: recompute_device_state's second
        # loop guards on `status != "removed"`, so it must skip this row
        # entirely rather than re-marking it and churning updated_at.
        # Assert the timestamp is untouched, which is what "left alone"
        # actually means (status alone can't distinguish "skipped" from
        # "re-marked to the same value").
        self.conn.execute(
            "INSERT INTO device_track_state (device_id, track_id, status, updated_at) "
            "VALUES (?, ?, 'removed', '2020-01-01 00:00:00')",
            (self.device, self.t1))
        self.conn.commit()
        before = self.conn.execute(
            "SELECT updated_at FROM device_track_state WHERE device_id=? AND track_id=?",
            (self.device, self.t1)).fetchone()["updated_at"]
        sync_state.recompute_device_state(self.conn, self.device)
        after = self.conn.execute(
            "SELECT status, updated_at FROM device_track_state WHERE device_id=? AND track_id=?",
            (self.device, self.t1)).fetchone()
        self.assertEqual(after["status"], "removed")
        self.assertEqual(after["updated_at"], before)  # skipped, not re-marked


class GoneTrackBackTests(unittest.TestCase):
    """A track whose file left the library while a device held it, then came
    back. Every device loses the « no longer on the server » mark, whether or
    not its selections still hold the track: the file is back, so the mark is
    no longer true. A device that keeps its own list keeps the track; one
    whose list the server owns has it removed only when no selection holds
    it, as for any track."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.track = _make_track(self.conn, "Aphelion", "Event Horizon", "Perihelion", "a/1.flac")
        self.other = _make_track(self.conn, "Beacon", "Drift", "Tide", "b/1.flac")

    def _own_list(self):
        self.conn.execute("UPDATE devices SET source_of_truth='device' WHERE id=?", (self.device,))
        self.conn.commit()

    def _delivered(self):
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded' WHERE device_id=? AND track_id=?",
            (self.device, self.track))
        self.conn.commit()

    def _file(self, present):
        self.conn.execute("UPDATE tracks SET deleted_at = ? WHERE id = ?",
                          (None if present else "2026-12-01 10:00:00", self.track))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)

    def _autofill_holding(self, track_id):
        sel = sync_state.create_autofit_selection(self.conn, self.device, self.user)
        self.conn.execute("DELETE FROM autofit_tracks WHERE selection_id = ?", (sel,))
        self.conn.execute("INSERT INTO autofit_tracks (selection_id, track_id) VALUES (?, ?)", (sel, track_id))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        return sel

    def test_an_auto_fill_set_rebuilt_while_the_file_was_missing(self):
        self._own_list()
        sel = self._autofill_holding(self.track)
        self._delivered()
        self._file(present=False)
        self.assertEqual(_status(self.conn, self.device, self.track), "gone")
        # Rebuilt while the file was missing: the set holds another track now.
        self.conn.execute("DELETE FROM autofit_tracks WHERE selection_id = ?", (sel,))
        self.conn.execute("INSERT INTO autofit_tracks (selection_id, track_id) VALUES (?, ?)", (sel, self.other))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(_status(self.conn, self.device, self.track), "gone")  # still missing: still true
        self._file(present=True)
        self.assertEqual(_status(self.conn, self.device, self.track), "downloaded")
        self.assertEqual(device_store.gone_track_count(self.conn, self.device), 0)

    def test_a_selection_dropped_while_the_file_was_missing(self):
        self._own_list()
        sel = sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self._delivered()
        self._file(present=False)
        self.conn.execute("DELETE FROM selection_devices WHERE selection_id=? AND device_id=?", (sel, self.device))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(_status(self.conn, self.device, self.track), "gone")
        self._file(present=True)
        self.assertEqual(_status(self.conn, self.device, self.track), "downloaded")

    def test_a_selection_that_still_holds_it(self):
        # The control: the case that already cleared the mark.
        self._own_list()
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self._delivered()
        self._file(present=False)
        self.assertEqual(_status(self.conn, self.device, self.track), "gone")
        self._file(present=True)
        self.assertEqual(_status(self.conn, self.device, self.track), "downloaded")

    def test_a_server_managed_device_still_removes_what_no_selection_holds(self):
        sel = self._autofill_holding(self.track)
        self._delivered()
        self._file(present=False)
        self.conn.execute("DELETE FROM autofit_tracks WHERE selection_id = ?", (sel,))
        self.conn.execute("INSERT INTO autofit_tracks (selection_id, track_id) VALUES (?, ?)", (sel, self.other))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(_status(self.conn, self.device, self.track), "removed")
        self._file(present=True)
        self.assertEqual(_status(self.conn, self.device, self.track), "removed")


class AckTests(unittest.TestCase):
    """An ack applies only to the state the device was told about, and a
    deletion names the file the device was actually given."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.track = _make_track(self.conn, "Aphelion", "Event Horizon", "Perihelion",
                                 "Aphelion/Event Horizon/01.flac", track_no=1)
        self.selection = sync_state.create_selection(
            self.conn, "artist", "Aphelion", self.user, [self.device])

    def _to_delete(self):
        return [t["relative_path"] for t in sync_state.get_changes(self.conn, self.device)["to_delete"]]

    def test_a_removed_ack_after_the_track_was_selected_again_is_ignored(self):
        self.assertTrue(sync_state.ack(self.conn, self.device, self.track, "downloaded"))
        sync_state.delete_selection(self.conn, self.selection)
        self.assertEqual(_status(self.conn, self.device, self.track), "removed")
        # The device fetched to_delete; before its ack, the track is selected again.
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        with self.assertLogs("device_store", level="INFO"):
            self.assertFalse(sync_state.ack(self.conn, self.device, self.track, "removed"))
        self.assertEqual(_status(self.conn, self.device, self.track), "pending")

    def test_a_downloaded_ack_after_the_track_was_deselected_is_ignored(self):
        # The device fetched to_download; before its ack, the track is deselected.
        sync_state.delete_selection(self.conn, self.selection)
        with self.assertLogs("device_store", level="INFO"):
            self.assertFalse(sync_state.ack(self.conn, self.device, self.track, "downloaded", 900))
        self.assertEqual(_status(self.conn, self.device, self.track), "removed")

    def test_acks_in_the_expected_state_apply(self):
        self.assertTrue(sync_state.ack(self.conn, self.device, self.track, "downloaded", 900))
        self.assertTrue(sync_state.ack(self.conn, self.device, self.track, "downloaded", 901))
        sync_state.delete_selection(self.conn, self.selection)
        self.assertTrue(sync_state.ack(self.conn, self.device, self.track, "removed"))
        self.assertIsNone(_status(self.conn, self.device, self.track))

    def test_a_deletion_after_a_format_change_names_the_delivered_file(self):
        sync_state.ack(self.conn, self.device, self.track, "downloaded")
        # What PATCH /api/devices/<id> does on a format change.
        self.conn.execute("UPDATE devices SET transcode_format = 'mp3_320' WHERE id = ?", (self.device,))
        self.conn.execute("UPDATE device_track_state SET status = 'pending' "
                          "WHERE device_id = ? AND status = 'downloaded'", (self.device,))
        self.conn.commit()
        sync_state.delete_selection(self.conn, self.selection)
        self.assertEqual(self._to_delete(), ["Aphelion/Event Horizon/01 - Perihelion.flac"])

    def _change_format(self, device_id, fmt):
        # What PATCH /api/devices/<id> does on a format change.
        self.conn.execute("UPDATE devices SET transcode_format = ? WHERE id = ?", (fmt, device_id))
        self.conn.execute("UPDATE device_track_state SET status = 'pending' "
                          "WHERE device_id = ? AND status = 'downloaded'", (device_id,))
        self.conn.commit()

    def test_a_manifest_after_a_format_change_names_the_file_it_reported(self):
        # The device acked the .flac, the format changed, and the device's
        # manifest then reports the .mp3 it holds now (its ack was lost).
        sync_state.ack(self.conn, self.device, self.track, "downloaded")
        self._change_format(self.device, "mp3_320")
        self.assertEqual(sync_state.record_device_manifest(
            self.conn, self.device, ["Aphelion/Event Horizon/01 - Perihelion.mp3"]),
            {"matched": 1, "unmatched": 0})
        sync_state.delete_selection(self.conn, self.selection)
        self.assertEqual(self._to_delete(), ["Aphelion/Event Horizon/01 - Perihelion.mp3"])

    def test_a_transfer_keeps_the_delivered_name(self):
        sync_state.ack(self.conn, self.device, self.track, "downloaded")
        self._change_format(self.device, "mp3_320")
        sync_state.delete_selection(self.conn, self.selection)
        new_device, _ = sync_state.create_device(self.conn, self.user, "new phone")
        sync_state.transfer_device(self.conn, self.device, new_device)
        changes = sync_state.get_changes(self.conn, new_device)
        self.assertEqual([t["relative_path"] for t in changes["to_delete"]],
                         ["Aphelion/Event Horizon/01 - Perihelion.flac"])

    def test_a_row_without_a_delivered_path_still_gets_the_computed_name(self):
        sync_state.ack(self.conn, self.device, self.track, "downloaded")
        self.conn.execute("UPDATE device_track_state SET delivered_path = NULL")
        self.conn.commit()
        sync_state.delete_selection(self.conn, self.selection)
        self.assertEqual(self._to_delete(), ["Aphelion/Event Horizon/01 - Perihelion.flac"])


class BackfillDeliveredPathTests(unittest.TestCase):
    """Rows delivered before deliveries recorded a name get the name they were
    delivered under, so a later layout change can't make a deletion miss."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.mp3, _ = sync_state.create_device(self.conn, self.user, "player", transcode_format="mp3_320")
        self.flac, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.track = _make_track(self.conn, "Aphelion", "Event Horizon", "Perihelion",
                                 "Aphelion/Event Horizon/01.flac", track_no=1)
        self.other = _make_track(self.conn, "Aphelion", "Event Horizon", "Aphelion Rising",
                                 "Aphelion/Event Horizon/02.flac", track_no=2)
        self.conn.execute("UPDATE tracks SET lossless = 1")
        rows = [(self.mp3, self.track, "downloaded", None), (self.flac, self.track, "downloaded", None),
                (self.flac, self.other, "removed", None),
                (self.mp3, self.other, "downloaded", "Old Name/Elsewhere/02.mp3")]
        self.conn.executemany(
            "INSERT INTO device_track_state (device_id, track_id, status, delivered_path) VALUES (?, ?, ?, ?)", rows)
        self.conn.commit()

    def _paths(self):
        return {(r["device_id"], r["track_id"]): r["delivered_path"] for r in self.conn.execute(
            "SELECT device_id, track_id, delivered_path FROM device_track_state")}

    def test_downloaded_rows_get_their_devices_name_and_nothing_else_changes(self):
        with self.assertLogs("device_store", level="INFO"):
            self.assertEqual(sync_state.backfill_delivered_paths(self.conn), 2)
        self.assertEqual(self._paths(), {
            (self.mp3, self.track): "Aphelion/Event Horizon/01 - Perihelion.mp3",
            (self.flac, self.track): "Aphelion/Event Horizon/01 - Perihelion.flac",
            (self.flac, self.other): None,  # removed: may never have been delivered
            (self.mp3, self.other): "Old Name/Elsewhere/02.mp3",  # recorded: kept
        })

    def test_a_second_run_finds_nothing(self):
        sync_state.backfill_delivered_paths(self.conn)
        self.assertEqual(sync_state.backfill_delivered_paths(self.conn), 0)

    def test_init_db_runs_it(self):
        tmp = tempfile.mkdtemp(prefix="trobar-test-backfill-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        for name, value in (("DATA_DIR", Path(tmp)), ("DB_PATH", Path(tmp) / "music-sync.db")):
            patcher = mock.patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        with mock.patch.object(db, "_backfill_delivered_paths") as backfill:
            db.init_db()
        backfill.assert_called_once()

    def test_init_db_runs_it_only_when_something_is_missing(self):
        with mock.patch.object(sync_state, "backfill_delivered_paths") as backfill:
            db._backfill_delivered_paths(self.conn)
            backfill.assert_called_once()
            self.conn.execute("UPDATE device_track_state SET delivered_path = 'x' WHERE status = 'downloaded'")
            backfill.reset_mock()
            db._backfill_delivered_paths(self.conn)
            backfill.assert_not_called()

class DiscPrefixTests(unittest.TestCase):
    """Disc 1 carries a CD1- prefix only when its tags say the album has
    several discs (disc_total above 1): a single-disc album tagged "disc 1"
    isn't named as one disc of several. A later disc always carries CDn-.
    A track whose disc total hasn't been read yet (NULL) keeps the name it
    had, CD1-. Files a device already holds under CD1- keep that name."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "player")
        self.one = _make_track(self.conn, "Alice Ray", "Lanterns", "Harbour",
                               "Alice Ray/Lanterns/02.flac", track_no=2, disc_no=1)
        self.two = _make_track(self.conn, "Alice Ray", "Lanterns", "Tide Clock",
                               "Alice Ray/Lanterns/CD2/01.flac", track_no=1, disc_no=2)
        self.none = _make_track(self.conn, "Bob Fenn", "Paper Moons", "Paper Moons",
                                "Bob Fenn/Paper Moons/01.flac", track_no=1)
        self.conn.execute("UPDATE tracks SET disc_total = 1")
        self.conn.commit()

    def _row(self, track_id, disc_total="keep"):
        if disc_total != "keep":
            self.conn.execute("UPDATE tracks SET disc_total = ? WHERE id = ?", (disc_total, track_id))
        return self.conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()

    def test_disc_one_has_a_prefix_only_on_an_album_of_several_discs(self):
        for total, name in ((1, "02 - Harbour"), (0, "02 - Harbour"), (2, "CD1-02 - Harbour"),
                            (None, "CD1-02 - Harbour")):
            with self.subTest(disc_total=total):
                self.assertEqual(sync_state.device_path(self._row(self.one, total)),
                                 f"Alice Ray/Lanterns/{name}.flac")

    def test_a_later_disc_always_has_its_prefix(self):
        for total in (2, 1, 0, None):
            with self.subTest(disc_total=total):
                self.assertEqual(sync_state.device_path(self._row(self.two, total)),
                                 "Alice Ray/Lanterns/CD2-01 - Tide Clock.flac")

    def test_no_disc_no_prefix(self):
        for total in (2, None):
            with self.subTest(disc_total=total):
                self.assertEqual(sync_state.device_path(self._row(self.none, total)),
                                 "Bob Fenn/Paper Moons/01 - Paper Moons.flac")

    def test_the_cd1_and_legacy_names_keep_the_prefix_whatever_the_total(self):
        row = self._row(self.one, 1)
        self.assertEqual(device_store.cd1_device_path(row), "Alice Ray/Lanterns/CD1-02 - Harbour.flac")
        self.assertEqual(sync_state.legacy_device_path(row), "Alice Ray/Lanterns/CD1-02 - Harbour.flac")

    def _delivered(self, total):
        """What the device is told to download for disc 1 with this total,
        and the name the server records once the device acknowledges it."""
        self._row(self.one, total)
        self.conn.execute("DELETE FROM device_track_state")
        sync_state.create_selection(self.conn, "artist", "Alice Ray", self.user, [self.device])
        sent = {t["track_id"]: t["relative_path"]
                for t in sync_state.get_changes(self.conn, self.device)["to_download"]}[self.one]
        sync_state.ack(self.conn, self.device, self.one, "downloaded")
        recorded = self.conn.execute("SELECT delivered_path FROM device_track_state WHERE device_id = ? "
                                     "AND track_id = ?", (self.device, self.one)).fetchone()["delivered_path"]
        return sent, recorded

    def test_the_device_downloads_and_the_server_records_the_name_the_rule_gives(self):
        for total, name in ((1, "02 - Harbour"), (2, "CD1-02 - Harbour")):
            with self.subTest(disc_total=total):
                path = f"Alice Ray/Lanterns/{name}.flac"
                self.assertEqual(self._delivered(total), (path, path))

    def test_disc_one_of_several_still_sorts_before_disc_two(self):
        self.assertLess(sync_state.device_path(self._row(self.one, 2)),
                        sync_state.device_path(self._row(self.two, 2)))

    def test_disc_one_still_sorts_before_disc_two(self):
        # A device that orders by name (the watch) keeps the album's order.
        self.assertLess(sync_state.device_path(self._row(self.one)),
                        sync_state.device_path(self._row(self.two)))

    def test_a_manifest_naming_the_cd1_form_matches_the_track(self):
        # Under its album artist, so the name differs from the legacy
        # (track artist) layout's: only the CD1- form of today's layout
        # can match it.
        self.conn.execute("UPDATE tracks SET album_artist = 'Various Artists' WHERE id = ?", (self.one,))
        result = sync_state.record_device_manifest(
            self.conn, self.device, ["Various Artists/Lanterns/CD1-02 - Harbour.flac"])
        self.assertEqual(result, {"matched": 1, "unmatched": 0})
        self.assertEqual(_status(self.conn, self.device, self.one), "downloaded")

    def test_a_track_delivered_as_cd1_keeps_that_name(self):
        self.conn.execute(
            "INSERT INTO device_track_state (device_id, track_id, status, delivered_path) "
            "VALUES (?, ?, 'downloaded', NULL)", (self.device, self.one))
        sync_state.backfill_delivered_paths(self.conn)
        row = self.conn.execute(
            "SELECT t.*, dts.status, dts.delivered_path FROM tracks t JOIN device_track_state dts "
            "ON dts.track_id = t.id WHERE t.id = ?", (self.one,)).fetchone()
        self.assertEqual(row["delivered_path"], "Alice Ray/Lanterns/CD1-02 - Harbour.flac")
        self.assertEqual(sync_state.on_device_path(row, None), "Alice Ray/Lanterns/CD1-02 - Harbour.flac")


class AlbumArtistLayoutTests(unittest.TestCase):
    """A new delivery goes under the album artist's folder; a track already on
    a device keeps the name it has, in everything the server tells the
    device: the clients match files by path only and can't rename them."""

    LEGACY = "Performer A/Now 42/01 - One.flac"
    NEW = "Various Artists/Now 42/01 - One.flac"

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.track = _make_track(self.conn, "Performer A", "Now 42", "One", "now/01.flac", track_no=1)
        self.conn.execute("UPDATE tracks SET album_artist = 'Various Artists'")
        self.conn.commit()

    def _state(self, status, delivered_path=None):
        self.conn.execute(
            "INSERT INTO device_track_state (device_id, track_id, status, delivered_path) VALUES (?, ?, ?, ?)",
            (self.device, self.track, status, delivered_path))
        self.conn.commit()

    def _changes(self, key):
        return [t["relative_path"] for t in sync_state.get_changes(self.conn, self.device)[key]]

    def test_a_new_delivery_goes_under_the_album_artist(self):
        self._state("pending")
        self.assertEqual(self._changes("to_download"), [self.NEW])

    def test_a_delivered_track_keeps_its_name_in_the_downloaded_list(self):
        self._state("downloaded", self.LEGACY)
        self.assertEqual(self._changes("downloaded"), [self.LEGACY])

    def test_the_downloaded_list_names_the_album_as_the_library_does(self):
        # The device's folder says "Now 42 - Live" where the title has a colon.
        self.conn.execute("UPDATE tracks SET album = 'Now 42: Live'")
        self.conn.commit()
        self._state("downloaded", "Various Artists/Now 42 - Live/01 - One.flac")
        [entry] = sync_state.get_changes(self.conn, self.device)["downloaded"]
        self.assertEqual((entry["album"], entry["album_artist"]), ("Now 42: Live", "Various Artists"))

    def test_without_an_album_artist_the_downloaded_list_names_the_tracks_artist(self):
        self.conn.execute("UPDATE tracks SET album_artist = NULL")
        self.conn.commit()
        self._state("downloaded", self.LEGACY)
        [entry] = sync_state.get_changes(self.conn, self.device)["downloaded"]
        self.assertEqual((entry["album"], entry["album_artist"]), ("Now 42", "Performer A"))

    def test_a_removed_track_without_a_recorded_name_is_deleted_by_its_legacy_name(self):
        self._state("removed")
        self.assertEqual(self._changes("to_delete"), [self.LEGACY])

    def test_a_playlist_names_a_delivered_track_as_it_is_on_the_device(self):
        self._state("downloaded", self.LEGACY)
        playlist = sync_state._new_id(self.conn.execute(
            "INSERT INTO playlists (title, source_provider, last_synced_at) VALUES ('Mix', 'roon', datetime('now'))"))
        self.conn.execute("INSERT INTO playlist_tracks (playlist_id, position, matched_track_id) VALUES (?, 0, ?)",
                          (playlist, self.track))
        sync_state.create_selection(self.conn, "playlist", str(playlist), self.user, [self.device])
        self.conn.execute("UPDATE device_track_state SET status = 'downloaded', delivered_path = ?", (self.LEGACY,))
        self.conn.commit()
        [pl] = sync_state.get_changes(self.conn, self.device)["playlists"]
        self.assertIn(self.LEGACY, pl["content"].splitlines())
        self.assertNotIn(self.NEW, pl["content"].splitlines())

    def test_a_track_queued_again_is_named_by_its_new_delivery(self):
        # A format change or a re-download sets a delivered row back to
        # pending and keeps its old delivered_path: the playlist must name the
        # file the device is about to get, not the one it had.
        playlist = sync_state._new_id(self.conn.execute(
            "INSERT INTO playlists (title, source_provider, last_synced_at) VALUES ('Mix', 'roon', datetime('now'))"))
        self.conn.execute("INSERT INTO playlist_tracks (playlist_id, position, matched_track_id) VALUES (?, 0, ?)",
                          (playlist, self.track))
        sync_state.create_selection(self.conn, "playlist", str(playlist), self.user, [self.device])
        self.conn.execute("UPDATE device_track_state SET status = 'pending', delivered_path = ?", (self.LEGACY,))
        self.conn.commit()
        [pl] = sync_state.get_changes(self.conn, self.device)["playlists"]
        self.assertIn(self.NEW, pl["content"].splitlines())
        self.assertEqual(self._changes("to_download"), [self.NEW])

    def test_an_ack_records_the_new_name_and_a_repeat_keeps_the_old_one(self):
        self._state("pending")
        sync_state.ack(self.conn, self.device, self.track, "downloaded")
        self.assertEqual(self._changes("downloaded"), [self.NEW])
        self.conn.execute("UPDATE device_track_state SET delivered_path = ?", (self.LEGACY,))
        self.conn.commit()
        sync_state.ack(self.conn, self.device, self.track, "downloaded")
        self.assertEqual(self._changes("downloaded"), [self.LEGACY], "already on the device: kept")

    def test_a_manifest_matches_either_layout(self):
        for path in (self.LEGACY, self.NEW):
            with self.subTest(path=path):
                self.conn.execute("DELETE FROM device_track_state")
                result = sync_state.record_device_manifest(self.conn, self.device, [path])
                self.assertEqual(result, {"matched": 1, "unmatched": 0})
                self.assertEqual(self._changes("downloaded"), [path], "recorded as the name it has")

    def test_a_current_name_wins_over_another_tracks_legacy_name(self):
        # Another track whose current name is this track's legacy one, listed
        # first, so a later legacy entry would overwrite it.
        other = sync_state._new_id(self.conn.execute(
            "INSERT INTO tracks (id, relative_path, artist, album_artist, album, title, track_no, size, mtime) "
            "VALUES (0, 'elsewhere/01.flac', 'Performer A', 'Performer A', 'Now 42', 'One', 1, 1, 0)"))
        index = sync_state.device_path_index(self.conn, self.device)
        self.assertEqual(index[self.LEGACY]["id"], other)
        self.assertEqual(index[self.NEW]["id"], self.track)

    def test_the_backfill_records_the_legacy_name(self):
        self._state("downloaded")
        sync_state.backfill_delivered_paths(self.conn)
        self.assertEqual(self._changes("downloaded"), [self.LEGACY])

class DeleteSelectionTests(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.t1 = _make_track(self.conn, "Aphelion", "Event Horizon", "A", "a/1.flac")

    def test_delete_selection_flips_its_tracks_to_removed(self):
        sel = sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded' WHERE device_id=?", (self.device,))
        self.conn.commit()
        sync_state.delete_selection(self.conn, sel)
        # Selection gone, and the device is told to remove the file.
        self.assertIsNone(
            self.conn.execute("SELECT 1 FROM selections WHERE id=?", (sel,)).fetchone())
        self.assertEqual(_status(self.conn, self.device, self.t1), "removed")

    def test_track_still_required_by_another_selection_survives(self):
        # #74's revocation (and the recompute model generally) must not
        # yank a track off a device just because ONE selection referencing
        # it was deleted — another still-assigned selection keeps it.
        sel_artist = sync_state.create_selection(
            self.conn, "artist", "Aphelion", self.user, [self.device])
        cur = self.conn.execute("INSERT INTO playlists (title, source_provider) VALUES ('Mix', 'roon')")
        pl_id = sync_state._new_id(cur)
        self.conn.execute(
            "INSERT INTO playlist_tracks (playlist_id, position, artist, title, matched_track_id) "
            "VALUES (?, 0, 'Aphelion', 'A', ?)", (pl_id, self.t1))
        self.conn.commit()
        sync_state.create_selection(self.conn, "playlist", str(pl_id), self.user, [self.device])
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded' WHERE device_id=?", (self.device,))
        self.conn.commit()

        sync_state.delete_selection(self.conn, sel_artist)
        # The playlist selection still requires t1, so it stays downloaded.
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")


class DeviceManifestTests(unittest.TestCase):
    """#63 recovery: uploading a device manifest marks matched tracks
    'downloaded' (no re-download) and counts unmatched paths. The device
    uploads the device_path() form it downloaded (get_changes' wire path) — what
    it can recover by walking its own folder — NOT the catalog's
    tracks.relative_path (the source layout, which the device never sees)."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")
        # Catalog paths deliberately unlike the device path (a "(year)" album
        # folder, lowercased, no NN- prefix) — the device instead holds the
        # normalized Artiste/Album/NN - Titre.ext form get_changes emits.
        self.t1 = _make_track(self.conn, "Aphelion", "Event Horizon", "Ascent",
                              "Aphelion/Event Horizon (2021)/1 - ascent.flac", track_no=1)
        self.t2 = _make_track(self.conn, "Aphelion", "Event Horizon", "Bloom",
                              "Aphelion/Event Horizon (2021)/2 - bloom.flac", track_no=2)
        self.dp1 = "Aphelion/Event Horizon/01 - Ascent.flac"
        self.dp2 = "Aphelion/Event Horizon/02 - Bloom.flac"

    def test_matched_become_downloaded_unmatched_counted(self):
        result = sync_state.record_device_manifest(
            self.conn, self.device, [self.dp1, self.dp2, "Ghost/x.flac"])
        self.assertEqual(result, {"matched": 2, "unmatched": 1})
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")
        self.assertEqual(_status(self.conn, self.device, self.t2), "downloaded")
        cnt = self.conn.execute(
            "SELECT unknown_track_count FROM devices WHERE id=?", (self.device,)).fetchone()[0]
        self.assertEqual(cnt, 1)

    def test_catalog_relative_path_does_not_match(self):
        # The bug this guards against: the SERVER-side catalog path (which the
        # device never has) must NOT match — only the device path does.
        result = sync_state.record_device_manifest(
            self.conn, self.device, ["Aphelion/Event Horizon (2021)/1 - ascent.flac"])
        self.assertEqual(result, {"matched": 0, "unmatched": 1})

    def test_transcoding_device_matches_the_mp3_path(self):
        # A transcoding device holds .mp3 files for lossless sources; matching
        # must use that extension, not the .flac catalog source.
        dev, _ = sync_state.create_device(self.conn, self.user, "phone-mp3",
                                          transcode_format="mp3_320")
        result = sync_state.record_device_manifest(
            self.conn, dev, ["Aphelion/Event Horizon/01 - Ascent.mp3"])
        self.assertEqual(result, {"matched": 1, "unmatched": 0})
        self.assertEqual(_status(self.conn, dev, self.t1), "downloaded")

    def test_a_transcoding_device_matches_an_opus_file_it_was_sent_and_the_mp3_it_gets_now(self):
        # Sent as .opus before Opus was transcoded: those files still match,
        # as does the .mp3 a new delivery is named, and nothing is fetched
        # again for a track already held.
        opus = _make_track(self.conn, "Aphelion", "Event Horizon", "Drift",
                           "Aphelion/Event Horizon (2021)/3 - drift.opus", track_no=3)
        # Its album artist differs, so its legacy and current names do too.
        self.conn.execute("UPDATE tracks SET album_artist = 'Various' WHERE id = ?", (opus,))
        self.conn.commit()
        flac_dev, _ = sync_state.create_device(self.conn, self.user, "phone-flac")
        dev, _ = sync_state.create_device(self.conn, self.user, "phone-mp3", transcode_format="mp3_320")
        for path in ("Aphelion/Event Horizon/03 - Drift.opus", "Various/Event Horizon/03 - Drift.opus",
                     "Various/Event Horizon/03 - Drift.mp3"):
            with self.subTest(path=path):
                self.conn.execute("DELETE FROM device_track_state")
                result = sync_state.record_device_manifest(self.conn, dev, [path])
                self.assertEqual(result, {"matched": 1, "unmatched": 0})
                changes = sync_state.get_changes(self.conn, dev)
                self.assertEqual((changes["to_download"], changes["to_delete"]), ([], []))
                self.assertEqual(self.conn.execute(
                    "SELECT delivered_path FROM device_track_state WHERE device_id = ? AND track_id = ?",
                    (dev, opus)).fetchone()[0], path)
        # A device that doesn't transcode only ever had the .opus name.
        index = sync_state.device_path_index(self.conn, flac_dev)
        self.assertEqual(index["Various/Event Horizon/03 - Drift.opus"]["id"], opus)
        self.assertNotIn("Various/Event Horizon/03 - Drift.mp3", index)
        # A FLAC track is not given its .flac name on a transcoding device.
        self.assertNotIn(self.dp1, sync_state.device_path_index(self.conn, dev))

    def _tag_track(self, track_id, duration, album_artist=None):
        self.conn.execute("UPDATE tracks SET duration = ?, album_artist = ? WHERE id = ?",
                          (duration, album_artist, track_id))
        self.conn.commit()

    def test_a_file_under_its_own_layout_matches_by_tags_at_its_own_path(self):
        self._tag_track(self.t1, 241.0)
        own = "Music/aphelion - event horizon/ascent.flac"
        result = sync_state.record_device_manifest(
            self.conn, self.device, [own, "Ghost/x.flac"],
            [{"path": own, "artist": "APHELION", "album": "Event  Horizon", "title": "ascent", "duration": 240.2},
             {"path": "Ghost/x.flac", "artist": "Nobody", "album": "None", "title": "Nil", "duration": 10}])
        self.assertEqual(result, {"matched": 1, "unmatched": 1, "by_tags": 1})
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")
        row = self.conn.execute("SELECT delivered_path FROM device_track_state WHERE device_id=? AND track_id=?",
                                (self.device, self.t1)).fetchone()
        self.assertEqual(row[0], own)
        self.assertEqual(self.conn.execute(
            "SELECT unknown_track_count FROM devices WHERE id=?", (self.device,)).fetchone()[0], 1)

    def test_the_album_artist_matches_too(self):
        self._tag_track(self.t1, 241.0, album_artist="Various Artists")
        own = "VA/ascent.flac"
        result = sync_state.record_device_manifest(self.conn, self.device, [own], [
            {"path": own, "artist": "Various Artists", "album": "Event Horizon", "title": "Ascent", "duration": 241}])
        self.assertEqual(result["by_tags"], 1)

    def test_no_tag_match_when_the_duration_is_off_or_missing(self):
        self._tag_track(self.t1, 241.0)
        far, none = "a/ascent.flac", "b/ascent.flac"
        result = sync_state.record_device_manifest(self.conn, self.device, [far, none], [
            {"path": far, "artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 243.5},
            {"path": none, "artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": None}])
        self.assertEqual(result, {"matched": 0, "unmatched": 2, "by_tags": 0})
        self.assertIsNone(_status(self.conn, self.device, self.t1))

    def test_no_tag_match_when_the_library_track_has_no_duration(self):
        own = "a/ascent.flac"
        result = sync_state.record_device_manifest(self.conn, self.device, [own], [
            {"path": own, "artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 241}])
        self.assertEqual(result["by_tags"], 0)

    def test_tags_that_fit_two_tracks_match_neither(self):
        self._tag_track(self.t1, 241.0)
        twin = _make_track(self.conn, "Aphelion", "Event Horizon", "Ascent", "Aphelion/EH deluxe/1.flac")
        self._tag_track(twin, 240.5)
        own = "a/ascent.flac"
        result = sync_state.record_device_manifest(self.conn, self.device, [own], [
            {"path": own, "artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 241}])
        self.assertEqual(result["by_tags"], 0)

    def test_a_track_is_matched_once_and_never_moved_off_its_own_file(self):
        self._tag_track(self.t1, 241.0)
        copy_a, copy_b = "a/ascent.flac", "b/ascent.flac"
        tags = {"artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 241}
        # Its own path and a second copy: the path wins, the copy stays unknown.
        result = sync_state.record_device_manifest(self.conn, self.device, [self.dp1, copy_a],
                                                   [{"path": copy_a, **tags}])
        self.assertEqual(result, {"matched": 1, "unmatched": 1, "by_tags": 0})
        # Two copies by tags: one is matched, not both.
        dev, _ = sync_state.create_device(self.conn, self.user, "second")
        result = sync_state.record_device_manifest(self.conn, dev, [copy_a, copy_b],
                                                   [{"path": copy_a, **tags}, {"path": copy_b, **tags}])
        self.assertEqual(result, {"matched": 1, "unmatched": 1, "by_tags": 1})
        # Held already at its delivered path, a later manifest's copy doesn't take it over.
        result = sync_state.record_device_manifest(self.conn, dev, [copy_b], [{"path": copy_b, **tags}])
        self.assertEqual(result["by_tags"], 0)
        self.assertEqual(self.conn.execute(
            "SELECT delivered_path FROM device_track_state WHERE device_id=? AND track_id=?",
            (dev, self.t1)).fetchone()[0], copy_a)

    def _keep_device_content(self, on):
        self.conn.execute("UPDATE devices SET source_of_truth = ? WHERE id = ?",
                          ("device" if on else "server", self.device))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)

    def test_a_file_matched_by_tags_is_never_deleted_when_keep_device_content_goes_off(self):
        # The review's sequence: Keep device content on, a manifest naming the
        # person's own file with matching tags, then Keep device content off.
        self._tag_track(self.t1, 241.0)
        own = "Music/aphelion - event horizon/ascent.flac"
        self._keep_device_content(True)
        result = sync_state.record_device_manifest(self.conn, self.device, [own, self.dp2], [
            {"path": own, "artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 241}])
        self.assertEqual(result["by_tags"], 1)
        self.assertEqual(selection_store.prune_preview_count(self.conn, self.device), 0)
        self._keep_device_content(False)
        changes = sync_state.get_changes(self.conn, self.device)
        # Both were on the card at pairing: forgotten, not removed.
        self.assertEqual(changes["to_delete"], [])
        self.assertIsNone(_status(self.conn, self.device, self.t1))
        self.assertIsNone(_status(self.conn, self.device, self.t2))
        self.assertNotIn(own, [d["relative_path"] for d in changes["downloaded"]])

    def test_a_file_matched_by_its_path_at_pairing_is_never_deleted(self):
        # The issue's sequence: Keep device content on, a manifest naming a
        # file at Trobar's own layout, Keep device content off.
        self._keep_device_content(True)
        result = sync_state.record_device_manifest(self.conn, self.device, [self.dp2])
        self.assertEqual(result["matched"], 1)
        self.assertEqual(selection_store.prune_preview_count(self.conn, self.device), 0)
        self._keep_device_content(False)
        changes = sync_state.get_changes(self.conn, self.device)
        self.assertEqual(changes["to_delete"], [])
        self.assertIsNone(_status(self.conn, self.device, self.t2))

    def test_a_track_trobar_delivered_stays_trobars_when_the_manifest_comes_again(self):
        # Trobar downloaded it; a manifest sent again names it at its path.
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertTrue(sync_state.ack(self.conn, self.device, self.t2, "downloaded"))
        sync_state.record_device_manifest(self.conn, self.device, [self.dp2])
        self.assertEqual(self.conn.execute("SELECT own_file FROM device_track_state WHERE track_id = ?",
                                           (self.t2,)).fetchone()[0], 0)
        # So does one delivered before deliveries recorded a name.
        self.conn.execute("UPDATE device_track_state SET delivered_path = NULL WHERE track_id = ?", (self.t2,))
        self.conn.commit()
        sync_state.record_device_manifest(self.conn, self.device, [self.dp2])
        self.assertEqual(self.conn.execute("SELECT own_file FROM device_track_state WHERE track_id = ?",
                                           (self.t2,)).fetchone()[0], 0)
        # And a manifest sent twice keeps the person's file theirs.
        self.conn.execute("DELETE FROM device_track_state WHERE track_id = ?", (self.t1,))
        self.conn.commit()
        for _ in range(2):
            sync_state.record_device_manifest(self.conn, self.device, [self.dp1])
            self.assertEqual(self.conn.execute("SELECT own_file FROM device_track_state WHERE track_id = ?",
                                               (self.t1,)).fetchone()[0], 1)

    def test_a_file_matched_by_tags_is_never_listed_gone(self):
        # The review's second sequence: selected, matched by tags, then the
        # library track leaves.
        self._tag_track(self.t1, 241.0)
        self._tag_track(self.t2, 200.0)
        sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        own = "Music/aphelion - event horizon/ascent.flac"
        sync_state.record_device_manifest(self.conn, self.device, [own, self.dp2], [
            {"path": own, "artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 241}])
        self.conn.execute("UPDATE tracks SET deleted_at = '2026-12-03' WHERE id IN (?, ?)", (self.t1, self.t2))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        changes = sync_state.get_changes(self.conn, self.device)
        # Both were on the card at pairing: forgotten, never listed gone.
        self.assertEqual(changes["gone"], [])
        self.assertIsNone(_status(self.conn, self.device, self.t1))
        self.assertIsNone(_status(self.conn, self.device, self.t2))
        self.assertEqual(changes["to_delete"], [])

    def test_a_track_trobar_downloads_again_is_trobars_file(self):
        # After a format change the track is downloaded again: that file is
        # Trobar's, and is removed like any other.
        self._tag_track(self.t1, 241.0)
        own = "Music/ascent.flac"
        sync_state.record_device_manifest(self.conn, self.device, [own], [
            {"path": own, "artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 241}])
        self.conn.execute("UPDATE device_track_state SET status = 'pending' WHERE track_id = ?", (self.t1,))
        self.assertTrue(sync_state.ack(self.conn, self.device, self.t1, "downloaded"))
        self.assertEqual(self.conn.execute("SELECT own_file FROM device_track_state WHERE track_id = ?",
                                           (self.t1,)).fetchone()[0], 0)
        # An ack repeated for the person's file doesn't make it Trobar's.
        sync_state.record_device_manifest(self.conn, self.device, ["Music/again.flac"], [
            {"path": "Music/again.flac", "artist": "Aphelion", "album": "Event Horizon", "title": "Bloom",
             "duration": 200}])
        self.conn.execute("UPDATE tracks SET duration = 200 WHERE id = ?", (self.t2,))
        sync_state.record_device_manifest(self.conn, self.device, ["Music/again.flac"], [
            {"path": "Music/again.flac", "artist": "Aphelion", "album": "Event Horizon", "title": "Bloom",
             "duration": 200}])
        sync_state.ack(self.conn, self.device, self.t2, "downloaded")
        self.assertEqual(self.conn.execute("SELECT own_file FROM device_track_state WHERE track_id = ?",
                                           (self.t2,)).fetchone()[0], 1)

    def test_a_transfer_carries_the_own_file_mark(self):
        self._tag_track(self.t1, 241.0)
        self._keep_device_content(True)  # nothing is selected: only this keeps the track
        sync_state.record_device_manifest(self.conn, self.device, ["Music/ascent.flac"], [
            {"path": "Music/ascent.flac", "artist": "Aphelion", "album": "Event Horizon", "title": "Ascent",
             "duration": 241}])
        new, _ = sync_state.create_device(self.conn, self.user, "new card")
        sync_state.transfer_device(self.conn, self.device, new, assume_present=True)
        self.assertEqual(self.conn.execute("SELECT own_file FROM device_track_state WHERE device_id = ?",
                                           (new,)).fetchone()[0], 1)

    def test_a_held_track_stays_put_when_other_files_match_by_path(self):
        self._tag_track(self.t1, 241.0)
        tags = {"artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 241}
        sync_state.record_device_manifest(self.conn, self.device, ["a/ascent.flac"],
                                          [{"path": "a/ascent.flac", **tags}])
        result = sync_state.record_device_manifest(self.conn, self.device, [self.dp2, "b/ascent.flac"],
                                                   [{"path": "b/ascent.flac", **tags}])
        self.assertEqual(result, {"matched": 1, "unmatched": 1, "by_tags": 0})
        self.assertEqual(self.conn.execute(
            "SELECT delivered_path FROM device_track_state WHERE device_id=? AND track_id=?",
            (self.device, self.t1)).fetchone()[0], "a/ascent.flac")

    def test_tags_count_only_for_listed_files_their_path_did_not_match(self):
        self._tag_track(self.t2, 200.0)
        bloom = {"artist": "Aphelion", "album": "Event Horizon", "title": "Bloom", "duration": 200}
        # dp1 matched t1 by its path: tags claiming it is Bloom don't count,
        # nor do tags for a file the manifest doesn't list.
        result = sync_state.record_device_manifest(self.conn, self.device, [self.dp1], [
            {"path": self.dp1, **bloom}, {"path": "not/listed.flac", **bloom}])
        self.assertEqual(result, {"matched": 1, "unmatched": 0, "by_tags": 0})
        self.assertIsNone(_status(self.conn, self.device, self.t2))

    def test_empty_tags_match_nothing(self):
        blank = _make_track(self.conn, "", "", "", "loose/track01.flac")
        self._tag_track(blank, 60.0)
        result = sync_state.record_device_manifest(self.conn, self.device, ["x/track01.flac"], [
            {"path": "x/track01.flac", "artist": "", "album": " ", "title": "", "duration": 60}])
        self.assertEqual(result["by_tags"], 0)

    def test_a_deleted_track_is_not_matched_by_tags(self):
        gone = _make_track(self.conn, "Aphelion", "Event Horizon", "Coda", "Aphelion/EH/9.flac", deleted=True)
        self._tag_track(gone, 100.0)
        result = sync_state.record_device_manifest(self.conn, self.device, ["x/coda.flac"], [
            {"path": "x/coda.flac", "artist": "Aphelion", "album": "Event Horizon", "title": "Coda", "duration": 100}])
        self.assertEqual(result["by_tags"], 0)

    def test_is_idempotent(self):
        sync_state.record_device_manifest(self.conn, self.device, [self.dp1])
        result = sync_state.record_device_manifest(self.conn, self.device, [self.dp1])
        self.assertEqual(result["matched"], 1)
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")

    def test_a_soft_deleted_track_path_does_not_match(self):
        _make_track(self.conn, "X", "Y", "Zed", "gone/1.flac", deleted=True, track_no=1)
        result = sync_state.record_device_manifest(self.conn, self.device, ["X/Y/01 - Zed.flac"])
        self.assertEqual(result, {"matched": 0, "unmatched": 1})

    def test_duplicate_paths_are_counted_once(self):
        # #160 review: dedup so the counts reflect distinct paths, not the raw
        # list length.
        result = sync_state.record_device_manifest(
            self.conn, self.device, [self.dp1, self.dp1, "ghost.flac", "ghost.flac"])
        self.assertEqual(result, {"matched": 1, "unmatched": 1})



class UnselectedOwnFilesTests(unittest.TestCase):
    """A file the person copied themselves, which a selection covered: once
    none does, the device asks whether to keep it. Never for a file no
    selection covered, nor on a device that keeps its content."""

    TAGS = {"artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 241}
    MINE = "Mine/ascent.flac"

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "player")
        self.t1 = _make_track(self.conn, "Aphelion", "Event Horizon", "Ascent", "Aphelion/EH/1.flac", track_no=1)
        self.conn.execute("UPDATE tracks SET duration = 241 WHERE id = ?", (self.t1,))
        self.conn.commit()

    def select(self):
        return sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])

    def held(self):
        return device_store.record_held_wanted(self.conn, self.device, [self.MINE], [{"path": self.MINE, **self.TAGS}])

    def asked(self, device=None):
        """The files the device asks about; none is ever in to_delete."""
        changes = sync_state.get_changes(self.conn, device or self.device)
        self.assertEqual(changes["to_delete"], [])
        names = [t["relative_path"] for t in changes["unselected"]]
        self.assertLessEqual(set(names), {t["relative_path"] for t in changes["downloaded"]})
        return names

    def unselected(self):
        """The file matched, its selection made and dropped."""
        sel = self.select()
        self.assertEqual(self.held()["matched"], 1)
        self.assertEqual(self.asked(), [])
        sync_state.delete_selection(self.conn, sel)
        self.assertEqual(self.asked(), [self.MINE])

    def keep_content(self, on):
        self.conn.execute("UPDATE devices SET source_of_truth = ? WHERE id = ?",
                          ("device" if on else "server", self.device))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)

    def test_selected_again_the_question_goes_and_comes_back_when_dropped_again(self):
        self.unselected()
        sel = self.select()
        self.assertEqual(self.asked(), [])
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")
        sync_state.delete_selection(self.conn, sel)
        self.assertEqual(self.asked(), [self.MINE])

    def test_it_is_asked_until_answered(self):
        self.unselected()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(self.asked(), [self.MINE])

    def test_a_file_no_selection_covered_is_never_asked_about(self):
        self.keep_content(True)
        sync_state.record_device_manifest(self.conn, self.device, [self.MINE], [{"path": self.MINE, **self.TAGS}])
        self.keep_content(False)
        self.assertEqual(self.asked(), [])
        self.assertIsNone(_status(self.conn, self.device, self.t1))

    def test_a_queued_track_the_pairing_matches_counts_as_covered(self):
        sel = self.select()
        sync_state.record_device_manifest(self.conn, self.device, [self.MINE], [{"path": self.MINE, **self.TAGS}])
        sync_state.delete_selection(self.conn, sel)
        self.assertEqual(self.asked(), [self.MINE])

    def test_a_device_that_keeps_its_content_asks_nothing_until_it_stops(self):
        self.unselected()
        self.keep_content(True)
        self.assertEqual(self.asked(), [])
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")
        self.keep_content(False)
        self.assertEqual(self.asked(), [self.MINE])

    def test_keep_forgets_it_and_a_track_selected_again_meanwhile_is_left_alone(self):
        self.unselected()
        sel = self.select()
        self.assertEqual(device_store.keep_unselected_tracks(self.conn, self.device, [self.t1]), 0)
        self.assertEqual(_status(self.conn, self.device, self.t1), "downloaded")
        sync_state.delete_selection(self.conn, sel)
        self.assertEqual(device_store.keep_unselected_tracks(self.conn, self.device, [self.t1]), 1)
        self.assertIsNone(_status(self.conn, self.device, self.t1))
        self.assertEqual(device_store.keep_unselected_tracks(self.conn, self.device, []), 0)

    def test_the_devices_delete_applies_only_while_it_is_asked(self):
        self.unselected()
        sel = self.select()
        self.assertFalse(sync_state.ack(self.conn, self.device, self.t1, "removed"))
        sync_state.delete_selection(self.conn, sel)
        self.assertTrue(sync_state.ack(self.conn, self.device, self.t1, "removed"))
        self.assertIsNone(_status(self.conn, self.device, self.t1))

    def test_when_the_library_loses_the_track_too_it_is_forgotten(self):
        self.unselected()
        self.conn.execute("UPDATE tracks SET deleted_at = '2026-12-03' WHERE id = ?", (self.t1,))
        self.conn.commit()
        sync_state.recompute_device_state(self.conn, self.device)
        self.assertEqual(self.asked(), [])
        self.assertIsNone(_status(self.conn, self.device, self.t1))

    def test_dropped_while_its_converted_copy_is_queued_it_is_asked_about_not_fetched(self):
        sel = self.select()
        self.held()
        self.conn.execute("UPDATE devices SET transcode_format = 'mp3_320' WHERE id = ?", (self.device,))
        self.conn.execute("UPDATE device_track_state SET status = 'pending'")
        self.conn.commit()
        sync_state.delete_selection(self.conn, sel)
        self.assertEqual(self.asked(), [self.MINE])
        self.assertEqual(sync_state.get_changes(self.conn, self.device)["to_download"], [])

    def test_left_deleted_on_the_device_it_is_forgotten_when_dropped(self):
        sel = self.select()
        self.held()
        sync_state.resolve_missing_tracks(self.conn, self.device, [], [self.t1])
        sync_state.delete_selection(self.conn, sel)
        self.assertEqual(self.asked(), [])
        self.assertIsNone(_status(self.conn, self.device, self.t1))

    def test_missing_from_the_device_it_is_forgotten_never_fetched(self):
        both: tuple[tuple[list[int], list[int]], ...] = (([self.t1], []), ([], [self.t1]))
        for lists in both:
            with self.subTest(lists=lists):
                self.unselected()
                sync_state.resolve_missing_tracks(self.conn, self.device, *lists)
                self.assertIsNone(_status(self.conn, self.device, self.t1))

    def test_a_replacement_device_is_not_told_a_file_it_may_not_have_is_replaced(self):
        for present in (True, False):
            with self.subTest(present=present):
                self.select()
                self.held()
                self.conn.execute("UPDATE devices SET transcode_format = 'mp3_320' WHERE id = ?", (self.device,))
                device_store.requeue_downloaded(self.conn, self.device)
                new, _ = sync_state.create_device(self.conn, self.user, "new card")
                sync_state.transfer_device(self.conn, self.device, new, assume_present=present)
                [item] = sync_state.get_changes(self.conn, new)["to_download"]
                self.assertEqual(item.get("replaces"), self.MINE if present else None)
                self.device, _ = sync_state.create_device(self.conn, self.user, "player")

    def test_a_replacement_device_asks_only_when_it_holds_the_files(self):
        for present in (True, False):
            with self.subTest(present=present):
                self.unselected()
                new, _ = sync_state.create_device(self.conn, self.user, "new card")
                sync_state.transfer_device(self.conn, self.device, new, assume_present=present)
                self.assertEqual(self.asked(new), [self.MINE] if present else [])
                self.device = new
                self.conn.execute("DELETE FROM device_track_state")

    def test_on_a_replacement_device_a_file_still_selected_is_matched_again(self):
        self.select()
        self.held()
        new, _ = sync_state.create_device(self.conn, self.user, "new card")
        sync_state.transfer_device(self.conn, self.device, new)
        self.device = new
        [item] = sync_state.get_changes(self.conn, new)["to_download"]
        self.assertNotIn("replaces", item)  # not known to be on the new card
        self.assertEqual(self.held()["matched"], 1)

    def test_unticking_doesnt_count_it_as_deleted(self):
        self.select()
        self.held()
        self.assertEqual(sync_state.removal_count(self.conn, self.user, "artist", "Aphelion", self.device), 0)
        self.conn.execute("UPDATE device_track_state SET own_file = 0")
        self.assertEqual(sync_state.removal_count(self.conn, self.user, "artist", "Aphelion", self.device), 1)


class HeldWantedTests(unittest.TestCase):
    """Files a device holds that Trobar didn't put there, reported before it
    downloads: only a track it is about to download is matched."""

    TAGS = {"artist": "Aphelion", "album": "Event Horizon", "title": "Ascent", "duration": 241}

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "player")
        self.t1 = _make_track(self.conn, "Aphelion", "Event Horizon", "Ascent", "Aphelion/EH/1.flac", track_no=1)
        self.t2 = _make_track(self.conn, "Aphelion", "Event Horizon", "Bloom", "Aphelion/EH/2.flac", track_no=2)
        self.conn.execute("UPDATE tracks SET duration = 241 WHERE id = ?", (self.t1,))
        self.conn.execute("UPDATE tracks SET duration = 200 WHERE id = ?", (self.t2,))
        self.conn.execute("INSERT INTO device_track_state (device_id, track_id, status) VALUES (?, ?, 'pending')",
                          (self.device, self.t1))
        self.conn.commit()

    def held(self, paths, tagged=()):
        return device_store.record_held_wanted(self.conn, self.device, paths, list(tagged))

    def delivered(self, track_id):
        row = self.conn.execute("SELECT status, delivered_path FROM device_track_state "
                                "WHERE device_id = ? AND track_id = ?", (self.device, track_id)).fetchone()
        return tuple(row) if row else None

    def test_a_wanted_track_matched_by_tags_is_downloaded_at_the_files_path(self):
        result = self.held(["Mine/ascent.flac", "Mine/other.flac"], [{"path": "Mine/ascent.flac", **self.TAGS}])
        self.assertEqual(result, {"matched": 1, "paths": ["Mine/ascent.flac"]})
        self.assertEqual(self.delivered(self.t1), ("downloaded", "Mine/ascent.flac"))

    def test_a_matched_file_is_the_persons_own_and_never_named_in_a_deletion(self):
        sel = sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        self.held(["Mine/ascent.flac"], [{"path": "Mine/ascent.flac", **self.TAGS}])
        self.assertEqual(self.delivered(self.t1), ("downloaded", "Mine/ascent.flac"))
        selection_store.delete_selection(self.conn, sel)
        sync_state.recompute_device_state(self.conn, self.device)
        changes = sync_state.get_changes(self.conn, self.device)
        self.assertNotIn("Mine/ascent.flac", [d["relative_path"] for d in changes["to_delete"]])
        self.assertNotIn(self.t1, [d["track_id"] for d in changes["to_delete"]])
        # The device asks about it instead.
        self.assertEqual(changes["unselected"], [{"track_id": self.t1, "relative_path": "Mine/ascent.flac"}])

    def _switched_to_mp3(self):
        """t1 was delivered as FLAC, then the device switched to MP3: pending
        again under its .mp3 name, its old file still its delivered_path, as
        the PATCH leaves it."""
        old = "Aphelion/Event Horizon/01 - Ascent.flac"
        self.conn.execute("UPDATE device_track_state SET status = 'pending', delivered_path = ? "
                          "WHERE device_id = ? AND track_id = ?", (old, self.device, self.t1))
        self.conn.execute("UPDATE devices SET transcode_format = 'mp3_320' WHERE id = ?", (self.device,))
        self.conn.commit()
        return old

    def test_after_a_format_switch_trobars_old_file_is_not_taken_for_the_track(self):
        old = self._switched_to_mp3()
        for tagged in ([], [{"path": old, **self.TAGS}]):  # by its path, and by its tags
            with self.subTest(tagged=bool(tagged)):
                self.assertEqual(self.held([old], tagged), {"matched": 0, "paths": []})
                self.assertEqual(self.delivered(self.t1), ("pending", old))
        changes = sync_state.get_changes(self.conn, self.device)
        self.assertEqual([t["relative_path"] for t in changes["to_download"]],
                         ["Aphelion/Event Horizon/01 - Ascent.mp3"])

    def test_after_a_format_switch_the_new_file_names_the_one_it_replaces(self):
        old = self._switched_to_mp3()
        [item] = sync_state.get_changes(self.conn, self.device)["to_download"]
        self.assertEqual((item["relative_path"], item["replaces"]),
                         ("Aphelion/Event Horizon/01 - Ascent.mp3", old))
        # Once the MP3 is acked, its name is the delivered one: nothing left to replace.
        device_store.ack(self.conn, self.device, self.t1, "downloaded", 1000)
        self.assertEqual(self.delivered(self.t1), ("downloaded", "Aphelion/Event Horizon/01 - Ascent.mp3"))
        self.assertEqual(sync_state.get_changes(self.conn, self.device)["to_download"], [])

    def test_a_track_never_delivered_replaces_nothing(self):
        self.conn.execute("UPDATE device_track_state SET status = 'pending', delivered_path = NULL "
                          "WHERE device_id = ? AND track_id = ?", (self.device, self.t1))
        self.conn.commit()
        [item] = sync_state.get_changes(self.conn, self.device)["to_download"]
        self.assertNotIn("replaces", item)

    def test_a_pending_track_under_its_own_name_replaces_nothing(self):
        # Sent again under the same name (a missing file queued again): the
        # client overwrites it, there is no other file to offer.
        name = sync_state.get_changes(self.conn, self.device)["to_download"][0]["relative_path"]
        self.conn.execute("UPDATE device_track_state SET status = 'pending', delivered_path = ? "
                          "WHERE device_id = ? AND track_id = ?", (name, self.device, self.t1))
        self.conn.commit()
        [item] = sync_state.get_changes(self.conn, self.device)["to_download"]
        self.assertNotIn("replaces", item)

    def _delivered_here(self):
        [item] = sync_state.get_changes(self.conn, self.device)["to_download"]
        return item["delivered_here"]

    def test_a_track_says_whether_trobar_put_it_at_that_path_before(self):
        name = sync_state.get_changes(self.conn, self.device)["to_download"][0]["relative_path"]
        self.assertIs(self._delivered_here(), False)  # never delivered
        device_store.ack(self.conn, self.device, self.t1, "downloaded", 1000)
        device_store.resolve_missing_tracks(self.conn, self.device, [self.t1], [])
        self.assertIs(self._delivered_here(), True)
        # A retag that changed only its case: the same file on a card's storage.
        self.conn.execute("UPDATE device_track_state SET delivered_path = ? WHERE track_id = ?",
                          (name.upper(), self.t1))
        self.assertIs(self._delivered_here(), True)

    def test_a_file_of_the_persons_at_that_path_is_not_trobars(self):
        name = sync_state.get_changes(self.conn, self.device)["to_download"][0]["relative_path"]
        self.assertEqual(self.held([name])["matched"], 1)
        device_store.requeue_downloaded(self.conn, self.device)
        self.conn.commit()
        self.assertIs(self._delivered_here(), False)

    def test_trobars_file_under_another_name_is_not_at_that_path(self):
        self._switched_to_mp3()
        self.assertIs(self._delivered_here(), False)

    def test_two_tracks_that_swap_names_go_where_trobar_put_the_other(self):
        # Both delivered, then a retag swaps their titles and numbers, and
        # both are queued again: neither file is the person's.
        self.conn.execute("INSERT INTO device_track_state (device_id, track_id, status) VALUES (?, ?, 'pending')",
                          (self.device, self.t2))
        for track in (self.t1, self.t2):
            device_store.ack(self.conn, self.device, track, "downloaded", 1000)
        self.conn.execute("UPDATE tracks SET title = 'Bloom', track_no = 2 WHERE id = ?", (self.t1,))
        self.conn.execute("UPDATE tracks SET title = 'Ascent', track_no = 1 WHERE id = ?", (self.t2,))
        device_store.requeue_downloaded(self.conn, self.device)
        self.conn.commit()
        items = {i["track_id"]: i for i in sync_state.get_changes(self.conn, self.device)["to_download"]}
        first, second = "Aphelion/Event Horizon/01 - Ascent.flac", "Aphelion/Event Horizon/02 - Bloom.flac"
        self.assertEqual({t: (i["relative_path"], i["replaces"], i["delivered_here"]) for t, i in items.items()},
                         {self.t1: (second, first, True), self.t2: (first, second, True)})

    def test_a_name_that_differs_only_by_case_replaces_nothing(self):
        # Delivered before a retag changed the title's case, then queued
        # again: on case-insensitive storage that is the file being written.
        name = sync_state.get_changes(self.conn, self.device)["to_download"][0]["relative_path"]
        self.conn.execute("UPDATE device_track_state SET status = 'pending', delivered_path = ? "
                          "WHERE device_id = ? AND track_id = ?", (name.lower(), self.device, self.t1))
        self.conn.commit()
        self.assertNotEqual(name.lower(), name)
        [item] = sync_state.get_changes(self.conn, self.device)["to_download"]
        self.assertNotIn("replaces", item)

    def test_after_a_format_switch_the_persons_own_copy_still_counts(self):
        old = self._switched_to_mp3()
        result = self.held([old, "Mine/ascent.mp3"], [{"path": old, **self.TAGS},
                                                      {"path": "Mine/ascent.mp3", **self.TAGS}])
        self.assertEqual(result, {"matched": 1, "paths": ["Mine/ascent.mp3"]})

    def _own_file_then_mp3(self, path):
        """The person's own file, matched, then the switch as the PATCH runs
        it: every downloaded row back to pending."""
        mine = [{"path": path, **self.TAGS}]
        self.assertEqual(self.held([path], mine)["matched"], 1)
        self.conn.execute("UPDATE devices SET transcode_format = 'mp3_320' WHERE id = ?", (self.device,))
        self.conn.execute("UPDATE device_track_state SET status = 'pending', bytes_on_device = NULL "
                          "WHERE device_id = ? AND status = 'downloaded'", (self.device,))
        self.conn.commit()
        return mine

    def test_after_a_format_switch_trobars_version_goes_beside_the_persons_file(self):
        mine = self._own_file_then_mp3("Mine/ascent.flac")
        self.assertEqual(self.held(["Mine/ascent.flac"], mine), {"matched": 0, "paths": []})
        [item] = sync_state.get_changes(self.conn, self.device)["to_download"]
        self.assertEqual((item["relative_path"], item["replaces"]),
                         ("Aphelion/Event Horizon/01 - Ascent.mp3", "Mine/ascent.flac"))
        # The new file is Trobar's, and goes with its selection like any other.
        device_store.ack(self.conn, self.device, self.t1, "downloaded", 1000)
        self.assertEqual(tuple(self.conn.execute(
            "SELECT own_file, own_coverage FROM device_track_state WHERE track_id = ?", (self.t1,)).fetchone()), (0, 0))

    def test_after_a_format_switch_the_persons_file_in_that_format_still_counts(self):
        mine = self._own_file_then_mp3("Mine/ascent.MP3")
        self.assertEqual(self.held(["Mine/ascent.MP3"], mine), {"matched": 1, "paths": ["Mine/ascent.MP3"]})
        self.assertEqual(sync_state.get_changes(self.conn, self.device)["to_download"], [])

    def test_a_wanted_track_matched_by_path(self):
        result = self.held(["Aphelion/Event Horizon/01 - Ascent.flac"])
        self.assertEqual(result["paths"], ["Aphelion/Event Horizon/01 - Ascent.flac"])
        self.assertEqual(self.delivered(self.t1)[0], "downloaded")

    def test_a_track_the_device_doesnt_want_is_never_matched(self):
        bloom = {"artist": "Aphelion", "album": "Event Horizon", "title": "Bloom", "duration": 200}
        result = self.held(["Aphelion/Event Horizon/02 - Bloom.flac", "Mine/bloom.flac"],
                           [{"path": "Mine/bloom.flac", **bloom}])
        self.assertEqual(result, {"matched": 0, "paths": []})
        self.assertIsNone(self.delivered(self.t2))

    def test_an_unwanted_twin_still_makes_the_tags_ambiguous(self):
        twin = _make_track(self.conn, "Aphelion", "Event Horizon", "Ascent", "Aphelion/EH deluxe/1.flac")
        self.conn.execute("UPDATE tracks SET duration = 241 WHERE id = ?", (twin,))
        self.conn.commit()
        self.assertEqual(self.held(["Mine/ascent.flac"], [{"path": "Mine/ascent.flac", **self.TAGS}])["matched"], 0)

    def test_a_twin_the_device_already_holds_is_accounted_for(self):
        twin = _make_track(self.conn, "Aphelion", "Event Horizon", "Ascent", "Aphelion/EH deluxe/1.flac")
        self.conn.execute("UPDATE tracks SET duration = 241 WHERE id = ?", (twin,))
        self.conn.execute("INSERT INTO device_track_state (device_id, track_id, status) VALUES (?, ?, 'downloaded')",
                          (self.device, twin))
        self.conn.commit()
        result = self.held(["Mine/ascent.flac"], [{"path": "Mine/ascent.flac", **self.TAGS}])
        self.assertEqual(result["paths"], ["Mine/ascent.flac"])
        self.assertEqual(self.delivered(self.t1), ("downloaded", "Mine/ascent.flac"))

    def test_many_files_are_matched_in_linear_time(self):
        # Every listed file tagged, one wanted: 4x the files must not take
        # 16x the time (a set rebuilt per entry did: 0.08 s at 2,000, 2 s
        # at 8,000).
        import time

        def run(n):
            paths = [f"Mine/{i}.flac" for i in range(n)]
            tagged = [{"path": p, "artist": "Nobody", "album": "None", "title": p, "duration": 10} for p in paths]
            start = time.perf_counter()
            self.held(paths, tagged)
            return time.perf_counter() - start

        run(500)  # warm up
        small, large = run(2000), run(8000)
        # Linear measures about 4.7x (0.005 s, 0.022 s); the quadratic one took 2 s.
        self.assertLess(large, max(small, 0.05) * 10)

    def test_tags_for_a_file_not_listed_count_for_nothing(self):
        self.assertEqual(self.held([], [{"path": "Mine/ascent.flac", **self.TAGS}])["matched"], 0)
        self.assertEqual(self.delivered(self.t1), ("pending", None))

    def test_nothing_wanted_nothing_matched_and_the_rest_is_left_alone(self):
        self.conn.execute("UPDATE devices SET unknown_track_count = 4 WHERE id = ?", (self.device,))
        self.conn.commit()
        self.held(["Mine/ascent.flac", "x/y.flac"], [{"path": "Mine/ascent.flac", **self.TAGS}])
        row = self.conn.execute("SELECT unknown_track_count, source_of_truth FROM devices WHERE id = ?",
                                (self.device,)).fetchone()
        self.assertEqual(tuple(row), (4, "server"))
        self.conn.execute("UPDATE device_track_state SET status = 'removed'")
        self.conn.commit()
        self.assertEqual(self.held(["Mine/ascent.flac"], [{"path": "Mine/ascent.flac", **self.TAGS}]),
                         {"matched": 0, "paths": []})

class DeviceUnknownTracksTests(unittest.TestCase):
    """#161: unmatched manifest paths are persisted as reviewable device extras
    (parsed for display) and can be adopted (acknowledged) to stop being
    flagged."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")
        _make_track(self.conn, "Aphelion", "Event Horizon", "Ascent",
                    "Aphelion/Event Horizon (2021)/1 - ascent.flac", track_no=1)
        self.dp1 = "Aphelion/Event Horizon/01 - Ascent.flac"  # matches the track above

    def _count(self):
        return self.conn.execute(
            "SELECT unknown_track_count FROM devices WHERE id=?", (self.device,)).fetchone()[0]

    def test_unmatched_paths_persisted_and_parsed(self):
        sync_state.record_device_manifest(
            self.conn, self.device, [self.dp1, "Ghosts/Nowhere/03 - Drift.mp3", "loose.flac"])
        rows = sync_state.list_device_unknown_tracks(self.conn, self.device)
        self.assertEqual({r["path"] for r in rows}, {"Ghosts/Nowhere/03 - Drift.mp3", "loose.flac"})
        drift = next(r for r in rows if r["path"] == "Ghosts/Nowhere/03 - Drift.mp3")
        self.assertEqual((drift["artist"], drift["album"], drift["title"]), ("Ghosts", "Nowhere", "Drift"))
        self.assertFalse(drift["adopted"])
        self.assertEqual(self._count(), 2)  # matched dp1 not counted

    def test_adopt_stops_flagging_and_survives_reupload(self):
        sync_state.record_device_manifest(
            self.conn, self.device, ["Ghosts/Nowhere/03 - Drift.mp3", "loose.flac"])
        left = sync_state.set_device_unknown_adopted(self.conn, self.device, ["loose.flac"], True)
        self.assertEqual(left, 1)
        self.assertEqual(self._count(), 1)
        # re-uploading the same manifest preserves the adopted flag
        sync_state.record_device_manifest(
            self.conn, self.device, ["Ghosts/Nowhere/03 - Drift.mp3", "loose.flac"])
        adopted = {r["path"]: r["adopted"] for r in sync_state.list_device_unknown_tracks(self.conn, self.device)}
        self.assertTrue(adopted["loose.flac"])
        self.assertFalse(adopted["Ghosts/Nowhere/03 - Drift.mp3"])
        self.assertEqual(self._count(), 1)

    def test_paths_no_longer_present_are_dropped(self):
        sync_state.record_device_manifest(self.conn, self.device, [self.dp1, "loose.flac"])
        self.assertEqual(
            {r["path"] for r in sync_state.list_device_unknown_tracks(self.conn, self.device)},
            {"loose.flac"})
        # a later manifest without loose.flac drops it (the device deleted it)
        sync_state.record_device_manifest(self.conn, self.device, [self.dp1])
        self.assertEqual(sync_state.list_device_unknown_tracks(self.conn, self.device), [])
        self.assertEqual(self._count(), 0)


class UnresolvedPlaylistTracksTests(unittest.TestCase):
    """#200: record_unresolved_playlist_tracks / list_.../ set_..._excluded —
    the playlist-scoped counterpart to DeviceUnknownTracksTests above, same
    "acknowledgment survives a resync" shape."""

    def setUp(self):
        self.conn = _make_conn()
        cur = self.conn.execute("INSERT INTO playlists (title) VALUES ('Mix')")
        self.conn.commit()
        self.playlist = sync_state._new_id(cur)

    def _count(self):
        return self.conn.execute(
            "SELECT COUNT(*) FROM unresolved_playlist_tracks "
            "WHERE playlist_id=? AND excluded=0", (self.playlist,)
        ).fetchone()[0]

    def test_unresolved_entries_are_persisted(self):
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [
            {"position": 0, "artist": "A", "title": "Song A", "album": "Alb", "isrc": None},
            {"position": 1, "artist": "B", "title": "Song B", "album": None, "isrc": "USRC1"},
        ])
        rows = sync_state.list_unresolved_playlist_tracks(self.conn, self.playlist)
        self.assertEqual({r["title"] for r in rows}, {"Song A", "Song B"})
        b = next(r for r in rows if r["title"] == "Song B")
        self.assertEqual(b["isrc"], "USRC1")
        self.assertFalse(b["excluded"])
        self.assertEqual(self._count(), 2)

    def test_exclude_stops_flagging_and_survives_resync(self):
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [
            {"position": 0, "artist": "A", "title": "Song A", "album": None},
            {"position": 1, "artist": "B", "title": "Song B", "album": None},
        ])
        rows = sync_state.list_unresolved_playlist_tracks(self.conn, self.playlist)
        song_a_id = next(r["id"] for r in rows if r["title"] == "Song A")
        left = sync_state.set_unresolved_playlist_tracks_excluded(
            self.conn, self.playlist, [song_a_id], True)
        self.assertEqual(left, 1)
        self.assertEqual(self._count(), 1)
        # a re-sync with the same misses preserves the excluded flag (and
        # the row's id — playlist_tracks itself is fully replaced every
        # sync, but this review table isn't)
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [
            {"position": 0, "artist": "A", "title": "Song A", "album": None},
            {"position": 1, "artist": "B", "title": "Song B", "album": None},
        ])
        rows = sync_state.list_unresolved_playlist_tracks(self.conn, self.playlist)
        excluded = {r["title"]: r["excluded"] for r in rows}
        self.assertTrue(excluded["Song A"])
        self.assertFalse(excluded["Song B"])
        self.assertEqual({r["id"] for r in rows}, {song_a_id, next(r["id"] for r in rows if r["title"] == "Song B")})

    def test_entries_that_now_resolve_are_dropped(self):
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [
            {"position": 0, "artist": "A", "title": "Song A", "album": None},
            {"position": 1, "artist": "B", "title": "Song B", "album": None},
        ])
        # Song A now matches on a later sync — no longer passed in as unresolved.
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [
            {"position": 1, "artist": "B", "title": "Song B", "album": None},
        ])
        rows = sync_state.list_unresolved_playlist_tracks(self.conn, self.playlist)
        self.assertEqual({r["title"] for r in rows}, {"Song B"})

    def test_null_fields_are_normalized_and_still_deduped_across_resyncs(self):
        # Regression guard for the NULL-uniqueness pitfall the identity
        # index's comment warns about: without normalizing None -> '',
        # every resync would insert a fresh duplicate row instead of
        # reusing the existing one.
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [
            {"position": 0, "artist": None, "title": "No Artist Tag", "album": None},
        ])
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [
            {"position": 0, "artist": None, "title": "No Artist Tag", "album": None},
        ])
        rows = sync_state.list_unresolved_playlist_tracks(self.conn, self.playlist)
        self.assertEqual(len(rows), 1)

    def test_empty_unresolved_list_clears_everything(self):
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [
            {"position": 0, "artist": "A", "title": "Song A", "album": None},
        ])
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [])
        self.assertEqual(sync_state.list_unresolved_playlist_tracks(self.conn, self.playlist), [])

    def test_handles_far_more_than_1000_unresolved_tracks_in_one_playlist(self):
        # Regression guard: an OR-chain with one term per unresolved track
        # hits SQLite's SQLITE_MAX_EXPR_DEPTH (default 1000) — reachable
        # whenever a provider connects before the first library scan (every
        # entry in every playlist is unresolved) or a large #189 golden
        # playlist syncs against a partially-covering library. 1500 keeps
        # the first sync fast while still comfortably clearing the 1000
        # boundary; a second sync that drops half of them exercises the
        # preserve-set path (not just a flat DELETE-all) at the same scale.
        first = [
            {"position": i, "artist": "A", "title": f"Song {i}", "album": None}
            for i in range(1500)
        ]
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, first)
        self.assertEqual(self._count(), 1500)

        second = first[:750]
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, second)
        rows = sync_state.list_unresolved_playlist_tracks(self.conn, self.playlist)
        self.assertEqual(len(rows), 750)
        self.assertEqual({r["title"] for r in rows}, {f"Song {i}" for i in range(750)})

    def test_cascade_deletes_with_the_playlist(self):
        sync_state.record_unresolved_playlist_tracks(self.conn, self.playlist, [
            {"position": 0, "artist": "A", "title": "Song A", "album": None},
        ])
        self.conn.execute("DELETE FROM playlists WHERE id=?", (self.playlist,))
        self.conn.commit()
        count = self.conn.execute(
            "SELECT COUNT(*) FROM unresolved_playlist_tracks"
        ).fetchone()[0]
        self.assertEqual(count, 0)


class EnrollmentGrantTests(unittest.TestCase):
    """#163: short-lived single-use enrollment codes; redeeming one creates a
    device owned by the grant's user and returns its Bearer token."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)

    def test_redeem_creates_device_owned_by_the_grant_user(self):
        code = sync_state.create_enrollment_grant(self.conn, self.user)
        result = sync_state.redeem_enrollment_grant(self.conn, code, "Pixel", "phone", None)
        assert result is not None  # narrows tuple|None for mypy + the unpack below
        device_id, token = result
        row = self.conn.execute(
            "SELECT owner_user_id, name FROM devices WHERE id=?", (device_id,)).fetchone()
        self.assertEqual(row["owner_user_id"], self.user)
        self.assertEqual(row["name"], "Pixel")
        self.assertIsNotNone(sync_state.authenticate_device(self.conn, token))  # token works

    def test_single_use(self):
        code = sync_state.create_enrollment_grant(self.conn, self.user)
        self.assertIsNotNone(sync_state.redeem_enrollment_grant(self.conn, code, "A", "phone", None))
        self.assertIsNone(sync_state.redeem_enrollment_grant(self.conn, code, "B", "phone", None))

    # --- Re-pairing an existing device -----------------------------

    def test_a_device_bound_code_returns_the_same_device_not_a_new_one(self):
        # The whole point: a reinstalled app gets its device back, with the
        # selections and settings that outlived the uninstall still attached.
        device_id, old_token = sync_state.create_device(
            self.conn, self.user, "Pixel", "phone", max_size_bytes=5_000_000)
        self.conn.commit()
        code = sync_state.create_enrollment_grant(self.conn, self.user, device_id=device_id)

        result = sync_state.redeem_enrollment_grant(self.conn, code, "ignored", "phone", None)
        assert result is not None
        got_id, new_token = result

        self.assertEqual(got_id, device_id)
        count = self.conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
        self.assertEqual(count, 1)  # no second device was created
        self.assertIsNotNone(sync_state.authenticate_device(self.conn, new_token))

    def test_re_pairing_keeps_the_devices_own_name_and_settings(self):
        # The app sends its own defaults on every redeem. Honouring them here
        # would overwrite exactly what re-pairing exists to preserve.
        device_id, _ = sync_state.create_device(
            self.conn, self.user, "Kitchen tablet", "tablet", max_size_bytes=5_000_000)
        self.conn.commit()
        code = sync_state.create_enrollment_grant(self.conn, self.user, device_id=device_id)

        sync_state.redeem_enrollment_grant(
            self.conn, code, "Pixel", "phone", 999, transcode_format="mp3_320")

        row = self.conn.execute(
            "SELECT name, device_type, max_size_bytes FROM devices WHERE id=?",
            (device_id,)).fetchone()
        self.assertEqual(row["name"], "Kitchen tablet")
        self.assertEqual(row["device_type"], "tablet")
        self.assertEqual(row["max_size_bytes"], 5_000_000)

    def test_re_pairing_invalidates_the_previous_token(self):
        # A re-pair is a rotation: whatever the old install still held stops
        # working, which is the same promise regenerate-token makes.
        device_id, old_token = sync_state.create_device(self.conn, self.user, "Pixel", "phone")
        self.conn.commit()
        code = sync_state.create_enrollment_grant(self.conn, self.user, device_id=device_id)

        sync_state.redeem_enrollment_grant(self.conn, code, "Pixel", "phone", None)

        self.assertIsNone(sync_state.authenticate_device(self.conn, old_token))

    def test_a_code_whose_device_was_deleted_is_refused_not_downgraded(self):
        # The dangerous case. If a dead device_id fell through to the
        # create-a-device branch, "re-pair" would silently become "enrol a
        # brand-new device" at the moment the user least expects it.
        device_id, _ = sync_state.create_device(self.conn, self.user, "Pixel", "phone")
        self.conn.commit()
        code = sync_state.create_enrollment_grant(self.conn, self.user, device_id=device_id)
        self.conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
        self.conn.commit()

        self.assertIsNone(
            sync_state.redeem_enrollment_grant(self.conn, code, "Pixel", "phone", None))
        count = self.conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
        self.assertEqual(count, 0)

    def test_a_code_is_refused_if_the_device_changed_hands(self):
        # Ownership is re-checked at redeem, not trusted from mint time: ten
        # minutes is long enough for a device to move.
        other = _make_user(self.conn, "bob")
        device_id, _ = sync_state.create_device(self.conn, self.user, "Pixel", "phone")
        self.conn.commit()
        code = sync_state.create_enrollment_grant(self.conn, self.user, device_id=device_id)
        self.conn.execute(
            "UPDATE devices SET owner_user_id = ? WHERE id = ?", (other, device_id))
        self.conn.commit()

        self.assertIsNone(
            sync_state.redeem_enrollment_grant(self.conn, code, "Pixel", "phone", None))

    def test_a_device_bound_code_is_single_use_too(self):
        device_id, _ = sync_state.create_device(self.conn, self.user, "Pixel", "phone")
        self.conn.commit()
        code = sync_state.create_enrollment_grant(self.conn, self.user, device_id=device_id)

        self.assertIsNotNone(
            sync_state.redeem_enrollment_grant(self.conn, code, "Pixel", "phone", None))
        self.assertIsNone(
            sync_state.redeem_enrollment_grant(self.conn, code, "Pixel", "phone", None))

    def test_deleting_a_device_drops_its_outstanding_repair_codes(self):
        # ON DELETE CASCADE: a grant that can never be satisfied should not
        # sit in the table waiting to be refused.
        device_id, _ = sync_state.create_device(self.conn, self.user, "Pixel", "phone")
        self.conn.commit()
        sync_state.create_enrollment_grant(self.conn, self.user, device_id=device_id)
        self.assertEqual(self._grant_count(), 1)

        self.conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
        self.conn.commit()
        self.assertEqual(self._grant_count(), 0)

    def test_an_ordinary_code_still_creates_a_new_device(self):
        # The unchanged path, pinned alongside the new one: a grant with no
        # device_id must behave exactly as it did before this existed.
        code = sync_state.create_enrollment_grant(self.conn, self.user)
        result = sync_state.redeem_enrollment_grant(self.conn, code, "New phone", "phone", None)
        assert result is not None
        device_id, _ = result
        row = self.conn.execute(
            "SELECT name FROM devices WHERE id=?", (device_id,)).fetchone()
        self.assertEqual(row["name"], "New phone")

    def _grant_count(self):
        return self.conn.execute("SELECT COUNT(*) FROM enrollment_grants").fetchone()[0]

    def test_minting_purges_expired_grants(self):
        # #166: a stale expired grant is dropped when the next one is minted.
        old = sync_state.create_enrollment_grant(self.conn, self.user)
        self.conn.execute(
            "UPDATE enrollment_grants SET expires_at = datetime('now', '-1 minute') "
            "WHERE code_hash = ?", (sync_state.hash_token(old),))
        self.conn.commit()
        sync_state.create_enrollment_grant(self.conn, self.user)
        self.assertEqual(self._grant_count(), 1)  # only the fresh live grant survives

    def test_minting_purges_consumed_grants(self):
        # #166: a redeemed (consumed) grant is dropped on the next mint.
        code = sync_state.create_enrollment_grant(self.conn, self.user)
        sync_state.redeem_enrollment_grant(self.conn, code, "A", "phone", None)
        sync_state.create_enrollment_grant(self.conn, self.user)
        self.assertEqual(self._grant_count(), 1)  # consumed one purged, new live one kept

    def test_minting_keeps_other_live_grants(self):
        # #166: a still-valid grant must NOT be purged when another is minted.
        first = sync_state.create_enrollment_grant(self.conn, self.user)
        sync_state.create_enrollment_grant(self.conn, self.user)
        self.assertEqual(self._grant_count(), 2)
        self.assertIsNotNone(  # the first is still redeemable
            sync_state.redeem_enrollment_grant(self.conn, first, "A", "phone", None))

    def test_invalid_code_returns_none(self):
        self.assertIsNone(
            sync_state.redeem_enrollment_grant(self.conn, "BOGUS123", "A", "phone", None))

    def test_a_code_lasts_its_ttl(self):
        code = sync_state.create_enrollment_grant(self.conn, self.user)
        left = self.conn.execute(
            "SELECT (julianday(expires_at) - julianday('now')) * 86400 AS s "
            "FROM enrollment_grants WHERE code_hash = ?", (sync_state.hash_token(code),)).fetchone()["s"]
        self.assertAlmostEqual(left, sync_state.ENROLLMENT_TTL_SECONDS, delta=5)

    def test_expired_code_returns_none(self):
        code = sync_state.create_enrollment_grant(self.conn, self.user)
        self.conn.execute(
            "UPDATE enrollment_grants SET expires_at = datetime('now', '-1 minute') "
            "WHERE code_hash = ?", (sync_state.hash_token(code),))
        self.conn.commit()
        self.assertIsNone(sync_state.redeem_enrollment_grant(self.conn, code, "A", "phone", None))


def _make_track_sd(conn: sqlite3.Connection, artist: str, album: str, title: str,
                   relative_path: str, size: int, duration: float | None = None) -> int:
    """A track with an explicit size (and optional duration) — the auto-fit
    budget/estimate logic is all about bytes, which the fixed-size _make_track
    helper can't express."""
    cur = conn.execute(
        "INSERT INTO tracks (relative_path, artist, album, title, size, duration, mtime) "
        "VALUES (?, ?, ?, ?, ?, ?, 0)",
        (relative_path, artist, album, title, size, duration),
    )
    conn.commit()
    return sync_state._new_id(cur)


def _est_row(size, relative_path, duration, lossless=None):
    """A track as _device_size_estimate reads it. lossless None: not yet known
    (decided by the extension), as a row from before tracks.lossless."""
    return {"size": size, "relative_path": relative_path, "duration": duration, "lossless": lossless}


class DeviceSizeEstimateTests(unittest.TestCase):
    """_device_size_estimate: what a track will actually occupy on a device.
    A transcoding device stores lossless sources as CBR MP3 (bitrate/8 per
    second + slack), capped at the original; everything else is the original
    size. Getting this wrong silently over- or under-fills a card."""

    def test_non_transcoding_device_uses_original_size(self):
        self.assertEqual(
            sync_state._device_size_estimate(_est_row(5_000_000, "a/x.flac", 60.0), None), 5_000_000)

    def test_transcoding_lossless_uses_bitrate_estimate(self):
        # mp3_320 = 40_000 B/s; 60s -> 2_400_000 + 262_144 slack.
        self.assertEqual(
            sync_state._device_size_estimate(_est_row(5_000_000, "a/x.flac", 60.0), "mp3_320"),
            60 * 40_000 + 256 * 1024)

    def test_estimate_never_exceeds_the_original(self):
        # A suspiciously long duration must not inflate the estimate past the
        # real file — the min() cap.
        self.assertEqual(
            sync_state._device_size_estimate(_est_row(100_000, "a/x.flac", 600.0), "mp3_320"), 100_000)

    def test_non_lossless_source_is_not_estimated(self):
        # An mp3 source is copied, not transcoded — original size.
        self.assertEqual(
            sync_state._device_size_estimate(_est_row(3_000_000, "a/x.mp3", 60.0), "mp3_320"), 3_000_000)

    def test_an_alac_m4a_is_estimated_and_an_aac_one_is_not(self):
        self.assertEqual(sync_state._device_size_estimate(_est_row(5_000_000, "a/x.m4a", 60.0, 1), "mp3_320"),
                         60 * 40_000 + 256 * 1024)
        self.assertEqual(sync_state._device_size_estimate(_est_row(5_000_000, "a/x.m4a", 60.0, 0), "mp3_320"),
                         5_000_000)

    def test_an_opus_source_is_estimated_at_the_lower_bitrate(self):
        # 1,920,000 bytes over 60 s is 256 kbit/s: on an mp3_128 device it
        # becomes 128 kbit/s, 16,000 B/s. On mp3_320 it stays at its own
        # bitrate, which the cap at the original size covers.
        self.assertEqual(sync_state._device_size_estimate(_est_row(1_920_000, "a/x.opus", 60.0, 0), "mp3_128"),
                         60 * 16_000 + 256 * 1024)
        self.assertEqual(sync_state._device_size_estimate(_est_row(1_920_000, "a/x.opus", 60.0, 0), "mp3_320"),
                         1_920_000)
        self.assertEqual(sync_state._device_size_estimate(_est_row(1_920_000, "a/x.opus", 60.0, 0), None),
                         1_920_000)

    def test_an_opus_source_between_mp3_bitrates_is_never_estimated_below_its_transcode(self):
        # 130 kbit/s over 240 s on an MP3 320 device: encoded at 128 kbit/s,
        # so the MP3 is 3,840,000 bytes plus its tags, under the source's
        # 3,900,000, and the estimate (the size) is not below it.
        size, duration = 3_900_000, 240.0
        row = _est_row(size, "a/x.opus", duration, 0)
        kbps = sync_state.transcode_kbps(row, "mp3_320")
        self.assertEqual(kbps, 128)
        self.assertGreaterEqual(sync_state._device_size_estimate(row, "mp3_320"), int(duration * kbps * 125))
        for source_kbps in (97, 130, 161, 200, 255):
            with self.subTest(source_kbps=source_kbps):
                row = _est_row(source_kbps * 125 * 240, "a/x.opus", 240.0, 0)
                self.assertGreaterEqual(sync_state._device_size_estimate(row, "mp3_320"),
                                        240 * sync_state.transcode_kbps(row, "mp3_320") * 125)

    def test_missing_duration_falls_back_to_original(self):
        self.assertEqual(
            sync_state._device_size_estimate(_est_row(5_000_000, "a/x.flac", None), "mp3_320"), 5_000_000)


class SumDeviceBytesTests(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")

    def test_empty_set_is_zero(self):
        self.assertEqual(sync_state._sum_device_bytes(self.conn, set(), self.device, None), 0)

    def test_acked_bytes_win_over_the_estimate(self):
        # Once a client reports what it actually wrote, that real figure is used
        # instead of the estimate.
        t = _make_track_sd(self.conn, "A", "H", "x", "a/x.flac", size=5_000_000, duration=60.0)
        self.conn.execute(
            "INSERT INTO device_track_state (device_id, track_id, status, bytes_on_device) "
            "VALUES (?, ?, 'downloaded', 777)", (self.device, t))
        self.conn.commit()
        self.assertEqual(
            sync_state._sum_device_bytes(self.conn, {t}, self.device, "mp3_320"), 777)

    def test_pending_track_uses_the_estimate(self):
        t = _make_track_sd(self.conn, "A", "H", "x", "a/x.flac", size=5_000_000, duration=60.0)
        self.assertEqual(
            sync_state._sum_device_bytes(self.conn, {t}, self.device, "mp3_320"),
            60 * 40_000 + 256 * 1024)


class RefreshAutofitTests(unittest.TestCase):
    """The greedy whole-album budget-fit engine — the substantive, silently
    regressing part of auto-fit. Non-transcoding device unless noted, so each
    track's on-device size is just its original `size` and budgets are exact."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)

    def _autofit_for(self, budget, transcode_format=None):
        device, _ = sync_state.create_device(
            self.conn, self.user, "phone", max_size_bytes=budget,
            transcode_format=transcode_format)
        sel = sync_state.create_autofit_selection(self.conn, device, self.user)
        return device, sel

    def _autofit_track_ids(self, sel):
        return {r["track_id"] for r in self.conn.execute(
            "SELECT track_id FROM autofit_tracks WHERE selection_id = ?", (sel,))}

    def test_no_device_selection_reports_reason(self):
        # An autofit selection with no device attached can't fit anything.
        cur = self.conn.execute(
            "INSERT INTO selections (type, target, created_by_user_id) "
            "VALUES ('autofit', '6month', ?)", (self.user,))
        sel = sync_state._new_id(cur)
        self.conn.commit()
        summary = sync_state.refresh_autofit(self.conn, sel, [("a", "h")])
        self.assertEqual(summary["reason"], "no_device")

    def test_device_without_a_size_limit_reports_reason(self):
        _, sel = self._autofit_for(budget=None)
        self.assertEqual(
            sync_state.refresh_autofit(self.conn, sel, [("a", "h")])["reason"], "no_size_limit")

    def test_manual_selections_over_budget_leave_nothing_to_fit(self):
        device, sel = self._autofit_for(budget=1000)
        # A manual artist selection already needs 2000 B > the 1000 B budget.
        _make_track_sd(self.conn, "Manual", "M", "a", "m/a.flac", size=1000)
        _make_track_sd(self.conn, "Manual", "M", "b", "m/b.flac", size=1000)
        sync_state.create_selection(self.conn, "artist", "Manual", self.user, [device])
        summary = sync_state.refresh_autofit(self.conn, sel, [("manual", "m")])
        self.assertEqual(summary["reason"], "budget_full")
        self.assertEqual(self._autofit_track_ids(sel), set())

    def test_highest_ranked_album_that_fits_is_chosen(self):
        device, sel = self._autofit_for(budget=2500)
        a1 = _make_track_sd(self.conn, "Aa", "Ha", "1", "aa/1.flac", size=1000)
        a2 = _make_track_sd(self.conn, "Aa", "Ha", "2", "aa/2.flac", size=1000)
        _make_track_sd(self.conn, "Bb", "Hb", "1", "bb/1.flac", size=1000)
        _make_track_sd(self.conn, "Bb", "Hb", "2", "bb/2.flac", size=1000)
        summary = sync_state.refresh_autofit(
            self.conn, sel, [("aa", "ha"), ("bb", "hb")])
        # Only one 2000 B album fits in 2500 B — the higher-ranked Aa.
        self.assertEqual(self._autofit_track_ids(sel), {a1, a2})
        self.assertEqual(summary["albums"], 1)
        self.assertEqual(summary["tracks"], 2)
        self.assertEqual(summary["bytes"], 2000)

    def test_a_too_big_album_is_skipped_so_a_smaller_lower_ranked_one_fits(self):
        # The key greedy property: a non-fitting top album doesn't stop the scan.
        device, sel = self._autofit_for(budget=1500)
        _make_track_sd(self.conn, "Big", "Hb", "1", "big/1.flac", size=1000)
        _make_track_sd(self.conn, "Big", "Hb", "2", "big/2.flac", size=1000)  # 2000 > 1500
        small = _make_track_sd(self.conn, "Small", "Hs", "1", "sm/1.flac", size=500)
        summary = sync_state.refresh_autofit(
            self.conn, sel, [("big", "hb"), ("small", "hs")])
        self.assertEqual(self._autofit_track_ids(sel), {small})
        self.assertEqual(summary["albums"], 1)

    def test_album_already_covered_by_a_manual_selection_is_skipped(self):
        device, sel = self._autofit_for(budget=100_000)
        m1 = _make_track_sd(self.conn, "Aa", "Ha", "1", "aa/1.flac", size=1000)
        m2 = _make_track_sd(self.conn, "Aa", "Ha", "2", "aa/2.flac", size=1000)
        sync_state.create_selection(self.conn, "artist", "Aa", self.user, [device])
        summary = sync_state.refresh_autofit(self.conn, sel, [("aa", "ha")])
        # Every track is manual — auto-fit adds nothing on top of it.
        self.assertEqual(self._autofit_track_ids(sel), set())
        self.assertEqual(summary["albums"], 0)
        self.assertNotIn(m1, self._autofit_track_ids(sel))
        self.assertNotIn(m2, self._autofit_track_ids(sel))

    def test_a_scrobbled_album_absent_from_the_library_is_skipped(self):
        _, sel = self._autofit_for(budget=100_000)
        keep = _make_track_sd(self.conn, "Have", "Hh", "1", "h/1.flac", size=1000)
        summary = sync_state.refresh_autofit(
            self.conn, sel, [("ghost", "nowhere"), ("have", "hh")])
        self.assertEqual(self._autofit_track_ids(sel), {keep})
        self.assertEqual(summary["albums"], 1)

    def test_refresh_clears_the_previous_materialization(self):
        device, sel = self._autofit_for(budget=100_000)
        _make_track_sd(self.conn, "Aa", "Ha", "1", "aa/1.flac", size=1000)
        sync_state.refresh_autofit(self.conn, sel, [("aa", "ha")])
        self.assertTrue(self._autofit_track_ids(sel))
        # A re-run with an empty ranking wipes the old set rather than appending.
        summary = sync_state.refresh_autofit(self.conn, sel, [])
        self.assertEqual(self._autofit_track_ids(sel), set())
        self.assertEqual(summary["tracks"], 0)

    def test_transcoding_shrinks_the_on_device_size_so_more_fits(self):
        # A 10 MB FLAC album won't fit a 3 MB budget as-is, but at mp3_320 its
        # on-device estimate (~2.66 MB) does — the transcode-aware budgeting.
        device, sel = self._autofit_for(budget=3_000_000, transcode_format="mp3_320")
        t = _make_track_sd(self.conn, "Aa", "Ha", "1", "aa/1.flac",
                           size=10_000_000, duration=60.0)
        summary = sync_state.refresh_autofit(self.conn, sel, [("aa", "ha")])
        self.assertEqual(self._autofit_track_ids(sel), {t})
        self.assertEqual(summary["bytes"], 60 * 40_000 + 256 * 1024)

    def _set_percent(self, device, percent):
        self.conn.execute("UPDATE devices SET autofit_percent = ? WHERE id = ?", (percent, device))
        self.conn.commit()

    def test_percent_caps_the_budget_against_the_device_limit(self):
        # #217: a 2000 B album fits a 2500 B device limit at 100%, but not at
        # 50% (a 1250 B cap) — the smaller, lower-ranked 1000 B album is
        # chosen instead, proving the cap applies before the greedy fit runs.
        device, sel = self._autofit_for(budget=2500)
        self._set_percent(device, 50)
        a1 = _make_track_sd(self.conn, "Aa", "Ha", "1", "aa/1.flac", size=1000)
        _make_track_sd(self.conn, "Aa", "Ha", "2", "aa/2.flac", size=1000)
        small = _make_track_sd(self.conn, "Small", "Hs", "1", "sm/1.flac", size=1000)
        summary = sync_state.refresh_autofit(self.conn, sel, [("aa", "ha"), ("small", "hs")])
        self.assertEqual(summary["budget_bytes"], 1250)
        self.assertEqual(self._autofit_track_ids(sel), {small})
        self.assertNotIn(a1, self._autofit_track_ids(sel))

    def test_percent_is_of_the_device_limit_not_the_remainder_after_manual(self):
        # #217's chosen semantics: percent applies to max_size_bytes itself,
        # so a manual selection eating into the budget doesn't change what
        # "50%" means — it still caps at half the device, then subtracts
        # manual bytes from THAT, not from the full device size.
        device, sel = self._autofit_for(budget=1000)
        self._set_percent(device, 50)  # cap = 500
        _make_track_sd(self.conn, "Manual", "M", "a", "m/a.flac", size=300)
        sync_state.create_selection(self.conn, "artist", "Manual", self.user, [device])
        summary = sync_state.refresh_autofit(self.conn, sel, [("a", "h")])
        self.assertEqual(summary["budget_bytes"], 500)
        self.assertEqual(summary["used_by_manual_bytes"], 300)

    def test_percent_defaults_to_100_for_a_freshly_created_device(self):
        device, sel = self._autofit_for(budget=2000)
        summary = sync_state.refresh_autofit(self.conn, sel, [])
        self.assertEqual(summary["percent"], 100)
        self.assertEqual(summary["budget_bytes"], 2000)


class AutofitAgainstPreExistingContentTests(unittest.TestCase):
    """"Max music size" is the total the user allows in the sync FOLDER, so
    music already in that folder has to count against it.

    Before this, the budget was Trobar's own byte ledger and nothing else:
    a fresh install pointed at a folder that already held music filled it to
    the configured limit on top of what was there, and the real footprint
    exceeded the limit from the first sync."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)

    def _device(self, budget, foreign=None, percent=100):
        device, _ = sync_state.create_device(
            self.conn, self.user, "phone", max_size_bytes=budget)
        self.conn.execute("UPDATE devices SET autofit_percent = ? WHERE id = ?",
                          (percent, device))
        if foreign is not None:
            self.conn.execute(
                "UPDATE devices SET reported_foreign_bytes = ?, "
                "foreign_bytes_reported_at = datetime('now') WHERE id = ?",
                (foreign, device))
        self.conn.commit()
        sel = sync_state.create_autofit_selection(self.conn, device, self.user)
        return device, sel

    def _library(self):
        _make_track_sd(self.conn, "Aa", "Ha", "1", "aa/1.flac", size=1000)
        _make_track_sd(self.conn, "Aa", "Ha", "2", "aa/2.flac", size=1000)
        _make_track_sd(self.conn, "Bb", "Hb", "1", "bb/1.flac", size=1000)
        _make_track_sd(self.conn, "Bb", "Hb", "2", "bb/2.flac", size=1000)

    def _fit(self, sel):
        return sync_state.refresh_autofit(self.conn, sel, [("aa", "ha"), ("bb", "hb")])

    def test_reported_content_comes_off_the_budget(self):
        self._library()
        _, sel = self._device(budget=5000, foreign=3000)
        summary = self._fit(sel)
        # 5000 limit, 3000 already in the folder -> one 2000 B album, not two.
        self.assertEqual(summary["albums"], 1)
        self.assertEqual(summary["bytes"], 2000)
        self.assertEqual(summary["used_by_foreign_bytes"], 3000)
        self.assertTrue(summary["foreign_bytes_known"])

    def test_a_folder_already_at_the_limit_fits_nothing(self):
        self._library()
        _, sel = self._device(budget=5000, foreign=5000)
        summary = self._fit(sel)
        self.assertEqual(summary["reason"], "budget_full")
        self.assertEqual(summary["albums"], 0)

    def test_a_device_that_has_never_reported_behaves_as_before(self):
        """The upgrade path. Every device enrolled before the client could
        measure the folder has NULL here, and auto-fit must not stop working
        for them -- so NULL is treated as zero for the arithmetic. The
        difference is carried out separately rather than being lost."""
        self._library()
        _, sel = self._device(budget=5000, foreign=None)
        summary = self._fit(sel)
        self.assertEqual(summary["albums"], 2)
        self.assertEqual(summary["bytes"], 4000)
        self.assertEqual(summary["used_by_foreign_bytes"], 0)
        self.assertFalse(summary["foreign_bytes_known"])

    def test_measured_empty_is_reported_apart_from_never_measured(self):
        """The control for the test above: identical arithmetic, different
        claim. Without this pair, "treated as zero" and "is zero" would be
        indistinguishable in the summary and the UI would have to guess."""
        self._library()
        _, sel = self._device(budget=5000, foreign=0)
        summary = self._fit(sel)
        self.assertEqual(summary["albums"], 2)
        self.assertTrue(summary["foreign_bytes_known"])

    def test_the_share_cap_still_binds_when_it_is_the_lower_one(self):
        """`percent` keeps meaning a share of the whole limit, not of a
        remainder -- so with room to spare in the folder it is still the
        thing that stops the fill."""
        self._library()
        _, sel = self._device(budget=10000, foreign=1000, percent=25)
        summary = self._fit(sel)
        # share = 2500, folder leaves 9000 -> share binds, one album fits.
        self.assertEqual(summary["budget_bytes"], 2500)
        self.assertEqual(summary["albums"], 1)

    def test_the_folder_cap_binds_when_the_share_would_overrun_it(self):
        """The other side of the min(): a generous share must not be allowed
        to push the folder past the limit. Subtracting foreign content from
        the share alone would get this right, but would then wrongly refuse
        the case above."""
        self._library()
        _, sel = self._device(budget=5000, foreign=4000, percent=100)
        summary = self._fit(sel)
        # share = 5000 but only 1000 is left in the folder: nothing fits,
        # because the smallest album here is 2000.
        self.assertEqual(summary["albums"], 0)
        self.assertEqual(summary["budget_bytes"], 5000)

    def test_manual_selections_and_pre_existing_content_both_count(self):
        self._library()
        _make_track_sd(self.conn, "Manual", "M", "a", "m/a.flac", size=1000)
        device, sel = self._device(budget=5000, foreign=2000)
        sync_state.create_selection(self.conn, "artist", "Manual", self.user, [device])
        summary = self._fit(sel)
        # 5000 - 2000 foreign - 1000 manual = 2000 left: exactly one album.
        self.assertEqual(summary["used_by_manual_bytes"], 1000)
        self.assertEqual(summary["used_by_foreign_bytes"], 2000)
        self.assertEqual(summary["albums"], 1)

    def test_the_fill_basis_carries_the_same_numbers_as_the_real_fill(self):
        """The slider preview applies this bound client-side. If the basis
        did not carry the figure, the preview would promise space the sync
        would then not use."""
        device, _ = self._device(budget=5000, foreign=3000)
        basis = sync_state.autofit_fill_basis(self.conn, device)
        assert basis is not None  # the device exists; narrows dict | None
        self.assertEqual(basis["foreign_bytes"], 3000)
        self.assertTrue(basis["foreign_bytes_known"])


class AutofitBesideHandCopiedTracksTests(unittest.TestCase):
    """Library tracks the person copied into the folder by hand. The device
    doesn't report them as foreign, so auto-fit counts them itself."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)

    def _device(self, budget, **kwargs):
        device, _ = sync_state.create_device(self.conn, self.user, "phone", max_size_bytes=budget, **kwargs)
        return device, sync_state.create_autofit_selection(self.conn, device, self.user)

    def _album(self, artist, tracks=2):
        return [_make_track_sd(self.conn, artist, "H", str(n), f"{artist}/{n}.flac", size=1000)
                for n in range(tracks)]

    def _copied(self, device, tracks, status="downloaded"):
        for track in tracks:
            self.conn.execute(
                "INSERT INTO device_track_state (device_id, track_id, status, own_file, own_coverage) "
                "VALUES (?, ?, ?, 1, 1) ON CONFLICT(device_id, track_id) DO UPDATE SET "
                "status = excluded.status, own_file = 1, own_coverage = 1",
                (device, track, status))
        self.conn.commit()

    def _fit(self, sel, *artists):
        summary = sync_state.refresh_autofit(self.conn, sel, [(a, "h") for a in artists])
        return summary, {r["track_id"] for r in self.conn.execute(
            "SELECT track_id FROM autofit_tracks WHERE selection_id = ?", (sel,))}

    def test_they_come_off_the_room_left_in_the_folder(self):
        device, sel = self._device(5000)
        self._copied(device, self._album("mine"))
        first = self._album("aa")
        self._album("bb")
        summary, fitted = self._fit(sel, "aa", "bb")
        # 5000 - 2000 copied = 3000: one 2000 B album, not two.
        self.assertEqual(fitted, set(first))
        self.assertEqual((summary["used_by_own_bytes"], summary["used_by_foreign_bytes"]), (2000, 0))

    def test_only_a_file_of_theirs_that_is_there_counts(self):
        device, sel = self._device(4000)
        self._copied(device, self._album("mine"), status="pending")
        removed = self._album("left the library")
        self._copied(device, removed)
        self.conn.execute("UPDATE tracks SET deleted_at = datetime('now') WHERE artist = 'left the library'")
        sent = self._album("sent")
        self._copied(device, sent)
        self.conn.execute("UPDATE device_track_state SET own_file = 0 WHERE track_id IN (?, ?)", sent)
        self.conn.commit()
        summary, fitted = self._fit(sel, "sent")
        self.assertEqual(summary["used_by_own_bytes"], 0)
        self.assertEqual(fitted, set(sent))

    def test_one_a_manual_selection_covers_is_counted_once(self):
        device, sel = self._device(4000)
        self._copied(device, self._album("mine"))
        sync_state.create_selection(self.conn, "artist", "mine", self.user, [device])
        first = self._album("aa")
        summary, fitted = self._fit(sel, "aa")
        self.assertEqual((summary["used_by_manual_bytes"], summary["used_by_own_bytes"]), (2000, 0))
        self.assertEqual(fitted, set(first))

    def test_an_album_partly_there_needs_room_for_the_rest_only(self):
        device, sel = self._device(3000)
        album = self._album("aa", tracks=3)
        self._copied(device, album[:2])
        summary, fitted = self._fit(sel, "aa")
        self.assertEqual(fitted, set(album))
        self.assertEqual(summary["bytes"], 3000)
        self.assertEqual(summary["bytes"], sync_state.autofit_status(self.conn, device)["bytes"])

    def test_a_folder_full_of_them_keeps_the_albums_they_are(self):
        # Dropped, the device would ask whether to delete the person's files.
        for budget in (2000, 1500):
            with self.subTest(budget=budget):
                device, sel = self._device(budget)
                mine = self._album(f"mine{budget}")
                self._copied(device, mine)
                self._album(f"aa{budget}")
                summary, fitted = self._fit(sel, f"aa{budget}", f"mine{budget}")
                self.assertEqual(fitted, set(mine))
                self.assertIsNone(summary["reason"])
                sync_state.recompute_device_state(self.conn, device)
                self.assertEqual(sync_state.get_changes(self.conn, device)["unselected"], [])
                summary, fitted = self._fit(sel, f"aa{budget}")
                self.assertEqual((fitted, summary["reason"]), (set(), "budget_full"))
                sync_state.recompute_device_state(self.conn, device)
                self.assertEqual(len(sync_state.get_changes(self.conn, device)["unselected"]), 2)

    def test_the_fill_basis_tells_them_apart(self):
        device, _ = self._device(9000)
        self._copied(device, self._album("mine") + self._album("picked", tracks=1))
        sync_state.create_selection(self.conn, "artist", "picked", self.user, [device])
        basis = sync_state.autofit_fill_basis(self.conn, device)
        assert basis is not None
        self.assertEqual((basis["own_bytes"], basis["manual_own_bytes"], basis["manual_bytes"]), (3000, 1000, 1000))


class AutofitFillBasisTests(unittest.TestCase):
    """#217: the percent-independent basis for the slider-preview estimate
    (max_size_bytes/manual_bytes/avg_track_bytes) — must never write
    autofit_tracks or any other state, and must scope its per-track average
    to the device's own transcode_format (a global average would be wrong
    by ~2.5x between Originals and mp3_128). The percent-dependent
    arithmetic itself is the frontend's job now (see autofitPreviewSummary
    in index.html), not this function's — kept out of a per-drag round trip
    since none of these three values change as the slider moves."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)

    def test_nonexistent_device_returns_none(self):
        self.assertIsNone(sync_state.autofit_fill_basis(self.conn, 999999))

    def test_no_size_limit_is_an_all_zero_basis(self):
        device, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.assertEqual(
            sync_state.autofit_fill_basis(self.conn, device),
            {"max_size_bytes": 0, "manual_bytes": 0, "avg_track_bytes": 0,
             "own_bytes": 0, "manual_own_bytes": 0,
             # False rather than absent: with no limit there is nothing to
             # measure the folder against, but the caller still has to be
             # able to tell "not measured" from "measured empty".
             "foreign_bytes": 0, "foreign_bytes_known": False})

    def test_reports_the_device_limit_and_average_track_size(self):
        device, _ = sync_state.create_device(self.conn, self.user, "phone", max_size_bytes=10_000)
        _make_track_sd(self.conn, "A", "H", "1", "a/1.mp3", size=1000)
        _make_track_sd(self.conn, "A", "H", "2", "a/2.mp3", size=1000)
        basis = sync_state.autofit_fill_basis(self.conn, device)
        assert basis is not None
        self.assertEqual(basis["max_size_bytes"], 10_000)
        self.assertEqual(basis["avg_track_bytes"], 1000)
        self.assertEqual(basis["manual_bytes"], 0)

    def test_reports_manual_selection_bytes_separately(self):
        device, _ = sync_state.create_device(self.conn, self.user, "phone", max_size_bytes=10_000)
        _make_track_sd(self.conn, "Manual", "M", "a", "m/a.mp3", size=4_000)
        sync_state.create_selection(self.conn, "artist", "Manual", self.user, [device])
        basis = sync_state.autofit_fill_basis(self.conn, device)
        assert basis is not None
        self.assertEqual(basis["manual_bytes"], 4_000)
        self.assertEqual(basis["max_size_bytes"], 10_000)  # uncapped — the caller applies percent

    def test_does_not_write_any_autofit_tracks_state(self):
        # A preview must be side-effect-free — no selection even exists here.
        device, _ = sync_state.create_device(self.conn, self.user, "phone", max_size_bytes=10_000)
        _make_track_sd(self.conn, "A", "H", "1", "a/1.mp3", size=1000)
        sync_state.autofit_fill_basis(self.conn, device)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) AS n FROM autofit_tracks").fetchone()["n"], 0)

    def test_average_uses_the_devices_own_transcode_format(self):
        # Same library, two devices with different formats — the average
        # must differ per device, not share one global figure.
        original_device, _ = sync_state.create_device(
            self.conn, self.user, "phone", max_size_bytes=10_000)
        mp3_device, _ = sync_state.create_device(
            self.conn, self.user, "tablet", max_size_bytes=10_000, transcode_format="mp3_128")
        _make_track_sd(self.conn, "A", "H", "1", "a/1.flac", size=10_000_000, duration=300.0)
        original = sync_state.autofit_fill_basis(self.conn, original_device)
        transcoded = sync_state.autofit_fill_basis(self.conn, mp3_device)
        assert original is not None and transcoded is not None
        self.assertGreater(original["avg_track_bytes"], transcoded["avg_track_bytes"])


class AutofitAlbumArtistTests(unittest.TestCase):
    """Last.fm ranks a compilation under its album artist ("Various Artists")
    or under a performer on it: auto-fit matches either."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone", max_size_bytes=100_000)
        self.sel = sync_state.create_autofit_selection(self.conn, self.device, self.user)
        self.a = _make_track_sd(self.conn, "Performer A", "Now 42", "1", "now/1.flac", size=1000)
        self.b = _make_track_sd(self.conn, "Performer B", "Now 42", "2", "now/2.flac", size=1000)
        self.conn.execute("UPDATE tracks SET album_artist = 'Various Artists'")
        self.conn.commit()

    def _fitted(self):
        return {r["track_id"] for r in self.conn.execute(
            "SELECT track_id FROM autofit_tracks WHERE selection_id = ?", (self.sel,))}

    def test_a_compilation_ranked_under_its_album_artist_is_fitted_whole(self):
        summary = sync_state.refresh_autofit(self.conn, self.sel, [("various artists", "now 42")])
        self.assertEqual(self._fitted(), {self.a, self.b})
        self.assertEqual((summary["albums"], summary["tracks"], summary["bytes"]), (1, 2, 2000))

    def test_one_ranked_under_a_performer_still_fits_that_performers_tracks(self):
        sync_state.refresh_autofit(self.conn, self.sel, [("performer a", "now 42")])
        self.assertEqual(self._fitted(), {self.a})

    def test_ranked_under_both_its_tracks_count_once(self):
        summary = sync_state.refresh_autofit(
            self.conn, self.sel, [("performer a", "now 42"), ("various artists", "now 42")])
        self.assertEqual(self._fitted(), {self.a, self.b})
        self.assertEqual((summary["albums"], summary["tracks"], summary["bytes"]), (1, 2, 2000))

    def test_a_track_without_an_album_artist_yet_counts_as_its_artists(self):
        # Before the first scan after the upgrade has read it.
        self.conn.execute("UPDATE tracks SET album_artist = NULL")
        summary = sync_state.refresh_autofit(
            self.conn, self.sel, [("performer b", "now 42"), ("performer a", "now 42")])
        self.assertEqual(self._fitted(), {self.a, self.b})
        self.assertEqual(summary["albums"], 2, "two artists' albums until the album artist is read")

    def test_the_status_counts_a_compilation_as_one_album(self):
        sync_state.refresh_autofit(self.conn, self.sel, [("various artists", "now 42")])
        self.assertEqual(sync_state.autofit_status(self.conn, self.device)["albums"], 1)


class AutofitStatusTests(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)

    def test_disabled_when_no_autofit_selection(self):
        device, _ = sync_state.create_device(self.conn, self.user, "phone")
        # #217: percent is always reported, even before autofit is ever enabled.
        self.assertEqual(
            sync_state.autofit_status(self.conn, device), {"enabled": False, "percent": 100})

    def test_reports_period_albums_tracks_and_bytes_after_a_refresh(self):
        device, _ = sync_state.create_device(
            self.conn, self.user, "phone", max_size_bytes=100_000)
        sel = sync_state.create_autofit_selection(self.conn, device, self.user, period="12month")
        _make_track_sd(self.conn, "Aa", "Ha", "1", "aa/1.flac", size=1000)
        _make_track_sd(self.conn, "Aa", "Ha", "2", "aa/2.flac", size=1000)
        _make_track_sd(self.conn, "Bb", "Hb", "1", "bb/1.flac", size=500)
        sync_state.refresh_autofit(self.conn, sel, [("aa", "ha"), ("bb", "hb")])
        status = sync_state.autofit_status(self.conn, device)
        self.assertTrue(status["enabled"])
        self.assertEqual(status["period"], "12month")
        self.assertEqual(status["albums"], 2)
        self.assertEqual(status["tracks"], 3)
        self.assertEqual(status["bytes"], 2500)
        # #455: the individual assertions above catch a renamed or removed
        # field (KeyError) but not an added one -- nothing references a new
        # key, so every assertion above would still pass. This is what
        # test_routes.py's test_device_shape_is_locked relies on for the
        # enabled-autofit shape, since that route calls autofit_status()
        # verbatim and its own fixture only ever has autofit disabled.
        self.assertEqual(
            set(status.keys()),
            {"enabled", "percent", "period", "albums", "tracks", "bytes"},
        )


class SyncStatusTests(unittest.TestCase):
    """sync_status(): pending_count is the tracks still queued for download;
    last_synced_at is only what the device itself confirmed, its last
    applied ack and its last finished sync. Never the track rows' own times,
    which the server changes too, nor devices.last_seen_at, which moves on
    any authenticated call."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")

    def _set_state(self, track_id: int, status: str, updated_at: str) -> None:
        self.conn.execute(
            "INSERT INTO device_track_state (device_id, track_id, status, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (self.device, track_id, status, updated_at),
        )
        self.conn.commit()

    def _set_device(self, column: str, value: str | None) -> None:
        self.conn.execute(f"UPDATE devices SET {column} = ? WHERE id = ?", (value, self.device))
        self.conn.commit()

    def _stamp(self) -> str:
        return self.conn.execute("SELECT last_ack_at FROM devices WHERE id = ?", (self.device,)).fetchone()[0]

    def test_never_had_anything_to_sync(self):
        self.assertEqual(
            sync_state.sync_status(self.conn, self.device),
            {"pending_count": 0, "last_synced_at": None},
        )

    def test_pending_tracks_report_a_positive_count_and_no_last_synced_at(self):
        t1 = _make_track(self.conn, "A", "H", "1", "a/1.flac")
        t2 = _make_track(self.conn, "A", "H", "2", "a/2.flac")
        self._set_state(t1, "pending", "2026-07-24 08:00:00")
        self._set_state(t2, "pending", "2026-07-24 08:00:00")
        self.assertEqual(
            sync_state.sync_status(self.conn, self.device),
            {"pending_count": 2, "last_synced_at": None},
        )

    def test_the_rows_own_times_do_not_count(self):
        t1 = _make_track(self.conn, "A", "H", "1", "a/1.flac")
        t2 = _make_track(self.conn, "A", "H", "2", "a/2.flac")
        t3 = _make_track(self.conn, "A", "H", "3", "a/3.flac")
        self._set_state(t1, "downloaded", "2026-07-24 08:00:00")
        self._set_state(t2, "removed", "2026-07-24 08:05:00")
        self._set_state(t3, "pending", "2026-07-24 08:10:00")
        self.assertEqual(
            sync_state.sync_status(self.conn, self.device),
            {"pending_count": 1, "last_synced_at": None},
        )

    def test_the_later_of_the_last_ack_and_the_last_finished_sync(self):
        self._set_device("last_ack_at", "2026-07-24 08:00:00")
        self._set_device("last_sync_completed_at", "2026-07-24 09:00:00")
        self.assertEqual(sync_state.sync_status(self.conn, self.device)["last_synced_at"], "2026-07-24 09:00:00")
        self._set_device("last_ack_at", "2026-07-24 10:00:00")
        self.assertEqual(sync_state.sync_status(self.conn, self.device)["last_synced_at"], "2026-07-24 10:00:00")
        self._set_device("last_sync_completed_at", None)
        self.assertEqual(sync_state.sync_status(self.conn, self.device)["last_synced_at"], "2026-07-24 10:00:00")

    def test_an_ack_of_a_copy_stamps_the_device(self):
        t1 = _make_track(self.conn, "A", "H", "1", "a/1.flac")
        self._set_state(t1, "pending", "2026-07-24 08:00:00")
        self.assertTrue(sync_state.ack(self.conn, self.device, t1, "downloaded"))
        self.assertIsNotNone(self._stamp())
        self.assertEqual(sync_state.sync_status(self.conn, self.device)["last_synced_at"], self._stamp())

    def test_an_ack_of_a_deletion_stamps_the_device_though_its_row_goes(self):
        t1 = _make_track(self.conn, "A", "H", "1", "a/1.flac")
        self._set_state(t1, "removed", "2026-07-24 08:00:00")
        self.assertTrue(sync_state.ack(self.conn, self.device, t1, "removed"))
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM device_track_state WHERE device_id = ?", (self.device,)).fetchone())
        self.assertIsNotNone(self._stamp())
        self.assertEqual(sync_state.sync_status(self.conn, self.device)["last_synced_at"], self._stamp())

    def test_a_stale_ack_stamps_nothing(self):
        t1 = _make_track(self.conn, "A", "H", "1", "a/1.flac")
        self._set_state(t1, "removed", "2026-07-24 08:00:00")
        # Told to delete it, the device acks a copy: the row is not in a
        # state that ack applies to.
        self.assertFalse(sync_state.ack(self.conn, self.device, t1, "downloaded"))
        self.assertFalse(sync_state.ack(self.conn, self.device, t1 + 1, "removed"))
        self.assertIsNone(self._stamp())

    def test_an_ack_stamps_only_its_own_device(self):
        other, _ = sync_state.create_device(self.conn, self.user, "card")
        t1 = _make_track(self.conn, "A", "H", "1", "a/1.flac")
        self._set_state(t1, "pending", "2026-07-24 08:00:00")
        sync_state.ack(self.conn, self.device, t1, "downloaded")
        self.assertIsNone(self.conn.execute("SELECT last_ack_at FROM devices WHERE id = ?", (other,)).fetchone()[0])

    def test_unselecting_on_the_server_does_not_move_the_time(self):
        t1 = _make_track(self.conn, "Aphelion", "Relics", "1", "a/1.flac")
        selection = sync_state.create_selection(self.conn, "artist", "Aphelion", self.user, [self.device])
        sync_state.ack(self.conn, self.device, t1, "downloaded")
        self._set_device("last_ack_at", "2026-07-24 08:00:00")
        sync_state.delete_selection(self.conn, selection)
        self.assertEqual(self.conn.execute(
            "SELECT status FROM device_track_state WHERE device_id = ? AND track_id = ?",
            (self.device, t1)).fetchone()[0], "removed")
        self.assertEqual(
            sync_state.sync_status(self.conn, self.device),
            {"pending_count": 0, "last_synced_at": "2026-07-24 08:00:00"},
        )


class CreateDeviceTranscodeDefaultTests(unittest.TestCase):
    """#221: a watch device defaults to the lowest transcode tier when
    unspecified, since Connect IQ watches can't decode lossless audio and
    leaving it unset manifests as a stuck/incomplete sync rather than an
    obvious error."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)

    def _transcode_format(self, device_id: int) -> str | None:
        return self.conn.execute(
            "SELECT transcode_format FROM devices WHERE id = ?", (device_id,)
        ).fetchone()["transcode_format"]

    def test_watch_with_no_format_defaults_to_lowest_tier(self):
        device, _ = sync_state.create_device(self.conn, self.user, "My Watch", "watch")
        self.assertEqual(self._transcode_format(device), "mp3_128")

    def test_watch_explicit_format_is_not_overridden(self):
        device, _ = sync_state.create_device(
            self.conn, self.user, "My Watch", "watch", transcode_format="mp3_256")
        self.assertEqual(self._transcode_format(device), "mp3_256")

    def test_non_watch_device_type_unaffected(self):
        device, _ = sync_state.create_device(self.conn, self.user, "My Phone", "phone")
        self.assertIsNone(self._transcode_format(device))


class ParseTargetIdTests(unittest.TestCase):
    """#434: strict on purpose. A plain int() accepts several forms SQLite's
    own CAST(? AS INTEGER) -- used by main.py's _require_playlist_visible()
    against the identical target string -- does not, which is exactly what
    let a basket target be authorized against one playlist and served back
    as a different one. Public (not _int_or_none): shared across the
    module boundary with main.py, per PR #469 review -- a leading
    underscore misdescribed something meant to be called from outside."""

    def test_plain_digits_parse(self):
        self.assertEqual(sync_state.parse_target_id("42"), 42)

    def test_none_input_is_none(self):
        self.assertIsNone(sync_state.parse_target_id(None))

    def test_empty_string_is_none(self):
        self.assertIsNone(sync_state.parse_target_id(""))

    def test_non_numeric_is_none(self):
        self.assertIsNone(sync_state.parse_target_id("abc"))

    def test_trailing_junk_is_none(self):
        # CAST('1x' AS INTEGER) is 1; a bare int('1x') already raised, so
        # this direction never diverged -- pinned anyway since it's the
        # same family of malformed input.
        self.assertIsNone(sync_state.parse_target_id("1x"))

    def test_underscore_separator_is_none(self):
        # The actual #434 divergence: CAST('1_0' AS INTEGER) is 1 (leading
        # prefix only), but plain int("1_0") is 10 (PEP-515 digit
        # grouping). Neither side should now resolve this at all.
        self.assertIsNone(sync_state.parse_target_id("1_0"))

    def test_surrounding_whitespace_is_none(self):
        # CAST(' 7 ' AS INTEGER) is 7 and plain int(' 7 ') also happens to
        # agree here, but a client never sends whitespace-padded ids, so
        # the strict parser doesn't need to admit it either.
        self.assertIsNone(sync_state.parse_target_id(" 7 "))

    def test_non_ascii_digits_are_none(self):
        # Arabic-Indic '١٠' (10) is isdigit()-true and int() parses it, so
        # isascii() must be checked alongside isdigit() or this form would
        # still be admitted despite no client ever sending it.
        self.assertIsNone(sync_state.parse_target_id("١٠"))

    def test_decimal_point_is_none(self):
        self.assertIsNone(sync_state.parse_target_id("5.0"))


class ListBasketTests(unittest.TestCase):
    """#413: list_basket resolves a display title (and, for playlists, the
    source provider) server-side instead of leaving the panel to guess from
    the raw target string -- the guess is exactly how a basket'd playlist
    ended up rendering as a bare row id, since target is String(p.id) for
    that type and nothing else in it identifies the playlist."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")

    def _make_playlist(self, title: str, source_provider: str | None = "roon") -> int:
        cur = self.conn.execute(
            "INSERT INTO playlists (title, source_provider) VALUES (?, ?)",
            (title, source_provider),
        )
        self.conn.commit()
        return sync_state._new_id(cur)

    def _item(self, items: list[dict], item_id: int) -> dict:
        return next(i for i in items if i["id"] == item_id)

    def test_artist_title_is_the_target_itself(self):
        item_id = sync_state.add_basket_item(self.conn, self.user, "artist", "Some Artist", [self.device])
        item = self._item(sync_state.list_basket(self.conn, self.user), item_id)
        self.assertEqual(item["title"], "Some Artist")
        self.assertFalse(item["missing"])
        self.assertIsNone(item["source_provider"])

    def test_album_title_is_the_album_half_of_the_target(self):
        item_id = sync_state.add_basket_item(self.conn, self.user, "album", "Some Artist||Some Album", [self.device])
        item = self._item(sync_state.list_basket(self.conn, self.user), item_id)
        self.assertEqual(item["title"], "Some Album")
        self.assertFalse(item["missing"])

    def test_playlist_title_is_resolved_from_the_playlists_table(self):
        # The bug this closes: before, this exact case rendered as the bare
        # target string (a numeric row id), unreadable and indistinguishable
        # from any other playlist in the basket.
        playlist_id = self._make_playlist("My Great Playlist", "jellyfin")
        item_id = sync_state.add_basket_item(self.conn, self.user, "playlist", str(playlist_id), [self.device])
        item = self._item(sync_state.list_basket(self.conn, self.user), item_id)
        self.assertEqual(item["title"], "My Great Playlist")
        self.assertEqual(item["source_provider"], "jellyfin")
        self.assertFalse(item["missing"])

    def test_a_deleted_playlist_is_flagged_missing_not_silently_a_number(self):
        playlist_id = self._make_playlist("Will Be Deleted")
        item_id = sync_state.add_basket_item(self.conn, self.user, "playlist", str(playlist_id), [self.device])
        self.conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
        self.conn.commit()
        item = self._item(sync_state.list_basket(self.conn, self.user), item_id)
        self.assertIsNone(item["title"])
        self.assertIsNone(item["source_provider"])
        self.assertTrue(item["missing"])

    def test_track_title_is_resolved_from_the_tracks_table(self):
        track_id = _make_track(self.conn, "A", "B", "A Track", "a/b.flac")
        item_id = sync_state.add_basket_item(self.conn, self.user, "track", str(track_id), [self.device])
        item = self._item(sync_state.list_basket(self.conn, self.user), item_id)
        self.assertEqual(item["title"], "A Track")
        self.assertFalse(item["missing"])

    def test_multiple_playlists_are_resolved_in_one_batch_not_n_plus_one(self):
        # Not a performance assertion (that needs a query-count harness this
        # file doesn't have) -- just confirms the batched IN-query path
        # correctly maps each row back to the right playlist, which is the
        # part that's easy to get wrong when batching.
        p1 = self._make_playlist("First", "roon")
        p2 = self._make_playlist("Second", "subsonic")
        id1 = sync_state.add_basket_item(self.conn, self.user, "playlist", str(p1), [self.device])
        id2 = sync_state.add_basket_item(self.conn, self.user, "playlist", str(p2), [self.device])
        items = sync_state.list_basket(self.conn, self.user)
        self.assertEqual(self._item(items, id1)["title"], "First")
        self.assertEqual(self._item(items, id1)["source_provider"], "roon")
        self.assertEqual(self._item(items, id2)["title"], "Second")
        self.assertEqual(self._item(items, id2)["source_provider"], "subsonic")

    def test_a_non_numeric_playlist_target_is_flagged_missing_not_a_crash(self):
        # #424: int(target) used to raise here, 500ing the whole endpoint --
        # the panel renders from this response, so that took the Clear
        # button (which lives inside the panel) down with it. Only reachable
        # via a malformed POST /api/basket or a hand-edited DB (#352
        # validates the type, not the target's format), but storable today.
        item_id = sync_state.add_basket_item(self.conn, self.user, "playlist", "abc", [self.device])
        item = self._item(sync_state.list_basket(self.conn, self.user), item_id)
        self.assertIsNone(item["title"])
        self.assertIsNone(item["source_provider"])
        self.assertTrue(item["missing"])

    def test_a_non_numeric_track_target_is_flagged_missing_not_a_crash(self):
        item_id = sync_state.add_basket_item(self.conn, self.user, "track", "abc", [self.device])
        item = self._item(sync_state.list_basket(self.conn, self.user), item_id)
        self.assertIsNone(item["title"])
        self.assertTrue(item["missing"])

    def test_a_non_numeric_target_does_not_break_a_valid_row_in_the_same_basket(self):
        # The bug's actual blast radius: one bad row previously took the
        # WHOLE basket down, not just itself.
        playlist_id = self._make_playlist("Still Fine", "roon")
        good_id = sync_state.add_basket_item(self.conn, self.user, "playlist", str(playlist_id), [self.device])
        bad_id = sync_state.add_basket_item(self.conn, self.user, "playlist", "not-a-number", [self.device])
        items = sync_state.list_basket(self.conn, self.user)
        self.assertEqual(self._item(items, good_id)["title"], "Still Fine")
        self.assertFalse(self._item(items, good_id)["missing"])
        self.assertTrue(self._item(items, bad_id)["missing"])

    def test_device_ids_are_reported_sorted(self):
        other_device, _ = sync_state.create_device(self.conn, self.user, "tablet")
        item_id = sync_state.add_basket_item(
            self.conn, self.user, "artist", "A", [other_device, self.device])
        item = self._item(sync_state.list_basket(self.conn, self.user), item_id)
        self.assertEqual(item["device_ids"], sorted([self.device, other_device]))


class BasketItemDevicesTests(unittest.TestCase):
    """#501: staging is per-device now -- an item can be linked to several
    devices (one basket_items row, several basket_item_devices links), and
    add_basket_item()'s own find-or-create merges new device_ids onto an
    existing row rather than creating a duplicate."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device_a, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.device_b, _ = sync_state.create_device(self.conn, self.user, "tablet")

    def _item(self, items: list[dict], item_id: int) -> dict:
        return next(i for i in items if i["id"] == item_id)

    def test_staging_the_same_target_for_a_second_device_merges_not_duplicates(self):
        id1 = sync_state.add_basket_item(self.conn, self.user, "artist", "A", [self.device_a])
        id2 = sync_state.add_basket_item(self.conn, self.user, "artist", "A", [self.device_b])
        self.assertEqual(id1, id2)
        items = sync_state.list_basket(self.conn, self.user)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["device_ids"], sorted([self.device_a, self.device_b]))

    def test_staging_for_the_same_device_twice_is_a_no_op(self):
        sync_state.add_basket_item(self.conn, self.user, "artist", "A", [self.device_a])
        sync_state.add_basket_item(self.conn, self.user, "artist", "A", [self.device_a])
        items = sync_state.list_basket(self.conn, self.user)
        self.assertEqual(items[0]["device_ids"], [self.device_a])

    def test_unstaging_one_of_two_devices_leaves_the_item_staged_for_the_other(self):
        item_id = sync_state.add_basket_item(
            self.conn, self.user, "artist", "A", [self.device_a, self.device_b])
        sync_state.unstage_basket_item_device(self.conn, self.user, item_id, self.device_a)
        items = sync_state.list_basket(self.conn, self.user)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["device_ids"], [self.device_b])

    def test_unstaging_the_last_device_deletes_the_item_entirely(self):
        item_id = sync_state.add_basket_item(self.conn, self.user, "artist", "A", [self.device_a])
        sync_state.unstage_basket_item_device(self.conn, self.user, item_id, self.device_a)
        self.assertEqual(sync_state.list_basket(self.conn, self.user), [])

    def test_unstaging_is_scoped_to_the_owning_user(self):
        other_user = _make_user(self.conn, "bob")
        item_id = sync_state.add_basket_item(self.conn, self.user, "artist", "A", [self.device_a])
        # A different user's id can't unstage someone else's item -- silently
        # a no-op (matches remove_basket_item's own ownership-scoped style),
        # not a crash or a cross-user mutation.
        sync_state.unstage_basket_item_device(self.conn, other_user, item_id, self.device_a)
        items = sync_state.list_basket(self.conn, self.user)
        self.assertEqual(items[0]["device_ids"], [self.device_a])

    def test_removing_the_whole_item_cascades_its_device_links(self):
        item_id = sync_state.add_basket_item(
            self.conn, self.user, "artist", "A", [self.device_a, self.device_b])
        sync_state.remove_basket_item(self.conn, self.user, item_id)
        links = self.conn.execute(
            "SELECT COUNT(*) AS n FROM basket_item_devices WHERE basket_item_id = ?", (item_id,)
        ).fetchone()["n"]
        self.assertEqual(links, 0)


class TransferDeviceTests(unittest.TestCase):
    """#440: "new device replaces old device" -- sync_state.transfer_device."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)

    def test_settings_are_copied_from_old_to_new(self):
        old, _ = sync_state.create_device(
            self.conn, self.user, "Old Phone", "phone", max_size_bytes=5_000_000,
            transcode_format="mp3_320", artist_images="full")
        self.conn.execute("UPDATE devices SET source_of_truth='device', autofit_percent=42 WHERE id=?", (old,))
        self.conn.commit()
        new, _ = sync_state.create_device(self.conn, self.user, "New Phone", "phone")

        sync_state.transfer_device(self.conn, old, new)

        row = self.conn.execute(
            "SELECT transcode_format, max_size_bytes, autofit_percent, artist_images, source_of_truth, name "
            "FROM devices WHERE id = ?", (new,)).fetchone()
        self.assertEqual(row["transcode_format"], "mp3_320")
        self.assertEqual(row["max_size_bytes"], 5_000_000)
        self.assertEqual(row["autofit_percent"], 42)
        self.assertEqual(row["artist_images"], "full")
        self.assertEqual(row["source_of_truth"], "device")
        # Identity (name) is the new device's own, never overwritten.
        self.assertEqual(row["name"], "New Phone")

    def test_by_default_transferred_downloads_land_as_pending_not_downloaded(self):
        # #442 review: the safe default. A device that gets told a track is
        # 'downloaded' when it actually holds nothing (the ordinary "my
        # watch broke, here's the replacement" case) would never re-fetch
        # it -- get_changes() only ever offers 'pending' rows for download
        # -- and Garmin has no self-correcting missing-tracks report to
        # notice and fix that. So the default has to assume the new device
        # is blank unless told otherwise.
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        _make_track(self.conn, "A", "H", "1", "a/1.flac")
        sel = sync_state.create_selection(self.conn, "artist", "A", self.user, [old])
        t1 = self.conn.execute(
            "SELECT track_id FROM device_track_state WHERE device_id = ?", (old,)).fetchone()["track_id"]
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded', bytes_on_device=1234 "
            "WHERE device_id=? AND track_id=?", (old, t1))
        self.conn.commit()

        sync_state.transfer_device(self.conn, old, new)  # assume_present defaults to False

        row = self.conn.execute(
            "SELECT status, bytes_on_device FROM device_track_state WHERE device_id=? AND track_id=?",
            (new, t1)).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertIsNone(row["bytes_on_device"])
        # Selections and settings still move over -- only the presence
        # claim is downgraded, nothing else about the transfer changes.
        linked = [r["device_id"] for r in self.conn.execute(
            "SELECT device_id FROM selection_devices WHERE selection_id = ?", (sel,))]
        self.assertEqual(linked, [new])

    def test_assume_present_true_carries_downloaded_status_over_when_formats_match(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        _make_track(self.conn, "A", "H", "1", "a/1.flac")
        # A selection covering the track, same as any real device_track_state
        # row would have -- recompute_device_state (transfer_device's final
        # step) prunes anything not required by a live selection, and this
        # selection moves to `new` along with everything else.
        sel = sync_state.create_selection(self.conn, "artist", "A", self.user, [old])
        t1 = self.conn.execute(
            "SELECT track_id FROM device_track_state WHERE device_id = ?", (old,)).fetchone()["track_id"]
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded', bytes_on_device=1234 "
            "WHERE device_id=? AND track_id=?", (old, t1))
        self.conn.commit()

        sync_state.transfer_device(self.conn, old, new, assume_present=True)

        row = self.conn.execute(
            "SELECT status, bytes_on_device FROM device_track_state WHERE device_id=? AND track_id=?",
            (new, t1)).fetchone()
        self.assertEqual(row["status"], "downloaded")
        self.assertEqual(row["bytes_on_device"], 1234)
        # And the selection itself moved over too.
        linked = [r["device_id"] for r in self.conn.execute(
            "SELECT device_id FROM selection_devices WHERE selection_id = ?", (sel,))]
        self.assertEqual(linked, [new])

    def test_new_devices_own_downloaded_rows_reset_to_pending_when_its_format_changes(self):
        # The new device already synced something under its OWN prior
        # format before the transfer ran. Once the transfer changes its
        # transcode_format to match the old device, that pre-existing
        # 'downloaded' row now names a file under the wrong extension --
        # same fix a plain PATCH format change already applies.
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone", transcode_format="mp3_320")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")  # originals
        t_own = _make_track(self.conn, "Own", "H", "1", "own/1.flac")
        # Covered by a selection of its own, still assigned to `new` after
        # the transfer -- otherwise recompute_device_state would prune it
        # for a reason unrelated to the format check this test targets.
        sync_state.create_selection(self.conn, "artist", "Own", self.user, [new])
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded', bytes_on_device=999 "
            "WHERE device_id=? AND track_id=?", (new, t_own))
        self.conn.commit()

        sync_state.transfer_device(self.conn, old, new)

        row = self.conn.execute(
            "SELECT status, bytes_on_device FROM device_track_state WHERE device_id=? AND track_id=?",
            (new, t_own)).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertIsNone(row["bytes_on_device"])

    def test_old_devices_track_state_overwrites_a_conflicting_row_on_the_new_device(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        _make_track(self.conn, "A", "H", "1", "a/1.flac")
        # Both devices already cover the same track (a real, if unusual,
        # setup -- e.g. it was manually assigned to both before the owner
        # decided one replaces the other); old's row must win over new's
        # pre-existing one, regardless of what assume_present then does to
        # the resulting status -- assume_present=True isolates that part of
        # this test from #442's separate default-downgrade behaviour.
        sync_state.create_selection(self.conn, "artist", "A", self.user, [old, new])
        t1 = self.conn.execute(
            "SELECT track_id FROM device_track_state WHERE device_id = ?", (old,)).fetchone()["track_id"]
        self.conn.execute(
            "UPDATE device_track_state SET status='downloaded' WHERE device_id=? AND track_id=?", (old, t1))
        self.conn.commit()

        sync_state.transfer_device(self.conn, old, new, assume_present=True)

        status = _status(self.conn, new, t1)
        self.assertEqual(status, "downloaded")

    def test_selections_move_from_old_device_to_new(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        _make_track(self.conn, "A", "H", "1", "a/1.flac")
        sel = sync_state.create_selection(self.conn, "artist", "A", self.user, [old])

        sync_state.transfer_device(self.conn, old, new)

        linked = [r["device_id"] for r in self.conn.execute(
            "SELECT device_id FROM selection_devices WHERE selection_id = ?", (sel,))]
        self.assertEqual(linked, [new])

    def _stage(self, device_ids, target="Album"):
        item = self.conn.execute(
            "INSERT INTO basket_items (user_id, type, target) VALUES (?, 'album', ?)",
            (self.user, target)).lastrowid
        for device_id in device_ids:
            self.conn.execute("INSERT INTO basket_item_devices (basket_item_id, device_id) "
                              "VALUES (?, ?)", (item, device_id))
        self.conn.commit()
        return item

    def _links(self, item):
        return sorted(r["device_id"] for r in self.conn.execute(
            "SELECT device_id FROM basket_item_devices WHERE basket_item_id = ?", (item,)))

    def test_a_basket_item_staged_for_the_old_device_is_staged_for_the_new_one(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        item = self._stage([old])
        sync_state.transfer_device(self.conn, old, new)
        self.assertEqual(self._links(item), [new])

    def test_a_basket_item_staged_for_both_devices_keeps_one_link(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        item = self._stage([old, new])
        sync_state.transfer_device(self.conn, old, new)
        self.assertEqual(self._links(item), [new])

    def test_a_selection_already_linked_to_both_devices_collapses_without_error(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        _make_track(self.conn, "A", "H", "1", "a/1.flac")
        sel = sync_state.create_selection(self.conn, "artist", "A", self.user, [old, new])

        sync_state.transfer_device(self.conn, old, new)  # must not raise (UNIQUE)

        linked = [r["device_id"] for r in self.conn.execute(
            "SELECT device_id FROM selection_devices WHERE selection_id = ?", (sel,))]
        self.assertEqual(linked, [new])

    def test_old_device_is_deleted(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")

        sync_state.transfer_device(self.conn, old, new)

        self.assertIsNone(self.conn.execute("SELECT id FROM devices WHERE id = ?", (old,)).fetchone())

    def _remember(self, user_id, mapping):
        self.conn.execute(
            "UPDATE users SET basket_last_destinations = ? WHERE id = ?",
            (json.dumps(mapping), user_id))
        self.conn.commit()

    def _remembered(self, user_id):
        raw = self.conn.execute(
            "SELECT basket_last_destinations FROM users WHERE id = ?",
            (user_id,)).fetchone()["basket_last_destinations"]
        return json.loads(raw) if raw else {}

    def test_remembered_destinations_follow_the_device_to_its_replacement(self):
        # The transfer is a swap, so the smart-default follows rather than
        # being forgotten -- the same treatment selection_devices gets. A
        # prune here would be correct but would silently reset a preference
        # the user never asked to lose.
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        self._remember(self.user, {"library": [old]})

        sync_state.transfer_device(self.conn, old, new)

        self.assertEqual(self._remembered(self.user), {"library": [new]})

    def test_the_remap_leaves_other_devices_in_the_list_alone(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        bystander, _ = sync_state.create_device(self.conn, self.user, "Tablet", "tablet")
        self._remember(self.user, {"library": [old, bystander], "suggestions": [bystander]})

        sync_state.transfer_device(self.conn, old, new)

        self.assertEqual(
            self._remembered(self.user),
            {"library": [new, bystander], "suggestions": [bystander]})

    def test_remembering_both_devices_collapses_to_one_entry(self):
        # Otherwise the replacement would appear twice in the same surface,
        # which renders as one checkbox but two ids on every subsequent send.
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        self._remember(self.user, {"library": [old, new]})

        sync_state.transfer_device(self.conn, old, new)

        self.assertEqual(self._remembered(self.user), {"library": [new]})

    def test_another_users_memory_of_the_transferred_device_is_remapped_too(self):
        # A delegate or admin can have remembered a device they do not own.
        other = _make_user(self.conn, "bob")
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        self._remember(other, {"library": [old]})

        sync_state.transfer_device(self.conn, old, new)

        self.assertEqual(self._remembered(other), {"library": [new]})

    def test_a_malformed_column_does_not_break_the_transfer(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old", "phone")
        new, _ = sync_state.create_device(self.conn, self.user, "New", "phone")
        self.conn.execute(
            "UPDATE users SET basket_last_destinations = ? WHERE id = ?",
            ("not json at all", self.user))
        self.conn.commit()

        sync_state.transfer_device(self.conn, old, new)

        self.assertIsNone(
            self.conn.execute("SELECT id FROM devices WHERE id = ?", (old,)).fetchone())

    def test_returns_a_summary(self):
        old, _ = sync_state.create_device(self.conn, self.user, "Old Watch", "watch")
        new, _ = sync_state.create_device(self.conn, self.user, "New Watch", "watch")
        t1 = _make_track(self.conn, "A", "H", "1", "a/1.flac")
        t2 = _make_track(self.conn, "A", "H", "2", "a/2.flac")
        for t in (t1, t2):
            self.conn.execute(
                "INSERT INTO device_track_state (device_id, track_id, status) VALUES (?, ?, 'downloaded')", (old, t))
        sync_state.create_selection(self.conn, "artist", "A", self.user, [old])
        self.conn.commit()

        summary = sync_state.transfer_device(self.conn, old, new)

        self.assertEqual(summary, {"old_device_name": "Old Watch", "tracks": 2, "selections": 1})


class IntegrationTokenTests(unittest.TestCase):
    """#446/#474: Bearer tokens for external integrations -- one credential
    now authenticates both the read-only routes and the rescan action (see
    db.py's integration_tokens comment for why the earlier
    api_tokens/action_tokens split was dropped in favour of gating who may
    call create_integration_token(), not which table a token lives in).
    Admin-only minting is enforced by the caller (main.py's
    api_integration_tokens, via require_admin()), not by this module --
    these functions themselves don't know or care who's an admin, same
    division of responsibility as every other sync_state function that
    trusts its caller to have checked authorization first."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn, "alice")
        self.other = _make_user(self.conn, "bob")

    def test_create_returns_an_id_and_a_raw_token(self):
        token_id, raw = sync_state.create_integration_token(self.conn, self.user, "Home Assistant")
        self.assertIsInstance(token_id, int)
        self.assertTrue(raw)

    def test_only_the_hash_is_stored_not_the_raw_token(self):
        _, raw = sync_state.create_integration_token(self.conn, self.user, "Home Assistant")
        row = self.conn.execute("SELECT token_hash FROM integration_tokens").fetchone()
        self.assertNotEqual(row["token_hash"], raw)
        self.assertEqual(row["token_hash"], sync_state.hash_token(raw))

    def test_authenticate_resolves_a_valid_token_to_its_owner(self):
        _, raw = sync_state.create_integration_token(self.conn, self.user, "Home Assistant")
        row = sync_state.authenticate_integration_token(self.conn, raw)
        assert row is not None
        self.assertEqual(row["owner_user_id"], self.user)

    def test_authenticate_rejects_an_unknown_token(self):
        self.assertIsNone(sync_state.authenticate_integration_token(self.conn, "not-a-real-token"))

    def test_authenticate_records_last_used_at(self):
        _, raw = sync_state.create_integration_token(self.conn, self.user, "Home Assistant")
        before = sync_state.authenticate_integration_token(self.conn, raw)
        assert before is not None
        self.assertIsNone(before["last_used_at"])

        after = sync_state.authenticate_integration_token(self.conn, raw)
        assert after is not None
        self.assertIsNotNone(after["last_used_at"])

    def test_list_scopes_to_the_owner_and_never_includes_the_hash(self):
        sync_state.create_integration_token(self.conn, self.user, "Home Assistant")
        sync_state.create_integration_token(self.conn, self.user, "Grafana")
        sync_state.create_integration_token(self.conn, self.other, "Someone else's token")

        rows = sync_state.list_integration_tokens(self.conn, self.user)

        self.assertEqual({r["name"] for r in rows}, {"Home Assistant", "Grafana"})
        self.assertNotIn("token_hash", rows[0].keys())

    def test_revoke_deletes_the_token_and_it_stops_authenticating(self):
        token_id, raw = sync_state.create_integration_token(self.conn, self.user, "Home Assistant")

        self.assertTrue(sync_state.revoke_integration_token(self.conn, self.user, token_id))

        self.assertIsNone(sync_state.authenticate_integration_token(self.conn, raw))
        self.assertEqual(sync_state.list_integration_tokens(self.conn, self.user), [])

    def test_revoke_returns_false_for_an_unknown_token_id(self):
        self.assertFalse(sync_state.revoke_integration_token(self.conn, self.user, 999999))

    def test_revoke_cannot_be_used_by_a_different_owner_to_delete_someone_elses_token(self):
        # The ownership check is IN the DELETE's WHERE clause, not a
        # separate lookup beforehand -- this pins that a caller can't
        # revoke another user's token by guessing its id.
        token_id, raw = sync_state.create_integration_token(self.conn, self.user, "Home Assistant")

        self.assertFalse(sync_state.revoke_integration_token(self.conn, self.other, token_id))

        self.assertIsNotNone(sync_state.authenticate_integration_token(self.conn, raw))


if __name__ == "__main__":
    unittest.main()
