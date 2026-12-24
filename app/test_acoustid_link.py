# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for acoustid_link.py: Connect AcoustID (request_link, link_status),
which key a lookup sends, and the watcher. requests.get is mocked: nothing
here reaches AcoustID.

    python3 -m unittest test_acoustid_link -v      # from app/
"""
import json
import os
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import acoustid_link
import db
import fingerprint

PENDING_KEY = "pendingkey"


def _resp(body):
    r = mock.Mock()
    r.json.return_value = body
    return r


def _link_answer(expires_in=timedelta(minutes=15)):
    expires = (datetime.now(timezone.utc) + expires_in).isoformat(timespec="seconds")
    return {"status": "ok", "user": {"apikey": PENDING_KEY, "link": {
        "code": "AB12-CD34", "url": "https://acoustid.org/link?code=AB12-CD34", "expires": expires}}}


def _status(state):
    return {"status": "ok", "key": {"state": state, "expires": "2027-01-01T00:00:00+00:00"}}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="trobar-test-acoustid-link-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        orig = db.DATA_DIR, db.DB_PATH
        self.addCleanup(self._restore, orig)
        os.environ.pop("TROBAR_CREDENTIAL_KEY_FILE", None)
        db.DATA_DIR = Path(self._tmp)
        db.DB_PATH = Path(self._tmp) / "music-sync.db"
        db.init_db()
        self.conn = db.get_conn()
        self.addCleanup(self.conn.close)
        # Connect starts the watcher; these tests drive check_pending themselves.
        self._watch_patcher = mock.patch.object(acoustid_link, "watch")
        self.watch = self._watch_patcher.start()
        self.addCleanup(self._watch_patcher.stop)

    @staticmethod
    def _restore(orig):
        db.DATA_DIR, db.DB_PATH = orig

    def config(self, **values):
        for key, value in values.items():
            db.set_config(self.conn, key, value)
        self.conn.commit()

    def connect(self, expires_in=timedelta(minutes=15)):
        with mock.patch("acoustid_link.requests.get", return_value=_resp(_link_answer(expires_in))) as get:
            acoustid_link.request_link(self.conn, "Trobar-nas", "https://music.example/#/admin")
        return get

    def check(self, state):
        with mock.patch("acoustid_link.requests.get", return_value=_resp(_status(state))) as get:
            acoustid_link.check_pending(self.conn)
        return get

    def raw_config(self):
        return {r["key"]: r["value"] for r in self.conn.execute("SELECT key, value FROM app_config")}


class LookupKeysTests(_Base):
    def test_no_key_at_all_means_no_lookup_even_with_the_shipped_key(self):
        self.assertIsNone(acoustid_link.lookup_keys(self.conn))

    def test_a_pasted_user_key_goes_with_the_shipped_application_key(self):
        self.config(acoustid_user_key="pasted")
        self.assertEqual(acoustid_link.lookup_keys(self.conn), (acoustid_link.SHIPPED_APP_KEY, "pasted"))

    def test_an_own_application_key_wins_and_looks_up_without_a_user_key(self):
        self.config(acoustid_api_key=" own ")
        self.assertEqual(acoustid_link.lookup_keys(self.conn), ("own", None))

    def test_a_pending_key_is_never_sent(self):
        self.connect()
        self.assertIsNone(acoustid_link.lookup_keys(self.conn))
        self.assertEqual(acoustid_link.state(self.conn)["state"], "pending")


class ConnectTests(_Base):
    def test_connect_sends_the_keys_in_headers_with_device_and_return_url(self):
        get = self.connect()
        _, kwargs = get.call_args
        self.assertEqual(get.call_args[0][0], "https://api.acoustid.org/v2/user/request_link")
        self.assertEqual(kwargs["headers"]["Acoustid-App-Key"], acoustid_link.SHIPPED_APP_KEY)
        self.assertEqual(kwargs["params"]["device"], "Trobar-nas")
        self.assertEqual(kwargs["params"]["return_url"], "https://music.example/#/admin")
        self.assertNotIn(acoustid_link.SHIPPED_APP_KEY, json.dumps(kwargs["params"]))
        self.watch.assert_called_once()

    def test_the_pending_key_is_stored_encrypted_and_its_code_shown(self):
        self.connect()
        self.assertNotIn(PENDING_KEY, json.dumps(self.raw_config()))
        found = acoustid_link.state(self.conn)
        self.assertEqual((found["state"], found["code"]), ("pending", "AB12-CD34"))

    def test_a_long_device_name_is_cut_to_acoustids_limit(self):
        with mock.patch("acoustid_link.requests.get", return_value=_resp(_link_answer())) as get:
            acoustid_link.request_link(self.conn, "x" * 150, None)
        self.assertEqual(len(get.call_args[1]["params"]["device"]), 100)
        self.assertNotIn("return_url", get.call_args[1]["params"])

    def test_an_answer_without_a_key_stores_nothing(self):
        broken = _link_answer()
        del broken["user"]["apikey"]
        with mock.patch("acoustid_link.requests.get", return_value=_resp(broken)):
            with self.assertRaises(acoustid_link.LinkError):
                acoustid_link.request_link(self.conn, "Trobar", None)
        self.assertEqual(acoustid_link.state(self.conn)["state"], "none")

    def test_a_link_off_acoustid_org_is_refused_and_nothing_is_stored(self):
        # The page opens this address in a tab of its own origin and shows it
        # as a link, so an answer must not be able to put a script there.
        for url in ("javascript:alert(document.cookie)", "data:text/html,<script>x</script>",
                    "http://acoustid.org/link?code=AB12", "https://evil.example/link",
                    "https://acoustid.org.evil.example/link", "https://user@acoustid.org/link",
                    "https://acoustid.org:8443/link", "//acoustid.org/link", "https://[::1/"):
            with self.subTest(url=url):
                answer = _link_answer()
                answer["user"]["link"]["url"] = url
                with mock.patch("acoustid_link.requests.get", return_value=_resp(answer)):
                    with self.assertRaises(acoustid_link.LinkError):
                        acoustid_link.request_link(self.conn, "Trobar", None)
                self.assertEqual(acoustid_link.state(self.conn)["state"], "none")
                self.watch.assert_not_called()

    def test_an_error_answer_is_a_link_error(self):
        with mock.patch("acoustid_link.requests.get", return_value=_resp({"status": "error", "error": {"code": 14}})):
            with self.assertRaisesRegex(acoustid_link.LinkError, "error 14"):
                acoustid_link.request_link(self.conn, "Trobar", None)


class CheckPendingTests(_Base):
    def test_approved_moves_the_key_in_and_replaces_a_pasted_one(self):
        self.config(acoustid_user_key="pasted")
        self.connect()
        get = self.check("approved")
        self.assertEqual(get.call_args[1]["headers"]["Acoustid-User-Key"], PENDING_KEY)
        self.assertEqual(acoustid_link.lookup_keys(self.conn), (acoustid_link.SHIPPED_APP_KEY, PENDING_KEY))
        found = acoustid_link.state(self.conn)
        self.assertEqual(found["state"], "connected")
        self.assertTrue(found["connected_at"])
        self.assertIsNone(db.get_config(self.conn, "acoustid_user_key"))
        self.assertNotIn(PENDING_KEY, json.dumps(self.raw_config()))

    def test_declined_and_revoked_drop_the_key_and_say_declined(self):
        for answer in ("declined", "revoked"):
            with self.subTest(answer=answer):
                self.connect()
                self.check(answer)
                self.assertEqual(acoustid_link.state(self.conn)["state"], "declined")
                self.assertIsNone(acoustid_link.lookup_keys(self.conn))

    def test_expired_and_unknown_go_back_to_connect(self):
        for answer in ("expired", "unknown"):
            with self.subTest(answer=answer):
                self.connect()
                self.check(answer)
                self.assertEqual(acoustid_link.state(self.conn)["state"], "none")

    def test_pending_stays_pending_until_its_time_is_up(self):
        self.connect()
        self.check("pending")
        self.assertEqual(acoustid_link.state(self.conn)["state"], "pending")
        self.connect(expires_in=timedelta(seconds=-1))
        self.check("pending")
        self.assertEqual(acoustid_link.state(self.conn)["state"], "none")

    def test_no_answer_keeps_waiting_while_there_is_time(self):
        self.connect()
        with mock.patch("acoustid_link.requests.get", side_effect=acoustid_link.requests.ConnectionError()):
            self.assertEqual(acoustid_link.check_pending(self.conn), "pending")

    def test_a_new_connect_clears_the_last_outcome(self):
        self.connect()
        self.check("declined")
        self.connect()
        self.assertEqual(acoustid_link.state(self.conn)["state"], "pending")


class ConnectedKeyTests(_Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.check("approved")

    def refused(self, answer):
        with mock.patch("acoustid_link.requests.get", return_value=_resp(_status(answer))):
            return acoustid_link.linked_key_refused(self.conn)

    def test_a_refusal_ends_the_connection_when_acoustid_says_it_is_gone(self):
        for answer in ("revoked", "expired", "unknown"):
            with self.subTest(answer=answer):
                self.connect()
                self.check("approved")
                self.assertTrue(self.refused(answer))
                self.assertEqual(acoustid_link.state(self.conn)["state"], "ended")
                self.assertIsNone(acoustid_link.lookup_keys(self.conn))

    def test_when_it_ended_is_kept_until_the_next_connect_paste_or_disconnect(self):
        # The bell's notice for an ended connection is told apart by this time.
        self.assertIsNone(acoustid_link.ended_at(self.conn))
        for undo in (lambda: self.connect(), lambda: acoustid_link.set_pasted_key(self.conn, "pasted"),
                     lambda: acoustid_link.disconnect(self.conn)):
            acoustid_link.set_pasted_key(self.conn, None)
            self.connect()
            self.check("approved")
            with mock.patch("acoustid_link._now", return_value=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)):
                self.assertTrue(self.refused("revoked"))
            self.assertEqual(acoustid_link.ended_at(self.conn), "2026-12-04T03:00:00+00:00")
            undo()
            self.assertIsNone(acoustid_link.ended_at(self.conn))
            self.assertFalse(any(k.startswith("acoustid_link_outcome") for k in self.raw_config()))

    def test_a_declined_link_has_no_ended_time(self):
        self.connect()
        self.check("declined")
        self.assertIsNone(acoustid_link.ended_at(self.conn))

    def test_a_refusal_of_a_key_still_approved_keeps_it(self):
        self.assertFalse(self.refused("approved"))
        self.assertEqual(acoustid_link.state(self.conn)["state"], "connected")

    def test_a_pasted_key_has_no_connection_to_check(self):
        acoustid_link.disconnect(self.conn)
        self.config(acoustid_user_key="pasted")
        with mock.patch("acoustid_link.requests.get") as get:
            self.assertFalse(acoustid_link.linked_key_refused(self.conn))
        get.assert_not_called()

    def test_another_application_key_ends_the_connection(self):
        acoustid_link.set_own_app_key(self.conn, "own")
        self.assertEqual(acoustid_link.state(self.conn)["state"], "ended")

    def test_saving_the_same_application_key_keeps_it(self):
        acoustid_link.set_own_app_key(self.conn, "  ")
        self.assertEqual(acoustid_link.state(self.conn)["state"], "connected")

    def test_a_pasted_key_replaces_it(self):
        acoustid_link.set_pasted_key(self.conn, " pasted ")
        self.assertEqual(acoustid_link.state(self.conn)["state"], "pasted")
        self.assertEqual(acoustid_link.lookup_keys(self.conn), (acoustid_link.SHIPPED_APP_KEY, "pasted"))

    def test_disconnect_forgets_it(self):
        acoustid_link.disconnect(self.conn)
        self.assertEqual(acoustid_link.state(self.conn)["state"], "none")
        self.assertFalse(any(k.startswith("acoustid_linked") for k in self.raw_config()))

    def test_a_pending_link_under_another_application_key_is_dropped(self):
        acoustid_link.disconnect(self.conn)
        self.connect()
        acoustid_link.set_own_app_key(self.conn, "own")
        self.assertEqual(acoustid_link.state(self.conn)["state"], "none")


class RaceTests(_Base):
    """An admin acting while link_status is being asked: the admin wins."""

    def other_conn(self):
        """The admin's own connection, as another request thread has."""
        conn = db.get_conn()
        self.addCleanup(conn.close)
        return conn

    def held_call(self, run, answer):
        """Runs `run` on its own connection with link_status held, takes the
        admin's action while it waits, then lets AcoustID answer `answer`."""
        asked, release = threading.Event(), threading.Event()

        def held(*_args, **_kwargs):
            asked.set()
            release.wait(5)
            return _resp(_status(answer))

        result = {}

        def worker():
            conn = db.get_conn()
            try:
                result["value"] = run(conn)
            finally:
                conn.close()

        with mock.patch("acoustid_link.requests.get", side_effect=held):
            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(asked.wait(5))
            yield
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.result = result.get("value")

    def test_a_disconnect_during_the_call_is_not_undone(self):
        self.connect()
        for _ in self.held_call(acoustid_link.check_pending, "approved"):
            acoustid_link.disconnect(self.other_conn())
        self.assertEqual(acoustid_link.state(self.conn)["state"], "none")
        self.assertIsNone(acoustid_link.linked_key(self.conn))

    def test_a_key_pasted_during_the_call_is_kept(self):
        self.connect()
        for _ in self.held_call(acoustid_link.check_pending, "approved"):
            acoustid_link.set_pasted_key(self.other_conn(), "pasted")
        self.assertEqual(acoustid_link.state(self.conn)["state"], "pasted")
        self.assertEqual(acoustid_link.lookup_keys(self.conn), (acoustid_link.SHIPPED_APP_KEY, "pasted"))

    def test_a_new_connect_during_the_call_is_not_taken_for_the_old_one(self):
        self.connect()
        for _ in self.held_call(acoustid_link.check_pending, "declined"):
            other = self.other_conn()
            record = json.loads(db.get_config(other, "acoustid_link_pending") or "{}")
            db.set_config(other, "acoustid_link_pending", json.dumps({**record, "code": "NEW1-CODE"}))
            other.commit()
        self.assertEqual(acoustid_link.state(self.conn)["code"], "NEW1-CODE")

    def test_a_disconnect_waits_for_a_write_already_under_way(self):
        # The lock, not the re-read: check_pending is held between its re-read
        # and its write, and a disconnect made then must come after the write.
        self.connect()
        in_write, release = threading.Event(), threading.Event()
        encrypt = acoustid_link.credential_store.encrypt

        def held_encrypt(*args):
            in_write.set()
            release.wait(5)
            return encrypt(*args)

        def checker():
            conn = db.get_conn()
            try:
                acoustid_link.check_pending(conn)
            finally:
                conn.close()

        def disconnecter():
            conn = db.get_conn()
            try:
                acoustid_link.disconnect(conn)
            finally:
                conn.close()

        with mock.patch("acoustid_link.requests.get", return_value=_resp(_status("approved"))), \
                mock.patch.object(acoustid_link.credential_store, "encrypt", side_effect=held_encrypt):
            first = threading.Thread(target=checker)
            first.start()
            self.assertTrue(in_write.wait(5))
            second = threading.Thread(target=disconnecter)
            second.start()
            second.join(1)  # with the lock it waits here; without it, it is done
            release.set()
            first.join(5)
            second.join(5)
        self.assertEqual(acoustid_link.state(self.conn)["state"], "none")
        self.assertIsNone(acoustid_link.linked_key(self.conn))

    def test_without_a_race_the_held_call_connects(self):
        # Control: the same shape, no action taken during the call.
        self.connect()
        for _ in self.held_call(acoustid_link.check_pending, "approved"):
            pass
        self.assertEqual(acoustid_link.linked_key(self.conn), PENDING_KEY)

    def test_a_connection_replaced_during_the_refusal_check_is_not_ended(self):
        self.connect()
        self.check("approved")
        for _ in self.held_call(acoustid_link.linked_key_refused, "revoked"):
            acoustid_link.set_pasted_key(self.other_conn(), "pasted")
        self.assertFalse(self.result)
        self.assertEqual(acoustid_link.state(self.conn)["state"], "pasted")


class FingerprintRefusalTests(_Base):
    """fingerprint.py on error 6 with a connected key."""

    def setUp(self):
        super().setUp()
        self.connect()
        self.check("approved")
        self.addCleanup(self._release_lock)

    @staticmethod
    def _release_lock():
        if fingerprint._FINGERPRINT_LOCK.locked():
            fingerprint._FINGERPRINT_LOCK.release()

    def run_refused(self, answer):
        with mock.patch.object(fingerprint, "_resolve_pending_fingerprints",
                               side_effect=fingerprint.KeyRefused(6, "invalid user API key")), \
                mock.patch("acoustid_link.requests.get", return_value=_resp(_status(answer))):
            with self.assertRaises(fingerprint.KeyRefused):
                fingerprint.resolve_pending_fingerprints()

    def test_an_ended_connection_is_not_reported_as_a_refused_key(self):
        self.run_refused("revoked")
        self.assertIsNone(fingerprint.refusal(self.conn))
        self.assertEqual(acoustid_link.state(self.conn)["state"], "ended")

    def test_a_connected_key_still_approved_is_a_refused_user_key(self):
        self.run_refused("approved")
        self.assertEqual(fingerprint.refusal(self.conn), {"key": "user", "code": 6})

    def test_the_shipped_key_alone_looks_nothing_up(self):
        acoustid_link.disconnect(self.conn)
        with mock.patch.object(fingerprint, "_resolve_pending_fingerprints") as resolve:
            self.assertTrue(fingerprint.resolve_pending_fingerprints().get("no_api_key"))
        resolve.assert_not_called()

    def test_a_refusal_of_the_shipped_application_key_is_shown(self):
        with mock.patch.object(fingerprint, "_resolve_pending_fingerprints",
                               side_effect=fingerprint.KeyRefused(4, "invalid API key")):
            with self.assertRaises(fingerprint.KeyRefused):
                fingerprint.resolve_pending_fingerprints()
        self.assertEqual(fingerprint.refusal(self.conn), {"key": "app", "code": 4})


class WatcherTests(_Base):
    def setUp(self):
        super().setUp()
        self._watch_patcher.stop()  # the real watcher, here
        self.addCleanup(acoustid_link.stop_watching)

    def test_the_watcher_connects_once_approved_and_stops(self):
        with mock.patch.object(acoustid_link, "POLL_SECONDS", 0.05), \
                mock.patch("acoustid_link.requests.get", side_effect=[
                    _resp(_link_answer()), _resp(_status("pending")), _resp(_status("approved"))]) as get:
            acoustid_link.request_link(self.conn, "Trobar", None)
            watcher = acoustid_link._watcher
            assert watcher is not None
            watcher.join(5)
            self.assertFalse(watcher.is_alive())
        self.assertEqual(get.call_count, 3)
        self.assertEqual(acoustid_link.state(self.conn)["state"], "connected")

    def test_the_watcher_stops_at_the_links_expiry_even_when_every_round_fails(self):
        db.set_config(self.conn, "acoustid_link_pending", json.dumps(
            {"code": "x", "expires": datetime.now(timezone.utc).isoformat()}))
        self.conn.commit()
        with mock.patch.object(acoustid_link, "POLL_SECONDS", 0.05), \
                mock.patch.object(acoustid_link, "check_pending", side_effect=RuntimeError("database is locked")) as check:
            acoustid_link.watch()
            watcher = acoustid_link._watcher
            assert watcher is not None
            watcher.join(5)
            self.assertFalse(watcher.is_alive())
        self.assertGreaterEqual(check.call_count, 1)

    def test_resume_watches_only_a_pending_link(self):
        with mock.patch.object(acoustid_link, "watch") as watch:
            acoustid_link.resume(self.conn)
            watch.assert_not_called()
            db.set_config(self.conn, "acoustid_link_pending", json.dumps({"code": "x"}))
            acoustid_link.resume(self.conn)
            watch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
