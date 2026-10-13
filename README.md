# Archon Engine

Backend-сервис, который по текстовому запросу и Markdown-документу (`research.md`) строит архитектурную модель системы и 5 стандартных диаграмм Mermaid (код `.mmd` + PNG), с версиями и правками на естественном языке.

LLM работает только на этапе понимания текста: она извлекает модель (`entities`) и превращает инструкции правки в патч к этой модели. Диаграммы строятся из модели детерминированным кодом, поэтому имена совпадают во всех 5 схемах, а узлов, которых нет в модели, не бывает.

Статус: фазы 0–3 из `ROADMAP.md` выполнены. До подключения к Telegram осталась фаза 4 (владельцы, токен, очередь, события).

---

## Архитектура

```mermaid
flowchart TB
    subgraph Clients ["Клиенты"]
        CLI["CLI (compose profile tools)"]
        REST["REST / Swagger :8088/docs"]
        TG["Telegram-бот (фаза 4, ещё нет)"]
    end

    subgraph Stack ["docker compose"]
        subgraph API ["api (FastAPI, :8000 → 127.0.0.1:8088)"]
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

    CLI --> Engine
    REST --> Engine
    TG -.-> Engine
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
- **renderer** — сайдкар на базе `minlag/mermaid-cli`. Компилирует `.mmd` в PNG. С api общается только через общий том `./data` и `POST /render {"input","output"}` с относительными путями. Доступа к docker.sock нет.
- **Ollama** работает на отдельной машине (RTX 3060 12 GB, GPU делится с другими моделями).

---

## Как строится схема

### 1. Извлечение entities (LLM, 5 стадий) — `extract.py`

`research.md` длиннее `MAX_RESEARCH_CHARS` (20 000) обрезается `clip_text`: 65% начала и конец. В проект пишется warning «shortened». Чанкование — фаза 5.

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
| `container_services` | `flowchart TB` | subgraph по слоям из `kind` (Ingress / Services / Workers / Messaging / Data) + «Внешние системы»; БД `[( )]`, брокер `[[ ]]`; все связи, подписи рёбер ≤ 40 символов |
| `data_flow_sequence` | `sequenceDiagram` | самый длинный сценарий; `actor` для акторов; `sync ->>`, `reply -->>`, `async -)` |
| `data_model_erd` | `erDiagram` | таблицы `UPPER_SNAKE_CASE`, нормализованные типы, `PK/FK/UK`, кардинальность из FK-связей |
| `deployment_runtime` | `flowchart TB` | хост → subgraph на каждую сеть → контейнеры (имя, образ, порты, env-имена); вторичная сеть — пунктирное ребро «в сети»; тома — цилиндры с рёбрами `mount <path>` |

Код проходит `sanitize.clean/validate` и рендер в mmdc. Если нужного раздела нет (например, таблиц), диаграмма получает `failed` с понятной ошибкой вместо выдуманной схемы. Если упал сам генератор, включается старый LLM-путь с циклом починки по ошибке mmdc. Такая версия помечается `source: "llm_fallback"`, а в проект пишется warning `diagram:<type>: …`. Полная генерация 5 диаграмм после извлечения занимает секунды.

### 4. Правки

- **Refine проекта** (`POST /projects/{id}/refine`, основной режим):
  - LLM получает текущие entities и инструкцию и возвращает патч `EntitiesPatch`: операции `add | update | remove | rename` над `components`, `relations`, `actors`, `external_systems`, `data_entities`, `data_relations`, `scenarios`, `containers`, `hosts`, `networks`, `volumes`, `system_name`;
  - код применяет патч с каскадом: rename компонента/актора/внешней системы обновляет связи, шаги сценариев и контейнеры; rename таблицы обновляет FK-ссылки и FK-связи;
  - затем нормализация и валидация, при ошибках — цикл починки патча;
  - сохраняется новая версия entities, перерисовываются **только затронутые** диаграммы (например, новая таблица → только ERD, смена сети → только deployment).
- **Ручная правка одной диаграммы** (`POST /projects/{id}/diagrams/{type}/refine`):
  - LLM правит Mermaid-код напрямую; версия получает `kind: "manual"`, диаграмма — `detached: true`;
  - refine проекта и revert entities такую диаграмму не трогают, пока не вызван `POST …/reattach`: он перегенерирует её из текущих entities.
- **Откаты:** `POST /projects/{id}/diagrams/{type}/revert` (одна диаграмма) и `POST /projects/{id}/entities/revert` (новая версия entities = копия старой, перерисовка всех неотсоединённых диаграмм).

Версии диаграмм связаны с версией entities полем `entities_version`.

Известные ограничения refine (будут исправлены в фазе 3b, см. `ROADMAP.md`):
- rename пока не применяет `tech`/`kind` из payload;
- операция с ненайденной целью молча пропускается;
- параллельные refine одного проекта не сериализованы.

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
archon revert <id> container_services 1
archon regenerate <id> [--types data_model_erd ...] [--reextract]
archon fetch <id> [--out /out] [--type T] [--version N]   # .mmd/.png в ./out
archon delete <id>
```

`/samples` смонтирован из `./samples`, `/out` — из `./out`. Refine проекта, история/revert entities и reattach в CLI пока нет (фаза 4.8), их можно вызывать через REST.

---

## REST API

| Метод | Эндпоинт | Описание |
|---|---|---|
| `GET` | `/health` | доступность Ollama и renderer |
| `POST` | `/projects` | создать проект (`prompt`, `research_md`, `name?`) и запустить генерацию в фоне → 202 |
| `POST` | `/projects/upload` | то же через `multipart/form-data` (файл `research`) |
| `GET` | `/projects` | список проектов |
| `GET` | `/projects/{id}` | проект: статус, диаграммы, warnings, метрики LLM-вызовов, история entities |
| `DELETE` | `/projects/{id}` | удалить проект |
| `POST` | `/projects/{id}/generate` | перегенерация (`types?`, `reextract?`) → 202 |
| `GET` | `/projects/{id}/entities[?version=N]` | текущие или указанной версии entities |
| `GET` | `/projects/{id}/entities/history` | версии entities (`instruction`, `parent_version`, `affected_diagrams`) |
| `POST` | `/projects/{id}/refine` | refine проекта `{"instruction"}` (синхронно, ~10–45 с на gemma) |
| `POST` | `/projects/{id}/entities/revert` | `{"version": N}` |
| `GET` | `/projects/{id}/diagrams/{type}` | состояние диаграммы и текущий код |
| `GET` | `/projects/{id}/diagrams/{type}/history` | версии диаграммы (`kind`, `source`, `entities_version`, `attempts`) |
| `GET` | `/projects/{id}/diagrams/{type}/mmd[?version=N]` | код Mermaid |
| `GET` | `/projects/{id}/diagrams/{type}/png[?version=N]` | PNG |
| `POST` | `/projects/{id}/diagrams/{type}/refine` | ручная правка диаграммы `{"instruction"}` → `detached` |
| `POST` | `/projects/{id}/diagrams/{type}/revert` | `{"version": N}` |
| `POST` | `/projects/{id}/diagrams/{type}/reattach` | снять `detached` и перегенерировать из entities |

`{type}`: `system_context`, `container_services`, `data_flow_sequence`, `data_model_erd`, `deployment_runtime`.

Статусы проекта: `created → extracting → generating → ready | partial | failed`. Статусы диаграммы: `pending | running | ready | failed`, при `failed` заполнены `last_error` и `last_attempt_mmd`.

Ошибки:
- `404` — нет проекта (или версии entities в `GET …/entities?version=`);
- `409` — диаграмма занята или нет такой версии;
- `422` — ошибка валидации, сборки или движка;
- `502` — ошибка LLM или renderer;
- `503` — `/health`, если Ollama или renderer недоступны.

Авторизации и разделения по владельцам пока нет (фаза 4), поэтому API опубликован только на `127.0.0.1`.

---

## Хранилище (`./data`)

```
data/projects/<id>/
├── project.json          # статус, диаграммы и их версии, warnings, метрики, entities_versions
├── research.md
├── entities.json         # копия текущей версии entities
├── entities/v0001.json   # все версии entities
└── diagrams/<type>/v0001.mmd, v0001.png, ...
```

Запись атомарная (временный файл + `os.replace`), у каждой диаграммы свой asyncio-lock. При старте `recover()` переводит прерванные `running/pending` в `ready`/`failed`. Старые проекты без `entities/` читаются: версия 1 = `entities.json`.

---

## Тесты и оценка качества

```bash
docker compose build
docker compose --profile tools run --rm tests                 # все тесты (126), включая render-тесты через настоящий mmdc
docker compose --profile tools run --rm tests pytest -m render  # только интеграция с renderer
```

| Файл | Что покрывает |
|---|---|
| `test_render.py` | генераторы, коллизии id, спецсимволы, рендер всех диаграмм из `evals/results/baseline_v3.json` через mmdc, проверка «нет узлов вне entities» |
| `test_refine.py` | применение патча, каскады, карта затронутых диаграмм, невалидный патч, detached/reattach, revert entities |
| `test_engine.py` | жизненный цикл проекта, fallback, версии, recovery |
| `test_extract.py`, `test_extraction_models.py`, `test_entities_check.py` | стадии извлечения, схемы, нормализация и валидатор |
| `test_eval.py`, `test_sanitize.py` | метрики eval, очистка Mermaid |

Ollama и renderer в unit-тестах заменены фейками (`conftest.py`).

### Eval извлечения на настоящей Ollama

```bash
docker compose --profile tools run --rm eval [--case lavka] [--repeat 3] [--output /srv/evals/results/x.json]
OLLAMA_MODEL=qwen3.5:9b docker compose --profile tools run --rm eval --case lavka   # другая модель
```

- **Кейсы** (`evals/cases/<name>/{prompt.txt,research.md,expected.json}`): `lavka`, `iot_streaming`, `saas_multitenant`, `monolith_db`, `long_document` (86k символов) и held-out `hr_booking`, `media_streaming`.
- **Метрики:** recall/precision по акторам, внешним системам, компонентам и их `kind`, связям (направленным и без направления), таблицам, FK-связям, контейнерам, плюс `label_language_match`.
- **Baseline** — `evals/results/baseline_v3.json` (`gemma4:12b`, 3 повтора), описание — в `evals/BASELINE.md`. По 5 основным кейсам: связи R 0.83 / P 0.82, компоненты 0.96 / 1.00, контейнеры 0.87 / 0.91; held-out — 1.00. Один кейс занимает примерно 60–110 с.

`api/tests/verify_phase3_live.py` — ручная живая проверка refine проекта на gemma (не входит в pytest), результат в `evals/results/phase3_live_verification.json`.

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
| `MAX_RESEARCH_CHARS` | `20000` | порог обрезки `research.md` |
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
  extract.py         5 стадий извлечения, clip_text
  extraction_models.py  схемы ответов стадий
  entities_check.py  нормализация и валидатор entities
  patch.py           применение EntitiesPatch, каскады, карта «раздел → диаграммы»
  render/            детерминированные генераторы 5 диаграмм + utils (id_map, экранирование)
  prompts.py         промпты стадий, refine и LLM-fallback, определение языка
  sanitize.py        извлечение JSON, очистка и проверка Mermaid
  llm.py             клиент Ollama с метриками вызовов
  renderer_client.py клиент сайдкара
  storage.py         файловое хранилище проектов и версий
  models.py          Pydantic-модели (Entities, Project, версии, патч)
  eval.py            eval извлечения
  cli.py             CLI
api/tests/           pytest
renderer/            server.js + Dockerfile сайдкара mmdc
evals/               кейсы, результаты, BASELINE.md
samples/research.md  пример документа для CLI
ROADMAP.md           что осталось сделать
```
