# Wish List API

REST API списків бажань (FastAPI, SQLAlchemy, Alembic, PostgreSQL, Redis як кеш). UI — у репозиторії
[w1xes/withlist-ui](https://github.com/w1xes/withlist-ui). Форк проєкту
[nromanen/withlist-api](https://github.com/nromanen/withlist-api), автор оригіналу — Nataliia Romanenko.

Розгортання, міграції та експлуатація: [DEPLOY.md](DEPLOY.md).

## Запуск

```bash
cp .env.example .env          # заповнити DB_PASSWORD і SECRET_KEY
docker compose up -d --build --wait
```

API: <http://localhost:8000> (Swagger: `/docs`), UI: <http://localhost:8081>. Щоб зібрати UI з локального клону поруч:
`UI_CONTEXT=../withlist-ui`.

Без Docker (Python 3.11, PostgreSQL, Redis). У `.env` додатково розкоментуйте `DB_HOST`, `DB_USER`, `DB_NAME` і
`DB_SSLMODE=disable` (для Postgres без TLS):

```bash
pip install -r requirements.txt
alembic upgrade head
python -m serve
```

## Змінні середовища

| Змінна | За замовчуванням | Призначення |
|---|---|---|
| `DB_HOST`, `DB_PORT` | `localhost`, `5432` | адреса PostgreSQL |
| `DB_USER`, `DB_PASSWORD`, `DB_NAME` | немає | доступ до бази |
| `DB_SSLMODE` | `require` | `disable` лише для локального Postgres без TLS |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | `5`, `5` | пул з'єднань |
| `REDIS_URL` | `redis://localhost:6379` | `redis://` або `rediss://` |
| `REDIS_CA_CERT` | немає | PEM власного CA провайдера Redis |
| `SECRET_KEY` | **обов'язкова** | ключ підпису JWT |
| `ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES` | `HS256`, `30` | токени |
| `ALLOWED_ORIGINS` | `http://localhost:5173` | адреси UI через кому (CORS) |
| `PORT` | `8000` | порт `python -m serve` |

Службові endpoints: `GET /health` (503 лише без бази; без Redis — 200) і `GET /version` (коміт образу).

## Міграції

Схему змінює тільки Alembic, адресу бази він бере з тих самих змінних `DB_*`.

```bash
alembic upgrade head
alembic check
```

## База, в якій таблиці вже є

Не робіть `upgrade head`: спочатку копія, перевірка схеми й `alembic stamp` — порядок у
[DEPLOY.md](DEPLOY.md#завдання-2-міграції).

## Тести

Потрібні одноразові PostgreSQL і Redis (тести пишуть дані та створюють тимчасові бази).

```bash
pip install -r requirements-dev.txt
docker run -d --name withlist-test-pg -e POSTGRES_HOST_AUTH_METHOD=trust -p 127.0.0.1:55432:5432 postgres:17.11-alpine
docker run -d --name withlist-test-redis -p 127.0.0.1:56379:6379 redis:7.4.12-alpine
ruff check .
DB_HOST=127.0.0.1 DB_PORT=55432 DB_USER=postgres DB_NAME=postgres REDIS_URL=redis://127.0.0.1:56379/0 pytest
docker rm -f withlist-test-pg withlist-test-redis
```
