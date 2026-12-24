# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""GET /api/notifications and its dismissals: each kind reaches the people it
concerns and nobody else, and a dismissed one comes back when the problem
does."""

import re
from datetime import datetime, timezone
import unittest
from pathlib import Path
from unittest import mock

from test_routes import _RouteTestBase, _login  # noqa: F401  (also sets DATA_DIR)

import acoustid_link
import credential_store
import db
import jobs
import js_i18n
import main
import notification_text
import notifications
import settings
import source_health
import spotify_expiry
import sync_state
import write_lock_guard


class _NotificationBase(_RouteTestBase):
    def setUp(self):
        super().setUp()
        notifications.clear_cache()
        self.addCleanup(notifications.clear_cache)
        write_lock_guard.reset()
        self.addCleanup(write_lock_guard.reset)
        self.provider = {"state": "paired", "provider": "roon"}
        self.targets: dict[str, dict] = {}  # name -> status dict; unset ones are not set up
        self.history: dict[str, dict] = {}
        self.history_calls = 0
        self.connection_calls = 0

        class Provider:
            def status(inner):
                self.connection_calls += 1
                return self.provider

        def target(name):
            return lambda: self.targets.get(name, {"state": "disconnected", "url": ""})

        def history(user_id):
            self.history_calls += 1
            return self.history

        for patch in (
            mock.patch.object(notifications, "_active_provider", lambda conn: Provider()),
            mock.patch.object(notifications.subsonic_client, "mirror_status", target("subsonic")),
            mock.patch.object(notifications.jellyfin_client, "mirror_status", target("jellyfin")),
            mock.patch.object(notifications.emby_client, "mirror_status", target("emby")),
            mock.patch.object(notifications.lidarr_client, "status", target("lidarr")),
            mock.patch.object(notifications.music_assistant_client, "status", target("music_assistant")),
            mock.patch.object(notifications, "history_answers", history),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def _get(self, user_id):
        _login(self.client, user_id)
        r = self.client.get("/api/notifications")
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def _keys(self, user_id):
        d = self._get(user_id)
        return [n["key"] for n in d["mine"]], [n["key"] for n in d["server"]]

    def _source(self, key, kind, provider, user_id=None, alerting=1, since="2026-12-01 03:00:00",
                subscription_id=None):
        self.conn.execute(
            "INSERT INTO source_health (key, kind, provider, user_id, subscription_id, consecutive_failures, "
            "failing_since, last_seen_at, alerting) VALUES (?, ?, ?, ?, ?, 3, ?, datetime('now'), ?)",
            (key, kind, provider, user_id, subscription_id, since, alerting))
        self.conn.commit()

    def _job(self, job_type, state, finished_at, last_error=None):
        cur = self.conn.execute(
            "INSERT INTO jobs (type, state, attempts, last_error, finished_at) VALUES (?, ?, 3, ?, ?)",
            (job_type, state, last_error, finished_at))
        self.conn.commit()
        return cur.lastrowid


class NotificationTests(_NotificationBase):
    def test_nothing_to_say_is_two_empty_lists(self):
        self.assertEqual(self._get(self.owner), {"mine": [], "server": []})
        self.assertEqual(self._get(self.admin), {"mine": [], "server": []})

    def test_a_members_failing_listing_is_theirs_alone_and_names_no_one(self):
        self._source("member_listing:jellyfin:%d:" % self.owner, source_health.MEMBER_LISTING, "jellyfin", self.owner)
        mine, server = self._keys(self.owner)
        self.assertEqual(len(mine), 1)
        self.assertEqual(server, [])
        n = self._get(self.owner)["mine"][0]
        self.assertNotIn("account", n["params"])
        self.assertEqual(n["target"]["tab"], "profile")
        self.assertEqual(self._keys(self.other), ([], []))
        # The admin sees it among the server's, with the account named.
        _mine, server = self._keys(self.admin)
        self.assertEqual(server, mine)
        self.assertEqual(self._get(self.admin)["server"][0]["params"]["account"], "owner")

    def test_a_members_failing_public_link_is_for_admins_only(self):
        # A public link's rows carry the member who added it, as its owner.
        cur = self.conn.execute(
            "INSERT INTO playlist_subscriptions (owner_user_id, provider, external_id, url, title) "
            "VALUES (?, 'ytmusic', 'PL1', 'https://music.example/PL1', 'Road Mix')", (self.owner,))
        sub_id = cur.lastrowid
        assert sub_id is not None
        key = "public_link:ytmusic:%d:%d" % (self.owner, sub_id)
        self._source(key, source_health.PUBLIC_LINK, "ytmusic", self.owner, subscription_id=sub_id)
        self.assertEqual(self._keys(self.owner), ([], []))
        notes = self._get(self.admin)["server"]
        self.assertEqual([n["key"] for n in notes], ["source:" + key])
        self.assertEqual(notes[0]["params"]["account"], "Road Mix")

    def test_a_source_not_yet_alerting_says_nothing(self):
        self._source("library_source:roon::", source_health.LIBRARY_SOURCE, "roon", alerting=0)
        self.assertEqual(self._keys(self.admin), ([], []))

    def test_the_library_source_is_for_admins_only(self):
        self._source("library_source:roon::", source_health.LIBRARY_SOURCE, "roon")
        self.assertEqual(self._keys(self.owner), ([], []))
        self.assertEqual(self._keys(self.admin), ([], ["source:library_source:roon::"]))

    def test_an_admins_own_account_is_in_mine_not_twice(self):
        key = "linked_account:spotify:%d:" % self.admin
        self._source(key, source_health.LINKED_ACCOUNT, "spotify", self.admin)
        self.assertEqual(self._keys(self.admin), (["source:" + key], []))

    def test_dismissed_until_it_happens_again(self):
        self._source("library_source:roon::", source_health.LIBRARY_SOURCE, "roon")
        n = self._get(self.admin)["server"][0]
        r = self.client.post("/api/notifications/dismiss", json={"key": n["key"], "instance": n["instance"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._keys(self.admin), ([], []))
        # Dismissed for that admin only.
        second = self._make_user("carol", is_admin=True)
        self.assertEqual(len(self._keys(second)[1]), 1)
        # It clears, then fails again: a new start time, so it shows again.
        self.conn.execute("UPDATE source_health SET failing_since = '2026-12-04 03:00:00'")
        self.conn.commit()
        self.assertEqual(len(self._keys(self.admin)[1]), 1)

    def test_a_dismissed_count_shows_again_when_it_changes(self):
        device_id, _ = sync_state.create_device(self.conn, self.owner, "Pixel", "phone")
        self.conn.execute("UPDATE devices SET unknown_track_count = 4 WHERE id = ?", (device_id,))
        self.conn.commit()
        n = self._get(self.owner)["mine"][0]
        self.client.post("/api/notifications/dismiss", json={"key": n["key"], "instance": n["instance"]})
        self.assertEqual(self._keys(self.owner), ([], []))
        self.conn.execute("UPDATE devices SET unknown_track_count = 5 WHERE id = ?", (device_id,))
        self.conn.commit()
        self.assertEqual(self._keys(self.owner), ([n["key"]], []))

    def test_dismiss_refuses_a_malformed_body(self):
        _login(self.client, self.owner)
        for body in ({}, {"key": "a"}, {"key": 1, "instance": "1"}, {"key": "", "instance": "1"},
                     {"key": "a" * 201, "instance": "1"}):
            self.assertEqual(self.client.post("/api/notifications/dismiss", json=body).status_code, 400, body)

    def test_a_failed_job_says_its_error_on_one_line(self):
        self._job("library_scan", "failed", "2026-12-04 01:00:00", "OSError: gone\n  at the disk" + "x" * 300)
        error = self._get(self.admin)["server"][0]["params"]["error"]
        self.assertTrue(error.startswith("OSError: gone at the disk"))
        self.assertEqual(len(error), 200)

    def test_a_failing_source_says_how_many_runs(self):
        self._source("member_listing:jellyfin:%d:" % self.owner, source_health.MEMBER_LISTING, "jellyfin", self.owner)
        self.assertEqual(self._get(self.owner)["mine"][0]["params"]["runs"], 3)
        self.assertEqual(self._get(self.admin)["server"][0]["params"]["runs"], 3)

    def test_a_failed_job_until_a_later_one_of_its_type_succeeds(self):
        failed = self._job("library_scan", "failed", "2026-12-04 01:00:00", "OSError: gone")
        self.assertEqual(self._keys(self.owner), ([], []))
        self.assertEqual(self._keys(self.admin), ([], ["job:%d" % failed]))
        self._job("library_scan", "done", "2026-12-04 00:00:00")
        self.assertEqual(self._keys(self.admin), ([], ["job:%d" % failed]), "an earlier success answers nothing")
        self._job("other_job", "done", "2026-12-04 02:00:00")
        self.assertEqual(self._keys(self.admin), ([], ["job:%d" % failed]), "another type answers nothing")
        self._job("library_scan", "done", "2026-12-04 02:00:00")
        self.assertEqual(self._keys(self.admin), ([], []))

    def _running(self, started_ago: int, progress_ago: int | None = None, attempts: int = 1):
        cur = self.conn.execute(
            "INSERT INTO jobs (type, state, attempts, started_at, progress_at) VALUES ('library_scan', 'running', ?, "
            "datetime('now', ?), CASE WHEN ? IS NULL THEN NULL ELSE datetime('now', ?) END)",
            (attempts, f"-{started_ago} minutes", progress_ago, f"-{progress_ago} minutes"))
        self.conn.commit()
        return cur.lastrowid

    def test_a_running_job_with_no_progress_for_30_minutes_is_stuck(self):
        quiet = self._running(31)
        self._running(29)
        moving = self._running(120, progress_ago=2)
        stalled = self._running(120, progress_ago=31)
        self.assertEqual(self._keys(self.owner), ([], []))
        notes = self._get(self.admin)["server"]
        self.assertEqual(sorted(n["key"] for n in notes), sorted(["job:%d:stuck" % quiet, "job:%d:stuck" % stalled]))
        self.assertNotIn("job:%d:stuck" % moving, [n["key"] for n in notes])
        self.assertEqual({n["kind"] for n in notes}, {"job_stuck"})

    def test_only_a_running_job_can_be_stuck(self):
        for state in ("queued", "done", "failed", "cancelled"):
            job = self._running(40)
            self.conn.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, job))
        self.conn.commit()
        self.assertNotIn("job_stuck", [n["kind"] for n in self._get(self.admin)["server"]])

    def test_a_stuck_job_dismissed_shows_again_on_its_next_attempt(self):
        job = self._running(40)
        n = self._get(self.admin)["server"][0]
        self.client.post("/api/notifications/dismiss", json={"key": n["key"], "instance": n["instance"]})
        self.assertEqual(self._keys(self.admin), ([], []))
        self.conn.execute("UPDATE jobs SET attempts = 2 WHERE id = ?", (job,))
        self.conn.commit()
        self.assertEqual(self._keys(self.admin), ([], ["job:%d:stuck" % job]))

    def _paste_user_key(self):
        db.set_config(self.conn, acoustid_link.PASTED_USER_KEY, "pasted-example")
        self.conn.commit()

    def _connect(self, at: str):
        db.set_config(self.conn, acoustid_link._LINKED, credential_store.encrypt("linked-example", 0, acoustid_link._LINKED))
        db.set_config(self.conn, acoustid_link._LINKED_AT, at)
        self.conn.commit()

    def test_a_busy_database_notifies_nobody(self):
        with self.assertLogs("write_lock_guard", "WARNING"):
            write_lock_guard.record("job playlist_sync #7", 45.0, 40)
        self._job("playlist_sync", "failed", "2026-12-04 01:00:00", jobs.LOCKED_ERROR)
        self.assertEqual(self._keys(self.admin), ([], []))
        self._job("library_scan", "failed", "2026-12-04 01:00:00", "OSError: gone")
        self.assertEqual([n["kind"] for n in self._get(self.admin)["server"]], ["job_failed"], "another failure still does")

    def test_a_failure_with_no_recorded_error_still_notifies(self):
        self._job("library_scan", "failed", "2026-12-04 01:00:00", None)
        self.assertEqual([n["kind"] for n in self._get(self.admin)["server"]], ["job_failed"])

    def test_health_has_the_slow_saves_and_the_runs_that_were_never_saved(self):
        with self.assertLogs("write_lock_guard", "WARNING"):
            write_lock_guard.record("job playlist_sync #7", 12.6, 40)
        self._job("playlist_sync", "failed", "2026-12-04 01:00:00", jobs.LOCKED_ERROR)
        self._job("playlist_sync", "failed", "2026-12-05 01:00:00", jobs.LOCKED_ERROR)
        self._job("library_scan", "failed", "2026-12-04 01:00:00", "OSError: gone")
        _login(self.client, self.admin)
        body = self.client.get("/api/admin/slow-saves").get_json()
        self.assertEqual([(k["kind"], k["count"], k["longest"]) for k in body["kinds"]], [("playlist_sync", 1, 12)])
        self.assertEqual(body["unsaved"], [{"type": "playlist_sync", "finished_at": "2026-12-05 01:00:00"}])
        self._job("playlist_sync", "done", "2026-12-06 01:00:00")
        self.assertEqual(self.client.get("/api/admin/slow-saves").get_json()["unsaved"], [], "a later run answers it")

    def test_health_slow_saves_are_for_admins(self):
        _login(self.client, self.owner)
        self.assertEqual(self.client.get("/api/admin/slow-saves").status_code, 403)

    def test_every_job_type_has_a_name_on_health(self):
        with main.app.test_request_context("/"):
            named = {k for k in js_i18n.build() if k.startswith("saveKind_")}
        # What each module registers, not jobs._HANDLERS: other tests add to that.
        registered = set()
        for source in sorted(Path(__file__).parent.glob("*.py")):
            if not source.name.startswith("test_"):
                registered |= set(re.findall(r'^JOB_TYPE\w* = "(\w+)"', source.read_text(encoding="utf-8"), re.M))
        self.assertGreaterEqual(len(registered), 12)
        self.assertEqual(named, {f"saveKind_{k}" for k in
                                 registered | {write_lock_guard.KIND_REQUEST, write_lock_guard.KIND_OTHER}})

    def test_a_refused_acoustid_key_is_its_own_kind_not_a_failed_job(self):
        self._paste_user_key()
        self._job("fingerprint_backfill", "failed", "2026-12-04 01:00:00",
                  "KeyRefused: AcoustID refused the lookup: invalid user key (error 6)")
        notes = self._get(self.admin)["server"]
        self.assertEqual([n["kind"] for n in notes], ["acoustid_key_refused"])
        self.assertEqual(notes[0]["target"], {"tab": "admin", "sub": "config", "field": "cfg-acoustid-user-key"})
        self._job("fingerprint_backfill", "failed", "2026-12-04 02:00:00", "OSError: disk")
        kinds = sorted(n["kind"] for n in self._get(self.admin)["server"])
        self.assertEqual(kinds, ["acoustid_key_refused", "job_failed"])

    def test_a_refused_acoustid_key_names_the_key_and_opens_its_field(self):
        self._paste_user_key()
        cases = (
            (4, "the application key is not valid", "app", "cfg-acoustid-key", "AcoustID refuses the application key",
             "Tracks stay unchecked until the key is fixed."),
            (6, "the user key is not valid", "user", "cfg-acoustid-user-key", "AcoustID refuses the user key",
             "Tracks stay unchecked until the key is fixed."),
            # No user key: the answer is to connect, so the notice opens Connect.
            (21, "a user key is required", "user", "cfg-acoustid-connect", "AcoustID asks you to connect",
             "Since 1 January AcoustID answers only lookups that carry a connected account's key. "
             "Tracks stay unchecked until you connect."),
        )
        for i, (code, why, key, field, title, detail) in enumerate(cases):
            if code == 21:
                acoustid_link.set_pasted_key(self.conn, None)
            # Each later failure stands for the type; the newest is the notice.
            self._job("fingerprint_backfill", "failed", "2026-12-04 0%d:00:00" % (i + 1),
                      "KeyRefused: AcoustID refused the lookup: %s (error %d: bad). Tracks were left unchecked." % (why, code))
            (note,) = self._get(self.admin)["server"]
            self.assertEqual((note["params"], note["target"]["field"]), ({"which": key, "code": code}, field), code)
            with main.app.test_request_context(headers={"Accept-Language": "en"}):
                texts = notification_text.with_text({"mine": [], "server": [note]})
            self.assertEqual((texts["server"][0]["title"], texts["server"][0]["detail"]), (title, detail), code)

    def test_error_21_with_no_user_key_asks_to_connect(self):
        # The case error 21 exists for: the install's own application key and
        # no user key, so lookups go on and AcoustID answers that a user key
        # is required. The notice shows although no user key is in use.
        db.set_config(self.conn, acoustid_link.OWN_APP_KEY, "own-app-example")
        self.conn.commit()
        self.assertIsNone(acoustid_link.user_key(self.conn))
        self._job("fingerprint_backfill", "failed", "2026-12-04 01:00:00",
                  "KeyRefused: AcoustID refused the lookup: a user key is required (error 21: bad). "
                  "Tracks were left unchecked.")
        (note,) = self._get(self.admin)["server"]
        self.assertEqual((note["kind"], note["params"], note["target"]),
                         ("acoustid_key_refused", {"which": "user", "code": 21},
                          {"tab": "admin", "sub": "config", "field": "cfg-acoustid-connect"}))
        with main.app.test_request_context(headers={"Accept-Language": "en"}):
            texts = notification_text.with_text({"mine": [], "server": [note]})
        self.assertEqual(texts["server"][0]["title"], "AcoustID asks you to connect")

    def test_error_21_is_over_as_soon_as_a_user_key_is_in_use(self):
        # No later fingerprint job has run: the key itself ends the notice.
        db.set_config(self.conn, acoustid_link.OWN_APP_KEY, "own-app-example")
        self.conn.commit()
        self._job("fingerprint_backfill", "failed", "2026-12-04 01:00:00",
                  "KeyRefused: AcoustID refused the lookup: a user key is required (error 21: bad)")
        for name, use in (("connected", lambda: self._connect("2026-12-04T02:00:00+00:00")),
                          ("pasted", self._paste_user_key)):
            with self.subTest(name):
                self.assertEqual([n["kind"] for n in self._get(self.admin)["server"]], ["acoustid_key_refused"])
                use()
                self.assertEqual(self._get(self.admin)["server"], [])
                acoustid_link.disconnect(self.conn)

    def test_a_refusal_without_a_code_opens_the_user_key_as_before(self):
        self._paste_user_key()
        self._job("fingerprint_backfill", "failed", "2026-12-04 01:00:00", "KeyRefused: something else")
        (note,) = self._get(self.admin)["server"]
        self.assertEqual((note["params"], note["target"]["field"]), ({"which": "user", "code": None}, "cfg-acoustid-user-key"))
        with main.app.test_request_context(headers={"Accept-Language": "en"}):
            texts = notification_text.with_text({"mine": [], "server": [note]})
        self.assertEqual(texts["server"][0]["title"], "AcoustID refuses the user key")

    def test_a_refused_user_key_shows_only_while_a_user_key_is_in_use(self):
        # The connection ended (its job failed with error 6, then the key was
        # dropped): the ended notice says so, not "refuses the user key".
        self._job("fingerprint_backfill", "failed", "2026-12-04 01:00:00",
                  "KeyRefused: AcoustID refused the lookup: invalid user key (error 6)")
        self.assertEqual(self._get(self.admin)["server"], [])
        self._paste_user_key()
        self.assertEqual([n["kind"] for n in self._get(self.admin)["server"]], ["acoustid_key_refused"])

    def test_a_refused_user_key_from_before_the_connection_is_not_shown(self):
        self._job("fingerprint_backfill", "failed", "2026-12-04 01:00:00",
                  "KeyRefused: AcoustID refused the lookup: invalid user key (error 6)")
        self._connect("2026-12-04T01:00:01+00:00")
        self.assertEqual(self._get(self.admin)["server"], [])
        self._connect("2026-12-04T01:00:00+00:00")
        self.assertEqual([n["kind"] for n in self._get(self.admin)["server"]], ["acoustid_key_refused"])

    def test_an_ended_acoustid_connection_opens_connect_until_dismissed_or_connected_again(self):
        with mock.patch("acoustid_link._now", return_value=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)):
            acoustid_link._set_outcome(self.conn, acoustid_link.ENDED)
            self.conn.commit()
        (note,) = self._get(self.admin)["server"]
        self.assertEqual((note["key"], note["kind"], note["severity"], note["since"], note["target"]),
                         ("acoustid:link", "acoustid_link_ended", "error", "2026-12-04 03:00:00",
                          {"tab": "admin", "sub": "config", "field": "cfg-acoustid-connect"}))
        with main.app.test_request_context(headers={"Accept-Language": "en"}):
            texts = notification_text.with_text({"mine": [], "server": [note]})
        self.assertEqual(texts["server"][0]["title"], "AcoustID connection ended")
        self.client.post("/api/notifications/dismiss", json={"key": note["key"], "instance": note["instance"]})
        self.assertEqual(self._get(self.admin)["server"], [])
        # Ended again later: a new occurrence shows again.
        with mock.patch("acoustid_link._now", return_value=datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc)):
            acoustid_link._set_outcome(self.conn, acoustid_link.ENDED)
            self.conn.commit()
        self.assertEqual(len(self._get(self.admin)["server"]), 1)
        self.assertEqual(self._keys(self.owner), ([], []))
        acoustid_link.disconnect(self.conn)
        self.assertEqual(self._get(self.admin)["server"], [])

    def test_device_entries_to_review_go_to_its_owner(self):
        device_id, _ = sync_state.create_device(self.conn, self.owner, "Pixel", "phone")
        self.conn.execute("UPDATE devices SET unknown_track_count = 4 WHERE id = ?", (device_id,))
        self.conn.commit()
        notes = self._get(self.owner)["mine"]
        self.assertEqual([(n["kind"], n["params"]["count"]) for n in notes], [("device_review", 4)])
        self.assertEqual(self._keys(self.admin), ([], []))
        self.assertEqual(self._keys(self.other), ([], []))

    def test_pending_tidal_invitations_go_to_the_person_invited(self):
        for i, (title, status) in enumerate((("Mix", "pending"), ("Road", "pending"), ("Old", "active"))):
            self.conn.execute(
                "INSERT INTO tidal_shares (owner_user_id, recipient_user_id, source_remote_id, title, status) "
                "VALUES (?, ?, ?, ?, ?)", (self.other, self.owner, "p%d" % i, title, status))
        self.conn.commit()
        self.assertEqual(self._keys(self.owner), ([], []), "sharing is off: the Profile lists none")
        db.set_config(self.conn, "tidal_playlists_write", "1")
        self.conn.commit()
        notes = self._get(self.owner)["mine"]
        self.assertEqual([(n["kind"], n["params"]["owner"], n["params"]["title"]) for n in notes],
                         [("tidal_invitation", "bob", "Mix"), ("tidal_invitation", "bob", "Road")])
        self.assertEqual(self._keys(self.other), ([], []), "not the person who invited")

    def test_tidal_without_write_scope_while_sharing_is_on(self):
        with mock.patch("user_profile.tidal_token.unseal", side_effect=lambda stored, _uid: "tok" if stored else None):
            self.conn.execute("UPDATE users SET tidal_refresh_token = 'x', tidal_scopes = 'playlists.read' "
                              "WHERE id = ?", (self.owner,))
            self.conn.commit()
            self.assertEqual(self._keys(self.owner), ([], []), "sharing is off")
            db.set_config(self.conn, "tidal_playlists_write", "1")
            self.conn.commit()
            self.assertEqual(self._keys(self.owner), (["account:tidal:sharing"], []))
            self.assertEqual(self._keys(self.other), ([], []))

    def test_a_refused_link_says_so_until_its_owner_connects_again(self):
        self.conn.execute("UPDATE users SET tidal_link_rejected_at = '2026-12-01 03:00:00' WHERE id = ?",
                          (self.owner,))
        self.conn.commit()
        self.assertEqual(self._keys(self.owner), (["account:tidal:rejected"], []))
        n = self._get(self.owner)["mine"][0]
        self.assertEqual((n["kind"], n["severity"], n["instance"], n["since"]),
                         ("account_reconnect", "error", "2026-12-01 03:00:00", "2026-12-01 03:00:00"))
        self.assertEqual(n["params"], {"service": "tidal", "why": "rejected"})
        self.assertEqual(n["target"]["field"], "profile-streaming-add")
        self.assertEqual(self._keys(self.other), ([], []))
        self.assertEqual(self._keys(self.admin), ([], []), "the owner's own, not the server's")
        # Reconnecting clears the stamp, and so the notification.
        self.conn.execute("UPDATE users SET tidal_link_rejected_at = NULL WHERE id = ?", (self.owner,))
        self.conn.commit()
        self.assertEqual(self._keys(self.owner), ([], []))

    def test_an_ended_spotify_link_says_when_its_playlists_go_whatever_the_switch(self):
        self.conn.execute("UPDATE users SET spotify_user_id = 'sp-alice', spotify_linked_at = '2026-06-02 03:00:00', "
                          "spotify_link_rejected_at = '2026-12-02 04:00:00' WHERE id = ?", (self.owner,))
        self.conn.execute("INSERT INTO playlists (title, source_provider, source_playlist_id, owner_user_id) "
                          "VALUES ('Road trip', 'spotify', 'sp1', ?)", (self.owner,))
        self.conn.commit()
        # The switch is off: the deletion comes anyway, so it is said.
        self.assertEqual(self._keys(self.owner), (["account:spotify:rejected"], []))
        n = self._get(self.owner)["mine"][0]
        self.assertEqual((n["kind"], n["severity"], n["instance"]),
                         ("spotify_link", "error", "2026-12-02 04:00:00"))
        self.assertEqual(n["params"], {"state": "ended", "why": "expired", "delete_at": "2026-12-07 04:00:00",
                                       "count": 1})
        self.assertEqual(n["target"]["field"], "profile-spotify")
        self.assertEqual(self._keys(self.other), ([], []))
        # A refusal well inside the 6 months is a refusal, not the end of them.
        self.conn.execute("UPDATE users SET spotify_linked_at = '2026-10-01 03:00:00' WHERE id = ?", (self.owner,))
        self.conn.commit()
        self.assertEqual(self._get(self.owner)["mine"][0]["params"]["why"], "refused")
        # A link that still holds its token ended because the app's
        # credentials are gone.
        self.conn.execute("UPDATE users SET spotify_refresh_token = 'x' WHERE id = ?", (self.owner,))
        self.conn.commit()
        self.assertEqual(self._get(self.owner)["mine"][0]["params"]["why"], "no_app")

    def test_a_spotify_link_near_its_end_or_without_a_date_asks_for_a_reconnect(self):
        db.set_config(self.conn, "experimental_spotify_enabled", "1")
        self.conn.execute("UPDATE users SET spotify_refresh_token = 'x', spotify_linked_at = datetime('now') "
                          "WHERE id = ?", (self.owner,))
        self.conn.commit()
        self.assertEqual(self._keys(self.owner), ([], []), "a fresh link says nothing")
        # 6 months less 10 days ago: 10 days left, inside the 14.
        self.conn.execute("UPDATE users SET spotify_linked_at = datetime('now', '-6 months', '+10 days') "
                          "WHERE id = ?", (self.owner,))
        self.conn.commit()
        self.assertEqual(self._keys(self.owner), (["account:spotify:expiring"], []))
        n = self._get(self.owner)["mine"][0]
        self.assertEqual((n["kind"], n["severity"], n["params"]["state"]), ("spotify_link", "warning", "expiring"))
        linked = self.conn.execute("SELECT spotify_linked_at FROM users WHERE id = ?", (self.owner,)).fetchone()[0]
        self.assertEqual(n["instance"], linked, "a reconnect is a new occurrence")
        self.assertEqual(n["params"]["expires_at"], spotify_expiry.expires_at(linked))
        # 16 days left: not yet.
        self.conn.execute("UPDATE users SET spotify_linked_at = datetime('now', '-6 months', '+16 days') "
                          "WHERE id = ?", (self.owner,))
        self.conn.commit()
        self.assertEqual(self._keys(self.owner), ([], []))
        # Linked before the date was kept.
        self.conn.execute("UPDATE users SET spotify_linked_at = NULL WHERE id = ?", (self.owner,))
        self.conn.commit()
        self.assertEqual(self._keys(self.owner), (["account:spotify:no_date"], []))
        self.assertEqual(self._get(self.owner)["mine"][0]["severity"], "warning")
        # Only while Spotify is on: Reconnect needs it.
        db.set_config(self.conn, "experimental_spotify_enabled", "0")
        self.conn.commit()
        self.assertEqual(self._keys(self.owner), ([], []))

    def test_no_break_glass_under_oidc_only(self):
        self.assertEqual(self._keys(self.admin), ([], []))
        with mock.patch.object(settings, "AUTH_MODE", "oidc"):
            self.assertEqual(self._keys(self.admin), ([], ["security:break_glass"]))
            self.assertEqual(self._keys(self.owner), ([], []))
            self.conn.execute("UPDATE users SET password_hash = 'h' WHERE id = ?", (self.admin,))
            self.conn.commit()
            self.assertEqual(self._keys(self.admin), ([], []))

    def test_history_services_that_refuse_or_dont_answer(self):
        self.history = {
            "lastfm": {"configured": True, "ok": False, "refused": "own"},
            "listenbrainz": {"configured": True, "ok": True},
            "maloja": {"configured": True, "ok": False},
            "koito": {"configured": True, "state": "gated"},
        }
        notes = {n["params"]["service"]: n for n in self._get(self.owner)["mine"]}
        self.assertEqual(sorted(notes), ["koito", "lastfm", "maloja"])
        self.assertEqual((notes["lastfm"]["params"]["state"], notes["lastfm"]["params"]["whose"]), ("refused", "own"))
        self.assertEqual(notes["lastfm"]["severity"], "error")
        self.assertEqual(notes["maloja"]["params"]["state"], "unreachable")
        self.assertEqual(notes["maloja"]["severity"], "warning")
        self.assertEqual(notes["koito"]["params"]["state"], "gated")
        self.assertEqual(notes["koito"]["target"], {"tab": "profile", "sub": "account", "field": "profile-koito-key"})

    def test_a_service_not_set_up_says_nothing(self):
        self.history = {"maloja": {"configured": False, "ok": False}, "koito": {"configured": False, "state": "unreachable"}}
        self.assertEqual(self._keys(self.owner), ([], []))

    def test_live_answers_are_kept_for_the_cache_time(self):
        self.history = {"maloja": {"configured": True, "ok": False}}
        self.provider = {"state": "pending_approval", "provider": "roon"}
        now = [1000.0]
        with mock.patch.object(notifications.time, "monotonic", lambda: now[0]):
            self._get(self.admin)
            self._get(self.admin)
            self.assertEqual((self.history_calls, self.connection_calls), (1, 1))
            self.history = {}
            self.provider = {"state": "paired", "provider": "roon"}
            now[0] += notifications.CACHE_SECONDS - 1
            self.assertEqual(len(self._get(self.admin)["mine"]), 1, "still the kept answer")
            now[0] += 1
            self.assertEqual(self._get(self.admin), {"mine": [], "server": []})
            self.assertEqual((self.history_calls, self.connection_calls), (2, 2))

    def test_history_answers_are_kept_per_person(self):
        self.history = {"maloja": {"configured": True, "ok": False}}
        self._get(self.owner)
        self.history = {}
        self.assertEqual(self._keys(self.other), ([], []), "not the owner's kept answer")
        self.assertEqual(self.history_calls, 2)

    def test_the_library_source_down_or_waiting_is_for_admins(self):
        self.provider = {"state": "pending_approval", "provider": "roon"}
        notes = self._get(self.admin)["server"]
        self.assertEqual([(n["kind"], n["severity"]) for n in notes], [("library_source", "warning")])
        self.assertEqual(self._keys(self.owner), ([], []))
        notifications.clear_cache()
        self.provider = {"state": "disconnected", "provider": "roon"}
        self.assertEqual([n["severity"] for n in self._get(self.admin)["server"]], ["error"])

    def test_a_library_source_never_set_up_says_nothing(self):
        # A fresh install: Roon by default, no host.
        self.provider = {"state": "disconnected", "provider": "roon", "host": "", "port": "9330"}
        self.assertEqual(self._keys(self.admin), ([], []))
        notifications.clear_cache()
        self.provider = {"state": "disconnected", "provider": "roon", "host": "core.example", "port": "9330"}
        self.assertEqual(self._keys(self.admin), ([], ["connection:library_source"]))
        notifications.clear_cache()
        # Most providers name a URL instead (Plex, Jellyfin, Subsonic...).
        self.provider = {"state": "disconnected", "provider": "jellyfin", "url": ""}
        self.assertEqual(self._keys(self.admin), ([], []))
        notifications.clear_cache()
        self.provider = {"state": "disconnected", "provider": "jellyfin", "url": "http://jf.example"}
        self.assertEqual(self._keys(self.admin), ([], ["connection:library_source"]))
        notifications.clear_cache()
        # A music folder has no host: a missing one is a fault.
        self.provider = {"state": "disconnected", "provider": "filesystem", "root": "/music"}
        self.assertEqual(self._keys(self.admin), ([], ["connection:library_source"]))

    def test_a_target_set_up_but_not_connected(self):
        self.targets = {"jellyfin": {"state": "disconnected", "url": "http://jf.example"},
                        "subsonic": {"state": "paired", "url": "http://nd.example"},
                        "lidarr": {"state": "paired", "url": "http://lidarr.example"},
                        "music_assistant": {"state": "disconnected", "url": "http://ma.example"}}
        notes = self._get(self.admin)["server"]
        self.assertEqual(sorted(n["key"] for n in notes), ["connection:jellyfin", "connection:music_assistant"])
        fields = {n["key"]: n["target"]["field"] for n in notes}
        self.assertEqual(fields["connection:jellyfin"], "cfg-mirror-jellyfin-url")
        self.assertEqual(fields["connection:music_assistant"], "cfg-music-assistant-url")
        self.assertEqual(self._keys(self.owner), ([], []))

    def test_a_check_that_raises_leaves_the_others(self):
        self.targets = {"lidarr": {"state": "disconnected", "url": "http://lidarr.example"}}

        def boom(*_args):
            raise OSError("no route")
        with mock.patch.object(notifications.jellyfin_client, "mirror_status", boom), \
                mock.patch.object(notifications, "history_answers", boom), \
                self.assertLogs("notifications", "WARNING"):
            self.assertEqual(self._keys(self.admin), ([], ["connection:lidarr"]))

    def _hide(self, user_id, group):
        n = self._get(user_id)[group][0]
        self.assertEqual(self.client.post("/api/notifications/dismiss",
                                          json={"key": n["key"], "instance": n["instance"]}).status_code, 200)
        self.assertEqual(self._get(user_id)[group], [], "hidden")

    def test_a_hidden_connection_shows_again_once_it_has_worked(self):
        down = {"lidarr": {"state": "disconnected", "url": "http://lidarr.example"}}
        self.targets = down
        second = self._make_user("carol", is_admin=True)
        self._hide(self.admin, "server")
        self._hide(second, "server")
        notifications.clear_cache()
        self.assertEqual(self._keys(self.admin), ([], []), "still the same outage")
        self.targets = {"lidarr": {"state": "paired", "url": "http://lidarr.example"}}
        notifications.clear_cache()
        self.assertEqual(self._keys(self.owner), ([], []))
        # One admin's page saw it work; both are told when it breaks again.
        self.assertEqual(self._keys(self.admin), ([], []))
        self.targets = down
        notifications.clear_cache()
        self.assertEqual(self._keys(self.admin), ([], ["connection:lidarr"]))
        self.assertEqual(self._keys(second), ([], ["connection:lidarr"]))

    def test_a_members_read_ends_no_server_dismissal(self):
        # A member's list never holds the server's notices: their absence
        # there says nothing.
        self.targets = {"lidarr": {"state": "disconnected", "url": "http://lidarr.example"}}
        self._hide(self.admin, "server")
        # Nor for one who hid it while they were an admin.
        notifications.dismiss(self.conn, self.owner, "connection:lidarr", "disconnected")
        self._get(self.owner)
        self.assertEqual(self._keys(self.admin), ([], []))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notification_dismissals").fetchone()[0], 2)

    def test_an_admins_read_ends_nobody_elses_own_dismissal(self):
        device_id, _ = sync_state.create_device(self.conn, self.owner, "Pixel", "phone")
        self.conn.execute("UPDATE devices SET unknown_track_count = 4 WHERE id = ?", (device_id,))
        self.conn.commit()
        self._hide(self.owner, "mine")
        self.assertEqual(self._keys(self.admin), ([], []), "not in the admin's list")
        self.assertEqual(self._keys(self.owner), ([], []), "still hidden")

    def test_a_hidden_history_service_shows_again_for_that_person(self):
        down = {"maloja": {"configured": True, "ok": False}}
        self.history = down
        self._hide(self.owner, "mine")
        self._hide(self.other, "mine")
        self.history = {"maloja": {"configured": True, "ok": True}}
        notifications.clear_cache()
        self.assertEqual(self._keys(self.owner), ([], []))
        self.history = down
        notifications.clear_cache()
        self.assertEqual(self._keys(self.owner), (["history:maloja"], []))
        self.assertEqual(self._keys(self.other), ([], []), "theirs was never seen to work")

    def test_a_hidden_count_shows_again_after_none(self):
        device_id, _ = sync_state.create_device(self.conn, self.owner, "Pixel", "phone")

        def unknown(count):
            self.conn.execute("UPDATE devices SET unknown_track_count = ? WHERE id = ?", (count, device_id))
            self.conn.commit()
        unknown(4)
        self._hide(self.owner, "mine")
        unknown(0)
        self.assertEqual(self._keys(self.owner), ([], []))
        unknown(4)
        self.assertEqual(self._keys(self.owner), ([f"device:{device_id}:review"], []))

    def test_a_check_that_fails_keeps_what_was_hidden(self):
        self.targets = {"lidarr": {"state": "disconnected", "url": "http://lidarr.example"}}
        self.history = {"maloja": {"configured": True, "ok": False}}
        self._hide(self.admin, "server")
        self._hide(self.admin, "mine")
        notifications.clear_cache()

        def boom(*_args):
            raise OSError("no route")
        with mock.patch.object(notifications.lidarr_client, "status", boom), \
                mock.patch.object(notifications, "history_answers", boom), \
                self.assertLogs("notifications", "WARNING"):
            self.assertEqual(self._keys(self.admin), ([], []))
            self.assertEqual(self._keys(self.admin), ([], []), "nor from the kept answer")
        notifications.clear_cache()
        self.assertEqual(self._keys(self.admin), ([], []))

    def test_a_notice_said_once_stays_hidden_after_it_ends(self):
        notifications.dismiss(self.conn, self.owner, "playlists:shared_by_default", "1")
        self._get(self.owner)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notification_dismissals").fetchone()[0], 1)

    def test_a_busy_database_still_answers(self):
        notifications.dismiss(self.conn, self.admin, "connection:lidarr", "disconnected")
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")  # another writer has the database
        reader = db.get_conn()
        try:
            reader.execute("PRAGMA busy_timeout = 0")
            with main.app.test_request_context(), self.assertLogs("notifications", "INFO"):
                self.assertEqual(notifications.for_user(reader, self.admin, True), {"mine": [], "server": []})
            self.assertFalse(reader.in_transaction)
        finally:
            reader.close()
            self.conn.rollback()
        self.assertEqual(self._keys(self.admin), ([], []))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notification_dismissals").fetchone()[0], 0,
                         "cleared by the next read")

    def test_a_setting_changed_here_is_asked_about_at_once(self):
        self.targets = {"lidarr": {"state": "disconnected", "url": "http://lidarr.example"}}
        self.history = {"maloja": {"configured": True, "ok": False}}
        self.assertEqual(self._keys(self.admin), (["history:maloja"], ["connection:lidarr"]))
        self.targets = {}
        self.history = {}
        self.assertEqual(self._keys(self.admin), (["history:maloja"], ["connection:lidarr"]), "the kept answers")
        db.set_config(self.conn, "lidarr_api_key", "right")
        self.conn.commit()
        self.assertEqual(self._keys(self.admin), ([], []), "a server setting: both are asked again")
        self.history = {"maloja": {"configured": True, "ok": False}}
        calls = self.connection_calls
        self.conn.execute("UPDATE users SET maloja_url = 'http://maloja.example' WHERE id = ?", (self.admin,))
        self.conn.commit()
        self.assertEqual(self._keys(self.admin), (["history:maloja"], []))
        self.assertEqual(self.connection_calls, calls, "a person's own setting asks nothing about the server's")

    def test_a_device_sync_asks_nothing_again(self):
        self._get(self.admin)
        db.set_config(self.conn, db.DEVICE_SYNCS_KEY, "7")
        self.conn.commit()
        self._get(self.admin)
        self.assertEqual((self.history_calls, self.connection_calls), (1, 1))

    def test_the_servers_last_fm_key_refused_is_for_admins(self):
        db.set_config(self.conn, "lastfm_api_key_default", "serverkey")
        self.conn.commit()
        with mock.patch.object(notifications.lastfm, "key_refused", lambda key: key == "serverkey"):
            self.assertEqual(self._keys(self.admin), ([], ["lastfm:server_key"]))
            self.assertEqual(self._keys(self.owner), ([], []))
        with mock.patch.object(notifications.lastfm, "key_refused", lambda key: False):
            self.assertEqual(self._keys(self.admin), ([], []))

    def test_the_migration_creates_the_table_once(self):
        self.assertIn("notification_dismissals",
                      {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")})


class TargetsExistTests(unittest.TestCase):
    """Every field a notification opens is an element of the page: a renamed
    id would otherwise open the right tab and quietly show nothing."""

    def test_every_field_named_is_an_id_in_the_page(self):
        here = Path(__file__).parent
        page = (here / "templates" / "index.html").read_text()
        source = (here / "notifications.py").read_text()
        literal = set(re.findall(r'"((?:profile|cfg|status)-[a-z-]+)"', source))
        self.assertGreater(len(literal), 10, "the pattern finds the fields")
        missing = sorted(f for f in literal if f'id="{f}"' not in page)
        self.assertEqual(missing, [])
        # Built per row: a job, a device, a mirror target, a connection.
        self.assertIn(':id="\'job-\' + j.id"', page)
        self.assertIn(':id="\'device-\' + d.id"', page)
        for name in ("subsonic", "jellyfin", "emby"):
            self.assertIn(f'id="cfg-mirror-{name}-url"', page)
        for name in ("lidarr", "music-assistant"):
            self.assertIn(f'id="cfg-{name}-url"', page)


class AppNotificationTests(_NotificationBase):
    """The same list through the App API: as words, for the phone."""

    def _token(self, user_id):
        _, token = sync_state.create_device(self.conn, user_id, "Phone", "phone")
        self.conn.commit()
        return token

    def _app(self, user_id, lang="en", tz="Europe/Zurich"):
        r = self.client.get("/api/app/notifications", query_string={"tz": tz} if tz else None,
                            headers={"Authorization": f"Bearer {self._token(user_id)}", "Accept-Language": lang})
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def test_a_member_gets_their_own_in_words_and_no_server_group(self):
        self._source("member_listing:jellyfin:%d:" % self.owner, source_health.MEMBER_LISTING, "jellyfin", self.owner)
        self._source("library_source:roon::", source_health.LIBRARY_SOURCE, "roon")
        got = self._app(self.owner)
        self.assertEqual(got["server"], [])
        n = got["mine"][0]
        self.assertEqual(n["title"], "Your Jellyfin playlists keep failing to sync")
        self.assertEqual(set(n), {"key", "instance", "severity", "since", "title", "detail", "url"})
        self.assertEqual(n["url"], "/#/profile")
        self.assertEqual(n["severity"], "error")

    def test_an_admin_gets_the_server_group_with_the_source_named(self):
        self._source("library_source:roon::", source_health.LIBRARY_SOURCE, "roon")
        n = self._app(self.admin)["server"][0]
        self.assertEqual(n["title"], "A playlist source keeps failing")
        self.assertTrue(n["detail"].startswith("Roon — Failed 3 runs in a row, since "), n["detail"])
        self.assertEqual(n["url"], "/#/status")

    def test_times_are_in_the_phones_zone_and_utc_without_one(self):
        self._source("library_source:roon::", source_health.LIBRARY_SOURCE, "roon", since="2026-12-01 03:00:00")
        # Zurich is UTC+1 in December.
        self.assertIn("4:00:00", self._app(self.admin)["server"][0]["detail"])
        self.assertIn("3:00:00", self._app(self.admin, tz=None)["server"][0]["detail"])
        self.assertIn("3:00:00", self._app(self.admin, tz="Not/AZone")["server"][0]["detail"])

    def test_the_words_follow_the_requests_language(self):
        # The unit job has no compiled catalogs, so French text reads as
        # English here; the plural rule still shows which language was
        # chosen: French counts 0 as one, English as other.
        with main.app.test_request_context(headers={"Accept-Language": "fr"}):
            self.assertEqual(js_i18n.build()["locale"], "fr")
            fr = notification_text.with_text({"mine": [self._review(0)]})["mine"][0]["title"]
        with main.app.test_request_context(headers={"Accept-Language": "en"}):
            en = notification_text.with_text({"mine": [self._review(0)]})["mine"][0]["title"]
        self.assertEqual((fr, en), ("0 entry on Phone waits for review", "0 entries on Phone wait for review"))

    def test_the_phone_is_told_of_a_history_service_down_and_only_of_its_owners(self):
        # The real checks, with a device token and no session.
        self.conn.execute("UPDATE users SET maloja_url = 'http://maloja.example', koito_url = 'http://koito.example', "
                          "listenbrainz_username = 'alice' WHERE id = ?", (self.owner,))
        self.conn.commit()
        with mock.patch.object(notifications, "history_answers", main._history_answers), \
                mock.patch.object(main.maloja, "check_connection", return_value=False), \
                mock.patch.object(main.koito, "check", return_value="refused"), \
                mock.patch.object(main.listenbrainz, "check_connection", return_value=True), \
                self.assertNoLogs("notifications", "WARNING"):
            self.assertEqual([n["key"] for n in self._app(self.owner)["mine"]], ["history:koito", "history:maloja"])
            self.assertEqual(self._app(self.other)["mine"], [], "not another member's service")
            # The web's bell says the same for the same account.
            notifications.clear_cache()
            self.assertEqual(sorted(self._keys(self.owner)[0]), ["history:koito", "history:maloja"])

    def test_history_services_that_answer_say_nothing_on_the_phone(self):
        self.conn.execute("UPDATE users SET maloja_url = 'http://maloja.example' WHERE id = ?", (self.owner,))
        self.conn.commit()
        with mock.patch.object(notifications, "history_answers", main._history_answers), \
                mock.patch.object(main.maloja, "check_connection", return_value=True) as asked, \
                self.assertNoLogs("notifications", "WARNING"):
            self.assertEqual(self._app(self.owner)["mine"], [])
        asked.assert_called_once_with("http://maloja.example")

    @staticmethod
    def _review(count):
        return {"key": "k", "instance": "i", "kind": "device_review", "severity": "info", "since": None,
                "target": {"tab": "devices"}, "params": {"device": "Phone", "count": count}}

    def test_a_dismissal_from_the_phone_hides_it_on_the_web_bell_too(self):
        self._source("library_source:roon::", source_health.LIBRARY_SOURCE, "roon")
        n = self._app(self.admin)["server"][0]
        r = self.client.post("/api/app/notifications/dismiss", json={"key": n["key"], "instance": n["instance"]},
                             headers={"Authorization": f"Bearer {self._token(self.admin)}"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._keys(self.admin), ([], []))
        self.assertEqual(self._app(self.admin)["server"], [])

    def test_a_bad_dismissal_is_refused_and_no_token_is_401(self):
        auth = {"Authorization": f"Bearer {self._token(self.owner)}"}
        for body in ({}, {"key": "k"}, {"key": 1, "instance": "i"}, {"key": "", "instance": "i"}, ["k", "i"]):
            self.assertEqual(self.client.post("/api/app/notifications/dismiss", json=body, headers=auth).status_code,
                             400, body)
        self.client.get("/logout")
        self.assertEqual(self.client.get("/api/app/notifications").status_code, 401)
        self.assertEqual(self.client.post("/api/app/notifications/dismiss",
                                          json={"key": "k", "instance": "i"}).status_code, 401)
        # The token before the body: no token and a bad body is 401, not 400.
        self.assertEqual(self.client.post("/api/app/notifications/dismiss", json={}).status_code, 401)


# Params broad enough for every kind's text; each kind reads its own.
_PARAMS = {"runs": 3, "provider": "roon", "source": "member_listing", "account": "alice", "service": "lastfm",
           "why": "rejected", "owner": "bob", "title": "Road Mix", "device": "Phone", "count": 2,
           "job_type": "scan", "error": "boom", "state": "unreachable", "holder": "job scan #7", "seconds": 12}


def _kinds_in(path: Path, pattern: str) -> set[str]:
    return set(re.findall(pattern, path.read_text(encoding="utf-8")))


class NotificationTextTests(unittest.TestCase):
    """The phone's words and the page's say the same thing for every kind."""

    here = Path(__file__).parent

    def _render(self, kind, lang="en", **params):
        note = {"key": "k", "instance": "i", "kind": kind, "severity": "error", "since": "2026-12-01 03:00:00",
                "target": {"tab": "admin"}, "params": {**_PARAMS, **params}}
        with main.app.test_request_context(headers={"Accept-Language": lang}):
            return notification_text.with_text({"mine": [note]})["mine"][0]

    def test_the_page_and_the_app_know_the_same_kinds_as_the_server_makes(self):
        made = _kinds_in(self.here / "notifications.py", r'_note\([^,]+,[^,]+,\s*"(\w+)"')
        page = _kinds_in(self.here / "templates" / "index.html", r"case '(\w+)':")
        app = _kinds_in(self.here / "notification_text.py", r'kind == "(\w+)"')
        self.assertGreaterEqual(len(made), 12)
        self.assertEqual(app, made)
        self.assertLessEqual(made, page)

    def test_every_kind_renders_in_both_languages(self):
        made = _kinds_in(self.here / "notifications.py", r'_note\([^,]+,[^,]+,\s*"(\w+)"')
        for lang in ("en", "fr"):
            for kind in made:
                n = self._render(kind, lang)
                self.assertNotEqual(n["title"], kind, (lang, kind))
                self.assertNotIn("{", n["title"] + n["detail"], (lang, kind))

    def test_counts_take_their_plural_form(self):
        self.assertEqual(self._render("device_review", count=1)["title"], "1 entry on Phone waits for review")
        self.assertEqual(self._render("device_review", count=2)["title"], "2 entries on Phone wait for review")

    def test_a_kind_the_app_does_not_know_still_shows_as_its_kind(self):
        self.assertEqual(self._render("something_new")["title"], "something_new")


if __name__ == "__main__":
    unittest.main()
