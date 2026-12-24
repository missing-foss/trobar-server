# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Giving a playlist to a member when its source doesn't say whose it is: the
route, what the list tells an admin, and what later syncs keep."""

import unittest
from unittest import mock

from test_routes import _RouteTestBase, _login  # noqa: F401  (also sets DATA_DIR)
# This module may run after test_routes, which removes that directory: its own
# module fixtures make it again, and clear it.
from test_routes import setUpModule, tearDownModule  # noqa: F401

import main
import playlist_sync
import sync_state


class _Provider:
    def get_playlist_tracks(self, title, source_playlist_id=None, **_kwargs):
        return {"status": "ok", "tracks": [
            {"position": i, "artist": "A", "title": f"S{i}", "album": None} for i in range(3)]}


class _Base(_RouteTestBase):
    def setUp(self):
        super().setUp()
        self.radio = self._make_playlist("Late night radio")
        self.conn.execute("UPDATE playlists SET source_provider = 'music_assistant', source_playlist_id = 'ma1' "
                          "WHERE id = ?", (self.radio,))
        self.conn.commit()
        self.bob_phone, _ = sync_state.create_device(self.conn, self.other, "Bob's phone")

    def _drop_device(self):
        self.conn.execute("DELETE FROM devices WHERE id = ?", (self.bob_phone,))

    def _select(self, user, device, playlist=None):
        return sync_state.create_selection(self.conn, "playlist", str(playlist or self.radio), user, [device])

    def _selected_by(self):
        return [r[0] for r in self.conn.execute(
            "SELECT created_by_user_id FROM selections WHERE type = 'playlist' AND target = ? ORDER BY 1",
            (str(self.radio),))]

    def _row(self):
        return tuple(self.conn.execute("SELECT owner_user_id, shared FROM playlists WHERE id = ?",
                                       (self.radio,)).fetchone())

    def _get(self, user, playlist=None):
        _login(self.client, user)
        return self.client.get(f"/api/provider/playlists/{playlist or self.radio}/owner")

    def _put(self, user, body, playlist=None):
        _login(self.client, user)
        return self.client.put(f"/api/provider/playlists/{playlist or self.radio}/owner", json=body)

    def _listed(self, user, path="/api/provider/playlists"):
        _login(self.client, user)
        return {p["id"]: p for p in self.client.get(path).get_json()}

    def _sync(self, **kwargs):
        playlist_sync._sync_one_playlist(self.conn, _Provider(), "music_assistant", "Late night radio",
                                         source_playlist_id="ma1", **kwargs)
        self.conn.commit()


class RouteTests(_Base):
    def test_given_to_a_member_it_is_private_to_them_at_once(self):
        self._select(self.other, self.bob_phone)
        r = self._put(self.admin, {"owner_user_id": self.owner})
        self.assertEqual((r.status_code, r.get_json()), (200, {"status": "ok", "owner_user_id": self.owner}))
        self.assertEqual(self._row(), (self.owner, 0))
        self.assertEqual(self._selected_by(), [])
        self.assertIn(self.radio, self._listed(self.owner))
        self.assertNotIn(self.radio, self._listed(self.other))

    def test_the_new_owners_and_an_admins_selections_stay(self):
        self._select(self.other, self.bob_phone)
        self._select(self.admin, self.bob_phone)
        self._put(self.admin, {"owner_user_id": self.other})
        self.assertEqual(self._selected_by(), sorted([self.other, self.admin]))

    def test_back_to_everyone(self):
        self._put(self.admin, {"owner_user_id": self.owner})
        self.assertEqual(self._put(self.admin, {"owner_user_id": None}).status_code, 200)
        self.assertEqual(self._row(), (None, 1))
        self.assertIn(self.radio, self._listed(self.other))
        self._sync()
        self.assertEqual(self._row(), (None, 1))

    def test_given_to_the_same_member_again_keeps_it_shared(self):
        self._put(self.admin, {"owner_user_id": self.owner})
        self.conn.execute("UPDATE playlists SET shared = 1 WHERE id = ?", (self.radio,))
        self.conn.commit()
        self._select(self.other, self.bob_phone)
        self._put(self.admin, {"owner_user_id": self.owner})
        self.assertEqual(self._row(), (self.owner, 1))
        self.assertEqual(self._selected_by(), [self.other])

    def test_what_the_dialog_is_told(self):
        self._select(self.other, self.bob_phone)
        got = self._get(self.admin).get_json()
        self.assertEqual((got["owner_user_id"], got["source_owner"]), (None, None))
        self.assertEqual({u["id"] for u in got["users"]}, {self.owner, self.other, self.admin})
        self.assertEqual(got["devices"], [{"selected_by": self.other, "device_id": self.bob_phone, "username": "bob"}])
        self.conn.execute("UPDATE playlists SET source_owner = 'zoe' WHERE id = ?", (self.radio,))
        self.conn.commit()
        self.assertEqual(self._get(self.admin).get_json()["source_owner"], "zoe")

    def test_a_device_that_keeps_it_by_an_admins_selection_is_not_named(self):
        self._select(self.other, self.bob_phone)
        self._select(self.admin, self.bob_phone)
        self.assertEqual(self._get(self.admin).get_json()["devices"], [])

    def test_only_an_admin(self):
        for user in (self.owner, self.other):
            with self.subTest(user=user):
                self.assertEqual(self._get(user).status_code, 403)
                self.assertEqual(self._put(user, {"owner_user_id": user}).status_code, 403)
        self.assertEqual(main.app.test_client().get(f"/api/provider/playlists/{self.radio}/owner").status_code, 401)
        self.assertEqual(self._row(), (None, 1))

    def test_one_whose_source_names_its_owner_is_refused(self):
        alices = self._make_playlist("Alice's own", owner_user_id=self.owner)
        hidden = self._make_playlist("Private elsewhere")
        self.conn.execute("UPDATE playlists SET source_private = 1 WHERE id = ?", (hidden,))
        self.conn.commit()
        for playlist in (alices, hidden):
            with self.subTest(playlist=playlist):
                self.assertEqual(self._get(self.admin, playlist).status_code, 409)
                self.assertEqual(self._put(self.admin, {"owner_user_id": self.other}, playlist).status_code, 409)
                self.assertFalse(self._listed(self.admin)[playlist]["owner_settable"])
        self.assertEqual(self._put(self.admin, {"owner_user_id": None}, 99999).status_code, 404)

    def test_everyone_is_never_guessed_from_a_bad_body(self):
        self._put(self.admin, {"owner_user_id": self.owner})
        bodies: list = [{}, [], "x", {"owner_user_id": True}, {"owner_user_id": "1"}, {"owner_user_id": 99999}]
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self._put(self.admin, body).status_code, 400)
        self.assertEqual(self._row(), (self.owner, 0))

    def test_the_list_offers_it_to_an_admin_only(self):
        self.assertTrue(self._listed(self.admin)[self.radio]["owner_settable"])
        self.assertFalse(self._listed(self.owner)[self.radio]["owner_settable"])
        self._put(self.admin, {"owner_user_id": self.owner})
        self.assertTrue(self._listed(self.admin)[self.radio]["owner_settable"])
        self.assertFalse(self._listed(self.owner)[self.radio]["owner_settable"])

    def test_the_apps_are_not_told(self):
        _phone, token = sync_state.create_device(self.conn, self.admin, "Admin's phone")
        listed = main.app.test_client().get("/api/app/playlists", headers={"Authorization": f"Bearer {token}"}).get_json()
        radio = next(p for p in listed if p["id"] == self.radio)
        self.assertNotIn("owner_settable", radio)

    def test_with_one_account_there_is_nobody_to_choose(self):
        self._drop_device()
        self.conn.execute("DELETE FROM users WHERE id != ?", (self.admin,))
        self.conn.commit()
        self.assertFalse(self._listed(self.admin)[self.radio]["owner_settable"])


class SyncTests(_Base):
    def test_a_sync_keeps_the_given_owner_and_their_sharing(self):
        self._put(self.admin, {"owner_user_id": self.owner})
        self._sync()
        self.assertEqual(self._row(), (self.owner, 0))
        self.conn.execute("UPDATE playlists SET shared = 1 WHERE id = ?", (self.radio,))
        self.conn.commit()
        self._sync()
        self.assertEqual(self._row(), (self.owner, 1))

    def test_an_owner_the_source_names_comes_first(self):
        self._put(self.admin, {"owner_user_id": self.owner})
        self._sync(owner_user_id=self.other)
        self.assertEqual(self._row(), (self.other, 0))
        self.assertFalse(self._listed(self.admin)[self.radio]["owner_settable"])
        self._sync()
        self.assertEqual(self._row(), (self.owner, 0))

    def test_given_to_someone_else_later_stays_theirs(self):
        self._put(self.admin, {"owner_user_id": self.owner})
        self._put(self.admin, {"owner_user_id": self.other})
        self._sync()
        self.assertEqual(self._row(), (self.other, 0))

    def test_once_the_source_names_the_same_member_it_is_theirs_and_not_the_admins_to_give(self):
        self._put(self.admin, {"owner_user_id": self.owner})
        self._sync(owner_user_id=self.owner)
        self.assertFalse(self._listed(self.admin)[self.radio]["owner_settable"])
        self.assertEqual(self._get(self.admin).status_code, 409)
        self.assertEqual(self._put(self.admin, {"owner_user_id": None}).status_code, 409)
        self.assertEqual(self._row(), (self.owner, 0))
        # The source no longer says: the admin's choice holds again.
        self._sync()
        self.assertEqual(self._row(), (self.owner, 0))
        self.assertTrue(self._listed(self.admin)[self.radio]["owner_settable"])

    def test_one_turned_private_at_its_source_leaves_the_member(self):
        self._put(self.admin, {"owner_user_id": self.owner})
        self._sync(source_owner="zoe", source_private=True)
        self.assertIsNone(self._row()[0])
        self.assertNotIn(self.radio, self._listed(self.owner))

    def test_a_source_switch_still_pairs_it_with_an_unowned_one(self):
        for i in range(3):
            track = sync_state._new_id(self.conn.execute(
                "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) VALUES (?, 'A', 'B', ?, 1, 0)",
                (f"s{i}.flac", f"S{i}")))
            self.conn.execute("INSERT INTO playlist_tracks (playlist_id, position, artist, title, matched_track_id) "
                              "VALUES (?, ?, 'A', ?, ?)", (self.radio, i, f"S{i}", track))
        self.conn.commit()
        self._put(self.admin, {"owner_user_id": self.owner})
        listing: list = [{"title": "Late night radio", "owner": None, "src_id": "s1", "kwargs": {}}]
        with mock.patch.object(playlist_sync, "_target_listing", return_value=listing), \
                mock.patch.object(playlist_sync, "_switch_removal_ids", return_value=[self.radio]):
            plan = playlist_sync.plan_carry_over(self.conn, "music_assistant", "subsonic", _Provider())
        self.assertEqual(plan["pairs"], [(self.radio, "s1", "Late night radio")])
        # Once its source names the member, it is no longer the same as an unowned one.
        self._sync(owner_user_id=self.owner)
        with mock.patch.object(playlist_sync, "_target_listing", return_value=listing), \
                mock.patch.object(playlist_sync, "_switch_removal_ids", return_value=[self.radio]):
            plan = playlist_sync.plan_carry_over(self.conn, "music_assistant", "subsonic", _Provider())
        self.assertEqual(plan["pairs"], [])


if __name__ == "__main__":
    unittest.main()
