# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""web_server, with a real waitress on a loopback port: idle connections are
given back, a slow request is not cut, and the warning at the limit names who
holds the connections."""
import logging
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

import web_server


class WebServerTest(unittest.TestCase):
    def _start(self, app=None, make=None, **overrides):
        def behind_a_proxy(app, **options):
            return web_server.create(app, "127.0.0.1", port=0, **options)

        def quick(_environ, start_response):
            start_response("200 OK", [("Content-Length", "2")])
            return [b"ok"]

        logger = logging.getLogger("waitress")
        before = list(logger.filters)
        server = (make or behind_a_proxy)(app or quick, host="127.0.0.1", **overrides)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        def stop():
            # The workers first: one still finishing wakes the loop's trigger.
            server.task_dispatcher.shutdown()
            # In the loop's own thread: it ends once nothing is left open. A loop
            # already awake can get there before the trigger is written to, so
            # it waits for that before it closes the trigger too.
            pulled = threading.Event()

            def close_all():
                pulled.wait(5)
                for open_ in list(server._map.values()):
                    open_.close()

            server.trigger.pull_trigger(close_all)
            pulled.set()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            for sock in self.socks:
                sock.close()
            logger.filters[:] = before

        self.socks = []
        self.addCleanup(stop)
        return server

    def _connect(self, server):
        sock = socket.create_connection(("127.0.0.1", server.effective_port), timeout=10)
        self.socks.append(sock)
        return sock

    def _get(self, sock):
        sock.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        return sock.recv(4096)

    def test_the_limits_production_runs_with(self):
        server = self._start()
        self.assertEqual(server.adj.channel_timeout, 300)
        self.assertEqual(server.adj.connection_limit, 500)
        self.assertTrue(server.adj.asyncore_use_poll)
        self.assertEqual(server.adj.threads, 8)
        self.assertEqual(server.adj.ident, "trobar")

    def test_the_direct_server_drops_forwarded_headers(self):
        def echo(environ, start_response):
            seen = ",".join(sorted(k for k in environ if k.startswith("HTTP_X_"))).encode()
            start_response("200 OK", [("Content-Length", str(len(seen)))])
            return [seen]

        server = self._start(echo, make=lambda app, **options: web_server.create_direct(app, 0, **options))
        sock = self._connect(server)
        sock.sendall(b"GET / HTTP/1.0\r\nHost: x\r\nX-Forwarded-For: 192.0.2.1\r\n"
                     b"X-Forwarded-Host: y:1\r\nX-Other: 1\r\n\r\n")
        answer = b""
        while chunk := sock.recv(4096):
            answer += chunk
        self.assertTrue(answer.endswith(b"\r\n\r\nHTTP_X_OTHER"), answer)

    def test_more_idle_connections_than_waitress_allows_by_default(self):
        server = self._start()
        for _ in range(130):
            self.assertIn(b"200 OK", self._get(self._connect(server)))

    def test_idle_connections_at_the_limit_are_given_back(self):
        server = self._start(connection_limit=6, channel_timeout=1, cleanup_interval=1)
        with self.assertLogs("waitress", "WARNING"):
            # The listening socket and waitress's own trigger count too.
            for _ in range(4):
                self.assertIn(b"200 OK", self._get(self._connect(server)))
            # Not accepted until the idle ones are closed.
            self.assertIn(b"200 OK", self._get(self._connect(server)))

    def test_a_request_longer_than_the_timeout_is_answered(self):
        def slow(_environ, start_response):
            time.sleep(3.5)
            start_response("200 OK", [("Content-Length", "2")])
            return [b"ok"]

        server = self._start(slow, channel_timeout=1, cleanup_interval=1)
        self.assertIn(b"200 OK", self._get(self._connect(server)))

    def test_the_warning_at_the_limit_says_who_holds_the_connections(self):
        server = self._start(connection_limit=6)
        with self.assertLogs("waitress", "WARNING") as logs:
            for _ in range(3):
                self._get(self._connect(server))
            # A client can have its answer before waitress is done with the
            # request.
            self._wait_for(lambda: not any(
                channel.requests or channel.total_outbufs_len
                for channel in list(server.active_channels.values())))
            self._connect(server)
            deadline = time.monotonic() + 5
            while not logs.records and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertIn("4 open, 0 with a request under way; most from 127.0.0.1: 4",
                      logs.records[0].getMessage())

    def _wait_for(self, condition):
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline, "gave up waiting")
            time.sleep(0.02)

    def test_a_file_download_counts_as_under_way(self):
        size = 40 * 1024 * 1024
        tmp = tempfile.TemporaryFile()
        self.addCleanup(tmp.close)
        tmp.truncate(size)

        def download(environ, start_response):
            start_response("200 OK", [("Content-Length", str(size))])
            return environ["wsgi.file_wrapper"](open(tmp.fileno(), "rb", closefd=False))

        server = self._start(download)
        # Reads the start of the answer only.
        self.assertIn(b"200 OK", self._get(self._connect(server)))
        channel, = server.active_channels.values()
        # waitress is done with the request, long before the client has the file.
        self._wait_for(lambda: not channel.requests)
        self.assertIn("1 open, 1 with a request under way", web_server._LimitReport(server)._holders())

    def test_a_request_not_answered_yet_counts_as_under_way(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(_environ, start_response):
            started.set()
            release.wait(10)
            start_response("200 OK", [("Content-Length", "2")])
            return [b"ok"]

        server = self._start(slow)
        sock = self._connect(server)
        sock.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertTrue(started.wait(10))
        self.assertIn("1 open, 1 with a request under way", web_server._LimitReport(server)._holders())
        release.set()
        self.assertIn(b"200 OK", sock.recv(4096))

    def test_the_warning_is_logged_once_a_minute(self):
        report = web_server._LimitReport(mock.Mock(active_channels={}))

        def passes(text):
            return report.filter(logging.LogRecord("waitress", logging.WARNING, "", 0, text, (), None))

        limit = "total open connections reached the connection limit, no longer accepting new connections"
        with mock.patch.object(web_server.time, "monotonic", side_effect=[100.0, 130.0, 161.0]):
            self.assertEqual([passes(limit) for _ in range(3)], [True, False, True])
        self.assertTrue(passes("Task queue depth is 3"))


if __name__ == "__main__":
    unittest.main()
