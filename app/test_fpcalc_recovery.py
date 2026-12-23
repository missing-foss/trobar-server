# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A file fpcalc gives up on, but which plays, still gets a fingerprint.

fpcalc stops at the first frame it can't decode. With status 3 (damage
partway through) it has already printed a fingerprint of the audio before
the damage, which pyacoustid throws away; with "Not enough audio data"
(status 2) the very first frame was bad and ffmpeg, which skips it, decodes
the rest. Both are kept now (#847).

The first classes stand fake fpcalc, ffmpeg and ffprobe in, so every branch
runs without audio tools. The last one builds damaged FLACs with the real
ffmpeg and runs the real fpcalc on them; it is skipped where they are
missing.

    python3 -m unittest test_fpcalc_recovery -v      # from app/
"""
import os
import random
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import acoustid
import db
import provenance

TRACK = "Alice Ray/Lanterns/01 - Harbour.flac"
NO_AUDIO_YET = "ERROR: Not enough audio data"
DAMAGED = "ERROR: Error decoding the audio source (Invalid data found when processing input)"


class _Library(unittest.TestCase):
    """One track in a fresh database, its file under `self.root`."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-fpcalc-recovery-"))
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self._saved = (db.DATA_DIR, db.DB_PATH)
        db.DATA_DIR = self._tmp
        db.DB_PATH = self._tmp / "music-sync.db"
        self.addCleanup(self._restore)
        db.init_db()
        self.root = self._tmp / "music"
        (self.root / TRACK).parent.mkdir(parents=True)
        (self.root / TRACK).write_bytes(b"fLaC")
        conn = db.get_conn()
        try:
            conn.execute(
                "INSERT INTO tracks (relative_path, artist, album, title, size, mtime) "
                "VALUES (?, 'Alice Ray', 'Lanterns', 'Harbour', 1, 0.0)", (TRACK,))
            conn.commit()
            self.track_id = conn.execute("SELECT id FROM tracks").fetchone()["id"]
        finally:
            conn.close()

    def _restore(self):
        db.DATA_DIR, db.DB_PATH = self._saved

    def _row(self):
        conn = db.get_conn()
        try:
            return dict(conn.execute(
                "SELECT fingerprint, duration, fingerprint_failed_at, fingerprint_failed_content "
                "FROM tracks WHERE id = ?", (self.track_id,)).fetchone())
        finally:
            conn.close()


class _FakeTools(_Library):
    """Fake fpcalc, ffmpeg and ffprobe. Each logs its arguments, one run per
    line, to <name>.log."""

    def setUp(self):
        super().setUp()
        self.bin = self._tmp / "bin"
        self.bin.mkdir()
        patcher = mock.patch.dict(os.environ, {
            "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
            acoustid.FPCALC_ENVVAR: str(self.bin / "fpcalc"),
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tools(file_status=0, file_out="DURATION=30\nFINGERPRINT=AQAAclean")

    def _script(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\necho \"$*\" >> '{self.bin / name}.log'\n{body}")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def tools(self, *, file_status: int, file_err: str = "", file_out: str = "",
              pipe_status: int = 0, pipe_out: str = "DURATION=0\nFINGERPRINT=AQAAdecoded",
              probe_out: str = "172.5", ffmpeg_status: int = 0) -> None:
        """fpcalc answers a file with `file_*` and the pipe ("-") with
        `pipe_*`; ffmpeg writes a little PCM; ffprobe prints `probe_out`."""
        def say(out, err, status):
            return (f"printf '%s\\n' '{out}'\n" if out else "") \
                + (f"printf '%s\\n' '{err}' >&2\n" if err else "") + f"exit {status}\n"
        self._script("fpcalc", (
            'last=""; for a in "$@"; do last="$a"; done\n'
            'if [ "$last" = "-" ]; then cat > /dev/null\n'
            + say(pipe_out, "", pipe_status) + "fi\n"
            + say(file_out, file_err, file_status)))
        self._script("ffmpeg", f"printf 'pcm'\nexit {ffmpeg_status}\n")
        self._script("ffprobe", f"printf '%s\\n' '{probe_out}'\n")

    def runs(self, name: str) -> list[str]:
        log = self.bin / f"{name}.log"
        return log.read_text().splitlines() if log.exists() else []


class DamagedPartwayTests(_FakeTools):
    """Status 3 with a FINGERPRINT line: the audio before the damage."""

    def test_the_fingerprint_fpcalc_printed_is_kept(self):
        self.tools(file_status=3, file_err=DAMAGED, file_out="DURATION=54\nFINGERPRINT=AQAAbefore")
        with self.assertLogs("provenance", level="WARNING") as logs:
            self.assertTrue(provenance._compute_one(self.root, self.track_id, TRACK))
        row = self._row()
        self.assertEqual(row["fingerprint"], "AQAAbefore")
        self.assertEqual(row["duration"], 54.0)
        self.assertIsNone(row["fingerprint_failed_at"])
        self.assertEqual([r.getMessage() for r in logs.records],
                         [f"fingerprinted {TRACK} from the audio before the damage: fpcalc {DAMAGED}"])
        self.assertEqual(self.runs("ffmpeg"), [], "no decode needed when fpcalc printed one")

    def test_status_3_without_a_fingerprint_still_fails_on_its_content(self):
        self.tools(file_status=3, file_err=DAMAGED)
        with self.assertLogs("provenance", level="WARNING"):
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
        row = self._row()
        self.assertIsNone(row["fingerprint"])
        self.assertEqual(row["fingerprint_failed_content"], 1)

    def test_another_status_with_a_fingerprint_line_is_not_trusted(self):
        # Only status 3 was measured to print the audio before the damage.
        self.tools(file_status=2, file_err="ERROR: Empty fingerprint", file_out="FINGERPRINT=AQAAodd")
        with self.assertLogs("provenance", level="WARNING"):
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
        self.assertIsNone(self._row()["fingerprint"])


class BadFirstFrameTests(_FakeTools):
    """"Not enough audio data": fingerprinted from ffmpeg's decode."""

    def test_ffmpegs_decode_is_fingerprinted(self):
        self.tools(file_status=2, file_err=NO_AUDIO_YET)
        with self.assertLogs("provenance", level="WARNING") as logs:
            self.assertTrue(provenance._compute_one(self.root, self.track_id, TRACK))
        row = self._row()
        self.assertEqual(row["fingerprint"], "AQAAdecoded")
        self.assertEqual(row["duration"], 172.5, "the duration comes from ffprobe, not the pipe's 0")
        self.assertIsNone(row["fingerprint_failed_at"])
        self.assertEqual([r.getMessage() for r in logs.records],
                         [f"fingerprinted {TRACK} from ffmpeg's decode: fpcalc {NO_AUDIO_YET}"])

    def test_the_decode_reads_what_fpcalc_reads_from_a_file(self):
        self.tools(file_status=2, file_err=NO_AUDIO_YET)
        with self.assertLogs("provenance", level="WARNING"):
            provenance._compute_one(self.root, self.track_id, TRACK)
        length = str(acoustid.MAX_AUDIO_LENGTH)
        self.assertEqual(self.runs("ffmpeg"), [
            f"-nostdin -v quiet -i {self.root / TRACK} -t {length} -f s16le -ar 44100 -ac 2 -"])
        self.assertEqual(self.runs("fpcalc")[-1],
                         f"-length {length} -format s16le -rate 44100 -channels 2 -")

    def test_no_duration_from_ffprobe_leaves_the_duration_empty(self):
        self.tools(file_status=2, file_err=NO_AUDIO_YET, probe_out="N/A")
        with self.assertLogs("provenance", level="WARNING"):
            self.assertTrue(provenance._compute_one(self.root, self.track_id, TRACK))
        self.assertIsNone(self._row()["duration"])

    def test_when_the_decode_gives_nothing_either_it_fails_on_its_content_once(self):
        self.tools(file_status=2, file_err=NO_AUDIO_YET, pipe_status=2, pipe_out="")
        with self.assertLogs("provenance", level="WARNING") as logs:
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
        self.assertEqual([r.getMessage() for r in logs.records],
                         [f"fingerprinting failed for {TRACK}: fpcalc exited with status 2: {NO_AUDIO_YET}"])
        row = self._row()
        self.assertIsNone(row["fingerprint"])
        self.assertIsNotNone(row["fingerprint_failed_at"])
        self.assertEqual(row["fingerprint_failed_content"], 1,
                         "it waits for the file to change instead of failing every pass")
        # pyacoustid's run, the one asking why, the pipe: no more.
        self.assertEqual(len(self.runs("fpcalc")), 3)

    def test_a_decode_that_hangs_gives_up(self):
        self.tools(file_status=2, file_err=NO_AUDIO_YET)
        self._script("ffmpeg", "sleep 5\n")
        with mock.patch.object(provenance, "_REASON_TIMEOUT", 0.3), \
             self.assertLogs("provenance", level="WARNING"):
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
        self.assertIsNone(self._row()["fingerprint"])

    def test_other_reasons_are_not_decoded(self):
        for reason in ("ERROR: Empty fingerprint",
                       "ERROR: Could not find any audio stream in the file (Stream not found)",
                       "ERROR: Could not open the input file (Permission denied)"):
            with self.subTest(reason=reason):
                self.tools(file_status=2, file_err=reason)
                with self.assertLogs("provenance", level="WARNING"):
                    self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
                self.assertEqual(self.runs("ffmpeg"), [])

    def test_reverification_makes_the_fingerprint_the_same_way(self):
        self.tools(file_status=2, file_err=NO_AUDIO_YET)
        with self.assertLogs("provenance", level="WARNING"):
            self.assertTrue(provenance._verify_track_fingerprint(
                self.root, self.track_id, TRACK, "AQAAdecoded"))


class FailsOnceTests(_FakeTools):
    """A read that fails once (the 12-13 scan) and works at the next pass."""

    def test_a_failure_not_about_the_content_reads_at_the_next_pass(self):
        self.tools(file_status=2, file_err="ERROR: Could not open the input file (Input/output error)")
        with self.assertLogs("provenance", level="WARNING"):
            self.assertFalse(provenance._compute_one(self.root, self.track_id, TRACK))
        self.assertEqual(self._row()["fingerprint_failed_content"], 0, "tried again next pass")
        self.assertEqual([r["id"] for r in provenance._library_track_rows()], [self.track_id])

        self.tools(file_status=0, file_out="DURATION=30\nFINGERPRINT=AQAAclean")
        self.assertTrue(provenance._compute_one(self.root, self.track_id, TRACK))
        row = self._row()
        self.assertEqual(row["fingerprint"], "AQAAclean")
        self.assertIsNone(row["fingerprint_failed_at"], "no longer counted as failing")


_TOOLS = all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "fpcalc"))


@unittest.skipUnless(_TOOLS, "real-file fpcalc recovery: needs ffmpeg, ffprobe and fpcalc")
class RealFileTests(_Library):
    """Damaged FLACs built with ffmpeg, fingerprinted by the real fpcalc."""

    _dir: Path
    clean: Path
    bad_header: Path
    damaged: Path

    @classmethod
    def setUpClass(cls):
        cls._dir = Path(tempfile.mkdtemp(prefix="trobar-test-fpcalc-flac-"))
        cls.clean = cls._dir / "clean.flac"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-y",
             "-f", "lavfi", "-i", "sine=f=440:d=40", "-f", "lavfi", "-i", "anoisesrc=d=40:a=0.2:seed=847",
             "-f", "lavfi", "-i", "sine=f=660:d=40",
             "-filter_complex", "[0][1][2]amix=inputs=3,volume=2,aformat=channel_layouts=stereo",
             "-ar", "44100", "-c:a", "flac", str(cls.clean)], check=True)
        data = cls.clean.read_bytes()
        first = cls._first_frame(data)
        assert data[first:first + 2] == b"\xff\xf8", "the walk must land on a frame"
        bad_header = bytearray(data)
        bad_header[first] = 0  # the first frame's sync code
        cls.bad_header = cls._dir / "bad-header.flac"
        cls.bad_header.write_bytes(bad_header)
        mid = bytearray(data)
        middle = len(data) // 2
        noise = random.Random(847)
        mid[middle:middle + 65536] = bytes(noise.getrandbits(8) for _ in range(65536))
        cls.damaged = cls._dir / "damaged.flac"
        cls.damaged.write_bytes(mid)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._dir, ignore_errors=True)

    @staticmethod
    def _first_frame(data: bytes) -> int:
        """Offset of the first audio frame: past "fLaC" and every metadata block."""
        at = 4
        while True:
            last = data[at] & 0x80
            at += 4 + int.from_bytes(data[at + 1:at + 4], "big")
            if last:
                return at

    def _status(self, path: Path) -> int:
        return subprocess.run(["fpcalc", "-length", str(acoustid.MAX_AUDIO_LENGTH), str(path)],
                              capture_output=True).returncode

    def _compute(self, source: Path):
        shutil.copyfile(source, self.root / TRACK)
        with self.assertLogs("provenance", level="WARNING") as logs:
            ok = provenance._compute_one(self.root, self.track_id, TRACK)
        return ok, [r.getMessage() for r in logs.records]

    def test_the_fixtures_fail_in_fpcalc_the_two_ways(self):
        # Guards the fixtures: were they to fingerprint cleanly, the tests
        # below would pass without the recovery.
        self.assertEqual(self._status(self.clean), 0)
        self.assertEqual(self._status(self.bad_header), 2)
        self.assertEqual(self._status(self.damaged), 3)

    def test_a_bad_first_frame_header_is_fingerprinted(self):
        ok, logs = self._compute(self.bad_header)
        self.assertTrue(ok, logs)
        self.assertIn("from ffmpeg's decode", logs[0])
        row = self._row()
        self.assertTrue(row["fingerprint"])
        self.assertAlmostEqual(row["duration"], 40.0, places=1)
        self.assertTrue(provenance._verify_track_fingerprint(
            self.root, self.track_id, TRACK, row["fingerprint"]))

    def test_damage_partway_keeps_the_audio_before_it(self):
        ok, logs = self._compute(self.damaged)
        self.assertTrue(ok, logs)
        self.assertIn("from the audio before the damage", logs[0])
        row = self._row()
        self.assertTrue(row["fingerprint"])
        self.assertTrue(provenance._verify_track_fingerprint(
            self.root, self.track_id, TRACK, row["fingerprint"]))


if __name__ == "__main__":
    unittest.main()
