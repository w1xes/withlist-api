"""Invalidation while other requests, another instance or a failing Redis get in the way."""

import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import main
from cache import Cache
from tests.helpers import new_user

REDIS_URL = os.environ.get("REDIS_URL") or "redis://localhost:6379"
# A key that no wishlist uses and that clean_cache removes.
KEY = "wishlist_items_0"


def eventually(condition, seconds: float = 3.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.01)


@pytest.fixture
def hung_redis_url():
    """A server that accepts the TCP connection and never answers."""
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(200)
        yield f"redis://127.0.0.1:{silent.getsockname()[1]}/0"


@pytest.mark.parametrize("endpoint", ["all wishlists", "my wishlists", "items", "statuses"])
def test_answer_read_before_a_change_is_not_cached_after_it(client, database, clean_cache, monkeypatch, endpoint):
    user, headers = new_user(client)
    wishlist = client.post("/wishlists", json={"title": "First"}, headers=headers).json()
    items_url = f"/wishlists/{wishlist['id']}/items"
    item = client.post(items_url, json={"title": "Book"}, headers=headers).json()

    def add_wishlist():
        assert client.post("/wishlists", json={"title": "Second"}, headers=headers).status_code == 200

    def add_item():
        assert client.post(items_url, json={"title": "Pen"}, headers=headers).status_code == 200

    def mark():
        assert client.post(f"{items_url}/{item['id']}/mark", headers=headers).status_code == 200

    def own(response) -> int:
        return sum(w["user_id"] == user["id"] for w in response)

    url, key, change, size, before = {
        "all wishlists": ("/wishlists", "all_wishlists", add_wishlist, own, 1),
        "my wishlists": ("/my-wishlists", f"user_{user['id']}_wishlists", add_wishlist, own, 1),
        "items": (items_url, f"wishlist_items_{wishlist['id']}", add_item, len, 1),
        "statuses": (f"{items_url}/{item['id']}/statuses", f"item_statuses_{item['id']}", mark, len, 0),
    }[endpoint]
    real_setex = main.cache.setex

    def change_before_storing(*args):
        # The endpoint has queried the database and not yet stored the answer.
        monkeypatch.setattr(main.cache, "setex", real_setex)
        change()
        real_setex(*args)

    monkeypatch.setattr(main.cache, "setex", change_before_storing)

    assert size(client.get(url, headers=headers).json()) == before
    assert size(client.get(url, headers=headers).json()) == before + 1
    # The fresh answer is cached as usual.
    assert main.cache.client.ttl(key) > 0
    assert size(client.get(url, headers=headers).json()) == before + 1


def test_invalidation_by_another_instance_is_respected(clean_cache):
    old_instance, new_instance = Cache(REDIS_URL), Cache(REDIS_URL)
    value, generation = old_instance.get(KEY)
    assert value is None

    new_instance.delete(KEY)
    old_instance.setex(KEY, 60, "read before the change", generation)
    value, generation = old_instance.get(KEY)
    assert value is None

    old_instance.setex(KEY, 60, "read after the change", generation)
    assert new_instance.get(KEY)[0] == "read after the change"


def test_writes_do_not_queue_behind_a_hung_redis(client, database, monkeypatch, hung_redis_url):
    _, headers = new_user(client)
    monkeypatch.setattr(main, "cache", Cache(hung_redis_url))
    writes = 60

    started = time.monotonic()
    with ThreadPoolExecutor(writes) as pool:
        futures = [pool.submit(client.post, "/wishlists", json={"title": "x"}, headers=headers) for _ in range(writes)]
        statuses = [future.result(timeout=60).status_code for future in futures]

    assert statuses == [200] * writes
    # If every write waited for Redis, ten at a time would take about six seconds.
    assert time.monotonic() - started < 3.5


def test_a_hung_redis_does_not_pile_up_threads(hung_redis_url):
    cache = Cache(hung_redis_url)
    assert cache.get(KEY) == (None, None)
    threads = threading.active_count()

    started = time.monotonic()
    for number in range(50):
        cache.delete(f"wishlist_items_{number}")

    assert time.monotonic() - started < 0.5
    assert threading.active_count() <= threads + 1


def test_invalidations_nobody_waits_for_reach_redis(clean_cache, monkeypatch):
    cache = Cache(REDIS_URL)
    other = f"{KEY}0"
    for key in (KEY, other):
        cache.client.setex(key, 60, "old")
    answering = threading.Event()
    real_invalidate = cache._invalidate

    def slow_invalidate(*keys):
        assert answering.wait(10)
        real_invalidate(*keys)

    monkeypatch.setattr(cache, "_invalidate", slow_invalidate)
    cache._skip_until = time.monotonic() + 60  # as after a failed call

    cache.delete(KEY)
    cache.delete(other)  # while the first one is still being sent
    cache._skip_until = 0.0  # for example after a successful ping
    # The old values are still there, so reads must not use Redis yet.
    assert cache.get(KEY) == (None, None)

    answering.set()
    eventually(lambda: not cache._sending)
    assert cache.client.exists(KEY, other) == 0
    assert cache.get(KEY)[1]  # reads use Redis again, and the key has a generation
