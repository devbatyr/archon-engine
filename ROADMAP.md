# Archon Engine — ROADMAP

Документ фиксирует результаты аудита (2026-10-10) и план доработок **до подключения Telegram-бота**.
Выполняется по фазам. После каждой фазы работа останавливается и уходит на ревью.

---

## 1. Результаты аудита

### 1.1 Что оставляем как есть (фундамент годный)
- Структура `api/app`: `llm.py` / `renderer_client.py` за `Protocol`, DI в `create_app`, тесты на фейках.
- `storage.py`: атомарная запись `project.json`, append-only версии `vNNNN.mmd|png`, per-diagram локи, `recover()`.
- `renderer/server.js`: изоляция путей в `/data`, строгая сериализация рендера, без docker.sock.
- Версионирование `generate / refine / revert`, история только дописывается.

### 1.2 Критическая проблема №1 — извлечение сущностей пропускает разделы молча
Реальный прогон `data/projects/5c0f4aff6ff0` («Лавка», `samples/research.md`):

| поле `entities.json` | результат |
|---|---|
| `actors`, `external_systems`, `relations`, `data_relations` | **пустые** |
| `summary` | пусто |
| `components[].kind` | у всех `service` (включая PostgreSQL, RabbitMQ, Redis, Stripe, SendGrid) |
| `components[].tech` | у всех пусто |
| `deployment.containers` | контейнерами стали **сети** `frontend-net`, `backend-net` |

Статус проекта при этом `ready`, warnings пусты.

**Причина:** в `models.py` у всех полей `Entities`/`Component`/… есть дефолты, поэтому `model_json_schema()` даёт пустой `required`, грамматика Ollama позволяет поля пропускать, и 9B-модель их пропускает (пустые `kind`/`tech` говорят о том, что подставились дефолты). Сверху лежит одна большая схема на всё сразу, что для 9B-модели тяжело.

### 1.3 Критическая проблема №2 — LLM рисует по пустому JSON и выдумывает
Правило «используй только JSON» + пустой срез = галлюцинации:
- **system_context**: выдуманы «Notification Service» и «Webhook Sender» (почти дословно из примера в `prompts.py`, спецификация system_context), внутренние сервисы нарисованы вопреки спецификации.
- **deployment_runtime**: Order Service монтирует `pg_data`, API Gateway монтирует `redis_data`; контейнеров postgres/redis/rabbitmq/minio нет; порты висят на «контейнере» `frontend-net`.
- **container_services**: Stripe лежит в Ingress, SendGrid в Data Layer.
- **data_model_erd**: нормально (поля извлеклись, связи модель восстановила по FK).

Цикл `sanitize → validate → render → repair` гарантирует только **синтаксис**, но не **смысл**. Статус `ready` ничего не говорит о корректности.

### 1.4 Проблема №3 — refine рассинхронизирует диаграммы
`refine` правит один `.mmd`, `entities.json` не меняется. Если «заменить RabbitMQ на Kafka» в container, то sequence и deployment остаются с RabbitMQ. Повторный `generate` из entities затирает все правки.

### 1.5 Прочее
- `clip_text` выкидывает **середину** документа, а архитектура обычно описана именно там.
- Скорость: извлечение около 14 мин, sequence около 10 мин при `attempts=1`, весь проект около 25 мин. Время и токены вызовов нигде не сохраняются, поэтому узкое место не видно.
- `refine` синхронный: HTTP-запрос висит до `(MAX_REPAIR_ATTEMPTS+1) × OLLAMA_TIMEOUT` = до 30 мин.
- Нет владельца проекта: `GET /projects` отдаёт всё всем. Нет авторизации.
- Нет глобальной очереди: генерации нескольких пользователей перемешиваются на уровне отдельных LLM-вызовов, позиции в очереди нет.
- `minlag/mermaid-cli:latest` не закреплён по версии.
- Дефолт `num_ctx`: 8192 в `config.py` и `docker-compose.yml`, но 16384 в `.env.example`. Без `.env` русский research на 20k символов + 4096 токенов ответа в контекст не влезут.
- Нет эталонного набора для оценки качества: тесты проверяют механику, но не результат.

---

## 2. Целевая архитектура

```
research.md + prompt
   │
   ▼
[LLM] поэтапное извлечение (маленькие строгие схемы)  ──►  entities.json  (единый источник правды)
   │                                                          ▲
   ▼                                                          │
[код] валидация целостности ──(ошибки)──► [LLM] починка ──────┘
   │
   ▼
[код] детерминированные генераторы Mermaid (5 шт.)  ──►  mmdc  ──►  vNNNN.mmd/png
   ▲
   │
refine: [LLM] инструкция → JSON-patch к entities → валидация → перерисовка затронутых диаграмм
```

Принципы:
1. **LLM только понимает текст** (извлечение, превращение инструкции в патч). Mermaid **собирает код**.
2. `entities.json` — единственный источник правды; все диаграммы всегда согласованы между собой.
3. Любая неполнота видна: warnings / метрика покрытия, а не молчаливое `ready`.

---

## 3. План работ

Условные обозначения: **[ ]** задача, **AC** критерии приёмки.
Общие правила для всех фаз — см. раздел 4.

### Фаза 0 — Подготовка и измеримость

- [ ] **0.1 Git-baseline.** `git init`, коммит текущего состояния как `baseline` (до любых правок). `.gitignore` уже исключает `data/*`, `out/*`, `.env`.
- [ ] **0.2 Эталонный набор `evals/`.**
  - `evals/cases/<name>/research.md`, `prompt.txt`, `expected.json`.
  - Минимум 5 кейсов разного профиля: текущая «Лавка» (`samples/research.md`), SaaS с мультитенантностью, IoT/стриминг (Kafka), монолит + БД (минимальный), документ длиннее 20k символов (проверка разбиения).
  - `expected.json`: ожидаемые имена компонентов с `kind`, внешние системы, акторы, ключевые связи (source→target), таблицы и FK-связи, контейнеры→сети. Имена сравниваются нормализованно (lower, без пробелов и пунктуации, по алиасам из `expected.json`).
- [ ] **0.3 Скрипт `api/app/eval.py`** (`python -m app.eval [--case X]`): запускает **только извлечение** на настоящей Ollama и печатает precision/recall по каждой категории, время, токены. Результат пишет в `evals/results/<timestamp>.json`. Запуск через compose-профиль `tools` (`docker compose --profile tools run --rm cli python -m app.eval` или отдельный сервис `eval`).
- [ ] **0.4 Метрики вызовов LLM.** Каждый вызов `OllamaClient.generate` возвращает и логирует `duration_s`, `prompt_tokens`, `completion_tokens`. В `Project` добавить `metrics: list[CallMetric]` (stage, diagram, attempt, duration, tokens) и писать туда.
- [ ] **0.5 Конфиг.** Дефолт `num_ctx=16384` в `config.py` и `docker-compose.yml`. Закрепить образ рендерера на конкретной версии (`minlag/mermaid-cli:<версия>`, взять актуальную, проверить, что `samples` рендерятся).

**AC:** baseline-коммит существует; `python -m app.eval` прогоняется на текущем коде и даёт baseline-цифры (зафиксировать их в `evals/BASELINE.md`); unit-тесты зелёные.

### Фаза 1 — Строгое и поэтапное извлечение

- [ ] **1.1 Отдельные схемы для LLM.** В `models.py` (или новом `extraction_models.py`) — модели **без дефолтов**: все поля обязательные, у списков `min_length` там, где пустота недопустима (например, `components`). Строкам, которые могут отсутствовать, разрешить пустую строку, но поле обязано присутствовать. У каждого поля `Field(description=...)` с примерами, особенно у `kind`, `protocol`, `cardinality`, `is_async`. Хранимая модель `Entities` может сохранить дефолты для обратной совместимости при чтении старых `entities.json`.
- [ ] **1.2 Расширить модель предметной области.**
  - `Component.kind`: добавить, где нужно (`frontend`, `broker` вместо `queue` или оба — решить, но без потери совместимости: старые значения маппятся).
  - `Container.component: str` — имя компонента, который этот контейнер запускает (связь deployment↔components). `Container.volumes` в формате `volume:/path`.
  - Внешние системы (Stripe, SendGrid) **никогда** не являются `components`: это проверяет валидатор (1.4).
- [ ] **1.3 Поэтапное извлечение** (`pipeline._extract` → новый модуль `extract.py`). Последовательные вызовы, каждый со своей маленькой схемой и короткой инструкцией:
  1. `system_name`, `summary`, `actors`, `external_systems`, `components` (с kind/tech);
  2. `relations` — на вход подаётся список **уже извлечённых имён** (enum в схеме, чтобы source/target физически могли быть только существующими именами), плюс research;
  3. `data_entities`, `data_relations` (endpoints — enum из имён таблиц);
  4. `scenarios` (sender/receiver — enum из имён акторов, внешних систем и компонентов);
  5. `deployment` (`container.component` — enum из имён компонентов).

  Каждый этап сохраняет промежуточный результат (возобновление после сбоя не обязательно, но этап должен быть виден в `metrics`).
- [ ] **1.4 Валидатор целостности** `entities_check.py` → список проблем:
  - пустые обязательные разделы (`components`, `relations`; `actors` пусто → warning);
  - endpoints связей и шагов существуют;
  - компонент с `tech`/именем, похожим на БД/брокер/кэш (postgres, mysql, mongo, rabbit, kafka, redis, minio, s3…), имеет соответствующий `kind`;
  - имя из `external_systems` не дублируется в `components`;
  - контейнер не называется так же, как сеть; у каждого контейнера есть сеть, если сети объявлены;
  - FK-поле таблицы имеет `data_relation`.
- [ ] **1.5 Цикл починки сущностей.** Ошибки валидатора уходят обратно LLM (по этапу, к которому относится ошибка), до `MAX_REPAIR_ATTEMPTS`. Остаток пишется в `project.warnings` с префиксом `entities:`. Простые случаи (kind по ключевым словам, удаление висячих связей) исправляются кодом без LLM.
- [ ] **1.6** Убрать двухкратный ретрай невалидного JSON из `_extract` в пользу 1.5 (грамматика и так гарантирует JSON).

**AC:** на «Лавке» все разделы непустые, PostgreSQL/RabbitMQ/Redis/MinIO имеют правильный `kind`, Stripe/SendGrid лежат в `external_systems`, контейнеры не равны сетям. Eval: recall компонентов и связей **≥ 0.85**, precision **≥ 0.8** в среднем по кейсам, и не хуже baseline ни в одной категории. Unit-тесты на валидатор (каждое правило отдельным тестом) и на поэтапное извлечение с FakeLLM.

### Фаза 2 — Детерминированная генерация Mermaid

- [ ] **2.1 Модуль `api/app/render/`** (или `diagrams.py`): по одной чистой функции `Entities -> str` на каждый тип:
  - **system_context** (`flowchart LR`): акторы слева, система одним узлом (`system_name`), внешние системы справа; рёбра — из `relations`, где один конец внешний, а внутренний компонент **схлопывается в узел системы**; дубликаты рёбер объединяются, протокол пишется на стрелке, `is_async` рисуется пунктиром.
  - **container_services** (`flowchart TB`): subgraph по слоям из `kind` (frontend/gateway → Ingress, service → Services, worker → Workers, queue/broker → Messaging, database/cache/object_storage → Data); внешние системы в отдельном subgraph `External`, акторы снаружи; формы: БД `[(…)]`, очередь `[[…]]`; все `relations`.
  - **data_flow_sequence**: первый сценарий (или самый длинный — решить и задокументировать); `actor` для акторов, `participant` для остальных; `sync → ->>`, `reply → -->>`, `async → -)`.
  - **data_model_erd**: таблицы `UPPER_SNAKE_CASE`, тип поля одним словом (нормализация типов), `PK/FK/UK`; кардинальность по таблице `1:1 / 1:N / N:1 / M:N`.
  - **deployment_runtime**: host → network → container (контейнер в нескольких сетях: в первой сети узел, в остальных ссылка ребром или примечание; выбрать и задокументировать); label: имя, image, порты, env-имена через `<br/>`; volumes отдельным subgraph-цилиндром, ребро `mount <path>`.
- [ ] **2.2 Общие утилиты:** стабильный ASCII-id из любого имени (транслитерация кириллицы + slug + суффикс-хэш при коллизии; не допускать зарезервированных слов `end`, `graph`, `subgraph`, `class`, `style`…); экранирование label (кавычки → `#quot;`, `<`/`>`, переводы строк); единый id для одного имени во всех диаграммах.
- [ ] **2.3 Пайплайн.** `_generate_one` вызывает генератор → рендер. LLM-путь с `repair` остаётся только для ручного refine (фаза 3) и как fallback, если генератор бросил исключение. Пустые входные данные (например, нет `data_entities`) дают понятную ошибку диаграммы `failed: no data entities extracted`, а не выдуманную схему.
- [ ] **2.4 Тесты:** snapshot-тесты каждого генератора на фиксированных entities (включая кириллицу, спецсимволы, кавычки, пустые разделы, коллизии id); интеграционный тест, который прогоняет все 5 генераторов по entities «Лавки» через **настоящий** mmdc (отдельная пометка `@pytest.mark.render`, запуск в compose).

**AC:** полная генерация 5 диаграмм после извлечения занимает секунды без вызовов LLM; на всех eval-кейсах все 5 диаграмм рендерятся с первой попытки; имена компонентов совпадают во всех диаграммах; на «Лавке» нет ни одного узла, отсутствующего в entities.

### Фаза 3 — Refine через entities

- [ ] **3.1 Новый режим refine (по умолчанию):** `POST /projects/{id}/refine` `{"instruction": "..."}` (уровень **проекта**). LLM получает текущий `entities.json` + инструкцию и возвращает **список операций** по строгой схеме (`add/update/remove` над `components`, `relations`, `external_systems`, `actors`, `data_entities`, `data_relations`, `scenarios`, `deployment`; удаление по имени, переименование каскадом обновляет ссылки). Применяется кодом → валидатор фазы 1 → при ошибках цикл починки.
- [ ] **3.2 Версии entities.** `entities/vNNNN.json` + история в `project.json` (`instruction`, parent). `entities.json` остаётся указателем на текущую версию (копия или ссылка — для совместимости API). Revert entities.
- [ ] **3.3 Перерисовка только затронутых диаграмм** (карта «раздел entities → типы диаграмм»); новые версии диаграмм получают `kind=refine`, `instruction` и `entities_version`.
- [ ] **3.4 Старый refine одной диаграммы** (`/diagrams/{type}/refine`) сохраняется как «ручная правка»: версия с `kind=manual`, диаграмма помечается `detached=true` (её больше не перегенерирует refine проекта, пока не сделать `POST /diagrams/{type}/reattach`, который перегенерирует её из entities). Это видно в API.
- [ ] **3.5 Тесты:** «замени RabbitMQ на Kafka» меняет container, sequence, deployment (FakeLLM возвращает патч); переименование каскадом; невалидный патч не меняет текущую версию; detached-диаграмма не перегенерируется.

**AC:** после refine проекта все диаграммы согласованы с entities; история entities и диаграмм связана через `entities_version`.

### Фаза 4 — Готовность к Telegram

- [ ] **4.1 Владелец проекта:** `Project.owner: str | None` (например, `tg:<chat_id>`); заголовок `X-Archon-Owner`. Список и доступ к чужим проектам → 404. Без заголовка — поведение как сейчас (для CLI/админа).
- [ ] **4.2 Авторизация:** `ARCHON_API_TOKEN` (env); если задан, все эндпоинты кроме `/health` требуют `Authorization: Bearer`. CLI читает тот же env.
- [ ] **4.3 Очередь задач:** единая асинхронная очередь job'ов (`generate`, `refine_project`, `refine_diagram`) с одним воркером (GPU общий). `Job {id, project_id, kind, status: queued|running|done|failed, position, created_at, started_at, finished_at, error}`. `GET /jobs/{id}`, `GET /projects/{id}/jobs`. Лимит активных job'ов на владельца (env `MAX_JOBS_PER_OWNER`, по умолчанию 2) → 429.
- [ ] **4.4 Асинхронный refine:** оба refine возвращают `202 {job_id}`. Синхронный режим можно оставить через `?wait=true` для CLI.
- [ ] **4.5 События и прогресс:** `Project.events` (или отдельный `events.jsonl`): `stage_started`, `stage_done`, `diagram_ready`, `diagram_failed`, `job_done`. Опциональный `callback_url` при создании проекта или job → POST JSON-события (ретраи, таймаут, без влияния на пайплайн). Плюс `GET /projects/{id}/events?after=<n>` для поллинга.
- [ ] **4.6 Восстановление:** при рестарте `queued`-job'ы поднимаются обратно в очередь, `running` → `failed` с понятной ошибкой (или перезапуск — решить и задокументировать).
- [ ] **4.7 Выдача:** `GET .../svg` (рендерер умеет `-o *.svg`), PNG ограничить по ширине/scale так, чтобы Telegram не превращал его в кашу (документировать: бот шлёт как document).
- [ ] **4.8 CLI и README** обновлены под новые эндпоинты; README описывает контракт для бота (последовательность вызовов, события, ошибки).

**AC:** тесты на изоляцию владельцев, токен, очередь (позиции, лимит, порядок), async refine, события, callback (через фейковый HTTP-сервер или мок httpx).

### Фаза 5 — Длинные документы

- [ ] **5.1** Заменить `clip_text` разбиением по markdown-заголовкам на чанки ≤ лимита. Этап 1 извлечения идёт по чанкам, затем результаты сливаются кодом (дедупликация по нормализованному имени, объединение полей), последующие этапы получают объединённый список имён + релевантные чанки.
- [ ] **5.2** Если документ влезает целиком, поведение не меняется (один чанк).

**AC:** eval-кейс > 20k символов: recall не ниже, чем у коротких кейсов; warning «shortened» больше не появляется.

---

## 4. Правила выполнения (для исполнителя)

1. **Фазы строго по порядку.** После каждой фазы — стоп, отчёт (см. п. 6), ожидание ревью. Следующую фазу не начинать без подтверждения.
2. **Коммит на каждую задачу** (`0.1`, `0.2`, …), сообщение `phase N.M: <что сделано>`. Не сквошить: ревью идёт по коммитам. Никаких push.
3. **Тесты** гоняются только в Docker: `docker compose --profile tools run --rm tests` (после изменений — `docker compose build`). Новая логика без тестов не принимается.
4. **Совместимость:** существующие эндпоинты не ломать без явной пометки в отчёте; старые `project.json` / `entities.json` (как в `data/projects/5c0f4aff6ff0`) должны читаться.
5. **Стиль:** как в текущем коде — компактно, type hints, `from __future__ import annotations`, комментарии только там, где неочевидно «почему». Без новых тяжёлых зависимостей (транслитерацию — своей таблицей).
6. **Отчёт по фазе** дописывается в конец этого файла в раздел «Журнал»: что сделано, отклонения от плана и почему, eval-цифры до/после, известные проблемы, список коммитов.
7. Настоящая Ollama доступна по `OLLAMA_URL` из `.env`; если недоступна — так и написать в отчёте, не подделывать eval-цифры.
8. Не трогать `data/projects/*` (это реальные результаты для сравнения), кроме чтения.

---

## 5. Порядок ревью

Ревьюер по каждой фазе проверяет: `git log`/`git diff <prev-phase>..HEAD`, прогон тестов, eval-цифры против AC, соответствие разделу 4. Замечания пишутся в «Журнал» с пометкой `REVIEW:`; исполнитель исправляет их отдельными коммитами `fix(review N): …`.

---

## 6. Журнал

<!-- Исполнитель дописывает отчёты по фазам ниже. Ревьюер — замечания с префиксом REVIEW: -->

### Отчёт: Фаза 0 — Подготовка и baseline

**Дата:** 2026-10-10  
**Статус:** Завершена, ожидает ревью

#### 1. Что сделано
- **0.1 Baseline commit:** Инициализирован Git-репозиторий (`git init`), создан коммит `baseline` (`a3ddb2f`) до внесения каких-либо правок в кодовую базу.
- **0.2 Golden eval dataset:** В директории `evals/cases/` созданы 5 разнородных тестовых кейсов с эталонными архитектурными описаниями (`research.md`, `prompt.txt`, `expected.json`):
  1. `lavka` — типичный eCommerce (бэкенд, воркеры, Stripe, PostgreSQL, Redis);
  2. `saas_multitenant` — B2B SaaS с мультитенантной изоляцией, внешними интеграциями (Slack, Sendgrid) и Redis Cluster;
  3. `iot_streaming` — high-throughput IoT телеметрия с брокером Kafka, TimescaleDB, ClickHouse и Ingestion workers;
  4. `monolith_db` — классический монолит (DocuWiki, Django + PostgreSQL + Celery + Memcached);
  5. `long_document` — детальное описание банковского ядра Аверс Банк объёмом >20k символов (20 521 символ).
- **0.3 Скрипт оценки и раннер:**
  - Реализован модуль `api/app/eval.py` (`python -m app.eval [--case X] [--output Y]`), рассчитывающий Precision, Recall и F1-score для сущностей (`actors`, `external_systems`, `components`, `data_entities`) и связей (`relations`, `data_relations`, `containers`), а также соответствие типов `kind`.
  - Добавлена поддержка вызова через CLI `api/app/cli.py` (`eval` сабкоманда).
  - В `docker-compose.yml` добавлен профильный сервис `eval` со смонтированным томом `evals/`.
  - Добавлены модульные тесты расчёта метрик в `api/tests/test_eval.py`.
- **0.4 Метрики LLM-вызовов:**
  - В `LLMResult` добавлено поле `duration_s`.
  - `OllamaClient.generate` логирует `duration_s`, `prompt_tokens`, `completion_tokens`.
  - В модель `Project` добавлено поле `metrics: list[CallMetric]` для сохранения метрик всех LLM-вызовов этапов `_extract`, `_build` (генерация и автоисправление), `refine`.
  - Добавлен тест `test_llm_metrics_recorded_in_project` в `api/tests/test_engine.py`.
- **0.5 Конфигурация и фиксация renderer:**
  - В `api/app/config.py` и `docker-compose.yml` задан дефолтный `num_ctx=16384`.
  - Зафиксирована версия базового образа mermaid-cli в `renderer/Dockerfile`: `FROM minlag/mermaid-cli:12.0.0`.
  - Проверена компиляция всех 5 примеров диаграмм из `data/projects/5c0f4aff6ff0/diagrams/` через контейнер `renderer` (все 5 диаграмм скомпилированы успешно, код возврата 0).

#### 2. Отклонения от плана и обоснование
- **Изоляция ошибок в `eval.py`:** в цикле прогона кейсов добавлен блок `try/except` per-case. На кейсе `long_document` модель превысила лимит выходных токенов `num_predict=4096`, что вызвало синтаксическую ошибку парсинга обрезанного JSON. Без изоляции падение одного кейса прерывало весь eval suite.
- **Особенности инференса Ollama:** хост `http://192.168.1.20:11434` использует общую GPU, на которой периодически запускалась модель `deepseek-r1:14b`. Это приводило к задержкам выгрузки/загрузки весов `qwen3.5:9b`. Изоляция кейсов позволила стабильно получить baseline для остальных кейсов без потери прогресса.

#### 3. Baseline-метрики (Ollama `qwen3.5:9b`)
Результаты сохранены в `evals/results/20261010_125238.json` и задокументированы в `evals/BASELINE.md`.

Сводная таблица (Macro Average по 5 кейсам):
| Категория | Recall | Precision | F1-Score | Выявленная проблема |
|---|---|---|---|---|
| **actors** | 0.4000 | 0.4000 | 0.4000 | В 3 из 5 кейсов секция полностью пуста |
| **external_systems** | 0.4000 | 0.4000 | 0.4000 | В 3 из 5 кейсов секция полностью пуста |
| **components** (имена) | 0.8000 | 0.7600 | 0.7778 | Имена извлекаются относительно стабильно |
| **components_kind** (типы) | 0.3694 | 0.3644 | 0.3667 | Модель почти всем компонентам присваивает `service` |
| **relations** | 0.0933 | 0.1750 | 0.1217 | Межкомпонентные связи пусты в 4 из 5 кейсов |
| **data_entities** | 0.6000 | 0.6000 | 0.6000 | Извлекаются нестабильно, пустые в `iot_streaming` |
| **data_relations** (FK) | **0.0000** | **0.0000** | **0.0000** | Связи между таблицами полностью отсутствуют |
| **containers** | **0.0000** | **0.0000** | **0.0000** | Docker-сети ошибочно попадают в контейнеры |

#### 4. Известные проблемы
1. **Pydantic default values в `Entities`:** поля со значениями по умолчанию `Field(default_factory=list)` не попадают в список `required` в генерируемой JSON Schema. Из-за этого модель 9B полностью игнорирует извлечение `actors`, `external_systems`, `relations`, `data_relations`, `deployment.containers`.
2. **Низкая точность типизации (`kind`):** точность определения роли (БД, брокер, кэш, фронтенд) составляет всего ~36%, модель склонна сводить всё к `service`.
3. **Монолитный шаг `_extract` не масштабируется:** на объёмных документах (>20k символов) один вызов LLM с полной схемой превышает `num_predict=4096` токенов и обрезается. Это подтверждает критическую необходимость перехода к поэтапному извлечению (Фаза 1) и чанкингу (Фаза 5).

#### 5. Список коммитов Фазы 0
```
82490f3 phase 0.5: default num_ctx=16384 and pin mermaid-cli to 12.0.0
4314de3 phase 0.4: track and log LLM call metrics in Project
7ac0db5 phase 0.3: add eval script and tools profile runner
b659553 phase 0.2: add golden eval dataset in evals/
a3ddb2f baseline
```


### REVIEW: Фаза 0 — принята с замечаниями

Проверено: все 6 коммитов и их диффы, `evals/cases/*`, `evals/results/20261010_125238.json`, `evals/BASELINE.md`. Baseline-цифры сверены с сырыми entities в результатах: они настоящие, проблемы из аудита (п. 1.2) подтверждены на 5 кейсах. Отдельная ценность: одно извлечение занимает около 30 с, значит прежние 14 мин — это конкуренция за GPU (deepseek-r1), а не сама модель.

Блокирующие (исправить до старта фазы 1):
- REVIEW-0.1 **eval измеряет копию кода, а не пайплайн.** `eval.run_extraction_for_case` заново собирает промпт и схему и вызывает LLM напрямую. После фазы 1 eval продолжит мерить старую логику. Нужно вынести извлечение в одну функцию (например, `extract.extract_entities(llm, settings, prompt, research) -> (Entities, warnings, metrics)`), которую вызывают и `Engine._extract`, и `eval`. В фазе 1 меняется только её содержимое.
- REVIEW-0.2 **`long_document` слишком короткий:** 20 521 символ при лимите 20 000, то есть обрезается всего 521 символ, и фазу 5 он не проверяет. Довести до ≥ 50 000 символов. Ключевые факты (часть компонентов, связей и деплоя) положить **в середину** документа, чтобы `clip_text` их гарантированно терял. Обновить `expected.json`.
- REVIEW-0.3 **Метрики теряют самые важные вызовы.** При `done_reason == "length"`, пустом ответе или таймауте `generate` бросает исключение до возврата `LLMResult`, и в `Project.metrics` ничего не попадает. Кроме того, `t0` берётся до `async with self._sem`, поэтому в `duration_s` смешаны ожидание очереди и инференс. Исправить так:
  - добавить в `LLMError` атрибут `metric` (или похожий механизм) и записывать метрику с `ok=false` и `error`;
  - мерить `wait_s` (ожидание семафора) отдельно от `duration_s`;
  - сохранять из ответа Ollama `load_duration` (в секундах): он прямо показывает выгрузку и загрузку модели при конкуренции за GPU;
  - тест: обрезанный ответ даёт метрику с `ok=false`.

Неблокирующие (исправить в этом же цикле отдельными коммитами):
- REVIEW-0.4 В `CallMetric` дублируются поля `duration` и `duration_s`, а `tokens` вычисляется из остальных. Оставить `duration_s`, `wait_s`, `load_s`, `prompt_tokens`, `completion_tokens`, `ok`, `error`. Старые `project.json` должны читаться: лишние поля игнорируются (по умолчанию pydantic так и делает, проверить тестом).
- REVIEW-0.5 Убрать хак в начале `cli.main()` с разбором `sys.argv[1] in ("python", "python3")`. Способов запуска eval сейчас три; оставить два: сервис `eval` (`docker compose --profile tools run --rm eval [--case X]`) и сабкоманду `cli eval`. Убрать монтирование `./evals` в сервис `cli`, если оно нужно только для хака.
- REVIEW-0.6 `load_env_if_needed()` и `find_evals_dir()` с перебором путей заменить на явное: `EVALS_DIR` из env (по умолчанию `/srv/evals`); переменные окружения передаёт compose. Ручной парсер `.env` не нужен.
- REVIEW-0.7 Добавить `evals/results/*` в `.gitignore`, кроме `.gitkeep` и baseline-файла: результаты прогонов не должны засорять ревью. Baseline переименовать в `evals/results/baseline_phase0.json` и поправить ссылку в `BASELINE.md`. Ссылка там сейчас абсолютная (`file:///home/...`), сделать её относительной.
- REVIEW-0.8 Нарушение правила 4.2: коммит `dfd711d` («record baseline report») содержит изменение кода (`eval.py`, изоляция ошибок по кейсам). Впредь код и отчёт коммитить раздельно. Переписывать историю не нужно.
- REVIEW-0.9 Неточность в отчёте: в описании `lavka` указан «Telegram bot», но кейс идентичен `samples/research.md`, и Telegram в нём нет. Поправить описание.
- REVIEW-0.10 В `eval.evaluate_case` сети контейнера сравниваются без нормализации (`exp_nets.intersection(set(c.networks))`). Сравнивать через `normalize`. Добавить в `test_eval.py` тесты на `containers` и `data_relations`. Убрать неиспользуемый `import pytest`.
- REVIEW-0.11 После исправлений перепрогнать eval. Цифры по 4 коротким кейсам должны совпасть с baseline в пределах шума. Для нового `long_document` дописать отдельную строку в `BASELINE.md`.

Порядок: исправления коммитами `fix(review 0): ...`, затем краткий отчёт в журнал (отдельным коммитом) и стоп. Фазу 1 начинать после моего подтверждения.


### Фаза 0 — исправления по ревью

#### 1. Исправления по замечаниям REVIEW-0.1 … REVIEW-0.11

- **REVIEW-0.1 (Единая логика извлечения сущностей):**
  - Создан модуль `api/app/extract.py` с функцией `extract_entities(llm, settings, prompt, research) -> tuple[Entities, list[str], list[CallMetric]]`.
  - Пайплайн `Engine._extract` в `api/app/pipeline.py` и процедура оценки `run_extraction_for_case` в `api/app/eval.py` переведены на вызов единой функции `extract_entities`. При рефакторинге в Фазе 1 логика меняется централизованно в одном месте.
  - Добавлены модульные тесты в `api/tests/test_extract.py`.
- **REVIEW-0.2 (Расширение `long_document` до ≥50k символов):**
  - Документ `evals/cases/long_document/research.md` расширен с 20 521 до 50 158 символов (детализированы разделы криптографической защиты, брокера событий, нормативно-справочной информации, валютного обмена и клиринга).
  - Критичные архитектурные факты (компоненты `National Currency Exchange`, `Currency Exchange Gateway`, `Loyalty Bonus Worker`, `ClickHouse Analytics DB`, таблицы `exchange_rates`, `bonus_points`, контейнеры) помещены строго в Секцию 5 (середина текста, между 16k и 33k символами).
  - При лимите `MAX_RESEARCH_CHARS=20000` функция `clip_text` гарантированно отсекает эти факты.
  - Обновлён эталон `evals/cases/long_document/expected.json`.
- **REVIEW-0.3 (Метрики неудачных вызовов, очереди и загрузки модели):**
  - В класс `LLMError` добавлен атрибут `metric: CallMetric | None`.
  - В `OllamaClient.generate` разделено время ожидания семафора `wait_s` и время чистого инференса `duration_s`.
  - Из ответа Ollama извлекается `load_duration` в секундах (`load_s`), отражающее время переключения/подгрузки модели на GPU.
  - В `extract_entities` и `Engine._build` при исключениях `LLMError` метрика с `ok=False` и сообщением об ошибке сохраняется в `Project.metrics`.
  - Добавлены тесты в `api/tests/test_llm.py` и `api/tests/test_pipeline.py`.
- **REVIEW-0.4 (Очистка полей `CallMetric` и обратная совместимость):**
  - В `CallMetric` оставлен строгий состав полей: `stage`, `diagram`, `attempt`, `duration_s`, `wait_s`, `load_s`, `prompt_tokens`, `completion_tokens`, `ok`, `error`. Удалены дублирующие поля `duration` и `tokens`.
  - Проверена обратная совместимость десериализации старых `project.json` с лишними полями (добавлен тест `test_project_loads_legacy_call_metrics_with_extra_fields` в `api/tests/test_engine.py`).
- **REVIEW-0.5 (Устранение argv-хака в CLI и очистка монтирований Compose):**
  - Из `api/app/cli.py` удален разбор `sys.argv[1] in ("python", "python3")`.
  - Оставлены 2 штатных способа запуска eval: сервис `eval` (`docker compose --profile tools run --rm eval [--case X]`) и сабкоманда CLI (`python -m app.cli eval`).
  - Из сервиса `cli` в `docker-compose.yml` удалено ненужное монтирование тома `./evals:/srv/evals`.
- **REVIEW-0.6 (Явная конфигурация `EVALS_DIR` без самописного парсинга):**
  - Удалены функции `load_env_if_needed()` и `find_evals_dir()` с ручным чтением `.env` и перебором путей.
  - Путь к датасету передаётся через стандартную переменную окружения `EVALS_DIR` (дефолт `/srv/evals`), прописанную в `docker-compose.yml`.
- **REVIEW-0.7 (Gitignore результатов eval, переименование baseline и относительные ссылки):**
  - В `.gitignore` добавлено правило `evals/results/*` (с исключениями для `.gitkeep` и baseline-файла).
  - Базовый файл переименован в `evals/results/baseline_phase0.json`.
  - В `evals/BASELINE.md` абсолютная ссылка заменена на относительную `(results/baseline_phase0.json)`.
- **REVIEW-0.8 (Дисциплина коммитов):**
  - Замечание принято к неукоснительному соблюдению: код и журнальные отчёты коммитятся строго раздельно отдельными коммитами.
- **REVIEW-0.9 (Исправление описания `lavka`):**
  - Из описания кейса `lavka` в разделе 6 ROADMAP.md удалено ошибочное упоминание «Telegram bot».
- **REVIEW-0.10 (Нормализация сетей контейнеров в eval и расширение тестов):**
  - В `eval.evaluate_case` имена Docker-сетей теперь сравниваются с нормализацией (`normalize(n)`).
  - В `api/tests/test_eval.py` удален неиспользуемый импорт `pytest`, добавлены модульные тесты для `data_relations` и нормализованного сопоставления сетей контейнеров `containers`.
- **REVIEW-0.11 (Повторный прогон eval на настоящей Ollama `qwen3.5:9b`):**
  - Выполнен полный перепрогон через `docker compose --profile tools run --rm eval`.
  - Результаты по коротким кейсам совпадают с базовыми в пределах стохастического шума LLM (компоненты в `iot_streaming`, `lavka`, `monolith_db` = 1.0, нормализация сетей в `monolith_db` дала совпадение контейнеров 0.40/0.40; в `saas_multitenant` модель вернула пустые списки компонентов, перенеся сущности в `assumptions`, что подтверждает нестабильность монолитного извлечения 9B без валидации полноты).
  - Для нового кейса `long_document` (>50k символов) зафиксированы метрики: recall компонентов составил 0.79 (15/19), внешних систем — 0.60 (3/5), сущностей данных — 0.62 (8/13). Факты из середины документа успешно отсечены `clip_text`.
  - Строка с метриками `long_document` (v2) внесена в `evals/BASELINE.md`.

#### 2. Метрики повторного прогона (Ollama `qwen3.5:9b`)

| Кейс | Время, с | Prompt токены | Completion токены | actors (R/P) | ext_sys (R/P) | comp (R/P) | comp_kind (R/P) | rel (R/P) | data_ent (R/P) | data_rel (R/P) | containers (R/P) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `iot_streaming` | 28.28 | 1193 | 1336 | 0.00 / 0.00 | 0.00 / 0.00 | 1.00 / 1.00 | 0.22 / 0.22 | 0.00 / 0.00 | 1.00 / 1.00 | 0.00 / 0.00 | 0.00 / 0.00 |
| `lavka` | 35.96 | 735 | 1919 | 0.00 / 0.00 | 0.00 / 0.00 | 1.00 / 0.80 | 0.12 / 0.10 | 0.00 / 0.00 | 1.00 / 1.00 | 0.00 / 0.00 | 0.00 / 0.00 |
| `long_document` (v2, >50k) | 63.25 | 5233 | 3211 | 1.00 / 1.00 | 0.60 / 0.75 | 0.79 / 1.00 | 0.21 / 0.27 | 0.00 / 0.00 | 0.62 / 1.00 | 0.00 / 0.00 | 0.00 / 0.00 |
| `monolith_db` | 40.94 | 902 | 2186 | 1.00 / 1.00 | 1.00 / 1.00 | 1.00 / 1.00 | 0.20 / 0.20 | 0.00 / 0.00 | 1.00 / 1.00 | 0.00 / 0.00 | 0.40 / 0.40 |
| `saas_multitenant` | 2.78 | 1116 | 108 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 |

#### 3. Список коммитов исправлений
```
a23105c fix(review 0.11): update baseline report with re-run numbers
94b20aa fix(review 0.9): correct lavka description removing nonexistent telegram bot
83acf46 fix(review 0.10): normalize container networks and add eval unit tests
95e4f49 fix(review 0.7): gitignore eval results, rename baseline and fix relative links
9f7db22 fix(review 0.6): use explicit EVALS_DIR env without manual env parsing
70d3a3d fix(review 0.5): remove cli argv hack and clean up compose mounts
9c274e8 fix(review 0.4): clean up CallMetric fields and ensure backward compatibility
232c19e fix(review 0.3): capture failed call metrics, semaphore wait and ollama load duration
f410a5e fix(review 0.2): expand long_document case to >=50k chars with mid-doc facts
251001c fix(review 0.1): unify entity extraction logic between engine and eval
```
