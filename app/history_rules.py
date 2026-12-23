#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""History rules: a rule playlist filled from its owner's listening history
instead of from the library's tags. Part of a rule (rule_playlists) as

    {"history": {"family": "most_played" | "forgotten" | "not_on_device",
                 "days": 30 | 90 | 180 | 365,
                 "device": int},       # not_on_device only
     "limit": int | null}

- most_played: the tracks played most in the last `days` days.
- forgotten: tracks played before the last `days` days and not once since,
  most played first. ListenBrainz has fixed ranges only, so this family
  reads Last.fm, Maloja and Koito. Last.fm's chart for "before" holds at
  most its 1000 most played tracks, which is enough for favourites; "since"
  is every scrobble of the window (lastfm.recent_plays), so a track played
  once in it, however rarely, is never called forgotten.
- not_on_device: the most played of the last `days` days that no other
  selection brings to the owner's device `device`. The playlist's own
  selection doesn't count: synced to that device, the tracks it puts there
  stay in it for as long as they are in the window, instead of leaving it
  (and the device) at the next refill.

The history is the owner's, whoever edits the rule: their Last.fm, Maloja,
Koito and ListenBrainz accounts from their profile. Several sources are merged, each
library track with the larger of its counts, never their sum
(history_tracks.match_plays). Nothing here writes to any history service.

A source that doesn't answer raises HistoryUnavailable, so the caller keeps
the playlist as it was instead of emptying it.
"""

import logging
import sqlite3
from datetime import date, timedelta

import db
import history_tracks
import credential_store
import koito
import lastfm
import lastfm_keys
import listenbrainz
import maloja
import selection_store

_log = logging.getLogger(__name__)

FAMILIES = ("most_played", "forgotten", "not_on_device")
DAYS = (30, 90, 180, 365)
#: The ListenBrainz range for each window: listenbrainz.ROLLING_DAYS reads it as
#: exactly that many days, from raw listens.
_LISTENBRAINZ_RANGE = {30: "month", 90: "quarter", 180: "half_yearly", 365: "year"}
#: Last.fm's own period for each window.
_LASTFM_PERIOD = {30: "1month", 90: "3month", 180: "6month", 365: "12month"}
_LASTFM_COUNT = 1000
#: ListenBrainz computes only the top 1000 recordings of a range.
_LISTENBRAINZ_COUNT = 1000
#: The sources "forgotten" can read: any window, or (ListenBrainz) every
#: listen of the period plus the all-time top recordings for "before".
_ANY_WINDOW = ("lastfm", "maloja", "koito", "listenbrainz")
#: Maloja's and Koito's charts take any window; "forgotten" reads from this day.
_BEGINNING = date(1970, 1, 1)
#: A history rule is refilled at most this often by the playlist sync
#: (and at once when it is saved).
REFRESH_HOURS = 24


class HistoryUnavailable(RuntimeError):
    """A history source the rule reads did not answer."""


class HistoryKeyRefused(HistoryUnavailable):
    """Last.fm refused the key the rule reads with: `whose` is "own" (the
    owner's) or "server", so the dialog can say whose key to change."""

    def __init__(self, whose: str):
        super().__init__(f"Last.fm refused the {whose} API key")
        self.whose = whose


class HistoryTooMuch(HistoryUnavailable):
    """A source has more plays in the window than Trobar reads
    (lastfm.MAX_RECENT_PAGES): the playlist is kept as it was, and the
    dialog says why instead of "didn't answer"."""


class DeviceUnavailable(HistoryUnavailable):
    """The device a not_on_device rule names is no longer its owner's (deleted,
    or never theirs). The playlist keeps its tracks, as for a source that
    doesn't answer."""


def validate(spec, error) -> dict:
    """The history part of a rule, normalised; `error(message)` is raised
    for anything else (rule_playlists passes its RuleError)."""
    if not isinstance(spec, dict):
        raise error("history must be an object")
    family = spec.get("family")
    if family not in FAMILIES:
        raise error(f"history family must be one of {', '.join(FAMILIES)}")
    days = spec.get("days")
    if isinstance(days, bool) or days not in DAYS:
        raise error(f"history days must be one of {', '.join(map(str, DAYS))}")
    if family != "not_on_device":
        return {"family": family, "days": days}
    device = spec.get("device")
    if isinstance(device, bool) or not isinstance(device, int) or device < 1:
        raise error("history device must be a device id")
    return {"family": family, "days": days, "device": device}


def sources(conn: sqlite3.Connection, user_id: int | None) -> dict:
    """The owner's history accounts this module reads: {"lastfm": (username,
    API key, API base, the lastfm_keys.ReadKey), "maloja": base URL, "koito": (base URL, API key or ""),
    "listenbrainz": (username, API base)}, each only when configured; none for no user (a playlist without
    an owner). The Last.fm key is the owner's own, else the admin's default,
    as for Suggestions."""
    row = conn.execute("SELECT lastfm_username, lastfm_api_key, listenbrainz_username, maloja_url, koito_url, "
                       "koito_api_key_enc FROM users WHERE id = ?", (user_id,)).fetchone()
    out: dict = {}
    if user_id is None or row is None:
        return out
    if row["lastfm_username"]:
        choice = lastfm_keys.read_key(conn, row["lastfm_api_key"])
        out["lastfm"] = (row["lastfm_username"], choice.key, db.get_config(conn, "lastfm_api_base") or "", choice)
    if row["maloja_url"]:
        out["maloja"] = row["maloja_url"]
    if row["koito_url"]:
        # The key reads a Koito whose login gate is on; None (none set, or
        # unreadable) reads it as before, anonymously.
        key = credential_store.decrypt(row["koito_api_key_enc"], user_id, "koito_api_key") or ""
        out["koito"] = (row["koito_url"], key)
    if row["listenbrainz_username"]:
        out["listenbrainz"] = (row["listenbrainz_username"], db.get_config(conn, "listenbrainz_api_base") or "")
    return out


def usable(spec: dict, available: dict) -> list[str]:
    """The sources of `available` this family can read."""
    if spec["family"] == "forgotten":
        return [s for s in _ANY_WINDOW if s in available]
    # most_played and not_on_device read the same charts.
    return [s for s in ("lastfm", "maloja", "koito", "listenbrainz") if s in available]


def _answer(name: str, result):
    if result is None:
        raise HistoryUnavailable(f"{name} did not answer")
    return result


def _lastfm_answer(available: dict, result):
    """_answer() for a Last.fm read: a refused key is HistoryKeyRefused."""
    if result is None:
        whose = lastfm_keys.refused(available["lastfm"][3])
        if whose:
            raise HistoryKeyRefused(whose)
    return _answer("Last.fm", result)


def _window_start(days: int, today: date) -> date:
    """The first day of the last `days` days, today included (Maloja's days
    are inclusive at both ends)."""
    return today - timedelta(days=days - 1)


def _most_played(available: dict, names: list[str], days: int, today: date) -> list[dict]:
    plays: list[dict] = []
    if "lastfm" in names:
        username, api_key, api_base, _ = available["lastfm"]
        tracks = _lastfm_answer(available, lastfm.top_tracks(
            username, api_key, _LASTFM_PERIOD[days], limit=_LASTFM_COUNT, api_base=api_base))
        plays += lastfm.track_plays(tracks)
    for name in (n for n in ("maloja", "koito") if n in names):
        plays += _window_plays(available, name, _window_start(days, today), None)
    if "listenbrainz" in names:
        username, api_base = available["listenbrainz"]
        try:
            recordings = _answer("ListenBrainz", listenbrainz.top_recordings(
                username, _LISTENBRAINZ_RANGE[days], limit=_LISTENBRAINZ_COUNT, api_base=api_base))
        except listenbrainz.TooManyListens as e:
            raise HistoryTooMuch(f"ListenBrainz has too much to count: {e}") from e
        plays += listenbrainz.recording_plays(recordings)
    return plays


def track_ids(conn: sqlite3.Connection, user_id: int | None, spec: dict, today: date | None = None,
              playlist_id: int | None = None) -> list[int]:
    """The library tracks the history rule gives for `user_id`'s accounts,
    in order, most played first. HistoryUnavailable if a source it reads
    didn't answer, or if the owner has no source this family can read (an
    empty playlist would look like "nothing played"); DeviceUnavailable if
    a not_on_device rule's device isn't the owner's. `playlist_id` is the
    playlist the rule fills, None for one not saved yet: its own selection
    on the device doesn't count as bringing a track there."""
    today = today or date.today()
    if spec["family"] == "not_on_device":
        _check_device(conn, user_id, spec["device"])
    available = sources(conn, user_id)
    names = usable(spec, available)
    if not names:
        raise HistoryUnavailable(f"no history source for {spec['family']}")
    days = spec["days"]
    if spec["family"] == "most_played":
        return [t for t, _ in history_tracks.match_plays(conn, _most_played(available, names, days, today))]
    if spec["family"] == "not_on_device":
        held = selection_store.required_track_ids_for_device(
            conn, spec["device"], exclude_playlist_id=playlist_id)
        return [t for t, _ in history_tracks.match_plays(conn, _most_played(available, names, days, today))
                if t not in held]
    cutoff = _window_start(days, today)
    before: list[dict] = []
    since: list[dict] = []
    for name in names:
        before += _window_plays(available, name, _BEGINNING, cutoff - timedelta(days=1))
        since += _window_plays(available, name, cutoff, None)
    played_since = {t for t, _ in history_tracks.match_plays(conn, since)}
    return [t for t, _ in history_tracks.match_plays(conn, before) if t not in played_since]


def _check_device(conn: sqlite3.Connection, user_id: int | None, device_id: int) -> None:
    if user_id is None or conn.execute("SELECT 1 FROM devices WHERE id = ? AND owner_user_id = ?",
                                       (device_id, user_id)).fetchone() is None:
        raise DeviceUnavailable(f"device {device_id} is not the owner's")


def _window_plays(available: dict, name: str, start: date, end: date | None) -> list[dict]:
    """One any-window source's plays from `start` to `end` (to today when
    None), both days included."""
    window = (start,) if end is None else (start, end)
    if name == "lastfm":
        username, api_key, api_base, _ = available["lastfm"]
        if end is not None:
            return lastfm.weekly_track_plays(_lastfm_answer(available, lastfm.weekly_track_chart(
                username, api_key, start, end, api_base=api_base)))
        try:
            return _lastfm_answer(available, lastfm.recent_plays(username, api_key, start, api_base=api_base))
        except lastfm.TooManyScrobbles as e:
            raise HistoryTooMuch(f"Last.fm has too much to count: {e}") from e
    if name == "listenbrainz":
        username, api_base = available["listenbrainz"]
        if end is not None:
            # "Before": ListenBrainz has no window for it, only its all-time
            # top recordings, as it last computed them. They count the period
            # too, which only orders them: anything played in the period is
            # left out anyway.
            return listenbrainz.recording_plays(_answer("ListenBrainz", listenbrainz.top_recordings(
                username, "all_time", limit=_LISTENBRAINZ_COUNT, api_base=api_base)))
        try:
            return _answer("ListenBrainz", listenbrainz.window_plays(username, start, api_base=api_base))
        except listenbrainz.TooManyListens as e:
            raise HistoryTooMuch(f"ListenBrainz has too much to count: {e}") from e
    if name == "koito":
        base, api_key = available["koito"]
        return koito.track_plays(_answer("Koito", koito.track_charts(base, *window, api_key=api_key)))
    return maloja.track_plays(_answer("Maloja", maloja.track_charts(available["maloja"], *window)))
