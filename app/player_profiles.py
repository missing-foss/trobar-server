# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Per-player playlist profiles: where and how a player expects playlists.

A device with no profile, or with "standard", gets today's playlists: one
`.m3u8` per playlist at the root of the card, with `#EXTM3U`, `#EXTINF` and
Trobar's marker line. A profile names a player that wants something else.
Adding a player is one more entry in PROFILES; the clients need nothing new:
they write each playlist at the `filename` the server gives, and report
which of the `markers` folders they find at the top of the card.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

_log = logging.getLogger(__name__)

# The stored value for "the standard format", chosen on purpose. NULL means
# nobody has chosen yet, which is what lets the web page suggest a profile
# once, and stop suggesting it after "Keep the standard format".
STANDARD = "standard"


@dataclass(frozen=True)
class Profile:
    # The folder, at the top of the card, that playlists are written to.
    folder: str
    extension: str
    # Put before each track's path, whose `/` become `separator`.
    path_prefix: str
    separator: str
    # Top-level folders that suggest a card is in this player.
    markers: tuple[str, ...]


PROFILES: dict[str, Profile] = {
    # Hidizs players (AP80 PRO-X): bare lines, one path per line, from the
    # card's own drive letter, no `#EXTM3U` and no `#EXTINF`. UTF-8, LF.
    "hidizs": Profile(folder="playlist_data", extension=".m3u", path_prefix="a:\\",
                      separator="\\", markers=("playlist_data",)),
}

VALUES = (STANDARD, *PROFILES)
WRITABLE_ALL = frozenset(PROFILES)


def writable(declared: str | None) -> frozenset[str]:
    """The profiles a client says it writes, from its comma-separated
    `playlist_profiles` (unknown names dropped); none when it says nothing."""
    return frozenset(name.strip() for name in (declared or "").split(",")) & WRITABLE_ALL


def profile_for(value: str | None) -> Profile | None:
    """The profile a device's stored value names; None for the standard
    format (NULL, "standard", or a value this server no longer knows)."""
    return PROFILES.get(value or "")


def all_markers() -> list[str]:
    """Every folder the clients are asked to look for, sorted."""
    return sorted({m for p in PROFILES.values() for m in p.markers})


def detected(found: object) -> str | None:
    """The profile the folders a client found suggest, or None. `found` is
    the client's list, unchecked: anything that isn't a list of strings
    suggests nothing. With several matching, the first in PROFILES wins."""
    if not isinstance(found, list):
        return None
    names = {f for f in found if isinstance(f, str)}
    return next((key for key, p in PROFILES.items() if names & set(p.markers)), None)


def playlist_file(profile: Profile, segment: str) -> str:
    """The file a playlist named `segment` (already made safe for a file
    system) is written to, relative to the card's root."""
    return f"{profile.folder}/{segment}{profile.extension}"


def playlist_content(profile: Profile, paths: list[str]) -> str:
    """The playlist's text: one line per track, its on-device path with the
    profile's prefix and separator."""
    return "".join(f"{profile.path_prefix}{p.replace('/', profile.separator)}\n" for p in paths)
