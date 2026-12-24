# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""How long each write transaction holds SQLite's write lock, and who held it.

Every connection comes from db.get_conn(), which waits up to 30 s for a
competing writer before it fails with "database is locked". A writer that
holds the lock for long makes every other writer wait behind it quietly, so
nothing shows until a request fails. This module makes the long holds show
first:

- a write transaction held LOG_SECONDS or more is logged as a warning, with
  its holder, how long it held the lock and how many statements it ran;
- one held SLOW_SECONDS or more is also counted for the summary on the
  admins' Health page, per kind of holder (slow_saves());
- a "database is locked" failure is logged with whoever holds the lock at
  that moment (log_if_locked()).

Nobody is notified of any of these: a wait is over by the time it is read,
and a save that failed says so where it was asked for (main.py), or is tried
again by the job runner (jobs.py).

The holder is a label: the job runner sets the job's type and id, a request
hook sets the method and route rule (never the URL, which can carry ids and
arguments). A connection used with no label is reported as "unlabelled" with
the function that started its transaction, so a missing label shows itself.

How a hold is timed, from the statements the connection runs (its trace
callback, which sees each statement just before it runs): the clock starts at
the first statement that takes the write lock (BEGIN IMMEDIATE, or the first
write after a deferred BEGIN), and stops when COMMIT or ROLLBACK starts, or
when the connection is closed, or dropped and freed, with the transaction open. A transaction that
only reads holds no write lock and is not timed.

A writer that comes while another transaction of this process holds the lock
waits for it inside that first statement, and that wait is not its own hold.
So when another hold is open at that moment, the clock starts at the
writer's next statement instead, by which time it has the lock. Its hold is
then counted short by the time of that one statement and of whatever ran
between the two: short rather than blamed for someone else's.

Single process (see main.py's waitress call): what this keeps is in memory,
so the summary starts again empty after a restart, and says since when it
counts.
"""

import contextvars
import logging
import sqlite3
import sys
import threading
import time
import weakref
from contextlib import contextmanager
from datetime import datetime, timezone
from types import FrameType
from typing import Iterator

_log = logging.getLogger(__name__)

# A write transaction held this long is logged.
LOG_SECONDS = 2.0
# One held this long also counts as a slow save: a third of db.get_conn()'s
# 30 s timeout, so a writer behind it is visibly late before any fails.
SLOW_SECONDS = 10.0
# How far back the summary of slow saves goes.
SUMMARY_SECONDS = 7 * 24 * 3600

# The kinds of holder that are not a job: any request, and unlabelled code.
KIND_REQUEST = "request"
KIND_OTHER = "other"

UNLABELLED = "unlabelled"

_holder: contextvars.ContextVar[str | None] = contextvars.ContextVar("write_lock_holder", default=None)

# Statements that read: one of these does not take the write lock.
_READS = ("SELECT", "WITH", "PRAGMA", "EXPLAIN", "VALUES")
# A BEGIN that takes the write lock itself.
_LOCKING_BEGINS = ("BEGIN IMMEDIATE", "BEGIN EXCLUSIVE")
# Frames in these modules, and a connection's own methods (a wrapper around
# execute), are not "who started the transaction".
_PLUMBING = frozenset({__name__, "db", "sqlite3", "contextlib"})

_state_lock = threading.Lock()
# Transactions holding the write lock now: id(connection) -> (holder, thread id, clock start).
_holding: dict[int, tuple[str, int, float]] = {}
_started = time.time()
# (kind, whole hour) -> [holds, longest in seconds, wall-clock time of the last],
# so what is kept stays small however many there are.
_slow: dict[tuple[str, int], list] = {}


def set_holder(label: str | None) -> contextvars.Token:
    """Name what this thread's next transactions are for; reset_holder() undoes it."""
    return _holder.set(label)


def reset_holder(token: contextvars.Token) -> None:
    _holder.reset(token)


@contextmanager
def holding_as(label: str) -> Iterator[None]:
    token = _holder.set(label)
    try:
        yield
    finally:
        _holder.reset(token)


def _who() -> str:
    label = _holder.get()
    if label:
        return label
    frame: FrameType | None = sys._getframe(2)
    while frame is not None and (frame.f_globals.get("__name__") in _PLUMBING
                                 or isinstance(frame.f_locals.get("self"), sqlite3.Connection)):
        frame = frame.f_back
    if frame is None:
        return UNLABELLED
    return f"{UNLABELLED} ({frame.f_globals.get('__name__')}.{frame.f_code.co_name})"


def _dropped(key: int) -> None:
    with _state_lock:
        entry = _holding.pop(key, None)
    if entry is not None:
        holder, _thread, start = entry
        _log.warning("write lock held %.1f s by %s, then its connection was dropped "
                     "without commit or close (rolled back)", time.monotonic() - start, holder)


class GuardedConnection(sqlite3.Connection):
    """A connection that times its own write transactions (see the module doc)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock_holder: str | None = None   # set from BEGIN to the transaction's end
        self._lock_waiting = False             # took the lock while another held it: start next statement
        self._lock_start: float | None = None  # the clock, once the write lock is held
        self._lock_statements = 0
        self.set_trace_callback(self._lock_trace)
        # Dropped without close() with its write open, SQLite rolls the
        # transaction back as the connection is freed, but close() never runs:
        # end the hold here, or it would outlive the connection (every later
        # writer would start its clock late, as if waiting behind it, and
        # "database is locked" would name a holder that is gone). Not a
        # __del__: one on this subclass replaces sqlite3's own finaliser, and
        # the dropped connection would then keep its write lock.
        weakref.finalize(self, _dropped, id(self))

    def _lock_trace(self, sql: str) -> None:
        try:
            head = sql[:16].lstrip().upper()
            if self._lock_holder is None:
                if head.startswith("BEGIN"):
                    self._lock_holder = _who()
                    self._lock_statements = 0
                    if head.startswith(_LOCKING_BEGINS):
                        self._lock_take(may_wait=True)
                return
            if self._lock_waiting:
                self._lock_take(may_wait=False)
            if head.startswith(("COMMIT", "END")) or (head.startswith("ROLLBACK") and not head.startswith("ROLLBACK TO")):
                self._lock_end()
                return
            self._lock_statements += 1
            if self._lock_start is None and not self._lock_waiting and not head.startswith(_READS):
                self._lock_take(may_wait=True)
        except Exception:  # a guard must never break the statement it watches
            _log.exception("write-lock guard: could not time a statement")

    def _lock_take(self, may_wait: bool) -> None:
        """Start the clock, unless (may_wait) another transaction of this
        process holds the lock, so this statement may first wait for it."""
        now = time.monotonic()
        with _state_lock:
            if may_wait and _holding:
                self._lock_waiting = True
                return
            self._lock_waiting = False
            self._lock_start = now
            _holding[id(self)] = (self._lock_holder or UNLABELLED, threading.get_ident(), now)

    def _lock_end(self) -> None:
        holder, start, statements = self._lock_holder, self._lock_start, self._lock_statements
        self._lock_holder, self._lock_start, self._lock_waiting = None, None, False
        if start is None:
            return
        with _state_lock:
            _holding.pop(id(self), None)
        record(holder or UNLABELLED, time.monotonic() - start, statements)

    def close(self) -> None:
        if self._lock_holder is not None:
            try:
                self._lock_end()
            except Exception:
                _log.exception("write-lock guard: could not time a transaction left open")
        super().close()


def record(holder: str, seconds: float, statements: int) -> None:
    """One write transaction's hold: log it if it was long, count it if longer."""
    if seconds < LOG_SECONDS:
        return
    _log.warning("write lock held %.1f s by %s (%d statement(s))", seconds, holder, statements)
    if seconds < SLOW_SECONDS:
        return
    now = time.time()
    with _state_lock:
        entry = _slow.setdefault((_kind(holder), int(now // 3600)), [0, 0.0, now])
        entry[0] += 1
        entry[1] = max(entry[1], seconds)
        entry[2] = now
        _forget_old(now)


def _kind(holder: str) -> str:
    """What a holder's label counts under: a job's type without its number,
    so every run of it counts together."""
    if holder.startswith("job "):
        return holder.split()[1]
    return KIND_OTHER if holder.startswith(UNLABELLED) else KIND_REQUEST


def _forget_old(now: float) -> None:
    """Drop what is past the summary's reach. Called with _state_lock held."""
    for key in [k for k in _slow if (k[1] + 1) * 3600 <= now - SUMMARY_SECONDS]:
        del _slow[key]


def _utc(at: float) -> str:
    """As SQLite's datetime() writes it."""
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def slow_saves() -> dict:
    """The holds of SLOW_SECONDS or more, for the Health page: {"since" (when
    counting began: SUMMARY_SECONDS ago, or the server's start if later),
    "kinds": [{"kind", "count", "longest" (whole seconds), "last_at"}]}, the
    most frequent kind first. Times are UTC."""
    now = time.time()
    kinds: dict[str, list] = {}
    with _state_lock:
        _forget_old(now)
        for (kind, _hour), (count, longest, last) in _slow.items():
            entry = kinds.setdefault(kind, [0, 0.0, 0.0])
            entry[0] += count
            entry[1] = max(entry[1], longest)
            entry[2] = max(entry[2], last)
        since = max(_started, now - SUMMARY_SECONDS)
    return {"since": _utc(since),
            "kinds": [{"kind": kind, "count": count, "longest": int(longest), "last_at": _utc(last)}
                      for kind, (count, longest, last) in sorted(kinds.items(), key=lambda k: (-k[1][0], k[0]))]}


def holding_now() -> list[tuple[str, float]]:
    """Who holds the write lock now, and for how long, leaving out the
    calling thread's own transactions (a writer waiting for the lock is not
    holding it)."""
    me = threading.get_ident()
    now = time.monotonic()
    with _state_lock:
        return [(holder, now - start) for holder, thread, start in _holding.values() if thread != me]


def is_locked(exc: BaseException) -> bool:
    """Whether exc is SQLite's "database is locked": the save waited
    db.get_conn()'s 30 s for the write lock and gave up."""
    return isinstance(exc, sqlite3.OperationalError) and "database is locked" in str(exc)


def log_if_locked(exc: BaseException, where: str) -> None:
    """If exc is SQLite's "database is locked", log it with who holds the lock."""
    if not is_locked(exc):
        return
    holders = holding_now()
    held_by = ", ".join(f"{holder} for {seconds:.1f} s" for holder, seconds in holders) \
        or "no transaction of this process (another process, or it ended just before)"
    _log.warning("database is locked in %s; write lock held by %s", where, held_by)


def reset() -> None:
    """Forget every slow save and open hold (tests)."""
    with _state_lock:
        _slow.clear()
        _holding.clear()
