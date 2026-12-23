# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Similar artists on an artist page: ListenBrainz by the artist's
MusicBrainz id (from tags, else from musicbrainz.org when the admin allows
it), Last.fm only as a fallback."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import artist_mbid_lookup
import db
import listenbrainz
import web_common

ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"
CAROL = "33333333-3333-4333-8333-333333333333"
GUEST = "44444444-4444-4444-8444-444444444444"


def _credit(name, mbid, join=""):
    return {"name": name, "joinphrase": join, "artist": {"id": mbid, "name": name}}


class _DbCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="trobar-test-similar-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self._orig = (db.DATA_DIR, db.DB_PATH)
        db.DATA_DIR = Path(self._tmp)
        db.DB_PATH = Path(self._tmp) / "music-sync.db"
        self.addCleanup(self._restore)
        db.init_db()
        self.conn = db.get_conn()
        self.addCleanup(self.conn.close)
        user = self.conn.execute("INSERT INTO users (username) VALUES ('alice')").lastrowid
        assert user is not None
        self.user: int = user
        self.conn.commit()
        self._n = 0
        # No test may reach the network.
        for target in ("album_lookup.requests.get", "listenbrainz.requests.get", "lastfm.requests.get"):
            patcher = mock.patch(target, side_effect=AssertionError(f"network: {target}"))
            patcher.start()
            self.addCleanup(patcher.stop)

    def _restore(self):
        db.DATA_DIR, db.DB_PATH = self._orig

    def _track(self, artist, title="Song", artist_mbid=None, album_artist=None, album_artist_mbid=None):
        self._n += 1
        self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime, artist_mbid,"
            " album_artist, album_artist_mbid) VALUES (?, ?, 'Album', ?, 1, 0, ?, ?, ?)",
            (f"t{self._n}.flac", artist, title, artist_mbid, album_artist, album_artist_mbid))
        self.conn.commit()

    def _allow(self, on=True):
        db.set_config(self.conn, artist_mbid_lookup.SETTING, "1" if on else "0")
        self.conn.commit()


class CreditedMbidTests(unittest.TestCase):
    def test_a_single_credit_by_its_name(self):
        rec = {"artist-credit": [_credit("Alice Band", ALICE)]}
        self.assertEqual(artist_mbid_lookup.credited_mbid(rec, "alice  band"), ALICE)

    def test_the_lead_of_a_featuring_credit_never_gets_the_guests_id(self):
        rec = {"artist-credit": [_credit("Alice Band", ALICE, " feat. "), _credit("Guest", GUEST)]}
        self.assertEqual(artist_mbid_lookup.credited_mbid(rec, "Alice Band"), ALICE)
        self.assertEqual(artist_mbid_lookup.credited_mbid(rec, "Guest"), GUEST)

    def test_a_library_name_that_is_the_whole_credit_is_the_first_artist(self):
        rec = {"artist-credit": [_credit("Alice Band", ALICE, " & "), _credit("Guest", GUEST)]}
        self.assertEqual(artist_mbid_lookup.credited_mbid(rec, "Alice Band & Guest"), ALICE)

    def test_a_credit_with_another_name_is_not_this_artist(self):
        rec = {"artist-credit": [_credit("Somebody Else", BOB)]}
        self.assertIsNone(artist_mbid_lookup.credited_mbid(rec, "Alice Band"))


class ArtistMbidTests(_DbCase):
    def test_a_tagged_id_wins_without_asking_anyone(self):
        self._allow()
        self._track("Alice Band", artist_mbid=ALICE)
        with mock.patch.object(artist_mbid_lookup, "ask_musicbrainz") as ask:
            self.assertEqual(artist_mbid_lookup.artist_mbid(self.conn, "alice band"), (ALICE, ""))
        ask.assert_not_called()

    def test_the_album_artists_tagged_id_counts_too(self):
        self._track("Alice Band feat. Guest", album_artist="Alice Band", album_artist_mbid=ALICE)
        self.assertEqual(artist_mbid_lookup.artist_mbid(self.conn, "Alice Band"), (ALICE, ""))

    def test_off_by_default_nothing_is_sent(self):
        self._track("Alice Band")
        self.assertFalse(artist_mbid_lookup.enabled(self.conn))
        with mock.patch.object(artist_mbid_lookup, "ask_musicbrainz") as ask:
            self.assertEqual(artist_mbid_lookup.artist_mbid(self.conn, "Alice Band"),
                             (None, artist_mbid_lookup.NO_MBID))
        ask.assert_not_called()

    def test_allowed_it_asks_once_with_the_name_and_a_title_and_remembers(self):
        self._allow()
        self._track("Alice Band", title="First Song")
        with mock.patch.object(artist_mbid_lookup, "ask_musicbrainz", return_value=(True, ALICE)) as ask:
            self.assertEqual(artist_mbid_lookup.artist_mbid(self.conn, "Alice Band"), (ALICE, ""))
            self.assertEqual(artist_mbid_lookup.artist_mbid(self.conn, "ALICE BAND"), (ALICE, ""))
        ask.assert_called_once_with("Alice Band", "First Song")

    def test_an_artist_musicbrainz_does_not_know_is_remembered_as_unknown(self):
        self._allow()
        self._track("Alice Band")
        with mock.patch.object(artist_mbid_lookup, "ask_musicbrainz", return_value=(True, None)) as ask:
            for _ in range(2):
                self.assertEqual(artist_mbid_lookup.artist_mbid(self.conn, "Alice Band"),
                                 (None, artist_mbid_lookup.MB_UNKNOWN))
        ask.assert_called_once()

    def test_a_failed_request_is_not_remembered(self):
        self._allow()
        self._track("Alice Band")
        with mock.patch.object(artist_mbid_lookup, "ask_musicbrainz", return_value=(False, None)) as ask:
            for _ in range(2):
                self.assertEqual(artist_mbid_lookup.artist_mbid(self.conn, "Alice Band"),
                                 (None, artist_mbid_lookup.NO_MBID))
        self.assertEqual(ask.call_count, 2)

    def test_ask_musicbrainz_searches_name_and_title_and_takes_the_most_credited_id(self):
        # The namesake comes first, so only the count can pick Alice Band's id.
        recordings = [
            {"artist-credit": [_credit("Alice Band", BOB)]},  # a namesake, once
            {"artist-credit": [_credit("Alice Band", ALICE, " feat. "), _credit("Guest", GUEST)]},
            {"artist-credit": [_credit("Alice Band", ALICE)]},
        ]
        with mock.patch.object(artist_mbid_lookup.album_lookup, "_search", return_value=recordings) as search:
            self.assertEqual(artist_mbid_lookup.ask_musicbrainz("Alice Band", "First Song"), (True, ALICE))
        self.assertEqual(search.call_args.args[0], 'artist:"Alice Band" AND recording:"First Song"')

    def test_ask_musicbrainz_reports_a_failed_search(self):
        with mock.patch.object(artist_mbid_lookup.album_lookup, "_search", return_value=None):
            self.assertEqual(artist_mbid_lookup.ask_musicbrainz("Alice Band", "First Song"), (False, None))


class SimilarArtistsTests(_DbCase):
    def setUp(self):
        super().setUp()
        self._track("Alice Band", artist_mbid=ALICE)
        self._track("Bob Trio", artist_mbid=BOB)
        self._track("Carol")
        db.set_config(self.conn, listenbrainz.SIMILAR_SETTING, "1")
        self.conn.commit()

    def _lastfm(self, names):
        return mock.patch.object(web_common.lastfm, "similar_artists", return_value=names)

    def test_listenbrainz_first_by_id_then_by_name_in_its_order(self):
        lb = [{"mbid": "", "name": "carol"}, {"mbid": BOB, "name": "Bob (renamed)"},
              {"mbid": "", "name": "Nobody Here"}]
        with mock.patch.object(web_common.listenbrainz, "similar_artists", return_value=lb) as similar, \
             self._lastfm(["Bob Trio"]) as lastfm:
            got = web_common._similar_artists(self.conn, self.user, "Alice Band")
        self.assertEqual(got, {"artists": ["Carol", "Bob Trio"], "source": "listenbrainz", "reason": ""})
        similar.assert_called_once_with(ALICE)
        lastfm.assert_not_called()

    def test_an_artist_named_twice_is_listed_once(self):
        # Once by id and once by name: both land on the same library artist.
        lb = [{"mbid": BOB, "name": "Bob (renamed)"}, {"mbid": "", "name": "bob trio"}, {"mbid": "", "name": "Carol"}]
        with mock.patch.object(web_common.listenbrainz, "similar_artists", return_value=lb), self._lastfm([]):
            got = web_common._similar_artists(self.conn, self.user, "Alice Band")
        self.assertEqual(got["artists"], ["Bob Trio", "Carol"])

    def test_never_the_artist_itself_and_at_most_eight(self):
        for i in range(10):
            self._track(f"Other {i}")
        lb = [{"mbid": ALICE, "name": "Alice Band"}] + [{"mbid": "", "name": f"Other {i}"} for i in range(10)]
        with mock.patch.object(web_common.listenbrainz, "similar_artists", return_value=lb):
            got = web_common._similar_artists(self.conn, self.user, "Alice Band")["artists"]
        self.assertEqual(got, [f"Other {i}" for i in range(8)])

    def test_lastfm_when_listenbrainz_has_nothing_in_the_library(self):
        answer: list | None
        for answer in ([], None):
            with self.subTest(listenbrainz=answer), \
                 mock.patch.object(web_common.listenbrainz, "similar_artists", return_value=answer), \
                 self._lastfm(["Bob Trio"]):
                self.assertEqual(web_common._similar_artists(self.conn, self.user, "Alice Band"),
                                 {"artists": ["Bob Trio"], "source": "lastfm", "reason": ""})

    def test_no_id_and_nothing_from_lastfm_says_why(self):
        with mock.patch.object(web_common.listenbrainz, "similar_artists") as similar, self._lastfm([]):
            self.assertEqual(web_common._similar_artists(self.conn, self.user, "Carol"),
                             {"artists": [], "source": "", "reason": "no_mbid"})
        similar.assert_not_called()

    def test_no_id_but_lastfm_answers(self):
        with self._lastfm(["Alice Band"]):
            self.assertEqual(web_common._similar_artists(self.conn, self.user, "Carol"),
                             {"artists": ["Alice Band"], "source": "lastfm", "reason": ""})

    def test_listenbrainz_off_by_default_asks_neither_it_nor_musicbrainz(self):
        db.set_config(self.conn, listenbrainz.SIMILAR_SETTING, None)
        self._allow()
        self.conn.commit()
        self.assertFalse(listenbrainz.similar_enabled(self.conn))
        with mock.patch.object(web_common.listenbrainz, "similar_artists") as similar, \
             mock.patch.object(artist_mbid_lookup, "ask_musicbrainz") as ask, \
             self._lastfm(["Bob Trio"]):
            self.assertEqual(web_common._similar_artists(self.conn, self.user, "Carol"),
                             {"artists": ["Bob Trio"], "source": "lastfm", "reason": ""})
            self.assertEqual(web_common._similar_artists(self.conn, self.user, "Alice Band"),
                             {"artists": ["Bob Trio"], "source": "lastfm", "reason": ""})
        similar.assert_not_called()
        ask.assert_not_called()

    def test_listenbrainz_off_and_nothing_from_lastfm_says_so(self):
        db.set_config(self.conn, listenbrainz.SIMILAR_SETTING, "0")
        self.conn.commit()
        with mock.patch.object(web_common.listenbrainz, "similar_artists") as similar, self._lastfm([]):
            self.assertEqual(web_common._similar_artists(self.conn, self.user, "Alice Band"),
                             {"artists": [], "source": "", "reason": "lb_off"})
        similar.assert_not_called()

    def test_the_app_api_keeps_a_plain_list(self):
        with mock.patch.object(web_common.listenbrainz, "similar_artists",
                               return_value=[{"mbid": BOB, "name": "Bob Trio"}]):
            self.assertEqual(web_common._library_similar_artists(self.conn, self.user, "Alice Band"), ["Bob Trio"])


class ListenBrainzClientTests(unittest.TestCase):
    def setUp(self):
        listenbrainz.history_cache.clear()
        self.addCleanup(listenbrainz.history_cache.clear)

    def test_asks_the_labs_api_with_the_published_algorithm(self):
        resp = mock.Mock()
        resp.json.return_value = [{"artist_mbid": BOB, "name": "Bob Trio", "score": 9},
                                  {"artist_mbid": CAROL, "name": ""}]
        with mock.patch.object(listenbrainz.requests, "get", return_value=resp) as get:
            self.assertEqual(listenbrainz.similar_artists(ALICE), [{"mbid": BOB, "name": "Bob Trio"}])
        self.assertTrue(get.call_args.args[0].endswith("/similar-artists/json"))
        self.assertEqual(get.call_args.kwargs["params"],
                         {"artist_mbids": ALICE, "algorithm": listenbrainz.SIMILAR_ARTISTS_ALGORITHM})

    def test_a_failure_is_none(self):
        with mock.patch.object(listenbrainz.requests, "get", side_effect=OSError("down")):
            self.assertIsNone(listenbrainz.similar_artists(ALICE))


if __name__ == "__main__":
    unittest.main()
