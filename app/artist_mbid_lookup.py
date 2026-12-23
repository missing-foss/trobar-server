# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An artist's MusicBrainz id, for similar artists from ListenBrainz.

ListenBrainz knows an artist only by its MusicBrainz id. Most tagged music
carries it (MUSICBRAINZ_ARTISTID, read by the scanner into
tracks.artist_mbid and album_artist_mbid), and that is always asked first.

For an artist whose tags carry none, and only while the admin allows it
(Administration > Listening > Similar artists, off by default), Trobar asks
musicbrainz.org once: a recording search for the artist's name and one of
its track titles, then the id of the credited artist whose name is the
library's. What is sent is that name and that title, nothing else.

The answer is kept in musicbrainz_artist_lookups, found or not, and never
asked again. A failed request is not an answer and is not kept.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timezone

import album_lookup
import db
import matching

_log = logging.getLogger(__name__)

#: Admin setting: may Trobar ask musicbrainz.org for an artist's id at all.
SETTING = "musicbrainz_artist_lookup"

# The reasons an artist has no id, as the page words them.
NO_MBID = "no_mbid"          # no tag, and Trobar may not (or could not yet) ask
MB_UNKNOWN = "mb_unknown"    # MusicBrainz answered, and has no such artist


def enabled(conn) -> bool:
    return db.get_config(conn, SETTING) == "1"


def _key(artist: str) -> str:
    return matching.normalize(artist)


def tagged_mbid(conn, artist: str) -> str | None:
    """The id the library's own tags give this artist: the most common one
    among its tracks, as track artist or album artist."""
    key = _key(artist)
    matching._register_fold(conn)
    rows = conn.execute(
        "SELECT artist_mbid AS mbid FROM tracks WHERE deleted_at IS NULL AND artist_mbid IS NOT NULL"
        " AND pynorm(artist) = ?"
        " UNION ALL SELECT album_artist_mbid FROM tracks WHERE deleted_at IS NULL"
        " AND album_artist_mbid IS NOT NULL AND pynorm(album_artist) = ?",
        (key, key),
    ).fetchall()
    counts = Counter(r["mbid"] for r in rows)
    return counts.most_common(1)[0][0] if counts else None


def _cached(conn, artist: str) -> tuple[bool, str | None]:
    row = conn.execute("SELECT mbid FROM musicbrainz_artist_lookups WHERE artist_key = ?",
                       (_key(artist),)).fetchone()
    return (row is not None, row["mbid"] if row else None)


def _remember(conn, artist: str, mbid: str | None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO musicbrainz_artist_lookups (artist_key, mbid, looked_up_at) VALUES (?, ?, ?)",
        (_key(artist), mbid, datetime.now(timezone.utc).isoformat(timespec="seconds")),
    )
    conn.commit()


def credited_mbid(recording: dict, artist: str) -> str | None:
    """The id of the artist this recording credits under the library's
    name for it. The name must be one credit's own ("Artist" in "Artist
    feat. Guest", or the group itself), or the whole credit, in which case
    it is the first credited artist ("A & B" as a library artist is A's
    track). Never a guest's id for the lead's name, nor the other way."""
    want = matching.normalize(artist)
    credits = recording.get("artist-credit") or []
    for credit in credits:
        named = {matching.normalize(credit.get("name") or ""),
                 matching.normalize((credit.get("artist") or {}).get("name") or "")}
        if want in named:
            return (credit.get("artist") or {}).get("id") or None
    if credits and matching.normalize(album_lookup._credited_artist(recording)) == want:
        return (credits[0].get("artist") or {}).get("id") or None
    return None


def _a_title(conn, artist: str) -> str | None:
    matching._register_fold(conn)
    row = conn.execute(
        "SELECT title FROM tracks WHERE deleted_at IS NULL AND title IS NOT NULL AND title != ''"
        " AND (pynorm(artist) = ? OR pynorm(album_artist) = ?) ORDER BY id LIMIT 1",
        (_key(artist), _key(artist)),
    ).fetchone()
    return row["title"] if row else None


def ask_musicbrainz(artist: str, title: str) -> tuple[bool, str | None]:
    """(answered, id). answered is False when the request failed."""
    query = f"artist:{album_lookup._quote(artist)} AND recording:{album_lookup._quote(title)}"
    recordings = album_lookup._search(query)
    if recordings is None:
        return False, None
    votes = Counter(m for m in (credited_mbid(r, artist) for r in recordings) if m)
    return True, (votes.most_common(1)[0][0] if votes else None)


def artist_mbid(conn, artist: str) -> tuple[str | None, str]:
    """(id, reason). reason is "" when there is an id, else NO_MBID or
    MB_UNKNOWN for the page to say why there are no similar artists."""
    mbid = tagged_mbid(conn, artist)
    if mbid:
        return mbid, ""
    known, mbid = _cached(conn, artist)
    if known:
        return (mbid, "") if mbid else (None, MB_UNKNOWN)
    if not enabled(conn):
        return None, NO_MBID
    title = _a_title(conn, artist)
    if not title:
        return None, NO_MBID
    answered, mbid = ask_musicbrainz(artist, title)
    if not answered:
        return None, NO_MBID
    _remember(conn, artist, mbid)
    return (mbid, "") if mbid else (None, MB_UNKNOWN)
