#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""An album's disc total: read from tags by the scanner, filled once for
files scanned before the column existed, and what it does to a disc-1
track's name on a device."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db
import device_store
import disc_total_backfill
import scanner
from test_artist_mbid_backfill import _LibraryCase, _mp3_v23
from test_scanner import _id3_frame, _make_tagged_flac


class ReadDiscTotalTests(unittest.TestCase):
    """Real files, built by hand, read through tinytag; ffprobe's tags as
    _ProbedTag gets them."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-disc-total-"))
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)

    def _read(self, path):
        return scanner._read_tags(path)["disc_total"]

    def test_flac_disctotal(self):
        path = self._tmp / "t.flac"
        _make_tagged_flac(path, [("TITLE", "T"), ("DISCNUMBER", "1"), ("DISCTOTAL", "2")])
        self.assertEqual(self._read(path), 2)

    def test_flac_without_a_total_is_zero(self):
        path = self._tmp / "t.flac"
        _make_tagged_flac(path, [("TITLE", "T"), ("DISCNUMBER", "1")])
        self.assertEqual(self._read(path), 0)

    def test_id3_disc_of_total(self):
        path = self._tmp / "t.mp3"
        _mp3_v23(path, _id3_frame(b"TPOS", "1/3"))
        self.assertEqual(self._read(path), 3)

    def test_tags_that_cant_be_read_are_none_not_zero(self):
        path = self._tmp / "t.flac"
        path.write_bytes(b"not audio")
        with mock.patch.object(scanner.TinyTag, "get", side_effect=Exception("unreadable")):
            self.assertIsNone(self._read(path))

    def test_ffprobe_tags(self):
        for tags, total in (({"disc": "1/2"}, 2), ({"DISCTOTAL": "3", "disc": "1"}, 3), ({"TOTALDISCS": "4"}, 4),
                            ({"disc": "1"}, 0), ({}, 0), ({"disctotal": "x"}, 0), ({"disctotal": "-2"}, 0)):
            with self.subTest(tags=tags):
                self.assertEqual(scanner._total_field(scanner._ProbedTag(tags, 60).disc_total), total)


class ScanWritesDiscTotalTests(_LibraryCase):
    def _total(self, title):
        return self.conn.execute("SELECT disc_total FROM tracks WHERE title = ?", (title,)).fetchone()["disc_total"]

    def test_a_scan_records_the_total_or_zero(self):
        _make_tagged_flac(self.root / "A" / "B" / "01.flac",
                          [("ARTIST", "A"), ("ALBUM", "B"), ("TITLE", "One"), ("DISCNUMBER", "1"), ("DISCTOTAL", "2")])
        _make_tagged_flac(self.root / "A" / "B" / "02.flac",
                          [("ARTIST", "A"), ("ALBUM", "B"), ("TITLE", "Two"), ("DISCNUMBER", "1")])
        scanner._scan_library(self.root)
        self.assertEqual((self._total("One"), self._total("Two")), (2, 0))


class MovedFileTests(_LibraryCase):
    def test_a_moved_file_carries_the_total_just_read(self):
        old = self.root / "A" / "B" / "01.flac"
        _make_tagged_flac(old, [("ARTIST", "A"), ("ALBUM", "B"), ("TITLE", "One"), ("DISCNUMBER", "1"),
                                ("DISCTOTAL", "2")])
        scanner._scan_library(self.root)
        self.conn.execute("UPDATE tracks SET disc_total = NULL")
        self.conn.commit()
        (self.root / "A" / "C").mkdir()
        old.rename(self.root / "A" / "C" / "01.flac")
        scanner._scan_library(self.root)
        rows = self.conn.execute("SELECT relative_path, disc_total FROM tracks WHERE deleted_at IS NULL").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("A/C/01.flac", 2)])


class DiscTotalBackfillTests(_LibraryCase):
    def _track(self, name, *, disc_total=None, deleted=False):
        cur = self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, track_no, disc_no, size, mtime, disc_total, "
            "deleted_at) VALUES (?, 'A', 'B', ?, 1, 1, 1, 0, ?, ?)",
            (f"A/B/{name}", Path(name).stem, disc_total, "now" if deleted else None))
        self.conn.commit()
        return cur.lastrowid

    def _total(self, track_id):
        return self.conn.execute("SELECT disc_total FROM tracks WHERE id = ?", (track_id,)).fetchone()["disc_total"]

    def test_fills_the_totals_and_marks_itself_done(self):
        _make_tagged_flac(self.root / "A" / "B" / "two.flac", [("DISCNUMBER", "1"), ("DISCTOTAL", "2")])
        _make_tagged_flac(self.root / "A" / "B" / "one.flac", [("DISCNUMBER", "1"), ("DISCTOTAL", "1")])
        _make_tagged_flac(self.root / "A" / "B" / "none.flac", [("DISCNUMBER", "1")])
        two, one, none = self._track("two.flac"), self._track("one.flac"), self._track("none.flac")
        missing = self._track("missing.flac")
        progress = []
        result = disc_total_backfill.run_job(None, lambda done, total=None, label=None: progress.append((done, total)))
        self.assertEqual(result, {"checked": 4, "multi_disc": 1, "unreadable": 1})
        self.assertEqual([self._total(t) for t in (two, one, none, missing)], [2, 1, 0, None])
        self.assertEqual(progress[-1], (4, 4))
        self.assertTrue(db.get_config(self.conn, disc_total_backfill.DONE_KEY))

    def test_a_file_whose_tags_cant_be_read_keeps_null(self):
        _make_tagged_flac(self.root / "A" / "B" / "x.flac", [("DISCNUMBER", "1"), ("DISCTOTAL", "2")])
        _make_tagged_flac(self.root / "A" / "B" / "ok.flac", [("DISCNUMBER", "1"), ("DISCTOTAL", "2")])
        track, ok = self._track("x.flac"), self._track("ok.flac")
        real = scanner.TinyTag.get

        def get(path, *args, **kwargs):
            if str(path).endswith("x.flac"):
                raise Exception("unreadable")
            return real(path, *args, **kwargs)
        with mock.patch.object(scanner.TinyTag, "get", side_effect=get):
            self.assertEqual(disc_total_backfill.run_job()["unreadable"], 1)
        self.assertEqual((self._total(track), self._total(ok)), (None, 2))

    def test_leaves_known_totals_and_deleted_tracks_alone(self):
        _make_tagged_flac(self.root / "A" / "B" / "known.flac", [("DISCTOTAL", "2")])
        _make_tagged_flac(self.root / "A" / "B" / "gone.flac", [("DISCTOTAL", "2")])
        known = self._track("known.flac", disc_total=0)
        gone = self._track("gone.flac", deleted=True)
        self.assertEqual(disc_total_backfill.run_job()["checked"], 0)
        self.assertEqual((self._total(known), self._total(gone)), (0, None))

    def test_a_total_written_meanwhile_is_kept(self):
        track = self._track("x.flac")
        self.conn.execute("UPDATE tracks SET disc_total = 3 WHERE id = ?", (track,))
        self.conn.commit()
        disc_total_backfill._write(self.conn, [(1, track)])
        self.assertEqual(self._total(track), 3)

    def test_the_name_changes_once_when_the_total_is_read(self):
        _make_tagged_flac(self.root / "A" / "B" / "one.flac", [("DISCNUMBER", "1"), ("DISCTOTAL", "1")])
        track = self._track("one.flac")
        row = lambda: self.conn.execute("SELECT * FROM tracks WHERE id = ?", (track,)).fetchone()
        self.assertEqual(device_store.device_path(row()), "A/B/CD1-01 - one.flac")
        disc_total_backfill.run_job()
        self.assertEqual(device_store.device_path(row()), "A/B/01 - one.flac")

    def _failures(self):
        return int(db.get_config(self.conn, disc_total_backfill.FAILURES_KEY) or 0)

    def _queued(self):
        return self.conn.execute("SELECT COUNT(*) FROM jobs WHERE type = ? AND state = 'queued'",
                                 (disc_total_backfill.JOB_TYPE,)).fetchone()[0]

    def test_a_missing_music_folder_uses_up_no_attempt_however_long_it_stays_away(self):
        _make_tagged_flac(self.root / "A" / "B" / "x.flac", [("DISCTOTAL", "2")])
        track = self._track("x.flac")
        shutil.move(str(self.root), str(self.root) + ".away")  # a share not mounted yet
        for _ in range(disc_total_backfill.MAX_FAILURES + 2):
            disc_total_backfill.maybe_queue()
            self.assertEqual(self._queued(), 0, "nothing queued while the folder is away")
            # A pass queued before the folder went: it stops, using up nothing.
            with self.assertLogs("disc_total_backfill", level="WARNING"):
                self.assertEqual(disc_total_backfill.run_job()["checked"], 0)
        self.assertIsNone(db.get_config(self.conn, disc_total_backfill.DONE_KEY))
        self.assertEqual(self._failures(), 0)
        shutil.move(str(self.root) + ".away", str(self.root))
        disc_total_backfill.maybe_queue()
        self.assertEqual(self._queued(), 1)
        disc_total_backfill.run_job()
        self.assertEqual(self._total(track), 2)
        self.assertTrue(db.get_config(self.conn, disc_total_backfill.DONE_KEY))

    def test_nothing_readable_isnt_done(self):
        self._track("missing.flac")
        self._track("also-missing.flac")
        with self.assertLogs("disc_total_backfill", level="WARNING"):
            with self.assertRaises(disc_total_backfill.NothingRead):
                disc_total_backfill.run_job()
        self.assertIsNone(db.get_config(self.conn, disc_total_backfill.DONE_KEY))
        self.assertEqual(self._failures(), 1)

    def test_an_empty_library_is_done(self):
        self.assertEqual(disc_total_backfill.run_job()["checked"], 0)
        self.assertTrue(db.get_config(self.conn, disc_total_backfill.DONE_KEY))

    def test_the_server_runs_it(self):
        import main
        self.assertIs(main.jobs._HANDLERS[disc_total_backfill.JOB_TYPE], disc_total_backfill.run_job)
        self.assertIn(disc_total_backfill.maybe_queue, main.jobs._idle_hooks)

    def test_queued_once_until_done(self):
        disc_total_backfill.maybe_queue()
        disc_total_backfill.maybe_queue()
        queued = self.conn.execute("SELECT COUNT(*) FROM jobs WHERE type = ?",
                                   (disc_total_backfill.JOB_TYPE,)).fetchone()[0]
        self.assertEqual(queued, 1)
        self.conn.execute("DELETE FROM jobs")
        db.set_config(self.conn, disc_total_backfill.DONE_KEY, "2026-12-04T00:00:00+00:00")
        self.conn.commit()
        disc_total_backfill.maybe_queue()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)


class DiscTotalMigrationTests(_LibraryCase):
    def test_a_database_from_before_disc_totals_gains_the_column_null(self):
        self.conn.execute("INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                          "VALUES ('a.flac', 'A', 'B', 'C', 1, 0)")
        self.conn.execute("ALTER TABLE tracks DROP COLUMN disc_total")
        self.conn.execute(f"PRAGMA user_version = {db.MIGRATIONS.index(db._migrate_tracks_disc_total)}")
        self.conn.commit()
        db.init_db()
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], len(db.MIGRATIONS))
        self.assertIsNone(self.conn.execute("SELECT disc_total FROM tracks").fetchone()["disc_total"])


if __name__ == "__main__":
    unittest.main()
