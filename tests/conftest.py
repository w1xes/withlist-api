"""Tests run against a real Postgres and Redis, configured by the same variables as the application:
DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME and REDIS_URL. Use throwaway instances only.
"""

import io
import os
from pathlib import Path

# Set before any application module reads the environment.
os.environ.setdefault("SECRET_KEY", "test-only-secret-key")
os.environ.setdefault("DB_SSLMODE", "disable")

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CACHE_KEY_PATTERNS = ("all_wishlists", "user_*_wishlists", "wishlist_items_*", "item_statuses_*", "generation:*")


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    # Without the ini file env.py leaves the logging setup of pytest alone. Command output goes
    # to a buffer: the default stream is replaced and closed by pytest between tests.
    config = Config(stdout=io.StringIO())
    config.set_main_option("script_location", str(ROOT / "alembic"))
    return config


@pytest.fixture(scope="session")
def database(alembic_config):
    """Create the schema the same way a deployment does: alembic upgrade head."""
    command.upgrade(alembic_config, "head")


@pytest.fixture
def client():
    """HTTP client of the application. It does not need the database by itself."""
    from main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def clean_cache():
    """Remove cached answers, which may belong to an earlier database."""
    import main

    def clear() -> None:
        for pattern in CACHE_KEY_PATTERNS:
            for key in main.cache.client.scan_iter(pattern):
                main.cache.client.delete(key)

    clear()
    yield
    clear()
