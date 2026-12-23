# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

import threading
import unittest
from unittest import mock

import musicbrainz_pace


class PaceTests(unittest.TestCase):
    def setUp(self):
        musicbrainz_pace._reset_for_tests()
        self.addCleanup(musicbrainz_pace._reset_for_tests)

    def test_a_first_request_goes_out_at_once(self):
        with mock.patch.object(musicbrainz_pace.time, "sleep") as sleep:
            musicbrainz_pace.wait()
        sleep.assert_not_called()

    def test_a_second_request_waits_out_the_rest_of_the_second(self):
        clock = [100.0]
        with mock.patch.object(musicbrainz_pace.time, "monotonic", side_effect=lambda: clock[0]), \
             mock.patch.object(musicbrainz_pace.time, "sleep",
                               side_effect=lambda s: clock.__setitem__(0, clock[0] + s)) as sleep:
            musicbrainz_pace.wait()
            clock[0] += 0.25
            musicbrainz_pace.wait()
        sleep.assert_called_once()
        self.assertAlmostEqual(sleep.call_args.args[0], 0.75)

    def test_a_request_a_second_later_does_not_wait(self):
        clock = [100.0]
        with mock.patch.object(musicbrainz_pace.time, "monotonic", side_effect=lambda: clock[0]), \
             mock.patch.object(musicbrainz_pace.time, "sleep") as sleep:
            musicbrainz_pace.wait()
            clock[0] += 1.0
            musicbrainz_pace.wait()
        sleep.assert_not_called()

    def test_callers_on_different_threads_are_spaced_an_interval_apart(self):
        # Real clock, short interval: three callers at once go out one
        # interval apart, whichever thread runs first.
        sent: list[float] = []
        with mock.patch.object(musicbrainz_pace, "INTERVAL_SECONDS", 0.05):
            def call():
                musicbrainz_pace.wait()
                sent.append(musicbrainz_pace.time.monotonic())
            threads = [threading.Thread(target=call) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        sent.sort()
        self.assertGreaterEqual(sent[1] - sent[0], 0.045)
        self.assertGreaterEqual(sent[2] - sent[1], 0.045)


if __name__ == "__main__":
    unittest.main()
