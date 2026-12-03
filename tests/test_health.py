import time

from sqlalchemy import create_engine

import main
from database import DB_MAX_OVERFLOW, DB_POOL_SIZE, engine


def test_health(client, database):
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["database"], body["redis"]) == ("healthy", "healthy", "healthy")


def test_health_without_database(client, monkeypatch):
    # Nothing listens on port 1, so every connection attempt fails at once.
    unreachable = create_engine("postgresql+psycopg2://nobody@127.0.0.1:1/nothing")
    monkeypatch.setattr(main, "health_engine", unreachable)

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["status"] == "unhealthy"
    assert response.json()["database"] == "unhealthy"


def test_health_while_the_application_pool_is_busy(client, database):
    busy = [engine.connect() for _ in range(DB_POOL_SIZE + DB_MAX_OVERFLOW)]
    try:
        started = time.monotonic()
        response = client.get("/health")
        elapsed = time.monotonic() - started
    finally:
        for connection in busy:
            connection.close()

    assert response.status_code == 200, response.text
    assert response.json()["database"] == "healthy"
    # The health check of the platform gives up after 5 s.
    assert elapsed < 5


def test_version(client, monkeypatch):
    monkeypatch.setenv("GIT_SHA", "0123456789abcdef0123456789abcdef01234567")

    assert client.get("/version").json() == {"sha": "0123456789abcdef0123456789abcdef01234567"}


def test_version_without_git_sha(client, monkeypatch):
    monkeypatch.delenv("GIT_SHA", raising=False)

    assert client.get("/version").json() == {"sha": "unknown"}
