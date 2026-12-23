# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mirrors of Spotify playlists: only the ones the member made.

Spotify's Developer Policy (III.9, in force from 7 January 2027) lets an app
move "the metadata of the user's own playlists to another service", and no
one else's. A mirror copies a playlist's entries to a folder or another music
server, so a Spotify playlist read from a member's linked account may be
mirrored only when that account made it: playlists.source_owner, read from
the listing, is the linked account's Spotify user id. A followed playlist,
or a collaborative one someone else made, may not.

Three places hold to it:
- the mirror toggle refuses to switch a mirror on for one (refused());
- the playlist sync, which writes every mirror, first stops the mirrors of
  one already mirrored, deletes their copies and stamps the playlist
  (stop_followed()); playlists.spotify_mirrors_stopped_at is that stamp;
- the bell tells the playlist's owner once, until they dismiss it
  (notifications._spotify_mirrors_stopped).

"Own" needs proof: a playlist whose owner the listing did not give, or whose
member has no linked account any more, counts as not theirs. Public-link
playlists (spotify_public) are not read with the install's Spotify app and
are not covered here.
"""
import logging
import sqlite3

import mirror_sinks

_log = logging.getLogger(__name__)

PROVIDER = "spotify"

# A mirror flag per sink, in the registry's order.
_FLAGS = tuple(s.enabled_column for s in mirror_sinks.SINKS)


def refused(conn: sqlite3.Connection, playlist_id: int) -> bool:
    """True for a Spotify playlist its owner's linked account did not make
    (or cannot be shown to have made): it may not be mirrored."""
    row = conn.execute(
        "SELECT p.source_provider, p.source_owner, u.spotify_user_id "
        "FROM playlists p LEFT JOIN users u ON u.id = p.owner_user_id WHERE p.id = ?",
        (playlist_id,),
    ).fetchone()
    if row is None or row["source_provider"] != PROVIDER:
        return False
    return not (row["source_owner"] and row["spotify_user_id"]
                and row["source_owner"] == row["spotify_user_id"])


def stop_followed(conn: sqlite3.Connection, playlist_id: int) -> bool:
    """Switches off every mirror of a Spotify playlist that may not be
    mirrored, deletes the copies and stamps the playlist for the bell.
    True when it stopped any. Commits what the caller has written first: the
    sinks call out and must not hold the write lock."""
    conn.commit()
    with mirror_sinks.playlist_lock(playlist_id):
        if not refused(conn, playlist_id):
            return False
        row = conn.execute(f"SELECT {', '.join(_FLAGS)} FROM playlists WHERE id = ?",
                           (playlist_id,)).fetchone()
        on = [s for s in mirror_sinks.SINKS if row[s.enabled_column]]
        if not on:
            return False
        conn.execute(
            f"UPDATE playlists SET {', '.join(f'{c} = 0' for c in _FLAGS)}, "
            "spotify_mirrors_stopped_at = datetime('now') WHERE id = ?",
            (playlist_id,),
        )
        conn.commit()
        for s in on:
            s.backend.delete_mirror(conn, playlist_id)
            conn.commit()
    _log.info("Stopped %d mirror(s) of Spotify playlist %d: not the member's own",
              len(on), playlist_id)
    return True


def clear_stamp(conn: sqlite3.Connection, playlist_id: int) -> None:
    """A mirror switched on again (the playlist is now the member's own):
    the notice about the earlier stop no longer applies to it."""
    conn.execute("UPDATE playlists SET spotify_mirrors_stopped_at = NULL WHERE id = ?",
                 (playlist_id,))
