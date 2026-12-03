"""Requests that run at the same time: the endpoints are plain functions in parallel threads."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from sqlalchemy import event, text

import main
from crud import mark_item_status
from database import SessionLocal
from tests.helpers import PASSWORD, new_user, own_connections, wait_for_blocked_queries


def new_item(client) -> tuple[dict, dict, str, int]:
    """A user with one wishlist and one item: user, auth headers, item URL and item id."""
    user, headers = new_user(client)
    wishlist = client.post("/wishlists", json={"title": "Birthday"}, headers=headers).json()
    items_url = f"/wishlists/{wishlist['id']}/items"
    item = client.post(items_url, json={"title": "Book"}, headers=headers).json()
    return user, headers, f"{items_url}/{item['id']}", item["id"]


@contextmanager
def locked_item(item_id: int):
    """Hold the row of the item, so that requests changing it pile up behind this lock."""
    with own_connections().connect() as connection:
        connection.execute(text("SELECT id FROM wish_items WHERE id = :id FOR UPDATE"), {"id": item_id})
        yield
        connection.rollback()


def one_behind_the_other(item_id: int, *calls) -> list:
    """Start the calls while the item is locked, each one after the previous one has begun to wait."""
    with ThreadPoolExecutor(len(calls)) as pool:
        with locked_item(item_id):
            futures = []
            for call in calls:
                futures.append(pool.submit(call))
                wait_for_blocked_queries(len(futures))
        return [future.result(timeout=30) for future in futures]


def count_statuses(item_id: int) -> int:
    with own_connections().connect() as connection:
        query = text("SELECT count(*) FROM wish_item_statuses WHERE item_id = :id")
        return connection.execute(query, {"id": item_id}).scalar_one()


def test_parallel_registrations_with_one_email(client, database, monkeypatch):
    parties = 5
    everyone_checked = threading.Barrier(parties)
    real_lookup = main.get_user_by_email

    def check_then_wait(db, email):
        found = real_lookup(db, email=email)
        if found is None:
            # All requests have seen that the address is free before the first one inserts it.
            everyone_checked.wait(timeout=10)
        return found

    monkeypatch.setattr(main, "get_user_by_email", check_then_wait)
    body = {"email": f"twice-{uuid.uuid4().hex}@example.com", "password": PASSWORD}

    with ThreadPoolExecutor(parties) as pool:
        futures = [pool.submit(client.post, "/register", json=body) for _ in range(parties)]
        responses = [future.result(timeout=30) for future in futures]

    assert sorted(response.status_code for response in responses) == [200] + [400] * (parties - 1)
    assert {r.json()["detail"] for r in responses if r.status_code == 400} == {"Email already registered"}


def test_parallel_marks_toggle_one_after_the_other(client, database, clean_cache):
    _, headers, url, item_id = new_item(client)

    def mark():
        return client.post(f"{url}/mark", headers=headers)

    responses = one_behind_the_other(item_id, mark, mark)

    assert [(r.status_code, r.json()["marked"]) for r in responses] == [(200, True), (200, False)]
    assert client.get(url.rsplit("/", 1)[0]).json()[0]["is_marked"] is False


def test_mark_toggles_even_if_its_transaction_started_first(client, database, clean_cache):
    user, _, url, item_id = new_item(client)

    with SessionLocal() as waiting, SessionLocal() as first:
        # The transaction of "waiting" starts now, but it writes only after "first" has committed.
        waiting.execute(text("SELECT 1"))
        assert mark_item_status(first, item_id, user["id"]).marked is True
        assert mark_item_status(waiting, item_id, user["id"]).marked is False

    assert client.get(url.rsplit("/", 1)[0]).json()[0]["is_marked"] is False


def test_parallel_deletes_succeed_once(client, database, clean_cache):
    _, headers, url, item_id = new_item(client)

    def delete():
        return client.delete(url, headers=headers)

    responses = one_behind_the_other(item_id, delete, delete)

    assert [r.status_code for r in responses] == [200, 404]


@pytest.mark.parametrize("first", ["mark", "delete"])
def test_mark_and_delete_of_one_item_at_once(client, database, clean_cache, first):
    _, headers, url, item_id = new_item(client)
    calls = {
        "mark": lambda: client.post(f"{url}/mark", headers=headers),
        "delete": lambda: client.delete(url, headers=headers),
    }
    order = [first, "delete" if first == "mark" else "mark"]

    responses = one_behind_the_other(item_id, *(calls[name] for name in order))

    statuses = dict(zip(order, (r.status_code for r in responses)))
    assert statuses == {"delete": 200, "mark": 200 if first == "mark" else 404}
    assert count_statuses(item_id) == 0


def run_after_next_commit(db, action) -> None:
    """Run the action right after the next commit of the session, before the code behind it goes on.

    A delete that waited for that commit may run exactly there. Doing it from the event makes the
    order certain instead of leaving it to the timing of two requests.
    """
    event.listen(db, "after_commit", lambda session: action(), once=True)


def newest_item_id(wishlist_items_url: str) -> int:
    with own_connections().connect() as connection:
        query = text("SELECT max(id) FROM wish_items WHERE wishlist_id = :id")
        return connection.execute(query, {"id": int(wishlist_items_url.split("/")[2])}).scalar_one()


def test_mark_answers_if_the_item_is_deleted_right_after_its_commit(client, database, clean_cache, monkeypatch):
    _, headers, url, item_id = new_item(client)
    real_mark = main.mark_item_status
    deletes = []

    def mark_followed_by_delete(db, **kwargs):
        run_after_next_commit(db, lambda: deletes.append(client.delete(url, headers=headers).status_code))
        return real_mark(db=db, **kwargs)

    monkeypatch.setattr(main, "mark_item_status", mark_followed_by_delete)
    response = client.post(f"{url}/mark", headers=headers)

    assert deletes == [200]
    assert (response.status_code, response.json()) == (200, {"message": "Item status updated", "marked": True})
    assert count_statuses(item_id) == 0


def test_add_item_answers_if_the_item_is_deleted_right_after_its_commit(client, database, clean_cache, monkeypatch):
    _, headers, url, _ = new_item(client)
    items_url = url.rsplit("/", 1)[0]
    real_add = main.add_wish_item
    deleted = []

    def delete_the_new_item():
        deleted.append(client.delete(f"{items_url}/{newest_item_id(items_url)}", headers=headers))

    def add_followed_by_delete(db, **kwargs):
        run_after_next_commit(db, delete_the_new_item)
        return real_add(db=db, **kwargs)

    monkeypatch.setattr(main, "add_wish_item", add_followed_by_delete)
    response = client.post(items_url, json={"title": "Pen", "description": "Blue"}, headers=headers)

    assert [r.status_code for r in deleted] == [200]
    assert response.status_code == 200, response.text
    # Everything the answer contains was read before the row disappeared.
    assert response.json() == deleted[0].json()
    assert (response.json()["title"], response.json()["description"], response.json()["priority"]) == ("Pen", "Blue", 1)
    assert [item["title"] for item in client.get(items_url).json()] == ["Book"]
