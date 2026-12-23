# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for plex_member.py: a member connects their own Plex account from
Profile, Trobar keeps their key to the library's server only, and a key
refused by that server ends the connection. plex.tv and the Plex server are
mocked: nothing here reaches them.

    python3 -m unittest test_plex_member -v      # from app/
"""
import json
import unittest
from datetime import timedelta
from unittest import mock

import db
import plex_client
import plex_link
import plex_member
from test_plex_link import LIVING, PLEX_URL, FakePlexTv, _Base, _identity, _resp

BOB_LIVING_TOKEN = "server-token-living-room-for-bob"
BOB_AT_LIVING = {**LIVING, "accessToken": BOB_LIVING_TOKEN, "owned": False, "sourceTitle": "alice"}
ELSEWHERE = {"name": "Elsewhere", "provides": "server", "clientIdentifier": "machine-elsewhere",
             "accessToken": "server-token-elsewhere", "owned": True, "sourceTitle": None}


class _MemberBase(_Base):
    def setUp(self):
        super().setUp()
        db.set_config(self.conn, "provider", "plex")
        db.set_config(self.conn, "plex_url", PLEX_URL)
        self.bob = self.conn.execute("INSERT INTO users (username) VALUES ('bob')").lastrowid or 0
        self.carol = self.conn.execute("INSERT INTO users (username) VALUES ('carol')").lastrowid or 0
        self.conn.commit()

    def member_connect(self, user_id, plextv):
        with mock.patch("plex_link.requests.request", side_effect=plextv):
            return plex_member.request_pin(self.conn, user_id)

    def member_check(self, user_id, plextv, machine_at_url="machine-living"):
        with mock.patch("plex_link.requests.request", side_effect=plextv), \
                mock.patch("plex_link.requests.get", side_effect=_identity(machine_at_url)):
            return plex_member.check_pending(self.conn, user_id)

    def member_connected(self, user_id=None, user="bob", resources=(BOB_AT_LIVING,)):
        user_id = self.bob if user_id is None else user_id
        plextv = FakePlexTv(resources=resources, user=user)
        self.member_connect(user_id, plextv)
        self.assertEqual(self.member_check(user_id, plextv), "connected")
        return plextv

    def row(self, user_id):
        return self.conn.execute("SELECT * FROM plex_members WHERE user_id = ?", (user_id,)).fetchone()


class ConnectTests(_MemberBase):
    def test_connect_asks_plex_tv_for_a_strong_pin_and_waits(self):
        plextv = FakePlexTv(resources=(BOB_AT_LIVING,), user="bob")
        found = self.member_connect(self.bob, plextv)
        self.assertEqual(found["state"], "pending")
        method, url, headers, params = plextv.calls[0]
        self.assertEqual((method, url, params), ("POST", plex_link._PINS_URL, {"strong": "true"}))
        self.assertEqual(headers["X-Plex-Client-Identifier"], plex_link.client_identifier(self.conn))
        self.assertIn("code=abcdefghijklmnopqrstuvwxy", found["url"])
        self.watch.assert_called_once()

    def test_no_connect_when_the_library_source_is_not_plex(self):
        db.set_config(self.conn, "provider", "jellyfin")
        with self.assertRaises(plex_member.Unavailable):
            self.member_connect(self.bob, FakePlexTv())
        self.assertIsNone(self.row(self.bob))

    def test_approval_keeps_the_key_to_the_library_server_only(self):
        self.member_connected(resources=(ELSEWHERE, BOB_AT_LIVING))
        self.assertEqual(plex_member.token(self.conn, self.bob), BOB_LIVING_TOKEN)
        row = self.row(self.bob)
        self.assertEqual(row["server_id"], "machine-living")
        self.assertEqual(row["account_id"], "uuid-bob")
        self.assertIsNone(row["pending"])
        state = plex_member.state(self.conn, self.bob)
        self.assertEqual((state["state"], state["account"]), ("connected", "bob"))
        self.assertNotIn("token", json.dumps(state))

    def test_the_key_is_encrypted_and_bound_to_the_member(self):
        self.member_connected()
        stored = self.row(self.bob)["token"]
        self.assertNotIn(BOB_LIVING_TOKEN, stored)
        self.assertNotIn("account-token", json.dumps(dict(self.row(self.bob))))
        # Copied to another member's row, it reads as nothing.
        self.conn.execute("INSERT INTO plex_members (user_id, token) VALUES (?, ?)", (self.carol, stored))
        self.assertIsNone(plex_member.token(self.conn, self.carol))

    def test_an_account_without_the_library_server_gets_no_server(self):
        plextv = FakePlexTv(resources=(ELSEWHERE,), user="bob")
        self.member_connect(self.bob, plextv)
        self.assertEqual(self.member_check(self.bob, plextv), plex_member.NO_SERVER)
        self.assertIsNone(plex_member.token(self.conn, self.bob))

    def test_when_the_server_does_not_answer_the_source_connections_server_is_used(self):
        db.set_config(self.conn, plex_link.SOURCE.linked_server, "machine-living")
        plextv = FakePlexTv(resources=(BOB_AT_LIVING,), user="bob")
        self.member_connect(self.bob, plextv)
        self.assertEqual(self.member_check(self.bob, plextv, machine_at_url=None), "connected")

    def test_the_account_the_library_uses_is_the_households(self):
        db.set_config(self.conn, plex_link.SOURCE.linked_account_id, "uuid-alice")
        plextv = FakePlexTv(resources=(LIVING,), user="alice")
        self.member_connect(self.bob, plextv)
        self.assertEqual(self.member_check(self.bob, plextv), plex_member.HOUSEHOLD)
        self.assertIsNone(plex_member.token(self.conn, self.bob))

    def test_one_plex_account_belongs_to_one_member(self):
        self.member_connected()
        plextv = FakePlexTv(resources=(BOB_AT_LIVING,), user="bob")
        self.member_connect(self.carol, plextv)
        self.assertEqual(self.member_check(self.carol, plextv), plex_member.TAKEN)
        self.assertIsNone(plex_member.token(self.conn, self.carol))
        self.assertEqual(plex_member.token(self.conn, self.bob), BOB_LIVING_TOKEN)

    def test_reconnecting_the_same_account_is_not_taken(self):
        self.member_connected()
        self.member_connected()
        self.assertEqual(plex_member.state(self.conn, self.bob)["state"], "connected")

    def test_plex_tv_down_after_approval_goes_back_to_connect(self):
        plextv = FakePlexTv(resources=None, user="bob")
        self.member_connect(self.bob, plextv)
        self.assertEqual(self.member_check(self.bob, plextv), "none")

    def test_an_expired_pin_goes_back_to_connect(self):
        plextv = FakePlexTv(approved=False)
        self.member_connect(self.bob, plextv)
        record = json.loads(self.row(self.bob)["pending"])
        record["expires"] = plex_link._iso(plex_link._now() - timedelta(seconds=1))
        self.conn.execute("UPDATE plex_members SET pending = ? WHERE user_id = ?", (json.dumps(record), self.bob))
        self.assertEqual(self.member_check(self.bob, plextv), "none")

    def test_an_unapproved_pin_keeps_waiting(self):
        plextv = FakePlexTv(approved=False)
        self.member_connect(self.bob, plextv)
        self.assertEqual(self.member_check(self.bob, plextv), "pending")

    def test_a_disconnect_while_plex_tv_answers_wins(self):
        plextv = FakePlexTv(resources=(BOB_AT_LIVING,), user="bob")
        self.member_connect(self.bob, plextv)
        record = json.loads(self.row(self.bob)["pending"])

        def servers(*args):
            plex_member.disconnect(self.conn, self.bob)
            return [{"id": "machine-living", "name": "Living room", "token": BOB_LIVING_TOKEN}]

        with mock.patch.object(plex_link, "_servers", side_effect=servers), \
                mock.patch.object(plex_link, "account", return_value=("uuid-bob", "bob")), \
                mock.patch("plex_link.requests.get", side_effect=_identity("machine-living")):
            plex_member._approved(self.conn, self.bob, record, "account-token")
        self.assertIsNone(self.row(self.bob))

    def test_members_are_separate(self):
        self.member_connected()
        self.assertEqual(plex_member.state(self.conn, self.carol), {"state": "none"})


class EndTests(_MemberBase):
    def refuse(self, token, machine_at_url="machine-living"):
        with mock.patch("plex_link.requests.get", side_effect=_identity(machine_at_url)):
            return plex_member.token_refused(self.conn, self.bob, token)

    def test_a_401_from_its_own_server_ends_the_connection(self):
        self.member_connected()
        self.assertTrue(self.refuse(BOB_LIVING_TOKEN))
        self.assertEqual(plex_member.state(self.conn, self.bob)["state"], plex_member.ENDED)
        self.assertIsNone(self.row(self.bob)["token"])
        self.assertIsNone(self.row(self.bob)["account_id"])

    def test_a_401_from_another_server_ends_nothing(self):
        self.member_connected()
        self.assertFalse(self.refuse(BOB_LIVING_TOKEN, machine_at_url="machine-elsewhere"))
        self.assertFalse(self.refuse(BOB_LIVING_TOKEN, machine_at_url=None))
        self.assertEqual(plex_member.state(self.conn, self.bob)["state"], "connected")

    def test_a_401_for_another_token_ends_nothing(self):
        self.member_connected()
        self.assertFalse(self.refuse("some-other-token"))
        self.assertEqual(plex_member.state(self.conn, self.bob)["state"], "connected")

    def test_connect_again_after_an_end(self):
        self.member_connected()
        self.refuse(BOB_LIVING_TOKEN)
        self.member_connected()
        self.assertEqual(plex_member.state(self.conn, self.bob)["state"], "connected")

    def test_disconnect_forgets_everything(self):
        self.member_connected()
        plex_member.disconnect(self.conn, self.bob)
        self.assertIsNone(self.row(self.bob))
        self.assertEqual(plex_member.state(self.conn, self.bob), {"state": "none"})

    def test_a_deleted_member_takes_their_key_along(self):
        self.member_connected()
        self.conn.execute("DELETE FROM users WHERE id = ?", (self.bob,))
        self.conn.commit()
        self.assertIsNone(self.row(self.bob))


class ClientTests(_MemberBase):
    """plex_client reads with a member's key, and a 401 there ends that
    member's connection, not the library source's."""

    def test_a_member_listing_sends_their_key_and_a_401_ends_their_connection(self):
        self.member_connected()
        db.set_config(self.conn, plex_link.SOURCE.linked, "untouched")
        self.conn.commit()
        sent = []

        def get(url, headers=None, params=None, timeout=None):
            if url.endswith("/identity"):
                return _resp({"MediaContainer": {"machineIdentifier": "machine-living"}})
            sent.append((url, headers.get("X-Plex-Token")))
            return _resp({}, 401)

        with mock.patch("plex_client.requests.get", side_effect=get), \
                mock.patch("plex_link.requests.get", side_effect=get):
            found = plex_client.list_playlists(member=self.bob)
        self.assertEqual(found["status"], "error")
        self.assertEqual(sent, [(f"{PLEX_URL}/playlists", BOB_LIVING_TOKEN)])
        fresh = db.get_conn()
        try:
            self.assertEqual(plex_member.state(fresh, self.bob)["state"], plex_member.ENDED)
            self.assertEqual(db.get_config(fresh, plex_link.SOURCE.linked), "untouched")
        finally:
            fresh.close()

    def test_a_members_tracks_are_read_with_their_key(self):
        self.member_connected()
        sent = []

        def get(url, headers=None, params=None, timeout=None):
            sent.append((url, headers.get("X-Plex-Token")))
            return _resp({"MediaContainer": {"Metadata": []}})

        with mock.patch("plex_client.requests.get", side_effect=get):
            found = plex_client.get_playlist_tracks("Bob's", "7", member=self.bob)
        self.assertEqual(found["status"], "ok")
        self.assertEqual(sent, [(f"{PLEX_URL}/playlists/7/items", BOB_LIVING_TOKEN)])


class ListTests(_MemberBase):
    def test_connected_lists_members_with_a_readable_key(self):
        self.member_connected()
        self.conn.execute("INSERT INTO plex_members (user_id, outcome) VALUES (?, 'ended')", (self.carol,))
        self.assertEqual(plex_member.connected(self.conn),
                         [{"user_id": self.bob, "token": BOB_LIVING_TOKEN, "server_id": "machine-living"}])
        self.assertEqual(plex_member.members(self.conn), {self.bob, self.carol})

    def test_the_watcher_watches_a_members_pin(self):
        self.member_connect(self.bob, FakePlexTv(approved=False))
        self.assertTrue(plex_link._still_pending(self.conn))
        self.assertEqual(plex_member.pending_users(self.conn), [self.bob])
        self.watch.reset_mock()
        plex_link.resume(self.conn)
        self.watch.assert_called_once()

    def test_an_expired_members_pin_is_not_watched(self):
        self.member_connect(self.bob, FakePlexTv(approved=False))
        record = json.loads(self.row(self.bob)["pending"])
        record["expires"] = plex_link._iso(plex_link._now() - timedelta(minutes=1))
        self.conn.execute("UPDATE plex_members SET pending = ? WHERE user_id = ?", (json.dumps(record), self.bob))
        self.assertEqual(plex_member.pending_users(self.conn), [])
        self.assertFalse(plex_link._still_pending(self.conn))


class SourceAccountTests(_Base):
    def test_the_source_connection_keeps_its_account_id(self):
        self.connected()
        self.assertEqual(db.get_config(self.conn, plex_link.SOURCE.linked_account_id), "uuid-alice")
        plex_link.disconnect(self.conn)
        self.assertIsNone(db.get_config(self.conn, plex_link.SOURCE.linked_account_id))


if __name__ == "__main__":
    unittest.main()
