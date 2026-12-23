#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The artists' MusicBrainz ids: read from tags by the scanner, and filled
once for files scanned before the columns existed."""
import shutil
import struct
import tempfile
import unittest
from pathlib import Path

import artist_mbid_backfill
import db
import scanner
from test_scanner import _id3_frame, _make_tagged_flac, _MP3_SILENCE_FRAME, _syncsafe

ARTIST = "8f3471b5-7e6a-48da-86a9-c1c07a0f47ae"
GUEST = "0a1b2c3d-1111-4222-8333-444455556666"
ALBUM_ARTIST = "5e6f7a8b-9999-4aaa-8bbb-cccccccccccc"


def _txxx(description: str, value: str) -> bytes:
    payload = bytes([3]) + description.encode("utf-8") + b"\x00" + value.encode("utf-8")
    return b"TXXX" + struct.pack(">I", len(payload)) + b"\x00\x00" + payload


def _mp3_v23(path: Path, frames: bytes) -> None:
    frames = _id3_frame(b"TPE1", "Les Ondes Calmes") + _id3_frame(b"TIT2", "First") + frames
    path.write_bytes(b"ID3" + bytes([3, 0]) + b"\x00" + _syncsafe(len(frames)) + frames + _MP3_SILENCE_FRAME * 5)


def _mp3_v24(path: Path, description: str, value: str) -> None:
    def frame(fid: bytes, payload: bytes) -> bytes:
        return fid + _syncsafe(len(payload)) + b"\x00\x00" + payload
    frames = frame(b"TIT2", bytes([3]) + b"First") + frame(
        b"TXXX", bytes([3]) + description.encode() + b"\x00" + value.encode())
    path.write_bytes(b"ID3" + bytes([4, 0]) + b"\x00" + _syncsafe(len(frames)) + frames + _MP3_SILENCE_FRAME * 5)


class ReadArtistMbidTests(unittest.TestCase):
    """Real files, built by hand, read through tinytag."""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="trobar-test-artist-mbid-"))
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)

    def _read(self, path):
        tags = scanner._read_tags(path)
        return tags["artist_mbid"], tags["album_artist_mbid"]

    def test_flac_both_ids(self):
        path = self._tmp / "t.flac"
        _make_tagged_flac(path, [("TITLE", "T"), ("MUSICBRAINZ_ARTISTID", ARTIST.upper()),
                                 ("MUSICBRAINZ_ALBUMARTISTID", ALBUM_ARTIST)])
        self.assertEqual(self._read(path), (ARTIST, ALBUM_ARTIST))

    def test_flac_two_credited_artists_is_no_artist_id(self):
        path = self._tmp / "t.flac"
        _make_tagged_flac(path, [("TITLE", "T"), ("MUSICBRAINZ_ARTISTID", ARTIST), ("MUSICBRAINZ_ARTISTID", GUEST),
                                 ("MUSICBRAINZ_ALBUMARTISTID", ALBUM_ARTIST)])
        self.assertEqual(self._read(path), (None, ALBUM_ARTIST))

    def test_the_same_id_twice_is_one_id(self):
        path = self._tmp / "t.flac"
        _make_tagged_flac(path, [("TITLE", "T"), ("MUSICBRAINZ_ARTISTID", ARTIST), ("MUSICBRAINZ_ARTISTID", ARTIST)])
        self.assertEqual(self._read(path), (ARTIST, None))

    def test_id3v23_txxx(self):
        path = self._tmp / "t.mp3"
        _mp3_v23(path, _txxx("MusicBrainz Artist Id", ARTIST) + _txxx("MusicBrainz Album Artist Id", ALBUM_ARTIST))
        self.assertEqual(self._read(path), (ARTIST, ALBUM_ARTIST))

    def test_id3v23_slash_joined_ids_are_several(self):
        path = self._tmp / "t.mp3"
        _mp3_v23(path, _txxx("MusicBrainz Artist Id", f"{ARTIST}/{GUEST}"))
        self.assertEqual(self._read(path), (None, None))

    def test_id3v24_nul_joined_ids_are_several(self):
        path = self._tmp / "t.mp3"
        _mp3_v24(path, "MusicBrainz Artist Id", f"{ARTIST}\x00{GUEST}")
        self.assertEqual(self._read(path), (None, None))

    def test_mp4_spelling_and_malformed_values(self):
        # The keys tinytag gives MP4 freeform atoms, as for the recording id.
        self.assertEqual(scanner._artist_mbids({"musicbrainz artist id": [ARTIST],
                                                "musicbrainz album artist id": [ALBUM_ARTIST]}),
                         (ARTIST, ALBUM_ARTIST))
        self.assertEqual(scanner._artist_mbids({"musicbrainz_artistid": ["not-an-id"]}), (None, None))
        self.assertEqual(scanner._artist_mbids({}), (None, None))


class _LibraryCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="trobar-test-artist-mbid-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self._orig = (db.DATA_DIR, db.DB_PATH)
        db.DATA_DIR = Path(self._tmp)
        db.DB_PATH = Path(self._tmp) / "music-sync.db"
        self.addCleanup(self._restore)
        db.init_db()
        self.root = Path(self._tmp) / "music"
        (self.root / "A" / "B").mkdir(parents=True)
        self.conn = db.get_conn()
        self.addCleanup(self.conn.close)
        db.set_config(self.conn, "music_root", str(self.root))
        self.conn.commit()

    def _restore(self):
        db.DATA_DIR, db.DB_PATH = self._orig

    def _ids(self, track_id):
        row = self.conn.execute("SELECT artist_mbid, album_artist_mbid FROM tracks WHERE id = ?", (track_id,)).fetchone()
        return row["artist_mbid"], row["album_artist_mbid"]


class ScanWritesArtistMbidTests(_LibraryCase):
    def test_a_scan_records_both_ids(self):
        _make_tagged_flac(self.root / "A" / "B" / "01.flac", [
            ("ARTIST", "A"), ("ALBUM", "B"), ("TITLE", "One"),
            ("MUSICBRAINZ_ARTISTID", ARTIST), ("MUSICBRAINZ_ALBUMARTISTID", ALBUM_ARTIST)])
        scanner._scan_library(self.root)
        track = self.conn.execute("SELECT id FROM tracks WHERE title = 'One'").fetchone()["id"]
        self.assertEqual(self._ids(track), (ARTIST, ALBUM_ARTIST))

    def test_a_rescan_of_a_changed_file_follows_its_tags(self):
        path = self.root / "A" / "B" / "01.flac"
        _make_tagged_flac(path, [("ARTIST", "A"), ("ALBUM", "B"), ("TITLE", "One"), ("MUSICBRAINZ_ARTISTID", ARTIST)])
        scanner._scan_library(self.root)
        _make_tagged_flac(path, [("ARTIST", "A"), ("ALBUM", "B"), ("TITLE", "One"), ("MUSICBRAINZ_ARTISTID", GUEST),
                                 ("COMMENT", "retagged")])
        scanner._scan_library(self.root, force=True)
        track = self.conn.execute("SELECT id FROM tracks WHERE title = 'One'").fetchone()["id"]
        self.assertEqual(self._ids(track), (GUEST, None))


class ArtistMbidBackfillTests(_LibraryCase):
    def _track(self, name, *, artist_mbid=None, album_artist_mbid=None, deleted=False):
        cur = self.conn.execute(
            "INSERT INTO tracks (relative_path, artist, album, title, size, mtime, artist_mbid, album_artist_mbid, "
            "deleted_at) VALUES (?, 'A', 'B', ?, 1, 0, ?, ?, ?)",
            (f"A/B/{name}", name, artist_mbid, album_artist_mbid, "now" if deleted else None))
        self.conn.commit()
        return cur.lastrowid

    def test_fills_the_ids_files_carry_and_marks_itself_done(self):
        _make_tagged_flac(self.root / "A" / "B" / "both.flac",
                          [("MUSICBRAINZ_ARTISTID", ARTIST), ("MUSICBRAINZ_ALBUMARTISTID", ALBUM_ARTIST)])
        _make_tagged_flac(self.root / "A" / "B" / "duo.flac",
                          [("MUSICBRAINZ_ARTISTID", ARTIST), ("MUSICBRAINZ_ARTISTID", GUEST)])
        _make_tagged_flac(self.root / "A" / "B" / "plain.flac", [("TITLE", "Plain")])
        both, duo, plain = self._track("both.flac"), self._track("duo.flac"), self._track("plain.flac")
        missing = self._track("missing.flac")
        progress = []
        result = artist_mbid_backfill.run_job(None, lambda done, total=None, label=None: progress.append((done, total)))
        self.assertEqual(result, {"checked": 4, "found": 1, "unreadable": 1})
        self.assertEqual([self._ids(t) for t in (both, duo, plain, missing)],
                         [(ARTIST, ALBUM_ARTIST), (None, None), (None, None), (None, None)])
        self.assertEqual(progress[-1], (4, 4))
        self.assertTrue(db.get_config(self.conn, artist_mbid_backfill.DONE_KEY))

    def test_leaves_known_ids_and_deleted_tracks_alone(self):
        _make_tagged_flac(self.root / "A" / "B" / "known.flac", [("MUSICBRAINZ_ARTISTID", ARTIST)])
        _make_tagged_flac(self.root / "A" / "B" / "gone.flac", [("MUSICBRAINZ_ARTISTID", ARTIST)])
        known = self._track("known.flac", album_artist_mbid=ALBUM_ARTIST)
        gone = self._track("gone.flac", deleted=True)
        self.assertEqual(artist_mbid_backfill.run_job()["checked"], 0)
        self.assertEqual((self._ids(known), self._ids(gone)), ((None, ALBUM_ARTIST), (None, None)))

    def test_an_id_written_meanwhile_is_kept(self):
        _make_tagged_flac(self.root / "A" / "B" / "x.flac", [("MUSICBRAINZ_ARTISTID", ARTIST)])
        track = self._track("x.flac")
        self.conn.execute("UPDATE tracks SET artist_mbid = ? WHERE id = ?", (GUEST, track))
        self.conn.commit()
        artist_mbid_backfill._write(self.conn, [(ARTIST, ALBUM_ARTIST, track)])
        self.assertEqual(self._ids(track), (GUEST, ALBUM_ARTIST))

    def test_queued_once_until_done(self):
        artist_mbid_backfill.maybe_queue()
        artist_mbid_backfill.maybe_queue()
        queued = self.conn.execute("SELECT COUNT(*) FROM jobs WHERE type = ?",
                                   (artist_mbid_backfill.JOB_TYPE,)).fetchone()[0]
        self.assertEqual(queued, 1)
        self.conn.execute("DELETE FROM jobs")
        db.set_config(self.conn, artist_mbid_backfill.DONE_KEY, "2026-12-02T00:00:00+00:00")
        self.conn.commit()
        artist_mbid_backfill.maybe_queue()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
