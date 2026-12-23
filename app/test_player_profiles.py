# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Player profiles: a device whose player wants its playlists somewhere
else, in another format (player_profiles.py).

    python3 -m unittest test_player_profiles -v      # from app/
"""
import unittest

import player_profiles
import playlist_sync
import sync_state
from test_routes import _RouteTestBase, _login

TRACKS = [
    ("Alice Ray/Lanterns/01 - Harbour.flac", "Alice Ray", "Lanterns", "Harbour", 1, 1),
    ("Bob Fenn/Été/02 - Café.mp3", "Bob Fenn", "Été", "Café", 2, 0),
]


class _ProfileBase(_RouteTestBase):
    def setUp(self):
        super().setUp()
        self.device, self.token = sync_state.create_device(self.conn, self.owner, "Player", "dap")
        self.tracks = []
        for path, artist, album, title, no, lossless in TRACKS:
            cur = self.conn.execute(
                "INSERT INTO tracks (relative_path, artist, album, title, track_no, lossless, size, mtime) "
                "VALUES (?, ?, ?, ?, ?, ?, 1, 0.0)", (path, artist, album, title, no, lossless))
            self.tracks.append(sync_state._new_id(cur))
        self.conn.commit()
        self.playlist = self._selected("Road Trip", self.tracks)

    def _selected(self, title, tracks):
        playlist_id = playlist_sync.create_trobar_playlist(self.conn, self.owner, title)
        playlist_sync.set_trobar_playlist_tracks(self.conn, playlist_id, tracks)
        sync_state.create_selection(self.conn, "playlist", str(playlist_id), self.owner, [self.device])
        self.conn.commit()
        return playlist_id

    def _set(self, value, column="player_profile", device=None):
        self.conn.execute(f"UPDATE devices SET {column} = ? WHERE id = ?", (value, device or self.device))
        self.conn.commit()

    def _playlists(self, writable=player_profiles.WRITABLE_ALL):
        return sync_state.get_changes(self.conn, self.device, writable)["playlists"]

    def _stored(self, column):
        return self.conn.execute(f"SELECT {column} FROM devices WHERE id = ?", (self.device,)).fetchone()[0]


class PlaylistFormatTests(_ProfileBase):
    def test_hidizs_gets_bare_paths_in_its_folder(self):
        self._set("hidizs")
        self.assertEqual(self._playlists(), [{
            "name": "Road Trip",
            "filename": "playlist_data/Road Trip.m3u",
            "content": "a:\\Alice Ray\\Lanterns\\01 - Harbour.flac\n"
                       "a:\\Bob Fenn\\Été\\02 - Café.mp3\n",
        }])

    def test_hidizs_names_the_transcoded_file(self):
        self._set("hidizs")
        self.conn.execute("UPDATE devices SET transcode_format = 'mp3_320' WHERE id = ?", (self.device,))
        self.conn.commit()
        self.assertEqual(self._playlists()[0]["content"].splitlines()[0],
                         "a:\\Alice Ray\\Lanterns\\01 - Harbour.mp3")

    def test_no_profile_and_standard_keep_the_standard_format(self):
        for value in (None, "standard", "a-profile-this-server-no-longer-knows"):
            with self.subTest(value):
                self._set(value)
                [playlist] = self._playlists()
                self.assertEqual(playlist["filename"], "Road Trip.m3u8")
                self.assertTrue(playlist["content"].startswith(f"#EXTM3U\n{sync_state.M3U_MARKER}\n"))

    def test_two_titles_with_one_file_name_stay_apart(self):
        self._set("hidizs")
        first = self._selected("Road/Trip", self.tracks[:1])
        second = self._selected("Road:Trip", self.tracks[:1])  # both "Road-Trip" on a card
        self.assertEqual(sorted(p["filename"] for p in self._playlists()),
                         sorted(["playlist_data/Road Trip.m3u", "playlist_data/Road-Trip.m3u",
                                 f"playlist_data/Road-Trip ({max(first, second)}).m3u"]))

    def test_trobars_own_files_in_the_folder_never_come_back_as_the_devices(self):
        self._set("hidizs")
        # Both formats: which one went out depends on the client.
        self.assertEqual(sync_state.device_playlist_filenames(self.conn, self.device),
                         {"playlist_data/Road Trip.m3u", "Road Trip.m3u8"})
        counts = playlist_sync.sync_device_playlists(self.conn, self.device, [
            {"path": "playlist_data/Road Trip.m3u", "entries": ["a:\\Alice Ray\\Lanterns\\01 - Harbour.flac"]},
            {"path": "Road Trip.m3u8", "entries": ["Alice Ray/Lanterns/01 - Harbour.flac"]}])
        self.assertEqual(counts["playlists"], 0)

    def test_a_client_that_does_not_say_it_writes_the_profile_gets_the_standard_format(self):
        self._set("hidizs")
        for writable in (frozenset(), frozenset({"zune"})):
            with self.subTest(writable=writable):
                [playlist] = self._playlists(writable)
                self.assertEqual(playlist["filename"], "Road Trip.m3u8")
                self.assertTrue(playlist["content"].startswith(f"#EXTM3U\n{sync_state.M3U_MARKER}\n"))

    def test_a_playlist_made_on_the_player_resolves_its_drive_letter_paths(self):
        self._set("hidizs")
        index = sync_state.device_path_index(self.conn, self.device)
        self.assertEqual(sync_state.resolve_card_entry(
            "a:\\Bob Fenn\\Été\\02 - Café.mp3", "playlist_data/Mine.m3u", index),
            "Bob Fenn/Été/02 - Café.mp3")

    def test_a_replacement_device_keeps_the_profile(self):
        self._set("hidizs")
        self._set("hidizs", column="detected_profile")
        new, _ = sync_state.create_device(self.conn, self.owner, "New card", "dap")
        sync_state.transfer_device(self.conn, self.device, new)
        row = self.conn.execute("SELECT player_profile, detected_profile FROM devices WHERE id = ?",
                                (new,)).fetchone()
        # The choice comes along; what was found on the old card doesn't.
        self.assertEqual(tuple(row), ("hidizs", None))


class DetectionTests(unittest.TestCase):
    def test_what_a_client_says_it_writes(self):
        self.assertEqual(player_profiles.writable("hidizs"), {"hidizs"})
        self.assertEqual(player_profiles.writable("zune, hidizs"), {"hidizs"})
        for declared in (None, "", "zune", "standard"):
            with self.subTest(declared=declared):
                self.assertEqual(player_profiles.writable(declared), frozenset())

    def test_detected(self):
        self.assertEqual(player_profiles.detected(["playlist_data"]), "hidizs")
        self.assertEqual(player_profiles.detected(["Music", "playlist_data"]), "hidizs")
        for found in ([], ["Music"], None, "playlist_data", [1, None], [["playlist_data"]], {"playlist_data": 1}):
            with self.subTest(found=found):
                self.assertIsNone(player_profiles.detected(found))

    def test_markers_are_every_profiles(self):
        self.assertEqual(player_profiles.all_markers(), ["playlist_data"])


class ProfileRouteTests(_ProfileBase):
    def setUp(self):
        super().setUp()
        _login(self.client, self.owner)
        self.app_headers = {"Authorization": f"Bearer {self.token}"}

    def _listed(self, path="/api/devices", **kw):
        return next(d for d in self.client.get(path, **kw).get_json() if d["id"] == self.device)

    def _report(self, **body):
        return self.client.post("/api/device/storage", json={"free_bytes": 1, "total_bytes": 2, **body},
                                headers=self.app_headers)

    def test_a_new_device_has_chosen_nothing_and_detected_nothing(self):
        listed = self._listed()
        self.assertEqual((listed["player_profile"], listed["detected_profile"]), (None, None))

    def test_the_profile_is_set_listed_and_cleared(self):
        for value in ("hidizs", "standard", None):
            with self.subTest(value):
                self.assertEqual(self.client.patch(f"/api/devices/{self.device}",
                                                   json={"player_profile": value}).status_code, 200)
                self.assertEqual(self._stored("player_profile"), value)
                self.assertEqual(self._listed()["player_profile"], value)

    def test_an_unknown_profile_is_refused(self):
        self._set("hidizs")
        resp = self.client.patch(f"/api/devices/{self.device}", json={"player_profile": "zune"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Unsupported player profile.", resp.get_data(as_text=True))
        self.assertEqual(self._stored("player_profile"), "hidizs")

    def test_the_client_is_told_what_to_look_for(self):
        info = self.client.get("/api/device/info", headers=self.app_headers).get_json()
        self.assertEqual(info["profile_markers"], ["playlist_data"])

    def test_what_the_client_found_is_a_suggestion_only(self):
        self.assertEqual(self._report(found_markers=["playlist_data"]).status_code, 200)
        self.assertEqual(self._stored("detected_profile"), "hidizs")
        self.assertIsNone(self._stored("player_profile"), "never applied by itself")
        self.assertEqual(self._listed()["detected_profile"], "hidizs")
        self.assertEqual(self._playlists()[0]["filename"], "Road Trip.m3u8")

        self._report()  # an older client: absent leaves it
        self.assertEqual(self._stored("detected_profile"), "hidizs")
        self._report(found_markers=[])  # the folder went away
        self.assertIsNone(self._stored("detected_profile"))
        self._report(found_markers=["playlist_data"])
        self._report(found_markers="playlist_data")  # not a list: suggests nothing
        self.assertIsNone(self._stored("detected_profile"))

    def test_changes_gives_the_profile_only_to_a_client_that_writes_it(self):
        self._set("hidizs")
        for query, filename in (("", "Road Trip.m3u8"),
                                ("?playlist_profiles=zune", "Road Trip.m3u8"),
                                ("?playlist_profiles=hidizs", "playlist_data/Road Trip.m3u")):
            with self.subTest(query=query):
                resp = self.client.get(f"/api/device/changes{query}", headers=self.app_headers)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual([p["filename"] for p in resp.get_json()["playlists"]], [filename])

    def test_the_integration_api_shape_is_unchanged(self):
        self._set("hidizs")
        self._set("hidizs", column="detected_profile")
        _token_id, token = sync_state.create_integration_token(self.conn, self.admin, "Test token")
        row = next(d for d in self.client.get("/api/integrations/devices",
                                              headers={"Authorization": f"Bearer {token}"}).get_json()
                   if d["id"] == self.device)
        self.assertNotIn("player_profile", row)
        self.assertNotIn("detected_profile", row)


if __name__ == "__main__":
    unittest.main()
