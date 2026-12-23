#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Last.fm top tracks for history rules (lastfm.top_tracks, track_plays).
Mocks requests.get: no network access.

    python3 -m unittest test_lastfm_tracks -v
"""
import unittest
from datetime import date
from unittest import mock

import history_cache
import lastfm


def _resp(payload):
    r = mock.Mock()
    r.json.return_value = payload
    r.raise_for_status.return_value = None
    return r


class TopTracksTests(unittest.TestCase):
    def setUp(self):
        history_cache.clear()
        self.addCleanup(history_cache.clear)

    def test_asks_for_the_period_and_returns_the_tracks(self):
        tracks = [{"name": "Apoapsis", "playcount": "12", "artist": {"name": "Aphelion"}}]
        with mock.patch("requests.get", return_value=_resp({"toptracks": {"track": tracks}})) as get:
            self.assertEqual(tracks, lastfm.top_tracks("alice", "k", "3month", limit=1000))
        params = get.call_args.kwargs["params"]
        self.assertEqual(("user.getTopTracks", "alice", "3month", 1000),
                         (params["method"], params["user"], params["period"], params["limit"]))

    def test_an_error_answer_is_a_failure_not_nothing_played(self):
        with mock.patch("requests.get", return_value=_resp({"error": 6, "message": "User not found"})), \
                self.assertLogs("lastfm", level="WARNING") as logs:
            self.assertIsNone(lastfm.top_tracks("nobody", "secretkey", "1month"))
        self.assertNotIn("secretkey", "\n".join(logs.output))

    def test_a_network_failure_is_none_and_hides_the_key(self):
        with mock.patch("requests.get", side_effect=OSError("down at https://x/?api_key=secretkey")), \
                self.assertLogs("lastfm", level="WARNING") as logs:
            self.assertIsNone(lastfm.top_tracks("alice", "secretkey", "1month"))
        self.assertNotIn("secretkey", "\n".join(logs.output))

    def test_no_user_or_no_key_asks_nothing(self):
        with mock.patch.object(lastfm, "LASTFM_API_KEY", ""), mock.patch("requests.get") as get:
            self.assertEqual([], lastfm.top_tracks("", "k"))
            self.assertEqual([], lastfm.top_tracks("alice", ""))
        get.assert_not_called()


class SingleResultTests(unittest.TestCase):
    """Last.fm's JSON gives one result as an object, not a one-element list."""

    def setUp(self):
        history_cache.clear()
        self.addCleanup(history_cache.clear)

    def test_one_top_track_is_a_list_of_one(self):
        one = {"name": "Apoapsis", "playcount": "3", "artist": {"name": "Aphelion"}}
        with mock.patch("requests.get", return_value=_resp({"toptracks": {"track": one}})):
            tracks = lastfm.top_tracks("alice", "k", "1month")
        self.assertEqual([one], tracks)
        self.assertEqual([{"artists": ["Aphelion"], "title": "Apoapsis", "plays": 3}], lastfm.track_plays(tracks))

    def test_one_top_album_is_a_list_of_one(self):
        one = {"name": "Low Orbit", "playcount": "5", "artist": {"name": "Nebula Drift"}}
        with mock.patch("requests.get", return_value=_resp({"topalbums": {"album": one}})):
            self.assertEqual([one], lastfm.top_albums("alice", "k", "1month"))

    def test_one_recent_track_is_a_list_of_one(self):
        one = {"name": "Kindling", "artist": {"#text": "Cinder & Ash"}}
        with mock.patch("requests.get", return_value=_resp({"recenttracks": {"track": one}})):
            self.assertEqual([one], lastfm.recent_tracks("alice", "k"))

    def test_no_result_at_all_is_an_empty_list(self):
        payloads: list[dict] = [{"toptracks": {"track": ""}}, {"toptracks": {}}, {"toptracks": {"track": None}}]
        for payload in payloads:
            history_cache.clear()
            with self.subTest(payload=payload), mock.patch("requests.get", return_value=_resp(payload)):
                self.assertEqual([], lastfm.top_tracks("alice", "k", "1month"))

    def test_entries_that_are_not_objects_are_skipped(self):
        junk: list = ["Apoapsis", 3, None]
        self.assertEqual([], lastfm.track_plays(junk))


class TrackPlaysTests(unittest.TestCase):
    def test_text_counts_become_numbers_most_played_first(self):
        got = lastfm.track_plays([
            {"name": "Low Orbit", "playcount": "3", "artist": {"name": "Nebula Drift"}},
            {"name": "Apoapsis", "playcount": "12", "artist": {"name": "Aphelion"}},
        ])
        self.assertEqual([{"artists": ["Aphelion"], "title": "Apoapsis", "plays": 12},
                          {"artists": ["Nebula Drift"], "title": "Low Orbit", "plays": 3}], got)

    def test_entries_without_an_artist_a_title_or_a_count_are_left_out(self):
        got = lastfm.track_plays([
            {"name": "", "playcount": "1", "artist": {"name": "A"}},
            {"name": "T", "playcount": "1", "artist": {}},
            {"name": "T", "playcount": "1", "artist": "A"},
            {"name": "T", "playcount": "lots", "artist": {"name": "A"}},
            {"name": "Kept", "playcount": "2", "artist": {"name": "A"}},
        ])
        self.assertEqual([{"artists": ["A"], "title": "Kept", "plays": 2}], got)


if __name__ == "__main__":
    unittest.main()


class WeeklyTrackChartTests(unittest.TestCase):
    """user.getWeeklyTrackChart over any window (Forgotten favourites)."""

    def setUp(self):
        history_cache.clear()
        self.addCleanup(history_cache.clear)

    def test_asks_from_the_first_second_to_the_last_in_utc(self):
        tracks = [{"name": "Apoapsis", "playcount": "4", "artist": {"#text": "Aphelion", "mbid": ""}}]
        with mock.patch("requests.get", return_value=_resp({"weeklytrackchart": {"track": tracks}})) as get:
            got = lastfm.weekly_track_chart("alice", "k", date(1970, 1, 1), date(2026, 5, 20))
        self.assertEqual(tracks, got)
        params = get.call_args.kwargs["params"]
        self.assertEqual(("user.getWeeklyTrackChart", "alice", 0, 1779321599),
                         (params["method"], params["user"], params["from"], params["to"]))
        self.assertEqual([{"artists": ["Aphelion"], "title": "Apoapsis", "plays": 4}],
                         lastfm.weekly_track_plays(got))

    def test_an_error_answer_is_a_failure_and_hides_the_key(self):
        with mock.patch("requests.get", return_value=_resp({"error": 6, "message": "User not found"})), \
                self.assertLogs("lastfm", level="WARNING") as logs:
            self.assertIsNone(lastfm.weekly_track_chart("nobody", "secretkey", date(2026, 1, 1), date(2026, 2, 1)))
        self.assertNotIn("secretkey", "\n".join(logs.output))

    def test_an_entry_without_an_artist_is_left_out(self):
        self.assertEqual([], lastfm.weekly_track_plays([{"name": "x", "playcount": "1"},
                                                        {"name": "y", "playcount": "1", "artist": {}}]))


def _recent(page, pages, tracks):
    return _resp({"recenttracks": {"@attr": {"page": str(page), "totalPages": str(pages)}, "track": tracks}})


def _scrobble(artist, title, uts="1790000000"):
    return {"name": title, "artist": {"#text": artist}, "date": {"uts": uts}}


class RecentPlaysTests(unittest.TestCase):
    """Every scrobble since a day, counted (the "since" side of Forgotten
    favourites on Last.fm)."""

    def setUp(self):
        history_cache.clear()
        self.addCleanup(history_cache.clear)

    def test_reads_every_page_and_counts_each_track(self):
        now_playing = {"name": "Kindling", "artist": {"#text": "Cinder & Ash"}, "@attr": {"nowplaying": "true"}}
        pages = [_recent(1, 2, [now_playing, _scrobble("Aphelion", "Apoapsis"), _scrobble("Glass Meridian", "Two Suns")]),
                 _recent(2, 2, [_scrobble("Aphelion", "Apoapsis")])]
        with mock.patch("requests.get", side_effect=pages) as get:
            got = lastfm.recent_plays("alice", "k", date(2026, 5, 21))
        self.assertEqual([{"artists": ["Aphelion"], "title": "Apoapsis", "plays": 2},
                          {"artists": ["Glass Meridian"], "title": "Two Suns", "plays": 1}], got)
        self.assertEqual([1, 2], [c.kwargs["params"]["page"] for c in get.call_args_list])
        params = get.call_args.kwargs["params"]
        self.assertEqual(("user.getRecentTracks", 1779321600, 1000),
                         (params["method"], params["from"], params["limit"]))
        self.assertNotIn("to", params)

    def test_more_pages_than_it_reads_stops_after_the_first(self):
        with mock.patch("requests.get", return_value=_recent(1, 3, [_scrobble("A", "B")])) as get, \
                self.assertRaises(lastfm.TooManyScrobbles):
            lastfm.recent_plays("alice", "k", date(2026, 1, 1), max_pages=2)
        self.assertEqual(1, get.call_count)

    def test_the_ceiling_itself_is_read(self):
        pages = [_recent(1, 2, [_scrobble("A", "B")]), _recent(2, 2, [_scrobble("A", "B")])]
        with mock.patch("requests.get", side_effect=pages):
            self.assertEqual([{"artists": ["A"], "title": "B", "plays": 2}],
                             lastfm.recent_plays("alice", "k", date(2026, 1, 1), max_pages=2))

    def test_a_failure_on_any_page_is_none_not_a_partial_count(self):
        pages = [_recent(1, 2, [_scrobble("A", "B")]), OSError("down at https://x/?api_key=secretkey")]
        with mock.patch("requests.get", side_effect=pages), self.assertLogs("lastfm", level="WARNING") as logs:
            self.assertIsNone(lastfm.recent_plays("alice", "secretkey", date(2026, 1, 1)))
        self.assertNotIn("secretkey", "\n".join(logs.output))

    def test_nothing_played_is_empty_after_one_request(self):
        with mock.patch("requests.get", return_value=_recent(1, 0, [])) as get:
            self.assertEqual([], lastfm.recent_plays("alice", "k", date(2026, 1, 1)))
        self.assertEqual(1, get.call_count)
