# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for jellyfin_link.py: Jellyfin's Quick Connect for the library
source (a code, its approval, the user's token), and the end of a
connection. The Jellyfin server is mocked: nothing here reaches one.

    python3 -m unittest test_jellyfin_link -v      # from app/
"""
import os
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import db
import jellyfin_client
import jellyfin_link

URL = "http://192.168.1.10:8096"
SECRET = "f" * 64
TOKEN = "user-token-bob"
SERVER_ID = "server-living"
BOB_ID = "user-bob"


def _resp(body, status=200):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = body
    r.content = b"{}" if body is not None else b""
    if status >= 400:
        r.raise_for_status.side_effect = jellyfin_link.requests.HTTPError(f"{status}")
    return r


class FakeJellyfin:
    """The Jellyfin server's Quick Connect, sessions and the source's reads,
    as requests.request sees them."""

    def __init__(self, approved=True, enabled=True, exchange_status=200, known=True):
        self.approved = approved
        self.enabled = enabled
        self.exchange_status = exchange_status
        self.known = known
        self.token_refused = False
        self.calls = []

    def __call__(self, method, url, headers=None, params=None, json=None, timeout=None):
        self.calls.append((method, url, dict(headers or {}), dict(params or {}), json))
        path = url[len(URL):]
        if method == "POST" and path == "/QuickConnect/Initiate":
            if not self.enabled:
                return _resp(None, 401)
            return _resp({"Code": "418093", "Secret": SECRET, "Authenticated": False})
        if method == "GET" and path == "/QuickConnect/Connect":
            assert params == {"secret": SECRET}
            if not self.known:
                return _resp(None, 404)
            return _resp({"Code": "418093", "Secret": SECRET, "Authenticated": self.approved})
        if method == "POST" and path == "/Users/AuthenticateWithQuickConnect":
            assert json == {"Secret": SECRET}
            if self.exchange_status != 200:
                return _resp(None, self.exchange_status)
            return _resp({"AccessToken": TOKEN, "ServerId": SERVER_ID, "User": {"Id": BOB_ID, "Name": "bob"}})
        if method == "POST" and path == "/Sessions/Logout":
            return _resp(None, 204)
        if self.token_refused:
            return _resp(None, 401)
        if method == "GET" and path == "/Users":
            return _resp([])
        if method == "GET" and path == f"/Users/{BOB_ID}":
            return _resp({"Id": BOB_ID, "Name": "bob"})
        raise AssertionError(f"unexpected call {method} {url}")

    def logouts(self):
        return [c for c in self.calls if c[1].endswith("/Sessions/Logout")]


def _info(server_id):
    """requests.get as the Jellyfin server at URL answers /System/Info/Public."""
    def get(url, headers=None, params=None, timeout=None):
        if server_id is None:
            raise jellyfin_link.requests.ConnectionError()
        return _resp({"Id": server_id, "ServerName": "living room"})
    return get


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="trobar-test-jellyfin-link-")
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
        patcher = mock.patch.object(jellyfin_link, "watch")
        self.watch = patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _restore(orig):
        db.DATA_DIR, db.DB_PATH = orig

    def raw_config(self):
        return {r["key"]: r["value"] for r in self.conn.execute("SELECT key, value FROM app_config")}

    def connect(self, server=None):
        server = server or FakeJellyfin()
        with mock.patch("jellyfin_link.requests.request", side_effect=server):
            jellyfin_link.request_code(self.conn, URL)
        return server

    def check(self, server, server_at=SERVER_ID):
        with mock.patch("jellyfin_link.requests.request", side_effect=server), \
                mock.patch("jellyfin_link.requests.get", side_effect=_info(server_at)):
            return jellyfin_link.check_pending(self.conn)

    def connected(self, server=None):
        server = self.connect(server)
        self.assertEqual(self.check(server), "connected")
        return server


class ConnectTests(_Base):
    def test_connect_asks_for_a_code_as_trobar_with_one_device_id_per_install(self):
        first = self.connect()
        second = self.connect()
        (method, url, headers, _p, _j), = first.calls
        self.assertEqual((method, url), ("POST", URL + "/QuickConnect/Initiate"))
        device = jellyfin_link.device_id(self.conn)
        self.assertRegex(device, r"^trobar-[0-9a-f-]{36}$")
        self.assertIn('Client="Trobar"', headers["Authorization"])
        self.assertIn(f'DeviceId="{device}"', headers["Authorization"])
        self.assertNotIn("Token=", headers["Authorization"])
        self.assertEqual(second.calls[0][2]["Authorization"], headers["Authorization"])

    def test_waiting_shows_the_code_and_its_expiry_but_never_the_secret(self):
        self.connect()
        found = jellyfin_link.state(self.conn)
        self.assertEqual(found["state"], "pending")
        self.assertEqual(found["code"], "418093")
        left = datetime.fromisoformat(found["expires"]) - jellyfin_link._now()
        self.assertTrue(timedelta(minutes=9) < left <= timedelta(minutes=10), left)
        self.assertNotIn(SECRET, repr(found))
        self.assertNotIn(SECRET, repr(self.raw_config()))

    def test_not_approved_yet_stays_pending(self):
        server = self.connect()
        server.approved = False
        self.assertEqual(self.check(server), "pending")

    def test_a_code_the_server_no_longer_knows_goes_back_to_connect(self):
        server = self.connect()
        server.known = False
        self.assertEqual(self.check(server), "none")

    def test_an_expired_code_goes_back_to_connect(self):
        server = self.connect()
        server.approved = False
        with mock.patch.object(jellyfin_link, "_now",
                               return_value=jellyfin_link._now() + timedelta(minutes=11)):
            self.assertEqual(self.check(server), "none")

    def test_quick_connect_turned_off_says_so(self):
        with mock.patch("jellyfin_link.requests.request", side_effect=FakeJellyfin(enabled=False)), \
                self.assertRaises(jellyfin_link.QuickConnectOff):
            jellyfin_link.request_code(self.conn, URL)
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "none")

    def test_an_answer_without_its_fields_is_an_error(self):
        with mock.patch("jellyfin_link.requests.request", return_value=_resp({"Code": "418093"})), \
                self.assertRaises(jellyfin_link.LinkError):
            jellyfin_link.request_code(self.conn, URL)

    def test_a_server_error_or_no_answer_is_an_error(self):
        for effect in (lambda *a, **k: _resp(None, 500), jellyfin_link.requests.ConnectionError()):
            with self.subTest(effect=effect), \
                    mock.patch("jellyfin_link.requests.request", side_effect=effect), \
                    self.assertRaises(jellyfin_link.LinkError) as raised:
                jellyfin_link.request_code(self.conn, URL)
            self.assertNotIsInstance(raised.exception, jellyfin_link.QuickConnectOff)


class ApprovedTests(_Base):
    def test_approved_keeps_the_users_token_encrypted_with_who_and_which_server(self):
        self.connected()
        raw = self.raw_config()
        self.assertNotIn(TOKEN, repr(raw))
        self.assertEqual(jellyfin_link.linked_token(self.conn), TOKEN)
        self.assertEqual(jellyfin_link.config(self.conn), (URL, TOKEN, BOB_ID))
        self.assertEqual(raw["jellyfin_linked_server"], SERVER_ID)
        found = jellyfin_link.state(self.conn)
        self.assertEqual((found["state"], found["account"]), ("connected", "bob"))
        self.assertNotIn(TOKEN, repr(found))
        self.assertNotIn("jellyfin_link_pending", raw)

    def test_connecting_saves_the_url_and_replaces_a_pasted_key(self):
        for key in jellyfin_link.PASTED:
            db.set_config(self.conn, key, "pasted")
        db.set_config(self.conn, "jellyfin_url", "http://old:8096")
        self.conn.commit()
        self.connected()
        raw = self.raw_config()
        self.assertEqual(raw["jellyfin_url"], URL)
        self.assertFalse([k for k in jellyfin_link.PASTED if k in raw])

    def test_a_failed_exchange_goes_back_to_connect_and_keeps_a_pasted_key(self):
        db.set_config(self.conn, "jellyfin_api_key", "pasted")
        self.conn.commit()
        server = self.connect(FakeJellyfin(exchange_status=401))
        self.assertEqual(self.check(server), "pasted")
        self.assertIsNone(jellyfin_link.linked_token(self.conn))

    def test_a_disconnect_while_the_server_answers_wins_and_signs_the_token_out(self):
        server = self.connect()
        real = server.__call__

        def disconnect_first(method, url, **kwargs):
            if url.endswith("/Users/AuthenticateWithQuickConnect"):
                jellyfin_link.disconnect(self.conn)
            return real(method, url, **kwargs)
        with mock.patch("jellyfin_link.requests.request", side_effect=disconnect_first), \
                mock.patch("jellyfin_link.requests.get", side_effect=_info(SERVER_ID)):
            self.assertEqual(jellyfin_link.check_pending(self.conn), "none")
        self.assertIsNone(jellyfin_link.linked_token(self.conn))
        (_m, _u, headers, _p, _j), = server.logouts()
        self.assertIn(f'Token="{TOKEN}"', headers["Authorization"])


class ConcurrentCheckTests(_Base):
    def test_a_check_made_while_the_secret_is_being_exchanged_does_not_exchange_it_again(self):
        # The page's check and the watcher can see the approval at once.
        # Two exchanges from one device would leave the first token dead.
        server = self.connect()
        real = server.__call__
        inner: list[str] = []

        def check_again_during_the_exchange(method, url, **kwargs):
            if url.endswith("/Users/AuthenticateWithQuickConnect") and not inner:
                inner.append(jellyfin_link.check_pending(self.conn))
            return real(method, url, **kwargs)
        with mock.patch("jellyfin_link.requests.request", side_effect=check_again_during_the_exchange), \
                mock.patch("jellyfin_link.requests.get", side_effect=_info(SERVER_ID)):
            self.assertEqual(jellyfin_link.check_pending(self.conn), "connected")
        self.assertEqual(inner, ["pending"])
        exchanges = [c for c in server.calls if c[1].endswith("/Users/AuthenticateWithQuickConnect")]
        self.assertEqual(len(exchanges), 1)
        self.assertEqual(server.logouts(), [])
        self.assertEqual(jellyfin_link.linked_token(self.conn), TOKEN)
        self.assertEqual(jellyfin_link._exchanging, set())


class EndedTests(_Base):
    def refuse(self, server_at=SERVER_ID, token=TOKEN):
        with mock.patch("jellyfin_link.requests.get", side_effect=_info(server_at)):
            return jellyfin_link.token_refused(self.conn, token)

    def test_a_401_from_its_own_server_ends_the_connection(self):
        self.connected()
        self.assertTrue(self.refuse())
        found = jellyfin_link.state(self.conn)
        self.assertEqual(found["state"], "ended")
        self.assertTrue(found["at"])
        self.assertFalse([k for k in jellyfin_link.CONNECTION_KEYS if k in self.raw_config()])

    def test_a_401_from_another_server_at_the_url_ends_nothing(self):
        self.connected()
        self.assertFalse(self.refuse(server_at="server-elsewhere"))
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "connected")

    def test_no_answer_from_the_server_ends_nothing(self):
        self.connected()
        self.assertFalse(self.refuse(server_at=None))
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "connected")

    def test_a_refused_pasted_key_is_not_a_connection_ending(self):
        db.set_config(self.conn, "jellyfin_api_key", "pasted")
        self.conn.commit()
        self.assertFalse(self.refuse(token="pasted"))
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "pasted")

    def test_a_new_connect_clears_the_ended_notice(self):
        self.connected()
        self.refuse()
        self.connect()
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "pending")
        self.assertNotIn("jellyfin_link_outcome", self.raw_config())


class SourceTests(_Base):
    """The library source reads through jellyfin_client with the connection."""

    def setUp(self):
        super().setUp()
        db.set_config(self.conn, "provider", "jellyfin")
        self.conn.commit()

    def test_the_source_reads_as_the_connected_user_from_this_installs_device(self):
        server = self.connected()
        self.assertEqual(jellyfin_client._current_config(), (URL, TOKEN, BOB_ID))
        server.calls.clear()
        with mock.patch("jellyfin_client.requests.request", side_effect=server):
            self.assertEqual(jellyfin_client.status()["state"], "paired")
        (_m, url, headers, _p, _j), = server.calls
        self.assertEqual(url, f"{URL}/Users/{BOB_ID}")
        device = jellyfin_link.device_id(self.conn)
        self.assertIn(f'Token="{TOKEN}"', headers["Authorization"])
        self.assertIn(f'DeviceId="{device}"', headers["Authorization"])

    def test_a_pasted_key_keeps_its_own_device_id(self):
        for key, value in zip(jellyfin_link.PASTED, ("api-key", "alice", "user-alice")):
            db.set_config(self.conn, key, value)
        db.set_config(self.conn, "jellyfin_url", URL)
        self.conn.commit()
        self.assertEqual(jellyfin_client._current_config(), (URL, "api-key", "user-alice"))
        seen = []

        def server(method, url, headers=None, **kwargs):
            seen.append(headers["Authorization"])
            return _resp({"Id": "user-alice"})
        with mock.patch("jellyfin_client.requests.request", side_effect=server):
            jellyfin_client.status()
        self.assertEqual(seen, ['MediaBrowser Token="api-key", Client="Trobar", Device="Trobar", '
                                'DeviceId="trobar", Version="1.0.0"'])

    def test_a_401_on_the_connected_token_ends_the_connection(self):
        server = self.connected()
        server.token_refused = True
        with mock.patch("jellyfin_client.requests.request", side_effect=server), \
                mock.patch("jellyfin_link.requests.get", side_effect=_info(SERVER_ID)), \
                self.assertLogs("jellyfin_client", "WARNING"):
            self.assertEqual(jellyfin_client.status()["state"], "disconnected")
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "ended")
        self.assertEqual(jellyfin_client._current_config(), (URL, "", ""))

    def test_another_members_playlists_are_never_asked_for_with_the_users_token(self):
        server = self.connected()
        server.calls.clear()
        with mock.patch("jellyfin_client.requests.request", side_effect=server):
            found = jellyfin_client.list_playlists(user_id="user-alice")
        self.assertEqual(found, {"status": "error", "reason": "members_need_api_key"})
        self.assertEqual(server.calls, [])

    def test_pasting_a_key_replaces_the_connection_and_signs_it_out(self):
        server = self.connected()
        # One requests module: this serves the sign-out and the key's checks.
        with mock.patch("jellyfin_link.requests.request", side_effect=server):
            jellyfin_client.reconnect(URL, "api-key", "alice")
        self.assertIsNone(jellyfin_link.linked_token(self.conn))
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "pasted")
        self.assertEqual(len(server.logouts()), 1)


class DisconnectTests(_Base):
    def test_disconnect_forgets_the_token_and_signs_it_out_from_this_device(self):
        server = self.connected()
        with mock.patch("jellyfin_link.requests.request", side_effect=server):
            jellyfin_link.disconnect(self.conn)
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "none")
        (method, url, headers, _p, _j), = server.logouts()
        self.assertEqual((method, url), ("POST", URL + "/Sessions/Logout"))
        self.assertIn(f'Token="{TOKEN}"', headers["Authorization"])
        self.assertIn(f'DeviceId="{jellyfin_link.device_id(self.conn)}"', headers["Authorization"])

    def test_disconnect_while_waiting_forgets_the_code_without_signing_out(self):
        server = self.connect()
        with mock.patch("jellyfin_link.requests.request", side_effect=server):
            jellyfin_link.disconnect(self.conn)
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "none")
        self.assertEqual(server.logouts(), [])

    def test_a_server_that_does_not_answer_still_disconnects(self):
        self.connected()
        with mock.patch("jellyfin_link.requests.request", side_effect=jellyfin_link.requests.ConnectionError()), \
                self.assertLogs("jellyfin_link", "WARNING"):
            jellyfin_link.disconnect(self.conn)
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "none")

    def test_a_token_that_cannot_be_decrypted_reads_as_not_connected(self):
        self.connected()
        db.set_config(self.conn, "jellyfin_linked_token", "v1:garbage")
        self.conn.commit()
        self.assertIsNone(jellyfin_link.config(self.conn))
        self.assertNotEqual(jellyfin_link.state(self.conn)["state"], "connected")


class WatcherTests(_Base):
    def test_resume_watches_only_a_pending_code(self):
        jellyfin_link.resume(self.conn)
        self.watch.assert_not_called()
        self.connect()
        self.watch.reset_mock()
        jellyfin_link.resume(self.conn)
        self.watch.assert_called_once()

    def test_the_watch_loop_stops_once_connected(self):
        server = self.connect()
        with mock.patch("jellyfin_link.requests.request", side_effect=server), \
                mock.patch("jellyfin_link.requests.get", side_effect=_info(SERVER_ID)), \
                mock.patch.object(jellyfin_link, "POLL_SECONDS", 0):
            jellyfin_link._stop.clear()
            jellyfin_link._watch_loop()
        self.assertEqual(jellyfin_link.state(self.conn)["state"], "connected")

    def test_the_watch_loop_ends_at_the_codes_expiry_even_when_every_round_fails(self):
        self.connect()
        expires = datetime.fromisoformat(jellyfin_link.state(self.conn)["expires"])
        thread = threading.Thread(target=jellyfin_link._watch_loop, daemon=True)
        with mock.patch.object(jellyfin_link, "check_pending", side_effect=RuntimeError("down")) as check, \
                mock.patch.object(jellyfin_link, "_now", return_value=expires + timedelta(seconds=5)), \
                mock.patch.object(jellyfin_link, "POLL_SECONDS", 0.01), \
                self.assertLogs("jellyfin_link", "ERROR"):
            jellyfin_link._stop.clear()
            thread.start()
            thread.join(1.5)
            alive = thread.is_alive()
            jellyfin_link._stop.set()
            thread.join(1.5)
        self.assertFalse(alive, "the watcher kept asking after the code expired")
        self.assertEqual(check.call_count, 1)


if __name__ == "__main__":
    unittest.main()
