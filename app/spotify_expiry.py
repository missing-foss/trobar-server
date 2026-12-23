#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""How long a member's Spotify link lasts, and what happens when it ends.

Spotify ends every connection 6 months after the member authorised it, and
refreshing a token does not extend it; the token carries no date. Trobar
keeps the date it connected (`users.spotify_linked_at`), warns from 14 days
before the end, and asks a link made before it kept the date to reconnect
once.

A link that ends is treated like a disconnect, 5 days later: when a sync
finds the link refused (the 6 months are up, or the member removed Trobar
from their Spotify account), it stamps `spotify_link_rejected_at` and drops
the token, and the member's Spotify playlists are deleted 5 days after that
stamp unless they reconnect first (spotify_forget.py does the deleting). The
Spotify account's id and name stay until then: Keep a copy needs the id to
tell the member's own playlists from the ones they follow.

A link left without the app's credentials (an older version let an admin
empty them without ending the links) can't be used either. It gets the same
stamp, at startup, and keeps its token: if the admin enters the
credentials again within the 5 days, the stamp goes and the link works as
before. So does a link whose refresh Spotify refused because of the app's
own credentials (`invalid_client`: wrong or rotated), stamped by the sync:
the member's token is fine, and the admin entering the right credentials
restores it (`app_refused`)."""

import calendar
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import db

_log = logging.getLogger(__name__)

LINK_MONTHS = 6
WARN_DAYS = 14
DELETE_AFTER_DAYS = 5
# A refusal stamped this close to the end of the 6 months is the end of
# the 6 months: the sync that finds it runs some time after.
_EXPIRY_SLACK = timedelta(days=1)

_FORMAT = "%Y-%m-%d %H:%M:%S"


def _parse(sqlite_utc: str | None) -> datetime | None:
    if not sqlite_utc:
        return None
    try:
        return datetime.strptime(str(sqlite_utc)[:19], _FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _format(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime(_FORMAT)


def _add_months(when: datetime, months: int) -> datetime:
    """The same day `months` later; the month's last day when it has no
    such day (31 August + 6 months is 28 or 29 February)."""
    month0 = when.month - 1 + months
    year, month = when.year + month0 // 12, month0 % 12 + 1
    day = min(when.day, calendar.monthrange(year, month)[1])
    return when.replace(year=year, month=month, day=day)


def expires_at(linked_at: str | None) -> str | None:
    """When Spotify ends a link made at `linked_at`."""
    start = _parse(linked_at)
    return _format(_add_months(start, LINK_MONTHS)) if start else None


def delete_at(rejected_at: str | None) -> str | None:
    """When the playlists of a link that ended at `rejected_at` go."""
    end = _parse(rejected_at)
    return _format(end + timedelta(days=DELETE_AFTER_DAYS)) if end else None


def app_configured(conn) -> bool:
    return all((db.get_config(conn, key) or "").strip()
               for key in ("spotify_client_id", "spotify_client_secret"))


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def state(conn, user_id: int, now: datetime | None = None) -> dict:
    """What the Profile card and the bell say about the member's link.

    `linked_at`/`expires_at` while linked (None for a link made before the
    date was kept: `no_date`), `expiring` from 14 days before the end, and
    `ended` once the link can't be used: its time, when its playlists go,
    why (`expired`, `refused`, `no_app`, `app_refused`) and how many there
    are."""
    row = conn.execute(
        "SELECT spotify_refresh_token, spotify_linked_at, spotify_link_rejected_at FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    out: dict[str, Any] = {"linked_at": None, "expires_at": None, "expiring": False, "no_date": False, "ended": None}
    if row is None:
        return out
    rejected = row["spotify_link_rejected_at"]
    if rejected:
        if row["spotify_refresh_token"] is not None:
            # A kept token with the credentials set: only Spotify refusing
            # them leaves that, since saving them restores every such link.
            why = "app_refused" if app_configured(conn) else "no_app"
        else:
            end = _parse(expires_at(row["spotify_linked_at"]))
            stamped = _parse(rejected)
            why = "expired" if end and stamped and stamped >= end - _EXPIRY_SLACK else "refused"
        count = conn.execute(
            "SELECT COUNT(*) FROM playlists WHERE source_provider = 'spotify' AND owner_user_id = ?",
            (user_id,),
        ).fetchone()[0]
        out["ended"] = {"at": rejected, "delete_at": delete_at(rejected), "why": why, "playlists": count}
        return out
    if row["spotify_refresh_token"] is None:
        return out
    out["linked_at"] = row["spotify_linked_at"]
    out["expires_at"] = expires_at(row["spotify_linked_at"])
    end = _parse(out["expires_at"])
    if end is None:
        out["no_date"] = True
    else:
        out["expiring"] = _now(now) >= end - timedelta(days=WARN_DAYS)
    return out


def reconcile_app(conn, restore: bool = True) -> tuple[int, int]:
    """Matches the links to whether the app's credentials are set: without
    them, a link still holding its token is stamped as ended (its playlists
    go 5 days later); with them, such a link is restored. Returns (ended,
    restored). The caller commits.

    `restore=False` at startup: with the credentials set, a link that keeps
    its token and its stamp ended because Spotify refused those credentials
    (playlist_sync.py). Only the admin saving them again restores it, or a
    restart would start its 5 days again at every sync after it."""
    if app_configured(conn):
        if not restore:
            return 0, 0
        restored = conn.execute(
            "UPDATE users SET spotify_link_rejected_at = NULL "
            "WHERE spotify_refresh_token IS NOT NULL AND spotify_link_rejected_at IS NOT NULL"
        ).rowcount
        if restored:
            _log.info("the Spotify app's credentials are back: %d link(s) work again", restored)
        return 0, restored
    ended = conn.execute(
        "UPDATE users SET spotify_link_rejected_at = datetime('now') "
        "WHERE spotify_refresh_token IS NOT NULL AND spotify_link_rejected_at IS NULL"
    ).rowcount
    if ended:
        _log.info("no Spotify app credentials: %d link(s) end, their playlists go in 5 days", ended)
    return ended, 0
