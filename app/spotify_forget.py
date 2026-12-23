#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deletes what Trobar read from a Spotify account once that account is no
longer linked.

Spotify's Developer Terms require an app to delete a user's Spotify data
within five days of the user disconnecting, and to stop requesting it.
Trobar's copy of a linked account is its playlists: the rows, their
entries, the unresolved entries (with their ISRCs), the device copies and
any mirror the member turned on. `_remove_playlist_row` already removes a
playlist with all of that, so this module only decides which playlists go
and queues the work.

A playlist goes when its owner has no Spotify link and was not refused by
Spotify: a member who pressed Disconnect, a member whose link went because
the admin cleared the app's credentials, or a row with no owner at all.
A link that ended (Spotify refused it, or the app's credentials are gone)
gets 5 days, so the member can reconnect first (spotify_expiry.py); then
its playlists go too, and the link's details with them.

Not gated on the admin's Spotify switch. The switch pauses syncing; it never
keeps data the member asked to be deleted.

The same job removes the Spotify playlist links an install with a Spotify
app doesn't keep (spotify_public_removal.py), so that saving the app's
credentials removes them without waiting for a playlist sync."""

import logging

import db
import jobs
import spotify_public_removal

_log = logging.getLogger(__name__)

JOB_TYPE = "spotify_forget"

# A link that ended this long ago is over: spotify_expiry.DELETE_AFTER_DAYS.
_OVERDUE = "u.spotify_link_rejected_at <= datetime('now', '-5 days')"

_UNLINKED_SQL = (
    "SELECT p.id FROM playlists p LEFT JOIN users u ON u.id = p.owner_user_id "
    "WHERE p.source_provider = 'spotify' AND (u.id IS NULL OR "
    "(u.spotify_refresh_token IS NULL AND u.spotify_link_rejected_at IS NULL) OR "
    f"{_OVERDUE})"
)
_OVERDUE_USERS_SQL = f"SELECT u.id FROM users u WHERE {_OVERDUE}"


def unlinked_playlist_ids(conn) -> list[int]:
    """The Spotify playlists no linked account accounts for."""
    return [row["id"] for row in conn.execute(_UNLINKED_SQL).fetchall()]


def queue(conn) -> int | None:
    """Queues the deletion. One at a time: a second request while one is
    queued is the same work."""
    return jobs.enqueue(conn, JOB_TYPE, dedupe_key=JOB_TYPE)


def queue_if_pending(conn) -> int | None:
    """Queues the deletion if anything is waiting for it: after a playlist
    sync, which may have written rows for a member who disconnected while it
    ran, at startup, for data an older version kept, and when the admin
    saves the app's credentials, for the Spotify playlist links an install
    with a Spotify app removes (spotify_public_removal.py). Also when a
    Spotify link ended over 5 days ago."""
    if (unlinked_playlist_ids(conn) or spotify_public_removal.pending(conn)
            or conn.execute(_OVERDUE_USERS_SQL + " LIMIT 1").fetchone()):
        return queue(conn)
    return None


def end_overdue_links(conn) -> int:
    """Forgets the links that ended more than 5 days ago, once their
    playlists are gone: the token a link left without the app's
    credentials still holds, the Spotify account's id and name, the
    dates. The member sees Connect again. The caller commits."""
    return conn.execute(
        "UPDATE users SET spotify_refresh_token = NULL, spotify_user_id = NULL, "
        "spotify_display_name = NULL, spotify_linked_at = NULL, spotify_link_rejected_at = NULL "
        f"WHERE id IN ({_OVERDUE_USERS_SQL})"
    ).rowcount


CREDENTIAL_KEYS = ("spotify_client_id", "spotify_client_secret")


def empties_a_credential(conn, body: dict) -> bool:
    """Whether saving `body` would empty a Spotify credential that is set
    now. A credential already empty that stays empty is no change: an
    install whose credentials were emptied by an older version, with
    members still linked, can save any other setting without ending them."""
    for key in CREDENTIAL_KEYS:
        if key in body and not (body.get(key) or "").strip() \
                and (db.get_config(conn, key) or "").strip():
            return True
    return False


def would_disconnect(conn, body: dict) -> bool:
    """Whether saving `body` on Administration would empty a Spotify
    credential while a member is linked, and so end their links."""
    if not empties_a_credential(conn, body):
        return False
    return conn.execute(
        "SELECT 1 FROM users WHERE spotify_refresh_token IS NOT NULL LIMIT 1").fetchone() is not None


def disconnect_everyone(conn) -> int:
    """Ends every member's link, as clearing the app's credentials does: no
    token can be refreshed without them. Returns how many links ended. The
    caller commits and queues. A link Spotify already refused is left as it
    is: its playlists follow their own deadline."""
    return conn.execute(
        "UPDATE users SET spotify_refresh_token = NULL, spotify_user_id = NULL, "
        "spotify_display_name = NULL, spotify_linked_at = NULL WHERE spotify_refresh_token IS NOT NULL"
    ).rowcount


def run_job(payload, report) -> dict:
    # Imported here: playlist_sync imports a great deal, and this module is
    # imported by the routes that only queue.
    import playlist_sync

    with db.connection() as conn:
        ids = unlinked_playlist_ids(conn)
        report(0, len(ids))
        removed = 0
        for done, playlist_id in enumerate(ids, start=1):
            # Read again: the member may have reconnected since the list was
            # made, and a linked account's playlists stay.
            if conn.execute(_UNLINKED_SQL + " AND p.id = ?", (playlist_id,)).fetchone() is None:
                continue
            playlist_sync._remove_playlist_row(conn, playlist_id)
            removed += 1
            report(done, len(ids))
        ended = end_overdue_links(conn)
        conn.commit()
        if removed:
            _log.info("deleted %d Spotify playlist(s) of unlinked accounts", removed)
        if ended:
            _log.info("forgot %d Spotify link(s) that ended over 5 days ago", ended)
        links = spotify_public_removal.remove_all(conn)
        return {"removed": removed, "links_ended": ended, "links_removed": links}
