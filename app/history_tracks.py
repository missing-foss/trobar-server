#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Listening history per track, matched to the library, for history rules
(#218). The sources give {"artists", "title", "plays"} (maloja.track_plays,
listenbrainz.recording_plays); this finds the library track each one is.

Three tiers, the first that finds a track wins:

1. The set of credited artists and the title: "Paper Cartographer feat.
   Aphelion" in the library and ["Aphelion", "Paper Cartographer"] from
   Maloja are the same credit (maloja._artist_set, as albums already match
   since #163).
2. The same title, with one credit inside the other: a history entry that
   names only the lead artist, or credits more artists than the library's
   tag does. At least one artist is shared, so a common title alone never
   matches.
3. Each credited artist on its own, through matching.match_playlist_track
   (exact title, then without annotations, then a close title).

History is read-only here: nothing in this module writes anything back."""

import logging
import sqlite3

import maloja
import matching

_log = logging.getLogger(__name__)


def _library_by_title(conn: sqlite3.Connection) -> dict[str, list[tuple[frozenset[str], int]]]:
    """Library tracks by normalised title, each with its artist set, in id
    order: where two tracks fit equally (the same song on two albums), the
    first by id wins, as in matching's own tiers."""
    out: dict[str, list[tuple[frozenset[str], int]]] = {}
    for row in conn.execute("SELECT id, artist, title FROM tracks WHERE deleted_at IS NULL ORDER BY id"):
        out.setdefault(matching.normalize(row["title"] or ""), []).append(
            (maloja._artist_set(row["artist"] or ""), row["id"]))
    return out


def _by_credit(candidates: list[tuple[frozenset[str], int]], credit: frozenset[str]) -> int | None:
    """Tiers 1 and 2 among the tracks with the entry's title."""
    for artists, track_id in candidates:
        if artists == credit:
            return track_id
    for artists, track_id in candidates:
        if artists and (credit <= artists or artists <= credit):
            return track_id
    return None


def match_plays(conn: sqlite3.Connection, plays: list[dict]) -> list[tuple[int, int]]:
    """[(track_id, plays)] for the entries found in the library, most played
    first. A library track appears once: two history entries can be the
    same track (credited differently by two sources, say), and the larger
    play count is kept rather than their sum, so a play scrobbled twice
    counts once. Entries not in the library are left out."""
    by_title = _library_by_title(conn)
    best: dict[int, int] = {}
    for entry in plays:
        artists, title, count = entry.get("artists") or [], entry.get("title") or "", int(entry.get("plays", 0))
        credit = maloja._artist_set(artists)
        # No artist at all (an empty list, or only blanks) would match on the
        # title alone: the empty set is inside every credit.
        if not credit or not title:
            continue
        track_id = _by_credit(by_title.get(matching.normalize(title), []), credit)
        if track_id is None:
            for artist in (a for a in artists if a.strip()):
                track_id = matching.match_playlist_track(conn, artist, title)
                if track_id is not None:
                    break
        if track_id is not None and count > best.get(track_id, -1):
            best[track_id] = count
    return sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))
