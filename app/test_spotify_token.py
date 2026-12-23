#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""spotify_token: Spotify refresh tokens are encrypted at rest, as Tidal's are
(test_tidal_token covers the shared rules in sealed_token in full). Here: the
Spotify binding, its conversion at start, and the Spotify sync pass.

    python3 -m unittest test_spotify_token -v
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import flask

import credential_store
import db
import playlist_sync
import sealed_token
import spotify_client
import spotify_token
import tidal_token
import user_profile
from test_playlist_sync import _FullStubProvider


def _user(conn, name: str, token: str | None) -> int:
    uid = conn.execute("INSERT INTO users (username) VALUES (?)", (name,)).lastrowid
    conn.execute("UPDATE users SET spotify_refresh_token = ?, spotify_user_id = ? WHERE id = ?",
                 (token, f"{name}-sp", uid))
    conn.commit()
    return uid


def _stored(uid: int) -> str | None:
    with db.connection() as conn:
        return conn.execute("SELECT spotify_refresh_token FROM users WHERE id = ?", (uid,)).fetchone()[0]


def _sealed(uid: int) -> str:
    """The stored token, which the test expects to be there."""
    stored = _stored(uid)
    assert stored is not None, f"user {uid} has no stored token"
    return stored


class _DataDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, value in (("DATA_DIR", self.dir), ("DB_PATH", self.dir / "t.db")):
            patcher = mock.patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("TROBAR_CREDENTIAL_KEY_FILE", None)

    def break_the_key(self):
        """A key file that exists and can't be used: the wrong length."""
        (self.dir / "credential_key").write_bytes(b"short")


class SealTests(_DataDir):
    def test_a_sealed_token_reads_back_and_is_not_stored_readable(self):
        stored = spotify_token.seal("alice-refresh-token", 1)
        self.assertTrue(stored.startswith(credential_store.VERSION_PREFIX))
        self.assertNotIn("alice-refresh-token", stored)
        self.assertEqual(spotify_token.unseal(stored, 1), "alice-refresh-token")

    def test_a_token_is_bound_to_its_person_and_its_provider(self):
        stored = spotify_token.seal("alice-refresh-token", 1)
        with self.assertLogs("credential_store", level="WARNING"):
            self.assertIsNone(spotify_token.unseal(stored, 2))
        # The same person's Spotify token doesn't open as a Tidal one.
        with self.assertLogs("credential_store", level="WARNING"):
            self.assertIsNone(tidal_token.unseal(stored, 1))

    def test_a_token_not_converted_yet_still_works(self):
        self.assertEqual(spotify_token.unseal("alice-rt", 1), "alice-rt")
        self.assertIsNone(spotify_token.unseal(None, 1))

    def test_with_an_unusable_key_a_new_link_is_refused(self):
        self.break_the_key()
        with self.assertRaises(credential_store.CredentialKeyError):
            spotify_token.seal("alice-rt", 1)

    def test_with_an_unusable_key_a_rotated_token_is_kept_and_logged_as_spotify(self):
        self.break_the_key()
        with self.assertLogs("spotify_token", level="WARNING") as logs:
            self.assertEqual(spotify_token.seal_for_rotation("alice-rt", 1), "alice-rt")
        self.assertIn("Spotify", "\n".join(logs.output))
        self.assertNotIn("alice-rt", "\n".join(logs.output))

    def test_only_a_refresh_token_column_can_be_bound(self):
        # The column name goes into SQL.
        with self.assertRaises(ValueError):
            sealed_token.SealedRefreshToken("password_hash", "X", sealed_token._log)


class ConversionTests(_DataDir):
    def setUp(self):
        super().setUp()
        db.init_db()

    def test_cleartext_tokens_are_encrypted_once(self):
        with db.connection() as conn:
            alice = _user(conn, "alice", "alice-rt")
            bob = _user(conn, "bob", "bob-rt")
            carol = _user(conn, "carol", None)
            self.assertEqual(spotify_token.convert_cleartext(conn), 2)
            conn.commit()
            self.assertEqual(spotify_token.convert_cleartext(conn), 0, "a second start has nothing to do")
        for uid, token in ((alice, "alice-rt"), (bob, "bob-rt")):
            self.assertTrue(_sealed(uid).startswith(credential_store.VERSION_PREFIX))
            self.assertEqual(spotify_token.unseal(_stored(uid), uid), token)
        self.assertIsNone(_stored(carol))

    def test_a_start_converts_spotify_tokens(self):
        with db.connection() as conn:
            alice = _user(conn, "alice", "alice-rt")
        db.init_db()
        self.assertNotIn("alice-rt", _sealed(alice))
        self.assertEqual(spotify_token.unseal(_stored(alice), alice), "alice-rt")

    def test_with_an_unusable_key_nothing_is_converted_or_lost(self):
        with db.connection() as conn:
            alice = _user(conn, "alice", "alice-rt")
            self.break_the_key()
            with self.assertLogs("spotify_token", level="WARNING") as logs:
                self.assertEqual(spotify_token.convert_cleartext(conn), 0)
            conn.commit()
        self.assertEqual(_stored(alice), "alice-rt")
        self.assertNotIn("alice-rt", "\n".join(logs.output))
        (self.dir / "credential_key").unlink()
        db.init_db()
        self.assertEqual(spotify_token.unseal(_stored(alice), alice), "alice-rt")
        self.assertTrue(_sealed(alice).startswith(credential_store.VERSION_PREFIX))


class UpgradeTests(_DataDir):
    """A real version-4 database, frozen in testdata, with linked people."""

    def test_an_upgrade_encrypts_the_tokens_and_keeps_every_link(self):
        fixture = (Path(__file__).parent / "testdata" / "schema-v4.sql").read_text()
        with db.connection() as conn:
            conn.executescript(fixture)
            conn.execute("PRAGMA user_version = 4")
            alice = _user(conn, "alice", "alice-rt")
            bob = _user(conn, "bob", "bob-rt")
        db.init_db()
        with db.connection() as conn:
            linked = conn.execute("SELECT COUNT(*) FROM users WHERE spotify_refresh_token IS NOT NULL").fetchone()[0]
        self.assertEqual(linked, 2)
        for uid, token in ((alice, "alice-rt"), (bob, "bob-rt")):
            self.assertNotIn(token, _sealed(uid))
            self.assertEqual(spotify_token.unseal(_stored(uid), uid), token)


class SyncTests(_DataDir):
    def setUp(self):
        super().setUp()
        db.init_db()
        with db.connection() as conn:
            db.set_config(conn, "spotify_client_id", "cid")
            db.set_config(conn, "spotify_client_secret", "csecret")
            db.set_config(conn, "experimental_spotify_enabled", "1")
            conn.commit()

    def _sync(self, refresh):
        with mock.patch.object(spotify_client, "refresh_access_token", side_effect=refresh) as called, \
                mock.patch.object(spotify_client, "list_playlists", return_value={"status": "ok", "playlists": []}):
            result = playlist_sync.sync_playlists(_FullStubProvider([], []), "subsonic")
        return result, called

    def test_the_sync_sends_the_decrypted_token_and_stores_a_new_one_encrypted(self):
        with db.connection() as conn:
            alice = _user(conn, "alice", spotify_token.seal("alice-rt", 1))
        self.assertEqual(alice, 1)
        _, called = self._sync(lambda cid, secret, token: ("access", "alice-rt-2"))
        self.assertEqual(called.call_args.args[2], "alice-rt")
        self.assertNotIn("alice-rt-2", _sealed(alice))
        self.assertEqual(spotify_token.unseal(_stored(alice), alice), "alice-rt-2")

    def test_a_token_spotify_does_not_rotate_is_not_written_again(self):
        # Compared with the decrypted token: the sealed value never equals
        # it, and each write would seal it again under a new nonce.
        with db.connection() as conn:
            alice = _user(conn, "alice", spotify_token.seal("alice-rt", 1))
        before = _sealed(alice)
        _, called = self._sync(lambda cid, secret, token: ("access", token))
        called.assert_called_once()
        self.assertEqual(_sealed(alice), before)

    def test_a_token_that_cant_be_decrypted_asks_to_connect_again(self):
        with db.connection() as conn:
            alice = _user(conn, "alice", spotify_token.seal("alice-rt", 1))
        (self.dir / "credential_key").unlink()
        with db.connection() as conn, flask.Flask(__name__).test_request_context():
            self.assertFalse(user_profile._profile_dict(conn, alice)["spotify_connected"])
        result, called = self._sync(lambda *a: self.fail("an unreadable token is never sent"))
        called.assert_not_called()
        self.assertEqual([f["reason"] for f in result["source_failures"]], ["token_unreadable"])
        self.assertIsNone(_stored(alice), "the link is cleared, as for a token Spotify rejects")

    def test_a_token_rotated_while_the_key_is_damaged_is_kept_and_sealed_later(self):
        with db.connection() as conn:
            alice = _user(conn, "alice", "alice-rt")
        self.break_the_key()
        with self.assertLogs("spotify_token", level="WARNING") as logs:
            _, called = self._sync(lambda cid, secret, token: ("access", "alice-rt-2"))
        self.assertEqual(called.call_args.args[2], "alice-rt")
        self.assertEqual(_stored(alice), "alice-rt-2", "kept, unencrypted, rather than unlinked")
        self.assertNotIn("alice-rt-2", "\n".join(logs.output))
        (self.dir / "credential_key").unlink()
        db.init_db()
        self.assertEqual(spotify_token.unseal(_sealed(alice), alice), "alice-rt-2")

    def test_a_damaged_key_keeps_the_persons_playlists(self):
        # The skip under an unusable key also protects the person's playlists
        # from stale cleanup: without it, a playlist nobody listed this run is
        # deleted while the key is being fixed.
        with db.connection() as conn:
            alice = _user(conn, "alice", spotify_token.seal("alice-rt", 1))
            playlist = conn.execute(
                "INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id, last_synced_at) "
                "VALUES ('Alice Mix', 'spotify', 'a-1', ?, datetime('now'))", (alice,)).lastrowid
            conn.commit()
        self.break_the_key()
        result, called = self._sync(lambda *a: self.fail("nothing is sent while the key can't be used"))
        called.assert_not_called()
        self.assertEqual([f["reason"] for f in result["source_failures"]], ["credential_key_unusable"])
        with db.connection() as conn:
            self.assertIsNotNone(conn.execute("SELECT 1 FROM playlists WHERE id = ?", (playlist,)).fetchone(),
                                 "the playlist is kept while the key is broken")

    def test_a_damaged_key_keeps_every_link_until_it_is_fixed(self):
        with db.connection() as conn:
            alice = _user(conn, "alice", spotify_token.seal("alice-rt", 1))
        good_key = (self.dir / "credential_key").read_bytes()
        self.break_the_key()
        with db.connection() as conn, flask.Flask(__name__).test_request_context():
            self.assertTrue(user_profile._profile_dict(conn, alice)["spotify_connected"])
        result, called = self._sync(lambda *a: self.fail("nothing is sent while the key can't be used"))
        called.assert_not_called()
        self.assertEqual([f["reason"] for f in result["source_failures"]], ["credential_key_unusable"])
        (self.dir / "credential_key").write_bytes(good_key)
        _, called = self._sync(lambda cid, secret, token: ("access", token))
        self.assertEqual(called.call_args.args[2], "alice-rt")


if __name__ == "__main__":
    unittest.main()
