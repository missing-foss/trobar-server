#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep a copy: a member's own Spotify playlists kept as playlists of their
own, before Disconnect (a new playlist beside the Spotify one) or at it
(the Spotify playlist becomes theirs in place). What a copy keeps, what it
doesn't, and which playlists may be kept."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db
import playlist_sync
import spotify_client
import spotify_forget
import spotify_keep
import sync_state


def _report(*_args, **_kwargs):
    pass


class _NoPlaylists:
    def list_playlists(self):
        return {"status": "ok", "playlists": []}

    def get_playlist_tracks(self, title, source_playlist_id=None, **_kwargs):
        return {"status": "ok", "tracks": []}


class SpotifyKeepTests(unittest.TestCase):

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-spotify-keep-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        self.conn = db.get_conn()
        db.set_config(self.conn, "music_root", str(self._tmp / "no-such-music"))
        self.conn.commit()
        self.alice = self._user("alice", linked=True)
        cur = self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, title, album, size, mtime) "
            "VALUES ('a/one.flac', 'Lib Artist', 'Lib One', 'Lib Album', 1, 1)")
        self.track = sync_state._new_id(cur)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        shutil.rmtree(self._tmp)

    def _user(self, name, linked=False):
        cur = self.conn.execute("INSERT INTO users (username) VALUES (?)", (name,))
        user = sync_state._new_id(cur)
        if linked:
            self.conn.execute("UPDATE users SET spotify_refresh_token = ?, spotify_user_id = ? WHERE id = ?",
                              (f"{name}-rt", f"{name}-sp", user))
        self.conn.commit()
        return user

    def _seed(self, owner, title="Road trip", maker="alice-sp"):
        """A Spotify playlist of `owner`'s made by Spotify user `maker`: one
        entry matched to the library, then one missing (with an ISRC in its
        unresolved row)."""
        cur = self.conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id, source_owner, "
            "shared, last_synced_at) VALUES (?, 'spotify', ?, ?, ?, 1, datetime('now'))",
            (title, f"sp-{title}", owner, maker))
        pid = sync_state._new_id(cur)
        self.conn.execute("INSERT INTO playlist_tracks (playlist_id, position, artist, title, album, matched_track_id) "
                          "VALUES (?, 0, 'Sp Artist', 'Sp One', 'Sp Album', ?)", (pid, self.track))
        self.conn.execute("INSERT INTO playlist_tracks (playlist_id, position, artist, title, album) "
                          "VALUES (?, 1, 'Sp Artist', 'Sp Missing', 'Sp Album')", (pid,))
        self.conn.execute("INSERT INTO unresolved_playlist_tracks (playlist_id, position, artist, title, album, isrc) "
                          "VALUES (?, 1, 'Sp Artist', 'Sp Missing', 'Sp Album', 'XX0000000002')", (pid,))
        self.conn.commit()
        return pid

    def _entries(self, pid):
        return [tuple(r) for r in self.conn.execute(
            "SELECT position, artist, title, album, matched_track_id FROM playlist_tracks "
            "WHERE playlist_id = ? ORDER BY position", (pid,))]

    def _row(self, pid):
        return self.conn.execute("SELECT * FROM playlists WHERE id = ?", (pid,)).fetchone()

    # Which playlists are the member's own.

    def test_own_is_made_by_the_linked_account(self):
        own = self._seed(self.alice)
        self._seed(self.alice, title="Followed", maker="someone-else")
        self._seed(self.alice, title="Not read yet", maker=None)
        bob = self._user("bob", linked=True)
        self._seed(bob, title="Bob's", maker="alice-sp")  # alice's Spotify id, but bob's row
        self.assertEqual(spotify_keep.own_playlist_ids(self.conn, self.alice), [own])
        self.assertEqual(spotify_keep.own_playlist_ids(self.conn, bob), [])
        self.assertEqual(spotify_keep.summary(self.conn, self.alice),
                         {"own": 1, "own_missing": 1, "kept": 0, "followed": 1, "unknown": 1, "total": 3})

    def test_nothing_is_own_without_a_link(self):
        self._seed(self.alice)
        self.conn.execute("UPDATE users SET spotify_refresh_token = NULL, spotify_user_id = NULL WHERE id = ?",
                          (self.alice,))
        self.conn.commit()
        self.assertEqual(spotify_keep.own_playlist_ids(self.conn, self.alice), [])

    # A copy while connected.

    def test_a_copy_is_a_new_playlist_of_their_own(self):
        pid = self._seed(self.alice)
        new = spotify_keep.copy_playlist(self.conn, self.alice, pid, keep_missing=True)
        self.assertNotEqual(new, pid)
        row = self._row(new)
        self.assertEqual((row["title"], row["source_provider"], row["owner_user_id"], row["shared"]),
                         ("Road trip", "trobar", self.alice, 0))
        self.assertIsNone(row["source_owner"])
        self.assertNotEqual(row["source_playlist_id"], "sp-Road trip")
        # The matched entry takes the library's words; the missing one keeps
        # artist and title only.
        self.assertEqual(self._entries(new), [
            (0, "Lib Artist", "Lib One", "Lib Album", self.track),
            (1, "Sp Artist", "Sp Missing", None, None)])
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM unresolved_playlist_tracks WHERE playlist_id = ?", (new,)).fetchone()[0], 0)
        # The Spotify playlist is untouched and goes on syncing.
        self.assertEqual(self._row(pid)["source_provider"], "spotify")
        self.assertEqual(len(self._entries(pid)), 2)

    def test_missing_entries_can_be_left_out(self):
        pid = self._seed(self.alice)
        new = spotify_keep.copy_playlist(self.conn, self.alice, pid, keep_missing=False)
        self.assertEqual(self._entries(new), [(0, "Lib Artist", "Lib One", "Lib Album", self.track)])

    def test_copy_own_copies_only_their_own(self):
        self._seed(self.alice)
        self._seed(self.alice, title="Mine too")
        self._seed(self.alice, title="Followed", maker="someone-else")
        ids = spotify_keep.copy_own(self.conn, self.alice, keep_missing=True)
        self.assertEqual(sorted(self._row(i)["title"] for i in ids), ["Mine too", "Road trip"])

    # At Disconnect.

    def test_disconnect_keeps_own_in_place_and_the_rest_goes(self):
        own = self._seed(self.alice)
        followed = self._seed(self.alice, title="Followed", maker="someone-else")
        device, _ = sync_state.create_device(self.conn, self.alice, "alice-phone")
        sel = self.conn.execute("INSERT INTO selections (type, target, created_by_user_id) VALUES ('playlist', ?, ?)",
                                (str(own), self.alice)).lastrowid
        self.conn.execute("INSERT INTO selection_devices (selection_id, device_id) VALUES (?, ?)", (sel, device))
        self.conn.execute("UPDATE playlists SET jellyfin_mirror_enabled = 1, jellyfin_mirror_remote_id = 'jf-1' "
                          "WHERE id = ?", (own,))
        self.conn.commit()

        self.assertEqual(spotify_keep.convert_own(self.conn, self.alice), 1)
        self.conn.execute("UPDATE users SET spotify_refresh_token = NULL, spotify_user_id = NULL WHERE id = ?",
                          (self.alice,))
        self.conn.commit()
        spotify_forget.run_job({}, _report)

        row = self._row(own)
        self.assertEqual(row["source_provider"], "trobar")
        self.assertIsNone(row["source_owner"])
        self.assertNotEqual(row["source_playlist_id"], "sp-Road trip")
        self.assertEqual(row["shared"], 1, "a member's sharing choice stays")
        self.assertEqual((row["jellyfin_mirror_enabled"], row["jellyfin_mirror_remote_id"]), (1, "jf-1"))
        self.assertEqual(self._entries(own), [
            (0, "Lib Artist", "Lib One", "Lib Album", self.track),
            (1, "Sp Artist", "Sp Missing", None, None)])
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM unresolved_playlist_tracks WHERE playlist_id = ?", (own,)).fetchone()[0], 0,
            "no ISRC stays")
        self.assertIsNotNone(self.conn.execute(
            "SELECT 1 FROM selections WHERE id = ?", (sel,)).fetchone(), "its device keeps it")
        self.assertIsNone(self._row(followed), "a followed playlist is deleted")

    # A copy kept while connected, then Disconnect.

    def _disconnect(self, keep):
        if keep:
            spotify_keep.convert_own(self.conn, self.alice)
        self.conn.execute("UPDATE users SET spotify_refresh_token = NULL, spotify_user_id = NULL WHERE id = ?",
                          (self.alice,))
        self.conn.commit()
        spotify_forget.run_job({}, _report)

    def _titles(self):
        return sorted((r["title"], r["source_provider"]) for r in self.conn.execute(
            "SELECT title, source_provider FROM playlists WHERE owner_user_id = ?", (self.alice,)))

    def test_a_copy_kept_earlier_is_not_kept_again_at_disconnect(self):
        own = self._seed(self.alice)
        self._seed(self.alice, title="Mine too")
        copy = spotify_keep.copy_playlist(self.conn, self.alice, own, keep_missing=True)
        self.assertEqual(self._row(own)["kept_copy_id"], copy)
        self.assertEqual(spotify_keep.own_playlist_ids(self.conn, self.alice, not_kept=True),
                         [self._row(i)["id"] for i in spotify_keep.own_playlist_ids(self.conn, self.alice)
                          if i != own])

        self._disconnect(keep=True)

        self.assertEqual(self._titles(), [("Mine too", "trobar"), ("Road trip", "trobar")],
                         "one Road trip: the copy, not the copy and the converted original")
        self.assertIsNotNone(self._row(copy))
        self.assertIsNone(self._row(own), "the original goes with the rest")

    def test_copy_all_then_disconnect_keeps_each_once(self):
        self._seed(self.alice)
        spotify_keep.copy_own(self.conn, self.alice, keep_missing=True)
        self._disconnect(keep=True)
        self.assertEqual(self._titles(), [("Road trip", "trobar")])

    def test_a_deleted_copy_no_longer_counts_as_kept(self):
        own = self._seed(self.alice)
        copy = spotify_keep.copy_playlist(self.conn, self.alice, own, keep_missing=True)
        self.conn.execute("DELETE FROM playlists WHERE id = ?", (copy,))
        self.conn.commit()
        self.assertEqual(spotify_keep.summary(self.conn, self.alice)["kept"], 0)
        self._disconnect(keep=True)
        self.assertEqual(self._titles(), [("Road trip", "trobar")], "kept at Disconnect after all")

    def test_copy_own_skips_what_is_already_kept(self):
        own = self._seed(self.alice)
        self._seed(self.alice, title="Mine too")
        spotify_keep.copy_playlist(self.conn, self.alice, own, keep_missing=True)
        ids = spotify_keep.copy_own(self.conn, self.alice, keep_missing=True)
        self.assertEqual([self._row(i)["title"] for i in ids], ["Mine too"])
        self.assertEqual(spotify_keep.copy_own(self.conn, self.alice, keep_missing=True), [])

    def test_summary_counts_kept_apart(self):
        own = self._seed(self.alice)
        self._seed(self.alice, title="Mine too")
        self._seed(self.alice, title="Followed", maker="someone-else")
        spotify_keep.copy_playlist(self.conn, self.alice, own, keep_missing=True)
        self.assertEqual(spotify_keep.summary(self.conn, self.alice),
                         {"own": 1, "own_missing": 1, "kept": 1, "followed": 1, "unknown": 0, "total": 3})

    def test_convert_own_does_not_commit(self):
        own = self._seed(self.alice)
        spotify_keep.convert_own(self.conn, self.alice)
        self.conn.rollback()
        self.assertEqual(self._row(own)["source_provider"], "spotify")

    # A sync that read the playlist before it was kept.

    def test_a_sync_does_not_take_a_kept_playlist_back(self):
        own = self._seed(self.alice)
        db.set_config(self.conn, "spotify_client_id", "cid")
        db.set_config(self.conn, "spotify_client_secret", "csec")
        db.set_config(self.conn, "experimental_spotify_enabled", "1")
        self.conn.commit()
        real = playlist_sync._sync_one_playlist

        test = self

        class KeptMeanwhile:
            """The sync's connection, with Disconnect and Keep copies landing
            between its lookup of the row and its write."""

            def __init__(self, conn):
                self._conn = conn

            def __getattr__(self, name):
                return getattr(self._conn, name)

            def execute(self, sql, *args):
                if sql.startswith("UPDATE playlists SET title = ?"):
                    other = db.get_conn()
                    spotify_keep.convert_own(other, test.alice)
                    other.commit()
                    other.close()
                return self._conn.execute(sql, *args)

        def kept_meanwhile(conn, *args, **kwargs):
            return real(KeptMeanwhile(conn), *args, **kwargs)

        tracks = {"status": "ok", "tracks": [
            {"position": 0, "artist": "Sp Artist", "title": "Changed on Spotify", "album": None, "isrc": None}]}
        with mock.patch.object(spotify_client, "refresh_access_token", return_value=("access", "alice-rt")), \
                mock.patch.object(spotify_client, "list_playlists", return_value={
                    "status": "ok", "playlists": [{"id": "sp-Road trip", "title": "Road trip", "owner": "alice-sp"}]}), \
                mock.patch.object(spotify_client, "get_playlist_tracks", return_value=tracks), \
                mock.patch.object(playlist_sync, "_sync_one_playlist", side_effect=kept_meanwhile):
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")
        self.assertEqual(self._row(own)["source_provider"], "trobar")
        self.assertEqual([e[2] for e in self._entries(own)], ["Lib One", "Sp Missing"],
                         "the sync wrote nothing into the kept playlist")

    def test_a_sync_records_who_made_each_playlist(self):
        db.set_config(self.conn, "spotify_client_id", "cid")
        db.set_config(self.conn, "spotify_client_secret", "csec")
        db.set_config(self.conn, "experimental_spotify_enabled", "1")
        self.conn.commit()
        listing = {"status": "ok", "playlists": [
            {"id": "p1", "title": "Mine", "owner": "alice-sp"},
            {"id": "p2", "title": "Theirs", "owner": "someone-else"}]}
        with mock.patch.object(spotify_client, "refresh_access_token", return_value=("access", "alice-rt")), \
                mock.patch.object(spotify_client, "list_playlists", return_value=listing), \
                mock.patch.object(spotify_client, "get_playlist_tracks",
                                  return_value={"status": "ok", "tracks": []}):
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")
        owners = dict(self.conn.execute("SELECT title, source_owner FROM playlists").fetchall())
        self.assertEqual(owners, {"Mine": "alice-sp", "Theirs": "someone-else"})
        self.assertEqual([self._row(i)["title"] for i in spotify_keep.own_playlist_ids(self.conn, self.alice)],
                         ["Mine"])


class ListingOwnerTests(unittest.TestCase):
    """spotify_client.list_playlists reads each playlist's owner."""

    def _list(self, items):
        with mock.patch.object(spotify_client, "_auth_get", return_value={"items": items, "next": None}):
            return spotify_client.list_playlists("token")["playlists"]

    def test_owner_id_is_read(self):
        self.assertEqual(self._list([{"id": "p1", "name": "One", "owner": {"id": "u1", "display_name": "U"}}]),
                         [{"id": "p1", "title": "One", "owner": "u1"}])

    def test_a_missing_or_odd_owner_is_none(self):
        got = self._list([{"id": "p1", "name": "One"}, {"id": "p2", "name": "Two", "owner": "u2"},
                          {"id": "p3", "name": "Three", "owner": {"id": ""}}])
        self.assertEqual([p["owner"] for p in got], [None, None, None])


if __name__ == "__main__":
    unittest.main()
