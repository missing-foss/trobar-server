#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""lastfm's refused-key record: which answers mark a key refused, which
clear it, and that the key itself is never what is kept.

Mocks requests -- no network access.

    python3 -m unittest test_lastfm_refused -v
"""
import unittest
from unittest import mock

import requests

import lastfm


def _resp(body, status=200):
    r = mock.Mock()
    r.status_code = status
    if isinstance(body, Exception):
        r.json.side_effect = body
    else:
        r.json.return_value = body
    r.raise_for_status.side_effect = requests.HTTPError(str(status)) if status >= 400 else None
    return r


_REFUSED = {"error": 26, "message": "Suspended API key - Access for your account has been suspended"}
_INVALID = {"error": 10, "message": "Invalid API key - You must be granted a valid key by last.fm"}
# As Last.fm answered a key without Pro on 2026-12-01, with an HTTP 403.
_NO_PRO = {"error": 33, "message": "Pro Required - The owner of this API key must have an active Pro subscription to call this method"}
_NO_USER = {"error": 6, "message": "User not found"}
_TOP = {"topalbums": {"album": [{"name": "Odelay", "artist": {"name": "Beck"}, "playcount": "3"}]}}


class RefusedKeyTests(unittest.TestCase):
    def setUp(self):
        lastfm._refused.clear()
        self.addCleanup(lastfm._refused.clear)
        lastfm.history_cache.clear()
        self.addCleanup(lastfm.history_cache.clear)

    def _top(self, key, resp):
        with mock.patch("requests.get", return_value=resp):
            return lastfm.top_albums("alice", key)

    def test_a_suspended_or_invalid_key_is_refused_and_the_call_fails(self):
        for body in (_REFUSED, _INVALID, _NO_PRO):
            with self.subTest(body["error"]):
                lastfm._refused.clear()
                lastfm.history_cache.clear()
                self.assertIsNone(self._top("k1", _resp(body)))
                self.assertTrue(lastfm.key_refused("k1"))

    def test_a_refusal_sent_as_http_403_is_read_from_its_body(self):
        self.assertIsNone(self._top("k1", _resp(_INVALID, status=403)))
        self.assertTrue(lastfm.key_refused("k1"))

    def test_a_key_without_pro_is_refused_not_logged_as_unrecognised(self):
        lastfm._unrecognised_403.clear()
        self.assertIsNone(self._top("k1", _resp(_NO_PRO, status=403)))
        self.assertTrue(lastfm.key_refused("k1"))
        self.assertEqual(set(), lastfm._unrecognised_403)

    def test_another_error_fails_the_call_without_calling_the_key_refused(self):
        self.assertIsNone(self._top("k1", _resp(_NO_USER)))
        self.assertFalse(lastfm.key_refused("k1"))

    def test_a_server_error_without_a_json_body_says_nothing_about_the_key(self):
        self.assertIsNone(self._top("k1", _resp(ValueError("not json"), status=502)))
        self.assertFalse(lastfm.key_refused("k1"))

    def test_a_good_answer_clears_the_refusal(self):
        self._top("k1", _resp(_REFUSED))
        lastfm.history_cache.clear()
        self.assertEqual(len(self._top("k1", _resp(_TOP))), 1)
        self.assertFalse(lastfm.key_refused("k1"))

    def test_one_keys_refusal_says_nothing_about_another(self):
        self._top("k1", _resp(_REFUSED))
        self.assertFalse(lastfm.key_refused("k2"))
        self.assertFalse(lastfm.key_refused(""))

    def test_the_key_itself_is_not_kept(self):
        self._top("secret-key-value", _resp(_REFUSED))
        self.assertNotIn("secret-key-value", repr(lastfm._refused))

    def test_a_refusal_is_tried_again_after_the_recheck_window(self):
        with mock.patch.object(lastfm, "monotonic", return_value=1000.0):
            self._top("k1", _resp(_REFUSED))
        with mock.patch.object(lastfm, "monotonic", return_value=1000.0 + lastfm._REFUSED_RECHECK_S - 1):
            self.assertTrue(lastfm.key_refused("k1"))
        with mock.patch.object(lastfm, "monotonic", return_value=1000.0 + lastfm._REFUSED_RECHECK_S + 1):
            self.assertFalse(lastfm.key_refused("k1"))

    def test_every_read_call_notes_a_refusal(self):
        calls = {
            "check_connection": lambda: lastfm.check_connection("alice", "k1"),
            "similar_artists": lambda: lastfm.similar_artists("Beck", "k1"),
            "top_tracks": lambda: lastfm.top_tracks("alice", "k1"),
            "recent_tracks": lambda: lastfm.recent_tracks("alice", "k1"),
        }
        for name, call in calls.items():
            with self.subTest(name):
                lastfm._refused.clear()
                lastfm.history_cache.clear()
                with mock.patch("requests.get", return_value=_resp(_REFUSED)):
                    call()
                self.assertTrue(lastfm.key_refused("k1"))

    def test_an_unrecognised_403_is_logged_once_without_the_key(self):
        lastfm._unrecognised_403.clear()
        self.addCleanup(lastfm._unrecognised_403.clear)
        pro = {"error": 99, "message": "Pro required"}
        with self.assertLogs("lastfm", level="WARNING") as logs:
            self._top("secret-key-value", _resp(pro, status=403))
            lastfm.history_cache.clear()
            self._top("secret-key-value", _resp(pro, status=403))
        unrecognised = [m for m in logs.output if "unrecognised" in m]
        self.assertEqual(len(unrecognised), 1)
        self.assertIn("Pro required", unrecognised[0])
        self.assertNotIn("secret-key-value", "\n".join(logs.output))
        self.assertFalse(lastfm.key_refused("secret-key-value"))

    def test_linking_notes_a_refused_app_key(self):
        with mock.patch("requests.post", return_value=_resp(_REFUSED, status=403)):
            self.assertIsNone(lastfm.get_session("app-key", "secret", "token"))
        self.assertTrue(lastfm.key_refused("app-key"))


if __name__ == "__main__":
    unittest.main()
