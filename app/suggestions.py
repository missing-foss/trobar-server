#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cross-provider suggestion helpers shared by every suggestion source
(Last.fm top-played/recently-played in lastfm.py, recently-added below) —
library lookup and per-album device coverage (a suggestion is only
suppressed once it's synced to *every* device the caller manages, not just
"a selection exists somewhere")."""

import logging
import sqlite3

_log = logging.getLogger(__name__)


# How the Library names an album's artist (web_common._ALBUM_ARTIST): the
# album artist, or the track artist where a track has none. A compilation is
# one album under "Various Artists", not one per performer.
_ALBUM_ARTIST = "COALESCE(album_artist, artist)"


def local_library_index(conn: sqlite3.Connection) -> dict[tuple[str, str], tuple[str, str]]:
    """Lowercased (artist, album) -> exact on-disk casing. Providers' casing/
    punctuation can differ from the tags actually on disk, and selection
    resolution matches exactly (see selection_store._resolve_selection_track_ids)
    — passing a provider's own casing as a selection target could silently
    resolve to zero tracks.

    Keyed both ways an album can be named: by each track artist, which is how
    a listening service usually reports a play, and by its album artist, which
    is how the Library and the views below group it. Either target resolves
    as a selection: the album artist to the whole album, a track artist to
    that artist's tracks on it."""
    return {
        (row["artist"].lower(), row["album"].lower()): (row["artist"], row["album"])
        for row in conn.execute(
            "SELECT artist, album FROM tracks WHERE deleted_at IS NULL "
            f"UNION SELECT {_ALBUM_ARTIST}, album FROM tracks WHERE deleted_at IS NULL")
    }


def covered_devices(conn: sqlite3.Connection,
                     library: dict[tuple[str, str], tuple[str, str]]) -> dict[tuple[str, str], set[int]]:
    """(artist.lower(), album.lower()) -> set of device_ids already covering
    it, for every key local_library_index() has: the devices on which an
    album or artist selection takes in every track the key names.

    By what a selection resolves to, as selection_store does, not by its
    target string: an album is named by its album artist here, but a
    selection made before albums were grouped that way names it by a track
    artist, and still takes in all of it. A whole-artist selection takes in
    the artist's own tracks and the albums it is the album artist of.
    Artist and album names compare case-insensitively, as they always have
    here. `library` is accepted for the callers' sake; the keys come from
    the same tracks."""
    del library
    sel_devices: dict[int, set[int]] = {}
    for row in conn.execute("SELECT selection_id, device_id FROM selection_devices"):
        sel_devices.setdefault(row["selection_id"], set()).add(row["device_id"])

    key_tracks: dict[tuple[str, str], set[int]] = {}
    by_artist: dict[str, set[int]] = {}       # track artist or album artist -> tracks
    by_album: dict[str, list[tuple[int, str, str | None]]] = {}
    for row in conn.execute("SELECT id, artist, album_artist, album FROM tracks WHERE deleted_at IS NULL"):
        artist, album = row["artist"].lower(), row["album"].lower()
        album_artist = row["album_artist"].lower() if row["album_artist"] is not None else None
        key_tracks.setdefault((artist, album), set()).add(row["id"])
        key_tracks.setdefault((album_artist or artist, album), set()).add(row["id"])
        by_artist.setdefault(artist, set()).add(row["id"])
        if album_artist is not None:
            by_artist.setdefault(album_artist, set()).add(row["id"])
        by_album.setdefault(album, []).append((row["id"], artist, album_artist))

    track_devices: dict[int, set[int]] = {}
    for row in conn.execute("SELECT id, type, target FROM selections WHERE type IN ('artist', 'album')"):
        devs = sel_devices.get(row["id"])
        if not devs:
            continue
        if row["type"] == "album" and "||" in row["target"]:
            artist, _, album = row["target"].lower().partition("||")
            ids = {i for i, a, aa in by_album.get(album, []) if artist in (a, aa)}
        else:
            ids = by_artist.get(row["target"].lower(), set())
        for track_id in ids:
            track_devices.setdefault(track_id, set()).update(devs)

    covered: dict[tuple[str, str], set[int]] = {}
    for key, ids in key_tracks.items():
        devs = set.intersection(*(track_devices.get(i, set()) for i in ids))
        if devs:
            covered[key] = devs
    return covered


def is_fully_synced(covered: dict[tuple[str, str], set[int]], key: tuple[str, str],
                     user_device_ids: set[int] | None) -> bool:
    if not user_device_ids:
        return False
    return covered.get(key, set()) >= user_device_ids


def recently_added(conn: sqlite3.Connection, user_device_ids: set[int] | None = None,
                    limit: int = 10) -> list[dict]:
    """Albums the local scanner has seen most recently — a Roon-independent
    stand-in for "recently added". Roon's Browse API doesn't
    expose that as a traversable menu item at all (verified live against the
    real Core: Library > Albums is a flat alphabetical catalog, no sort/
    filter items) — but the scanner already timestamps every track with
    `scanned_at` the first time it sees it, which is exactly the same
    signal, and doesn't depend on Roon being online."""
    library = local_library_index(conn)
    covered = covered_devices(conn, library)
    rows = conn.execute(
        f"SELECT {_ALBUM_ARTIST} AS by_artist, album, MIN(scanned_at) AS added_at FROM tracks "
        "WHERE deleted_at IS NULL GROUP BY by_artist, album ORDER BY added_at DESC",
    )  # read until `limit` survive the coverage filter, so a filter never shrinks the list
    out = []
    for row in rows:
        key = (row["by_artist"].lower(), row["album"].lower())
        if is_fully_synced(covered, key, user_device_ids):
            continue
        out.append({
            "artist": row["by_artist"],
            "album": row["album"],
            "added_at": row["added_at"],
            "library_artist": row["by_artist"],
            "library_album": row["album"],
            "image_url": None,  # no provider art for a local-only source; frontend falls back to the local cover
            "source": "recent",
        })
        if len(out) >= limit:
            break
    return out


def recently_added_widget(conn: sqlite3.Connection, since: str,
                           user_device_ids: set[int] | None = None, limit: int = 60) -> list[dict]:
    """Albums first scanned into the library on/after `since` (an ISO-ish
    "YYYY-MM-DD..." string — scanned_at's own format) — the home
    dashboard's standalone Recently Added widget. Deliberately separate
    from recently_added() above (which feeds the Suggestions tab as a
    fixed top-N, no explicit window): this is threshold-based, driven by
    the widget's own configurable "within N months" setting, so nothing
    changes at all for the existing Suggestions feed."""
    library = local_library_index(conn)
    covered = covered_devices(conn, library)
    rows = conn.execute(
        f"SELECT {_ALBUM_ARTIST} AS by_artist, album, MIN(scanned_at) AS added_at FROM tracks "
        "WHERE deleted_at IS NULL GROUP BY by_artist, album HAVING added_at >= ? "
        "ORDER BY added_at DESC",
        (since,),
    )  # read until `limit` survive the coverage filter, so a filter never shrinks the list
    out = []
    for row in rows:
        key = (row["by_artist"].lower(), row["album"].lower())
        if is_fully_synced(covered, key, user_device_ids):
            continue
        out.append({
            "artist": row["by_artist"],
            "album": row["album"],
            "added_at": row["added_at"],
            "library_artist": row["by_artist"],
            "library_album": row["album"],
            "image_url": None,
            "source": "recent",
        })
        if len(out) >= limit:
            break
    return out


def recently_released_widget(conn: sqlite3.Connection, since: str,
                              user_device_ids: set[int] | None = None, limit: int = 60) -> list[dict]:
    """Albums whose tag-derived release_date falls on/after `since` — new
    to the world, independent of when the scanner happened to see the
    file. release_date is best-effort YYYY-MM-DD (see scanner.py); albums
    with no release_date at all (nothing in the tags to derive one from)
    are excluded rather than guessed at."""
    library = local_library_index(conn)
    covered = covered_devices(conn, library)
    rows = conn.execute(
        f"SELECT {_ALBUM_ARTIST} AS by_artist, album, MAX(release_date) AS released_at FROM tracks "
        "WHERE deleted_at IS NULL AND release_date IS NOT NULL "
        "GROUP BY by_artist, album HAVING released_at >= ? "
        "ORDER BY released_at DESC",
        (since,),
    )  # read until `limit` survive the coverage filter
    out = []
    for row in rows:
        key = (row["by_artist"].lower(), row["album"].lower())
        if is_fully_synced(covered, key, user_device_ids):
            continue
        out.append({
            "artist": row["by_artist"],
            "album": row["album"],
            "released_at": row["released_at"],
            "library_artist": row["by_artist"],
            "library_album": row["album"],
            "image_url": None,
            "source": "recent",
        })
        if len(out) >= limit:
            break
    return out
