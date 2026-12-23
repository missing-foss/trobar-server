#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plex's Connect: the admin allows Trobar at plex.tv instead of pasting a token.

Two connections use it, each with its own keys (a Slot): the library source
(SOURCE) and the mirror target (MIRROR). They may point at the same server
or at two; connecting one never touches the other.

Plex documents a PIN flow ("Authenticating with Plex", developer.plex.tv):
the server asks plex.tv for a PIN, the admin signs in at app.plex.tv and
allows Trobar, and polling the PIN then answers a token for the admin's whole
Plex account. Trobar does not keep that one. It asks plex.tv which servers the
account reaches (`resources`), each with its own access token, and keeps only
the token of the server the library source reads, with that server's
machineIdentifier. The account token lives in memory for those two calls.

Which server: the one whose identifier answers at the Plex URL typed on the
page. When none does, an account with one server gets that one, and an
account with several is asked to pick.

A PIN can only be polled with the client identifier that made it (measured:
another one gets 404, error 1020), so each install keeps one, made the first
time it is needed. It is also the name under which Trobar is listed in the
account's Authorized Devices.

A pasted token stays possible, for a Plex server that can't reach plex.tv.
The two never hold at once: pasting replaces a connected token, and
connecting replaces a pasted one.

When the connected token is refused (401) by the very server it was given
for, the connection has ended (Trobar was removed from Authorized Devices, or
the account signed out everywhere): the token is dropped and the page says
so. A 401 from another server at the URL, or no answer at all, ends nothing.

The connected token and the servers on offer are encrypted at rest
(credential_store.py), and no token is ever logged.
"""

import json
import logging
import threading
import urllib.parse
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import requests

import credential_store
import db

_log = logging.getLogger(__name__)

PRODUCT = "Trobar"
_PINS_URL = "https://plex.tv/api/v2/pins"
_USER_URL = "https://clients.plex.tv/api/v2/user"
_RESOURCES_URL = "https://clients.plex.tv/api/v2/resources"
_AUTH_URL = "https://app.plex.tv/auth#?"
_TIMEOUT = 15

#: How often the server asks plex.tv whether the PIN was allowed: once a
#: second, as Plex's documentation does.
POLL_SECONDS = 1

#: How long a pick between servers waits for the admin.
CHOICE_MINUTES = 30

_CLIENT_ID = "plex_client_identifier"         # one per install, for every slot


@dataclass(frozen=True)
class Slot:
    """One connection's app_config keys. The pasted token and the URL keep
    the keys they always had."""
    name: str
    url: str
    pasted: str
    linked: str             # encrypted
    linked_server: str      # the server's machineIdentifier
    linked_name: str
    linked_account: str     # the Plex username that allowed it
    linked_account_id: str  # that account's uuid at plex.tv
    linked_at: str          # ISO 8601, UTC
    pending: str            # JSON: PIN id, code, expiry, the URL
    choice: str             # JSON: servers on offer, tokens encrypted
    outcome: str            # "ended" or "no_server", until the next Connect
    outcome_at: str

    @property
    def connection_keys(self) -> tuple[str, ...]:
        return (self.linked, self.linked_server, self.linked_name, self.linked_account,
                self.linked_account_id, self.linked_at)

    @property
    def flow_keys(self) -> tuple[str, ...]:
        return (self.pending, self.choice, self.outcome, self.outcome_at)


def _slot(name: str, prefix: str) -> Slot:
    return Slot(name, f"{prefix}_url", f"{prefix}_token", f"{prefix}_linked_token", f"{prefix}_linked_server",
                f"{prefix}_linked_server_name", f"{prefix}_linked_account", f"{prefix}_linked_account_id",
                f"{prefix}_linked_at",
                f"{prefix}_link_pending", f"{prefix}_link_choice", f"{prefix}_link_outcome",
                f"{prefix}_link_outcome_at")


SOURCE = _slot("source", "plex")
MIRROR = _slot("mirror", "mirror_plex")
SLOTS = (SOURCE, MIRROR)

# credential_store binds each value to an owner and a field; these belong to
# the server, not to a person.
_SERVER = 0

ENDED = "ended"
NO_SERVER = "no_server"

#: Every change to the connection goes through this lock, and a change decided
#: on an answer from plex.tv is made only if what it was decided on still
#: stands: a Disconnect, a pasted token or a new Connect made meanwhile wins.
#: One process serves the page and runs the watcher, so a module lock is enough.
_transition = threading.Lock()


class LinkError(RuntimeError):
    """plex.tv did not answer as documented."""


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


def _json_record(conn, key: str) -> dict | None:
    raw = db.get_config(conn, key)
    try:
        record = json.loads(raw) if raw else None
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def client_identifier(conn) -> str:
    """This install's identifier at plex.tv, made once."""
    found = db.get_config(conn, _CLIENT_ID)
    if found:
        return found
    made = str(uuid.uuid4())
    db.set_config(conn, _CLIENT_ID, made)
    conn.commit()
    return made


def linked_token(conn, slot: Slot = SOURCE) -> str | None:
    """The connected server's token, or None."""
    return credential_store.decrypt(db.get_config(conn, slot.linked), _SERVER, slot.linked)


def token(conn, slot: Slot = SOURCE) -> str:
    """The token the connection sends: the connected one, else the pasted one."""
    return linked_token(conn, slot) or (db.get_config(conn, slot.pasted) or "").strip()


def auth_url(client_id: str, code: str) -> str:
    """Where the admin allows Trobar, as Plex's documentation builds it."""
    return _AUTH_URL + urllib.parse.urlencode({
        "clientID": client_id, "code": code, "context[device][product]": PRODUCT,
    })


def state(conn, slot: Slot = SOURCE) -> dict:
    """What the Administration page shows: one of "connected", "pending",
    "choose", "pasted", "ended", "no_server" or "none", with what it needs.
    No token is ever in it."""
    if linked_token(conn, slot):
        return {"state": "connected", "connected_at": db.get_config(conn, slot.linked_at),
                "account": db.get_config(conn, slot.linked_account) or "",
                "server_name": db.get_config(conn, slot.linked_name) or ""}
    record = _json_record(conn, slot.pending)
    if record is not None:
        return {"state": "pending", "expires": record.get("expires"),
                "url": auth_url(client_identifier(conn), str(record.get("code") or ""))}
    choice = _json_record(conn, slot.choice)
    if choice is not None:
        return {"state": "choose", "account": choice.get("account") or "", "expires": choice.get("expires"),
                "servers": [{"id": s.get("id"), "name": s.get("name"), "owned": bool(s.get("owned")),
                             "owner": s.get("owner") or ""} for s in choice.get("servers") or []]}
    if (db.get_config(conn, slot.pasted) or "").strip():
        return {"state": "pasted"}
    outcome = db.get_config(conn, slot.outcome)
    if outcome in (ENDED, NO_SERVER):
        return {"state": outcome, "at": db.get_config(conn, slot.outcome_at) or ""}
    return {"state": "none"}


def _headers(client_id: str, account_token: str | None = None) -> dict:
    headers = {"Accept": "application/json", "X-Plex-Product": PRODUCT,
               "X-Plex-Client-Identifier": client_id}
    if account_token:
        headers["X-Plex-Token"] = account_token
    return headers


def _call(method: str, url: str, headers: dict, params: dict | None = None):
    """One call to plex.tv, its JSON body or LinkError. The token goes in a
    header, never in the URL, so it stays out of every log on the way."""
    try:
        resp = requests.request(method, url, headers=headers, params=params, timeout=_TIMEOUT)
    except requests.RequestException as e:
        raise LinkError(f"plex.tv did not answer: {type(e).__name__}") from None
    if resp.status_code >= 400:
        raise LinkError(f"plex.tv answered {resp.status_code}")
    try:
        return resp.json()
    except ValueError:
        raise LinkError("plex.tv's answer is not JSON") from None


def request_pin(conn, plex_url: str, slot: Slot = SOURCE) -> dict:
    """Asks plex.tv for a PIN, keeps it as pending with the Plex URL it is
    for, and starts watching for the admin's approval. Answers the new
    state(), whose url the page opens. Raises LinkError."""
    client_id = client_identifier(conn)
    data = _call("POST", _PINS_URL, _headers(client_id), {"strong": "true"})
    pin_id, code = (data.get("id"), data.get("code")) if isinstance(data, dict) else (None, None)
    expires = _parse_time(data.get("expiresAt")) if isinstance(data, dict) else None
    if not isinstance(pin_id, int) or not isinstance(code, str) or not code or expires is None:
        raise LinkError("plex.tv's PIN answer is missing a field")
    with _transition:
        db.set_config(conn, slot.pending, json.dumps({
            "id": pin_id, "code": code, "expires": _iso(expires), "plex_url": plex_url,
        }))
        _delete(conn, slot.choice, slot.outcome, slot.outcome_at)
        conn.commit()
    watch()
    return state(conn, slot)


def _servers(client_id: str, account_token: str) -> list[dict]:
    """The servers the account reaches, each with its own token."""
    found = _call("GET", _RESOURCES_URL, _headers(client_id, account_token), {"includeHttps": "1"})
    servers = []
    for r in found if isinstance(found, list) else []:
        if not isinstance(r, dict) or "server" not in str(r.get("provides") or "").split(","):
            continue
        machine, server_token = r.get("clientIdentifier"), r.get("accessToken")
        if isinstance(machine, str) and machine and isinstance(server_token, str) and server_token:
            servers.append({"id": machine, "name": str(r.get("name") or machine), "token": server_token,
                            "owned": bool(r.get("owned")), "owner": str(r.get("sourceTitle") or "")})
    return servers


def account(client_id: str, account_token: str) -> tuple[str, str]:
    """The account's (uuid, username) at plex.tv, each "" when not read.
    The uuid is the field python-plexapi reads from the same call."""
    try:
        found = _call("GET", _USER_URL, _headers(client_id, account_token))
    except LinkError as e:
        _log.warning("Plex account not read: %s", e)
        return "", ""
    if not isinstance(found, dict):
        return "", ""
    return str(found.get("uuid") or ""), str(found.get("username") or found.get("title") or "")


def server_at(plex_url: str) -> str | None:
    """The machineIdentifier of the Plex server answering at plex_url, or
    None. /identity needs no token."""
    if not plex_url:
        return None
    try:
        resp = requests.get(f"{plex_url.rstrip('/')}/identity", headers={"Accept": "application/json"},
                            timeout=_TIMEOUT)
        resp.raise_for_status()
        found = resp.json().get("MediaContainer", {}).get("machineIdentifier")
    except (requests.RequestException, ValueError, AttributeError):
        return None
    return found if isinstance(found, str) and found else None


def _connect(conn, slot: Slot, plex_url: str, server: dict, account: str, account_id: str = "") -> None:
    """Keeps the one server's token as the connection. Under _transition."""
    db.set_config(conn, slot.linked, credential_store.encrypt(server["token"], _SERVER, slot.linked))
    db.set_config(conn, slot.linked_server, server["id"])
    db.set_config(conn, slot.linked_name, server["name"])
    db.set_config(conn, slot.linked_account, account)
    if account_id:
        db.set_config(conn, slot.linked_account_id, account_id)
    else:
        _delete(conn, slot.linked_account_id)
    db.set_config(conn, slot.linked_at, _iso(_now()))
    if plex_url:
        db.set_config(conn, slot.url, plex_url)
    # The connected token replaces a pasted one: one token in use.
    _delete(conn, slot.pasted, *slot.flow_keys)


def _approved(conn, slot: Slot, record: dict, account_token: str) -> None:
    """The PIN was allowed: find the server and connect, or offer a pick."""
    client_id = client_identifier(conn)
    plex_url = str(record.get("plex_url") or "")
    try:
        servers = _servers(client_id, account_token)
    except LinkError as e:
        # The PIN is spent either way: back to Connect.
        _log.warning("Plex servers not read: %s", e)
        servers = None
    account_id, account_name = account(client_id, account_token) if servers else ("", "")
    here = server_at(plex_url) if servers else None
    with _transition:
        if _json_record(conn, slot.pending) != record:
            return
        if servers is None:
            _delete(conn, slot.pending)
        elif not servers:
            _delete(conn, slot.pending)
            db.set_config(conn, slot.outcome, NO_SERVER)
            db.set_config(conn, slot.outcome_at, _iso(_now()))
        else:
            match = next((s for s in servers if s["id"] == here), None)
            if match is None and len(servers) == 1:
                match = servers[0]
            if match is not None:
                _connect(conn, slot, plex_url, match, account_name, account_id)
            else:
                db.set_config(conn, slot.choice, json.dumps({
                    "account": account_name, "account_id": account_id, "plex_url": plex_url,
                    "expires": _iso(_now() + timedelta(minutes=CHOICE_MINUTES)),
                    "servers": [{**{k: v for k, v in s.items() if k != "token"},
                                 "token": credential_store.encrypt(s["token"], _SERVER, slot.choice)}
                                for s in servers],
                }))
                _delete(conn, slot.pending)
        conn.commit()


def check_pending(conn, slot: Slot = SOURCE) -> str:
    """Asks plex.tv once about the pending PIN and acts on the answer.
    Answers the state() name after it."""
    record = _json_record(conn, slot.pending)
    if record is None:
        return state(conn, slot)["state"]
    expires = _parse_time(record.get("expires"))
    try:
        found = _call("GET", f"{_PINS_URL}/{int(str(record.get('id')))}", _headers(client_identifier(conn)))
    except (LinkError, ValueError) as e:
        _log.warning("Plex PIN not read: %s", e)
        found = None
    account_token = found.get("authToken") if isinstance(found, dict) else None
    if isinstance(account_token, str) and account_token:
        _approved(conn, slot, record, account_token)
    elif expires is None or _now() >= expires:
        with _transition:
            if _json_record(conn, slot.pending) == record:
                _delete(conn, slot.pending)
                conn.commit()
    return state(conn, slot)["state"]


def choose(conn, server_id: str, slot: Slot = SOURCE) -> bool:
    """The admin picked one of the servers on offer. False when it isn't on
    offer (any more)."""
    with _transition:
        choice = _json_record(conn, slot.choice)
        expires = _parse_time(choice.get("expires")) if choice else None
        if choice is None or expires is None or _now() >= expires:
            if choice is not None:
                _delete(conn, slot.choice)
                conn.commit()
            return False
        picked = next((s for s in choice.get("servers") or [] if s.get("id") == server_id), None)
        if picked is None:
            return False
        server_token = credential_store.decrypt(picked.get("token"), _SERVER, slot.choice)
        if not server_token:
            return False
        _connect(conn, slot, str(choice.get("plex_url") or ""),
                 {"id": picked["id"], "name": str(picked.get("name") or picked["id"]), "token": server_token},
                 str(choice.get("account") or ""), str(choice.get("account_id") or ""))
        conn.commit()
    return True


def token_refused(conn, refused: str, slot: Slot = SOURCE) -> bool:
    """The connection got 401 with `refused`. When that is its connected
    token and the server answering at its URL is the one it was given for,
    the connection has ended: the token is dropped and the page says so.
    Answers whether it ended."""
    stored = db.get_config(conn, slot.linked)
    if not refused or credential_store.decrypt(stored, _SERVER, slot.linked) != refused:
        return False
    if server_at(db.get_config(conn, slot.url) or "") != db.get_config(conn, slot.linked_server):
        return False
    with _transition:
        if db.get_config(conn, slot.linked) != stored:
            return False
        _delete(conn, *slot.connection_keys)
        db.set_config(conn, slot.outcome, ENDED)
        db.set_config(conn, slot.outcome_at, _iso(_now()))
        conn.commit()
    return True


def disconnect(conn, slot: Slot = SOURCE) -> None:
    """Forgets the connected token, a pending PIN and a pick on offer. plex.tv
    has no call for this: the admin removes Trobar under Authorized Devices."""
    with _transition:
        _delete(conn, *slot.connection_keys, *slot.flow_keys)
        conn.commit()


def set_pasted(conn, plex_url: str, pasted: str, slot: Slot = SOURCE) -> None:
    """Saves a pasted token with its URL. It replaces a connected one."""
    with _transition:
        db.set_config(conn, slot.url, plex_url)
        db.set_config(conn, slot.pasted, pasted)
        _delete(conn, *slot.connection_keys, *slot.flow_keys)
        conn.commit()


# The watcher: one thread, for every slot, while a PIN is pending. A thread,
# not a queued job: a job would hold a worker lane for up to the PIN's 30
# minutes.
_watch_lock = threading.Lock()
_watcher: threading.Thread | None = None
_stop = threading.Event()


def _still_pending(conn) -> bool:
    """Whether a slot, or a member on Profile (plex_member.py), still has a
    PIN to watch. Each is bounded by its own expiry, even when every round
    fails, and one whose expiry can't be read is not watched."""
    import plex_member  # it builds on this module
    if plex_member.pending_users(conn):
        return True
    for slot in SLOTS:
        record = _json_record(conn, slot.pending)
        deadline = _parse_time(record.get("expires")) if record else None
        if deadline is not None and _now() < deadline + timedelta(seconds=POLL_SECONDS):
            return True
    return False


def _watch_loop() -> None:
    global _watcher
    import plex_member  # it builds on this module
    while not _stop.wait(POLL_SECONDS):
        conn = db.get_conn()
        try:
            for slot in SLOTS:
                try:
                    if _json_record(conn, slot.pending) is not None:
                        check_pending(conn, slot)
                except Exception:  # noqa: BLE001 -- one bad round must not leave the PIN unwatched
                    _log.exception("Plex PIN watch failed")
            for user_id in plex_member.pending_users(conn):
                try:
                    plex_member.check_pending(conn, user_id)
                except Exception:  # noqa: BLE001 -- one member's bad round must not stop the others
                    _log.exception("Plex PIN watch failed")
            # Decided under the lock watch() takes: a PIN asked for meanwhile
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
        _watcher = threading.Thread(target=_watch_loop, name="plex-link", daemon=True)
        _watcher.start()


def stop_watching(timeout: float = 5.0) -> None:
    """Stops the watcher and waits for it (tests, shutdown)."""
    _stop.set()
    thread = _watcher
    if thread is not None:
        thread.join(timeout)


def resume(conn) -> None:
    """At start: watch a PIN left pending when the server stopped."""
    import plex_member  # it builds on this module
    if any(_json_record(conn, slot.pending) is not None for slot in SLOTS) or plex_member.pending_users(conn):
        watch()
