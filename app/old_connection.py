# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The connection of the library source a switch leaves: what the review step
says about it, and forgetting it when the admin chooses to.

A source's connection outlives the switch, so coming back needs nothing
typed. describe() reads what Trobar holds and what else depends on it;
forget() drops it. A playlist mirror to the same kind of server has its own
connection (mirror_*), which neither touches. Music Assistant is the
exception: it is read whatever the source is, and its mirror shares the one
connection."""

import logging
import sqlite3

import db
import jellyfin_link
import plex_link
import plex_member
import roon_client

_log = logging.getLogger(__name__)

# The settings each source's connection is stored in. Plex's and Jellyfin's
# connected keys are dropped by their own modules, which hold their locks.
_KEYS: dict[str, tuple[str, ...]] = {
    "roon": ("roon_host", "roon_port"),
    "subsonic": ("subsonic_url", "subsonic_username", "subsonic_password"),
    "jellyfin": (jellyfin_link.URL, *jellyfin_link.PASTED),
    "emby": ("emby_url", "emby_api_key", "emby_username", "emby_user_id"),
    "plex": (plex_link.SOURCE.url, plex_link.SOURCE.pasted),
    "lms": ("lms_url", "lms_username", "lms_password"),
    "music_assistant": ("music_assistant_url", "music_assistant_token"),
}

_MIRROR_CONFIG = {
    "subsonic": db.get_mirror_subsonic_config,
    "jellyfin": db.get_mirror_jellyfin_config,
    "emby": db.get_mirror_emby_config,
    "plex": db.get_mirror_plex_config,
}


def _linked(conn: sqlite3.Connection, source: str) -> bool:
    """Whether the source was connected with Connect Plex or Quick Connect."""
    if source == "plex":
        return plex_link.linked_token(conn) is not None
    return source == "jellyfin" and jellyfin_link.linked_token(conn) is not None


def _mirrored(conn: sqlite3.Connection, source: str) -> bool:
    if source == "music_assistant":
        return conn.execute(
            "SELECT EXISTS(SELECT 1 FROM playlists WHERE music_assistant_mirror_enabled = 1)").fetchone()[0] == 1
    return source in _MIRROR_CONFIG and _MIRROR_CONFIG[source]() is not None


def _members(conn: sqlite3.Connection, source: str) -> list[dict]:
    """The members who connected their own account, with a key kept here."""
    if source != "plex":
        return []
    return [{"id": r["id"], "name": r["username"]} for r in conn.execute(
        "SELECT u.id, u.username FROM plex_members m JOIN users u ON u.id = m.user_id "
        "WHERE m.token IS NOT NULL ORDER BY u.username COLLATE NOCASE")]


def members_to_forget(choice: object) -> set[int] | None:
    """Reads a switch's `old_connection` choice: the members whose keys go
    with the connection, or None to keep it. Raises ValueError for a choice
    that isn't one, so a caller can refuse before anything changes."""
    if choice is None:
        return None
    if not isinstance(choice, dict):
        raise ValueError("old_connection is not an object")
    if choice.get("remove") is not True:
        return None
    members = choice.get("members")
    if members is None:
        return set()
    if not isinstance(members, list) or any(type(i) is not int for i in members):
        raise ValueError("old_connection.members is not a list of ids")
    return set(members)


def describe(conn: sqlite3.Connection, source: str) -> dict | None:
    """What the review step says about `source`'s connection, or None when
    Trobar holds none (Filesystem never has one). No credential is in it.
    `keep` is the choice to preselect."""
    keys = _KEYS.get(source, ())
    linked = _linked(conn, source)
    held = linked or any((db.get_config(conn, k) or "").strip() for k in keys)
    if source == "roon":
        held = held or roon_client.TOKEN_FILE.exists()
    members = _members(conn, source)
    if not held and not members:
        return None
    return {"linked": linked, "mirror": _mirrored(conn, source), "members": members,
            "keep": bool(members) or source == "music_assistant"}


def forget(conn: sqlite3.Connection, source: str, member_ids: set[int]) -> dict:
    """Drops `source`'s connection, and the keys of the members in
    `member_ids`: those the admin was shown, so nobody's goes unannounced.
    Call it once `source` is no longer the library source. Answers what the
    last step says: `signed_out` is False when Jellyfin couldn't be reached
    to sign Trobar out, True when it was, and None when there was no
    sign-in to end."""
    linked = _linked(conn, source)
    members = [m for m in _members(conn, source) if m["id"] in member_ids]
    signed_out = None
    for member in members:
        plex_member.disconnect(conn, member["id"])
    if source == "plex":
        plex_link.disconnect(conn)
    elif source == "jellyfin":
        signed_out = jellyfin_link.disconnect(conn)
    elif source == "roon":
        roon_client.forget_pairing()
    for key in _KEYS.get(source, ()):
        db.set_config(conn, key, None)
    conn.commit()
    _log.info("forgot the %s connection, and the keys of %d members", source, len(members))
    return {"linked": linked, "signed_out": signed_out, "members": [m["name"] for m in members]}
