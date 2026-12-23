# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for plex_link.py: Connect Plex (a PIN at plex.tv, then the one
server's token from resources), the pick between servers, and the end of a
connection. plex.tv and the Plex server are mocked: nothing here reaches them.

    python3 -m unittest test_plex_link -v      # from app/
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

import db
import plex_client
import plex_link

ACCOUNT_TOKEN = "account-token-whole-account"
LIVING_TOKEN = "server-token-living-room"
BOB_TOKEN = "server-token-bob"
PLEX_URL = "http://192.168.1.10:32400"


def _resp(body, status=200):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = body
    r.content = b"{}"
    if status >= 400:
        r.raise_for_status.side_effect = plex_link.requests.HTTPError(f"{status}")
    return r


def _pin(token=None, expires_in=timedelta(minutes=30)):
    expires = (datetime.now(timezone.utc) + expires_in).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": 4242, "code": "abcdefghijklmnopqrstuvwxy", "authToken": token, "expiresAt": expires,
            "expiresIn": 1800, "product": "Trobar"}


LIVING = {"name": "Living room", "provides": "server", "clientIdentifier": "machine-living",
          "accessToken": LIVING_TOKEN, "owned": True, "sourceTitle": None}
BOBS = {"name": "Bob's server", "provides": "server", "clientIdentifier": "machine-bob",
        "accessToken": BOB_TOKEN, "owned": False, "sourceTitle": "bob"}
PLAYER = {"name": "A phone", "provides": "client,player", "clientIdentifier": "phone", "accessToken": "x"}


class FakePlexTv:
    """plex.tv's pins, user and resources, as requests.request sees them."""

    def __init__(self, resources=(LIVING,), approved=True, user="alice"):
        self.resources = None if resources is None else list(resources)
        self.approved = approved
        self.user = user
        self.calls = []

    def __call__(self, method, url, headers=None, params=None, timeout=None):
        self.calls.append((method, url, dict(headers or {}), dict(params or {})))
        if method == "POST" and url == plex_link._PINS_URL:
            return _resp(_pin())
        if method == "GET" and url.startswith(plex_link._PINS_URL + "/"):
            return _resp(_pin(ACCOUNT_TOKEN if self.approved else None))
        if url == plex_link._RESOURCES_URL:
            if self.resources is None:
                return _resp({"error": "down"}, 503)
            return _resp(self.resources)
        if url == plex_link._USER_URL:
            return _resp({"username": self.user, "uuid": f"uuid-{self.user}"})
        raise AssertionError(f"unexpected call {method} {url}")


def _identity(machine):
    """requests.get as the Plex server at PLEX_URL answers /identity."""
    def get(url, headers=None, params=None, timeout=None):
        if machine is None:
            raise plex_link.requests.ConnectionError()
        return _resp({"MediaContainer": {"machineIdentifier": machine}})
    return get


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="trobar-test-plex-link-")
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
        patcher = mock.patch.object(plex_link, "watch")
        self.watch = patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _restore(orig):
        db.DATA_DIR, db.DB_PATH = orig

    def raw_config(self):
        return {r["key"]: r["value"] for r in self.conn.execute("SELECT key, value FROM app_config")}

    def connect(self, plextv=None, url=PLEX_URL):
        plextv = plextv or FakePlexTv()
        with mock.patch("plex_link.requests.request", side_effect=plextv):
            plex_link.request_pin(self.conn, url)
        return plextv

    def check(self, plextv, machine_at_url="machine-living"):
        with mock.patch("plex_link.requests.request", side_effect=plextv), \
                mock.patch("plex_link.requests.get", side_effect=_identity(machine_at_url)):
            return plex_link.check_pending(self.conn)

    def connected(self, plextv=None, machine_at_url="machine-living"):
        plextv = self.connect(plextv)
        self.assertEqual(self.check(plextv, machine_at_url), "connected")
        return plextv


class ConnectTests(_Base):
    def test_connect_asks_for_a_strong_pin_as_trobar_with_one_client_identifier(self):
        plextv = self.connect()
        method, url, headers, params = plextv.calls[0]
        self.assertEqual((method, url, params), ("POST", plex_link._PINS_URL, {"strong": "true"}))
        self.assertEqual(headers["X-Plex-Product"], "Trobar")
        first = headers["X-Plex-Client-Identifier"]
        self.assertTrue(first)
        plextv = self.connect()
        # The PIN can only be polled with the identifier that made it: one per install.
        self.assertEqual(plextv.calls[0][2]["X-Plex-Client-Identifier"], first)
        self.watch.assert_called()

    def test_waiting_shows_where_to_allow_trobar_and_until_when(self):
        self.connect()
        found = plex_link.state(self.conn)
        self.assertEqual(found["state"], "pending")
        self.assertTrue(found["url"].startswith("https://app.plex.tv/auth#?clientID="))
        self.assertIn("code=abcdefghijklmnopqrstuvwxy", found["url"])
        self.assertIn("context%5Bdevice%5D%5Bproduct%5D=Trobar", found["url"])
        self.assertIsNotNone(plex_link._parse_time(found["expires"]))

    def test_not_allowed_yet_stays_pending(self):
        plextv = self.connect(FakePlexTv(approved=False))
        self.assertEqual(self.check(plextv), "pending")
        # The poll sends the same client identifier and no token.
        _, url, headers, _ = plextv.calls[-1]
        self.assertEqual(url, f"{plex_link._PINS_URL}/4242")
        self.assertNotIn("X-Plex-Token", headers)

    def test_an_expired_pin_goes_back_to_connect(self):
        plextv = FakePlexTv(approved=False)
        with mock.patch("plex_link.requests.request", side_effect=lambda *a, **k: _resp(_pin(expires_in=timedelta(seconds=-1)))):
            plex_link.request_pin(self.conn, PLEX_URL)
        self.assertEqual(self.check(plextv), "none")

    def test_a_pin_answer_without_its_fields_is_an_error(self):
        with mock.patch("plex_link.requests.request", return_value=_resp({"id": 1})), \
                self.assertRaises(plex_link.LinkError):
            plex_link.request_pin(self.conn, PLEX_URL)
        self.assertEqual(plex_link.state(self.conn)["state"], "none")

    def test_no_answer_from_plex_tv_is_an_error(self):
        with mock.patch("plex_link.requests.request", side_effect=plex_link.requests.ConnectionError()), \
                self.assertRaises(plex_link.LinkError):
            plex_link.request_pin(self.conn, PLEX_URL)


class ApprovedTests(_Base):
    def test_allowed_keeps_only_the_one_servers_token_encrypted(self):
        plextv = self.connected(FakePlexTv(resources=[PLAYER, LIVING]))
        self.assertEqual(plex_link.token(self.conn), LIVING_TOKEN)
        found = plex_link.state(self.conn)
        self.assertEqual((found["state"], found["account"], found["server_name"]),
                         ("connected", "alice", "Living room"))
        stored = json.dumps(self.raw_config())
        self.assertNotIn(LIVING_TOKEN, stored)
        self.assertNotIn(ACCOUNT_TOKEN, stored)
        self.assertNotIn(LIVING_TOKEN, json.dumps(found))
        # resources was asked with the account token, in a header.
        resources = next(c for c in plextv.calls if c[1] == plex_link._RESOURCES_URL)
        self.assertEqual(resources[2]["X-Plex-Token"], ACCOUNT_TOKEN)
        self.assertNotIn(ACCOUNT_TOKEN, json.dumps(resources[3]))

    def test_connecting_saves_the_url_and_replaces_a_pasted_token(self):
        db.set_config(self.conn, "plex_token", "pasted")
        db.set_config(self.conn, "plex_url", "http://old:32400")
        self.conn.commit()
        self.connected()
        self.assertEqual(db.get_config(self.conn, "plex_url"), PLEX_URL)
        self.assertIsNone(db.get_config(self.conn, "plex_token"))

    def test_the_server_answering_at_the_url_wins_among_several(self):
        self.connect(FakePlexTv(resources=[LIVING, BOBS]))
        self.assertEqual(self.check(FakePlexTv(resources=[LIVING, BOBS]), "machine-bob"), "connected")
        self.assertEqual(plex_link.token(self.conn), BOB_TOKEN)

    def test_one_server_is_taken_even_when_the_url_does_not_answer(self):
        self.connect()
        self.assertEqual(self.check(FakePlexTv(), machine_at_url=None), "connected")
        self.assertEqual(plex_link.token(self.conn), LIVING_TOKEN)

    def test_several_servers_and_none_at_the_url_asks_which(self):
        plextv = FakePlexTv(resources=[LIVING, BOBS])
        self.connect(plextv)
        self.assertEqual(self.check(plextv, machine_at_url="machine-other"), "choose")
        found = plex_link.state(self.conn)
        self.assertEqual(found["account"], "alice")
        self.assertEqual(found["servers"], [
            {"id": "machine-living", "name": "Living room", "owned": True, "owner": ""},
            {"id": "machine-bob", "name": "Bob's server", "owned": False, "owner": "bob"}])
        stored = json.dumps(self.raw_config())
        for token in (LIVING_TOKEN, BOB_TOKEN, ACCOUNT_TOKEN):
            self.assertNotIn(token, stored)
        self.assertIsNone(plex_link.linked_token(self.conn))
        self.assertTrue(plex_link.choose(self.conn, "machine-bob"))
        self.assertEqual(plex_link.token(self.conn), BOB_TOKEN)
        self.assertEqual(plex_link.state(self.conn)["server_name"], "Bob's server")
        self.assertNotIn("plex_link_choice", self.raw_config())

    def test_a_server_not_on_offer_is_not_taken(self):
        plextv = FakePlexTv(resources=[LIVING, BOBS])
        self.connect(plextv)
        self.check(plextv, machine_at_url=None)
        self.assertFalse(plex_link.choose(self.conn, "machine-elsewhere"))
        self.assertEqual(plex_link.state(self.conn)["state"], "choose")

    def test_an_expired_choice_is_dropped(self):
        plextv = FakePlexTv(resources=[LIVING, BOBS])
        self.connect(plextv)
        self.check(plextv, machine_at_url=None)
        later = datetime.now(timezone.utc) + timedelta(minutes=plex_link.CHOICE_MINUTES + 1)
        with mock.patch("plex_link._now", return_value=later):
            self.assertFalse(plex_link.choose(self.conn, "machine-living"))
        self.assertEqual(plex_link.state(self.conn)["state"], "none")

    def test_an_account_with_no_server_says_so(self):
        plextv = FakePlexTv(resources=[PLAYER])
        self.connect(plextv)
        self.assertEqual(self.check(plextv), "no_server")
        self.assertIsNone(plex_link.linked_token(self.conn))

    def test_resources_not_read_goes_back_to_connect(self):
        plextv = FakePlexTv(resources=None)
        self.connect(plextv)
        with self.assertLogs("plex_link", "WARNING") as logs:
            self.assertEqual(self.check(plextv), "none")
        self.assertNotIn(ACCOUNT_TOKEN, "\n".join(logs.output))

    def test_a_disconnect_while_plex_tv_answers_wins(self):
        plextv = FakePlexTv()
        self.connect(plextv)
        real = plex_link._servers

        def servers_then_cancel(*args):
            found = real(*args)
            other = db.get_conn()
            try:
                plex_link.disconnect(other)
            finally:
                other.close()
            return found
        with mock.patch("plex_link._servers", side_effect=servers_then_cancel):
            self.assertEqual(self.check(plextv), "none")
        self.assertIsNone(plex_link.linked_token(self.conn))


class EndedTests(_Base):
    def test_a_401_from_its_own_server_ends_the_connection(self):
        self.connected()
        with mock.patch("plex_link.requests.get", side_effect=_identity("machine-living")):
            self.assertTrue(plex_link.token_refused(self.conn, LIVING_TOKEN))
        self.assertEqual(plex_link.state(self.conn)["state"], "ended")
        self.assertEqual(plex_link.token(self.conn), "")

    def test_a_401_from_another_server_at_the_url_ends_nothing(self):
        self.connected()
        with mock.patch("plex_link.requests.get", side_effect=_identity("machine-other")):
            self.assertFalse(plex_link.token_refused(self.conn, LIVING_TOKEN))
        self.assertEqual(plex_link.state(self.conn)["state"], "connected")

    def test_no_answer_from_the_server_ends_nothing(self):
        self.connected()
        with mock.patch("plex_link.requests.get", side_effect=_identity(None)):
            self.assertFalse(plex_link.token_refused(self.conn, LIVING_TOKEN))
        self.assertEqual(plex_link.state(self.conn)["state"], "connected")

    def test_a_refused_pasted_token_is_not_a_connection_ending(self):
        db.set_config(self.conn, "plex_token", "pasted")
        self.conn.commit()
        with mock.patch("plex_link.requests.get", side_effect=_identity("machine-living")) as get:
            self.assertFalse(plex_link.token_refused(self.conn, "pasted"))
        get.assert_not_called()
        self.assertEqual(plex_link.state(self.conn)["state"], "pasted")

    def test_the_library_source_reads_with_the_connected_token_and_a_401_ends_it(self):
        self.connected()
        db.set_config(self.conn, "provider", "plex")
        self.conn.commit()
        self.assertEqual(plex_client._current_config(), (PLEX_URL, LIVING_TOKEN))

        def server(url, headers=None, params=None, timeout=None):
            if url.endswith("/identity") and "X-Plex-Token" not in (headers or {}):
                return _resp({"MediaContainer": {"machineIdentifier": "machine-living"}})
            self.assertEqual(headers["X-Plex-Token"], LIVING_TOKEN)
            return _resp({}, 401)
        with mock.patch("requests.get", side_effect=server):
            self.assertEqual(plex_client.status()["state"], "disconnected")
        self.assertEqual(plex_link.state(self.conn)["state"], "ended")
        self.assertEqual(plex_client._current_config(), (PLEX_URL, ""))


class PasteAndDisconnectTests(_Base):
    def test_pasting_replaces_a_connected_token(self):
        self.connected()
        plex_link.set_pasted(self.conn, PLEX_URL, "pasted")
        self.assertEqual(plex_link.state(self.conn)["state"], "pasted")
        self.assertEqual(plex_link.token(self.conn), "pasted")
        self.assertNotIn("plex_linked_token", self.raw_config())

    def test_disconnect_forgets_the_token_and_a_pending_pin(self):
        self.connected()
        plex_link.disconnect(self.conn)
        self.assertEqual(plex_link.state(self.conn)["state"], "none")
        self.connect()
        plex_link.disconnect(self.conn)
        self.assertEqual(plex_link.state(self.conn)["state"], "none")
        self.assertFalse([k for k in self.raw_config() if k.startswith("plex_link")])

    def test_a_token_that_cannot_be_decrypted_reads_as_not_connected(self):
        self.connected()
        db.set_config(self.conn, "plex_linked_token", "v1:garbage")
        self.conn.commit()
        self.assertEqual(plex_link.token(self.conn), "")
        self.assertNotEqual(plex_link.state(self.conn)["state"], "connected")


class WatcherTests(_Base):
    def test_resume_watches_only_a_pending_pin(self):
        plex_link.resume(self.conn)
        self.watch.assert_not_called()
        self.connect()
        self.watch.reset_mock()
        plex_link.resume(self.conn)
        self.watch.assert_called_once()

    def test_the_watch_loop_stops_once_connected(self):
        self.connect()
        plextv = FakePlexTv()
        with mock.patch("plex_link.requests.request", side_effect=plextv), \
                mock.patch("plex_link.requests.get", side_effect=_identity("machine-living")), \
                mock.patch.object(plex_link, "POLL_SECONDS", 0):
            plex_link._stop.clear()
            plex_link._watch_loop()
        self.assertEqual(plex_link.state(self.conn)["state"], "connected")

    def test_the_watch_loop_ends_at_the_pins_expiry_even_when_every_round_fails(self):
        self.connect()
        expires = datetime.fromisoformat(plex_link.state(self.conn)["expires"])
        thread = threading.Thread(target=plex_link._watch_loop, daemon=True)
        with mock.patch.object(plex_link, "check_pending", side_effect=RuntimeError("plex.tv down")) as check, \
                mock.patch.object(plex_link, "_now", return_value=expires + timedelta(seconds=5)), \
                mock.patch.object(plex_link, "POLL_SECONDS", 0.01), \
                self.assertLogs("plex_link", "ERROR"):
            plex_link._stop.clear()
            thread.start()
            thread.join(1.5)
            alive = thread.is_alive()
            plex_link._stop.set()
            thread.join(1.5)
        self.assertFalse(alive, "the watcher kept asking after the PIN expired")
        self.assertEqual(check.call_count, 1)


class MirrorSlotTests(_Base):
    """The mirror target's connection: the same flow under its own keys."""
    MIRROR_URL = "http://192.168.1.20:32400"

    def connect_mirror(self, plextv=None, machine_at_url="machine-living"):
        plextv = plextv or FakePlexTv()
        with mock.patch("plex_link.requests.request", side_effect=plextv), \
                mock.patch("plex_link.requests.get", side_effect=_identity(machine_at_url)):
            plex_link.request_pin(self.conn, self.MIRROR_URL, plex_link.MIRROR)
            return plex_link.check_pending(self.conn, plex_link.MIRROR)

    def test_connecting_the_mirror_keeps_its_own_token_and_url_and_leaves_the_source_alone(self):
        db.set_config(self.conn, "plex_url", PLEX_URL)
        db.set_config(self.conn, "plex_token", "pasted-source-token")
        self.conn.commit()
        self.assertEqual(self.connect_mirror(), "connected")
        self.assertEqual(plex_link.token(self.conn, plex_link.MIRROR), LIVING_TOKEN)
        self.assertEqual(db.get_config(self.conn, "mirror_plex_url"), self.MIRROR_URL)
        self.assertEqual(db.get_config(self.conn, "mirror_plex_linked_server"), "machine-living")
        # The source keeps its pasted token and URL, and is not connected.
        self.assertEqual(plex_link.token(self.conn), "pasted-source-token")
        self.assertEqual(db.get_config(self.conn, "plex_url"), PLEX_URL)
        self.assertEqual(plex_link.state(self.conn)["state"], "pasted")
        self.assertEqual(db.get_mirror_plex_config(), (self.MIRROR_URL, LIVING_TOKEN))
        # Encrypted at rest, like the source's.
        self.assertNotIn(LIVING_TOKEN, "".join(self.raw_config().values()))

    def test_the_mirror_replaces_its_own_pasted_token(self):
        db.set_config(self.conn, "mirror_plex_url", self.MIRROR_URL)
        db.set_config(self.conn, "mirror_plex_token", "pasted-mirror-token")
        self.conn.commit()
        self.assertEqual(plex_link.state(self.conn, plex_link.MIRROR)["state"], "pasted")
        self.connect_mirror()
        self.assertIsNone(db.get_config(self.conn, "mirror_plex_token"))
        self.assertEqual(plex_link.state(self.conn, plex_link.MIRROR)["state"], "connected")

    def test_both_slots_share_one_client_identifier(self):
        plextv = FakePlexTv()
        self.connect(plextv)
        self.connect_mirror(plextv)
        ids = {headers["X-Plex-Client-Identifier"] for _, _, headers, _ in plextv.calls}
        self.assertEqual(len(ids), 1)

    def test_a_refused_mirror_token_ends_the_mirror_only(self):
        self.connected()
        self.connect_mirror()
        with mock.patch("plex_link.requests.get", side_effect=_identity("machine-living")):
            self.assertTrue(plex_link.token_refused(self.conn, LIVING_TOKEN, plex_link.MIRROR))
        self.assertEqual(plex_link.state(self.conn, plex_link.MIRROR)["state"], "ended")
        self.assertEqual(plex_link.state(self.conn)["state"], "connected")
        self.assertIsNone(db.get_mirror_plex_config())

    def test_disconnecting_or_pasting_on_the_mirror_leaves_the_source_connected(self):
        self.connected()
        self.connect_mirror()
        plex_link.disconnect(self.conn, plex_link.MIRROR)
        self.assertEqual(plex_link.state(self.conn, plex_link.MIRROR)["state"], "none")
        self.assertEqual(plex_link.token(self.conn), LIVING_TOKEN)
        self.connect_mirror()
        plex_link.set_pasted(self.conn, self.MIRROR_URL, "pasted-mirror-token", plex_link.MIRROR)
        self.assertEqual(plex_link.state(self.conn, plex_link.MIRROR)["state"], "pasted")
        self.assertEqual(plex_link.state(self.conn)["state"], "connected")

    def test_a_pick_between_servers_is_kept_per_slot(self):
        plextv = FakePlexTv(resources=(LIVING, BOBS))
        self.assertEqual(self.connect_mirror(plextv, machine_at_url=None), "choose")
        self.assertEqual(plex_link.state(self.conn)["state"], "none")
        self.assertFalse(plex_link.choose(self.conn, "machine-bob"))
        self.assertTrue(plex_link.choose(self.conn, "machine-bob", plex_link.MIRROR))
        self.assertEqual(plex_link.token(self.conn, plex_link.MIRROR), BOB_TOKEN)

    def test_a_401_on_a_mirror_call_ends_the_mirror_connection_through_plex_client(self):
        self.connected()
        self.connect_mirror()
        self.assertEqual(db.get_mirror_plex_config(), (self.MIRROR_URL, LIVING_TOKEN))
        refused = _resp(None, 401)
        refused.headers = {"Content-Type": "text/html"}
        with mock.patch("plex_client.requests.request", return_value=refused), \
                mock.patch("plex_link.requests.get", side_effect=_identity("machine-living")):
            self.assertEqual(plex_client.mirror_status()["state"], "disconnected")
        self.assertEqual(plex_link.state(self.conn, plex_link.MIRROR)["state"], "ended")
        self.assertIsNone(db.get_mirror_plex_config())
        self.assertEqual(plex_link.state(self.conn)["state"], "connected")


class TwoSlotWatcherTests(_Base):
    def test_resume_watches_a_pin_pending_for_the_mirror(self):
        with mock.patch("plex_link.requests.request", side_effect=FakePlexTv()):
            plex_link.request_pin(self.conn, PLEX_URL, plex_link.MIRROR)
        self.watch.reset_mock()
        plex_link.resume(self.conn)
        self.watch.assert_called_once()

    def test_the_watch_loop_serves_both_slots_and_stops_once_neither_waits(self):
        plextv = FakePlexTv()
        with mock.patch("plex_link.requests.request", side_effect=plextv):
            plex_link.request_pin(self.conn, PLEX_URL)
            plex_link.request_pin(self.conn, PLEX_URL, plex_link.MIRROR)
        # In a thread with a time limit: a loop that skips a slot would
        # otherwise poll until that slot's PIN expires, 30 minutes on.
        thread = threading.Thread(target=plex_link._watch_loop, daemon=True)
        with mock.patch("plex_link.requests.request", side_effect=plextv), \
                mock.patch("plex_link.requests.get", side_effect=_identity("machine-living")), \
                mock.patch.object(plex_link, "POLL_SECONDS", 0.01):
            plex_link._stop.clear()
            thread.start()
            thread.join(5)
            alive = thread.is_alive()
            plex_link._stop.set()
            thread.join(5)
        self.assertFalse(alive, "the watcher was still polling 5 s on")
        self.assertEqual(plex_link.state(self.conn)["state"], "connected")
        self.assertEqual(plex_link.state(self.conn, plex_link.MIRROR)["state"], "connected")
        self.assertIsNone(plex_link._watcher)

    def test_the_watch_loop_keeps_going_while_one_slot_still_waits(self):
        with mock.patch("plex_link.requests.request", side_effect=FakePlexTv()):
            plex_link.request_pin(self.conn, PLEX_URL)
            plex_link.request_pin(self.conn, PLEX_URL, plex_link.MIRROR)
        rounds = []

        def approve_source_only(conn, slot=plex_link.SOURCE):
            rounds.append(slot.name)
            if slot is plex_link.SOURCE:
                plex_link._delete(conn, slot.pending)
                conn.commit()
            if len(rounds) >= 6:
                plex_link._stop.set()
            return "pending"

        # In a thread with a time limit, so a loop that skips the mirror
        # fails here instead of polling the source's slot forever.
        thread = threading.Thread(target=plex_link._watch_loop, daemon=True)
        with mock.patch.object(plex_link, "check_pending", side_effect=approve_source_only), \
                mock.patch.object(plex_link, "POLL_SECONDS", 0.01):
            plex_link._stop.clear()
            thread.start()
            thread.join(5)
            plex_link._stop.set()
            thread.join(5)
        self.assertEqual(rounds, ["source", "mirror", "mirror", "mirror", "mirror", "mirror"])


if __name__ == "__main__":
    unittest.main()
