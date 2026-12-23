# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What the fingerprint pass keeps for the health page (#847): fpcalc's
reason for a failure, when the failures began and the last try, and the
damage behind a fingerprint kept from a damaged file. All of it goes when
the file reads again.

Runs on the fake fpcalc, ffmpeg and ffprobe of test_fpcalc_recovery.

    python3 -m unittest test_fp_health -v      # from app/
"""
import os
import time
import unittest
from unittest import mock

import db
import provenance
import test_fpcalc_recovery as recovery

TRACK = recovery.TRACK
DAMAGED = recovery.DAMAGED
NO_AUDIO_YET = recovery.NO_AUDIO_YET


class _Health(recovery._FakeTools):

    def detail(self) -> dict:
        conn = db.get_conn()
        try:
            return dict(conn.execute(
                "SELECT fingerprint, fingerprint_failed_at, fingerprint_failed_first_at, "
                "fingerprint_failed_reason, fingerprint_damage, fingerprint_damaged_at "
                "FROM tracks WHERE id = ?", (self.track_id,)).fetchone())
        finally:
            conn.close()

    def set_times(self, **cols) -> None:
        conn = db.get_conn()
        try:
            conn.execute("UPDATE tracks SET " + ", ".join(f"{k} = ?" for k in cols) + " WHERE id = ?",
                         (*cols.values(), self.track_id))
            conn.commit()
        finally:
            conn.close()

    def compute(self) -> bool:
        with self.assertLogs("provenance", level="WARNING"):
            return provenance._compute_one(self.root, self.track_id, TRACK)


class FailureDetailTests(_Health):

    def test_a_failure_keeps_fpcalcs_reason_without_its_error_prefix(self):
        self.tools(file_status=2, file_err="ERROR: Empty fingerprint")
        self.assertFalse(self.compute())
        row = self.detail()
        self.assertEqual(row["fingerprint_failed_reason"], "Empty fingerprint")
        self.assertEqual(row["fingerprint_failed_first_at"], row["fingerprint_failed_at"])

    def test_a_later_failure_keeps_the_first_try_and_moves_the_last(self):
        self.tools(file_status=2, file_err="ERROR: Could not open the input file (Permission denied)")
        self.assertFalse(self.compute())
        self.set_times(fingerprint_failed_first_at="2026-01-01 00:00:00",
                       fingerprint_failed_at="2026-01-01 00:00:00")
        self.tools(file_status=2, file_err="ERROR: Empty fingerprint")
        self.assertFalse(self.compute())
        row = self.detail()
        self.assertEqual(row["fingerprint_failed_first_at"], "2026-01-01 00:00:00")
        self.assertGreater(row["fingerprint_failed_at"], "2026-01-01 00:00:00")
        self.assertEqual(row["fingerprint_failed_reason"], "Empty fingerprint", "the last reason")

    def test_a_failure_with_no_reason_from_fpcalc_keeps_none(self):
        with mock.patch.object(provenance.acoustid, "fingerprint_file", side_effect=OSError("gone")), \
             self.assertLogs("provenance", level="WARNING"):
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
        row = self.detail()
        self.assertIsNone(row["fingerprint_failed_reason"])
        self.assertIsNotNone(row["fingerprint_failed_first_at"])

    def test_a_file_that_reads_again_drops_its_failure(self):
        self.tools(file_status=2, file_err="ERROR: Could not open the input file (Input/output error)")
        self.assertFalse(self.compute())
        self.tools(file_status=0, file_out="DURATION=30\nFINGERPRINT=AQAAclean")
        self.assertTrue(provenance._compute_one(self.root, self.track_id, TRACK))
        row = self.detail()
        self.assertEqual(row["fingerprint"], "AQAAclean")
        self.assertEqual([row[k] for k in ("fingerprint_failed_at", "fingerprint_failed_first_at",
                                           "fingerprint_failed_reason", "fingerprint_damage",
                                           "fingerprint_damaged_at")], [None] * 5)


class DamageTests(_Health):

    def test_a_fingerprint_from_before_the_damage_records_the_damage(self):
        self.tools(file_status=3, file_err=DAMAGED, file_out="DURATION=54\nFINGERPRINT=AQAAbefore")
        self.assertTrue(self.compute())
        row = self.detail()
        self.assertEqual(row["fingerprint_damage"],
                         "Error decoding the audio source (Invalid data found when processing input)")
        self.assertIsNotNone(row["fingerprint_damaged_at"])
        self.assertIsNone(row["fingerprint_failed_reason"])

    def test_a_fingerprint_from_ffmpegs_decode_is_not_damage(self):
        # The whole file decodes; only its first frame header is off.
        self.tools(file_status=2, file_err=NO_AUDIO_YET)
        self.assertTrue(self.compute())
        row = self.detail()
        self.assertEqual(row["fingerprint"], "AQAAdecoded")
        self.assertIsNone(row["fingerprint_damage"])
        self.assertIsNone(row["fingerprint_damaged_at"])

    def test_a_clean_fingerprint_records_no_damage(self):
        self.assertTrue(provenance._compute_one(self.root, self.track_id, TRACK))
        self.assertIsNone(self.detail()["fingerprint_damage"])


class ReasonKindTests(unittest.TestCase):

    def test_each_measured_reason_has_its_kind(self):
        for reason, kind in (
                ("Not enough audio data", "no_audio"),
                ("Empty fingerprint", "too_short"),
                ("Could not find any audio stream in the file (Stream not found)", "not_audio"),
                ("Could not open the input file (Permission denied)", "cant_open"),
                ("Error decoding the audio source (Invalid data found when processing input)", "damaged"),
                ("Something fpcalc has never said", "other"),
                (None, "other")):
            with self.subTest(reason=reason):
                self.assertEqual(provenance.reason_kind(reason), kind)


class DecoderReapedTests(recovery._FakeTools):
    """When fpcalc reading ffmpeg's decode times out, ffmpeg is killed and
    waited for: no decoder left running, and no zombie."""

    def test_the_decoder_is_gone_after_fpcalc_times_out(self):
        self.tools(file_status=2, file_err=NO_AUDIO_YET)
        pid_file = self.bin / "ffmpeg.pid"
        # It keeps the pipe open, so fpcalc reading it never finishes.
        self._script("ffmpeg", f"echo $$ > '{pid_file}'\nexec sleep 30\n")
        started = time.monotonic()
        with mock.patch.object(provenance, "_REASON_TIMEOUT", 0.5), \
             self.assertLogs("provenance", level="WARNING"):
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
        self.assertLess(time.monotonic() - started, 10, "it waited for the decoder to end by itself")
        pid = int(pid_file.read_text())
        deadline = time.monotonic() + 2
        while True:
            try:
                os.kill(pid, 0)  # a zombie still answers this
            except ProcessLookupError:
                break
            if time.monotonic() > deadline:
                self.fail(f"the decoder (pid {pid}) is still there")
            time.sleep(0.05)


if __name__ == "__main__":
    unittest.main()
