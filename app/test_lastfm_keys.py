#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""lastfm_keys: the person's own Last.fm key first, the server's otherwise,
and the server's instead of a refused own key, never silently.

    python3 -m unittest test_lastfm_keys -v
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db
import lastfm
import lastfm_keys


class ReadKeyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("DATA_DIR", Path(tmp.name)), ("DB_PATH", Path(tmp.name) / "t.db")):
            patcher = mock.patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        db.init_db()
        self.conn = db.get_conn()
        self.addCleanup(self.conn.close)
        lastfm._refused.clear()
        self.addCleanup(lastfm._refused.clear)

    def _refuse(self, key):
        lastfm._note_answer(key, {"error": 26, "message": "Suspended API key"})

    def test_the_persons_own_key_comes_first(self):
        db.set_config(self.conn, "lastfm_api_key_default", "server-key")
        self.assertEqual(lastfm_keys.read_key(self.conn, "own-key"), ("own-key", "own", False))

    def test_without_one_the_servers_key_is_used(self):
        db.set_config(self.conn, "lastfm_api_key_default", "server-key")
        self.assertEqual(lastfm_keys.read_key(self.conn, None), ("server-key", "server", False))
        self.assertEqual(lastfm_keys.read_key(self.conn, ""), ("server-key", "server", False))

    def test_with_neither_the_key_is_empty_and_counts_as_the_servers(self):
        self.assertEqual(lastfm_keys.read_key(self.conn, None), ("", "server", False))

    def test_a_refused_own_key_falls_back_to_the_servers_and_says_so(self):
        db.set_config(self.conn, "lastfm_api_key_default", "server-key")
        self._refuse("own-key")
        choice = lastfm_keys.read_key(self.conn, "own-key")
        self.assertEqual(choice, ("server-key", "server", True))
        self.assertIsNone(lastfm_keys.refused(choice))

    def test_no_fallback_when_the_servers_key_is_refused_too(self):
        db.set_config(self.conn, "lastfm_api_key_default", "server-key")
        self._refuse("own-key")
        self._refuse("server-key")
        choice = lastfm_keys.read_key(self.conn, "own-key")
        self.assertEqual(choice, ("own-key", "own", False))
        self.assertEqual(lastfm_keys.refused(choice), "own")

    def test_no_fallback_when_there_is_no_server_key(self):
        self._refuse("own-key")
        choice = lastfm_keys.read_key(self.conn, "own-key")
        self.assertEqual(choice, ("own-key", "own", False))
        self.assertEqual(lastfm_keys.refused(choice), "own")

    def test_a_fallback_key_refused_as_well_is_reported_as_the_persons_own(self):
        db.set_config(self.conn, "lastfm_api_key_default", "server-key")
        self._refuse("own-key")
        choice = lastfm_keys.read_key(self.conn, "own-key")
        self.assertTrue(choice.fell_back)
        self._refuse("server-key")
        self.assertEqual(lastfm_keys.refused(choice), "own")

    def test_a_refused_server_key_is_reported_as_the_servers(self):
        db.set_config(self.conn, "lastfm_api_key_default", "server-key")
        self._refuse("server-key")
        self.assertEqual(lastfm_keys.refused(lastfm_keys.read_key(self.conn, None)), "server")

    def test_a_server_key_only_in_the_environment_is_fallen_back_to_too(self):
        with mock.patch.object(lastfm, "LASTFM_API_KEY", "env-key"):
            self._refuse("own-key")
            self.assertEqual(lastfm_keys.server_key(self.conn), "env-key")
            self.assertEqual(lastfm_keys.read_key(self.conn, "own-key"), ("env-key", "server", True))

    def test_the_env_key_stands_in_for_an_empty_server_key(self):
        with mock.patch.object(lastfm, "LASTFM_API_KEY", "env-key"):
            self._refuse("env-key")
            self.assertEqual(lastfm_keys.refused(lastfm_keys.read_key(self.conn, None)), "server")


if __name__ == "__main__":
    unittest.main()
