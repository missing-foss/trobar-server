#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Trobar — Flask web app + device-facing sync API."""

import concurrent.futures
import difflib
import hashlib
import json
import logging
import os
import posixpath
import secrets
import shutil
import signal
import sqlite3
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, NoReturn
from urllib.parse import quote, urlsplit

import click
from flask import (Flask, jsonify, request, render_template, send_file, abort, Response, session, redirect,
                   url_for, copy_current_request_context, got_request_exception)
from flask_babel import Babel, gettext as _, get_locale
from flask_compress import Compress
from markupsafe import Markup, escape
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash, check_password_hash
from authlib.integrations.flask_client import OAuth

import album_lookup
import artist_images
import cover_warmup
import covers
import acoustid_link
import db
import device_store
import emby_client
import filesystem_client
import fingerprint
import history_cache
from js_i18n import build as _build_js_i18n
import jellyfin_client
import jobs
import lastfm
import lastfm_keys
import library_quiz
import lidarr_client
import lidarr_requests
import listenbrainz
import credential_store
import koito
import maloja
import lms_client
import artist_mbid_backfill
import disc_total_backfill
import mbid_backfill
import music_assistant_client
import mirror
import mirror_emby
import mirror_jellyfin
import mirror_music_assistant
import mirror_plex
import mirror_runs
import mirror_subsonic
import play_forward
import playlist_sync
import provider_config
import plex_client
import provenance
import roon_client
import scanner
import settings
import subsonic_client
import suggestions
import sync_state
import spotify_client
import spotify_forget
import spotify_expiry
import spotify_public_client
import tidal_client
import transcode
import url_guard
import ytmusic_client

import device_api
import devices
import library
import ops
import user_profile
import admin
import app_api
import playlists
import jellyfin_link
import plex_link
import selections
import integrations
import notifications
import auth
import tidal_share_routes
import web_server
import write_lock_guard
from web_common import (
    APP_API_VERSION,
    write_oidc_state_cookie,
    DASHBOARD_WIDGET_CATALOG,
    DirectListener,
    VALID_SELECTION_TYPES,
    _ALBUM_ARTIST,
    _DEVICE_PLAYLIST_ENTRIES_MAX,
    _EXPOSURE_LOCK,
    _EXPOSURE_WINDOW_S,
    _PROVIDERS,
    _PROVIDER_SWITCH_LOCK,
    _RL_LOCK,
    _RankingUnavailable,
    _active_provider,
    _active_provider_id,
    _add_subscription,
    _admin_counts,
    _app_authenticates,
    _apply_dashboard_widgets_patch,
    _artist_image_config,
    _artist_image_response,
    _authenticated_device,
    _basket_add,
    _basket_fan_out,
    _basket_last_destinations_dict,
    _basket_set_last_destination,
    _client_ip,
    _config_int,
    _contained,
    _cover_response,
    _create_playlist,
    _delete_playlist,
    _delete_subscription,
    _device_dashboard_widgets,
    _device_list,
    _forward_auth_username,
    _device_rows_for_user,
    _device_usage,
    _end_other_sessions,
    _exclude_unresolved_tracks,
    _exposure_peers,
    _has_delegation,
    _invalid_url_message,
    _is_admin,
    _is_valid_url,
    _library_cover_row,
    _library_similar_artists,
    _library_stats,
    _meta_file,
    _mirror_coverage,
    _most_played_for,
    _most_played_limit,
    _music_root_is_readonly,
    _own_subscriptions,
    _provision_user,
    _ranked_album_keys_for_user,
    _rate_limited,
    _recently_added_for,
    _recently_released_for,
    _record_failure,
    _refresh_autofit_after_limit_change,
    _refresh_subscription,
    _require_device_access,
    _require_playlist_visible,
    _require_playlist_visible_by_id,
    _rl_failures,
    _selections_for,
    _session_user_id,
    _set_lidarr_requests,
    _spotify_experimental_enabled,
    _start_playlist_sync,
    _suggestions_for,
    _trusted_proxy,
    _unresolved_tracks_of,
    _update_playlist,
    _validated_device_name,
    _validated_device_type,
    _validated_max_size_bytes,
    _validated_period,
    _validated_source_of_truth,
    _validated_transcode_format,
    _visible_playlists,
    _widget_catalog,
    _write_playlist_tracks,
    get_current_user_id,
    oauth,
    require_admin,
)

# #297: wire job types to their handlers at import, in ONE place. Registration
# lives here rather than in the owning modules so jobs.py never imports them
# (circular) and they never import jobs.py just to register — the queue stays
# ignorant of every feature, and the full set of job types is readable in a
# single spot. Registering at import (harmless — it only populates a dict) while
# the worker itself starts only in __main__ is deliberate: the test suite
# imports this module and must NOT acquire a background worker, but a handler
# that isn't registered would make a queued job look like a wiring bug.
# #301: LOG_LEVEL, applied to TROBAR'S OWN LOGGERS ONLY — never the root logger.
#
# Every module here does `logging.getLogger(__name__)`, and since they're
# top-level modules (not a package) there's no shared parent to configure, hence
# the explicit list. test_logging.py asserts this list matches the modules that
# actually define a logger, so it can't silently rot when one is added.
#
# An ALLOWLIST rather than "root at LOG_LEVEL, third-party pinned back", because
# DEBUG on the root logger leaks credentials. Measured: urllib3 logs full request
# URLs at DEBUG, and subsonic_client puts auth material in the query string
# (`u`, `t`, `s` — a salted-md5 token with its salt, offline-brute-forceable):
#   DEBUG:urllib3.connectionpool:... "GET /rest/ping?u=alice&p=SECRET&v=1.16.1"
# A denylist would need to enumerate every library that might do this (waitress
# logs request lines, authlib handles token exchanges, roonapi is unaudited);
# an allowlist makes anything we haven't thought of safe by default. Verified
# that our loggers still emit at DEBUG while urllib3/waitress stay silent.
#
# Header-borne secrets (X-Plex-Token, X-Emby-Token, Jellyfin api_key, OAuth
# bearers) are NOT logged by urllib3 — that needs
# http.client.HTTPConnection.debuglevel, which nothing here sets. Don't set it.
_APP_LOGGERS = (
    "main",  # also Flask's app.logger, since the app is named after this module
    "acoustid_link", "album_artist", "album_lookup", "artist_image_keys", "artist_mbid_backfill", "artist_images", "disc_total_backfill", "audiodb_client",
    "artist_mbid_lookup", "autofit", "basket_store", "cover_links", "cover_warmup", "covers", "credential_store", "db", "device_store", "admin", "app_api", "auth",
    "device_api", "device_plays", "devices",
    "integrations", "library", "ops", "playlists", "jellyfin_link", "plex_link", "plex_member", "jellyfin_member", "selections", "user_profile", "web_common", "web_server",
    "emby_client", "filesystem_client", "fingerprint", "history_cache", "history_rules", "history_tracks", "identity", "koito",
    "gaps", "itunes_library", "jellyfin_client", "jobs", "lastfm", "lastfm_keys", "library_quiz", "lidarr_client",
    "lidarr_requests", "listenbrainz", "lms_client", "maloja", "matching", "mbid_backfill", "musicbrainz_pace",
    "play_direct",
    "play_forward",
    "mediabrowser_client",
    "mirror", "mirror_copies", "mirror_emby", "mirror_jellyfin", "mirror_mediabrowser", "mirror_notes", "mirror_music_assistant",
    "mirror_plex", "mirror_runs", "mirror_sinks", "mirror_subsonic", "music_assistant_client",
    "notifications", "notification_text", "js_i18n", "old_connection", "player_profiles",
    "playlist_sync",
    "plex_client",
    "provenance", "provider_config", "roon_client", "rule_playlists", "scanner", "sealed_token", "selection_store", "settings",
    "source_health", "spotify_client", "spotify_forget", "spotify_expiry", "spotify_keep", "spotify_mirror", "spotify_public_client", "spotify_public_removal", "spotify_token", "subsonic_client", "suggestions", "sync_state",
    "tidal_client", "tidal_public_client", "tidal_share_routes", "tidal_shares", "tidal_token", "token_store", "track_merge", "transcode", "unresolved_store", "url_guard",
    "write_lock_guard", "ytmusic_client",
)


def _configure_logging() -> None:
    """Root stays at WARNING and gets the handler; our own loggers get
    LOG_LEVEL. A child logger's records are filtered by ITS level and then
    handled by root's handler regardless of root's level, so this yields our
    DEBUG without anyone else's.

    An unrecognised LOG_LEVEL warns and falls back to WARNING rather than
    raising — a typo in an env var must not stop the server booting, same
    posture as the other startup checks."""
    requested = os.environ.get("LOG_LEVEL", "WARNING").strip().upper()
    resolved = logging.getLevelNamesMapping().get(requested)
    level = logging.WARNING if resolved is None else resolved
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        force=True,
    )
    for name in _APP_LOGGERS:
        logging.getLogger(name).setLevel(level)
    if resolved is None:
        logging.getLogger("main").warning(
            "LOG_LEVEL=%r isn't a known level (DEBUG/INFO/WARNING/ERROR/CRITICAL) "
            "— using WARNING.", requested)


_configure_logging()

# #297 step 3 / #356: LANES. The rule is NOT "does this job decode audio" —
# two of the four types below decode audio in LANE_SHORT, and (since #334)
# fingerprint.JOB_TYPE decodes none at all despite being LANE_LONG. The real
# split is whether a single execution RUNS TO COMPLETION internally (loops
# until its whole backlog is drained, no fixed upper bound — a full library
# scan; provenance.ensure_library_fingerprints, which explicitly loops until
# nothing pending remains; fingerprint.JOB_TYPE's AcoustID/MusicBrainz
# lookup, which does the same over the network) versus processes ONE capped
# batch (each job's own _BATCH_LIMIT, currently 100 everywhere) and returns,
# relying on being re-triggered for the rest. A capped batch has a bounded
# worst case even when every item in it is an audio decode — see
# jobs._LANE_BY_TYPE.
def _run_library_scan(payload, report):
    """scanner.run_job, then _sync_after_scan. Wired here because the
    follow-up needs the playlist side, which scanner.py doesn't know about.
    The scan has succeeded once run_job returns: a failure in the follow-up
    is logged, never raised, so the scan's counts stay its outcome."""
    result = scanner.run_job(payload, report)
    try:
        _sync_after_scan(result)
    except Exception:
        logging.getLogger("main").exception("scan finished but asking for a playlist sync failed")
    return result


jobs.register(scanner.JOB_TYPE, _run_library_scan, lane=jobs.LANE_LONG,
              on_retry=scanner.retry_payload)
jobs.register(fingerprint.JOB_TYPE, fingerprint.run_job, lane=jobs.LANE_LONG)
# Network-bound like the fingerprint lookup, and on the same lane for the
# same service: one job at a time per lane keeps the two from querying
# MusicBrainz at once. It drains every pending gap in one run.
jobs.register(album_lookup.JOB_TYPE, album_lookup.run_job, lane=jobs.LANE_LONG)
# One playlist's Lidarr requests: a round trip per missing album, so no fixed
# upper bound on how long it takes.
jobs.register(lidarr_requests.JOB_TYPE, lidarr_requests.run_job, lane=jobs.LANE_LONG)
# A one-time re-read of every library file's tags for its MusicBrainz
# recording id; runs to completion over the whole library.
jobs.register(mbid_backfill.JOB_TYPE, mbid_backfill.run_job, lane=jobs.LANE_LONG)
jobs.register(artist_mbid_backfill.JOB_TYPE, artist_mbid_backfill.run_job, lane=jobs.LANE_LONG)
jobs.register(disc_total_backfill.JOB_TYPE, disc_total_backfill.run_job, lane=jobs.LANE_LONG)
jobs.register(play_forward.JOB_TYPE, play_forward.run_job, lane=jobs.LANE_LONG)
# #356: both of these decode audio (rematch's per-candidate re-verification,
# device_fingerprints' per-track compute) — genuinely SHORT anyway, because
# both are one _BATCH_LIMIT=100 batch per execution, not a drain-the-backlog
# loop. Moving either LONG would queue it behind hours-long scans/backfills,
# which is worse for what these exist to do: make a device's OWN sync useful
# again soon, not eventually.
jobs.register(provenance.JOB_TYPE_REMATCH, provenance.rematch_device)
jobs.register(provenance.JOB_TYPE_DEVICE_FINGERPRINTS, provenance.run_device_fingerprints_job)
def _library_fingerprints_then_lookup(payload, report):
    """#334: the keyless fingerprint pass, then queue the AcoustID lookup.

    The lookup CONSUMES what this produces (it needs tracks.fingerprint and no
    longer decodes audio itself), so the producer tells it when there is something
    to consume. That is what makes the two order-independent: run the lookup first
    and it finds nothing and exits; this pass then computes fingerprints and queues
    it again. Before #334 the ordering was a sentence in a release note, and it was
    ignored within hours of being written.

    Wired here rather than inside provenance.py so that module needs no import of
    fingerprint or jobs — main.py is where cross-module wiring lives (see
    jobs.register's docstring).

    Only when something was actually computed: an empty pass means the library is
    already fingerprinted, and the lookup was queued alongside this job by
    scanner._queue_post_scan_jobs anyway."""
    result = provenance.ensure_library_fingerprints(payload, report)
    if result.get("computed"):
        with db.connection() as conn:
            jobs.enqueue(conn, fingerprint.JOB_TYPE, dedupe_key=fingerprint.JOB_TYPE)
    return result


jobs.register(provenance.JOB_TYPE_LIBRARY_FINGERPRINTS,
              _library_fingerprints_then_lookup, lane=jobs.LANE_LONG)

# #362: scheduled rescanning, off by default (scan_interval_hours=0). Wired
# here rather than at scanner.py's import time for the same reason every
# other registration on this page is — main.py is where cross-module wiring
# lives, so a module can be imported (by tests, by the setup CLI) without
# silently acquiring background behaviour.
jobs.on_idle(scanner.maybe_schedule_rescan)
jobs.on_idle(mbid_backfill.maybe_queue)
jobs.on_idle(artist_mbid_backfill.maybe_queue)
jobs.on_idle(disc_total_backfill.maybe_queue)
# Re-make the covers a normal scan dropped, one album at a time.
jobs.on_idle(cover_warmup.warm_some)


def _run_playlist_sync(payload, report):
    """#297 step 3: playlist_sync.py's own job payload only ever carries
    `provider_id` (a JSON-serializable string) — the live provider MODULE has
    to be resolved back from it, and only main.py's `_PROVIDERS` dict can do
    that (defined further down this file; fine to reference here since this
    function isn't called until well after the whole module has imported).
    Wired here rather than inside playlist_sync.py for the same reason
    _library_fingerprints_then_lookup lives here and not in provenance.py —
    see jobs.register's docstring. `report` gets the count of playlists
    synced so far, with no total: a sync has no single natural denominator
    the way a file walk does (multiple merge passes — primary provider,
    filesystem, Roon profiles, Tidal, Spotify — each a different size). Its
    call before each playlist is also where an admin's cancel stops the sync.

    The provider is the one active when the job RUNS, not the
    `provider_id` the payload recorded when it was queued: a sync queued
    just before a library-source switch and run after it would otherwise
    list the old provider and write back the playlists the switch removed,
    which nothing would ever clean up (each sync cleans only its own
    sources). The payload keeps the id for the jobs view."""
    with db.connection() as conn:
        provider_id = _active_provider_id(conn)
    try:
        return playlist_sync.sync_playlists(_PROVIDERS[provider_id], provider_id, report)
    finally:
        # A member who disconnected Spotify while this ran may have had
        # playlists written back after their deletion was queued.
        with db.connection() as conn:
            spotify_forget.queue_if_pending(conn)


jobs.register(playlist_sync.JOB_TYPE, _run_playlist_sync)
jobs.register(spotify_forget.JOB_TYPE, spotify_forget.run_job)


_spotify_deadline_checked = 0.0


def _queue_spotify_deadlines() -> None:
    """An ended Spotify link's playlists go 5 days after it ended, whether
    or not a playlist sync runs then: looked at every few minutes while the
    worker idles. Both lanes may call this at once; the job is queued only
    once (spotify_forget.queue)."""
    global _spotify_deadline_checked
    now = time.monotonic()
    if now - _spotify_deadline_checked < 600:
        return
    _spotify_deadline_checked = now
    with db.connection() as conn:
        spotify_forget.queue_if_pending(conn)


jobs.on_idle(_queue_spotify_deadlines)


# Set when a scan changed the library and a playlist sync should follow
# (_sync_after_scan); cleared once a sync that starts after the scan is
# queued. In app_config, so it survives a restart.
_SYNC_AFTER_SCAN_PENDING = "playlist_sync_after_scan_pending"


def _sync_after_scan(result: dict) -> None:
    """After a scan that added, updated or removed tracks, ask for one
    playlist sync, so playlists, device playlists and mirrors pick up the
    change. A scan that changed nothing asks for nothing. Off with the
    playlist_sync_after_scan setting (on unless set to "0"), and nothing
    before setup has finished.

    Asked for through a pending flag that _maybe_schedule_playlist_sync
    acts on, not by queueing directly: a sync that is already RUNNING may
    have read the tracks before this scan wrote them, and the dedupe key
    would turn a direct start_sync into a no-op. The hook waits for the
    running one to end, then queues another. One already QUEUED will read
    the new tracks, and counts as the sync asked for."""
    if not any(result.get(k) for k in ("added", "updated", "removed")):
        return
    with db.connection() as conn:
        if not db.get_config(conn, "setup_completed") \
                or db.get_config(conn, "playlist_sync_after_scan") == "0":
            return
        db.set_config(conn, _SYNC_AFTER_SCAN_PENDING, "1")
        conn.commit()
    _maybe_schedule_playlist_sync()


def _maybe_schedule_playlist_sync() -> None:
    """Queue a playlist sync when one is asked for: the schedule says one is
    due (playlist_sync.sync_due), or a scan left the pending flag set
    (_sync_after_scan). Registered with jobs.on_idle, like the scheduled
    rescan. Nothing before setup has finished: the provider isn't chosen
    yet. Skipped, not waited for, while a provider switch holds the lock;
    the next idle cycle tries again.

    While a sync is running, nothing is queued and the flag stays set; a
    queued sync clears it. The schedule needs no such care: the running
    sync's end restarts its interval anyway."""
    if not _PROVIDER_SWITCH_LOCK.acquire(blocking=False):
        return
    try:
        with db.connection() as conn:
            if not db.get_config(conn, "setup_completed"):
                return
            pending = db.get_config(conn, _SYNC_AFTER_SCAN_PENDING) == "1"
            state = playlist_sync.sync_job_state(conn)
            if state == "queued" and pending:
                db.set_config(conn, _SYNC_AFTER_SCAN_PENDING, None)
                conn.commit()
                return
            if state is not None or not (pending or playlist_sync.sync_due(conn)):
                return
            provider_id = _active_provider_id(conn)
        result = playlist_sync.start_sync(_PROVIDERS[provider_id], provider_id)
        if result.get("status") == "started" and pending:
            with db.connection() as conn:
                db.set_config(conn, _SYNC_AFTER_SCAN_PENDING, None)
                conn.commit()
    finally:
        _PROVIDER_SWITCH_LOCK.release()


jobs.on_idle(_maybe_schedule_playlist_sync)

app = Flask(__name__)
# Behind a TLS-terminating reverse proxy (Traefik), the request reaches Flask
# over plain HTTP on the container port, so url_for(_external=True) would build
# http:// URLs. That breaks OIDC: the redirect_uri must be the real https URL
# to match what's registered at the IdP. ProxyFix makes Flask honour
# the proxy's X-Forwarded-Proto/Host so external URLs are correct. Safe here
# because the app port is never published directly — only the trusted proxy
# (on the `proxy` docker network) can reach it, so these headers can't be
# spoofed by an outside client.
#
# x_for=1: trust exactly one hop of X-Forwarded-For, matching the deployment
# model (docs/operations/networking.md — one reverse proxy, app never exposed
# directly). ProxyFix then rewrites environ["REMOTE_ADDR"] from the
# RIGHT-most XFF entry (the one the trusted proxy itself appended), which is
# what makes it safe to trust: the proxy appends rather than replaces, so
# anything to its left is whatever the client claimed and must be ignored.
# Read via request.remote_addr (see _client_ip below), never by re-parsing
# X-Forwarded-For by hand — a hand-rolled `.split(",")[0]` picks the
# LEFT-most (attacker-supplied) entry instead and was exactly how this app
# shipped for a while (#382): the brute-force backoff below
# keyed on a value the client could rotate every request, for a bucket that
# never accumulated a single failure.
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1, x_for=1)  # type: ignore[method-assign]
app.wsgi_app = DirectListener(app.wsgi_app)  # type: ignore[method-assign]
# Doesn't help the audio files themselves (FLAC is already losslessly
# compressed — gzipping it again saves ~nothing) but /api/device/changes
# can return a large JSON body listing thousands of pending tracks on a
# big sync, and JSON text compresses very well.
app.config["COMPRESS_MIMETYPES"] = ["application/json"]
app.config["COMPRESS_MIN_SIZE"] = 500
Compress(app)

# Session-cookie hardening. The app is served over HTTPS behind
# Traefik, so mark the session cookie Secure (override with
# SESSION_COOKIE_SECURE=0 for plain-http local dev, else login breaks there)
# and SameSite=Lax. HttpOnly is Flask's default but we assert it. SameSite=Lax
# is also the app's primary CSRF posture — browsers won't attach the cookie to
# cross-site POSTs — backed up by _reject_cross_site_mutations() below.
app.config["SESSION_COOKIE_HTTPONLY"] = True
# Sliding: a session is permanent (see _start_session) and Flask re-signs its
# cookie on every request, so it lasts SESSION_LIFETIME_DAYS since the last
# visit. Flask checks the age server-side when it loads the cookie.
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(
    days=max(1, int(os.environ.get("SESSION_LIFETIME_DAYS", "30") or 30)))
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.environ.get("SESSION_COOKIE_SECURE", "1").lower() not in ("0", "false", "no")
)

# #92: cap the request body. Flask's default is unbounded, and JSON endpoints
# read the whole body into memory (request.get_json), so an oversized body is a
# cheap memory-pressure DoS. 4 MB comfortably clears the 2 MB avatar upload —
# the only large legitimate body — so anything bigger gets an automatic 413.
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024


# Registered before every other request hook, so a transaction any of them
# opens is already named. The route rule, never the URL: a URL carries ids
# and query arguments, and the log only needs to say which route held the
# write lock (write_lock_guard).
def _route_label() -> str:
    rule = request.url_rule.rule if request.url_rule is not None else "(no route)"
    return f"{request.method} {rule}"


@app.before_request
def _name_write_lock_holder() -> None:
    write_lock_guard.set_holder(_route_label())


@app.teardown_request
def _clear_write_lock_holder(_exc) -> None:
    write_lock_guard.set_holder(None)


def _log_locked_request(_sender, exception, **_extra) -> None:
    write_lock_guard.log_if_locked(exception, _route_label())


got_request_exception.connect(_log_locked_request, app)


@app.after_request
def _security_headers(resp):
    """#92: defense-in-depth response headers on every response. A full
    Content-Security-Policy is deferred (Alpine.js needs `unsafe-eval`, so a
    strict CSP needs its own build); HSTS is best set at the TLS-terminating
    reverse proxy, not here."""
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    # Drop the "Werkzeug/x.y Python/z" version banner (CVE-matching aid). Under
    # waitress in production this is also set via serve(ident=...); this covers
    # the dev-server path and is harmless (same value) under both.
    resp.headers["Server"] = "trobar"
    return resp


_EXPOSURE_PEER_CAP = 200


def _raw_peer() -> str | None:
    """The socket peer waitress actually saw, before ProxyFix's
    X-Forwarded-For rewrite. None outside a request context (tests)."""
    return request.environ.get("werkzeug.proxy_fix.orig", {}).get("REMOTE_ADDR")


@app.before_request
def _record_exposure_sample() -> None:
    """Only meaningful when trusted_proxy is "*": a pinned value already
    gates who ProxyFix ever sees X-Forwarded-For from (waitress itself
    strips the header from anyone else), so a directly-exposed port can't
    exploit it regardless of what this samples. Skipped in `forward` mode
    too — there the ForwardAuth gate is the real security boundary, and a
    reachable port is a separate question this signal isn't measuring."""
    if _trusted_proxy() != "*" or settings.AUTH_MODE == "forward":
        return
    peer = _raw_peer()
    if not peer:
        return
    now = time.time()
    with _EXPOSURE_LOCK:
        if len(_exposure_peers) < _EXPOSURE_PEER_CAP or peer in _exposure_peers:
            _exposure_peers[peer] = now
        cutoff = now - _EXPOSURE_WINDOW_S
        for stale in [p for p, seen in _exposure_peers.items() if seen < cutoff]:
            del _exposure_peers[stale]


@app.before_request
def _reject_cross_site_mutations():
    """CSRF defense-in-depth: reject state-changing requests that
    carry a cross-origin Origin header. The web UI is same-origin so its Origin
    matches request.host; a cross-site attacker page sends its own Origin and is
    blocked. Non-browser callers (curl) and the device Bearer API send no Origin
    and ride no ambient cookie, so they're unaffected. Paired with SameSite=Lax."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    # Device API authenticates by Bearer token (no session cookie to abuse);
    # the OIDC handshake legitimately crosses origins (IdP → app callback).
    # Trailing slash matters (#99): "/api/device/" is the Bearer token API;
    # "/api/devices*" are the session-cookie-authenticated web endpoints and
    # must keep the Origin check (a bare "/api/device" prefix exempted them).
    # The App API (/api/app/) is Bearer-authenticated too -- the same device
    # token, acting as the device's owner -- so the same reasoning exempts it.
    if request.path.startswith("/api/device/") or request.path.startswith("/api/app/") \
            or request.path.startswith("/oidc/"):
        return None
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).netloc != request.host:
        abort(403, description=_("Cross-site request blocked"))
    return None


def _get_locale() -> str:
    lang = request.cookies.get("lang")
    if lang in ("en", "fr"):
        return lang
    return request.accept_languages.best_match(["en", "fr"]) or "en"


babel = Babel(app, locale_selector=_get_locale)
app.jinja_env.globals["get_locale"] = get_locale


def accent(message: str) -> Markup:
    """A translated message whose part in [brackets] shows in the accent
    colour, so each language picks its own accented words ("Thank [you]",
    "[Merci]"). A message without a bracketed part shows plain."""
    before, opened, rest = message.partition("[")
    inner, closed, after = rest.partition("]")
    if not (opened and closed):
        return escape(message)
    return Markup('{}<span class="text-accent">{}</span>{}').format(before, inner, after)


app.jinja_env.globals["accent"] = accent

# DB-first (app_config 'music_root', set by the setup wizard),
# env var only seeds the initial default — see db.get_music_root(). Read
# fresh at each call site below rather than cached here, so a change in the
# wizard takes effect immediately.


# Bound to the app here rather than at creation: the registry itself lives
# in web_common, since the admin routes reset its Tidal and Spotify clients.
# OAuth(app) is exactly OAuth() then init_app(app). Nothing may call
# oauth.register() before this line: until init_app has run, register()
# returns a lazy proxy rather than a client.
oauth.init_app(app)
app.after_request(write_oidc_state_cookie)
if settings.AUTH_MODE == "oidc":
    # server_metadata_url points Authlib at the IdP's discovery document; it
    # handles endpoint discovery, JWKS fetch/caching, and full ID-token
    # validation (signature + standard claims + nonce) on token exchange.
    oauth.register(
        name="oidc",
        client_id=settings.OIDC_CLIENT_ID,
        client_secret=settings.OIDC_CLIENT_SECRET,
        server_metadata_url=f"{settings.OIDC_ISSUER.rstrip('/')}/.well-known/openid-configuration",
        # PKCE (S256) on top of the confidential-client secret — defense in
        # depth, recommended by OAuth 2.1 even when a client secret is present.
        client_kwargs={"scope": settings.OIDC_SCOPES, "code_challenge_method": "S256"},
    )


def _forward_auth_warnings() -> list[str]:
    """What the server says at startup about trusting more than a forward-mode
    deployment may realise. Printed by __main__; a function so it is tested."""
    if settings.AUTH_MODE != "forward":
        return []
    warnings = []
    if not settings.FORWARD_AUTH_SECRET:
        warnings.append(
            "AUTH_MODE=forward with no FORWARD_AUTH_SECRET set — the app trusts "
            "identity headers with no verification that a trusted proxy set them. Ensure the app "
            "port is NEVER exposed directly and your proxy strips client-supplied X-authentik-* "
            "headers. Set FORWARD_AUTH_SECRET (injected by your proxy) to fail-closed instead.")
    if settings.DEV_SERVER:
        warnings.append(
            "AUTH_MODE=forward with TROBAR_DEV_SERVER on — a request without the identity "
            "header is let in as DEV_USER instead of refused. Local development only: never "
            "run this on an instance anyone else can reach.")
    return warnings


_SECRET_KEY_FILE = db.DATA_DIR / "flask_secret_key"


def _load_or_create_secret_key() -> bytes:
    if _SECRET_KEY_FILE.exists():
        return _SECRET_KEY_FILE.read_bytes()
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    key = os.urandom(32)
    _SECRET_KEY_FILE.write_bytes(key)
    # Whoever holds this key can forge session cookies — keep it owner-only
    # at rest. Best-effort (see db.get_conn).
    try:
        os.chmod(db.DATA_DIR, 0o700)
        os.chmod(_SECRET_KEY_FILE, 0o600)
    except OSError:
        pass
    return key


app.secret_key = _load_or_create_secret_key()


@app.before_request
def _require_session_when_app_authenticates():
    """Bites when the app itself is responsible for authentication — AUTH_MODE
    local or oidc, and on the emergency port regardless of mode — in all these
    cases nothing upstream of Flask has verified who's asking, so a session is
    mandatory. In `forward` mode the proxy signs users in, and what is
    mandatory is that the request came through it (_forward_auth_username),
    or a session from before; get_current_user_id checks the same again where
    a route needs the user. The device API and #446's
    read-only integration API each authenticate by their own Bearer token
    regardless of any of this, never by session."""
    # #446: the /api/integrations/ prefix is exempted wholesale, not this
    # one route by name -- a future route added under it is login-exempt by
    # default, so forgetting to call _authenticated_integration_token() there
    # would leave it fully UNauthenticated rather than merely over-permissioned.
    # Same shape as the existing /api/device/ exemption, not a new risk,
    # but worth remembering before adding a second route under this prefix.
    # /api/app/ is the third Bearer-authenticated prefix (the phone's own
    # screens, acting as the device's owner). Same wholesale exemption, same
    # standing warning: a route added under it without calling
    # _authenticated_app_user() is unauthenticated, not merely over-permissioned.
    if request.path.startswith("/api/device/") or request.path.startswith("/api/integrations/") \
            or request.path.startswith("/api/app/") \
            or request.path.startswith("/static") \
            or request.path.startswith("/set-language/") \
            or request.path.startswith("/oidc/") \
            or request.path in ("/login", "/logout", "/api/enrollment/redeem", "/healthz"):
        # #163: redeem is the one enrollment path a session-less device hits (it
        # has no token yet); the grant that authorizes it is its credential.
        # /api/enrollment/grant stays session-gated (it's minted by a web user).
        # /healthz answers only whether the database does (see ops.py).
        return None
    with db.connection() as conn:
        if _session_user_id(conn) is not None:
            return None
    if not _app_authenticates():
        _forward_auth_username()
        return None
    if request.path.startswith("/api/"):
        abort(401, description=_("Login required"))
    return redirect(url_for("auth.login"))


@app.before_request
def _require_setup_wizard():
    """AUTH_MODE=local only. oidc/forward modes provision the admin
    externally (verified ID-token claim / proxy header + ADMIN_USERNAME
    self-promotion, see _provision_user) and have no equivalent "first admin
    account" step to walk through, so the wizard doesn't apply there at all.
    Only ever redirects actual page loads
    (not /api/* calls) for a logged-in admin whose session predates — or
    survived closing the tab during — an unfinished wizard: completion is a
    persisted app_config flag, not tied to how many users happen to exist."""
    if settings.AUTH_MODE != "local" or request.path.startswith("/api/") or request.path.startswith("/static") \
            or request.path.startswith("/set-language/") \
            or request.path in ("/login", "/logout", "/setup", "/healthz"):
        # /healthz too: this gate opens the database first, so with it down
        # it would answer 500 for /healthz instead of /healthz's own 503.
        return None
    with db.connection() as conn:
        user_id = _session_user_id(conn)
        if user_id is None:
            return None  # the other before_request hook handles getting them to /login first
        if not _is_admin(conn, user_id) or db.get_config(conn, "setup_completed"):
            return None
    return redirect(url_for("auth.setup_wizard"))


@app.errorhandler(HTTPException)
def api_error_json(e: HTTPException):
    """Every /api/* route is fetch()-driven from the web UI (or the Android
    client, for /api/device/*) — none of them have an HTML error page to
    fall back on usefully. Widened from device-only to all of /api/ after
    noticing the new admin/account endpoints' descriptive abort() messages
    ("This username already exists" etc.) were silently never reaching
    the frontend, which saw an HTML error page and fell back to a bare
    'HTTP 400'."""
    if request.path.startswith("/api/"):
        return jsonify({"error": e.description or e.name}), e.code
    return e


@app.errorhandler(sqlite3.OperationalError)
def api_locked_json(e: sqlite3.OperationalError):
    """A request that waited for the database and gave up says so where it
    was made: a change, that it wasn't saved. Its code tells it from the
    page's other 503s, a listening service that didn't answer. Any other
    database error stays the 500 it is."""
    if not (write_lock_guard.is_locked(e) and request.path.startswith("/api/")):
        raise e
    write_lock_guard.log_if_locked(e, _route_label())
    # The count of a rule is a POST that saves nothing.
    reads = request.method in ("GET", "HEAD") or request.endpoint == "playlists.api_rule_playlist_count"
    said = _("The server is busy. Try again in a moment.") if reads else _("Not saved. Try again.")
    return jsonify({"error": said, "code": "database_busy"}), 503

# ---------------------------------------------------------------------------
# Current-user resolution (web UI only — trusts Authentik's ForwardAuth
# headers, since that router is gated by authentik@file in Traefik; the
# device API never calls this, it authenticates by per-device Bearer token)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Web UI
# ---------------------------------------------------------------------------


@app.route("/")
def index():
    with db.connection() as conn:
        # follow-up: bumped whenever the artist-image cache is
        # cleared (key/provider change) — rides into artistImageUrl() as a
        # cache-busting param so a plain page reload shows the re-fetched
        # images instead of the browser's day-old copies.
        epoch = db.get_config(conn, "artist_images_epoch") or "0"
        # The same for album covers: bumped when a scan drops cached covers.
        covers_epoch = db.get_config(conn, "covers_epoch") or "0"
    return render_template("index.html", js_i18n=_build_js_i18n(),
                           artist_images_epoch=epoch, covers_epoch=covers_epoch,
                           thanks_card_syncs=user_profile.THANKS_CARD_SYNCS,
                           show_logout=_app_authenticates())


# --- About -------------------------------------------------------
# VERSION/LICENSE/THIRD_PARTY_NOTICES.md sit next to main.py in the image
# (Dockerfile copies them); in a dev checkout they're one level up, at the
# repo root. Update checks are client-side and user-initiated only (the
# browser calls the GitHub releases API on button press) — the server never
# phones home.


@app.route("/api/about")
def api_about():
    version_file = _meta_file("VERSION")
    version = version_file.read_text(encoding="utf-8").strip() if version_file else "unknown"
    return jsonify({"version": version})


@app.route("/about/<doc>")
def about_doc(doc):
    names = {"license": "LICENSE", "notices": "THIRD_PARTY_NOTICES.md"}
    if doc not in names:
        abort(404)
    path = _meta_file(names[doc])
    if path is None:
        abort(404)
    return path.read_text(encoding="utf-8"), 200, {"Content-Type": "text/plain; charset=utf-8"}


def _safe_referrer() -> str:
    r"""The referrer, but only if it points back into this app — otherwise the
    home page. Prevents an open redirect from a crafted Referer.

    Two conditions, and the second is the one a host check alone does not
    give you: the referrer's host must be ours (or absent), AND the path must
    be a single absolute path rather than something the browser re-reads as
    an authority. `//evil.example` and `/\evil.example` both satisfy "starts
    with a slash" while being resolved as protocol-relative URLs to another
    origin — so the host we validated is not the host the browser arrives at,
    and validating it proved nothing. Every rejected shape is named in
    SafeReferrerTests rather than left implied by this paragraph."""
    ref = request.referrer
    if ref:
        u = urlsplit(ref)
        if not u.netloc or u.netloc == request.host:
            path = u.path or "/"
            if path.startswith("/") and not path.startswith(("//", "/\\")):
                return path + (("?" + u.query) if u.query else "")
    return url_for("index")


@app.route("/set-language/<lang>")
def set_language(lang):
    if lang not in ("en", "fr"):
        abort(404)
    resp = redirect(_safe_referrer())
    resp.set_cookie("lang", lang, max_age=60 * 60 * 24 * 365, samesite="Lax")
    return resp


# The library reads below are shared by the session routes and the App API
# routes (/api/app/library/*): one implementation, two front doors that differ
# only in who authenticates. None of these queries is per-user -- the library
# is the household's -- except similar-artists, which reads the acting user's
# Last.fm key.


@app.route("/api/dashboard/catalog")
def api_dashboard_catalog():
    """The widget catalog the web client renders from -- see
    DASHBOARD_WIDGET_CATALOG for why it is served rather than embedded."""
    return jsonify(_widget_catalog())


def _acting_user_id() -> int:
    with db.connection() as conn:
        return get_current_user_id(conn)


@app.route("/api/lastfm/status")
def api_lastfm_status():
    """Header status-dot backing — separate from /api/suggestions since that
    endpoint can legitimately return [] for reasons that have nothing to do
    with whether the Last.fm connection itself is healthy (nothing currently
    qualifies vs. the account/key actually being broken)."""
    return jsonify(_lastfm_answer(_acting_user_id()))


def _lastfm_answer(user_id: int) -> dict:
    with db.connection() as conn:
        user = conn.execute(
            "SELECT lastfm_username, lastfm_api_key FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not user["lastfm_username"]:
            return {"configured": False, "ok": False, "refused": None, "fallback": False,
                    "server_key": bool(lastfm_keys.server_key(conn))}
        api_base = db.get_config(conn, "lastfm_api_base") or ""
        choice = lastfm_keys.read_key(conn, user["lastfm_api_key"])
        ok = lastfm.check_connection(user["lastfm_username"], choice.key, api_base)
        if not ok and choice.whose == "own" and lastfm_keys.refused(choice):
            # Refused just now: the server's key, if it has one that works,
            # takes over at once rather than on the next page.
            retry = lastfm_keys.read_key(conn, user["lastfm_api_key"])
            if retry.fell_back:
                ok = lastfm.check_connection(user["lastfm_username"], retry.key, api_base)
                if ok or not lastfm_keys.refused(retry):
                    choice = retry
        # refused: whose key Last.fm refused ("own" or "server"), so the page
        # can say whose to change; fallback: the person's own key was refused
        # and the server's is used instead, which their Profile says.
        # server_key: whether this server has a Last.fm key of its own to
        # fall back to, so "clear your key" is only offered when it helps.
        return {"configured": True, "ok": ok, "refused": lastfm_keys.refused(choice),
                "fallback": choice.fell_back, "server_key": bool(lastfm_keys.server_key(conn))}


@app.route("/api/maloja/status")
def api_maloja_status():
    """Maloja counterpart of /api/lastfm/status, for the header badge:
    configured when the Profile has a URL, ok when a Maloja answers there."""
    return jsonify(_maloja_answer(_acting_user_id()))


def _maloja_answer(user_id: int) -> dict:
    with db.connection() as conn:
        user = conn.execute("SELECT maloja_url FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user["maloja_url"]:
        return {"configured": False, "ok": False}
    return {"configured": True, "ok": maloja.check_connection(user["maloja_url"])}


@app.route("/api/koito/status")
def api_koito_status():
    """The Profile's line about the caller's Koito: configured when it has a
    URL; state "ok" when Koito answers a read there, "gated" when it asks for
    a sign-in and no API key is set, "refused" when it turns the API key
    away, "unreachable" otherwise. Trobar never signs in with a password."""
    return jsonify(_koito_answer(_acting_user_id()))


def _koito_answer(user_id: int) -> dict:
    with db.connection() as conn:
        user = conn.execute(
            "SELECT koito_url, koito_api_key_enc FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    if not user["koito_url"]:
        return {"configured": False, "state": "unreachable"}
    api_key = credential_store.decrypt(user["koito_api_key_enc"], user_id, "koito_api_key") or ""
    return {"configured": True, "state": koito.check(user["koito_url"], api_key)}


@app.route("/api/listenbrainz/status")
def api_listenbrainz_status():
    """ListenBrainz counterpart of /api/lastfm/status — same
    configured/ok split for the header badge, no API key involved."""
    return jsonify(_listenbrainz_answer(_acting_user_id()))


def _listenbrainz_answer(user_id: int) -> dict:
    with db.connection() as conn:
        user = conn.execute(
            "SELECT listenbrainz_username FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not user["listenbrainz_username"]:
            return {"configured": False, "ok": False}
        api_base = db.get_config(conn, "listenbrainz_api_base") or ""
        return {"configured": True, "ok": listenbrainz.check_connection(user["listenbrainz_username"], api_base)}


def _history_answers(user_id: int) -> dict:
    """The user's four history services, each as its own status route answers
    it, asked at once: the slowest decides the wait, not their sum. The
    Status page and the notifications both read this, so they agree. The user
    is the caller's to name: a phone's request carries a device token, not
    the session the status routes read."""
    checks = {"listenbrainz": _listenbrainz_answer, "lastfm": _lastfm_answer,
              "maloja": _maloja_answer, "koito": _koito_answer}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(checks)) as pool:
        futures = {name: pool.submit(copy_current_request_context(answer), user_id) for name, answer in checks.items()}
        return {name: f.result() for name, f in futures.items()}


notifications.history_answers = _history_answers


@app.route("/api/status/mine")
def api_status_mine():
    """A member's Status page: their own devices' last syncs, and the
    state of the accounts linked to their own profile. Never another
    person's device or account, whoever asks (an admin's own devices
    included, not every device an admin can see).

    The history sources are checked exactly as their own status routes
    check them, so this page and the header dots never disagree; the four
    run at once, so the slowest decides the wait, not their sum."""
    with db.connection() as conn:
        user_id = get_current_user_id(conn)
        syncs = []
        for d in conn.execute(
            "SELECT id, name, device_type, icon FROM devices WHERE owner_user_id = ? ORDER BY name", (user_id,)
        ):
            status = device_store.sync_status(conn, d["id"])
            syncs.append({"id": d["id"], "name": d["name"], "device_type": d["device_type"], "icon": d["icon"],
                          "last_synced_at": status["last_synced_at"], "pending_count": status["pending_count"]})
        profile = user_profile._profile_dict(conn, user_id)

    accounts = []
    if profile["tidal_connected"]:
        accounts.append({"service": "tidal", "state": "reconnect" if profile["tidal_needs_reconnect"] else "ok"})
    if profile["spotify_connected"] and profile["spotify_experimental_enabled"]:
        accounts.append({"service": "spotify", "state": "ok"})

    for name, a in _history_answers(user_id).items():
        if not a.get("configured"):
            continue
        if name == "koito":
            accounts.append({"service": name, "state": a["state"]})
        elif name == "lastfm" and not a["ok"] and a.get("refused"):
            accounts.append({"service": name, "state": "refused", "whose": a["refused"]})
        else:
            accounts.append({"service": name, "state": "ok" if a["ok"] else "unreachable"})
    return jsonify({"syncs": syncs, "accounts": accounts})


@app.route("/api/suggestions")
def api_suggestions():
    """Merged suggestion feed (#30): recently-added-to-library
    (local scan, no Last.fm needed) first, then Last.fm top-played and
    recently-played if the user has a Last.fm username configured. Deduped
    across sources by (artist, album) — priority order above decides which
    source's copy (and thus which provider's art) wins for an album that
    shows up in more than one."""
    period = _validated_period(request.args.get("period", "6month"))
    with db.connection() as conn:
        # A bare list by default; with_sources=1 (the web page) adds each
        # history source's state, as the App API always does. fresh=1 (the
        # page's Refresh and Retry) asks the services again.
        if request.args.get("fresh") == "1":
            history_cache.clear()
        items, sources = _suggestions_for(conn, get_current_user_id(conn), period)
        if request.args.get("with_sources") == "1":
            return jsonify({"items": items, "sources": sources})
        return jsonify(items)


@app.route("/api/suggestions/most-played")
def api_most_played():
    """#267: a ranked, un-shuffled most-played chart — the user's actual
    Last.fm/ListenBrainz listening, not filtered to the local library or
    what's not-yet-synced like /api/suggestions is (a different intent:
    "what do I listen to" vs. "what should I sync"). Same per-user
    config as /api/suggestions; [] if neither service is set up."""
    period = _validated_period(request.args.get("period", "6month"))
    limit = _most_played_limit(request.args.get("limit"))
    with db.connection() as conn:
        if request.args.get("fresh") == "1":
            history_cache.clear()
        items, sources = _most_played_for(conn, get_current_user_id(conn), period, limit)
        if request.args.get("with_sources") == "1":
            return jsonify({"items": items, "sources": sources})
        return jsonify(items)


# ---------------------------------------------------------------------------
# First-run setup wizard — AUTH_MODE=local only, see
# _require_setup_wizard above for why Authentik mode doesn't need this.
# ---------------------------------------------------------------------------


def _network_data_dir_warning() -> str | None:
    """#299: the startup warning text when DATA_DIR is on a network filesystem,
    or None when it isn't. Returns the string rather than printing it so the
    wording and the trigger are both testable — the MUSIC_ROOT warning above is
    inline in __main__ and consequently isn't.

    DATA_DIR on NFS/SMB can CORRUPT the database: SQLite needs working POSIX
    advisory locking, those shares don't reliably provide it (SQLite's own
    corruption guide, §2.1), and WAL — which get_conn enables — makes it worse
    rather than better there. Worth warning about at startup rather than leaving
    to the docs because the failure is late, silent and unrecoverable: it
    surfaces as corruption under concurrent access long after the mistake, and
    takes selections, device pairings and playlists with it.

    Warns, never refuses — same posture as _music_root_is_readonly's warning, so
    a misdetected filesystem can't stop someone's server from booting. The
    message names the detected type (credibility), says what breaks (stakes),
    and answers the underlying want rather than only forbidding something: people
    put DATA_DIR on a NAS because they want the data backed up, so it points at
    backing up TO the NAS instead."""
    fs_type = db.data_dir_network_fs()
    if not fs_type:
        return None
    return (
        f"DATA_DIR ({db.DATA_DIR}) is on a network filesystem "
        f"({fs_type}). SQLite needs working file locking, which network shares don't "
        "reliably provide — this CAN CORRUPT your database and lose your selections, "
        "device pairings and playlists. Move DATA_DIR to local disk on the machine "
        "running the server. A network-mounted MUSIC_ROOT is fine (Trobar only reads "
        "it); if you want this data on your NAS, back it up there rather than running "
        "it from there. See docs/getting-started/installation.md."
    )


# App API: library browsing. Same reads as the session routes, behind the
# device token acting as the owner. Authentication comes first in every one
# of these, before any early return: the prefix is exempt from the login
# gate, so a route that answers anything at all before authenticating has
# answered an anonymous caller.


# App API: the staging loop -- basket, its fan-out into selections, the
# device list the picker offers, and per-device usage. Shared functions with
# the session routes; the acting user is the device's owner throughout,
# including for _require_device_access, so a phone can stage to and send to
# exactly the devices its owner could from a browser and no others.


# App API: the home dashboard -- the widget catalog, the acting user's
# widget preferences (read, and the same narrow PATCH the browser has), and
# the data behind each widget. The devices and library-artists widgets read
# the routes above. The two feeds that need a listening history say so
# explicitly (`configured`) rather than answering with an empty list that
# could equally mean "nothing to suggest".


# --- /api/app/playlists*: the playlist section for the phone (#108) -------
# Everything the browser's playlist section does except mirroring, behind
# the device token, acting as the device's owner. Every handler below is the
# browser route's own body (the shared _functions above), so #28 privacy,
# #81 attribution and the owner-or-admin checks exist once. No route here
# turns a mirror on or off, and the list leaves the mirror fields out;
# deleting a playlist deletes its mirrors, as in the browser. Level 3 adds
# authoring a playlist made in Trobar: create, rename, set or append its
# entries, delete.


@app.cli.command("create-admin")
@click.argument("username")
@click.option("--password", default=None, help="Password (prompted securely if omitted).")
def create_admin_command(username: str, password: str | None) -> None:
    """Create an admin account, or grant an existing user admin + reset their
    password. Headless equivalent of the /login bootstrap (the very first
    AUTH_MODE=local login, when zero users exist yet, creates the admin) —
    for recovering a lost local password, or provisioning/scripting without
    a browser, without reaching for a raw DB edit. Note: in oidc/forward
    mode, admin status is instead granted automatically on login to whoever
    matches ADMIN_USERNAME (see _provision_user) — this command only sets
    is_admin + a *local* password, which is meaningful there purely as the
    break-glass fallback (api_account_password), not as how admin is
    normally granted in those modes. Run inside the container:
    `flask --app main.py create-admin <username>`.
    """
    if not password:
        password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    if len(password) < 8:
        raise click.ClickException("Password must be at least 8 characters")

    db.init_db()
    with db.connection() as conn:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO users (username, is_admin, password_hash) VALUES (?, 1, ?)",
                (username, generate_password_hash(password)),
            )
            click.echo(f"Created admin account {username!r}.")
        else:
            # No request here, so no current session to keep: all of them end.
            conn.execute(
                "UPDATE users SET is_admin = 1, password_hash = ?, "
                "session_generation = session_generation + 1 WHERE id = ?",
                (generate_password_hash(password), row["id"]),
            )
            click.echo(f"Updated {username!r}: now admin, password reset.")
        conn.commit()


# Startup security warnings. They were print()s, shown whatever LOG_LEVEL
# said, and must stay that way: LOG_LEVEL=ERROR quiets Trobar's own logging,
# not the warning that a directly-exposed port lets anyone spoof the forward-
# auth header. So this logger is deliberately NOT in _APP_LOGGERS: it keeps
# root's fixed WARNING level and root's handler.
_STARTUP_LOG = logging.getLogger("trobar.startup")


def _log_startup_warnings() -> None:
    # Trobar only ever reads the music library — it has no code path
    # that writes there. Mount it read-only so a bug or a compromise can't
    # modify or delete the user's files. Warn (don't refuse — a false positive
    # shouldn't take the app down) if the effective MUSIC_ROOT isn't a
    # read-only mount. Also surfaced to the admin UI via /api/admin/config.
    if _music_root_is_readonly() is False:
        _STARTUP_LOG.warning(
            "MUSIC_ROOT (%s) is not mounted read-only. "
            "Trobar never writes to your music library; mount it read-only (append ':ro' to "
            "the volume in docker-compose, e.g. '/path/to/music:/music:ro') so a bug or "
            "compromise can't alter or delete it. See SECURITY.md.", db.get_music_root()
        )

    data_dir_warning = _network_data_dir_warning()
    if data_dir_warning:
        _STARTUP_LOG.warning("%s", data_dir_warning)

    # forward mode trusts identity headers. Without a proxy-injected
    # shared secret to confirm the request actually came through the trusted
    # proxy, a directly-exposed port lets anyone spoof X-authentik-username —
    # warn loudly so a self-hoster can't miss it.
    for warning in _forward_auth_warnings():
        _STARTUP_LOG.warning("%s", warning)

    if settings.EMERGENCY_PORT and settings.AUTH_MODE != "forward":
        _STARTUP_LOG.warning(
            "EMERGENCY_PORT=%s set but AUTH_MODE=%r — "
            "ignoring it. It only exists to bypass a ForwardAuth proxy gate (forward mode); "
            "in local/oidc mode there's no such gate in front of Flask to bypass.",
            settings.EMERGENCY_PORT, settings.AUTH_MODE
        )


# Blueprints (#253): routes that have moved out of this file.
app.register_blueprint(device_api.bp)
app.register_blueprint(devices.bp)
app.register_blueprint(library.bp)
app.register_blueprint(ops.bp)
app.register_blueprint(user_profile.bp)
app.register_blueprint(admin.bp)
app.register_blueprint(app_api.bp)
app.register_blueprint(playlists.bp)
app.register_blueprint(selections.bp)
app.register_blueprint(integrations.bp)
app.register_blueprint(notifications.bp)
app.register_blueprint(auth.bp)
app.register_blueprint(tidal_share_routes.bp)


def _on_sigterm(_signum, _frame) -> NoReturn:
    """`docker stop` sends SIGTERM to PID 1, which is this process. Without a
    handler the kernel ignores it there, so every stop waited out docker's
    timeout and ended in SIGKILL. Running jobs are asked to stop at their next
    safe point and queued again (jobs.shutdown); then the server exits."""
    if not jobs.shutdown(timeout=5.0):
        logging.getLogger("main").warning(
            "a background job was still running at shutdown; it will be queued again at the next start")
    raise SystemExit(0)


def _start_background_work() -> None:
    """Starts the job worker and queues what the worker owes from before:
    the Spotify playlists an older version kept after their account was
    disconnected, and a Connect Plex PIN, a Jellyfin Quick Connect code or
    a Connect AcoustID link still waiting for approval when the server
    stopped."""
    with db.connection() as conn:
        # A link an older version left without the app's credentials starts
        # its 5 days now, as a refused link (spotify_expiry.py). Nothing is
        # restored here: that is the admin saving the credentials.
        spotify_expiry.reconcile_app(conn, restore=False)
        conn.commit()
    if jobs.start_worker():
        logging.getLogger("main").info("background job worker started")
        with db.connection() as conn:
            spotify_forget.queue_if_pending(conn)
    with db.connection() as conn:
        plex_link.resume(conn)
        jellyfin_link.resume(conn)
        acoustid_link.resume(conn)


if __name__ == "__main__":
    db.init_db()
    # Only the active provider's ensure_started() runs — avoids an unwanted
    # Roon pairing attempt against a real Roon Core (or any provider
    # connection attempt at all) for a deployment actually configured for
    # the other one. This happened once before by accident when this call
    # was unconditional (a container restart alone triggered a pairing
    # request against production Roon).
    with db.connection() as _startup_conn:
        _active_provider(_startup_conn).ensure_started()

    # MUSIC_ROOT, DATA_DIR, forward auth, EMERGENCY_PORT: shown whatever
    # LOG_LEVEL says (see _STARTUP_LOG).
    _log_startup_warnings()

    if settings.EMERGENCY_PORT and settings.AUTH_MODE == "forward":
        # Same Flask app, second internal listener — see EMERGENCY_PORT /
        # _is_emergency_request() above for why this exists and how it's
        # kept safe. Runs in a background thread; the main thread still
        # blocks on the normal port below, same as before this existed.
        import threading
        emergency_server = web_server.create_direct(app, settings.EMERGENCY_PORT)
        threading.Thread(target=emergency_server.run, daemon=True).start()
        # A listener that bypasses the proxy gate is something the operator
        # must see, whatever LOG_LEVEL says (see _STARTUP_LOG).
        _STARTUP_LOG.warning(
            "emergency port %s listening (bypasses the proxy gate)", settings.EMERGENCY_PORT)

    # #297: start the single background job worker. Here, in __main__, and not
    # at import: the test suite imports this module (hundreds of tests) and the
    # `python3 -m scanner` CLI pulls it in transitively — in both cases a worker
    # would spin up against whatever db.DB_PATH happened to be set to and start
    # claiming jobs out from under them. Idempotent, so the TROBAR_DEV_SERVER
    # branch below reloading the app can't produce two.
    #
    # This also runs the boot-time reaper (see jobs.requeue_interrupted): work
    # that was mid-flight when the process last died gets requeued rather than
    # silently lost, which nothing did before this existed.
    _start_background_work()
    signal.signal(signal.SIGTERM, _on_sigterm)

    if settings.DEV_SERVER:
        # Flask's Werkzeug dev server — LOCAL DEVELOPMENT ONLY (opt-in), for
        # its reloader/debugger. threaded=True so two devices syncing
        # concurrently aren't serialised behind one another's file downloads.
        app.run(host="0.0.0.0", port=5000, threaded=True)
    else:
        # #82: production serving via waitress instead of the Werkzeug dev
        # server (not built to be efficient/stable/secure, per its own docs).
        # Kept deliberately SINGLE-PROCESS, multithreaded: the scan lock
        # (scanner._SCAN_LOCK), transcode-concurrency condition
        # (transcode._cond), and per-IP rate-limit counters are all in-process
        # state that multiple worker processes would each hold separately —
        # breaking the "scan already running" 409, the transcode cap, and the
        # brute-force backoff. waitress is called in-process here (not a
        # separate entrypoint) so this whole __main__ bootstrap — including the
        # EMERGENCY_PORT listener above — still runs. `ident="trobar"` drops the
        # server version banner at the WSGI layer (#92). How long an idle
        # connection stays, and how many may be open, is in web_server.py.
        # trusted_proxy (#113): waitress has its OWN proxy-trust gate in front
        # of ProxyFix and defaults to clear_untrusted_proxy_headers=True — so
        # without this it STRIPS X-Forwarded-Proto/Host before ProxyFix (line
        # ~52) can read them, and url_for(_external=True) builds http:// URLs
        # behind the TLS proxy — breaking the OIDC/Tidal redirect_uri (must be
        # https:// to match what's registered at the IdP). The old app.run()
        # dev server had no such gate, so this regressed only on the #82
        # switch. See _trusted_proxy()'s own docstring for what this value
        # means for the brute-force rate limiter (#383/#382), and
        # docs/operations/networking.md for the operator-facing version.
        web_server.create(app, _trusted_proxy()).run()
