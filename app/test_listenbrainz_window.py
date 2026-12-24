#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""listenbrainz.window_plays: a rolling window read from raw listens, page
after page backwards, as ListenBrainz's statistics (calendar periods) can't.

Mocks requests -- no network access.

    python3 -m unittest test_listenbrainz_window -v
"""
import unittest
from datetime import date, datetime, timezone
from unittest import mock

import requests

import listenbrainz

START = date(2026, 6, 1)
T0 = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp())


def _listen(at, artist="Aphelion", title="Apoapsis"):
    return {"listened_at": at, "track_metadata": {"artist_name": artist, "track_name": title}}


def _page(listens, remaining="25", reset_in="3", status=200):
    r = mock.Mock()
    r.status_code = status
    r.headers = {"X-RateLimit-Remaining": remaining, "X-RateLimit-Reset-In": reset_in}
    r.json.return_value = {"payload": {"listens": listens}}
    r.raise_for_status.side_effect = requests.HTTPError(str(status)) if status >= 400 else None
    return r


class WindowPlaysTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(listenbrainz, "_LISTENS_PAGE", 3)  # small pages, same logic
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_reads_back_until_a_listen_falls_before_the_start(self):
        pages = [
            _page([_listen(T0 + 500, title="Two Suns"), _listen(T0 + 400), _listen(T0 + 300)]),
            _page([_listen(T0 + 200), _listen(T0 - 1, title="Low Orbit"), _listen(T0 - 2)]),
        ]
        with mock.patch("listenbrainz.requests.get", side_effect=pages) as get:
            plays = listenbrainz.window_plays("alice", START)
        self.assertEqual(plays, [{"artists": ["Aphelion"], "title": "Apoapsis", "plays": 3},
                                 {"artists": ["Aphelion"], "title": "Two Suns", "plays": 1}])
        self.assertEqual(get.call_count, 2)
        self.assertNotIn("max_ts", get.call_args_list[0].kwargs["params"])
        # max_ts is exclusive: one past the last listen read, to keep its second.
        self.assertEqual(get.call_args_list[1].kwargs["params"]["max_ts"], T0 + 301)
        # min_ts is never sent: with both, ListenBrainz ignores max_ts.
        self.assertTrue(all("min_ts" not in c.kwargs["params"] for c in get.call_args_list))

    def test_a_listen_without_a_time_is_skipped_not_the_end(self):
        listens: list[dict] = [_listen(T0 + 9), {"listened_at": None, "track_metadata": {}},
                               _listen(T0 + 7, title="Two Suns")]
        with mock.patch("listenbrainz.requests.get", side_effect=[_page(listens), _page([])]):
            plays = listenbrainz.window_plays("alice", START)
        assert plays is not None
        self.assertEqual({p["title"] for p in plays}, {"Apoapsis", "Two Suns"})

    def test_listens_sharing_the_boundary_second_count_once_each(self):
        a = dict(_listen(T0 + 50, title="Two Suns"), recording_msid="a")
        b = dict(_listen(T0 + 50, title="Low Orbit"), recording_msid="b")
        c = dict(_listen(T0 + 50, title="Kindling"), recording_msid="c")
        pages = [_page([_listen(T0 + 60), a, b]),  # full page ends on second T0+50 ...
                 _page([a, b, c]),                  # ... the next starts at T0+51: a and b again, then c
                 _page([_listen(T0 - 1)])]
        with mock.patch("listenbrainz.requests.get", side_effect=pages) as get:
            plays = listenbrainz.window_plays("alice", START)
        assert plays is not None
        self.assertEqual({p["title"]: p["plays"] for p in plays},
                         {"Apoapsis": 1, "Two Suns": 1, "Low Orbit": 1, "Kindling": 1})
        self.assertEqual(get.call_args_list[1].kwargs["params"]["max_ts"], T0 + 51)

    def test_a_page_all_of_one_second_still_moves_on(self):
        same = [dict(_listen(T0 + 50), recording_msid=str(i)) for i in range(3)]
        with mock.patch("listenbrainz.requests.get", side_effect=[_page(same), _page(same), _page([])]) as get:
            listenbrainz.window_plays("alice", START)
        self.assertEqual([c.kwargs["params"].get("max_ts") for c in get.call_args_list], [None, T0 + 51, T0 + 50])

    def test_a_short_page_is_the_last(self):
        with mock.patch("listenbrainz.requests.get", return_value=_page([_listen(T0 + 5)])) as get:
            plays = listenbrainz.window_plays("alice", START)
        assert plays is not None
        self.assertEqual(plays[0]["plays"], 1)
        self.assertEqual(get.call_count, 1)

    def test_it_waits_when_the_rate_limit_is_spent(self):
        pages = [_page([_listen(T0 + 9), _listen(T0 + 8), _listen(T0 + 7)], remaining="0", reset_in="4"),
                 _page([])]
        with mock.patch("listenbrainz.requests.get", side_effect=pages), \
                mock.patch("listenbrainz.time.sleep") as sleep:
            listenbrainz.window_plays("alice", START)
        sleep.assert_called_once_with(4)

    def test_the_wait_is_capped(self):
        pages = [_page([_listen(T0 + 9), _listen(T0 + 8), _listen(T0 + 7)], remaining="0", reset_in="600"),
                 _page([])]
        with mock.patch("listenbrainz.requests.get", side_effect=pages), \
                mock.patch("listenbrainz.time.sleep") as sleep:
            listenbrainz.window_plays("alice", START)
        sleep.assert_called_once_with(listenbrainz._RATE_WAIT_MAX_S)

    def test_more_pages_than_it_reads_is_too_many(self):
        full = _page([_listen(T0 + 9), _listen(T0 + 8), _listen(T0 + 7)])
        with mock.patch("listenbrainz.requests.get", return_value=full) as get, \
                self.assertRaises(listenbrainz.TooManyListens):
            listenbrainz.window_plays("alice", START, max_pages=2)
        self.assertEqual(get.call_count, 2)

    def test_a_failure_is_none_and_no_username_is_empty(self):
        with mock.patch("listenbrainz.requests.get", return_value=_page([], status=503)):
            self.assertIsNone(listenbrainz.window_plays("alice", START))
        with mock.patch("listenbrainz.requests.get") as get:
            self.assertEqual(listenbrainz.window_plays("", START), [])
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
