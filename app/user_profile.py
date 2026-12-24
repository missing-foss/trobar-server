#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The signed-in user's own profile, /api/profile*: settings, dashboard
widget preferences, the avatar, and disconnecting Tidal or Spotify.
Session-authenticated: main's before-request gate covers these paths. Not
`profile.py`, which would shadow the standard library's profiler module.
"""

import json
import logging
import sqlite3

from flask import jsonify, request, send_file, abort, Blueprint
from flask_babel import gettext as _

import credential_store
import db
import device_plays
import history_cache
import play_direct
import play_forward
import jellyfin_link
import jellyfin_member
import plex_link
import plex_member
import settings
import subsonic_client
import time
import spotify_forget
import spotify_expiry
import spotify_keep
import spotify_token
import tidal_client
import tidal_token
import url_guard
from web_common import (
    ADMIN_ONLY_WIDGETS,
    _apply_dashboard_widgets_patch,
    _basket_last_destinations_dict,
    _contained,
    _dashboard_widgets_dict,
    _gravatar_url,
    _invalid_url_message,
    _is_admin,
    _is_valid_url,
    _normalize_dashboard_widgets,
    _rate_limited,
    _record_failure,
    _session_user_id,
    get_current_user_id,
)

_log = logging.getLogger(__name__)

bp = Blueprint("user_profile", __name__)

# The web UI's thank-you card: shown to an admin once this many successful
# device syncs have been reported to the server (all accounts together),
# until that admin dismisses it.
THANKS_CARD_SYNCS = 50


# Uploaded local-user avatars — this Authentik instance has no
# AUTHENTIK_AVATARS override, so it's running Authentik's own default
# (gravatar,initials); computing the same Gravatar URL ourselves from the
# forwarded email means an Authentik-authenticated user's picture here
# matches what they'd see inside Authentik itself, with no need to call
# Authentik's own API (which Traefik's ForwardAuth headers don't expose an
# avatar URL for at all — checked the actual middleware config).
AVATAR_DIR = db.DATA_DIR / "avatars"
AVATAR_CONTENT_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
AVATAR_MAX_BYTES = 2 * 1024 * 1024


def _unlink_avatar(stored: str) -> None:
    """Deletes a stored avatar, and does nothing at all if the stored value
    does not resolve inside AVATAR_DIR. Separate from the read path because
    an escaping value here would unlink a file outside the directory, which
    is a worse outcome than serving one."""
    path = _contained(AVATAR_DIR, stored)
    if path is not None:
        path.unlink(missing_ok=True)


#: users column -> name in the API and the encryption context.
_SEND_CREDENTIALS = {"maloja_api_key_enc": "maloja_api_key", "listenbrainz_token_enc": "listenbrainz_token"}
_SEND_CREDENTIAL_TARGETS = {"maloja_api_key": "maloja", "listenbrainz_token": "listenbrainz"}
_SEND_CREDENTIAL_MAX = 500


# Navidrome's user list per server, briefly: the Profile asks on each load.
_NAVIDROME_USERS_TTL = 60
_navidrome_users_cache: dict[tuple, tuple[float, set[str] | None]] = {}


def _subsonic_server(conn) -> tuple[str, str, str] | None:
    """The Subsonic server a member's Navidrome username is for: the library
    source when it is Subsonic, otherwise the mirror target. None when
    neither is set up, and the Profile then doesn't offer the field."""
    if (db.get_config(conn, "provider") or "roon") == "subsonic":
        url = db.get_config(conn, "subsonic_url") or ""
        username = db.get_config(conn, "subsonic_username") or ""
        if url and username:
            return url, username, db.get_config(conn, "subsonic_password") or ""
    return db.get_mirror_subsonic_config()


def _navidrome_users(server: tuple[str, str, str]) -> set[str] | None:
    now = time.monotonic()
    cached = _navidrome_users_cache.get(server)
    if cached is not None and now - cached[0] < _NAVIDROME_USERS_TTL:
        return cached[1]
    users = subsonic_client.navidrome_usernames(*server)
    _navidrome_users_cache[server] = (now, users)
    return users


def _subsonic_profile(conn, user_id: int, username: str | None) -> dict:
    """The Profile's Navidrome block: whether it applies, and for a saved
    username whether the server has that user ("known"/"unknown"), or
    "unchecked" when the server can't say (not Navidrome, not an admin
    account, not reachable). No password is ever involved."""
    server = _subsonic_server(conn)
    state = "none"
    if username and server is not None:
        users = _navidrome_users(server)
        state = "unchecked" if users is None else ("known" if username.casefold() in users else "unknown")
    owned = conn.execute(
        "SELECT COUNT(*) FROM playlists WHERE owner_user_id = ? AND source_provider = 'subsonic'",
        (user_id,)).fetchone()[0]
    return {"subsonic_available": server is not None, "subsonic_user_state": state,
            "subsonic_playlists_owned": owned}


def _plex_profile(conn, user_id: int) -> dict:
    """The Profile's Plex block: whether the library source is Plex, the
    member's own connection (plex_member.state(), no token in it), and how
    many of their Plex playlists are theirs."""
    owned = conn.execute(
        "SELECT COUNT(*) FROM playlists WHERE owner_user_id = ? AND source_provider = 'plex'",
        (user_id,)).fetchone()[0]
    return {"plex_available": bool(plex_member.source_url(conn)), "plex_link": plex_member.state(conn, user_id),
            "plex_playlists_owned": owned}


def _jellyfin_profile(conn, user_id: int) -> dict:
    """The Profile's Jellyfin block: whether a member can confirm a Jellyfin
    account now, their confirmation (jellyfin_member.state(), no secret in
    it), and how many of their Jellyfin playlists are theirs."""
    owned = conn.execute(
        "SELECT COUNT(*) FROM playlists WHERE owner_user_id = ? AND source_provider = 'jellyfin'",
        (user_id,)).fetchone()[0]
    return {"jellyfin_available": bool(jellyfin_member.source_url(conn)),
            "jellyfin_member": jellyfin_member.state(conn, user_id), "jellyfin_playlists_owned": owned}


_SUBSONIC_USERNAME_MAX = 200
_SUBSONIC_PASSWORD_MAX = 1000
_SUBSONIC_CLAIM_FAILURES = 5
_SUBSONIC_CLAIM_WINDOW_S = 15 * 60


# Profile's collapsible sections, as the page names them.
PROFILE_SECTIONS = ("signin", "streaming", "scrobblers", "plays")


def _profile_sections_dict(raw: str | None) -> dict | None:
    """The stored open/closed state, known sections only; None when this
    user has never opened or closed one (or what is stored is unreadable)."""
    if raw is None:
        return None
    try:
        stored = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(stored, dict):
        return None
    return {k: v for k, v in stored.items() if k in PROFILE_SECTIONS and isinstance(v, bool)}


def _profile_dict(conn: sqlite3.Connection, user_id: int) -> dict:
    row = conn.execute(
        "SELECT username, lastfm_username, lastfm_api_key, listenbrainz_username, maloja_url, koito_url, "
        "cover_view_mode, show_reissue_year, dashboard_widgets, basket_last_destinations, "
        "hide_zero_match_playlists, thanks_card_dismissed, device_plays_enabled, profile_sections, "
        "maloja_api_key_enc, listenbrainz_token_enc, lastfm_session_enc, lastfm_session_name, koito_api_key_enc, "
        "is_admin, email, avatar_path, tidal_refresh_token, tidal_display_name, tidal_scopes, "
        "spotify_refresh_token, spotify_display_name, subsonic_username, "
        "(password_hash IS NOT NULL) AS has_local_password FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    result = dict(row)
    # Whether changing the password must ask for the current one.
    result["has_local_password"] = bool(result["has_local_password"])
    # A real JSON boolean, not the raw 0/1 SQLite stores — same treatment
    # as mirror_enabled/mirror_folder_configured elsewhere in this file.
    result["hide_zero_match_playlists"] = bool(result["hide_zero_match_playlists"])
    result["device_plays_enabled"] = bool(result["device_plays_enabled"])
    result["device_plays_count"] = device_plays.count(conn, user_id)
    result["play_sends"] = play_forward.status(conn, user_id)
    # Phones that send plays themselves: the switch, and from the hand-out
    # log the phones holding a copy of a key (never the key).
    result["phones_send_plays"] = play_direct.is_allowed(conn, user_id)
    result["phones_holding_keys"] = play_direct.holding(conn, user_id) if result["phones_send_plays"] else []
    # Whether the admin lets phones send to Last.fm too: the switch's text
    # names what a phone gets.
    result["lastfm_phones"] = play_direct.lastfm_phones(conn)
    result["lastfm_session_state"] = credential_store.state(result.pop("lastfm_session_enc"), user_id, "lastfm_session")
    result["lastfm_app_configured"] = play_forward.lastfm_app(conn) is not None
    # Their state only: these values never leave the server.
    for column, name in _SEND_CREDENTIALS.items():
        result[f"{name}_state"] = credential_store.state(result.pop(column), user_id, name)
    result["koito_api_key_state"] = credential_store.state(result.pop("koito_api_key_enc"), user_id, "koito_api_key")
    dismissed = bool(result.pop("thanks_card_dismissed"))
    result["thanks_card"] = (bool(result["is_admin"]) and not dismissed
                             and db.device_syncs_completed(conn) >= THANKS_CARD_SYNCS)
    result["dashboard_widgets"] = _dashboard_widgets_dict(result["dashboard_widgets"])
    result["profile_sections"] = _profile_sections_dict(result["profile_sections"])
    result["basket_last_destinations"] = _basket_last_destinations_dict(
        result["basket_last_destinations"])
    avatar_path = result.pop("avatar_path")
    email = result.pop("email")
    # The refresh token itself is never sent to the frontend — connected
    # status + display name is all the UI needs (see /profile/tidal/* below).
    # One that can't be decrypted (the credential key was lost or changed)
    # isn't connected: the Profile offers Connect again. With a key file that
    # can't be used it is still linked: the token is kept until the key is fixed.
    stored_tidal = result.pop("tidal_refresh_token")
    try:
        result["tidal_connected"] = tidal_token.unseal(stored_tidal, user_id) is not None
    except credential_store.CredentialKeyError:
        result["tidal_connected"] = True
    # Sharing needs playlists.write, which Connect requests only once the
    # admin has enabled it; a link made before then is read-only until the
    # user reconnects.
    write_ok = tidal_client.has_write_scope(result.pop("tidal_scopes"))
    sharing = db.get_config(conn, "tidal_playlists_write") == "1"
    result["tidal_can_share"] = sharing and result["tidal_connected"] and write_ok
    result["tidal_needs_reconnect"] = sharing and result["tidal_connected"] and not write_ok
    # Whether Connect Tidal can work: the admin has set up the Tidal app. The
    # Profile offers Tidal only then (Connect answers 400 otherwise).
    result["tidal_available"] = bool(db.get_config(conn, "tidal_client_id") and db.get_config(conn, "tidal_client_secret"))
    # The same rule for Spotify: a token that can't be decrypted isn't
    # connected; with a key file that can't be used it is still linked.
    stored_spotify = result.pop("spotify_refresh_token")
    try:
        result["spotify_connected"] = spotify_token.unseal(stored_spotify, user_id) is not None
    except credential_store.CredentialKeyError:
        result["spotify_connected"] = True
    # How long the link lasts, and an ended one's deadline (spotify_expiry.py).
    # A link left without the app's credentials keeps its token but isn't
    # connected: nothing can use it.
    result["spotify_link"] = spotify_expiry.state(conn, user_id)
    if result["spotify_link"]["ended"]:
        result["spotify_connected"] = False
    result["spotify_available"] = spotify_expiry.app_configured(conn)
    # #398: Spotify is experimental (unverified against a live account,
    # #146) and off by default -- the frontend uses this to hide the whole
    # "Connect Spotify" block rather than just leaving it there advertising
    # a feature the routes below will refuse.
    result["spotify_experimental_enabled"] = db.get_config(conn, "experimental_spotify_enabled") == "1"
    result.update(_subsonic_profile(conn, user_id, result["subsonic_username"]))
    result.update(_plex_profile(conn, user_id))
    result.update(_jellyfin_profile(conn, user_id))
    # See get_current_user_id: a local session (AUTH_MODE=local, or the
    # admin's break-glass login) always takes precedence over Authentik
    # headers when both are present, so this is the same check that decides
    # *who* the current user is, reused here for the upload-availability note.
    is_local_session = _session_user_id(conn) is not None
    result["is_local_session"] = is_local_session
    # #235: the web UI needs this to decide whether/where to show a local-
    # password form at all (Profile → Account under local/forward, moved to
    # Administration and admin-only under oidc, replaced by an "account is
    # managed externally" notice for non-admins under oidc) — not a secret,
    # just the deployment's auth mode and (when relevant) its IdP's own URL.
    result["auth_mode"] = settings.AUTH_MODE
    result["oidc_issuer"] = settings.OIDC_ISSUER if settings.AUTH_MODE == "oidc" and settings.OIDC_ISSUER else None
    # An uploaded picture wins regardless of session type (checked: Authentik
    # itself has no self-service avatar upload at all in this version —
    # user.avatar is a read-only field — so this is the only way an
    # Authentik-authenticated household member gets anything other than
    # Gravatar without an admin hand-editing their Authentik attributes).
    # Authentik sessions without an upload fall back to Gravatar, matching
    # Authentik's own default avatar mode for this instance; a local session
    # without an upload has no such fallback identity to compute one from.
    if avatar_path:
        result["avatar_url"] = "/api/profile/avatar-image"
    elif not is_local_session:
        result["avatar_url"] = _gravatar_url(email)
    else:
        result["avatar_url"] = None
    return result


def _blocked_url_message(kind: str, field_label: str) -> str:
    """Why url_guard refused a user-settable URL, per kind of address,
    with the field named as _invalid_url_message() names it."""
    reasons = {
        "loopback": _("Loopback addresses, which lead back to the Trobar server itself, aren't allowed."),
        "link-local": _("Link-local addresses aren't allowed."),
        "unspecified": _("The unspecified address (0.0.0.0 or ::) isn't allowed."),
        "multicast": _("Multicast addresses aren't allowed."),
    }
    return f"{reasons[kind]} ({field_label})"


def _checked_history_url(value, label: str, field: str) -> str | None:
    """A history service's URL from the Profile, or None when blank; a 400
    naming the field when it isn't a URL or leads somewhere the guard
    refuses, as for the Maloja URL."""
    url = (value or "").strip() if isinstance(value, str) else ""
    if not url:
        return None
    error: str | None
    if not _is_valid_url(url):
        error = _invalid_url_message(label)
    else:
        blocked = url_guard.check_url(url)
        error = _blocked_url_message(blocked, label) if blocked else None
    if error:
        resp = jsonify({"error": error, "field": field})
        resp.status_code = 400
        abort(resp)
    return url


@bp.route("/api/profile", methods=["GET", "PUT"])
def api_profile():
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        if request.method == "PUT":
            body = request.get_json(force=True)
            widgets = _normalize_dashboard_widgets(body.get("dashboard_widgets"))
            if not _is_admin(conn, user_id):
                # A non-admin's own request can only ever ask to hide an
                # admin-only widget further, never un-hide one — see
                # ADMIN_ONLY_WIDGETS.
                widgets["disabled"] = sorted(set(widgets["disabled"]) | ADMIN_ONLY_WIDGETS)
            maloja_url = (body.get("maloja_url") or "").strip() or None
            if maloja_url is not None:
                error: str | None
                if not _is_valid_url(maloja_url):
                    error = _invalid_url_message("Maloja URL")
                else:
                    blocked = url_guard.check_url(maloja_url)
                    error = _blocked_url_message(blocked, "Maloja URL") if blocked else None
                if error:
                    resp = jsonify({"error": error, "field": "maloja_url"})
                    resp.status_code = 400
                    abort(resp)
            koito_url = _checked_history_url(body.get("koito_url"), "Koito URL", "koito_url")
            conn.execute(
                "UPDATE users SET lastfm_username = ?, lastfm_api_key = ?, listenbrainz_username = ?, "
                "maloja_url = ?, koito_url = ?, "
                "cover_view_mode = ?, show_reissue_year = ?, dashboard_widgets = ?, "
                "hide_zero_match_playlists = ? WHERE id = ?",
                (body.get("lastfm_username") or None, body.get("lastfm_api_key") or None,
                 body.get("listenbrainz_username") or None, maloja_url, koito_url,
                 body.get("cover_view_mode", "list"), 1 if body.get("show_reissue_year") else 0,
                 json.dumps(widgets), 1 if body.get("hide_zero_match_playlists") else 0, user_id),
            )
            conn.commit()
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/send-credentials", methods=["PUT"])
def api_profile_send_credentials():
    """The caller's own credentials for sending plays, stored encrypted. A
    field left out stays as it is; an empty one is removed. They are never
    returned, only whether each is set. Returns the profile."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        body = request.get_json(force=True, silent=True)
        if not isinstance(body, dict):
            abort(400, description=_("The request needs a JSON object."))
        given = {column: body[name] for column, name in _SEND_CREDENTIALS.items() if name in body}
        if not all(isinstance(v, str) and len(v) <= _SEND_CREDENTIAL_MAX for v in given.values()):
            abort(400, description=_("That value can't be used."))
        for column, value in given.items():
            name, value = _SEND_CREDENTIALS[column], value.strip()
            try:
                stored = credential_store.encrypt(value, user_id, name) if value else None
            except credential_store.CredentialKeyError as e:
                conn.rollback()
                _log.error("Can't store a credential: %s", e)
                abort(503, description=_("The server's credential key can't be used."))
            conn.execute(f"UPDATE users SET {column} = ? WHERE id = ?", (stored, user_id))
            if stored is None:
                play_forward.set_enabled(conn, user_id, _SEND_CREDENTIAL_TARGETS[name], False, commit=False)
        conn.commit()
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/koito-key", methods=["PUT"])
def api_profile_koito_key():
    """The caller's own Koito API key, which reads a Koito whose login gate is
    on, stored encrypted and never returned, only whether it is set.
    {"api_key": "..."}; an empty one removes it. Trobar never takes a Koito
    password. Returns the profile."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        body = request.get_json(force=True, silent=True)
        value = body.get("api_key") if isinstance(body, dict) else None
        if not isinstance(value, str) or len(value) > _SEND_CREDENTIAL_MAX:
            abort(400, description=_("That value can't be used."))
        value = value.strip()
        try:
            stored = credential_store.encrypt(value, user_id, "koito_api_key") if value else None
        except credential_store.CredentialKeyError as e:
            conn.rollback()
            _log.error("Can't store a credential: %s", e)
            abort(503, description=_("The server's credential key can't be used."))
        conn.execute("UPDATE users SET koito_api_key_enc = ? WHERE id = ?", (stored, user_id))
        conn.commit()
        # Koito's answers were read with the old key, or none.
        history_cache.clear()
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/subsonic-username", methods=["PUT"])
def api_profile_subsonic_username():
    """The caller's own Navidrome username, so the playlists they keep there
    (private ones included) sync as theirs and their mirror copies go into
    their account. {"username", "password"}: the password proves the
    username is theirs. Trobar signs in with it once and keeps only the
    username; the password is neither stored nor logged. One Navidrome user
    per member: a username someone else has is refused. An empty username
    removes it, with no password. Failed proofs are limited per member, so
    this can't be used to guess someone's Navidrome password. Returns the
    profile."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        body = request.get_json(force=True, silent=True)
        body = body if isinstance(body, dict) else {}
        value, password = body.get("username"), body.get("password", "")
        if not isinstance(value, str) or len(value) > _SUBSONIC_USERNAME_MAX \
                or not isinstance(password, str) or len(password) > _SUBSONIC_PASSWORD_MAX:
            abort(400, description=_("That value can't be used."))
        value = value.strip()
        if not value:
            conn.execute("UPDATE users SET subsonic_username = NULL WHERE id = ?", (user_id,))
            conn.commit()
            return jsonify(_profile_dict(conn, user_id))
        server = _subsonic_server(conn)
        if server is None:
            abort(409, description=_("No Navidrome server is set up."))
        bucket = f"subsonic-claim:{user_id}"
        if _rate_limited(bucket, _SUBSONIC_CLAIM_FAILURES, _SUBSONIC_CLAIM_WINDOW_S):
            abort(429, description=_("Too many attempts. Try again later."))
        # The accounts Trobar itself uses own the household's playlists and
        # copies: no member can be them.
        mirror = db.get_mirror_subsonic_config()
        trobar_accounts = {server[1].casefold()} | ({mirror[1].casefold()} if mirror else set())
        if value.casefold() in trobar_accounts:
            abort(409, description=_("That is the account Trobar uses on Navidrome, not a member's."))
        taken = conn.execute(
            "SELECT 1 FROM users WHERE subsonic_username = ? COLLATE NOCASE AND id != ?",
            (value, user_id)).fetchone()
        if taken is not None:
            abort(409, description=_("Another member already has that Navidrome user."))
        accepted = subsonic_client.check_login(server[0], value, password)
        if accepted is None:
            abort(502, description=_("Navidrome couldn't be reached."))
        if not accepted:
            _record_failure(bucket)
            abort(400, description=_("Navidrome didn't accept that username and password."))
        try:
            conn.execute("UPDATE users SET subsonic_username = ? WHERE id = ?", (value, user_id))
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            abort(409, description=_("Another member already has that Navidrome user."))
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/lastfm-session", methods=["DELETE"])
def api_profile_lastfm_disconnect():
    """Forgets the caller's Last.fm session, which turns its send switch off."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        conn.execute("UPDATE users SET lastfm_session_enc = NULL, lastfm_session_name = NULL WHERE id = ?",
                     (user_id,))
        play_forward.set_enabled(conn, user_id, "lastfm", False)
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/play-sends", methods=["PUT"])
def api_profile_play_sends():
    """One target's send switch, the caller's own: {"target", "enabled"}. On
    needs its credential. From then on, new plays go; old ones never do.
    Returns the profile."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        body = request.get_json(force=True, silent=True)
        body = body if isinstance(body, dict) else {}
        target, enabled = body.get("target"), body.get("enabled")
        if target not in play_forward.TARGETS or not isinstance(enabled, bool):
            abort(400, description=_("That value can't be used."))
        if enabled and not play_forward.status(conn, user_id)[target]["ready"]:
            abort(409, description=_("Add its details under Scrobbler accounts first."))
        play_forward.set_enabled(conn, user_id, target, enabled)
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/phones-send-plays", methods=["PUT"])
def api_profile_phones_send_plays():
    """"Let my phones send plays themselves", the caller's own: {"enabled":
    bool}. On, the caller's phones may copy their ListenBrainz and Maloja
    keys (play_direct.py); off, each phone deletes its copies at its next
    contact. Returns the profile."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        body = request.get_json(force=True, silent=True)
        enabled = body.get("enabled") if isinstance(body, dict) else None
        if not isinstance(enabled, bool):
            abort(400, description=_("That value can't be used."))
        play_direct.set_allowed(conn, user_id, enabled)
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/device-plays", methods=["PUT", "DELETE"])
def api_profile_device_plays():
    """The caller's own play history from devices. PUT {"enabled": bool} turns
    keeping it on or off; off keeps what is stored. DELETE deletes what is
    stored and leaves the switch alone. Returns the profile."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        if request.method == "DELETE":
            device_plays.clear(conn, user_id)
        else:
            body = request.get_json(force=True, silent=True)
            enabled = body.get("enabled") if isinstance(body, dict) else None
            if not isinstance(enabled, bool):
                abort(400, description=_("enabled must be true or false."))
            device_plays.set_enabled(conn, user_id, enabled)
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/thanks-card", methods=["DELETE"])
def api_profile_thanks_card():
    """Dismiss the thank-you card for good, for this user only: either of
    its buttons sends this. Returns the profile, now without the card."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        conn.execute("UPDATE users SET thanks_card_dismissed = 1 WHERE id = ?", (user_id,))
        conn.commit()
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/dashboard-widgets", methods=["PATCH"])
def api_profile_dashboard_widgets():
    """Change only the dashboard widget preferences, merging into what is
    stored. The whole-profile PUT above sends every field the client
    holds, which is last-write-wins across two clients: a phone toggling a
    widget would overwrite a scrobble username the browser had just set.
    This route touches nothing but users.dashboard_widgets, so the two
    can interleave safely.

    Merge semantics: `disabled` and `order` replace the stored list when
    present; `settings` merges key by key, so a months change leaves the
    cover limit alone. The admin-only union is applied after the merge,
    exactly as the PUT does. Returns the stored, normalized preferences."""
    with db.connection() as conn:
        return jsonify(_apply_dashboard_widgets_patch(conn, get_current_user_id(conn), request.get_json(force=True, silent=True)))


@bp.route("/api/profile/sections", methods=["PATCH"])
def api_profile_sections():
    """Open or close Profile's sections, for this user: {section: bool, ...},
    merged into what is stored. Only this column changes, like the dashboard
    widgets' PATCH. Unknown sections or non-boolean values are refused.
    Returns the stored state."""
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict) or not body or any(
            k not in PROFILE_SECTIONS or not isinstance(v, bool) for k, v in body.items()):
        return jsonify({"error": "expected {section: true|false}, sections "
                        + ", ".join(PROFILE_SECTIONS)}), 400
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        with db.write(conn):
            row = conn.execute("SELECT profile_sections FROM users WHERE id = ?", (user_id,)).fetchone()
            state = {**(_profile_sections_dict(row["profile_sections"]) or {}), **body}
            conn.execute("UPDATE users SET profile_sections = ? WHERE id = ?", (json.dumps(state), user_id))
        return jsonify(state)


@bp.route("/api/profile/plex/connect", methods=["POST"])
def api_profile_plex_connect():
    """Asks plex.tv for a PIN for the signed-in member; answers
    plex_member.state() with the address to allow Trobar at."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        try:
            return jsonify(plex_member.request_pin(conn, user_id))
        except plex_member.Unavailable:
            return jsonify({"error": _("The library source isn't Plex any more.")}), 409
        except plex_link.LinkError as e:
            _log.warning("Plex Connect failed: %s", e)
            return jsonify({"error": _("plex.tv did not answer. Try again in a moment.")}), 502


@bp.route("/api/profile/plex/link", methods=["GET"])
def api_profile_plex_link():
    """The member's connection. While a PIN is pending, asks plex.tv first:
    coming back from plex.tv shows the outcome at once."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        plex_member.check_pending(conn, user_id)
        return jsonify(plex_member.state(conn, user_id))


@bp.route("/api/profile/plex", methods=["DELETE"])
def api_profile_plex_disconnect():
    """Forgets the member's key, a pending PIN and the last outcome."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        plex_member.disconnect(conn, user_id)
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/jellyfin/confirm", methods=["POST"])
def api_profile_jellyfin_confirm():
    """Asks the library's Jellyfin server for a Quick Connect code for the
    signed-in member; answers jellyfin_member.state() with the code."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        try:
            return jsonify(jellyfin_member.request_code(conn, user_id))
        except jellyfin_member.Unavailable:
            return jsonify({"error": _("Members can't confirm a Jellyfin account on this server now.")}), 409
        except jellyfin_link.QuickConnectOff:
            return jsonify({"error": _(
                "Quick Connect is turned off on the Jellyfin server. Ask an administrator to turn it on.")}), 409
        except jellyfin_link.LinkError as e:
            _log.warning("Jellyfin confirmation failed: %s", e)
            return jsonify({"error": _("The Jellyfin server did not answer. Try again in a moment.")}), 502


@bp.route("/api/profile/jellyfin/confirm", methods=["GET", "DELETE"])
def api_profile_jellyfin_confirmation():
    """GET: the member's confirmation; while a code is pending, asks the
    server first. DELETE: drops the pending code and the last refusal."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        if request.method == "DELETE":
            return jsonify(jellyfin_member.cancel(conn, user_id))
        jellyfin_member.check_pending(conn, user_id)
        return jsonify(jellyfin_member.state(conn, user_id))


@bp.route("/api/profile/jellyfin", methods=["DELETE"])
def api_profile_jellyfin_remove():
    """Forgets the member's Jellyfin user and its confirmation."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        jellyfin_member.remove(conn, user_id)
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/tidal", methods=["DELETE"])
def api_profile_tidal_disconnect():
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        conn.execute(
            "UPDATE users SET tidal_refresh_token = NULL, tidal_user_id = NULL, tidal_display_name = NULL, "
            "tidal_scopes = NULL, tidal_link_rejected_at = NULL WHERE id = ?",
            (user_id,),
        )
        conn.commit()
        return jsonify(_profile_dict(conn, user_id))


def _keep_missing(body: dict) -> bool:
    """`keep_missing` of a request body: whether entries not in the library
    stay in a copy as missing entries. Kept unless the body says false."""
    value = body.get("keep_missing", True)
    if not isinstance(value, bool):
        abort(400, description=_("keep_missing must be true or false."))
    return value


@bp.route("/api/profile/spotify/keep", methods=["GET"])
def api_profile_spotify_keep_summary():
    """What the Keep a copy and Disconnect dialogs count (spotify_keep.summary)."""
    with db.connection() as conn:
        return jsonify(spotify_keep.summary(conn, get_current_user_id(conn)))


@bp.route("/api/profile/spotify/keep", methods=["POST"])
def api_profile_spotify_keep():
    """Keeps a copy of one of the member's own Spotify playlists
    ({"playlist_id": n}), or of all of them (no playlist_id), as new
    playlists of their own beside the Spotify ones, which go on syncing.
    {"keep_missing": false} leaves out entries not in the library. Works
    with the admin's switch off: it reads nothing from Spotify."""
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        abort(400, description=_("The request needs a JSON object."))
    keep_missing = _keep_missing(body)
    playlist_id = body.get("playlist_id")
    if playlist_id is not None and (isinstance(playlist_id, bool) or not isinstance(playlist_id, int)):
        abort(400, description=_("playlist_id must be a playlist's id."))
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        if playlist_id is None:
            ids = spotify_keep.copy_own(conn, user_id, keep_missing)
        elif spotify_keep.is_own(conn, user_id, playlist_id):
            ids = [spotify_keep.copy_playlist(conn, user_id, playlist_id, keep_missing)]
        else:
            abort(400, description=_("Only a Spotify playlist you made can be kept: Spotify's terms "
                                     "let you move your own playlists, not other people's."))
        return jsonify({"kept": len(ids), "playlist_ids": ids})


@bp.route("/api/profile/spotify", methods=["DELETE"])
def api_profile_spotify_disconnect():
    """Ends the member's link. {"keep_copies": true} first turns their own
    Spotify playlists into playlists of their own (spotify_keep.convert_own);
    everything else read from Spotify is deleted."""
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict) or not isinstance(body.get("keep_copies", False), bool):
        abort(400, description=_("keep_copies must be true or false."))
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        # In the same transaction as the end of the link below: a sync
        # never sees the link gone with the copies not yet made.
        if body.get("keep_copies"):
            spotify_keep.convert_own(conn, user_id, keep_missing=True)
        # Works with the admin's Spotify switch off too: Spotify's terms
        # require a way to disconnect at any time, and the switch only
        # pauses syncing. The member's Spotify playlists, with their device
        # copies and mirrors, are deleted in the background.
        conn.execute(
            "UPDATE users SET spotify_refresh_token = NULL, spotify_user_id = NULL, spotify_display_name = NULL, "
            "spotify_linked_at = NULL, spotify_link_rejected_at = NULL WHERE id = ?",
            (user_id,),
        )
        conn.commit()
        spotify_forget.queue(conn)
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/avatar", methods=["POST", "DELETE"])
def api_profile_avatar():
    """Available regardless of session type (follow-up) — Authentik
    itself has no self-service avatar upload in this version at all (its
    `avatar` API field is read-only), so this is the only way an Authentik-
    authenticated household member gets a custom picture without an admin
    hand-editing their Authentik attributes. An upload here always takes
    priority over the Gravatar fallback; see _profile_dict."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        row = conn.execute("SELECT avatar_path FROM users WHERE id = ?", (user_id,)).fetchone()

        if request.method == "DELETE":
            if row["avatar_path"]:
                _unlink_avatar(row["avatar_path"])
            conn.execute("UPDATE users SET avatar_path = NULL WHERE id = ?", (user_id,))
            conn.commit()
            return jsonify(_profile_dict(conn, user_id))

        file = request.files.get("avatar")
        if file is None or not file.filename:
            return jsonify({"error": _("No file received.")}), 400
        ext = AVATAR_CONTENT_TYPES.get(file.mimetype)
        if ext is None:
            return jsonify({"error": _("Unsupported format (JPEG, PNG, or WebP only).")}), 400
        data = file.read(AVATAR_MAX_BYTES + 1)
        if len(data) > AVATAR_MAX_BYTES:
            return jsonify({"error": _("Image too large (2 MB max).")}), 400

        AVATAR_DIR.mkdir(parents=True, exist_ok=True)
        if row["avatar_path"]:
            _unlink_avatar(row["avatar_path"])
        filename = f"{user_id}.{ext}"
        (AVATAR_DIR / filename).write_bytes(data)
        conn.execute("UPDATE users SET avatar_path = ? WHERE id = ?", (filename, user_id))
        conn.commit()
        return jsonify(_profile_dict(conn, user_id))


@bp.route("/api/profile/avatar-image")
def api_profile_avatar_image():
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        row = conn.execute("SELECT avatar_path FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row["avatar_path"]:
        abort(404)
    path = _contained(AVATAR_DIR, row["avatar_path"])
    if path is None or not path.exists():
        abort(404)
    content_type = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(path.suffix.lstrip("."))
    return send_file(path, mimetype=content_type)
