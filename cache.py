"""Optional Redis cache.

Redis only holds copies of database answers. No Redis failure (down, wrong password, TLS error,
hung server) may break a request or delay it by more than about a second: a failed call is logged
and the request is answered from the database.

An answer read from the database just before a change must not be cached after that change has
removed the key. So every invalidation also writes a new random "generation" next to the key, and
an answer is stored only if the generation is still the one seen before the database query. Redis
compares them itself, so this also holds between two instances that overlap during a deploy.
"""

import logging
import threading
import time
import uuid
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from urllib.parse import urlsplit

import redis

# Socket timeouts of the client: TCP connect, TLS handshake and every command.
SOCKET_TIMEOUT_SECONDS = 1.0
# Upper bound for one cache call as seen by a request. Socket timeouts do not cover the DNS lookup,
# which takes several seconds when a Redis container is stopped, so each call runs in its own
# thread and the request stops waiting for it after this time.
CALL_TIMEOUT_SECONDS = 1.0
# After a failure, reads and writes skip Redis for this long instead of waiting again.
RETRY_AFTER_SECONDS = 5.0
# How long the generation of an invalidated key is kept. It only has to outlast a request that is
# between reading the generation and storing its answer.
GENERATION_TTL_SECONDS = 3600

# Stores ARGV[2] in KEYS[1] for ARGV[1] seconds if the generation in KEYS[2] is still ARGV[3].
STORE_IF_NOT_INVALIDATED = """
if (redis.call('get', KEYS[2]) or '') == ARGV[3] then
    return redis.call('setex', KEYS[1], ARGV[1], ARGV[2])
end
return false
"""

MALFORMED_URL = (
    "REDIS_URL is malformed. Expected redis://[user:password@]host[:port][/db] or the same with rediss://, "
    "with special characters in the password percent-encoded. The value is not shown: it contains the password."
)

logger = logging.getLogger(__name__)


def generation_key(key: str) -> str:
    return f"generation:{key}"


def _complete(future: Future, command, args) -> None:
    try:
        future.set_result(command(*args))
    except Exception as error:
        future.set_exception(error)


class Cache:
    def __init__(self, url: str, ca_cert: str | None = None):
        # A value pasted into a dashboard easily gets a space or a line break around it.
        url = url.strip()
        options = {}
        if url.lower().startswith("rediss://"):
            # redis-py 5.0 verifies the certificate chain by default, but not the host name.
            options = {"ssl_cert_reqs": "required", "ssl_check_hostname": True}
            if ca_cert:
                # PEM text of a private certificate authority, trusted in addition to the system ones.
                options["ssl_ca_data"] = ca_cert
        try:
            parts = urlsplit(url)
            # An unescaped "/", "?" or "#" in the password ends the address too early, and the rest
            # of the password and the "@" end up behind it.
            if parts.scheme in ("redis", "rediss") and "@" in parts.path + parts.query + parts.fragment:
                raise ValueError
            # No connection is opened until the first command.
            self.client = redis.from_url(
                url,
                decode_responses=True,
                socket_connect_timeout=SOCKET_TIMEOUT_SECONDS,
                socket_timeout=SOCKET_TIMEOUT_SECONDS,
                **options,
            )
        except ValueError:
            # The original message can quote a part of the password, so it is not chained.
            raise ValueError(MALFORMED_URL) from None
        self._skip_until = 0.0
        # Invalidations that no request waits for, see delete().
        self._lock = threading.Lock()
        self._queued: set[str] = set()
        self._sending = False

    def get(self, key: str) -> tuple[str | None, str | None]:
        """The cached value and the generation of the key, which setex() needs after a miss.

        The value is None on a miss. Both are None when Redis is unavailable.
        """
        if self._is_skipped():
            return None, None
        answer = self._call("get", self.client.mget, key, generation_key(key))
        if answer is None:
            return None, None
        value, generation = answer
        return value, generation or ""

    def setex(self, key: str, ttl: int, value: str, generation: str | None) -> None:
        """Store a database answer, unless the key has been invalidated since get() returned
        generation: the answer may then be older than the change. With None nothing is stored.
        """
        if generation is not None and not self._is_skipped():
            self._call(
                "setex", self.client.eval, STORE_IF_NOT_INVALIDATED, 2, key, generation_key(key), ttl, value, generation
            )

    def delete(self, *keys: str) -> None:
        """Invalidate keys. Call it after the change is committed.

        It is attempted even after a recent failure: skipping it could leave stale data in a
        Redis that is already back. But then the request does not wait for it, otherwise with a
        hung Redis every write would keep its database slot for another second and writes would
        queue up. If the invalidation fails, the entries expire after their TTL.
        """
        if self._is_skipped():
            self._invalidate_later(keys)
        else:
            self._call("delete", self._invalidate, *keys)

    def ping(self) -> bool:
        return bool(self._call("ping", self.client.ping))

    def _invalidate(self, *keys: str) -> None:
        # Deliberately not a MULTI transaction: a full Redis refuses SET but must still run DEL.
        # The order matters: after the new generation no older answer can be stored again.
        pipeline = self.client.pipeline(transaction=False)
        for key in keys:
            pipeline.set(generation_key(key), uuid.uuid4().hex, ex=GENERATION_TTL_SECONDS)
        pipeline.delete(*keys)
        pipeline.execute()

    def _invalidate_later(self, keys: tuple[str, ...]) -> None:
        """Hand the keys to one background thread. One, so that a hung Redis cannot pile up threads."""
        with self._lock:
            self._queued.update(keys)
            if self._sending:
                return
            self._sending = True
        # A daemon thread, like in _call: it must not delay the shutdown of the process.
        threading.Thread(target=self._send_queued, daemon=True).start()

    def _send_queued(self) -> None:
        while True:
            with self._lock:
                keys, self._queued = self._queued, set()
                if not keys:
                    self._sending = False
                    return
            try:
                self._invalidate(*keys)
            except Exception as error:
                self._failed("delete", f"{type(error).__name__}: {error}")
            else:
                self._skip_until = 0.0

    def _is_skipped(self) -> bool:
        # Also while invalidations are queued: Redis may still hold what they are about to remove.
        return self._sending or time.monotonic() < self._skip_until

    def _call(self, name, command, *args):
        future = Future()
        # A daemon thread: a call that is still stuck must not delay the shutdown of the process.
        threading.Thread(target=_complete, args=(future, command, args), daemon=True).start()
        try:
            result = future.result(timeout=CALL_TIMEOUT_SECONDS)
        except FutureTimeoutError:
            self._failed(name, f"no answer within {CALL_TIMEOUT_SECONDS} s")
            return None
        except Exception as error:  # nothing that goes wrong in the cache may reach the request
            self._failed(name, f"{type(error).__name__}: {error}")
            return None
        self._skip_until = 0.0
        return result

    def _failed(self, name: str, reason: str) -> None:
        self._skip_until = time.monotonic() + RETRY_AFTER_SECONDS
        logger.warning("Redis %s failed: %s", name, reason)
