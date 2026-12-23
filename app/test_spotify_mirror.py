#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mirrors of Spotify playlists: only the ones the member's account made.
A real playlist sync stops the mirrors of a followed playlist, deletes their
copies and leaves the member's own alone; the bell says so once."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_routes  # noqa: F401  (sets DATA_DIR before main is imported)

import db
import main
import mirror_jellyfin
import mirror_sinks
import notifications
import playlist_sync
import spotify_client
import spotify_mirror
import sync_state

_FLAGS = tuple(s.enabled_column for s in mirror_sinks.SINKS)


class _NoPlaylists:
    def list_playlists(self):
        return {"status": "ok", "playlists": []}

    def get_playlist_tracks(self, title, source_playlist_id=None, **_kwargs):
        return {"status": "ok", "tracks": []}


class SpotifyMirrorTests(unittest.TestCase):

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-spotify-mirror-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        self.conn = db.get_conn()
        db.set_config(self.conn, "music_root", str(self._tmp / "no-such-music"))
        db.set_config(self.conn, "spotify_client_id", "cid")
        db.set_config(self.conn, "spotify_client_secret", "csec")
        db.set_config(self.conn, "experimental_spotify_enabled", "1")
        cur = self.conn.execute("INSERT INTO users (username, spotify_refresh_token, spotify_user_id) "
                                "VALUES ('alice', 'alice-rt', 'alice-sp')")
        self.alice = sync_state._new_id(cur)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        shutil.rmtree(self._tmp)

    def _sync(self, listed):
        """One real playlist sync of alice's account; `listed` maps a Spotify
        playlist id to the Spotify user who made it."""
        def listing(_access_token):
            return {"status": "ok", "playlists": [{"id": i, "title": i, "owner": o} for i, o in listed.items()]}

        def tracks(title, source_playlist_id=None, **_kwargs):
            return {"status": "ok", "tracks": [{"position": 0, "artist": "Artist", "title": "Song",
                                                "album": "Album", "isrc": "XX0000000001"}]}
        with mock.patch.object(spotify_client, "refresh_access_token", side_effect=lambda _i, _s, rt: ("at", rt)), \
                mock.patch.object(spotify_client, "list_playlists", side_effect=listing), \
                mock.patch.object(spotify_client, "get_playlist_tracks", side_effect=tracks):
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")

    def _pid(self, spotify_id):
        return self.conn.execute("SELECT id FROM playlists WHERE source_provider = 'spotify' "
                                 "AND source_playlist_id = ?", (spotify_id,)).fetchone()[0]

    def _row(self, pid):
        return self.conn.execute(f"SELECT {', '.join(_FLAGS)}, spotify_mirrors_stopped_at "
                                 "FROM playlists WHERE id = ?", (pid,)).fetchone()

    def _mirror(self, pid, *columns):
        self.conn.execute(f"UPDATE playlists SET {', '.join(f'{c} = 1' for c in columns)} WHERE id = ?", (pid,))
        self.conn.commit()

    def test_a_sync_stops_the_mirrors_of_a_followed_playlist_and_keeps_the_own_ones(self):
        listed = {"mine": "alice-sp", "followed": "bob-sp"}
        self._sync(listed)
        mine, followed = self._pid("mine"), self._pid("followed")
        self._mirror(mine, "jellyfin_mirror_enabled")
        self._mirror(followed, "jellyfin_mirror_enabled", "plex_mirror_enabled")

        with mock.patch.object(mirror_jellyfin, "write_mirror") as write, \
                mock.patch.object(mirror_jellyfin, "delete_mirror") as delete, \
                mock.patch.object(mirror_sinks.BY_KEY["plex"].backend, "delete_mirror") as plex_delete:
            self._sync(listed)

        self.assertEqual([c.args[1] for c in delete.call_args_list], [followed])
        self.assertEqual([c.args[1] for c in plex_delete.call_args_list], [followed])
        self.assertIn(mine, [c.args[1] for c in write.call_args_list])
        row = self._row(followed)
        self.assertEqual([row[c] for c in _FLAGS], [0] * len(_FLAGS))
        self.assertIsNotNone(row["spotify_mirrors_stopped_at"])
        row = self._row(mine)
        self.assertEqual(row["jellyfin_mirror_enabled"], 1)
        self.assertIsNone(row["spotify_mirrors_stopped_at"])

    def test_a_followed_playlist_without_mirrors_is_left_unstamped(self):
        self._sync({"followed": "bob-sp"})
        self._sync({"followed": "bob-sp"})
        self.assertIsNone(self._row(self._pid("followed"))["spotify_mirrors_stopped_at"])

    def test_a_listing_without_the_maker_counts_as_followed(self):
        self._sync({"unknown": None})
        pid = self._pid("unknown")
        self._mirror(pid, "mirror_enabled")
        self._sync({"unknown": None})
        self.assertEqual(self._row(pid)["mirror_enabled"], 0)

    def test_a_playlist_the_member_now_made_keeps_its_mirror(self):
        # The maker is read at each sync: a playlist whose ownership moved to
        # alice on Spotify is hers from that sync on.
        self._sync({"moved": "bob-sp"})
        pid = self._pid("moved")
        self._mirror(pid, "mirror_enabled")
        self._sync({"moved": "alice-sp"})
        self.assertEqual(self._row(pid)["mirror_enabled"], 1)

    def test_other_sources_are_not_touched(self):
        cur = self.conn.execute("INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id, "
                                "source_owner, mirror_enabled) VALUES ('Link', 'spotify_public', 'x', ?, 'bob-sp', 1)",
                                (self.alice,))
        pid = sync_state._new_id(cur)
        self.conn.commit()
        self.assertFalse(spotify_mirror.refused(self.conn, pid))
        self.assertFalse(spotify_mirror.stop_followed(self.conn, pid))
        self.assertEqual(self._row(pid)["mirror_enabled"], 1)

    def test_the_bell_tells_the_owner_once(self):
        self._sync({"f1": "bob-sp", "f2": "bob-sp"})
        f1, f2 = self._pid("f1"), self._pid("f2")
        self._mirror(f1, "mirror_enabled")
        self.assertEqual(self._notes(self.alice), [])
        self._sync({"f1": "bob-sp", "f2": "bob-sp"})

        notes = self._notes(self.alice)
        self.assertEqual([(n["kind"], n["params"]["count"]) for n in notes], [("spotify_mirrors_stopped", 1)])
        cur = self.conn.execute("INSERT INTO users (username) VALUES ('bob')")
        self.assertEqual(self._notes(sync_state._new_id(cur)), [])

        # The stop as an earlier sync made it, so the next one is later.
        self.conn.execute("UPDATE playlists SET spotify_mirrors_stopped_at = '2000-01-01 00:00:00' WHERE id = ?",
                          (f1,))
        self.conn.commit()
        notes = self._notes(self.alice)
        notifications.dismiss(self.conn, self.alice, notes[0]["key"], notes[0]["instance"])
        self.assertEqual(self._notes(self.alice), [])
        self._sync({"f1": "bob-sp", "f2": "bob-sp"})
        self.assertEqual(self._notes(self.alice), [], "a sync that stopped nothing made a new occurrence")

        # Another playlist's mirrors stopped later: a new occurrence.
        self._mirror(f2, "mirror_enabled")
        self._sync({"f1": "bob-sp", "f2": "bob-sp"})
        self.assertEqual([n["params"]["count"] for n in self._notes(self.alice)], [2])

    def _notes(self, user):
        with main.app.test_request_context():
            mine = notifications.for_user(self.conn, user, False)["mine"]
        return [n for n in mine if n["kind"] == "spotify_mirrors_stopped"]


if __name__ == "__main__":
    unittest.main()
