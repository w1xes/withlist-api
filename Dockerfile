FROM python:3.11.18-slim-trixie AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /app

# Dependencies change rarely, so they are installed before the code is copied.
COPY requirements.txt .
RUN pip install --prefix=/install -r requirements.txt


FROM python:3.11.18-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN useradd -m -u 1000 appuser

COPY --from=builder /install /usr/local

# Only the files needed at runtime. Migrations ship with the code: the same image runs
# "alembic upgrade head" before a deploy.
COPY alembic.ini ./
COPY alembic ./alembic
COPY auth.py cache.py crud.py database.py main.py models.py schemas.py serve.py ./

# Declared late: a new commit must not invalidate the cached layers above.
ARG GIT_SHA=unknown
ENV GIT_SHA=$GIT_SHA

USER appuser

# Default port. A platform may set PORT, serve.py listens on it.
EXPOSE 8000

# Exec form: Python is PID 1 and uvicorn receives SIGTERM directly.
CMD ["python", "-m", "serve"]
