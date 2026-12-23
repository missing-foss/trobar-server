# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What needs someone to act, for the header's bell.

Computed, not stored: every call builds the list from the state that already
says so (source health, job rows, the profile's links, a device's unknown
entries), so a notification ends the moment its condition does and there is
no history to go stale. The one thing stored is a person's dismissals.

Each notification has a stable `key` (what it is about) and an `instance`
(which occurrence of it). A dismissal records both: it hides that occurrence
only, so a problem that clears and comes back shows again. The instance is
the condition's start time where one is kept, else the value that changes
when the condition does (a job's id, a count).

Two audiences. Everyone gets what concerns their own accounts, devices and
invitations ("mine"); an admin also gets what concerns the whole server
("server"). Nothing in "mine" names anyone else, and a member's list never
holds "server".
"""

import logging
import sqlite3
import threading
import time
from typing import Callable

from flask import Blueprint, abort, jsonify, request

import db
import emby_client
import jellyfin_client
import lastfm
import lastfm_keys
import lidarr_client
import music_assistant_client
import settings
import source_health
import spotify_expiry
import subsonic_client
import user_profile
import write_lock_guard
from web_common import _active_provider, _is_admin, get_current_user_id

_log = logging.getLogger(__name__)

ERROR = "error"
WARNING = "warning"
INFO = "info"

_FINGERPRINT_JOB = "fingerprint_backfill"
# A failed job's error, as the list shows it: one line, this long at most.
_ERROR_MAX = 200
# jobs._run_claimed writes "<exception class>: <text>" as last_error.
_KEY_REFUSED = "KeyRefused:"


# The kinds that ask an outside service (a history service, the library
# source, a mirror target, Lidarr, Music Assistant) keep its answer this long.
# The bell asks every minute from every open page; without this, so would
# Trobar ask each service. The header's dots and the Status page still ask
# live, so a change shows there first and here within this time.
CACHE_SECONDS = 300

_cache: dict[tuple, tuple[float, object]] = {}
_cache_lock = threading.Lock()

# Set by main: the caller's history services as their own status routes
# answer them, {"lastfm": {...}, "koito": {...}, ...}. It needs the request,
# and those routes live in main, which imports this module.
history_answers: Callable[[], dict] | None = None


def _cached(key: tuple, compute):
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    value = compute()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _note(key: str, instance, kind: str, severity: str, since: str | None, target: dict, **params) -> dict:
    return {"key": key, "instance": str(instance), "kind": kind, "severity": severity,
            "since": since, "target": target, "params": params}


def _target(tab: str, sub: str | None = None, field: str | None = None) -> dict:
    return {"tab": tab, "sub": sub, "field": field}


def _own_sources(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """The caller's own listing or linked account that keeps failing, named
    by its kind and provider only."""
    rows = conn.execute(
        "SELECT key, kind, provider, failing_since, consecutive_failures FROM source_health "
        "WHERE alerting = 1 AND user_id = ? AND kind IN (?, ?) ORDER BY key",
        (user_id, source_health.MEMBER_LISTING, source_health.LINKED_ACCOUNT),
    ).fetchall()
    return [_note(f"source:{r['key']}", r["failing_since"], "source_failing", ERROR, r["failing_since"],
                  _target("profile", "account", "profile-section-streaming"), source=r["kind"], provider=r["provider"],
                  runs=r["consecutive_failures"])
            for r in rows]


def _all_sources(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """For an admin: every alerting source except their own, which is in
    their "mine" already."""
    rows = conn.execute(
        "SELECT h.key, h.kind, h.provider, h.failing_since, h.consecutive_failures, u.username, "
        "s.title AS link_title "
        "FROM source_health h LEFT JOIN users u ON u.id = h.user_id "
        "LEFT JOIN playlist_subscriptions s ON s.id = h.subscription_id "
        "WHERE h.alerting = 1 AND (h.user_id IS NULL OR h.user_id != ? OR h.kind NOT IN (?, ?)) "
        "ORDER BY h.key",
        (user_id, source_health.MEMBER_LISTING, source_health.LINKED_ACCOUNT),
    ).fetchall()
    return [_note(f"source:{r['key']}", r["failing_since"], "source_failing", ERROR, r["failing_since"],
                  _target("status", "health", "status-source-health"), source=r["kind"], provider=r["provider"],
                  runs=r["consecutive_failures"],
                  account=r["link_title"] if r["kind"] == source_health.PUBLIC_LINK else r["username"])
            for r in rows]


def _rejected_links(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """A Tidal link a sync found refused, and cleared: said until the person
    connects again (Add a streaming account offers Tidal again), or
    disconnects, which clears the stamp. Each refusal is
    its own occurrence, so a dismissed one comes back if it happens again.
    Spotify's is _spotify_link's."""
    row = conn.execute("SELECT tidal_link_rejected_at FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None or not row["tidal_link_rejected_at"]:
        return []
    at = row["tidal_link_rejected_at"]
    return [_note("account:tidal:rejected", at, "account_reconnect", ERROR, at,
                  _target("profile", "account", "profile-streaming-add"), service="tidal", why="rejected")]


def _spotify_link(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """The member's Spotify link nearing its 6 months, made before Trobar
    kept its date, or ended with its playlists due to go (spotify_expiry.py).
    An ended one is said whatever the admin's switch: the deletion comes
    either way. The others only while Spotify is on, as Reconnect needs it.
    Each link is its own occurrence: a reconnect or a new refusal says it
    again after a dismissal."""
    link = spotify_expiry.state(conn, user_id)
    target = _target("profile", "account", "profile-spotify")
    ended = link["ended"]
    if ended:
        return [_note("account:spotify:rejected", ended["at"], "spotify_link", ERROR, ended["at"], target,
                      state="ended", why=ended["why"], delete_at=ended["delete_at"], count=ended["playlists"])]
    if db.get_config(conn, "experimental_spotify_enabled") != "1":
        return []
    if link["no_date"]:
        return [_note("account:spotify:no_date", "1", "spotify_link", WARNING, None, target, state="no_date")]
    if link["expiring"]:
        return [_note("account:spotify:expiring", link["linked_at"], "spotify_link", WARNING, None, target,
                      state="expiring", expires_at=link["expires_at"])]
    return []


def _tidal_sharing(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    profile = user_profile._profile_dict(conn, user_id)
    if not profile["tidal_needs_reconnect"]:
        return []
    return [_note("account:tidal:sharing", "1", "account_reconnect", WARNING, None,
                  _target("profile", "account", "profile-tidal-reconnect"), service="tidal", why="sharing")]


def _spotify_mirrors_stopped(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """The caller's Spotify playlists whose mirrors a sync stopped because
    their account didn't make them (spotify_mirror.py). Said once: the
    latest stop is the occurrence, so dismissing it hides it until another
    playlist's mirrors are stopped."""
    row = conn.execute(
        "SELECT COUNT(*) AS n, MAX(spotify_mirrors_stopped_at) AS at FROM playlists "
        "WHERE owner_user_id = ? AND source_provider = 'spotify' AND spotify_mirrors_stopped_at IS NOT NULL",
        (user_id,),
    ).fetchone()
    if not row["n"]:
        return []
    return [_note("spotify:mirrors_stopped", row["at"], "spotify_mirrors_stopped", INFO, row["at"],
                  _target("playlists"), count=row["n"])]


def _spotify_links_removed(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """The caller's Spotify playlist links that Trobar removed because the
    install has a Spotify app (spotify_public_removal.py). Said once: the
    removal's time is the occurrence, so dismissing it hides it until
    another removal."""
    row = conn.execute(
        "SELECT spotify_links_removed_at AS at, spotify_links_removed AS n FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row is None or row["at"] is None:
        return []
    return [_note("spotify:links_removed", row["at"], "spotify_links_removed", INFO, row["at"],
                  _target("playlists"), count=row["n"])]


def _invitations(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """Each Tidal playlist shared with the caller and not yet answered, while
    sharing is on: the Profile lists them only then. Who shared it and its
    title, as the invitation on the Profile shows them."""
    if db.get_config(conn, "tidal_playlists_write") != "1":
        return []
    rows = conn.execute(
        "SELECT t.id, t.title, t.created_at, u.username AS owner FROM tidal_shares t "
        "JOIN users u ON u.id = t.owner_user_id "
        "WHERE t.recipient_user_id = ? AND t.status = 'pending' ORDER BY t.id",
        (user_id,),
    ).fetchall()
    return [_note(f"invitation:tidal:{r['id']}", r["id"], "tidal_invitation", INFO, r["created_at"],
                  _target("profile", "account", "profile-tidal-shares"), owner=r["owner"], title=r["title"])
            for r in rows]


def _device_reviews(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, unknown_track_count FROM devices "
        "WHERE owner_user_id = ? AND unknown_track_count > 0 ORDER BY name, id",
        (user_id,),
    ).fetchall()
    return [_note(f"device:{r['id']}:review", r["unknown_track_count"], "device_review", INFO, None,
                  _target("devices", None, f"device-{r['id']}"), device=r["name"],
                  count=r["unknown_track_count"])
            for r in rows]


# A failed job counts until a later job of its type has finished.
_UNANSWERED_FAILURE = ("j.state = 'failed' AND NOT EXISTS (SELECT 1 FROM jobs j2 WHERE j2.type = j.type "
                       "AND j2.state = 'done' AND j2.finished_at >= j.finished_at AND j2.id != j.id)")


def _key_refused(conn: sqlite3.Connection) -> list[dict]:
    row = conn.execute(
        f"SELECT j.id, j.finished_at FROM jobs j WHERE j.type = ? AND j.last_error LIKE ? "
        f"AND {_UNANSWERED_FAILURE} ORDER BY j.finished_at DESC, j.id DESC LIMIT 1",
        (_FINGERPRINT_JOB, _KEY_REFUSED + "%"),
    ).fetchone()
    if row is None:
        return []
    return [_note("acoustid:key", row["id"], "acoustid_key_refused", ERROR, row["finished_at"],
                  _target("admin", "config", "cfg-acoustid-user-key"))]


def _failed_jobs(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        f"SELECT j.id, j.type, j.finished_at, j.last_error FROM jobs j WHERE {_UNANSWERED_FAILURE} "
        "AND NOT (j.type = ? AND j.last_error LIKE ?) ORDER BY j.finished_at DESC, j.id DESC",
        (_FINGERPRINT_JOB, _KEY_REFUSED + "%"),
    ).fetchall()
    return [_note(f"job:{r['id']}", r["id"], "job_failed", ERROR, r["finished_at"],
                  _target("status", "jobs", f"job-{r['id']}"), job_type=r["type"],
                  error=" ".join((r["last_error"] or "").split())[:_ERROR_MAX])
            for r in rows]


# A running job that has reported no progress for this long, nor started
# within it, has stopped moving.
STUCK_MINUTES = 30


def _stuck_jobs(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, type, attempts, COALESCE(progress_at, started_at) AS moved_at FROM jobs "
        "WHERE state = 'running' AND COALESCE(progress_at, started_at) <= datetime('now', ?) "
        "ORDER BY moved_at, id",
        (f"-{STUCK_MINUTES} minutes",),
    ).fetchall()
    return [_note(f"job:{r['id']}:stuck", f"{r['id']}:{r['attempts']}", "job_stuck", ERROR, r["moved_at"],
                  _target("status", "jobs", f"job-{r['id']}"), job_type=r["type"])
            for r in rows]


def _write_lock_held() -> list[dict]:
    """A holder that kept SQLite's write lock write_lock_guard.NOTICE_SECONDS
    or more: one notice per holder per notice window, its instance the
    window's start, so a dismissal holds until the window ends."""
    return [_note(f"db:write_lock:{n['holder']}", n["since"], "write_lock_held", WARNING, n["since"],
                  _target("status", "jobs"), holder=n["holder"], seconds=n["seconds"])
            for n in write_lock_guard.notices()]


def _no_way_back(conn: sqlite3.Connection) -> list[dict]:
    if settings.AUTH_MODE != "oidc":
        return []
    if conn.execute("SELECT EXISTS(SELECT 1 FROM users WHERE is_admin = 1 AND password_hash IS NOT NULL)").fetchone()[0]:
        return []
    return [_note("security:break_glass", "1", "no_break_glass", WARNING, None,
                  _target("admin", "config", "cfg-break-glass"))]


# Where each service is set up on the Profile: the field to change.
_HISTORY_FIELDS = {"lastfm": "profile-lastfm-username", "listenbrainz": "profile-listenbrainz-username",
                   "maloja": "profile-maloja-url", "koito": "profile-koito-url"}
# A refused or missing key is changed in the key's own field.
_HISTORY_KEY_FIELDS = {"lastfm": "profile-lastfm-key", "koito": "profile-koito-key"}


def _history(user_id: int) -> list[dict]:
    """The caller's listening-history services that refuse or don't answer."""
    if history_answers is None:
        return []
    try:
        answers = _cached(("history", user_id), history_answers)
    except Exception:
        _log.warning("notifications: the history checks failed", exc_info=True)
        return []
    notes = []
    for service, a in sorted(answers.items()):
        if not a.get("configured"):
            continue
        if service == "koito":
            state = a["state"]
        elif service == "lastfm" and not a["ok"] and a.get("refused"):
            state = "refused"
        else:
            state = "ok" if a["ok"] else "unreachable"
        if state == "ok":
            continue
        params = {"service": service, "state": state}
        if service == "lastfm" and state == "refused":
            params["whose"] = a["refused"]
        notes.append(_note(f"history:{service}", state, "history_source", ERROR if state in ("refused", "gated") else WARNING,
                           None, _target("profile", "account", _HISTORY_KEY_FIELDS[service] if state in ("refused", "gated")
                                                   else _HISTORY_FIELDS[service]), **params))
    return notes


def _server_lastfm_key(conn: sqlite3.Connection) -> list[dict]:
    """The server's default Last.fm key refused: known without asking, since
    the refusal is remembered when a read meets it."""
    key = lastfm_keys.server_key(conn)
    if not key or not lastfm.key_refused(key):
        return []
    return [_note("lastfm:server_key", "refused", "lastfm_server_key_refused", ERROR, None,
                  _target("admin", "config", "cfg-lastfm-key-default"))]


def _connections(conn: sqlite3.Connection) -> list[dict]:
    """The library source, and the mirror targets, Lidarr and Music Assistant
    that are set up but not connected: the same rules as Administration's
    own warnings."""
    def asked(name, status) -> dict:
        # One check that fails says nothing about the others: it is left out,
        # and the rest are still reported.
        try:
            return status()
        except Exception:
            _log.warning("notifications: the %s check failed", name, exc_info=True)
            return {}

    def ask():
        found = []
        provider = asked("library source", lambda: _active_provider(conn).status())
        # As for the targets below: a source never set up (Roon is the
        # default, with no host) has nothing to reconnect.
        set_up = all(provider[k] for k in ("host", "url") if k in provider)
        if set_up and provider.get("state") in ("disconnected", "pending_approval"):
            found.append(("library_source", provider["state"], provider.get("provider")))
        for name, status in (("subsonic", subsonic_client.mirror_status), ("jellyfin", jellyfin_client.mirror_status),
                             ("emby", emby_client.mirror_status)):
            st = asked(name, status)
            if st.get("url") and st.get("state") != "paired":
                found.append(("mirror", st.get("state"), name))
        for name, status in (("lidarr", lidarr_client.status), ("music_assistant", music_assistant_client.status)):
            st = asked(name, status)
            if st.get("url") and st.get("state") != "paired":
                found.append((name, st.get("state"), name))
        return found
    notes = []
    for what, state, name in _cached(("connections",), ask):
        if what == "library_source":
            notes.append(_note("connection:library_source", state, "library_source",
                               WARNING if state == "pending_approval" else ERROR, None,
                               _target("admin", "config", "cfg-library-source"), provider=name, state=state))
        else:
            notes.append(_note(f"connection:{name}", state, "target_disconnected", ERROR, None,
                               _target("admin", "config", f"cfg-{name.replace('_', '-')}-url" if what != "mirror"
                                       else f"cfg-mirror-{name}-url"),
                               service=name))
    return notes


def _dismissed(conn: sqlite3.Connection, user_id: int) -> set[tuple[str, str]]:
    return {(r["key"], r["instance"]) for r in conn.execute(
        "SELECT key, instance FROM notification_dismissals WHERE user_id = ?", (user_id,))}


def for_user(conn: sqlite3.Connection, user_id: int, is_admin: bool) -> dict:
    """{"mine": [...], "server": [...]}: "server" is empty for a member."""
    mine = _own_sources(conn, user_id) + _rejected_links(conn, user_id) + _spotify_link(conn, user_id) + _tidal_sharing(conn, user_id) + _invitations(conn, user_id) \
        + _spotify_mirrors_stopped(conn, user_id) + _spotify_links_removed(conn, user_id) + _device_reviews(conn, user_id) + _history(user_id)
    server = []
    if is_admin:
        server = _all_sources(conn, user_id) + _server_lastfm_key(conn) + _connections(conn) \
            + _key_refused(conn) + _failed_jobs(conn) + _stuck_jobs(conn) + _write_lock_held() + _no_way_back(conn)
    hidden = _dismissed(conn, user_id)

    def shown(notes: list[dict]) -> list[dict]:
        return [n for n in notes if (n["key"], n["instance"]) not in hidden]
    return {"mine": shown(mine), "server": shown(server)}


def dismiss(conn: sqlite3.Connection, user_id: int, key: str, instance: str) -> None:
    """Hides this occurrence for this person. One row per key: dismissing a
    later occurrence replaces the earlier one."""
    conn.execute(
        "INSERT INTO notification_dismissals (user_id, key, instance, dismissed_at) "
        "VALUES (?, ?, ?, datetime('now')) "
        "ON CONFLICT (user_id, key) DO UPDATE SET instance = excluded.instance, "
        "dismissed_at = excluded.dismissed_at",
        (user_id, key, instance),
    )
    conn.commit()


bp = Blueprint("notifications", __name__)


@bp.route("/api/notifications")
def api_notifications():
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        return jsonify(for_user(conn, user_id, _is_admin(conn, user_id)))


def dismissal_from(body) -> tuple[str, str]:
    """The {"key", "instance"} of a dismissal's body, as the list gave
    them; 400 for anything else. The page and the App API both post it."""
    body = body if isinstance(body, dict) else {}
    key, instance = body.get("key"), body.get("instance")
    if not isinstance(key, str) or not isinstance(instance, str) or not key or len(key) > 200 or len(instance) > 200:
        abort(400)
    return key, instance


@bp.route("/api/notifications/dismiss", methods=["POST"])
def api_notifications_dismiss():
    """Body {"key", "instance"}, as the list gave them."""
    key, instance = dismissal_from(request.get_json(silent=True))
    with db.connection() as conn:
        dismiss(conn, get_current_user_id(conn), key, instance)
    return jsonify({"ok": True})
