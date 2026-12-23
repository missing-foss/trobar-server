#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Trobar read from a Spotify account goes once the account is unlinked.

The first three tests are the cases measured on main before this existed: a
member who disconnects while nobody else is linked, while another member is
still linked, and while the admin's Spotify switch is off. Before, the first
and the third kept the playlist, its entries and its unresolved entries
(with their ISRCs) for good."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db
import mirror_sinks
import playlist_sync
import spotify_client
import spotify_expiry
import spotify_forget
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


class SpotifyForgetTests(unittest.TestCase):

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-spotify-forget-"))
        self._prev_db_path, self._prev_data_dir = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        self.conn = db.get_conn()
        db.set_config(self.conn, "music_root", str(self._tmp / "no-such-music"))
        db.set_config(self.conn, "spotify_client_id", "cid")
        db.set_config(self.conn, "spotify_client_secret", "csec")
        db.set_config(self.conn, "experimental_spotify_enabled", "1")
        self.conn.commit()
        self.alice = self._linked("alice")

    def tearDown(self):
        self.conn.close()
        db.DB_PATH, db.DATA_DIR = self._prev_db_path, self._prev_data_dir
        shutil.rmtree(self._tmp)

    def _linked(self, name):
        user = _make_user(self.conn, name)
        self.conn.execute("UPDATE users SET spotify_refresh_token = ?, spotify_user_id = ? WHERE id = ?",
                          (f"{name}-rt", f"{name}-sp", user))
        self.conn.commit()
        return user

    def _disconnect(self, user):
        self.conn.execute("UPDATE users SET spotify_refresh_token = NULL, spotify_user_id = NULL, "
                          "spotify_display_name = NULL, spotify_link_rejected_at = NULL WHERE id = ?", (user,))
        self.conn.commit()

    def _sync(self, lists):
        """One real playlist sync; `lists` maps a refresh token to the
        playlists that account lists."""
        def refresh(_cid, _csec, rt):
            return (f"access-{rt}", rt)

        def listing(access_token):
            rt = access_token.removeprefix("access-")
            return {"status": "ok", "playlists": [{"id": i, "title": i} for i in lists.get(rt, [])]}

        def tracks(title, source_playlist_id=None, **_kwargs):
            return {"status": "ok", "tracks": [
                {"position": 0, "artist": "Artist", "title": "Song", "album": "Album", "isrc": "XX0000000001"}]}

        with mock.patch.object(spotify_client, "refresh_access_token", side_effect=refresh), \
                mock.patch.object(spotify_client, "list_playlists", side_effect=listing), \
                mock.patch.object(spotify_client, "get_playlist_tracks", side_effect=tracks):
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")

    def _seed(self, owner, title="Road trip", provider="spotify"):
        cur = self.conn.execute(
            "INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id, last_synced_at) "
            "VALUES (?, ?, ?, ?, datetime('now'))", (title, provider, title, owner))
        pid = sync_state._new_id(cur)
        self.conn.execute("INSERT INTO playlist_tracks (playlist_id, position, artist, title, album) "
                          "VALUES (?, 0, 'Artist', 'Song', 'Album')", (pid,))
        self.conn.execute("INSERT INTO unresolved_playlist_tracks (playlist_id, position, artist, title, album, isrc) "
                          "VALUES (?, 1, 'Artist', 'Other', 'Album', 'XX0000000002')", (pid,))
        self.conn.commit()
        return pid

    def _counts(self, owner):
        """(playlists, entries, unresolved entries) of `owner`'s Spotify playlists."""
        q = ("SELECT COUNT(*) FROM {t} WHERE playlist_id IN "
             "(SELECT id FROM playlists WHERE source_provider = 'spotify' AND owner_user_id = ?)")
        return (
            self.conn.execute("SELECT COUNT(*) FROM playlists WHERE source_provider = 'spotify' "
                              "AND owner_user_id = ?", (owner,)).fetchone()[0],
            self.conn.execute(q.format(t="playlist_tracks"), (owner,)).fetchone()[0],
            self.conn.execute(q.format(t="unresolved_playlist_tracks"), (owner,)).fetchone()[0],
        )

    def _forget(self):
        return spotify_forget.run_job({}, _report)

    # The three measured cases.

    def test_nobody_else_linked(self):
        self._sync({"alice-rt": ["Road trip"]})
        before = self._counts(self.alice)
        self.assertEqual(before[0], 1)
        self.assertGreater(before[1], 0)
        self._disconnect(self.alice)
        self._sync({})
        self._sync({})
        self.assertEqual(self._counts(self.alice), before, "a sync alone removes nothing here")
        self.assertIsNotNone(spotify_forget.queue_if_pending(self.conn))
        self._forget()
        self.assertEqual(self._counts(self.alice), (0, 0, 0))

    def test_another_member_still_linked(self):
        bob = self._linked("bob")
        self._sync({"alice-rt": ["Road trip"], "bob-rt": ["Bob's"]})
        self.assertEqual(self._counts(self.alice)[0], 1)
        self._disconnect(self.alice)
        self._sync({"bob-rt": ["Bob's"]})
        self._forget()
        self.assertEqual(self._counts(self.alice), (0, 0, 0))
        self.assertEqual(self._counts(bob)[0], 1, "a linked member's playlists stay")

    def test_the_switch_off(self):
        self._linked("bob")
        self._sync({"alice-rt": ["Road trip"], "bob-rt": ["Bob's"]})
        db.set_config(self.conn, "experimental_spotify_enabled", "0")
        self.conn.commit()
        self._disconnect(self.alice)
        self._sync({})
        self._forget()
        self.assertEqual(self._counts(self.alice), (0, 0, 0))

    # What goes, and what stays.

    def test_a_refused_link_keeps_its_playlists_for_now(self):
        self._seed(self.alice)
        self.conn.execute("UPDATE users SET spotify_refresh_token = NULL, "
                          "spotify_link_rejected_at = datetime('now') WHERE id = ?", (self.alice,))
        self.conn.commit()
        self.assertEqual(spotify_forget.unlinked_playlist_ids(self.conn), [])
        self._forget()
        self.assertEqual(self._counts(self.alice), (1, 1, 1))

    def test_a_linked_member_keeps_them(self):
        self._seed(self.alice)
        self.assertIsNone(spotify_forget.queue_if_pending(self.conn))
        self._forget()
        self.assertEqual(self._counts(self.alice), (1, 1, 1))

    def test_reconnecting_before_the_job_runs_keeps_them(self):
        self._seed(self.alice)
        self._disconnect(self.alice)
        original = spotify_forget.unlinked_playlist_ids

        def listed_then_reconnected(conn):
            ids = original(conn)
            self.assertEqual(len(ids), 1)
            self.conn.execute("UPDATE users SET spotify_refresh_token = 'alice-rt2' WHERE id = ?", (self.alice,))
            self.conn.commit()
            return ids

        with mock.patch.object(spotify_forget, "unlinked_playlist_ids", side_effect=listed_then_reconnected):
            self.assertEqual(self._forget(), {"removed": 0, "links_ended": 0, "links_removed": 0})
        self.assertEqual(self._counts(self.alice), (1, 1, 1))

    def test_a_row_with_no_owner_goes(self):
        self._seed(None, title="Nobody's")
        self._forget()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM playlists").fetchone()[0], 0)

    def test_other_sources_of_an_unlinked_member_stay(self):
        self._seed(self.alice, title="Tidal one", provider="tidal")
        self._seed(self.alice, title="A public link", provider="spotify_public")
        self._disconnect(self.alice)
        self._forget()
        left = {r[0] for r in self.conn.execute("SELECT source_provider FROM playlists")}
        self.assertEqual(left, {"tidal", "spotify_public"})

    def test_devices_and_mirrors_are_told(self):
        pid = self._seed(self.alice)
        device, _ = sync_state.create_device(self.conn, self.alice, "alice-phone")
        sel = self.conn.execute("INSERT INTO selections (type, target, created_by_user_id) VALUES ('playlist', ?, ?)",
                                (str(pid), self.alice)).lastrowid
        self.conn.execute("INSERT INTO selection_devices (selection_id, device_id) VALUES (?, ?)", (sel, device))
        self.conn.commit()
        self._disconnect(self.alice)
        with mock.patch.object(mirror_sinks, "delete_all") as mirrors, \
                mock.patch.object(sync_state, "delete_selection", wraps=sync_state.delete_selection) as dropped:
            result = self._forget()
        mirrors.assert_called_once_with(mock.ANY, pid)
        dropped.assert_called_once_with(mock.ANY, sel)
        self.assertEqual(result, {"removed": 1, "links_ended": 0, "links_removed": 0})

    # A sync running while the member disconnects.

    def test_a_token_rotation_does_not_link_a_member_again(self):
        def refresh(_cid, _csec, rt):
            self._disconnect(self.alice)  # pressed Disconnect while the sync ran
            return ("access", "rotated-rt")

        with mock.patch.object(spotify_client, "refresh_access_token", side_effect=refresh), \
                mock.patch.object(spotify_client, "list_playlists",
                                  return_value={"status": "ok", "playlists": []}):
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")
        row = self.conn.execute("SELECT spotify_refresh_token FROM users WHERE id = ?", (self.alice,)).fetchone()
        self.assertIsNone(row["spotify_refresh_token"])

    def test_a_refusal_after_a_disconnect_is_not_recorded(self):
        def refresh(_cid, _csec, rt):
            self._disconnect(self.alice)
            raise spotify_client.SpotifyAuthError("revoked")

        with mock.patch.object(spotify_client, "refresh_access_token", side_effect=refresh):
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")
        row = self.conn.execute("SELECT spotify_link_rejected_at FROM users WHERE id = ?", (self.alice,)).fetchone()
        self.assertIsNone(row["spotify_link_rejected_at"], "a refusal would keep the playlists")

    def test_a_member_who_disconnected_before_their_turn_is_not_read(self):
        bob = self._linked("bob")
        tokens = []

        def refresh(_cid, _csec, rt):
            tokens.append(rt)
            if rt == "alice-rt":
                self._disconnect(bob)
            return ("access", rt)

        with mock.patch.object(spotify_client, "refresh_access_token", side_effect=refresh), \
                mock.patch.object(spotify_client, "list_playlists",
                                  return_value={"status": "ok", "playlists": []}):
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")
        self.assertEqual(tokens, ["alice-rt"])

    def test_disconnect_everyone_ends_the_links_and_leaves_a_refused_one(self):
        bob = self._linked("bob")
        carol = _make_user(self.conn, "carol")
        self.conn.execute("UPDATE users SET spotify_link_rejected_at = '2026-12-10 08:00:00' WHERE id = ?", (carol,))
        self.assertEqual(spotify_forget.disconnect_everyone(self.conn), 2)
        self.conn.commit()
        rows = {r["id"]: (r["spotify_refresh_token"], r["spotify_link_rejected_at"]) for r in self.conn.execute(
            "SELECT id, spotify_refresh_token, spotify_link_rejected_at FROM users")}
        self.assertEqual((rows[self.alice], rows[bob]), ((None, None), (None, None)))
        # Spotify refused carol's link already: her playlists wait for their
        # own deadline rather than going at once.
        self.assertEqual(rows[carol], (None, "2026-12-10 08:00:00"))

    def test_would_disconnect_only_when_a_credential_is_emptied_with_a_member_linked(self):
        cases: list[tuple[dict[str, object], bool]] = [
            ({"spotify_client_secret": ""}, True),
            ({"spotify_client_id": "  "}, True),
            ({"spotify_client_id": None}, True),
            ({"spotify_client_id": "cid2", "spotify_client_secret": "csec2"}, False),
            ({"tidal_client_id": ""}, False),
        ]
        for body, expected in cases:
            with self.subTest(body=body):
                self.assertIs(spotify_forget.would_disconnect(self.conn, body), expected)
        self._disconnect(self.alice)
        self.assertIs(spotify_forget.would_disconnect(self.conn, {"spotify_client_secret": ""}), False)

    def test_a_credential_already_empty_is_not_emptied_again(self):
        # Emptied by an older version, which ended no link: alice is still
        # linked, and a page sends the empty field back on every save.
        db.set_config(self.conn, "spotify_client_secret", None)
        self.conn.commit()
        self.assertIs(spotify_forget.would_disconnect(self.conn, {"spotify_client_secret": ""}), False)
        # The id is still set: emptying it is a change, and is asked for.
        self.assertIs(spotify_forget.would_disconnect(
            self.conn, {"spotify_client_id": "", "spotify_client_secret": ""}), True)

    # A link that ended: 5 days to reconnect, then as a disconnect.

    def _end(self, user, days_ago, keep_token=False):
        token = "" if keep_token else "spotify_refresh_token = NULL, "
        self.conn.execute(f"UPDATE users SET {token}spotify_link_rejected_at = datetime('now', ?) WHERE id = ?",
                          (f"-{days_ago} days", user))
        self.conn.commit()

    def _link_row(self, user):
        return tuple(self.conn.execute(
            "SELECT spotify_refresh_token, spotify_user_id, spotify_link_rejected_at FROM users WHERE id = ?",
            (user,)).fetchone())

    def test_an_ended_link_goes_five_days_later(self):
        bob = self._linked("bob")
        self._seed(self.alice)
        self._seed(bob, title="Bob's")
        self._end(self.alice, 6)
        self._end(bob, 4)
        self.assertIsNotNone(spotify_forget.queue_if_pending(self.conn))
        self.assertEqual(self._forget(), {"removed": 1, "links_ended": 1, "links_removed": 0})
        self.assertEqual(self._counts(self.alice), (0, 0, 0))
        self.assertEqual(self._link_row(self.alice), (None, None, None), "the link is forgotten with them")
        # Bob's link ended 4 days ago: he can still reconnect, or keep a copy.
        self.assertEqual(self._counts(bob), (1, 1, 1))
        self.assertEqual(self._link_row(bob)[:2], (None, "bob-sp"))

    def test_an_ended_link_with_no_playlists_is_forgotten_too(self):
        self._end(self.alice, 6)
        self.assertIsNotNone(spotify_forget.queue_if_pending(self.conn), "else the stamp would stay for good")
        self.assertEqual(self._forget(), {"removed": 0, "links_ended": 1, "links_removed": 0})
        self.assertEqual(self._link_row(self.alice), (None, None, None))

    def test_a_link_left_without_the_app_goes_five_days_later_token_and_all(self):
        self._seed(self.alice)
        self._end(self.alice, 6, keep_token=True)
        self._forget()
        self.assertEqual(self._counts(self.alice), (0, 0, 0))
        self.assertEqual(self._link_row(self.alice), (None, None, None))

    def test_a_reconnect_within_the_five_days_keeps_them(self):
        self._seed(self.alice)
        self._end(self.alice, 6)
        self.conn.execute("UPDATE users SET spotify_refresh_token = 'new-rt', spotify_link_rejected_at = NULL "
                          "WHERE id = ?", (self.alice,))
        self.conn.commit()
        self.assertIsNone(spotify_forget.queue_if_pending(self.conn))
        self.assertEqual(self._forget(), {"removed": 0, "links_ended": 0, "links_removed": 0})
        self.assertEqual(self._counts(self.alice), (1, 1, 1))

    # Spotify refusing the app's own credentials (a wrong or rotated secret)
    # through the real refresh_access_token, with only the HTTP answer mocked.

    def _sync_with_token_answer(self, status, body):
        answer = mock.Mock(status_code=status)
        answer.json.return_value = body
        with mock.patch.object(spotify_client.requests, "post", return_value=answer) as post, \
                mock.patch.object(spotify_client, "list_playlists",
                                  return_value={"status": "ok", "playlists": [{"id": "x", "title": "x"}]}):
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")
        return post.call_count

    def _why(self, user):
        return (spotify_expiry.state(self.conn, user)["ended"] or {}).get("why")

    def test_a_refused_app_secret_keeps_every_token_and_the_admin_restores_them(self):
        bob = self._linked("bob")
        self._seed(self.alice)
        self._seed(bob, title="Bob's")
        asked = self._sync_with_token_answer(400, {"error": "invalid_client"})
        self.assertEqual(asked, 1, "the app's refusal is the same for everyone: nobody else is asked")
        for user in (self.alice, bob):
            token, _sp, stamp = self._link_row(user)
            self.assertEqual((token is not None, stamp is not None), (True, True))
            self.assertEqual(self._why(user), "app_refused")
            self.assertEqual(self._counts(user), (1, 1, 1))
        # The admin enters the right secret (admin.py calls reconcile_app).
        self.assertEqual(spotify_expiry.reconcile_app(self.conn), (0, 2))
        self.conn.commit()
        self.assertEqual([self._link_row(u)[2] for u in (self.alice, bob)], [None, None])
        self.assertEqual(self._forget(), {"removed": 0, "links_ended": 0, "links_removed": 0})
        self.assertEqual(self._counts(self.alice), (1, 1, 1))
        self.assertEqual(self._counts(bob), (1, 1, 1))

    def test_a_401_from_the_token_endpoint_is_the_apps_too(self):
        self._sync_with_token_answer(401, {})
        token, _sp, stamp = self._link_row(self.alice)
        self.assertEqual((token, stamp is not None), ("alice-rt", True))

    def test_invalid_grant_through_http_still_ends_the_members_link(self):
        bob = self._linked("bob")
        asked = self._sync_with_token_answer(400, {"error": "invalid_grant"})
        self.assertEqual(asked, 2, "one member's token says nothing about another's")
        for user in (self.alice, bob):
            token, _sp, stamp = self._link_row(user)
            self.assertEqual((token, stamp is not None), (None, True))
            self.assertEqual(self._why(user), "refused")

    def test_an_app_refusal_keeps_its_first_stamp(self):
        self._sync_with_token_answer(400, {"error": "invalid_client"})
        self._end(self.alice, 3, keep_token=True)
        first = self._link_row(self.alice)[2]
        self._sync_with_token_answer(400, {"error": "invalid_client"})
        self.assertEqual(self._link_row(self.alice)[2], first, "not counted again from each sync")

    def test_a_wrong_secret_left_unfixed_goes_after_five_days(self):
        self._seed(self.alice)
        self._sync_with_token_answer(400, {"error": "invalid_client"})
        self.assertEqual(spotify_expiry.reconcile_app(self.conn, restore=False), (0, 0), "a restart restores nothing")
        self.assertIsNotNone(self._link_row(self.alice)[2])
        self._end(self.alice, 6, keep_token=True)
        self.assertEqual(self._forget(), {"removed": 1, "links_ended": 1, "links_removed": 0})
        self.assertEqual(self._link_row(self.alice), (None, None, None))

    def test_spotify_taking_the_app_again_clears_its_stamp(self):
        self._sync_with_token_answer(400, {"error": "invalid_client"})
        self.assertIsNotNone(self._link_row(self.alice)[2])
        self._sync({"alice-rt": []})
        self.assertEqual(self._link_row(self.alice), ("alice-rt", "alice-sp", None))
        self.assertIsNone(spotify_expiry.state(self.conn, self.alice)["ended"])

    def test_a_refusal_in_a_sync_keeps_the_account_for_keep_a_copy(self):
        self.conn.execute("UPDATE users SET spotify_display_name = 'Alice', spotify_linked_at = '2026-06-01 10:00:00' "
                          "WHERE id = ?", (self.alice,))
        self.conn.commit()
        with mock.patch.object(spotify_client, "refresh_access_token",
                               side_effect=spotify_client.SpotifyAuthError("invalid_grant")):
            playlist_sync.sync_playlists(_NoPlaylists(), "subsonic")
        row = self.conn.execute("SELECT spotify_refresh_token, spotify_user_id, spotify_display_name, "
                                "spotify_linked_at, spotify_link_rejected_at FROM users WHERE id = ?",
                                (self.alice,)).fetchone()
        self.assertIsNone(row["spotify_refresh_token"])
        self.assertEqual((row["spotify_user_id"], row["spotify_display_name"], row["spotify_linked_at"]),
                         ("alice-sp", "Alice", "2026-06-01 10:00:00"))
        self.assertIsNotNone(row["spotify_link_rejected_at"])

if __name__ == "__main__":
    unittest.main()
