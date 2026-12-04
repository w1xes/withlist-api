"""Container entry point: python -m serve"""

import logging
import os
import sys
import threading
import time

import uvicorn

from database import env_int

# Seconds that running requests get to finish after SIGTERM. Together with THREAD_EXIT_SECONDS it
# leaves more than 2 s of the 10 s, after which "docker stop" kills the process, for the rest of the
# shutdown on a slow machine.
GRACEFUL_SHUTDOWN_SECONDS = 7
# Seconds that worker threads then get to return.
THREAD_EXIT_SECONDS = 0.5


def main() -> None:
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        # A PaaS passes the port to listen on in PORT.
        port=env_int("PORT", 8000),
        # One worker keeps the number of database connections predictable:
        # DB_POOL_SIZE + DB_MAX_OVERFLOW and one for /health per instance.
        workers=1,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
    )


def exit_despite_busy_threads() -> None:
    """After the graceful timeout uvicorn gives up on a request, but the worker thread behind it
    cannot be interrupted, and Python waits for it before it exits: a query blocked on a lock would
    keep the process alive until it is killed. Exit anyway; Postgres rolls back the open
    transaction when the connection goes away.
    """
    deadline = time.monotonic() + THREAD_EXIT_SECONDS
    threads = [t for t in threading.enumerate() if t is not threading.current_thread() and not t.daemon]
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    if any(thread.is_alive() for thread in threads):
        logging.getLogger("uvicorn.error").warning("Exiting although a request is still running in a worker thread")
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)


if __name__ == "__main__":
    main()
    exit_despite_busy_threads()
