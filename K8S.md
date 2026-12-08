# Wish List у Kubernetes

Локальний кластер k3d (k3s у Docker): один server, два agent. UI — <http://wishlist.localhost:8080>,
API — <http://api.wishlist.localhost:8080>. Образи API та UI ті самі, що й на PaaS (`ghcr.io/w1xes/withlist-*:sha-…`).

## Підняти й видалити

Потрібні Docker (близько 4 ГБ вільної пам'яті), `kubectl`, k3d 5.9.0
(`winget install --id k3d.k3d -e --version 5.9.0`) і вільний порт 8080.

Створити кластер і розгорнути все з нуля:

```powershell
.\k8s\up.ps1
```

Видалити кластер разом з даними:

```powershell
.\k8s\down.ps1
```

Інший коміт викочується так: змінити `newTag` у `k8s/kustomization.yaml` і знову запустити `up.ps1`.
Браузери й `curl` самі розуміють `*.localhost`. Якщо інший інструмент — ні, додайте в `hosts` рядок
`127.0.0.1 wishlist.localhost api.wishlist.localhost`.

## Схема ресурсів

Усе в namespace `wishlist`, кожен ресурс має мітки `app: wishlist` і `component`.

```mermaid
flowchart LR
  B["браузер, curl"] -->|":8080"| T["Traefik (Ingress wishlist)"]
  T -->|wishlist.localhost| US["Service ui"] --> UI["Deployment ui, 1 копія"]
  T -->|api.wishlist.localhost| AS["Service api"] --> API["Deployment api, 2 копії"]
  API --> PS["headless Service postgres"] --> PG[("StatefulSet postgres + PVC 1Gi")]
  API --> RS["Service redis"] --> R["Deployment redis, без диска"]
  J["Job migrate-sha-КОМІТ"] --> PS
  CU["ConfigMap ui-config"] -.-> UI
  CA["ConfigMap api-config"] -.-> API
  CD["ConfigMap db-config<br/>Secret wishlist-secrets"] -.-> API
  CD -.-> PG
  CD -.-> J
```

## 1. Кластер як код

`k8s/cluster.yaml`: образ вузлів `rancher/k3s:v1.36.7-k3s1`, порт 8080 хоста веде на вбудований балансувальник.

```text
$ kubectl get nodes -o wide
NAME                    STATUS   ROLES           AGE   VERSION        INTERNAL-IP   EXTERNAL-IP   OS-IMAGE           KERNEL-VERSION                              CONTAINER-RUNTIME
k3d-wishlist-agent-0    Ready    <none>          22m   v1.36.7+k3s1   172.22.0.4    <none>        K3s v1.36.7+k3s1   6.18.33.2-microsoft-standard-WSL2 (amd64)   containerd://2.3.7-k3s1.36
k3d-wishlist-agent-1    Ready    <none>          22m   v1.36.7+k3s1   172.22.0.5    <none>        K3s v1.36.7+k3s1   6.18.33.2-microsoft-standard-WSL2 (amd64)   containerd://2.3.7-k3s1.36
k3d-wishlist-server-0   Ready    control-plane   22m   v1.36.7+k3s1   172.22.0.3    <none>        K3s v1.36.7+k3s1   6.18.33.2-microsoft-standard-WSL2 (amd64)   containerd://2.3.7-k3s1.36
```

Від початку видалення кластера (`down.ps1`, потім `up.ps1`) до відповіді `/health` і UI минуло **138 с**. Образи
застосунку, бази й кешу щоразу завантажуються у вузли заново; образи k3s і k3d уже були в Docker.

## 2. Дані в кластері

PostgreSQL 18.7 (та сама мажорна версія, що в Neon) — StatefulSet з PVC і headless Service. Redis — Deployment без
постійного диска (`--save "" --appendonly no`).

### Як Secret потрапляє в кластер

У репозиторії паролів немає. `up.ps1` генерує `DB_PASSWORD` і `SECRET_KEY` (по 32 випадкові байти) і створює Secret
`wishlist-secrets` командою `kubectl create secret generic`, якщо його ще немає. Значення не потрапляють ні у файли
репозиторію, ні в лог. Кластер зберігає Secret на диску server-вузла без шифрування (лише base64): хто має доступ до
кластера, той його прочитає. Разом з кластером зникають і паролі, і база, тому новий кластер отримує нові. У CI той
самий скрипт створює одноразові значення.

Наявний Secret скрипт не перезаписує. Щоб задати власні значення, спершу створіть кластер і namespace
(`k3d cluster create --config k8s/cluster.yaml`, `kubectl apply -f k8s/namespace.yaml`), потім Secret і запустіть
`up.ps1`.

### Дані переживають видалення пода

Рядки читаю напряму з бази, а не через API, щоб відповідь не прийшла з кешу Redis.

```text
$ kubectl -n wishlist exec postgres-0 -- psql -U wishlist -d wishlist -c "select id, title from wishlists order by id"
 id |       title
----+-------------------
  1 | Cluster demo
  2 | Persistence check

$ kubectl -n wishlist delete pod postgres-0
pod "postgres-0" deleted from wishlist namespace

$ kubectl -n wishlist exec postgres-0 -- psql -U wishlist -d wishlist -c "select id, title from wishlists order by id"
 id |       title
----+-------------------
  1 | Cluster demo
  2 | Persistence check
```

Новий под (інший UID) став готовим за 3 с на тому самому вузлі й підключив той самий том.

### Де фізично лежать дані

```text
$ kubectl get pv -o yaml        (суттєве)
name: pvc-92a89828-58a9-468b-85d4-eefc8cc79caa
claimRef: wishlist/data-postgres-0
storageClassName: local-path
persistentVolumeReclaimPolicy: Delete
local.path: /var/lib/rancher/k3s/storage/pvc-92a89828-58a9-468b-85d4-eefc8cc79caa_wishlist_data-postgres-0
nodeAffinity: kubernetes.io/hostname In [k3d-wishlist-agent-0]
```

StorageClass за замовчуванням — `local-path`: том є звичайною текою на диску одного вузла (всередині Docker-тому
контейнера цього вузла). У PV записана node affinity на цей вузол, тому под з базою може працювати тільки там. Якщо
вузол зникне, дані з ним не переїдуть: навіть після примусового видалення пода новий залишиться `Pending`. Перенести базу можна лише з копії
(`pg_dump` / відновлення) або з мережевим сховищем. `reclaimPolicy: Delete`: видалення PVC видаляє і дані.

### Що лишити в кластері, а що винести

У кластері: API та UI (без стану, перестворюються за секунди) і Redis (кеш, його втрата лише сповільнює запити).
PostgreSQL для справжнього застосунку я виніс би в керований сервіс, як у лабораторній 6: там є резервні копії,
відновлення на момент часу, реплікація і диск, не прив'язаний до одного вузла. Тут нічого з цього немає — одна копія
на одному диску. База в кластері виправдана для локальної розробки й перевірок у CI.

## 3. Застосунок у кластері

Маніфести застосовуються однією командою `kubectl apply -k k8s` (скрипт робить це по частинах, щоб спершу пройшли
міграції). Налаштування — ті самі змінні, що на PaaS: ConfigMap-и генерує `kustomization.yaml`, паролі в Secret.
Образи публічні, `imagePullSecret` не потрібен. Traefik віддає UI та API на власних адресах; усі маршрути UI
(`/login`, `/register`, `/wishlists`, `/wishlists/1`, `/my-wishlists`) після перезавантаження повертають 200.

### Проби API

| Проба | Запит | Що перевіряє | Наслідок невдачі |
|---|---|---|---|
| readiness | `GET /health` | чи може под обслуговувати запити: виконує запит у базу | под прибирають із Service |
| liveness | `GET /version` | чи живий процес: не торкається ні бази, ні Redis | контейнер перезапускають |

Якби liveness перевіряла базу і база зникла на хвилину, через 30 с перезапустилися б одразу всі копії API, і так по
колу: перезапуск базу не лагодить, а після її повернення поди ще чекали б у `CrashLoopBackOff`.

`timeoutSeconds: 5` у readiness потрібен через Redis: без нього `/health` відповідає трохи довше 1 с (ping Redis чекає
свій тайм-аут 1 с), і зі стандартною 1 с усі копії стали б неготовими через зниклий кеш.

### Спожиті ресурси, requests і limits

Виміряно `kubectl top pods --containers`. Навантаження: k6, 20 віртуальних користувачів, два прогони по 2 хв,
307–324 запити/с (читання списків, головна UI і близько 8 входів/с — хешування bcrypt і дає більшу частину CPU),
0 помилок.

| Контейнер | Спокій | Максимум під навантаженням | requests | limits |
|---|---|---|---|---|
| api (кожна з 2 копій) | 3m, 66Mi | 1900m, 73Mi | 200m, 80Mi | 2, 160Mi |
| ui | 1–8m, 11Mi | 25m, 12Mi | 10m, 16Mi | 100m, 64Mi |
| postgres | 5–6m, 28–40Mi | 102m, 52Mi | 100m, 64Mi | 500m, 256Mi |
| redis | 4m, 3Mi | 38m, 5Mi | 25m, 16Mi | 200m, 64Mi |
| migrate (`alembic`) | — | 1,25 с CPU, пік 77Mi | 100m, 96Mi | 1, 192Mi |

- requests пам'яті трохи вищі за виміряне, limits — приблизно вдвічі й більше: перевищення limit пам'яті вбиває
  контейнер.
- CPU `requests` — гарантована частка для звичайної роботи: postgres отримує стільки, скільки брав під навантаженням
  (100m), ui та redis — того ж порядку, що виміряне, API — 200m: у спокої він споживає одиниці m, а весь пік
  гарантувати двом копіям не варто.
- CPU `limits`: у ui, postgres і redis — у 4–5 разів вищі за виміряний пік, щоб контейнер не гальмували; в API —
  на рівні піку (2 ядра); міграції 1 ядра досить, бо вся вона займає 1,25 с CPU.
- postgres має запас, бо його пам'ять росте з даними (`shared_buffers` за замовчуванням 128 МБ).
- Пік міграції виміряно як `ru_maxrss` процесу `alembic upgrade head` на вже мігрованій базі: Job живе надто коротко
  для `kubectl top`.

```text
$ kubectl get pods,svc,ingress -n wishlist
NAME                                                             READY   STATUS      RESTARTS   AGE
pod/api-598455fbb4-bmv9x                                         1/1     Running     0          16m
pod/api-598455fbb4-mq6nt                                         1/1     Running     0          4m44s
pod/migrate-sha-a5e831b89145764fc48b87c65cbfeada07086790-n4zvc   0/1     Completed   0          4s
pod/postgres-0                                                   1/1     Running     0          2m49s
pod/redis-cdf88667b-vbnzg                                        1/1     Running     0          13m
pod/ui-7595f57bff-dltj2                                          1/1     Running     0          20m

NAME               TYPE        CLUSTER-IP     EXTERNAL-IP   PORT(S)    AGE
service/api        ClusterIP   10.43.135.68   <none>        8000/TCP   20m
service/postgres   ClusterIP   None           <none>        5432/TCP   21m
service/redis      ClusterIP   10.43.32.16    <none>        6379/TCP   21m
service/ui         ClusterIP   10.43.133.55   <none>        80/TCP     20m

NAME                                 CLASS     HOSTS                                       ADDRESS                            PORTS   AGE
ingress.networking.k8s.io/wishlist   traefik   wishlist.localhost,api.wishlist.localhost   172.22.0.3,172.22.0.4,172.22.0.5   80      20m
```

### UI в третьому середовищі

Знадобилися лише дві змінні: `API_BASE=http://api.wishlist.localhost:8080` для UI та
`ALLOWED_ORIGINS=http://wishlist.localhost:8080` для API. Образ той самий, що на PaaS, без перезбирання: під час
запуску контейнера адреса з `API_BASE` потрапляє у `/config.js`, який віддає nginx. `API_BASE` — адреса, якою користується браузер, а не ім'я Service. Це
підтверджує вибір з лабораторної 6: якби адреса вшивалась під час збирання, для кластера довелося б збирати окремий
образ і перевіряти не те, що йде в production.

## 4. Міграції

Порядок задає крок у `up.ps1`: спершу база й кеш, потім Job `migrate-sha-КОМІТ` (той самий образ API,
`alembic upgrade head`), скрипт чекає `Complete` і тільки тоді застосовує решту. Якщо Job впав, скрипт зупиняється, і
працюють старі копії API. Ім'я Job містить sha образу (`replacements` у `kustomization.yaml`), готовий Job
видаляється через добу (`ttlSecondsAfterFinished`).

Перевірено: тимчасово замінив команду Job на `alembic upgrade no-such-revision`, а тег API — на попередній, і
запустив `up.ps1`. Після 4 спроб (81 с) Job отримав `Failed`, скрипт зупинився з кодом 1
(`Can't locate revision identified by 'no-such-revision'`), обидві копії API й далі працювали на тому образі, що й
до запуску (`sha-a5e831b…`), без перезапусків; інший образ не викотився.

Одразу після перезапуску PostgreSQL перша спроба Job може впасти, бо DNS-ім'я `postgres` ще не оновилось; наступна
проходить (`backoffLimit: 3`).

**Свідомо прийнятий недолік:** порядок живе у скрипті, а не в кластері. Звичайний `kubectl apply -k k8s` повз скрипт
оновить API, не чекаючи міграцій. Також скрипт не викотить старіший образ після зміни схеми (старий `alembic` не знає
нової ревізії) — для цього є `kubectl rollout undo`, а міграції мають бути сумісними з попередньою версією коду.

## 5. Перевірка в конвеєрі

GitHub Actions не бачить локальний кластер, тому `.github/workflows/k8s.yml` на кожен pull request:

1. перевіряє маніфести (`kubeconform -strict`);
2. створює тимчасовий кластер k3d тим самим `up.ps1`, який чекає на rollout;
3. перевіряє через Ingress `/health` і сторінку `/login` UI.

Job `K8s check` — обов'язкова перевірка гілки `main` (ruleset «K8s check is required», без винятків), тож PR із
невдалим запуском злити не можна. Push у `main`, що змінює лише `k8s/`, `K8S.md` чи цей workflow, більше не запускає
release на PaaS.

Паролі тимчасового кластера генерує сам `up.ps1`, у лог вони не потрапляють.

Запуски в [PR 6](https://github.com/w1xes/withlist-api/pull/6):

- [успішний](https://github.com/w1xes/withlist-api/actions/runs/48106547858): 14 ресурсів валідні, розгортання за
  97 с, `/health` — 200, сторінка `/login` віддана;
- [невдалий](https://github.com/w1xes/withlist-api/actions/runs/48107362185): навмисно зламаний маніфест (readiness
  API на неіснуючий `/healthz`). `kubeconform` такого не бачить, але rollout API не завершився за 300 с, перевірка
  впала, і злиття було заблоковане.

## 6. Експлуатаційні перевірки

Під час кожної в окремому терміналі (Git Bash) ішов цикл запитів:

```bash
while true; do curl -s -o /dev/null --max-time 10 -w "%{http_code}\n" http://api.wishlist.localhost:8080/health; sleep 0.1; done | tee codes.txt
```

```bash
sort codes.txt | uniq -c
```

На Windows виходить близько 3 запитів/с (без кешу — близько 1), а `/health` — легкий запит: нуль невдалих тут не означає нуль під великим
навантаженням.

| Перевірка | Запитів | Невдалих |
|---|---|---|
| Оновлення | 143 | 0 |
| Відкат | 114 | 0 |
| Видалення пода API | 97 | 0 |
| Без кешу | 157 | 0 |
| Замалий limit пам'яті | 323 | 0 |
| Зупинка вузла з PostgreSQL | 1140 | 965 (960 × 503, 5 × без відповіді) |

### Оновлення

Кластер працював на `sha-6c89c2f…`; повернув у `kustomization.yaml` `sha-a5e831b…` і запустив `up.ps1` (міграція,
потім rolling update, 23 с). Стратегія: `maxSurge: 1`, `maxUnavailable: 0`.

Невдалих запитів немає, бо стару копію зупиняють лише після готовності нової, а перед `SIGTERM` под ще 5 с обслуговує
запити (`preStop`), поки Traefik прибирає його зі списку; далі uvicorn дає поточним запитам 7 с.

### Відкат

```powershell
kubectl -n wishlist rollout undo deployment/api
```

Через 13 с обидві копії знову працювали на `sha-6c89c2f368f4c62f92fa0beec4fb3547eb6410e3` (`/version` це підтверджує).
Тепер репозиторій не відповідає кластеру: у `kustomization.yaml` і далі `sha-a5e831b…`, і це видно:

```text
$ kubectl diff -k k8s
-        image: ghcr.io/w1xes/withlist-api:sha-6c89c2f368f4c62f92fa0beec4fb3547eb6410e3
+        image: ghcr.io/w1xes/withlist-api:sha-a5e831b89145764fc48b87c65cbfeada07086790
```

Наступний `up.ps1` мовчки повернув би версію, від якої відкотилися. Виправлення: комітом повернути старий `newTag`
(`git revert`) і застосувати маніфести з репозиторію.

### Видалення пода

`kubectl -n wishlist delete pod <одна копія api>`: Deployment створив заміну, за 6 с знову було дві готові копії.
Увесь час запити приймала друга.

### Без кешу

```powershell
kubectl -n wishlist scale deployment/redis --replicas=0
```

За 2 хвилини: обидві копії API лишилися `Ready`, перезапусків 0. `/health` відповідав 200 з `"redis": "unhealthy"`
приблизно за 1,2 с, `GET /wishlists` — 200. Потім `--replicas=1`, і кеш знову `healthy`.

### Нестача пам'яті

```powershell
kubectl -n wishlist set resources deployment/api -c api --requests=memory=40Mi --limits=memory=40Mi
```

API споживає близько 66Mi. Новий под отримав `OOMKilled` (код 137) і перейшов у `CrashLoopBackOff` (4 перезапуски за
90 с). Rolling update зупинився: з `maxUnavailable: 0` дві старі копії працювали далі, тому запити не падали.
Повернув як було командою `kubectl apply -k k8s`.

### Втрата вузла

```powershell
docker stop k3d-wishlist-agent-0
```

На вузлі були `postgres-0`, одна копія API, CoreDNS і metrics-server; Traefik, UI та друга копія API — на інших.
Вузол стояв 7 хв 40 с.

| Час після зупинки | Що сталося |
|---|---|
| 0–50 с | кластер ще вважає вузол живим. Копія API на сервері стала неготовою (немає бази), у Service лишився тільки под на мертвому вузлі: запити висіли до тайм-ауту |
| близько 50 с | вузол `NotReady`, його поди прибрано із Service: Traefik одразу відповідає 503 `no available server` |
| близько 6 хв | `TaintManagerEviction`: копія API на мертвому вузлі стала `Terminating`, замість неї створено нову на `agent-1` (неготова, бо бази немає). Так само переїхали CoreDNS і metrics-server. `postgres-0` — `Terminating`, заміни немає |
| `docker start`, ще близько 11 с | `postgres-0` знову працює на тому самому вузлі з тими самими даними, `/health` — 200, обидві копії API готові |

Чому так:

- Кожен под має стандартні toleration `node.kubernetes.io/not-ready` та `unreachable` з `tolerationSeconds: 300`:
  після позначки `NotReady` Kubernetes чекає ще 5 хвилин і лише тоді виселяє поди.
- Deployment одразу створює заміну виселеному поду. StatefulSet не створює другий `postgres-0`, доки не підтверджено,
  що перший зупинений (вузол недоступний, підтвердити нікому): два екземпляри на одних даних гірші за простій. Навіть
  після примусового видалення новий под не запустився б деінде, бо том прив'язаний до цього вузла.
- Копії API на живих вузлах не перезапускались (0 рестартів): liveness не перевіряє базу.
- UI віддавався (200 під час перевірки через 7,5 хв: його под і Traefik були на інших вузлах). Якби на зупиненому вузлі був Traefik (він один), зникли б і UI, і API.

API був недоступний увесь час, поки стояв вузол (близько 8 хв): кількість копій API не рятує, коли база одна й
прив'язана до вузла.

```powershell
docker start k3d-wishlist-agent-0
```
