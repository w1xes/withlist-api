"""SIGTERM, as sent by "docker stop" and by the platform when it replaces an instance."""

import os
import socket
import subprocess
import sys
import threading
import time

import httpx
import pytest
from sqlalchemy import text

from tests.conftest import ROOT
from tests.helpers import own_connections, wait_for_blocked_queries

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Windows has no SIGTERM")

# "docker stop" kills the process this many seconds after SIGTERM.
DOCKER_STOP_SECONDS = 10


def test_exits_in_time_while_a_query_is_blocked(database):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    server = subprocess.Popen(
        [sys.executable, "-m", "serve"],
        cwd=ROOT,
        env={**os.environ, "PORT": str(port)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    def blocked_request():
        try:
            httpx.get(f"{base}/wishlists/1", timeout=30)
        except httpx.HTTPError:
            pass

    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                httpx.get(f"{base}/version", timeout=1)
                break
            except httpx.HTTPError:
                assert time.monotonic() < deadline and server.poll() is None, "the server did not start"
                time.sleep(0.1)
        with own_connections().connect() as lock:
            lock.execute(text("LOCK TABLE wishlists IN ACCESS EXCLUSIVE MODE"))
            request = threading.Thread(target=blocked_request, daemon=True)
            request.start()
            wait_for_blocked_queries(1)

            started = time.monotonic()
            server.terminate()
            # The lock is held all the time. Waiting longer than "docker stop" would, so that a too
            # slow shutdown fails below with its duration and the log of the server.
            output, _ = server.communicate(timeout=3 * DOCKER_STOP_SECONDS)
            seconds = time.monotonic() - started

            lock.rollback()
        request.join(timeout=30)
        assert server.returncode == 0, output
        # The process left although the request was still blocked, and before it would be killed.
        assert "Exiting although a request is still running in a worker thread" in output, output
        assert seconds < DOCKER_STOP_SECONDS, f"{seconds:.2f} s from SIGTERM to exit\n{output}"
    finally:
        if server.poll() is None:
            server.kill()
            server.communicate()
