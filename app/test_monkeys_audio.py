# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Monkey's Audio (.ape) in the library: scanned, its APEv2 tags read
through ffprobe (tinytag has no reader for it), always lossless, so a
device set to MP3 gets it transcoded.

testdata/harbour.ape is a 1-second 440 Hz tone, made with the `mac` encoder
from the Monkey's Audio 13.51 SDK (MAC_1351_SDK.zip from the official site,
SHA-256 0b00d993181bf75be0c279e9532c038680ad70b737f8ca19c5825762ef1b1705;
the site publishes no checksum, so this one records what was used):

    mac in.wav harbour.ape -c2000 -t 'Artist=Alice Ray|Album=Lanterns|Title=Harbour|Track=2'

No build, test or image runs `mac`: the file is read here, with ffprobe and
ffmpeg where they are installed, and with recorded ffprobe answers where
they aren't.

    python3 -m unittest test_monkeys_audio -v      # from app/
"""
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import covers
import device_store
import scanner
import transcode

FIXTURE = Path(__file__).resolve().parent / "testdata" / "harbour.ape"

# ffprobe 7.1 (the server image's) -show_format -of json on the fixture.
FIXTURE_FORMAT = {
    "format_name": "ape", "duration": "1.000000", "bit_rate": "104368",
    "tags": {"Track": "2", "Title": "Harbour", "Album": "Lanterns", "Artist": "Alice Ray"},
}

needs_ffmpeg = unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                                   "needs ffmpeg and ffprobe")


def _probe_answer(fmt: dict, returncode: int = 0):
    return subprocess.CompletedProcess(args=[], returncode=returncode,
                                       stdout=json.dumps({"format": fmt}).encode(), stderr=b"")


def _without_tag(data: bytes) -> bytes:
    """The fixture's audio: everything before its APEv2 tag. `mac` writes
    the tag at the end, items then a 32-byte footer whose size field counts
    the items and the footer."""
    footer = data[-32:]
    assert footer[:8] == b"APETAGEX"
    size = struct.unpack("<I", footer[12:16])[0]
    return data[:len(data) - size]


def _ape_tag(items) -> bytes:
    """An APEv2 tag (header, items, footer): (key, value, binary) per item."""
    body = b""
    for key, value, binary in items:
        body += struct.pack("<II", len(value), 2 if binary else 0) + key.encode() + b"\0" + value

    def frame(flags):
        return b"APETAGEX" + struct.pack("<IIII", 2000, len(body) + 32, len(items), flags) + b"\0" * 8
    return frame(0xA0000000) + body + frame(0x80000000)


class MonkeysAudioTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="trobar-test-ape-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.album = self.root / "Alice Ray" / "Lanterns"
        self.album.mkdir(parents=True)

    def _copy(self, name: str = "02 - Harbour.ape", data: bytes | None = None) -> Path:
        path = self.album / name
        path.write_bytes(FIXTURE.read_bytes() if data is None else data)
        return path

    def test_an_ape_file_is_scanned(self):
        self._copy()
        self._copy("02 - Harbour.APE")
        found = sorted(p.name for p in scanner._iter_audio_files(self.root))
        self.assertEqual(found, ["02 - Harbour.APE", "02 - Harbour.ape"])

    def test_its_apev2_tags_are_read_through_ffprobe(self):
        path = self._copy()
        with mock.patch.object(scanner.subprocess, "run", return_value=_probe_answer(FIXTURE_FORMAT)) as run:
            tags = scanner._read_tags(path)
        self.assertEqual(run.call_args.args[0],
                         ["ffprobe", "-v", "error", "-show_format", "-of", "json", str(path)])
        self.assertEqual(
            {k: tags[k] for k in ("artist", "album", "title", "track_no", "duration", "lossless", "from_folder")},
            {"artist": "Alice Ray", "album": "Lanterns", "title": "Harbour", "track_no": 2,
             "duration": 1.0, "lossless": 1, "from_folder": False})

    def test_without_ffprobe_the_folder_names_it(self):
        path = self._copy()
        with mock.patch.object(scanner.subprocess, "run", side_effect=OSError("no ffprobe")):
            tags = scanner._read_tags(path)
        self.assertEqual((tags["artist"], tags["album"], tags["title"], tags["from_folder"]),
                         ("Alice Ray", "Lanterns", "02 - Harbour", True))

    def test_always_lossless(self):
        # Monkey's Audio has no lossy mode, so the extension is enough.
        for name, data in {"the fixture": None, "unreadable": b"not ape"}.items():
            with self.subTest(name):
                self.assertEqual(scanner._lossless(self._copy(f"{name}.ape", data), None), 1)

    def test_a_device_set_to_mp3_gets_it_transcoded(self):
        for lossless in (1, None):  # None: a library from before the column
            with self.subTest(lossless=lossless):
                conn = sqlite3.connect(":memory:")
                conn.row_factory = sqlite3.Row
                row = conn.execute("SELECT ? AS relative_path, ? AS lossless",
                                   ("Alice Ray/Lanterns/02 - Harbour.ape", lossless)).fetchone()
                conn.close()
                self.assertTrue(device_store.wants_transcode(row, "mp3_320"))
                self.assertFalse(device_store.wants_transcode(row, None))

    def test_its_cover_is_copied_out_by_ffmpeg(self):
        path = self._copy()
        png = b"\x89PNG\r\n\x1a\n" + b"pixels"
        answer = subprocess.CompletedProcess(args=[], returncode=0, stdout=png, stderr=b"")
        with mock.patch.object(covers.subprocess, "run", return_value=answer) as run:
            self.assertEqual(covers.extract_cover(path), (png, "image/png"))
        self.assertEqual(run.call_args.args[0][:5], ["ffmpeg", "-v", "error", "-i", str(path)])

    @needs_ffmpeg
    def test_the_real_fixture(self):
        tags = scanner._read_tags(self._copy())
        self.assertEqual((tags["artist"], tags["album"], tags["title"], tags["track_no"],
                          tags["lossless"], tags["from_folder"]),
                         ("Alice Ray", "Lanterns", "Harbour", 2, 1, False))
        self.assertAlmostEqual(tags["duration"], 1.0, places=1)

    @needs_ffmpeg
    def test_a_real_ape_cover(self):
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
        # On success the caller removes both files (iter_file does in the app).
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
        self.assertEqual({k: probe["format"]["tags"].get(k) for k in ("artist", "album", "title", "track")},
                         {"artist": "Alice Ray", "album": "Lanterns", "title": "Harbour", "track": "2"})


if __name__ == "__main__":
    unittest.main()
