#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""ListenBrainz periods are rolling windows, counted from listens, in every
view that reads them: the label "last month" means the last 30 days, not a
calendar month, whose statistics ListenBrainz computes instead.

The fixture straddles a calendar boundary: today is 15 January 2027, the
last 30 days start on 17 December. Their listens are one on 10 January and
one on 20 December; one on 10 December is outside. A calendar month (January
or December) gives a different set, so a calendar-period implementation fails.

Mocks requests -- no network access.

    python3 -m unittest test_listenbrainz_rolling -v
"""
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import db
import history_cache
import history_rules
import listenbrainz
import rule_playlists
import web_common

TODAY = date(2027, 1, 15)


def _at(day):
    return int(datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc).timestamp())


LISTENS = [  # newest first, as ListenBrainz sends them
    {"listened_at": _at(date(2027, 1, 10)),
     "track_metadata": {"artist_name": "Aphelion", "track_name": "Apoapsis", "release_name": "Orbits"}},
    {"listened_at": _at(date(2026, 12, 20)),
     "track_metadata": {"artist_name": "Glass Meridian", "track_name": "Two Suns", "release_name": "Binary"}},
    {"listened_at": _at(date(2026, 12, 10)),
     "track_metadata": {"artist_name": "Nebula Drift", "track_name": "Low Orbit", "release_name": "Drift"}},
]
IN_WINDOW_ALBUMS = {("aphelion", "orbits"), ("glass meridian", "binary")}
IN_WINDOW_TRACKS = {"Apoapsis", "Two Suns"}


def _get(url, params=None, **kwargs):
    assert "/stats/" not in url, f"asked ListenBrainz's calendar statistics: {url}"
    r = mock.Mock()
    r.status_code = 200
    r.headers = {"X-RateLimit-Remaining": "25"}
    r.json.return_value = {"payload": {"listens": LISTENS}}
    r.raise_for_status.return_value = None
    return r


class RollingWindowTests(unittest.TestCase):
    def setUp(self):
        history_cache.clear()
        self.addCleanup(history_cache.clear)
        for target, kwargs in ((listenbrainz, {"_today": mock.Mock(return_value=TODAY)}),):
            for name, value in kwargs.items():
                patcher = mock.patch.object(target, name, value)
                patcher.start()
                self.addCleanup(patcher.stop)
        get = mock.patch("listenbrainz.requests.get", side_effect=_get)
        self.get = get.start()
        self.addCleanup(get.stop)

    def test_release_groups_count_the_last_30_days(self):
        albums = listenbrainz.top_release_groups("alice", "month") or []
        self.assertEqual({(a["artist_name"].lower(), a["release_group_name"].lower()) for a in albums},
                         IN_WINDOW_ALBUMS)

    def test_recordings_count_the_last_30_days(self):
        tracks = listenbrainz.top_recordings("alice", "month") or []
        self.assertEqual({t["track_name"] for t in tracks}, IN_WINDOW_TRACKS)

    def test_most_played_counts_the_last_30_days(self):
        out = listenbrainz.most_played("alice", "month") or []
        self.assertEqual({(o["artist"].lower(), o["album"].lower()) for o in out}, IN_WINDOW_ALBUMS)

    def test_all_time_stays_the_statistics(self):
        self.get.side_effect = None
        stats = mock.Mock(status_code=200)
        stats.json.return_value = {"payload": {"release_groups": []}}
        stats.raise_for_status.return_value = None
        self.get.return_value = stats
        listenbrainz.top_release_groups("alice", "all_time")
        self.assertIn("/stats/", self.get.call_args.args[0])

    def test_every_range_is_its_number_of_days_today_included(self):
        for range_, days in listenbrainz.ROLLING_DAYS.items():
            with self.subTest(range_):
                self.assertEqual((TODAY - listenbrainz._rolling_start(range_)).days, days - 1)


class RollingWindowViewTests(unittest.TestCase):
    """The views on top: Suggestions and Most played, history rules, auto-fit."""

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
        user = self.conn.execute("INSERT INTO users (username, listenbrainz_username) VALUES ('alice', 'alice')").lastrowid
        assert user is not None
        self.user: int = user
        for i, listen in enumerate(LISTENS):
            meta = listen["track_metadata"]
            self.conn.execute(
                "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) VALUES (?, ?, ?, ?, 1, 0)",
                (f"{i}.flac", meta["artist_name"], meta["release_name"], meta["track_name"]))
        self.conn.commit()
        history_cache.clear()
        self.addCleanup(history_cache.clear)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(listenbrainz, "_today", return_value=TODAY).start()
        mock.patch("listenbrainz.requests.get", side_effect=_get).start()
        mock.patch.object(history_rules, "date", wraps=date).start().today.return_value = TODAY

    def test_most_played_widget(self):
        items, sources = web_common._most_played_for(self.conn, self.user, "1month", 10)
        self.assertEqual(sources["listenbrainz"], "ok")
        self.assertEqual({(i["artist"].lower(), i["album"].lower()) for i in items}, IN_WINDOW_ALBUMS)

    def test_suggestions(self):
        # The range the Suggestions feed passes for "last month". (The feed
        # itself would also list these albums as recently added first.)
        items = listenbrainz.suggestions(self.conn, "alice", web_common._LASTFM_PERIOD_TO_LISTENBRAINZ_RANGE["1month"])
        self.assertEqual({(i["artist"].lower(), i["album"].lower()) for i in items or []}, IN_WINDOW_ALBUMS)

    def test_most_played_rule(self):
        rule = rule_playlists.validate({"history": {"family": "most_played", "days": 30}})
        ids = rule_playlists.track_ids(self.conn, rule, self.user)
        titles = {self.conn.execute("SELECT title FROM tracks WHERE id = ?", (t,)).fetchone()[0] for t in ids}
        self.assertEqual(titles, IN_WINDOW_TRACKS)

    def test_auto_fit_ranking(self):
        self.assertEqual(set(web_common._ranked_album_keys_for_user(self.conn, self.user, "1month") or []),
                         IN_WINDOW_ALBUMS)


if __name__ == "__main__":
    unittest.main()
