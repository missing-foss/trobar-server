#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plays reported by a device, kept as a listening history of Trobar's own.
Optional and per user: nothing is stored unless the device's owner turned it
on, which is off by default. Turning it off stops storing and keeps what is
there; clear() deletes it.

A play is stored once however often a device retries: one track, one second,
one person. It keeps its own artist, title and album, so it survives the
track leaving the library.

A device can also report a play by its metadata, for music another app
played: it is matched to the library (identity.resolve_playlist_track) and
stored as that track when found. One the library has no track for is stored
with none: forwarded to the services the person chose (play_forward), and
kept out of Trobar's own history, Most played and suggestions.

What is stored is also a history source like Last.fm, ListenBrainz or Maloja:
most_played(), suggestions() and recently_played_suggestions() answer in the
shape theirs do, while the switch is on. With it off they stay stored but
aren't used, and count again if it goes back on.
"""

import logging
import random
import time

import identity
import suggestions as suggestions_mod

_log = logging.getLogger(__name__)

PLAYS_MAX = 500
# A device clock can run a little fast; further ahead than this, it is wrong.
_FUTURE_SLACK_S = 86400
_EARLIEST = 946684800  # 2000-01-01: a watch that lost its clock reads as 1970 or so


# Longest artist, title, album or source name kept; a longer one is refused.
TEXT_MAX = 512


def _whole(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and abs(x) < 2 ** 63


def _text(x, required: bool) -> bool:
    if x is None:
        return not required
    return isinstance(x, str) and 0 < len(x.strip()) and len(x) <= TEXT_MAX


# The services a phone may have sent a play to itself (play_direct.TARGETS),
# named in a play's "sent" marks.
SENT_TARGETS = ("listenbrainz", "maloja", "lastfm")


def _valid_sent(x) -> bool:
    return isinstance(x, list) and len(set(x)) == len(x) and all(t in SENT_TARGETS for t in x)


def _valid_play(p) -> bool:
    """{"track_id", "played_at"}, or {"artist", "title", "album"?, "source"?,
    "played_at"} for a play the device has no library id for. Either may
    carry "sent": the services the phone already sent it to itself (App API
    12)."""
    if not isinstance(p, dict) or not _whole(p.get("played_at")):
        return False
    if "sent" in p and not _valid_sent(p["sent"]):
        return False
    if "track_id" in p:
        return _whole(p["track_id"])
    return (_text(p.get("artist"), True) and _text(p.get("title"), True)
            and _text(p.get("album"), False) and _text(p.get("source"), False))


def valid_plays(plays) -> bool:
    """Whether `plays` is a list of at most PLAYS_MAX plays of either form
    (_valid_play), whole numbers SQLite can hold, played_at in Unix seconds."""
    return isinstance(plays, list) and len(plays) <= PLAYS_MAX and all(_valid_play(p) for p in plays)


def is_enabled(conn, user_id: int) -> bool:
    row = conn.execute("SELECT device_plays_enabled FROM users WHERE id = ?", (user_id,)).fetchone()
    return bool(row and row[0])


def set_enabled(conn, user_id: int, enabled: bool, commit: bool = True) -> None:
    """Commits, unless commit is False (the caller commits with its other
    writes)."""
    conn.execute("UPDATE users SET device_plays_enabled = ? WHERE id = ?", (1 if enabled else 0, user_id))
    if commit:
        conn.commit()


def count(conn, user_id: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM device_plays WHERE user_id = ?", (user_id,)).fetchone()[0]


def clear(conn, user_id: int) -> int:
    """Deletes this person's stored plays; returns how many. Commits."""
    deleted = conn.execute("DELETE FROM device_plays WHERE user_id = ?", (user_id,)).rowcount
    conn.commit()
    return deleted


def record(conn, device_id: int | None, user_id: int, plays: list[dict]) -> dict:
    """Stores `plays`, which valid_plays() has passed, for the device's owner.
    With the history off nothing is stored: {"enabled": false}, so a client can
    drop them. Otherwise the counts: stored, duplicates (already here), unknown
    (a track_id the library doesn't have), bad_time (a played_at no clock
    should give), and of those stored by metadata, outside_library (no
    library track: forwarded only). A play's "sent" marks are kept with it,
    so forwarding skips those services for it (play_forward). Commits."""
    counts = {"stored": 0, "duplicates": 0, "unknown": 0, "bad_time": 0, "outside_library": 0}
    if not is_enabled(conn, user_id):
        return {"enabled": False, **counts}
    latest = int(time.time()) + _FUTURE_SLACK_S
    for play in plays:
        if not _EARLIEST <= play["played_at"] <= latest:
            counts["bad_time"] += 1
            continue
        if "track_id" in play:
            track_id = play["track_id"]
        else:
            track_id = identity.resolve_playlist_track(
                conn, artist=play["artist"].strip(), title=play["title"].strip(),
                album=(play.get("album") or "").strip() or None)
        if track_id is not None:
            track = conn.execute("SELECT artist, title, album FROM tracks WHERE id = ?", (track_id,)).fetchone()
            if track is None:
                counts["unknown"] += 1
                continue
            artist, title, album = track["artist"], track["title"], track["album"]
        else:
            artist, title = play["artist"].strip(), play["title"].strip()
            album = (play.get("album") or "").strip() or None
        sent = ",".join(sorted(play.get("sent") or ())) or None
        added = conn.execute(
            "INSERT OR IGNORE INTO device_plays (user_id, device_id, track_id, artist, title, album, played_at, "
            "source, sent_direct) VALUES (?, ?, ?, ?, ?, ?, datetime(?, 'unixepoch'), ?, ?)",
            (user_id, device_id, track_id, artist, title, album, play["played_at"],
             (play.get("source") or "").strip() or None, sent)).rowcount
        counts["stored"] += added
        counts["duplicates"] += 1 - added
        if track_id is None:
            counts["outside_library"] += added
    conn.commit()
    return {"enabled": True, **counts}


_PERIOD_DAYS = {"overall": None, "7day": 7, "1month": 30, "3month": 91, "6month": 182, "12month": 365}


def is_source(conn, user_id: int) -> bool:
    """Whether this person's plays count as a history source: only while the
    switch is on, whatever is stored."""
    return is_enabled(conn, user_id)


# A play names its album by the album's album artist, as the Library does, so
# the plays of a compilation count for one album rather than one per
# performer. A play stores its track artist (what goes out to a scrobble
# service); the album artist comes from the track it was, and a play whose
# track is gone keeps its own artist.
_PLAY_ALBUM_ARTIST = "COALESCE(t.album_artist, p.artist)"
# A play of music outside the library (no track) is forwarded only: it counts
# for none of Trobar's own charts or suggestions.
_PLAYS = ("FROM device_plays p LEFT JOIN tracks t ON t.id = p.track_id "
          "WHERE p.user_id = ? AND p.track_id IS NOT NULL "
          "AND COALESCE(p.artist, '') != '' AND COALESCE(p.album, '') != '' ")


def _album_chart(conn, user_id: int, period: str, limit: int) -> list:
    """Albums by plays in `period`, most played first. A play with no album
    or artist counts for none."""
    days = _PERIOD_DAYS.get(period)
    since = "" if days is None else f"AND p.played_at >= datetime('now', '-{int(days)} days') "
    return conn.execute(
        f"SELECT {_PLAY_ALBUM_ARTIST} AS artist, p.album AS album, COUNT(*) AS plays " + _PLAYS + since +
        f"GROUP BY lower({_PLAY_ALBUM_ARTIST}), lower(p.album) ORDER BY plays DESC, MAX(p.played_at) DESC LIMIT ?",
        (user_id, limit)).fetchall()


def most_played(conn, user_id: int, period: str = "6month", limit: int = 10) -> list[dict]:
    """The counterpart of lastfm.most_played(), with the library's names where
    it has the album."""
    library = suggestions_mod.local_library_index(conn)
    out = []
    for row in _album_chart(conn, user_id, period, limit):
        artist, album = library.get((row["artist"].lower(), row["album"].lower()), (row["artist"], row["album"]))
        out.append({"artist": artist, "album": album, "playcount": row["plays"], "image_url": None})
    return out


def _suggestion(library: dict, covered: dict, user_device_ids, artist: str, album: str) -> dict | None:
    """An album as a suggestion, or None if the library lacks it or every
    device already has it."""
    key = (artist.lower(), album.lower())
    local = library.get(key)
    if local is None or suggestions_mod.is_fully_synced(covered, key, user_device_ids):
        return None
    return {"artist": local[0], "album": local[1], "library_artist": local[0], "library_album": local[1],
            "image_url": None}


def suggestions(conn, user_id: int, period: str = "6month", limit: int = 50,
                user_device_ids: set[int] | None = None) -> list[dict]:
    """The counterpart of lastfm.suggestions(): most-played albums in the
    library and not yet on every device the caller manages."""
    library = suggestions_mod.local_library_index(conn)
    covered = suggestions_mod.covered_devices(conn, library)
    out = []
    for row in _album_chart(conn, user_id, period, limit):
        found = _suggestion(library, covered, user_device_ids, row["artist"], row["album"])
        if found is not None:
            out.append({**found, "playcount": row["plays"], "source": "device_plays"})
    random.shuffle(out)  # same reasoning as lastfm.suggestions()
    return out


def recently_played_suggestions(conn, user_id: int, limit: int = 50,
                                user_device_ids: set[int] | None = None) -> list[dict]:
    """The counterpart of lastfm.recently_played_suggestions(): albums of the
    latest plays, newest first, once each."""
    library = suggestions_mod.local_library_index(conn)
    covered = suggestions_mod.covered_devices(conn, library)
    out = []
    for row in conn.execute(
            f"SELECT {_PLAY_ALBUM_ARTIST} AS artist, p.album AS album " + _PLAYS +
            f"GROUP BY lower({_PLAY_ALBUM_ARTIST}), lower(p.album) "
            "ORDER BY MAX(p.played_at) DESC LIMIT ?", (user_id, limit)):
        found = _suggestion(library, covered, user_device_ids, row["artist"], row["album"])
        if found is not None:
            out.append({**found, "source": "device_plays-recent"})
    return out
