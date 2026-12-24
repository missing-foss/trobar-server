#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AcoustID's Connect: a user key that the admin approves at acoustid.org.

From 1 January 2027 AcoustID refuses a lookup without a user key. An admin can
paste one (Administration > Configuration, as before), or connect: the server
asks AcoustID for a link (request_link), the admin approves it at acoustid.org,
and the key the server was given starts working. Until then it is *pending*:
AcoustID refuses it with the same error as a wrong key, so a pending key is
kept apart and never reaches a lookup.

Lookups stay opt-in. Trobar ships an application key, but nothing is sent to
AcoustID until the server has a user key (connected or pasted). An install that
set its own application key and no user key goes on looking up as it did, until
AcoustID refuses that.

A linked key works only with the application key it was requested under, so
changing the application key ends the connection. A pasted key works with any.

The linked and pending keys are encrypted at rest (credential_store.py), and no
key is ever logged.
"""

import json
import logging
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone

import requests

import credential_store
import db

_log = logging.getLogger(__name__)

#: Trobar's own application key, registered at acoustid.org for Trobar. It
#: ships in the code, as AcoustID's documentation asks, so it is not a secret.
SHIPPED_APP_KEY = "VT3KCvoyTu"

_REQUEST_LINK_URL = "https://api.acoustid.org/v2/user/request_link"
# Where AcoustID sends the admin to approve a link (measured: https://acoustid.org/link?code=...).
_LINK_HOST = "acoustid.org"
_LINK_STATUS_URL = "https://api.acoustid.org/v2/user/link_status"
_TIMEOUT = 30

#: How often the server asks whether a pending link was approved. AcoustID
#: asks for "every few seconds".
POLL_SECONDS = 5

#: AcoustID's limits on request_link's parameters.
_DEVICE_MAX = 100
_RETURN_URL_MAX = 2000

# app_config keys. The application key and the pasted user key keep the keys
# they always had.
OWN_APP_KEY = "acoustid_api_key"
PASTED_USER_KEY = "acoustid_user_key"
_LINKED = "acoustid_linked_key"            # encrypted
_LINKED_APP = "acoustid_linked_app_key"    # which application key it was requested under
_LINKED_AT = "acoustid_linked_at"          # ISO 8601, UTC
_PENDING = "acoustid_link_pending"         # JSON: encrypted key, application key, code, url, expires
_OUTCOME = "acoustid_link_outcome"         # "declined" or "ended", until the next Connect
_OUTCOME_AT = "acoustid_link_outcome_at"   # when it happened: ISO 8601, UTC

# credential_store binds each value to an owner and a field; these belong to
# the server, not to a person.
_SERVER = 0

DECLINED = "declined"
ENDED = "ended"

#: link_status states, and what AcoustID says to do on each: drop the key and
#: ask before requesting another, or drop it and go back to Connect.
_DROP_ASK_FIRST = {"declined", "revoked"}
_DROP_REQUEST_NEW = {"expired", "unknown"}
#: A connected key refused with error 6 has ended when AcoustID answers one of these.
_CONNECTION_GONE = {"revoked", "expired", "unknown"}

#: Every change to the connection goes through this lock, and a change decided
#: on an answer from AcoustID is made only if what it was decided on still
#: stands: a Disconnect, a pasted key or a new Connect made while link_status
#: was being asked wins over the answer. One process serves the page and runs
#: the watcher, so a module lock is enough.
_transition = threading.Lock()


class LinkError(RuntimeError):
    """AcoustID did not give a link: no answer, or not the documented one."""


def app_key(conn) -> str:
    """The application key in use: the install's own when it set one, else
    Trobar's."""
    return (db.get_config(conn, OWN_APP_KEY) or "").strip() or SHIPPED_APP_KEY


def own_app_key_set(conn) -> bool:
    return bool((db.get_config(conn, OWN_APP_KEY) or "").strip())


def linked_key(conn) -> str | None:
    """The connected user key, or None."""
    return credential_store.decrypt(db.get_config(conn, _LINKED), _SERVER, _LINKED)


def user_key(conn) -> str | None:
    """The user key lookups send: the connected one, else the pasted one."""
    return linked_key(conn) or (db.get_config(conn, PASTED_USER_KEY) or "").strip() or None


def lookup_keys(conn) -> tuple[str, str | None] | None:
    """(application key, user key) for a lookup, or None when lookups are off.

    On with a user key. Also on, without one, for an install that set its own
    application key: it looked up before Connect existed, and goes on until
    AcoustID refuses that (error 21). Never on Trobar's key alone: the shipped
    key must not start sending fingerprints from an install that never asked."""
    user = user_key(conn)
    if user:
        return app_key(conn), user
    if own_app_key_set(conn):
        return app_key(conn), None
    return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _pending_record(conn) -> dict | None:
    raw = db.get_config(conn, _PENDING)
    try:
        record = json.loads(raw) if raw else None
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def state(conn) -> dict:
    """What the Administration page shows: one of "connected", "pending",
    "pasted", "declined", "ended" or "none", with what that state needs."""
    out = {"own_app_key": own_app_key_set(conn)}
    if linked_key(conn):
        return {**out, "state": "connected", "connected_at": db.get_config(conn, _LINKED_AT)}
    record = _pending_record(conn)
    if record is not None:
        return {**out, "state": "pending", "code": record.get("code"), "url": record.get("url"),
                "expires": record.get("expires")}
    if (db.get_config(conn, PASTED_USER_KEY) or "").strip():
        return {**out, "state": "pasted"}
    outcome = db.get_config(conn, _OUTCOME)
    return {**out, "state": outcome if outcome in (DECLINED, ENDED) else "none"}


def _delete(conn, *keys: str) -> None:
    conn.executemany("DELETE FROM app_config WHERE key = ?", [(k,) for k in keys])


def _clear_pending(conn) -> None:
    _delete(conn, _PENDING)


def _clear_linked(conn) -> None:
    _delete(conn, _LINKED, _LINKED_APP, _LINKED_AT)


def _set_outcome(conn, outcome: str) -> None:
    db.set_config(conn, _OUTCOME, outcome)
    db.set_config(conn, _OUTCOME_AT, _now().isoformat(timespec="seconds"))


def ended_at(conn) -> str | None:
    """When AcoustID last ended the connection, while the page still says so
    (until the next Connect, a pasted key or a Disconnect); else None."""
    if db.get_config(conn, _OUTCOME) != ENDED:
        return None
    return db.get_config(conn, _OUTCOME_AT) or ""


def _headers(app: str, user: str | None = None) -> dict:
    # Imported here: fingerprint imports this module.
    from fingerprint import _USER_AGENT
    headers = {"Acoustid-App-Key": app, "User-Agent": _USER_AGENT}
    if user:
        headers["Acoustid-User-Key"] = user
    return headers


def _call(url: str, headers: dict, params: dict) -> dict:
    """One call. The keys go in headers, never in the URL, so they stay out of
    every log on the way. LinkError when the answer isn't a usable one."""
    try:
        resp = requests.get(url, params={"format": "json", **params}, headers=headers, timeout=_TIMEOUT)
        data = resp.json()
    except (requests.RequestException, ValueError) as e:
        raise LinkError(f"AcoustID did not answer: {type(e).__name__}") from None
    if not isinstance(data, dict) or data.get("status") != "ok":
        error = data.get("error") if isinstance(data, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        raise LinkError(f"AcoustID refused the request (error {code})")
    return data


def _is_acoustid_link(url) -> bool:
    """An https address on acoustid.org itself, as AcoustID gives: no other
    scheme, host, port or credentials."""
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    # The whole netloc, so a port, user or password is refused with the host.
    return parts.scheme == "https" and parts.netloc == _LINK_HOST


def request_link(conn, device: str, return_url: str | None) -> dict:
    """Asks AcoustID for a link, keeps the key it gives straight away (as its
    documentation asks) in the pending slot, and starts watching for the
    approval. Answers the new state(). Raises LinkError."""
    app = app_key(conn)
    params = {"device": device[:_DEVICE_MAX]}
    if return_url and len(return_url) <= _RETURN_URL_MAX:
        params["return_url"] = return_url
    data = _call(_REQUEST_LINK_URL, _headers(app), params)
    found_user = data.get("user")
    user: dict = found_user if isinstance(found_user, dict) else {}
    found_link = user.get("link")
    link: dict = found_link if isinstance(found_link, dict) else {}
    key, code, url, expires = user.get("apikey"), link.get("code"), link.get("url"), link.get("expires")
    if not (isinstance(key, str) and key and code and url and _parse_time(expires)):
        raise LinkError("AcoustID's link answer is missing a field")
    if not _is_acoustid_link(url):
        # The page opens it in a tab of the admin's own origin and shows it
        # as a link: an answer must not be able to put a script there.
        raise LinkError("AcoustID's link is not an acoustid.org address")
    with _transition:
        db.set_config(conn, _PENDING, json.dumps({
            "key": credential_store.encrypt(key, _SERVER, _PENDING), "app": app,
            "code": code, "url": url, "expires": expires,
        }))
        _delete(conn, _OUTCOME, _OUTCOME_AT)
        conn.commit()
    watch()
    return state(conn)


def _link_status(app: str, key: str) -> str | None:
    """The key's state at AcoustID, or None when that can't be read now."""
    try:
        data = _call(_LINK_STATUS_URL, _headers(app, key), {})
    except LinkError as e:
        _log.warning("AcoustID link status not read: %s", e)
        return None
    found = data.get("key")
    return found.get("state") if isinstance(found, dict) else None


def check_pending(conn) -> str:
    """Asks AcoustID once about the pending link and does what its
    documentation says for the answer. Answers the state() name after it."""
    record = _pending_record(conn)
    if record is None:
        return state(conn)["state"]
    key = credential_store.decrypt(record.get("key"), _SERVER, _PENDING)
    expires = _parse_time(record.get("expires"))
    app = record.get("app") or app_key(conn)
    if key is None or expires is None:
        # Can't be read back (the credential key changed): it can't be used.
        with _transition:
            if _pending_record(conn) == record:
                _clear_pending(conn)
                conn.commit()
        return state(conn)["state"]
    found = _link_status(app, key)
    with _transition:
        # The call took a while: act only on the link it was asked about.
        if _pending_record(conn) != record:
            return state(conn)["state"]
        if found == "approved":
            db.set_config(conn, _LINKED, credential_store.encrypt(key, _SERVER, _LINKED))
            db.set_config(conn, _LINKED_APP, app)
            db.set_config(conn, _LINKED_AT, _now().isoformat(timespec="seconds"))
            # The connected key replaces a pasted one: one user key in use.
            _delete(conn, PASTED_USER_KEY)
            _clear_pending(conn)
        elif found in _DROP_ASK_FIRST:
            _clear_pending(conn)
            _set_outcome(conn, DECLINED)
        elif found in _DROP_REQUEST_NEW or _now() >= expires:
            # Expired or unknown: back to Connect, nothing to explain. The same
            # once the link's time is up, whatever could be read.
            _clear_pending(conn)
        conn.commit()
    return state(conn)["state"]


def linked_key_refused(conn) -> bool:
    """A lookup was refused with error 6 while a connected key was in use:
    asks AcoustID once whether the connection still stands. When it doesn't
    (disconnected at acoustid.org, a year unused, unknown), the key is dropped,
    the page says the connection ended, and this answers True. False when the
    key is still approved or its state can't be read: it is then refused like
    any other key."""
    stored = db.get_config(conn, _LINKED)
    key = credential_store.decrypt(stored, _SERVER, _LINKED)
    if key is None:
        return False
    if _link_status(db.get_config(conn, _LINKED_APP) or app_key(conn), key) not in _CONNECTION_GONE:
        return False
    with _transition:
        if db.get_config(conn, _LINKED) != stored:
            # Disconnected, replaced or connected again meanwhile.
            return False
        _clear_linked(conn)
        _set_outcome(conn, ENDED)
        conn.commit()
    return True


def disconnect(conn) -> None:
    """Forgets the connected or pending key. AcoustID has no call for an
    application to revoke its own key: the admin removes it at acoustid.org."""
    with _transition:
        _clear_linked(conn)
        _clear_pending(conn)
        _delete(conn, _OUTCOME, _OUTCOME_AT)
        conn.commit()


def set_own_app_key(conn, value: str | None) -> None:
    """Saves the install's own application key (blank: Trobar's is used). A
    connected key requested under another application key no longer works, so
    the connection ends, and a pending link made under another is dropped."""
    with _transition:
        db.set_config(conn, OWN_APP_KEY, (value or "").strip() or None)
        linked_app = db.get_config(conn, _LINKED_APP)
        if linked_app and linked_app != app_key(conn):
            _clear_linked(conn)
            _set_outcome(conn, ENDED)
        record = _pending_record(conn)
        if record is not None and record.get("app") != app_key(conn):
            _clear_pending(conn)
        conn.commit()


def set_pasted_key(conn, value: str | None) -> None:
    """Saves a pasted user key (blank clears it). A pasted key replaces a
    connected or pending one."""
    with _transition:
        pasted = (value or "").strip() or None
        db.set_config(conn, PASTED_USER_KEY, pasted)
        if pasted:
            _clear_linked(conn)
            _clear_pending(conn)
            _delete(conn, _OUTCOME, _OUTCOME_AT)
        conn.commit()


# The watcher: one thread, while a link is pending. A thread, not a queued job:
# a job would hold a worker lane for up to the link's 15 minutes.
_watch_lock = threading.Lock()
_watcher: threading.Thread | None = None
_stop = threading.Event()


def _watch_loop() -> None:
    # Bounded by the link's own expiry, even when every round fails.
    deadline: datetime | None = None
    while not _stop.wait(POLL_SECONDS):
        conn = db.get_conn()
        try:
            record = _pending_record(conn)
            deadline = _parse_time(record.get("expires")) if record else deadline
            if check_pending(conn) != "pending":
                return
        except Exception:  # noqa: BLE001 -- one bad round must not leave the link unwatched
            _log.exception("AcoustID link watch failed")
        finally:
            conn.close()
        if deadline is None or _now() >= deadline + timedelta(seconds=POLL_SECONDS):
            return


def watch() -> None:
    """Starts the watcher unless one runs."""
    global _watcher
    with _watch_lock:
        if _watcher is not None and _watcher.is_alive():
            return
        _stop.clear()
        _watcher = threading.Thread(target=_watch_loop, name="acoustid-link", daemon=True)
        _watcher.start()


def stop_watching(timeout: float = 5.0) -> None:
    """Stops the watcher and waits for it (tests, shutdown)."""
    _stop.set()
    thread = _watcher
    if thread is not None:
        thread.join(timeout)


def resume(conn) -> None:
    """At start: watch a link left pending when the server stopped."""
    if _pending_record(conn) is not None:
        watch()
