#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A member confirms their own Jellyfin account from Profile, by Quick Connect.

Until now an administrator matched each member to a Jellyfin user by hand
(users.jellyfin_user_id). Here the member does it: Trobar asks the library's
Jellyfin server for a Quick Connect code, the member enters it in a Jellyfin
app where they are signed in as themselves, and the Jellyfin user who
approved it is theirs. The same flow as Administration's (jellyfin_link.py).

Trobar keeps no key of the member's. The approval's token is used once, to
read who approved, and then signed out. Each confirmation signs in under a
device id of its own, never the install's: a second sign-in from one device
id ends the first (measured), and that would end the library source's own
connection. The member's playlists are still read with the server's API key,
as with a mapping made by an administrator (playlist_sync.py).

One Jellyfin user belongs to one member. The user the library source or the
mirror reads as can't be a member's: its playlists are the household's.

Each member's confirmation is one row of jellyfin_members: the code in
flight, the user they confirmed, and the last refusal ("taken",
"household"). The mapping itself stays users.jellyfin_user_id, which an
administrator can still change: a confirmation counts only while the
mapping is still the user it confirmed.
"""

import json
import logging
import sqlite3
import uuid
from datetime import timedelta

import credential_store
import db
import jellyfin_link

_log = logging.getLogger(__name__)

_FIELD = "jellyfin_member_secret"

TAKEN = "taken"
HOUSEHOLD = "household"
OUTCOMES = (TAKEN, HOUSEHOLD)


class Unavailable(RuntimeError):
    """The library source isn't a Jellyfin server read with an API key."""


def source_url(conn) -> str:
    """The library source's Jellyfin URL, or "" when members can't confirm
    an account: the source isn't Jellyfin, or it is connected by Quick
    Connect, which reads no member's playlists."""
    if (db.get_config(conn, "provider") or "") != "jellyfin" or jellyfin_link.is_linked(conn):
        return ""
    if not (db.get_config(conn, jellyfin_link.PASTED[0]) or "").strip():
        return ""
    return (db.get_config(conn, jellyfin_link.URL) or "").strip()


def _row(conn, user_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM jellyfin_members WHERE user_id = ?", (user_id,)).fetchone()


def _pending(row) -> dict | None:
    try:
        record = json.loads(row["pending"]) if row is not None and row["pending"] else None
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def _mapped(conn, user_id: int) -> str | None:
    row = conn.execute("SELECT jellyfin_user_id FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["jellyfin_user_id"] if row is not None else None


def state(conn, user_id: int) -> dict:
    """What Profile shows: "confirmed" (by the member), "mapped" (by an
    administrator), "pending", one of OUTCOMES, or "none". While pending or
    refused, "mapped" says whether the member has a Jellyfin user all the
    same. No secret is ever in it."""
    row = _row(conn, user_id)
    mapped = _mapped(conn, user_id)
    record = _pending(row)
    if record is not None:
        return {"state": "pending", "code": str(record.get("code") or ""), "expires": record.get("expires"),
                "mapped": bool(mapped)}
    if row is not None and row["outcome"] in OUTCOMES:
        return {"state": row["outcome"], "at": row["outcome_at"] or "", "mapped": bool(mapped)}
    if mapped and row is not None and row["confirmed_id"] == mapped:
        return {"state": "confirmed", "account": row["account_name"] or "", "confirmed_at": row["confirmed_at"] or ""}
    if mapped:
        return {"state": "mapped"}
    return {"state": "none"}


def _upsert(conn, user_id: int, **values) -> None:
    conn.execute("INSERT OR IGNORE INTO jellyfin_members (user_id) VALUES (?)", (user_id,))
    conn.execute(f"UPDATE jellyfin_members SET {', '.join(f'{k} = ?' for k in values)} WHERE user_id = ?",
                 (*values.values(), user_id))


def request_code(conn, user_id: int) -> dict:
    """Asks the library's Jellyfin server for a Quick Connect code for this
    member and starts watching for their approval. Answers the new state(),
    with the code. Raises Unavailable, jellyfin_link.QuickConnectOff or
    jellyfin_link.LinkError."""
    url = source_url(conn)
    if not url:
        raise Unavailable("the library source isn't Jellyfin read with an API key")
    device = f"trobar-member-{uuid.uuid4()}"
    status, body = jellyfin_link._call("POST", url, "/QuickConnect/Initiate", device)
    if status == 401:
        raise jellyfin_link.QuickConnectOff("Quick Connect is turned off on the server")
    if status >= 400:
        raise jellyfin_link.LinkError(f"Jellyfin answered {status}")
    code, secret = (body.get("Code"), body.get("Secret")) if isinstance(body, dict) else (None, None)
    if not isinstance(code, str) or not code or not isinstance(secret, str) or not secret:
        raise jellyfin_link.LinkError("Jellyfin's Quick Connect answer is missing a field")
    expires = jellyfin_link._now() + timedelta(minutes=jellyfin_link.CODE_MINUTES)
    with jellyfin_link._transition:
        _upsert(conn, user_id, pending=json.dumps({
            "code": code, "secret": credential_store.encrypt(secret, user_id, _FIELD),
            "device": device, "expires": jellyfin_link._iso(expires), "url": url,
        }), outcome=None, outcome_at=None)
        conn.commit()
    jellyfin_link.watch()
    return state(conn, user_id)


def _household(conn) -> set[str]:
    """The Jellyfin users Trobar itself reads as: the library source's and
    the mirror's."""
    found = {db.get_config(conn, jellyfin_link.PASTED[2]), db.get_config(conn, "mirror_jellyfin_user_id")}
    return {value for value in found if value}


def _approved(conn, user_id: int, record: dict, secret: str) -> None:
    """The code was approved: read who approved it, sign that token out, and
    keep the user as the member's, or say why not. A failed exchange spends
    the code: back to Confirm."""
    url, device = str(record.get("url") or ""), str(record.get("device") or "")
    try:
        status, body = jellyfin_link._call("POST", url, "/Users/AuthenticateWithQuickConnect", device,
                                           json_body={"Secret": secret})
    except jellyfin_link.LinkError as e:
        _log.warning("Jellyfin confirmation not completed: %s", e)
        status, body = None, None
    user = body.get("User") if isinstance(body, dict) else None
    token = body.get("AccessToken") if isinstance(body, dict) else None
    who = user.get("Id") if isinstance(user, dict) else None
    account = str(user.get("Name") or "") if isinstance(user, dict) else ""
    if isinstance(token, str) and token:
        # Trobar keeps nothing of the sign-in: it leaves the member's devices.
        jellyfin_link._logout(url, device, token)
    complete = status == 200 and isinstance(who, str) and bool(who)
    if status is not None and not complete:
        _log.warning("Jellyfin confirmation not completed: answer %s", status)
    with jellyfin_link._transition:
        if _pending(_row(conn, user_id)) != record:
            return                           # Cancel or a new code came first
        now = jellyfin_link._iso(jellyfin_link._now())
        if not complete:
            _upsert(conn, user_id, pending=None)
        elif who in _household(conn):
            _upsert(conn, user_id, pending=None, outcome=HOUSEHOLD, outcome_at=now)
        elif conn.execute("SELECT 1 FROM users WHERE jellyfin_user_id = ? AND id != ?",
                          (who, user_id)).fetchone():
            _upsert(conn, user_id, pending=None, outcome=TAKEN, outcome_at=now)
        else:
            conn.execute("UPDATE users SET jellyfin_user_id = ? WHERE id = ?", (who, user_id))
            _upsert(conn, user_id, pending=None, outcome=None, outcome_at=None,
                    confirmed_id=who, account_name=account, confirmed_at=now)
        conn.commit()


def check_pending(conn, user_id: int) -> str:
    """Asks the server once about the member's pending code and acts on the
    answer. Answers the state() name after it."""
    record = _pending(_row(conn, user_id))
    if record is None:
        return state(conn, user_id)["state"]
    expires = jellyfin_link._parse_time(record.get("expires"))
    secret = credential_store.decrypt(record.get("secret"), user_id, _FIELD)
    approved, gone = False, not secret
    if secret:
        try:
            status, body = jellyfin_link._call("GET", str(record.get("url") or ""), "/QuickConnect/Connect",
                                               str(record.get("device") or ""), params={"secret": secret})
        except jellyfin_link.LinkError as e:
            _log.warning("Jellyfin confirmation not read: %s", e)
            status, body = None, None
        approved = status == 200 and isinstance(body, dict) and body.get("Authenticated") is True
        # 404: the server no longer knows the secret (expired, or restarted).
        gone = status == 404
    if approved and secret:
        # The page's check and the watcher can see the approval at once; the
        # secret is exchanged once.
        key = f"member:{user_id}:{record.get('code')}"
        with jellyfin_link._transition:
            mine = _pending(_row(conn, user_id)) == record and key not in jellyfin_link._exchanging
            if mine:
                jellyfin_link._exchanging.add(key)
        if mine:
            try:
                _approved(conn, user_id, record, secret)
            finally:
                with jellyfin_link._transition:
                    jellyfin_link._exchanging.discard(key)
    elif gone or expires is None or jellyfin_link._now() >= expires:
        with jellyfin_link._transition:
            if _pending(_row(conn, user_id)) == record:
                _upsert(conn, user_id, pending=None)
                conn.commit()
    return state(conn, user_id)["state"]


def pending_users(conn) -> list[int]:
    """Members whose code is still worth asking about."""
    users = []
    for row in conn.execute("SELECT user_id, pending FROM jellyfin_members WHERE pending IS NOT NULL"):
        record = _pending(row)
        deadline = jellyfin_link._parse_time(record.get("expires")) if record else None
        if deadline is not None and \
                jellyfin_link._now() < deadline + timedelta(seconds=jellyfin_link.POLL_SECONDS):
            users.append(row["user_id"])
    return users


def drop_expired(conn) -> None:
    """Drops every code past its expiry: one left when the server stopped
    is not kept until its member looks."""
    with jellyfin_link._transition:
        for row in conn.execute("SELECT user_id, pending FROM jellyfin_members WHERE pending IS NOT NULL").fetchall():
            record = _pending(row)
            deadline = jellyfin_link._parse_time(record.get("expires")) if record else None
            if deadline is None or jellyfin_link._now() >= deadline:
                conn.execute("UPDATE jellyfin_members SET pending = NULL WHERE user_id = ?", (row["user_id"],))
        conn.commit()


def cancel(conn, user_id: int) -> dict:
    """Drops the member's pending code and the last refusal; a mapping
    stays. Answers the new state()."""
    with jellyfin_link._transition:
        _upsert(conn, user_id, pending=None, outcome=None, outcome_at=None)
        conn.commit()
    return state(conn, user_id)


def remove(conn, user_id: int) -> None:
    """Forgets the member's Jellyfin user, however it was matched, and the
    confirmation. At the next sync their Jellyfin playlists stop syncing as
    theirs, as when an administrator removes the mapping."""
    with jellyfin_link._transition:
        conn.execute("DELETE FROM jellyfin_members WHERE user_id = ?", (user_id,))
        conn.execute("UPDATE users SET jellyfin_user_id = NULL WHERE id = ?", (user_id,))
        conn.commit()
