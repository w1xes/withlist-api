"""Migrations, each test in a new empty database (the database user needs the CREATEDB right)."""

import uuid

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.pool import NullPool

from database import database_url
from models import Base

TABLES = {"users", "wishlists", "wish_items", "wish_item_statuses"}
INDEXES = {
    "ix_users_email",
    "ix_users_id",
    "ix_wishlists_id",
    "ix_wishlists_title",
    "ix_wish_items_id",
    "ix_wish_items_title",
    "ix_wish_item_statuses_id",
}


@pytest.fixture
def empty_database(monkeypatch):
    """Create a database, point DB_NAME at it and drop it afterwards."""
    name = f"test_migrations_{uuid.uuid4().hex[:8]}"
    admin = create_engine(database_url(), isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
    monkeypatch.setenv("DB_NAME", name)
    engine = create_engine(database_url(), poolclass=NullPool)
    yield engine
    engine.dispose()
    with admin.connect() as connection:
        connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    admin.dispose()


def tables(engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def full_name_nullable(engine) -> bool:
    return next(c["nullable"] for c in inspect(engine).get_columns("users") if c["name"] == "full_name")


def revision(engine) -> str | None:
    with engine.connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()


def test_upgrade_head_creates_the_full_schema(empty_database, alembic_config):
    command.upgrade(alembic_config, "head")

    assert tables(empty_database) == TABLES | {"alembic_version"}
    inspector = inspect(empty_database)
    assert {index["name"] for table in TABLES for index in inspector.get_indexes(table)} == INDEXES
    assert revision(empty_database) == "097b917cc3f3"


def test_migrations_match_the_models(empty_database, alembic_config):
    command.upgrade(alembic_config, "head")

    # Raises if autogenerate would produce a new operation.
    command.check(alembic_config)


def test_second_revision_makes_full_name_nullable(empty_database, alembic_config):
    command.upgrade(alembic_config, "b53f680d0719")
    assert full_name_nullable(empty_database) is False

    command.upgrade(alembic_config, "097b917cc3f3")
    assert full_name_nullable(empty_database) is True


def test_downgrade_and_upgrade_again(empty_database, alembic_config):
    command.upgrade(alembic_config, "head")
    with empty_database.begin() as connection:
        connection.execute(text("INSERT INTO users (email, hashed_password) VALUES ('no-name@example.com', 'x')"))

    command.downgrade(alembic_config, "b53f680d0719")
    assert full_name_nullable(empty_database) is False
    with empty_database.connect() as connection:
        assert connection.execute(text("SELECT full_name FROM users")).scalar_one() == ""

    command.downgrade(alembic_config, "base")
    assert tables(empty_database) == {"alembic_version"}
    assert revision(empty_database) is None

    command.upgrade(alembic_config, "head")
    assert tables(empty_database) == TABLES | {"alembic_version"}


def test_existing_database_is_stamped_without_losing_data(empty_database, alembic_config):
    # What the application did at startup before: tables without alembic_version.
    Base.metadata.create_all(empty_database)
    with empty_database.begin() as connection:
        connection.execute(text("INSERT INTO users (email, hashed_password) VALUES ('old@example.com', 'x')"))

    # Without a stamp the first revision tries to create tables that are already there.
    with pytest.raises(ProgrammingError, match="already exists"):
        command.upgrade(alembic_config, "head")

    command.stamp(alembic_config, "head")
    command.upgrade(alembic_config, "head")
    command.check(alembic_config)

    assert revision(empty_database) == "097b917cc3f3"
    with empty_database.connect() as connection:
        assert connection.execute(text("SELECT email FROM users")).scalar_one() == "old@example.com"
