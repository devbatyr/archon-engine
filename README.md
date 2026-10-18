# Archon Engine

Backend-сервис, который по текстовому запросу и Markdown-документу (`research.md`) строит архитектурную модель системы и 5 стандартных диаграмм Mermaid (код `.mmd` + PNG), с версиями и правками на естественном языке.

LLM работает только на этапе понимания текста: она извлекает модель (`entities`) и превращает инструкции правки в патч к этой модели. Диаграммы строятся из модели детерминированным кодом, поэтому имена совпадают во всех 5 схемах, а узлов, которых нет в модели, не бывает.

Статус: фазы 0–7 из `ROADMAP.md` выполнены; фаза 8 — Telegram-бот (сервис `bot`, см. раздел «Telegram-бот»). Правила для исполнителя — `CLAUDE.md`.

---

## Архитектура

```mermaid
flowchart TB
    subgraph Clients ["Клиенты"]
        CLI["CLI (compose profile tools)"]
        REST["REST / Swagger :8088/docs"]
        TG["Telegram-бот (X-Archon-Owner, Bearer-токен)"]
    end

    subgraph Stack ["docker compose"]
        subgraph API ["api (FastAPI, :8000 → 127.0.0.1:8088)"]
            Queue["JobQueue: одна очередь, один воркер"]
            Events["EventLog: события, callback"]
            Engine["Engine: пайплайн, версии, refine"]
            Extract["extract: 5 стадий извлечения"]
            Check["entities_check: валидация и починка кодом"]
            Render["render/: Entities → Mermaid (без LLM)"]
            Patch["patch: применение патча entities"]
            Store["ProjectStore: файлы в ./data"]
        end
        subgraph RendererSvc ["renderer (:8081)"]
            MMDC["HTTP-обёртка над mermaid-cli (mmdc)"]
        end
        Data[("./data:/data")]
    end

    Ollama["Ollama gemma4:12b (192.168.1.20:11434)"]

    CLI --> Queue
    REST --> Queue
    TG --> Queue
    Queue --> Engine
    Engine --> Events
    Engine --> Extract --> Ollama
    Engine --> Patch --> Ollama
    Extract --> Check
    Patch --> Check
    Engine --> Render
    Engine -->|POST /render| MMDC
    Store --> Data
    MMDC --> Data
```

- **api** — FastAPI и вся логика (`api/app`). Ходит в Ollama по HTTP: `think=false`, `temperature=0.1`, ответ ограничен JSON-схемой (`format`). Параллельных вызовов LLM нет: семафор `OLLAMA_CONCURRENCY=1`, потому что GPU общая.
- **renderer** — сайдкар на базе `minlag/mermaid-cli`. Компилирует `.mmd` в PNG (не шире 2400 и не выше 4800 px) и SVG. С api общается только через общий том `./data` и `POST /render {"input","output"}` с относительными путями. Доступа к docker.sock нет.
- **Ollama** работает на отдельной машине (RTX 3060 12 GB, GPU делится с другими моделями).

---

## Как строится схема

### 1. Извлечение entities (LLM, 5 стадий) — `extract.py`

Документ, который помещается в `MAX_RESEARCH_CHARS` (20 000 символов), обрабатывается целиком: один чанк, пять вызовов LLM. Более длинный не обрезается, а режется на чанки по markdown-заголовкам (`chunking.py`): секции упаковываются подряд в чанки не длиннее лимита, слишком длинная секция делится по абзацам, строкам и, в крайнем случае, символам; ничего не теряется.
- Стадия 1 (`extract_system`) читает **все** чанки, затем код сливает результаты: акторы, внешние системы и компоненты дедуплицируются по нормализованному имени (регистр, пробелы и знаки не важны; побеждает первый чанк, пустые поля дополняются из следующих, более конкретный `kind` вытесняет умолчание `service`).
- Стадии 2–5 получают объединённый список имён и читают только **релевантные** чанки (не больше 5): для связей — те, где встречаются минимум два известных имени; для данных, сценариев и развёртывания — те, где больше всего соответствующих ключевых слов (таблицы/поля, шаги/сценарии, контейнеры/сети/образы). Если ничего не подошло, берётся первый чанк. Результаты чанков сливаются кодом (связи — `deduplicate_relations`, таблицы и контейнеры — по имени с объединением полей и сетей).
- Если один чанк не разобрался, остальные сохраняются, в проект пишется warning `… skipped chunk i/n …`. Предупреждения «shortened» больше нет.
- Цена: на документе в N чанков стадия 1 делает N вызовов, остальные — до 5 каждая. На `long_document` (86 тыс. символов) прогон занимает около 5 минут против 2 минут при обрезке.

| Стадия | Что извлекает | Ограничения схемы |
|---|---|---|
| `extract_system` | имя системы, акторы, внешние системы, компоненты с `kind` и `tech` | — |
| `extract_relations` | связи (`source → target`, протокол, `is_async`, `interaction`) | концы — только из известных имён (enum) |
| `extract_data` | таблицы, поля (`PK/FK/UK`, `references`), FK-связи | — |
| `extract_scenarios` | сквозные сценарии (шаги `sync/async/reply`) | участники — только известные имена |
| `extract_deployment` | хосты, сети, тома, контейнеры | `component` — только известные компоненты |

Каждой стадии передаётся язык документа, определённый кодом (доля кириллицы): у русского документа `description` и `message` пишутся по-русски, имена и технологии не переводятся.

### 2. Нормализация и валидация кодом — `entities_check.py`

- Приводит имена компонентов и контейнеров к тексту документа (без выдуманных суффиксов `Cluster`/`Service`; сравнение без учёта регистра и разделителей `- _ пробел`).
- Нормализует `kind` по технологии (PostgreSQL → database, RabbitMQ → broker…).
- Выравнивает направления:
  - async-связи: producer → broker → consumer;
  - FK-связи: родитель → дочерняя таблица, `N:1` разворачивается в `1:N`.
- Удаляет дубликаты связей.
- `validate_entities` проверяет висячие ссылки, пустые обязательные разделы и т. п. При ошибках перезапускается только упавшая стадия (каскадно — только если поменялись имена), до `MAX_REPAIR_ATTEMPTS` раз.

Результат — `entities.json`, единственный источник правды для всех диаграмм.

### 3. Генерация диаграмм (код, без LLM) — `render/`

Один общий `id_map` на весь `Entities`: стабильные ASCII-id с транслитерацией, суффиксом при коллизиях (`Order Service` / `Order-Service` — разные узлы) и без зарезервированных слов Mermaid. Подписи экранируются (`"`, `;`, `#`, `<`, `>`).

| Диаграмма | Mermaid | Как строится |
|---|---|---|
| `system_context` | `flowchart LR` | акторы → один узел системы → внешние системы; внутренние компоненты схлопнуты в систему; протокол на стрелке, async пунктиром |
| `container_services` | `flowchart TB` | subgraph по слоям из `kind` (Ingress / Services / Workers / Messaging / Data) + «Внешние системы»; БД `[( )]`, брокер `[[ ]]`; все связи; подпись ребра — первый протокол, а при ≤ 8 связях ещё первая фраза описания (≤ 24 символа, обрезка по слову и «…»), без `interaction` |
| `data_flow_sequence` | `sequenceDiagram` | самый длинный сценарий; `actor` для акторов; `sync ->>`, `reply -->>`, `async -)` |
| `data_model_erd` | `erDiagram` | таблицы `UPPER_SNAKE_CASE`, нормализованные типы, `PK/FK/UK`, кардинальность из FK-связей |
| `deployment_runtime` | `flowchart TB` | хост → subgraph на каждую сеть → контейнеры (имя, образ, порты, env-имена); вторичная сеть — пунктирное ребро «в сети»; тома — цилиндры с рёбрами `mount <path>` |

Код проходит `sanitize.clean/validate` и рендер в mmdc. Если нужного раздела нет (например, таблиц), диаграмма получает `failed` с понятной ошибкой вместо выдуманной схемы. Если упал сам генератор, включается старый LLM-путь с циклом починки по ошибке mmdc. Такая версия помечается `source: "llm_fallback"`, а в проект пишется warning `diagram:<type>: …`. Полная генерация 5 диаграмм после извлечения занимает секунды.

### 4. Правки

- **Refine проекта** (`POST /projects/{id}/refine`, основной режим; асинхронный, см. «Контракт для бота»):
  - LLM получает текущие entities и инструкцию и возвращает патч `EntitiesPatch`: операции `add | update | remove | rename` над `components`, `relations`, `actors`, `external_systems`, `data_entities`, `data_relations`, `scenarios`, `containers`, `hosts`, `networks`, `volumes`, `system_name`;
  - код применяет патч с каскадом: rename компонента/актора/внешней системы обновляет связи, шаги сценариев и контейнеры; rename таблицы обновляет FK-ссылки и FK-связи;
  - затем нормализация и валидация, при ошибках — цикл починки патча;
  - сохраняется новая версия entities, перерисовываются **только затронутые** диаграммы (например, новая таблица → только ERD, смена сети → только deployment).
- **Ручная правка одной диаграммы** (`POST /projects/{id}/diagrams/{type}/refine`):
  - LLM правит Mermaid-код напрямую; версия получает `kind: "manual"`, диаграмма — `detached: true`;
  - refine проекта и revert entities такую диаграмму не трогают, пока не вызван `POST …/reattach`: он перегенерирует её из текущих entities.
- **Откаты:** `POST /projects/{id}/diagrams/{type}/revert` (одна диаграмма) и `POST /projects/{id}/entities/revert` (новая версия entities = копия старой, перерисовка всех неотсоединённых диаграмм).

Версии диаграмм связаны с версией entities полем `entities_version`.

---

## Быстрый старт

Нужны Docker 24+, Compose v2 и Ollama с моделью `gemma4:12b`.

```bash
cp .env.example .env            # при необходимости поправить OLLAMA_URL
docker compose up -d --build renderer api
curl -s http://127.0.0.1:8088/health
# {"status":"ok","ollama":{"ok":true,...},"renderer":{"ok":true,...}}
```

Swagger: `http://127.0.0.1:8088/docs`. После изменений кода api нужно пересобрать и перезапустить: `docker compose up -d --build api`.

### CLI

CLI работает внутри контейнера и обращается к `http://api:8000`:

```bash
alias archon='docker compose --profile tools run --rm cli'

archon health
archon list
archon create --prompt "Архитектура интернет-магазина" --research /samples/research.md --name "Лавка"   # ждёт готовности; --no-wait
archon status <id> [--wait]
archon entities <id>
archon show <id> container_services          # Mermaid-код
archon history <id> container_services
archon refine <id> container_services "Добавь ClickHouse для логов"   # ручная правка → detached
archon refine-project <id> "Замени RabbitMQ на Kafka"   # refine entities всего проекта (ждёт результата)
archon entities-history <id>
archon entities-revert <id> 1
archon reattach <id> container_services
archon jobs <id>                  # job'ы проекта, позиция в очереди
archon job <job_id>
archon events <id> [--after N]
archon revert <id> container_services 1
archon regenerate <id> [--types data_model_erd ...] [--reextract]
archon fetch <id> [--out /out] [--type T] [--version N] [--svg]   # .mmd/.png(/.svg) в ./out
archon delete <id>
```

`/samples` смонтирован из `./samples`, `/out` — из `./out`. CLI читает `ARCHON_API_TOKEN` (заголовок `Authorization: Bearer`) и `ARCHON_OWNER` (заголовок `X-Archon-Owner`) из окружения. Долгие команды (`refine-project`, `entities-revert`, `refine`) вызывают API с `?wait=true`.

---

## REST API

| Метод | Эндпоинт | Описание |
|---|---|---|
| `GET` | `/health` | доступность Ollama и renderer |
| `POST` | `/projects` | создать проект (`prompt`, `research_md`, `name?`, `callback_url?`), поставить генерацию в очередь → 202 (тело проекта + `job_id`) |
| `POST` | `/projects/upload` | то же через `multipart/form-data` (файл `research`, поле `callback_url?`) |
| `GET` | `/projects` | список проектов |
| `GET` | `/projects/{id}` | проект: статус, диаграммы, warnings, метрики LLM-вызовов, история entities |
| `DELETE` | `/projects/{id}` | удалить проект |
| `POST` | `/projects/{id}/generate` | перегенерация (`types?`, `reextract?`, `callback_url?`) → 202 (проект + `job_id`) |
| `GET` | `/projects/{id}/entities[?version=N]` | текущие или указанной версии entities |
| `GET` | `/projects/{id}/entities/history` | версии entities (`instruction`, `parent_version`, `affected_diagrams`) |
| `POST` | `/projects/{id}/refine` | refine проекта `{"instruction", "callback_url?"}` → **202 `{job_id, …}`**; `?wait=true` — старый синхронный ответ |
| `POST` | `/projects/{id}/entities/revert` | `{"version": N}` → **202 `{job_id, …}`**; `?wait=true` — старый ответ |
| `GET` | `/jobs/{job_id}` | job: `status` (`queued/running/done/failed`), `position`, `result`, `error` |
| `GET` | `/projects/{id}/jobs` | job'ы проекта, новые первыми |
| `GET` | `/projects/{id}/events?after=N&limit=` | события проекта: `{events:[{n,ts,type,job_id,data}], last}` |
| `GET` | `/projects/{id}/diagrams/{type}` | состояние диаграммы и текущий код |
| `GET` | `/projects/{id}/diagrams/{type}/history` | версии диаграммы (`kind`, `source`, `entities_version`, `attempts`) |
| `GET` | `/projects/{id}/diagrams/{type}/mmd[?version=N]` | код Mermaid |
| `GET` | `/projects/{id}/diagrams/{type}/png[?version=N]` | PNG в естественном размере схемы; лимит: не шире 2400 и не выше 4800 px |
| `GET` | `/projects/{id}/diagrams/{type}/svg[?version=N]` | SVG; рендерится при первом запросе и кэшируется рядом с `.mmd` |
| `POST` | `/projects/{id}/diagrams/{type}/refine` | ручная правка диаграммы `{"instruction", "callback_url?"}` → `detached`; **202 `{job_id, …}`**, `?wait=true` — старый ответ |
| `POST` | `/projects/{id}/diagrams/{type}/revert` | `{"version": N}`; синхронный (копия файла, без LLM), при активном job'е проекта — `409` |
| `POST` | `/projects/{id}/diagrams/{type}/reattach` | снять `detached` и перегенерировать из entities; через очередь (при сбое генератора возможен вызов LLM): **202 `{job_id, …}`**, `?wait=true` — старое тело `{status, state}` |

`{type}`: `system_context`, `container_services`, `data_flow_sequence`, `data_model_erd`, `deployment_runtime`.

Статусы проекта: `created → extracting → generating → ready | partial | failed`. Статусы диаграммы: `pending | running | ready | failed`, при `failed` заполнены `last_error` и `last_attempt_mmd`.

Ошибки:
- `401` — нет или неверный `Authorization: Bearer` (если задан `ARCHON_API_TOKEN`); `/health` без токена;
- `404` — нет проекта, чужой проект (по `X-Archon-Owner`), нет job'а или версии;
- `409` — у проекта уже есть активный job, диаграмма занята или нет такой версии;
- `422` — ошибка валидации, сборки или движка;
- `429` — у владельца уже `MAX_JOBS_PER_OWNER` активных job'ов (заголовок `Retry-After`);
- `502` — ошибка LLM или renderer;
- `503` — `/health`, если Ollama или renderer недоступны.

> **Изменение контракта (фаза 4.4, дополнено ревью 4.3).** `POST /projects/{id}/refine`, `POST /projects/{id}/entities/revert`, `POST /projects/{id}/diagrams/{type}/refine` и `POST /projects/{id}/diagrams/{type}/reattach` больше не возвращают результат сразу: они отвечают `202 {job_id, status, position, …}`. Прежнее синхронное поведение и прежнее тело ответа — с `?wait=true` (ошибки при этом отображаются в те же HTTP-коды, что раньше). `POST /projects` и `POST /projects/{id}/generate` по-прежнему отвечают 202 с телом проекта, к которому добавлено поле `job_id`.

---

## Контракт для бота (Telegram)

**Заголовки.** `Authorization: Bearer $ARCHON_API_TOKEN` на каждый запрос, кроме `/health`; `X-Archon-Owner: tg:<chat_id>` — владелец (`^[A-Za-z0-9:_.-]{1,64}$`). С этим заголовком видны только проекты владельца, чужой проект и его job'ы — `404`. Без заголовка — режим администратора/CLI: видны все проекты, лимита на число job'ов нет. Проекты, созданные без владельца (в том числе до фазы 4), видны только администратору.

**Очередь.** Все долгие операции (`generate`, `refine_project`, `refine_diagram`, `revert_entities`, `reattach`) идут через одну очередь с одним воркером: на общей GPU одновременно работает один job. У проекта не больше одного активного (`queued`/`running`) job'а, иначе `409`; у владельца — не больше `MAX_JOBS_PER_OWNER` (по умолчанию 2), иначе `429`. `position` в job'е: `0` — выполняется, `1` — следующий на старт, `null` — завершён.

**Типовая последовательность:**

1. `POST /projects` `{prompt, research_md, callback_url?}` → `202`, в теле `id` проекта и `job_id`.
2. Ждать готовности: либо поллить `GET /projects/{id}/events?after=<last>` (с `last` из прошлого ответа, начиная с `0`), либо `GET /jobs/{job_id}` до `done`/`failed`, либо принимать вебхук.
3. Забрать результат: `GET /projects/{id}` (статусы диаграмм), `GET …/diagrams/{type}/png` (бот шлёт как *document*, а не *photo*, иначе Telegram пережмёт картинку), `…/svg`, `…/mmd`.
4. Правка: `POST /projects/{id}/refine` `{instruction}` → `202 {job_id}`; по `done` в `result` — `changed`, `summary`, `affected_diagrams`, `rendered_diagrams`, `unrendered_diagrams` (диаграммы, которые не перерисованы: `detached` или ошибка). После — снова забрать PNG затронутых диаграмм.
5. Откат: `POST /projects/{id}/entities/revert` `{version}` → `202 {job_id}`; список версий — `GET /projects/{id}/entities/history`.

**События** (`GET /projects/{id}/events?after=n`, постоянный журнал `events.jsonl`; номера `n` идут подряд с 1):

| `type` | `data` |
|---|---|
| `stage_started` / `stage_done` | `stage`: `extract_system`, `extract_relations`, `extract_data`, `extract_scenarios`, `extract_deployment`, `localize_labels`, `patch`, `render`, `refine` |
| `diagram_ready` | `diagram`, `version`, `kind`, `entities_version` |
| `diagram_failed` | `diagram`, `error` |
| `job_done` | `kind`, `status` (`done`/`failed`), `error` |

У каждого события есть `job_id` (или `null` для ручного revert диаграммы, который идёт вне очереди). Последнее событие job'а — всегда `job_done`.

**Вебхук.** `callback_url` (только `http://` или `https://`) можно передать в теле любого запроса, создающего job. На него `POST`ом уходит каждое событие этого job'а по порядку: `{"project_id", "job_id", "event": {...}}`. Ответ с кодом < 300 считается доставкой; иначе 3 попытки с паузами 1 и 2 с, после чего событие пропускается. Вебхук никогда не влияет на пайплайн; надёжный канал — поллинг событий. Доставка не переживает рестарт сервиса, для пропущенного достаточно запросить события с `after`.

**Рестарт сервиса.** Job'ы хранятся в `projects/<id>/jobs/<job_id>.json`. После рестарта `queued` возвращаются в очередь в прежнем порядке, `running` становятся `failed` с ошибкой `interrupted by service restart…` и событием `job_done`; повторить операцию нужно клиенту.

**Ошибки job'а.** `status: failed` и текст в `error` (например, `Failed to apply project refinement: could not produce valid patch`, `entities version N not found`). Прежний результат проекта при этом не меняется.

---

## Telegram-бот

Инструкция для пользователя и правила составления документа — [`docs/BOT_GUIDE.md`](docs/BOT_GUIDE.md).

Бот (`bot/`, сервис `bot`, profile `bot`) принимает документ, создаёт проект и присылает 5 схем PNG; правки, откаты и история — командами в чате. Бот ходит в API по сети compose (`http://api:8000`), порта наружу не открывает; Telegram — long polling, вебхука нет. Событий job'ов бот ждёт поллингом `GET /projects/{id}/events`.

**Запуск**

1. В `.env` задать `TELEGRAM_BOT_TOKEN` (от @BotFather) и `TELEGRAM_ALLOWED_CHATS` (chat id через запятую; пусто — бот отвечает всем «Доступ закрыт, ваш chat_id: N», чтобы администратор мог добавить себя).
2. `ARCHON_API_TOKEN` — тот же, что у API.
3. `docker compose --profile bot up -d --build bot`; проверка: `docker compose logs bot` (строка `polling started`).
4. Тесты бота: `docker compose --profile tools run --rm bot-tests`.

**Команды**

| Что прислать | Действие |
|---|---|
| документ `.md` / `.txt` до 1 МБ (подпись — описание задачи) | новый проект; прогресс по стадиям; 5 PNG документами |
| `/status` | статус проекта, статусы диаграмм, активная задача с позицией |
| `/refine <текст>` или любой текст без `/` | правка проекта; присылает итог, перерисованные PNG и список неперерисованных |
| `/history` | последние 10 версий модели |
| `/revert <номер>` | откат модели к версии (как правка) |
| `/projects` | последние 10 проектов владельца, текущий отмечен `•` |
| `/use <id>` | выбрать текущий проект |

**Ограничения.** «Текущий проект» хранится в памяти процесса: после перезапуска бота текущим снова становится самый новый проект владельца. Владелец проекта — `tg:<chat_id>`, чужие проекты недоступны. Файлы состояния и база у бота нет.

---

## Хранилище (`./data`)

```
data/projects/<id>/
├── project.json          # статус, диаграммы и их версии, warnings, метрики, entities_versions
├── research.md
├── entities.json         # копия текущей версии entities
├── entities/v0001.json   # все версии entities
├── jobs/<job_id>.json    # job'ы очереди (статус, параметры, результат, ошибка)
├── events.jsonl          # журнал событий проекта
└── diagrams/<type>/v0001.mmd, v0001.png, v0001.svg (по запросу), ...
```

`data/test_tmp/` — ручная песочница (скрипты ревью рендера и т. п.), код сервиса её не читает, в git не попадает; можно очистить.

Запись атомарная (временный файл + `os.replace`), у каждой диаграммы свой asyncio-lock. При старте `recover()` переводит прерванные `running/pending` в `ready`/`failed`, а очередь возвращает `queued` job'ы в работу. Старые проекты без `entities/` читаются: версия 1 = `entities.json`.

---

## Тесты и оценка качества

```bash
docker compose build
docker compose --profile tools run --rm tests                 # все тесты (265), включая render-тесты через настоящий mmdc
docker compose --profile tools run --rm tests pytest -m render  # только интеграция с renderer
```

| Файл | Что покрывает |
|---|---|
| `test_render.py` | генераторы, коллизии id, спецсимволы, рендер всех диаграмм из `evals/results/baseline_v3.json` через mmdc, проверка «нет узлов вне entities» |
| `test_refine.py` | применение патча, каскады, карта затронутых диаграмм, невалидный патч, detached/reattach, revert entities |
| `test_engine.py` | жизненный цикл проекта, fallback, версии, recovery, владельцы, токен, SVG |
| `test_jobs.py` | очередь (порядок, позиции, лимит 429), async refine, события, callback (мок httpx), восстановление после рестарта |
| `test_cli.py` | команды CLI против приложения с фейками |
| `test_extract.py`, `test_extraction_models.py`, `test_entities_check.py` | стадии извлечения, схемы, нормализация и валидатор |
| `test_eval.py`, `test_sanitize.py` | метрики eval, очистка Mermaid |

Ollama и renderer в unit-тестах заменены фейками (`conftest.py`).

### Eval извлечения на настоящей Ollama

```bash
docker compose --profile tools run --rm eval [--case lavka] [--repeat 3] [--output /srv/evals/results/x.json]
OLLAMA_MODEL=qwen3.5:9b docker compose --profile tools run --rm eval --case lavka   # другая модель
```

- **Кейсы** (`evals/cases/<name>/{prompt.txt,research.md,expected.json}`): `lavka`, `iot_streaming`, `saas_multitenant`, `monolith_db`, длинные `long_document` (86k символов) и `long_logistics` (27k, синтетический, см. `evals/cases/long_logistics/NOTES.md`) и held-out `hr_booking`, `media_streaming`.
- **Метрики:** recall/precision по акторам, внешним системам, компонентам и их `kind`, связям (направленным и без направления), таблицам, FK-связям, контейнерам, плюс `label_language_match`.
- **Baseline** — `evals/results/baseline_v6.json` (все кейсы; длинные ×3, короткие ×1) и `evals/results/baseline_v7_long.json` (длинные кейсы после фильтра связей, ×3); предыдущие — `baseline_v5.json`, `baseline_v4.json`, `baseline_v3.json`. Описание и сравнение — в `evals/BASELINE.md` (§6 регрессия 2.6, §7 чанкование, §8 дубли между чанками, §9 фильтр связей). Длинные `long_document` / `long_logistics` по v7: связи R 0.81 / 0.97, P 0.82 / 0.91; компоненты R 1.00 / 1.00; контейнеры P 0.95 / 0.92. Короткий кейс занимает примерно 60–95 с, `long_document` около 5 минут.

`api/tests/verify_phase3_live.py` — ручная живая проверка refine проекта на gemma (не входит в pytest), результат в `evals/results/phase3b_live_verification.json` (по умолчанию, переопределяется `VERIFY_OUT`).

---

## Переменные окружения

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `OLLAMA_URL` | `http://192.168.1.20:11434` | адрес Ollama |
| `OLLAMA_MODEL` | `gemma4:12b` | модель (выбрана по сравнению с `qwen3.5:9b` и `qwen3:14b`) |
| `OLLAMA_TIMEOUT` | `600` | таймаут вызова, с |
| `OLLAMA_NUM_CTX` | `16384` | контекстное окно; Ollama молча обрезает промпт сверх него |
| `OLLAMA_NUM_PREDICT` | `4096` | лимит ответа, токенов |
| `OLLAMA_CONCURRENCY` | `1` | параллельных вызовов LLM |
| `ARCHON_API_TOKEN` | пусто | Bearer-токен API; пусто — авторизация выключена. CLI читает тот же env |
| `ARCHON_OWNER` | пусто | только для CLI: заголовок `X-Archon-Owner` |
| `MAX_JOBS_PER_OWNER` | `2` | активных job'ов на владельца (с заголовком `X-Archon-Owner`) |
| `TELEGRAM_BOT_TOKEN` | пусто | токен бота от @BotFather (сервис `bot`, profile `bot`); без него бот не стартует |
| `TELEGRAM_ALLOWED_CHATS` | пусто | chat id через запятую, кому разрешено пользоваться ботом; пусто — доступ закрыт всем |
| `BOT_POLL_INTERVAL` | `3` | как часто бот опрашивает события job'а, с |
| `BOT_JOB_TIMEOUT` | `1800` | сколько бот ждёт job, с, прежде чем предложить `/status` |
| `ARCHON_URL` | `http://api:8000` | адрес API для бота (внутри compose-сети) |
| `MAX_PNG_WIDTH` / `MAX_PNG_HEIGHT` | `2400` / `4800` | предел размера PNG (сервис `renderer`), px |
| `MAX_RESEARCH_CHARS` | `20000` | размер чанка: документ не длиннее идёт одним вызовом на стадию, длиннее — делится на чанки |
| `MAX_REPAIR_ATTEMPTS` | `2` | попыток починки (стадии извлечения, патч, LLM-fallback) |
| `RENDERER_URL` / `RENDERER_TIMEOUT` | `http://renderer:8081` / `120` | сайдкар mmdc |
| `DATA_DIR` | `/data` | каталог данных в контейнере |
| `API_PORT` | `8088` | порт на хосте (только 127.0.0.1) |
| `UID` / `GID` | `1000` | пользователь контейнеров (права на `./data`) |

---

## Структура репозитория

```
api/app/
  main.py            FastAPI-эндпоинты и обработчики ошибок
  pipeline.py        Engine: генерация, refine проекта и диаграмм, версии, recovery
  extract.py         5 стадий извлечения (по чанкам для длинных документов)
  chunking.py        разбиение по заголовкам, выбор релевантных чанков, слияние результатов
  extraction_models.py  схемы ответов стадий
  entities_check.py  нормализация и валидатор entities
  patch.py           применение EntitiesPatch, каскады, карта «раздел → диаграммы»
  render/            детерминированные генераторы 5 диаграмм + utils (id_map, экранирование)
  prompts.py         промпты стадий, refine и LLM-fallback, определение языка
  sanitize.py        извлечение JSON, очистка и проверка Mermaid
  llm.py             клиент Ollama с метриками вызовов
  renderer_client.py клиент сайдкара
  jobs.py            очередь job'ов, воркер, восстановление после рестарта
  events.py          журнал событий проекта и доставка callback
  storage.py         файловое хранилище проектов, версий и job'ов
  models.py          Pydantic-модели (Entities, Project, версии, патч)
  eval.py            eval извлечения
  cli.py             CLI
api/tests/           pytest
renderer/            server.js + Dockerfile сайдкара mmdc
evals/               кейсы, результаты, BASELINE.md; render_review/ — замер читаемости схем
samples/research.md  пример документа для CLI
ROADMAP.md           план: фазы 6–9 и журнал текущей фазы
CLAUDE.md            правила для исполнителя (тесты, eval, коммиты, отчёты)
docs/HANDOFF.md      стартовые промты для исполнителя по фазам
```
