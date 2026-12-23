# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Musepack (.mpc, .mp+) in the library: scanned, its APEv2 tags read
through ffprobe (tinytag has no reader for it), its duration read from its
own stream header when ffprobe gives none, and, being lossy and read by few
players, transcoded for a device set to MP3 at no more than its own bitrate.

testdata/harbour.mpc is a 1-second 440 Hz tone in SV8, made with `mpcenc`
from the official Linux build (musepack_linux_2009_02_28.tar.gz, MD5
fbffccd3024356886a855b4983527bdb as published), run once with no network:

    mpcenc --artist "Alice Ray" --album "Lanterns" --tag "Title=Harbour" \\
        --tag "Track=2" in.wav harbour.mpc

No build, test or image runs `mpcenc`: the file is read here, with ffprobe
and ffmpeg where they are installed, and with recorded ffprobe answers where
they aren't.

    python3 -m unittest test_musepack -v      # from app/
"""
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import covers
import device_store
import scanner
import transcode
from test_monkeys_audio import _ape_tag, _without_tag

FIXTURE = Path(__file__).resolve().parent / "testdata" / "harbour.mpc"

# ffprobe 7.1 (the server image's) -show_format -of json on the fixture:
# no duration, for an SV8 file.
FIXTURE_FORMAT = {
    "format_name": "mpc8",
    "tags": {"Track": "2", "Title": "Harbour", "Album": "Lanterns", "Artist": "Alice Ray"},
}

needs_ffmpeg = unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                                   "needs ffmpeg and ffprobe")


class _TimedOut(Exception):
    pass


def _within(seconds: float, call):
    """call(), failed instead of left hanging when it runs past seconds."""
    def stop(signum, frame):
        raise _TimedOut(f"still running after {seconds} s")
    previous = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return call()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _probe_answer(fmt: dict):
    return subprocess.CompletedProcess(args=[], returncode=0,
                                       stdout=json.dumps({"format": fmt}).encode(), stderr=b"")


def _varint(n: int) -> bytes:
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def _sv8(samples: int, silence: int = 0, rate_index: int = 0) -> bytes:
    """An SV8 file's start: the magic and a stream header, nothing playable."""
    payload = b"\0" * 4 + b"\x08" + _varint(samples) + _varint(silence) + bytes([rate_index << 5 | 0x1B, 0x1B])
    return b"MPCK" + b"SH" + _varint(len(payload) + 3) + payload + b"SE\x03"


class MusepackTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="trobar-test-mpc-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.album = self.root / "Alice Ray" / "Lanterns"
        self.album.mkdir(parents=True)

    def _copy(self, name: str = "02 - Harbour.mpc", data: bytes | None = None) -> Path:
        path = self.album / name
        path.write_bytes(FIXTURE.read_bytes() if data is None else data)
        return path

    def _row(self, relative_path: str, size: int | None, duration: float | None):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT ? AS relative_path, 0 AS lossless, ? AS size, ? AS duration",
                           (relative_path, size, duration)).fetchone()
        conn.close()
        return row

    def test_mpc_and_mp_plus_files_are_scanned(self):
        for name in ("02 - Harbour.mpc", "03 - Tide.MPC", "04 - Quay.mp+"):
            self._copy(name)
        found = sorted(p.name for p in scanner._iter_audio_files(self.root))
        self.assertEqual(found, ["02 - Harbour.mpc", "03 - Tide.MPC", "04 - Quay.mp+"])

    def test_its_tags_come_from_ffprobe_and_its_duration_from_its_header(self):
        path = self._copy()
        with mock.patch.object(scanner.subprocess, "run", return_value=_probe_answer(FIXTURE_FORMAT)) as run:
            tags = scanner._read_tags(path)
        self.assertEqual(run.call_args.args[0],
                         ["ffprobe", "-v", "error", "-show_format", "-of", "json", str(path)])
        self.assertEqual(
            {k: tags[k] for k in ("artist", "album", "title", "track_no", "duration", "lossless", "from_folder")},
            {"artist": "Alice Ray", "album": "Lanterns", "title": "Harbour", "track_no": 2,
             "duration": 1.0, "lossless": 0, "from_folder": False})

    def test_a_zero_duration_from_ffprobe_falls_back_to_the_header(self):
        for given in ("0", "0.000000"):
            with self.subTest(given), mock.patch.object(
                    scanner.subprocess, "run", return_value=_probe_answer({**FIXTURE_FORMAT, "duration": given})):
                self.assertEqual(scanner._read_tags(self._copy())["duration"], 1.0)

    def test_ffprobes_duration_wins_when_it_gives_one(self):
        path = self._copy()
        with mock.patch.object(scanner.subprocess, "run",
                               return_value=_probe_answer({**FIXTURE_FORMAT, "duration": "2.500000"})):
            self.assertEqual(scanner._read_tags(path)["duration"], 2.5)

    def test_the_header_gives_the_duration(self):
        cases = {
            "the fixture": (FIXTURE.read_bytes(), 1.0),
            "silence at the start is not counted": (_sv8(48000 + 1152, silence=1152, rate_index=1), 1.0),
            "a 32 kHz file": (_sv8(32000 * 200, rate_index=3), 200.0),
            "after an ID3v2 tag": (b"ID3" + b"\0" * 300 + _sv8(44100 * 3), 3.0),
        }
        for name, (data, seconds) in cases.items():
            with self.subTest(name):
                duration = scanner._musepack_duration(self._copy("t.mpc", data))
                assert duration is not None
                self.assertAlmostEqual(duration, seconds)

    def test_no_duration_rather_than_a_wrong_one(self):
        cases = {
            "an SV7 file": b"MP+\x17" + b"\0" * 60,
            "not Musepack": b"not mpc" * 10,
            "a header cut short": _sv8(44100)[:12],
            "an unknown sample rate": _sv8(44100, rate_index=5),
            "no samples": _sv8(0),
            "no stream header": b"MPCKSE\x03",
            "empty": b"",
            # A size counts the key and itself, so it is at least 3; a 0
            # would leave the search on the same packet for good.
            "a packet of size 0": b"MPCK" + b"XX\x00" + b"\0" * 64,
            "a packet of size 2": b"MPCK" + b"XX\x02" + b"\0" * 64,
        }
        for name, data in cases.items():
            with self.subTest(name):
                path = self._copy("t.mpc", data)
                self.assertIsNone(_within(5, lambda: scanner._musepack_duration(path)))
        self.assertIsNone(scanner._musepack_duration(self.album / "missing.mpc"))

    def test_without_ffprobe_the_folder_names_it(self):
        path = self._copy()
        with mock.patch.object(scanner.subprocess, "run", side_effect=OSError("no ffprobe")):
            tags = scanner._read_tags(path)
        self.assertEqual((tags["artist"], tags["album"], tags["title"], tags["from_folder"]),
                         ("Alice Ray", "Lanterns", "02 - Harbour", True))

    def test_a_device_set_to_mp3_gets_it_at_no_more_than_its_own_bitrate(self):
        for ext in ("mpc", "mp+"):
            with self.subTest(ext):
                # 160 kbit/s over 200 s: 4,000,000 bytes.
                row = self._row(f"Alice Ray/Lanterns/02 - Harbour.{ext}", 4_000_000, 200.0)
                self.assertTrue(device_store.wants_transcode(row, "mp3_320"))
                self.assertFalse(device_store.wants_transcode(row, None))
                self.assertEqual(device_store.transcode_kbps(row, "mp3_320"), 160)
                self.assertEqual(device_store.transcode_kbps(row, "mp3_128"), 128)

    def test_its_cover_is_copied_out_by_ffmpeg(self):
        png = b"\x89PNG\r\n\x1a\n" + b"pixels"
        answer = subprocess.CompletedProcess(args=[], returncode=0, stdout=png, stderr=b"")
        for name in ("02 - Harbour.mpc", "04 - Quay.mp+"):
            with self.subTest(name), mock.patch.object(covers.subprocess, "run", return_value=answer) as run:
                path = self._copy(name)
                self.assertEqual(covers.extract_cover(path), (png, "image/png"))
                self.assertEqual(run.call_args.args[0][:5], ["ffmpeg", "-v", "error", "-i", str(path)])

    @needs_ffmpeg
    def test_the_real_fixture(self):
        tags = scanner._read_tags(self._copy())
        self.assertEqual((tags["artist"], tags["album"], tags["title"], tags["track_no"],
                          tags["lossless"], tags["from_folder"]),
                         ("Alice Ray", "Lanterns", "Harbour", 2, 0, False))
        self.assertAlmostEqual(tags["duration"], 1.0, places=1)

    @needs_ffmpeg
    def test_a_real_mpc_cover(self):
        jpeg = self.root / "c.jpg"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=32x32",
                        "-frames:v", "1", str(jpeg)], check=True)
        picture = jpeg.read_bytes()
        path = self._copy(data=_without_tag(FIXTURE.read_bytes()) + _ape_tag(
            [("Title", b"Harbour", False), ("Cover Art (Front)", b"cover.jpg\0" + picture, True)]))
        self.assertEqual(covers.extract_cover(path), (picture, "image/jpeg"))
        self.assertEqual(scanner._read_tags(path)["title"], "Harbour")

    @needs_ffmpeg
    def test_the_real_fixture_becomes_an_mp3_with_its_tags(self):
        proc, out_path, err_path = transcode.start(self._copy(), "mp3_128", 0, out_dir=self.root)

        def remove_both():
            for p in (out_path, err_path):
                if os.path.exists(p):
                    os.remove(p)
        self.addCleanup(remove_both)
        self.assertTrue(transcode.wait_for(proc, out_path, err_path))
        probe = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", out_path],
            capture_output=True, check=True).stdout)
        self.assertEqual(probe["streams"][0]["codec_name"], "mp3")
        self.assertAlmostEqual(float(probe["format"]["duration"]), 1.0, delta=0.1)
        self.assertEqual({k: probe["format"]["tags"].get(k) for k in ("artist", "album", "title", "track")},
                         {"artist": "Alice Ray", "album": "Lanterns", "title": "Harbour", "track": "2"})


if __name__ == "__main__":
    unittest.main()
