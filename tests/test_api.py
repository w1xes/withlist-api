import asyncio
import time
import uuid

import httpx
from sqlalchemy import text

import main
from database import DB_POOL_TIMEOUT, engine
from tests.helpers import new_user


def row(query: str, **parameters):
    """Read straight from Postgres, bypassing the API and the cache."""
    with engine.connect() as connection:
        return connection.execute(text(query), parameters).one_or_none()


def test_round_trip_is_written_to_postgres(client, database, clean_cache):
    owner, owner_headers = new_user(client)
    friend, friend_headers = new_user(client, full_name="Friend")
    assert client.get("/users/me", headers=owner_headers).json()["id"] == owner["id"]
    assert row("SELECT full_name FROM users WHERE id = :id", id=owner["id"]) == (None,)

    wishlist = client.post("/wishlists", json={"title": "Birthday"}, headers=owner_headers).json()
    assert row("SELECT title, user_id FROM wishlists WHERE id = :id", id=wishlist["id"]) == ("Birthday", owner["id"])

    items_url = f"/wishlists/{wishlist['id']}/items"
    item = client.post(items_url, json={"title": "Book", "priority": 2}, headers=owner_headers).json()
    assert row("SELECT title, priority, wishlist_id FROM wish_items WHERE id = :id", id=item["id"]) == (
        "Book",
        2,
        wishlist["id"],
    )
    assert [listed["id"] for listed in client.get(items_url).json()] == [item["id"]]
    assert client.get(f"/wishlists/{wishlist['id']}").json()["items_count"] == 1

    marked = client.post(f"{items_url}/{item['id']}/mark", headers=friend_headers)
    assert marked.json() == {"message": "Item status updated", "marked": True}
    assert row("SELECT user_id, marked FROM wish_item_statuses WHERE item_id = :id", id=item["id"]) == (
        friend["id"],
        True,
    )
    statuses = client.get(f"{items_url}/{item['id']}/statuses", headers=owner_headers).json()
    assert [(status["user_name"], status["marked"]) for status in statuses] == [("Friend", True)]

    assert client.delete(f"{items_url}/{item['id']}", headers=owner_headers).status_code == 200
    assert row("SELECT id FROM wish_items WHERE id = :id", id=item["id"]) is None


def test_answers_are_cached(client, database, clean_cache):
    owner, headers = new_user(client)
    client.post("/wishlists", json={"title": "Birthday"}, headers=headers)

    first = client.get("/my-wishlists", headers=headers).json()
    client.get("/wishlists")

    assert main.cache.client.ttl(f"user_{owner['id']}_wishlists") > 0
    assert main.cache.client.ttl("all_wishlists") > 0
    assert client.get("/my-wishlists", headers=headers).json() == first


def test_changes_invalidate_the_cache(client, database, clean_cache):
    _, headers = new_user(client)

    def mine() -> list[tuple[str, int]]:
        return [(w["title"], w["items_count"]) for w in client.get("/my-wishlists", headers=headers).json()]

    def everyone(wishlist_id: int) -> int:
        return next(w["items_count"] for w in client.get("/wishlists").json() if w["id"] == wishlist_id)

    first = client.post("/wishlists", json={"title": "First"}, headers=headers).json()
    assert mine() == [("First", 0)]
    client.post("/wishlists", json={"title": "Second"}, headers=headers)
    assert sorted(mine()) == [("First", 0), ("Second", 0)]
    assert everyone(first["id"]) == 0

    items_url = f"/wishlists/{first['id']}/items"
    assert client.get(items_url).json() == []
    item = client.post(items_url, json={"title": "Book"}, headers=headers).json()
    assert [listed["id"] for listed in client.get(items_url).json()] == [item["id"]]
    assert ("First", 1) in mine()
    assert everyone(first["id"]) == 1

    assert client.get(f"{items_url}/{item['id']}/statuses", headers=headers).json() == []
    client.post(f"{items_url}/{item['id']}/mark", headers=headers)
    assert client.get(items_url).json()[0]["is_marked"] is True
    assert len(client.get(f"{items_url}/{item['id']}/statuses", headers=headers).json()) == 1

    client.delete(f"{items_url}/{item['id']}", headers=headers)
    assert client.get(items_url).json() == []
    assert client.get(f"{items_url}/{item['id']}/statuses", headers=headers).json() == []
    assert ("First", 0) in mine()
    assert everyone(first["id"]) == 0


def test_more_requests_than_connections_and_threads(database):
    # More than the 10 pool connections and the 40 worker threads. Without the limit in get_db
    # this ends in "QueuePool limit ... reached" errors after the pool timeout.
    async def burst() -> list[int]:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            email = f"burst-{uuid.uuid4().hex}@example.com"
            await client.post("/register", json={"email": email, "password": "test-password"})
            token = await client.post("/token", data={"username": email, "password": "test-password"})
            headers = {"Authorization": f"Bearer {token.json()['access_token']}"}
            responses = await asyncio.gather(*(client.get("/users/me", headers=headers) for _ in range(150)))
            return [response.status_code for response in responses]

    started = time.monotonic()

    assert asyncio.run(burst()) == [200] * 150
    assert time.monotonic() - started < DB_POOL_TIMEOUT


def test_cors_allows_only_configured_origins(client):
    def preflight(origin: str):
        headers = {"Origin": origin, "Access-Control-Request-Method": "GET"}
        return client.options("/wishlists", headers=headers)

    assert preflight(main.origins[0]).headers["access-control-allow-origin"] == main.origins[0]
    assert preflight("http://other.invalid").status_code == 400
