# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A file whose fingerprint failed because of its content waits for the file
to change; any other failure is tried again on the next pass.

The fake fpcalc of test_fpcalc_reason stands in, so the real failure path,
fpcalc's reason included, runs unmocked.

    python3 -m unittest test_fingerprint_retry -v      # from app/
"""
import unittest
from unittest import mock

import db
import provenance
import test_fpcalc_reason as base
import scanner
from test_artist_mbid_backfill import _LibraryCase
from test_scanner import _make_tagged_flac

TRACK = base.TRACK

# fpcalc 1.5.1's own words, as measured in the server image.
CONTENT = {
    "too short": (2, "ERROR: Empty fingerprint"),
    "empty file": (2, "ERROR: Could not find any audio stream in the file (Stream not found)"),
    "not audio": (2, "ERROR: Could not open the input file (Invalid data found when processing input)"),
    "cut in the header": (2, "ERROR: Could not open the input file (End of file)"),
    "cut in the audio": (3, "ERROR: Error reading from the audio source "
                            "(Invalid data found when processing input)"),
}
NOT_CONTENT = {
    "unreadable": (2, "ERROR: Could not open the input file (Permission denied)"),
    "missing": (2, "ERROR: Could not open the input file (No such file or directory)"),
    "mount error": (2, "ERROR: Could not open the input file (Input/output error)"),
    "a reason not known": (2, "ERROR: Something new"),
    "no reason": (2, ""),
}


class FingerprintRetryTests(base.FpcalcFixture):
    def _state(self):
        with db.connection() as conn:
            return tuple(conn.execute(
                "SELECT fingerprint_failed_at IS NOT NULL, fingerprint_failed_content "
                "FROM tracks WHERE id = ?", (self.track_id,)).fetchone())

    def _reset(self):
        with db.connection() as conn:
            conn.execute("UPDATE tracks SET fingerprint_failed_at = NULL, fingerprint_failed_content = 0")
            conn.commit()

    def _selected(self) -> bool:
        return any(row["id"] == self.track_id for row in provenance._library_track_rows())

    def _fail(self):
        with self.assertLogs("provenance", level="WARNING"):
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))

    def test_a_failure_from_the_content_waits_for_the_file_to_change(self):
        for name, (status, stderr) in CONTENT.items():
            with self.subTest(name):
                self._reset()
                self._fake_fpcalc(stderr, status)
                self._fail()
                self.assertEqual(self._state(), (1, 1))
                self.assertFalse(self._selected(), "not picked by the next library pass")

    def test_any_other_failure_is_tried_on_the_next_pass(self):
        for name, (status, stderr) in NOT_CONTENT.items():
            with self.subTest(name):
                self._reset()
                self._fake_fpcalc(stderr, status)
                self._fail()
                self.assertEqual(self._state(), (1, 0))
                self.assertTrue(self._selected(), "picked again by the next library pass")

    def test_an_error_that_is_not_fpcalcs_is_tried_on_the_next_pass(self):
        # A timeout, or an OS error reading the file: no fpcalc reason at all.
        for exc in (TimeoutError("timed out"), OSError("Stale file handle")):
            with self.subTest(type(exc).__name__):
                self._reset()
                with mock.patch("provenance.acoustid.fingerprint_file", side_effect=exc):
                    self._fail()
                self.assertEqual(self._state(), (1, 0))
                self.assertTrue(self._selected())

    def test_a_later_failure_not_about_the_content_is_retried_again(self):
        # Failed for its content, then the file changed (the scanner sets the
        # mark back to 0), then failed because the mount went away.
        self._fake_fpcalc("ERROR: Empty fingerprint", 2)
        self._fail()
        with db.connection() as conn:
            conn.execute("UPDATE tracks SET fingerprint_failed_content = 0")
            conn.commit()
        self._fake_fpcalc("ERROR: Could not open the input file (Input/output error)", 2)
        self._fail()
        self.assertEqual(self._state(), (1, 0))

    def test_a_devices_pass_skips_a_content_failure_too(self):
        with db.connection() as conn:
            user = conn.execute("INSERT INTO users (username) VALUES ('alice')").lastrowid
            device = conn.execute("INSERT INTO devices (owner_user_id, name, api_token_hash) "
                                  "VALUES (?, 'p', 'h')", (user,)).lastrowid
            assert device is not None
            conn.execute("INSERT INTO device_track_state (device_id, track_id, status) "
                         "VALUES (?, ?, 'downloaded')", (device, self.track_id))
            conn.commit()
        self._fake_fpcalc("ERROR: Could not open the input file (Permission denied)", 2)
        self._fail()
        self.assertEqual([r["id"] for r in provenance._pending_track_rows(device)], [self.track_id])
        self._fake_fpcalc("ERROR: Empty fingerprint", 2)
        self._fail()
        self.assertEqual(provenance._pending_track_rows(device), [])

    def test_content_reasons(self):
        self.assertFalse(provenance._content_failure(None))
        self.assertFalse(provenance._content_failure(""))
        for _, stderr in CONTENT.values():
            self.assertTrue(provenance._content_failure(stderr), stderr)
        for _, stderr in NOT_CONTENT.values():
            self.assertFalse(provenance._content_failure(stderr), stderr)



class FullRescanTests(_LibraryCase):
    """A full rescan clears the content marks, so a file that only looked
    damaged gets one more try; an ordinary scan leaves them."""

    def _marks(self):
        return {r["title"]: r["fingerprint_failed_content"] for r in self.conn.execute(
            "SELECT title, fingerprint_failed_content FROM tracks ORDER BY title")}

    def test_only_a_full_rescan_clears_the_content_marks(self):
        for name in ("One", "Two"):
            _make_tagged_flac(self.root / "A" / "B" / f"{name}.flac", [("ARTIST", "A"), ("ALBUM", "B"), ("TITLE", name)])
        scanner._scan_library(self.root)
        self.conn.execute("UPDATE tracks SET fingerprint_failed_content = 1, fingerprint_failed_at = '2026-12-01'")
        self.conn.commit()
        scanner._scan_library(self.root)
        self.assertEqual(self._marks(), {"One": 1, "Two": 1}, "the control: an ordinary scan keeps them")
        scanner._scan_library(self.root, force=True)
        self.assertEqual(self._marks(), {"One": 0, "Two": 0})
        rows = self.conn.execute("SELECT fingerprint_failed_at FROM tracks").fetchall()
        self.assertTrue(all(r["fingerprint_failed_at"] for r in rows), "the failure itself stays recorded")

    def test_a_removed_track_keeps_its_mark(self):
        _make_tagged_flac(self.root / "A" / "B" / "One.flac", [("ARTIST", "A"), ("ALBUM", "B"), ("TITLE", "One")])
        gone = self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime, deleted_at, "
            "fingerprint_failed_content) VALUES ('A/B/Gone.flac', 'A', 'B', 'Gone', 1, 0, '2026-12-01', 1)").lastrowid
        # Kept while a device still holds it; otherwise the scan purges it.
        user = self.conn.execute("INSERT INTO users (username) VALUES ('alice')").lastrowid
        device = self.conn.execute("INSERT INTO devices (owner_user_id, name, api_token_hash) "
                                   "VALUES (?, 'p', 'h')", (user,)).lastrowid
        self.conn.execute("INSERT INTO device_track_state (device_id, track_id, status) VALUES (?, ?, 'downloaded')",
                          (device, gone))
        self.conn.commit()
        scanner._scan_library(self.root, force=True)
        self.assertEqual(self._marks()["Gone"], 1)


if __name__ == "__main__":
    unittest.main()
