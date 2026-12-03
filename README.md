# Wish List API

REST API списків бажань: реєстрація та вхід за JWT, списки й подарунки в них, позначки «подарую» з історією.
FastAPI, SQLAlchemy, Alembic, PostgreSQL, Redis (лише кеш). UI живе в окремому репозиторії
[w1xes/withlist-ui](https://github.com/w1xes/withlist-ui).

Це форк проєкту [nromanen/withlist-api](https://github.com/nromanen/withlist-api), автор оригіналу — Nataliia Romanenko.

## Запуск через Docker Compose

```bash
cp .env.example .env          # заповнити DB_PASSWORD і SECRET_KEY
docker compose up -d --build --wait
```

Піднімаються `postgres`, `redis`, разовий `migrate` (`alembic upgrade head`), `api` і `ui`. API стартує лише після
успішної міграції. Назовні опубліковані тільки два порти, обидва на `127.0.0.1`:

- API: <http://localhost:8000> (Swagger UI: `/docs`);
- UI: <http://localhost:8081>.

Інші порти задаються змінними `API_PORT` і `UI_PORT`. Без `DB_PASSWORD` та `SECRET_KEY` compose не запускається:
значень за замовчуванням у них немає.

UI за замовчуванням збирається з гілки `main` форку withlist-ui (потрібні Docker-файли Lab 6 у цій гілці). Щоб
зібрати з локального клону поруч: `UI_CONTEXT=../withlist-ui`.

`GET /version` API та UI показує коміт, лише якщо його передано в збірку: `GIT_SHA` — коміт цього репозиторію,
`UI_GIT_SHA` — коміт withlist-ui. Без них відповідь `unknown`. Compose сам їх не визначає (зокрема коли UI збирається
з GitHub). Приклад для локального клону поруч (Git Bash або Linux):

```bash
GIT_SHA="$(git rev-parse HEAD)" UI_GIT_SHA="$(git -C ../withlist-ui rev-parse HEAD)" UI_CONTEXT=../withlist-ui \
  docker compose up -d --build --wait
```

`docker compose down` зупиняє стек, дані лишаються в томі `withlist_pgdata`. `docker compose down -v` видаляє й дані.

## Запуск без Docker

Потрібні Python 3.11, PostgreSQL і Redis.

```bash
pip install -r requirements.txt
cp .env.example .env          # заповнити паролі, розкоментувати DB_USER, DB_NAME, DB_HOST, DB_SSLMODE
alembic upgrade head
python -m serve               # порт із PORT, за замовчуванням 8000
```

`python run.py` — те саме з автоперезавантаженням, завжди на порту 8000. `Dockerfile.dev` — образ для розробки з
`--reload`, команди запуску записані наприкінці файлу.

## Змінні середовища

| Змінна | За замовчуванням | Призначення |
|---|---|---|
| `DB_HOST` | `localhost` | адреса PostgreSQL |
| `DB_PORT` | `5432` | порт |
| `DB_USER`, `DB_PASSWORD`, `DB_NAME` | немає | користувач, пароль, база; пароль можна задавати будь-який, екранувати не треба |
| `DB_SSLMODE` | `require` | режим TLS libpq; `disable` лише для локального Postgres без TLS |
| `DB_POOL_SIZE` | `5` | постійні з'єднання в пулі |
| `DB_MAX_OVERFLOW` | `5` | додаткові з'єднання під навантаженням |
| `REDIS_URL` | `redis://localhost:6379` | `redis://` або `rediss://` (TLS) |
| `REDIS_CA_CERT` | немає | текст PEM власного CA провайдера Redis, лише якщо сертифікат не з публічного CA |
| `SECRET_KEY` | **обов'язкова** | ключ підпису JWT; без неї застосунок не стартує |
| `ALGORITHM` | `HS256` | алгоритм JWT |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `30` | час життя токена |
| `ALLOWED_ORIGINS` | `http://localhost:5173` | адреси UI через кому (CORS) |
| `PORT` | `8000` | порт, на якому слухає `python -m serve` |
| `GIT_SHA` | `unknown` | задається під час збирання образу (`--build-arg GIT_SHA=...`) |

Міграціям потрібні лише змінні `DB_*`: `SECRET_KEY` і Redis для `alembic` не потрібні.

## Міграції

Схему створює й змінює тільки Alembic. Застосунок під час старту таблиць не створює.

```bash
alembic upgrade head      # застосувати
alembic current           # поточна ревізія
alembic check             # чи відповідають міграції моделям
alembic revision --autogenerate -m "опис"   # нова міграція
```

У compose ті самі команди виконуються так: `docker compose run --rm migrate alembic current`. У контейнері з
образом: `docker run --rm -e DB_HOST=... -e DB_USER=... -e DB_PASSWORD -e DB_NAME=... withlist-api:local alembic upgrade head`.
Образ `withlist-api:local` збирає compose (або `docker build -t withlist-api:local .`); замість нього можна взяти
опублікований `ghcr.io/w1xes/withlist-api:sha-<повний sha>`.

Адреса бази береться з тих самих змінних `DB_*`, що й у застосунку (`database.py`). В `alembic.ini` адреси немає.

### Що було зламано в історії

На порожній базі `alembic upgrade head` падав: `relation "users" does not exist`. Перша ревізія `b53f680d0719` була
порожня (`pass`), бо її згенерували автогенерацією проти бази, де таблиці вже існували, а друга `097b917cc3f3` одразу
змінювала таблицю `users`.

Тепер `b53f680d0719` створює чотири таблиці з індексами в тому вигляді, який вони мали до другої ревізії
(`users.full_name` — `NOT NULL`), а `097b917cc3f3` дозволяє `NULL`. Ідентифікатори ревізій не змінені. У `downgrade`
другої ревізії додано заповнення порожнім рядком: без нього повернути `NOT NULL` неможливо, якщо є користувачі без імені.

## База, в якій таблиці вже є

Стосується бази, яку створив сам застосунок (раніше він робив це під час старту): таблиці й дані є, таблиці
`alembic_version` немає. `alembic upgrade head` на такій базі завершується помилкою `relation "users" already exists`
і нічого не змінює. Її треба один раз позначити (`stamp`) тією ревізією, якій відповідає схема. `stamp` записує лише
номер ревізії в `alembic_version` і не торкається таблиць і даних.

Команди нижче — для бази в compose-сервісі `postgres` з користувачем і базою `withlist` (Git Bash або Linux, з кореня
репозиторію). У Git Bash на Windows спочатку виконайте `export MSYS_NO_PATHCONV=1`, інакше шляхи на кшталт `/tmp/...`
буде перетворено на шляхи Windows.

**0. Зупинити застосунок, лишити тільки Postgres і зібрати поточний образ.**

```bash
docker compose stop api ui
docker compose up -d --wait postgres
docker compose build migrate
```

Якщо дані лежать в іншому контейнері Postgres (наприклад, від старого `docker-compose.yml`), спочатку перенесіть їх у
порожню базу compose:

```bash
docker exec <старий-контейнер> pg_dump -U <користувач> -d <база> -Fc -f /tmp/old.dump
docker cp <старий-контейнер>:/tmp/old.dump old.dump
docker compose cp old.dump postgres:/tmp/old.dump
docker compose exec postgres pg_restore -U withlist -d withlist --no-owner --exit-on-error /tmp/old.dump
```

**1. Резервна копія.** Файли `*.dump` не потрапляють у git.

```bash
docker compose exec postgres pg_dump -U withlist -d withlist -Fc -f /tmp/before-stamp.dump
docker compose cp postgres:/tmp/before-stamp.dump before-stamp.dump
```

**2. Записати кількість рядків.**

```bash
COUNTS="select 'users' as table, count(*), max(id) from users
  union all select 'wishlists', count(*), max(id) from wishlists
  union all select 'wish_items', count(*), max(id) from wish_items
  union all select 'wish_item_statuses', count(*), max(id) from wish_item_statuses order by 1"
docker compose exec postgres psql -U withlist -d withlist -c "$COUNTS"
```

**3. Перевірити, що схема збігається зі схемою з міграцій.** Створюємо порожню еталонну базу, мігруємо її й
порівнюємо дампи схем.

```bash
docker compose exec postgres createdb -U withlist schema_reference
docker compose run --rm -e DB_NAME=schema_reference migrate alembic upgrade head

schema() {
  docker compose exec -T postgres pg_dump -U withlist -d "$1" --schema-only --no-owner --no-privileges \
    --exclude-table=alembic_version | grep -vE '^\\(un)?restrict'
}
schema withlist > existing.sql
schema schema_reference > reference.sql
diff existing.sql reference.sql && echo "schema matches head"
```

Яку ревізію ставити:

| Результат `diff` | Ревізія |
|---|---|
| відмінностей немає | `097b917cc3f3` (head) |
| єдина відмінність: `full_name character varying NOT NULL` в існуючій базі | `b53f680d0719` |
| будь-що інше | **не робити stamp**: спершу з'ясувати відмінності й привести схему до однієї з ревізій |

Для другого випадку перед `stamp` переконайтеся, що крім цього рядка все збігається: виконайте
`docker compose run --rm -e DB_NAME=schema_reference migrate alembic downgrade b53f680d0719` і повторіть порівняння —
`diff` має бути порожнім.

**4. Позначити ревізію, застосувати решту міграцій, перевірити.** Замість `097b917cc3f3` — ревізія з таблиці вище.

```bash
docker compose run --rm migrate alembic stamp 097b917cc3f3
docker compose run --rm migrate alembic upgrade head
docker compose run --rm migrate alembic check      # No new upgrade operations detected.
docker compose exec postgres psql -U withlist -d withlist -c "$COUNTS"   # те саме, що в кроці 2
```

**5. Прибрати еталонну базу й запустити стек.**

```bash
docker compose exec postgres dropdb -U withlist schema_reference
rm existing.sql reference.sql
docker compose up -d --build --wait
```

**Як відкотитися.** Щоб скасувати лише `stamp`, видаліть таблицю `alembic_version`. Щоб повернути базу з копії
(дані, записані після копії, зникнуть):

```bash
docker compose stop api
docker compose exec postgres dropdb -U withlist withlist
docker compose exec postgres createdb -U withlist withlist
docker compose cp before-stamp.dump postgres:/tmp/before-stamp.dump
docker compose exec postgres pg_restore -U withlist -d withlist --exit-on-error /tmp/before-stamp.dump
```

Для керованої бази порядок той самий: `alembic` запускається з образу зі змінними `DB_*` цієї бази, а `pg_dump` — на
пряму адресу (не через pooler).

## PostgreSQL: TLS і з'єднання

- За замовчуванням `sslmode=require`: з'єднання шифрується. Тайм-аут підключення — 10 с, очікування вільного
  з'єднання з пулу — 10 с (для `/health` — 3 с і 1 с, він має власне з'єднання).
- `pool_pre_ping`: з'єднання перевіряється перед використанням, тож закриті базою з'єднання (наприклад, після сну
  serverless-бази) замінюються непомітно.
- Один процес uvicorn тримає не більше `DB_POOL_SIZE + DB_MAX_OVERFLOW` = 10 з'єднань для запитів і ще 1 для
  `/health`, разом 11. Бюджет: `1 worker × 11 × кількість інстансів`; під час deploy, коли працюють старий і новий
  інстанси, — удвічі більше (повний розрахунок з міграцією та перевіркою копії — [DEPLOY.md](DEPLOY.md#13-бюджет-зєднань)).
- Одночасно з базою працює не більше запитів, ніж з'єднань у пулі; решта чекає, не займаючи робочі потоки. Без цього
  обмеження сплеск запитів зависав: у перевірці зі 100 паралельними клієнтами частина відповідей була 500
  (`QueuePool limit ... reached`).
- `psycopg2` не створює серверних prepared statements, тому застосунок працює і через pooler у режимі `transaction`
  (PgBouncer; перевірено локально, не на Neon).

## Redis

Redis використовується лише як кеш відповідей:

| Ключ | TTL | Що скидає ключ |
|---|---|---|
| `all_wishlists` | 300 с | новий список, додавання й видалення подарунка |
| `user_{id}_wishlists` | 300 с | те саме, для власника |
| `wishlist_items_{id}` | 180 с | додавання, видалення й позначка подарунка |
| `item_statuses_{id}` | 120 с | позначка й видалення подарунка |
| `generation:{ключ}` | 1 год | оновлюється під час кожного скидання ключа |

Будь-яка відмова Redis (зупинений, неправильний пароль, помилка TLS, завислий сервер) не ламає жоден запит:
відповідь береться з бази, у лог пишеться попередження.

- Виклик кешу чекають не довше 1 с. Після помилки читання й запис у кеш пропускаються 5 с.
- Скидання ключів надсилаються завжди, але поки Redis відмовляє, запити на запис їх не чекають: накопичені ключі
  відправляє один фоновий потік, а цей інстанс не читає з Redis, доки вони не відправлені. Перші записи, що натрапили
  на завислий Redis, чекають близько 1 с.
- Відповідь, прочитана з бази до зміни, не кешується після неї: Redis зберігає її, лише якщо `generation:{ключ}` не
  змінився. Тому це діє і між двома інстансами.
- Якщо скидання не вдалося або процес зупинився між commit і скиданням, після відновлення Redis застарілі дані можуть
  віддаватися до закінчення TTL (не більше 5 хвилин).
- Для `rediss://` перевіряються ланцюжок сертифікатів та ім'я хоста. Якщо провайдер підписує сертифікат власним CA,
  покладіть текст PEM у `REDIS_CA_CERT`. Вимикати перевірку не треба.
- Пробіли й переноси рядка навколо `REDIS_URL` ігноруються. Спецсимволи в паролі кодуються відсотками (`@` → `%40`,
  `#` → `%23`, `/` → `%2F`, `?` → `%3F`, `[` → `%5B`, `]` → `%5D`, `%` → `%25`). Провайдери, які видають адресу
  `valkeys://`, — замініть схему на `rediss://`.
- Некоректна за форматом `REDIS_URL` — помилка конфігурації: застосунок не стартує з повідомленням
  `REDIS_URL is malformed ...`, а саме значення в ньому не друкується.

## Службові endpoints

`GET /health`:

```json
{"status": "healthy", "database": "healthy", "redis": "healthy", "timestamp": "..."}
```

- База недоступна → **503**, `status` = `unhealthy`. Усі endpoints працюють із базою, тож без неї інстанс непридатний;
  крім того, раніше неправильні налаштування бази виявлялися падінням під час старту (`create_all`), а тепер це
  робить health check: платформа не перемкне трафік на такий deploy.
- Redis недоступний → **200**, `redis` = `unhealthy`: це лише кеш.
- Базу перевіряє окреме з'єднання з власними обмеженнями (підключення — 3 с, очікування — 1 с, мовчки втрачене
  відкрите з'єднання — 3 с на Linux), тому зайнятий пул застосунку не дає 503. Пошук імені в DNS цими обмеженнями не
  покритий.
- Кожна перевірка виконує `SELECT 1`, тож serverless-база не засне, доки хтось опитує `/health`.

`GET /version` повертає `{"sha": "<GIT_SHA>"}` — коміт, з якого зібрано образ.

## Основні endpoints

- `POST /register`, `POST /token`, `GET /users/me`
- `GET /wishlists`, `POST /wishlists`, `GET /my-wishlists`, `GET /wishlists/{id}`
- `GET|POST /wishlists/{id}/items`, `DELETE /wishlists/{id}/items/{item_id}`
- `POST /wishlists/{id}/items/{item_id}/mark`, `GET /wishlists/{id}/items/{item_id}/statuses`
- `GET /health`, `GET /version`

## Тести та лінт

Тестам потрібні одноразові PostgreSQL і Redis: вони пишуть дані, створюють і видаляють тимчасові бази та ролі.
Не запускайте їх проти бази з потрібними даними.

```bash
pip install -r requirements-dev.txt
docker run -d --name withlist-test-pg -e POSTGRES_HOST_AUTH_METHOD=trust -p 127.0.0.1:55432:5432 postgres:17.11-alpine
docker run -d --name withlist-test-redis -p 127.0.0.1:56379:6379 redis:7.4.12-alpine

ruff check .
DB_HOST=127.0.0.1 DB_PORT=55432 DB_USER=postgres DB_NAME=postgres REDIS_URL=redis://127.0.0.1:56379/0 pytest

docker rm -f withlist-test-pg withlist-test-redis
```

`tests/test_shutdown.py` перевіряє зупинку за `SIGTERM`, тому на Windows пропускається.

## Образ і CI

`Dockerfile`: `python:3.11.18-slim-trixie`, залежності окремим шаром перед кодом, користувач без root, exec-форма
`python -m serve`. Той самий образ виконує міграції командою `alembic upgrade head`. Після `SIGTERM` запити мають
7 с, потім процес завершується, навіть якщо запит ще заблокований у базі.

Workflows лежать у `.github/workflows/`: `ci.yml` (лінт, тести, образ `ghcr.io/w1xes/withlist-api:sha-<повний sha>`,
release і тег `released-<sha>` після успішного production), `release.yml` (міграції та deploy), `rollback.yml`
(повернення в production лише того коміту, який уже був випущений у production).

Розгортання на staging і production, налаштування сервісів, rollback, перевірка відновлення копії
(`scripts/restore-check.sh`) і роль бази лише для даних (`scripts/sql/app-role.sql`) описані в [DEPLOY.md](DEPLOY.md).

## Відмінності від стартового проєкту

- `docker-compose.yml` замінено на `compose.yaml`.
- `.env.docker` видалено: файл із налаштуваннями підключення лежав у репозиторії й потрапляв в образ.
- `Makefile` видалено: у ньому не було жодної цілі, команди `make ...` не працювали.
- Кеш `/my-wishlists` тепер скидається після змін (раніше новий список з'являвся лише через 5 хвилин).
- Endpoints оголошені як звичайні функції (`def`): клієнти бази й Redis синхронні, і повільний виклик більше не
  зупиняє обробку інших запитів. Тому запити, які стартовий код виконував по черзі, захищені явно: одночасна
  реєстрація з одним e-mail дає 400, а позначка й видалення одного подарунка виконуються по черзі завдяки блокуванню
  рядка (`SELECT ... FOR UPDATE`).
- `ACCESS_TOKEN_EXPIRE_MINUTES` справді застосовується, `ALGORITHM` має значення `HS256` за замовчуванням.
