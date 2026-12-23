# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for jellyfin_member.py: a member confirms their own Jellyfin user
from Profile by Quick Connect. The Jellyfin server is mocked: nothing here
reaches one.

    python3 -m unittest test_jellyfin_member -v      # from app/
"""
import unittest
from datetime import datetime, timedelta
from unittest import mock

import db
import jellyfin_link
import jellyfin_member
from test_jellyfin_link import BOB_ID, SECRET, TOKEN, URL, FakeJellyfin, _Base

HOUSEHOLD_ID = "user-household"


class _MemberBase(_Base):
    def setUp(self):
        super().setUp()
        for key, value in (("provider", "jellyfin"), ("jellyfin_url", URL), ("jellyfin_api_key", "api-key"),
                           ("jellyfin_username", "trobar"), ("jellyfin_user_id", HOUSEHOLD_ID)):
            db.set_config(self.conn, key, value)
        self.bob = self.conn.execute("INSERT INTO users (username) VALUES ('bob')").lastrowid or 0
        self.carol = self.conn.execute("INSERT INTO users (username) VALUES ('carol')").lastrowid or 0
        self.conn.commit()

    def confirm(self, user_id, server=None):
        server = server or FakeJellyfin()
        with mock.patch("jellyfin_link.requests.request", side_effect=server):
            jellyfin_member.request_code(self.conn, user_id)
        return server

    def member_check(self, user_id, server):
        with mock.patch("jellyfin_link.requests.request", side_effect=server):
            return jellyfin_member.check_pending(self.conn, user_id)

    def mapped(self, user_id):
        return self.conn.execute("SELECT jellyfin_user_id FROM users WHERE id = ?", (user_id,)).fetchone()[0]

    def row(self, user_id):
        return self.conn.execute("SELECT * FROM jellyfin_members WHERE user_id = ?", (user_id,)).fetchone()


class AvailableTests(_MemberBase):
    def test_a_jellyfin_source_read_with_an_api_key_lets_members_confirm(self):
        self.assertEqual(jellyfin_member.source_url(self.conn), URL)

    def test_not_for_another_source(self):
        db.set_config(self.conn, "provider", "plex")
        self.assertEqual(jellyfin_member.source_url(self.conn), "")

    def test_not_while_the_source_is_connected_by_quick_connect(self):
        # Then only the connected user's playlists are read: a member's
        # confirmation would change nothing.
        db.set_config(self.conn, jellyfin_link.LINKED, "anything")
        self.assertEqual(jellyfin_member.source_url(self.conn), "")

    def test_not_without_an_api_key(self):
        db.set_config(self.conn, "jellyfin_api_key", " ")
        self.assertEqual(jellyfin_member.source_url(self.conn), "")

    def test_confirm_refuses_when_unavailable(self):
        db.set_config(self.conn, "provider", "plex")
        server = FakeJellyfin()
        with self.assertRaises(jellyfin_member.Unavailable):
            self.confirm(self.bob, server)
        self.assertEqual(server.calls, [])


class ConfirmTests(_MemberBase):
    def test_each_confirmation_signs_in_under_its_own_device_id_never_the_installs(self):
        # A second sign-in from one device id ends the first (measured): the
        # install's id would end the source's own Quick Connect connection.
        first = self.confirm(self.bob)
        second = self.confirm(self.carol)
        devices = []
        for server in (first, second):
            (method, url, headers, _p, _j), = server.calls
            self.assertEqual((method, url), ("POST", URL + "/QuickConnect/Initiate"))
            self.assertNotIn("Token=", headers["Authorization"])
            devices.append(headers["Authorization"].split('DeviceId="')[1].split('"')[0])
        for device in devices:
            self.assertRegex(device, r"^trobar-member-[0-9a-f-]{36}$")
        self.assertNotEqual(devices[0], devices[1])
        self.assertNotEqual(db.get_config(self.conn, "jellyfin_device_id"), devices[0])

    def test_waiting_shows_the_code_and_its_expiry_but_never_the_secret(self):
        self.confirm(self.bob)
        found = jellyfin_member.state(self.conn, self.bob)
        self.assertEqual(found["state"], "pending")
        self.assertEqual(found["code"], "418093")
        left = datetime.fromisoformat(found["expires"]) - jellyfin_link._now()
        self.assertTrue(timedelta(minutes=9) < left <= timedelta(minutes=10), left)
        self.assertNotIn(SECRET, repr(found))
        self.assertNotIn(SECRET, repr(dict(self.row(self.bob))))

    def test_confirm_starts_the_watcher(self):
        self.confirm(self.bob)
        self.watch.assert_called_once()

    def test_quick_connect_off_says_so(self):
        with self.assertRaises(jellyfin_link.QuickConnectOff):
            self.confirm(self.bob, FakeJellyfin(enabled=False))
        self.assertEqual(jellyfin_member.state(self.conn, self.bob), {"state": "none"})

    def test_the_approver_becomes_the_members_user_and_the_sign_in_is_ended(self):
        server = self.confirm(self.bob)
        self.assertEqual(self.member_check(self.bob, server), "confirmed")
        self.assertEqual(self.mapped(self.bob), BOB_ID)
        found = jellyfin_member.state(self.conn, self.bob)
        self.assertEqual(found["account"], "bob")
        self.assertTrue(found["confirmed_at"])
        initiate_device = server.calls[0][2]["Authorization"].split('DeviceId="')[1].split('"')[0]
        (_m, _u, headers, _p, _j), = server.logouts()
        self.assertIn(f'Token="{TOKEN}"', headers["Authorization"])
        self.assertIn(f'DeviceId="{initiate_device}"', headers["Authorization"])
        self.assertNotIn(TOKEN, repr(dict(self.row(self.bob))))
        self.assertNotIn(TOKEN, repr(self.raw_config()))

    def test_confirming_another_user_replaces_an_administrators_match(self):
        self.conn.execute("UPDATE users SET jellyfin_user_id = 'user-old' WHERE id = ?", (self.bob,))
        server = self.confirm(self.bob)
        self.assertEqual(self.member_check(self.bob, server), "confirmed")
        self.assertEqual(self.mapped(self.bob), BOB_ID)

    def test_not_approved_yet_stays_pending(self):
        server = self.confirm(self.bob)
        server.approved = False
        self.assertEqual(self.member_check(self.bob, server), "pending")
        self.assertEqual(server.logouts(), [])

    def test_a_code_the_server_no_longer_knows_goes_back_to_confirm(self):
        server = self.confirm(self.bob)
        server.known = False
        self.assertEqual(self.member_check(self.bob, server), "none")

    def test_an_expired_code_goes_back_to_confirm(self):
        server = self.confirm(self.bob)
        server.approved = False
        with mock.patch.object(jellyfin_link, "_now", return_value=jellyfin_link._now() + timedelta(minutes=11)):
            self.assertEqual(self.member_check(self.bob, server), "none")

    def test_a_failed_exchange_spends_the_code_and_maps_nobody(self):
        server = self.confirm(self.bob)
        server.exchange_status = 401
        self.assertEqual(self.member_check(self.bob, server), "none")
        self.assertIsNone(self.mapped(self.bob))

    def test_the_server_not_answering_leaves_the_code_pending(self):
        self.confirm(self.bob)

        def down(*_a, **_k):
            raise jellyfin_link.requests.ConnectionError()
        self.assertEqual(self.member_check(self.bob, down), "pending")

    def test_a_check_for_one_member_leaves_the_others_code(self):
        self.confirm(self.bob)
        carol_server = self.confirm(self.carol)
        carol_server.known = False
        self.assertEqual(self.member_check(self.carol, carol_server), "none")
        self.assertEqual(jellyfin_member.state(self.conn, self.bob)["state"], "pending")


class RefusedTests(_MemberBase):
    def test_the_sources_own_user_is_the_households(self):
        db.set_config(self.conn, "jellyfin_user_id", BOB_ID)
        server = self.confirm(self.bob)
        self.assertEqual(self.member_check(self.bob, server), "household")
        self.assertIsNone(self.mapped(self.bob))
        self.assertEqual(len(server.logouts()), 1)

    def test_the_mirrors_user_is_the_households(self):
        db.set_config(self.conn, "mirror_jellyfin_user_id", BOB_ID)
        server = self.confirm(self.bob)
        self.assertEqual(self.member_check(self.bob, server), "household")
        self.assertIsNone(self.mapped(self.bob))

    def test_a_user_another_member_has_is_taken(self):
        self.conn.execute("UPDATE users SET jellyfin_user_id = ? WHERE id = ?", (BOB_ID, self.carol))
        self.conn.execute("UPDATE users SET jellyfin_user_id = 'user-old' WHERE id = ?", (self.bob,))
        server = self.confirm(self.bob)
        self.assertEqual(self.member_check(self.bob, server), "taken")
        self.assertEqual(self.mapped(self.bob), "user-old")
        self.assertEqual(self.mapped(self.carol), BOB_ID)

    def test_a_refusal_shows_until_the_next_code_or_cancel(self):
        db.set_config(self.conn, "jellyfin_user_id", BOB_ID)
        self.member_check(self.bob, self.confirm(self.bob))
        self.assertEqual(jellyfin_member.state(self.conn, self.bob)["state"], "household")
        self.confirm(self.bob)
        self.assertEqual(jellyfin_member.state(self.conn, self.bob)["state"], "pending")
        jellyfin_member.cancel(self.conn, self.bob)
        self.assertEqual(jellyfin_member.state(self.conn, self.bob), {"state": "none"})

    def test_cancel_while_a_refusal_shows_clears_it(self):
        # The card's Cancel and its no-match Remove both cancel from here.
        db.set_config(self.conn, "jellyfin_user_id", BOB_ID)
        self.member_check(self.bob, self.confirm(self.bob))
        self.assertEqual(jellyfin_member.state(self.conn, self.bob)["state"], "household")
        self.assertEqual(jellyfin_member.cancel(self.conn, self.bob), {"state": "none"})
        self.assertEqual(jellyfin_member.state(self.conn, self.bob), {"state": "none"})

    def test_cancel_after_taken_keeps_the_members_own_mapping(self):
        self.conn.execute("UPDATE users SET jellyfin_user_id = ? WHERE id = ?", (BOB_ID, self.carol))
        self.conn.execute("UPDATE users SET jellyfin_user_id = 'user-old' WHERE id = ?", (self.bob,))
        self.member_check(self.bob, self.confirm(self.bob))
        self.assertEqual(jellyfin_member.state(self.conn, self.bob)["state"], "taken")
        self.assertEqual(jellyfin_member.cancel(self.conn, self.bob), {"state": "mapped"})
        self.assertEqual(self.mapped(self.bob), "user-old")


class RaceTests(_MemberBase):
    def test_a_cancel_during_the_exchange_wins_and_maps_nobody(self):
        server = self.confirm(self.bob)
        real = server.__call__

        def cancelling(method, url, **kwargs):
            if url.endswith("/Users/AuthenticateWithQuickConnect"):
                jellyfin_member.cancel(self.conn, self.bob)
            return real(method, url, **kwargs)
        self.assertEqual(self.member_check(self.bob, cancelling), "none")
        self.assertIsNone(self.mapped(self.bob))
        # The sign-in it made is still ended.
        self.assertEqual(len(server.logouts()), 1)

    def test_an_approval_seen_twice_at_once_is_exchanged_once(self):
        server = self.confirm(self.bob)
        record = jellyfin_member._pending(self.row(self.bob))
        assert record is not None
        jellyfin_link._exchanging.add(f"member:{self.bob}:{record['code']}")
        self.addCleanup(jellyfin_link._exchanging.clear)
        self.member_check(self.bob, server)
        self.assertFalse([c for c in server.calls if c[1].endswith("/Users/AuthenticateWithQuickConnect")])


class StateTests(_MemberBase):
    def test_an_administrators_match_shows_as_mapped(self):
        self.conn.execute("UPDATE users SET jellyfin_user_id = 'user-x' WHERE id = ?", (self.bob,))
        self.assertEqual(jellyfin_member.state(self.conn, self.bob), {"state": "mapped"})

    def test_a_confirmation_counts_only_while_the_mapping_is_still_that_user(self):
        self.member_check(self.bob, self.confirm(self.bob))
        self.conn.execute("UPDATE users SET jellyfin_user_id = 'user-other' WHERE id = ?", (self.bob,))
        self.assertEqual(jellyfin_member.state(self.conn, self.bob), {"state": "mapped"})
        self.conn.execute("UPDATE users SET jellyfin_user_id = NULL WHERE id = ?", (self.bob,))
        self.assertEqual(jellyfin_member.state(self.conn, self.bob), {"state": "none"})

    def test_pending_and_refused_say_whether_the_member_has_a_user_all_the_same(self):
        self.confirm(self.bob)
        self.assertFalse(jellyfin_member.state(self.conn, self.bob)["mapped"])
        self.conn.execute("UPDATE users SET jellyfin_user_id = 'user-x' WHERE id = ?", (self.bob,))
        self.assertTrue(jellyfin_member.state(self.conn, self.bob)["mapped"])
        db.set_config(self.conn, "jellyfin_user_id", BOB_ID)
        self.member_check(self.bob, FakeJellyfin())
        found = jellyfin_member.state(self.conn, self.bob)
        self.assertEqual((found["state"], found["mapped"]), ("household", True))

    def test_cancel_keeps_a_mapping(self):
        self.member_check(self.bob, self.confirm(self.bob))
        self.confirm(self.bob)
        self.assertEqual(jellyfin_member.cancel(self.conn, self.bob)["state"], "confirmed")
        self.assertEqual(self.mapped(self.bob), BOB_ID)

    def test_remove_forgets_the_user_and_the_confirmation_of_that_member_only(self):
        self.member_check(self.bob, self.confirm(self.bob))
        self.conn.execute("UPDATE users SET jellyfin_user_id = 'user-carol' WHERE id = ?", (self.carol,))
        jellyfin_member.remove(self.conn, self.bob)
        self.assertIsNone(self.mapped(self.bob))
        self.assertIsNone(self.row(self.bob))
        self.assertEqual(self.mapped(self.carol), "user-carol")

    def test_a_deleted_member_takes_their_row_along(self):
        self.confirm(self.bob)
        self.conn.execute("DELETE FROM users WHERE id = ?", (self.bob,))
        self.assertIsNone(self.row(self.bob))


class WatchTests(_MemberBase):
    def test_a_members_code_keeps_the_watcher_going_until_it_expires(self):
        self.assertFalse(jellyfin_link._still_pending(self.conn))
        self.confirm(self.bob)
        self.assertTrue(jellyfin_link._still_pending(self.conn))
        self.assertEqual(jellyfin_member.pending_users(self.conn), [self.bob])
        later = jellyfin_link._now() + timedelta(minutes=11)
        with mock.patch.object(jellyfin_link, "_now", return_value=later):
            self.assertFalse(jellyfin_link._still_pending(self.conn))
            self.assertEqual(jellyfin_member.pending_users(self.conn), [])

    def test_resume_watches_a_members_code(self):
        self.confirm(self.bob)
        self.watch.reset_mock()
        jellyfin_link.resume(self.conn)
        self.watch.assert_called_once()

    def test_resume_drops_a_code_that_expired_while_the_server_was_stopped(self):
        self.confirm(self.bob)
        self.confirm(self.carol)
        self.conn.execute("UPDATE jellyfin_members SET pending = json_set(pending, '$.expires', ?) WHERE user_id = ?",
                          (jellyfin_link._iso(jellyfin_link._now() - timedelta(seconds=1)), self.bob))
        self.conn.commit()
        jellyfin_link.resume(self.conn)
        self.assertIsNone(self.row(self.bob)["pending"])
        self.assertIsNotNone(self.row(self.carol)["pending"])

    def test_the_watcher_completes_a_members_confirmation(self):
        server = self.confirm(self.bob)
        # The loop itself, in this thread: it returns once nothing is pending.
        with mock.patch("jellyfin_link.requests.request", side_effect=server), \
                mock.patch.object(jellyfin_link, "POLL_SECONDS", 0.01):
            jellyfin_link._watch_loop()
        self.assertEqual(self.mapped(self.bob), BOB_ID)
        self.assertEqual(jellyfin_member.state(self.conn, self.bob)["state"], "confirmed")


if __name__ == "__main__":
    unittest.main()
