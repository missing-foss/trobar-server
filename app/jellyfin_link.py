#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Jellyfin's Quick Connect for the library source: the admin approves a
six-digit code in a Jellyfin app instead of pasting an API key.

The flow (Jellyfin's QuickConnect API, measured on 10.11 and 12.2):
Trobar starts with POST /QuickConnect/Initiate and gets a code and a secret.
The admin enters the code in a Jellyfin app where they are signed in, under
Settings > Quick Connect. Polling GET /QuickConnect/Connect with the secret
then says it was approved, and POST /Users/AuthenticateWithQuickConnect
answers a token for that Jellyfin user. A code lives ten minutes. Within
them the secret can be exchanged again, so it is kept encrypted and never
logged, like the token.

The token is an ordinary sign-in of that user: Trobar shows in Jellyfin as one
of their devices, under the device id this install keeps. A second sign-in
from the same device id ends the first (measured), so each install makes its
own id. The token reads the connected user's own playlists and library, and
nothing of other users'. So while the source is connected, members' own
playlists are not read (playlist_sync.py): that still needs an API key. The
mirror target keeps its API key too: renaming or annotating a playlist (POST
/Items) is refused to a signed-in user, even an administrator (measured).

When an admin has turned Quick Connect off (Dashboard > General), starting
answers 401 "Quick connect is disabled": QuickConnectOff, and the page says
where to turn it on. Turning it off later ends no token.

A pasted API key stays possible. The two never hold at once: pasting replaces
a connected token, and connecting replaces a pasted key.

When the connected token is refused (401) by the very server it was given
for, the connection has ended (the device was removed, the user signed out
everywhere or changed their password): the token is dropped and the page says
so. A 401 from another server at the URL, or no answer at all, ends nothing.
"""

import json
import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone

import requests

import credential_store
import db

_log = logging.getLogger(__name__)

CLIENT = "Trobar"
VERSION = "1.0.0"
_TIMEOUT = 15

#: How long a code lives: Jellyfin's QuickConnectManager has Timeout = 10
#: (minutes), and an eleven-minute wait confirmed it.
CODE_MINUTES = 10

#: How often the server asks whether the code was approved.
POLL_SECONDS = 3

_DEVICE_ID = "jellyfin_device_id"              # one per install
URL = "jellyfin_url"
PASTED = ("jellyfin_api_key", "jellyfin_username", "jellyfin_user_id")
LINKED = "jellyfin_linked_token"               # encrypted
LINKED_USER_ID = "jellyfin_linked_user_id"
LINKED_ACCOUNT = "jellyfin_linked_account"     # the Jellyfin user name
LINKED_SERVER = "jellyfin_linked_server"       # the server's Id
LINKED_AT = "jellyfin_linked_at"               # ISO 8601, UTC
PENDING = "jellyfin_link_pending"              # JSON: code, secret (encrypted), expiry, URL
OUTCOME = "jellyfin_link_outcome"              # "ended", until the next Connect
OUTCOME_AT = "jellyfin_link_outcome_at"

CONNECTION_KEYS = (LINKED, LINKED_USER_ID, LINKED_ACCOUNT, LINKED_SERVER, LINKED_AT)
FLOW_KEYS = (PENDING, OUTCOME, OUTCOME_AT)

# credential_store binds each value to an owner and a field; these belong to
# the server, not to a person.
_SERVER = 0

ENDED = "ended"

#: Every change to the connection goes through this lock, and a change decided
#: on an answer from Jellyfin is made only if what it was decided on still
#: stands: a Disconnect, a pasted key or a new Connect made meanwhile wins.
_transition = threading.Lock()

#: The codes whose secret is being exchanged now. The page's check and the
#: watcher can both see an approval at once; a second exchange of the same
#: secret from the same device would end the first one's token (measured),
#: so only one caller exchanges it. Under _transition.
_exchanging: set[str] = set()


class LinkError(RuntimeError):
    """The Jellyfin server did not answer as measured."""


class QuickConnectOff(LinkError):
    """Quick Connect is turned off on the Jellyfin server."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(when: datetime) -> str:
    return when.isoformat(timespec="seconds")


def _parse_time(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _delete(conn, *keys: str) -> None:
    conn.executemany("DELETE FROM app_config WHERE key = ?", [(k,) for k in keys])


def _pending(conn) -> dict | None:
    raw = db.get_config(conn, PENDING)
    try:
        record = json.loads(raw) if raw else None
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def device_id(conn) -> str:
    """This install's device id at Jellyfin, made once."""
    found = db.get_config(conn, _DEVICE_ID)
    if found:
        return found
    made = f"trobar-{uuid.uuid4()}"
    db.set_config(conn, _DEVICE_ID, made)
    conn.commit()
    return made


def authorization(device: str, token: str | None = None) -> str:
    """The MediaBrowser Authorization header Jellyfin reads the client,
    device and token from."""
    found = f'MediaBrowser Client="{CLIENT}", Device="{CLIENT}", DeviceId="{device}", Version="{VERSION}"'
    return f'MediaBrowser Token="{token}", ' + found[len("MediaBrowser "):] if token else found


def linked_token(conn) -> str | None:
    """The connected user's token, or None."""
    return credential_store.decrypt(db.get_config(conn, LINKED), _SERVER, LINKED)


def config(conn) -> tuple[str, str, str] | None:
    """(url, token, user id) of the connection, or None when not connected."""
    found = linked_token(conn)
    if not found:
        return None
    return db.get_config(conn, URL) or "", found, db.get_config(conn, LINKED_USER_ID) or ""


def is_linked(conn) -> bool:
    return bool(db.get_config(conn, LINKED))


def state(conn) -> dict:
    """What the Administration page shows: one of "connected", "pending",
    "pasted", "ended" or "none", with what it needs. No token or secret is
    ever in it."""
    if linked_token(conn):
        return {"state": "connected", "connected_at": db.get_config(conn, LINKED_AT),
                "account": db.get_config(conn, LINKED_ACCOUNT) or ""}
    record = _pending(conn)
    if record is not None:
        return {"state": "pending", "code": str(record.get("code") or ""), "expires": record.get("expires")}
    if (db.get_config(conn, PASTED[0]) or "").strip():
        return {"state": "pasted"}
    if db.get_config(conn, OUTCOME) == ENDED:
        return {"state": ENDED, "at": db.get_config(conn, OUTCOME_AT) or ""}
    return {"state": "none"}


def _call(method: str, url: str, path: str, device: str, *, token: str | None = None,
          params: dict | None = None, json_body: dict | None = None):
    """One call to the Jellyfin server: (status, JSON body or None). Raises
    LinkError when it does not answer. The secret and the token go in the
    query or a header, never in a log line."""
    try:
        resp = requests.request(method, f"{url.rstrip('/')}{path}",
                                headers={"Authorization": authorization(device, token),
                                         "Accept": "application/json"},
                                params=params, json=json_body, timeout=_TIMEOUT)
    except requests.RequestException as e:
        raise LinkError(f"Jellyfin did not answer: {type(e).__name__}") from None
    try:
        body = resp.json() if resp.content else None
    except ValueError:
        body = None
    return resp.status_code, body


def server_at(url: str) -> str | None:
    """The Id of the Jellyfin server answering at url, or None.
    /System/Info/Public needs no sign-in."""
    if not url:
        return None
    try:
        resp = requests.get(f"{url.rstrip('/')}/System/Info/Public", headers={"Accept": "application/json"},
                            timeout=_TIMEOUT)
        resp.raise_for_status()
        found = resp.json().get("Id")
    except (requests.RequestException, ValueError, AttributeError):
        return None
    return found if isinstance(found, str) and found else None


def request_code(conn, url: str) -> dict:
    """Asks the Jellyfin server at url for a Quick Connect code, keeps it as
    pending with the URL it is for, and starts watching for the approval.
    Answers the new state(), with the code the page shows. Raises
    QuickConnectOff or LinkError."""
    status, body = _call("POST", url, "/QuickConnect/Initiate", device_id(conn))
    if status == 401:
        raise QuickConnectOff("Quick Connect is turned off on the server")
    if status >= 400:
        raise LinkError(f"Jellyfin answered {status}")
    code, secret = (body.get("Code"), body.get("Secret")) if isinstance(body, dict) else (None, None)
    if not isinstance(code, str) or not code or not isinstance(secret, str) or not secret:
        raise LinkError("Jellyfin's Quick Connect answer is missing a field")
    with _transition:
        db.set_config(conn, PENDING, json.dumps({
            "code": code, "secret": credential_store.encrypt(secret, _SERVER, PENDING),
            "expires": _iso(_now() + timedelta(minutes=CODE_MINUTES)), "url": url,
        }))
        _delete(conn, OUTCOME, OUTCOME_AT)
        conn.commit()
    watch()
    return state(conn)


def _approved(conn, record: dict, secret: str) -> None:
    """The code was approved: exchange the secret for the user's token and
    keep it as the connection. A failed exchange spends the code: back to
    Connect."""
    url = str(record.get("url") or "")
    device = device_id(conn)
    try:
        status, body = _call("POST", url, "/Users/AuthenticateWithQuickConnect", device,
                             json_body={"Secret": secret})
    except LinkError as e:
        _log.warning("Jellyfin Quick Connect not completed: %s", e)
        status, body = None, None
    user = body.get("User") if isinstance(body, dict) else None
    found = body.get("AccessToken") if isinstance(body, dict) else None
    user_id = user.get("Id") if isinstance(user, dict) else None
    token = found if isinstance(found, str) else ""
    who = user_id if isinstance(user_id, str) else ""
    account = str(user.get("Name") or "") if isinstance(user, dict) else ""
    complete = status == 200 and bool(token) and bool(who)
    if status is not None and not complete:
        _log.warning("Jellyfin Quick Connect not completed: answer %s", status)
    # The Id token_refused() compares against, read the way it reads it.
    server = (server_at(url) or str(body.get("ServerId") or "")) if complete else ""
    with _transition:
        lost = _pending(conn) != record
        if not lost:
            _delete(conn, PENDING)
        if complete and not lost:
            # A sign-in from the same device id has already ended an earlier
            # connection's token (measured), so there is nothing to sign out.
            db.set_config(conn, LINKED, credential_store.encrypt(token, _SERVER, LINKED))
            db.set_config(conn, LINKED_USER_ID, who)
            db.set_config(conn, LINKED_ACCOUNT, account)
            db.set_config(conn, LINKED_SERVER, server)
            db.set_config(conn, LINKED_AT, _iso(_now()))
            db.set_config(conn, URL, url)
            # The connected token replaces a pasted key: one credential in use.
            _delete(conn, *PASTED)
        conn.commit()
    if complete and lost:
        # A Disconnect, a pasted key or a new Connect came first.
        _logout(url, device, token)


def check_pending(conn) -> str:
    """Asks the server once about the pending code and acts on the answer.
    Answers the state() name after it."""
    record = _pending(conn)
    if record is None:
        return state(conn)["state"]
    expires = _parse_time(record.get("expires"))
    secret = credential_store.decrypt(record.get("secret"), _SERVER, PENDING)
    approved = False
    gone = not secret
    if secret:
        try:
            status, body = _call("GET", str(record.get("url") or ""), "/QuickConnect/Connect", device_id(conn),
                                 params={"secret": secret})
        except LinkError as e:
            _log.warning("Jellyfin Quick Connect not read: %s", e)
            status, body = None, None
        approved = status == 200 and isinstance(body, dict) and body.get("Authenticated") is True
        # 404: the server no longer knows the secret (expired, or restarted).
        gone = status == 404
    if approved and secret:
        code = str(record.get("code") or "")
        with _transition:
            mine = _pending(conn) == record and code not in _exchanging
            if mine:
                _exchanging.add(code)
        if mine:
            try:
                _approved(conn, record, secret)
            finally:
                with _transition:
                    _exchanging.discard(code)
    elif gone or expires is None or _now() >= expires:
        with _transition:
            if _pending(conn) == record:
                _delete(conn, PENDING)
                conn.commit()
    return state(conn)["state"]


def token_refused(conn, refused: str) -> bool:
    """The source got 401 with `refused`. When that is the connected token
    and the server answering at the URL is the one it was given for, the
    connection has ended: the token is dropped and the page says so.
    Answers whether it ended."""
    stored = db.get_config(conn, LINKED)
    if not refused or credential_store.decrypt(stored, _SERVER, LINKED) != refused:
        return False
    if server_at(db.get_config(conn, URL) or "") != db.get_config(conn, LINKED_SERVER):
        return False
    with _transition:
        if db.get_config(conn, LINKED) != stored:
            return False
        _delete(conn, *CONNECTION_KEYS)
        db.set_config(conn, OUTCOME, ENDED)
        db.set_config(conn, OUTCOME_AT, _iso(_now()))
        conn.commit()
    return True


def _connection_to_end(conn) -> tuple[str, str, str] | None:
    """(url, device, token) of the connection about to be dropped, to sign
    it out afterwards. Under _transition."""
    found = linked_token(conn)
    return (db.get_config(conn, URL) or "", device_id(conn), found) if found else None


def _logout(url: str, device: str, token: str) -> bool:
    """Signs the dropped token out, so Trobar leaves the user's devices.
    Best effort: a server that can't be reached keeps the device listed
    until the admin removes it. Answers whether the token no longer works:
    a 401 means it had ended already."""
    try:
        status, _body = _call("POST", url, "/Sessions/Logout", device, token=token)
    except LinkError as e:
        _log.warning("Jellyfin sign-out not sent: %s", e)
        return False
    return status < 400 or status == 401


def disconnect(conn) -> bool | None:
    """Forgets the connected token and a pending code, and signs the token
    out at the server. Answers whether that worked, or None when there
    was no token."""
    with _transition:
        stale = _connection_to_end(conn)
        _delete(conn, *CONNECTION_KEYS, *FLOW_KEYS)
        conn.commit()
    return _logout(*stale) if stale is not None else None


# The watcher: one thread while a code is pending. A thread, not a queued
# job: a job would hold a worker lane for up to the code's ten minutes.
_watch_lock = threading.Lock()
_watcher: threading.Thread | None = None
_stop = threading.Event()


def _still_pending(conn) -> bool:
    """Whether there is still a code to watch, Administration's or a
    member's on Profile (jellyfin_member.py). Each is bounded by its own
    expiry, even when every round fails, and one whose expiry can't be read
    is not watched."""
    import jellyfin_member  # it builds on this module
    if jellyfin_member.pending_users(conn):
        return True
    record = _pending(conn)
    deadline = _parse_time(record.get("expires")) if record else None
    return deadline is not None and _now() < deadline + timedelta(seconds=POLL_SECONDS)


def _watch_loop() -> None:
    global _watcher
    import jellyfin_member  # it builds on this module
    while not _stop.wait(POLL_SECONDS):
        conn = db.get_conn()
        try:
            try:
                if _pending(conn) is not None:
                    check_pending(conn)
            except Exception:  # noqa: BLE001 -- one bad round must not leave the code unwatched
                _log.exception("Jellyfin Quick Connect watch failed")
            for user_id in jellyfin_member.pending_users(conn):
                try:
                    jellyfin_member.check_pending(conn, user_id)
                except Exception:  # noqa: BLE001 -- one member's bad round must not stop the others
                    _log.exception("Jellyfin Quick Connect watch failed")
            # Decided under the lock watch() takes: a code asked for meanwhile
            # either is seen here or finds no watcher and starts one.
            with _watch_lock:
                if not _still_pending(conn):
                    _watcher = None
                    return
        finally:
            conn.close()


def watch() -> None:
    """Starts the watcher unless one runs."""
    global _watcher
    with _watch_lock:
        if _watcher is not None and _watcher.is_alive():
            return
        _stop.clear()
        _watcher = threading.Thread(target=_watch_loop, name="jellyfin-link", daemon=True)
        _watcher.start()


def stop_watching(timeout: float = 5.0) -> None:
    """Stops the watcher and waits for it (tests, shutdown)."""
    _stop.set()
    thread = _watcher
    if thread is not None:
        thread.join(timeout)


def resume(conn) -> None:
    """At start: drop members' codes that expired meanwhile, and watch a
    code left pending when the server stopped."""
    import jellyfin_member  # it builds on this module
    jellyfin_member.drop_expired(conn)
    if _pending(conn) is not None or jellyfin_member.pending_users(conn):
        watch()
