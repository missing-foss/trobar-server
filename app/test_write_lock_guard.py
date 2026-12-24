# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""write_lock_guard: a long hold on SQLite's write lock is logged with its
holder and counted per kind of holder, the time spent waiting for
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
        for name, value in (("LOG_SECONDS", 0.2), ("SLOW_SECONDS", 0.4)):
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
        self.assertEqual(guard.slow_saves()["kinds"], [])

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


class SlowSavesTest(_GuardBase):
    START = 1_000_000.0 * 3600   # a whole hour

    def _at(self, seconds_later):
        return mock.patch.object(guard.time, "time", return_value=self.START + seconds_later)

    def setUp(self):
        super().setUp()
        for name, value in (("SLOW_SECONDS", 10.0), ("_started", self.START)):
            patch = mock.patch.object(guard, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_real_hold_past_the_threshold_is_counted_and_a_shorter_one_only_logged(self):
        with mock.patch.object(guard, "SLOW_SECONDS", 0.4), self.assertLogs(_LOGGER, logging.WARNING) as logs:
            for seconds in (0.25, 0.5):
                with guard.holding_as("job library_scan #7"):
                    self._hold(self.conn, seconds)
                    self.conn.commit()
        self.assertEqual(len(logs.records), 2)
        self.assertEqual([(k["kind"], k["count"]) for k in guard.slow_saves()["kinds"]], [("library_scan", 1)])

    def test_every_run_of_a_job_counts_under_its_kind(self):
        with self._at(0):
            guard.record("job playlist_sync #5561", 12.4, 3)
            guard.record("job library_scan #7", 11.0, 3)
        with self._at(7200):
            guard.record("job playlist_sync #5593", 19.7, 3)
            guard.record("job playlist_sync #5594", 10.0, 3)
            self.assertEqual([(k["kind"], k["count"], k["longest"]) for k in guard.slow_saves()["kinds"]],
                             [("playlist_sync", 3, 19), ("library_scan", 1, 11)])
            self.assertEqual(guard.slow_saves()["kinds"][0]["last_at"], guard._utc(self.START + 7200))

    def test_requests_count_together_and_so_does_unlabelled_code(self):
        with self._at(0):
            guard.record("POST /api/basket", 12.0, 1)
            guard.record("PATCH /api/devices/<int:device_id>", 12.0, 1)
            guard.record("unlabelled (scanner.main)", 12.0, 1)
            self.assertEqual([(k["kind"], k["count"]) for k in guard.slow_saves()["kinds"]],
                             [("request", 2), ("other", 1)])

    def test_the_summary_says_since_when_it_counts_and_forgets_after_a_week(self):
        with self._at(60):
            guard.record("job library_scan #7", 12.0, 1)
            self.assertEqual(guard.slow_saves()["since"], guard._utc(self.START))
        with self._at(guard.SUMMARY_SECONDS + 1800):
            self.assertEqual(len(guard.slow_saves()["kinds"]), 1, "within the hour it is counted in")
        with self._at(guard.SUMMARY_SECONDS + 3600):
            guard.record("job playlist_sync #8", 12.0, 1)
            self.assertEqual([k["kind"] for k in guard.slow_saves()["kinds"]], ["playlist_sync"])
            self.assertEqual(guard.slow_saves()["since"], guard._utc(self.START + 3600))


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

    def test_a_job_stopped_by_a_locked_database_is_tried_again(self):
        tries = []

        def locked_once(payload, report=None):
            tries.append(1)
            if len(tries) == 1:
                raise sqlite3.OperationalError("database is locked")

        jobs.register("demo", locked_once)
        job_id = jobs.enqueue(self.conn, "demo")
        with self.assertLogs(_LOGGER, logging.WARNING), self.assertLogs("jobs", logging.ERROR):
            jobs.run_one()
        row = self.conn.execute("SELECT state, last_error FROM jobs WHERE id = ?", (job_id,)).fetchone()
        self.assertEqual(tuple(row), ("queued", jobs.LOCKED_ERROR))
        self.conn.execute("UPDATE jobs SET run_after = NULL")
        self.conn.commit()
        jobs.run_one()
        self.assertEqual(self.conn.execute("SELECT state FROM jobs").fetchone()["state"], "done")

    def _run_with_outcome_locked(self, times):
        """Run a job that works, with its outcome refused `times` times."""
        jobs.register("demo", lambda payload, report=None: {"n": 1})
        jobs.enqueue(self.conn, "demo")
        real = jobs._finish
        refused: list[int] = []

        def finish(conn, job_id, result):
            if len(refused) < times:
                refused.append(1)
                raise sqlite3.OperationalError("database is locked")
            real(conn, job_id, result)

        with mock.patch.object(jobs, "_finish", finish), self.assertLogs("jobs", logging.WARNING):
            jobs.run_one()

    def test_a_job_whose_outcome_could_not_be_saved_saves_it_again(self):
        self._run_with_outcome_locked(jobs._SETTLE_TRIES - 1)
        self.assertEqual(self.conn.execute("SELECT state FROM jobs").fetchone()["state"], "done")

    def test_another_database_error_on_an_outcome_is_not_retried(self):
        tries: list[int] = []

        def broken(_conn):
            tries.append(1)
            raise sqlite3.OperationalError("no such table: jobs")

        with self.assertRaises(sqlite3.OperationalError):
            jobs._settle(broken)
        self.assertEqual(tries, [1])

    def test_a_jobs_outcome_is_not_retried_for_ever(self):
        with self.assertRaises(sqlite3.OperationalError):
            self._run_with_outcome_locked(jobs._SETTLE_TRIES)


class LockedRequestTest(_GuardBase):
    """What the web page and the apps hear when their save gave up waiting."""

    def _answer(self, method, exc, path="/api/library/stats"):
        with main.app.test_request_context(path, method=method):
            return main.app.handle_user_exception(exc)

    def test_a_change_says_it_was_not_saved(self):
        with self.assertLogs(_LOGGER, logging.WARNING) as logs:
            response, status = self._answer("POST", sqlite3.OperationalError("database is locked"))
        self.assertEqual((status, response.get_json()), (503, {"error": "Not saved. Try again.", "code": "database_busy"}))
        self.assertIn("database is locked in POST", logs.records[0].getMessage())

    def test_a_read_does_not_say_something_was_not_saved(self):
        with self.assertLogs(_LOGGER, logging.WARNING):
            response, status = self._answer("GET", sqlite3.OperationalError("database is locked"))
        self.assertEqual((status, response.get_json()["error"]),
                         (503, "The server is busy. Try again in a moment."))

    def test_the_count_of_a_rule_does_not_say_something_was_not_saved(self):
        with self.assertLogs(_LOGGER, logging.WARNING):
            response, status = self._answer("POST", sqlite3.OperationalError("database is locked"),
                                            path="/api/provider/playlists/rule/count")
        self.assertEqual((status, response.get_json()),
                         (503, {"error": "The server is busy. Try again in a moment.", "code": "database_busy"}))

    def test_a_page_outside_the_api_is_not_answered_in_json(self):
        with self.assertRaises(sqlite3.OperationalError):
            self._answer("GET", sqlite3.OperationalError("database is locked"), path="/")

    def test_any_other_database_error_stays_an_error(self):
        with self.assertRaises(sqlite3.OperationalError):
            self._answer("POST", sqlite3.OperationalError("no such table: x"))


if __name__ == "__main__":
    unittest.main()
