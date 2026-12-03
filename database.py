from anyio import Semaphore
from dotenv import load_dotenv
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import os

load_dotenv()

# Seconds to wait for a new connection. A suspended managed database needs a moment to wake up.
DB_CONNECT_TIMEOUT = 10
# Seconds a request waits for a free connection when the whole pool is in use.
DB_POOL_TIMEOUT = 10
# The same two limits for /health. The platform gives the whole check 5 s, and up to 1 s of it
# belongs to the Redis ping.
HEALTH_CONNECT_TIMEOUT = 3
HEALTH_POOL_TIMEOUT = 1


def env_int(name: str, default: int) -> int:
    """Read an integer setting. An unset or empty variable means the default."""
    return int(os.getenv(name) or default)


def database_url() -> URL:
    """Database address from the DB_* variables, shared by the application and Alembic.

    URL.create takes every part separately, so no character in the password needs escaping,
    and the password is masked when the URL object is printed.
    """
    return URL.create(
        "postgresql+psycopg2",
        username=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        host=os.getenv("DB_HOST") or "localhost",
        port=env_int("DB_PORT", 5432),
        database=os.getenv("DB_NAME"),
        query={
            # TLS is required unless it is turned off explicitly (local Postgres without TLS).
            "sslmode": os.getenv("DB_SSLMODE") or "require",
            "connect_timeout": str(DB_CONNECT_TIMEOUT),
        },
    )


# One process holds at most DB_POOL_SIZE + DB_MAX_OVERFLOW connections, plus one for /health.
DB_POOL_SIZE = env_int("DB_POOL_SIZE", 5)
DB_MAX_OVERFLOW = env_int("DB_MAX_OVERFLOW", 5)

# psycopg2 does not create server-side prepared statements, so the engine also works through
# a transaction-mode pooler (PgBouncer, the pooled endpoint of Neon).
engine = create_engine(
    database_url(),
    pool_size=DB_POOL_SIZE,
    max_overflow=DB_MAX_OVERFLOW,
    pool_timeout=DB_POOL_TIMEOUT,
    # Check a pooled connection before use: a managed database closes idle connections.
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# /health has a connection of its own. With the shared pool it waited behind slow requests and
# reported a reachable database as unhealthy.
health_engine = create_engine(
    database_url().update_query_dict({
        "connect_timeout": str(HEALTH_CONNECT_TIMEOUT),
        # Milliseconds. There is only one connection: if the network silently drops it, it must
        # fail soon instead of staying checked out until TCP gives up.
        "tcp_user_timeout": str(HEALTH_CONNECT_TIMEOUT * 1000),
    }),
    pool_size=1,
    max_overflow=0,
    pool_timeout=HEALTH_POOL_TIMEOUT,
    pool_pre_ping=True,
)

Base = declarative_base()


# At most one request per pool connection uses the database at a time. The others wait here without
# occupying a worker thread. Without this limit a burst of requests can lock up: every thread waits
# for a connection, while the requests that hold the connections wait for a free thread.
db_slots = Semaphore(max(1, DB_POOL_SIZE + DB_MAX_OVERFLOW))


async def get_db():
    async with db_slots:
        db = SessionLocal()
        try:
            yield db
        finally:
            await run_in_threadpool(db.close)
