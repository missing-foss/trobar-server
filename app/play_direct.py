#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phones that send their plays to ListenBrainz, Maloja and Last.fm themselves.

Off by default, and per person: only once they turn on "Let my phones send
plays themselves" does a phone of theirs get a copy of their own keys for
ListenBrainz and Maloja, and only over an encrypted connection.

Last.fm signs every request with the install's API account secret, not
anything of the person's. So Last.fm is handed out only while an admin also
turns on "Phones may send to Last.fm with this server's Last.fm app" (off by
default): the phone then gets that account's key and shared secret with the
person's own Last.fm session, under the same rules as the other keys.

Each key handed out is logged (which phone, which service, when), never the
key itself, and so is the phone saying it deleted its copy. A phone deletes
its copies when the switch goes off, when a service is turned off or its key
can no longer be handed out, and when it is unpaired.

A phone keeps its copies current by the stamp beside each service in
GET /api/app/plays: a stamp that changes means the key or the address it
goes with changed, and the phone fetches it again. A stamp is a hash of the
stored, encrypted value, so it says nothing about the key.

A play a phone has already sent to a service carries that service in its
`sent` marks when it reaches the server (device_plays.record), and the
server's forwarding skips that service for that play (play_forward).
"""

import hashlib
import logging

import credential_store
import db
import lastfm
import listenbrainz
import play_forward

_log = logging.getLogger(__name__)

# The services a phone can send to itself.
TARGETS = ("listenbrainz", "maloja", "lastfm")

# What a phone gets when it names no services: what App API 12 phones can
# use. Last.fm goes only to a phone that asks for it by name, so a phone
# that can't use the secret never holds it.
DEFAULT_TARGETS = ("listenbrainz", "maloja")

# The admin's switch: may phones get the install's Last.fm API account.
LASTFM_PHONES_CONFIG = "lastfm_phones"


def _lastfm_base(conn) -> str:
    return db.get_config(conn, "lastfm_api_base") or lastfm.API_BASE


def lastfm_phones(conn) -> bool:
    """Whether the admin lets phones send to Last.fm with this server's
    Last.fm app: the switch on, the API account there to hand out, and an
    https API address (a secret never travels in clear text)."""
    return (db.get_config(conn, LASTFM_PHONES_CONFIG) == "1" and play_forward.lastfm_app(conn) is not None
            and _lastfm_base(conn).lower().startswith("https://"))


def set_lastfm_phones(conn, on: bool) -> None:
    """The admin's switch. Off, each phone is told at its next contact to
    delete its Last.fm copy (stamps() answers null for it)."""
    db.set_config(conn, LASTFM_PHONES_CONFIG, "1" if on else "0")


def is_allowed(conn, user_id: int) -> bool:
    row = conn.execute("SELECT phones_send_plays FROM users WHERE id = ?", (user_id,)).fetchone()
    return bool(row and row[0])


def set_allowed(conn, user_id: int, allowed: bool, commit: bool = True) -> None:
    """The person's switch. Turning it off asks each phone to delete its
    copies at its next contact; the log says when each one did."""
    conn.execute("UPDATE users SET phones_send_plays = ? WHERE id = ?", (1 if allowed else 0, user_id))
    if commit:
        conn.commit()


def _stamp(target: str, *parts) -> str:
    h = hashlib.sha256(target.encode())
    for part in parts:
        h.update(b"\0" + (part or "").encode())
    return h.hexdigest()[:16]


def _sources(conn, user_id: int) -> dict:
    """target -> (stored row values) for each service a phone may hold a key
    for right now: the switch on, the service on and set up, and, for Maloja,
    an https address (a key never travels in clear text, from the phone
    either). Last.fm also needs the admin's switch, and an https API base."""
    if not is_allowed(conn, user_id):
        return {}
    status = play_forward.status(conn, user_id)
    row = conn.execute(
        "SELECT maloja_url, maloja_api_key_enc, listenbrainz_username, listenbrainz_token_enc, "
        "lastfm_session_enc FROM users WHERE id = ?", (user_id,)).fetchone()
    out = {}
    if status["listenbrainz"]["on"] and status["listenbrainz"]["ready"]:
        base = db.get_config(conn, "listenbrainz_api_base") or listenbrainz.API_BASE
        out["listenbrainz"] = {"enc": row["listenbrainz_token_enc"], "base": base}
    if (status["maloja"]["on"] and status["maloja"]["ready"]
            and (row["maloja_url"] or "").lower().startswith("https://")):
        out["maloja"] = {"enc": row["maloja_api_key_enc"], "base": row["maloja_url"]}
    if status["lastfm"]["on"] and status["lastfm"]["ready"] and lastfm_phones(conn):
        # The stamp covers the app's key and secret too: a new API account
        # means a new copy.
        app_key = db.get_config(conn, "lastfm_app_api_key") or ""
        app_secret_enc = db.get_config(conn, play_forward.APP_SECRET_CONFIG) or ""
        out["lastfm"] = {"enc": row["lastfm_session_enc"], "base": _lastfm_base(conn),
                         "extra": (app_key, app_secret_enc)}
    return out


def stamps(conn, user_id: int) -> dict:
    """target -> the stamp of the key a phone may hold for it, or None when
    it may hold none: the phone deletes its copy then. No key in it."""
    sources = _sources(conn, user_id)
    return {t: (_source_stamp(t, sources[t]) if t in sources else None) for t in TARGETS}


def _source_stamp(target: str, src: dict) -> str:
    return _stamp(target, src["enc"], src["base"], *src.get("extra", ()))


# Each service's key, by its name in the encryption context.
_CREDENTIAL_NAMES = {"listenbrainz": "listenbrainz_token", "maloja": "maloja_api_key", "lastfm": "lastfm_session"}


def hand_out(conn, user_id: int, device, wanted=DEFAULT_TARGETS) -> dict:
    """The keys this person's phone may hold now, for the device the request
    came from, each logged. {target: {...}}; an empty dict when there is
    nothing to hand out. The caller checks the switch and the connection
    first. Only the services in `wanted`. A key that can't be decrypted is
    left out. Commits."""
    out = {}
    for target, src in _sources(conn, user_id).items():
        if target not in wanted:
            continue
        value = credential_store.decrypt(src["enc"], user_id, _CREDENTIAL_NAMES[target])
        if not value:
            continue
        stamp = _source_stamp(target, src)
        if target == "listenbrainz":
            out[target] = {"api_base": src["base"], "token": value, "stamp": stamp}
        elif target == "maloja":
            out[target] = {"url": src["base"], "key": value, "stamp": stamp}
        else:
            app = play_forward.lastfm_app(conn)
            if app is None:
                continue
            out[target] = {"api_base": src["base"], "api_key": app["key"], "secret": app["secret"],
                           "session": value, "stamp": stamp}
        conn.execute("INSERT INTO play_key_handouts (user_id, device_id, device_name, target) "
                     "VALUES (?, ?, ?, ?)", (user_id, device["id"], device["name"], target))
    conn.commit()
    return out


def dropped(conn, device_id: int, targets=TARGETS, commit: bool = True) -> None:
    """The phone says it deleted its copies of these services' keys."""
    marks = ",".join("?" * len(targets))
    conn.execute(f"UPDATE play_key_handouts SET dropped_at = datetime('now') "
                 f"WHERE device_id = ? AND dropped_at IS NULL AND target IN ({marks})",
                 (device_id, *targets))
    if commit:
        conn.commit()


def holding(conn, user_id: int) -> list[dict]:
    """The person's paired phones that hold a copy, by the log: each with
    the services and when it last copied one, newest first. Never a key."""
    rows = conn.execute(
        "SELECT h.device_id, d.name, h.target, MAX(h.handed_at) AS handed_at "
        "FROM play_key_handouts h JOIN devices d ON d.id = h.device_id "
        "WHERE h.user_id = ? AND h.dropped_at IS NULL GROUP BY h.device_id, h.target", (user_id,)).fetchall()
    phones: dict[int, dict] = {}
    for r in rows:
        phone = phones.setdefault(r["device_id"], {"device_id": r["device_id"], "name": r["name"],
                                                   "services": [], "copied_at": r["handed_at"]})
        phone["services"].append(r["target"])
        phone["copied_at"] = max(phone["copied_at"], r["handed_at"])
    for phone in phones.values():
        phone["services"].sort(key=TARGETS.index)
    return sorted(phones.values(), key=lambda p: p["copied_at"], reverse=True)
