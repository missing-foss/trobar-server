#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep a copy: a member turns the Spotify playlists they made into
playlists of their own in Trobar.

Spotify's Developer Terms let a user move their own playlists to another
service, and require everything else Trobar read from Spotify to be deleted
once the user disconnects. A copy is a playlist made in Trobar
(playlist_sync.TROBAR_SOURCE): the same title, and the same entries matched
to the library, with the library's own artist, title and album. It keeps
nothing that came only from Spotify: no Spotify playlist id, no ISRC, no
cover, no link. An entry not in the library is either left out or kept as
artist and title only, which the playlist then shows as missing.

Only a playlist the member made is offered: one whose Spotify owner
(playlists.source_owner, read from the listing) is the member's linked
Spotify account. Playlists they follow are other people's, and a playlist
not yet read since owners were recorded can't be told apart: neither is
copied.

Two ways in. While connected, a copy is a new playlist, and the Spotify
playlist goes on syncing beside it (copy_playlist). At Disconnect, each own
playlist becomes the copy in place (convert_own), so whatever selected or
mirrored it keeps it: its devices and mirrors carry over.

A copy kept while connected is recorded on the Spotify playlist's row
(playlists.kept_copy_id: Trobar's id of the copy, cleared if the copy is
deleted). That playlist is then already kept: Disconnect doesn't keep it a
second time, Keep copies of my playlists skips it, and the dialogs count
it apart. The record goes with the Spotify row at Disconnect."""

import logging
import uuid

import playlist_sync

_log = logging.getLogger(__name__)

SPOTIFY = "spotify"

# A playlist of the member's that came from their own Spotify account:
# their link's id is its Spotify owner.
_OWN_SQL = (
    "SELECT p.id FROM playlists p JOIN users u ON u.id = p.owner_user_id "
    "WHERE p.source_provider = 'spotify' AND p.owner_user_id = :uid "
    "AND u.spotify_user_id IS NOT NULL AND p.source_owner = u.spotify_user_id"
)

# Of those, the ones with no live copy kept yet.
_NOT_KEPT_SQL = " AND NOT EXISTS (SELECT 1 FROM playlists k WHERE k.id = p.kept_copy_id)"


def own_playlist_ids(conn, user_id: int, not_kept: bool = False) -> list[int]:
    """The member's Spotify playlists that they made, by title; with
    not_kept, only those with no copy kept yet."""
    return [r["id"] for r in conn.execute(
        _OWN_SQL.replace("SELECT p.id", "SELECT p.id, p.title") + (_NOT_KEPT_SQL if not_kept else "")
        + " ORDER BY p.title, p.id", {"uid": user_id})]


def is_own(conn, user_id: int, playlist_id: int) -> bool:
    return conn.execute(_OWN_SQL + " AND p.id = :pid",
                        {"uid": user_id, "pid": playlist_id}).fetchone() is not None


def summary(conn, user_id: int) -> dict:
    """What the dialogs count: the member's own Spotify playlists not kept
    yet ("own") and how many of their entries aren't in the library, the
    own ones already kept ("kept"), the ones they follow (made by someone
    else), and the ones whose maker isn't known yet."""
    own = own_playlist_ids(conn, user_id, not_kept=True)
    kept = len(own_playlist_ids(conn, user_id)) - len(own)
    missing = 0
    if own:
        missing = conn.execute(
            f"SELECT COUNT(*) FROM playlist_tracks WHERE matched_track_id IS NULL "
            f"AND playlist_id IN ({','.join('?' * len(own))})", own).fetchone()[0]
    rows = conn.execute(
        "SELECT p.source_owner FROM playlists p WHERE p.source_provider = 'spotify' "
        "AND p.owner_user_id = ?", (user_id,)).fetchall()
    unknown = sum(1 for r in rows if r["source_owner"] is None)
    return {"own": len(own), "own_missing": missing, "kept": kept,
            "followed": len(rows) - len(own) - kept - unknown, "unknown": unknown,
            "total": len(rows)}


def _entries(conn, playlist_id: int, keep_missing: bool) -> list[tuple]:
    """The copy's entries, in order, as (artist, title, album, track id):
    a matched entry takes the library track's own artist, title and album;
    a missing one keeps artist and title only, or is left out."""
    out = []
    for r in conn.execute(
            "SELECT pt.artist, pt.title, pt.matched_track_id, t.artist AS t_artist, "
            "t.title AS t_title, t.album AS t_album FROM playlist_tracks pt "
            "LEFT JOIN tracks t ON t.id = pt.matched_track_id "
            "WHERE pt.playlist_id = ? ORDER BY pt.position, pt.id", (playlist_id,)):
        if r["matched_track_id"] is not None:
            out.append((r["t_artist"], r["t_title"], r["t_album"], r["matched_track_id"]))
        elif keep_missing:
            out.append((r["artist"], r["title"], None, None))
    return out


def _write_entries(conn, playlist_id: int, entries: list[tuple]) -> None:
    conn.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,))
    conn.executemany(
        "INSERT INTO playlist_tracks (playlist_id, position, artist, title, album, matched_track_id) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [(playlist_id, pos, *e) for pos, e in enumerate(entries)])


def copy_playlist(conn, user_id: int, playlist_id: int, keep_missing: bool) -> int:
    """A new playlist of the member's own from one of their own Spotify
    playlists, private, beside it; the caller checks is_own. Commits.
    Returns the new playlist's id."""
    title = conn.execute("SELECT title FROM playlists WHERE id = ?", (playlist_id,)).fetchone()["title"]
    entries = _entries(conn, playlist_id, keep_missing)
    new_id = playlist_sync.create_trobar_playlist(conn, user_id, title)
    _write_entries(conn, new_id, entries)
    conn.execute("UPDATE playlists SET kept_copy_id = ? WHERE id = ?", (new_id, playlist_id))
    conn.commit()
    _log.info("user %d kept a copy of Spotify playlist %d as playlist %d", user_id, playlist_id, new_id)
    return new_id


def copy_own(conn, user_id: int, keep_missing: bool) -> list[int]:
    """copy_playlist for every own Spotify playlist not kept yet. Commits each."""
    return [copy_playlist(conn, user_id, pid, keep_missing)
            for pid in own_playlist_ids(conn, user_id, not_kept=True)]


def convert_own(conn, user_id: int, keep_missing: bool = True) -> int:
    """At Disconnect: each own Spotify playlist becomes a playlist made in
    Trobar, in place, so its device selections and mirrors stay with it.
    One already kept as a copy is left to the deletion: the copy is what
    the member kept, and converting it too would keep it twice. Its Spotify id, its Spotify owner and its unresolved entries (which
    hold ISRCs) go. Does not commit: the caller ends the link in the same
    transaction, so no sync can find a link with half its playlists kept.
    Returns how many were kept."""
    own = own_playlist_ids(conn, user_id, not_kept=True)
    for pid in own:
        # Matched entries all stay, so no device's tracks change.
        _write_entries(conn, pid, _entries(conn, pid, keep_missing))
        conn.execute(
            "UPDATE playlists SET source_provider = ?, source_playlist_id = ?, source_owner = NULL, "
            "source_private = 0, inferred_origin_provider = NULL, kept_copy_id = NULL, last_synced_at = datetime('now') "
            "WHERE id = ? AND source_provider = ?",
            (playlist_sync.TROBAR_SOURCE, uuid.uuid4().hex, pid, SPOTIFY))
        conn.execute("DELETE FROM unresolved_playlist_tracks WHERE playlist_id = ?", (pid,))
    if own:
        _log.info("user %d kept %d own Spotify playlist(s) at disconnect", user_id, len(own))
    return len(own)
