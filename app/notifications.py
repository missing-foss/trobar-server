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
when the condition does (a job's id, a count). Where neither tells one
occurrence from the next, a dismissal is forgotten once the problem is seen
to have ended (_forget_ended).

Two audiences. Everyone gets what concerns their own accounts, devices and
invitations ("mine"); an admin also gets what concerns the whole server
("server"). Nothing in "mine" names anyone else, and a member's list never
holds "server".
"""

import hashlib
import logging
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Callable

from flask import Blueprint, abort, jsonify, request

import acoustid_link
import db
import emby_client
import fingerprint
import jellyfin_client
import jobs
import lastfm
import lastfm_keys
import lidarr_client
import music_assistant_client
import settings
import source_health
import spotify_expiry
import subsonic_client
import user_profile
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
# fingerprint.KeyRefused's text carries AcoustID's code as "(error N".
_ACOUSTID_CODE = re.compile(r"\(error (\d+)")
# The Administration field for each AcoustID key.
_ACOUSTID_FIELDS = {"app": "cfg-acoustid-key", "user": "cfg-acoustid-user-key"}
# Where "connect" opens: the section's Connect button.
_ACOUSTID_CONNECT = "cfg-acoustid-connect"


# The kinds that ask an outside service (a history service, the library
# source, a mirror target, Lidarr, Music Assistant) keep its answer this long.
# The bell asks every minute from every open page; without this, so would
# Trobar ask each service. The header's dots and the Status page still ask
# live, so a change on the service's side shows there first and here within
# this time. A setting changed in Trobar is asked about at once.
CACHE_SECONDS = 300

_cache: dict[tuple, tuple[float, str, object]] = {}
_cache_lock = threading.Lock()

# Set by main: a user's history services as their own status routes answer
# them, {"lastfm": {...}, "koito": {...}, ...}. Those routes live in main,
# which imports this module.
history_answers: Callable[[int], dict] | None = None


def _cached(key: tuple, settings_now: str, compute):
    """compute()'s answer, kept CACHE_SECONDS while the settings it was
    asked with (_settings_mark) are still the same."""
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and hit[1] == settings_now and now - hit[0] < CACHE_SECONDS:
            return hit[2]
    value = compute()
    with _cache_lock:
        _cache[key] = (now, settings_now, value)
    return value


def _settings_mark(conn: sqlite3.Connection, user_id: int | None = None) -> str:
    """A digest of the server's settings, and with user_id of that person's
    history services: it changes whenever one of them does, whoever or
    whatever changed it."""
    rows = [tuple(r) for r in conn.execute("SELECT key, value FROM app_config WHERE key != ? ORDER BY key",
                                           (db.DEVICE_SYNCS_KEY,))]
    if user_id is not None:
        rows += [tuple(r) for r in conn.execute(
            "SELECT lastfm_username, lastfm_api_key, listenbrainz_username, maloja_url, koito_url, "
            "koito_api_key_enc FROM users WHERE id = ?", (user_id,))]
    return hashlib.sha256(repr(rows).encode()).hexdigest()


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


def _shared_by_default(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """The caller's playlists that were already shared when Trobar began
    asking (db._migrate_playlists_shared_unreviewed) and that they have made
    no choice about since. Only with someone else here to see them. Said once:
    the occurrence never changes, so dismissing it ends it."""
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] < 2:
        return []
    count = conn.execute(
        "SELECT COUNT(*) FROM playlists WHERE owner_user_id = ? AND shared = 1 AND shared_unreviewed = 1",
        (user_id,)).fetchone()[0]
    if not count:
        return []
    return [_note("playlists:shared_by_default", "1", "playlists_shared_by_default", INFO, None,
                  _target("playlists"), count=count)]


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
    """AcoustID refused a key: the notice names which (the code in the job's
    error says) and opens that key's field."""
    row = conn.execute(
        f"SELECT j.id, j.finished_at, j.last_error FROM jobs j WHERE j.type = ? AND j.last_error LIKE ? "
        f"AND {_UNANSWERED_FAILURE} ORDER BY j.finished_at DESC, j.id DESC LIMIT 1",
        (_FINGERPRINT_JOB, _KEY_REFUSED + "%"),
    ).fetchone()
    if row is None:
        return []
    found = _ACOUSTID_CODE.search(row["last_error"] or "")
    code = int(found.group(1)) if found else None
    which = fingerprint.key_of_code(code) or "user"
    if code == 21:
        # No user key was sent: over as soon as one is in use.
        if acoustid_link.user_key(conn) is not None:
            return []
    elif which == "user" and not _user_key_refused_now(conn, row["finished_at"]):
        return []
    # Error 21: the answer is to connect.
    field = _ACOUSTID_CONNECT if code == 21 else _ACOUSTID_FIELDS[which]
    return [_note("acoustid:key", row["id"], "acoustid_key_refused", ERROR, row["finished_at"],
                  _target("admin", "config", field), which=which, code=code)]


def _sqlite_time(iso: str | None) -> str | None:
    """An ISO 8601 time as SQLite's datetime('now') writes it (UTC), or None."""
    try:
        found = datetime.fromisoformat(iso or "")
    except ValueError:
        return None
    if found.tzinfo is not None:
        found = found.astimezone(timezone.utc)
    return found.strftime("%Y-%m-%d %H:%M:%S")


def _user_key_refused_now(conn: sqlite3.Connection, finished_at: str | None) -> bool:
    """Whether a user key refused by a job that finished then is still the
    one in use. Not when no user key is in use (an ended connection has its
    own notice, a pending one sends nothing), nor when the key was connected
    after that job."""
    if acoustid_link.user_key(conn) is None:
        return False
    since = _sqlite_time(acoustid_link.state(conn).get("connected_at"))
    return since is None or (finished_at or "") >= since


def _acoustid_ended(conn: sqlite3.Connection) -> list[dict]:
    """AcoustID ended the connection (disconnected at acoustid.org, or the key
    went unused for a year): the notice opens Connect."""
    ended = acoustid_link.ended_at(conn)
    if ended is None:
        return []
    since = _sqlite_time(ended)
    return [_note("acoustid:link", ended, "acoustid_link_ended", ERROR, since,
                  _target("admin", "config", _ACOUSTID_CONNECT))]


def _failed_jobs(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        f"SELECT j.id, j.type, j.finished_at, j.last_error FROM jobs j WHERE {_UNANSWERED_FAILURE} "
        "AND NOT (j.type = ? AND j.last_error LIKE ?) AND j.last_error IS NOT ? "
        "ORDER BY j.finished_at DESC, j.id DESC",
        # A job that couldn't save is on the Health page only: there is
        # nothing to do about it from a notification (unsaved_jobs).
        (_FINGERPRINT_JOB, _KEY_REFUSED + "%", jobs.LOCKED_ERROR),
    ).fetchall()
    return [_note(f"job:{r['id']}", r["id"], "job_failed", ERROR, r["finished_at"],
                  _target("status", "jobs", f"job-{r['id']}"), job_type=r["type"],
                  error=" ".join((r["last_error"] or "").split())[:_ERROR_MAX])
            for r in rows]


def unsaved_jobs(conn: sqlite3.Connection) -> list[dict]:
    """The jobs that still couldn't save what they found after every try, for
    the Health page: [{"type", "finished_at"}], newest first. One goes from
    here once a later job of its type has finished, as a failure does."""
    return [dict(r) for r in conn.execute(
        f"SELECT j.type, MAX(j.finished_at) AS finished_at FROM jobs j WHERE {_UNANSWERED_FAILURE} "
        "AND j.last_error IS ? GROUP BY j.type ORDER BY 2 DESC, 1", (jobs.LOCKED_ERROR,))]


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


def _history(conn: sqlite3.Connection, user_id: int, unsure: set[str]) -> list[dict]:
    """The user's listening-history services that refuse or don't answer.
    `unsure` gets the keys nothing could be learnt about."""
    ask = history_answers
    if ask is None:
        return []
    try:
        answers = _cached(("history", user_id), _settings_mark(conn, user_id), lambda: ask(user_id))
    except Exception:
        _log.warning("notifications: the history checks failed", exc_info=True)
        unsure.update(f"history:{service}" for service in _HISTORY_FIELDS)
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


def _connections(conn: sqlite3.Connection, unsure: set[str]) -> list[dict]:
    """The library source, and the mirror targets, Lidarr and Music Assistant
    that are set up but not connected: the same rules as Administration's
    own warnings. `unsure` gets the keys of the checks that failed."""
    def asked(name, status, failed) -> dict:
        # One check that fails says nothing about the others: it is left out,
        # and the rest are still reported.
        try:
            return status()
        except Exception:
            _log.warning("notifications: the %s check failed", name, exc_info=True)
            failed.append(f"connection:{name.replace(' ', '_')}")
            return {}

    def ask():
        found: list[tuple] = []
        failed: list[str] = []
        provider = asked("library source", lambda: _active_provider(conn).status(), failed)
        # As for the targets below: a source never set up (Roon is the
        # default, with no host) has nothing to reconnect.
        set_up = all(provider[k] for k in ("host", "url") if k in provider)
        if set_up and provider.get("state") in ("disconnected", "pending_approval"):
            found.append(("library_source", provider["state"], provider.get("provider")))
        for name, status in (("subsonic", subsonic_client.mirror_status), ("jellyfin", jellyfin_client.mirror_status),
                             ("emby", emby_client.mirror_status)):
            st = asked(name, status, failed)
            if st.get("url") and st.get("state") != "paired":
                found.append(("mirror", st.get("state"), name))
        for name, status in (("lidarr", lidarr_client.status), ("music_assistant", music_assistant_client.status)):
            st = asked(name, status, failed)
            if st.get("url") and st.get("state") != "paired":
                found.append((name, st.get("state"), name))
        return found, failed
    notes = []
    found, failed = _cached(("connections",), _settings_mark(conn), ask)
    unsure.update(failed)
    for what, state, name in found:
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


# The notices whose instance can be the same the next time the problem
# happens. What concerns the whole server ends for every admin at once.
_SAME_AGAIN_MINE = ("history:", "device:", "account:tidal:sharing", "account:spotify:no_date")
_SAME_AGAIN_SERVER = ("connection:", "security:break_glass")


def _forget_ended(conn: sqlite3.Connection, user_id: int, is_admin: bool, listed: set[str], unsure: set[str]) -> None:
    """Forgets the dismissals of problems that have ended, so that one coming
    back shows again. `listed` is every key that holds now, dismissed or
    not; a key in `unsure` could not be checked, so its dismissal stays."""
    ended = [(r["user_id"], r["key"], r["instance"]) for r in conn.execute(
                 "SELECT user_id, key, instance FROM notification_dismissals WHERE user_id = ? OR ?",
                 (user_id, is_admin))
             if r["key"] not in listed and r["key"] not in unsure
             and ((is_admin and r["key"].startswith(_SAME_AGAIN_SERVER))
                  or (r["user_id"] == user_id and r["key"].startswith(_SAME_AGAIN_MINE)))]
    if not ended:
        return
    try:
        conn.executemany("DELETE FROM notification_dismissals WHERE user_id = ? AND key = ? AND instance = ?", ended)
        conn.commit()
    except sqlite3.OperationalError:
        # The database is busy: the list is still right, and the next read
        # tries again.
        conn.rollback()
        _log.info("notifications: ended dismissals not cleared, the database is busy")


def for_user(conn: sqlite3.Connection, user_id: int, is_admin: bool) -> dict:
    """{"mine": [...], "server": [...]}: "server" is empty for a member."""
    unsure: set[str] = set()
    mine = _own_sources(conn, user_id) + _rejected_links(conn, user_id) + _spotify_link(conn, user_id) + _tidal_sharing(conn, user_id) + _invitations(conn, user_id) \
        + _spotify_mirrors_stopped(conn, user_id) + _spotify_links_removed(conn, user_id) + _shared_by_default(conn, user_id) \
        + _device_reviews(conn, user_id) + _history(conn, user_id, unsure)
    server = []
    if is_admin:
        server = _all_sources(conn, user_id) + _server_lastfm_key(conn) + _connections(conn, unsure) \
            + _key_refused(conn) + _acoustid_ended(conn) + _failed_jobs(conn) + _stuck_jobs(conn) + _no_way_back(conn)
    _forget_ended(conn, user_id, is_admin, {n["key"] for n in mine + server}, unsure)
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
