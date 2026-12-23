#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Koito, as a listening history source: read-only, through Koito's own web
API. Its ListenBrainz-compatible API only takes listens (submit-listens,
validate-token); nothing there can be read back, so Trobar's ListenBrainz
reads can't read a Koito.

What was measured on a local Koito (the image of 2026-06-01, SQLite mode):

- ``GET /apis/web/v1/top/tracks`` takes ``from`` and ``to`` as Unix seconds,
  both ends included. Milliseconds, or garbage, give an empty answer with a
  200, so the parameters are built here and never passed through. ``to``
  alone gives nothing either, so a window always has a ``from``.
- The answer is ``{"items": [{"item": {"title", "artists": [{"name"}],
  "listen_count", ...}, "rank"}], "has_next_page", ...}``, paged by ``limit``
  (up to 500; more falls back to 100) and ``page`` (from 1). The artists come
  already split, as Maloja's do.
- ``GET /apis/web/v1/top/albums`` answers in the same shape, each album with
  its ``title``, split ``artists`` and ``listen_count``; with ``from`` the
  count is the window's only. ``GET /apis/web/v1/listens`` gives the listens,
  newest first, paged the same way, but a listen names only its track: with
  neither ``from`` nor ``period`` it is empty, and ``period=all_time`` means
  every listen. ``top/tracks`` items carry their ``album_id``.
- Reads need no key, unless the instance has its login gate on. Then every
  anonymous read answers 401. The person's Koito API key does read, sent as
  ``Authorization: Token <key>`` (measured on v0.3.2: 200 with the key, 401
  with a wrong one, 401 with ``Bearer``). Trobar stores that key, never a
  Koito password: signing in with a password would also trip Koito's login
  rate limit (10 a minute, the right password refused too while it lasts).

Nothing here writes to Koito.
"""

import logging
import random
import time as clock
from datetime import date, datetime, time, timezone

import history_cache
import maloja
import suggestions as suggestions_mod
import url_guard

_log = logging.getLogger(__name__)

_API = "/apis/web/v1"
_HEADERS = {"User-Agent": "Trobar/1.0 (+https://github.com/missing-foss)"}
#: Koito's largest page; a bigger limit silently falls back to 100.
PAGE_SIZE = 500
#: At most this many pages per chart: 10,000 tracks.
MAX_PAGES = 20


class Gated(RuntimeError):
    """The instance has its login gate on: anonymous reads answer 401."""


class Refused(RuntimeError):
    """Koito answered 401 to the person's API key: wrong, or revoked."""


def _get(base: str, endpoint: str, params: dict, timeout: int = 15, api_key: str = ""):
    headers = dict(_HEADERS)
    if api_key:
        headers["Authorization"] = f"Token {api_key}"
    with url_guard.session() as session:
        resp = session.get(f"{base.rstrip('/')}{_API}/{endpoint}", params=params,
                           headers=headers, timeout=timeout)
        if resp.status_code == 401:
            if api_key:
                raise Refused("Koito refused the API key")
            raise Gated("the instance asks for a sign-in")
        resp.raise_for_status()
        return resp.json()


def _log_failure(e: Exception) -> None:
    if isinstance(e, url_guard.BlockedAddress):
        # The URL is the user's own; the kind is enough to act on.
        _log.warning("refused: the Koito URL leads to a %s address", e.kind)
    elif isinstance(e, Gated):
        _log.warning("not read: the Koito instance asks for a sign-in")
    elif isinstance(e, Refused):
        _log.warning("not read: Koito refused the API key")
    else:
        _log.warning("error: %s", e)


def check(base: str, api_key: str = "") -> str:
    """What the Profile says about a Koito URL: "ok" when it answers a read,
    "gated" when it asks for a sign-in and no API key is set, "refused" when
    it turns the API key away, "unreachable" otherwise (no URL, a refused
    address, no answer)."""
    if not base:
        return "unreachable"
    try:
        _get(base, "top/tracks", {"period": "day", "limit": 1}, timeout=8, api_key=api_key)
        return "ok"
    except Gated:
        return "gated"
    except Refused:
        return "refused"
    except url_guard.BlockedAddress as e:
        _log_failure(e)
        return "unreachable"
    except Exception:
        return "unreachable"


def _seconds(day: date, end: bool = False) -> int:
    """A day's first second, or with ``end`` its last, as Unix seconds (UTC)."""
    moment = datetime.combine(day, time.max if end else time.min, tzinfo=timezone.utc)
    return int(moment.timestamp())


@history_cache.cached("koito.track_charts")
def track_charts(base: str, start: date, end: date | None = None, api_key: str = "") -> list[dict] | None:
    """The track chart from ``start`` to ``end``, both days included; to now
    when ``end`` is None (Koito's ``from`` alone runs to the present). Every
    page, up to MAX_PAGES. [] for no URL, None on any failure, a gated
    instance included. ``api_key`` is the person's Koito API key, for an
    instance with its login gate on."""
    if not base:
        return []
    # Never 0: Koito is written in Go, where a zero value reads as "not
    # given", and `to` without `from` was measured to give nothing.
    params: dict[str, int] = {"from": max(_seconds(start), 1), "limit": PAGE_SIZE}
    if end is not None:
        params["to"] = _seconds(end, end=True)
    items: list[dict] = []
    try:
        for page in range(1, MAX_PAGES + 1):
            data = _get(base, "top/tracks", {**params, "page": page}, api_key=api_key)
            items += [i for i in data.get("items") or [] if isinstance(i, dict)]
            if not data.get("has_next_page"):
                break
        return items
    except Exception as e:
        _log_failure(e)
        return None


def track_plays(chart: list[dict]) -> list[dict]:
    """A track chart as {"artists", "title", "plays"}, most played first,
    like maloja.track_plays(). An entry without a title or an artist is left
    out."""
    out: list[dict] = []
    for entry in chart:
        track = entry.get("item") or {}
        if not isinstance(track, dict):
            continue
        artists = [a.get("name") for a in track.get("artists") or []
                   if isinstance(a, dict) and isinstance(a.get("name"), str) and a.get("name")]
        title = track.get("title")
        count = track.get("listen_count")
        if not artists or not isinstance(title, str) or not title or not isinstance(count, int):
            continue
        out.append({"artists": artists, "title": title, "plays": count})
    out.sort(key=lambda t: -t["plays"])
    return out


#: Trobar's periods (Last.fm's vocabulary) as days back; None is all history.
_PERIOD_DAYS = {"overall": None, "7day": 7, "1month": 30, "3month": 91, "6month": 182, "12month": 365}


def _window(period: str) -> dict:
    """A Trobar period as Koito parameters: ``from`` in Unix seconds, or
    ``period=all_time`` for all history."""
    days = _PERIOD_DAYS.get(period, _PERIOD_DAYS["6month"])
    if days is None:
        return {"period": "all_time"}
    return {"from": max(int(clock.time()) - days * 86400, 1)}


def _names(item: dict) -> list[str]:
    out: list[str] = []
    for artist in item.get("artists") or []:
        name = artist.get("name") if isinstance(artist, dict) else None
        if isinstance(name, str) and name:
            out.append(name)
    return out


def _pages(base: str, endpoint: str, params: dict, api_key: str) -> list[dict]:
    """Every item of a paged answer, up to MAX_PAGES. Raises on failure."""
    items: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        data = _get(base, endpoint, {**params, "limit": PAGE_SIZE, "page": page}, api_key=api_key)
        for entry in data.get("items") or []:
            item = entry.get("item") if isinstance(entry, dict) else None
            if isinstance(item, dict):
                items.append(item)
        if not data.get("has_next_page"):
            break
    return items


@history_cache.cached("koito.album_charts")
def album_charts(base: str, period: str = "6month", api_key: str = "") -> list[tuple[list[str], str, int]] | None:
    """The album chart for a Trobar period, most played first, as
    (artists, title, listens). One page of PAGE_SIZE: more than any feed
    asks for. [] for no URL, None on any failure, a gated instance
    included."""
    if not base:
        return []
    try:
        data = _get(base, "top/albums", {**_window(period), "limit": PAGE_SIZE, "page": 1}, api_key=api_key)
    except Exception as e:
        _log_failure(e)
        return None
    out = []
    for entry in data.get("items") or []:
        item = (entry or {}).get("item") if isinstance(entry, dict) else None
        if not isinstance(item, dict):
            continue
        title, count, artists = item.get("title"), item.get("listen_count"), _names(item)
        if artists and isinstance(title, str) and title and isinstance(count, int):
            out.append((artists, title, count))
    out.sort(key=lambda a: -a[2])
    return out


@history_cache.cached("koito.recent_albums")
def recent_albums(base: str, limit: int = 50, api_key: str = "") -> list[tuple[list[str], str]] | None:
    """The albums of the latest ``limit`` listens, newest first, one entry
    per listen, as (artists, title). A listen names only its track, so the
    window from the oldest of those listens is read twice more: its tracks,
    for each track's album, and its albums, for their names. Three reads,
    not one per listen. [] for no URL or no listens, None on any failure."""
    if not base:
        return []
    try:
        listens = _get(base, "listens", {"period": "all_time", "limit": limit, "page": 1},
                       api_key=api_key).get("items") or []
        listens = [x for x in listens if isinstance(x, dict) and isinstance(x.get("track"), dict)
                   and isinstance(x.get("time"), str)]
        if not listens:
            return []
        oldest = min(datetime.fromisoformat(x["time"].replace("Z", "+00:00")) for x in listens)
        window = {"from": max(int(oldest.timestamp()), 1)}
        album_of_track = {t.get("id"): t.get("album_id") for t in _pages(base, "top/tracks", window, api_key)}
        albums = {a.get("id"): a for a in _pages(base, "top/albums", window, api_key)}
    except Exception as e:
        _log_failure(e)
        return None
    out = []
    for listen in listens:
        album = albums.get(album_of_track.get(listen["track"].get("id")))
        if album is None:
            continue
        title, artists = album.get("title"), _names(album)
        if artists and isinstance(title, str) and title:
            out.append((artists, title))
    return out


def suggestions(conn, base: str, period: str = "6month", limit: int = 50,
                user_device_ids: set[int] | None = None, api_key: str = "") -> list[dict] | None:
    """Top-played albums in the library and not yet on every device the
    caller manages: maloja.suggestions() for a Koito. Named as the library
    names them, so the merge with the other sources keeps one copy."""
    chart = album_charts(base, period, api_key=api_key)
    if chart is None:
        return None
    chart = chart[:limit]
    if not chart:
        return []
    library = maloja._library_by_artist_set(conn)
    covered = suggestions_mod.covered_devices(conn, suggestions_mod.local_library_index(conn))
    out = []
    for artists, title, count in chart:
        local = library.get((maloja._artist_set(artists), title.lower()))
        if local is None:
            continue
        if suggestions_mod.is_fully_synced(covered, (local[0].lower(), local[1].lower()), user_device_ids):
            continue
        out.append({
            "artist": local[0], "album": local[1], "playcount": count,
            "library_artist": local[0], "library_album": local[1],
            "image_url": None,  # the library's own cover
            "source": "koito",
        })
    random.shuffle(out)  # as the other sources' suggestions
    return out


def most_played(conn, base: str, period: str = "6month", limit: int = 10, api_key: str = "") -> list[dict] | None:
    """maloja.most_played() for a Koito: ranked by listens, no library
    filter. An album in the library is named as the library names it;
    another keeps Koito's credits, joined with " & "."""
    chart = album_charts(base, period, api_key=api_key)
    if chart is None:
        return None
    library = maloja._library_by_artist_set(conn)
    out = []
    for artists, title, count in chart[:limit]:
        local = library.get((maloja._artist_set(artists), title.lower()))
        artist, album = local if local else (" & ".join(artists), title)
        out.append({"artist": artist, "album": album, "playcount": count, "image_url": None})
    return out


def recently_played_suggestions(conn, base: str, limit: int = 50,
                                user_device_ids: set[int] | None = None, api_key: str = "") -> list[dict] | None:
    """Distinct albums from the latest listens, in the library and not yet
    everywhere: maloja.recently_played_suggestions() for a Koito."""
    recent = recent_albums(base, limit, api_key=api_key)
    if recent is None:
        return None
    if not recent:
        return []
    library = maloja._library_by_artist_set(conn)
    covered = suggestions_mod.covered_devices(conn, suggestions_mod.local_library_index(conn))
    seen: set[tuple[frozenset[str], str]] = set()
    out = []
    for artists, title in recent:
        lookup = (maloja._artist_set(artists), title.lower())
        if lookup in seen:
            continue
        seen.add(lookup)
        local = library.get(lookup)
        if local is None:
            continue
        if suggestions_mod.is_fully_synced(covered, (local[0].lower(), local[1].lower()), user_device_ids):
            continue
        out.append({
            "artist": local[0], "album": local[1],
            "library_artist": local[0], "library_album": local[1],
            "image_url": None,
            "source": "koito-recent",
        })
    return out
