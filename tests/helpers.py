import time
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from database import database_url

PASSWORD = "test-password"


def new_user(client: TestClient, full_name: str | None = None) -> tuple[dict, dict]:
    """Register a user with a unique email and log in. Returns the user and the auth headers."""
    email = f"user-{uuid.uuid4().hex}@example.com"
    registered = client.post("/register", json={"email": email, "password": PASSWORD, "full_name": full_name})
    assert registered.status_code == 200, registered.text
    token = client.post("/token", data={"username": email, "password": PASSWORD})
    assert token.status_code == 200, token.text
    return registered.json(), {"Authorization": f"Bearer {token.json()['access_token']}"}


def own_connections():
    """Connections for a test itself, outside the pools of the application."""
    return create_engine(database_url(), poolclass=NullPool)


def wait_for_blocked_queries(count: int, seconds: float = 10.0) -> None:
    """Wait until that many sessions of the test database wait for a lock."""
    query = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + seconds
    with own_connections().execution_options(isolation_level="AUTOCOMMIT").connect() as connection:
        while (blocked := connection.execute(query).scalar_one()) != count:
            assert time.monotonic() < deadline, f"{blocked} queries wait for a lock, expected {count}"
            time.sleep(0.05)
