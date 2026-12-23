# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A failed fingerprint is logged with fpcalc's own reason, on one line.

pyacoustid discards fpcalc's stderr and reports only its exit status, and
status 2 covers a file that can't be opened, one with no audio stream and
one too short to fingerprint. These tests stand a fake fpcalc in through
pyacoustid's own FPCALC variable, so the real failure path runs, unmocked.

    python3 -m unittest test_fpcalc_reason -v      # from app/
"""
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import acoustid
import db
import provenance

TRACK = "Alice Ray/Lanterns/01 - Harbour.flac"


class FpcalcFixture(unittest.TestCase):
    """One track in a fresh database, and a fake fpcalc to stand in."""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="trobar-test-fpcalc-reason-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self._saved = (db.DATA_DIR, db.DB_PATH)
        db.DATA_DIR = Path(self._tmp)
        db.DB_PATH = Path(self._tmp) / "music-sync.db"
        self.addCleanup(self._restore)
        db.init_db()
        conn = db.get_conn()
        try:
            conn.execute(
                "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                "VALUES (?, 'Alice Ray', 'Lanterns', 'Harbour', 1, 0.0)", (TRACK,))
            conn.commit()
            self.track_id = conn.execute("SELECT id FROM tracks").fetchone()["id"]
        finally:
            conn.close()
        self.root = Path(self._tmp) / "music"

    def _restore(self):
        db.DATA_DIR, db.DB_PATH = self._saved

    def _fake_fpcalc(self, stderr: str | list[str], status: int, *, sleep: float = 0,
                     stdout: str = "") -> None:
        """A fake fpcalc: appends its arguments to `argv.log` (one run per
        line), optionally sleeps, then writes `stdout` and `stderr` and exits
        with `status`."""
        lines = [stderr] if isinstance(stderr, str) else stderr
        self.argv_log = Path(self._tmp) / "argv.log"
        script = Path(self._tmp) / "fpcalc"
        script.write_text("#!/bin/sh\n"
                          f"echo \"$*\" >> '{self.argv_log}'\n"
                          + (f"sleep {sleep}\n" if sleep else "")
                          + (f"printf '%s\\n' '{stdout}'\n" if stdout else "")
                          + "".join(f"printf '%s\\n' '{line}' >&2\n" for line in lines)
                          + f"exit {status}\n")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        patcher = mock.patch.dict(os.environ, {acoustid.FPCALC_ENVVAR: str(script)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _runs(self) -> list[str]:
        return self.argv_log.read_text().splitlines() if self.argv_log.exists() else []

    def _failed_at(self):
        conn = db.get_conn()
        try:
            return conn.execute("SELECT fingerprint_failed_at FROM tracks WHERE id = ?",
                                (self.track_id,)).fetchone()[0]
        finally:
            conn.close()


class FpcalcReasonTests(FpcalcFixture):
    def test_a_failure_logs_fpcalcs_reason_on_one_line(self):
        self._fake_fpcalc("ERROR: Empty fingerprint", 2)
        with self.assertLogs("provenance", level="WARNING") as logs:
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
        self.assertEqual(len(logs.records), 1)
        record = logs.records[0]
        self.assertEqual(record.getMessage(),
                         f"fingerprinting failed for {TRACK}: fpcalc exited with status 2: "
                         "ERROR: Empty fingerprint")
        self.assertIsNone(record.exc_info, "no traceback for an ordinary bad file")
        self.assertIsNotNone(self._failed_at(), "the failure is still recorded")

    def test_the_last_error_line_is_the_reason(self):
        self._fake_fpcalc(["ERROR: Error decoding audio frame (Invalid data)",
                           "ERROR: Error reading from the audio source (Invalid data found when processing input)",
                           "[flac @ 0x0] decoding stopped"], 3)
        self.assertEqual(provenance._fpcalc_reason("x.flac"),
                         "ERROR: Error reading from the audio source (Invalid data found when processing input)")

    def test_the_reason_runs_the_same_command(self):
        self._fake_fpcalc("ERROR: Empty fingerprint", 2)
        with self.assertLogs("provenance", level="WARNING"):
            provenance._compute_one(self.root, self.track_id, TRACK)
        # pyacoustid's own run, then the one asking why: the same arguments.
        expected = f"-length {acoustid.MAX_AUDIO_LENGTH} {self.root / TRACK}"
        self.assertEqual(self._runs(), [expected, expected])
        self.assertEqual(acoustid.MAX_AUDIO_LENGTH, 120)

    def test_an_fpcalc_that_hangs_gives_no_reason_and_the_failure_is_recorded(self):
        self._fake_fpcalc("ERROR: Empty fingerprint", 2, sleep=0.5)
        with mock.patch.object(provenance, "_REASON_TIMEOUT", 0.1), \
             mock.patch.object(provenance.acoustid, "fingerprint_file",
                               side_effect=acoustid.FingerprintGenerationError("fpcalc exited with status 2")), \
             self.assertLogs("provenance", level="WARNING") as logs:
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
        self.assertEqual(logs.records[0].getMessage(),
                         f"fingerprinting failed for {TRACK}: fpcalc exited with status 2")
        self.assertIsNotNone(self._failed_at(), "a hung fpcalc must not keep the track from being marked failed")

    def test_a_hung_fpcalc_reason_is_none(self):
        self._fake_fpcalc("ERROR: Empty fingerprint", 2, sleep=0.5)
        with mock.patch.object(provenance, "_REASON_TIMEOUT", 0.1):
            self.assertIsNone(provenance._fpcalc_reason("x.flac"))

    def test_an_error_that_is_not_an_exit_status_does_not_ask_again(self):
        # Exit 0 without a FINGERPRINT line: pyacoustid says "missing fpcalc
        # output", and there is no stderr reason to ask for.
        self._fake_fpcalc([], 0, stdout="DURATION=30")
        with self.assertLogs("provenance", level="WARNING") as logs:
            provenance._compute_one(self.root, self.track_id, TRACK)
        self.assertEqual(logs.records[0].getMessage(),
                         f"fingerprinting failed for {TRACK}: missing fpcalc output")
        self.assertEqual(len(self._runs()), 1)

    def test_no_fpcalc_means_no_reason(self):
        with mock.patch.dict(os.environ, {acoustid.FPCALC_ENVVAR: str(Path(self._tmp) / "absent")}):
            self.assertIsNone(provenance._fpcalc_reason("x.flac"))

    def test_any_other_error_keeps_its_traceback(self):
        with mock.patch("provenance.acoustid.fingerprint_file", side_effect=ValueError("odd")), \
             self.assertLogs("provenance", level="WARNING") as logs:
            provenance._compute_one(self.root, self.track_id, TRACK)
        self.assertEqual(logs.records[0].getMessage(), f"fingerprinting failed for {TRACK}")
        self.assertIsNotNone(logs.records[0].exc_info)

    def test_reverification_logs_the_reason_too(self):
        self._fake_fpcalc("ERROR: Could not open the input file (No such file or directory)", 2)
        with self.assertLogs("provenance", level="WARNING") as logs:
            self.assertFalse(provenance._verify_track_fingerprint(self.root, self.track_id, TRACK, "AQAA"))
        self.assertIn("fpcalc exited with status 2: ERROR: Could not open the input file "
                      "(No such file or directory)", logs.records[0].getMessage())
        self.assertIsNone(logs.records[0].exc_info)


if __name__ == "__main__":
    unittest.main()
