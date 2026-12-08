# Розгортання Wish List

## Середовища й адреси

| Середовище | API | UI | PostgreSQL (Neon, Frankfurt) | Redis |
|---|---|---|---|---|
| staging | <https://withlist-api-staging.onrender.com> | <https://withlist-ui-staging.onrender.com> | проєкт `wishlist-staging` | Aiven for Valkey |
| production | <https://withlist-api-prod.onrender.com> | <https://withlist-ui-prod.onrender.com> | проєкт `wishlist-prod` | Upstash |

Стан на 2026-12-08: чотири сервіси працюють на Render, release через GitHub Actions і rollback production перевірені.

Відхилення від умови: Redis staging розміщений в Aiven, а не в Upstash (безкоштовний план Upstash дає одну базу).
Безкоштовний сервіс Aiven вимикається без активності (тоді `/health` показує `"redis": "unhealthy"`): перед release і
захистом перевірте в консолі Aiven, що він увімкнений.

## Pipeline

```mermaid
flowchart TD
  C["lint, тести (API) / lint, typecheck, build (UI)"] --> I["образ ghcr.io/w1xes/withlist-...:sha-FULL_SHA"]
  I -->|"push у main, DEPLOY_ENABLED = true"| S["staging: міграція (лише API), deploy hook з imgURL, очікування /version"]
  S --> T["smoke test staging"]
  T --> A{"approval: environment production"}
  A --> P["production: міграція (лише API), deploy hook, очікування /version"]
  R["rollback.yml: sha попереднього образу"] --> A2{"approval"} --> D["production: deploy hook без міграцій"]
```

- `ci.yml` перевіряє код, збирає образ і викликає `release.yml` для staging, потім для production з тим самим sha.
- `release.yml`: один job на середовище (міграція, deploy, очікування `/version`) і smoke test лише для staging.
  Якщо міграція впала, deploy не починається; якщо staging або smoke test впали, production не пропонується.
- `rollback.yml` викликає `release.yml` для production з `migrate: false` (в UI міграцій немає).
- Release запускає лише push у `main`: сама зміна `DEPLOY_ENABLED` нічого не деплоїть.
- Образ збирається один раз за запуск, `latest` не публікується. Не запускайте «Re-run all jobs» для старих запусків
  і не підтверджуйте старий запуск після новішого release: перший перезбирає тег, другий викочує старіший код.

## Налаштування

**Render**, чотири web services типу «Existing image»:

| Сервіс | Змінні середовища | Health check |
|---|---|---|
| API | `DB_HOST` (pooled, `-pooler`), `DB_USER=withlist_app`, `DB_PASSWORD`, `DB_NAME`, `DB_SSLMODE=require`, `REDIS_URL` (`rediss://`), `SECRET_KEY`, `ALLOWED_ORIGINS` (URL UI того ж середовища) | `/health` |
| UI | `API_BASE` (URL API того ж середовища) | `/version` |

`PORT` задає платформа: API (`0.0.0.0:$PORT`) і nginx UI слухають саме його. В URI від Aiven замініть `valkeys://` на
`rediss://`; якщо провайдер дає власний CA certificate, вставте PEM у `REDIS_CA_CERT`. Після deploy API `/health` має
показувати `"redis": "healthy"`.

**Deploy одного sha вручну** (після зміни змінних; Git Bash). `imgURL` діє лише на один deploy: виклик hook без нього
або **Manual Deploy** повертають образ, з яким створено сервіс. Після будь-якої ручної дії перевіряйте `/version`.

```bash
read -rs HOOK                  # deploy hook потрібного сервісу
SHA=<40 символів>
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$HOOK&imgURL=ghcr.io%2Fw1xes%2Fwithlist-api%3Asha-$SHA"
unset HOOK
```

**GitHub**, environments `staging` і `production` (обидва лише з гілки `main`; у `production` — required reviewer):

| Репозиторій | Secrets середовища | Variables |
|---|---|---|
| withlist-api | `MIGRATION_DB_HOST` (direct, без `-pooler`), `MIGRATION_DB_USER`, `MIGRATION_DB_PASSWORD`, `MIGRATION_DB_NAME`, `RENDER_DEPLOY_HOOK_URL` | `APP_URL` (середовища), `DEPLOY_ENABLED=true` (репозиторію, задається останньою) |
| withlist-ui | `RENDER_DEPLOY_HOOK_URL` | ті самі |

**Роль бази для застосунку.** Створюється в кожному проєкті Neon від `neondb_owner`, з окремим паролем на середовище.
Виконуйте SQL через `psql` (прямий host), а не через SQL Editor: редактор зберігає запит із паролем в історії. Роль не
створюйте кнопкою в консолі: такі ролі отримують зайві права.

```bash
docker run --rm -it postgres:18.7-alpine psql "host=<прямий host> user=neondb_owner dbname=neondb sslmode=require"
```

```sql
CREATE ROLE withlist_app LOGIN PASSWORD '<довгий випадковий пароль>';
GRANT USAGE ON SCHEMA public TO withlist_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO withlist_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO withlist_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO withlist_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO withlist_app;
```

Після першої міграції тим самим способом: `REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM withlist_app;`

Облікові дані є лише в налаштуваннях Render і в secrets GitHub. З'єднання тільки через TLS (`sslmode=require`,
`rediss://`).

## Завдання 2: міграції

**Порожня база зі стартовим кодом** (локально):

```console
$ alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade  -> b53f680d0719, create initial tables
INFO  [alembic.runtime.migration] Running upgrade b53f680d0719 -> 097b917cc3f3, Make full_name nullable
sqlalchemy.exc.ProgrammingError: (psycopg2.errors.UndefinedTable) relation "users" does not exist
$ psql -c "\dt"
Did not find any relations.
```

Причина: перша ревізія була порожньою (`pass`), бо її автогенерували проти бази, де таблиці вже створив сам застосунок
(`create_all`). Виправлення: `b53f680d0719` тепер створює таблиці й індекси, `create_all` прибрано, адресу бази Alembic
бере з тих самих змінних `DB_*`, що й застосунок.

**Після виправлення** (локально):

```console
$ alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade  -> b53f680d0719, create initial tables
INFO  [alembic.runtime.migration] Running upgrade b53f680d0719 -> 097b917cc3f3, Make full_name nullable
$ psql -c "\dt"
 public | alembic_version    | table
 public | users              | table
 public | wish_item_statuses | table
 public | wish_items         | table
 public | wishlists          | table
$ alembic check
No new upgrade operations detected.
```

**База, де таблиці вже є** (створена `create_all`, без `alembic_version`): `upgrade head` дає
`relation "users" already exists` і нічого не змінює. Таку базу треба лише позначити ревізією. Спершу копія і
порівняння її схеми з еталонною, тобто з порожньою базою після міграцій (compose цього репозиторію, Git Bash):

```bash
export MSYS_NO_PATHCONV=1
docker compose stop api ui && docker compose up -d --wait postgres && docker compose build migrate
docker compose exec -T postgres pg_dump -U withlist -d withlist -Fc -f /tmp/before-stamp.dump
docker compose cp postgres:/tmp/before-stamp.dump ../before-stamp.dump     # копія, поза репозиторієм

docker compose exec -T postgres createdb -U withlist schema_reference
docker compose run --rm -e DB_NAME=schema_reference migrate                # alembic upgrade head в еталон
dump() { docker compose exec -T postgres pg_dump -U withlist -d "$1" --schema-only --no-owner --no-privileges \
  --exclude-table=alembic_version | grep -vE '^.(un)?restrict '; }
diff <(dump withlist) <(dump schema_reference) && echo "schema matches head"
```

Лише якщо схеми збігаються, позначити ревізію (таблиці й дані не змінюються):

```bash
docker compose run --rm migrate alembic stamp 097b917cc3f3      # b53f680d0719, якщо єдина відмінність: full_name NOT NULL
docker compose run --rm migrate alembic upgrade head
docker compose run --rm migrate alembic check
docker compose exec -T postgres dropdb -U withlist schema_reference
```

За інших відмінностей `stamp` не робити. Репетиція (локально, 2026-12-04; таблиці створені `create_all`, рядки додані
вручну):

| Таблиця | Рядків до | Рядків після | `md5` усіх рядків |
|---|---|---|---|
| users | 2 | 2 | збігається |
| wishlists | 3 | 3 | збігається |
| wish_items | 3 | 3 | збігається |
| wish_item_statuses | 4 | 4 | збігається |

Без `stamp` — `DuplicateTable`; `diff` — `schema matches head`; після `stamp` ревізія `097b917cc3f3`, `alembic check` —
`No new upgrade operations detected.`

## Завдання 4: один образ UI

Адреса API не вшивається під час збирання: під час старту стандартний entrypoint образу nginx підставляє `API_BASE` і
`PORT` у шаблон, а `/config.js` віддає адресу API браузеру. Будь-який маршрут застосунку повертає `index.html`, тому
оновлення сторінки не дає 404.

Чому так: production отримує той самий образ, що пройшов staging. Ціна: помилку в `API_BASE` видно лише під час
роботи, значення підставляється без перевірки, і є зайвий запит `/config.js`.

Перевірка на Render (2026-12-07, після release):

| Запит | staging | production |
|---|---|---|
| `GET /version` | `e47698e` | `e47698e` |
| `apiBase` у `/config.js` | `https://withlist-api-staging.onrender.com` | `https://withlist-api-prod.onrender.com` |
| `GET /login`, `GET /wishlists/1` | 200, 200 | 200, 200 |
| відсутній файл в `/assets/` | 404 | 404 |

## Завдання 5: доставка

**Міграція** виконується окремим кроком job тим самим образом (`alembic upgrade head`), від власника схеми, через
direct host. Pre-deploy command на free-плані Render недоступний.

**Свідомо прийнятий недолік:** міграція і deploy не атомарні. Якщо deploy впав, схема вже нова, а працює стара версія,
тому кожна міграція має бути сумісною з попередньою версією застосунку. Runner має облікові дані власника бази.

**Approval.** Робота виконується без напарника, тому власний запуск підтверджується власноруч («Prevent self-review»
вимкнено). Це відхилення від умови.

**Rollback:** Actions → «API rollback» (або «UI rollback») → Run workflow → повний sha попереднього образу →
approval. Схема не змінюється. Якщо якийсь release чекає на approval production, спершу відхиліть його: інакше
rollback стоятиме в черзі за ним.

**Pooler.** Застосунок іде через pooled endpoint Neon (PgBouncer, режим `transaction`): багато коротких транзакцій
ділять мало серверних з'єднань. Міграції та `pg_dump` ідуть напряму, бо потребують сесії.

**Доказ запусків** (2026-12-07, час UTC):

| Крок | [API](https://github.com/w1xes/withlist-api/actions/runs/47855852524) | [UI](https://github.com/w1xes/withlist-ui/actions/runs/47855843628) |
|---|---|---|
| sha | `6c89c2f368f4c62f92fa0beec4fb3547eb6410e3` | `e47698e777201242cc9cabab9f86b3e875fcc657` |
| staging: deploy (API — з міграцією) | 15:37:40–15:38:21 | 15:36:37–15:37:07 |
| smoke test staging | пройшов, 15:38:31 | пройшов, 15:37:15 |
| approval production | `w1xes` | `w1xes` |
| production: deploy (API — з міграцією) | 19:28:50–19:29:46 | 19:28:46–19:29:15 |
| `/version` staging і production | той самий sha | той самий sha |

Міграція порожньої бази Neon staging (з логу job):

```console
INFO  [alembic.runtime.migration] Running upgrade  -> b53f680d0719, create initial tables
INFO  [alembic.runtime.migration] Running upgrade b53f680d0719 -> 097b917cc3f3, Make full_name nullable
```

**Rollback API production** (2026-12-08, час UTC):

| Крок | Результат |
|---|---|
| [другий release](https://github.com/w1xes/withlist-api/actions/runs/47903507318), `a5e831b89145764fc48b87c65cbfeada07086790` | staging 2026-12-07, production після approval 15:35:02–15:35:47 |
| [rollback](https://github.com/w1xes/withlist-api/actions/runs/48095697921) на `6c89c2f368f4c62f92fa0beec4fb3547eb6410e3` | approval `w1xes`, 15:37:06–15:37:46 |
| крок «Migrate the database» | пропущений, схема не змінювалася |
| `/version` після rollback | production `6c89c2f`, staging лишився на `a5e831b` |
| дані production | ті самі два списки |

## Завдання 6: експлуатація

### Відновлення з копії

Neon працює на PostgreSQL 18.7, тому `pg_dump` і база для відновлення беруться з образу тієї ж версії (Git Bash, у
новому каталозі поза репозиторієм; копія містить пошти й хеші паролів):

```bash
export MSYS_NO_PATHCONV=1 PGHOST=<direct host prod> PGUSER=neondb_owner PGDATABASE=neondb PGSSLMODE=require
read -rs PGPASSWORD && export PGPASSWORD
img=postgres:18.7-alpine
vars="-e PGHOST -e PGUSER -e PGDATABASE -e PGSSLMODE -e PGPASSWORD"

time docker run --rm $vars -v "$PWD:/backup" $img pg_dump -Fc -f /backup/prod.dump

docker run -d --name restore-db -e POSTGRES_HOST_AUTH_METHOD=trust -v "$PWD:/backup" $img
until docker exec restore-db pg_isready -h 127.0.0.1 -U postgres; do sleep 1; done
time docker exec restore-db pg_restore -U postgres -d postgres --no-owner --no-privileges --exit-on-error /backup/prod.dump

q="select 'users' t, count(*), max(created_at) from users
   union all select 'wishlists', count(*), max(created_at) from wishlists
   union all select 'wish_items', count(*), max(created_at) from wish_items
   union all select 'wish_item_statuses', count(*), max(created_at) from wish_item_statuses order by 1"
docker run --rm $vars $img psql -c "$q"                        # production
docker exec restore-db psql -U postgres -c "$q"                # копія: мають збігатися

docker rm -f -v restore-db; rm prod.dump; unset PGPASSWORD
```

| Показник | Production | Копія |
|---|---|---|
| Рядки й найсвіжіший запис у чотирьох таблицях | _ще не виконано_ | _ще не виконано_ |
| Тривалість dump / restore | | _ще не виконано_ |

### Без кешу

`/health` повертає 200 з `"redis": "unhealthy"`, коли недоступний лише Redis, і 503, коли недоступна база. Кожна
відмова Redis оминається: відповідь береться з бази.

На staging: у Render змінити пароль у `REDIS_URL` на неправильний → «Save only» → deploy поточного sha вручну
(команда в «Налаштуваннях») → `curl <api>/health`, `curl <api>/wishlists`, перевірити в Events, що інстанс не
перезапускався → повернути значення так само.

| Стан Redis (локальна репетиція в compose) | `/health` | Читання | Перезапуски |
|---|---|---|---|
| справний | 200, 0.005 с | 0.006–0.010 с | 0 |
| зупинений | 200, 1.01–1.02 с | 0.008–0.020 с | 0 |
| неправильний пароль | 200, 0.006–0.007 с | 0.006–0.015 с | 0 |

На staging: _ще не виконано_.

### Бюджет з'єднань

1 worker × (`pool_size` 5 + `max_overflow` 5) + 1 з'єднання `/health` = **11** на інстанс.

| Хто | З'єднань |
|---|---|
| API: 1 worker × 11 × 1 копія | 11 |
| старий і новий інстанси під час deploy | 22 |
| плюс міграція і `pg_dump` або `psql` (напряму) | **24** |

Ліміт Neon: `SHOW max_connections` = **901** в обох проєктах (SQL Editor, 2026-12-04, compute 0.25–2 CU). Пік — менше
3 %. Локально два інстанси під навантаженням тримали щонайбільше 22 з'єднання.

## Бонуси

| Бонус | Стан |
|---|---|
| Один образ UI | реалізовано |
| Smoke test, що блокує production | реалізовано в `release.yml`; пройшов у запусках вище |
| Окремі ролі бази | міграції — `neondb_owner`, застосунок — `withlist_app` (лише дані) |
| Pooler | `DB_HOST` застосунку — pooled, `MIGRATION_DB_HOST` — direct |
| Expand/contract | не зроблено |
