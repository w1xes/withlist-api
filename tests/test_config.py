import io
import os
import subprocess
import sys
import traceback
import uuid

import pytest
from alembic import command
from sqlalchemy import create_engine, text

import serve
from cache import CALL_TIMEOUT_SECONDS, Cache
from database import database_url, engine, health_engine
from main import parse_origins
from tests.conftest import ROOT

# Characters that break a URL built by string formatting, and '%' that breaks configparser.
AWKWARD_PASSWORD = "p@ss:w/rd %40 #?&=[x]%(y)s"


def test_database_url_defaults(monkeypatch):
    for name in ("DB_HOST", "DB_PORT", "DB_SSLMODE"):
        monkeypatch.delenv(name, raising=False)

    url = database_url()

    assert (url.drivername, url.host, url.port) == ("postgresql+psycopg2", "localhost", 5432)
    assert url.query["sslmode"] == "require"
    assert url.query["connect_timeout"] == "10"


def test_database_url_from_the_environment(monkeypatch):
    values = {
        "DB_HOST": "db.example.com",
        "DB_PORT": "6543",
        "DB_USER": "app",
        "DB_PASSWORD": AWKWARD_PASSWORD,
        "DB_NAME": "wishes",
        "DB_SSLMODE": "verify-full",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)

    url = database_url()
    _, driver_arguments = create_engine(url).dialect.create_connect_args(url)

    assert driver_arguments == {
        "host": "db.example.com",
        "port": 6543,
        "user": "app",
        "password": AWKWARD_PASSWORD,
        "dbname": "wishes",
        "sslmode": "verify-full",
        "connect_timeout": "10",
    }
    assert AWKWARD_PASSWORD not in repr(url)


def test_awkward_password_works_with_postgres_and_alembic(monkeypatch, database, alembic_config):
    role = f"test_role_{uuid.uuid4().hex[:8]}"
    literal = AWKWARD_PASSWORD.replace("'", "''")
    admin = create_engine(database_url())
    with admin.begin() as connection:
        connection.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{literal}'".replace("%", "%%"))
        connection.execute(text(f"GRANT SELECT ON alembic_version TO {role}"))
    try:
        monkeypatch.setenv("DB_USER", role)
        monkeypatch.setenv("DB_PASSWORD", AWKWARD_PASSWORD)

        buffer = io.StringIO()
        monkeypatch.setattr(alembic_config, "stdout", buffer)
        command.current(alembic_config, verbose=True)

        output = buffer.getvalue()
        assert "097b917cc3f3" in output
        assert AWKWARD_PASSWORD not in output
    finally:
        with admin.begin() as connection:
            connection.execute(text(f"REVOKE ALL ON alembic_version FROM {role}"))
            connection.execute(text(f"DROP ROLE {role}"))
        admin.dispose()


def test_pool_settings():
    assert engine.pool.size() == int(os.environ.get("DB_POOL_SIZE") or 5)
    assert engine.pool._max_overflow == int(os.environ.get("DB_MAX_OVERFLOW") or 5)
    assert engine.pool._pre_ping is True


def test_health_has_one_connection_of_its_own():
    assert health_engine.pool is not engine.pool
    assert (health_engine.pool.size(), health_engine.pool._max_overflow) == (1, 0)
    _, driver_arguments = health_engine.dialect.create_connect_args(health_engine.url)
    assert (driver_arguments["connect_timeout"], driver_arguments["tcp_user_timeout"]) == ("3", "3000")
    # Connecting and the Redis ping together stay within the 5 s of the platform.
    assert int(driver_arguments["connect_timeout"]) + CALL_TIMEOUT_SECONDS < 5


def run_python(code: str, **variables: str) -> subprocess.CompletedProcess:
    environment = {**os.environ, **variables}
    return subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=environment, capture_output=True, text=True, timeout=60
    )


def test_secret_key_is_required():
    result = run_python("import auth", SECRET_KEY="")

    assert result.returncode != 0
    assert "SECRET_KEY is not set" in result.stderr


def test_importing_the_application_prints_no_settings():
    result = run_python("import main", DB_USER="visible-user", DB_PASSWORD="visible-password", DB_HOST="visible-host")

    assert result.returncode == 0, result.stderr
    assert "visible" not in result.stdout + result.stderr


def test_migrations_do_not_need_the_secret_key():
    result = run_python("import models", SECRET_KEY="")

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("value", "origins"),
    [
        ("http://localhost:5173", ["http://localhost:5173"]),
        (" https://a.example.com/ , https://b.example.com,", ["https://a.example.com", "https://b.example.com"]),
        ("", []),
    ],
)
def test_allowed_origins_are_trimmed(value, origins):
    assert parse_origins(value) == origins


@pytest.mark.parametrize(("value", "port"), [(None, 8000), ("", 8000), ("10000", 10000)])
def test_server_listens_on_port(monkeypatch, value, port):
    if value is None:
        monkeypatch.delenv("PORT", raising=False)
    else:
        monkeypatch.setenv("PORT", value)
    started = {}
    monkeypatch.setattr(serve.uvicorn, "run", lambda app, **options: started.update(options, app=app))

    serve.main()

    assert (started["app"], started["host"], started["port"], started["workers"]) == ("main:app", "0.0.0.0", port, 1)


def test_tls_certificate_is_verified():
    options = Cache("rediss://cache.example.com:6379").client.connection_pool.connection_kwargs

    assert options["ssl_cert_reqs"] == "required"
    assert options["ssl_check_hostname"] is True
    assert "ssl_ca_data" not in options


def test_private_ca_can_be_added():
    options = Cache("rediss://cache.example.com:6379", ca_cert="PEM").client.connection_pool.connection_kwargs

    assert options["ssl_ca_data"] == "PEM"


def test_plain_redis_url_gets_no_tls_options():
    options = Cache("redis://localhost:6379", ca_cert="PEM").client.connection_pool.connection_kwargs

    assert not any(name.startswith("ssl_") for name in options)


# Dummy values. Without percent-encoding, "#", "/", "?" and "[" in a password break the address.
@pytest.mark.parametrize(
    "url",
    [
        "rediss://default:Abc#Secretpart@cache.example.invalid:6379",
        "rediss://default:Abc/Secretpart@cache.example.invalid:6379",
        "rediss://default:Abc?Secretpart@cache.example.invalid:6379",
        "rediss://default:Abc[Secretpart@cache.example.invalid:6379",
        # Parses as host "default" with port 123: the error would appear only in later log lines.
        "redis://default:123/Secretpart@cache.example.invalid:6379",
        "redis://cache.example.invalid:6379/0?max_connections=Secretpart",
        "valkeys://default:Secretpart@cache.example.invalid:6379",
    ],
)
def test_malformed_redis_url_is_rejected_without_quoting_it(url):
    with pytest.raises(ValueError, match="REDIS_URL is malformed") as caught:
        Cache(url)

    assert "Secretpart" not in "".join(traceback.format_exception(caught.value))


def test_malformed_redis_url_stops_the_start_without_printing_it():
    result = run_python("import main", REDIS_URL="rediss://default:Abc#Secretpart@cache.example.invalid:6379")

    assert result.returncode != 0
    assert "REDIS_URL is malformed" in result.stderr
    assert "Abc" not in result.stdout + result.stderr


@pytest.mark.parametrize("url", [" redis://cache.example.com:6380/2", "redis://cache.example.com:6380/2 \r\n"])
def test_spaces_around_the_redis_url_are_ignored(url):
    options = Cache(url).client.connection_pool.connection_kwargs

    assert (options["host"], options["port"], options["db"]) == ("cache.example.com", 6380, 2)


def test_percent_encoded_redis_password():
    options = Cache("redis://default:a%23b%2Fc%3Fd%40e@cache.example.com:6379").client.connection_pool.connection_kwargs

    assert options["password"] == "a#b/c?d@e"
