#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Koito in the feeds Maloja already feeds: the album chart over a period,
suggestions (most played and recently played), Most played, and the
per-source states the Suggestions tab and the App API report. The answers
are shaped as a local Koito v0.3.2 gave them, with made-up listens.

Mocks the guarded session's get, no network.

    python3 -m unittest test_koito_feeds -v      # from app/
"""

import os
import tempfile
import time
import unittest
import unittest.mock as mock
from datetime import datetime, timezone
from pathlib import Path

import requests

_TMP = tempfile.mkdtemp(prefix="trobar-test-koito-feeds-")
os.environ["DATA_DIR"] = _TMP

import db  # noqa: E402
db.DATA_DIR = Path(_TMP)

import app_api  # noqa: E402
import credential_store  # noqa: E402
import history_cache  # noqa: E402
import koito  # noqa: E402
import suggestions  # noqa: E402
import sync_state  # noqa: E402
import url_guard  # noqa: E402
import web_common  # noqa: E402

BASE = "http://koito.example.invalid:4110"


def _artists(names):
    return [{"id": i, "name": n} for i, n in enumerate(names)]


def album(album_id, title, names, count):
    return {"item": {"id": album_id, "title": title, "artists": _artists(names), "is_various_artists": False,
                     "listen_count": count, "musicbrainz_id": None, "image": None}, "rank": album_id}


def track(track_id, title, names, count, album_id):
    return {"item": {"id": track_id, "title": title, "artists": _artists(names), "listen_count": count,
                     "album_id": album_id, "musicbrainz_id": None}, "rank": track_id}


def listen(when, track_id, title, names):
    return {"time": when, "track": {"id": track_id, "title": title, "artists": _artists(names), "image": None}}


def page(items, more=False):
    return {"items": items, "total_record_count": len(items), "items_per_page": koito.PAGE_SIZE,
            "has_next_page": more, "current_page": 1}


# GET /apis/web/v1/top/albums: credits come split, as Koito gives them.
ALBUMS = page([
    album(1, "Lanternes", ["Alice Ray"], 12),
    album(2, "Two Fires", ["Cinder", "Ash"], 9),
    album(3, "Night Roads", ["Bob Lune"], 4),
    album(4, "Elsewhere", ["Nobody Here"], 2),
])
# GET /apis/web/v1/listens: newest first, a listen names only its track.
LISTENS = page([
    listen("2026-12-06T03:47:16Z", 2, "Paper Boats", ["Alice Ray"]),
    listen("2026-12-06T02:47:16Z", 5, "Smoke", ["Cinder", "Ash"]),
    listen("2026-12-06T01:47:16Z", 9, "Away", ["Nobody Here"]),
    listen("2026-12-06T00:47:16Z", 3, "Ember", ["Cinder", "Ash"]),
    listen("2026-12-05T23:47:16Z", 7, "Loose", ["Bob Lune"]),
])
# The same window's tracks: track 7 has no album Koito knows.
TRACKS = page([track(2, "Paper Boats", ["Alice Ray"], 1, 1), track(3, "Ember", ["Cinder", "Ash"], 1, 2),
               track(5, "Smoke", ["Cinder", "Ash"], 1, 2), track(9, "Away", ["Nobody Here"], 1, 4),
               track(7, "Loose", ["Bob Lune"], 1, None)])


def _resp(body=None, status=200):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = body
    r.raise_for_status.side_effect = requests.HTTPError(str(status)) if status >= 400 else None
    return r


def _koito(failing: str = ""):
    """A fake Koito by endpoint; `failing` names one that answers 500."""
    answers = {"top/albums": ALBUMS, "listens": LISTENS, "top/tracks": TRACKS}

    def get(url, **_kw):
        endpoint = url.split("/apis/web/v1/", 1)[1]
        return _resp(status=500) if endpoint == failing else _resp(answers[endpoint])
    return mock.patch.object(url_guard.GuardedSession, "get", side_effect=get)


def _answered(result):
    assert result is not None, "Koito was expected to answer"
    return result


class _Library(unittest.TestCase):
    """The library holds three of the four charted albums, under its own
    tags: "Cinder & Ash" as one artist string."""

    def setUp(self):
        history_cache.clear()
        self.addCleanup(history_cache.clear)
        fd, path = tempfile.mkstemp(suffix=".db", dir=_TMP)
        os.close(fd)
        self._db_path = Path(path)
        db.DB_PATH = self._db_path
        db.init_db()
        self.conn = db.get_conn()
        for i, (artist, name) in enumerate([("Alice Ray", "Lanternes"), ("Cinder & Ash", "Two Fires"),
                                            ("Bob Lune", "Night Roads")]):
            self.conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                              "VALUES (?, ?, ?, 'T', 1, 0)", (f"{i}.flac", artist, name))
        self.user = sync_state._new_id(self.conn.execute("INSERT INTO users (username) VALUES ('alice')"))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self._db_path.unlink(missing_ok=True)


class AlbumChartTests(_Library):
    def test_a_period_is_a_from_in_unix_seconds_and_overall_is_all_time(self):
        with _koito() as get:
            koito.album_charts(BASE, "7day")
            koito.album_charts(BASE, "overall")
        week, overall = (c.kwargs["params"] for c in get.call_args_list)
        self.assertAlmostEqual(week["from"], int(time.time()) - 7 * 86400, delta=5)
        self.assertNotIn("period", week)
        self.assertEqual(overall["period"], "all_time")
        self.assertNotIn("from", overall)

    def test_the_key_goes_with_every_read(self):
        with _koito() as get:
            koito.album_charts(BASE, "overall", api_key="made-up-key")
            koito.recent_albums(BASE, 50, api_key="made-up-key")
        self.assertEqual(len(get.call_args_list), 4)
        for call in get.call_args_list:
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Token made-up-key")


class SuggestionTests(_Library):
    def test_charted_albums_in_the_library_are_suggested_under_the_librarys_names(self):
        with _koito():
            out = _answered(koito.suggestions(self.conn, BASE, "overall"))
        self.assertEqual(sorted((o["artist"], o["album"], o["playcount"], o["source"]) for o in out), [
            ("Alice Ray", "Lanternes", 12, "koito"), ("Bob Lune", "Night Roads", 4, "koito"),
            ("Cinder & Ash", "Two Fires", 9, "koito")])

    def test_an_album_every_device_has_is_not_suggested(self):
        dev, _ = sync_state.create_device(self.conn, self.user, "Phone")
        sync_state.create_selection(self.conn, "album", "Cinder & Ash||Two Fires", self.user, [dev])
        with _koito():
            out = _answered(koito.suggestions(self.conn, BASE, "overall", user_device_ids={dev}))
        self.assertNotIn("Two Fires", {o["album"] for o in out})
        self.assertEqual(len(out), 2)

    def test_recently_played_reads_three_times_over_the_window_of_the_listens(self):
        with _koito() as get:
            out = _answered(koito.recently_played_suggestions(self.conn, BASE, limit=5))
        # Newest first, one per album: Two Fires once, and neither the
        # album outside the library nor the listen without an album.
        self.assertEqual([(o["artist"], o["album"], o["source"]) for o in out], [
            ("Alice Ray", "Lanternes", "koito-recent"), ("Cinder & Ash", "Two Fires", "koito-recent")])
        calls = [(c.args[0].rsplit("/v1/", 1)[1], c.kwargs["params"]) for c in get.call_args_list]
        self.assertEqual([e for e, _ in calls], ["listens", "top/tracks", "top/albums"])
        self.assertEqual(calls[0][1], {"period": "all_time", "limit": 5, "page": 1})
        oldest = int(datetime(2026, 12, 5, 23, 47, 16, tzinfo=timezone.utc).timestamp())
        self.assertEqual(calls[1][1]["from"], oldest)
        self.assertEqual(calls[2][1]["from"], oldest)

    def test_recently_played_leaves_out_an_album_every_device_has(self):
        dev, _ = sync_state.create_device(self.conn, self.user, "Phone")
        sync_state.create_selection(self.conn, "album", "Alice Ray||Lanternes", self.user, [dev])
        with _koito():
            out = _answered(koito.recently_played_suggestions(self.conn, BASE, limit=5, user_device_ids={dev}))
        self.assertEqual([(o["artist"], o["album"]) for o in out], [("Cinder & Ash", "Two Fires")])

    def test_no_listens_asks_nothing_more(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp(page([]))) as get:
            self.assertEqual(koito.recently_played_suggestions(self.conn, BASE), [])
        self.assertEqual(get.call_count, 1)


class MostPlayedTests(_Library):
    def test_ranked_with_library_names_and_koito_credits_for_the_rest(self):
        with _koito():
            out = _answered(koito.most_played(self.conn, BASE, "overall", limit=10))
        self.assertEqual([(o["artist"], o["album"], o["playcount"]) for o in out], [
            ("Alice Ray", "Lanternes", 12), ("Cinder & Ash", "Two Fires", 9), ("Bob Lune", "Night Roads", 4),
            ("Nobody Here", "Elsewhere", 2)])

    def test_limit_cuts_the_chart(self):
        with _koito():
            self.assertEqual(len(_answered(koito.most_played(self.conn, BASE, "overall", limit=2))), 2)

    def test_an_album_credited_differently_in_koito_keeps_the_librarys_spelling(self):
        # Koito's credit in another case and order than the library's "Cinder
        # & Ash", and the title in lower case: still the library's album, so
        # it is named as the library names it and merges with the other
        # sources' copy.
        chart = page([album(2, "two fires", ["ash", "Cinder"], 9)])
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp(chart)):
            out = _answered(koito.most_played(self.conn, BASE, "overall"))
        self.assertEqual([(o["artist"], o["album"], o["playcount"]) for o in out], [("Cinder & Ash", "Two Fires", 9)])


class FailureTests(_Library):
    def test_any_read_failing_is_none_not_a_partial_answer(self):
        for failing in ("top/albums", "listens", "top/tracks"):
            with self.subTest(failing):
                history_cache.clear()
                with _koito(failing):
                    if failing == "top/albums":
                        self.assertIsNone(koito.suggestions(self.conn, BASE))
                        self.assertIsNone(koito.most_played(self.conn, BASE))
                    self.assertIsNone(koito.recently_played_suggestions(self.conn, BASE))

    def test_no_url_asks_nothing(self):
        with _koito() as get:
            self.assertEqual(koito.suggestions(self.conn, "", "overall"), [])
            self.assertEqual(koito.most_played(self.conn, "", "overall"), [])
            self.assertEqual(koito.recently_played_suggestions(self.conn, ""), [])
        get.assert_not_called()


class FeedTests(_Library):
    """The feeds read Koito with the person's own decrypted key, and report
    it as a source of its own."""

    def setUp(self):
        super().setUp()
        self.conn.execute("UPDATE users SET koito_url = ?, koito_api_key_enc = ? WHERE id = ?",
                          (BASE, credential_store.encrypt("made-up-key", self.user, "koito_api_key"), self.user))
        self.conn.commit()

    def test_suggestions_come_from_koito_alone_with_its_state(self):
        with _koito() as get, mock.patch.object(suggestions, "recently_added", return_value=[]):
            rows, sources = web_common._suggestions_for(self.conn, self.user, "overall")
        self.assertEqual(sources["koito"], "ok")
        # The chart names all three library albums; the recent listens name
        # two of them again, and the merge keeps one copy of each.
        self.assertEqual(sorted((r["album"], r["source"]) for r in rows),
                         [("Lanternes", "koito"), ("Night Roads", "koito"), ("Two Fires", "koito")])
        self.assertEqual(sorted({c.args[0].rsplit("/v1/", 1)[1] for c in get.call_args_list}),
                         ["listens", "top/albums", "top/tracks"])
        self.assertTrue(all(c.kwargs["headers"]["Authorization"] == "Token made-up-key"
                            for c in get.call_args_list))

    def test_recent_listens_are_suggested_when_the_chart_has_none_of_them(self):
        empty_chart = page([])

        def get(url, **_kw):
            endpoint = url.split("/apis/web/v1/", 1)[1]
            if endpoint == "top/albums" and "period" in _kw["params"]:
                return _resp(empty_chart)
            return _resp({"top/albums": ALBUMS, "listens": LISTENS, "top/tracks": TRACKS}[endpoint])

        with mock.patch.object(url_guard.GuardedSession, "get", side_effect=get), \
                mock.patch.object(suggestions, "recently_added", return_value=[]):
            rows, sources = web_common._suggestions_for(self.conn, self.user, "overall")
        self.assertEqual(sources["koito"], "ok")
        self.assertEqual([(r["album"], r["source"]) for r in rows],
                         [("Lanternes", "koito-recent"), ("Two Fires", "koito-recent")])

    def test_a_koito_that_does_not_answer_is_an_error_not_nothing_played(self):
        with _koito("top/albums"):
            rows, sources = web_common._most_played_for(self.conn, self.user, "overall", 8)
        self.assertEqual((rows, sources["koito"]), ([], "error"))

    def test_most_played_names_library_albums_as_the_library_does(self):
        with _koito():
            rows, sources = web_common._most_played_for(self.conn, self.user, "overall", 3)
        self.assertEqual(sources["koito"], "ok")
        self.assertEqual([(r["artist"], r["album"]) for r in rows],
                         [("Alice Ray", "Lanternes"), ("Cinder & Ash", "Two Fires"), ("Bob Lune", "Night Roads")])

    def test_koito_alone_counts_as_configured_for_the_app(self):
        self.assertTrue(app_api._scrobble_configured(self.conn, self.user))
        self.conn.execute("UPDATE users SET koito_url = NULL WHERE id = ?", (self.user,))
        self.conn.commit()
        self.assertFalse(app_api._scrobble_configured(self.conn, self.user))


if __name__ == "__main__":
    unittest.main()
