#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""#218: history entries matched to library tracks (history_tracks)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
_TMP = tempfile.mkdtemp()
os.environ.setdefault("DATA_DIR", _TMP)

import db  # noqa: E402
import history_tracks  # noqa: E402


class MatchPlaysTests(unittest.TestCase):
    def setUp(self):
        fd, path = tempfile.mkstemp(suffix=".db", dir=_TMP)
        os.close(fd)
        self._db_path = Path(path)
        db.DB_PATH = self._db_path
        db.init_db()
        self.conn = db.get_conn()
        self.ids = {}
        for i, (artist, title) in enumerate([
                ("Aphelion", "Apoapsis"),
                ("Paper Cartographer feat. Aphelion", "Contour"),
                ("Glass Meridian & Nebula Drift", "Two Suns"),
                ("Cinder & Ash", "Kindling")]):
            cur = self.conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                                    "VALUES (?, ?, 'A', ?, 1, 0)", (f"{i}.flac", artist, title))
            self.ids[title] = cur.lastrowid
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self._db_path.unlink(missing_ok=True)

    def test_a_split_credit_in_another_order_finds_the_track(self):
        got = history_tracks.match_plays(self.conn, [
            {"artists": ["Aphelion", "Paper Cartographer"], "title": "Contour", "plays": 7},
            {"artists": ["Nebula Drift", "Glass Meridian"], "title": "Two Suns", "plays": 42},
        ])
        self.assertEqual([(self.ids["Two Suns"], 42), (self.ids["Contour"], 7)], got)

    def test_the_lead_artist_alone_still_finds_the_track(self):
        got = history_tracks.match_plays(self.conn, [{"artists": ["Paper Cartographer"], "title": "contour", "plays": 3}])
        self.assertEqual([(self.ids["Contour"], 3)], got)

    def test_an_ampersand_in_one_artists_name_is_matched_whole(self):
        got = history_tracks.match_plays(self.conn, [{"artists": ["Cinder & Ash"], "title": "Kindling", "plays": 2}])
        self.assertEqual([(self.ids["Kindling"], 2)], got)

    def test_one_track_twice_keeps_the_larger_count_not_the_sum(self):
        got = history_tracks.match_plays(self.conn, [
            {"artists": ["Aphelion"], "title": "Apoapsis", "plays": 5},
            {"artists": ["aphelion"], "title": "APOAPSIS", "plays": 9},
        ])
        self.assertEqual([(self.ids["Apoapsis"], 9)], got)

    def test_the_same_title_by_an_unrelated_artist_is_not_a_match(self):
        got = history_tracks.match_plays(self.conn, [{"artists": ["Lowland Radio"], "title": "Kindling", "plays": 6}])
        self.assertEqual([], got)

    def test_an_annotated_title_reaches_the_track_through_the_last_tier(self):
        got = history_tracks.match_plays(self.conn, [{"artists": ["Aphelion"], "title": "Apoapsis (Live)", "plays": 4}])
        self.assertEqual([(self.ids["Apoapsis"], 4)], got)

    def test_a_blank_artist_never_matches_on_the_title_alone(self):
        got = history_tracks.match_plays(self.conn, [
            {"artists": [" "], "title": "Apoapsis", "plays": 5},
            {"artists": ["", "  "], "title": "Contour", "plays": 3},
        ])
        self.assertEqual([], got)

    def test_what_is_not_in_the_library_is_left_out(self):
        got = history_tracks.match_plays(self.conn, [
            {"artists": ["Lowland Radio"], "title": "Static Bloom", "plays": 50},
            {"artists": [], "title": "No Credit", "plays": 4},
            {"artists": ["Aphelion"], "title": "", "plays": 4},
        ])
        self.assertEqual([], got)


if __name__ == "__main__":
    unittest.main()
