#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Regression tests that _sync_one_playlist must set owner_user_id
for the two per-user sync paths (Roon profile, direct Tidal) and — the
easy way to silently break someone's privacy choice — must never touch
`shared` on re-sync, or every future sync would reset a user's own
"make this private" choice back to the shared default.

    python3 -m unittest test_playlist_sync -v      # from app/

Uses an in-memory sqlite DB built from db.SCHEMA + db._run_migrations()
(owner_user_id/shared are migration-added columns, not in the base
CREATE TABLE) — no Flask, no fixtures on disk. A minimal stub stands in
for a provider module (only get_playlist_tracks() is ever called by
_sync_one_playlist).
"""
import contextlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import credential_store
import db
import jobs
import playlist_sync
import selection_store
import source_health
import spotify_client
import sync_state
import tidal_client
import write_lock_guard


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(db.SCHEMA)
    db._run_migrations(conn)
    db._run_migration_step(conn, db._migrate_playlists_composite_key)  # #75 composite unique indexes
    db._run_migration_step(conn, db._migrate_subsonic_owners)  # Navidrome owners
    db._run_migration_step(conn, db._migrate_device_own_files)
    db._run_migration_step(conn, db._migrate_device_own_coverage)
    db._run_migration_step(conn, db._migrate_devices_player_profile)
    db._run_migration_step(conn, db._migrate_tracks_disc_total)
    db._run_migration_step(conn, db._migrate_playlist_given_owners)
    return conn


def _make_user(conn: sqlite3.Connection, username: str = "alice") -> int:
    cur = conn.execute("INSERT INTO users (username) VALUES (?)", (username,))
    conn.commit()
    return sync_state._new_id(cur)


class _StubProvider:
    """Only get_playlist_tracks() is called by _sync_one_playlist — real
    provider modules (roon_client, tidal_client) have a much wider surface
    this test has no need to stand in for."""

    def __init__(self, tracks):
        self._tracks = tracks

    def get_playlist_tracks(self, title, source_playlist_id=None, **_kwargs):
        return {"status": "ok", "tracks": self._tracks}


_ONE_TRACK = [{"position": 0, "artist": "Artist A", "title": "Song A", "album": None}]


class MissingArtistTests(unittest.TestCase):
    """A playlist file with only paths in it gives no artist: the folders'
    name is shown for one in the music root, and nothing else changes."""

    def _shown(self, path, artist=""):
        conn = _make_conn()
        playlist_sync._sync_one_playlist(conn, _StubProvider([
            {"position": 0, "artist": artist, "title": "01 Song", "album": None, "path": path}]), "filesystem", "Mix")
        self.kept = conn.execute("SELECT artist, title FROM unresolved_playlist_tracks").fetchone()
        return conn.execute("SELECT artist FROM playlist_tracks").fetchone()["artist"]

    def test_the_folders_artist_is_shown(self):
        self.assertEqual(self._shown("Cassia Wren/Hedgerow/01 Song.flac"), "Cassia Wren")

    def test_the_review_list_keeps_the_sources_own(self):
        self._shown("Cassia Wren/Hedgerow/01 Song.flac")
        self.assertEqual(tuple(self.kept), ("", "01 Song"))

    def test_the_sources_artist_wins(self):
        self.assertEqual(self._shown("Various/Hedgerow/01 Song.flac", artist="Cassia Wren"), "Cassia Wren")

    def test_a_folder_that_may_not_be_an_artist_is_not_shown_as_one(self):
        for path in ("/srv/music/Song.flac", "/music/Mixes/Song.flac", "D:/Music/Song.flac", "../Mixes/Song.flac",
                     "Mixes/Song.flac", "Soundtracks/Cassia Wren/Hedgerow/Song.flac", "", None):
            with self.subTest(path=path):
                self.assertEqual(self._shown(path), "")


class SyncOnePlaylistOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()
        self.user_id = _make_user(self.conn)
        self.provider = _StubProvider(_ONE_TRACK)

    def test_new_playlist_with_owner_is_stored_owned_and_private_by_default(self):
        # #496: an owned playlist starts private — the owner opts in to
        # share it, rather than the sync publishing it to the household
        # on their behalf.
        playlist_sync._sync_one_playlist(
            self.conn, self.provider, "roon", "My Mix", owner_user_id=self.user_id,
        )
        row = self.conn.execute(
            "SELECT owner_user_id, shared FROM playlists WHERE title = 'My Mix'"
        ).fetchone()
        self.assertEqual(row["owner_user_id"], self.user_id)
        self.assertEqual(row["shared"], 0)

    def test_new_playlist_without_owner_stays_unowned_and_shared(self):
        # Unowned (the household's single configured provider account's own
        # listing) is unaffected by #496 — it belongs to the household by
        # definition and stays shared=1.
        playlist_sync._sync_one_playlist(self.conn, self.provider, "subsonic", "Shared Mix")
        row = self.conn.execute(
            "SELECT owner_user_id, shared FROM playlists WHERE title = 'Shared Mix'"
        ).fetchone()
        self.assertIsNone(row["owner_user_id"])
        self.assertEqual(row["shared"], 1)

    def test_resync_never_resets_an_owners_privacy_choice(self):
        # First sync creates it private (shared=0 default, #496), the
        # owner explicitly shares it, then a normal re-sync must leave
        # that choice alone — the exact bug this issue would otherwise
        # reintroduce every single sync, just in the opposite direction
        # from before #496 (silently reverting a share back to private
        # instead of a privatize back to shared).
        playlist_sync._sync_one_playlist(
            self.conn, self.provider, "roon", "My Mix", owner_user_id=self.user_id,
        )
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'My Mix'").fetchone()["id"]
        self.conn.execute("UPDATE playlists SET shared = 1 WHERE id = ?", (playlist_id,))
        self.conn.commit()

        playlist_sync._sync_one_playlist(
            self.conn, self.provider, "roon", "My Mix", owner_user_id=self.user_id,
        )
        row = self.conn.execute("SELECT shared FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
        self.assertEqual(row["shared"], 1)

    def test_ownership_updates_on_resync_if_the_source_changes(self):
        # e.g. a Roon profile mapping gets removed — the next sync that
        # picks this title up via the primary (unowned) pass should
        # reflect that, same as source_provider already does.
        other_user = _make_user(self.conn, "bob")
        playlist_sync._sync_one_playlist(
            self.conn, self.provider, "roon", "My Mix", owner_user_id=self.user_id,
        )
        playlist_sync._sync_one_playlist(
            self.conn, self.provider, "roon", "My Mix", owner_user_id=other_user,
        )
        row = self.conn.execute("SELECT owner_user_id FROM playlists WHERE title = 'My Mix'").fetchone()
        self.assertEqual(row["owner_user_id"], other_user)

    def test_ownership_transfer_resets_shared_to_private_default(self):
        # #70/#496: owner A explicitly shares their playlist, then it's
        # reassigned to owner B on a later re-sync (profile mapping / Tidal
        # link changes hands). B must NOT silently inherit A's sharing
        # choice — `shared` resets to the same private default a freshly
        # owned playlist gets, so B gets a private playlist they can share
        # themselves if they want.
        other_user = _make_user(self.conn, "bob")
        playlist_sync._sync_one_playlist(
            self.conn, self.provider, "roon", "My Mix", owner_user_id=self.user_id,
        )
        pid = self.conn.execute("SELECT id FROM playlists WHERE title = 'My Mix'").fetchone()["id"]
        self.conn.execute("UPDATE playlists SET shared = 1 WHERE id = ?", (pid,))  # A explicitly shared it
        self.conn.commit()

        playlist_sync._sync_one_playlist(
            self.conn, self.provider, "roon", "My Mix", owner_user_id=other_user,
        )
        row = self.conn.execute("SELECT owner_user_id, shared FROM playlists WHERE id = ?", (pid,)).fetchone()
        self.assertEqual(row["owner_user_id"], other_user)
        self.assertEqual(row["shared"], 0)  # reset to private, not inherited as shared


class SyncOnePlaylistUnresolvedTracksTests(unittest.TestCase):
    """#200: _sync_one_playlist now resolves each track via identity.py
    (matching.py underneath, unchanged) and records anything it misses
    into unresolved_playlist_tracks for the review surface."""

    def setUp(self):
        self.conn = _make_conn()

    def test_matched_track_is_not_recorded_as_unresolved(self):
        self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
            "VALUES ('Artist A/Song A.flac', 'Artist A', '', 'Song A', 1, 0.0)"
        )
        self.conn.commit()
        provider = _StubProvider([{"position": 0, "artist": "Artist A", "title": "Song A", "album": None}])
        playlist_sync._sync_one_playlist(self.conn, provider, "roon", "Mix")
        rows = self.conn.execute("SELECT * FROM unresolved_playlist_tracks").fetchall()
        self.assertEqual(rows, [])

    def test_unmatched_track_is_recorded_as_unresolved(self):
        provider = _StubProvider(_ONE_TRACK)  # Artist A / Song A, no local track exists
        playlist_sync._sync_one_playlist(self.conn, provider, "roon", "Mix")
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        rows = sync_state.list_unresolved_playlist_tracks(self.conn, playlist_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["artist"], "Artist A")
        self.assertEqual(rows[0]["title"], "Song A")

    def test_excluded_flag_survives_a_resync_with_the_same_miss(self):
        provider = _StubProvider(_ONE_TRACK)
        playlist_sync._sync_one_playlist(self.conn, provider, "roon", "Mix")
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        row_id = sync_state.list_unresolved_playlist_tracks(self.conn, playlist_id)[0]["id"]
        sync_state.set_unresolved_playlist_tracks_excluded(self.conn, playlist_id, [row_id], True)

        playlist_sync._sync_one_playlist(self.conn, provider, "roon", "Mix")
        rows = sync_state.list_unresolved_playlist_tracks(self.conn, playlist_id)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["excluded"])

    def test_a_track_that_starts_matching_is_removed_from_the_review_list(self):
        provider = _StubProvider(_ONE_TRACK)
        playlist_sync._sync_one_playlist(self.conn, provider, "roon", "Mix")
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        self.assertEqual(len(sync_state.list_unresolved_playlist_tracks(self.conn, playlist_id)), 1)

        # The library gains a matching track before the next sync.
        self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
            "VALUES ('Artist A/Song A.flac', 'Artist A', '', 'Song A', 1, 0.0)"
        )
        self.conn.commit()
        playlist_sync._sync_one_playlist(self.conn, provider, "roon", "Mix")
        self.assertEqual(sync_state.list_unresolved_playlist_tracks(self.conn, playlist_id), [])


class SyncOnePlaylistMirrorTests(unittest.TestCase):
    """#285: _sync_one_playlist calls mirror.write_mirror once
    matched_track_id is fresh for every track. Mocked here (mirror.py's
    own real-filesystem behavior is covered by test_mirror.py) since this
    harness's in-memory conn isn't reachable via db.get_conn(), which
    mirror.write_mirror uses internally once past its mirror_enabled
    early-return — mocking keeps this test about the WIRING, not
    mirror.py's internals."""

    def setUp(self):
        self.conn = _make_conn()
        self.provider = _StubProvider(_ONE_TRACK)

    def test_write_mirror_is_called_with_the_new_playlists_id(self):
        with mock.patch.object(playlist_sync.mirror, "write_mirror") as write_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        write_mock.assert_called_once_with(self.conn, playlist_id)

    def test_write_mirror_is_called_on_every_sync_regardless_of_mirror_enabled(self):
        # write_mirror itself decides whether mirror_enabled=1 (it no-ops
        # otherwise) — _sync_one_playlist always calls it unconditionally,
        # same shape as record_unresolved_playlist_tracks above.
        with mock.patch.object(playlist_sync.mirror, "write_mirror") as write_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        self.assertEqual(write_mock.call_count, 2)


class SyncOnePlaylistMirrorSubsonicTests(unittest.TestCase):
    """#189: the second, independent sink — same wiring shape as
    SyncOnePlaylistMirrorTests above, mocked here for the same reason
    (mirror_subsonic.py's own behavior is covered by
    test_mirror_subsonic.py)."""

    def setUp(self):
        self.conn = _make_conn()
        self.provider = _StubProvider(_ONE_TRACK)

    def test_write_mirror_is_called_with_the_new_playlists_id(self):
        with mock.patch.object(playlist_sync.mirror_subsonic, "write_mirror") as write_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        write_mock.assert_called_once_with(self.conn, playlist_id, tag_index_cache=None)

    def test_write_mirror_is_called_on_every_sync_regardless_of_mirror_enabled(self):
        with mock.patch.object(playlist_sync.mirror_subsonic, "write_mirror") as write_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        self.assertEqual(write_mock.call_count, 2)

    def test_one_sinks_mock_does_not_suppress_the_other(self):
        # Both sinks are called from the same call site, unconditionally
        # -- mocking one must not accidentally swallow the other.
        with mock.patch.object(playlist_sync.mirror, "write_mirror") as fs_mock, \
             mock.patch.object(playlist_sync.mirror_subsonic, "write_mirror") as subsonic_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        fs_mock.assert_called_once()
        subsonic_mock.assert_called_once()


class SyncOnePlaylistMirrorJellyfinTests(unittest.TestCase):
    """#189: the third, independent sink — same wiring shape as
    SyncOnePlaylistMirrorSubsonicTests above, mocked here for the same
    reason (mirror_jellyfin.py's own behavior is covered by
    test_mirror_jellyfin.py)."""

    def setUp(self):
        self.conn = _make_conn()
        self.provider = _StubProvider(_ONE_TRACK)

    def test_write_mirror_is_called_with_the_new_playlists_id(self):
        with mock.patch.object(playlist_sync.mirror_jellyfin, "write_mirror") as write_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        write_mock.assert_called_once_with(self.conn, playlist_id, tag_index_cache=None)

    def test_write_mirror_is_called_on_every_sync_regardless_of_mirror_enabled(self):
        with mock.patch.object(playlist_sync.mirror_jellyfin, "write_mirror") as write_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        self.assertEqual(write_mock.call_count, 2)

    def test_none_of_the_four_sinks_mocks_suppresses_another(self):
        # All four sinks are called from the same call site,
        # unconditionally -- mocking any one must not accidentally
        # swallow the others.
        with mock.patch.object(playlist_sync.mirror, "write_mirror") as fs_mock, \
             mock.patch.object(playlist_sync.mirror_subsonic, "write_mirror") as subsonic_mock, \
             mock.patch.object(playlist_sync.mirror_jellyfin, "write_mirror") as jellyfin_mock, \
             mock.patch.object(playlist_sync.mirror_emby, "write_mirror") as emby_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        fs_mock.assert_called_once()
        subsonic_mock.assert_called_once()
        jellyfin_mock.assert_called_once()
        emby_mock.assert_called_once()


class SyncOnePlaylistMirrorEmbyTests(unittest.TestCase):
    """#189: the fourth and (per the RFC) final sink — same wiring shape as
    SyncOnePlaylistMirrorJellyfinTests above, mocked here for the same
    reason (mirror_emby.py's own behavior is covered by
    test_mirror_emby.py)."""

    def setUp(self):
        self.conn = _make_conn()
        self.provider = _StubProvider(_ONE_TRACK)

    def test_write_mirror_is_called_with_the_new_playlists_id(self):
        with mock.patch.object(playlist_sync.mirror_emby, "write_mirror") as write_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        write_mock.assert_called_once_with(self.conn, playlist_id, tag_index_cache=None)

    def test_write_mirror_is_called_on_every_sync_regardless_of_mirror_enabled(self):
        with mock.patch.object(playlist_sync.mirror_emby, "write_mirror") as write_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        self.assertEqual(write_mock.call_count, 2)


class SyncOnePlaylistLidarrRequestsTests(unittest.TestCase):
    """#494: not a mirror sink, but queued from the same shared call site
    right after the sinks above — same wiring-only shape (its own
    behavior is covered by test_lidarr_requests.py). Queued, not run: a run
    is a Lidarr round trip per album, and the playlist's transaction is
    still open here."""

    def setUp(self):
        self.conn = _make_conn()
        self.provider = _StubProvider(_ONE_TRACK)

    def test_requests_are_queued_with_the_new_playlists_id(self):
        with mock.patch.object(playlist_sync.lidarr_requests, "enqueue") as run_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        run_mock.assert_called_once_with(self.conn, playlist_id)

    def test_requests_are_queued_on_every_sync_regardless_of_enabled(self):
        with mock.patch.object(playlist_sync.lidarr_requests, "enqueue") as run_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        self.assertEqual(run_mock.call_count, 2)

    def test_none_of_the_five_calls_mocks_suppresses_another(self):
        with mock.patch.object(playlist_sync.mirror, "write_mirror") as fs_mock, \
             mock.patch.object(playlist_sync.mirror_subsonic, "write_mirror") as subsonic_mock, \
             mock.patch.object(playlist_sync.mirror_jellyfin, "write_mirror") as jellyfin_mock, \
             mock.patch.object(playlist_sync.mirror_emby, "write_mirror") as emby_mock, \
             mock.patch.object(playlist_sync.lidarr_requests, "enqueue") as lidarr_mock:
            playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Mix")
        fs_mock.assert_called_once()
        subsonic_mock.assert_called_once()
        jellyfin_mock.assert_called_once()
        emby_mock.assert_called_once()
        lidarr_mock.assert_called_once()


class StaleCleanupMirrorTests(unittest.TestCase):
    """#285: the stale-playlist cleanup in _sync_playlists deletes a
    removed playlist's mirror file (marker-checked, via mirror.py) BEFORE
    the row itself is deleted. Uses a temp-file DB, same as
    UpgradeSyncIntegrationTests above — sync_playlists() opens its own
    db.get_conn(), it doesn't accept one."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-mirror-cleanup-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        conn = db.get_conn()
        db.set_config(conn, "music_root", str(self._tmp / "no-such-music"))
        conn.commit()
        conn.close()

    def tearDown(self):
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    def test_one_run_hands_every_playlist_the_same_cache_per_sink(self):
        # One target index build per sink per run, not one per playlist:
        # every write in a run gets that sink's one dict, and no two sinks
        # share one.
        provider = _FullStubProvider(
            [{"id": "src1", "title": "Mix"}, {"id": "src2", "title": "Drive"}],
            [{"position": 0, "artist": "A", "title": "T", "path": None, "album": None}],
        )
        sinks = {
            playlist_sync.mirror_subsonic: "tag_index_cache",
            playlist_sync.mirror_jellyfin: "tag_index_cache",
            playlist_sync.mirror_emby: "tag_index_cache",
            playlist_sync.mirror_music_assistant: "index_cache",
            playlist_sync.mirror_plex: "index_cache",
        }
        with contextlib.ExitStack() as stack:
            mocks = {m: stack.enter_context(mock.patch.object(m, "write_mirror")) for m in sinks}
            playlist_sync.sync_playlists(provider, "subsonic")
        per_sink = []
        for module, keyword in sinks.items():
            caches = [c.kwargs[keyword] for c in mocks[module].call_args_list]
            with self.subTest(sink=module.__name__):
                self.assertEqual(len(caches), 2)
                self.assertIsInstance(caches[0], dict)
                self.assertIs(caches[0], caches[1])
            per_sink.append(id(caches[0]))
        self.assertEqual(len(set(per_sink)), len(sinks))

    def test_stale_removal_calls_delete_mirror_before_the_row_is_gone(self):
        provider = _FullStubProvider(
            [{"id": "src1", "title": "Mix"}],
            [{"position": 0, "artist": "A", "title": "T", "path": None, "album": None}],
        )
        playlist_sync.sync_playlists(provider, "subsonic")
        conn = db.get_conn()
        playlist_id = conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        conn.close()

        seen_row_still_present = []

        def _record(c, pid):
            row = c.execute("SELECT id FROM playlists WHERE id = ?", (pid,)).fetchone()
            seen_row_still_present.append(row is not None)

        # Second sync: the provider no longer lists "Mix" at all -> stale.
        gone_provider = _FullStubProvider([], [])
        with mock.patch.object(playlist_sync.mirror, "delete_mirror", side_effect=_record) as delete_mock:
            result = playlist_sync.sync_playlists(gone_provider, "subsonic")

        self.assertEqual(result["removed"], 1)
        delete_mock.assert_called_once_with(mock.ANY, playlist_id)
        self.assertEqual(seen_row_still_present, [True])
        conn = db.get_conn()
        self.assertIsNone(conn.execute("SELECT id FROM playlists WHERE id = ?", (playlist_id,)).fetchone())
        conn.close()

    def test_stale_removal_calls_delete_mirror_subsonic_before_the_row_is_gone(self):
        # #189: the second sink's cleanup gets the same BEFORE-the-row-goes
        # ordering guarantee as mirror.delete_mirror above.
        provider = _FullStubProvider(
            [{"id": "src1", "title": "Mix"}],
            [{"position": 0, "artist": "A", "title": "T", "path": None, "album": None}],
        )
        playlist_sync.sync_playlists(provider, "subsonic")
        conn = db.get_conn()
        playlist_id = conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        conn.close()

        seen_row_still_present = []

        def _record(c, pid):
            row = c.execute("SELECT id FROM playlists WHERE id = ?", (pid,)).fetchone()
            seen_row_still_present.append(row is not None)

        gone_provider = _FullStubProvider([], [])
        with mock.patch.object(playlist_sync.mirror_subsonic, "delete_mirror", side_effect=_record) as delete_mock:
            result = playlist_sync.sync_playlists(gone_provider, "subsonic")

        self.assertEqual(result["removed"], 1)
        delete_mock.assert_called_once_with(mock.ANY, playlist_id)
        self.assertEqual(seen_row_still_present, [True])

    def test_stale_removal_calls_delete_mirror_jellyfin_before_the_row_is_gone(self):
        # #189: the third sink's cleanup gets the same BEFORE-the-row-goes
        # ordering guarantee as mirror.delete_mirror above.
        provider = _FullStubProvider(
            [{"id": "src1", "title": "Mix"}],
            [{"position": 0, "artist": "A", "title": "T", "path": None, "album": None}],
        )
        playlist_sync.sync_playlists(provider, "subsonic")
        conn = db.get_conn()
        playlist_id = conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        conn.close()

        seen_row_still_present = []

        def _record(c, pid):
            row = c.execute("SELECT id FROM playlists WHERE id = ?", (pid,)).fetchone()
            seen_row_still_present.append(row is not None)

        gone_provider = _FullStubProvider([], [])
        with mock.patch.object(playlist_sync.mirror_jellyfin, "delete_mirror", side_effect=_record) as delete_mock:
            result = playlist_sync.sync_playlists(gone_provider, "subsonic")

        self.assertEqual(result["removed"], 1)
        delete_mock.assert_called_once_with(mock.ANY, playlist_id)
        self.assertEqual(seen_row_still_present, [True])

    def test_stale_removal_calls_delete_mirror_emby_before_the_row_is_gone(self):
        # #189: the fourth (and per the RFC, final) sink's cleanup gets the
        # same BEFORE-the-row-goes ordering guarantee as mirror.delete_mirror
        # above.
        provider = _FullStubProvider(
            [{"id": "src1", "title": "Mix"}],
            [{"position": 0, "artist": "A", "title": "T", "path": None, "album": None}],
        )
        playlist_sync.sync_playlists(provider, "subsonic")
        conn = db.get_conn()
        playlist_id = conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        conn.close()

        seen_row_still_present = []

        def _record(c, pid):
            row = c.execute("SELECT id FROM playlists WHERE id = ?", (pid,)).fetchone()
            seen_row_still_present.append(row is not None)

        gone_provider = _FullStubProvider([], [])
        with mock.patch.object(playlist_sync.mirror_emby, "delete_mirror", side_effect=_record) as delete_mock:
            result = playlist_sync.sync_playlists(gone_provider, "subsonic")

        self.assertEqual(result["removed"], 1)
        delete_mock.assert_called_once_with(mock.ANY, playlist_id)
        self.assertEqual(seen_row_still_present, [True])


def _make_track(conn: sqlite3.Connection, relative_path: str) -> int:
    cur = conn.execute(
        "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
        "VALUES (?, 'Artist', 'Album', 'Title', 1000, 0)",
        (relative_path,),
    )
    conn.commit()
    return sync_state._new_id(cur)


def _make_playlist_with_tracks(conn: sqlite3.Connection, title: str, source_provider: str | None, track_ids) -> int:
    cur = conn.execute(
        "INSERT INTO playlists (title, source_provider, last_synced_at) VALUES (?, ?, datetime('now'))",
        (title, source_provider),
    )
    playlist_id = sync_state._new_id(cur)
    for i, track_id in enumerate(track_ids):
        conn.execute(
            "INSERT INTO playlist_tracks (playlist_id, position, artist, title, matched_track_id) "
            "VALUES (?, ?, 'Artist', 'Title', ?)",
            (playlist_id, i, track_id),
        )
    conn.commit()
    return playlist_id


class InferRoonPlaylistOriginsTests(unittest.TestCase):
    """#26: Roon's own API can't tell a native playlist from a
    Tidal-imported one — this diffs resolved track sets instead of
    relying on title at all. See _infer_playlist_origins()'s own
    docstring for the actual scope this lands at (different-titled pairs
    only, not the literal #23 same-title-on-Roon's-own-side case, which
    this title-keyed sync model can't represent as two rows in the first
    place) — test_same_title_roon_and_tidal_entries_cannot_both_exist
    below documents that limitation directly."""

    def setUp(self):
        self.conn = _make_conn()
        self.tracks = [_make_track(self.conn, f"artist/album/{i:02d}.flac") for i in range(10)]

    def _rows(self):
        return {r["title"]: r for r in self.conn.execute(
            "SELECT id, title, inferred_origin_provider, golden_source_id FROM playlists")}

    def _ma(self, title, source_id):
        pid = _make_playlist_with_tracks(self.conn, title, "music_assistant", self.tracks[0:5])
        self.conn.execute("UPDATE playlists SET source_playlist_id = ? WHERE id = ?", (source_id, pid))
        return pid

    def _tidal(self, title, source_id, tracks=None):
        pid = _make_playlist_with_tracks(self.conn, title, "tidal", self.tracks[0:5] if tracks is None else tracks)
        self.conn.execute("UPDATE playlists SET source_playlist_id = ? WHERE id = ?", (source_id, pid))
        return pid

    def test_a_music_assistant_copy_links_by_the_services_own_id(self):
        golden = self._tidal("Renamed on Tidal", "tid-1", self.tracks[5:10])
        self._ma("Road Trip", "12")
        playlist_sync._infer_playlist_origins(self.conn, {"12": [("tidal", "tid-1")]})
        row = self._rows()["Road Trip"]
        self.assertEqual((row["inferred_origin_provider"], row["golden_source_id"]), ("tidal", golden))

    def test_a_music_assistant_playlist_with_no_source_is_not_matched_by_title_or_tracks(self):
        self._tidal("Road Trip", "tid-1")
        self._ma("Road Trip", "12")
        playlist_sync._infer_playlist_origins(self.conn, {"12": []})
        rows = self.conn.execute(
            "SELECT golden_source_id FROM playlists WHERE source_provider = 'music_assistant'").fetchall()
        self.assertEqual([r["golden_source_id"] for r in rows], [None])

    def test_two_music_assistant_rows_can_share_one_golden_copy(self):
        golden = self._tidal("T", "tid-1")
        self._ma("Under one account", "12")
        self._ma("Under the other", "13")
        playlist_sync._infer_playlist_origins(self.conn, {"12": [("tidal", "tid-1")], "13": [("tidal", "tid-1")]})
        rows = self._rows()
        self.assertEqual({rows["Under one account"]["golden_source_id"], rows["Under the other"]["golden_source_id"]},
                         {golden})

    def test_a_source_not_synced_directly_links_nothing(self):
        self._tidal("Another", "tid-2")
        self._ma("Road Trip", "12")
        playlist_sync._infer_playlist_origins(self.conn, {"12": [("tidal", "nobody-synced-this")]})
        self.assertIsNone(self._rows()["Road Trip"]["golden_source_id"])

    def test_with_no_listing_a_music_assistant_link_survives(self):
        golden = self._tidal("T", "tid-1")
        self._ma("Road Trip", "12")
        playlist_sync._infer_playlist_origins(self.conn, {"12": [("tidal", "tid-1")]})
        playlist_sync._infer_playlist_origins(self.conn, None)
        self.assertEqual(self._rows()["Road Trip"]["golden_source_id"], golden)

    def test_a_link_goes_when_the_source_does(self):
        self._tidal("T", "tid-1")
        self._ma("Road Trip", "12")
        playlist_sync._infer_playlist_origins(self.conn, {"12": [("tidal", "tid-1")]})
        playlist_sync._infer_playlist_origins(self.conn, {"12": []})
        self.assertIsNone(self._rows()["Road Trip"]["golden_source_id"])

    def test_a_listing_gives_each_rows_sources_and_none_without_one(self):
        self.assertEqual(playlist_sync._ma_sources(
            {"status": "ok", "playlists": [{"id": "12", "source_ids": [("tidal", "a")]}]}), {"12": [("tidal", "a")]})
        self.assertIsNone(playlist_sync._ma_sources({"status": "error"}))
        self.assertIsNone(playlist_sync._ma_sources({"status": "skipped"}))

    def test_substantial_overlap_marks_roon_playlist_as_tidal_origin(self):
        _make_playlist_with_tracks(self.conn, "Roon Party", "roon", self.tracks[0:5])
        _make_playlist_with_tracks(self.conn, "My Tidal Mix", "tidal", self.tracks[0:5])
        playlist_sync._infer_playlist_origins(self.conn)
        row = self.conn.execute(
            "SELECT inferred_origin_provider FROM playlists WHERE title = 'Roon Party'"
        ).fetchone()
        self.assertEqual(row["inferred_origin_provider"], "tidal")

    def test_overlap_marks_roon_playlist_as_spotify_origin(self):
        # #147: the inference now attributes any directly-linked provider,
        # not just Tidal.
        roon_id = _make_playlist_with_tracks(self.conn, "Roon Party", "roon", self.tracks[0:5])
        sp_id = _make_playlist_with_tracks(self.conn, "My Spotify Mix", "spotify", self.tracks[0:5])
        playlist_sync._infer_playlist_origins(self.conn)
        row = self.conn.execute(
            "SELECT inferred_origin_provider, golden_source_id FROM playlists WHERE id = ?",
            (roon_id,)).fetchone()
        self.assertEqual(row["inferred_origin_provider"], "spotify")
        self.assertEqual(row["golden_source_id"], sp_id)  # #81 link to the matched row

    def test_best_overlap_wins_across_two_providers(self):
        # #147 tie-break: Roon [0..5) overlaps a Tidal row at 3/5 (0.6, the
        # floor) and a Spotify row at 5/5 — the higher ratio (Spotify) wins.
        roon_id = _make_playlist_with_tracks(self.conn, "Roon Party", "roon", self.tracks[0:5])
        _make_playlist_with_tracks(self.conn, "Tidal Party", "tidal", self.tracks[0:3] + self.tracks[7:9])
        _make_playlist_with_tracks(self.conn, "Spotify Party", "spotify", self.tracks[0:5])
        playlist_sync._infer_playlist_origins(self.conn)
        row = self.conn.execute(
            "SELECT inferred_origin_provider FROM playlists WHERE id = ?", (roon_id,)).fetchone()
        self.assertEqual(row["inferred_origin_provider"], "spotify")

    def test_no_overlap_leaves_it_unset(self):
        _make_playlist_with_tracks(self.conn, "Roon Party", "roon", self.tracks[0:5])
        _make_playlist_with_tracks(self.conn, "My Tidal Mix", "tidal", self.tracks[5:10])
        playlist_sync._infer_playlist_origins(self.conn)
        row = self.conn.execute(
            "SELECT inferred_origin_provider FROM playlists WHERE title = 'Roon Party'"
        ).fetchone()
        self.assertIsNone(row["inferred_origin_provider"])

    def test_small_overlap_below_threshold_is_not_a_match(self):
        # 2 shared tracks out of 5 — below both the absolute (3) and
        # ratio (0.6) thresholds; two unrelated playlists sharing a
        # couple of generic/popular tracks shouldn't read as "imported".
        _make_playlist_with_tracks(self.conn, "Roon Party", "roon", self.tracks[0:5])
        _make_playlist_with_tracks(self.conn, "My Tidal Mix", "tidal", self.tracks[3:5] + self.tracks[5:8])
        playlist_sync._infer_playlist_origins(self.conn)
        row = self.conn.execute(
            "SELECT inferred_origin_provider FROM playlists WHERE title = 'Roon Party'"
        ).fetchone()
        self.assertIsNone(row["inferred_origin_provider"])

    def test_title_is_never_consulted_two_differently_titled_roon_rows(self):
        # NOT the literal #23 "two Roon playlists both named 'Party'"
        # scenario — that can't be represented as two rows at all here
        # (playlists.title is UNIQUE, and every provider client in this
        # codebase, e.g. roon_client.get_playlist_tracks(title), is
        # title-keyed, so two same-titled entries from any source
        # collapse into one row before this function ever runs — see
        # this function's own docstring). What this actually proves: the
        # comparison is purely track-based, with title having zero
        # influence on the result — two Roon rows with different,
        # unrelated titles, only one of which actually matches the
        # linked Tidal playlist's tracks.
        native_id = _make_playlist_with_tracks(self.conn, "Roon Only Mix", "roon", self.tracks[5:9])
        imported_id = _make_playlist_with_tracks(self.conn, "Some Roon Title", "roon", self.tracks[0:5])
        _make_playlist_with_tracks(self.conn, "My Tidal Party", "tidal", self.tracks[0:5])
        playlist_sync._infer_playlist_origins(self.conn)
        native_row = self.conn.execute(
            "SELECT inferred_origin_provider FROM playlists WHERE id = ?", (native_id,)
        ).fetchone()
        imported_row = self.conn.execute(
            "SELECT inferred_origin_provider FROM playlists WHERE id = ?", (imported_id,)
        ).fetchone()
        self.assertIsNone(native_row["inferred_origin_provider"])
        self.assertEqual(imported_row["inferred_origin_provider"], "tidal")

    def test_same_title_roon_and_tidal_entries_now_coexist(self):
        # #75 reversed the old limitation this test used to document: a Roon
        # "Party" and a Tidal "Party" now coexist as two separate rows
        # (different source_provider => different composite key), instead of
        # the second overwriting the first. So the inference DOES have two
        # rows to compare when the titles match across providers.
        provider = _StubProvider(_ONE_TRACK)
        playlist_sync._sync_one_playlist(self.conn, provider, "roon", "Party")
        playlist_sync._sync_one_playlist(self.conn, provider, "tidal", "Party")
        rows = {r["source_provider"] for r in self.conn.execute(
            "SELECT source_provider FROM playlists WHERE title = 'Party'")}
        self.assertEqual(rows, {"roon", "tidal"})

    def test_small_tidal_playlist_fully_inside_a_large_roon_playlist_is_not_a_match(self):
        # The min()-denominator bug flagged in review: a small Tidal
        # playlist whose tracks are a subset of a much larger Roon
        # playlist isn't evidence the *large* Roon playlist was
        # "imported from" the small one — most of the large playlist's
        # own tracks are unexplained by it. Ratio must be normalized by
        # the Roon side specifically, not min(roon, tidal).
        roon_id = _make_playlist_with_tracks(self.conn, "Roon Everything", "roon", self.tracks)  # 10 tracks
        _make_playlist_with_tracks(self.conn, "Tidal Faves", "tidal", self.tracks[0:3])  # fully contained
        playlist_sync._infer_playlist_origins(self.conn)
        row = self.conn.execute(
            "SELECT inferred_origin_provider FROM playlists WHERE id = ?", (roon_id,)
        ).fetchone()
        self.assertIsNone(row["inferred_origin_provider"])

    def test_recompute_clears_a_stale_inference(self):
        # e.g. Tidal got disconnected since the last sync, or the
        # playlist's tracks genuinely diverged — a prior match must not
        # linger forever.
        roon_id = _make_playlist_with_tracks(self.conn, "Roon Party", "roon", self.tracks[0:5])
        self.conn.execute(
            "UPDATE playlists SET inferred_origin_provider = 'tidal' WHERE id = ?", (roon_id,)
        )
        self.conn.commit()
        playlist_sync._infer_playlist_origins(self.conn)
        row = self.conn.execute(
            "SELECT inferred_origin_provider FROM playlists WHERE id = ?", (roon_id,)
        ).fetchone()
        self.assertIsNone(row["inferred_origin_provider"])

    def test_no_tidal_playlists_is_a_clean_no_op(self):
        _make_playlist_with_tracks(self.conn, "Roon Party", "roon", self.tracks[0:5])
        playlist_sync._infer_playlist_origins(self.conn)  # must not raise
        row = self.conn.execute(
            "SELECT inferred_origin_provider FROM playlists WHERE title = 'Roon Party'"
        ).fetchone()
        self.assertIsNone(row["inferred_origin_provider"])

    # --- #81 golden-source link (golden_source_id) ---

    def test_track_overlap_records_golden_source_id(self):
        roon_id = _make_playlist_with_tracks(self.conn, "Roon Mix", "roon", self.tracks[0:5])
        tidal_id = _make_playlist_with_tracks(self.conn, "Tidal Mix", "tidal", self.tracks[0:5])
        playlist_sync._infer_playlist_origins(self.conn)
        self.assertEqual(
            self.conn.execute("SELECT golden_source_id FROM playlists WHERE id=?", (roon_id,)).fetchone()[0],
            tidal_id)

    def test_exact_title_match_links_even_with_no_track_data(self):
        # #81: title alone is strong evidence — a Roon "Party" and a Tidal
        # "Party" with no locally-resolved tracks still link (nothing to
        # contradict the title).
        roon_id = _make_playlist_with_tracks(self.conn, "Party", "roon", [])
        tidal_id = _make_playlist_with_tracks(self.conn, "Party", "tidal", [])
        playlist_sync._infer_playlist_origins(self.conn)
        self.assertEqual(
            self.conn.execute("SELECT golden_source_id FROM playlists WHERE id=?", (roon_id,)).fetchone()[0],
            tidal_id)

    def test_same_title_but_contradicting_tracks_is_not_linked(self):
        # Two genuinely different playlists that merely share a name (#23):
        # both have enough resolved tracks to judge, and they don't overlap
        # → NOT the same playlist, no golden link.
        roon_id = _make_playlist_with_tracks(self.conn, "Party", "roon", self.tracks[0:5])
        _make_playlist_with_tracks(self.conn, "Party", "tidal", self.tracks[5:10])
        playlist_sync._infer_playlist_origins(self.conn)
        row = self.conn.execute(
            "SELECT golden_source_id, inferred_origin_provider FROM playlists WHERE id=?", (roon_id,)).fetchone()
        self.assertIsNone(row["golden_source_id"])
        self.assertIsNone(row["inferred_origin_provider"])

    def test_tidal_only_playlist_leaves_no_golden_link_anywhere(self):
        # A Tidal-only playlist (no Roon counterpart) must not cause any
        # Roon row to be linked to it — the correctness crux (#81): it stays
        # private, never surfaced via a golden badge.
        roon_id = _make_playlist_with_tracks(self.conn, "Roon Only", "roon", self.tracks[0:5])
        _make_playlist_with_tracks(self.conn, "Private Tidal", "tidal", self.tracks[5:10])
        playlist_sync._infer_playlist_origins(self.conn)
        self.assertIsNone(
            self.conn.execute("SELECT golden_source_id FROM playlists WHERE id=?", (roon_id,)).fetchone()[0])

    def test_golden_link_cleared_when_tidal_row_disconnects(self):
        roon_id = _make_playlist_with_tracks(self.conn, "Mix", "roon", self.tracks[0:5])
        tidal_id = _make_playlist_with_tracks(self.conn, "Mix", "tidal", self.tracks[0:5])
        playlist_sync._infer_playlist_origins(self.conn)
        self.assertEqual(
            self.conn.execute("SELECT golden_source_id FROM playlists WHERE id=?", (roon_id,)).fetchone()[0],
            tidal_id)
        # Tidal disconnected → its row gone; recompute clears the stale link.
        self.conn.execute("DELETE FROM playlists WHERE id=?", (tidal_id,))
        self.conn.commit()
        playlist_sync._infer_playlist_origins(self.conn)
        self.assertIsNone(
            self.conn.execute("SELECT golden_source_id FROM playlists WHERE id=?", (roon_id,)).fetchone()[0])


class CompositeKeyUpsertTests(unittest.TestCase):
    """#75: _sync_one_playlist keys on (source_provider, source_playlist_id)
    for id-exposing providers, (source_provider, title) for Roon."""

    def setUp(self):
        self.conn = _make_conn()
        self.provider = _StubProvider(_ONE_TRACK)

    def _count(self, where: str, params) -> int:
        return self.conn.execute(f"SELECT COUNT(*) AS n FROM playlists WHERE {where}", params).fetchone()["n"]

    def test_two_same_titled_id_provider_playlists_coexist(self):
        # Two Subsonic playlists both named "Party", distinct ids — the
        # exact same-provider collision that used to collapse to one row.
        playlist_sync._sync_one_playlist(self.conn, self.provider, "subsonic", "Party", source_playlist_id="id1")
        playlist_sync._sync_one_playlist(self.conn, self.provider, "subsonic", "Party", source_playlist_id="id2")
        ids = {r["source_playlist_id"] for r in self.conn.execute(
            "SELECT source_playlist_id FROM playlists WHERE source_provider='subsonic' AND title='Party'")}
        self.assertEqual(ids, {"id1", "id2"})

    def test_legacy_null_id_row_is_adopted_in_place_on_first_upgrade_sync(self):
        # #85: a pre-#75 row has source_playlist_id NULL (ids were never
        # stored). The first post-upgrade sync must ADOPT it (same row id,
        # id stamped on), not insert a new row + strand the old one — which
        # would revoke its selections and reset its shared flag downstream.
        cur = self.conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id, shared) "
            "VALUES ('Legacy', 'subsonic', NULL, NULL, 0)")  # NULL id, marked private
        legacy_id = playlist_sync.sync_state._new_id(cur)
        self.conn.commit()

        playlist_sync._sync_one_playlist(
            self.conn, self.provider, "subsonic", "Legacy", source_playlist_id="realid")

        rows = self.conn.execute(
            "SELECT id, source_playlist_id, shared FROM playlists WHERE source_provider='subsonic'").fetchall()
        self.assertEqual(len(rows), 1)                      # adopted, not duplicated
        self.assertEqual(rows[0]["id"], legacy_id)          # SAME row id — selections/ownership survive
        self.assertEqual(rows[0]["source_playlist_id"], "realid")  # id now stamped on
        self.assertEqual(rows[0]["shared"], 0)              # private choice preserved

    def test_legacy_owned_private_tidal_row_keeps_privacy_on_adoption(self):
        # The privacy-sensitive #85 case: a Tidal playlist is *owned* and
        # can be genuinely private. Adopting it under the same owner must
        # not trip the #70 owner-change shared-reset — the private flag has
        # to survive the upgrade.
        owner = _make_user(self.conn, "owner")
        cur = self.conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id, shared) "
            "VALUES ('My Mix', 'tidal', NULL, ?, 0)", (owner,))
        legacy_id = playlist_sync.sync_state._new_id(cur)
        self.conn.commit()

        playlist_sync._sync_one_playlist(
            self.conn, self.provider, "tidal", "My Mix", source_playlist_id="tid1", owner_user_id=owner)

        row = self.conn.execute(
            "SELECT id, source_playlist_id, owner_user_id, shared FROM playlists WHERE source_provider='tidal'"
        ).fetchone()
        self.assertEqual(row["id"], legacy_id)
        self.assertEqual(row["source_playlist_id"], "tid1")
        self.assertEqual(row["owner_user_id"], owner)
        self.assertEqual(row["shared"], 0)  # still private — not reset

    def test_same_id_resyncs_the_same_row(self):
        playlist_sync._sync_one_playlist(self.conn, self.provider, "subsonic", "Party", source_playlist_id="id1")
        playlist_sync._sync_one_playlist(self.conn, self.provider, "subsonic", "Party", source_playlist_id="id1")
        self.assertEqual(self._count("source_provider='subsonic' AND source_playlist_id='id1'", ()), 1)

    def test_id_keyed_rename_updates_title_in_place(self):
        # Provider renamed the playlist but kept its id — the title follows
        # the id, no orphan second row (a real win over title-keying).
        playlist_sync._sync_one_playlist(self.conn, self.provider, "subsonic", "Old Name", source_playlist_id="id1")
        pid = self.conn.execute("SELECT id FROM playlists WHERE source_playlist_id='id1'").fetchone()["id"]
        playlist_sync._sync_one_playlist(self.conn, self.provider, "subsonic", "New Name", source_playlist_id="id1")
        rows = self.conn.execute("SELECT id, title FROM playlists WHERE source_provider='subsonic'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], pid)          # same row, id preserved
        self.assertEqual(rows[0]["title"], "New Name")

    def test_roon_two_same_title_still_collapse(self):
        # Roon has no stable id, so it stays title-keyed and two same-titled
        # Roon playlists still collapse — the honest #75 limitation.
        playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Party")
        playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Party")
        self.assertEqual(self._count("source_provider='roon' AND title='Party'", ()), 1)

    def test_cross_provider_same_title_coexists(self):
        playlist_sync._sync_one_playlist(self.conn, self.provider, "roon", "Party")
        playlist_sync._sync_one_playlist(self.conn, self.provider, "subsonic", "Party", source_playlist_id="s1")
        self.assertEqual(self._count("title='Party'", ()), 2)


class CompositeKeyMigrationTests(unittest.TestCase):
    """#75: _migrate_playlists_composite_key rebuilds a pre-#75 playlists
    table (global title UNIQUE, no source_playlist_id) into the new shape
    without losing data or renumbering ids."""

    def _old_shape_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        # The exact pre-#75 shape: title UNIQUE, migration columns present,
        # no source_playlist_id, plus the FK'd children that reference it.
        conn.executescript(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT);"
            "CREATE TABLE playlists (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT UNIQUE NOT NULL,"
            " source_provider TEXT, owner_user_id INTEGER, shared INTEGER NOT NULL DEFAULT 1,"
            " inferred_origin_provider TEXT, last_synced_at TEXT);"
            "CREATE TABLE playlist_tracks (id INTEGER PRIMARY KEY, "
            " playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE, position INT);"
            "CREATE TABLE selections (id INTEGER PRIMARY KEY, type TEXT, target TEXT, created_by_user_id INTEGER);"
        )
        conn.execute("INSERT INTO playlists (id, title, source_provider, shared) VALUES (5, 'Party', 'roon', 0)")
        conn.execute("INSERT INTO playlists (id, title, source_provider, shared) VALUES (9, 'Chill', 'subsonic', 1)")
        conn.execute("INSERT INTO playlist_tracks (playlist_id, position) VALUES (5, 0)")
        conn.execute("INSERT INTO selections (type, target, created_by_user_id) VALUES ('playlist', '9', 1)")
        # _run_migrations adds all newer columns before the rebuild runs.
        conn.execute("ALTER TABLE playlists ADD COLUMN source_playlist_id TEXT")
        conn.execute("ALTER TABLE playlists ADD COLUMN golden_source_id INTEGER "
                     "REFERENCES playlists(id) ON DELETE SET NULL")
        conn.commit()
        return conn

    def test_rebuild_drops_unique_preserves_ids_and_children(self):
        conn = self._old_shape_conn()
        self.assertIn("UNIQUE", conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='playlists'").fetchone()["sql"].upper())

        db._run_migration_step(conn, db._migrate_playlists_composite_key)

        # UNIQUE gone; ids + shared preserved exactly.
        self.assertNotIn("UNIQUE", conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='playlists'").fetchone()["sql"].upper())
        rows = {r["id"]: (r["title"], r["shared"]) for r in conn.execute("SELECT id, title, shared FROM playlists")}
        self.assertEqual(rows, {5: ("Party", 0), 9: ("Chill", 1)})
        # FK child + id-as-string selection target still point at the right ids.
        self.assertEqual(conn.execute("SELECT playlist_id FROM playlist_tracks").fetchone()["playlist_id"], 5)
        self.assertEqual(conn.execute("SELECT target FROM selections").fetchone()["target"], "9")

    def test_rebuild_is_idempotent(self):
        conn = self._old_shape_conn()
        db._run_migration_step(conn, db._migrate_playlists_composite_key)
        db._run_migration_step(conn, db._migrate_playlists_composite_key)  # second run must be a clean no-op
        self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM playlists").fetchone()["n"], 2)

    def test_composite_uniqueness_is_enforced_after_migration(self):
        conn = self._old_shape_conn()
        db._run_migration_step(conn, db._migrate_playlists_composite_key)
        # (source_provider, title) unique for id-NULL (Roon) rows.
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO playlists (title, source_provider, source_playlist_id) VALUES ('Party','roon',NULL)")

    def test_survives_preexisting_fk_orphans(self):
        # Regression: a real DB can carry a stray orphan (a playlist_tracks
        # row whose playlist_id no longer exists, or an unrelated dangling
        # FK). The migration must NOT abort on those — it preserves ids, so
        # it can't create new orphans, and bricking startup over cruft it
        # didn't cause would be a nasty upgrade failure. (An earlier draft's
        # global PRAGMA foreign_key_check did exactly that against the dev DB.)
        conn = self._old_shape_conn()
        conn.execute("PRAGMA foreign_keys=OFF")  # how orphans arise in reality
        conn.execute("INSERT INTO playlist_tracks (playlist_id, position) VALUES (999, 0)")  # orphan
        conn.commit()
        conn.execute("PRAGMA foreign_keys=ON")
        db._run_migration_step(conn, db._migrate_playlists_composite_key)  # must not raise
        # Real rows still intact; the orphan is left as-is (not this
        # migration's job to clean up), same as before.
        self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM playlists").fetchone()["n"], 2)
        self.assertEqual(
            conn.execute("SELECT playlist_id FROM playlist_tracks WHERE playlist_id=5").fetchone()["playlist_id"], 5)


class _FullStubProvider:
    """Also implements list_playlists() (unlike _StubProvider), so it can
    drive the real sync_playlists() loop end to end."""

    def __init__(self, playlists, tracks):
        self._playlists = playlists  # [{"id", "title"}, ...]
        self._tracks = tracks

    def list_playlists(self):
        return {"status": "ok", "playlists": self._playlists}

    def get_playlist_tracks(self, title, source_playlist_id=None, **_kwargs):
        return {"status": "ok", "tracks": self._tracks}


class UpgradeSyncIntegrationTests(unittest.TestCase):
    """#85 end to end: the FULL sync_playlists() run (including its
    stale-row cleanup) must not revoke a legacy id-provider playlist's
    selection or reset its privacy on the first post-upgrade sync. Uses a
    temp-file DB because sync_playlists() opens its own db.get_conn()."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-upgrade-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        # Point the filesystem provider at a nonexistent root so its merge
        # is a clean no-op (not_paired) and doesn't interfere.
        conn = db.get_conn()
        db.set_config(conn, "music_root", str(self._tmp / "no-such-music"))
        conn.commit()
        conn.close()

    def tearDown(self):
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    def test_first_post_upgrade_sync_keeps_selection_and_private_flag(self):
        conn = db.get_conn()
        user_id = _make_user(conn, "alice")
        device_id, _tok = sync_state.create_device(conn, user_id, "phone")
        track_id = _make_track(conn, "artist/a.flac")
        # A legacy Subsonic playlist: source_playlist_id NULL (pre-#75),
        # marked private, with a track and a device selection attached.
        cur = conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, shared, last_synced_at) "
            "VALUES ('Legacy', 'subsonic', NULL, 0, datetime('now'))")
        legacy_pid = sync_state._new_id(cur)
        conn.execute(
            "INSERT INTO playlist_tracks (playlist_id, position, artist, title, matched_track_id) "
            "VALUES (?, 0, 'A', 'T', ?)", (legacy_pid, track_id))
        conn.commit()
        sel_id = sync_state.create_selection(conn, "playlist", str(legacy_pid), user_id, [device_id])
        conn.close()

        provider = _FullStubProvider(
            [{"id": "realid", "title": "Legacy"}],
            [{"position": 0, "artist": "A", "title": "T", "path": None, "album": None}])
        result = playlist_sync.sync_playlists(provider, "subsonic")

        self.assertEqual(result["removed"], 0)  # nothing stale-deleted
        conn = db.get_conn()
        try:
            rows = conn.execute(
                "SELECT id, source_playlist_id, shared FROM playlists WHERE source_provider='subsonic'").fetchall()
            self.assertEqual(len(rows), 1)                        # adopted, not duplicated
            self.assertEqual(rows[0]["id"], legacy_pid)           # same row
            self.assertEqual(rows[0]["source_playlist_id"], "realid")
            self.assertEqual(rows[0]["shared"], 0)                # privacy preserved
            # the selection was NOT revoked
            self.assertIsNotNone(conn.execute("SELECT 1 FROM selections WHERE id=?", (sel_id,)).fetchone())
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM selection_devices WHERE selection_id=? AND device_id=?",
                (sel_id, device_id)).fetchone())
        finally:
            conn.close()

    def test_ghost_reclaimed_by_a_real_sync_but_selected_ghost_survives(self):
        # #93 end to end: a full sync_playlists() run reclaims an orphaned
        # NULL-source_provider ghost the provider stale-scan can't see, while a
        # ghost still backing a selection is preserved (its selection intact).
        conn = db.get_conn()
        user_id = _make_user(conn, "alice")
        device_id, _tok = sync_state.create_device(conn, user_id, "phone")
        orphan = _make_playlist_with_tracks(conn, "Orphan", None, [])
        selected = _make_playlist_with_tracks(conn, "Selected", None, [])
        sel_id = sync_state.create_selection(conn, "playlist", str(selected), user_id, [device_id])
        conn.commit()
        conn.close()

        result = playlist_sync.sync_playlists(_FullStubProvider([], []), "subsonic")
        self.assertEqual(result["removed"], 1)  # only the orphaned ghost

        conn = db.get_conn()
        try:
            self.assertIsNone(conn.execute("SELECT 1 FROM playlists WHERE id=?", (orphan,)).fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM playlists WHERE id=?", (selected,)).fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM selections WHERE id=?", (sel_id,)).fetchone())
        finally:
            conn.close()


class GhostPlaylistCleanupTests(unittest.TestCase):
    """#93: _cleanup_ghost_playlists() reclaims legacy NULL-source_provider
    rows the provider stale-scan can't see — but selection-safe (#85): a ghost
    still backing a playlist selection is preserved, never revoked."""

    def setUp(self):
        self.conn = _make_conn()

    def tearDown(self):
        self.conn.close()

    def _row_exists(self, pid):
        return self.conn.execute("SELECT 1 FROM playlists WHERE id=?", (pid,)).fetchone() is not None

    def test_orphaned_ghost_is_removed(self):
        tid = _make_track(self.conn, "artist/a.flac")
        ghost = _make_playlist_with_tracks(self.conn, "Ghost", None, [tid])
        removed = playlist_sync._cleanup_ghost_playlists(self.conn)
        self.assertEqual(removed, 1)
        self.assertFalse(self._row_exists(ghost))
        # playlist_tracks cascade-deleted with it
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM playlist_tracks WHERE playlist_id=?", (ghost,)).fetchone())

    def test_ghost_backing_a_selection_is_preserved(self):
        user_id = _make_user(self.conn, "alice")
        device_id, _tok = sync_state.create_device(self.conn, user_id, "phone")
        tid = _make_track(self.conn, "artist/a.flac")
        ghost = _make_playlist_with_tracks(self.conn, "Ghost", None, [tid])
        sel_id = sync_state.create_selection(self.conn, "playlist", str(ghost), user_id, [device_id])
        removed = playlist_sync._cleanup_ghost_playlists(self.conn)
        self.assertEqual(removed, 0)
        self.assertTrue(self._row_exists(ghost))                      # row kept
        self.assertIsNotNone(self.conn.execute(                        # selection NOT revoked
            "SELECT 1 FROM selections WHERE id=?", (sel_id,)).fetchone())
        self.assertIsNotNone(self.conn.execute(
            "SELECT 1 FROM playlist_tracks WHERE playlist_id=?", (ghost,)).fetchone())

    def test_provider_backed_rows_are_untouched(self):
        keep = _make_playlist_with_tracks(self.conn, "Real", "subsonic", [])
        removed = playlist_sync._cleanup_ghost_playlists(self.conn)
        self.assertEqual(removed, 0)
        self.assertTrue(self._row_exists(keep))

    def test_mixed_only_orphaned_ghosts_go(self):
        user_id = _make_user(self.conn, "alice")
        device_id, _tok = sync_state.create_device(self.conn, user_id, "phone")
        orphan = _make_playlist_with_tracks(self.conn, "Orphan", None, [])
        selected = _make_playlist_with_tracks(self.conn, "Selected", None, [])
        sync_state.create_selection(self.conn, "playlist", str(selected), user_id, [device_id])
        real = _make_playlist_with_tracks(self.conn, "Real", "roon", [])
        removed = playlist_sync._cleanup_ghost_playlists(self.conn)
        self.assertEqual(removed, 1)
        self.assertFalse(self._row_exists(orphan))
        self.assertTrue(self._row_exists(selected))
        self.assertTrue(self._row_exists(real))


class TidalPerOwnerCleanupTests(unittest.TestCase):
    """#71: the stale-cleanup pass filters Tidal rows by owner_user_id, so
    one linked user's failed fetch only protects THAT user's rows — other
    users' successfully-synced Tidal playlists are still cleaned on the same
    run (replacing #67's all-or-nothing tidal_all_ok gate). Full-run test
    against a temp-file DB, real cleanup pass, mocked tidal_client."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-tidal71-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        conn = db.get_conn()
        db.set_config(conn, "music_root", str(self._tmp / "no-such-music"))
        db.set_config(conn, "tidal_client_id", "cid")
        db.set_config(conn, "tidal_client_secret", "csecret")
        conn.commit()
        conn.close()

    def tearDown(self):
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    def _seed_tidal_row(self, conn, title, src_id, owner_id):
        cur = conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id, last_synced_at) "
            "VALUES (?, 'tidal', ?, ?, datetime('now'))", (title, src_id, owner_id))
        return sync_state._new_id(cur)

    def test_failed_users_rows_survive_while_healthy_users_stale_rows_are_cleaned(self):
        from unittest import mock

        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        bob = _make_user(conn, "bob")
        conn.execute("UPDATE users SET tidal_refresh_token='alice-rt', tidal_user_id='alice-tid' WHERE id=?", (alice,))
        conn.execute("UPDATE users SET tidal_refresh_token='bob-rt', tidal_user_id='bob-tid' WHERE id=?", (bob,))
        # Both users have a pre-existing Tidal playlist that will NOT be
        # relisted this run — so both are "stale" candidates.
        alice_pid = self._seed_tidal_row(conn, "Alice Old", "a-old", alice)
        bob_pid = self._seed_tidal_row(conn, "Bob Old", "b-old", bob)
        conn.commit()
        conn.close()

        def fake_refresh(client_id, client_secret, refresh_token):
            if refresh_token == "alice-rt":
                raise tidal_client.TidalTransientError("network down")
            return ("bob-access", "bob-rt")

        def fake_list(access_token):
            # Bob's fetch succeeds but lists nothing — his old row is
            # genuinely stale this run.
            return {"status": "ok", "playlists": []}

        provider = _FullStubProvider([], [])
        with mock.patch.object(tidal_client, "refresh_access_token", side_effect=fake_refresh), \
                mock.patch.object(tidal_client, "list_playlists", side_effect=fake_list):
            result = playlist_sync.sync_playlists(provider, "subsonic")

        self.assertEqual(result["removed"], 1)  # only Bob's stale row
        conn = db.get_conn()
        try:
            # Alice's row survives — her fetch failed, so its absence from
            # this run's listing is not evidence it's gone.
            self.assertIsNotNone(
                conn.execute("SELECT 1 FROM playlists WHERE id=?", (alice_pid,)).fetchone())
            # Bob's row is cleaned — his fetch succeeded and didn't relist it.
            self.assertIsNone(
                conn.execute("SELECT 1 FROM playlists WHERE id=?", (bob_pid,)).fetchone())
        finally:
            conn.close()

    def _run(self, **patches):
        from unittest import mock

        provider = _FullStubProvider([], [])
        active = [mock.patch.object(tidal_client, name, **spec) for name, spec in patches.items()]
        for patch in active:
            patch.start()
            self.addCleanup(patch.stop)
        with self.assertLogs("playlist_sync", level="WARNING") as logs:
            result = playlist_sync.sync_playlists(provider, "subsonic")
        return result, "\n".join(logs.output)

    def _linked(self):
        conn = db.get_conn()
        user = _make_user(conn, "alice")
        conn.execute("UPDATE users SET tidal_refresh_token='alice-rt', tidal_user_id='alice-tid' WHERE id=?", (user,))
        conn.commit()
        conn.close()
        return user

    def test_a_refresh_that_fails_says_so_in_the_result_and_the_log(self):
        user = self._linked()
        result, logged = self._run(
            refresh_access_token={"side_effect": tidal_client.TidalTransientError("network down")})
        self.assertEqual(result["source_failures"],
                         [{"provider": "tidal", "user_id": user, "reason": "network down"}])
        self.assertIn("network down", logged)
        self.assertNotIn("alice-rt", logged)

    def test_a_listing_that_fails_says_why(self):
        self._linked()
        result, _ = self._run(
            refresh_access_token={"return_value": ("access", "alice-rt")},
            list_playlists={"return_value": {"status": "error", "reason": "http_403"}})
        self.assertEqual(result["source_failures"][0]["reason"], "http_403")

    def test_playlists_that_cant_be_read_are_counted(self):
        self._linked()
        result, logged = self._run(
            refresh_access_token={"return_value": ("access", "alice-rt")},
            list_playlists={"return_value": {"status": "ok", "playlists": [
                {"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]}},
            get_playlist_tracks={"return_value": {"status": "error", "reason": "rate_limited"}})
        self.assertEqual(result["source_failures"][0]["reason"], "2 of 2 playlists not read")
        self.assertIn("rate_limited", logged)

    def _health(self):
        conn = db.get_conn()
        try:
            return {(r["kind"], r["provider"]): r for r in source_health.rows(conn)}
        finally:
            conn.close()

    def test_each_source_tried_is_recorded_in_source_health(self):
        self._linked()
        self._run(
            refresh_access_token={"return_value": ("access", "alice-rt")},
            list_playlists={"return_value": {"status": "error", "reason": "http_404"}})
        health = self._health()
        tidal = health[(source_health.LINKED_ACCOUNT, "tidal")]
        self.assertEqual((tidal["runs"], tidal["reason"], tidal["account"]), (1, "http_404", "alice"))
        library = health[(source_health.LIBRARY_SOURCE, "subsonic")]
        self.assertEqual(library["runs"], 0)
        self.assertIsNotNone(library["last_success_at"])

    def test_a_tidal_account_that_reads_is_recorded_as_ok(self):
        self._linked()
        from unittest import mock
        with mock.patch.object(tidal_client, "refresh_access_token", return_value=("a", "alice-rt")), \
                mock.patch.object(tidal_client, "list_playlists", return_value={"status": "ok", "playlists": []}):
            playlist_sync.sync_playlists(_FullStubProvider([], []), "subsonic")
        self.assertEqual(self._health()[(source_health.LINKED_ACCOUNT, "tidal")]["runs"], 0)

    def _sync_with(self, provider, provider_id, patches):
        from unittest import mock
        with contextlib.ExitStack() as stack:
            for target, name, kwargs in patches:
                stack.enter_context(mock.patch.object(target, name, **kwargs))
            playlist_sync.sync_playlists(provider, provider_id)

    def test_a_library_source_that_fails_is_recorded_with_its_reason(self):
        self._sync_with(_FailingPrimaryProvider(), "subsonic", [])
        library = self._health()[(source_health.LIBRARY_SOURCE, "subsonic")]
        self.assertEqual((library["runs"], library["reason"]), (1, "not_paired"))

    def test_each_member_listing_that_fails_is_recorded(self):
        from playlist_sync import emby_client, jellyfin_client, roon_client
        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        conn.execute("UPDATE users SET roon_profile = 'Alice', jellyfin_user_id = 'jf-a', "
                     "emby_user_id = 'em-a' WHERE id = ?", (alice,))
        conn.commit()
        conn.close()
        ok = {"status": "ok", "playlists": []}

        def listing(**kwargs):
            # The library's own listing answers; the member's doesn't.
            return {"status": "error", "reason": "profile_not_found"} if kwargs else ok

        for client, provider_id in ((roon_client, "roon"), (jellyfin_client, "jellyfin"), (emby_client, "emby")):
            with self.subTest(provider_id):
                self._sync_with(client, provider_id, [(client, "list_playlists", {"side_effect": listing})])
                member = self._health()[(source_health.MEMBER_LISTING, provider_id)]
                self.assertEqual((member["runs"], member["reason"], member["account"]),
                                 (1, "profile_not_found", "alice"))
                self.assertEqual(self._health()[(source_health.LIBRARY_SOURCE, provider_id)]["runs"], 0)

    def test_a_public_link_that_fails_is_recorded(self):
        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        conn.execute("INSERT INTO playlist_subscriptions (owner_user_id, provider, external_id, url, title) "
                     "VALUES (?, 'ytmusic', 'PLx', 'https://music.example/playlist?list=PLx', 'Road trip mix')",
                     (alice,))
        conn.commit()
        conn.close()
        self._sync_with(_FullStubProvider([], []), "subsonic", [
            (playlist_sync, "sync_one_subscription",
             {"return_value": {"status": "unavailable", "title": "Road trip mix", "tracks": 0, "matched": 0}})])
        link = self._health()[(source_health.PUBLIC_LINK, "ytmusic")]
        self.assertEqual((link["runs"], link["reason"], link["account"]), (1, "unavailable", "Road trip mix"))

    def test_music_assistant_not_set_up_records_nothing_for_it(self):
        self._sync_with(_FullStubProvider([], []), "subsonic", [
            (playlist_sync.music_assistant_client, "list_playlists",
             {"return_value": {"status": "error", "reason": "not_paired"}})])
        self.assertNotIn((source_health.LIBRARY_SOURCE, "music_assistant"), self._health())

    def test_music_assistant_set_up_and_failing_is_recorded(self):
        conn = db.get_conn()
        db.set_config(conn, "music_assistant_url", "http://ma.example:8095")
        conn.commit()
        conn.close()
        self._sync_with(_FullStubProvider([], []), "subsonic", [
            (playlist_sync.music_assistant_client, "list_playlists",
             {"return_value": {"status": "error", "reason": "not_paired"}})])
        self.assertEqual(self._health()[(source_health.LIBRARY_SOURCE, "music_assistant")]["runs"], 1)

    def test_a_cancelled_sync_records_nothing(self):
        self._linked()
        from unittest import mock

        def cancel(_count):
            raise jobs.JobCancelled("cancelled")

        with mock.patch.object(tidal_client, "refresh_access_token", return_value=("a", "alice-rt")), \
                mock.patch.object(tidal_client, "list_playlists", return_value={"status": "error", "reason": "x"}), \
                self.assertRaises(jobs.JobCancelled):
            playlist_sync.sync_playlists(_FullStubProvider([{"id": "p", "title": "P"}], []), "subsonic",
                                         report=cancel)
        self.assertEqual(self._health(), {})

    def _ma_sync(self, playlists):
        from unittest import mock
        tracks = {"status": "ok", "tracks": []}
        with mock.patch.object(playlist_sync.music_assistant_client, "list_playlists",
                               return_value={"status": "ok", "playlists": playlists}), \
                mock.patch.object(playlist_sync.music_assistant_client, "get_playlist_tracks", return_value=tracks):
            playlist_sync.sync_playlists(playlist_sync.music_assistant_client, "music_assistant")

    def _ma_rows(self):
        conn = db.get_conn()
        try:
            return {r["source_playlist_id"]: r for r in conn.execute(
                "SELECT * FROM playlists WHERE source_provider = 'music_assistant'")}
        finally:
            conn.close()

    def test_a_mapped_accounts_playlists_become_its_members_and_private(self):
        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        bob = _make_user(conn, "bob")
        conn.execute("INSERT INTO ma_account_owners (instance_id, user_id) VALUES ('tidal--a1', ?)", (alice,))
        conn.commit()
        conn.close()
        lists = [{"id": "1", "title": "Alice faves", "source_ids": [], "accounts": ["tidal--a1"]},
                 {"id": "2", "title": "Both follow", "source_ids": [], "accounts": ["tidal--a1", "tidal--b2"]},
                 {"id": "3", "title": "Bob's", "source_ids": [], "accounts": ["tidal--b2"]},
                 {"id": "4", "title": "Made in MA", "source_ids": [], "accounts": []}]
        self._ma_sync(lists)
        rows = self._ma_rows()
        self.assertEqual((rows["1"]["owner_user_id"], rows["1"]["shared"]), (alice, 0))
        for unowned in ("2", "3", "4"):
            self.assertIsNone(rows[unowned]["owner_user_id"], unowned)

    def test_an_extra_music_assistant_source_gives_owners_too(self):
        # Music Assistant beside another library source, not as the source itself.
        from unittest import mock
        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        conn.execute("INSERT INTO ma_account_owners (instance_id, user_id) VALUES ('tidal--a1', ?)", (alice,))
        db.set_config(conn, "music_assistant_url", "http://ma.example:8095")
        conn.commit()
        conn.close()
        lists = {"status": "ok", "playlists": [
            {"id": "1", "title": "Alice faves", "source_ids": [], "accounts": ["tidal--a1"]}]}
        with mock.patch.object(playlist_sync.music_assistant_client, "list_playlists", return_value=lists), \
                mock.patch.object(playlist_sync.music_assistant_client, "get_playlist_tracks",
                                  return_value={"status": "ok", "tracks": []}):
            playlist_sync.sync_playlists(_FullStubProvider([], []), "subsonic")
        self.assertEqual(self._ma_rows()["1"]["owner_user_id"], alice)

    def test_mapping_an_account_later_revokes_other_members_selections(self):
        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        bob = _make_user(conn, "bob")
        conn.close()
        lists = [{"id": "1", "title": "Alice faves", "source_ids": [], "accounts": ["tidal--a1"]}]
        self._ma_sync(lists)  # everyone's at first: bob selects it for his phone
        conn = db.get_conn()
        pid = self._ma_rows()["1"]["id"]
        device, _ = sync_state.create_device(conn, bob, "bob-phone")
        sel = conn.execute("INSERT INTO selections (type, target, created_by_user_id) VALUES ('playlist', ?, ?)",
                           (str(pid), bob)).lastrowid
        conn.execute("INSERT INTO selection_devices (selection_id, device_id) VALUES (?, ?)", (sel, device))
        own = conn.execute("INSERT INTO selections (type, target, created_by_user_id) VALUES ('playlist', ?, ?)",
                           (str(pid), alice)).lastrowid
        conn.execute("INSERT INTO ma_account_owners (instance_id, user_id) VALUES ('tidal--a1', ?)", (alice,))
        conn.commit()
        conn.close()
        self._ma_sync(lists)
        conn = db.get_conn()
        try:
            left = {r[0] for r in conn.execute("SELECT id FROM selections WHERE type = 'playlist'")}
        finally:
            conn.close()
        self.assertEqual(left, {own}, "bob's selection goes, alice's stays")
        self.assertEqual(self._ma_rows()["1"]["owner_user_id"], alice)

    def test_a_rejected_token_is_a_failure_too(self):
        self._linked()
        result, _ = self._run(refresh_access_token={"side_effect": tidal_client.TidalAuthError("no")})
        self.assertEqual(result["source_failures"][0]["reason"], "token_rejected")

    def test_a_sync_with_music_assistant_active_links_its_copies(self):
        from unittest import mock

        user = self._linked()
        ma_list = {"status": "ok", "playlists": [{"id": "12", "title": "Copy", "source_ids": [("tidal", "tid-1")]}]}
        tracks = {"status": "ok", "tracks": []}
        with mock.patch.object(tidal_client, "refresh_access_token", return_value=("a", "alice-rt")), \
                mock.patch.object(tidal_client, "list_playlists",
                                  return_value={"status": "ok", "playlists": [{"id": "tid-1", "title": "Original"}]}), \
                mock.patch.object(tidal_client, "get_playlist_tracks", return_value=tracks), \
                mock.patch.object(playlist_sync.music_assistant_client, "list_playlists", return_value=ma_list), \
                mock.patch.object(playlist_sync.music_assistant_client, "get_playlist_tracks", return_value=tracks):
            playlist_sync.sync_playlists(playlist_sync.music_assistant_client, "music_assistant")
        conn = db.get_conn()
        try:
            rows = {r["source_provider"]: r for r in conn.execute("SELECT * FROM playlists")}
        finally:
            conn.close()
        self.assertEqual(rows["music_assistant"]["golden_source_id"], rows["tidal"]["id"])
        self.assertEqual(rows["tidal"]["owner_user_id"], user)

    def test_a_healthy_sync_has_no_failures(self):
        from unittest import mock

        self._linked()
        with mock.patch.object(tidal_client, "refresh_access_token", return_value=("a", "alice-rt")), \
                mock.patch.object(tidal_client, "list_playlists", return_value={"status": "ok", "playlists": []}):
            result = playlist_sync.sync_playlists(_FullStubProvider([], []), "subsonic")
        self.assertNotIn("source_failures", result)

    def test_a_viewer_sees_only_their_own_failure_and_an_admin_all(self):
        from unittest import mock

        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        bob = _make_user(conn, "bob")
        conn.commit()
        last = {"status": "ok", "source_failures": [
            {"provider": "tidal", "user_id": alice, "reason": "x"},
            {"provider": "spotify", "user_id": bob, "reason": "y"}]}
        with mock.patch.object(playlist_sync, "sync_status",
                               side_effect=lambda: {"running": False, "last_result": json.loads(json.dumps(last))}):
            mine = playlist_sync.sync_status_for(conn, alice, False)["last_result"]["source_failures"]
            everyone = playlist_sync.sync_status_for(conn, bob, True)["last_result"]["source_failures"]
        conn.close()
        self.assertEqual([(f["provider"], f["username"]) for f in mine], [("tidal", "alice")])
        self.assertEqual(len(everyone), 2)

    def test_auth_revocation_protects_that_users_rows_too(self):
        from unittest import mock

        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        conn.execute("UPDATE users SET tidal_refresh_token='alice-rt', tidal_user_id='alice-tid' WHERE id=?", (alice,))
        alice_pid = self._seed_tidal_row(conn, "Alice Old", "a-old", alice)
        conn.commit()
        conn.close()

        def fake_refresh(client_id, client_secret, refresh_token):
            raise tidal_client.TidalAuthError("revoked")

        provider = _FullStubProvider([], [])
        with mock.patch.object(tidal_client, "refresh_access_token", side_effect=fake_refresh):
            result = playlist_sync.sync_playlists(provider, "subsonic")

        self.assertEqual(result["removed"], 0)  # revoked != gone; row protected
        conn = db.get_conn()
        try:
            self.assertIsNotNone(
                conn.execute("SELECT 1 FROM playlists WHERE id=?", (alice_pid,)).fetchone())
            # The stale link was cleared so the UI prompts a reconnect.
            self.assertIsNone(
                conn.execute("SELECT tidal_refresh_token FROM users WHERE id=?", (alice,)).fetchone()[0])
        finally:
            conn.close()

    def test_shares_get_this_passs_tokens_and_no_second_refresh(self):
        from unittest import mock

        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        bob = _make_user(conn, "bob")
        carol = _make_user(conn, "carol")
        for uid, name in ((alice, "alice"), (bob, "bob"), (carol, "carol")):
            conn.execute("UPDATE users SET tidal_refresh_token = ?, tidal_user_id = ?, tidal_scopes = 'x' "
                         "WHERE id = ?", (f"{name}-rt", f"{name}-tid", uid))
        conn.commit()
        conn.close()

        def fake_refresh(client_id, client_secret, refresh_token):
            if refresh_token == "carol-rt":
                raise tidal_client.TidalTransientError("network down")
            return (refresh_token.replace("-rt", "-access"), refresh_token)

        provider = _FullStubProvider([], [])
        with mock.patch.object(tidal_client, "refresh_access_token", side_effect=fake_refresh) as refresh, \
                mock.patch.object(tidal_client, "list_playlists", return_value={"status": "ok", "playlists": []}), \
                mock.patch.object(playlist_sync.tidal_shares, "sync_all") as sync_all:
            playlist_sync.sync_playlists(provider, "subsonic")
        self.assertEqual(refresh.call_count, 3)            # once per linked user, never again for shares
        sync_all.assert_called_once()
        self.assertEqual(sync_all.call_args.args[1], {alice: "alice-access", bob: "bob-access"})

    def test_an_auth_revocation_also_drops_the_recorded_scopes(self):
        from unittest import mock

        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        conn.execute("UPDATE users SET tidal_refresh_token = 'rt', tidal_user_id = 't', "
                     "tidal_scopes = 'playlists.write' WHERE id = ?", (alice,))
        conn.commit()
        conn.close()
        with mock.patch.object(tidal_client, "refresh_access_token",
                               side_effect=tidal_client.TidalAuthError("revoked")):
            playlist_sync.sync_playlists(_FullStubProvider([], []), "subsonic")
        conn = db.get_conn()
        try:
            self.assertIsNone(conn.execute("SELECT tidal_scopes FROM users WHERE id = ?", (alice,)).fetchone()[0])
            self.assertIsNotNone(conn.execute("SELECT tidal_link_rejected_at FROM users WHERE id = ?",
                                              (alice,)).fetchone()[0], "the refusal is remembered")
        finally:
            conn.close()


class RulePlaylistSyncTests(unittest.TestCase):
    """Rule playlists are refreshed by every playlist sync, and its stale
    cleanup never takes one for a playlist the source stopped listing."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-rule-"))
        self._prev = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        self.addCleanup(self._restore)

    def _restore(self):
        db.DB_PATH, db.DATA_DIR = self._prev
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_the_sync_refreshes_rule_playlists_and_keeps_them(self):
        conn = db.get_conn()
        t = conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime, year) "
                         "VALUES ('A/a.flac', 'A', 'B', 'T', 1, 0, 1999)").lastrowid
        pid = conn.execute(
            "INSERT INTO playlists (title, source_provider, shared, rule) VALUES ('Rule', 'rule', 0, ?)",
            ('{"match": "all", "conditions": [{"field": "year", "op": "is", "value": 1999}]}',)).lastrowid
        conn.commit()
        conn.close()
        playlist_sync.sync_playlists(_FullStubProvider([], []), "subsonic")
        conn = db.get_conn()
        try:
            self.assertIsNotNone(conn.execute("SELECT 1 FROM playlists WHERE id = ?", (pid,)).fetchone())
            self.assertEqual([r[0] for r in conn.execute(
                "SELECT matched_track_id FROM playlist_tracks WHERE playlist_id = ?", (pid,))], [t])
        finally:
            conn.close()


class _FailingPrimaryProvider:
    """A primary provider whose listing fails (e.g. not paired yet after a
    restart) — used to prove the independent secondary merges still run (#128)."""

    def list_playlists(self):
        return {"status": "error", "reason": "not_paired"}

    def get_playlist_tracks(self, title, source_playlist_id=None, **_kwargs):
        return {"status": "error", "reason": "not_paired"}


class PrimaryListingFailureTests(unittest.TestCase):
    """#128: a primary-provider listing failure must not short-circuit the
    independent secondary merges (Tidal here), nor delete the primary's own
    existing playlists (they weren't authoritatively re-listed). Full run
    against a temp-file DB, mocked tidal_client."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-128-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        conn = db.get_conn()
        db.set_config(conn, "music_root", str(self._tmp / "no-such-music"))
        db.set_config(conn, "tidal_client_id", "cid")
        db.set_config(conn, "tidal_client_secret", "csecret")
        conn.commit()
        conn.close()

    def tearDown(self):
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    def test_primary_failure_still_syncs_tidal_and_preserves_primary_rows(self):
        from unittest import mock

        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        conn.execute("UPDATE users SET tidal_refresh_token='alice-rt', tidal_user_id='alice-tid' WHERE id=?", (alice,))
        # A pre-existing playlist from the (now-failing) primary provider.
        cur = conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, last_synced_at) "
            "VALUES ('Primary Old', 'subsonic', 's-old', datetime('now'))")
        subsonic_pid = sync_state._new_id(cur)
        conn.commit()
        conn.close()

        def fake_refresh(cid, csecret, rt):
            return ("alice-access", "alice-rt")

        def fake_list(access_token):
            return {"status": "ok", "playlists": [{"id": "t-1", "title": "Alice Tidal"}]}

        def fake_tracks(title, source_playlist_id=None, **_kwargs):
            return {"status": "ok", "tracks": [
                {"position": 0, "artist": "The Cardigans", "title": "Lovefool", "album": None}]}

        provider = _FailingPrimaryProvider()
        with mock.patch.object(tidal_client, "refresh_access_token", side_effect=fake_refresh), \
                mock.patch.object(tidal_client, "list_playlists", side_effect=fake_list), \
                mock.patch.object(tidal_client, "get_playlist_tracks", side_effect=fake_tracks):
            result = playlist_sync.sync_playlists(provider, "subsonic")

        # Partial result: overall ok, Tidal synced, primary failure surfaced.
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["playlists"], 1)          # the Tidal one
        self.assertEqual(result["primary_status"], "error")
        self.assertEqual(result["primary_provider"], "subsonic")
        self.assertEqual(result["primary_error"], "not_paired")
        self.assertEqual(result["removed"], 0)            # primary rows untouched

        conn = db.get_conn()
        try:
            # Tidal playlist actually landed despite the primary failing.
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM playlists WHERE source_provider='tidal' AND title='Alice Tidal'"
            ).fetchone())
            # The primary provider's pre-existing row was NOT deleted — we
            # couldn't list it, so its absence isn't evidence it's gone.
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM playlists WHERE id=?", (subsonic_pid,)).fetchone())
        finally:
            conn.close()

    def test_primary_success_omits_the_partial_result_fields(self):
        # The normal path is unchanged: no primary_status/error keys, and the
        # primary's own playlists sync as before.
        provider = _FullStubProvider(
            [{"id": "p1", "title": "OK"}],
            [{"position": 0, "artist": "A", "title": "T", "album": None}])
        result = playlist_sync.sync_playlists(provider, "subsonic")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["playlists"], 1)
        self.assertNotIn("primary_status", result)
        self.assertNotIn("primary_error", result)

    def test_primary_failure_with_no_secondary_providers_is_a_safe_noop(self):
        # #128 review: when the primary fails AND nothing else contributes
        # (no filesystem playlists, no linked Tidal user), provider_ids is
        # empty, so the stale-cleanup query renders as `source_provider IN ()`.
        # That must be a safe no-op — not a crash, and must not delete the
        # primary's own pre-existing rows.
        conn = db.get_conn()
        cur = conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, last_synced_at) "
            "VALUES ('Primary Old', 'subsonic', 's-old', datetime('now'))")
        subsonic_pid = sync_state._new_id(cur)
        conn.commit()
        conn.close()

        # No Tidal users are linked (setUp sets creds but no user rows), so
        # provider_ids stays empty on a failed primary.
        result = playlist_sync.sync_playlists(_FailingPrimaryProvider(), "subsonic")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["primary_status"], "error")
        self.assertEqual(result["playlists"], 0)
        self.assertEqual(result["removed"], 0)
        conn = db.get_conn()
        try:
            # The IN () cleanup neither crashed nor deleted the primary row.
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM playlists WHERE id=?", (subsonic_pid,)).fetchone())
        finally:
            conn.close()


class _ExplodingProvider:
    """If a job never actually gets run (or a dedupe/queue guard fails and it
    runs twice), these blow up — proving sync_playlists() was never entered."""

    def list_playlists(self):
        raise AssertionError("sync body ran when it shouldn't have")

    def get_playlist_tracks(self, *a, **k):
        raise AssertionError("sync body ran when it shouldn't have")


class WriteLockReleaseTests(unittest.TestCase):
    """#133: the sync must not hold its DB write transaction across the network
    fetches between playlists (that long-held write lock, worsened by #136's
    retry backoff, collides with the library scan and device writes). Verified
    by checking the connection isn't in a write transaction when each playlist
    is fetched."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-133-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        conn = db.get_conn()
        db.set_config(conn, "music_root", str(self._tmp / "no-such-music"))
        conn.commit()
        conn.close()

    def tearDown(self):
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    def test_no_open_write_transaction_while_fetching_each_playlist(self):
        from unittest import mock

        conn = db.get_conn()
        in_txn_at_fetch = []

        class _Provider:
            def list_playlists(self):
                return {"status": "ok", "playlists": [
                    {"id": "p1", "title": "One"}, {"id": "p2", "title": "Two"}]}

            def get_playlist_tracks(self, title, source_playlist_id=None, **_k):
                # Sampled as the very first thing _sync_one_playlist does, so it
                # reflects whether the PREVIOUS playlist's writes are still
                # uncommitted (holding the write lock).
                in_txn_at_fetch.append(conn.in_transaction)
                return {"status": "ok", "tracks": [
                    {"position": 0, "artist": "A", "title": "T", "album": None}]}

        # sync_playlists opens its own connection via db.get_conn(); hand it the
        # one we can inspect. The filesystem and Music Assistant merges are
        # stubbed to no-ops so they don't open+close (our shared) connection
        # out from under the run.
        with mock.patch.object(db, "get_conn", return_value=conn), \
                mock.patch.object(playlist_sync.filesystem_client, "list_playlists",
                                  return_value={"status": "error"}), \
                mock.patch.object(playlist_sync.music_assistant_client, "list_playlists",
                                  return_value={"status": "error"}):
            result = playlist_sync.sync_playlists(_Provider(), "subsonic")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["playlists"], 2)
        # Neither fetch happens inside an open write transaction: the first
        # because nothing's written yet, the second because playlist 1 was
        # committed before fetching playlist 2. Pre-#133 the second was True.
        self.assertEqual(in_txn_at_fetch, [False, False])

    def _library(self, conn, n):
        conn.executemany(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) VALUES (?, 'A', 'B', ?, 1, 0)",
            [(f"A/B/{i}.flac", f"Song {i}") for i in range(n)])
        conn.commit()

    @staticmethod
    def _entries(n):
        return [{"position": i, "artist": "A", "title": f"Song {i}", "album": None} for i in range(n)]

    def test_a_large_playlist_never_holds_the_write_lock_while_it_is_matched(self):
        # Matching is most of a sync's work on a large library. Slowed here to
        # 2 ms an entry, 500 entries take a second: in the transaction, that is
        # the hold.
        conn = db.get_conn()
        self.addCleanup(conn.close)
        self._library(conn, 500)
        holds, matched_in_transaction = [], []
        real = playlist_sync._match_entry

        def slow_match(c, entry):
            matched_in_transaction.append(c.in_transaction)
            time.sleep(0.002)
            return real(c, entry)

        with mock.patch.object(playlist_sync, "_match_entry", slow_match), \
                mock.patch.object(write_lock_guard, "record", lambda holder, seconds, statements: holds.append(seconds)):
            started = time.monotonic()
            for _ in range(2):   # new, then written over
                outcome = playlist_sync._sync_one_playlist(
                    conn, _StubProvider(self._entries(500)), "subsonic", "Big", "p1")
                self.assertEqual(outcome, (500, 500))
            total = time.monotonic() - started
        self.assertEqual((len(matched_in_transaction), any(matched_in_transaction)), (1000, False))
        self.assertGreater(total, 2.0)
        self.assertTrue(holds)
        self.assertLess(max(holds), 0.5)

    def test_a_track_that_leaves_the_library_while_a_playlist_is_matched_is_matched_again(self):
        # A scan can remove a track, or put another file in its place, between
        # the matching and the write.
        conn = db.get_conn()
        self.addCleanup(conn.close)
        self._library(conn, 3)
        real = playlist_sync._match_entries

        def scan_right_after(c, entries):
            matches = real(c, entries)
            other = db.get_conn()
            other.execute("DELETE FROM tracks WHERE title = 'Song 0'")
            other.execute("UPDATE tracks SET deleted_at = datetime('now') WHERE title = 'Song 1'")
            other.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                          "VALUES ('A/B/new.flac', 'A', 'B', 'Song 1', 1, 0)")
            other.commit()
            other.close()
            return matches

        with mock.patch.object(playlist_sync, "_match_entries", scan_right_after):
            outcome = playlist_sync._sync_one_playlist(
                conn, _StubProvider(self._entries(3)), "subsonic", "Mix", "p1")
        self.assertEqual(outcome, (3, 2))
        self.assertEqual([r["relative_path"] for r in conn.execute(
            "SELECT t.relative_path FROM playlist_tracks pt LEFT JOIN tracks t ON t.id = pt.matched_track_id "
            "ORDER BY pt.position")], [None, "A/B/new.flac", "A/B/2.flac"])
        self.assertEqual([r["title"] for r in conn.execute("SELECT title FROM unresolved_playlist_tracks")], ["Song 0"])


class MusicAssistantMergeTests(unittest.TestCase):
    """Music Assistant is an extra playlist source: merged in whichever
    provider is active, its local-files tracks resolved by path, and its rows
    left alone when it can't be listed."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-ma-sync-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        conn = db.get_conn()
        db.set_config(conn, "music_root", str(self._tmp / "no-such-music"))
        conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
            "VALUES ('Aphelion/Parallax (2022)/01 - Event Horizon.flac', 'Aphelion', 'Parallax', "
            "'Event Horizon', 1, 1)")
        conn.commit()
        conn.close()
        patcher = mock.patch.object(playlist_sync.filesystem_client, "list_playlists",
                                    return_value={"status": "error"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    class _Primary:
        def list_playlists(self):
            return {"status": "ok", "playlists": [{"id": "j1", "title": "From Jellyfin"}]}

        def get_playlist_tracks(self, title, source_playlist_id=None, **_k):
            return {"status": "ok", "tracks": [
                {"position": 0, "artist": "Nobody", "title": "Nothing", "album": None}]}

    def _sync(self, ma_listing, ma_tracks=None):
        ma = playlist_sync.music_assistant_client
        with mock.patch.object(ma, "list_playlists", return_value=ma_listing), \
                mock.patch.object(ma, "get_playlist_tracks", return_value=ma_tracks or {"status": "ok", "tracks": []}):
            return playlist_sync.sync_playlists(self._Primary(), "jellyfin")

    def _rows(self):
        conn = db.get_conn()
        try:
            return {(r["source_provider"], r["source_playlist_id"], r["title"]) for r in conn.execute(
                "SELECT source_provider, source_playlist_id, title FROM playlists")}
        finally:
            conn.close()

    def test_the_write_lock_is_free_while_rule_playlists_ask_outside_services(self):
        held = []

        def infer(conn, _sources):
            conn.execute("UPDATE playlists SET title = title")
            held.append(conn.in_transaction)

        def refresh_all(conn):
            held.append(conn.in_transaction)
            return {}

        with mock.patch.object(playlist_sync, "_infer_playlist_origins", infer), \
                mock.patch.object(playlist_sync.rule_playlists, "refresh_all", refresh_all):
            self._sync({"status": "ok", "playlists": [{"id": "9", "title": "Probe mix"}]})
        self.assertEqual(held, [True, False])

    def test_merged_alongside_a_different_active_provider(self):
        result = self._sync({"status": "ok", "playlists": [{"id": "9", "title": "Probe mix"}]})
        self.assertEqual(result["playlists"], 2)
        self.assertEqual(self._rows(), {("jellyfin", "j1", "From Jellyfin"), ("music_assistant", "9", "Probe mix")})

    def test_local_files_track_resolves_by_path(self):
        tracks = {"status": "ok", "tracks": [
            # Tags that would not match by artist/title: only the path can.
            {"position": 0, "artist": "Someone Else", "title": "Other", "album": None,
             "path": "Aphelion/Parallax (2022)/01 - Event Horizon.flac"},
            {"position": 1, "artist": "Aphelion", "title": "Streamed Only", "album": None, "path": None},
        ]}
        self._sync({"status": "ok", "playlists": [{"id": "9", "title": "Probe mix"}]}, tracks)
        conn = db.get_conn()
        try:
            matched = [r["matched_track_id"] for r in conn.execute(
                "SELECT pt.matched_track_id FROM playlist_tracks pt JOIN playlists p ON p.id = pt.playlist_id "
                "WHERE p.source_provider = 'music_assistant' ORDER BY pt.position")]
            track_id = conn.execute("SELECT id FROM tracks").fetchone()["id"]
        finally:
            conn.close()
        self.assertEqual(matched, [track_id, None])

    def test_a_failed_listing_keeps_earlier_rows_and_a_real_one_cleans_up(self):
        self._sync({"status": "ok", "playlists": [{"id": "9", "title": "Probe mix"}]})
        self._sync({"status": "error", "reason": "not_paired"})
        self.assertIn(("music_assistant", "9", "Probe mix"), self._rows())
        self._sync({"status": "ok", "playlists": []})
        self.assertNotIn(("music_assistant", "9", "Probe mix"), self._rows())


    def test_as_the_active_provider_it_is_listed_once(self):
        ma = playlist_sync.music_assistant_client
        listing = {"status": "ok", "playlists": [{"id": "9", "title": "Probe mix"}]}
        with mock.patch.object(ma, "list_playlists", return_value=listing) as listed, \
                mock.patch.object(ma, "get_playlist_tracks", return_value={"status": "ok", "tracks": []}):
            result = playlist_sync.sync_playlists(ma, "music_assistant")
        # The primary pass lists it; the extra-source pass doesn't run.
        self.assertEqual(listed.call_count, 1)
        self.assertEqual(result["playlists"], 1)
        self.assertEqual(self._rows(), {("music_assistant", "9", "Probe mix")})

class BackgroundSyncTests(unittest.TestCase):
    """#297 step 3: the sync is a JOB now — start_sync enqueues, and the
    worker runs the handler main.py wires up (_run_playlist_sync). These are
    the same properties the old lock+thread version guaranteed, re-pinned
    against the queue:

      - start_sync returns immediately and does NOT sync inline;
      - #129: a second trigger is refused while one is pending (dedupe, not a
        lock — this absorbs the old SyncConcurrencyGuardTests, whose premise
        was a lock around sync_playlists() that no longer exists);
      - sync_status reports running/last_result for the UI to poll;
      - #141: a poll during a run never reports the PREVIOUS sync's counts.

    A real (temporary) DB is needed, since the queue is a table."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-138-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        conn = db.get_conn()
        db.set_config(conn, "music_root", str(self._tmp / "no-such-music"))
        conn.commit()
        conn.close()
        # Wire the handler explicitly, resolving provider_id -> whatever stub
        # THIS test constructed. Production resolves it via main.py's
        # _PROVIDERS (real provider client modules), which this module
        # deliberately doesn't import — same shape as test_scanner.py's
        # BackgroundScanTests; test_main_wires_the_sync_into_the_short_lane
        # below is what checks the production wiring matches.
        self._providers: dict[str, object] = {}
        def _test_handler(payload, report):
            return playlist_sync.sync_playlists(
                self._providers[payload["provider_id"]], payload["provider_id"])
        jobs.register(playlist_sync.JOB_TYPE, _test_handler)
        self.addCleanup(jobs._HANDLERS.pop, playlist_sync.JOB_TYPE, None)
        self.addCleanup(jobs._LANE_BY_TYPE.pop, playlist_sync.JOB_TYPE, None)

    def tearDown(self):
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    def _run_queued(self):
        """Run the queued sync the way the worker would, in this thread."""
        return jobs.run_one(jobs.LANE_SHORT)

    def _start(self, provider, provider_id):
        self._providers[provider_id] = provider
        return playlist_sync.start_sync(provider, provider_id)

    def test_start_sync_queues_and_does_not_sync_inline(self):
        started = self._start(_ExplodingProvider(), "roon")
        self.assertEqual(started["status"], "started")
        self.assertIsInstance(started["job_id"], int)
        self.assertTrue(playlist_sync.sync_status()["running"])
        # the whole point of the 202: nothing ran yet, so the exploding
        # provider hasn't actually exploded — _run_queued() would raise if it
        # had, and this test never calls it.

    def test_the_worker_runs_it_and_records_the_result(self):
        provider = _FullStubProvider(
            [{"id": "p1", "title": "OK"}],
            [{"position": 0, "artist": "A", "title": "T", "album": None}])
        self._start(provider, "subsonic")
        self.assertTrue(self._run_queued())
        st = playlist_sync.sync_status()
        self.assertFalse(st["running"])
        self.assertEqual(st["last_result"]["status"], "ok")
        self.assertEqual(st["last_result"]["playlists"], 1)
        conn = db.get_conn()
        try:
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM playlists WHERE title='OK'").fetchone())
        finally:
            conn.close()

    def test_a_second_trigger_is_refused_while_one_is_pending(self):
        first = self._start(_FullStubProvider([], []), "subsonic")
        second = self._start(_ExplodingProvider(), "roon")
        self.assertEqual(first["status"], "started")
        self.assertEqual(second["status"], "error")
        self.assertTrue(second["already_running"])

    def test_a_poll_during_a_run_does_not_report_the_previous_runs_counts(self):
        # #141: run one sync to completion, then start a second and poll
        # mid-flight (before running it) — sync_status() must not show the
        # FIRST run's counts while the second is still queued.
        self._start(_FullStubProvider(
            [{"id": "p1", "title": "Old"}],
            [{"position": 0, "artist": "A", "title": "T", "album": None}]), "subsonic")
        self.assertTrue(self._run_queued())
        self.assertEqual(playlist_sync.sync_status()["last_result"]["playlists"], 1)

        self._start(_FullStubProvider([], []), "subsonic")
        st = playlist_sync.sync_status()
        self.assertTrue(st["running"])
        self.assertIsNone(st["last_result"])  # the stale 1-playlist result is gone

    def test_main_wires_the_sync_into_the_short_lane(self):
        # The lane is only correct in production if main.py says so; setUp
        # above wires it locally, so without this a mis-wire there would go
        # unnoticed. Short, not long: a sync is seconds-to-minutes, not the
        # hours a scan/fingerprint backfill can take (jobs._LANE_BY_TYPE).
        import main  # noqa: F401 — imported for its registration side effects
        self.assertEqual(jobs._LANE_BY_TYPE.get(playlist_sync.JOB_TYPE), jobs.LANE_SHORT)


class SpotifyPerOwnerCleanupTests(unittest.TestCase):
    """#10 Part B: the Spotify merge block mirrors Tidal — a linked account's
    playlists sync with owner attribution, and a user whose fetch fails is
    protected from stale-cleanup (only THAT user's rows), same as #71 for
    Tidal. Full run against a temp-file DB, mocked spotify_client."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-spotify-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        conn = db.get_conn()
        db.set_config(conn, "music_root", str(self._tmp / "no-such-music"))
        db.set_config(conn, "spotify_client_id", "cid")
        db.set_config(conn, "spotify_client_secret", "csec")
        # #398: credentials alone no longer turn the sync block on -- these
        # tests are exercising a working, linked Spotify setup, so the
        # experimental toggle must explicitly be on too.
        db.set_config(conn, "experimental_spotify_enabled", "1")
        conn.commit()
        conn.close()

    def tearDown(self):
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    def _seed_row(self, conn, title, src_id, owner_id):
        cur = conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id, last_synced_at) "
            "VALUES (?, 'spotify', ?, ?, datetime('now'))", (title, src_id, owner_id))
        return sync_state._new_id(cur)

    def test_links_sync_and_a_failed_users_rows_are_protected(self):
        from unittest import mock

        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        bob = _make_user(conn, "bob")
        conn.execute("UPDATE users SET spotify_refresh_token='alice-rt', spotify_user_id='alice-sp' WHERE id=?", (alice,))
        conn.execute("UPDATE users SET spotify_refresh_token='bob-rt', spotify_user_id='bob-sp' WHERE id=?", (bob,))
        alice_old = self._seed_row(conn, "Alice Old", "a-old", alice)
        bob_old = self._seed_row(conn, "Bob Old", "b-old", bob)
        conn.commit()
        conn.close()

        def fake_refresh(cid, csec, rt):
            if rt == "bob-rt":
                raise spotify_client.SpotifyTransientError("network down")
            return ("alice-access", "alice-rt")

        def fake_list(access_token):
            return {"status": "ok", "playlists": [{"id": "a-new", "title": "Alice New"}]}

        def fake_tracks(title, source_playlist_id=None, **k):
            return {"status": "ok", "tracks": [
                {"position": 0, "artist": "A", "title": "T", "album": None}]}

        provider = _FullStubProvider([], [])
        with mock.patch.object(spotify_client, "refresh_access_token", side_effect=fake_refresh), \
                mock.patch.object(spotify_client, "list_playlists", side_effect=fake_list), \
                mock.patch.object(spotify_client, "get_playlist_tracks", side_effect=fake_tracks):
            playlist_sync.sync_playlists(provider, "subsonic")

        conn = db.get_conn()
        try:
            row = conn.execute(
                "SELECT owner_user_id FROM playlists WHERE source_provider='spotify' AND title='Alice New'"
            ).fetchone()
            self.assertIsNotNone(row)               # Alice's new playlist synced
            self.assertEqual(row["owner_user_id"], alice)  # owned by her
            # Alice synced ok and didn't relist her old row -> cleaned.
            self.assertIsNone(conn.execute("SELECT 1 FROM playlists WHERE id=?", (alice_old,)).fetchone())
            # Bob's fetch failed -> his old row is protected, not deleted.
            self.assertIsNotNone(conn.execute("SELECT 1 FROM playlists WHERE id=?", (bob_old,)).fetchone())
        finally:
            conn.close()

    def _link_alice_and_bob(self):
        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        bob = _make_user(conn, "bob")
        for uid, name in ((alice, "alice"), (bob, "bob")):
            conn.execute("UPDATE users SET spotify_refresh_token=?, spotify_user_id=? WHERE id=?",
                         (f"{name}-rt", f"{name}-sp", uid))
        rows = {name: self._seed_row(conn, f"{name} kept", f"{name}-kept", uid)
                for uid, name in ((alice, "alice"), (bob, "bob"))}
        conn.commit()
        conn.close()
        return alice, bob, rows

    def _run_spotify(self, listing, tracks):
        """One sync with Spotify answering `listing(access_token)` and
        `tracks(source_playlist_id)`; returns the result and the three mocks."""
        from unittest import mock

        with mock.patch.object(spotify_client, "refresh_access_token",
                               side_effect=lambda cid, csec, rt: (rt + "-at", rt)) as refresh, \
                mock.patch.object(spotify_client, "list_playlists", side_effect=listing) as listed, \
                mock.patch.object(spotify_client, "get_playlist_tracks",
                                  side_effect=lambda title, pid=None, **k: tracks(pid)) as fetched:
            result = playlist_sync.sync_playlists(_FullStubProvider([], []), "subsonic")
        return result, refresh, listed, fetched

    def _rows_left(self, rows):
        conn = db.get_conn()
        try:
            return {name: conn.execute("SELECT 1 FROM playlists WHERE id=?", (rid,)).fetchone() is not None
                    for name, rid in rows.items()}
        finally:
            conn.close()

    def test_a_spent_quota_on_a_listing_asks_spotify_nothing_more(self):
        alice, bob, rows = self._link_alice_and_bob()
        quota = {"status": "error", "reason": spotify_client.QUOTA_EXCEEDED}
        result, refresh, listed, fetched = self._run_spotify(lambda at: quota, lambda pid: None)
        # The first member's listing hears the quota is spent: the second is
        # not even refreshed, as the quota is the app's, not the member's.
        self.assertEqual(refresh.call_count, 1)
        self.assertEqual(listed.call_count, 1)
        fetched.assert_not_called()
        self.assertEqual(sorted((f["user_id"], f["reason"]) for f in result["source_failures"]),
                         [(alice, "quota_exceeded"), (bob, "quota_exceeded")])
        self.assertEqual(self._rows_left(rows), {"alice": True, "bob": True})

    def test_a_quota_spent_mid_listing_stops_the_rest_and_keeps_the_rows(self):
        alice, bob, rows = self._link_alice_and_bob()
        # A row for a playlist listed after the one that spends the quota: it
        # is never fetched, and must still count as listed, so it stays.
        conn = db.get_conn()
        rows["three"] = self._seed_row(conn, "Three", "p3", alice)
        conn.commit()
        conn.close()
        listing = {"status": "ok", "playlists": [
            {"id": "alice-kept", "title": "alice kept"}, {"id": "p2", "title": "Two"},
            {"id": "p3", "title": "Three"}]}
        answers = {"alice-kept": {"status": "ok", "tracks": []},
                   "p2": {"status": "error", "reason": spotify_client.QUOTA_EXCEEDED}}
        result, refresh, listed, fetched = self._run_spotify(
            lambda at: listing, lambda pid: answers.get(pid, {"status": "ok", "tracks": []}))
        self.assertEqual([c.args[1] for c in fetched.call_args_list], ["alice-kept", "p2"])
        self.assertEqual(refresh.call_count, 1)   # bob is not asked about
        self.assertEqual(listed.call_count, 1)
        reasons: dict[int, str] = {}
        for f in result["source_failures"]:
            reasons.setdefault(f["user_id"], f["reason"])
        self.assertEqual(reasons, {alice: "quota_exceeded", bob: "quota_exceeded"})
        self.assertEqual(self._rows_left(rows), {"alice": True, "bob": True, "three": True})

    def test_an_ordinary_rate_limit_still_lets_the_next_member_sync(self):
        alice, bob, rows = self._link_alice_and_bob()
        result, refresh, listed, fetched = self._run_spotify(
            lambda at: ({"status": "error", "reason": "rate_limited"} if at == "alice-rt-at"
                        else {"status": "ok", "playlists": []}),
            lambda pid: None)
        self.assertEqual(refresh.call_count, 2)
        self.assertEqual([(f["user_id"], f["reason"]) for f in result["source_failures"]],
                         [(alice, "rate_limited")])
        # bob listed nothing, so his kept row went; alice's failed and stayed.
        self.assertEqual(self._rows_left(rows), {"alice": True, "bob": False})

    def test_auth_revocation_clears_the_link_and_protects_rows(self):
        from unittest import mock

        conn = db.get_conn()
        alice = _make_user(conn, "alice")
        conn.execute("UPDATE users SET spotify_refresh_token='alice-rt', spotify_user_id='alice-sp' WHERE id=?", (alice,))
        alice_old = self._seed_row(conn, "Alice Old", "a-old", alice)
        conn.commit()
        conn.close()

        def fake_refresh(cid, csec, rt):
            raise spotify_client.SpotifyAuthError("revoked")

        provider = _FullStubProvider([], [])
        with mock.patch.object(spotify_client, "refresh_access_token", side_effect=fake_refresh):
            playlist_sync.sync_playlists(provider, "subsonic")

        conn = db.get_conn()
        try:
            # revoked != gone: the row survives, but the stale link is cleared.
            self.assertIsNotNone(conn.execute("SELECT 1 FROM playlists WHERE id=?", (alice_old,)).fetchone())
            self.assertIsNone(conn.execute(
                "SELECT spotify_refresh_token FROM users WHERE id=?", (alice,)).fetchone()[0])
            self.assertIsNotNone(conn.execute(
                "SELECT spotify_link_rejected_at FROM users WHERE id=?", (alice,)).fetchone()[0])
        finally:
            conn.close()

    def test_sync_is_skipped_when_the_experimental_flag_is_off(self):
        # #398: turning the toggle off must stop a still-linked user's
        # account from silently continuing to sync in the background --
        # credentials and a valid link alone are no longer enough.
        from unittest import mock

        conn = db.get_conn()
        db.set_config(conn, "experimental_spotify_enabled", "0")
        alice = _make_user(conn, "alice")
        conn.execute(
            "UPDATE users SET spotify_refresh_token='alice-rt', spotify_user_id='alice-sp' WHERE id=?",
            (alice,))
        conn.commit()
        conn.close()

        def fake_refresh(cid, csec, rt):
            self.fail("refresh_access_token must not be called while the flag is off")

        provider = _FullStubProvider([], [])
        with mock.patch.object(spotify_client, "refresh_access_token", side_effect=fake_refresh):
            playlist_sync.sync_playlists(provider, "subsonic")

        # The link itself is untouched -- "off" pauses the feature, it
        # doesn't disconnect anyone.
        conn = db.get_conn()
        try:
            row = conn.execute(
                "SELECT spotify_refresh_token FROM users WHERE id=?", (alice,)).fetchone()
            self.assertEqual(row["spotify_refresh_token"], "alice-rt")
        finally:
            conn.close()


class SubsonicOwnerTests(unittest.TestCase):
    """Navidrome playlist owners: the library account (a Navidrome admin)
    lists every user's playlists with their owner. A member who gave that
    username owns theirs; a private one of someone who isn't a member yet
    is visible to admins only; the library account's own, public ones and
    a server naming no owner stay everyone's."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-subsonic-owners-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        self.conn = db.get_conn()
        self.listing = []

    def tearDown(self):
        self.conn.close()
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    def _user(self, username, subsonic_username=None, is_admin=0):
        cur = self.conn.execute("INSERT INTO users (username, subsonic_username, is_admin) VALUES (?, ?, ?)",
                                (username, subsonic_username, is_admin))
        self.conn.commit()
        return cur.lastrowid

    def _sync(self):
        listing = {"status": "ok", "playlists": [
            {"id": i, "title": t, "owner": o, "public": pub} for i, t, o, pub in self.listing]}
        with mock.patch.object(playlist_sync.subsonic_client, "list_playlists", return_value=listing), \
             mock.patch.object(playlist_sync.subsonic_client, "account_username", return_value="trobar"), \
             mock.patch.object(playlist_sync.subsonic_client, "get_playlist_tracks",
                               side_effect=lambda title, source_playlist_id=None:
                               {"status": "ok", "playlist": title, "tracks": []}):
            playlist_sync.sync_playlists(playlist_sync.subsonic_client, "subsonic")

    def _row(self, title):
        return self.conn.execute(
            "SELECT id, owner_user_id, shared, source_owner, source_private FROM playlists WHERE title = ?",
            (title,)).fetchone()

    def test_a_members_playlist_is_theirs_and_private_to_them(self):
        alice = self._user("alice", subsonic_username="Alice")
        self.listing = [("a1", "Diary", "alice", False)]  # the server's case differs
        self._sync()
        row = self._row("Diary")
        self.assertEqual((row["owner_user_id"], row["shared"], row["source_private"], row["source_owner"]),
                         (alice, 0, 0, "alice"))

    def test_a_private_playlist_of_someone_not_a_member_is_for_admins_only(self):
        self.listing = [("b1", "Bob's secret", "bob", False)]
        self._sync()
        row = self._row("Bob's secret")
        self.assertEqual((row["owner_user_id"], row["source_private"]), (None, 1))

    def test_a_public_one_of_someone_not_a_member_is_everyones(self):
        self.listing = [("b2", "Bob's party", "bob", True)]
        self._sync()
        row = self._row("Bob's party")
        self.assertEqual((row["owner_user_id"], row["source_private"]), (None, 0))

    def test_the_library_accounts_own_private_playlists_stay_everyones(self):
        self.listing = [("t1", "House mix", "Trobar", False)]
        self._sync()
        self.assertEqual(self._row("House mix")["source_private"], 0)

    def test_a_member_named_like_the_library_account_does_not_take_its_playlists(self):
        # Refused on Profile; this is the sync's own guard should one exist.
        self._user("carol", subsonic_username="TROBAR")
        self.listing = [("t1", "House mix", "trobar", False), ("t2", "House party", "trobar", True)]
        self._sync()
        for title in ("House mix", "House party"):
            row = self._row(title)
            self.assertEqual((row["owner_user_id"], row["source_private"]), (None, 0), title)

    def test_a_server_that_names_no_owner_changes_nothing(self):
        self.listing = [("x1", "Plain", None, False)]
        self._sync()
        row = self._row("Plain")
        self.assertEqual((row["owner_user_id"], row["source_private"]), (None, 0))

    def test_turning_private_takes_it_off_members_devices_not_admins(self):
        member = self._user("carol")
        admin = self._user("dave", is_admin=1)
        self.listing = [("b1", "Bob's mix", "bob", True)]
        self._sync()
        pid = self._row("Bob's mix")["id"]
        sync_state.create_selection(self.conn, "playlist", str(pid), member, [])
        sync_state.create_selection(self.conn, "playlist", str(pid), admin, [])
        self.conn.commit()
        self.listing = [("b1", "Bob's mix", "bob", False)]  # bob made it private
        self._sync()
        creators = {r[0] for r in self.conn.execute(
            "SELECT created_by_user_id FROM selections WHERE type = 'playlist' AND target = ?", (str(pid),))}
        self.assertEqual(creators, {admin})

    def test_giving_the_username_later_hands_it_over(self):
        self.listing = [("b1", "Bob's secret", "bob", False)]
        self._sync()
        bob = self._user("bob", subsonic_username="bob")
        self._sync()
        row = self._row("Bob's secret")
        self.assertEqual((row["owner_user_id"], row["source_private"], row["shared"]), (bob, 0, 0))


class PerUserProviderMappingTests(unittest.TestCase):
    """#262: Trobar users individually mapped to their own Jellyfin/Emby
    account get their own playlists merged in too, same "still lands in
    the one shared pool, attributed via owner_user_id" shape as the
    existing Roon-profile mapping (that block, in turn, has no dedicated
    test of its own — this is new coverage for the pattern, not a port of
    an existing one). Uses a temp-file DB, same reason as
    StaleCleanupMirrorTests above: sync_playlists() opens its own
    db.get_conn(), it doesn't accept one. `provider is jellyfin_client`/
    `emby_client` is an identity check against the real imported module,
    so the mapped/default listings are distinguished by mocking the real
    client's own functions rather than a generic stub provider."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-user-mapping-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        self.conn = db.get_conn()

    def tearDown(self):
        self.conn.close()
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        for f in self._tmp.glob("*"):
            f.unlink()
        self._tmp.rmdir()

    def _make_user(self, username: str, **mapping) -> int:
        columns = ", ".join(mapping.keys())
        placeholders = ", ".join("?" for _ in mapping)
        cur = self.conn.execute(
            f"INSERT INTO users (username{', ' + columns if columns else ''}) "
            f"VALUES (?{', ' + placeholders if placeholders else ''})",
            (username, *mapping.values()),
        )
        self.conn.commit()
        assert cur.lastrowid is not None
        return cur.lastrowid

    def test_mapped_users_are_ignored_when_a_different_provider_is_active(self):
        self._make_user("alice", jellyfin_user_id="jf-alice", emby_user_id="emby-alice")
        with mock.patch.object(playlist_sync.roon_client, "list_playlists",
                                return_value={"status": "ok", "playlists": []}), \
             mock.patch.object(playlist_sync.jellyfin_client, "list_playlists") as jf_list, \
             mock.patch.object(playlist_sync.emby_client, "list_playlists") as emby_list:
            playlist_sync.sync_playlists(playlist_sync.roon_client, "roon")
        jf_list.assert_not_called()
        emby_list.assert_not_called()

    def test_jellyfin_mapped_user_playlist_is_synced_with_ownership(self):
        user_id = self._make_user("alice", jellyfin_user_id="jf-alice")

        def _list_playlists(user_id=None):
            if user_id == "jf-alice":
                return {"status": "ok", "playlists": [{"id": "p1", "title": "Alice Mix"}]}
            return {"status": "ok", "playlists": []}  # the default account's own listing

        def _get_tracks(title, source_playlist_id=None, user_id=None):
            return {"status": "ok", "playlist": title, "tracks": []}

        with mock.patch.object(playlist_sync.jellyfin_client, "list_playlists", side_effect=_list_playlists), \
             mock.patch.object(playlist_sync.jellyfin_client, "get_playlist_tracks",
                                side_effect=_get_tracks) as tracks_mock:
            playlist_sync.sync_playlists(playlist_sync.jellyfin_client, "jellyfin")

        row = self.conn.execute(
            "SELECT owner_user_id, source_provider, shared FROM playlists WHERE title = 'Alice Mix'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["owner_user_id"], user_id)
        self.assertEqual(row["source_provider"], "jellyfin")
        # #496: this is the exact scenario the issue was filed about — a
        # mapped user's playlist must not publish to the household by
        # default just because an admin picked their account.
        self.assertEqual(row["shared"], 0)
        tracks_mock.assert_called_once_with("Alice Mix", "p1", user_id="jf-alice")

    def test_emby_mapped_user_playlist_is_synced_with_ownership(self):
        # Same mechanism, Emby's own client — not just a copy-paste
        # assumption, since #490 found real behavioral divergences
        # between these two despite the shared MediaBrowser lineage.
        user_id = self._make_user("alice", emby_user_id="emby-alice")

        def _list_playlists(user_id=None):
            if user_id == "emby-alice":
                return {"status": "ok", "playlists": [{"id": "p1", "title": "Alice Mix"}]}
            return {"status": "ok", "playlists": []}

        def _get_tracks(title, source_playlist_id=None, user_id=None):
            return {"status": "ok", "playlist": title, "tracks": []}

        with mock.patch.object(playlist_sync.emby_client, "list_playlists", side_effect=_list_playlists), \
             mock.patch.object(playlist_sync.emby_client, "get_playlist_tracks",
                                side_effect=_get_tracks) as tracks_mock:
            playlist_sync.sync_playlists(playlist_sync.emby_client, "emby")

        row = self.conn.execute(
            "SELECT owner_user_id, source_provider, shared FROM playlists WHERE title = 'Alice Mix'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["owner_user_id"], user_id)
        self.assertEqual(row["source_provider"], "emby")
        self.assertEqual(row["shared"], 0)  # #496, same scenario as the Jellyfin test above
        tracks_mock.assert_called_once_with("Alice Mix", "p1", user_id="emby-alice")

    def test_a_playlist_already_synced_by_the_default_account_is_not_reprocessed(self):
        # Same key precedence as the Roon block: a playlist the mapped
        # user can also see, already synced by the default listing, is
        # skipped by this pass rather than double-processed (first
        # synced this run wins, so it stays unowned).
        user_id = self._make_user("alice", jellyfin_user_id="jf-alice")

        def _list_playlists(user_id=None):
            # Both the default account and alice's mapped account see the
            # exact same playlist item (same stable src_id).
            return {"status": "ok", "playlists": [{"id": "shared1", "title": "Shared Mix"}]}

        def _get_tracks(title, source_playlist_id=None, user_id=None):
            return {"status": "ok", "playlist": title, "tracks": []}

        with mock.patch.object(playlist_sync.jellyfin_client, "list_playlists", side_effect=_list_playlists), \
             mock.patch.object(playlist_sync.jellyfin_client, "get_playlist_tracks",
                                side_effect=_get_tracks) as tracks_mock:
            playlist_sync.sync_playlists(playlist_sync.jellyfin_client, "jellyfin")

        rows = self.conn.execute("SELECT owner_user_id FROM playlists WHERE title = 'Shared Mix'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["owner_user_id"])  # default pass's row, not alice's
        tracks_mock.assert_called_once()  # not called a second time for alice's pass
        self.assertNotEqual(user_id, None)  # (alice's id exists; just never attached)

    def test_a_mapped_user_error_is_skipped_not_raised(self):
        self._make_user("alice", jellyfin_user_id="jf-alice")

        def _list_playlists(user_id=None):
            if user_id == "jf-alice":
                return {"status": "error", "reason": "not_paired"}
            return {"status": "ok", "playlists": []}

        with mock.patch.object(playlist_sync.jellyfin_client, "list_playlists", side_effect=_list_playlists):
            result = playlist_sync.sync_playlists(playlist_sync.jellyfin_client, "jellyfin")  # must not raise
        self.assertEqual(result["status"], "ok")

    def _two_syncs(self, client, provider_id: str, column: str) -> tuple[list, list]:
        """Alice and Bob are mapped members with one playlist each. In the
        second sync Alice's own listing fails and Bob's no longer lists his
        playlist. Returns the rows for each title after each sync."""
        self._make_user("alice", **{column: "m-alice"})
        self._make_user("bob", **{column: "m-bob"})
        second = {"on": False}

        def _list_playlists(user_id=None):
            if user_id == "m-alice":
                if second["on"]:
                    return {"status": "error", "reason": "unreachable"}
                return {"status": "ok", "playlists": [{"id": "pa", "title": "Alice Mix"}]}
            if user_id == "m-bob":
                if second["on"]:
                    return {"status": "ok", "playlists": []}
                return {"status": "ok", "playlists": [{"id": "pb", "title": "Bob Mix"}]}
            return {"status": "ok", "playlists": []}  # the household listing

        def _get_tracks(title, source_playlist_id=None, user_id=None):
            return {"status": "ok", "playlist": title, "tracks": []}

        def _rows():
            return [self.conn.execute("SELECT id FROM playlists WHERE title = ?", (t,)).fetchall()
                    for t in ("Alice Mix", "Bob Mix")]

        with mock.patch.object(client, "list_playlists", side_effect=_list_playlists), \
             mock.patch.object(client, "get_playlist_tracks", side_effect=_get_tracks):
            playlist_sync.sync_playlists(client, provider_id)
            after_first = _rows()
            second["on"] = True
            playlist_sync.sync_playlists(client, provider_id)
            after_second = _rows()
        return after_first, after_second

    def _assert_failed_member_keeps_rows(self, client, provider_id: str, column: str):
        (alice1, bob1), (alice2, bob2) = self._two_syncs(client, provider_id, column)
        self.assertEqual(len(alice1), 1)
        self.assertEqual(len(bob1), 1)
        # A member whose own listing failed keeps their playlist, as the
        # same row, so any device selection holding it is untouched.
        self.assertEqual([r["id"] for r in alice2], [alice1[0]["id"]])
        # A member whose listing worked and no longer has the playlist
        # still loses it in the same sync.
        self.assertEqual(bob2, [])

    def test_a_jellyfin_member_whose_listing_fails_keeps_their_playlists(self):
        self._assert_failed_member_keeps_rows(playlist_sync.jellyfin_client, "jellyfin", "jellyfin_user_id")

    def test_an_emby_member_whose_listing_fails_keeps_their_playlists(self):
        self._assert_failed_member_keeps_rows(playlist_sync.emby_client, "emby", "emby_user_id")

    def test_connected_by_quick_connect_members_are_not_listed_and_keep_their_playlists(self):
        """The source reads as one Jellyfin user (jellyfin_link.py): members'
        own listings wait for an API key, their rows stay, and nothing is
        reported as failing."""
        client = playlist_sync.jellyfin_client
        self._make_user("alice", jellyfin_user_id="m-alice")
        asked = []

        def _list_playlists(user_id=None):
            asked.append(user_id)
            if user_id == "m-alice":
                return {"status": "ok", "playlists": [{"id": "pa", "title": "Alice Mix"}]}
            return {"status": "ok", "playlists": []}

        def _get_tracks(title, source_playlist_id=None, user_id=None):
            return {"status": "ok", "playlist": title, "tracks": []}

        linked = {"on": False}
        with mock.patch.object(client, "list_playlists", side_effect=_list_playlists), \
             mock.patch.object(client, "get_playlist_tracks", side_effect=_get_tracks), \
             mock.patch.object(playlist_sync.jellyfin_link, "is_linked", side_effect=lambda conn: linked["on"]), \
             mock.patch.object(playlist_sync.source_health, "record") as record:
            playlist_sync.sync_playlists(client, "jellyfin")
            before = self.conn.execute("SELECT id FROM playlists WHERE title = 'Alice Mix'").fetchall()
            linked["on"] = True
            asked.clear()
            record.reset_mock()
            playlist_sync.sync_playlists(client, "jellyfin")
        after = self.conn.execute("SELECT id FROM playlists WHERE title = 'Alice Mix'").fetchall()
        self.assertEqual(len(before), 1)
        self.assertEqual([r["id"] for r in after], [before[0]["id"]])
        self.assertEqual(asked, [None])
        self.assertTrue(record.called)
        outcomes = [o for call in record.call_args_list for o in call.args[-1]]
        self.assertFalse([o for o in outcomes if not o.get("ok")], outcomes)


class PlexMemberSyncTests(unittest.TestCase):
    """Members' own Plex accounts (plex_member.py): each connected member's
    playlists, read with their own key, are theirs; the household pass
    keeps what the library's account lists; a member whose playlists
    weren't read keeps them."""

    conn: sqlite3.Connection
    setUp = PerUserProviderMappingTests.setUp
    tearDown = PerUserProviderMappingTests.tearDown

    def _member(self, username, token="key", server="machine-living"):
        user_id = self.conn.execute("INSERT INTO users (username) VALUES (?)", (username,)).lastrowid or 0
        self.conn.execute(
            "INSERT INTO plex_members (user_id, token, server_id, account_id) VALUES (?, ?, ?, ?)",
            (user_id, credential_store.encrypt(token, user_id, "plex_member_token") if token else None, server,
             f"uuid-{username}" if token else None))
        self.conn.commit()
        return user_id

    def _sync(self, listings, here="machine-living", failing_tracks=()):
        """listings: {member user id or None (household): listing};
        failing_tracks: (member or None, playlist id) whose tracks error."""
        calls: list[tuple] = []

        def _list(member=None):
            calls.append(("list", member))
            return listings.get(member, {"status": "ok", "playlists": []})

        def _tracks(title, source_playlist_id=None, member=None):
            calls.append(("tracks", member, source_playlist_id))
            if (member, source_playlist_id) in failing_tracks:
                return {"status": "error", "reason": "timeout"}
            return {"status": "ok", "playlist": title, "tracks": []}

        db.set_config(self.conn, "provider", "plex")
        db.set_config(self.conn, "plex_url", "http://plex.invalid:32400")
        self.conn.commit()
        with mock.patch.object(playlist_sync.plex_client, "list_playlists", side_effect=_list), \
                mock.patch.object(playlist_sync.plex_client, "get_playlist_tracks", side_effect=_tracks), \
                mock.patch.object(playlist_sync.plex_link, "server_at", return_value=here):
            result = playlist_sync.sync_playlists(playlist_sync.plex_client, "plex")
        self.assertEqual(result["status"], "ok")
        return calls

    def _owner(self, src_id):
        row = self.conn.execute("SELECT owner_user_id, shared FROM playlists WHERE source_provider = 'plex' "
                                "AND source_playlist_id = ?", (src_id,)).fetchone()
        return row

    @staticmethod
    def _ok(*items):
        return {"status": "ok", "playlists": [{"id": i, "title": f"List {i}"} for i in items]}

    def test_a_members_own_playlist_is_theirs_and_private(self):
        bob = self._member("bob")
        calls = self._sync({None: self._ok("1"), bob: self._ok("7")})
        self.assertIsNone(self._owner("1")["owner_user_id"])
        self.assertEqual(self._owner("7")["owner_user_id"], bob)
        self.assertEqual(self._owner("7")["shared"], 0)
        self.assertIn(("tracks", bob, "7"), calls)

    def test_one_the_household_account_also_lists_stays_the_households(self):
        bob = self._member("bob")
        calls = self._sync({None: self._ok("1"), bob: self._ok("1")})
        self.assertIsNone(self._owner("1")["owner_user_id"])
        self.assertNotIn(("tracks", bob, "1"), calls)

    def test_a_household_playlist_whose_tracks_fail_stays_the_households(self):
        # The member holds the library's own account, so both list "1".
        bob = self._member("bob")
        carol = self.conn.execute("INSERT INTO users (username) VALUES ('carol')").lastrowid
        self._sync({None: self._ok("1"), bob: self._ok("1")})
        pid = self.conn.execute("SELECT id FROM playlists WHERE source_playlist_id = '1'").fetchone()[0]
        sel = self.conn.execute("INSERT INTO selections (type, target, created_by_user_id) VALUES ('playlist', ?, ?)",
                                (str(pid), carol)).lastrowid
        self.conn.commit()
        calls = self._sync({None: self._ok("1"), bob: self._ok("1")}, failing_tracks={(None, "1")})
        self.assertIn(("tracks", None, "1"), calls)
        self.assertNotIn(("tracks", bob, "1"), calls)
        self.assertIsNone(self._owner("1")["owner_user_id"])
        self.assertIsNotNone(self.conn.execute("SELECT 1 FROM selections WHERE id = ?", (sel,)).fetchone())

    def test_no_member_is_read_when_the_households_listing_fails(self):
        bob = self._member("bob")
        self._sync({None: self._ok("1"), bob: self._ok("7")})
        calls = self._sync({None: {"status": "error", "reason": "timeout"}, bob: self._ok("1", "7")})
        self.assertNotIn(("list", bob), calls)
        self.assertIsNone(self._owner("1")["owner_user_id"])
        self.assertEqual(self._owner("7")["owner_user_id"], bob)

    def test_a_member_whose_listing_fails_keeps_their_playlists(self):
        bob = self._member("bob")
        self._sync({bob: self._ok("7")})
        self._sync({bob: {"status": "error", "reason": "not_paired"}})
        self.assertEqual(self._owner("7")["owner_user_id"], bob)

    def test_an_ended_connection_keeps_the_playlists(self):
        bob = self._member("bob")
        self._sync({bob: self._ok("7")})
        self.conn.execute("UPDATE plex_members SET token = NULL, outcome = 'ended' WHERE user_id = ?", (bob,))
        self.conn.commit()
        calls = self._sync({})
        self.assertEqual(self._owner("7")["owner_user_id"], bob)
        self.assertNotIn(("list", bob), calls)

    def test_a_key_for_another_server_reads_nothing_and_keeps_the_playlists(self):
        bob = self._member("bob")
        self._sync({bob: self._ok("7")})
        calls = self._sync({bob: self._ok("7")}, here="machine-elsewhere")
        self.assertNotIn(("list", bob), calls)
        self.assertEqual(self._owner("7")["owner_user_id"], bob)

    def test_when_the_server_does_not_answer_no_member_is_read(self):
        bob = self._member("bob")
        calls = self._sync({bob: self._ok("7")}, here=None)
        self.assertNotIn(("list", bob), calls)

    def test_after_a_disconnect_the_playlists_leave_at_the_next_sync(self):
        bob = self._member("bob")
        self._sync({bob: self._ok("7")})
        self.conn.execute("DELETE FROM plex_members WHERE user_id = ?", (bob,))
        self.conn.commit()
        self._sync({})
        self.assertIsNone(self._owner("7"))

    def test_members_are_not_read_for_another_provider(self):
        self._member("bob")
        with mock.patch.object(playlist_sync.roon_client, "list_playlists",
                               return_value={"status": "ok", "playlists": []}), \
                mock.patch.object(playlist_sync.plex_client, "list_playlists") as plex_list:
            playlist_sync.sync_playlists(playlist_sync.roon_client, "roon")
        plex_list.assert_not_called()


class CancelSyncTests(unittest.TestCase):
    """The job's `report` runs before each playlist: a cancel stops the sync
    there, with every playlist before it committed and the stale cleanup not
    run, since a playlist not reached yet isn't one the source stopped listing."""

    setUp = UpgradeSyncIntegrationTests.setUp
    tearDown = UpgradeSyncIntegrationTests.tearDown

    def test_a_cancel_stops_before_the_next_playlist_and_removes_nothing(self):
        conn = db.get_conn()
        gone = _make_playlist_with_tracks(conn, "Gone", "subsonic", [])
        conn.execute("UPDATE playlists SET source_playlist_id = 'gone' WHERE id = ?", (gone,))
        conn.commit()
        conn.close()
        seen = []

        def report(done):
            seen.append(done)
            if done == 1:
                raise jobs.JobCancelled(jobs.CANCEL_ADMIN)

        provider = _FullStubProvider(
            [{"id": "one", "title": "One"}, {"id": "two", "title": "Two"}],
            [{"position": 0, "artist": "A", "title": "T", "path": None, "album": None}])
        with self.assertRaises(jobs.JobCancelled):
            playlist_sync.sync_playlists(provider, "subsonic", report)
        self.assertEqual(seen, [0, 1])
        conn = db.get_conn()
        try:
            titles = sorted(r["title"] for r in conn.execute("SELECT title FROM playlists"))
        finally:
            conn.close()
        self.assertEqual(titles, ["Gone", "One"])

    def test_a_complete_sync_reports_each_playlist(self):
        report = mock.Mock()
        provider = _FullStubProvider(
            [{"id": "one", "title": "One"}, {"id": "two", "title": "Two"}],
            [{"position": 0, "artist": "A", "title": "T", "path": None, "album": None}])
        playlist_sync.sync_playlists(provider, "subsonic", report)
        self.assertEqual(report.call_args_list, [mock.call(0), mock.call(1)])


class ScheduledPlaylistSyncTimingTests(unittest.TestCase):
    """playlist_sync.sync_due and next_scheduled_sync_at: the timing half of
    the scheduled playlist sync (the hook that acts on it is main.py's, and
    is tested in test_routes)."""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="trobar-test-scheduled-sync-")
        self._saved = (db.DATA_DIR, db.DB_PATH)
        db.DATA_DIR = Path(self._tmp)
        db.DB_PATH = Path(self._tmp) / "music-sync.db"
        db.init_db()
        self.addCleanup(self._restore)
        self.conn = db.get_conn()
        self.addCleanup(self.conn.close)

    def _restore(self):
        db.DATA_DIR, db.DB_PATH = self._saved
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _set_interval(self, hours) -> None:
        db.set_config(self.conn, "playlist_sync_interval_hours", str(hours))
        self.conn.commit()

    def _add_finished_sync(self, state: str, hours_ago: float) -> None:
        self.conn.execute(
            "INSERT INTO jobs (type, state, finished_at) VALUES (?, ?, datetime('now', ?))",
            (playlist_sync.JOB_TYPE, state, f"-{hours_ago} hours"))
        self.conn.commit()

    def test_off_is_never_due(self):
        self._set_interval(0)
        self._add_finished_sync("done", hours_ago=1000)
        self.assertFalse(playlist_sync.sync_due(self.conn))
        self.assertIsNone(playlist_sync.next_scheduled_sync_at(self.conn))

    def test_never_synced_and_enabled_is_due_now(self):
        self._set_interval(6)
        self.assertTrue(playlist_sync.sync_due(self.conn))
        self.assertIsNone(playlist_sync.next_scheduled_sync_at(self.conn))

    def test_not_due_within_the_interval(self):
        self._set_interval(6)
        self._add_finished_sync("done", hours_ago=1)
        self.assertFalse(playlist_sync.sync_due(self.conn))

    def test_due_once_the_interval_has_passed(self):
        self._set_interval(6)
        self._add_finished_sync("done", hours_ago=7)
        self.assertTrue(playlist_sync.sync_due(self.conn))

    def test_a_failed_sync_restarts_the_interval_too(self):
        # Otherwise a provider that is down is retried on every idle poll.
        self._set_interval(6)
        self._add_finished_sync("done", hours_ago=30)
        self._add_finished_sync("failed", hours_ago=1)
        self.assertFalse(playlist_sync.sync_due(self.conn))

    def test_a_cancelled_sync_restarts_the_interval_too(self):
        # Otherwise the schedule starts again the sync an admin just stopped.
        self._set_interval(6)
        self._add_finished_sync("done", hours_ago=30)
        self._add_finished_sync("cancelled", hours_ago=1)
        self.assertFalse(playlist_sync.sync_due(self.conn))

    def test_a_cancelled_sync_reports_no_counts(self):
        self.conn.execute(
            "INSERT INTO jobs (type, state, result, finished_at) VALUES (?, 'done', ?, datetime('now', '-1 hour'))",
            (playlist_sync.JOB_TYPE, json.dumps({"status": "ok", "playlists": 3})))
        self._add_finished_sync("cancelled", hours_ago=0)
        self.assertEqual(playlist_sync.sync_status(),
                         {"running": False, "last_result": {"status": "error", "reason": "cancelled"}})

    def test_a_queued_or_running_sync_is_not_a_finished_one(self):
        self._set_interval(6)
        self._add_finished_sync("done", hours_ago=7)
        self.conn.execute("INSERT INTO jobs (type, state) VALUES (?, 'running')",
                          (playlist_sync.JOB_TYPE,))
        self.conn.commit()
        # Still due by the clock; start_sync's dedupe is what stops a second one.
        self.assertTrue(playlist_sync.sync_due(self.conn))

    def test_next_sync_is_the_last_finish_plus_the_interval(self):
        self._set_interval(6)
        self._add_finished_sync("done", hours_ago=1)
        last = self.conn.execute("SELECT finished_at FROM jobs WHERE type = ?",
                                 (playlist_sync.JOB_TYPE,)).fetchone()["finished_at"]
        expected = self.conn.execute("SELECT datetime(?, '+6 hours')", (last,)).fetchone()[0]
        self.assertEqual(playlist_sync.next_scheduled_sync_at(self.conn), expected)

    def test_a_garbled_setting_reads_as_off(self):
        self._set_interval("soon")
        self.assertFalse(playlist_sync.sync_due(self.conn))


class PlaylistSyncIntervalSeedTests(unittest.TestCase):
    """db._seed_playlist_sync_interval_default: on for a fresh install, off
    for an upgraded one, and an admin's choice is never overwritten."""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="trobar-test-sync-seed-")
        self._saved = (db.DATA_DIR, db.DB_PATH)
        db.DATA_DIR = Path(self._tmp)
        db.DB_PATH = Path(self._tmp) / "music-sync.db"
        self.addCleanup(self._restore)

    def _restore(self):
        db.DATA_DIR, db.DB_PATH = self._saved
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _interval(self):
        conn = db.get_conn()
        try:
            return db.get_config(conn, "playlist_sync_interval_hours")
        finally:
            conn.close()

    def _set(self, key, value):
        conn = db.get_conn()
        try:
            db.set_config(conn, key, value)
            conn.commit()
        finally:
            conn.close()

    def test_a_fresh_install_syncs_every_six_hours(self):
        db.init_db()
        self.assertEqual(self._interval(), "6")

    def test_an_upgraded_install_stays_off(self):
        # An install from before the setting: set up, and the key never written.
        db.init_db()
        conn = db.get_conn()
        try:
            conn.execute("DELETE FROM app_config WHERE key = 'playlist_sync_interval_hours'")
            conn.commit()
        finally:
            conn.close()
        self._set("setup_completed", "1")
        db.init_db()
        self.assertEqual(self._interval(), "0")

    def test_an_admin_choice_survives_a_restart(self):
        db.init_db()
        self._set("setup_completed", "1")
        self._set("playlist_sync_interval_hours", "12")
        db.init_db()
        self.assertEqual(self._interval(), "12")
        self._set("playlist_sync_interval_hours", "0")
        db.init_db()
        self.assertEqual(self._interval(), "0")



class SyncPassesAlbumTests(unittest.TestCase):
    """A provider's album reaches the resolver from a playlist sync, so the
    right version of a title is matched."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-sync-album-"))
        self._saved = (db.DB_PATH, db.DATA_DIR)
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        self.addCleanup(self._restore)
        conn = db.get_conn()
        self.ids = [conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
            "VALUES (?, 'Glass Meridian', ?, 'Latitude', 1, 0)", (f"GM/{album}/01 Latitude.flac", album)).lastrowid
            for album in ("The Best Of", "Live at the Harbour")]
        conn.commit()
        conn.close()

    def _restore(self):
        db.DB_PATH, db.DATA_DIR = self._saved
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_the_entrys_album_picks_the_version(self):
        provider = _FullStubProvider(
            [{"id": "p1", "title": "Mix"}],
            [{"position": 0, "artist": "Glass Meridian", "title": "Latitude", "path": None,
              "album": "Live at the Harbour"}])
        playlist_sync.sync_playlists(provider, "subsonic")
        conn = db.get_conn()
        try:
            matched = conn.execute("SELECT matched_track_id FROM playlist_tracks").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(matched, self.ids[1])

    def test_the_entrys_recording_id_finds_the_file_whatever_its_title(self):
        mbid = "8f3471b5-7e6a-48da-86a9-c1c07a0f47ae"
        conn = db.get_conn()
        conn.execute("UPDATE tracks SET mbid = ? WHERE id = ?", (mbid, self.ids[1]))
        conn.commit()
        conn.close()
        provider = _FullStubProvider(
            [{"id": "p1", "title": "Mix"}],
            [{"position": 0, "artist": "GM", "title": "Lat. (live 1998 remaster)", "path": None,
              "album": None, "mbid": mbid}])
        playlist_sync.sync_playlists(provider, "jellyfin")
        conn = db.get_conn()
        try:
            matched = conn.execute("SELECT matched_track_id FROM playlist_tracks").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(matched, self.ids[1])


class PlaylistChangesReachDevicesTests(unittest.TestCase):
    """A device selecting a playlist is told when the playlist's matched
    tracks change: by a sync, an edit of a playlist made in Trobar, or an
    accepted guess."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.ids = {}
        for title in ("Song A", "Song B", "Song C"):
            self.ids[title] = sync_state._new_id(self.conn.execute(
                "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                "VALUES (?, 'Artist A', 'Album', ?, 1, 0.0)", (f"Artist A/{title}.flac", title)))
        self.conn.commit()

    @staticmethod
    def _entries(*titles):
        return [{"position": i, "artist": "Artist A", "title": t, "album": None} for i, t in enumerate(titles)]

    def _states(self):
        names = {v: k for k, v in self.ids.items()}
        return {names[r["track_id"]]: r["status"] for r in self.conn.execute(
            "SELECT track_id, status FROM device_track_state WHERE device_id = ?", (self.device,))}

    def _selected_provider_playlist(self, *titles):
        playlist_sync._sync_one_playlist(self.conn, _StubProvider(self._entries(*titles)), "roon", "Mix")
        playlist_id = self.conn.execute("SELECT id FROM playlists WHERE title = 'Mix'").fetchone()["id"]
        sync_state.create_selection(self.conn, "playlist", str(playlist_id), self.user, [self.device])
        self.conn.execute("UPDATE device_track_state SET status = 'downloaded'")
        self.conn.commit()
        return playlist_id

    def test_a_sync_that_changes_the_playlist_reaches_the_device(self):
        self._selected_provider_playlist("Song A", "Song B")
        playlist_sync._sync_one_playlist(self.conn, _StubProvider(self._entries("Song A", "Song C")), "roon", "Mix")
        self.assertEqual(self._states(), {"Song A": "downloaded", "Song B": "removed", "Song C": "pending"})

    def test_a_sync_that_changes_nothing_recomputes_nothing(self):
        self._selected_provider_playlist("Song A", "Song B")
        with mock.patch.object(sync_state, "recompute_playlist_devices") as recompute:
            playlist_sync._sync_one_playlist(
                self.conn, _StubProvider(self._entries("Song B", "Song A")), "roon", "Mix")
        recompute.assert_not_called()

    def test_only_the_devices_selecting_the_playlist_are_recomputed(self):
        other, _ = sync_state.create_device(self.conn, self.user, "player")
        sync_state.create_selection(self.conn, "track", str(self.ids["Song C"]), self.user, [other])
        self._selected_provider_playlist("Song A")
        # Patched where recompute_playlist_devices looks it up.
        with mock.patch.object(selection_store, "recompute_device_state",
                               wraps=selection_store.recompute_device_state) as recompute:
            playlist_sync._sync_one_playlist(
                self.conn, _StubProvider(self._entries("Song A", "Song B")), "roon", "Mix")
        self.assertEqual([c.args[1] for c in recompute.call_args_list], [self.device])
        self.assertEqual(self._states(), {"Song A": "downloaded", "Song B": "pending"})

    def test_editing_a_trobar_playlist_reaches_the_device(self):
        playlist_id = playlist_sync.create_trobar_playlist(self.conn, self.user, "Mine")
        playlist_sync.set_trobar_playlist_tracks(self.conn, playlist_id, [self.ids["Song A"]])
        sync_state.create_selection(self.conn, "playlist", str(playlist_id), self.user, [self.device])
        self.conn.execute("UPDATE device_track_state SET status = 'downloaded'")
        self.conn.commit()
        playlist_sync.set_trobar_playlist_tracks(self.conn, playlist_id, [self.ids["Song B"]])
        self.assertEqual(self._states(), {"Song A": "removed", "Song B": "pending"})


class DevicePlayPlaylistTests(unittest.TestCase):
    """A device's Play choice: one of the playlists selected for it, named
    in /changes as that playlist's file, or None for Everything. It goes
    back to Everything when the playlist stops being selected for the
    device or is deleted."""

    def setUp(self):
        self.conn = _make_conn()
        self.user = _make_user(self.conn)
        self.device, _ = sync_state.create_device(self.conn, self.user, "watch")
        self.track = sync_state._new_id(self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
            "VALUES ('Artist A/Song A.flac', 'Artist A', 'Album', 'Song A', 1, 0.0)"))
        self.conn.commit()
        self.run_pl = self._selected("Run")
        self.walk_pl = self._selected("Walk")

    def _selected(self, title):
        playlist_id = playlist_sync.create_trobar_playlist(self.conn, self.user, title)
        playlist_sync.set_trobar_playlist_tracks(self.conn, playlist_id, [self.track])
        sel = sync_state.create_selection(self.conn, "playlist", str(playlist_id), self.user, [self.device])
        return playlist_id, sel

    def _play(self, playlist_id):
        self.conn.execute("UPDATE devices SET play_playlist_id = ? WHERE id = ?", (playlist_id, self.device))
        self.conn.commit()

    def _stored(self):
        return self.conn.execute("SELECT play_playlist_id FROM devices WHERE id = ?",
                                 (self.device,)).fetchone()[0]

    def test_everything_is_the_default(self):
        changes = sync_state.get_changes(self.conn, self.device)
        self.assertIsNone(changes["play_playlist"])
        self.assertEqual(sorted(p["filename"] for p in changes["playlists"]), ["Run.m3u8", "Walk.m3u8"])

    def test_the_choice_is_named_by_its_file_and_the_list_is_unchanged(self):
        self._play(self.walk_pl[0])
        changes = sync_state.get_changes(self.conn, self.device)
        self.assertEqual(changes["play_playlist"], "Walk.m3u8")
        self.assertEqual(sorted(changes["playlists"][0]), ["content", "filename", "name"])

    def test_unselecting_the_playlist_goes_back_to_everything(self):
        self._play(self.walk_pl[0])
        sync_state.delete_selection(self.conn, self.run_pl[1])  # another one: kept
        self.assertEqual(self._stored(), self.walk_pl[0])
        sync_state.delete_selection(self.conn, self.walk_pl[1])
        self.assertIsNone(self._stored())
        # Selecting it again does not bring the old choice back.
        sync_state.create_selection(self.conn, "playlist", str(self.walk_pl[0]), self.user, [self.device])
        self.assertIsNone(sync_state.get_changes(self.conn, self.device)["play_playlist"])

    def test_unselecting_it_from_this_device_clears_it_while_another_keeps_it(self):
        # Selected for both devices and chosen on both; unselected from this
        # one only. "Selected for this device" is per device, not "anywhere".
        other, _ = sync_state.create_device(self.conn, self.user, "phone")
        sync_state.toggle_selection_device(self.conn, self.user, "playlist", str(self.walk_pl[0]), other, True)
        self._play(self.walk_pl[0])
        self.conn.execute("UPDATE devices SET play_playlist_id = ? WHERE id = ?", (self.walk_pl[0], other))
        self.conn.commit()
        sync_state.toggle_selection_device(self.conn, self.user, "playlist", str(self.walk_pl[0]), self.device, False)
        self.assertIsNone(self._stored())
        self.assertEqual(self.conn.execute("SELECT play_playlist_id FROM devices WHERE id = ?",
                                           (other,)).fetchone()[0], self.walk_pl[0])

    def test_deleting_the_playlist_goes_back_to_everything(self):
        self._play(self.walk_pl[0])
        playlist_sync.delete_trobar_playlist(self.conn, self.walk_pl[0])
        self.assertIsNone(self._stored())

    def test_a_playlist_row_deleted_without_its_selections_clears_it_too(self):
        # Every removal today goes through delete_selection first, so the
        # recompute has already cleared the choice; the foreign key is what
        # holds if a later path deletes the row alone. Forced here.
        self._play(self.walk_pl[0])
        self.conn.execute("DELETE FROM playlists WHERE id = ?", (self.walk_pl[0],))
        self.conn.commit()
        self.assertIsNone(self._stored())

    def test_a_replacement_device_keeps_the_choice(self):
        self._play(self.walk_pl[0])
        new, _ = sync_state.create_device(self.conn, self.user, "new watch")
        sync_state.transfer_device(self.conn, self.device, new)
        self.assertEqual(sync_state.get_changes(self.conn, new)["play_playlist"], "Walk.m3u8")

    def test_a_chosen_playlist_with_nothing_on_the_device_names_no_file(self):
        self._play(self.walk_pl[0])
        playlist_sync.set_trobar_playlist_tracks(self.conn, self.walk_pl[0], [])
        changes = sync_state.get_changes(self.conn, self.device)
        self.assertEqual([p["filename"] for p in changes["playlists"]], ["Run.m3u8"])
        self.assertIsNone(changes["play_playlist"])


if __name__ == "__main__":
    unittest.main()
