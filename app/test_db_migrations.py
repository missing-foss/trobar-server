#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""db.init_db()'s numbered migrations: each runs once, in order, recorded in
PRAGMA user_version; a database from a newer build stops the start; the
every-start maintenance still runs on every start."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db


def _user_version() -> int:
    with db.connection() as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def _set_user_version(version: int) -> None:
    with db.connection() as conn:
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("DATA_DIR", Path(tmp.name)), ("DB_PATH", Path(tmp.name) / "t.db")):
            patcher = mock.patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _patch_migrations(self, *steps):
        """The real migration 1 (the every-start steps need its schema),
        then these as migrations 2, 3, ..."""
        patcher = mock.patch.object(db, "MIGRATIONS", (db._migration_1, *steps))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_new_database_ends_at_the_latest_version(self):
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'tracks'").fetchone())

    def test_a_database_from_before_koito_gains_the_column(self):
        """users.koito_url arrives by its own numbered step, so a database
        that was one version behind gets it, its rows kept."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO users (username, maloja_url) VALUES ('alice', 'http://maloja.invalid')")
            conn.execute("ALTER TABLE users DROP COLUMN koito_api_key_enc")
            conn.execute("ALTER TABLE users DROP COLUMN koito_url")
            conn.commit()
        # The version before its step, wherever later steps put it.
        _set_user_version(db.MIGRATIONS.index(db._migrate_users_koito_url))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            row = conn.execute("SELECT username, maloja_url, koito_url FROM users").fetchone()
        self.assertEqual(("alice", "http://maloja.invalid", None), tuple(row))

    def test_a_database_from_before_the_last_finished_sync_gains_the_column(self):
        """devices.last_sync_completed_at arrives by its own numbered step:
        a database one version behind gets it, its devices kept."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO users (username) VALUES ('alice')")
            conn.execute("INSERT INTO devices (owner_user_id, name, api_token_hash) VALUES (1, 'Pixel', 'h')")
            conn.execute("ALTER TABLE devices DROP COLUMN last_sync_completed_at")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_devices_last_sync_completed_at))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            row = conn.execute("SELECT name, last_sync_completed_at FROM devices").fetchone()
        self.assertEqual(("Pixel", None), tuple(row))

    def test_a_database_from_before_the_last_ack_gains_the_column_from_its_downloaded_rows(self):
        """devices.last_ack_at arrives by its own numbered step, filled from
        the newest 'downloaded' row: a later row in another status is the
        server's own marking, not something the device confirmed."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO users (username) VALUES ('alice')")
            for name in ("Pixel", "Card", "Watch"):
                conn.execute("INSERT INTO devices (owner_user_id, name, api_token_hash) VALUES (1, ?, ?)",
                             (name, "h-" + name))
            for n in range(1, 4):
                conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                             "VALUES (?, 'A', 'B', ?, 1, 0)", (f"a/{n}.flac", str(n)))
            conn.executemany(
                "INSERT INTO device_track_state (device_id, track_id, status, updated_at) VALUES (?, ?, ?, ?)",
                [(1, 1, "downloaded", "2026-12-01 10:00:00"),
                 (1, 2, "downloaded", "2026-12-02 10:00:00"),
                 (1, 3, "removed", "2026-12-03 10:00:00"),
                 (2, 1, "pending", "2026-12-04 10:00:00")])
            conn.execute("ALTER TABLE devices DROP COLUMN last_ack_at")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_devices_last_ack_at))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            rows = conn.execute("SELECT name, last_ack_at FROM devices ORDER BY id").fetchall()
        self.assertEqual([("Pixel", "2026-12-02 10:00:00"), ("Card", None), ("Watch", None)],
                         [tuple(r) for r in rows])

    def test_a_database_from_before_the_album_artist_index_gains_it(self):
        """idx_tracks_album_artist_album arrives by its own numbered step: a
        database one version behind gets it, its tracks kept."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                         "VALUES ('a.flac', 'Alice', 'One', 'T', 1, 0)")
            conn.execute("DROP INDEX idx_tracks_album_artist_album")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_tracks_album_artist_index))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            count = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        self.assertIn("idx_tracks_album_artist_album", names)
        self.assertEqual(1, count)

    def test_a_database_from_before_the_koito_api_key_gains_the_column(self):
        """users.koito_api_key_enc arrives by its own numbered step: a
        database one version behind gets it, its rows kept."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO users (username, koito_url) VALUES ('alice', 'http://koito.invalid')")
            conn.execute("ALTER TABLE users DROP COLUMN koito_api_key_enc")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_users_koito_api_key))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            row = conn.execute("SELECT username, koito_url, koito_api_key_enc FROM users").fetchone()
        self.assertEqual(("alice", "http://koito.invalid", None), tuple(row))

    def test_a_database_from_before_the_artist_lookups_gains_the_table(self):
        """musicbrainz_artist_lookups arrives by its own numbered step: a
        database one version behind gets it, and can store a lookup."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("DROP TABLE musicbrainz_artist_lookups")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_musicbrainz_artist_lookups))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            conn.execute("INSERT INTO musicbrainz_artist_lookups (artist_key, mbid, looked_up_at)"
                         " VALUES ('alice band', NULL, '2026-12-02T00:00:00+00:00')")
            row = conn.execute("SELECT artist_key, mbid FROM musicbrainz_artist_lookups").fetchone()
        self.assertEqual(("alice band", None), tuple(row))

    def test_a_database_from_before_own_files_gains_the_column(self):
        """device_track_state.own_file arrives by its own numbered step: a
        database one version behind gets it, 0 on every row it had."""
        db.init_db()
        with db.connection() as conn:
            user = conn.execute("INSERT INTO users (username) VALUES ('alice')").lastrowid
            device = conn.execute("INSERT INTO devices (owner_user_id, name, api_token_hash) VALUES (?, 'p', 'h')",
                                  (user,)).lastrowid
            track = conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                                  "VALUES ('a.flac', 'A', 'B', 'C', 1, 0)").lastrowid
            conn.execute("INSERT INTO device_track_state (device_id, track_id, status) VALUES (?, ?, 'downloaded')",
                         (device, track))
            conn.execute("ALTER TABLE device_track_state DROP COLUMN own_file")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_device_own_files))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            row = conn.execute("SELECT status, own_file FROM device_track_state").fetchone()
        self.assertEqual(("downloaded", 0), tuple(row))

    def test_a_database_from_before_own_coverage_starts_from_what_it_knows(self):
        """On a device whose source of truth is the server, a person's own
        file still recorded is one a selection covered. On one that keeps its
        content that isn't known, and Trobar's own files never count."""
        db.init_db()
        with db.connection() as conn:
            user = conn.execute("INSERT INTO users (username) VALUES ('alice')").lastrowid
            track = conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                                 "VALUES ('a.flac', 'A', 'B', 'C', 1, 0)").lastrowid
            for name, truth, own in (("server", "server", 1), ("keeps", "device", 1), ("trobars", "server", 0)):
                device = conn.execute(
                    "INSERT INTO devices (owner_user_id, name, api_token_hash, source_of_truth) VALUES (?, ?, ?, ?)",
                    (user, name, name, truth)).lastrowid
                conn.execute("INSERT INTO device_track_state (device_id, track_id, status, own_file) "
                             "VALUES (?, ?, 'downloaded', ?)", (device, track, own))
            conn.execute("ALTER TABLE device_track_state DROP COLUMN own_coverage")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_device_own_coverage))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            rows = dict(conn.execute("SELECT d.name, s.own_coverage FROM device_track_state s "
                                     "JOIN devices d ON d.id = s.device_id").fetchall())
        self.assertEqual({"server": 1, "keeps": 0, "trobars": 0}, rows)

    def test_device_plays_takes_plays_outside_the_library_and_keeps_its_id_counter(self):
        """device_plays is rebuilt with a nullable track_id and a source: its
        plays survive as they were, and the next id still comes after every
        id play_sends may have marked, deleted plays' included."""
        db.init_db()
        with db.connection() as conn:
            user = conn.execute("INSERT INTO users (username) VALUES ('alice')").lastrowid
            conn.execute("DROP INDEX IF EXISTS idx_device_plays_unmatched")
            conn.execute("DROP TABLE device_plays")
            conn.execute("""
                CREATE TABLE device_plays (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    device_id INTEGER REFERENCES devices(id) ON DELETE SET NULL,
                    track_id INTEGER NOT NULL,
                    artist TEXT, title TEXT, album TEXT,
                    played_at TEXT NOT NULL,
                    UNIQUE (user_id, track_id, played_at)
                ) STRICT""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_device_plays_user_time ON device_plays(user_id, played_at)")
            for i in (1, 2, 3):
                conn.execute("INSERT INTO device_plays (user_id, track_id, artist, title, album, played_at) "
                             "VALUES (?, ?, 'Air', 'T', 'A', '2026-01-0' || ?)", (user, i, i))
            conn.execute("DELETE FROM device_plays WHERE id = 3")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_device_plays_by_metadata))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            rows = [tuple(r) for r in conn.execute("SELECT id, track_id, source FROM device_plays ORDER BY id")]
            self.assertEqual(rows, [(1, 1, None), (2, 2, None)])
            new = conn.execute("INSERT INTO device_plays (user_id, track_id, artist, title, played_at) "
                               "VALUES (?, NULL, 'Bob Fenn', 'Paper Moons', '2026-01-05')", (user,)).lastrowid
            self.assertEqual(new, 4)
            with self.assertRaises(Exception):
                conn.execute("INSERT INTO device_plays (user_id, track_id, artist, title, played_at) "
                             "VALUES (?, NULL, 'bob fenn', 'paper moons', '2026-01-05')", (user,))

    def test_a_database_from_before_failed_content_gains_the_column(self):
        """tracks.fingerprint_failed_content arrives by its own numbered step:
        a track that had already failed starts at 0, so it's tried once more."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime, "
                         "fingerprint_failed_at) VALUES ('a.flac', 'A', 'B', 'C', 1, 0, '2026-01-01')")
            conn.execute("ALTER TABLE tracks DROP COLUMN fingerprint_failed_content")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_tracks_fingerprint_failed_content))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            row = conn.execute("SELECT fingerprint_failed_at, fingerprint_failed_content FROM tracks").fetchone()
        self.assertEqual(("2026-01-01", 0), tuple(row))

    def test_a_database_from_before_failure_detail_gains_the_columns(self):
        """#847: the reason, first-try and damage columns arrive by their own
        numbered step. A failure already recorded starts with its last try as
        its first, and is tried once more so it gets a reason."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime, "
                         "fingerprint_failed_at, fingerprint_failed_content) "
                         "VALUES ('a.flac', 'A', 'B', 'C', 1, 0, '2026-01-01 10:00:00', 1)")
            conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime, fingerprint) "
                         "VALUES ('b.flac', 'A', 'B', 'D', 1, 0, 'AQAA')")
            for column in ("fingerprint_failed_reason", "fingerprint_failed_first_at",
                           "fingerprint_damage", "fingerprint_damaged_at"):
                conn.execute(f"ALTER TABLE tracks DROP COLUMN {column}")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_tracks_fingerprint_failure_detail))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            rows = [tuple(r) for r in conn.execute(
                "SELECT relative_path, fingerprint_failed_at, fingerprint_failed_first_at, "
                "fingerprint_failed_content, fingerprint_failed_reason, fingerprint_damage, "
                "fingerprint_damaged_at FROM tracks ORDER BY relative_path")]
        self.assertEqual(rows, [
            ("a.flac", "2026-01-01 10:00:00", "2026-01-01 10:00:00", 0, None, None, None),
            ("b.flac", None, None, 0, None, None, None)])

    def test_a_database_from_before_the_unreadable_files_list_gains_its_table(self):
        """#847: scan_unreadable_files arrives by its own numbered step."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("DROP TABLE scan_unreadable_files")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_scan_unreadable_files))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            columns = [r[1] for r in conn.execute("PRAGMA table_info(scan_unreadable_files)")]
        self.assertEqual(columns, ["relative_path", "reason", "first_at", "last_at"])

    def test_a_database_from_before_the_unreadable_folders_list_gains_its_table(self):
        """#847: scan_unreadable_folders arrives by its own numbered step."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("DROP TABLE scan_unreadable_folders")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_scan_unreadable_folders))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            columns = [r[1] for r in conn.execute("PRAGMA table_info(scan_unreadable_folders)")]
        self.assertEqual(columns, ["relative_path", "reason", "first_at", "last_at"])

    def test_playlists_shared_before_the_review_are_marked_and_stay_shared(self):
        """Only an owned, shared one is marked, once: a later start leaves
        the owner's choices alone."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO users (username) VALUES ('alice')")
            conn.execute("ALTER TABLE playlists DROP COLUMN shared_unreviewed")
            for title, owner, shared in (("old", 1, 1), ("private", 1, 0), ("nobody's", None, 1)):
                conn.execute("INSERT INTO playlists (title, owner_user_id, shared) VALUES (?, ?, ?)",
                             (title, owner, shared))
            conn.commit()

        def rows():
            with db.connection() as conn:
                return [tuple(r) for r in conn.execute(
                    "SELECT title, shared, shared_unreviewed FROM playlists ORDER BY id")]
        version = db.MIGRATIONS.index(db._migrate_playlists_shared_unreviewed)
        _set_user_version(version)
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        self.assertEqual(rows(), [("old", 1, 1), ("private", 0, 0), ("nobody's", 1, 0)])
        with db.connection() as conn:
            conn.execute("UPDATE playlists SET shared_unreviewed = 0")
            conn.commit()
        _set_user_version(version)
        db.init_db()
        self.assertEqual(rows()[0], ("old", 1, 0))

    def test_a_database_from_before_phones_sending_plays_gains_its_switch_log_and_marks(self):
        """The switch, the hand-out log and the "sent" marks arrive by their
        own numbered step: off, empty and unmarked for what was there."""
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO users (username) VALUES ('alice')")
            conn.execute("DROP TABLE play_key_handouts")
            conn.execute("ALTER TABLE users DROP COLUMN phones_send_plays")
            conn.execute("ALTER TABLE device_plays DROP COLUMN sent_direct")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_phone_play_keys))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            self.assertEqual(conn.execute("SELECT phones_send_plays FROM users").fetchone()[0], 0)
            self.assertIn("sent_direct", [r[1] for r in conn.execute("PRAGMA table_info(device_plays)")])
            columns = [r[1] for r in conn.execute("PRAGMA table_info(play_key_handouts)")]
        self.assertEqual(columns, ["id", "user_id", "device_id", "device_name", "target", "handed_at", "dropped_at"])

    def test_a_database_from_before_player_profiles_gains_the_columns(self):
        """devices.player_profile and detected_profile arrive by their own
        numbered step, NULL on a device that was there: nothing chosen,
        nothing found."""
        db.init_db()
        with db.connection() as conn:
            user = conn.execute("INSERT INTO users (username) VALUES ('alice')").lastrowid
            conn.execute("INSERT INTO devices (owner_user_id, name, api_token_hash) VALUES (?, 'p', 'h')", (user,))
            conn.execute("ALTER TABLE devices DROP COLUMN player_profile")
            conn.execute("ALTER TABLE devices DROP COLUMN detected_profile")
            conn.commit()
        _set_user_version(db.MIGRATIONS.index(db._migrate_devices_player_profile))
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            row = conn.execute("SELECT name, player_profile, detected_profile FROM devices").fetchone()
        self.assertEqual(("p", None, None), tuple(row))

    def test_each_migration_runs_once(self):
        calls = []
        self._patch_migrations(lambda conn: calls.append(2), lambda conn: calls.append(3))
        db.init_db()
        db.init_db()
        self.assertEqual(calls, [2, 3])
        self.assertEqual(_user_version(), 3)

    def test_only_the_missing_migrations_run(self):
        calls = []
        self._patch_migrations(lambda conn: calls.append(2), lambda conn: calls.append(3))
        db.init_db()
        _set_user_version(2)
        calls.clear()
        db.init_db()
        self.assertEqual(calls, [3])

    def test_a_failing_migration_keeps_the_ones_before_it(self):
        def first(conn):
            conn.execute("CREATE TABLE first_step (v TEXT)")

        def second(conn):
            conn.execute("CREATE TABLE second_step (v TEXT)")
            raise RuntimeError("boom")

        self._patch_migrations(first, second)
        with self.assertRaises(RuntimeError):
            db.init_db()
        # The first is committed with its version; the second left nothing.
        self.assertEqual(_user_version(), 2)
        with db.connection() as conn:
            names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master")}
        self.assertIn("first_step", names)
        self.assertNotIn("second_step", names)

    def test_a_database_from_a_newer_build_stops_the_start(self):
        _set_user_version(len(db.MIGRATIONS) + 1)
        with self.assertRaises(SystemExit) as raised:
            db.init_db()
        message = str(raised.exception.code)
        self.assertIn(f"schema version {len(db.MIGRATIONS) + 1}", message)
        self.assertIn(f"up to {len(db.MIGRATIONS)}", message)
        # Nothing was run against it.
        with db.connection() as conn:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'tracks'").fetchone())
        self.assertEqual(_user_version(), len(db.MIGRATIONS) + 1)

    def test_the_every_start_maintenance_runs_on_every_start(self):
        with mock.patch.object(db, "_refresh_norms", wraps=db._refresh_norms) as refresh:
            db.init_db()
            db.init_db()
        self.assertEqual(refresh.call_count, 2)

    def test_a_link_less_basket_item_is_removed_at_every_start(self):
        # Replacing a device still leaves one behind, so this is not a
        # one-off cleanup.
        db.init_db()
        with db.connection() as conn:
            uid = conn.execute("INSERT INTO users (username) VALUES ('u')").lastrowid
            conn.execute("INSERT INTO basket_items (user_id, type, target) VALUES (?, 'album', 'x')", (uid,))
            conn.commit()
        db.init_db()
        with db.connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM basket_items").fetchone()[0], 0)

    def test_an_android_device_becomes_a_phone_at_every_start(self):
        # Rows written as 'android' while the API still accepted it.
        db.init_db()
        with db.connection() as conn:
            uid = conn.execute("INSERT INTO users (username) VALUES ('u')").lastrowid
            conn.execute("INSERT INTO devices (owner_user_id, name, device_type, api_token_hash) "
                         "VALUES (?, 'd', 'android', 'h')", (uid,))
            conn.commit()
        db.init_db()
        with db.connection() as conn:
            self.assertEqual(conn.execute("SELECT device_type FROM devices").fetchone()[0], "phone")

    def _orphan_device(self):
        """A device whose owner is gone: the kind of orphan a real database
        collects, written with foreign keys off as an old bug would have."""
        with db.connection() as conn:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute("INSERT INTO devices (owner_user_id, name, api_token_hash) "
                         "VALUES (999, 'orphan', 'h')")
            conn.commit()

    def test_an_orphan_the_database_already_had_does_not_stop_a_migration(self):
        db.init_db()
        self._orphan_device()
        ran = []
        self._patch_migrations(lambda conn: ran.append(2))
        _set_user_version(1)
        db.init_db()
        self.assertEqual(ran, [2])
        self.assertEqual(_user_version(), 2)

    def test_a_migration_that_orphans_rows_is_rolled_back(self):
        db.init_db()
        with db.connection() as conn:
            uid = conn.execute("INSERT INTO users (username) VALUES ('u')").lastrowid
            conn.execute("INSERT INTO devices (owner_user_id, name, api_token_hash) "
                         "VALUES (?, 'd', 'h')", (uid,))
            conn.commit()
        self._orphan_device()  # one old orphan, which is not this step's doing

        def orphaning(conn):
            conn.execute("DELETE FROM users")

        self._patch_migrations(orphaning)
        _set_user_version(1)
        with self.assertRaises(RuntimeError):
            db.init_db()
        self.assertEqual(_user_version(), 1)
        with db.connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_a_migration_that_fails_after_dropping_a_table_keeps_the_table(self):
        # What a crash in the middle of a rebuild looks like: the old table is
        # already dropped when it stops.
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO users (username) VALUES ('kept')")
            conn.commit()

        def interrupted(conn):
            conn.execute("CREATE TABLE users_new (id INTEGER)")
            conn.execute("DROP TABLE users")
            raise RuntimeError("stopped mid-rebuild")

        self._patch_migrations(interrupted)
        _set_user_version(1)
        with self.assertRaises(RuntimeError):
            db.init_db()
        with db.connection() as conn:
            self.assertEqual([r["username"] for r in conn.execute("SELECT username FROM users")],
                             ["kept"])
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'users_new'").fetchone())

    def test_a_database_from_before_strict_tables_is_rebuilt_by_its_own_step(self):
        from test_db_strict import _LEGACY_TRACKS
        with db.connection() as conn:
            conn.executescript(_LEGACY_TRACKS)
            conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                         "VALUES ('a/b.flac', 'A', 'B', 'T', 1, 1.0)")
            conn.commit()
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            self.assertIn("STRICT", conn.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'tracks'").fetchone()[0].upper())
            self.assertEqual(conn.execute("SELECT relative_path FROM tracks").fetchone()[0],
                             "a/b.flac")

    def test_a_database_from_before_versioning_keeps_its_rows(self):
        # What every existing install looks like on its first start with
        # this build: the full schema, its data, and user_version 0.
        db.init_db()
        with db.connection() as conn:
            conn.execute("INSERT INTO users (username, is_admin) VALUES ('kept', 1)")
            conn.execute("PRAGMA user_version = 0")
            conn.commit()
        db.init_db()
        self.assertEqual(_user_version(), len(db.MIGRATIONS))
        with db.connection() as conn:
            self.assertEqual(
                [r["username"] for r in conn.execute("SELECT username FROM users")], ["kept"])


def _shape(conn) -> dict:
    """Every table's column names and every index's name: what a migration
    must bring an older database to."""
    shape: dict = {}
    for row in conn.execute("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"):
        if row["type"] == "table":
            shape[("table", row["name"])] = sorted(
                c["name"] for c in conn.execute(f"PRAGMA table_info({row['name']})"))
        elif row["type"] == "index":
            shape[("index", row["name"])] = None
    return shape


class UpgradeMatchesNewTests(unittest.TestCase):
    """A database from an earlier build, upgraded, has exactly what a new one
    has. Migration 1 runs only on a database below version 1, so a column
    added to SCHEMA or _MIGRATIONS alone reaches new databases and never an
    existing one; only a new numbered migration reaches both."""

    def test_a_version_4_database_upgrades_to_the_shape_of_a_new_one(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fresh, old = Path(tmp.name) / "fresh.db", Path(tmp.name) / "old.db"
        with mock.patch.object(db, "DATA_DIR", Path(tmp.name)), mock.patch.object(db, "DB_PATH", fresh):
            db.init_db()
            with db.connection() as conn:
                want = _shape(conn)
        fixture = (Path(__file__).parent / "testdata" / "schema-v4.sql").read_text()
        with mock.patch.object(db, "DATA_DIR", Path(tmp.name)), mock.patch.object(db, "DB_PATH", old):
            with db.connection() as conn:
                conn.executescript(fixture)
                conn.execute("PRAGMA user_version = 4")
                conn.commit()
            db.init_db()
            with db.connection() as conn:
                got = _shape(conn)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], len(db.MIGRATIONS))
        self.assertEqual({k: v for k, v in want.items() if got.get(k) != v},
                         {}, "a new database has these and an upgraded one does not")
        self.assertEqual(set(got) - set(want), set())


class SubsonicOwnersMigrationTests(unittest.TestCase):
    """A real version-4 database gains the Navidrome owner columns, and its
    users and playlists keep everything they had: an existing playlist is
    not private."""

    def test_a_version_4_database_gains_the_columns(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fixture = (Path(__file__).parent / "testdata" / "schema-v4.sql").read_text()
        with mock.patch.object(db, "DATA_DIR", Path(tmp.name)), \
                mock.patch.object(db, "DB_PATH", Path(tmp.name) / "old.db"):
            with db.connection() as conn:
                conn.executescript(fixture)
                conn.execute("PRAGMA user_version = 4")
                conn.execute("INSERT INTO users (username) VALUES ('alice')")
                conn.execute("INSERT INTO playlists (title, source_provider) VALUES ('Road Trip', 'subsonic')")
                conn.commit()
            db.init_db()
            with db.connection() as conn:
                user = conn.execute("SELECT username, subsonic_username FROM users "
                                    "WHERE username = 'alice'").fetchone()
                playlist = conn.execute("SELECT title, source_owner, source_private FROM playlists "
                                        "WHERE title = 'Road Trip'").fetchone()
        self.assertEqual(tuple(user), ("alice", None))
        self.assertEqual(tuple(playlist), ("Road Trip", None, 0))


class TracksArtistMbidsMigrationTests(unittest.TestCase):
    """A real version-4 database gains the artists' MusicBrainz id columns,
    empty, and its tracks keep everything they had."""

    def test_a_version_4_database_gains_the_columns(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fixture = (Path(__file__).parent / "testdata" / "schema-v4.sql").read_text()
        with mock.patch.object(db, "DATA_DIR", Path(tmp.name)), \
                mock.patch.object(db, "DB_PATH", Path(tmp.name) / "old.db"):
            with db.connection() as conn:
                conn.executescript(fixture)
                conn.execute("PRAGMA user_version = 4")
                conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                             "VALUES ('A/B/01.flac', 'Les Ondes Calmes', 'First Light', 'One', 1, 0)")
                conn.commit()
            db.init_db()
            with db.connection() as conn:
                row = conn.execute("SELECT artist, title, artist_mbid, album_artist_mbid FROM tracks").fetchone()
        self.assertEqual(tuple(row), ("Les Ondes Calmes", "One", None, None))


class SetupCompletedForOldInstallsTests(unittest.TestCase):
    """An install older than the setup wizard, on a real version-4 database,
    and every install that must keep going through the wizard."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("DATA_DIR", Path(tmp.name)), ("DB_PATH", Path(tmp.name) / "t.db")):
            patcher = mock.patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _old_database(self, user=True, tracks=0, scans=(), flag=None):
        fixture = (Path(__file__).parent / "testdata" / "schema-v4.sql").read_text()
        with db.connection() as conn:
            conn.executescript(fixture)
            conn.execute("PRAGMA user_version = 4")
            if user:
                conn.execute("INSERT INTO users (username) VALUES ('u')")
            for i in range(tracks):
                conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                             "VALUES (?, 'A', 'B', 'T', 1, 0)", (f"{i}.flac",))
            for state in scans:
                conn.execute("INSERT INTO jobs (type, state) VALUES ('library_scan', ?)", (state,))
            if flag is not None:
                conn.execute("INSERT INTO app_config (key, value) VALUES ('setup_completed', ?)", (flag,))
            conn.commit()

    def _flag(self):
        db.init_db()
        with db.connection() as conn:
            return db.get_config(conn, "setup_completed")

    def test_a_user_and_a_finished_scan_set_it(self):
        self._old_database(scans=("done",))
        self.assertEqual(self._flag(), "1")

    def test_a_user_and_tracks_set_it_once_the_scan_job_has_been_pruned(self):
        self._old_database(tracks=2)
        self.assertEqual(self._flag(), "1")

    def test_a_scan_under_way_is_not_a_finished_one(self):
        for state in ("queued", "running"):
            with self.subTest(state=state):
                db.DB_PATH.unlink(missing_ok=True)
                self._old_database(tracks=2, scans=(state,))
                self.assertIsNone(self._flag())

    def test_a_finished_scan_counts_with_another_under_way(self):
        for state in ("queued", "running"):
            with self.subTest(state=state):
                db.DB_PATH.unlink(missing_ok=True)
                self._old_database(scans=("done", state))
                self.assertEqual(self._flag(), "1")

    def test_a_failed_scan_with_nothing_read_does_not_set_it(self):
        self._old_database(scans=("failed",))
        self.assertIsNone(self._flag())

    def test_a_user_alone_does_not_set_it(self):
        self._old_database()
        self.assertIsNone(self._flag())

    def test_a_library_with_no_user_does_not_set_it(self):
        self._old_database(user=False, tracks=2, scans=("done",))
        self.assertIsNone(self._flag())

    def test_deleted_tracks_are_no_library(self):
        self._old_database(tracks=1)
        with db.connection() as conn:
            conn.execute("UPDATE tracks SET deleted_at = datetime('now')")
            conn.commit()
        self.assertIsNone(self._flag())

    def test_a_fresh_install_does_not_get_it(self):
        self.assertIsNone(self._flag())
        with db.connection() as conn:
            self.assertEqual(db.get_config(conn, "playlist_sync_interval_hours"), "6")

    def test_an_install_with_the_flag_already_set_keeps_it(self):
        self._old_database(tracks=1, scans=("done",), flag="by hand")
        self.assertEqual(self._flag(), "by hand")

    def test_an_old_install_stays_without_a_schedule_it_never_chose(self):
        self._old_database(tracks=1)
        self._flag()
        with db.connection() as conn:
            self.assertEqual(db.get_config(conn, "playlist_sync_interval_hours"), "0")


if __name__ == "__main__":
    unittest.main()


class SelectionLookupUsesAnIndexTests(unittest.TestCase):
    """Finding an artist's or an album's tracks must not scan the library:
    a device recompute runs one such lookup per selection, and scanning held
    the write lock for 24 s on a 40,000-track library during a basket send.
    Checked on the statements the resolver really runs, against a database
    built by every migration."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("DATA_DIR", Path(tmp.name)), ("DB_PATH", Path(tmp.name) / "t.db")):
            patcher = mock.patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        db.init_db()

    def _plans(self, sel_type, target, **kwargs):
        import selection_store
        statements: list[str] = []
        with db.connection() as conn:
            conn.set_trace_callback(statements.append)
            selection_store._resolve_selection_track_ids(conn, sel_type, target, **kwargs)
            conn.set_trace_callback(None)
            self.assertEqual(1, len(statements))
            return [r["detail"] for r in conn.execute("EXPLAIN QUERY PLAN " + statements[0])]

    def test_an_artist_lookup_searches_indexes(self):
        for include_deleted in (False, True):
            plan = self._plans("artist", "Alice", include_deleted=include_deleted)
            self.assertFalse([d for d in plan if d.startswith("SCAN")], plan)

    def test_an_album_lookup_searches_indexes(self):
        for include_deleted in (False, True):
            plan = self._plans("album", "Alice||One", include_deleted=include_deleted)
            self.assertFalse([d for d in plan if d.startswith("SCAN")], plan)
