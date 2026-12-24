# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Devices: creating and pairing them, what each holds, what it is told to
change, and where each track lands on it.

A device is created with a token (token_store) or by redeeming a pairing
code, and can replace another (transfer_device). Its device_track_state
rows, computed from its selections (selection_store), are what get_changes
tells it to fetch or delete and what ack records as done. A manifest it
reports says what it already holds; files that match no library track are
its unknown tracks. device_path names a track's file on the device, the
contract every client matches by. Split out of sync_state, which re-exports
these names for now.
"""
import hashlib
import logging
import posixpath
import re
import secrets
import sqlite3

import player_profiles
import transcode
from matching import normalize
from basket_store import remap_device_in_last_destinations
from db import _new_id
from selection_store import _DEVICE_PLAYLIST_IDS_SQL, recompute_device_state
from token_store import hash_token, regenerate_token

_log = logging.getLogger(__name__)


def _lowest_transcode_tier() -> str:
    """The lowest available bitrate tier. Derived from transcode.BITRATES
    (parsing "128k" etc. back to a number) rather than hardcoded, so a
    future lower tier — if one's ever added — is picked up automatically
    without a second change here."""
    return min(transcode.BITRATES, key=lambda fmt: int(transcode.BITRATES[fmt].rstrip("k")))


def create_device(conn: sqlite3.Connection, owner_user_id: int, name: str,
                   device_type: str = "phone", max_size_bytes: int | None = None, *,
                   transcode_format: str | None = None,
                   artist_images: str | None = None) -> tuple[int, str]:
    """Returns (device_id, raw_token). The raw token is shown to the user
    exactly once (QR code / config download) — only its hash is stored.

    transcode_format/artist_images (#97) are honoured at create time so an API
    client can pair and configure in one call, matching what PATCH already
    accepts; the caller is responsible for validating them first.

    #221: a watch device that doesn't specify a format defaults to the
    lowest tier rather than staying on "original" — Connect IQ watches
    can't decode lossless audio at all, and the failure mode when left
    unset isn't an obvious error, it's a stuck/incomplete sync. An
    explicit value from the client (if one's ever sent) still wins."""
    if transcode_format is None and device_type == "watch":
        transcode_format = _lowest_transcode_tier()
    raw_token = secrets.token_urlsafe(32)
    cur = conn.execute(
        "INSERT INTO devices (owner_user_id, name, device_type, api_token_hash, "
        "max_size_bytes, transcode_format, artist_images) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (owner_user_id, name, device_type, hash_token(raw_token), max_size_bytes,
         transcode_format, artist_images),
    )
    conn.commit()
    return _new_id(cur), raw_token


def redeem_enrollment_grant(conn: sqlite3.Connection, code: str, name: str,
                            device_type: str, max_size_bytes: int | None,
                            transcode_format: str | None = None) -> tuple[int, str] | None:
    """#163: atomically consume a valid (unexpired, unconsumed) enrollment code
    and create the device owned by the grant's user, returning (device_id,
    raw_token). Returns None if the code is invalid / expired / already used.
    The consume is a single UPDATE guarded on `consumed_at IS NULL AND
    expires_at > now`, so two racing redemptions can't both succeed."""
    code_hash = hash_token(code)
    cur = conn.execute(
        "UPDATE enrollment_grants SET consumed_at = datetime('now') "
        "WHERE code_hash = ? AND consumed_at IS NULL AND expires_at > datetime('now')",
        (code_hash,),
    )
    if cur.rowcount != 1:
        conn.commit()
        return None
    grant = conn.execute(
        "SELECT owner_user_id, device_id FROM enrollment_grants WHERE code_hash = ?",
        (code_hash,),
    ).fetchone()
    owner = grant["owner_user_id"]

    if grant["device_id"] is not None:
        # Re-pairing an existing device. Ownership is re-checked here rather
        # than trusted from mint time: the grant lives for up to 20 minutes, and a
        # device can be deleted or change hands inside that window. A code
        # whose device is gone is spent (consumed above) and refused, which is
        # the same answer the caller gets for any other invalid code -- it must
        # not fall through to creating a device, or "re-pair" would silently
        # become "enrol a stranger" at the moment it is least expected.
        owned = conn.execute(
            "SELECT id FROM devices WHERE id = ? AND owner_user_id = ?",
            (grant["device_id"], owner),
        ).fetchone()
        if owned is None:
            conn.commit()
            return None
        # Name, type and limits are deliberately NOT taken from the caller.
        # The device already has them and they are the reason to re-pair at
        # all; letting a fresh install overwrite them with its defaults would
        # quietly undo the thing being recovered.
        raw_token = regenerate_token(conn, grant["device_id"], commit=False)
        conn.commit()
        return grant["device_id"], raw_token

    device_id, raw_token = create_device(
        conn, owner, name, device_type, max_size_bytes, transcode_format=transcode_format)
    conn.commit()
    return device_id, raw_token


def sync_status(conn: sqlite3.Connection, device_id: int) -> dict:
    """Sync status for a device's card.

    pending_count: the device's tracks still queued for download.

    last_synced_at: the last time the device itself confirmed something,
    the later of its last applied ack of a copy or a deletion
    (devices.last_ack_at) and its last report that a sync finished
    (devices.last_sync_completed_at); None if neither is known. Never the
    track rows' own times: the server changes those too, marking tracks
    to remove the moment a selection changes, before the device has done
    anything. Nor devices.last_seen_at,
    which moves on every authenticated call, a check that finds nothing
    to do included. Both are datetime('now') text, so the later one is
    the larger string."""
    row = conn.execute(
        "SELECT COUNT(*) AS pending_count FROM device_track_state WHERE device_id = ? AND status = 'pending'",
        (device_id,),
    ).fetchone()
    device = conn.execute(
        "SELECT last_ack_at, last_sync_completed_at FROM devices WHERE id = ?", (device_id,)).fetchone()
    times = [t for t in (device["last_ack_at"], device["last_sync_completed_at"]) if t] if device else []
    return {
        "pending_count": row["pending_count"],
        "last_synced_at": max(times) if times else None,
    }


# A device that hasn't called for this long isn't syncing, whatever still
# waits for it. Long enough for one large file, or its conversion.
_SYNCING_WINDOW = "-5 minutes"


def is_syncing(conn: sqlite3.Connection, device_id: int) -> bool:
    """Whether the device may be fetching its queued tracks now: it has some,
    and it called within _SYNCING_WINDOW. A queue alone isn't a sync, since a
    device that is off keeps its queue."""
    return conn.execute(
        "SELECT 1 FROM devices d WHERE d.id = ? AND d.last_seen_at >= datetime('now', ?) AND EXISTS("
        "SELECT 1 FROM device_track_state s WHERE s.device_id = d.id AND s.status = 'pending')",
        (device_id, _SYNCING_WINDOW)).fetchone() is not None


def transfer_device(conn: sqlite3.Connection, old_device_id: int, new_device_id: int, *,
                     assume_present: bool = False) -> dict:
    """#440: "new_device_id replaces old_device_id" -- moves everything the
    old device holds onto the new one, then deletes the old device.

    Settings (transcode_format, max_size_bytes, autofit_percent,
    artist_images, source_of_truth) are copied from old to new BEFORE
    device_track_state is reassigned. Once the new device's transcode
    format matches the old one's, device_path() resolves identically on
    both, so a transferred 'downloaded' status -- when assume_present says
    to keep one -- is still true: the file the old device fetched under
    that format is exactly what the new device would fetch too. Skipping
    this ordering (or not copying transcode_format at all) would carry
    "downloaded" over to a device that names the file differently, telling
    the server a file is present under a name that doesn't exist on it.

    assume_present (default False, per PR #442 review): whether the new
    device is assumed to already hold what the old one had (a cloned card,
    a restored backup) rather than being blank. False is the safe default
    -- transferred 'downloaded' rows land as 'pending' instead, so the new
    device re-fetches them. The unsafe alternative (carrying 'downloaded'
    over unconditionally) self-corrects on Android/desktop, which report
    locally-missing files back via /api/device/missing-tracks -- but
    Garmin has no such path (no manifest, no missing-tracks report, no
    provenance store: #38), so a blank watch told its tracks are already
    'downloaded' would sync "successfully" while staying permanently
    empty, with nothing on either side able to notice or correct it. A
    caller certain the new device genuinely already holds the content
    passes assume_present=True to skip the redundant re-fetch.

    Any device_track_state the new device already had (it may have paired
    and synced before the transfer ran) is overwritten for tracks the old
    device covered -- that's the whole point, this device now stands in
    for the old one. But if copying settings actually changes the new
    device's OWN transcode_format, its pre-existing 'downloaded' rows for
    tracks the OLD device did NOT have are now stale under the previous
    extension -- same fix a plain PATCH format change already applies
    (see api_device_update), reused here for the same reason.

    Selections assigned to the old device move to the new one (INSERT OR
    IGNORE, so a selection already assigned to both collapses to one row
    instead of a UNIQUE violation) -- otherwise the replacement device
    would sync nothing going forward, a silent half-transfer. Basket items
    staged for the old device move the same way.

    Caller is responsible for the permission check (touches two devices,
    see _require_device_access at both call sites) and for ensuring
    old_device_id != new_device_id."""
    old = conn.execute(
        "SELECT name, transcode_format, max_size_bytes, autofit_percent, artist_images, source_of_truth, "
        "play_playlist_id, player_profile FROM devices WHERE id = ?", (old_device_id,)
    ).fetchone()
    new_prev_transcode = conn.execute(
        "SELECT transcode_format FROM devices WHERE id = ?", (new_device_id,)
    ).fetchone()["transcode_format"]

    conn.execute(
        "UPDATE devices SET transcode_format=?, max_size_bytes=?, autofit_percent=?, "
        "artist_images=?, source_of_truth=?, play_playlist_id=?, player_profile=? WHERE id=?",
        (old["transcode_format"], old["max_size_bytes"], old["autofit_percent"],
         old["artist_images"], old["source_of_truth"], old["play_playlist_id"],
         old["player_profile"], new_device_id),
    )
    # The old device's Home widget set comes too, unless the new one already
    # has one of its own: that is a choice made on the new device.
    conn.execute(
        "UPDATE devices SET dashboard_widgets = "
        "(SELECT dashboard_widgets FROM devices WHERE id = ?) "
        "WHERE id = ? AND dashboard_widgets IS NULL",
        (old_device_id, new_device_id),
    )
    if old["transcode_format"] != new_prev_transcode:
        requeue_downloaded(conn, new_device_id)

    track_count = conn.execute(
        "SELECT COUNT(*) AS n FROM device_track_state WHERE device_id = ?", (old_device_id,)
    ).fetchone()["n"]
    # assume_present=False downgrades a transferred 'downloaded' to
    # 'pending' (and drops the now-stale bytes_on_device) right in the
    # same INSERT -- everything else (pending/excluded/removed) passes
    # through untouched either way, since only 'downloaded' is a presence
    # claim worth doubting.
    status_expr = "status" if assume_present else "CASE WHEN status='downloaded' THEN 'pending' ELSE status END"
    bytes_expr = ("bytes_on_device" if assume_present
                  else "CASE WHEN status='downloaded' THEN NULL ELSE bytes_on_device END")
    # The person's own file isn't known to be on the new device, so its name
    # isn't carried as one Trobar's copy would replace: if it is there, the
    # device reports it before downloading (record_held_wanted).
    path_expr = ("delivered_path" if assume_present
                 else "CASE WHEN own_file = 1 THEN NULL ELSE delivered_path END")
    conn.execute(
        f"INSERT OR REPLACE INTO device_track_state "
        f"(device_id, track_id, status, updated_at, bytes_on_device, delivered_path, own_file, own_coverage) "
        f"SELECT ?, track_id, {status_expr}, updated_at, {bytes_expr}, {path_expr}, own_file, own_coverage "
        f"FROM device_track_state WHERE device_id = ?",
        (new_device_id, old_device_id),
    )

    selection_ids = [r["selection_id"] for r in conn.execute(
        "SELECT selection_id FROM selection_devices WHERE device_id = ?", (old_device_id,)
    )]
    for selection_id in selection_ids:
        conn.execute(
            "INSERT OR IGNORE INTO selection_devices (selection_id, device_id) VALUES (?, ?)",
            (selection_id, new_device_id),
        )
    conn.execute("DELETE FROM selection_devices WHERE device_id = ?", (old_device_id,))
    # Basket items staged for the old device are staged for the new one, the
    # same way. Left to the cascade below, an item staged only for the old
    # device would keep no link: the basket can't show it, send it or clear it.
    conn.execute(
        "INSERT OR IGNORE INTO basket_item_devices (basket_item_id, device_id) "
        "SELECT basket_item_id, ? FROM basket_item_devices WHERE device_id = ?",
        (new_device_id, old_device_id),
    )
    conn.execute("DELETE FROM basket_item_devices WHERE device_id = ?", (old_device_id,))

    # Playlists made on the old device become the new one's: same rows (so
    # their selections, sharing and mirrors stay), keyed on the new id.
    # The key is "<device id>:<path>" (playlist_sync.device_playlist_id).
    old_prefix = f"{old_device_id}:"
    conn.execute(
        "UPDATE playlists SET source_playlist_id = ? || substr(source_playlist_id, ?) "
        "WHERE source_provider = 'device' AND substr(source_playlist_id, 1, ?) = ?",
        (f"{new_device_id}:", len(old_prefix) + 1, len(old_prefix), old_prefix),
    )

    # Cascades cleanup of anything left tied to old_device_id (its own
    # device_track_state rows -- the source rows the INSERT OR REPLACE
    # above read from, never touched directly -- plus device_unknown_tracks
    # and device_pins, neither of which has anywhere meaningful to move to).
    conn.execute("DELETE FROM devices WHERE id = ?", (old_device_id,))
    # NOT cascaded, because it is a JSON column rather than a join table --
    # and remapped rather than pruned, for the same reason selection_devices
    # above is moved rather than dropped: the replacement device stands in
    # for the old one, so a surface that used to send there still should.
    remap_device_in_last_destinations(conn, old_device_id, new_device_id, commit=False)
    conn.commit()

    recompute_device_state(conn, new_device_id)

    return {"old_device_name": old["name"], "tracks": track_count, "selections": len(selection_ids)}


def device_playlist_ids(conn: sqlite3.Connection, device_id: int) -> set[int]:
    return {r[0] for r in conn.execute(_DEVICE_PLAYLIST_IDS_SQL, (device_id,))}


# How far a file's duration may be from the library track's for a match by
# tags: tags agree across encodings, lengths differ by a frame or two.
TAG_MATCH_DURATION_S = 2.0


def _match_by_tags(conn: sqlite3.Connection, entries: list[dict], taken: set[int],
                   only: set[int] | None = None) -> dict[str, int]:
    """For files whose path matched nothing: the library track each one is,
    by its tags. A match needs the same normalised artist (the track's
    artist or album artist), album and title, and a duration within
    TAG_MATCH_DURATION_S of the track's. A file with no duration, a
    track with none, or tags that fit more than one track give no match:
    a wrong match would let the server count a song as on the device when
    it isn't. A track already matched (`taken`) or claimed by an earlier
    file is not matched again. With `only`, a file matches only a track in
    it (the rest of the library still counts towards "fits more than one
    track"). Returns {path: track_id}."""
    wanted: dict[tuple[str, str, str], list[dict]] = {}
    for e in entries:
        key = (normalize(e["artist"]), normalize(e["album"]), normalize(e["title"]))
        if all(key) and e.get("duration") is not None:
            wanted.setdefault(key, []).append(e)
    if not wanted:
        return {}
    by_key: dict[tuple, list] = {}
    for row in conn.execute(
            "SELECT id, artist, album_artist, album, title, duration FROM tracks WHERE deleted_at IS NULL"):
        album, title = normalize(row["album"] or ""), normalize(row["title"] or "")
        for artist in {normalize(row["artist"] or ""), normalize(row["album_artist"] or "")}:
            if (artist, album, title) in wanted:
                by_key.setdefault((artist, album, title), []).append(row)
    out: dict[str, int] = {}
    for key, files in wanted.items():
        for e in files:
            fits = [r for r in by_key.get(key, [])
                    if r["id"] not in taken and r["duration"] is not None
                    and abs(r["duration"] - e["duration"]) <= TAG_MATCH_DURATION_S]
            if len({r["id"] for r in fits}) == 1 and (only is None or fits[0]["id"] in only):
                out[e["path"]] = fits[0]["id"]
                taken.add(fits[0]["id"])
    return out


def record_device_manifest(conn: sqlite3.Connection, device_id: int, paths: list,
                           tagged: list[dict] | None = None) -> dict:
    """#63 recovery path: a re-paired device uploads the relative paths it
    already holds; match them against the (non-deleted) library and mark the
    matched tracks 'downloaded' so they aren't re-fetched after a server-DB
    loss. Returns {"matched": n, "unmatched": n} — unmatched = paths not in the
    library (content the server doesn't know about), also stored on the device
    row for the web UI to surface. Idempotent (re-uploading is safe).

    Ordering is the CLIENT's responsibility (the enrollment wizard, #162): this
    only helps if source_of_truth='device' (#155) is already set — otherwise the
    next recompute prunes the tracks it just marked 'downloaded'. This function
    is deliberately agnostic to that; it assumes the caller sequenced it.

    Contract: `paths` are the wire/on-disk paths the device actually downloaded
    — i.e. device_path() form (Artiste/Album/[CDn-]NN - Titre.ext, transcoded
    extension included), NOT the catalog's tracks.relative_path. get_changes
    only ever hands the device a device_path(), so a reinstalled device walking its
    own SAF folder can produce nothing else; matching against relative_path (the
    source layout — disc subfolders, "(year)" suffixes) would match ~nothing,
    and never for a transcoding device (.mp3 on disk vs .flac source). So we
    rebuild each live track's device_path() with THIS device's transcode_format
    and match on that. Duplicate paths are de-duplicated, so the returned counts
    reflect distinct paths."""
    seen_paths = list(dict.fromkeys(paths))  # dedup, preserve order
    by_device_path = {p: row["id"] for p, row in device_path_index(conn, device_id).items()}
    # The path the device reported is the file it holds: recorded as
    # delivered_path, so a later deletion names it.
    matched: list[tuple[int, str]] = [
        (by_device_path[p], p) for p in seen_paths if p in by_device_path]
    # A file whose path matched nothing can still be a library track the
    # person copied by hand under their own layout: matched by its tags
    # (`tagged`, [{path, artist, album, title, duration}]), it counts as on
    # the device at its own path, so it isn't downloaded again. The path
    # stays the file's: a delivered track is always named by delivered_path.
    # Nor a track the device already holds elsewhere: its delivered_path
    # names that file, and moving it would point a deletion at this one.
    taken = {track_id for track_id, _path in matched} | {r["track_id"] for r in conn.execute(
        "SELECT track_id FROM device_track_state WHERE device_id = ? AND status = 'downloaded'", (device_id,))}
    unmatched_set = {p for p in seen_paths if p not in by_device_path}
    by_tags = _match_by_tags(conn, [e for e in tagged or [] if e["path"] in unmatched_set], taken)
    matched += [(track_id, path) for path, track_id in by_tags.items()]
    matched_track_ids = [track_id for track_id, _path in matched]
    # Every file the manifest matches, by its path or its tags, is the
    # person's own (own_file): it was on the device before this pairing, and
    # a path where Trobar would put a track doesn't say Trobar put it there.
    # It is never named in a deletion, whatever the device's source of truth
    # later is. A track Trobar has delivered to this device (its row names a
    # delivered file or is downloaded, and isn't the person's) stays Trobar's: a manifest sent
    # again, or after a lost ack, doesn't make it the person's.
    for track_id, path in matched:
        conn.execute(
            "INSERT INTO device_track_state (device_id, track_id, status, delivered_path, own_file) "
            "VALUES (?, ?, 'downloaded', ?, 1) "
            "ON CONFLICT(device_id, track_id) DO UPDATE SET "
            "own_file=CASE WHEN device_track_state.own_file = 0 AND (device_track_state.delivered_path "
            "IS NOT NULL OR device_track_state.status = 'downloaded') THEN 0 ELSE 1 END, "
            # Queued for this device: a selection covers it.
            "own_coverage=CASE WHEN device_track_state.status = 'pending' THEN 1 "
            "ELSE device_track_state.own_coverage END, "
            "status='downloaded', delivered_path=excluded.delivered_path, "
            "updated_at=datetime('now')",
            (device_id, track_id, path),
        )
    # #161: persist the unmatched device paths as reviewable "device extras",
    # not just a count — so the owner can see WHAT they are and adopt them.
    unmatched_paths = [p for p in seen_paths if p not in by_device_path and p not in by_tags]
    _record_device_unknown_tracks(conn, device_id, unmatched_paths)
    conn.commit()
    result = {"matched": len(matched_track_ids), "unmatched": len(unmatched_paths)}
    if tagged:
        result["by_tags"] = len(by_tags)
    return result


def record_held_wanted(conn: sqlite3.Connection, device_id: int, paths: list,
                       tagged: list[dict]) -> dict:
    """Files a device holds that Trobar didn't put there, reported before it
    downloads: one that is a track the device is about to download (status
    'pending'), by its path or by its tags (_match_by_tags), becomes
    'downloaded' at its own path, so the track isn't downloaded a second
    time beside it.

    Unlike record_device_manifest, this matches nothing else: a track the
    device doesn't want stays as it is, so a device whose source of truth is
    the server isn't told to delete a file it was never sent. It leaves the
    device's unknown tracks and source of truth alone too. Tags must fit one
    library track the device doesn't already hold: a twin it holds (same
    tags and length, `downloaded`) is accounted for, so the one left, if
    wanted, is matched. Every file it
    matches is the person's own (own_file), so it is never named in a
    deletion. Returns {"matched": n, "paths": [the files matched]}."""
    wanted = {r["track_id"] for r in conn.execute(
        "SELECT dts.track_id FROM device_track_state dts JOIN tracks t ON t.id = dts.track_id "
        "WHERE dts.device_id = ? AND dts.status = 'pending' AND t.deleted_at IS NULL", (device_id,))}
    if not wanted:
        return {"matched": 0, "paths": []}
    index = device_path_index(conn, device_id)
    taken = {r["track_id"] for r in conn.execute(
        "SELECT track_id FROM device_track_state WHERE device_id = ? AND status = 'downloaded'", (device_id,))}
    # A file Trobar itself delivered to this device is its own old copy, not
    # the person's: after a format switch the track is pending under a new
    # name, and its old file (still its delivered_path) must not be taken
    # for it, or the device would never get the new file.
    delivered = {r["delivered_path"] for r in conn.execute(
        "SELECT delivered_path FROM device_track_state WHERE device_id = ? AND delivered_path IS NOT NULL "
        "AND own_file = 0", (device_id,))}
    # Nor is a file matched here before (own_file) once the device wants its
    # track in another format: Trobar's version goes beside it, and names it
    # as the one it `replaces`, so the device offers it for deletion. In the
    # format the device wants, it still counts.
    fmt = conn.execute("SELECT transcode_format FROM devices WHERE id = ?", (device_id,)).fetchone()[0]
    for row in conn.execute(
            "SELECT t.artist, t.album_artist, t.album, t.title, t.track_no, t.disc_no, t.disc_total, "
            "t.relative_path, t.lossless, dts.delivered_path "
            "FROM device_track_state dts JOIN tracks t ON t.id = dts.track_id "
            "WHERE dts.device_id = ? AND dts.status = 'pending' AND dts.own_file = 1 "
            "AND dts.delivered_path IS NOT NULL", (device_id,)):
        if _source_ext(row["delivered_path"]).lower() != _source_ext(device_path(row, fmt)).lower():
            delivered.add(row["delivered_path"])
    paths = [p for p in paths if isinstance(p, str) and p not in delivered]
    matched: dict[str, int] = {}
    for path in dict.fromkeys(paths):
        row = index.get(path)
        if row is not None and row["id"] in wanted and row["id"] not in taken:
            matched[path] = row["id"]
            taken.add(row["id"])
    listed = set(paths)
    rest = [e for e in tagged if e["path"] not in matched and e["path"] in listed]
    matched.update(_match_by_tags(conn, rest, taken, only=wanted))
    for path, track_id in matched.items():
        conn.execute(
            "UPDATE device_track_state SET status = 'downloaded', delivered_path = ?, own_file = 1, "
            "own_coverage = 1, updated_at = datetime('now') WHERE device_id = ? AND track_id = ?",
            (path, device_id, track_id))
    conn.commit()
    return {"matched": len(matched), "paths": sorted(matched)}


def device_path_index(conn: sqlite3.Connection, device_id: int) -> dict[str, sqlite3.Row]:
    """Every live library track keyed by its device_path() on this device
    (its transcode_format applied): the form get_changes emits, so a path the
    device reports from its own storage matches exactly, extension and all.
    Rows carry id, artist, album_artist, album, title, track_no, disc_no,
    relative_path, lossless.

    Each track is there under its legacy_device_path() and cd1_device_path()
    too: a device's files from before the album-artist layout, or from
    before disc 1 lost its prefix, keep their names, and a manifest or a
    card playlist names them so. Where an older name is also another
    track's current name, the current one wins.

    A track in a lossy format transcoded since (_LOSSY_TRANSCODED_EXTS: an
    Opus file a device set to MP3 was sent as .opus before) is there under
    its untranscoded names as well, below every other name: such a device
    still holds those files."""
    fmt_row = conn.execute(
        "SELECT transcode_format FROM devices WHERE id = ?", (device_id,)).fetchone()
    fmt = fmt_row["transcode_format"] if fmt_row is not None else None
    rows = conn.execute(
        "SELECT id, artist, album_artist, album, title, track_no, disc_no, disc_total, relative_path, lossless "
        "FROM tracks WHERE deleted_at IS NULL"
    ).fetchall()
    index = {}
    for row in rows:
        if _source_ext(row["relative_path"]).lower() in _LOSSY_TRANSCODED_EXTS:
            index[legacy_device_path(row, None)] = row
            index[cd1_device_path(row, None)] = row
            index[device_path(row, None)] = row
    index.update({legacy_device_path(row, fmt): row for row in rows})
    index.update({cd1_device_path(row, fmt): row for row in rows})
    index.update({device_path(row, fmt): row for row in rows})
    return index


def resolve_card_entry(entry: str, playlist_path: str, index: dict) -> str | None:
    """The device_path() an entry of a playlist found on the device names,
    or None. `playlist_path` is the playlist file's own path, relative to the
    device's sync root; `index` is device_path_index(). Every device_path()
    is exactly artist/album/file, so:
    - an entry with at least three segments matches by its last three. That
      covers entries relative to the sync root (`Artist/Album/x.flac`), to
      the playlist's folder (`../Artist/Album/x.flac`), and absolute ones
      from the player's own mount (`/mnt/sdcard/Artist/Album/x.flac`);
    - a shorter one is resolved against the playlist's folder: a playlist
      saved in an album folder listing bare file names, or in an artist
      folder listing `Album/x.flac`.
    Backslashes count as separators (Windows-made playlists)."""
    raw = entry.strip().replace("\\", "/")
    parts = [p for p in raw.split("/") if p and p != "."]
    if len(parts) >= 3:
        tail = "/".join(parts[-3:])
        return tail if tail in index else None
    if not parts or raw.startswith("/"):
        return None
    beside = posixpath.normpath(posixpath.join(posixpath.dirname(playlist_path), *parts))
    return beside if beside in index else None


def add_device_unknown_tracks(conn: sqlite3.Connection, device_id: int, paths: list) -> None:
    """Adds paths to this device's unknown tracks without dropping the ones
    already there (unlike _record_device_unknown_tracks, which replaces the
    set from a full manifest), then refreshes the count. Used for playlist
    entries on the device that match no library track. Does not commit."""
    for path in dict.fromkeys(paths):
        artist, album, title = _parse_device_path(path)
        conn.execute(
            "INSERT INTO device_unknown_tracks (device_id, path, artist, album, title) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(device_id, path) DO NOTHING",
            (device_id, path, artist, album, title),
        )
    _refresh_unknown_track_count(conn, device_id)


def device_playlist_filenames(conn: sqlite3.Connection, device_id: int) -> set[str]:
    """The playlist files Trobar itself writes to this device's sync root,
    in either format: which one a client got depends on what it said it
    writes, so both are Trobar's."""
    row = conn.execute("SELECT transcode_format FROM devices WHERE id = ?", (device_id,)).fetchone()
    fmt = row["transcode_format"] if row else None
    return ({p["filename"] for p in _device_playlists(conn, device_id, fmt)}
            | {p["filename"] for p in _device_playlists(conn, device_id, fmt, player_profiles.WRITABLE_ALL)})


def _parse_device_path(path: str) -> tuple[str | None, str | None, str | None]:
    """#161: best-effort (artist, album, title) from a _device_path
    (Artiste/Album/[CDn-]NN - Titre.ext), for displaying an unknown track in the
    web UI. Any field may be None when the shape doesn't fit — the raw path is
    always kept alongside, so a bad parse just means less-pretty display."""
    parts = path.split("/")
    if len(parts) < 3:
        return (None, None, None)
    stem = parts[-1].rsplit(".", 1)[0] if "." in parts[-1] else parts[-1]
    m = re.match(r"^(?:CD\d+-)?\d+ - (.+)$", stem)  # drop a leading [CDn-]NN - prefix
    title = m.group(1) if m else stem
    return (parts[0] or None, parts[-2] or None, title or None)


def _record_device_unknown_tracks(conn: sqlite3.Connection, device_id: int,
                                  unmatched_paths: list) -> None:
    """#161: replace this device's unknown set with the current unmatched paths,
    preserving the `adopted` flag on paths that persist; paths that now match (or
    left the device) are dropped. Then refresh devices.unknown_track_count to the
    NON-adopted count — an adopted extra is acknowledged and no longer flagged."""
    keep = list(dict.fromkeys(unmatched_paths))  # dedup, preserve order
    if keep:
        placeholders = ",".join("?" * len(keep))
        conn.execute(
            f"DELETE FROM device_unknown_tracks WHERE device_id = ? AND path NOT IN ({placeholders})",
            (device_id, *keep),
        )
    else:
        conn.execute("DELETE FROM device_unknown_tracks WHERE device_id = ?", (device_id,))
    for path in keep:
        artist, album, title = _parse_device_path(path)
        conn.execute(
            "INSERT INTO device_unknown_tracks (device_id, path, artist, album, title) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(device_id, path) DO NOTHING",
            (device_id, path, artist, album, title),
        )
    _refresh_unknown_track_count(conn, device_id)


def only_unknown_track(conn: sqlite3.Connection, device_id: int) -> str | None:
    """The path of the device's one file to review, so its card can name it;
    None when there are none or several, which the review lists."""
    rows = conn.execute(
        "SELECT path FROM device_unknown_tracks WHERE device_id = ? AND adopted = 0 LIMIT 2",
        (device_id,)).fetchall()
    return rows[0]["path"] if len(rows) == 1 else None


def _refresh_unknown_track_count(conn: sqlite3.Connection, device_id: int) -> int:
    """Set devices.unknown_track_count to the count of NON-adopted unknowns (the
    ones still flagged for review). Returns that count."""
    count = conn.execute(
        "SELECT COUNT(*) FROM device_unknown_tracks WHERE device_id = ? AND adopted = 0",
        (device_id,),
    ).fetchone()[0]
    conn.execute(
        "UPDATE devices SET unknown_track_count = ? WHERE id = ?", (count, device_id))
    return count


def list_device_unknown_tracks(conn: sqlite3.Connection, device_id: int) -> list:
    """#161: the device's unknown extras for the web review list — un-adopted
    first, then by parsed artist/album/title."""
    rows = conn.execute(
        "SELECT path, artist, album, title, adopted, first_seen_at "
        "FROM device_unknown_tracks WHERE device_id = ? "
        "ORDER BY adopted, artist, album, title, path",
        (device_id,),
    ).fetchall()
    return [{**dict(r), "adopted": bool(r["adopted"])} for r in rows]


def gone_track_count(conn: sqlite3.Connection, device_id: int) -> int:
    """How many tracks this device holds whose files left the library."""
    return conn.execute(
        "SELECT COUNT(*) FROM device_track_state WHERE device_id = ? AND status = 'gone'",
        (device_id,),
    ).fetchone()[0]


def list_device_gone_tracks(conn: sqlite3.Connection, device_id: int) -> list:
    """The tracks this device holds whose files left the library, named as
    they are on the device (the names `gone` gives it), for the web's
    read-only list. The device decides what becomes of them."""
    fmt = conn.execute("SELECT transcode_format FROM devices WHERE id = ?", (device_id,)).fetchone()[0]
    rows = conn.execute(
        "SELECT t.id, t.artist, t.album_artist, t.album, t.title, t.track_no, t.disc_no, t.disc_total, "
        "t.relative_path, t.lossless, dts.status, dts.delivered_path "
        "FROM device_track_state dts JOIN tracks t ON t.id = dts.track_id "
        "WHERE dts.device_id = ? AND dts.status = 'gone'",
        (device_id,),
    ).fetchall()
    return sorted(({"track_id": r["id"], "path": on_device_path(r, fmt)} for r in rows),
                  key=lambda r: (r["path"].casefold(), r["track_id"]))


def set_device_unknown_adopted(conn: sqlite3.Connection, device_id: int,
                               paths: list, adopted: bool) -> int:
    """#161: mark the given device paths adopted (acknowledged as device-owned
    extras the server records but never manages) or un-adopted, then refresh the
    flagged count. Returns the resulting unknown_track_count (non-adopted)."""
    seen = list(dict.fromkeys(paths))
    if seen:
        placeholders = ",".join("?" * len(seen))
        conn.execute(
            f"UPDATE device_unknown_tracks SET adopted = ? "
            f"WHERE device_id = ? AND path IN ({placeholders})",
            (1 if adopted else 0, device_id, *seen),
        )
    count = _refresh_unknown_track_count(conn, device_id)
    conn.commit()
    return count


# the marker line clients use to tell Trobar-managed playlist
# files from ones the user put on the card themselves (only marked files are
# ever deleted when a playlist unassigns).
M3U_MARKER = "# Generated by Trobar"


def _device_playlists(conn: sqlite3.Connection, device_id: int,
                      transcode_format: str | None, writable: frozenset[str] = frozenset()) -> list[dict]:
    return [p for _, p in _device_playlists_by_id(conn, device_id, transcode_format, writable)]


def _device_playlists_by_id(conn: sqlite3.Connection, device_id: int,
                            transcode_format: str | None,
                            writable: frozenset[str] = frozenset()) -> list[tuple[int, dict]]:
    """one.m3u8 per playlist selection assigned to this device, each with
    its playlist id:
    same name, playlist order, only tracks that are (or will be after this
    sync) actually on the device, paths as the device knows them (transcoded
    extension included). Empty playlists (no local matches on this device)
    are omitted, which also stale-deletes their file client-side."""
    out: list[tuple[int, dict]] = []
    used_names: set[str] = set()
    # A player profile's format goes only to a client that says it writes
    # it (`writable`): an older client keys on the marker line the profile's
    # format doesn't carry, so it would keep the first version of each file
    # as the person's own and never remove it. Every other client gets the
    # standard format, whatever the device's setting.
    stored = conn.execute("SELECT player_profile FROM devices WHERE id = ?", (device_id,)).fetchone()
    key = stored["player_profile"] if stored else None
    profile = player_profiles.profile_for(key) if key in writable else None
    playlists = conn.execute(
        "SELECT DISTINCT p.id, p.title FROM selections s "
        "JOIN selection_devices sd ON sd.selection_id = s.id "
        "JOIN playlists p ON p.id = CAST(s.target AS INTEGER) "
        "WHERE s.type = 'playlist' AND sd.device_id = ? ORDER BY p.title",
        (device_id,),
    ).fetchall()
    for pl in playlists:
        entries = conn.execute(
            "SELECT t.id, t.artist, t.album_artist, t.album, t.title, t.track_no, t.disc_no, t.disc_total, "
            "t.relative_path, t.lossless, t.duration, dts.status, dts.delivered_path "
            "FROM playlist_tracks pt "
            "JOIN tracks t ON t.id = pt.matched_track_id "
            "JOIN device_track_state dts ON dts.track_id = t.id AND dts.device_id = ? "
            "WHERE pt.playlist_id = ? AND t.deleted_at IS NULL "
            "AND dts.status IN ('pending', 'downloaded') "
            "ORDER BY pt.position",
            (device_id, pl["id"]),
        ).fetchall()
        if not entries:
            continue
        segment = fs_segment(pl["title"])
        if profile is not None:
            # The player's own format carries no marker: the clients keep
            # their own record of the files Trobar wrote.
            filename = player_profiles.playlist_file(profile, segment)
            if filename in used_names:  # two titles sanitising to the same name
                filename = player_profiles.playlist_file(profile, f"{segment} ({pl['id']})")
            content = player_profiles.playlist_content(
                profile, [on_device_path(row, transcode_format) for row in entries])
        else:
            lines = ["#EXTM3U", M3U_MARKER, f"#PLAYLIST:{pl['title']}"]
            for row in entries:
                duration = int(row["duration"]) if row["duration"] else -1
                lines.append(f"#EXTINF:{duration},{row['artist']} - {row['title']}")
                lines.append(on_device_path(row, transcode_format))
            filename = f"{segment}.m3u8"
            if filename in used_names:  # two titles sanitising to the same name
                filename = f"{segment} ({pl['id']}).m3u8"
            content = "\n".join(lines) + "\n"
        used_names.add(filename)
        out.append((pl["id"], {"name": pl["title"], "filename": filename, "content": content}))
    return out


# The most album covers a device is offered (trobar-garmin#54): what a watch
# was measured to hold.
COVER_ALBUMS_MAX = 60


def cover_albums(conn: sqlite3.Connection, device_id: int) -> list[dict]:
    """The albums of the tracks on (or coming to) this device, for their
    covers: {"key", "track_ids", "track_id"}, at most COVER_ALBUMS_MAX.
    Albums with a track in one of the device's playlists come first, in the
    playlists' title order, then the rest by their most recent sync. `key`
    is stable and short (the album artist, else the artist, and the album),
    `track_ids` the device's tracks in it, so a device that never stored
    which album a track belongs to learns it here; `track_id` is the one the
    cover is fetched by."""
    rows = conn.execute(
        "SELECT t.id, COALESCE(NULLIF(t.album_artist, ''), t.artist) AS artist, t.album, "
        "dts.updated_at FROM device_track_state dts JOIN tracks t ON t.id = dts.track_id "
        "WHERE dts.device_id = ? AND dts.status IN ('pending', 'downloaded') "
        "AND t.deleted_at IS NULL AND COALESCE(t.album, '') != '' ORDER BY t.id",
        (device_id,)).fetchall()
    in_playlists = [r["id"] for r in conn.execute(
        "SELECT pt.matched_track_id AS id FROM selections s "
        "JOIN selection_devices sd ON sd.selection_id = s.id "
        "JOIN playlists p ON p.id = CAST(s.target AS INTEGER) "
        "JOIN playlist_tracks pt ON pt.playlist_id = p.id "
        "WHERE s.type = 'playlist' AND sd.device_id = ? AND pt.matched_track_id IS NOT NULL "
        "ORDER BY p.title, pt.position", (device_id,))]
    albums: dict[str, dict] = {}
    for r in rows:
        key = hashlib.sha256(f"{r['artist'] or ''}\x1f{r['album']}".encode("utf-8")).hexdigest()[:16]
        album = albums.setdefault(key, {"key": key, "track_ids": [], "track_id": r["id"], "latest": ""})
        album["track_ids"].append(r["id"])
        album["latest"] = max(str(album["latest"]), str(r["updated_at"] or ""))
    by_track = {tid: a["key"] for a in albums.values() for tid in a["track_ids"]}
    order: list[str] = []
    for tid in in_playlists:
        album_key = by_track.get(tid)
        if album_key is not None and album_key not in order:
            order.append(album_key)
    rest = sorted((a for a in albums.values() if a["key"] not in order),
                  key=lambda a: (a["latest"], a["key"]), reverse=True)
    order += [a["key"] for a in rest]
    return [{k: albums[key][k] for k in ("key", "track_ids", "track_id")}
            for key in order[:COVER_ALBUMS_MAX]]


def get_changes(conn: sqlite3.Connection, device_id: int,
                writable_profiles: frozenset[str] = frozenset()) -> dict:
    # on a device with transcode_format set, every expected
    # on-device path below carries the target extension for lossless
    # sources — the missing-file spot check, deletes and dedup all key off
    # these server-computed names, so the transcoded reality on the card
    # never drifts from the server's bookkeeping.
    device = conn.execute(
        "SELECT transcode_format, play_playlist_id FROM devices WHERE id = ?", (device_id,)
    ).fetchone()
    fmt = device["transcode_format"]
    # A pending track the device already holds under another name (a format
    # switch, or Opus now sent as MP3) names that file as `replaces`: once the
    # new file is written, the old one is no longer Trobar's, and the client
    # offers it for deletion, never deleting it unasked. The ack of the new
    # file records its name, so `replaces` is gone from the next answer.
    to_download = []
    # Every file Trobar itself put on this device, for whichever track: after
    # a retag two tracks can swap names, and each then goes where the other is.
    # Without case, as for `replaces` below.
    ours = {r["delivered_path"].casefold() for r in conn.execute(
        "SELECT delivered_path FROM device_track_state WHERE device_id = ? AND delivered_path IS NOT NULL "
        "AND own_file = 0", (device_id,))}
    for row in conn.execute(
        "SELECT t.id, t.artist, t.album_artist, t.album, t.title, t.track_no, t.disc_no, t.disc_total, "
        "t.relative_path, t.lossless, t.size, dts.delivered_path "
        "FROM device_track_state dts JOIN tracks t ON t.id = dts.track_id "
        "WHERE dts.device_id = ? AND dts.status = 'pending'",
        (device_id,),
    ):
        item = {"track_id": row["id"], "relative_path": device_path(row, fmt), "size": row["size"],
                "transcode": wants_transcode(row, fmt)}
        # Whether the file at that path, if there is one, is known to be
        # Trobar's own: it delivered this track or another there before. When
        # it isn't, a client that finds a file there leaves it, instead of
        # writing over one the person may have copied themselves.
        item["delivered_here"] = item["relative_path"].casefold() in ours
        # Compared without case: on a card's FAT storage a name that differs
        # only by case (a retag that changed a title's case, then the track
        # queued again) is the very file the client is about to write, and
        # offering it for deletion would offer the new copy.
        if row["delivered_path"] and row["delivered_path"].casefold() != item["relative_path"].casefold():
            item["replaces"] = row["delivered_path"]
        to_download.append(item)
    # A deletion names the file as it was delivered, when that's recorded:
    # after a format change, a retag or the album-artist layout the computed
    # name is a file the device never received. A removed row without one
    # was either never delivered or delivered under the legacy layout, so
    # that name is the one to give.
    to_delete = [
        {"track_id": row["id"], "relative_path": row["delivered_path"] or legacy_device_path(row, fmt)}
        for row in conn.execute(
            "SELECT t.id, t.artist, t.album, t.title, t.track_no, t.disc_no, t.disc_total, t.relative_path, t.lossless, "
            "dts.delivered_path "
            "FROM device_track_state dts JOIN tracks t ON t.id = dts.track_id "
            "WHERE dts.device_id = ? AND dts.status = 'removed'",
            (device_id,),
        )
    ]
    # Everything the server currently believes is already on-device. Not
    # acted on here — the client uses this purely to spot-check that each
    # file still actually exists locally before trusting this
    # bookkeeping, since nothing else here ever verifies that. A 'gone' track
    # (its file left the library while the device holds it) is listed here
    # too, so a client that doesn't know `gone` keeps the file and doesn't
    # take it for a stray one; `gone` names it for those that do.
    held = conn.execute(
        "SELECT t.id, t.artist, t.album_artist, t.album, t.title, t.track_no, t.disc_no, t.disc_total, "
        "t.relative_path, t.lossless, t.size, dts.status, dts.delivered_path, "
        "dts.own_file = 1 AND dts.own_coverage = 2 AS unselected "
        "FROM device_track_state dts JOIN tracks t ON t.id = dts.track_id "
        "WHERE dts.device_id = ? AND dts.status IN ('downloaded', 'gone')",
        (device_id,),
    ).fetchall()
    # `album` and `album_artist` name the album as the library does: a
    # folder name can't (a « : » in a title is a « - » on the device). The
    # artist is the track's own when it has no album artist, as for its folder.
    downloaded = [{"track_id": row["id"], "relative_path": on_device_path(row, fmt), "size": row["size"],
                   "album": row["album"], "album_artist": row["album_artist"] or row["artist"]}
                  for row in held]
    gone = [{"track_id": row["id"], "relative_path": on_device_path(row, fmt)}
            for row in held if row["status"] == "gone"]
    # The person's own files a selection covered and none does now: the
    # device asks whether to keep them. In `downloaded` too, so a client
    # that doesn't know `unselected` keeps them.
    unselected = [{"track_id": row["id"], "relative_path": on_device_path(row, fmt)}
                  for row in held if row["status"] == "downloaded" and row["unselected"]]
    playlists = _device_playlists_by_id(conn, device_id, fmt, writable_profiles)
    # The Play choice as the filename of one of `playlists`, or None for
    # Everything: also None when that playlist has no file on this device
    # (none of its tracks are here), since there is nothing to play.
    play_playlist = next((p["filename"] for pid, p in playlists if pid == device["play_playlist_id"]), None)
    return {"to_download": to_download, "to_delete": to_delete, "downloaded": downloaded, "gone": gone,
            "unselected": unselected,
            "playlists": [p for _, p in playlists], "play_playlist": play_playlist,
            # The format the flags/names above were computed with — clients
            # must transcode to exactly this, not to a device-info value
            # fetched at some other moment (a mid-session format change made
            # a desktop client encode at the old bitrate; found live).
            "transcode_format": fmt}


def ack(conn: sqlite3.Connection, device_id: int, track_id: int, status: str,
        bytes_on_device: int | None = None) -> bool:
    """Records a device's report that it downloaded or removed a track.
    Conditional on the row still being in the state the device was told
    about: a recompute between the device's /changes and its ack (a track
    re-selected while it was being deleted, or deselected while it was
    downloading) wins, and the next /changes tells the device again.
    Returns whether the ack applied; a stale one is logged and ignored."""
    cur = None
    if status == "downloaded":
        # bytes_on_device is what actually landed on the device — on a
        # transcoding device that's the MP3's size, not the original's.
        # Clients that don't report it leave NULL; usage math then falls back
        # to tracks.size. delivered_path is the file it landed as, so a later
        # deletion names that file even after a format change or a retag.
        row = conn.execute(
            "SELECT t.artist, t.album_artist, t.album, t.title, t.track_no, t.disc_no, t.disc_total, t.relative_path, "
            "t.lossless, d.transcode_format FROM tracks t, devices d WHERE t.id = ? AND d.id = ?",
            (track_id, device_id),
        ).fetchone()
        delivered = device_path(row, row["transcode_format"]) if row is not None else None
        # A row already downloaded keeps the name it has: an ack repeated for
        # it is not a new file.
        cur = conn.execute(
            "UPDATE device_track_state SET status='downloaded', bytes_on_device=?, "
            "own_file=CASE WHEN status = 'downloaded' THEN own_file ELSE 0 END, "
            "own_coverage=CASE WHEN status = 'downloaded' THEN own_coverage ELSE 0 END, "
            "delivered_path=CASE WHEN status = 'downloaded' AND delivered_path IS NOT NULL "
            "THEN delivered_path ELSE ? END, updated_at=datetime('now') "
            "WHERE device_id=? AND track_id=? AND status IN ('pending', 'downloaded')",
            (bytes_on_device, delivered, device_id, track_id),
        )
    elif status == "removed":
        # Also the device's own Delete of a 'gone' track, or of a file of the
        # person's no selection covers any more.
        cur = conn.execute(
            "DELETE FROM device_track_state WHERE device_id=? AND track_id=? AND (status IN ('removed', 'gone') "
            f"OR {_UNSELECTED})",
            (device_id, track_id),
        )
    applied = cur is not None and cur.rowcount > 0
    if applied:
        # The device confirmed a copy or a deletion: its card's last-sync
        # time (sync_status) moves. A stale ack confirmed nothing.
        conn.execute("UPDATE devices SET last_ack_at = datetime('now') WHERE id = ?", (device_id,))
    conn.commit()
    if not applied:
        _log.info("ignored a stale %r ack from device %d for track %d", status, device_id, track_id)
        return False
    return True


def keep_gone_tracks(conn: sqlite3.Connection, device_id: int, track_ids: list[int]) -> int:
    """The device keeps its copies of these 'gone' tracks as its own files:
    the server forgets them, so they are never synced or deleted again, and
    the library can let the tracks go once no device holds them. Commits.
    Returns how many were forgotten."""
    if not track_ids:
        return 0
    placeholders = ",".join("?" * len(track_ids))
    cur = conn.execute(
        f"DELETE FROM device_track_state WHERE device_id=? AND status='gone' AND track_id IN ({placeholders})",
        (device_id, *track_ids),
    )
    conn.commit()
    return cur.rowcount


# A row the device asks about: the person's own file, which a selection
# covered and none does now (selection_store.recompute_device_state).
_UNSELECTED = "(status = 'downloaded' AND own_file = 1 AND own_coverage = 2)"


def requeue_downloaded(conn: sqlite3.Connection, device_id: int) -> None:
    """After a format change: every track on the device is to be sent again,
    in the new format. Not a file of the person's the device asks about: no
    selection covers it, so nothing is to be sent for it. Doesn't commit."""
    conn.execute(
        "UPDATE device_track_state SET status='pending', bytes_on_device=NULL, updated_at=datetime('now') "
        f"WHERE device_id=? AND status='downloaded' AND NOT {_UNSELECTED}",
        (device_id,),
    )


def keep_unselected_tracks(conn: sqlite3.Connection, device_id: int, track_ids: list[int]) -> int:
    """The person keeps these files of theirs, which no selection covers any
    more: the server forgets them, so it never asks about them again unless
    a selection covers them anew. A track selected again since the device
    asked is left alone. Commits. Returns how many were forgotten."""
    if not track_ids:
        return 0
    placeholders = ",".join("?" * len(track_ids))
    cur = conn.execute(
        f"DELETE FROM device_track_state WHERE device_id=? AND {_UNSELECTED} AND track_id IN ({placeholders})",
        (device_id, *track_ids),
    )
    conn.commit()
    return cur.rowcount


def resolve_missing_tracks(conn: sqlite3.Connection, device_id: int,
                            redownload_ids: list[int], exclude_ids: list[int]) -> None:
    """the client found tracks the server believes are
    `downloaded` actually missing on disk, and the user (or a standing
    client-side preference) decided what to do about each: re-fetch them, or
    leave them deleted. `excluded` gets the same "untouched while still
    required" treatment as `pending`/`downloaded` in recompute_device_state,
    so it's never silently re-queued — but still cleans up the normal way
    if a later selection change actually drops the requirement.

    A missing file of the person's own that no selection covers any more is
    forgotten either way: nothing wants it, so nothing is fetched."""
    listed = [*redownload_ids, *exclude_ids]
    if listed:
        conn.execute(
            f"DELETE FROM device_track_state WHERE device_id=? AND {_UNSELECTED} "
            f"AND track_id IN ({','.join('?' * len(listed))})",
            (device_id, *listed),
        )
    if redownload_ids:
        placeholders = ",".join("?" * len(redownload_ids))
        # A track whose file left the library can't be fetched again: it is
        # 'gone' (the device says so and offers to forget it), never queued
        # for a download that would only answer 404.
        conn.execute(
            f"UPDATE device_track_state SET status='gone', updated_at=datetime('now') "
            f"WHERE device_id=? AND track_id IN ({placeholders}) "
            f"AND track_id IN (SELECT id FROM tracks WHERE deleted_at IS NOT NULL)",
            (device_id, *redownload_ids),
        )
        conn.execute(
            f"UPDATE device_track_state SET status='pending', updated_at=datetime('now') "
            f"WHERE device_id=? AND track_id IN ({placeholders}) "
            f"AND track_id IN (SELECT id FROM tracks WHERE deleted_at IS NULL)",
            (device_id, *redownload_ids),
        )
    if exclude_ids:
        placeholders = ",".join("?" * len(exclude_ids))
        # Excluding a 'gone' track the device has no copy of is "Forget
        # them": nothing to keep, so the server forgets it.
        conn.execute(
            f"DELETE FROM device_track_state WHERE device_id=? AND status='gone' AND track_id IN ({placeholders})",
            (device_id, *exclude_ids),
        )
        conn.execute(
            f"UPDATE device_track_state SET status='excluded', updated_at=datetime('now') "
            f"WHERE device_id=? AND track_id IN ({placeholders})",
            (device_id, *exclude_ids),
        )
    conn.commit()


_FS_ILLEGAL = re.compile(r'[\\*?"<>|\x00-\x1f]')


def fs_segment(name: str) -> str:
    """Make a tag value safe as one path segment on every filesystem/API a
    client writes to. Android's MediaProvider enforces FAT-style
    naming at the FUSE layer even on ext4-backed internal storage (a ':' in
    an album title made SAF createDirectory fail with EPERM on a real
    album, "Song Machine, Season One: Strange Timez"); DAP SD cards are
    usually exFAT; Windows has the same reserved set. ':' gets the readable
    ' - ' treatment since it's overwhelmingly a subtitle separator in album/
    track titles; the rarer reserved characters just become '_'. FAT also
    forbids trailing dots/spaces in a segment.

    Public (#285): also used by mirror.py for the first, human-readable
    pass on a playlist title before werkzeug.secure_filename() — path
    containment for a second module now depends on this, not just this
    one's own device-`.m3u8` naming, so it stays a shared, deliberately
    stable util rather than a private implementation detail either module
    could quietly change."""
    name = name.replace("/", "-")
    name = name.replace(": ", " - ").replace(":", "-")
    name = _FS_ILLEGAL.sub("_", name)
    name = name.strip().rstrip(".")
    return name or "_"


# extensions we confidently know are lossless. .m4a is deliberately
# absent — it can hold ALAC (lossless) or AAC (lossy) and the extension can't
# tell them apart, so .m4a is always copied as-is rather than risk
# re-encoding an already-lossy file.
_LOSSLESS_EXTS = {"flac", "wav", "aiff", "aif", "ape"}


_TRANSCODE_EXT = {"mp3_320": "mp3", "mp3_256": "mp3", "mp3_192": "mp3", "mp3_128": "mp3"}

# Lossy formats few devices play: on a device set to an MP3 format they are
# transcoded too, at no more than their own bitrate (transcode_bitrate). The
# other lossy formats (MP3, AAC, Vorbis) are copied as they are.
_LOSSY_TRANSCODED_EXTS = {"opus", "mpc", "mp+"}

# The bitrates an MP3 can be encoded at (MPEG-1 layer III, in kbit/s).
_MP3_KBPS = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)


TRANSCODE_FORMATS = frozenset(_TRANSCODE_EXT)


def _source_ext(relative_path: str) -> str:
    # Case preserved: existing devices' expected paths must not change for a
    # file named .FLAC just because this code landed (lowercasing only
    # happens for the lossless-set membership test).
    return relative_path.rsplit(".", 1)[-1] if "." in relative_path else "flac"


def _is_lossless(row) -> bool:
    """Whether a track is lossless: tracks.lossless, which the scan reads
    from the file (ALAC in an .m4a included). Read unconditionally, so a
    query that feeds this without selecting the column fails loudly rather
    than naming an ALAC track's file differently from everywhere else. NULL
    (a library from before the column, until its next scan) falls back to
    the extension."""
    lossless = row["lossless"]
    if lossless is None:
        return _source_ext(row["relative_path"]).lower() in _LOSSLESS_EXTS
    return bool(lossless)


def backfill_delivered_paths(conn: sqlite3.Connection) -> int:
    """Record, for each track a device holds with no delivered_path (it was
    delivered before deliveries recorded one), the name it has on the
    device: legacy_device_path(), the layout every delivery used before
    files were grouped by album artist (disc 1 prefixed CD1-, as it was then). Done once, before the layout can change, so a
    deletion still names the file the device has. Only 'downloaded' rows: a
    'removed' row without a path may never have been delivered at all (see
    recompute_device_state), and delivered_path is the proof that it was.
    Does not commit. Returns how many rows it filled."""
    rows = conn.execute(
        "SELECT dts.device_id, dts.track_id, d.transcode_format, t.artist, t.album_artist, t.album, t.title, "
        "t.track_no, t.disc_no, t.disc_total, t.relative_path, t.lossless "
        "FROM device_track_state dts JOIN tracks t ON t.id = dts.track_id "
        "JOIN devices d ON d.id = dts.device_id "
        "WHERE dts.status = 'downloaded' AND dts.delivered_path IS NULL"
    ).fetchall()
    conn.executemany(
        "UPDATE device_track_state SET delivered_path = ? WHERE device_id = ? AND track_id = ?",
        [(legacy_device_path(r, r["transcode_format"]), r["device_id"], r["track_id"]) for r in rows])
    if rows:
        _log.info("recorded the on-device name of %d track(s) delivered before names were recorded", len(rows))
    return len(rows)


def wants_transcode(row: sqlite3.Row, transcode_format: str | None) -> bool:
    """True when the server should transcode this track rather than copy it:
    the device asks for a format AND the source is lossless, or in a lossy
    format few devices play (_LOSSY_TRANSCODED_EXTS)."""
    return transcode_format in _TRANSCODE_EXT and (
        _is_lossless(row) or _source_ext(row["relative_path"]).lower() in _LOSSY_TRANSCODED_EXTS)


def transcode_kbps(row, transcode_format: str) -> int:
    """The MP3 bitrate, in kbit/s, a track is transcoded at for a device
    with this format: the format's own for a lossless source. A lossy
    source is not given more than it has: the highest MP3 bitrate at or
    below its average bitrate (size over duration; 32 at least), capped at
    the format's. Never above the source's, so the transcode is no bigger
    than the file (autofit's estimate relies on that), except below 32
    kbit/s, the lowest MP3 bitrate: such a file (speech, not music) is
    encoded at 32 and its estimate is short.
    Without a size or duration, the format's. The row carries size,
    duration, relative_path and lossless."""
    device_kbps = int(transcode.BITRATES[transcode_format].rstrip("k"))
    if _is_lossless(row):
        return device_kbps
    size, duration = row["size"], row["duration"]
    if not size or not duration:
        return device_kbps
    source_kbps = size * 8 / duration / 1000
    step = max((k for k in _MP3_KBPS if k <= source_kbps), default=_MP3_KBPS[0])
    return min(step, device_kbps)


def device_path(row: sqlite3.Row, transcode_format: str | None = None) -> str:
    """Wire/on-disk relative path for a device — always AlbumArtist/Album/NN -
    Titre.ext (the album artist, else the track's artist), regardless of the on-disk catalog path's actual folder
    structure (which may have disc subfolders, parenthetical years, etc).

    Public (#239): this is the device-facing path CONTRACT, not an internal
    detail — get_changes, record_device_manifest and main.py's
    /api/device/fingerprints all have to produce byte-identical strings or a
    client can't correlate a fingerprint with the file it wrote. Now that a
    third caller outside this module depends on it, it stays a deliberately
    stable shared util rather than a private helper someone could quietly
    change (same reasoning as fs_segment's promotion in #285).

    A disc after the first is folded into the track number prefix (CD2-01
    instead of just 01): without it, a multi-disc album whose discs both
    start numbering at 1 would silently collide/overwrite on the device
    (found on a real album in testing: a bonus disc and the main disc, both
    tagged with the same plain album name). Disc 1 has one only when its
    tags say the album has several discs (disc_total, _disc1_prefixed), so
    a single-disc album tagged "disc 1" isn't named as one disc of several.
    That needs only this track's own row, so the name never depends on
    which other discs the library holds at the moment it's asked; and
    "01 - " still sorts before "CD2-01 - ", keeping album order on a device
    that sorts by name.

    On a transcoding device lossless sources get the target
    format's extension — the server always names files by what should
    actually be on the device.

    The name for a NEW delivery. A track already on a device keeps the name
    it was delivered under (device_track_state.delivered_path): clients match
    files by path only and can't rename, so every path the server gives for
    a delivered track is that one."""
    return _device_path(row, transcode_format, row["album_artist"] or row["artist"])


def cd1_device_path(row: sqlite3.Row, transcode_format: str | None = None) -> str:
    """device_path() as it was before disc 1 lost its prefix: CD1-01 for a
    track tagged disc 1. What a file delivered then is called."""
    return _device_path(row, transcode_format, row["album_artist"] or row["artist"], cd1=True)


def on_device_path(row: sqlite3.Row, transcode_format: str | None) -> str:
    """The name a track has on a device: the one it was delivered under for
    a 'downloaded' or 'gone' row that recorded it, else the name a new
    delivery gets. A gone track's file is still the one the device received,
    and the device looks for it by that name. The row carries status and
    delivered_path beside the track's columns."""
    if row["status"] in ("downloaded", "gone") and row["delivered_path"]:
        return row["delivered_path"]
    return device_path(row, transcode_format)


def legacy_device_path(row: sqlite3.Row, transcode_format: str | None = None) -> str:
    """device_path() before files were grouped by album artist: the track's
    own artist as the folder. What a file delivered before then is called,
    when no delivered_path recorded it."""
    return _device_path(row, transcode_format, row["artist"], cd1=True)


def _disc1_prefixed(row: sqlite3.Row) -> bool:
    """Whether disc 1 keeps its CD1- prefix: when the album has several
    discs (disc_total above 1), or when its disc total hasn't been read yet
    (NULL, a file scanned before the column existed): that track keeps the
    name it had, until disc_total_backfill reads it. 0, the tags not saying,
    and 1 drop it."""
    return row["disc_total"] is None or row["disc_total"] > 1


def _device_path(row: sqlite3.Row, transcode_format: str | None, folder: str,
                 cd1: bool = False) -> str:
    ext = _source_ext(row["relative_path"])
    # wants_transcode() being True already implies transcode_format is a real
    # key (it checks `transcode_format in _TRANSCODE_EXT`) — the redundant
    # `transcode_format and` just narrows it from str | None for mypy too.
    if transcode_format and wants_transcode(row, transcode_format):
        ext = _TRANSCODE_EXT[transcode_format]
    if row["track_no"] and row["disc_no"] and (row["disc_no"] > 1 or cd1 or _disc1_prefixed(row)):
        prefix = f"CD{row['disc_no']}-{row['track_no']:02d} - "
    elif row["track_no"]:
        prefix = f"{row['track_no']:02d} - "
    else:
        prefix = ""
    artist = fs_segment(folder)
    album = fs_segment(row["album"])
    title = fs_segment(row["title"])
    return f"{artist}/{album}/{prefix}{title}.{ext}"
