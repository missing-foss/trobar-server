#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Removes Spotify playlist links on an install that has a Spotify app.

A Spotify playlist link (spotify_public_client.py) is read from Spotify's
embed player page, not through Spotify's Web API. An admin who registers a
Spotify app accepts Spotify's Developer Terms, which don't allow reading
playlists that way. So on an install with a Spotify app (both credentials
set on Administration) a Spotify link can't be added or refreshed, and every
existing one is removed with the playlist it produced, the same way the
member's own Remove does: entries, device copies and mirrors go with it.
Its owner is told once, on the bell.

An install with no Spotify app keeps its links, and they work as before.
The admin's Spotify switch doesn't count: it pauses syncing, and the app,
with the terms its registration accepted, is still there."""

import logging

import db

_log = logging.getLogger(__name__)

PROVIDER_ID = "spotify_public"

CREDENTIAL_KEYS = ("spotify_client_id", "spotify_client_secret")


def applies(conn) -> bool:
    """Whether this install has a Spotify app: both credentials set."""
    return all((db.get_config(conn, key) or "").strip() for key in CREDENTIAL_KEYS)


def would_apply(conn, body: dict) -> bool:
    """Whether saving `body` on Administration gives this install a Spotify
    app it doesn't have now, so that its Spotify links are removed."""
    if applies(conn):
        return False
    for key in CREDENTIAL_KEYS:
        value = body.get(key) if key in body else db.get_config(conn, key)
        if not (value or "").strip():
            return False
    return True


def counts(conn) -> dict:
    """How many Spotify links there are, and how many playlists they made:
    what giving this install a Spotify app removes."""
    import playlist_sync

    ids = [row["id"] for row in conn.execute(
        "SELECT id FROM playlist_subscriptions WHERE provider = ?", (PROVIDER_ID,)).fetchall()]
    playlists = 0
    for sub_id in ids:
        playlists += conn.execute(
            "SELECT COUNT(*) FROM playlists WHERE source_provider = ? AND source_playlist_id = ?",
            (PROVIDER_ID, playlist_sync.subscription_playlist_key(sub_id))).fetchone()[0]
    return {"links": len(ids), "playlists": playlists}


def pending(conn) -> bool:
    """Whether a Spotify link is waiting to be removed."""
    if not applies(conn):
        return False
    return conn.execute(
        "SELECT 1 FROM playlist_subscriptions WHERE provider = ? LIMIT 1",
        (PROVIDER_ID,)).fetchone() is not None


def remove_all(conn) -> int:
    """Removes every Spotify link and its playlist, if this install has a
    Spotify app, and records the notice for each owner. Returns how many
    links went."""
    if not applies(conn):
        return 0
    # Imported here: playlist_sync imports a great deal, and it calls this.
    import playlist_sync

    rows = conn.execute(
        "SELECT id, owner_user_id FROM playlist_subscriptions WHERE provider = ? ORDER BY id",
        (PROVIDER_ID,)).fetchall()
    removed: dict[int, int] = {}
    for row in rows:
        playlist_sync.delete_subscription(conn, row["id"])
        removed[row["owner_user_id"]] = removed.get(row["owner_user_id"], 0) + 1
    for user_id, count in removed.items():
        # The latest removal is the one the bell tells: a link added while
        # the app was gone and removed again is a new occurrence.
        conn.execute(
            "UPDATE users SET spotify_links_removed_at = datetime('now'), "
            "spotify_links_removed = ? WHERE id = ?", (count, user_id))
    conn.commit()
    if rows:
        _log.info("removed %d Spotify playlist link(s): this install has a Spotify app", len(rows))
    return len(rows)
