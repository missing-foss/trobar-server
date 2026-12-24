# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The review of playlists shared by the old default: whom the notice reaches
and what ends it, the list with whose devices each playlist is on, and making
the listed ones private at once."""

import unittest
from unittest import mock

from test_routes import _RouteTestBase, _login  # noqa: F401  (also sets DATA_DIR)
# This module runs after test_routes, which removes that directory: its own
# module fixtures make it again, and clear it.
from test_routes import setUpModule, tearDownModule  # noqa: F401

import main
import notification_text
import notifications
import sync_state


class _Base(_RouteTestBase):
    def setUp(self):
        super().setUp()
        self.mix = self._make_playlist("Road trip mix", owner_user_id=self.owner)
        self.kitchen = self._make_playlist("sunday kitchen", owner_user_id=self.owner)
        self.secret = self._make_playlist("Practice pieces", owner_user_id=self.owner, shared=0)
        self.unowned = self._make_playlist("Late night radio")
        self.bobs = self._make_playlist("Bob's own", owner_user_id=self.other)
        # As the migration leaves a database that had these.
        self.conn.execute(
            "UPDATE playlists SET shared_unreviewed = 1 WHERE owner_user_id IS NOT NULL AND shared = 1")
        self.conn.commit()

    def _select(self, playlist, user, device):
        return sync_state.create_selection(self.conn, "playlist", str(playlist), user, [device])

    def _shared(self, playlist):
        return self.conn.execute("SELECT shared FROM playlists WHERE id = ?", (playlist,)).fetchone()[0]

    def _selections(self, playlist):
        return [r[0] for r in self.conn.execute(
            "SELECT created_by_user_id FROM selections WHERE type = 'playlist' AND target = ? ORDER BY 1",
            (str(playlist),))]


class NoticeTests(_Base):
    def _notes(self, user):
        notifications.clear_cache()
        with main.app.test_request_context(), mock.patch.object(notifications, "_history", return_value=[]):
            mine = notifications.for_user(self.conn, user, False)["mine"]
        return [n for n in mine if n["kind"] == "playlists_shared_by_default"]

    def test_each_owner_is_told_of_their_own(self):
        note = self._notes(self.owner)[0]
        self.assertEqual((note["key"], note["severity"], note["params"], note["target"]["tab"]),
                         ("playlists:shared_by_default", "info", {"count": 2}, "playlists"))
        self.assertEqual(self._notes(self.other)[0]["params"], {"count": 1})
        self.assertEqual(self._notes(self.admin), [])

    def test_dismissing_ends_it_even_when_the_count_changes(self):
        note = self._notes(self.owner)[0]
        notifications.dismiss(self.conn, self.owner, note["key"], note["instance"])
        self.assertEqual(self._notes(self.owner), [])
        _login(self.client, self.owner)
        self.client.patch(f"/api/provider/playlists/{self.mix}", json={"shared": False})
        self.assertEqual(self._notes(self.owner), [])

    def test_it_waits_for_a_second_account(self):
        self.conn.execute("DELETE FROM playlists WHERE owner_user_id = ?", (self.other,))
        self.conn.execute("DELETE FROM users WHERE id != ?", (self.owner,))
        self.conn.commit()
        self.assertEqual(self._notes(self.owner), [])
        self._make_user("carol")
        self.assertEqual(self._notes(self.owner)[0]["params"], {"count": 2})

    def test_one_shared_again_on_purpose_is_not_counted(self):
        _login(self.client, self.owner)
        for shared in (False, True):
            self.client.patch(f"/api/provider/playlists/{self.mix}", json={"shared": shared})
        self.assertEqual(self._shared(self.mix), 1)
        self.assertEqual(self._notes(self.owner)[0]["params"], {"count": 1})

    def test_one_shared_since_the_upgrade_is_not_counted(self):
        self._make_playlist("New and shared", owner_user_id=self.owner, shared=1)
        self.assertEqual(self._notes(self.owner)[0]["params"], {"count": 2})

    def test_its_words(self):
        for lang, count, title in (("en", 1, "1 of your playlists is visible to the other accounts"),
                                   ("en", 8, "8 of your playlists are visible to the other accounts")):
            with self.subTest(lang=lang, count=count), \
                    main.app.test_request_context(headers={"Accept-Language": lang}):
                note = {"key": "k", "instance": "1", "kind": "playlists_shared_by_default", "severity": "info",
                        "since": None, "target": {"tab": "playlists"}, "params": {"count": count}}
                told = notification_text.with_text({"mine": [note]})["mine"][0]
                self.assertEqual((told["title"], told["url"]), (title, "/#/playlists"))


class ReviewTests(_Base):
    def setUp(self):
        super().setUp()
        self.bob_phone, _ = sync_state.create_device(self.conn, self.other, "Bob's phone")
        self.admin_phone, _ = sync_state.create_device(self.conn, self.admin, "Admin's phone")
        self.own_phone, _ = sync_state.create_device(self.conn, self.owner, "Own phone")

    def _list(self, user):
        _login(self.client, user)
        r = self.client.get("/api/provider/playlists/shared")
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def _private(self, user, body):
        _login(self.client, user)
        return self.client.post("/api/provider/playlists/shared/private", json=body)

    def test_the_list_is_the_callers_own_shared_ones_by_title(self):
        self.assertEqual([p["title"] for p in self._list(self.owner)], ["Road trip mix", "sunday kitchen"])
        # An admin sees everyone's playlists, but reviews only their own.
        self.assertEqual(self._list(self.admin), [])

    def test_the_list_names_only_those_who_would_lose_it(self):
        carol = self._make_user("carol")
        carols, _ = sync_state.create_device(self.conn, carol, "Carol's phone")
        self._select(self.mix, self.other, self.bob_phone)
        self._select(self.mix, carol, carols)
        self._select(self.mix, self.admin, self.admin_phone)
        self._select(self.kitchen, self.owner, self.own_phone)
        rows = {p["title"]: p["on_devices_of"] for p in self._list(self.owner)}
        self.assertEqual(rows, {"Road trip mix": ["bob", "carol"], "sunday kitchen": []})

    def test_making_them_private_takes_them_off_other_members_devices(self):
        self._select(self.mix, self.other, self.bob_phone)
        self._select(self.mix, self.admin, self.admin_phone)
        self._select(self.mix, self.owner, self.own_phone)
        r = self._private(self.owner, {"ids": [self.mix, self.kitchen]})
        self.assertEqual((r.status_code, r.get_json()), (200, {"made_private": 2}))
        self.assertEqual((self._shared(self.mix), self._shared(self.kitchen)), (0, 0))
        self.assertEqual(self._selections(self.mix), sorted([self.admin, self.owner]))
        self.assertEqual(self._list(self.owner), [])

    def test_one_that_was_not_listed_stays_shared(self):
        self._private(self.owner, {"ids": [self.mix]})
        self.assertEqual((self._shared(self.mix), self._shared(self.kitchen)), (0, 1))

    def test_nobody_elses_is_touched_not_even_by_an_admin(self):
        self._select(self.mix, self.other, self.bob_phone)
        for user in (self.other, self.admin):
            with self.subTest(user=user):
                r = self._private(user, {"ids": [self.mix, self.unowned, self.secret, 99999]})
                self.assertEqual((r.status_code, r.get_json()), (200, {"made_private": 0}))
        self.assertEqual((self._shared(self.mix), self._shared(self.unowned)), (1, 1))
        self.assertEqual(self._selections(self.mix), [self.other])

    def test_a_body_without_a_list_of_ids_is_refused(self):
        bodies: list = [{}, [], {"ids": "1"}, {"ids": ["1"]}, {"ids": [True]}, {"ids": None}]
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self._private(self.owner, body).status_code, 400)
        self.assertEqual(self._shared(self.mix), 1)

    def test_both_need_a_session(self):
        client = main.app.test_client()
        self.assertEqual(client.get("/api/provider/playlists/shared").status_code, 401)
        self.assertEqual(client.post("/api/provider/playlists/shared/private", json={"ids": []}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
