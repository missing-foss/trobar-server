#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""koito: the track chart over a window (Unix seconds, both days whole), its
pages, a gated instance, and the url_guard checks, which hold through koito.py
as through maloja.py. The answers are shaped as a local Koito gave them.

Mocks the guarded session's get, no network, except RequestGuardTests: those
run the real client against HTTP servers on 127.0.0.1.

    python3 -m unittest test_koito -v      # from app/
"""
import json
import unittest
import unittest.mock as mock
from datetime import date, datetime, timezone

import requests

import history_cache
import koito
import url_guard
from test_url_guard import _Server, relaxed, resolving

BASE = "http://koito.example.invalid:4110"


def item(title, artists, count, rank=1):
    return {"item": {"id": rank, "title": title, "artists": [{"id": i, "name": a} for i, a in enumerate(artists)],
                     "musicbrainz_id": None, "listen_count": count, "duration": 0}, "rank": rank}


def page(items, more=False, number=1):
    return {"items": items, "total_record_count": len(items), "items_per_page": koito.PAGE_SIZE,
            "has_next_page": more, "current_page": number}


def _resp(body=None, status=200):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = body
    r.raise_for_status.side_effect = requests.HTTPError(str(status)) if status >= 400 else None
    return r


class _Cached(unittest.TestCase):
    def setUp(self):
        history_cache.clear()
        self.addCleanup(history_cache.clear)


class TrackChartTests(_Cached):
    def test_a_window_is_both_days_whole_in_unix_seconds(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp(page([]))) as get:
            self.assertEqual([], koito.track_charts(BASE, date(2026, 10, 1), date(2026, 10, 31)))
        url, params = get.call_args.args[0], get.call_args.kwargs["params"]
        self.assertEqual(f"{BASE}/apis/web/v1/top/tracks", url)
        first = int(datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp())
        last = int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()) - 1
        self.assertEqual({"from": first, "to": last, "limit": koito.PAGE_SIZE, "page": 1}, params)

    def test_from_alone_runs_to_now(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp(page([]))) as get:
            koito.track_charts(BASE, date(2026, 11, 1))
        self.assertNotIn("to", get.call_args.kwargs["params"])

    def test_the_first_day_of_1970_is_never_sent_as_zero(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp(page([]))) as get:
            koito.track_charts(BASE, date(1970, 1, 1), date(2026, 1, 1))
        self.assertEqual(1, get.call_args.kwargs["params"]["from"])

    def test_every_page_is_read_until_there_is_no_next(self):
        answers = [_resp(page([item("A", ["X"], 9)], more=True)),
                   _resp(page([item("B", ["Y"], 5, 2)], more=True, number=2)),
                   _resp(page([item("C", ["Z"], 1, 3)], number=3))]
        with mock.patch.object(url_guard.GuardedSession, "get", side_effect=answers) as get:
            chart = koito.track_charts(BASE, date(2026, 1, 1))
        self.assertEqual(["A", "B", "C"], [e["item"]["title"] for e in chart or []])
        self.assertEqual([1, 2, 3], [c.kwargs["params"]["page"] for c in get.call_args_list])

    def test_pages_stop_at_the_cap(self):
        with mock.patch.object(url_guard.GuardedSession, "get",
                               return_value=_resp(page([item("A", ["X"], 1)], more=True))) as get:
            chart = koito.track_charts(BASE, date(2026, 1, 1))
        self.assertEqual(koito.MAX_PAGES, get.call_count)
        self.assertEqual(koito.MAX_PAGES, len(chart or []))

    def test_no_url_asks_nothing(self):
        with mock.patch.object(url_guard.GuardedSession, "get") as get:
            self.assertEqual([], koito.track_charts("", date(2026, 1, 1)))
        get.assert_not_called()

    def test_a_failure_part_way_is_none_not_a_partial_chart(self):
        answers = [_resp(page([item("A", ["X"], 9)], more=True)), _resp(status=500)]
        with mock.patch.object(url_guard.GuardedSession, "get", side_effect=answers), \
                self.assertLogs("koito", level="WARNING"):
            self.assertIsNone(koito.track_charts(BASE, date(2026, 1, 1)))

    def test_a_gated_instance_is_none_and_says_why(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp({"error": "unauthorized"}, 401)), \
                self.assertLogs("koito", level="WARNING") as logs:
            self.assertIsNone(koito.track_charts(BASE, date(2026, 1, 1)))
        self.assertIn("asks for a sign-in", "\n".join(logs.output))


class ApiKeyTests(_Cached):
    """A Koito with its login gate on, read with the person's API key: sent as
    "Token <key>", as measured on v0.3.2 (Bearer answers 401)."""

    def test_the_key_goes_as_a_token_header(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp(page([item("A", ["X"], 3)]))) as get:
            self.assertEqual(1, len(koito.track_charts(BASE, date(2026, 1, 1), api_key="k-invented")))
        self.assertEqual("Token k-invented", get.call_args.kwargs["headers"]["Authorization"])

    def test_no_key_sends_no_authorization_at_all(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp(page([]))) as get:
            koito.track_charts(BASE, date(2026, 1, 1))
        self.assertNotIn("Authorization", get.call_args.kwargs["headers"])

    def test_a_refused_key_is_none_says_so_and_never_logs_the_key(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp({"error": "unauthorized"}, 401)), \
                self.assertLogs("koito", level="WARNING") as logs:
            self.assertIsNone(koito.track_charts(BASE, date(2026, 1, 1), api_key="k-invented"))
        text = "\n".join(logs.output)
        self.assertIn("refused the API key", text)
        self.assertNotIn("k-invented", text)

    def test_check_tells_a_refused_key_from_a_gate(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp({"error": "unauthorized"}, 401)):
            self.assertEqual("refused", koito.check(BASE, "k-invented"))
            self.assertEqual("gated", koito.check(BASE))
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp(page([]))):
            self.assertEqual("ok", koito.check(BASE, "k-invented"))


class CheckTests(_Cached):
    def test_an_answer_is_ok(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp(page([]))):
            self.assertEqual("ok", koito.check(BASE))

    def test_a_401_is_gated(self):
        with mock.patch.object(url_guard.GuardedSession, "get", return_value=_resp({"error": "unauthorized"}, 401)):
            self.assertEqual("gated", koito.check(BASE))

    def test_anything_else_is_unreachable(self):
        for answer in (_resp(status=500), OSError("down")):
            with self.subTest(answer=answer), mock.patch.object(
                    url_guard.GuardedSession, "get",
                    **({"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer})):
                self.assertEqual("unreachable", koito.check(BASE))
        self.assertEqual("unreachable", koito.check(""))


class TrackPlaysTests(unittest.TestCase):
    def test_split_artists_and_counts_most_played_first(self):
        got = koito.track_plays([item("Quiet Harbour", ["Alice Example", "Bob Example"], 2),
                                 item("Paper Lanterns", ["The Invented Band"], 4, 2)])
        self.assertEqual([{"artists": ["The Invented Band"], "title": "Paper Lanterns", "plays": 4},
                          {"artists": ["Alice Example", "Bob Example"], "title": "Quiet Harbour", "plays": 2}], got)

    def test_incomplete_entries_are_left_out(self):
        junk: list = [{"item": {"title": "", "artists": [{"name": "A"}], "listen_count": 1}},
                      {"item": {"title": "T", "artists": [], "listen_count": 1}},
                      {"item": {"title": "T", "artists": [{"name": ""}], "listen_count": 1}},
                      {"item": {"title": "T", "artists": [{"name": "A"}], "listen_count": "1"}},
                      {"item": "T"}, {}]
        self.assertEqual([], koito.track_plays(junk))


class RequestGuardTests(_Cached):
    """A Koito that answers, reached in a way the guard refuses."""

    def setUp(self):
        super().setUp()
        body = (200, {"Content-Type": "application/json"}, json.dumps(page([item("A", ["X"], 3)])).encode())
        self.koito = _Server({"/apis/web/v1/top/tracks": body})
        self.addCleanup(self.koito.close)

    def test_a_hostname_now_resolving_to_loopback_is_refused(self):
        base = f"http://koito.example.invalid:{self.koito.port}"
        with resolving("koito.example.invalid", "127.0.0.1"):
            with self.assertLogs("koito", level="WARNING") as logs:
                checked = koito.check(base)
                charted = koito.track_charts(base, date(2026, 1, 1))
            self.assertEqual(("unreachable", None, []), (checked, charted, self.koito.hits))
            log = "\n".join(logs.output)
            self.assertIn("loopback", log)
            self.assertNotIn("koito.example.invalid", log)
            history_cache.clear()
            with relaxed():  # control: the same calls reach it unguarded
                self.assertEqual("ok", koito.check(base))
                self.assertEqual(1, len(koito.track_charts(base, date(2026, 1, 1)) or []))


if __name__ == "__main__":
    unittest.main()
