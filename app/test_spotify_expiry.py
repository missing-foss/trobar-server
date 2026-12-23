#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""How long a Spotify link lasts, what the card and the bell are told about
it, and links left without the app's credentials."""

import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import db
import spotify_expiry
import sync_state


def _utc(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


class DatesTests(unittest.TestCase):

    def test_six_calendar_months(self):
        self.assertEqual(spotify_expiry.expires_at("2026-12-10 08:30:00"), "2027-06-10 08:30:00")
        self.assertEqual(spotify_expiry.expires_at("2026-07-15 23:59:59"), "2027-01-15 23:59:59")

    def test_a_day_the_month_lacks_is_its_last_day(self):
        self.assertEqual(spotify_expiry.expires_at("2026-08-31 12:00:00"), "2027-02-28 12:00:00")
        self.assertEqual(spotify_expiry.expires_at("2027-08-31 12:00:00"), "2028-02-29 12:00:00")

    def test_no_date_none(self):
        self.assertIsNone(spotify_expiry.expires_at(None))
        self.assertIsNone(spotify_expiry.expires_at("not a date"))
        self.assertIsNone(spotify_expiry.delete_at(None))

    def test_deleted_five_days_after_the_end(self):
        self.assertEqual(spotify_expiry.delete_at("2027-06-10 03:00:00"), "2027-06-15 03:00:00")


class _Base(unittest.TestCase):

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-spotify-expiry-"))
        self._prev = db.DB_PATH, db.DATA_DIR
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "test.db"
        db.init_db()
        self.conn = db.get_conn()
        cur = self.conn.execute("INSERT INTO users (username) VALUES ('alice')")
        self.alice = sync_state._new_id(cur)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        db.DB_PATH, db.DATA_DIR = self._prev
        shutil.rmtree(self._tmp)

    def _set(self, **columns):
        names = ", ".join(f"{k} = ?" for k in columns)
        self.conn.execute(f"UPDATE users SET {names} WHERE id = ?", (*columns.values(), self.alice))
        self.conn.commit()



class StateTests(_Base):

    def _state(self, now="2026-12-12 12:00:00"):
        return spotify_expiry.state(self.conn, self.alice, now=_utc(now))

    def test_not_linked_says_nothing(self):
        self.assertEqual(self._state(), {"linked_at": None, "expires_at": None, "expiring": False,
                                         "no_date": False, "ended": None})

    def test_linked_with_a_date(self):
        self._set(spotify_refresh_token="rt", spotify_linked_at="2026-12-10 08:00:00")
        st = self._state()
        self.assertEqual((st["linked_at"], st["expires_at"], st["expiring"], st["no_date"], st["ended"]),
                         ("2026-12-10 08:00:00", "2027-06-10 08:00:00", False, False, None))

    def test_warned_from_fourteen_days_before(self):
        self._set(spotify_refresh_token="rt", spotify_linked_at="2026-12-10 08:00:00")
        self.assertFalse(self._state("2027-05-27 07:59:59")["expiring"])
        self.assertTrue(self._state("2027-05-27 08:00:00")["expiring"])
        self.assertTrue(self._state("2027-06-11 08:00:00")["expiring"], "until a sync finds it ended")

    def test_linked_before_the_date_was_kept(self):
        self._set(spotify_refresh_token="rt")
        st = self._state()
        self.assertEqual((st["no_date"], st["expiring"], st["expires_at"]), (True, False, None))

    def test_ended_at_the_six_months_or_refused_before(self):
        self._set(spotify_linked_at="2026-06-12 08:00:00", spotify_link_rejected_at="2026-12-11 08:00:00")
        cur = self.conn.execute("INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id) "
                                "VALUES ('A', 'spotify', 'a', ?), ('B', 'spotify', 'b', ?), ('C', 'tidal', 'c', ?)",
                                (self.alice, self.alice, self.alice))
        self.assertTrue(cur.rowcount)
        self.conn.commit()
        # A day before the end counts as the end: the sync that finds it
        # runs some time after.
        self.assertEqual(self._state()["ended"], {"at": "2026-12-11 08:00:00", "delete_at": "2026-12-16 08:00:00",
                                                  "why": "expired", "playlists": 2})
        self._set(spotify_link_rejected_at="2026-12-11 07:59:59")
        self.assertEqual(self._state()["ended"]["why"], "refused")
        self._set(spotify_linked_at=None)
        self.assertEqual(self._state()["ended"]["why"], "refused", "no date: nothing says it was the end")
        self._set(spotify_refresh_token="rt")
        self.assertEqual(self._state()["ended"]["why"], "no_app")
        self.assertIsNone(self._state()["linked_at"], "an ended link is not linked")
        # The token kept while the credentials are set: Spotify refused them.
        db.set_config(self.conn, "spotify_client_id", "cid")
        db.set_config(self.conn, "spotify_client_secret", "csec")
        self.conn.commit()
        self.assertEqual(self._state()["ended"]["why"], "app_refused")


class ReconcileAppTests(_Base):

    def _rows(self):
        return {r["username"]: (r["spotify_refresh_token"], r["spotify_link_rejected_at"] is not None)
                for r in self.conn.execute("SELECT username, spotify_refresh_token, spotify_link_rejected_at FROM users")}

    def test_without_the_app_a_link_ends_and_comes_back_with_it(self):
        self._set(spotify_refresh_token="rt")
        cur = self.conn.execute("INSERT INTO users (username, spotify_link_rejected_at) "
                                "VALUES ('bob', '2026-12-01 03:00:00')")
        self.assertTrue(cur.rowcount)
        self.conn.commit()
        self.assertEqual(spotify_expiry.reconcile_app(self.conn), (1, 0))
        self.conn.commit()
        self.assertEqual(self._rows(), {"alice": ("rt", True), "bob": (None, True)})
        self.assertEqual(spotify_expiry.reconcile_app(self.conn), (0, 0), "stamped once")
        db.set_config(self.conn, "spotify_client_id", "cid")
        self.conn.commit()
        self.assertEqual(spotify_expiry.reconcile_app(self.conn), (0, 0), "both credentials are needed")
        db.set_config(self.conn, "spotify_client_secret", "csec")
        self.conn.commit()
        self.assertEqual(spotify_expiry.reconcile_app(self.conn), (0, 1))
        self.conn.commit()
        # Bob's link was refused by Spotify: the app coming back changes nothing.
        self.assertEqual(self._rows(), {"alice": ("rt", False), "bob": (None, True)})

    def test_a_restart_never_restores_a_link_spotify_refused_the_app_for(self):
        db.set_config(self.conn, "spotify_client_id", "cid")
        db.set_config(self.conn, "spotify_client_secret", "csec")
        self._set(spotify_refresh_token="rt", spotify_link_rejected_at="2026-12-10 03:00:00")
        self.assertEqual(spotify_expiry.reconcile_app(self.conn, restore=False), (0, 0))
        self.assertEqual(self._rows(), {"alice": ("rt", True)})
        self.assertEqual(spotify_expiry.reconcile_app(self.conn), (0, 1), "the admin's save does")


if __name__ == "__main__":
    unittest.main()
