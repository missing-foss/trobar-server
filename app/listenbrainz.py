#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""ListenBrainz suggestions — same contracts as lastfm.py
(suggestions() / recently_played_suggestions() feeding /api/suggestions),
backed by the ListenBrainz public API instead. Notable differences from
Last.fm: reads need no API key at all (just the username), and album art
comes from the Cover Art Archive via the MBIDs the stats endpoint already
returns — no separate art lookup."""

import logging
import os
import random
import time
from datetime import date, datetime, time as day_time, timedelta, timezone

import requests

import db
import history_cache
import suggestions as suggestions_mod

_log = logging.getLogger(__name__)

# Deployment-time default; overridable live via Administration
# (app_config key "listenbrainz_api_base") for a self-hosted ListenBrainz
# instance — same reasoning as lastfm.API_BASE.
API_BASE = os.environ.get("LISTENBRAINZ_API_BASE", "https://api.listenbrainz.org")

_HEADERS = {"User-Agent": "Trobar/1.0 (+https://github.com/missing-foss)"}


def _caa_image_url(item: dict) -> str | None:
    """Cover Art Archive URL from the caa_* fields ListenBrainz stats
    responses carry inline (verified live: release-group stats items include
    caa_id + caa_release_mbid when art exists)."""
    mbid = item.get("caa_release_mbid")
    caa_id = item.get("caa_id")
    if not mbid or not caa_id:
        return None
    return f"https://coverartarchive.org/release/{mbid}/{caa_id}-250.jpg"


def check_connection(username: str, api_base: str = "") -> bool:
    """Header status-dot check — the cheapest authenticated-truth the API
    offers for "does this username exist and answer": one listen. A valid
    but silent account still returns 200 with an empty list."""
    if not username:
        return False
    try:
        resp = requests.get(
            f"{api_base or API_BASE}/1/user/{username}/listens",
            params={"count": 1}, headers=_HEADERS, timeout=8,
        )
        return resp.status_code == 200
    except Exception:
        return False


@history_cache.cached("listenbrainz.top_release_groups")
def top_release_groups(username: str, range_: str = "half_yearly", limit: int = 50,
                        api_base: str = "") -> list[dict] | None:
    """Raw ListenBrainz top release-groups (albums) for a username. Same
    contract as lastfm.top_albums(): [] for none or missing config, None on
    any failure. week, month, quarter, half_yearly and year are the rolling
    windows ROLLING_DAYS names, counted from listens; all_time is its
    statistics. `half_yearly` mirrors the Last.fm default period of 6month."""
    if not username:
        return []
    if range_ in ROLLING_DAYS:
        return _window_release_groups(username, range_, limit, api_base)
    try:
        params: dict[str, str | int] = {"range": range_, "count": limit}
        resp = requests.get(
            f"{api_base or API_BASE}/1/stats/user/{username}/release-groups",
            params=params, headers=_HEADERS, timeout=15,
        )
        resp.raise_for_status()
        return resp.json().get("payload", {}).get("release_groups", [])
    except Exception as e:
        _log.warning("error: %s", e)
        return None


def _window_release_groups(username: str, range_: str, limit: int, api_base: str) -> list[dict] | None:
    """The albums of a rolling window, counted from its listens, in the shape
    of the release-group statistics: {"artist_name", "release_group_name",
    "listen_count", "caa_id", "caa_release_mbid"}, most played first. None
    when ListenBrainz didn't answer or has more listens than Trobar reads."""
    try:
        listens = _window_listens(username, _rolling_start(range_), api_base)
    except Exception as e:  # TooManyListens included: no chart rather than a partial one
        _log.warning("error: %s", e)
        return None
    albums: dict[tuple[str, str], dict] = {}
    for listen in listens:
        meta = listen.get("track_metadata") or {}
        artist, album = meta.get("artist_name"), meta.get("release_name")
        if not isinstance(artist, str) or not artist or not isinstance(album, str) or not album:
            continue
        entry = albums.setdefault((artist, album), {
            "artist_name": artist, "release_group_name": album, "listen_count": 0,
            "caa_id": None, "caa_release_mbid": None})
        entry["listen_count"] += 1
        mapping = meta.get("mbid_mapping") or {}
        if entry["caa_id"] is None and mapping.get("caa_id") and mapping.get("caa_release_mbid"):
            entry["caa_id"], entry["caa_release_mbid"] = mapping["caa_id"], mapping["caa_release_mbid"]
    ranked = sorted(albums.values(), key=lambda a: -a["listen_count"])
    return ranked[:limit]


def suggestions(conn, username: str, range_: str = "half_yearly", limit: int = 50,
                user_device_ids: set[int] | None = None, api_base: str = "") -> list[dict] | None:
    """Top-played albums already in the local catalog but not yet synced to
    every device the caller manages — the ListenBrainz counterpart of
    lastfm.suggestions(), same library-match + coverage filter + shuffle."""
    albums = top_release_groups(username, range_, limit, api_base=api_base)
    if albums is None:
        return None  # ListenBrainz didn't answer
    if not albums:
        return []

    library = suggestions_mod.local_library_index(conn)
    covered = suggestions_mod.covered_devices(conn, library)

    out = []
    for a in albums:
        artist = a.get("artist_name", "")
        album = a.get("release_group_name", "")
        key = (artist.lower(), album.lower())
        local = library.get(key)
        if local is None:
            continue  # not in the local library — nothing to sync
        if suggestions_mod.is_fully_synced(covered, key, user_device_ids):
            continue
        out.append({
            "artist": artist,
            "album": album,
            "playcount": int(a.get("listen_count", 0)),
            "library_artist": local[0],
            "library_album": local[1],
            "image_url": _caa_image_url(a),
            "source": "listenbrainz",
        })
    random.shuffle(out)  # same reasoning as lastfm.suggestions()
    return out


def most_played(username: str, range_: str = "half_yearly", limit: int = 10,
                 api_base: str = "") -> list[dict] | None:
    """ListenBrainz counterpart of lastfm.most_played() — same contract:
    ranked by listen count, no local-library filter, no shuffle."""
    albums = top_release_groups(username, range_, limit, api_base=api_base)
    if albums is None:
        return None  # ListenBrainz didn't answer
    out = []
    for a in albums:
        artist = a.get("artist_name", "")
        album = a.get("release_group_name", "")
        if not artist or not album:
            continue
        out.append({
            "artist": artist,
            "album": album,
            "playcount": int(a.get("listen_count", 0)),
            "image_url": _caa_image_url(a),
        })
    return out


@history_cache.cached("listenbrainz.top_recordings")
def top_recordings(username: str, range_: str = "half_yearly", limit: int = 100,
                   api_base: str = "") -> list[dict] | None:
    """Raw ListenBrainz top recordings (tracks) for a username over one of
    its ranges: week, month, quarter, half_yearly or year as the rolling
    window ROLLING_DAYS names, counted from listens (TooManyListens past what
    Trobar reads), or all_time from its statistics. [] for no username, or
    when ListenBrainz hasn't computed them yet (204, as its docs say); None
    on any failure."""
    if not username:
        return []
    if range_ in ROLLING_DAYS:
        # A rolling window, from its listens; TooManyListens goes to the caller.
        plays = window_plays(username, _rolling_start(range_), api_base=api_base)
        if plays is None:
            return None
        return [{"artist_name": p["artists"][0], "track_name": p["title"], "listen_count": p["plays"]}
                for p in plays[:limit]]
    params: dict[str, str | int] = {"range": range_, "count": limit}
    try:
        resp = requests.get(
            f"{api_base or API_BASE}/1/stats/user/{username}/recordings",
            params=params, headers=_HEADERS, timeout=15,
        )
        resp.raise_for_status()
        if resp.status_code == 204:
            return []
        return resp.json().get("payload", {}).get("recordings", [])
    except Exception as e:
        _log.warning("error: %s", e)
        return None


def recording_plays(recordings: list[dict]) -> list[dict]:
    """Top recordings as {"artists", "title", "plays"}, most played first,
    like maloja.track_plays(). ListenBrainz gives one artist string per
    recording; an entry without an artist or a title is left out."""
    out: list[dict] = []
    for r in recordings:
        artist, title = r.get("artist_name"), r.get("track_name")
        if not isinstance(artist, str) or not artist or not isinstance(title, str) or not title:
            continue
        out.append({"artists": [artist], "title": title, "plays": int(r.get("listen_count", 0))})
    out.sort(key=lambda t: -t["plays"])
    return out


#: Listens per request, ListenBrainz's own maximum (MAX_ITEMS_PER_GET).
_LISTENS_PAGE = 1000
#: How many pages of listens one window may take, as lastfm.MAX_RECENT_PAGES:
#: about 200,000 listens.
MAX_WINDOW_PAGES = 200
#: The longest a read waits for ListenBrainz's rate limit to reset.
_RATE_WAIT_MAX_S = 10


#: The ranges Trobar asks for, as the rolling windows their labels name, in
#: days, today included. ListenBrainz's own statistics for these names are
#: calendar periods (half_yearly is January to June, year the last calendar
#: year), so they are counted from raw listens instead; all_time stays its
#: statistics.
ROLLING_DAYS = {"week": 7, "month": 30, "quarter": 90, "half_yearly": 180, "year": 365}


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _rolling_start(range_: str) -> date:
    return _today() - timedelta(days=ROLLING_DAYS[range_] - 1)


class TooManyListens(RuntimeError):
    """More listens in a window than Trobar reads (MAX_WINDOW_PAGES pages)."""


def _start_seconds(day: date) -> int:
    return int(datetime.combine(day, day_time.min, tzinfo=timezone.utc).timestamp())


def _window_listens(username: str, start: date, api_base: str = "",
                    max_pages: int = MAX_WINDOW_PAGES) -> list[dict]:
    """Every listen from ``start`` until now, newest first, read page after
    page going back with ``max_ts`` until one falls before ``start``: given
    both, ListenBrainz ignores ``max_ts``, so ``min_ts`` can't bound the
    read. Waits when the rate limit says so. TooManyListens past
    ``max_pages`` pages; raises on any failure."""
    since = _start_seconds(start)
    out: list[dict] = []
    seen: set[tuple] = set()
    max_ts: int | None = None
    for _ in range(max_pages):
        params: dict[str, int] = {"count": _LISTENS_PAGE}
        if max_ts is not None:
            params["max_ts"] = max_ts
        resp = requests.get(f"{api_base or API_BASE}/1/user/{username}/listens",
                            params=params, headers=_HEADERS, timeout=15)
        resp.raise_for_status()
        listens = resp.json().get("payload", {}).get("listens", [])
        last: int | None = None
        for listen in listens:
            at = listen.get("listened_at")
            if not isinstance(at, int) or isinstance(at, bool):
                continue  # a listen without a time says nothing about the window's end
            if at < since:
                return out
            last = at
            # max_ts is exclusive, so each page after the first starts one
            # second past the last one read, to keep listens sharing that
            # second; the ones already read are skipped here.
            meta = listen.get("track_metadata") or {}
            key = (at, listen.get("recording_msid") or (meta.get("artist_name"), meta.get("track_name")))
            if key in seen:
                continue
            seen.add(key)
            out.append(listen)
        if len(listens) < _LISTENS_PAGE or last is None:
            return out
        # A page all of one second can't be stepped past by +1: go on below it.
        max_ts = last + 1 if max_ts != last + 1 else last
        if resp.headers.get("X-RateLimit-Remaining") == "0":
            time.sleep(min(int(resp.headers.get("X-RateLimit-Reset-In") or 1), _RATE_WAIT_MAX_S))
    raise TooManyListens(f"ListenBrainz has more than {max_pages} pages of listens in the period")


def window_plays(username: str, start: date, api_base: str = "",
                 max_pages: int = MAX_WINDOW_PAGES) -> list[dict] | None:
    """Every listen from ``start`` until now, counted, as {"artists", "title",
    "plays"}, most played first: a rolling window, which ListenBrainz's
    statistics (calendar periods) can't give. TooManyListens past
    ``max_pages`` pages; [] for no username; None on any failure."""
    if not username:
        return []
    try:
        listens = _window_listens(username, start, api_base, max_pages)
    except TooManyListens:
        raise
    except Exception as e:
        _log.warning("error: %s", e)
        return None
    counts: dict[tuple[str, str], int] = {}
    for listen in listens:
        meta = listen.get("track_metadata") or {}
        artist, title = meta.get("artist_name"), meta.get("track_name")
        if isinstance(artist, str) and artist and isinstance(title, str) and title:
            counts[(artist, title)] = counts.get((artist, title), 0) + 1
    out: list[dict] = [{"artists": [a], "title": t, "plays": n} for (a, t), n in counts.items()]
    out.sort(key=lambda p: -p["plays"])
    return out


@history_cache.cached("listenbrainz.recent_listens")
def recent_listens(username: str, limit: int = 50, api_base: str = "") -> list[dict] | None:
    """Raw recent listens for a username. Same contract as
    lastfm.recent_tracks(): [] for none or missing config, None on any
    failure."""
    if not username:
        return []
    try:
        resp = requests.get(
            f"{api_base or API_BASE}/1/user/{username}/listens",
            params={"count": min(limit, 100)}, headers=_HEADERS, timeout=15,
        )
        resp.raise_for_status()
        return resp.json().get("payload", {}).get("listens", [])
    except Exception as e:
        _log.warning("error: %s", e)
        return None


def recently_played_suggestions(conn, username: str, limit: int = 50,
                                 user_device_ids: set[int] | None = None,
                                 api_base: str = "") -> list[dict] | None:
    """Distinct albums from the user's most recent listens — ListenBrainz
    counterpart of lastfm.recently_played_suggestions()."""
    listens = recent_listens(username, limit, api_base=api_base)
    if listens is None:
        return None  # ListenBrainz didn't answer
    if not listens:
        return []

    library = suggestions_mod.local_library_index(conn)
    covered = suggestions_mod.covered_devices(conn, library)

    seen: set[tuple[str, str]] = set()
    out = []
    for l in listens:
        meta = l.get("track_metadata") or {}
        artist = meta.get("artist_name", "")
        album = meta.get("release_name", "")
        if not artist or not album:
            continue
        key = (artist.lower(), album.lower())
        if key in seen:
            continue
        seen.add(key)
        local = library.get(key)
        if local is None:
            continue
        if suggestions_mod.is_fully_synced(covered, key, user_device_ids):
            continue
        out.append({
            "artist": local[0],
            "album": local[1],
            "library_artist": local[0],
            "library_album": local[1],
            "image_url": None,  # listens don't carry caa ids; frontend falls back to the local cover
            "source": "listenbrainz-recent",
        })
    return out


#: Admin setting: may Trobar ask ListenBrainz for similar artists at all.
#: Off by default, so an install that set nothing up contacts nothing.
SIMILAR_SETTING = "listenbrainz_similar_artists"


def similar_enabled(conn) -> bool:
    return db.get_config(conn, SIMILAR_SETTING) == "1"


#: ListenBrainz's similar artists live on its "labs" API, a separate host.
#: Overridable like API_BASE, so tests and a self-hosted copy can point it
#: elsewhere.
LABS_API_BASE = os.environ.get("LISTENBRAINZ_LABS_API_BASE", "https://labs.api.listenbrainz.org")
#: The endpoint answers only for algorithm names it publishes, exactly; this
#: is the one ListenBrainz's own artist pages use. A variant with a smaller
#: limit is refused (400), so the list is cut here instead.
SIMILAR_ARTISTS_ALGORITHM = (
    "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
)


@history_cache.cached("listenbrainz.similar_artists")
def similar_artists(artist_mbid: str) -> list[dict] | None:
    """The artists ListenBrainz finds similar to the one with this
    MusicBrainz id, most similar first, as {"mbid", "name"}; the artist
    itself is never among them. [] for an id it doesn't know; None when the
    request failed."""
    try:
        resp = requests.get(
            f"{LABS_API_BASE}/similar-artists/json",
            params={"artist_mbids": artist_mbid, "algorithm": SIMILAR_ARTISTS_ALGORITHM},
            headers=_HEADERS, timeout=10,
        )
        resp.raise_for_status()
        rows = resp.json()
    except Exception:
        _log.warning("ListenBrainz similar artists failed for %s", artist_mbid, exc_info=True)
        return None
    if not isinstance(rows, list):
        return None
    return [{"mbid": r.get("artist_mbid") or "", "name": r.get("name") or ""}
            for r in rows if isinstance(r, dict) and r.get("name")]
