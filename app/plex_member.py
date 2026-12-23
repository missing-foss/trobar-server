#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A member's own Plex account, connected from Profile.

The same PIN flow as Administration's (plex_link.py): the member signs in at
plex.tv and allows Trobar. Trobar asks plex.tv which servers the member's
account reaches and keeps only the key to the library's Plex server, the one
answering at the library source's URL. The playlist sync then reads the
member's own playlists with that key, as theirs.

Each member's connection is one row of plex_members. The key is encrypted
and bound to the member (credential_store.py), and no token is ever logged.

One Plex account belongs to one member. The account the library source
itself is connected with can't be a member's: its playlists are the
household's.

A key refused (401) by the server it was given for has ended: it is dropped
and Profile says so. The member's playlists stay until they connect again.
"""

import json
import logging
import sqlite3
from datetime import timedelta

import credential_store
import db
import plex_link

_log = logging.getLogger(__name__)

_FIELD = "plex_member_token"

ENDED = "ended"
NO_SERVER = "no_server"
TAKEN = "taken"
HOUSEHOLD = "household"
OUTCOMES = (ENDED, NO_SERVER, TAKEN, HOUSEHOLD)


class Unavailable(RuntimeError):
    """The library source isn't a Plex server."""


def source_url(conn) -> str:
    """The library source's Plex URL, or "" when the source isn't Plex."""
    if (db.get_config(conn, "provider") or "") != "plex":
        return ""
    return (db.get_config(conn, plex_link.SOURCE.url) or "").strip()


def _row(conn, user_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM plex_members WHERE user_id = ?", (user_id,)).fetchone()


def _pending(row) -> dict | None:
    try:
        record = json.loads(row["pending"]) if row is not None and row["pending"] else None
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def token(conn, user_id: int) -> str | None:
    """The member's key to the library's server, or None."""
    row = _row(conn, user_id)
    return credential_store.decrypt(row["token"], user_id, _FIELD) if row is not None and row["token"] else None


def connected(conn) -> list[dict]:
    """Every member with a key, as {"user_id", "token", "server_id"}. A key
    that can't be read any more (the key file changed) is left out."""
    found = []
    for row in conn.execute("SELECT user_id, token, server_id FROM plex_members WHERE token IS NOT NULL "
                            "ORDER BY user_id"):
        secret = credential_store.decrypt(row["token"], row["user_id"], _FIELD)
        if secret:
            found.append({"user_id": row["user_id"], "token": secret, "server_id": row["server_id"]})
    return found


def members(conn) -> set[int]:
    """Every member with a row: connected, waiting, or ended. Their Plex
    playlists stay when a sync can't read them."""
    return {r[0] for r in conn.execute("SELECT user_id FROM plex_members")}


def state(conn, user_id: int) -> dict:
    """What Profile shows: "connected", "pending", one of OUTCOMES, or
    "none". No token is ever in it."""
    row = _row(conn, user_id)
    if row is not None and row["token"] and token(conn, user_id):
        return {"state": "connected", "connected_at": row["connected_at"] or "",
                "account": row["account_name"] or ""}
    record = _pending(row)
    if record is not None:
        return {"state": "pending", "expires": record.get("expires"),
                "url": plex_link.auth_url(plex_link.client_identifier(conn), str(record.get("code") or ""))}
    if row is not None and row["outcome"] in OUTCOMES:
        return {"state": row["outcome"], "at": row["outcome_at"] or ""}
    return {"state": "none"}


def _upsert(conn, user_id: int, **values) -> None:
    conn.execute("INSERT OR IGNORE INTO plex_members (user_id) VALUES (?)", (user_id,))
    conn.execute(f"UPDATE plex_members SET {', '.join(f'{k} = ?' for k in values)} WHERE user_id = ?",
                 (*values.values(), user_id))


def request_pin(conn, user_id: int) -> dict:
    """Asks plex.tv for a PIN for this member and starts watching for their
    approval. Answers the new state(), whose url the page opens. Raises
    Unavailable, or plex_link.LinkError."""
    if not source_url(conn):
        raise Unavailable("the library source isn't Plex")
    client_id = plex_link.client_identifier(conn)
    data = plex_link._call("POST", plex_link._PINS_URL, plex_link._headers(client_id), {"strong": "true"})
    pin_id, code = (data.get("id"), data.get("code")) if isinstance(data, dict) else (None, None)
    expires = plex_link._parse_time(data.get("expiresAt")) if isinstance(data, dict) else None
    if not isinstance(pin_id, int) or not isinstance(code, str) or not code or expires is None:
        raise plex_link.LinkError("plex.tv's PIN answer is missing a field")
    with plex_link._transition:
        _upsert(conn, user_id, pending=json.dumps({"id": pin_id, "code": code, "expires": plex_link._iso(expires)}),
                outcome=None, outcome_at=None)
        conn.commit()
    plex_link.watch()
    return state(conn, user_id)


def _end(conn, user_id: int, outcome: str | None) -> None:
    """Drops the key and the PIN, keeping the outcome to show. Under
    plex_link._transition."""
    _upsert(conn, user_id, token=None, server_id=None, account_id=None, account_name=None, connected_at=None,
            pending=None, outcome=outcome, outcome_at=plex_link._iso(plex_link._now()) if outcome else None)


def _approved(conn, user_id: int, record: dict, account_token: str) -> None:
    """The PIN was allowed: keep the key to the library's server, or say why not."""
    client_id = plex_link.client_identifier(conn)
    try:
        servers = plex_link._servers(client_id, account_token)
    except plex_link.LinkError as e:
        _log.warning("Plex servers not read: %s", e)
        servers = None
    account_id, account_name = plex_link.account(client_id, account_token) if servers else ("", "")
    # The library's server: the one answering at its URL, else the one its
    # own connection was given for.
    here = (plex_link.server_at(source_url(conn)) or db.get_config(conn, plex_link.SOURCE.linked_server)
            if servers else None)
    match = next((s for s in servers or [] if here and s["id"] == here), None)
    with plex_link._transition:
        if _pending(_row(conn, user_id)) != record:
            return
        if servers is None:
            _end(conn, user_id, None)        # the PIN is spent: back to Connect
        elif match is None or not account_id:
            _end(conn, user_id, NO_SERVER)
        elif account_id == db.get_config(conn, plex_link.SOURCE.linked_account_id):
            _end(conn, user_id, HOUSEHOLD)
        elif conn.execute("SELECT 1 FROM plex_members WHERE account_id = ? AND user_id != ?",
                          (account_id, user_id)).fetchone():
            _end(conn, user_id, TAKEN)
        else:
            _upsert(conn, user_id, token=credential_store.encrypt(match["token"], user_id, _FIELD),
                    server_id=match["id"], account_id=account_id, account_name=account_name,
                    connected_at=plex_link._iso(plex_link._now()), pending=None, outcome=None, outcome_at=None)
        conn.commit()


def check_pending(conn, user_id: int) -> str:
    """Asks plex.tv once about the member's pending PIN and acts on the
    answer. Answers the state() name after it."""
    record = _pending(_row(conn, user_id))
    if record is None:
        return state(conn, user_id)["state"]
    expires = plex_link._parse_time(record.get("expires"))
    try:
        found = plex_link._call("GET", f"{plex_link._PINS_URL}/{int(str(record.get('id')))}",
                                plex_link._headers(plex_link.client_identifier(conn)))
    except (plex_link.LinkError, ValueError) as e:
        _log.warning("Plex PIN not read: %s", e)
        found = None
    account_token = found.get("authToken") if isinstance(found, dict) else None
    if isinstance(account_token, str) and account_token:
        _approved(conn, user_id, record, account_token)
    elif expires is None or plex_link._now() >= expires:
        with plex_link._transition:
            if _pending(_row(conn, user_id)) == record:
                _upsert(conn, user_id, pending=None)
                conn.commit()
    return state(conn, user_id)["state"]


def pending_users(conn) -> list[int]:
    """Members whose PIN is still worth asking about."""
    users = []
    for row in conn.execute("SELECT user_id, pending FROM plex_members WHERE pending IS NOT NULL"):
        record = _pending(row)
        deadline = plex_link._parse_time(record.get("expires")) if record else None
        if deadline is not None and plex_link._now() < deadline + timedelta(seconds=plex_link.POLL_SECONDS):
            users.append(row["user_id"])
    return users


def token_refused(conn, user_id: int, refused: str) -> bool:
    """The member's key got 401. When it is their stored key and the server
    at the library's URL is the one it was given for, the connection has
    ended. Answers whether it ended."""
    row = _row(conn, user_id)
    if not refused or row is None or not row["token"] \
            or credential_store.decrypt(row["token"], user_id, _FIELD) != refused:
        return False
    if plex_link.server_at(source_url(conn)) != row["server_id"]:
        return False
    with plex_link._transition:
        if (_row(conn, user_id) or {"token": None})["token"] != row["token"]:
            return False
        _end(conn, user_id, ENDED)
        conn.commit()
    return True


def disconnect(conn, user_id: int) -> None:
    """Forgets the member's key and PIN. Their Plex playlists leave Trobar at
    the next sync, as when an administrator removes a Jellyfin mapping.
    plex.tv has no call for this: the member removes Trobar under Authorized
    Devices."""
    with plex_link._transition:
        conn.execute("DELETE FROM plex_members WHERE user_id = ?", (user_id,))
        conn.commit()
