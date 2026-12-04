"""Redis is only a cache: whatever happens to it, every endpoint answers and answers quickly."""

import os
import socket
import time
from urllib.parse import urlsplit

import pytest

import main
from cache import Cache
from tests.helpers import new_user

# "About a second" for the failed cache call plus the time of the request itself.
MAX_SECONDS = 2.0
SCENARIOS = ("server down", "wrong password", "TLS error", "server hangs", "name lookup hangs")


@pytest.fixture(params=SCENARIOS)
def broken_redis(request, monkeypatch):
    """Replace the cache of the application with one whose Redis fails in the given way."""
    working = urlsplit(os.environ.get("REDIS_URL") or "redis://localhost:6379")
    address = f"{working.hostname}:{working.port or 6379}"
    silent = None

    if request.param == "server down":
        url = "redis://127.0.0.1:1/0"
    elif request.param == "wrong password":
        url = f"redis://:wrong-password@{address}/0"
    elif request.param == "TLS error":
        # A TLS client talking to a server without TLS.
        url = f"rediss://{address}/0"
    elif request.param == "server hangs":
        # Accepts the TCP connection and never answers.
        silent = socket.socket()
        silent.bind(("127.0.0.1", 0))
        silent.listen(100)
        url = f"redis://127.0.0.1:{silent.getsockname()[1]}/0"
    else:
        real_lookup = socket.getaddrinfo

        def slow_lookup(host, *args, **kwargs):
            if host == "redis.invalid":
                time.sleep(4)
            return real_lookup(host, *args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", slow_lookup)
        url = "redis://redis.invalid:6379/0"

    monkeypatch.setattr(main, "cache", Cache(url))
    yield request.param
    if silent:
        silent.close()


def test_every_endpoint_works_without_redis(client, database, broken_redis):
    def call(method: str, url: str, **kwargs):
        # Forget the earlier failure, so that every request really tries Redis (the worst case).
        main.cache._skip_until = 0.0
        started = time.monotonic()
        response = client.request(method, url, **kwargs)
        elapsed = time.monotonic() - started
        assert response.status_code == 200, f"{method} {url}: {response.status_code} {response.text}"
        assert elapsed < MAX_SECONDS, f"{method} {url} took {elapsed:.2f} s"
        return response.json()

    _, headers = new_user(client)
    wishlist = call("POST", "/wishlists", json={"title": "Birthday"}, headers=headers)
    items_url = f"/wishlists/{wishlist['id']}/items"
    item = call("POST", items_url, json={"title": "Book"}, headers=headers)

    assert wishlist["id"] in [w["id"] for w in call("GET", "/wishlists")]
    assert [w["id"] for w in call("GET", "/my-wishlists", headers=headers)] == [wishlist["id"]]
    assert call("GET", f"/wishlists/{wishlist['id']}")["items_count"] == 1
    assert [i["id"] for i in call("GET", items_url)] == [item["id"]]
    assert call("POST", f"{items_url}/{item['id']}/mark", headers=headers)["marked"] is True
    assert len(call("GET", f"{items_url}/{item['id']}/statuses", headers=headers)) == 1
    call("DELETE", f"{items_url}/{item['id']}", headers=headers)
    assert call("GET", items_url) == []

    health = call("GET", "/health")
    assert (health["status"], health["redis"]) == ("healthy", "unhealthy")


def test_redis_is_skipped_for_a_while_after_a_failure(monkeypatch):
    cache = Cache("redis://127.0.0.1:1/0")
    assert cache.get("all_wishlists") == (None, None)

    def unexpected(*args):
        raise AssertionError("Redis must not be called")

    monkeypatch.setattr(cache.client, "mget", unexpected)
    monkeypatch.setattr(cache.client, "eval", unexpected)

    assert cache.get("all_wishlists") == (None, None)
    cache.setex("all_wishlists", 300, "[]", "")
