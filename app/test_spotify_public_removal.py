#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""An install with a Spotify app keeps no Spotify playlist links.

Each link here is removed through the real playlist sync or the real
deletion job; only the clients are stubbed, so nothing reaches any
service."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db
import jobs
import mirror_sinks
import notifications
import playlist_sync
import spotify_forget
import spotify_public_removal
import sync_state


def _make_user(conn, username):
    cur = conn.execute("INSERT INTO users (username) VALUES (?)", (username,))
    conn.commit()
    return sync_state._new_id(cur)


class _NoPlaylists:
    """The library provider: no playlists of its own."""

    def list_playlists(self):
        return {"status": "ok", "playlists": []}

    def get_playlist_tracks(self, title, source_playlist_id=None, **_kwargs):
        return {"status": "ok", "tracks": []}


def _report(*_args, **_kwargs):
    pass


def _ok(title):
    return {"status": "ok", "title": title,
            "tracks": [{"position": 0, "artist": "Artist", "title": "Song", "album": "Album"}]}


class SpotifyPublicRemovalTests(unittest.TestCase):

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-spotify-public-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        self.conn = db.get_conn()
        db.set_config(self.conn, "music_root", str(self._tmp / "no-such-music"))
        self.conn.commit()
        self.alice = _make_user(self.conn, "alice")
        self.bob = _make_user(self.conn, "bob")
        notifications.clear_cache()

    def tearDown(self):
        self.conn.close()
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        shutil.rmtree(self._tmp)

    def _app(self, client_id="cid", secret="csec"):
        db.set_config(self.conn, "spotify_client_id", client_id)
        db.set_config(self.conn, "spotify_client_secret", secret)
        self.conn.commit()

    def _subscribe(self, owner, provider="spotify_public", external_id="0aBcDeFgHiJkLmNoPqRsTu"):
        """A link and the playlist it produced, as an earlier sync left them."""
        cur = self.conn.execute(
            "INSERT INTO playlist_subscriptions (owner_user_id, provider, external_id, url, title) "
            "VALUES (?, ?, ?, ?, 'Mix')", (owner, provider, external_id, f"https://example.invalid/{external_id}"))
        sub = sync_state._new_id(cur)
        cur = self.conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id, last_synced_at) "
            "VALUES ('Mix', ?, ?, ?, datetime('now'))",
            (provider, playlist_sync.subscription_playlist_key(sub), owner))
        pid = sync_state._new_id(cur)
        self.conn.execute("INSERT INTO playlist_tracks (playlist_id, position, artist, title, album) "
                          "VALUES (?, 0, 'Artist', 'Song', 'Album')", (pid,))
        self.conn.commit()
        return sub, pid

    def _links(self, provider="spotify_public"):
        return self.conn.execute(
            "SELECT COUNT(*) FROM playlist_subscriptions WHERE provider = ?", (provider,)).fetchone()[0]

    def _playlists(self, provider="spotify_public"):
        return self.conn.execute(
            "SELECT COUNT(*) FROM playlists WHERE source_provider = ?", (provider,)).fetchone()[0]

    def _sync(self):
        """One real playlist sync, every link client stubbed."""
        with mock.patch.object(playlist_sync.spotify_public_client, "get_playlist_tracks",
                               return_value=_ok("Mix")) as spotify, \
                mock.patch.object(playlist_sync.ytmusic_client, "get_playlist_tracks",
                                  return_value=_ok("YT")) as yt:
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")
        return spotify, yt

    def _stamp(self, user):
        return tuple(self.conn.execute(
            "SELECT spotify_links_removed_at IS NOT NULL, spotify_links_removed FROM users WHERE id = ?",
            (user,)).fetchone())

    def _mine(self, user):
        import main
        notifications.clear_cache()
        # The history services are asked by the bell too; not here.
        with main.app.test_request_context(), mock.patch.object(notifications, "_history", return_value=[]):
            mine = notifications.for_user(self.conn, user, False)["mine"]
        return [n for n in mine if n["kind"] == "spotify_links_removed"]

    # What counts as a Spotify app.

    def test_applies_only_with_both_credentials(self):
        for client_id, secret, expected in (("cid", "csec", True), ("cid", "", False),
                                            ("", "csec", False), ("cid", "  ", False)):
            with self.subTest(client_id=client_id, secret=secret):
                self._app(client_id, secret)
                self.assertIs(spotify_public_removal.applies(self.conn), expected)

    # Through the real sync.

    def test_with_an_app_the_sync_removes_the_link_and_its_playlist_without_reading_it(self):
        self._app()
        self._subscribe(self.alice)
        spotify, _yt = self._sync()
        spotify.assert_not_called()
        self.assertEqual((self._links(), self._playlists()), (0, 0))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM playlist_tracks").fetchone()[0], 0)

    def test_without_an_app_the_link_is_read_and_stays(self):
        self._subscribe(self.alice)
        spotify, _yt = self._sync()
        spotify.assert_called_once()
        self.assertEqual((self._links(), self._playlists()), (1, 1))
        self.assertEqual(self._stamp(self.alice), (0, None))
        self.assertEqual(self._mine(self.alice), [])

    def test_the_spotify_switch_off_still_removes_them(self):
        self._app()
        db.set_config(self.conn, "experimental_spotify_enabled", "0")
        self.conn.commit()
        self._subscribe(self.alice)
        self._sync()
        self.assertEqual(self._links(), 0)

    def test_other_links_stay(self):
        self._app()
        self._subscribe(self.alice)
        self._subscribe(self.alice, provider="ytmusic", external_id="PLkeep")
        _spotify, yt = self._sync()
        yt.assert_called_once()
        self.assertEqual((self._links("ytmusic"), self._playlists("ytmusic")), (1, 1))

    def test_devices_and_mirrors_are_told(self):
        self._app()
        _sub, pid = self._subscribe(self.alice)
        device, _ = sync_state.create_device(self.conn, self.alice, "alice-phone")
        sel = self.conn.execute("INSERT INTO selections (type, target, created_by_user_id) VALUES ('playlist', ?, ?)",
                                (str(pid), self.alice)).lastrowid
        self.conn.execute("INSERT INTO selection_devices (selection_id, device_id) VALUES (?, ?)", (sel, device))
        self.conn.commit()
        with mock.patch.object(mirror_sinks, "delete_all") as mirrors, \
                mock.patch.object(sync_state, "delete_selection", wraps=sync_state.delete_selection) as dropped:
            self.assertEqual(spotify_public_removal.remove_all(self.conn), 1)
        mirrors.assert_called_once_with(mock.ANY, pid)
        dropped.assert_called_once_with(mock.ANY, sel)

    def test_each_owner_is_stamped_with_their_own_count(self):
        self._app()
        self._subscribe(self.alice, external_id="a1")
        self._subscribe(self.alice, external_id="a2")
        self._subscribe(self.bob, external_id="b1")
        carol = _make_user(self.conn, "carol")
        self._sync()
        self.assertEqual(self._stamp(self.alice), (1, 2))
        self.assertEqual(self._stamp(self.bob), (1, 1))
        self.assertEqual(self._stamp(carol), (0, None))

    # The deletion job, which the admin's save queues.

    def test_the_job_removes_them(self):
        self._app()
        self._subscribe(self.alice)
        result = spotify_forget.run_job({}, _report)
        self.assertEqual(result, {"removed": 0, "links_ended": 0, "links_removed": 1})
        self.assertEqual(self._links(), 0)

    def test_queue_if_pending_queues_only_with_an_app_and_a_link(self):
        self._subscribe(self.alice)
        self.assertIsNone(spotify_forget.queue_if_pending(self.conn))
        self._app()
        self.assertIsNotNone(spotify_forget.queue_if_pending(self.conn))
        jobs_queued = self.conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE type = ?", (spotify_forget.JOB_TYPE,)).fetchone()[0]
        self.assertEqual(jobs_queued, 1)

    def test_pending_needs_a_spotify_link(self):
        self._app()
        self._subscribe(self.alice, provider="ytmusic", external_id="PLkeep")
        self.assertFalse(spotify_public_removal.pending(self.conn))
        self.assertIsNone(spotify_forget.queue_if_pending(self.conn))

    # The bell's one-time notice.

    def test_the_owner_is_told_once_and_nobody_else(self):
        self._app()
        self._subscribe(self.alice, external_id="a1")
        self._subscribe(self.alice, external_id="a2")
        self._sync()
        mine = self._mine(self.alice)
        self.assertEqual(len(mine), 1)
        self.assertEqual((mine[0]["key"], mine[0]["severity"], mine[0]["params"], mine[0]["target"]["tab"]),
                         ("spotify:links_removed", "info", {"count": 2}, "playlists"))
        self.assertEqual(self._mine(self.bob), [])
        notifications.dismiss(self.conn, self.alice, mine[0]["key"], mine[0]["instance"])
        self.assertEqual(self._mine(self.alice), [])
        # A later sync with nothing left to remove says nothing new.
        self._sync()
        self.assertEqual(self._mine(self.alice), [])

    def test_a_later_removal_is_told_again(self):
        self._app()
        self._subscribe(self.alice, external_id="a1")
        self._sync()
        # The first removal a while ago: the stamp has a resolution of a second.
        self.conn.execute("UPDATE users SET spotify_links_removed_at = '2026-01-01 00:00:00' WHERE id = ?",
                          (self.alice,))
        self.conn.commit()
        first = self._mine(self.alice)[0]
        notifications.dismiss(self.conn, self.alice, first["key"], first["instance"])
        self.assertEqual(self._mine(self.alice), [])
        # Then the app removed, a link added, and the app set up again.
        self._subscribe(self.alice, external_id="a2")
        self._sync()
        again = self._mine(self.alice)
        self.assertEqual(len(again), 1)
        self.assertNotEqual(again[0]["instance"], first["instance"])
        self.assertEqual(again[0]["params"], {"count": 1})

    def test_the_job_type_is_still_registered(self):
        import main  # noqa: F401 -- registers the handlers
        self.assertIs(jobs._HANDLERS.get(spotify_forget.JOB_TYPE), spotify_forget.run_job)


if __name__ == "__main__":
    unittest.main()
