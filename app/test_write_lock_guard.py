# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""write_lock_guard: a long hold on SQLite's write lock is logged with its
holder and noticed once per holder per day, the time spent waiting for
someone else's lock is not counted as a hold, and "database is locked" says
who held the lock."""

import gc
import logging
import sqlite3
import threading
import time
import unittest
from unittest import mock

from werkzeug.exceptions import Unauthorized

import test_routes  # noqa: F401  (sets DATA_DIR before main is imported)
from test_jobs import _JobsTestBase

import db
import jobs
import main
import write_lock_guard as guard

_LOGGER = "write_lock_guard"


class _GuardBase(_JobsTestBase):
    def setUp(self):
        super().setUp()
        guard.reset()
        self.addCleanup(guard.reset)
        # The test thresholds, in tenths of a second: nothing here holds a lock for seconds.
        for name, value in (("LOG_SECONDS", 0.2), ("NOTICE_SECONDS", 0.4)):
            patch = mock.patch.object(guard, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.conn.execute("CREATE TABLE guard_probe (x INTEGER)")
        self.conn.commit()

    def _hold(self, conn, seconds, writes=1):
        for i in range(writes):
            conn.execute("INSERT INTO guard_probe (x) VALUES (?)", (i,))
        if seconds:
            time.sleep(seconds)


class TimingTest(_GuardBase):
    def test_a_long_hold_is_logged_with_its_holder_duration_and_statements(self):
        with self.assertLogs(_LOGGER, logging.WARNING) as logs, guard.holding_as("job scan #7"):
            self._hold(self.conn, 0.3, writes=3)
            self.conn.commit()
        self.assertEqual(len(logs.records), 1)
        message = logs.records[0].getMessage()
        self.assertRegex(message, r"^write lock held 0\.\d s by job scan #7 \(3 statement\(s\)\)$")
        self.assertGreaterEqual(float(message.split()[3]), 0.2)

    def test_a_short_hold_logs_nothing(self):
        with self.assertNoLogs(_LOGGER, logging.WARNING), guard.holding_as("job scan #7"):
            self._hold(self.conn, 0.05)
            self.conn.commit()
        self.assertEqual(guard.notices(), [])

    def test_a_transaction_that_only_reads_holds_no_write_lock(self):
        with self.assertNoLogs(_LOGGER, logging.WARNING):
            self.conn.execute("BEGIN")
            self.conn.execute("SELECT COUNT(*) FROM guard_probe").fetchone()
            time.sleep(0.3)
            self.conn.commit()

    def test_begin_immediate_holds_from_the_begin(self):
        with self.assertLogs(_LOGGER, logging.WARNING) as logs, guard.holding_as("immediate"):
            self.conn.execute("BEGIN IMMEDIATE")
            time.sleep(0.3)
            self.conn.execute("SELECT 1").fetchone()
            self.conn.commit()
        self.assertIn("by immediate (1 statement(s))", logs.records[0].getMessage())

    def test_a_rollback_ends_the_hold(self):
        with self.assertLogs(_LOGGER, logging.WARNING) as logs, guard.holding_as("rolled back"):
            self._hold(self.conn, 0.3)
            self.conn.rollback()
        self.assertIn("by rolled back", logs.records[0].getMessage())
        self.assertEqual(guard.holding_now(), [])

    def test_rolling_back_to_a_savepoint_keeps_the_hold_going(self):
        with self.assertLogs(_LOGGER, logging.WARNING) as logs, guard.holding_as("savepoint"):
            self._hold(self.conn, 0.0)
            self.conn.execute("SAVEPOINT s")
            self.conn.execute("INSERT INTO guard_probe (x) VALUES (2)")
            self.conn.execute("ROLLBACK TO s")
            time.sleep(0.3)
            self.conn.commit()
        self.assertEqual([r.getMessage().split(" by ")[1] for r in logs.records], ["savepoint (4 statement(s))"])

    def test_a_connection_closed_with_its_transaction_open_ends_the_hold(self):
        conn = db.get_conn()
        with self.assertLogs(_LOGGER, logging.WARNING) as logs, guard.holding_as("left open"):
            self._hold(conn, 0.3)
            conn.close()
        self.assertIn("by left open", logs.records[0].getMessage())

    def test_a_connection_dropped_with_its_write_open_holds_nothing_after_it(self):
        def drop():
            dropped = db.get_conn()
            with guard.holding_as("dropped"):
                self._hold(dropped, 0.0)

        with self.assertLogs(_LOGGER, logging.WARNING) as dropped_logs:
            drop()
            gc.collect()
        self.assertEqual(guard._holding, {})
        self.assertIn("by dropped, then its connection was dropped", dropped_logs.output[-1])
        with self.assertLogs(_LOGGER, logging.WARNING) as logs, guard.holding_as("next"):
            self._hold(self.conn, 0.3)
            self.conn.commit()
        held_by = [r.getMessage() for r in logs.records if " by next " in r.getMessage()]
        self.assertEqual(len(held_by), 1, [r.getMessage() for r in logs.records])
        self.assertGreaterEqual(float(held_by[0].split()[3]), 0.2)

    def test_a_writer_never_counts_itself_as_holding_the_lock(self):
        with guard.holding_as("me"):
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute("SELECT 1").fetchone()
        seen = []
        thread = threading.Thread(target=lambda: seen.extend(guard.holding_now()))
        thread.start()
        thread.join(5)
        self.assertEqual(guard.holding_now(), [])
        self.assertEqual([holder for holder, _ in seen], ["me"])
        self.conn.rollback()

    def test_reads_before_the_first_write_do_not_start_the_clock(self):
        with self.assertNoLogs(_LOGGER, logging.WARNING):
            self.conn.execute("BEGIN")
            self.conn.execute("WITH n AS (SELECT 1) SELECT * FROM n").fetchone()
            self.conn.execute("PRAGMA user_version").fetchone()
            time.sleep(0.3)
            self.conn.execute("INSERT INTO guard_probe (x) VALUES (1)")
            self.conn.commit()

    def test_the_wait_for_someone_elses_lock_is_not_counted_as_a_hold(self):
        holding = threading.Event()

        def hold():
            other = db.get_conn()
            try:
                with guard.holding_as("first"):
                    self._hold(other, 0.0)
                    holding.set()
                    time.sleep(0.5)
                    other.commit()
            finally:
                other.close()

        with self.assertLogs(_LOGGER, logging.WARNING) as logs:
            thread = threading.Thread(target=hold)
            thread.start()
            holding.wait(5)
            with guard.holding_as("second"):
                started = time.monotonic()
                self._hold(self.conn, 0.0)   # waits about 0.5 s behind "first"
                self.assertGreater(time.monotonic() - started, 0.3)
                self.conn.commit()
            thread.join(5)
        held_by = [r.getMessage() for r in logs.records]
        self.assertEqual(len(held_by), 1, held_by)
        self.assertIn("by first", held_by[0])

    def test_an_unlabelled_transaction_names_the_function_that_began_it(self):
        def store_something():
            self._hold(self.conn, 0.3)
            self.conn.commit()

        with self.assertLogs(_LOGGER, logging.WARNING) as logs:
            store_something()
        self.assertIn("by unlabelled (test_write_lock_guard._hold)", logs.records[0].getMessage())

    def test_a_db_write_block_is_named_after_its_caller_not_db(self):
        def save_settings():
            with db.write(self.conn) as conn:
                conn.execute("INSERT INTO guard_probe (x) VALUES (1)")
                time.sleep(0.3)

        with self.assertLogs(_LOGGER, logging.WARNING) as logs:
            save_settings()
        self.assertIn("by unlabelled (test_write_lock_guard.save_settings)", logs.records[0].getMessage())


class NoticeTest(_GuardBase):
    def test_a_hold_past_the_notice_threshold_gives_one_notice_per_holder(self):
        with self.assertLogs(_LOGGER, logging.WARNING), guard.holding_as("job scan #7"):
            self._hold(self.conn, 0.5)
            self.conn.commit()
        notes = guard.notices()
        self.assertEqual([n["holder"] for n in notes], ["job scan #7"])
        self.assertRegex(notes[0]["since"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")

    def test_a_hold_logged_but_under_the_notice_threshold_gives_no_notice(self):
        with self.assertLogs(_LOGGER, logging.WARNING), guard.holding_as("job scan #7"):
            self._hold(self.conn, 0.25)
            self.conn.commit()
        self.assertEqual(guard.notices(), [])

    def test_within_the_window_the_notice_keeps_its_start_and_the_longest_hold(self):
        with mock.patch.object(guard, "NOTICE_SECONDS", 10.0), mock.patch.object(guard.time, "time", return_value=1_000_000.0):
            guard.record("job scan #7", 12.4, 3)
            first = guard.notices()
        with mock.patch.object(guard, "NOTICE_SECONDS", 10.0), mock.patch.object(guard.time, "time", return_value=1_000_000.0 + 3600):
            guard.record("job scan #7", 30.9, 3)
            guard.record("job scan #7", 11.0, 3)
            again = guard.notices()
        self.assertEqual(first, [{"holder": "job scan #7", "since": "1970-01-12 13:46:40", "seconds": 12}])
        self.assertEqual(again, [{"holder": "job scan #7", "since": "1970-01-12 13:46:40", "seconds": 30}])

    def test_after_the_window_a_new_hold_starts_a_new_notice_and_an_old_one_ends(self):
        start = 1_000_000.0
        day = guard.NOTICE_WINDOW_SECONDS
        with mock.patch.object(guard, "NOTICE_SECONDS", 10.0):
            with mock.patch.object(guard.time, "time", return_value=start):
                guard.record("job scan #7", 12.0, 1)
                guard.record("POST /api/basket", 15.0, 1)
            with mock.patch.object(guard.time, "time", return_value=start + day - 1):
                self.assertEqual(len(guard.notices()), 2)
            with mock.patch.object(guard.time, "time", return_value=start + day):
                guard.record("job scan #7", 11.0, 1)
                self.assertEqual(guard.notices(),
                                 [{"holder": "job scan #7", "since": "1970-01-13 13:46:40", "seconds": 11}])


class LockedTest(_GuardBase):
    def test_database_is_locked_is_logged_with_who_holds_the_lock(self):
        with guard.holding_as("job scan #7"):
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute("SELECT 1").fetchone()
        caught = []

        def write_from_a_request():
            late = sqlite3.connect(db.DB_PATH, timeout=0.1, factory=guard.GuardedConnection)
            try:
                late.execute("INSERT INTO guard_probe (x) VALUES (1)")
            except sqlite3.OperationalError as exc:
                caught.append(exc)
                guard.log_if_locked(exc, "POST /api/basket")
            finally:
                late.close()

        with self.assertLogs(_LOGGER, logging.WARNING) as logs:
            thread = threading.Thread(target=write_from_a_request)
            thread.start()
            thread.join(5)
        self.conn.rollback()
        self.assertEqual(len(caught), 1)
        self.assertRegex(logs.records[0].getMessage(),
                         r"^database is locked in POST /api/basket; write lock held by job scan #7 for \d+\.\d s$")

    def test_another_error_is_not_logged(self):
        with self.assertNoLogs(_LOGGER, logging.WARNING):
            guard.log_if_locked(sqlite3.OperationalError("no such table: x"), "GET /")
            guard.log_if_locked(ValueError("database is locked"), "GET /")


class LabelTest(_GuardBase):
    def test_a_request_is_named_by_its_method_and_route_rule_not_its_url(self):
        with main.app.test_request_context("/api/devices/42?x=1", method="PATCH"):
            # Named before every other hook runs: the login check after it refuses this one.
            with self.assertRaises(Unauthorized):
                main.app.preprocess_request()
            self.assertEqual(guard._holder.get(), "PATCH /api/devices/<int:device_id>")
            main.app.do_teardown_request()
            self.assertIsNone(guard._holder.get())

    def test_a_job_is_named_by_its_type_and_id(self):
        def slow(payload, report=None):
            conn = db.get_conn()
            try:
                self._hold(conn, 0.0)   # no sleep: the test run's own guard flags one inside a job
                conn.commit()
            finally:
                conn.close()

        jobs.register("demo", slow)
        job_id = jobs.enqueue(self.conn, "demo")
        with mock.patch.object(guard, "LOG_SECONDS", 0.0), self.assertLogs(_LOGGER, logging.WARNING) as logs:
            self.assertTrue(jobs.run_one())
        held_by = [r.getMessage() for r in logs.records]
        self.assertTrue(any(m.endswith(f" by job demo #{job_id} (1 statement(s))") for m in held_by), held_by)
        self.assertIsNone(guard._holder.get())

    def test_a_job_failing_on_a_locked_database_logs_who_held_it(self):
        def locked(payload, report=None):
            raise sqlite3.OperationalError("database is locked")

        jobs.register("demo", locked)
        job_id = jobs.enqueue(self.conn, "demo")
        with self.assertLogs(_LOGGER, logging.WARNING) as logs, self.assertLogs("jobs", logging.ERROR):
            jobs.run_one()
        self.assertTrue(any(r.getMessage().startswith(f"database is locked in job demo #{job_id}; ")
                            for r in logs.records), [r.getMessage() for r in logs.records])


if __name__ == "__main__":
    unittest.main()
