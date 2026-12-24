# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A notification's title and detail as words, for the App API.

The web bell builds these in the browser (index.html, notificationText);
the phone app gets them from here, already in the person's language, so a
new kind needs no app release. Both read the same string table
(js_i18n.build), so they say the same thing: a kind added to
notifications.py needs a case here as well as on the page; in
test_notifications.py, test_the_page_and_the_app_know_the_same_kinds_as_the_server_makes
and test_every_kind_renders_in_both_languages check that every kind has one.
"""

import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from babel import Locale
from babel.dates import format_date, format_datetime

import js_i18n

_log = logging.getLogger(__name__)

# As the page names them (PROVIDER_NAMES and sourceProviderName).
_PROVIDER_NAMES = {
    "roon": "Roon", "subsonic": "Subsonic", "jellyfin": "Jellyfin", "emby": "Emby", "plex": "Plex",
    "lms": "Lyrion Music Server", "filesystem": "Filesystem", "music_assistant": "Music Assistant",
    "tidal": "Tidal", "spotify": "Spotify", "spotify_public": "Spotify", "tidal_public": "Tidal",
    "ytmusic": "YouTube Music",
}
_HISTORY_NAMES = {"lastfm": "Last.fm", "listenbrainz": "ListenBrainz", "maloja": "Maloja", "koito": "Koito"}
_TARGET_NAMES = {"subsonic": "Subsonic", "jellyfin": "Jellyfin", "emby": "Emby", "lidarr": "Lidarr",
                 "music_assistant": "Music Assistant"}


def zone(name: str | None) -> timezone | ZoneInfo:
    """The phone's time zone by its IANA name; UTC for none or an unknown one."""
    if not name:
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def _utc(sqlite_utc: str | None) -> datetime | None:
    """A time as SQLite's datetime('now') writes it, read as UTC."""
    if not sqlite_utc:
        return None
    try:
        return datetime.fromisoformat(str(sqlite_utc).replace(" ", "T")).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class _Words:
    """The page's t(): a key in the string table, a plural form picked by
    {n}, then {name} placeholders filled in."""

    def __init__(self, tz, now: datetime):
        self.strings = js_i18n.build()
        self.locale = Locale.parse(self.strings["locale"])
        self.tz = tz
        self.now = now

    def t(self, key: str, **values) -> str:
        entry = self.strings.get(key)
        if isinstance(entry, dict):
            form = self.locale.plural_form(values.get("n", 0))
            entry = entry.get(form, entry.get("other"))
        if not isinstance(entry, str):
            return key
        for name, value in values.items():
            entry = entry.replace("{" + name + "}", str(value))
        return entry

    def local_time(self, sqlite_utc: str | None) -> str:
        when = _utc(sqlite_utc)
        if when is None:
            return sqlite_utc or ""
        return format_datetime(when, format="medium", tzinfo=self.tz, locale=self.locale)

    def local_date(self, sqlite_utc: str | None) -> str:
        """A day, without the time: 10 June 2027, as the page's localDate."""
        when = _utc(sqlite_utc)
        if when is None:
            return sqlite_utc or ""
        return format_date(when.astimezone(self.tz).date(), format="long", locale=self.locale)

    def minutes_since(self, sqlite_utc: str | None) -> int:
        when = _utc(sqlite_utc)
        return 0 if when is None else max(0, round((self.now - when).total_seconds() / 60))


def _provider(p) -> str:
    return _PROVIDER_NAMES.get(p, p)


def _text(w: _Words, n: dict) -> tuple[str, str]:
    p = n.get("params") or {}
    kind = n["kind"]
    if kind == "source_failing":
        detail = w.t("notifSourceFailingDetail", n=p.get("runs"), since=w.local_time(n.get("since")))
        if "account" not in p:
            return w.t("notifSourceFailingMine", provider=_provider(p.get("provider"))), detail
        name = _provider(p.get("provider"))
        if p.get("source") != "library_source":
            name = w.t("sourceAccountFor", provider=name, account=p.get("account") or "?")
        return w.t("notifSourceFailing"), name + " — " + detail
    if kind == "account_reconnect":
        if p.get("why") == "rejected":
            return (w.t("notifReconnect", service="Spotify" if p.get("service") == "spotify" else "Tidal"),
                    w.t("notifReconnectRejected"))
        return w.t("notifReconnect", service="Tidal"), w.t("notifReconnectSharing")
    if kind == "spotify_link":
        state = p.get("state")
        if state == "ended":
            detail = {"no_app": "notifSpotifyEndedNoAppDetail",
                      "app_refused": "notifSpotifyEndedAppRefusedDetail"}.get(str(p.get("why")), "notifSpotifyEndedDetail")
            return w.t("notifSpotifyEnded"), w.t(detail, date=w.local_date(p.get("delete_at")))
        if state == "expiring":
            return (w.t("notifSpotifyExpiring", date=w.local_date(p.get("expires_at"))),
                    w.t("notifSpotifyExpiringDetail"))
        return w.t("notifSpotifyNoDate"), w.t("notifSpotifyNoDateDetail")
    if kind == "tidal_invitation":
        return w.t("notifTidalInvite", owner=p.get("owner")), w.t("notifTidalInviteDetail", title=p.get("title"))
    if kind == "device_review":
        return w.t("notifDeviceReview", n=p.get("count"), device=p.get("device")), ""
    if kind == "history_source":
        service = _HISTORY_NAMES.get(str(p.get("service")), p.get("service"))
        state = p.get("state")
        if p.get("service") == "lastfm" and state == "refused":
            if p.get("whose") == "server":
                return w.t("notifLastfmServerRefused"), w.t("notifLastfmServerRefusedMember")
            return w.t("notifLastfmRefused"), w.t("notifLastfmRefusedDetail")
        if state == "gated":
            return w.t("notifKoitoGated"), w.t("notifKoitoGatedDetail")
        if state == "refused":
            return w.t("notifKeyRefused", service=service), w.t("notifKeyRefusedDetail")
        return w.t("notifUnreachable", service=service), w.t("notifUnreachableDetail")
    if kind == "lastfm_server_key_refused":
        return w.t("notifLastfmServerRefused"), w.t("notifLastfmServerRefusedDetail")
    if kind == "library_source":
        if p.get("state") == "pending_approval":
            return w.t("notifSourcePending"), w.t("notifSourcePendingDetail", provider=_provider(p.get("provider")))
        return w.t("notifSourceDown"), w.t("notifSourceDownDetail", provider=_provider(p.get("provider")))
    if kind == "target_disconnected":
        return (w.t("notifTargetDown", service=_TARGET_NAMES.get(str(p.get("service")), p.get("service"))),
                w.t("notifTargetDownDetail"))
    if kind == "acoustid_key_refused":
        if p.get("which") == "app":
            title = "notifAcoustidApp"
        elif p.get("code") == 21:
            title = "notifAcoustidNoUser"
        elif p.get("which") == "user":
            title = "notifAcoustidUser"
        else:
            title = "notifAcoustid"
        return w.t(title), w.t("notifAcoustidNoUserDetail" if title == "notifAcoustidNoUser" else "notifAcoustidDetail")
    if kind == "acoustid_link_ended":
        return w.t("notifAcoustidEnded"), w.t("notifAcoustidEndedDetail")
    if kind == "job_failed":
        return w.t("notifJobFailed"), (f"{p.get('job_type')}: {p['error']}" if p.get("error") else str(p.get("job_type")))
    if kind == "job_stuck":
        return w.t("notifJobStuck"), w.t("notifJobStuckDetail", job=p.get("job_type"), n=w.minutes_since(n.get("since")))
    if kind == "spotify_mirrors_stopped":
        return w.t("notifSpotifyMirrorsStopped", n=p.get("count")), w.t("notifSpotifyMirrorsStoppedDetail")
    if kind == "spotify_links_removed":
        return w.t("notifSpotifyLinksRemoved", n=p.get("count")), w.t("notifSpotifyLinksRemovedDetail")
    if kind == "playlists_shared_by_default":
        return w.t("notifSharedByDefault", n=p.get("count")), w.t("notifSharedByDefaultDetail")
    if kind == "no_break_glass":
        return w.t("notifBreakGlass"), w.t("notifBreakGlassDetail")
    return kind, ""


def with_text(groups: dict, tz=timezone.utc, now: datetime | None = None) -> dict:
    """notifications.for_user's {"mine", "server"}, each notification as the
    App API gives it: its key and instance (what a dismissal names), its
    severity and start, its title and detail in the request's language, and
    the page that fixes it ("/#/<tab>": the page opens on that tab)."""
    w = _Words(tz, now or datetime.now(timezone.utc))

    def one(n: dict) -> dict:
        title, detail = _text(w, n)
        return {"key": n["key"], "instance": n["instance"], "severity": n["severity"], "since": n.get("since"),
                "title": title, "detail": detail, "url": "/#/" + ((n.get("target") or {}).get("tab") or "home")}
    return {group: [one(n) for n in notes] for group, notes in groups.items()}
