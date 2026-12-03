# Розгортання Wish List: staging і production

Lab 6, репозиторії [w1xes/withlist-api](https://github.com/w1xes/withlist-api) і
[w1xes/withlist-ui](https://github.com/w1xes/withlist-ui). Платформа: Render (безкоштовні web services з образів
GHCR). PostgreSQL: Neon. Redis: Aiven for Valkey (staging) і Upstash (production).

**Стан на 2026-12-03.** Код, workflows і скрипти перевірені тільки локально (2026-12-01; після виправлень за
зауваженнями рев'ю перевірки повторено 2026-12-03, [розділ 15](#15-локальна-репетиція)). На Neon, Render,
Upstash, Aiven і в GitHub Actions нічого не запускалося: сервісів, secrets і запусків pipeline ще немає. Усі числа
нижче позначені як «локально»; місця для результатів із живих середовищ позначені «ще не виконано».

## Зміст

1. [Середовища й адреси](#1-середовища-й-адреси)
2. [Pipeline](#2-pipeline)
3. [Налаштування: покроково](#3-налаштування-покроково)
4. [Змінні середовища, secrets і variables](#4-змінні-середовища-secrets-і-variables)
5. [T1 і T3: з'єднання, секрети, сервіси](#5-t1-і-t3-зєднання-секрети-сервіси)
6. [T2: міграції](#6-t2-міграції)
7. [Міграція перед deploy і прийнятий недолік](#7-міграція-перед-deploy-і-прийнятий-недолік)
8. [Один образ UI](#8-один-образ-ui)
9. [Відхилення: approval без другого учасника](#9-відхилення-approval-без-другого-учасника)
10. [Rollback](#10-rollback)
11. [Відмова Redis](#11-відмова-redis)
12. [Резервна копія та відновлення](#12-резервна-копія-та-відновлення)
13. [Бюджет з'єднань](#13-бюджет-зєднань)
14. [Бонуси](#14-бонуси)
15. [Локальна репетиція](#15-локальна-репетиція)
16. [Що показати на захисті](#16-що-показати-на-захисті)

## 1. Середовища й адреси

**Ще не виконано.** Заповнити після створення сервісів (Render може дати піддомен, відмінний від назви сервісу).

| Середовище | Сервіс Render | URL | База Neon | Redis |
|---|---|---|---|---|
| staging | `withlist-api-staging` | _ще не створено_ | проєкт `withlist-staging` | Aiven for Valkey |
| staging | `withlist-ui-staging` | _ще не створено_ | | |
| production | `withlist-api-prod` | _ще не створено_ | проєкт `withlist-prod` | Upstash |
| production | `withlist-ui-prod` | _ще не створено_ | | |

Кожне середовище має власні базу, Redis, `SECRET_KEY` і `ALLOWED_ORIGINS`. Обидва середовища отримують один і той
самий образ `sha-<повний sha коміту>`.

Redis у двох різних провайдерів, бо безкоштовний план Upstash дає одну базу на користувача. Aiven дістався staging:
безкоштовний сервіс Aiven можуть вимкнути без активності, а для production це гірше. Вбудовані бази Render
заборонені умовою.

## 2. Pipeline

API:

```mermaid
flowchart TD
  PR["pull_request: лише перевірки та збірка, без публікації й deploy"]
  L["API lint"] --> T["API tests (Postgres, Redis, alembic upgrade head, check, pytest)"]
  T --> I["API image: ghcr.io/w1xes/withlist-api:sha-FULL_SHA"]
  I -->|"push у main і DEPLOY_ENABLED = true"| M["Migrate staging database"]
  M --> D["Deploy staging (deploy hook + imgURL, очікування /version)"]
  D --> S["Smoke test staging"]
  S --> A{"approval: environment production"}
  A --> P["Migrate and deploy production: migrate, deploy hook, /version"]
  P --> M2["Mark production release: тег released-FULL_SHA на той самий digest"]
```

UI:

```mermaid
flowchart TD
  L["UI lint"] --> T["UI typecheck"] --> B["UI build"] --> I["UI image: ghcr.io/w1xes/withlist-ui:sha-FULL_SHA"]
  I -->|"push у main і DEPLOY_ENABLED = true"| D["Deploy staging"]
  D --> S["Smoke test staging"]
  S --> A{"approval: environment production"}
  A --> P["Deploy production"]
  P --> M["Mark production release: тег released-FULL_SHA на той самий digest"]
```

Rollback (запускається вручну, окремо для API та UI):

```mermaid
flowchart LR
  R["rollback.yml: sha"] --> C["Check rollback request: гілка main, DEPLOY_ENABLED = true, формат sha, образ sha-FULL_SHA з цим GIT_SHA, тег released-FULL_SHA з тим самим digest"]
  C --> A{"approval: environment production"}
  A --> D["Roll back production: тег sha-FULL_SHA досі має прийнятий digest, deploy hook, /version, без міграцій"]
```

| Workflow (`.github/workflows/`) | Що робить |
|---|---|
| `ci.yml` | перевірки на PR і `main`; образ; release у staging, потім у production; позначка випущеного коміту (job `Mark production release`); Trivy-скан (інформаційний) |
| `release.yml` | release одного середовища, викликається з `ci.yml` двічі з тими самими `sha` і `digest` |
| `rollback.yml` | повернення в production образу коміту, який уже був випущений у production |

`Mark production release` (`mark-released`) запускається лише після успішного `Production`, останній крок якого чекає
`/version`, і додає тег `released-<повний sha>` на той самий digest (`mark-released.sh`). Право `packages: write`,
крім job образу, має тільки він: jobs release і rollback registry лише читають. Environment він не називає, тому не
потребує approval і не створює deployment. Читання registry з повторами для `published-image.sh`, `check-rollback.sh`
і `mark-released.sh` описане в `registry.sh` (усі скрипти — у `.github/scripts/`).

Як забезпечено, що production отримує саме образ, перевірений на staging:

- образ збирається один раз за запуск; job образу віддає його digest;
- перед кожним release `verify-image.sh` перевіряє, що тег `sha-<коміт>` досі вказує на цей digest, і пише digest у
  job summary (однаковий digest у staging і production — доказ); rollback тим самим скриптом після approval перевіряє
  digest, прийнятий до approval ([розділ 10](#10-rollback));
- міграція запускається з образу за digest;
- перед збиранням на `main` `published-image.sh` перевіряє, чи тег `sha-<коміт>` уже є в registry (правило нижче);
- тег `latest` не публікується взагалі; версійні теги з'являються лише для тегів `v*`, deploy їх не використовує;
- production запускається тільки після успішних міграції, deploy і smoke test на staging.

**Коли образ `sha-<коміт>` збирається.** Registry читається до 4 разів (паузи 5, 10 і 20 с, ліміт 30 с на спробу);
відповіді «тег є» та «not found» приймаються одразу, інакше вирішує остання відповідь.

| Відповідь registry | Що робить job образу |
|---|---|
| тег є, повернуто digest | не збирає: далі йде наявний digest |
| точний рядок `ERROR: <образ>: not found` | збирає |
| відмова (403, 401, `denied`, `insufficient_scope`) | у першій спробі запуску (`GITHUB_RUN_ATTEMPT=1`) збирає з попередженням, інакше неможлива перша публікація пакета; у re-run падає: потрібен новий коміт |
| будь-що інше (тайм-аут, 5xx, 429, мережа, відповідь без digest) | падає, нічого не збирає |

Анонімні запити на читання до справжнього ghcr.io 2026-12-03: відсутній тег наявного публічного пакета дає
`not found`, а пакет, якого ніколи не було, — 403 уже на запит токена. Що GHCR відповідає на `GITHUB_TOKEN` запуску
для ніколи не створеного пакета, **не перевірено**. Залишковий ризик: якщо той самий коміт знову запушити в `main`, а
registry відмовить у першій спробі запуску, збірка почнеться (щоб перезаписати тег, після цього ще має вдатися push).

Теги `sha-<коміт>` не змінилися; `released-<коміт>` — лише додатковий тег того самого digest, тому видалення цієї
версії пакета в GHCR прибирає обидва.

Захист від викочування старого коду: `refuse-older-release.sh` читає `<APP_URL>/version` і порівнює коміти через
GitHub API; старіший за працюючий коміт не викочується. Concurrency-групи `deploy-staging` і `deploy-production`
не дають двом release одного середовища йти одночасно.

## 3. Налаштування: покроково

**Ще не виконано.** Безкоштовні ліміти нижче взяті з документації провайдерів, прочитаної 2026-12-01; перед
реєстрацією звірте їх на сторінках за посиланнями. Паролі генеруйте випадкові, різні для середовищ
(наприклад, `openssl rand -hex 32`), і не записуйте в репозиторій.

### 3.1 Порядок

1. Увімкнути workflows в обох форках (3.6, крок 1), закомітити зміни в гілці `lab-06/deploy`, запушити її й
   відкрити pull request **усередині свого форку**:

   ```bash
   git push -u origin lab-06/deploy                                     # у кожному з двох репозиторіїв
   gh pr create -R w1xes/withlist-ui --base main --head lab-06/deploy
   gh pr create -R w1xes/withlist-api --base main --head lab-06/deploy
   ```

   **Увага:** обидва репозиторії — форки, а pull request із форку за замовчуванням спрямовується в батьківський
   репозиторій (`nromanen/withlist-api`, `nromanen/wishlist-ui`;
   [документація](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request-from-a-fork)).
   Тому в `gh` завжди вказуйте `-R w1xes/...`, а у веб-інтерфейсі перед створенням змініть **base repository** на свій
   форк.

   Pull request зливає власник репозиторію вручну, **спочатку UI, потім API**: compose в API за замовчуванням збирає
   UI з гілки `main` форку withlist-ui. `DEPLOY_ENABLED` ще **не** задавати: CI на `main` опублікує образи
   `sha-<коміт>`, а release jobs будуть пропущені.
2. Перевірити, що пакети GHCR `withlist-api` і `withlist-ui` публічні (Packages → Package settings). Нові пакети
   особистого акаунта зазвичай приватні (не перевірено); приватним потрібен registry credential у Render.
3. Neon: два проєкти (3.2), у кожному роль застосунку (3.3).
4. Redis: Aiven і Upstash (3.4).
5. Render: чотири сервіси (3.5).
6. GitHub: environments, secrets, variables (3.6). `DEPLOY_ENABLED = true` — останнім.
7. Перший release запустити **новим push у `main`** (новий коміт, отже новий sha) в кожному репозиторії, наприклад
   злиттям ще одного невеликого pull request. Re-run all jobs запуску з кроку 1 для цього не годиться: сервіси Render
   створені саме з його образу `sha-<коміт>`, тож крок `Wait until ... serves this commit` проходить з першого запиту
   незалежно від того, чи deploy hook щось викотив. Release буде зеленим і з'явиться `released-<sha>`, хоча deploy з
   `imgURL` нічим не доведений (неправильна адреса hook усе одно дасть помилку, а прийнятий Render, але невдалий
   deploy — ні). Якщо re-run усе ж використано, підтвердіть deploy у Render → Events. (Чи спрацює re-run після зміни
   variable, не перевірено. Якщо в re-run крок `Look for an image of this commit in the registry` падає з відмовою
   registry, а пакет так і не був опублікований, потрібен новий коміт, розділ 2.) Rollback стане можливим лише після
   того, як перший production release завершиться разом із job `Mark production release`; для демонстрації rollback
   потрібен ще один release з новим sha.
8. Після першої міграції кожного середовища ще раз виконати скрипт ролі (3.3).

### 3.2 Neon: два проєкти

Документація: [плани й ліміти](https://neon.com/docs/introduction/plans),
[проєкти](https://neon.com/docs/manage/projects), [регіони](https://neon.com/docs/introduction/regions),
[connection pooling](https://neon.com/docs/connect/connection-pooling),
[TLS](https://neon.com/docs/connect/connect-securely).

1. <https://console.neon.tech> → New Project: назва `withlist-staging`, регіон AWS Europe (Frankfurt),
   Postgres **17** (скрипт відновлення й образи використовують 17).
2. Те саме для `withlist-prod`.
3. У кожному проєкті: база `neondb`, роль-власник `neondb_owner`. Кнопка Connect, перемикач Connection pooling:
   - вимкнено — **direct** host (`ep-...`): міграції, `pg_dump`, скрипт ролі;
   - увімкнено — **pooled** host (`ep-...-pooler...`): застосунок на Render.

Free (за документацією): 100 CU-годин на проєкт за місяць, засинання після 5 хвилин без запитів, історія для
відновлення 6 годин.

### 3.3 Роль застосунку (тільки дані)

[scripts/sql/app-role.sql](scripts/sql/app-role.sql) створює роль `withlist_app`: читання й запис даних, без зміни
схеми; default privileges, щоб таблиці майбутніх міграцій діставалися їй автоматично; без запису в
`alembic_version`. Роль створювати **тільки цим скриптом**: ролі, створені в консолі Neon, входять у
`neon_superuser` ([ролі](https://neon.com/docs/manage/roles)).

У Git Bash або Linux, з кореня репозиторію, окремо для кожного проєкту (потрібен лише Docker):

```bash
export PGHOST=<direct host> PGUSER=neondb_owner PGDATABASE=neondb PGSSLMODE=require
read -rs PGPASSWORD && export PGPASSWORD                # пароль власника, не потрапляє в історію
read -rs APP_DB_PASSWORD && export APP_DB_PASSWORD      # новий пароль ролі застосунку
docker run --rm -i -e PGHOST -e PGUSER -e PGPASSWORD -e PGDATABASE -e PGSSLMODE -e APP_DB_PASSWORD \
  postgres:17.11-alpine psql -X -f - < scripts/sql/app-role.sql
unset PGPASSWORD APP_DB_PASSWORD
```

Neon вимагає досить стійкий пароль (за документацією — від 60 біт ентропії).

- До першої міграції скрипт виводить `NOTICE: no table alembic_version yet`. **Після першої міграції запустіть
  його ще раз** з тим самим паролем.
- Очікуваний останній рядок: чотири `f` і порожній `member_of` (`{}`). Інакше роль має зайві права.
- Повторний запуск безпечний; він же змінює пароль ролі.
- Тимчасові таблиці роль створювати може: Postgres дозволяє це всім ролям за замовчуванням.

Локально перевірено (Postgres 17.11, власник без прав superuser): застосунок і smoke test працюють під цією роллю;
`CREATE TABLE`, `ALTER TABLE`, `DROP TABLE`, `TRUNCATE`, `CREATE INDEX`, `CREATE SCHEMA`, `CREATE ROLE`,
`alembic downgrade` і запис в `alembic_version` відхиляються; нова таблиця власника одразу доступна ролі для даних.
Паралельні позначки й видалення з `SELECT ... FOR UPDATE` під цією роллю теж проходять (2026-12-03).
На Neon **ще не виконано**.

### 3.4 Redis

**Staging: Aiven for Valkey, free**
([free tier](https://aiven.io/docs/products/valkey/concepts/valkey-free-tier),
[початок роботи](https://aiven.io/docs/products/valkey/get-started),
[TLS і сертифікати](https://aiven.io/docs/platform/concepts/tls-ssl-certificates)).

1. <https://aiven.io> → зареєструватися → Create service → Valkey → тариф Free → `withlist-staging-valkey`.
2. Дочекатися Running, скопіювати Service URI.
3. Для `REDIS_URL` замінити лише схему `valkeys://` на `rediss://` (redis-py не знає `valkeys://`, а з нею
   застосунок не стартує: `REDIS_URL is malformed`).
4. Якщо на сторінці сервісу пропонують CA certificate, сервіс підписаний приватним CA: вставити весь PEM у
   `REDIS_CA_CERT`. Перевірку сертифіката не вимикати.
5. Одразу виконати кілька запитів із застосунку й перевірити статус перед захистом: неактивний сервіс Aiven може
   вимкнути. Регіон на free обрати не можна.

**Production: Upstash** ([підключення](https://upstash.com/docs/redis/howto/connect-client),
[ліміти](https://upstash.com/pricing/redis)).

1. Консоль Upstash → Redis → ваша безкоштовна база (бажано регіон Frankfurt).
2. Скопіювати TCP URL `rediss://default:<пароль>@<host>:6379` у `REDIS_URL`.
3. Базою не повинен користуватися інший застосунок чи середовище: ключі кешу (`all_wishlists`, ..., а також
   `generation:<ключ>` із TTL 1 година) не мають префікса. Ліміт free — 500 000 команд на місяць.

**Формат `REDIS_URL`.** Пробіли й переноси рядка навколо значення ігноруються. Спецсимволи в паролі кодуються
відсотками: `@` → `%40`, `#` → `%23`, `/` → `%2F`, `?` → `%3F`, `[` → `%5B`, `]` → `%5D`, `%` → `%25`. Некоректне
значення зупиняє старт із повідомленням `REDIS_URL is malformed ...`; саме значення в цьому повідомленні не
друкується.

**Команди Redis.** Читання з кешу — один `MGET`; після промаху ще один `EVAL` (скрипт усередині виконує `GET` і
`SETEX`). Скидання після запису: новий список — 3 команди (2 `SET` і 1 `DEL`), новий подарунок — 4, видалення
подарунка — 5, позначка — 3 (раніше по одному `DEL`). Кожен `/health` додає `PING`. Пораховано за
`INFO commandstats` локального Redis 7.4.12; як Upstash рахує команди всередині `EVAL` і pipeline, не перевірено.

Невизначеності: сертифікати обох провайдерів не перевірені реальним підключенням; `MGET`, `EVAL` і pipeline
перевірені лише з `redis:7.4.12`, не з Aiven for Valkey чи Upstash; кількість з'єднань free-плану Aiven не
опублікована.

### 3.5 Render: чотири сервіси

Документація: [free](https://render.com/docs/free),
[deploy образу](https://render.com/docs/deploying-an-image),
[deploy hooks](https://render.com/docs/deploy-hooks),
[health checks](https://render.com/docs/health-checks),
[змінні середовища](https://render.com/docs/configure-environment-variables).

Для кожного з `withlist-api-staging`, `withlist-api-prod`, `withlist-ui-staging`, `withlist-ui-prod`:

1. Dashboard → New → Web Service → **Existing Image**.
2. Image URL: `ghcr.io/w1xes/withlist-api:sha-<40 символів>` (для UI — `withlist-ui`) з кроку 1 у 3.1.
   Pipeline зможе викочувати лише той самий образ з іншим тегом.
3. Регіон Frankfurt, instance type Free, Docker Command порожній.
4. Змінні з розділу 4. `PORT` і `GIT_SHA` не задавати.
5. Settings → Health Checks: api `/health`, UI `/version`.
6. Settings → Deploy Hook: скопіювати URL (це секрет) у GitHub environment.
7. Записати фактичні URL у розділ 1; тоді виставити в API `ALLOWED_ORIGINS` = URL UI того ж середовища, а в UI
   `API_BASE` = URL API того ж середовища.

API з роллю застосунку проходить `/health` ще до першої міграції (перевіряється лише з'єднання з базою), а
endpoints із даними запрацюють після неї.

Обмеження free (за документацією): сервіс засинає після 15 хвилин без трафіку, прокидається близько хвилини;
750 instance-годин на workspace за місяць на всі чотири сервіси (не налаштовуйте зовнішні «пінгери»); немає shell і
pre-deploy command. Чи потрібна картка, документація прямо не гарантує.

### 3.6 GitHub (обидва репозиторії)

Документація:
[environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments),
[variables](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-variables).

1. Вкладка Actions: увімкнути workflows, якщо GitHub просить це для форку.
2. Settings → Environments → `staging`: Deployment branches and tags → Selected → `main`.
3. Environment `production`: Required reviewers → `w1xes`; **Prevent self-review вимкнено** (розділ 9);
   Allow administrators to bypass вимкнено; Deployment branches: `main`.
4. Додати secrets і variables з розділу 4 в кожен environment (не на рівні репозиторію, інакше середовища ділили б
   значення). Значення secret вводьте в інтерактивному запиті:

```bash
gh secret set MIGRATION_DB_HOST --env staging -R w1xes/withlist-api
gh secret set RENDER_DEPLOY_HOOK_URL --env staging -R w1xes/withlist-api
gh variable set APP_URL --env staging --body "https://<сервіс>.onrender.com" -R w1xes/withlist-api
# останнім, в обох репозиторіях:
gh variable set DEPLOY_ENABLED --body true -R w1xes/withlist-api
```

## 4. Змінні середовища, secrets і variables

### Render, сервіс API (значення свої в кожному середовищі)

| Змінна | Значення | За замовчуванням |
|---|---|---|
| `DB_HOST` | **pooled** host Neon | `localhost` |
| `DB_PORT` | `5432` | `5432` |
| `DB_USER` | `withlist_app` | немає |
| `DB_PASSWORD` | пароль ролі застосунку | немає |
| `DB_NAME` | `neondb` | немає |
| `DB_SSLMODE` | `require` | `require` |
| `REDIS_URL` | `rediss://...` | `redis://localhost:6379` |
| `REDIS_CA_CERT` | лише для приватного CA | немає |
| `SECRET_KEY` | випадковий, різний для середовищ | обов'язкова |
| `ALLOWED_ORIGINS` | URL UI цього середовища (`https://...`) | `http://localhost:5173` |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | не задавати | `5`, `5` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | не задавати | `30` |
| `PORT` | не задавати: Render передає сам | `8000` |
| `GIT_SHA` | не задавати: записана в образ | `unknown` |

### Render, сервіс UI

| Змінна | Значення | За замовчуванням |
|---|---|---|
| `API_BASE` | `https://<api того ж середовища>` | `http://localhost:8000` |
| `PORT` | не задавати | `80` |
| `GIT_SHA` | не задавати | `unknown` |

### GitHub

| Репозиторій | Де | Тип | Назва | Значення |
|---|---|---|---|---|
| withlist-api | `staging`, `production` | secret | `MIGRATION_DB_HOST` | **direct** host Neon |
| withlist-api | `staging`, `production` | secret | `MIGRATION_DB_USER` | `neondb_owner` |
| withlist-api | `staging`, `production` | secret | `MIGRATION_DB_PASSWORD` | пароль власника |
| withlist-api | `staging`, `production` | secret | `MIGRATION_DB_NAME` | `neondb` |
| withlist-api | `staging`, `production` | secret | `RENDER_DEPLOY_HOOK_URL` | hook api-сервісу середовища |
| withlist-api | лише `staging` | secret | `SMOKE_PASSWORD` | випадковий, 24–72 символи |
| withlist-api | `staging`, `production` | variable | `APP_URL` | URL api, без `/` у кінці |
| withlist-ui | `staging`, `production` | secret | `RENDER_DEPLOY_HOOK_URL` | hook ui-сервісу середовища |
| withlist-ui | `staging`, `production` | variable | `APP_URL` | URL ui, без `/` у кінці |
| обидва | repository | variable | `DEPLOY_ENABLED` | `true` |

`DB_PORT=5432` і `DB_SSLMODE=require` для міграцій задає сам workflow.

## 5. T1 і T3: з'єднання, секрети, сервіси

**TLS.** `DB_SSLMODE` за замовчуванням `require`; застосунок і Alembic беруть адресу з тих самих змінних `DB_*`.
Для `rediss://` перевіряються ланцюжок сертифікатів та ім'я хоста. `sslmode=require` шифрує з'єднання, але без
кореневого сертифіката в клієнта не перевіряє сервер; суворіший режим — `verify-full` — умова не вимагає, і його не
налаштовано. В образі psycopg2 2.9.7 з libpq 15 (підтримує SNI, потрібний Neon; з Neon не перевірено).

Локально перевірено: з Postgres із самопідписаним сертифікатом застосунок і міграції з'єднуються по TLSv1.3;
Postgres без TLS відхиляється (`server does not support SSL, but SSL was required`, `/health` 503);
`rediss://` з власним CA працює з `REDIS_CA_CERT`, а без нього дає `CERTIFICATE_VERIFY_FAILED` (API при цьому
відповідає, `redis: unhealthy`).

**Секрети.** Паролі й ключі є тільки в налаштуваннях Render і в GitHub environment secrets. `SECRET_KEY` без
значення зупиняє старт. Скрипти pipeline не друкують secrets і не передають їх аргументами `curl`; `set -x` вимкнено.
`.env.docker` видалено (раніше потрапляв в образ), в образ копіюються лише файли застосунку, налагоджувальний вивід
параметрів бази прибрано. В історії git стартового проєкту залишилися локальні значення для розробки
(`.env.docker:1-5`, `.env.example:1,3-6,8`, `docker-compose.yml:7-8,28`, `database.py:8,12-13`, `alembic.ini:5`
у `origin/main`; в UI `docker-compose.yml:9-11`); доступів до зовнішніх сервісів серед них не знайдено, історію не
переписано. Ці значення не використовуйте.

**Сервіси.** Один образ із GHCR, тег `sha-<коміт>`, уся конфігурація — змінні середовища. API слухає
`0.0.0.0:$PORT`, nginx в образі UI — теж (локально перевірено з `PORT=10000`).

**Health check API.** `/health`:

- база недоступна → **503**. Усі endpoints із даними працюють з базою, тож без неї інстанс непридатний. Крім того,
  після видалення `create_all` це єдина перевірка налаштувань бази під час deploy: Render не перемкне трафік на
  deploy із неправильним паролем;
- Redis недоступний → **200**, `redis: unhealthy`: це лише кеш.

Перевірка бази має власний engine з одним з'єднанням (`health_engine` у `database.py`), тому зайнятий пул
застосунку не дає 503. Локально (2026-12-03) з 12 запитами, заблокованими в базі: до виправлення 503 через 10 с,
після — 200 менш ніж за 0.02 с. Обмеження: нове підключення — 3 с; очікування цього з'єднання — 1 с; мовчки
втрачене вже відкрите з'єднання — 3 с (`tcp_user_timeout`, Linux; локально запит упав через 3.4 с, а без параметра
не завершився приблизно за 40 с); `PING` Redis — до 1 с. Пошук імені в DNS `connect_timeout` не обмежує: коли
контейнер Postgres від'єднали від мережі Docker, відповіді 503 тривали 3.99–11.43 с. Понад 5 с перевірка може тривати
і тоді, коли виявлено мертве з'єднання, а нове підключення теж не вдається; відповідь у цих випадках однаково 503.

Наслідки (за документацією Render): відповідь має прийти за 5 с; deploy, що не став здоровим за 15 хвилин,
скасовується; працюючий інстанс після 60 с помилок перезапускається, тобто тривала відмова бази викличе
перезапуски. Кожна перевірка виконує `SELECT 1` і `PING`: поки інстанс API не спить, база Neon теж не спить і
витрачаються команди Redis. Час «прокидання» Neon не виміряний: якщо підключення триватиме понад 3 с, ця перевірка
дасть 503.

**Зупинка.** Після `SIGTERM` (`docker stop`, заміна інстансу під час deploy) запити, що виконуються, мають 7 с;
далі процес завершується, навіть якщо запит у базі ще заблокований: такий запит отримує 500, а його незакомічена
транзакція не застосовується. Локально (2026-12-03, compose) із заблокованим запитом `docker stop -t 30` тривав
8.09–8.15 с (три запуски; з попереднім значенням 8 с — близько 9 с, до виправлення зупинки `docker stop -t 40` тривав
23.2 с), без запитів — 0.69–0.81 с. `tests/test_shutdown.py` вимагає виходу менш ніж за 10 с від `SIGTERM`: у
контейнері процес виходив за 7.61–7.71 с, з обмеженням CPU і паралельним навантаженням — до 8.00 с.

**Traceback bcrypt у логах API.** Під час першого звернення до bcrypt (реєстрація або вхід) у лог один раз на процес
потрапляє `(trapped) error reading bcrypt version` з traceback `AttributeError: module 'bcrypt' has no attribute
'__about__'`. Це не збій: passlib 1.7.4 не знаходить у bcrypt 4.3.0 атрибут з номером версії, перехоплює помилку й
працює далі (локально 2026-12-03: один traceback після трьох реєстрацій і входу, усі відповіді 200). Ті самі версії
закріплені в стартовому коді; їх не змінювали.

UI: health check `/version`. `/config.js` віддає адресу API, перезавантаження будь-якого маршруту повертає
`index.html` (локально: `/login`, `/wishlists/1` — 200, відсутній файл в `/assets/` — 404).

## 6. T2: міграції

### 6.1 Що сталося на порожній базі зі стартовим кодом

Виконано локально: образ зі стартового `Dockerfile`, порожня база на `postgres:17-alpine`. Стек викликів
скорочено, решта виводу без змін.

```console
$ alembic upgrade head
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running upgrade  -> b53f680d0719, create initial tables
INFO  [alembic.runtime.migration] Running upgrade b53f680d0719 -> 097b917cc3f3, Make full_name nullable
DB_USER: postgres
DB_HOST: lab6-base-pg
DB_NAME: lab6_empty
DB_PASSWORD: SET
Traceback (most recent call last):
  [... стек викликів пропущено ...]
sqlalchemy.exc.ProgrammingError: (psycopg2.errors.UndefinedTable) relation "users" does not exist
[SQL: ALTER TABLE users ALTER COLUMN full_name DROP NOT NULL]
(Background on this error at: https://sqlalche.me/e/20/f405)
[exit 1]

$ psql -d lab6_empty -c "\dt"
Did not find any relations.
```

Таблиць нуль, `alembic_version` теж немає: DDL у Postgres транзакційний, тож відкотилося все.
(Рядки `DB_...` — налагоджувальний вивід стартового `database.py`, тепер прибраний.)

### 6.2 Причина

- Перша ревізія `b53f680d0719` «create initial tables» порожня: `upgrade()` і `downgrade()` містять лише `pass`.
- Її згенерували автогенерацією проти бази, **де таблиці вже існували**: застосунок створював їх сам під час старту
  (`Base.metadata.create_all`), тож Alembic не побачив різниці. Перевірено експериментом: автогенерація проти бази з
  таблицями дає порожню міграцію, а проти тих самих таблиць із `full_name NOT NULL` — саме операції ревізії
  `097b917cc3f3`.
- Друга ревізія одразу змінює таблицю `users`, якої на порожній базі немає.
- Окремо `alembic/env.py` будував власну адресу без `sslmode` і ламався на `%` та `@` в паролі.

### 6.3 Виправлення

- `b53f680d0719` створює 4 таблиці з 7 індексами та зовнішніми ключами в стані до другої ревізії
  (`users.full_name NOT NULL`); `097b917cc3f3` дозволяє `NULL`. Ідентифікатори ревізій не змінені, тому база, вже
  позначена ними, залишається сумісною.
- `downgrade` другої ревізії спершу замінює `NULL` порожнім рядком.
- `create_all` під час старту прибрано: схему змінює тільки Alembic.
- Alembic і застосунок будують адресу однією функцією `database_url()` зі змінних `DB_*`; в `alembic.ini` адреси
  немає.

### 6.4 Після виправлення (локально, поточний код)

```console
$ alembic upgrade head                       # порожня база t2_empty
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running upgrade  -> b53f680d0719, create initial tables
INFO  [alembic.runtime.migration] Running upgrade b53f680d0719 -> 097b917cc3f3, Make full_name nullable

$ psql -d t2_empty -c "\dt" -c "select version_num from alembic_version"
               List of relations
 Schema |        Name        | Type  |  Owner
--------+--------------------+-------+----------
 public | alembic_version    | table | withlist
 public | users              | table | withlist
 public | wish_item_statuses | table | withlist
 public | wish_items         | table | withlist
 public | wishlists          | table | withlist
(5 rows)

 version_num
--------------
 097b917cc3f3

$ alembic check
No new upgrade operations detected.
```

`\di` показує 7 індексів `ix_*`, 4 первинні ключі та `alembic_version_pkc`. На Neon **ще не виконано**: перший
запуск pipeline має показати ці самі два рядки `Running upgrade` у кроці `Apply migrations`.

### 6.5 База, створена стартовим застосунком (`create_all`)

Стартовий застосунок сам створював таблиці під час старту (`Base.metadata.create_all`), тому в такій базі таблиці й
дані є, а `alembic_version` немає. Це не база з власної Lab 5: вона виконувалася на іншому застосунку. Процедуру
репетирувано на відтвореній копії — дампі схеми, яку створив стартовий застосунок, і рядках, введених через його
API.

Схема такої бази дорівнює head, тому її треба лише позначити: `alembic stamp` записує номер ревізії й не чіпає
таблиць і даних. Повна процедура (перенесення зі старого compose-тому, резервна копія, порівняння схем, відкат) — у
[README, «База, в якій таблиці вже є»](README.md#база-в-якій-таблиці-вже-є). Скорочено:

```bash
export MSYS_NO_PATHCONV=1      # лише Git Bash: не перетворювати шляхи всередині контейнера
docker compose stop api ui && docker compose up -d --wait postgres && docker compose build migrate
docker compose exec postgres pg_dump -U withlist -d withlist -Fc -f /tmp/before-stamp.dump   # копія
# порівняти схему з еталонною (README, крок 3), потім:
docker compose run --rm migrate alembic stamp 097b917cc3f3
docker compose run --rm migrate alembic upgrade head
docker compose run --rm migrate alembic check
```

Якщо єдина відмінність схеми — `full_name ... NOT NULL`, ставити `b53f680d0719`. За будь-яких інших відмінностей
stamp не робити.

Репетиція (локально, 2026-12-01; дамп схеми, яку створив стартовий застосунок, і рядки, введені через його API):

```console
$ psql -d lab5copy                           # до змін: 4 таблиці, alembic_version немає
       table        | count | max |               md5
--------------------+-------+-----+----------------------------------
 users              |     2 |   2 | 95a5d2603e57a8da5ee064a9ad33af3a
 wish_item_statuses |     4 |   4 | 676d2837fd48a3c4f6f2773a8a800cd0
 wish_items         |     3 |   3 | d7704ce186b2702ab5648cc3f30237d8
 wishlists          |     3 |   3 | 50de0881c4b4b71594d0c0fa9042f080

$ alembic upgrade head                       # без stamp: помилка, нічого не змінено
sqlalchemy.exc.ProgrammingError: (psycopg2.errors.DuplicateTable) relation "users" already exists

$ diff existing.sql reference.sql && echo "schema matches head"
schema matches head

$ alembic stamp 097b917cc3f3
INFO  [alembic.runtime.migration] Running stamp_revision  -> 097b917cc3f3
$ alembic upgrade head                       # немає що застосовувати
$ alembic check
No new upgrade operations detected.

$ psql -d lab5copy                           # після: ревізія 097b917cc3f3, дані ті самі
       table        | count | max |               md5
--------------------+-------+-----+----------------------------------
 users              |     2 |   2 | 95a5d2603e57a8da5ee064a9ad33af3a
 wish_item_statuses |     4 |   4 | 676d2837fd48a3c4f6f2773a8a800cd0
 wish_items         |     3 |   3 | d7704ce186b2702ab5648cc3f30237d8
 wishlists          |     3 |   3 | 50de0881c4b4b71594d0c0fa9042f080
```

(`md5` рахується від усіх рядків таблиці, впорядкованих за `id`.)

**Як відтворити таку базу для показу (симуляція).** Це не стартовий образ і не чиясь справжня база: поточні моделі
(`models.py` не змінювався) створюють таблиці через `create_all`, без Alembic. Симуляція живе в окремому
compose-проєкті `withlist-sim` зі своїм томом, тому дані звичайного стеку не зачіпаються (образ `withlist-api:local`
перезбирається з поточного коду). Потрібен `.env`, як для звичайного запуску. Кроки з README пишуть
`before-stamp.dump`, `existing.sql` і `reference.sql` у корінь репозиторію: якщо там уже лежить копія справжньої
бази, спершу перемістіть її.

```bash
export MSYS_NO_PATHCONV=1                    # лише Git Bash
export COMPOSE_PROJECT_NAME=withlist-sim     # наступні команди docker compose працюють лише з симуляцією
docker compose up -d --wait postgres
docker compose build migrate
docker compose run --rm migrate python -c "import models; from database import engine; models.Base.metadata.create_all(engine)"
docker compose exec postgres psql -U withlist -d withlist \
  -c "insert into users (email, hashed_password) values ('sim@example.com', 'not-a-real-hash')" -c '\dt'
docker compose run --rm migrate alembic upgrade head    # очікувана помилка: relation "users" already exists
```

Далі в тому самому терміналі виконайте кроки 1–4 з README, а замість кроку 5:

```bash
docker compose exec postgres dropdb -U withlist schema_reference
rm existing.sql reference.sql before-stamp.dump
docker compose -p withlist-sim down -v       # видаляє лише симуляцію разом з її томом
unset COMPOSE_PROJECT_NAME
```

Перевірено локально 2026-12-03 (з іншою назвою проєкту): без `stamp` — `DuplicateTable`, `diff` схем порожній, після
`stamp` `alembic check` не знаходить нових операцій, доданий рядок на місці.

## 7. Міграція перед deploy і прийнятий недолік

На free-плані Render немає pre-deploy command, тому міграцію виконує GitHub runner окремим кроком:
`docker run <образ>@<digest> alembic upgrade head` проти direct host Neon, від імені власника схеми. Лише після
успіху викликається deploy hook. У staging це окремі jobs; у production — кроки одного job, щоб одне підтвердження
покривало обидва, а помилка міграції зупиняла deploy.

**Прийнятий недолік: міграція та deploy не атомарні.**

- Між ними, а також якщо deploy не вдався, стара версія застосунку працює з новою схемою. Тому кожна міграція має
  бути сумісною з попередньою версією застосунку (додавати, а не видаляти чи перейменовувати); це правило не
  перевіряється автоматично.
- Якщо deploy впав, схема вже змінена; автоматичного `downgrade` немає.
- Runner має облікові дані власника бази, а база доступна з інтернету.

Альтернатива — міграція під час старту контейнера — гірша: збій міграції виглядав би як збій застосунку, кілька
інстансів запускали б її одночасно, а застосунку були б потрібні права власника.

**Pooler.** Застосунок підключається через pooled endpoint Neon (PgBouncer у режимі `transaction`): багато коротких
транзакцій ділять невелику кількість серверних з'єднань, і перекриття інстансів під час deploy не з'їдає ліміт.
Міграції та `pg_dump` ідуть на direct host: у режимі `transaction` не гарантуються сесійні можливості (`SET`,
сесійні advisory locks тощо), і Neon сам радить для них пряме підключення. `psycopg2` не створює серверних prepared
statements, тому код змінювати не довелося. Локально з PgBouncer 1.24 (режим `transaction`) під час підготовки API
пройшли `upgrade head`, `check` і 35 тестів (один виключено: локальний pooler знав одного користувача); це було
2026-12-01, і з окремим з'єднанням `/health` та блокуванням рядків запуск через PgBouncer не повторювався. Pooled
endpoint Neon **ще не перевірено**.

## 8. Один образ UI

Обрано один образ на обидва середовища. Адреса API не вбудовується під час збирання: під час старту контейнера
стандартний entrypoint образу nginx підставляє `API_BASE` і `PORT` у шаблон, nginx віддає
`/config.js` (`window.APP_CONFIG = {apiBase: ...}`), а `index.html` завантажує його до коду застосунку. Так
production отримує буквально той файл образу, що пройшов staging.

Ціна:

- неправильна або забута `API_BASE` виявляється лише під час роботи (без неї UI звертається до
  `http://localhost:8000` на машині користувача). Скрипт під час старту відхиляє тільки значення неправильного
  формату; smoke test вимагає `https` для `https`-сайту;
- зайвий запит `/config.js` без кешування під час кожного завантаження сторінки;
- адреси з параметрами запиту та IPv6 у квадратних дужках не приймаються;
- два шляхи конфігурації: `API_BASE` в контейнері та `VITE_API_BASE` у сервері розробки.

## 9. Відхилення: approval без другого учасника

Умова вимагає, щоб production підтверджував інший учасник команди і щоб власник не міг підтвердити сам.
**Це не виконано:** робота виконується одним студентом. Environment `production` має required reviewer `w1xes`
(власник), **Prevent self-review вимкнено**. Залишається ручний бар'єр: без натискання Approve production не
змінюється, а в історії видно, хто й коли підтвердив. Незалежної перевірки іншою людиною немає.

## 10. Rollback

Rollback повертає попередній образ; **схема бази не змінюється**. Тому попередня версія застосунку має працювати з
поточною схемою (розділ 7). Для демонстрації потрібні щонайменше два успішні production release. API та UI
відкочуються окремо. **Ще не виконано.**

**Що можна повернути.** Лише коміт, який уже був успішно випущений у production: тоді job
`Mark production release` додав у пакет GHCR тег `released-<sha>` на той самий digest. `check-rollback.sh` вимагає
гілку `main`, `DEPLOY_ENABLED = true`, повний sha, образ `sha-<sha>` з `GIT_SHA` цього коміту і тег `released-<sha>`
з тим самим digest; незрозуміла відповідь registry теж означає відмову. Не приймаються: опублікований, але не
випущений коміт, коміт, що дійшов лише до staging, а також відхилений, скасований чи невдалий production release.
Повторний rollback і повернення вперед на інший випущений коміт дозволені. Сумісність зі схемою бази ця перевірка не
оцінює. Тег захищає від помилки, а не від людини з правом запису в репозиторій чи пакет: його можна створити вручну.

**Перевірка після approval.** Прийнятий digest передається в job `Roll back production`: після approval (він може
чекати до 30 днів) `verify-image.sh` ще раз читає тег `sha-<sha>`, і якщо тег вказує на інший digest, зник або registry
не відповів, deploy hook не викликається. Цей job має лише `contents: read` і `packages: read`. Тег `released-<sha>`
вдруге не читається. Повторів запиту в `verify-image.sh` немає, тож після тимчасової відмови registry потрібен
Re-run failed jobs із новим approval. Render отримує тег, а не digest, тому між перевіркою і завантаженням образу
лишається коротке вікно (так само в release).

1. Дізнатися поточну версію (`curl https://<api-prod>/version`) і sha попередньої: теги `released-<sha>` пакета в
   GHCR або job summary `Mark production release` у запусках `ci.yml`. Сама історія deployments не доказ (нижче).
2. Відхилити (Reject) запуск, що чекає approval на production: за зовнішніми джерелами він тримає групу
   `deploy-production`, і rollback чекатиме. Під час відкату не пушити в `main`: новий release може замінити
   rollback у черзі.
3. Actions → **API rollback** (або **UI rollback**) → Run workflow, гілка `main`, повний sha (40 символів).
4. Дочекатися `Check rollback request` (коли registry відповідає з помилками, повтори тривають кілька хвилин),
   підтвердити `production`.
5. Перевірити: `/version` (API та UI) показує обраний sha; для API ще й `/health` відповідає 200.
6. Виправити причину або зробити `git revert` у `main`: наступний release знову викотить вершину `main`. Не
   перезапускати старі запуски з комітами, новішими за відкочений.

**Увага, історія deployments.** GitHub записує deployment environment `production` для коміту, на якому запущено
workflow, тому rollback з'явиться там під вершиною `main`, а не під розгорнутим sha (наживо не відтворено). Що саме
викочено, показують назва запуску `Roll back API production to <sha>` (`Roll back UI production to <sha>`) і
`/version`.

**Якщо позначка не з'явилася.** `Production` успішний, а `Mark production release` впав: production уже працює на
цьому коміті, але повернутися на нього потім не вийде. Натисніть **Re-run failed jobs** у тому самому запуску (за
документацією GitHub, це можливо 30 днів від початкового запуску). Якщо впав сам production job (наприклад, не
дочекався `/version`), коміт не позначається, навіть коли Render докотить його пізніше: теж Re-run failed jobs, із
новим approval.

**Пастка налаштувань Render.** `imgURL` у deploy hook діє лише на один deploy. У налаштуваннях сервісу лишається
образ, з яким його створили, і **Manual Deploy** або зміна змінних із «Save and deploy» можуть непомітно повернути
його (поведінка «Save and deploy» для image-backed сервісу не описана в документації). Тому: змінюючи env,
обирайте «Save only», а потім викочуйте потрібний sha через hook; після будь-якої ручної дії перевіряйте
`/version`.

Deploy конкретного sha вручну зі свого комп'ютера (Git Bash; hook не потрапляє в історію команд і список процесів).
Ця команда **обходить** перевірку `released-<sha>`, approval і міграції: вона для викочування поточного sha після
зміни змінних і для аварійних випадків.

```bash
read -rs HOOK                       # вставити deploy hook URL потрібного сервісу
SHA=<40 символів>
printf 'url = "%s&imgURL=ghcr.io%%2Fw1xes%%2Fwithlist-api%%3Asha-%s"\n' "$HOOK" "$SHA" \
  | curl --config - --silent --data '' -o /dev/null -w '%{http_code}\n'      # 200 або 202
unset HOOK
```

Rollback у Dashboard Render на free доступний тільки для двох попередніх deploy; workflow від цього не залежить, але
образ має лишатися в GHCR.

## 11. Відмова Redis

### 11.1 Поведінка

Будь-яка відмова Redis не ламає запит: відповідь береться з бази, у лог пишеться
`Redis <операція> failed: <причина>`. Виклик кешу чекають не довше 1 с; після помилки читання й запис пропускаються
5 с. Скидання ключів надсилаються завжди, але поки Redis відмовляє, запити на запис їх не чекають: накопичені ключі
відправляє один фоновий потік, а цей інстанс не читає з Redis, доки вони не відправлені. Перші записи, що натрапили
на завислий Redis, чекають близько 1 с; після кожного 5-секундного вікна це може повторитися.

Відповідь, прочитана з бази до зміни, не потрапляє в кеш після неї: кожне скидання записує новий
`generation:<ключ>`, а Redis зберігає відповідь, лише якщо це значення не змінилося (тому правило діє і між двома
інстансами під час deploy). Застарілі відповіді до закінчення TTL (до 5 хв) усе ще можливі, якщо скидання не вдалося
або процес зупинився між commit і скиданням (зокрема з ключами, що чекали фонової відправки); теоретично — і якщо
Redis втратив ключ покоління (перезапуск, витіснення) саме між читанням і записом. Під час перекриття інстансів
другий може ще віддати старий запис, доки фонове скидання не дійшло.

### 11.2 Що робити

1. `curl https://<api>/health`: `redis: unhealthy`, код 200.
2. У логах Render знайти причину: `AuthenticationError` — пароль у `REDIS_URL`; `CERTIFICATE_VERIFY_FAILED` — CA
   (`REDIS_CA_CERT`); `no answer within 1.0 s` або `ConnectionError` — провайдер недоступний;
   `REDIS_URL is malformed` (застосунок не стартував) — не та схема або незакодовані спецсимволи в паролі (3.4).
3. Aiven: перевірити, чи сервіс не вимкнений, і ввімкнути. Upstash: перевірити місячний ліміт команд.
4. Виправивши змінну: «Save only», потім deploy поточного sha (розділ 10). Перевірити `/health` і `/version`.

### 11.3 Дослід на staging (ще не виконано)

```bash
API=https://<api-staging>.onrender.com
probe() { for p in health wishlists version; do curl -s -o /dev/null -m 90 -w "%{url_effective} %{http_code} %{time_total}s\n" "$API/$p"; done; }
curl -s $API/version; probe                              # 1. до досліду
```

2. Render → `withlist-api-staging` → Environment: у `REDIS_URL` змінити пароль на неправильний (лише латинські
   літери й цифри, щоб значення лишалося коректним) → **Save only**.
3. Викотити поточний sha через deploy hook (розділ 10), дочекатися його у `/version`.
4. `probe; curl -s $API/health` і пройти у UI staging: вхід, створення списку, подарунок. Очікується: 200,
   `redis: unhealthy`.
5. Через кілька хвилин перевірити в Events і Logs, що інстанс не перезапускався (немає подій про збій інстансу,
   після deploy лише один рядок `Uvicorn running`).
6. Повернути правильний `REDIS_URL`, «Save only», знову deploy того самого sha; `/health` — `redis: healthy`.

Записати: час відповідей, код `/health`, перезапуски.

### 11.4 Локальна репетиція (compose, 2026-12-01; це не staging)

19 запитів по всіх endpoints у кожному стані; у всіх очікувані коди (200, один навмисний 401).

| Стан Redis | `/health` | Запис і видалення | Читання | Перезапуски API |
|---|---|---|---|---|
| справний | 200, 0.005 с | 0.012–0.018 с | 0.006–0.010 с | 0 |
| зупинений | 200, 1.01–1.02 с | 1.02–1.04 с | 0.008–0.020 с | 0 |
| неправильний пароль (API перестворено з ним) | 200, 0.006–0.007 с | 0.015–0.018 с | 0.006–0.015 с | 0 |
| пароль змінено на сервері, той самий інстанс | 200, 0.012–0.013 с | 0.027–0.043 с | 0.014–0.041 с | 0 |
| завис (`docker pause`) | 200, 1.01–1.02 с | 1.02–1.03 с | 0.009–0.025 с | 0 |

`POST /register` і `POST /token` не використовують Redis: 0.24–0.40 с у всіх станах (bcrypt). Читання швидкі, бо
вікно пропуску після помилки ще діяло; перше читання після нього триває близько 1 с (виміряно під час
підготовки API: 1.01–1.03 с).

Таблиця знята до виправлень 2026-12-03. Час запису 1.02–1.04 с для зупиненого й завислого Redis за поточним кодом
стосується лише запису поза 5-секундним вікном після помилки; записи всередині вікна не чекають. У репетиції
2026-12-03 (розділ 15) `/health` відповідав 200: зі зупиненим Redis за 1.005–1.058 с, із завислим за 1.016–1.029 с, з
неправильним паролем за 0.006–0.058 с, перезапусків 0; час окремих записів для зупиненого Redis і неправильного пароля
не перемірювався. Для завислого Redis (`docker pause`) 2026-12-03 виміряно паралельні `POST /wishlists`, усі відповіді
200:

| Паралельних записів | До: медіана / максимум | До: `GET /users/me` під час них | Після: медіана / максимум | Після: `GET /users/me` |
|---|---|---|---|---|
| 100 | 5.69 / 10.30 с | 9.84 с | 1.39 / 1.67 с | 1.35 с |
| 200 | 10.83 / 20.52 с | 19.99 с | 1.54 / 2.11 с | 1.80 с |

Послідовні записи всередині вікна під час паузи: 0.01–0.03 с (до виправлення 1.01–1.04 с). Три списки, створені під
час паузи, після її зняття видно одразу.

## 12. Резервна копія та відновлення

### 12.1 Скрипт

[scripts/restore-check.sh](scripts/restore-check.sh) в одній read-only транзакції експортує snapshot, робить із
нього `pg_dump` (образ `postgres:17.11-alpine`; major версія має збігатися з сервером) і рахує показники джерела,
відновлює копію в новий локальний контейнер, вимірює час і порівнює: список таблиць, ревізію Alembic, а для
`users`, `wishlists`, `wish_items`, `wish_item_statuses` — кількість рядків, найновіший запис (`id`, `created_at`,
`md5` рядка) і `md5` усіх рядків. Завдяки спільному snapshot порівняння точне, навіть коли застосунок пише під час
перевірки. Код виходу 0 — копія збігається. Дані джерела не змінюються, персональні дані не друкуються.

### 12.2 Production (ще не виконано)

```bash
export DB_HOST=<direct host prod> DB_USER=neondb_owner DB_NAME=neondb
read -rs DB_PASSWORD && export DB_PASSWORD
bash scripts/restore-check.sh                           # sslmode=require за замовчуванням
# щоб зберегти й сам файл копії (паролі в хешах і пошти користувачів, не комітити):
DUMP_FILE=prod-$(date +%F).dump bash scripts/restore-check.sh
unset DB_PASSWORD
```

| Показник | Значення |
|---|---|
| Дата | _заповнити_ |
| Рядків `users` / `wishlists` / `wish_items` / `wish_item_statuses` (prod = копія) | _заповнити_ |
| Найновіші записи (`id`, `created_at`) | _заповнити_ |
| Час dump / restore / усієї перевірки | _заповнити_ |
| Результат | _заповнити_ |

### 12.3 Локальна репетиція (не production)

Синтетичні дані (2 000 користувачів, 10 000 списків, 100 000 подарунків, близько 200 000 позначок, база 50 MB),
під час перевірки паралельно йшли вставки (200 062 позначки перед запуском, 200 194 у snapshot, 200 350 одразу
після):

```console
Source server: Postgres 17.11, pg_dump 17.11 (postgres:17.11-alpine), sslmode=disable

Source figures:
tables | alembic_version,users,wish_item_statuses,wish_items,wishlists
alembic_version | 097b917cc3f3
users | rows=2000 | newest_id=2000 | newest_created_at=2026-01-02 09:20:00+00 | newest_md5=e9ab8a8e8795966f5d60e06ce2c77a33 | all_rows_md5=65316682fb3ce22d23ccb837e8a15d9f
wishlists | rows=10000 | newest_id=10000 | newest_created_at=2026-02-07 22:40:00+00 | newest_md5=922a495647c9d1f068c5b961deae4c46 | all_rows_md5=0461ac4f14ba388735dca19afd0192fd
wish_items | rows=100000 | newest_id=100000 | newest_created_at=2026-03-02 03:46:40+00 | newest_md5=36d584844faf07a0f931baa221cdcffb | all_rows_md5=60efcc181896f85650193bfe76a8232d
wish_item_statuses | rows=200194 | newest_id=200194 | newest_created_at=2026-12-01 18:51:16.428377+00 | newest_md5=828a131e72f2fffea487048432aa673f | all_rows_md5=764961ae89199784e7d03aa6aff2db9c

Restored figures:
  (ті самі шість рядків)

Time: local Postgres ready 4.56 s, dump 1.20 s (7190437 bytes), restore 1.40 s, whole check 12.68 s
OK: tables, alembic revision, row counts, newest records and row checksums match
```

| Запуск (локально) | Dump | Restore | Уся перевірка |
|---|---|---|---|
| дані ручних і smoke-перевірок (кілька десятків рядків) | 0.37 с | 0.77 с | 9.64 с |
| 50 MB, під час записів | 1.20 с | 1.40 с | 12.68 с |
| 50 MB, повтор 1 | 0.74 с | 1.12 с | 8.10 с |
| 50 MB, повтор 2 | 0.72 с | 1.22 с | 8.10 с |

Також перевірено: `sslmode=require` з TLS-базою; відмова з кодом 1 для сервера без TLS, неправильного пароля,
відсутньої змінної та зайнятої назви контейнера; копія скрипта, яка видаляє один відновлений рядок, завершується
`FAIL` із різницею в `wish_item_statuses`. Проти compose-бази скрипт запускається з `DB_SSLMODE=disable` і
`DOCKER_NETWORK=<проєкт>_default`. Час для Neon буде іншим: копія йде через інтернет.

### 12.4 Якщо дані production втрачено (ще не виконано)

1. Зупинити зміни: призупинити API prod у Render.
2. Свіжі помилки: Neon дозволяє створити гілку з минулого стану в межах вікна історії (free — 6 годин).
3. Інакше створити порожню базу (або гілку) і відновити файл копії від імені власника:
   `pg_restore --no-owner --no-privileges --exit-on-error -d <нова база> <файл>` (з образу `postgres:17.11-alpine`).
4. `alembic current` і `alembic check`; повторити [app-role.sql](scripts/sql/app-role.sql) (права в копію не входять).
5. Змінити `DB_NAME`/`DB_HOST` у Render і `MIGRATION_DB_*` у GitHub, викотити поточний sha, перевірити.

Автоматичних копій за розкладом немає: збережені файли робляться вручну.

## 13. Бюджет з'єднань

Із коду: один worker (`serve.py`), `pool_size` 5 + `max_overflow` 5 (`database.py`), одночасно з базою працює не
більше 10 запитів, решта чекає; `/health` має власний engine з одним з'єднанням (`health_engine`); Alembic
використовує `NullPool`.

| Хто | З'єднань | Куди (на Neon) |
|---|---|---|
| API: 1 worker × (5 + 5) × 1 інстанс і 1 для `/health` | до 11 | pooler |
| перекриття старого й нового інстансу під час deploy | ще до 11 | pooler |
| міграція (`alembic upgrade head`) | 1 | direct |
| `restore-check.sh` (psql зі snapshot + `pg_dump`) | 2 | direct |
| **пік** (розрахунок) | **25** | |

Локально виміряно 2026-12-01, **до появи з'єднання `/health`** (вибірки `pg_stat_activity` приблизно кожні 50 мс,
усі запити 200):

| Сценарій | Максимум |
|---|---|
| один інстанс, по 800 запитів із 10, 40, 100, 200 паралельними клієнтами | 10 (після навантаження 5 idle) |
| два інстанси, 1 600 запитів, 200 клієнтів | 20 |
| два інстанси, 12 000 запитів + 6 міграцій поспіль + перевірка відновлення | **23** (застосунок і міграція разом 21, psql 1, pg_dump 1) |
| одна міграція (лог сервера) | 1 з'єднання |
| перевірка відновлення (лог сервера) | 3 з'єднання за запуск, одночасно 2 |

Локально 2026-12-03, з окремим з'єднанням `/health`: два інстанси, 6 000 запитів від 100 паралельних клієнтів (4 з
них на `/health`), усі 200, максимум **22** (2 × 11). Перший вимір показав 25, бо в базі лишалися сесії від
попередніх перевірок із вимкненою мережею та сторонній контейнер; 22 — повторний вимір після перезапуску Postgres.
Міграція та перевірка відновлення під час нього не запускалися, тому пік 25 розрахований, а не виміряний.

Локальний `max_connections` = 100, це **не** значення Neon.

Ліміт Neon (за документацією, сторінки суперечать одна одній): для compute 0.25 CU `max_connections` = 112, з них 7
зарезервовано; для автомасштабування 0.25–2 CU сторінка compatibility називає 901. Навіть за меншим значенням
(105 доступних) пік 25 — близько 24 %. Застосунок іде через pooler (за документацією до 10 000 клієнтських
з'єднань, серверний пул — 0.9 × `max_connections`; з'єднання `/health` — ще одне клієнтське на інстанс), напряму
лишаються міграція та копія (до 3).

**Ще не виконано:** записати фактичне значення з SQL Editor кожного проєкту.

```sql
SHOW max_connections;
SELECT usename, application_name, state, count(*) FROM pg_stat_activity WHERE datname = 'neondb' GROUP BY 1, 2, 3;
```

Збільшуючи `DB_POOL_SIZE`, кількість workers чи інстансів, перерахуйте:
`workers × (DB_POOL_SIZE + DB_MAX_OVERFLOW + 1) × інстанси × 2 + 3`.

## 14. Бонуси

| Бонус | Стан |
|---|---|
| Один образ UI для обох середовищ | реалізовано, перевірено локально; на Render ще не виконано |
| Smoke test після staging, що блокує production | реалізовано (`smoke-api.sh`, `smoke-ui.sh`), локально проходить; у GitHub Actions ще не виконано |
| Окремі ролі БД: міграції від власника, застосунок лише з даними | `app-role.sql`, перевірено локально; на Neon ще не виконано |
| Pooler: застосунок через pooler, міграції напряму | описано й закладено в налаштуваннях (розділи 3, 7), локально з PgBouncer; з Neon ще не виконано |
| Expand/contract | **не зроблено** |

Smoke test api залишає в staging одного користувача `pipeline-smoke@example.com` (API не вміє видаляти
користувачів і списки, тому нічого іншого не створюється). Щоб змінити `SMOKE_PASSWORD`, спершу видаліть цей рядок
у базі staging. Production smoke test не отримує.

## 15. Локальна репетиція

2026-12-01, Windows, Docker Desktop. Нічого із зовнішніх сервісів.

| Перевірка | Результат |
|---|---|
| Кроки `ci.yml` API в чистих контейнерах (копія з LF) | ruff без зауважень; `upgrade head`, `check`; 36 тестів пройшли |
| Кроки `ci.yml` UI | lint, typecheck, build пройшли |
| Образи | amd64 зібрані (API 299 MB, UI 102 MB), arm64 збираються; actionlint без зауважень |
| Compose з порожніх томів | усі сервіси healthy приблизно за 17 с (образи вже зібрані) |
| Сценарій у браузері | реєстрація, вхід, список, подарунок, позначка, історія, видалення; перезавантаження `/wishlists/1` без 404 |
| Той самий сценарій через `curl` | 19 запитів, неочікуваних кодів 0 |
| `smoke-api.sh`, `smoke-ui.sh`, `wait-for-version.sh` | пройшли проти локальних контейнерів |
| API та UI з `PORT=10000` | відповідають; CORS дозволяє лише задану адресу |

Перевірки під час виправлень за зауваженнями рев'ю, 2026-12-03 (локально, крім анонімного читання ghcr.io):

| Перевірка | Результат |
|---|---|
| Кроки `ci.yml` API в чистих контейнерах (Postgres 17.11, Redis 7.4.12) | ruff 0.15.2 без зауважень; `upgrade head`, `check`; 64 тести пройшли (було 36) |
| Образ API, amd64 | зібраний (300 MB); `/health` 200, процес від uid 1000 |
| actionlint 1.7.7 і shellcheck 0.10.0, обидва репозиторії | без зауважень |
| Скрипти registry та rollback з підставним `docker` | 82 перевірки пройшли (Git Bash; bash у Linux-контейнері зі скриптами обох репозиторіїв) |
| Ті самі скрипти зі справжнім `docker buildx` 0.38.1 проти локального mock registry | по 26 перевірок на репозиторій; `imagetools create` не змінює digest |
| `published-image.sh` проти справжнього ghcr.io, анонімно, лише читання | відповіді з розділу 2 |
| Симуляція з 6.5 і кроки 1–4 з README | `upgrade head` без stamp — `DuplicateTable`; `diff` схем порожній; після `stamp` `check` чистий, рядок на місці |

Повна репетиція 2026-12-03 після цих виправлень, окремою перевіркою з чистого стану (дерево, як його отримав би
коміт; ще без змін із наступної таблиці):

| Перевірка | Результат |
|---|---|
| Кроки `ci.yml` API (Linux checkout, Postgres 17.11, Redis 7.4.12, uid 1001) | ruff без зауважень; `upgrade head`, `check`; 64 тести пройшли за 65.00 с |
| Кроки `ci.yml` UI | lint, typecheck, build пройшли в `node:24.22.1-alpine3.24` і на Ubuntu 24.04 (node 24.21.0) |
| Образи amd64 без кешу; порожня база | API 300 MB, UI 102 MB; після міграцій 5 таблиць, 12 індексів |
| Compose з порожніх томів, UI з локального клону | усі сервіси healthy за 17.1 с (шари образів уже в кеші), `migrate` з кодом 0 |
| Потік користувача через HTTP | 12 прогонів у різних станах, 425 перевірок, 0 невдалих |
| SPA і статичні файли | 3 прогони, 57 перевірок пройшли |
| Smoke і version скрипти | 9 очікуваних успіхів; 7 очікуваних відмов з кодом 1 |
| Redis зупинений, завислий, з неправильним паролем | перезапусків API 0; `/health` 200 (розділ 11.4) |
| `PORT=10000` | API та UI слухають 10000; `docker stop` 854 мс і 645 мс |
| `restore-check.sh` | 4 успішні запуски (7.11, 5.78, 4.94, 5.03 с) і 4 очікувані відмови |
| `app-role.sql` | 3 успішні запуски, 2 очікувані відмови, 12 заборонених операцій відхилені або без ефекту |

Після останніх виправлень 2026-12-03 (позначка й додавання подарунка під час його видалення, повторна перевірка
digest у rollback, `UI_GIT_SHA`, час зупинки):

| Перевірка | Результат |
|---|---|
| Гонка з видаленням проти запущеного API, до виправлення | 500 `Could not refresh instance`: позначка 4 з 200 і 3 з 200, додавання подарунка 3 з 300 |
| Те саме після виправлення | 500 немає: позначка 0 з 400, додавання 0 з 300 |
| Два нові тести цих гонок, по 20 повторів | без виправлення обидва падають щоразу, з виправленням щоразу проходять |
| Кроки `ci.yml` API (Postgres 17.11, Redis 7.4.12, uid 1001, копія з LF) | ruff 0.15.2 без зауважень; `upgrade head` на порожній базі, `check`; pytest тричі поспіль: 66 пройшли, 0 невдалих (61.29, 61.54, 62.34 с) |
| Образ API, amd64 без кешу | зібраний (300 MB); `/health` 200, `/version` з sha, процес від uid 1000 |
| actionlint 1.7.7 і shellcheck 0.10.0, обидва репозиторії | без зауважень |
| `check-rollback.sh` і `verify-image.sh` з підставними `docker` і `curl`, без мережі | у кожному репозиторії 11 перевірок скриптів і 10 сценаріїв кроків `rollback.yml` пройшли; тег, переміщений або видалений під час очікування, не доходить до deploy hook (зі старим workflow доходив). Це локальна імітація, не GitHub Actions |
| Compose з порожніх томів з `GIT_SHA` і `UI_GIT_SHA` | `/version` API та UI показують задані коміти |
| `docker stop` | розділ 5 |

Фінальний прогін того самого дня на дереві з цими виправленнями (LF checkout пробного коміту, локально):

| Перевірка | Результат |
|---|---|
| Кроки `ci.yml` API (python 3.11, Postgres 17.11, Redis 7.4.12, uid 1001) | ruff без зауважень; `upgrade head` на порожній базі, `check`; 66 тестів пройшли за 60.60 с; також 4 повні запуски з `--cpus 1` і 3 з усіма контейнерами на одному ядрі, нестабільних тестів не було |
| Кроки `ci.yml` UI | lint, typecheck, build пройшли в `node:24.22.1-alpine3.24` і на Ubuntu 24.04 (node 24.21.0) |
| Образи amd64 без кешу; compose з порожніх томів | API 300 MB, UI 102 MB; усі сервіси healthy за 16.8–19.2 с (шари в кеші) |
| Потік через HTTP разом із SPA | 44 з 44 зі справним Redis; `smoke-api.sh`, `smoke-ui.sh` пройшли |
| Redis зупинений і завислий | той самий потік 44 з 44; `/health` 200 приблизно за 1.01 с; перезапусків API 0 |
| actionlint 1.7.7 і shellcheck 0.10.0, обидва репозиторії | без зауважень |
| API під роллю застосунку та UI з `PORT=10000` | той самий потік 44 з 44; `docker stop` 761 і 527 мс |
| `restore-check.sh` | OK, уся перевірка 5.61 с |
| `app-role.sql` після міграції | чотири `f` і `{}`; `CREATE TABLE`, `ALTER TABLE`, `TRUNCATE`, видалення з `alembic_version` відхилені |

Після 2026-12-01 жодного разу не повторювались: збірка arm64, сценарій у браузері, TLS із сертифікатом (2026-12-03
перевірено лише, що `sslmode=require` відмовляє серверу без TLS). Після останніх виправлень не повторювалися дослід
з неправильним паролем Redis і симуляція з 6.5. Trivy job і builder `docker-container` локально 2026-12-03 не
виконувались. `tests/test_shutdown.py` потребує `SIGTERM` і на Windows без контейнера пропускається.

Під час репетиції змінено умови production jobs у workflows: без функції статусу пропущений job у виклику staging,
за повідомленнями спільноти
([обговорення](https://github.com/orgs/community/discussions/189172)), пропускав би й залежний `Production`. Тепер
результати `needs` перевіряються явно. Перевірити це можна лише першим запуском у GitHub.

**Перевірити під час першого запуску:** `Production` після успішного staging чекає approval, а не показаний як
skipped; environment secrets доходять у reusable workflow; теги й пакети GHCR; відповідь GHCR на `GITHUB_TOKEN` для
ще не створеного пакета; `Mark production release` запускається після `Production` і з'являється тег `released-<sha>`
(`--prefer-index=false` перевірений лише з buildx 0.38.1); rollback на не випущений sha відхиляється, а job
`Roll back production` після approval отримує digest і читає registry; deploy hook з `imgURL` (доводиться лише release
нового sha, розділ 3.1, крок 7); після `GET /wishlists` на staging у логах немає `Redis setex failed`; поведінка re-run після зміни
variable; час прокидання Render і Neon.

## 16. Що показати на захисті

Усе **ще не виконано**.

| Доказ | Де взяти |
|---|---|
| Обидва середовища працюють | URL з розділу 1, `/health`, `/version` (відкрити заздалегідь: free-сервіси засинають) |
| Налаштування environments, reviewer | Settings → Environments |
| staging → approval → production з одним sha | граф запуску `ci.yml`, job summary з digest в обох release |
| Міграція окремим кроком | лог кроку `Apply migrations` / `Migrate production database` |
| Rollback | запуск `API rollback`, `/version` до і після; job `Mark production release` у запусках `ci.yml` і теги `released-<sha>` у пакеті GHCR (потрібні два успішні production release) |
| Redis недоступний на staging | розділ 11.3 |
| Відновлення копії prod | вивід `restore-check.sh`, таблиця 12.2 |
| Бюджет з'єднань | `SHOW max_connections;`, таблиця 13 |

Тег `released-<sha>` захищає rollback від помилки, але не від людини з правом запису в репозиторій чи пакет
(розділ 10).
