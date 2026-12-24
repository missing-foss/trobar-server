# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Selections: what each user picked for which devices, and the device state
they add up to.

A selection names an album, an artist or a playlist (or an auto-fill set)
and the devices it goes to. recompute_device_state turns the selections
that reach a device into that device's device_track_state rows; everything
that adds, changes or removes a selection calls it, so the two live here
together. Split out of sync_state, which re-exports these names for now.

Core invariant (see the approved plan): device_track_state is a union over
all of a device's assigned selections, deduplicated by track_id — not by
selection. A track already `downloaded` and still required stays untouched
even if a second selection (e.g. a playlist sharing a track with an already-
synced album) also requires it. A track no longer required by *any* assigned
selection is marked `removed` so the device is told to delete it.

A 4th status, `excluded`, covers a track the user deliberately
deleted on-device and chose not to resync: recompute_device_state treats it
exactly like `pending`/`downloaded` — untouched while still required, so it's
never silently re-queued — but it still falls out of the required set the
normal way (-> `removed`) if a later selection change actually drops it.
"""
import logging
import sqlite3

from db import _new_id

_log = logging.getLogger(__name__)


def create_selection(conn: sqlite3.Connection, sel_type: str, target: str,
                      created_by_user_id: int, device_ids: list[int], *,
                      commit: bool = True, recompute: bool = True) -> int:
    """`target` convention: artist name for type='artist'; 'Artist||Album' for
    type='album'; playlists.id (as str) for type='playlist'; tracks.id
    (as str) for type='track'.

    Find-or-create on (type, target, created_by_user_id) — a repeat call for
    a target the user already selected (double-click, retried request) joins
    device_ids onto the existing row instead of creating a duplicate
    (unguarded duplicate rows once broke the Selections matrix UI's
    `x-for :key="row.target"`). Matches the unique index in db.py and the
    same find-or-create shape toggle_selection_device already used.

    #351: `commit=False` lets a caller doing several of these as one
    all-or-nothing operation (the basket's fan-out) defer every commit to a
    single one of its own at the end — the default stays True so every other
    existing call site is unaffected.

    `recompute=False` leaves recomputing the devices to the caller, which
    must then do it once per device after its last selection: the fan-out
    does, since each recompute resolves every selection the device has."""
    existing = conn.execute(
        "SELECT id FROM selections WHERE type=? AND target=? AND created_by_user_id=?",
        (sel_type, target, created_by_user_id),
    ).fetchone()
    if existing is not None:
        selection_id = existing["id"]
    else:
        cur = conn.execute(
            "INSERT INTO selections (type, target, created_by_user_id) VALUES (?, ?, ?)",
            (sel_type, target, created_by_user_id),
        )
        selection_id = _new_id(cur)
    for device_id in device_ids:
        conn.execute(
            "INSERT OR IGNORE INTO selection_devices (selection_id, device_id) VALUES (?, ?)",
            (selection_id, device_id),
        )
    if commit:
        conn.commit()
    if recompute:
        for device_id in device_ids:
            recompute_device_state(conn, device_id, commit=commit)
    return selection_id


def removal_count(conn: sqlite3.Connection, user_id: int, sel_type: str, target: str,
                  device_id: int) -> int:
    """How many tracks this user's `sel_type`/`target` selection holds on the
    device that nothing else selected for it still needs: what unticking it
    there deletes from the device at its next sync. A file that is the
    person's own (own_file) isn't counted: the device asks before deleting
    it. 0 when the user has no such selection."""
    return len(removal_track_ids(conn, user_id, sel_type, target, device_id))


def removal_track_ids(conn: sqlite3.Connection, user_id: int, sel_type: str, target: str,
                      device_id: int) -> set[int]:
    """The tracks removal_count counts."""
    row = conn.execute(
        "SELECT id FROM selections WHERE type=? AND target=? AND created_by_user_id=?",
        (sel_type, target, user_id),
    ).fetchone()
    if row is None:
        return set()
    # With tracks whose files left: deselecting removes a 'gone' track too.
    mine = _resolve_selection_track_ids(conn, sel_type, target, row["id"], include_deleted=True)
    others: set[int] = set()
    for other in conn.execute(
            "SELECT s.id, s.type, s.target FROM selections s JOIN selection_devices sd ON sd.selection_id = s.id "
            "WHERE sd.device_id = ? AND s.id != ?", (device_id, row["id"])):
        others |= _resolve_selection_track_ids(conn, other["type"], other["target"], other["id"],
                                               include_deleted=True)
    on_device = {r["track_id"] for r in conn.execute(
        "SELECT track_id FROM device_track_state WHERE device_id = ? AND status IN ('downloaded', 'gone') "
        "AND own_file = 0", (device_id,))}
    return (mine - others) & on_device


def selected_by_others(conn: sqlite3.Connection, user_id: int, sel_type: str, target: str,
                       device_id: int) -> list[str]:
    """Who else has `sel_type`/`target` selected for this device: the people
    whose selection keeps it there when this user unticks it."""
    return [r["username"] for r in conn.execute(
        "SELECT u.username FROM selections s JOIN selection_devices sd ON sd.selection_id = s.id "
        "JOIN users u ON u.id = s.created_by_user_id "
        "WHERE s.type = ? AND s.target = ? AND sd.device_id = ? AND s.created_by_user_id != ? "
        "ORDER BY u.username", (sel_type, target, device_id, user_id))]


def toggle_selection_device(conn: sqlite3.Connection, user_id: int, sel_type: str,
                             target: str, device_id: int, checked: bool) -> int | None:
    """Add/remove one device from a `sel_type` selection for `target`
    ("Artist||Album" for albums, an artist name, or a playlist id), creating
    the selection on first check and leaving it in place (just device-less)
    on a last uncheck rather than deleting it — used by the Selections
    matrix views (albums/artists/playlists), where every cell is independent
    of how the selection happened to get created. Returns the selection id,
    or None if there was nothing to do (unchecking when no selection exists)."""
    row = conn.execute(
        "SELECT id FROM selections WHERE type=? AND target=? AND created_by_user_id=?",
        (sel_type, target, user_id),
    ).fetchone()

    if row is None:
        if not checked:
            return None
        return create_selection(conn, sel_type, target, user_id, [device_id])

    selection_id = row["id"]
    if checked:
        conn.execute(
            "INSERT OR IGNORE INTO selection_devices (selection_id, device_id) VALUES (?, ?)",
            (selection_id, device_id),
        )
    else:
        conn.execute(
            "DELETE FROM selection_devices WHERE selection_id=? AND device_id=?",
            (selection_id, device_id),
        )
    conn.commit()
    recompute_device_state(conn, device_id)
    return selection_id


def delete_selection(conn: sqlite3.Connection, selection_id: int) -> None:
    affected = [row["device_id"] for row in conn.execute(
        "SELECT device_id FROM selection_devices WHERE selection_id = ?", (selection_id,)
    )]
    conn.execute("DELETE FROM selections WHERE id = ?", (selection_id,))
    conn.commit()
    for device_id in affected:
        recompute_device_state(conn, device_id)


def parse_target_id(v: str | None) -> int | None:
    """#434: strict on purpose -- ids are always positive integers, so a
    strict parse loses nothing legitimate. Plain `int()` accepts things no
    client ever sends (leading/trailing whitespace, PEP-515 underscore
    separators like '1_0' -> 10, non-ASCII digits like the Arabic-Indic
    '١٠'), each of which disagreed with SQLite's `CAST(? AS INTEGER)` (which
    takes only a leading-integer prefix) at main.py's
    _require_playlist_visible() -- the gate and this reader parsing the same
    string differently meant the object authorized wasn't always the object
    served. `isascii()` matters alongside `isdigit()`: non-ASCII digit
    strings are `isdigit()`-true and `int()` parses them, so without the
    ASCII guard the strict version would still admit a form no client
    sends."""
    s = "" if v is None else str(v)
    return int(s) if s.isascii() and s.isdigit() else None


def _resolve_selection_track_ids(conn: sqlite3.Connection, sel_type: str, target: str,
                                 selection_id: int | None = None, include_deleted: bool = False) -> set[int]:
    """The library tracks a selection names. A track whose file left the
    library (deleted_at set) is left out, unless `include_deleted`: then it
    counts as still selected, which is how recompute_device_state tells a
    file that left from a selection that was dropped."""
    live = "" if include_deleted else "deleted_at IS NULL AND "
    if sel_type == "autofit":
        # A materialized set frozen at refresh time — resolved by
        # selection id, not target, since the chosen tracks live in autofit_tracks.
        rows = conn.execute(
            "SELECT a.track_id AS id FROM autofit_tracks a JOIN tracks t ON t.id = a.track_id "
            f"WHERE a.selection_id = ? AND {live.replace('deleted_at', 't.deleted_at')}1", (selection_id,)
        )
        return {row["id"] for row in rows}
    if sel_type == "artist":
        # The artist's own tracks and every track of the albums it is the
        # album artist of: "Various Artists" is every compilation, as the
        # Library groups them.
        rows = conn.execute(
            f"SELECT id FROM tracks WHERE {live}(artist = ? OR album_artist = ?)",
            (target, target),
        )
    elif sel_type == "album":
        # The artist is the album artist (the whole album, a compilation
        # included) or one of its track artists (that artist's tracks on it:
        # what a selection made before albums were grouped by album artist
        # is, and what "Also appears on" makes). One key form for both.
        artist, _, album = target.partition("||")
        rows = conn.execute(
            f"SELECT id FROM tracks WHERE {live}album = ? "
            "AND (album_artist = ? OR artist = ?)",
            (album, artist, artist),
        )
    elif sel_type == "playlist":
        rows = conn.execute(
            "SELECT pt.matched_track_id AS id FROM playlist_tracks pt JOIN tracks t ON t.id = pt.matched_track_id "
            f"WHERE pt.playlist_id = ? AND {live.replace('deleted_at', 't.deleted_at')}1",
            (int(target),),
        )
    elif sel_type == "track":
        rows = conn.execute(
            f"SELECT id FROM tracks WHERE {live}id = ?", (int(target),)
        )
    else:
        return set()
    return {row["id"] for row in rows}


def recompute_playlist_devices(conn: sqlite3.Connection, playlist_id: int) -> int:
    """Recompute every device a selection of this playlist reaches, after its
    matched tracks changed: a track it gained is queued, one it lost is
    removed unless something else still needs it. Does not commit. Returns
    how many devices."""
    devices = [r["device_id"] for r in conn.execute(
        "SELECT DISTINCT sd.device_id FROM selections s "
        "JOIN selection_devices sd ON sd.selection_id = s.id "
        "WHERE s.type = 'playlist' AND s.target = ?", (str(playlist_id),))]
    for device_id in devices:
        recompute_device_state(conn, device_id, commit=False)
    return len(devices)


def required_track_ids_for_device(conn: sqlite3.Connection, device_id: int,
                                  exclude_autofit: bool = False, include_deleted: bool = False,
                                  exclude_playlist_id: int | None = None) -> set[int]:
    """The tracks the device's selections bring to it. `exclude_playlist_id`
    leaves out the selections of that one playlist (a not_on_device history
    rule asking what else brings a track there)."""
    required: set[int] = set()
    sql = (
        "SELECT s.id, s.type, s.target FROM selections s "
        "JOIN selection_devices sd ON sd.selection_id = s.id "
        "WHERE sd.device_id = ?"
    )
    params: list = [device_id]
    if exclude_autofit:
        sql += " AND s.type != 'autofit'"
    if exclude_playlist_id is not None:
        sql += " AND NOT (s.type = 'playlist' AND s.target = ?)"
        params.append(str(exclude_playlist_id))
    for row in conn.execute(sql, params):
        required |= _resolve_selection_track_ids(conn, row["type"], row["target"], row["id"],
                                                 include_deleted=include_deleted)
    return required


def recompute_device_state(conn: sqlite3.Connection, device_id: int, *,
                            commit: bool = True) -> None:
    """What the device should hold, from its selections. A track whose file
    left the library while the device holds it becomes 'gone', never
    'removed': a file leaving the server doesn't delete it from a device on
    its own. The device then keeps or deletes it (POST /api/device/gone, or
    an ack of "removed"). A selection that was dropped still removes its
    tracks, gone ones included."""
    selected = required_track_ids_for_device(conn, device_id, include_deleted=True)
    required = required_track_ids_for_device(conn, device_id)

    existing = {
        row["track_id"]: row["status"]
        for row in conn.execute(
            "SELECT track_id, status FROM device_track_state WHERE device_id = ?", (device_id,)
        )
    }

    for track_id in required:
        status = existing.get(track_id)
        if status is None:
            conn.execute(
                "INSERT INTO device_track_state (device_id, track_id, status) VALUES (?, ?, 'pending')",
                (device_id, track_id),
            )
        elif status == "removed":
            conn.execute(
                "UPDATE device_track_state SET status='pending', updated_at=datetime('now') "
                "WHERE device_id=? AND track_id=?",
                (device_id, track_id),
            )
        elif status == "gone":
            # The file is back in the library (the scan found it again): the
            # device's copy is an ordinary delivered track again.
            conn.execute(
                "UPDATE device_track_state SET status='downloaded', updated_at=datetime('now') "
                "WHERE device_id=? AND track_id=?",
                (device_id, track_id),
            )
        # status already 'pending', 'downloaded', or 'excluded' and still
        # required: untouched, never re-queued.

    # A track whose file on the device is the person's own (own_file) is
    # never one the device is told to delete. When a selection covered it and
    # none does any more, it stays 'downloaded' and own_coverage goes to 2:
    # the device asks (`unselected` in get_changes). When no selection ever
    # covered it, or its file left the library, the server forgets it
    # instead, and the file stays a device extra.
    own = {r[0]: r[1] for r in conn.execute(
        "SELECT track_id, own_coverage FROM device_track_state WHERE device_id = ? AND own_file = 1",
        (device_id,))}

    def set_coverage(track_id: int, coverage: int) -> None:
        if own[track_id] != coverage:
            conn.execute(
                "UPDATE device_track_state SET own_coverage=?, updated_at=datetime('now') "
                "WHERE device_id=? AND track_id=?", (coverage, device_id, track_id))
            own[track_id] = coverage

    for track_id in own:
        if track_id in required:
            set_coverage(track_id, 1)

    def forget(track_id: int) -> None:
        conn.execute("DELETE FROM device_track_state WHERE device_id=? AND track_id=?", (device_id, track_id))
        existing.pop(track_id, None)

    # A delivered track whose file left the library while still selected:
    # 'gone', on every device, whatever its source of truth; it tells, it
    # deletes nothing.
    for track_id, status in list(existing.items()):
        if status == "downloaded" and track_id in selected and track_id not in required:
            if track_id in own:
                forget(track_id)
                continue
            conn.execute(
                "UPDATE device_track_state SET status='gone', updated_at=datetime('now') "
                "WHERE device_id=? AND track_id=?",
                (device_id, track_id),
            )
            existing[track_id] = "gone"

    # A gone track whose file is back, but which no selection holds any more
    # (an auto-fill set rebuilt, or a selection dropped, while it was
    # missing): « no longer on the server » is no longer true, so it is an
    # ordinary delivered track again. What becomes of a delivered track no
    # selection needs follows the device's source of truth, below: a device
    # that keeps its own list keeps it, as it would any other.
    unheld = [t for t, s in existing.items() if s == "gone" and t not in selected]
    if unheld:
        marks = ",".join("?" * len(unheld))
        for (track_id,) in conn.execute(
                f"SELECT id FROM tracks WHERE deleted_at IS NULL AND id IN ({marks})", unheld).fetchall():
            conn.execute(
                "UPDATE device_track_state SET status='downloaded', updated_at=datetime('now') "
                "WHERE device_id=? AND track_id=?",
                (device_id, track_id),
            )
            existing[track_id] = "downloaded"

    # #63: a 'device'-sourced device is never told to delete a track just
    # because no selection currently requires it — the server can still ADD
    # (the required-tracks loop above is untouched) but won't prune, so the
    # device survives a server-DB loss. 'server' (the default) prunes as usual;
    # flipping back to 'server' re-marks the now-unrequired tracks 'removed' on
    # the next recompute. `excluded` and an already-`removed` track are left
    # alone either way.
    row = conn.execute(
        "SELECT source_of_truth FROM devices WHERE id = ?", (device_id,)
    ).fetchone()
    if row is not None and row["source_of_truth"] == "device":
        # Nothing is removed from this device, so nothing is asked either.
        # Still 1, not 0: a selection did cover it, and the question comes
        # back if the device stops keeping its content.
        for track_id, coverage in own.items():
            if coverage == 2:
                set_coverage(track_id, 1)
    else:
        # Those still on the device, as far as the server knows, and in the
        # library. One queued for a new version (a format change) still has
        # the person's file, under the name the row keeps.
        askable = {r[0] for r in conn.execute(
            "SELECT s.track_id FROM device_track_state s JOIN tracks t ON t.id = s.track_id "
            "WHERE s.device_id = ? AND s.own_file = 1 AND s.own_coverage > 0 AND t.deleted_at IS NULL "
            "AND (s.status = 'downloaded' OR (s.status = 'pending' AND s.delivered_path IS NOT NULL))",
            (device_id,))}
        for track_id, status in list(existing.items()):
            if status == "gone" and track_id in selected:
                continue  # still selected, its file left: the device decides
            if track_id in own and track_id not in required:
                if track_id in askable:
                    set_coverage(track_id, 2)
                    if status == "pending":
                        conn.execute("UPDATE device_track_state SET status='downloaded' "
                                     "WHERE device_id=? AND track_id=?", (device_id, track_id))
                else:
                    forget(track_id)
                continue
            if track_id not in required and status != "removed":
                conn.execute(
                    "UPDATE device_track_state SET status='removed', updated_at=datetime('now') "
                    "WHERE device_id=? AND track_id=?",
                    (device_id, track_id),
                )

    # A Play choice whose playlist is no longer selected for this device
    # goes back to Everything. The device-facing selection changes all end in
    # this recompute; a path that retargets a selection without one (the
    # mirror-copy carry in playlist_sync) leaves a playlist row that is then
    # deleted, and the column's ON DELETE SET NULL clears the choice there.
    conn.execute(
        "UPDATE devices SET play_playlist_id = NULL WHERE id = ? AND play_playlist_id IS NOT NULL "
        "AND play_playlist_id NOT IN (" + _DEVICE_PLAYLIST_IDS_SQL + ")",
        (device_id, device_id),
    )

    if commit:
        conn.commit()


def prune_preview_count(conn: sqlite3.Connection, device_id: int) -> int:
    """How many tracks the device holds that no selection requires: what
    switching Keep device content off (source_of_truth back to 'server')
    removes from it at its next sync, since recompute_device_state then marks
    them 'removed'. Only 'downloaded' counts: a pending or excluded track
    isn't on the device, so marking it removed deletes nothing there. Nor
    does a file that is the person's own (own_file): the device asks about
    it, or it is forgotten, and it is never removed unasked. Reads
    the same required set recompute_device_state prunes against, and writes
    nothing."""
    selected = required_track_ids_for_device(conn, device_id, include_deleted=True)
    rows = conn.execute(
        "SELECT track_id FROM device_track_state WHERE device_id = ? AND status IN ('downloaded', 'gone') "
        "AND own_file = 0",
        (device_id,),
    )
    # A selected track whose file left becomes 'gone', not removed.
    return sum(1 for row in rows if row["track_id"] not in selected)


# The playlists selected for a device: the ids its Play choice may name.
_DEVICE_PLAYLIST_IDS_SQL = (
    "SELECT CAST(s.target AS INTEGER) FROM selections s "
    "JOIN selection_devices sd ON sd.selection_id = s.id "
    "WHERE s.type = 'playlist' AND sd.device_id = ?"
)
