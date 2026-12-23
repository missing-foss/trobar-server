#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""#239: server-computed track fingerprints, for clients to store as
provenance ("these files came from Trobar, and here's the identity the
server itself assigned them").

The governing principle, which replaces #175's abandoned client-side half:
**clients never compute fingerprints — the server computes them and ships
them; the client is a dumb store of server-provided identity.** Computing
on-device was always the painful part — Garmin can't do it at all (no
audio-decode/DSP path exists in Monkey C, so a client-fingerprinting design
excluded the watch by construction) and on Android decoding a whole DAP
library is exactly the kind of background CPU burn users notice. None of the
*value* (provenance, recovery) actually needs the client to compute
anything.

Deliberately a separate module from fingerprint.py rather than more
functions inside it, because the two agree on almost nothing:

  * different trigger — fingerprint.py runs post-library-scan; this runs on
    device sync;
  * different selection — fingerprint.py only ever looks at tracks with NO
    isrc tag (`isrc IS NULL AND fingerprint_checked_at IS NULL`), so a
    well-tagged track never gets a fingerprint from it, ever. Provenance
    needs one for every device-synced track regardless of tag quality;
  * different gating — fingerprint.py no-ops entirely without an AcoustID
    API key. This must not, and doesn't: computing a fingerprint is purely
    local (chromaprint via ctypes + an audioread/ffmpeg decode). Only
    AcoustID *lookup* needs the key, and provenance never looks anything up.
    Verified directly, not inferred from the docs.

Folding this into fingerprint.py would have meant either breaking its
"opt-in, blank key = skip" contract or gating provenance behind an API key
it has no use for.

WHY THE SOURCE FINGERPRINT, even for a device holding transcoded audio:
measured directly, chromaprint is deterministic and survives a lossless
re-encode byte-for-byte, but a transcoded copy's fingerprint is NOT the
same string (FLAC vs MP3-320 differ; raw-vector similarity 0.9987, so
they're recognisably the same recording but only under fuzzy comparison).
The recovery flow this feeds compares a client-pushed fingerprint against
files in the server's own *source* filesystem, and wants plain SQL
equality — which SQLite can do and vector similarity is not. So the source
fingerprint is the only form that actually rematches.
"""

import logging
import os
import subprocess
import threading

import acoustid

import db
import jobs
import track_merge

_log = logging.getLogger(__name__)

# How long fpcalc may take to say why it failed: it reads at most the same
# 120 s of audio as the fingerprint did.
_REASON_TIMEOUT = 60


def _fpcalc_fields(stdout: bytes) -> tuple[float | None, str | None]:
    """DURATION and FINGERPRINT from fpcalc's default output, either None
    when missing or unreadable."""
    duration = fingerprint = None
    for line in stdout.decode("ascii", "replace").splitlines():
        key, _, value = line.strip().partition("=")
        if key == "DURATION":
            try:
                duration = float(value)
            except ValueError:
                pass
        elif key == "FINGERPRINT" and value:
            fingerprint = value
    return duration, fingerprint


def _fpcalc_again(path: str) -> tuple[int | None, bytes, str | None]:
    """fpcalc run once more on `path`, which already failed: its exit status
    (None when it couldn't run or didn't finish), its stdout, and its reason,
    the last ERROR line.

    pyacoustid sends fpcalc's stderr to /dev/null and reports only the exit
    status, which can't tell the causes apart: status 2 is a file fpcalc
    can't open, one with no audio stream, or one too short to fingerprint;
    status 3 is a decode error partway through. It also drops stdout, and
    with status 3 that holds a fingerprint of the audio before the damage
    (#847). So fpcalc is asked once more, with the same command, only for
    a file that already failed."""
    command = [os.environ.get(acoustid.FPCALC_ENVVAR, acoustid.FPCALC_COMMAND),
               "-length", str(acoustid.MAX_AUDIO_LENGTH), path]
    try:
        proc = subprocess.run(command, capture_output=True, timeout=_REASON_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None, b"", None
    lines = [line.strip() for line in proc.stderr.decode("utf-8", "replace").splitlines()
             if line.strip()]
    errors = [line for line in lines if line.startswith("ERROR")]
    said = errors or lines
    return proc.returncode, proc.stdout, (said[-1] if said else None)


def _fpcalc_reason(path: str) -> str | None:
    """What fpcalc says when it fails on `path`: its last ERROR line. None
    when it can't say."""
    return _fpcalc_again(path)[2]


# fpcalc's reason when the first audio frame won't decode: it stops at the
# first error and has no audio yet. ffmpeg skips the bad frame and decodes
# the rest, so such a file plays everywhere (#847: measured on a FLAC with
# a bad first frame header; ffmpeg decoded all of it).
_NO_AUDIO_YET = "ERROR: Not enough audio data"

# The format fpcalc reads ffmpeg's decode in: plain PCM, as fpcalc itself
# asks ffmpeg for internally.
_PCM = ("s16le", "44100", "2")


def _probe_duration(path: str) -> float | None:
    """The file's duration from ffprobe, or None. fpcalc reading a pipe
    can't know it and says 0."""
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, timeout=_REASON_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        return float(proc.stdout.decode("ascii", "replace").strip())
    except ValueError:
        return None


def _decoded_fingerprint(path: str) -> tuple[float | None, str] | None:
    """`path` decoded by ffmpeg and fingerprinted by fpcalc from that audio:
    (duration, fingerprint), or None when that gives no fingerprint either.

    For a file whose first frame fpcalc can't decode (_NO_AUDIO_YET). The
    same length is read as fpcalc reads from a file, so the result differs
    from a clean copy's only where the bad frame was (measured: 0.6 % of the
    bits)."""
    length = str(acoustid.MAX_AUDIO_LENGTH)
    fmt, rate, channels = _PCM
    decode = ["ffmpeg", "-nostdin", "-v", "quiet", "-i", path, "-t", length,
              "-f", fmt, "-ar", rate, "-ac", channels, "-"]
    fpcalc = [os.environ.get(acoustid.FPCALC_ENVVAR, acoustid.FPCALC_COMMAND),
              "-length", length, "-format", fmt, "-rate", rate, "-channels", channels, "-"]
    try:
        decoder = subprocess.Popen(decode, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    try:
        try:
            calc = subprocess.Popen(fpcalc, stdin=decoder.stdout, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
        except OSError:
            return None
        if decoder.stdout is not None:
            decoder.stdout.close()  # fpcalc holds the read end now
        try:
            out, _ = calc.communicate(timeout=_REASON_TIMEOUT)
        except subprocess.TimeoutExpired:
            calc.kill()
            calc.communicate()
            return None
    finally:
        decoder.kill()
        decoder.wait()
    if calc.returncode != 0:
        return None
    _duration, fingerprint = _fpcalc_fields(out)
    if not fingerprint:
        return None
    return _probe_duration(path), fingerprint


class _FpcalcFailed(acoustid.FingerprintGenerationError):
    """fpcalc exited with a status and nothing got a fingerprint back:
    pyacoustid's message, with fpcalc's reason (None when it can't say)."""

    def __init__(self, message: str, reason: str | None):
        super().__init__(message)
        self.reason = reason


def _fingerprint_file(path: str, shown: str) -> tuple:
    """(duration, fingerprint, damage) of `path` (logged as `shown`):
    duration and fingerprint as acoustid.fingerprint_file gives them, with
    the two ways back when fpcalc gives up on a file that plays (#847):

    * status 3 with a FINGERPRINT line: the audio before the damage, which
      pyacoustid throws away. Kept, and `damage` is fpcalc's reason, for
      the health page; it is None otherwise.
    * _NO_AUDIO_YET: decoded by ffmpeg and fingerprinted from that. The
      whole file decodes, so that is not counted as damage.

    Raises _FpcalcFailed, carrying fpcalc's reason, when neither gives one,
    and anything else pyacoustid raises as it was.

    force_fpcalc (#329): the decode MUST happen in a subprocess. pyacoustid's
    in-process ctypes path hands a partial decode (ffmpeg timing out on a
    malformed file) to native libchromaprint, whose assert() abort()s —
    SIGABRT, killing the whole server, uncatchable from Python. One FLAC
    crashed production six times on v2.4.0. With fpcalc the abort kills only
    the child and surfaces here as an ordinary exception. The two ways back
    keep to that: both run fpcalc as a child too."""
    try:
        duration, fingerprint = acoustid.fingerprint_file(path, force_fpcalc=True)
        return duration, fingerprint, None
    except acoustid.FingerprintGenerationError as exc:
        if not str(exc).startswith("fpcalc exited"):
            raise
        status, stdout, reason = _fpcalc_again(path)
        if status == 3:
            duration, fingerprint = _fpcalc_fields(stdout)
            if fingerprint:
                _log.warning("fingerprinted %s from the audio before the damage: fpcalc %s",
                             shown, reason or f"exited with status {status}")
                return duration, fingerprint, _reason_text(reason) or f"status {status}"
        if reason == _NO_AUDIO_YET:
            decoded = _decoded_fingerprint(path)
            if decoded:
                _log.warning("fingerprinted %s from ffmpeg's decode: fpcalc %s", shown, reason)
                return (*decoded, None)
        raise _FpcalcFailed(str(exc), reason) from exc


def _exit_reason(exc: Exception, path: str) -> str | None:
    """fpcalc's own reason when it exited with a status, else None."""
    if isinstance(exc, _FpcalcFailed):
        return exc.reason
    if isinstance(exc, acoustid.FingerprintGenerationError) and str(exc).startswith("fpcalc exited"):
        return _fpcalc_reason(path)
    return None


def _reason_text(reason: str | None) -> str | None:
    """fpcalc's reason as the health page shows it: without the "ERROR: "
    every one of its lines starts with."""
    if not reason:
        return None
    text = reason.strip()
    return text[len("ERROR:"):].strip() if text.startswith("ERROR:") else text


# What fpcalc's reason means, in the words the health page uses (#847):
# a key per kind, the page's catalog has the sentence. First match wins.
_REASON_KINDS = (
    ("Not enough audio data", "no_audio"),
    ("Empty fingerprint", "too_short"),
    ("Could not find any audio stream", "not_audio"),
    ("Could not open the input file", "cant_open"),
    ("Error decoding the audio source", "damaged"),
)


def reason_kind(reason: str | None) -> str:
    """The health page's key for a stored fpcalc reason; "other" for none or
    one not listed, which the page shows with fpcalc's own words only."""
    for words, kind in _REASON_KINDS:
        if reason and words in reason:
            return kind
    return "other"


def _failure_text(exc: Exception, path: str, reason: str | None = None) -> str:
    """One line for the log: the error, and fpcalc's own reason when it
    exited with a status (`reason`, when the caller has asked for it)."""
    if reason is None:
        reason = _exit_reason(exc, path)
    return f"{exc}: {reason}" if reason else str(exc)


# fpcalc's reasons that come from the file's content, as fpcalc 1.5.1 words
# them: too short, no audio stream, or data it can't decode, at the start
# or partway through. Trying such a file again gives the same answer until
# its bytes change, so it waits for that (the scanner clears the mark when
# the size or modification time changes). Every other failure is retried on
# the next pass: a file missing or unreadable at that moment, a mount or
# network error, a timeout, fpcalc itself missing, and any reason not
# listed here.
_CONTENT_REASONS = ("Empty fingerprint", "Could not find any audio stream",
                    # Only once ffmpeg's decode gave nothing either (_fingerprint_file).
                    "Not enough audio data")
_CONTENT_CAUSES = ("(Invalid data found when processing input)", "(End of file)")


def _content_failure(reason: str | None) -> bool:
    """Whether fpcalc's reason says the failure comes from the file's content."""
    if not reason:
        return False
    return any(r in reason for r in _CONTENT_REASONS) or reason.rstrip().endswith(_CONTENT_CAUSES)

# Mirrors scanner._SCAN_LOCK / playlist_sync._SYNC_LOCK / fingerprint's own:
# non-reentrant, so an overlapping trigger (several devices syncing at once,
# which is the normal case in a household) is a no-op rather than N
# concurrent audio-decode passes. Single-process assumption, same as those.
_PROVENANCE_LOCK = threading.Lock()

# Same reasoning and value as fingerprint._BATCH_LIMIT: a first sync of a
# large device could need thousands of fingerprints, and each one is a real
# audio decode. Cap per run so one sync's background pass doesn't churn for
# hours — the next sync picks up where this left off, since the selection
# below naturally excludes what's already done. This is why the serving
# endpoint reports a `pending` count: it's normal for the first response to
# be incomplete.
_BATCH_LIMIT = 100

#: #239 PR 2: the job type the rematch runs as. Registered in main.py (which
#: already imports both modules), so neither this module nor jobs.py has to
#: import the other. A job rather than a thread of its own so it inherits
#: retry-with-backoff, restart survival and admin visibility from #297 —
#: recovery is exactly the flow where "did that finish, and what failed?" has
#: to be answerable.
JOB_TYPE_REMATCH = "provenance_rematch"

#: #239 PR 2: the library-wide fingerprint pass recovery depends on. Separate
#: from the rematch so each retries and reports independently — and separate
#: from ensure_device_fingerprints because that one is scoped to what a device
#: already syncs, which is empty precisely when recovery needs it most.
JOB_TYPE_LIBRARY_FINGERPRINTS = "provenance_library_fingerprints"

#: #297 step 3: the per-device fingerprint pass — the one thing this module
#: still ran as a bespoke daemon thread after JOB_TYPE_REMATCH and
#: JOB_TYPE_LIBRARY_FINGERPRINTS were already migrated. One dedupe key across
#: every device (not per-device): matches what _PROVENANCE_LOCK already
#: enforced — several devices syncing at once (the normal household case)
#: collapse onto whichever pass is already in flight rather than each
#: queueing its own, and a device whose trigger was dropped this way simply
#: gets it again on its next poll (the same "best-effort, retried by
#: repeated polling" behaviour the lock always gave, now just durable across
#: a restart too).
JOB_TYPE_DEVICE_FINGERPRINTS = "provenance_device_fingerprints"


def pending_count(conn, device_id: int) -> int:
    """How many of this device's tracks could still plausibly gain a
    fingerprint: no fingerprint yet, and no recorded failure.

    Shipped to the client so it knows to come back rather than assume one
    empty/short page means it has everything — a fingerprint often isn't
    computed yet at the moment the file itself is downloaded.

    Excluding already-failed tracks is what makes this a usable STOPPING
    CONDITION rather than a number that can never reach zero. A permanently
    undecodable file would otherwise keep `pending` above zero forever and a
    client polling until `pending == 0` would poll forever. Those tracks are
    still retried unless the failure came from the file's content (see
    _pending_track_rows) — they're just not counted as outstanding work, so a
    transient failure that later heals simply shows up in `entries` on a
    subsequent call."""
    return conn.execute(
        "SELECT COUNT(*) FROM device_track_state dts JOIN tracks t ON t.id = dts.track_id "
        "WHERE dts.device_id = ? AND dts.status IN ('pending', 'downloaded') "
        "AND t.deleted_at IS NULL AND t.fingerprint IS NULL "
        "AND t.fingerprint_failed_at IS NULL",
        (device_id,),
    ).fetchone()[0]


def _pending_track_rows(device_id: int) -> list:
    """Tracks this device holds or is about to hold that lack a fingerprint.

    Note what's absent from the WHERE compared with fingerprint.py's own
    selection: no `isrc IS NULL` and no `fingerprint_checked_at IS NULL`. A
    well-tagged track is invisible to that backfill forever, but provenance
    needs its fingerprint just the same — identity here is about which file
    this *is*, not about resolving an ISRC we couldn't read from tags.

    Previously-failed tracks are still selected (a retry is what heals a
    transient read error, and there's no external cost to retrying) but sort
    LAST, unless the failure came from the file's content
    (fingerprint_failed_content): those wait until the file changes. Without that, a device whose _BATCH_LIMIT-worth of files are
    permanently undecodable — a half-finished copy is exactly this case, and
    the docstring below lists it as normal — would refill every batch with the
    same doomed rows and starve every fingerprintable track behind them
    indefinitely. `fingerprint_failed_at IS NOT NULL` sorts 0 before 1, so
    never-failed rows come first."""
    conn = db.get_conn()
    try:
        return conn.execute(
            "SELECT t.id, t.relative_path FROM device_track_state dts "
            "JOIN tracks t ON t.id = dts.track_id "
            "WHERE dts.device_id = ? AND dts.status IN ('pending', 'downloaded') "
            "AND t.deleted_at IS NULL AND t.fingerprint IS NULL "
            "AND t.fingerprint_failed_content = 0 "
            "ORDER BY (t.fingerprint_failed_at IS NOT NULL), t.id LIMIT ?",
            (device_id, _BATCH_LIMIT),
        ).fetchall()
    finally:
        conn.close()


def ensure_device_fingerprints(device_id: int, report=None) -> dict:
    """Computes and persists tracks.fingerprint for up to _BATCH_LIMIT of
    this device's tracks that don't have one. Returns
    {"checked": n, "computed": n}, or {..., "already_running": True} if a
    previous pass is still in flight.

    Never raises on a per-track failure — an undecodable or vanished file
    logs and is skipped, so one bad file can't stall provenance for the
    whole device. Not gated on any API key (see the module docstring)."""
    if not _PROVENANCE_LOCK.acquire(blocking=False):
        return {"checked": 0, "computed": 0, "already_running": True}
    try:
        rows = _pending_track_rows(device_id)
        root = db.get_music_root()
        checked = computed = 0
        for row in rows:
            # _compute_one commits each track on its own connection, so this
            # is between commits: a cancel here leaves every track before it
            # done and the rest pending.
            if report is not None:
                report(checked, len(rows))
            checked += 1
            if _compute_one(root, row["id"], row["relative_path"]):
                computed += 1
        return {"checked": checked, "computed": computed}
    finally:
        _PROVENANCE_LOCK.release()


def run_device_fingerprints_job(payload: dict, report=None) -> dict:
    """#297 job handler for JOB_TYPE_DEVICE_FINGERPRINTS. Thin adapter over
    ensure_device_fingerprints — same shape as scanner.run_job wrapping
    _scan_library: the payload/report calling convention lives here, kept
    separate from the worker's own plain typed signature (which stays as
    ensure_device_fingerprints(device_id), unchanged, so its existing direct
    unit tests didn't need to learn about payloads)."""
    device_id = (payload or {}).get("device_id")
    if device_id is None:
        raise ValueError("provenance_device_fingerprints requires a device_id in its payload")
    return ensure_device_fingerprints(device_id, report)


def _clean_duration(value) -> float | None:
    """#337: a duration fit for tracks.duration, or None to leave it alone.

    tracks is a STRICT table (#298), so a REAL column rejects anything that isn't a
    number — passing pyacoustid's value through unchecked would turn a surprising
    return into an IntegrityError that fails the whole fingerprint, which is a far
    worse outcome than simply not filling the hole. Zero and negatives are dropped
    too: acoustid.lookup would reject them anyway, and a 0.0 would look like a
    real answer while permanently satisfying the COALESCE."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def _compute_one(root, track_id: int, relative_path: str) -> bool:
    """Own short transaction per track, never one long one — same principle
    as scanner.py's commit per file and fingerprint._resolve_one's. Returns
    True iff a fingerprint was computed and persisted."""
    try:
        # Through fpcalc, in a subprocess (#329: see _fingerprint_file).
        duration, raw_fingerprint, damage = _fingerprint_file(str(root / relative_path), relative_path)
    except Exception as exc:
        # A missing/undecodable file is a normal thing to meet here (the
        # library moved, a partial copy, an exotic codec). A failure that isn't
        # about the file's content stays RETRYABLE — unlike fingerprint.py,
        # which records the attempt to avoid re-hitting a rate-limited external
        # API; there's no API and no cost here, and a retry is what heals a
        # transient read error. One that is about the content would only fail
        # again, so it waits for the file to change.
        #
        # But the failure is recorded (in fingerprint_failed_at, never in
        # fingerprint_checked_at — see db.py) so it can be deprioritised and
        # excluded from `pending`. Without that, a permanently-broken file both
        # keeps `pending` above zero forever and, in bulk, starves every
        # fingerprintable track behind it.
        # One line with fpcalc's reason: a traceback says nothing more for
        # an ordinary bad file, and a library can hold hundreds of them.
        reason = None
        if isinstance(exc, acoustid.FingerprintGenerationError):
            reason = _exit_reason(exc, str(root / relative_path))
            _log.warning("fingerprinting failed for %s: %s", relative_path,
                         _failure_text(exc, str(root / relative_path), reason))
        else:
            _log.warning("fingerprinting failed for %s", relative_path, exc_info=True)
        # A failure from the file's content isn't tried again until the
        # file changes (_content_failure); any other is, on the next pass.
        # The reason and when the failures began are for the health page
        # (#847); the first stays until the file reads or changes.
        with db.write() as conn:
            conn.execute(
                "UPDATE tracks SET fingerprint_failed_at = datetime('now'), "
                "fingerprint_failed_first_at = COALESCE(fingerprint_failed_first_at, datetime('now')), "
                "fingerprint_failed_reason = ?, "
                "fingerprint_failed_content = ? WHERE id = ?",
                (_reason_text(reason), 1 if _content_failure(reason) else 0, track_id),
            )
        return False

    # pyacoustid hands back ASCII bytes, not str. Decode before storing:
    # SQLite's TEXT affinity only converts INTEGER/REAL inputs, so an
    # un-decoded value silently persists as a BLOB instead of TEXT (the
    # exact bug fingerprint.py hit live on its first pass — same trap, same
    # fix, kept in both places deliberately rather than shared, since
    # neither module should have to import the other for this).
    fingerprint_text = raw_fingerprint.decode("ascii") if isinstance(raw_fingerprint, bytes) \
        else raw_fingerprint

    conn = db.get_conn()
    try:
        # fingerprint ONLY — never fingerprint_checked_at. That column means
        # "an AcoustID lookup was attempted"; writing it here would tell
        # fingerprint.py's backfill this track was already looked up and
        # permanently suppress its ISRC resolution. Guarded on `fingerprint
        # IS NULL` so a value written by that backfill in between (it runs on
        # its own trigger, and both are computing the same thing from the
        # same bytes) is left alone rather than churned.
        # fingerprint_failed_at is cleared on success, so a track that only
        # failed transiently stops being deprioritised once it works.
        # #337: also fill `duration` when it is missing, from the value the decode
        # just produced and this function used to discard.
        #
        # It closes a real gap rather than being a tidy-up. fingerprint.py's
        # AcoustID lookup needs a duration (acoustid.lookup takes one) and since
        # #334 it no longer decodes to obtain one — so a track with a fingerprint
        # but no TAGGED duration could never be looked up, and nothing else would
        # ever supply it: duration normally comes from tags, so a rescan cannot
        # help a file whose tags don't carry one.
        #
        # COALESCE, so a tag-derived duration is never overwritten — tags stay
        # authoritative, and this only fills a hole. The value is audioread's
        # full-file duration, unaffected by the 120s cap on how much audio gets
        # fingerprinted, which is the same semantic tracks.duration already has.
        #
        # Residual case, stated rather than hidden: a track that ALREADY has a
        # fingerprint but no duration is not selected by _library_track_rows (it
        # filters on fingerprint IS NULL), so it stays unlookupable. Not reachable
        # from a normal path — a fingerprint only gets written here or by the
        # backfill, and both now write a duration alongside it.
        # #439: fingerprint_seq is bumped HERE, and only here — this is the
        # sole code path that ever changes what `fingerprint` actually
        # holds (fingerprint.py's own writes always re-persist the
        # identical value they read). The subquery, not a Python read-
        # then-write, is what keeps this atomic: SQLite serializes writers
        # at the whole-database-file level, so no other connection's write
        # can land between this statement's MAX() read and its own UPDATE.
        conn.execute(
            "UPDATE tracks SET fingerprint = ?, duration = COALESCE(duration, ?), "
            "fingerprint_failed_at = NULL, fingerprint_failed_first_at = NULL, "
            "fingerprint_failed_reason = NULL, "
            # #847: a fingerprint of only the audio before damage. The file
            # reads, so the health page lists it apart from the failures.
            "fingerprint_damage = ?, "
            "fingerprint_damaged_at = CASE WHEN ? IS NULL THEN NULL "
            "ELSE COALESCE(fingerprint_damaged_at, datetime('now')) END, "
            "fingerprint_seq = (SELECT COALESCE(MAX(fingerprint_seq), 0) + 1 FROM tracks) "
            "WHERE id = ? AND fingerprint IS NULL",
            (fingerprint_text, _clean_duration(duration), damage, damage, track_id),
        )
        conn.commit()
    finally:
        conn.close()
    return True


def start_ensure_fingerprints(device_id: int) -> None:
    """Queue the per-device fingerprint pass instead of computing inline, for
    the device-sync path to call.

    Backgrounded for the reason stated three times over in this codebase
    (fingerprint.py's docstring, scanner.py's post-lock call, db.py's column
    comments): real audio decode must never happen inline in a request that
    holds a DB connection, or SQLite's busy_timeout gets blown and live
    device syncs start failing with "database is locked". /api/device/changes
    is a client-polled hot path, so this must add nothing to its latency.

    #297 step 3: a job now, not a bespoke daemon thread — the last of this
    module's own background work to make that move (JOB_TYPE_REMATCH and
    JOB_TYPE_LIBRARY_FINGERPRINTS already had). Same fire-and-forget contract
    as before from the caller's side: no return value, and a redundant call
    while one is already queued/running is a normal no-op (the dedupe key),
    not an error — the next device poll asks again."""
    conn = db.get_conn()
    try:
        jobs.enqueue(conn, JOB_TYPE_DEVICE_FINGERPRINTS, {"device_id": device_id},
                     dedupe_key=JOB_TYPE_DEVICE_FINGERPRINTS)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# #239 PR 2: the client -> server half. A device pushes back the provenance DB
# it built from GET /api/device/fingerprints, and the server rematches those
# fingerprints against its own library instead of comparing paths.
# ---------------------------------------------------------------------------

def store_pushed_provenance(conn, device_id: int, entries: list) -> int:
    """Upsert a page of client-pushed provenance rows. Returns how many were
    stored. Does not match anything — that's rematch_device, run as a job.

    Re-pushing a path resets it to `pending` so a corrected fingerprint gets
    reconsidered; without that, a client that fixed a bad local record could
    never get the server to look again. Committed by the caller."""
    stored = 0
    for entry in entries:
        conn.execute(
            "INSERT INTO device_provenance "
            "  (device_id, path, fingerprint, claimed_track_id, state, matched_track_id) "
            "VALUES (?, ?, ?, ?, 'pending', NULL) "
            "ON CONFLICT(device_id, path) DO UPDATE SET "
            "  fingerprint = excluded.fingerprint, "
            "  claimed_track_id = excluded.claimed_track_id, "
            "  state = 'pending', matched_track_id = NULL, "
            "  pushed_at = datetime('now')",
            (device_id, entry["path"], entry["fingerprint"], entry.get("track_id")),
        )
        stored += 1
    return stored


def pushed_pending_count(conn, device_id: int) -> int:
    """How many pushed rows this device still has awaiting a rematch."""
    return conn.execute(
        "SELECT COUNT(*) FROM device_provenance WHERE device_id = ? AND state = 'pending'",
        (device_id,),
    ).fetchone()[0]


def library_fingerprints_pending(conn) -> int:
    """Live library tracks that could still gain a fingerprint.

    Recovery needs this and PR 1 didn't provide it. PR 1 computes fingerprints
    only for tracks in device_track_state — tracks a device is already syncing.
    After the server-DB loss this whole feature exists to recover from,
    device_track_state is EMPTY by definition, so the library has no
    fingerprints and a pushed fingerprint has nothing to match against.
    Found by live-testing the actual disaster rather than the happy path.

    So a provenance push also drives a LIBRARY-WIDE fingerprint pass. It costs
    one audio decode per file, once — unavoidable, since identifying audio by
    content means reading the content — and every future match benefits."""
    return conn.execute(
        "SELECT COUNT(*) FROM tracks WHERE deleted_at IS NULL "
        "AND fingerprint IS NULL AND fingerprint_failed_at IS NULL"
    ).fetchone()[0]


def _library_track_rows() -> list:
    """Live tracks lacking a fingerprint, previously-failed ones last — the
    same deprioritisation _pending_track_rows uses, for the same reason (a
    batch of undecodable files must not starve the rest)."""
    conn = db.get_conn()
    try:
        return conn.execute(
            "SELECT id, relative_path FROM tracks WHERE deleted_at IS NULL "
            "AND fingerprint IS NULL AND fingerprint_failed_content = 0 "
            "ORDER BY (fingerprint_failed_at IS NOT NULL), id LIMIT ?",
            (_BATCH_LIMIT,),
        ).fetchall()
    finally:
        conn.close()


def ensure_library_fingerprints(_payload: dict | None = None, report=None) -> dict:
    """#297 job handler: fingerprint every live library track that lacks one, so
    pushed provenance has something to match against.

    RUNS TO COMPLETION, in _BATCH_LIMIT batches, rather than doing one batch and
    relying on someone to re-enqueue it. That was a real gap: the only callers
    were two device-facing routes, so on an install where no device had pushed
    provenance yet this never ran at all — and when it did, it fingerprinted 100
    tracks and stopped. On a 59,000-track library that is indistinguishable from
    not working, which is how it was found (v2.3.0, in production: a completed
    full rescan left `fingerprint` NULL for every row).

    Safe to loop because `library_fingerprints_pending` excludes tracks with
    `fingerprint_failed_at` set, and _compute_one sets it on every failure — so
    an undecodable file drops out of the count instead of pinning it above zero
    forever. The no-progress guard below is the backstop for the case that
    reasoning is wrong: if a pass neither computes anything nor reduces the
    remaining count, stop and say so rather than spinning on audio decodes.

    Lives in the LONG lane, so taking hours can't delay a device's rematch.
    """
    if not _PROVENANCE_LOCK.acquire(blocking=False):
        return {"checked": 0, "computed": 0, "already_running": True}
    try:
        conn = db.get_conn()
        try:
            total = library_fingerprints_pending(conn)
        finally:
            conn.close()
        root = db.get_music_root()
        checked = computed = 0
        remaining = total
        if report is not None:
            report(0, total)
        while True:
            rows = _library_track_rows()
            if not rows:
                break
            for row in rows:
                checked += 1
                if _compute_one(root, row["id"], row["relative_path"]):
                    computed += 1
            conn = db.get_conn()
            try:
                still_pending = library_fingerprints_pending(conn)
            finally:
                conn.close()
            if report is not None:
                # `total - still_pending` rather than `checked`: it's the honest
                # measure of work retired, and it doesn't drift when a batch
                # re-reads a track that failed earlier.
                report(max(0, total - still_pending), total)
            if still_pending == 0:
                remaining = 0
                break
            if still_pending >= remaining:
                # Neither computed nor excluded anything — looping again would
                # decode the same files forever.
                _log.warning(
                    "library fingerprinting made no progress (%d still pending) — "
                    "stopping this pass", still_pending)
                remaining = still_pending
                break
            remaining = still_pending
        merged = 0
        if computed:
            # New fingerprints can say a vanished track and a new one are the
            # same audio: a file the scan couldn't match as moved.
            conn = db.get_conn()
            try:
                merged = track_merge.merge_moved_tracks(conn)
            finally:
                conn.close()
        return {"checked": checked, "computed": computed, "remaining": remaining, "merged": merged}
    finally:
        _PROVENANCE_LOCK.release()


def _verify_track_fingerprint(root, track_id: int, relative_path: str, expected: str) -> bool:
    """Re-fingerprint the located file and compare against `expected`.

    This is the locked trust posture from #239: a client-pushed fingerprint is
    a HINT for which file to check, never ground truth. Being honest about what
    it's worth, since it costs an audio decode per entry:

    Its value is smaller than when the issue was written. PR 1 made scanner.py
    invalidate tracks.fingerprint whenever a file's content changes, so a stale
    row now needs content to change with size AND mtime within 1s of the old
    values. And a pushed fingerprint can only ever match a value the server
    itself computed, so forging one buys a device nothing beyond declining its
    own re-download (per-device file authorization is separate, #110).

    Kept anyway, and not just because it's locked: it's the difference between
    trusting a database row and trusting the file on disk, the outcome here is
    "this device is believed to hold this track" (which suppresses a
    re-download), and recovery runs once per disaster so the cost is paid once.
    A read failure counts as NOT verified — the same conservative posture as
    mirror.py's marker check."""
    try:
        # The same way the fingerprint was computed, so a damaged file that
        # got one gets the same one again (#847).
        _duration, raw, _damage = _fingerprint_file(str(root / relative_path), relative_path)
    except Exception as exc:
        if isinstance(exc, acoustid.FingerprintGenerationError):
            _log.warning("re-verification could not fingerprint %s (track %s): %s",
                         relative_path, track_id, _failure_text(exc, str(root / relative_path)))
        else:
            _log.warning("re-verification could not fingerprint %s (track %s)",
                         relative_path, track_id, exc_info=True)
        return False
    actual = raw.decode("ascii") if isinstance(raw, bytes) else raw
    return actual == expected


def _rematch_one(conn, root, device_id: int, row, library_incomplete: bool) -> str:
    """Resolve one pushed row. Returns 'matched', 'unmatched', or 'deferred'.

    The fingerprint lookup here is what db.py's idx_tracks_fingerprint partial
    index was created for in PR 1 — until now nothing read that column back."""
    candidate = conn.execute(
        # ORDER BY id, not a bare LIMIT 1: duplicate audio is normal (the admin
        # Health panel counts probable duplicates outright), and identical files
        # fingerprint identically by design — so without a tie-break, two runs
        # could associate the device with different duplicate rows. Harmless in
        # itself (same audio either way), but a recovery should be reproducible.
        "SELECT id, relative_path, fingerprint FROM tracks "
        "WHERE fingerprint = ? AND deleted_at IS NULL ORDER BY id LIMIT 1",
        (row["fingerprint"],),
    ).fetchone()

    if candidate is None:
        if library_incomplete:
            # NOT unmatched — just not answerable yet. Library tracks are still
            # being fingerprinted, so "no candidate" here means "nothing to
            # compare against so far". Marking it unmatched would be permanent
            # (nothing revisits a resolved row), so every recovery would fail
            # for whatever the fingerprint pass hadn't reached. Left pending;
            # the next sync tries again once more fingerprints exist.
            return "deferred"
        # Genuinely unmatched: the library is fully fingerprinted and nothing
        # holds this audio. Side-loaded content the server has never seen.
        conn.execute(
            "UPDATE device_provenance SET state = 'unmatched', matched_track_id = NULL "
            "WHERE device_id = ? AND path = ?", (device_id, row["path"]))
        return "unmatched"

    if not _verify_track_fingerprint(root, candidate["id"], candidate["relative_path"],
                                     candidate["fingerprint"]):
        conn.execute(
            "UPDATE device_provenance SET state = 'unmatched', matched_track_id = NULL "
            "WHERE device_id = ? AND path = ?", (device_id, row["path"]))
        return "unmatched"

    # A track still waiting to be delivered isn't held because its identity
    # came back: the device is given the fingerprints of its pending tracks
    # too, and clients push every one they were given, after their downloads
    # are over. So the push says which track it is, not that the file is
    # there. Only a file the device itself listed at that path (an unknown
    # track) says that; the row stays pending otherwise, for the next sync to
    # download.
    waiting = conn.execute(
        "SELECT 1 FROM device_track_state WHERE device_id = ? AND track_id = ? AND status = 'pending'",
        (device_id, candidate["id"])).fetchone()
    listed = conn.execute(
        "SELECT 1 FROM device_unknown_tracks WHERE device_id = ? AND path = ?",
        (device_id, row["path"])).fetchone()
    if waiting and not listed:
        conn.execute(
            "UPDATE device_provenance SET state = 'matched', matched_track_id = ? "
            "WHERE device_id = ? AND path = ?", (candidate["id"], device_id, row["path"]))
        return "matched"

    # Believed. Mark it held so it isn't re-downloaded — same upsert
    # record_device_manifest uses for its own path-based matches, recording
    # the path the device holds it under for a later deletion.
    conn.execute(
        "INSERT INTO device_track_state (device_id, track_id, status, delivered_path) "
        "VALUES (?, ?, 'downloaded', ?) "
        "ON CONFLICT(device_id, track_id) DO UPDATE SET "
        "  status = 'downloaded', delivered_path = excluded.delivered_path, "
        "  updated_at = datetime('now')",
        (device_id, candidate["id"], row["path"]),
    )
    conn.execute(
        "UPDATE device_provenance SET state = 'matched', matched_track_id = ? "
        "WHERE device_id = ? AND path = ?", (candidate["id"], device_id, row["path"]))
    # THE point of the feature: this file is no longer "unknown, please adopt".
    # device_unknown_tracks is keyed on (device_id, path), the same identity
    # used here, so the row a path-based manifest upload created is exactly the
    # one a fingerprint match can now retract.
    conn.execute(
        "DELETE FROM device_unknown_tracks WHERE device_id = ? AND path = ?",
        (device_id, row["path"]))
    return "matched"


def rematch_device(payload: dict | None = None, report=None) -> dict:
    """#297 job handler for JOB_TYPE_REMATCH. Rematches up to _BATCH_LIMIT of
    one device's pushed provenance rows by fingerprint.

    Returns {"matched": n, "unmatched": n, "remaining": n}. `remaining` > 0 is
    normal and expected: each entry can cost an audio decode, so the batch cap
    applies and one huge recovery must not occupy the single worker
    indefinitely.

    CONTINUATION is driven from outside, deliberately. This handler does NOT
    re-enqueue itself, because it can't: the job is still `running` while the
    handler executes, and it holds the dedupe_key that a follow-up would need —
    the enqueue would simply be refused. Instead both of the natural triggers
    queue another pass while work remains: another push, and every
    /api/device/changes (see main.py). A recovering device syncs repeatedly, so
    the work drains without the client needing to know any of this.

    Takes _PROVENANCE_LOCK so a rematch and a fingerprint-computation pass
    can't both be decoding audio at once."""
    device_id = (payload or {}).get("device_id")
    if device_id is None:
        raise ValueError("provenance_rematch requires a device_id in its payload")

    if not _PROVENANCE_LOCK.acquire(blocking=False):
        # A fingerprint pass (or another device's rematch) is decoding audio
        # right now. Not lost: the next sync queues this again while rows
        # remain pending.
        return {"matched": 0, "unmatched": 0, "already_running": True}
    try:
        conn = db.get_conn()
        try:
            rows = conn.execute(
                "SELECT path, fingerprint FROM device_provenance "
                "WHERE device_id = ? AND state = 'pending' ORDER BY path LIMIT ?",
                (device_id, _BATCH_LIMIT),
            ).fetchall()
        finally:
            conn.close()

        root = db.get_music_root()
        # Read once per run, not per row: whether the library still has tracks
        # awaiting a fingerprint decides if "no candidate" means "not yet" or
        # "genuinely not here".
        conn = db.get_conn()
        try:
            library_incomplete = library_fingerprints_pending(conn) > 0
        finally:
            conn.close()

        matched = unmatched = deferred = 0
        for done, row in enumerate(rows):
            # Before the row's connection opens, so a cancel stops between two
            # rows' commits; the rows left stay pending for the next pass.
            if report is not None:
                report(done, len(rows))
            # Own short transaction per row, same principle as _compute_one:
            # a long recovery must leave partial progress durable.
            conn = db.get_conn()
            try:
                outcome = _rematch_one(conn, root, device_id, row, library_incomplete)
                if outcome == "matched":
                    matched += 1
                elif outcome == "unmatched":
                    unmatched += 1
                else:
                    deferred += 1
                conn.commit()
            finally:
                conn.close()

        conn = db.get_conn()
        try:
            remaining = pushed_pending_count(conn, device_id)
        finally:
            conn.close()
        return {"matched": matched, "unmatched": unmatched,
                "deferred": deferred, "remaining": remaining}
    finally:
        _PROVENANCE_LOCK.release()
