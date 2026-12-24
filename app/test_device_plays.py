#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""device_plays: off by default, stored once, and only for the device's owner.

    python3 -m unittest test_device_plays -v
"""
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import db
import device_plays as dp
import sync_state


class DevicePlaysTests(unittest.TestCase):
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
        self.user = sync_state._new_id(self.conn.execute("INSERT INTO users (username) VALUES ('a')"))
        self.other = sync_state._new_id(self.conn.execute("INSERT INTO users (username) VALUES ('b')"))
        self.track = sync_state._new_id(self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
            "VALUES ('a/1.flac', 'Air', 'Moon Safari', 'La Femme', 1, 0)"))
        self.conn.commit()
        self.when = int(time.time()) - 60

    def play(self, **over):
        return {"track_id": self.track, "played_at": self.when, **over}

    def test_off_by_default_stores_nothing(self):
        self.assertFalse(dp.is_enabled(self.conn, self.user))
        result = dp.record(self.conn, None, self.user, [self.play()])
        self.assertEqual(result, {"enabled": False, "stored": 0, "duplicates": 0, "unknown": 0, "bad_time": 0,
                                  "outside_library": 0})
        self.assertEqual(dp.count(self.conn, self.user), 0)

    def test_stored_with_its_own_tags_at_its_time(self):
        dp.set_enabled(self.conn, self.user, True)
        self.assertEqual(dp.record(self.conn, None, self.user, [self.play(played_at=1700000000)])["stored"], 1)
        row = self.conn.execute("SELECT * FROM device_plays").fetchone()
        self.assertEqual((row["user_id"], row["track_id"], row["artist"], row["title"], row["album"], row["played_at"]),
                         (self.user, self.track, "Air", "La Femme", "Moon Safari", "2023-11-14 22:13:20"))

    def test_a_retry_stores_nothing_twice(self):
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [self.play()])
        result = dp.record(self.conn, None, self.user, [self.play(), self.play(played_at=self.when + 1)])
        self.assertEqual((result["stored"], result["duplicates"]), (1, 1))
        self.assertEqual(dp.count(self.conn, self.user), 2)

    def test_the_same_play_by_two_people_is_two_plays(self):
        for user in (self.user, self.other):
            dp.set_enabled(self.conn, user, True)
            self.assertEqual(dp.record(self.conn, None, user, [self.play()])["stored"], 1)

    def test_unknown_tracks_and_impossible_times_are_counted_and_dropped(self):
        dp.set_enabled(self.conn, self.user, True)
        result = dp.record(self.conn, None, self.user, [
            self.play(track_id=99999), self.play(played_at=100),
            self.play(played_at=int(time.time()) + 2 * 86400), self.play(played_at=int(time.time()) + 3600)])
        self.assertEqual(result, {"enabled": True, "stored": 1, "duplicates": 0, "unknown": 1, "bad_time": 2,
                                  "outside_library": 0})

    def test_off_again_keeps_what_is_stored_and_clear_is_one_person(self):
        for user in (self.user, self.other):
            dp.set_enabled(self.conn, user, True)
            dp.record(self.conn, None, user, [self.play()])
        dp.set_enabled(self.conn, self.user, False)
        self.assertEqual(dp.record(self.conn, None, self.user, [self.play(played_at=self.when + 1)])["stored"], 0)
        self.assertEqual(dp.count(self.conn, self.user), 1)
        self.assertEqual(dp.clear(self.conn, self.user), 1)
        self.assertEqual((dp.count(self.conn, self.user), dp.count(self.conn, self.other)), (0, 1))

    def test_a_track_leaving_the_library_leaves_the_play(self):
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [self.play()])
        self.conn.execute("DELETE FROM tracks WHERE id = ?", (self.track,))
        self.conn.commit()
        self.assertEqual(self.conn.execute("SELECT title FROM device_plays").fetchone()[0], "La Femme")

    def test_removing_the_person_removes_their_plays(self):
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [self.play()])
        self.conn.execute("DELETE FROM users WHERE id = ?", (self.user,))
        self.conn.commit()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM device_plays").fetchone()[0], 0)

    def test_valid_plays(self):
        self.assertTrue(dp.valid_plays([]))
        self.assertTrue(dp.valid_plays([self.play()]))
        cases: list[object] = [None, {}, "x", [1], [{"track_id": 1}], [{"track_id": "1", "played_at": 1}],
                               [{"track_id": True, "played_at": 1}], [{"track_id": 1, "played_at": 1.5}],
                               [{"track_id": 2 ** 63, "played_at": 1}], [{"track_id": 1, "played_at": -2 ** 63}],
                               [self.play()] * (dp.PLAYS_MAX + 1)]
        for bad in cases:
            self.assertFalse(dp.valid_plays(bad), bad)

    def add(self, artist, album, n=1, when=None, album_artist=None):
        track = sync_state._new_id(self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime, album_artist) "
            "VALUES (?, ?, ?, 't', 1, 0, ?)",
            (f"{artist}/{album}/{self.when}{self.conn.total_changes}.flac", artist, album, album_artist)))
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [
            {"track_id": track, "played_at": (when or self.when) - i} for i in range(n)])
        return track

    def test_most_played_counts_albums_in_the_period_with_the_librarys_names(self):
        self.add("Beck", "Odelay", 2)
        self.add("Caribou", "Swim", 3)
        self.add("Old", "Gone", 9, when=int(time.time()) - 20 * 86400)
        self.conn.execute("UPDATE device_plays SET artist = 'BECK' WHERE artist = 'Beck'")
        self.conn.commit()
        chart = dp.most_played(self.conn, self.user, "7day")
        self.assertEqual([(c["artist"], c["album"], c["playcount"]) for c in chart],
                         [("Caribou", "Swim", 3), ("Beck", "Odelay", 2)])
        self.assertEqual(dp.most_played(self.conn, self.user, "overall")[0]["album"], "Gone")
        self.assertEqual(len(dp.most_played(self.conn, self.user, "overall", limit=1)), 1)

    def test_of_two_albums_played_as_often_the_latest_comes_first(self):
        self.add("Beck", "Odelay", when=self.when - 500)
        self.add("Caribou", "Swim")
        self.add("Air", "Talkie", when=self.when - 900)
        self.assertEqual([c["album"] for c in dp.most_played(self.conn, self.user, "overall")],
                         ["Swim", "Odelay", "Talkie"])

    def test_a_person_sees_their_own_plays(self):
        self.add("Beck", "Odelay")
        self.assertEqual(dp.most_played(self.conn, self.other, "overall"), [])
        self.assertEqual(dp.recently_played_suggestions(self.conn, self.other), [])
        self.assertEqual(dp.suggestions(self.conn, self.other), [])

    def test_a_play_without_an_album_counts_for_none(self):
        self.add("Beck", "")
        self.assertEqual(dp.most_played(self.conn, self.user, "overall"), [])
        self.assertEqual(dp.recently_played_suggestions(self.conn, self.user), [])

    def test_suggestions_are_library_albums_not_on_every_device(self):
        self.add("Beck", "Odelay", 2)
        self.add("Gone", "Away")
        self.conn.execute("UPDATE tracks SET deleted_at = '2026-01-01 00:00:00' WHERE artist = 'Gone'")
        device, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.conn.commit()
        got = dp.suggestions(self.conn, self.user, user_device_ids={device})
        self.assertEqual([(s["artist"], s["playcount"], s["source"]) for s in got], [("Beck", 2, "device_plays")])
        sync_state.create_selection(self.conn, "album", "Beck||Odelay", self.user, [device])
        self.conn.commit()
        self.assertEqual(dp.suggestions(self.conn, self.user, user_device_ids={device}), [])
        self.assertEqual(dp.recently_played_suggestions(self.conn, self.user, user_device_ids={device}), [])

    def test_recent_is_newest_first_once_each(self):
        self.add("Beck", "Odelay", 2, when=self.when - 500)
        self.add("Caribou", "Swim", 1)
        self.assertEqual([(s["album"], s["source"]) for s in dp.recently_played_suggestions(self.conn, self.user)],
                         [("Swim", "device_plays-recent"), ("Odelay", "device_plays-recent")])

    def _compilation(self):
        """One box set, three performers, album artist Various Artists: the
        plays of it count for one album, as the Library shows it."""
        self.add("Nina Simone", "Jazz Box", 2, album_artist="Various Artists", when=self.when - 300)
        self.add("Chet Baker", "Jazz Box", 1, album_artist="Various Artists", when=self.when - 200)
        self.add("Bill Evans", "Jazz Box", 1, album_artist="Various Artists", when=self.when - 100)
        self.add("Beck", "Odelay", 3)

    def test_most_played_counts_a_compilation_once_under_its_album_artist(self):
        self._compilation()
        self.assertEqual([(a["artist"], a["album"], a["playcount"]) for a in dp.most_played(self.conn, self.user, "overall")],
                         [("Various Artists", "Jazz Box", 4), ("Beck", "Odelay", 3)])

    def test_suggestions_offer_a_compilation_once_and_drop_it_once_it_is_on_the_device(self):
        self._compilation()
        device, _ = sync_state.create_device(self.conn, self.user, "phone")
        self.conn.commit()
        got = dp.suggestions(self.conn, self.user, user_device_ids={device})
        self.assertEqual(sorted((s["library_artist"], s["library_album"], s["playcount"]) for s in got),
                         [("Beck", "Odelay", 3), ("Various Artists", "Jazz Box", 4)])
        recent = dp.recently_played_suggestions(self.conn, self.user, user_device_ids={device})
        self.assertEqual([(s["library_artist"], s["library_album"]) for s in recent],
                         [("Beck", "Odelay"), ("Various Artists", "Jazz Box")])
        # The selection a suggestion card makes, by album artist, is the one
        # that covers it: once it is on the device it is not suggested again.
        sync_state.create_selection(self.conn, "album", "Various Artists||Jazz Box", self.user, [device])
        self.conn.commit()
        self.assertEqual([s["album"] for s in dp.suggestions(self.conn, self.user, user_device_ids={device})],
                         ["Odelay"])
        self.assertEqual([s["album"] for s in dp.recently_played_suggestions(
            self.conn, self.user, user_device_ids={device})], ["Odelay"])

    def test_a_play_whose_track_is_gone_keeps_its_own_artist(self):
        track = self.add("Nina Simone", "Jazz Box", 2, album_artist="Various Artists")
        self.conn.execute("DELETE FROM tracks WHERE id = ?", (track,))
        self.conn.commit()
        self.assertEqual([(a["artist"], a["album"]) for a in dp.most_played(self.conn, self.user, "overall")],
                         [("Nina Simone", "Jazz Box")])

    def test_plays_are_a_source_only_while_the_switch_is_on(self):
        self.assertFalse(dp.is_source(self.conn, self.user))
        dp.set_enabled(self.conn, self.user, True)
        self.assertTrue(dp.is_source(self.conn, self.user))
        dp.record(self.conn, None, self.user, [self.play()])
        dp.set_enabled(self.conn, self.user, False)
        self.assertFalse(dp.is_source(self.conn, self.user))
        self.assertEqual(dp.count(self.conn, self.user), 1)
        dp.set_enabled(self.conn, self.user, True)
        self.assertTrue(dp.is_source(self.conn, self.user))



class PlaysByMetadataTests(DevicePlaysTests):
    """A play another app made, reported by its metadata."""

    def meta(self, **over):
        return {"artist": "Air", "title": "La Femme", "played_at": self.when, **over}

    def rows(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT track_id, artist, title, album, source FROM device_plays ORDER BY id")]

    def test_a_play_the_library_has_is_stored_as_that_track(self):
        dp.set_enabled(self.conn, self.user, True)
        result = dp.record(self.conn, None, self.user, [self.meta(artist="air", title="la femme", source="org.example.player")])
        self.assertEqual((result["stored"], result["outside_library"]), (1, 0))
        self.assertEqual(self.rows(), [(self.track, "Air", "La Femme", "Moon Safari", "org.example.player")])
        # The same play by its id afterwards is the same play.
        self.assertEqual(dp.record(self.conn, None, self.user, [self.play()])["duplicates"], 1)

    def test_the_album_picks_between_two_library_copies_of_a_song(self):
        second = sync_state._new_id(self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
            "VALUES ('b/1.flac', 'Air', 'Late Night Tales', 'La Femme', 1, 0)"))
        self.conn.commit()
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [self.meta(album="Late Night Tales"),
                                               self.meta(album="Moon Safari", played_at=self.when + 1)])
        self.assertEqual([r[0] for r in self.rows()], [second, self.track])

    def test_a_play_outside_the_library_is_stored_with_no_track(self):
        dp.set_enabled(self.conn, self.user, True)
        result = dp.record(self.conn, None, self.user, [
            self.meta(artist=" Bob Fenn ", title="Paper Moons", album="Paper Moons", source="org.example.radio")])
        self.assertEqual((result["stored"], result["outside_library"]), (1, 1))
        self.assertEqual(self.rows(), [(None, "Bob Fenn", "Paper Moons", "Paper Moons", "org.example.radio")])
        self.assertEqual(dp.count(self.conn, self.user), 1)

    def test_a_retry_of_a_play_outside_the_library_stores_nothing_twice(self):
        dp.set_enabled(self.conn, self.user, True)
        play = self.meta(artist="Bob Fenn", title="Paper Moons")
        dp.record(self.conn, None, self.user, [play])
        result = dp.record(self.conn, None, self.user, [{**play, "artist": "bob fenn", "title": "PAPER MOONS"},
                                                        {**play, "played_at": self.when + 1}])
        self.assertEqual((result["stored"], result["duplicates"], result["outside_library"]), (1, 1, 1))
        # Another person's same play is theirs.
        dp.set_enabled(self.conn, self.other, True)
        self.assertEqual(dp.record(self.conn, None, self.other, [play])["stored"], 1)

    def test_it_stays_out_of_the_history_and_suggestions(self):
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [self.meta(artist="Bob Fenn", title="Paper Moons", album="Paper Moons"),
                                               self.meta(artist="Bob Fenn", title="Low Light", album="Paper Moons",
                                                         played_at=self.when + 1),
                                               self.play(played_at=self.when + 2)])
        self.assertEqual([(r["artist"], r["album"], r["playcount"]) for r in dp.most_played(self.conn, self.user, "overall")],
                         [("Air", "Moon Safari", 1)])
        self.assertEqual([r["artist"] for r in dp.recently_played_suggestions(self.conn, self.user)], ["Air"])

    def test_it_is_forwarded_like_any_play(self):
        import play_forward
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [self.meta(artist="Bob Fenn", title="Paper Moons")])
        sent: list[tuple[str, str]] = []

        def send(conn, uid, cred, plays):
            sent.extend((p["artist"], p["title"]) for p in plays)
            return len(plays), 0, None
        with mock.patch.dict(play_forward._SENDERS, {"maloja": send}):
            self.conn.execute("INSERT INTO play_sends (user_id, target, enabled) VALUES (?, 'maloja', 1)", (self.user,))
            self.conn.commit()
            play_forward._forward(self.conn, self.user, "maloja", {}, 0)
        self.assertEqual(sent, [("Bob Fenn", "Paper Moons")])

    def test_forwarding_reports_each_batch(self):
        import play_forward
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [self.meta(artist="Bob Fenn", title=f"Song {i}") for i in range(5)])
        reports: list[tuple] = []

        def send(conn, uid, cred, plays):
            return len(plays), 0, None
        with mock.patch.dict(play_forward._SENDERS, {"maloja": send}), mock.patch.object(play_forward, "_BATCH", 2):
            self.conn.execute("INSERT INTO play_sends (user_id, target, enabled) VALUES (?, 'maloja', 1)", (self.user,))
            self.conn.commit()
            play_forward._forward(self.conn, self.user, "maloja", {}, 0, lambda *a: reports.append(a))
        self.assertEqual(reports, [(2, None, "maloja"), (4, None, "maloja"), (5, None, "maloja")])

    def test_the_job_passes_its_report_on(self):
        import play_forward
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [self.meta(artist="Bob Fenn", title="Paper Moons")])
        self.conn.execute("INSERT INTO play_sends (user_id, target, enabled) VALUES (?, 'maloja', 1)", (self.user,))
        self.conn.commit()
        reports: list[tuple] = []
        with mock.patch.dict(play_forward._SENDERS, {"maloja": lambda conn, uid, cred, plays: (len(plays), 0, None)}), \
                mock.patch.object(play_forward, "_credentials", lambda conn, uid: {"maloja": {}}):
            play_forward.run_job({"user_id": self.user}, lambda *a: reports.append(a))
        self.assertEqual(reports, [(1, None, "maloja")])

    def test_what_a_play_by_metadata_must_carry(self):
        ok = [self.meta(), self.meta(album="A", source="org.example"), self.play()]
        self.assertTrue(dp.valid_plays(ok))
        for bad in (self.meta(artist=""), self.meta(title="  "), {"artist": "A", "played_at": self.when},
                    self.meta(album=3), self.meta(source="x" * (dp.TEXT_MAX + 1)), self.meta(played_at="now"),
                    {"title": "T", "played_at": self.when}, self.play(track_id="1")):
            with self.subTest(bad=bad):
                self.assertFalse(dp.valid_plays([bad]))

    def test_what_a_plays_sent_marks_may_name(self):
        for ok in ([], ["listenbrainz"], ["maloja", "listenbrainz"], ["lastfm"]):
            with self.subTest(ok=ok):
                self.assertTrue(dp.valid_plays([{**self.meta(), "sent": ok}]))
                self.assertTrue(dp.valid_plays([{**self.play(), "sent": ok}]))
        # A mark is a list of known names, each once.
        for bad in (["spotify"], ["listenbrainz", "listenbrainz"], "listenbrainz", None, [1], {"maloja": True}):
            with self.subTest(bad=bad):
                self.assertFalse(dp.valid_plays([{**self.meta(), "sent": bad}]))

    def test_sent_marks_are_kept_with_the_play_and_a_retry_changes_nothing(self):
        dp.set_enabled(self.conn, self.user, True)
        dp.record(self.conn, None, self.user, [{**self.meta(artist="Alice Band", title="One"),
                                               "sent": ["maloja", "listenbrainz"]},
                                              self.meta(artist="Alice Band", title="Two")])
        dp.record(self.conn, None, self.user, [self.meta(artist="Alice Band", title="One")])
        rows = self.conn.execute("SELECT title, sent_direct FROM device_plays ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("One", "listenbrainz,maloja"), ("Two", None)])


if __name__ == "__main__":
    unittest.main()
