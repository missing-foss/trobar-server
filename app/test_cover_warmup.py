# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""After a normal scan, the covers it dropped are made again from the
job runner's idle hook; after a forced rescan, none are."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="trobar-test-warmup-")
os.environ.setdefault("DATA_DIR", _TMP)

import album_artist  # noqa: E402
import db  # noqa: E402
import cover_warmup  # noqa: E402
import covers  # noqa: E402
import jobs  # noqa: E402
import scanner  # noqa: E402
from test_covers import _apic_frame, _make_mp3, _text_frame  # noqa: E402


def _tagged(path: Path, artist: str, album: str, title: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return _make_mp3(path, _text_frame(b"TPE1", artist), _text_frame(b"TALB", album),
                     _text_frame(b"TIT2", title), _apic_frame())


class CoverWarmupTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="trobar-test-warmup-case-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        saved = (db.DATA_DIR, db.DB_PATH, covers.CACHE_DIR)
        self.addCleanup(self._restore, saved)
        db.DATA_DIR = self.tmp
        db.DB_PATH = self.tmp / "music-sync.db"
        covers.CACHE_DIR = self.tmp / "album_covers"
        db.init_db()
        self.music = self.tmp / "music"
        self.music.mkdir()
        with db.connection() as conn:
            db.set_config(conn, "music_root", str(self.music))
            conn.commit()
        cover_warmup.forget_all()
        self.addCleanup(cover_warmup.forget_all)

    @staticmethod
    def _restore(saved):
        db.DATA_DIR, db.DB_PATH, covers.CACHE_DIR = saved

    def _cached(self, artist, album):
        base = covers._cache_base(artist, album)
        return sorted(p.suffix for p in self.tmp.joinpath("album_covers").glob(base.name + ".*"))

    def test_a_normal_scan_queues_the_albums_it_touched_and_the_hook_warms_them(self):
        _tagged(self.music / "A" / "One" / "01.mp3", "Alice", "One", "First")
        _tagged(self.music / "B" / "Two" / "01.mp3", "Bob", "Two", "Second")
        scanner._scan_library(self.music)
        self.assertEqual(cover_warmup.pending_count(), 2)
        self.assertEqual(self._cached("Alice", "One"), [])

        self.assertEqual(cover_warmup.warm_some(), 2)

        self.assertEqual(cover_warmup.pending_count(), 0)
        # Both the full cover and the thumbnail, the two the page asks for.
        for key in (("Alice", "One"), ("Bob", "Two")):
            self.assertEqual(self._cached(*key), [".img", ".simg", ".stype", ".type"], key)

    def test_a_scan_that_changes_nothing_queues_nothing(self):
        _tagged(self.music / "A" / "One" / "01.mp3", "Alice", "One", "First")
        scanner._scan_library(self.music)
        cover_warmup.forget_all()
        scanner._scan_library(self.music)
        self.assertEqual(cover_warmup.pending_count(), 0)

    def test_a_forced_rescan_warms_nothing_and_drops_what_was_waiting(self):
        _tagged(self.music / "A" / "One" / "01.mp3", "Alice", "One", "First")
        scanner._scan_library(self.music)
        self.assertEqual(cover_warmup.pending_count(), 1)
        scanner._scan_library(self.music, force=True)
        self.assertEqual(cover_warmup.pending_count(), 0)
        self.assertEqual(cover_warmup.warm_some(), 0)
        self.assertEqual(self._cached("Alice", "One"), [])

    def test_a_queued_job_stops_the_warm_up_before_it_starts(self):
        _tagged(self.music / "A" / "One" / "01.mp3", "Alice", "One", "First")
        scanner._scan_library(self.music)
        with db.connection() as conn:
            jobs.enqueue(conn, "warmup_test_job")
        self.assertEqual(cover_warmup.warm_some(), 0)
        self.assertEqual(cover_warmup.pending_count(), 1)
        self.assertEqual(self._cached("Alice", "One"), [])

    def test_a_spent_budget_leaves_the_rest_for_the_next_idle_cycle(self):
        _tagged(self.music / "A" / "One" / "01.mp3", "Alice", "One", "First")
        scanner._scan_library(self.music)
        with mock.patch.object(cover_warmup, "WARM_BUDGET_SECONDS", 0):
            self.assertEqual(cover_warmup.warm_some(), 0)
        self.assertEqual(cover_warmup.pending_count(), 1)
        self.assertEqual(cover_warmup.warm_some(), 1)

    def test_one_thread_warms_at_a_time(self):
        cover_warmup.queue([("Alice", "One")])
        self.assertTrue(cover_warmup._warming.acquire(blocking=False))
        try:
            self.assertEqual(cover_warmup.warm_some(), 0)
        finally:
            cover_warmup._warming.release()
        self.assertEqual(cover_warmup.pending_count(), 1)

    def test_an_album_with_no_track_left_is_dropped_without_reading_anything(self):
        cover_warmup.queue([("Nobody", "Gone")])
        with mock.patch.object(covers, "get_small_cover") as get:
            self.assertEqual(cover_warmup.warm_some(), 1)
        get.assert_not_called()
        self.assertEqual(cover_warmup.pending_count(), 0)

    def test_a_failing_album_does_not_stop_the_next_one(self):
        _tagged(self.music / "A" / "One" / "01.mp3", "Alice", "One", "First")
        _tagged(self.music / "B" / "Two" / "01.mp3", "Bob", "Two", "Second")
        scanner._scan_library(self.music)
        real = covers.get_small_cover
        calls = []

        def flaky(artist, album, source):
            calls.append(artist)
            if len(calls) == 1:
                raise OSError("read cut short")
            return real(artist, album, source)

        with mock.patch.object(covers, "get_small_cover", side_effect=flaky), \
                self.assertLogs("cover_warmup", "WARNING"):
            self.assertEqual(cover_warmup.warm_some(), 2)
        self.assertEqual(len(calls), 2)
        warmed = [k for k in (("Alice", "One"), ("Bob", "Two")) if self._cached(*k)]
        self.assertEqual(len(warmed), 1)

    def test_a_music_folder_that_is_not_there_keeps_the_list(self):
        cover_warmup.queue([("Alice", "One")])
        shutil.rmtree(self.music)
        self.assertEqual(cover_warmup.warm_some(), 0)
        self.assertEqual(cover_warmup.pending_count(), 1)

    def test_a_path_leaving_the_music_folder_is_not_read(self):
        with db.connection() as conn:
            conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                         "VALUES ('../outside.mp3', 'Eve', 'Out', 't', 1, 1)")
            conn.commit()
        _tagged(self.tmp / "outside.mp3", "Eve", "Out", "t")
        cover_warmup.queue([("Eve", "Out")])
        with mock.patch.object(covers, "get_small_cover") as get:
            self.assertEqual(cover_warmup.warm_some(), 1)
        get.assert_not_called()

    def test_a_sibling_folder_sharing_the_music_folders_name_is_not_read(self):
        # music root ".../music"; ".../music2" starts with the same letters
        # but is outside it.
        with db.connection() as conn:
            conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                         "VALUES ('../music2/a.mp3', 'Eve', 'Next door', 't', 1, 1)")
            conn.commit()
        _tagged(self.tmp / "music2" / "a.mp3", "Eve", "Next door", "t")
        cover_warmup.queue([("Eve", "Next door")])
        with mock.patch.object(covers, "get_small_cover") as get:
            self.assertEqual(cover_warmup.warm_some(), 1)
        get.assert_not_called()

    def test_an_album_queued_by_its_album_artist_is_found_through_that_column(self):
        # A compilation: the page and its cover URL go by album artist, while
        # no track's own artist is "Various".
        for n, artist in ((1, "Alice"), (2, "Bob")):
            path = self.music / "C" / "Comp" / f"0{n}.mp3"
            path.parent.mkdir(parents=True, exist_ok=True)
            _make_mp3(path, _text_frame(b"TPE1", artist), _text_frame(b"TPE2", "Various"),
                      _text_frame(b"TALB", "Comp"), _text_frame(b"TIT2", f"t{n}"), _apic_frame())
        scanner._scan_library(self.music)
        cover_warmup.forget_all()
        cover_warmup.queue([("Various", "Comp")])

        self.assertEqual(cover_warmup.warm_some(), 1)

        self.assertEqual(self._cached("Various", "Comp"), [".img", ".simg", ".stype", ".type"])

    def _compilation(self, *artists, album_artist="Various", start=1, folder=("C", "Comp")):
        for n, artist in enumerate(artists, start):
            frames = [_text_frame(b"TPE1", artist), _text_frame(b"TALB", "Comp"),
                      _text_frame(b"TIT2", f"t{n}"), _apic_frame()]
            if album_artist:
                frames.append(_text_frame(b"TPE2", album_artist))
            path = self.music.joinpath(*folder, f"0{n}.mp3")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.unlink(missing_ok=True)
            _make_mp3(path, *frames)

    def test_a_normal_scan_queues_a_compilation_under_its_album_artist(self):
        self._compilation("Alice", "Bob")
        scanner._scan_library(self.music)
        self.assertIn(("Various", "Comp"), cover_warmup._pending)

    def test_an_album_artist_the_scan_inferred_is_queued_too(self):
        # No album-artist tag: two artists in one album make it Various Artists.
        self._compilation("Alice", "Bob", album_artist=None)
        scanner._scan_library(self.music)
        self.assertIn((album_artist.VARIOUS_ARTISTS, "Comp"), cover_warmup._pending)

    def test_an_inferred_album_artist_at_the_library_root_is_queued_too(self):
        self._compilation("Alice", "Bob", album_artist=None, folder=())
        scanner._scan_library(self.music)
        self.assertIn((album_artist.VARIOUS_ARTISTS, "Comp"), cover_warmup._pending)

    def test_a_track_added_to_a_compilation_drops_its_album_artist_cover(self):
        self._compilation("Alice", "Bob")
        scanner._scan_library(self.music)
        cover_warmup.forget_all()
        cover_warmup.queue([("Various", "Comp")])
        cover_warmup.warm_some()
        self.assertTrue(self._cached("Various", "Comp"))

        self._compilation("Carol", start=3)
        scanner._scan_library(self.music)

        self.assertEqual(self._cached("Various", "Comp"), [])

    def test_a_changed_album_artist_drops_the_cover_under_the_old_one(self):
        self._compilation("Alice", "Bob")
        scanner._scan_library(self.music)
        cover_warmup.forget_all()
        cover_warmup.queue([("Various", "Comp")])
        cover_warmup.warm_some()
        self.assertTrue(self._cached("Various", "Comp"))

        self._compilation("Alice", "Bob", album_artist="Mix")
        scanner._scan_library(self.music)

        self.assertEqual(self._cached("Various", "Comp"), [])
        self.assertIn(("Mix", "Comp"), cover_warmup._pending)

    def test_queueing_twice_keeps_one_entry_in_its_place(self):
        cover_warmup.queue([("Alice", "One"), ("Bob", "Two")])
        cover_warmup.queue([("Alice", "One")])
        self.assertEqual(cover_warmup.pending_count(), 2)
        # ...in its first place: the album waiting longest goes first.
        self.assertEqual(cover_warmup._pop(), ("Alice", "One"))


class RegistrationTests(unittest.TestCase):

    def test_main_registers_the_hook_with_the_job_runner(self):
        import main  # noqa: F401
        self.assertIn(cover_warmup.warm_some, jobs._idle_hooks)


if __name__ == "__main__":
    unittest.main()
