#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Auto-fit's ranking: every listening history source the owner has, an
album once at its highest count, and no ranking at all when one of them
didn't answer.

Mocks every service -- no network access.

    python3 -m unittest test_autofit_ranking -v
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import credential_store
import db
import device_plays
import koito
import lastfm
import listenbrainz
import maloja
import web_common


def _fm(*albums):
    """Last.fm top albums, as user.getTopAlbums names them."""
    return [{"name": album, "artist": {"name": artist}, "playcount": str(n)} for artist, album, n in albums]


def _plain(*albums):
    """ListenBrainz, Maloja and device plays, as their most_played() names them."""
    return [{"artist": artist, "album": album, "playcount": n, "image_url": None} for artist, album, n in albums]


class RankingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("DATA_DIR", Path(tmp.name)), ("DB_PATH", Path(tmp.name) / "t.db")):
            patcher = mock.patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        db.init_db()
        self.conn = db.get_conn()
        self.addCleanup(self.conn.close)
        user = self.conn.execute("INSERT INTO users (username) VALUES ('alice')").lastrowid
        assert user is not None
        self.user: int = user
        self.conn.commit()
        lastfm._refused.clear()
        self.addCleanup(lastfm._refused.clear)
        self.fm = self._patch(lastfm, "top_albums", [])
        self.lb = self._patch(listenbrainz, "most_played", [])
        self.mj = self._patch(maloja, "most_played", [])
        self.ko = self._patch(koito, "most_played", [])
        self.dp = self._patch(device_plays, "most_played", [])

    def _patch(self, module, name, value):
        patcher = mock.patch.object(module, name, return_value=value)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _set(self, **columns):
        for column, value in columns.items():
            self.conn.execute(f"UPDATE users SET {column} = ? WHERE id = ?", (value, self.user))
        self.conn.commit()

    def rank(self, period="6month"):
        return web_common._ranked_album_keys_for_user(self.conn, self.user, period)

    def test_without_any_source_there_is_no_ranking(self):
        self.assertIsNone(self.rank())
        for m in (self.fm, self.lb, self.mj, self.ko, self.dp):
            m.assert_not_called()

    def test_each_source_alone_ranks(self):
        cases: dict[str, tuple[dict, mock.Mock, list]] = {
            "lastfm": ({"lastfm_username": "alice-fm"}, self.fm, _fm(("Air", "Moon Safari", 9), ("Beck", "Odelay", 4))),
            "listenbrainz": ({"listenbrainz_username": "alice-lb"}, self.lb,
                             _plain(("Air", "Moon Safari", 9), ("Beck", "Odelay", 4))),
            "maloja": ({"maloja_url": "http://maloja.invalid"}, self.mj,
                       _plain(("Air", "Moon Safari", 9), ("Beck", "Odelay", 4))),
            "koito": ({"koito_url": "http://koito.invalid"}, self.ko,
                      _plain(("Air", "Moon Safari", 9), ("Beck", "Odelay", 4))),
            "device_plays": ({"device_plays_enabled": 1}, self.dp,
                             _plain(("Air", "Moon Safari", 9), ("Beck", "Odelay", 4))),
        }
        for name, (columns, source, answer) in cases.items():
            with self.subTest(name):
                self._set(lastfm_username=None, listenbrainz_username=None, maloja_url=None, koito_url=None,
                          device_plays_enabled=0)
                self._set(**columns)
                source.return_value = answer
                self.assertEqual(self.rank(), [("air", "moon safari"), ("beck", "odelay")])
                source.return_value = []

    def test_an_album_counts_once_at_its_highest_count_never_the_sum(self):
        self._set(lastfm_username="alice-fm", listenbrainz_username="alice-lb", maloja_url="http://maloja.invalid")
        self.fm.return_value = _fm(("Air", "Moon Safari", 5), ("Beck", "Odelay", 7))
        self.lb.return_value = _plain(("AIR", "moon safari", 6), ("Caribou", "Swim", 2))
        self.mj.return_value = _plain(("Air", "Moon Safari", 1))
        # Moon Safari: max(5, 6, 1) = 6 < Odelay's 7; a sum (12) would put it first.
        self.assertEqual(self.rank(), [("beck", "odelay"), ("air", "moon safari"), ("caribou", "swim")])

    def test_listenbrainz_is_asked_for_the_range_most_played_uses(self):
        self._set(listenbrainz_username="alice-lb")
        self.rank("12month")
        self.assertEqual(self.lb.call_args.args[1], "year")

    def test_a_source_that_does_not_answer_means_no_ranking_and_names_itself(self):
        self._set(lastfm_username="alice-fm", listenbrainz_username="alice-lb", maloja_url="http://maloja.invalid",
                  koito_url="http://koito.invalid")
        self.fm.return_value = _fm(("Air", "Moon Safari", 5))
        for source, mocked in (("listenbrainz", self.lb), ("maloja", self.mj), ("koito", self.ko)):
            with self.subTest(source):
                mocked.return_value = None
                with self.assertRaises(web_common._RankingUnavailable) as raised:
                    self.rank()
                self.assertEqual((raised.exception.source, raised.exception.refused), (source, None))
                mocked.return_value = []

    def test_koito_is_read_with_the_persons_own_key(self):
        self._set(koito_url="http://koito.invalid",
                  koito_api_key_enc=credential_store.encrypt("made-up-key", self.user, "koito_api_key"))
        self.rank("12month")
        self.assertEqual(self.ko.call_args.args[1:3], ("http://koito.invalid", "12month"))
        self.assertEqual(self.ko.call_args.kwargs["api_key"], "made-up-key")

    def test_a_refused_lastfm_key_says_whose(self):
        self._set(lastfm_username="alice-fm", lastfm_api_key="alices-key")

        def refuse(username, key, *args, **kwargs):
            lastfm._note_answer(key, {"error": 26, "message": "Suspended API key"})
            return None

        self.fm.side_effect = refuse
        with self.assertRaises(web_common._RankingUnavailable) as raised:
            self.rank()
        self.assertEqual((raised.exception.source, raised.exception.refused), ("lastfm", "own"))

    def test_an_empty_answer_is_a_ranking_not_a_failure(self):
        self._set(listenbrainz_username="alice-lb")
        self.assertEqual(self.rank(), [])


if __name__ == "__main__":
    unittest.main()
