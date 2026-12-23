#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""#218: history rules, a rule playlist filled from its owner's listening
history (history_rules, through rule_playlists).

    python3 -m unittest test_history_rules -v
"""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import db
import history_rules
import koito
import lastfm
import listenbrainz
import maloja
import rule_playlists as rp
import selection_store
import sync_state

TODAY = date(2026, 11, 16)


def chart(*entries):
    """A Maloja track chart: (artists, title, scrobbles) each."""
    return [{"scrobbles": n, "track": {"artists": list(a), "title": t}} for a, t, n in entries]


def recordings(*entries):
    """ListenBrainz top recordings: (artist, title, listen_count) each."""
    return [{"artist_name": a, "track_name": t, "listen_count": n} for a, t, n in entries]


class HistoryRuleTests(unittest.TestCase):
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
        self.alice = sync_state._new_id(self.conn.execute(
            "INSERT INTO users (username, maloja_url, listenbrainz_username) "
            "VALUES ('alice', 'http://maloja.invalid', 'alice')"))
        self.bob = sync_state._new_id(self.conn.execute("INSERT INTO users (username) VALUES ('bob')"))
        self.ids = {}
        for i, (artist, title) in enumerate([
                ("Aphelion", "Apoapsis"), ("Glass Meridian", "Two Suns"),
                ("Nebula Drift", "Low Orbit"), ("Cinder & Ash", "Kindling")]):
            self.ids[title] = self.conn.execute(
                "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) VALUES (?, ?, 'A', ?, 1, 0)",
                (f"{i}.flac", artist, title)).lastrowid
        self.conn.commit()
        self.maloja = mock.patch.object(maloja, "track_charts", return_value=[]).start()
        self.lb = mock.patch.object(listenbrainz, "top_recordings", return_value=[]).start()
        self.lb_window = mock.patch.object(listenbrainz, "window_plays", return_value=[]).start()
        self.lfm = mock.patch.object(lastfm, "top_tracks", return_value=[]).start()
        self.lfm_chart = mock.patch.object(lastfm, "weekly_track_chart", return_value=[]).start()
        self.lfm_recent = mock.patch.object(lastfm, "recent_plays", return_value=[]).start()
        self.koito = mock.patch.object(koito, "track_charts", return_value=[]).start()
        today = mock.patch.object(history_rules, "date", wraps=date)
        today.start().today.return_value = TODAY
        self.addCleanup(mock.patch.stopall)

    def rule(self, family="most_played", days=90, **extra):
        return rp.validate({"history": {"family": family, "days": days}, **extra})

    def titles(self, ids):
        by_id = {v: k for k, v in self.ids.items()}
        return [by_id[i] for i in ids]

    def tracks_of(self, pid):
        return self.titles(r[0] for r in self.conn.execute(
            "SELECT matched_track_id FROM playlist_tracks WHERE playlist_id = ? ORDER BY position", (pid,)))

    # -- validation

    def test_validate_keeps_only_the_history_and_the_limit(self):
        got = rp.validate({"history": {"family": "forgotten", "days": 365, "junk": 1},
                           "match": "all", "conditions": [], "sort": "random", "limit": 20})
        self.assertEqual({"history": {"family": "forgotten", "days": 365}, "limit": 20}, got)

    def test_validate_refuses_an_unknown_family_or_window(self):
        for spec in ({"family": "loved", "days": 90}, {"family": "not_on_device", "days": 30}, {"family": "most_played", "days": 7},
                     {"family": "most_played", "days": "90"}, {"family": "most_played", "days": True},
                     {"family": "most_played"}, "most_played", None):
            with self.subTest(spec=spec), self.assertRaises(rp.RuleError):
                rp.validate({"history": spec})

    # -- most played

    def test_most_played_merges_the_sources_with_the_larger_count(self):
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 5), (["Glass Meridian"], "Two Suns", 9))
        self.lb.return_value = recordings(("Aphelion", "Apoapsis", 12), ("Nebula Drift", "Low Orbit", 7),
                                          ("Somebody Else", "Not Here", 99))
        ids = rp.track_ids(self.conn, self.rule(days=90), self.alice)
        self.assertEqual(["Apoapsis", "Two Suns", "Low Orbit"], self.titles(ids))
        # 90 days, today included; ListenBrainz's own 90-day range.
        self.maloja.assert_called_once_with("http://maloja.invalid", date(2026, 8, 19))
        self.assertEqual("quarter", self.lb.call_args.args[1])

    def test_each_window_asks_listenbrainz_for_its_own_range(self):
        for days, range_ in ((30, "month"), (90, "quarter"), (180, "half_yearly"), (365, "year")):
            with self.subTest(days=days):
                rp.track_ids(self.conn, self.rule(days=days), self.alice)
                self.assertEqual(range_, self.lb.call_args.args[1])

    def test_the_limit_cuts_the_most_played_first(self):
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 1), (["Glass Meridian"], "Two Suns", 9),
                                         (["Nebula Drift"], "Low Orbit", 4))
        ids = rp.track_ids(self.conn, self.rule(limit=2), self.alice)
        self.assertEqual(["Two Suns", "Low Orbit"], self.titles(ids))

    # -- Last.fm

    def _with_lastfm(self, key=None):
        self.conn.execute("UPDATE users SET lastfm_username = 'alice-fm', lastfm_api_key = ? WHERE id = ?",
                          (key, self.alice))
        self.conn.commit()

    def test_lastfm_joins_the_merge_with_the_larger_count(self):
        self._with_lastfm(key="own-key")
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 5))
        self.lfm.return_value = [{"name": "Apoapsis", "playcount": "20", "artist": {"name": "Aphelion"}},
                                 {"name": "Kindling", "playcount": "9", "artist": {"name": "Cinder & Ash"}}]
        ids = rp.track_ids(self.conn, self.rule(days=90), self.alice)
        self.assertEqual(["Apoapsis", "Kindling"], self.titles(ids))
        args = self.lfm.call_args
        self.assertEqual(("alice-fm", "own-key", "3month"), args.args[:3])

    def test_each_window_asks_lastfm_for_its_own_period(self):
        self._with_lastfm(key="own-key")
        for days, period in ((30, "1month"), (90, "3month"), (180, "6month"), (365, "12month")):
            with self.subTest(days=days):
                rp.track_ids(self.conn, self.rule(days=days), self.alice)
                self.assertEqual(period, self.lfm.call_args.args[2])

    def test_without_its_own_key_lastfm_uses_the_admins_default(self):
        self._with_lastfm(key=None)
        db.set_config(self.conn, "lastfm_api_key_default", "admin-key")
        self.conn.commit()
        rp.track_ids(self.conn, self.rule(), self.alice)
        self.assertEqual("admin-key", self.lfm.call_args.args[1])

    def test_lastfm_alone_is_enough_for_most_played(self):
        self.conn.execute("UPDATE users SET lastfm_username = 'bob-fm' WHERE id = ?", (self.bob,))
        self.lfm.return_value = [{"name": "Two Suns", "playcount": "4", "artist": {"name": "Glass Meridian"}}]
        self.assertEqual(["Two Suns"], self.titles(rp.track_ids(self.conn, self.rule(), self.bob)))

    def test_a_silent_lastfm_is_unavailable(self):
        self._with_lastfm()
        self.lfm.return_value = None
        with self.assertRaisesRegex(history_rules.HistoryUnavailable, "Last.fm did not answer"):
            rp.track_ids(self.conn, self.rule(), self.alice)

    def test_forgotten_with_lastfm_alone_reads_its_chart_before_and_every_play_since(self):
        self.conn.execute("UPDATE users SET lastfm_username = 'bob-fm', lastfm_api_key = 'k' WHERE id = ?",
                          (self.bob,))
        self.conn.commit()
        self.lfm_chart.return_value = [
            {"name": "Apoapsis", "playcount": "30", "artist": {"#text": "Aphelion"}},
            {"name": "Two Suns", "playcount": "20", "artist": {"#text": "Glass Meridian"}},
            {"name": "Low Orbit", "playcount": "10", "artist": {"#text": "Nebula Drift"}}]
        # Played once since: below any chart's top 1000, but still played.
        self.lfm_recent.return_value = [{"artists": ["Glass Meridian"], "title": "Two Suns", "plays": 1}]
        ids = rp.track_ids(self.conn, self.rule("forgotten", days=180), self.bob)
        self.assertEqual(["Apoapsis", "Low Orbit"], self.titles(ids))
        cutoff = date(2026, 5, 21)  # 180 days, today included
        self.lfm_chart.assert_called_once_with("bob-fm", "k", date(1970, 1, 1), date(2026, 5, 20), api_base="")
        self.lfm_recent.assert_called_once_with("bob-fm", "k", cutoff, api_base="")
        self.lfm.assert_not_called()  # never its fixed periods

    def test_forgotten_with_listenbrainz_alone_reads_its_listens_and_all_time_top(self):
        self.conn.execute("UPDATE users SET listenbrainz_username = 'bob' WHERE id = ?", (self.bob,))
        # Before: the all-time top recordings, the period's own listens included.
        self.lb.return_value = recordings(("Aphelion", "Apoapsis", 5), ("Glass Meridian", "Two Suns", 9))
        # During: every listen of the window. Two Suns was played in it.
        self.lb_window.return_value = [{"artists": ["Glass Meridian"], "title": "Two Suns", "plays": 1}]
        ids = rp.track_ids(self.conn, self.rule("forgotten", days=180), self.bob)
        self.assertEqual(["Apoapsis"], self.titles(ids))
        self.lb.assert_called_once_with("bob", "all_time", limit=1000, api_base="")
        self.lb_window.assert_called_once_with("bob", date(2026, 5, 21), api_base="")

    def test_a_silent_listenbrainz_on_either_side_is_unavailable(self):
        self.conn.execute("UPDATE users SET listenbrainz_username = 'bob' WHERE id = ?", (self.bob,))
        for top, window in ((None, []), ([], None)):
            self.lb.return_value, self.lb_window.return_value = top, window
            with self.subTest(top=top, window=window), \
                    self.assertRaisesRegex(history_rules.HistoryUnavailable, "ListenBrainz did not answer"):
                rp.track_ids(self.conn, self.rule("forgotten"), self.bob)

    def test_too_many_listenbrainz_listens_is_too_much(self):
        self.conn.execute("UPDATE users SET listenbrainz_username = 'bob' WHERE id = ?", (self.bob,))
        self.lb_window.side_effect = listenbrainz.TooManyListens("201 pages")
        with self.assertRaises(history_rules.HistoryTooMuch):
            rp.track_ids(self.conn, self.rule("forgotten"), self.bob)

    def test_a_silent_lastfm_on_either_side_is_unavailable(self):
        self._with_lastfm(key="k")
        for chart, recent in ((None, []), ([], None)):
            self.lfm_chart.return_value, self.lfm_recent.return_value = chart, recent
            with self.subTest(chart=chart, recent=recent), \
                    self.assertRaisesRegex(history_rules.HistoryUnavailable, "Last.fm did not answer"):
                rp.track_ids(self.conn, self.rule("forgotten"), self.alice)

    def test_too_many_lastfm_plays_is_its_own_unavailable_and_keeps_the_playlist(self):
        self._with_lastfm(key="k")
        # Played before the window, not in it.
        self.maloja.side_effect = lambda base, start, *end: chart((["Aphelion"], "Apoapsis", 3)) if end else []
        pid = rp.create(self.conn, self.alice, "Forgotten", self.rule("forgotten"))
        self.assertEqual(["Apoapsis"], self.tracks_of(pid))
        self.lfm_recent.side_effect = lastfm.TooManyScrobbles("201 pages")
        with self.assertRaises(history_rules.HistoryTooMuch):
            rp.track_ids(self.conn, self.rule("forgotten"), self.alice)
        self._age(pid, hours=25)
        with self.assertLogs("rule_playlists", level="WARNING"):
            self.assertEqual({"refreshed": 0, "failed": 1, "skipped": 0}, rp.refresh_all(self.conn))
        self.assertEqual(["Apoapsis"], self.tracks_of(pid))

    # -- Koito

    def _with_koito(self, user=None):
        self.conn.execute("UPDATE users SET koito_url = 'http://koito.invalid' WHERE id = ?", (user or self.alice,))
        self.conn.commit()

    @staticmethod
    def koito_chart(*entries):
        return [{"item": {"title": t, "artists": [{"name": a} for a in artists], "listen_count": n}}
                for artists, t, n in entries]

    def test_koito_joins_most_played_with_the_larger_count(self):
        self._with_koito()
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 5))
        self.koito.return_value = self.koito_chart((["Aphelion"], "Apoapsis", 11), (["Nebula Drift"], "Low Orbit", 2))
        ids = rp.track_ids(self.conn, self.rule(days=90), self.alice)
        self.assertEqual(["Apoapsis", "Low Orbit"], self.titles(ids))
        # No API key set: Koito is read anonymously, as before.
        self.koito.assert_called_once_with("http://koito.invalid", date(2026, 8, 19), api_key="")

    def test_forgotten_works_with_koito_alone(self):
        self._with_koito(self.bob)
        before = self.koito_chart((["Aphelion"], "Apoapsis", 30), (["Glass Meridian"], "Two Suns", 20))
        since = self.koito_chart((["Glass Meridian"], "Two Suns", 1))
        self.koito.side_effect = lambda base, start, end=None, api_key="": since if end is None else before
        ids = rp.track_ids(self.conn, self.rule("forgotten", days=30), self.bob)
        self.assertEqual(["Apoapsis"], self.titles(ids))
        self.assertEqual(
            [mock.call("http://koito.invalid", date(1970, 1, 1), date(2026, 10, 17), api_key=""),
             mock.call("http://koito.invalid", date(2026, 10, 18), api_key="")],
            self.koito.call_args_list)

    def test_forgotten_reads_maloja_and_koito_together(self):
        """Played since on either source means not forgotten."""
        self._with_koito()
        maloja_before = chart((["Aphelion"], "Apoapsis", 30), (["Cinder & Ash"], "Kindling", 10))
        koito_before = self.koito_chart((["Glass Meridian"], "Two Suns", 25))
        koito_since = self.koito_chart((["Aphelion"], "Apoapsis", 1))
        self.maloja.side_effect = lambda base, start, end=None: [] if end is None else maloja_before
        self.koito.side_effect = lambda base, start, end=None, api_key="": koito_since if end is None else koito_before
        ids = rp.track_ids(self.conn, self.rule("forgotten", days=30), self.alice)
        self.assertEqual(["Two Suns", "Kindling"], self.titles(ids))
        # ListenBrainz gives its all-time top for "before", never a fixed period.
        self.lb.assert_called_once_with("alice", "all_time", limit=1000, api_base="")

    def test_the_owners_koito_api_key_reads_every_window(self):
        """A Koito with its login gate on is read with the owner's API key."""
        self._with_koito(self.bob)
        self.conn.execute("UPDATE users SET koito_api_key_enc = 'v1:stored' WHERE id = ?", (self.bob,))
        self.conn.commit()
        self.koito.side_effect = lambda base, start, end=None, api_key="": []
        with mock.patch.object(history_rules.credential_store, "decrypt", return_value="k-invented") as dec:
            rp.track_ids(self.conn, self.rule("forgotten", days=30), self.bob)
        dec.assert_called_once_with("v1:stored", self.bob, "koito_api_key")
        self.assertEqual({"k-invented"}, {c.kwargs["api_key"] for c in self.koito.call_args_list})
        self.assertEqual(2, len(self.koito.call_args_list))

    def test_a_silent_koito_is_unavailable(self):
        self._with_koito()
        self.koito.return_value = None
        with self.assertRaisesRegex(history_rules.HistoryUnavailable, "Koito did not answer"):
            rp.track_ids(self.conn, self.rule(), self.alice)

    # -- forgotten favourites

    def test_forgotten_is_what_was_played_before_and_not_since(self):
        before = chart((["Aphelion"], "Apoapsis", 30), (["Glass Meridian"], "Two Suns", 20),
                       (["Cinder & Ash"], "Kindling", 10))
        since = chart((["Glass Meridian"], "Two Suns", 1))
        self.maloja.side_effect = lambda base, start, end=None: since if end is None else before
        ids = rp.track_ids(self.conn, self.rule("forgotten", days=30), self.alice)
        self.assertEqual(["Apoapsis", "Kindling"], self.titles(ids))
        # Before: from the beginning to the day before the window; since: the
        # last 30 days, today included. The two never share a day.
        self.assertEqual(
            [mock.call("http://maloja.invalid", date(1970, 1, 1), date(2026, 10, 17)),
             mock.call("http://maloja.invalid", date(2026, 10, 18))],
            self.maloja.call_args_list)
        # ListenBrainz gives its all-time top for "before", never a fixed period.
        self.lb.assert_called_once_with("alice", "all_time", limit=1000, api_base="")

    def test_forgotten_without_maloja_reads_listenbrainz(self):
        self.conn.execute("UPDATE users SET maloja_url = NULL WHERE id = ?", (self.alice,))
        self.lb.return_value = recordings(("Aphelion", "Apoapsis", 5))
        self.assertEqual(["Apoapsis"], self.titles(rp.track_ids(self.conn, self.rule("forgotten"), self.alice)))
        self.maloja.assert_not_called()

    def test_an_owner_with_no_account_is_unavailable_not_empty(self):
        with self.assertRaises(history_rules.HistoryUnavailable):
            rp.track_ids(self.conn, self.rule(), self.bob)

    # -- a source that doesn't answer changes nothing

    def test_create_with_a_silent_source_leaves_no_playlist(self):
        self.lb.return_value = None
        with self.assertRaises(history_rules.HistoryUnavailable):
            rp.create(self.conn, self.alice, "Most played", self.rule())
        self.assertEqual(0, self.conn.execute("SELECT COUNT(*) FROM playlists").fetchone()[0])

    def test_update_with_a_silent_source_keeps_title_rule_and_tracks(self):
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 3))
        pid = rp.create(self.conn, self.alice, "Most played", self.rule())
        self.maloja.return_value = None
        with self.assertRaises(history_rules.HistoryUnavailable):
            rp.update(self.conn, pid, "Renamed", self.rule(days=30))
        row = self.conn.execute("SELECT title, rule FROM playlists WHERE id = ?", (pid,)).fetchone()
        self.assertEqual(("Most played", self.rule()), (row["title"], json.loads(row["rule"])))
        self.assertEqual(["Apoapsis"], self.tracks_of(pid))

    def test_refresh_all_keeps_a_stale_playlist_whose_source_is_silent(self):
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 3))
        pid = rp.create(self.conn, self.alice, "Most played", self.rule())
        self._age(pid, hours=25)
        self.maloja.return_value = None
        with self.assertLogs("rule_playlists", level="WARNING"):
            self.assertEqual({"refreshed": 0, "failed": 1, "skipped": 0}, rp.refresh_all(self.conn))
        self.assertEqual(["Apoapsis"], self.tracks_of(pid))

    # -- whose history, and how often

    def test_the_owners_accounts_are_read_whoever_saves_the_rule(self):
        self.conn.execute("UPDATE users SET maloja_url = 'http://other.invalid' WHERE id = ?", (self.bob,))
        pid = rp.create(self.conn, self.alice, "Most played", self.rule())
        self.maloja.reset_mock()
        rp.update(self.conn, pid, "Most played", self.rule(days=30))  # an admin's edit reads alice's too
        self.assertEqual("http://maloja.invalid", self.maloja.call_args.args[0])

    def test_refresh_all_refills_a_history_rule_at_most_daily(self):
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 3))
        pid = rp.create(self.conn, self.alice, "Most played", self.rule())
        library = rp.create(self.conn, self.alice, "Lossless",
                            rp.validate({"match": "all", "conditions": [{"field": "lossless", "op": "is", "value": True}]}))
        self.maloja.reset_mock()
        self.lb.reset_mock()
        # Just saved: the history rule is left alone, the library rule is not.
        self.assertEqual({"refreshed": 1, "failed": 0, "skipped": 1}, rp.refresh_all(self.conn))
        self.maloja.assert_not_called()
        self.lb.assert_not_called()
        self.assertIsNotNone(library)
        # A day later it is refilled from the history.
        self._age(pid, hours=25)
        self.maloja.return_value = chart((["Glass Meridian"], "Two Suns", 8))
        self.assertEqual({"refreshed": 2, "failed": 0, "skipped": 0}, rp.refresh_all(self.conn))
        self.assertEqual(["Two Suns"], self.tracks_of(pid))
        # And that refill counts as its day.
        self.assertEqual({"refreshed": 1, "failed": 0, "skipped": 1}, rp.refresh_all(self.conn))

    def test_preview_counts_from_the_callers_history(self):
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 1), (["Glass Meridian"], "Two Suns", 9))
        self.assertEqual({"matches": 2, "tracks": 1}, rp.preview(self.conn, self.rule(limit=1), self.alice))

    # -- recently played, not yet on a device

    def _device(self, owner, name="Pocket"):
        return sync_state._new_id(self.conn.execute(
            "INSERT INTO devices (owner_user_id, name, api_token_hash) VALUES (?, ?, 'x')", (owner, name)))

    def not_on(self, device, days=30, **extra):
        return rp.validate({"history": {"family": "not_on_device", "days": days, "device": device}, **extra})

    def test_validate_keeps_the_device_for_not_on_device_only(self):
        self.assertEqual({"history": {"family": "not_on_device", "days": 30, "device": 7}},
                         rp.validate({"history": {"family": "not_on_device", "days": 30, "device": 7, "junk": 1}}))
        self.assertEqual({"history": {"family": "most_played", "days": 30}},
                         rp.validate({"history": {"family": "most_played", "days": 30, "device": 7}}))
        for device in (None, "7", 0, -1, True, 1.5):
            with self.subTest(device=device), self.assertRaises(rp.RuleError):
                rp.validate({"history": {"family": "not_on_device", "days": 30, "device": device}})

    def test_not_on_device_is_most_played_minus_what_other_selections_bring(self):
        pocket = self._device(self.alice)
        selection_store.create_selection(self.conn, "album", "Glass Meridian||A", self.alice, [pocket])
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 2), (["Glass Meridian"], "Two Suns", 9),
                                         (["Nebula Drift"], "Low Orbit", 4))
        ids = rp.track_ids(self.conn, self.not_on(pocket), self.alice)
        self.assertEqual(["Low Orbit", "Apoapsis"], self.titles(ids))
        # The same window and sources as most played.
        self.maloja.assert_called_once_with("http://maloja.invalid", date(2026, 10, 18))
        self.assertEqual("month", self.lb.call_args.args[1])

    def test_another_devices_selections_dont_count(self):
        pocket, desk = self._device(self.alice), self._device(self.alice, "Desk")
        selection_store.create_selection(self.conn, "track", str(self.ids["Two Suns"]), self.alice, [desk])
        self.maloja.return_value = chart((["Glass Meridian"], "Two Suns", 9))
        self.assertEqual(["Two Suns"], self.titles(rp.track_ids(self.conn, self.not_on(pocket), self.alice)))

    def test_tracks_it_put_on_the_device_stay_in_it_at_the_next_refill(self):
        """Synced to the device it names, the playlist's own selection is not
        "another selection": else each delivered track would leave the
        playlist, and the device, at the next refill."""
        pocket = self._device(self.alice)
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 2), (["Glass Meridian"], "Two Suns", 9))
        pid = rp.create(self.conn, self.alice, "Not on Pocket", self.not_on(pocket))
        selection_store.create_selection(self.conn, "playlist", str(pid), self.alice, [pocket])
        self.conn.execute("UPDATE device_track_state SET status = 'downloaded' WHERE device_id = ?", (pocket,))
        self.conn.commit()
        self._age(pid, hours=25)
        self.assertEqual({"refreshed": 1, "failed": 0, "skipped": 0}, rp.refresh_all(self.conn))
        self.assertEqual(["Two Suns", "Apoapsis"], self.tracks_of(pid))
        self.assertEqual({"downloaded"}, {r[0] for r in self.conn.execute(
            "SELECT status FROM device_track_state WHERE device_id = ?", (pocket,))})
        # Out of the window, a track leaves the playlist and the device.
        self._age(pid, hours=25)
        self.maloja.return_value = chart((["Glass Meridian"], "Two Suns", 9))
        rp.refresh_all(self.conn)
        self.assertEqual(["Two Suns"], self.tracks_of(pid))
        self.assertEqual("removed", self.conn.execute(
            "SELECT status FROM device_track_state WHERE device_id = ? AND track_id = ?",
            (pocket, self.ids["Apoapsis"])).fetchone()[0])

    def test_editing_counts_without_the_playlists_own_selection(self):
        pocket = self._device(self.alice)
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 2))
        pid = rp.create(self.conn, self.alice, "Not on Pocket", self.not_on(pocket))
        selection_store.create_selection(self.conn, "playlist", str(pid), self.alice, [pocket])
        self.assertEqual(1, rp.update(self.conn, pid, "Not on Pocket", self.not_on(pocket, days=90)))
        self.assertEqual({"matches": 1, "tracks": 1}, rp.preview(self.conn, self.not_on(pocket), self.alice, pid))
        # Without the playlist's id, its own selection reads as "on the device".
        self.assertEqual({"matches": 0, "tracks": 0}, rp.preview(self.conn, self.not_on(pocket), self.alice))

    def test_a_device_that_isnt_the_owners_is_unavailable_before_any_source_is_read(self):
        bobs = self._device(self.bob)
        for device in (bobs, 9999):
            with self.subTest(device=device), self.assertRaises(history_rules.DeviceUnavailable):
                rp.track_ids(self.conn, self.not_on(device), self.alice)
        self.maloja.assert_not_called()
        self.lb.assert_not_called()

    def test_a_deleted_device_keeps_the_playlist_as_it_was(self):
        pocket = self._device(self.alice)
        self.maloja.return_value = chart((["Aphelion"], "Apoapsis", 2))
        pid = rp.create(self.conn, self.alice, "Not on Pocket", self.not_on(pocket))
        self.conn.execute("DELETE FROM devices WHERE id = ?", (pocket,))
        self._age(pid, hours=25)
        with self.assertLogs("rule_playlists", level="WARNING"):
            self.assertEqual({"refreshed": 0, "failed": 1, "skipped": 0}, rp.refresh_all(self.conn))
        self.assertEqual(["Apoapsis"], self.tracks_of(pid))

    def test_not_on_device_with_no_account_is_unavailable_not_empty(self):
        pocket = self._device(self.bob)
        with self.assertRaisesRegex(history_rules.HistoryUnavailable, "no history source"):
            rp.track_ids(self.conn, self.not_on(pocket), self.bob)

    def _age(self, pid, hours):
        self.conn.execute("UPDATE playlists SET last_synced_at = datetime('now', ?) WHERE id = ?",
                          (f"-{hours} hours", pid))
        self.conn.commit()


if __name__ == "__main__":
    unittest.main()
