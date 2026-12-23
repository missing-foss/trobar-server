#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""#218: listening history per track, for history rules. Maloja's charts are
tested with its other calls, in test_maloja.py."""

import os
import sys
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(__file__))

import history_cache  # noqa: E402
import listenbrainz  # noqa: E402

# The shape ListenBrainz documents for /1/stats/user/<user>/recordings, with invented names.
RECORDINGS: dict = {"payload": {"recordings": [
    {"artist_mbids": [], "artist_name": "Aphelion", "listen_count": 25,
     "recording_mbid": "0fe11cd3-0be4-467b-84fa-0bd524d45d74", "release_name": "Parallax", "track_name": "Apoapsis"},
    {"artist_name": "Glass Meridian", "listen_count": 23, "track_name": "Meridian"},
    {"artist_name": "", "listen_count": 9, "track_name": "No Artist"},
    {"artist_name": "Cinder & Ash", "listen_count": 4, "track_name": ""},
], "count": 4, "total_recording_count": 175, "range": "all_time"}}


def _resp(body=None, status=200):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = body
    r.raise_for_status.side_effect = None if status < 400 else Exception(f"HTTP {status}")
    return r


class ListenBrainzRecordingTests(unittest.TestCase):
    def setUp(self):
        history_cache.clear()

    def test_all_time_asks_the_statistics_and_reads_the_recordings(self):
        # all_time is the one range still read from the statistics; the
        # others are rolling windows from listens (test_listenbrainz_rolling).
        with mock.patch("requests.get", return_value=_resp(RECORDINGS)) as get:
            got = listenbrainz.top_recordings("alice", "all_time", 50)
        self.assertTrue(get.call_args.args[0].endswith("/1/stats/user/alice/recordings"))
        self.assertEqual({"range": "all_time", "count": 50}, get.call_args.kwargs["params"])
        self.assertEqual(RECORDINGS["payload"]["recordings"], got)

    def test_not_computed_yet_is_empty_not_a_failure(self):
        with mock.patch("requests.get", return_value=_resp(None, 204)):
            self.assertEqual([], listenbrainz.top_recordings("alice", "all_time"))

    def test_no_user_is_empty_and_a_failure_is_none(self):
        self.assertEqual([], listenbrainz.top_recordings(""))
        with mock.patch("requests.get", return_value=_resp(None, 500)):
            self.assertIsNone(listenbrainz.top_recordings("bob"))

    def test_plays_per_track_drop_entries_without_an_artist_or_a_title(self):
        self.assertEqual([
            {"artists": ["Aphelion"], "title": "Apoapsis", "plays": 25},
            {"artists": ["Glass Meridian"], "title": "Meridian", "plays": 23},
        ], listenbrainz.recording_plays(RECORDINGS["payload"]["recordings"]))


if __name__ == "__main__":
    unittest.main()
