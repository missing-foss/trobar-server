# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""WavPack (.wv) in the library: scanned, its APEv2 tags read through
ffprobe (tinytag has no reader for it), and lossless unless it is hybrid.

The ffprobe answers are recorded from ffprobe 7.1 in the server image, on a
file tagged the way MusicBrainz Picard tags APEv2, so these tests run where
ffprobe isn't installed. The last test runs the real ffmpeg and ffprobe,
where they are.

    python3 -m unittest test_wavpack -v      # from app/
"""
import json
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import covers
import scanner

# ffprobe -show_format -of json on a .wv written with these APEv2 items.
PICARD_FORMAT = {
    "format_name": "wv", "duration": "1.000000",
    "tags": {
        "Artist": "Alice Ray", "Album Artist": "Various Artists", "Album": "Lanterns",
        "Title": "Harbour", "Track": "2/12", "Disc": "1/2", "Year": "2019-05-04",
        "ISRC": "XXA001900001",
        "MUSICBRAINZ_TRACKID": "00000000-0000-0000-0000-000000000001",
        "MUSICBRAINZ_ARTISTID": "00000000-0000-0000-0000-000000000002",
        "MUSICBRAINZ_ALBUMARTISTID": "89ad4ac3-39f7-470e-963a-56509c546377",
        "ORIGINALDATE": "1999-03-01", "encoder": "Lavf61.7.103",
    },
}


def _wavpack_block(flags: int) -> bytes:
    """A WavPack block header with no audio: enough for the hybrid check."""
    header = bytearray(32)
    header[0:4] = b"wvpk"
    header[4:8] = (24).to_bytes(4, "little")       # ckSize: the rest of the header
    header[8:10] = (0x410).to_bytes(2, "little")   # version
    header[24:28] = flags.to_bytes(4, "little")
    return bytes(header)


def _ape_tag(items) -> bytes:
    """An APEv2 tag (header, items, footer) as it sits at the end of a .wv
    file: (key, value, binary) per item."""
    body = b""
    for key, value, binary in items:
        body += struct.pack("<II", len(value), 2 if binary else 0) + key.encode() + b"\0" + value

    def frame(flags):
        return b"APETAGEX" + struct.pack("<IIII", 2000, len(body) + 32, len(items), flags) + b"\0" * 8
    return frame(0xA0000000) + body + frame(0x80000000)


def _probe_answer(fmt: dict, returncode: int = 0):
    return subprocess.CompletedProcess(args=[], returncode=returncode,
                                       stdout=json.dumps({"format": fmt}).encode(), stderr=b"")


class WavPackTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="trobar-test-wv-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.album = self.root / "Alice Ray" / "Lanterns"
        self.album.mkdir(parents=True)

    def _file(self, name: str, data: bytes) -> Path:
        path = self.album / name
        path.write_bytes(data)
        return path

    def test_a_wv_file_is_scanned_and_its_correction_file_is_not(self):
        self._file("02 - Harbour.wv", _wavpack_block(0))
        self._file("02 - Harbour.wvc", b"correction")
        found = sorted(p.name for p in scanner._iter_audio_files(self.root))
        self.assertEqual(found, ["02 - Harbour.wv"])

    def test_its_apev2_tags_are_read_through_ffprobe(self):
        path = self._file("02 - Harbour.wv", _wavpack_block(0))
        with mock.patch.object(scanner.subprocess, "run", return_value=_probe_answer(PICARD_FORMAT)) as run:
            tags = scanner._read_tags(path)
        self.assertEqual(run.call_args.args[0],
                         ["ffprobe", "-v", "error", "-show_format", "-of", "json", str(path)])
        self.assertEqual(
            {k: tags[k] for k in ("artist", "album_artist_tag", "album", "title", "track_no", "disc_no",
                                  "year", "reissue_year", "release_date", "isrc", "mbid", "artist_mbid",
                                  "album_artist_mbid", "duration", "lossless", "from_folder")},
            {"artist": "Alice Ray", "album_artist_tag": "Various Artists", "album": "Lanterns",
             "title": "Harbour", "track_no": 2, "disc_no": 1, "year": 1999, "reissue_year": 2019,
             "release_date": "1999-03-01", "isrc": "XXA001900001",
             "mbid": "00000000-0000-0000-0000-000000000001",
             "artist_mbid": "00000000-0000-0000-0000-000000000002",
             "album_artist_mbid": "89ad4ac3-39f7-470e-963a-56509c546377",
             "duration": 1.0, "lossless": 1, "from_folder": False})

    def test_without_ffprobe_the_folder_names_it(self):
        path = self._file("02 - Harbour.wv", _wavpack_block(0))
        for failure in (OSError("no ffprobe"), subprocess.TimeoutExpired("ffprobe", 30)):
            with self.subTest(failure=type(failure).__name__), \
                 mock.patch.object(scanner.subprocess, "run", side_effect=failure):
                tags = scanner._read_tags(path)
            self.assertEqual((tags["artist"], tags["album"], tags["title"], tags["from_folder"]),
                             ("Alice Ray", "Lanterns", "02 - Harbour", True))

    def test_an_ffprobe_that_fails_on_the_file_reads_as_no_tags(self):
        path = self._file("02 - Harbour.wv", b"not wavpack")
        # What it printed before failing is not trusted.
        with mock.patch.object(scanner.subprocess, "run", return_value=_probe_answer(PICARD_FORMAT, returncode=1)):
            tags = scanner._read_tags(path)
        self.assertTrue(tags["from_folder"])
        self.assertEqual(tags["lossless"], 0, "no WavPack header: not counted lossless")

    def test_lossless_unless_hybrid(self):
        cases = {"pure": (_wavpack_block(0), 1),
                 "hybrid": (_wavpack_block(scanner._WAVPACK_HYBRID_FLAG), 0),
                 "other flags only": (_wavpack_block(0x2 | 0x4 | 0x800), 1),
                 "pure, after a 100-byte tag": (b"\0" * 100 + _wavpack_block(0), 1),
                 "hybrid, after a 100-byte tag": (b"\0" * 100 + _wavpack_block(0x8), 0),
                 "no header": (b"RIFF" + b"\0" * 60, 0)}
        for name, (data, expected) in cases.items():
            with self.subTest(name):
                path = self._file(f"{name}.wv", data)
                self.assertEqual(scanner._lossless(path, None), expected)

    def test_its_cover_is_copied_out_by_ffmpeg(self):
        path = self._file("02 - Harbour.wv", _wavpack_block(0))
        png = b"\x89PNG\r\n\x1a\n" + b"pixels"
        answer = subprocess.CompletedProcess(args=[], returncode=0, stdout=png, stderr=b"")
        with mock.patch.object(covers.subprocess, "run", return_value=answer) as run:
            self.assertEqual(covers.extract_cover(path), (png, "image/png"))
        self.assertEqual(run.call_args.args[0],
                         ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy",
                          "-f", "image2pipe", "-"])
        self.assertIn("timeout", run.call_args.kwargs)

    def test_no_cover_or_no_ffmpeg_is_none(self):
        path = self._file("02 - Harbour.wv", _wavpack_block(0))
        nothing = subprocess.CompletedProcess(args=[], returncode=1, stdout=b"\xff\xd8\xffpartial", stderr=b"no video")
        cases: dict[str, dict] = {"no picture": {"return_value": nothing},
                                  "no ffmpeg": {"side_effect": OSError("no ffmpeg")},
                                  "timeout": {"side_effect": subprocess.TimeoutExpired("ffmpeg", 30)}}
        for name, kwargs in cases.items():
            with self.subTest(name), mock.patch.object(covers.subprocess, "run", **kwargs):
                self.assertIsNone(covers.extract_cover(path))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
    def test_a_real_wv_cover(self):
        jpeg = self.album / "c.jpg"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=32x32",
                        "-frames:v", "1", str(jpeg)], check=True)
        bare = self.album / "bare.wv"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=1",
                        "-c:a", "wavpack", "-map_metadata", "-1", str(bare)], check=True)
        picture = jpeg.read_bytes()
        path = self._file("02 - Harbour.wv", bare.read_bytes() + _ape_tag(
            [("Title", b"Harbour", False), ("Cover Art (Front)", b"cover.jpg\0" + picture, True)]))
        self.assertEqual(covers.extract_cover(path), (picture, "image/jpeg"))
        self.assertEqual(scanner._read_tags(path)["title"], "Harbour")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
    def test_a_real_wv_file(self):
        path = self.album / "02 - Harbour.wv"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=1",
                        "-c:a", "wavpack", "-metadata", "Title=Harbour", "-metadata", "Track=2/12",
                        "-metadata", "MUSICBRAINZ_TRACKID=00000000-0000-0000-0000-000000000001",
                        str(path)], check=True)
        tags = scanner._read_tags(path)
        self.assertEqual((tags["title"], tags["track_no"], tags["mbid"], tags["lossless"]),
                         ("Harbour", 2, "00000000-0000-0000-0000-000000000001", 1))
        self.assertAlmostEqual(tags["duration"], 1.0, places=1)


if __name__ == "__main__":
    unittest.main()
