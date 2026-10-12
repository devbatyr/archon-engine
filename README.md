# Archon Engine 🏛️

> Изолированный backend-сервис для генерации, валидации, компиляции и версионирования архитектурных схем на основе локальной LLM (**Ollama**) и **Mermaid CLI**.

Archon Engine принимает пользовательский текстовый промпт и Markdown-файл исследования (`research.md`), извлекает структурированную архитектурную модель системы (`entities.json`) и генерирует **5 стандартизированных категорий диаграмм** с компиляцией в PNG, поддержкой итеративных правок промптами и полным версионированием.

---

## 📐 Архитектура системы

Сервис полностью упакован в **Docker Compose** и не требует установки локальных зависимостей на хост-машину:

```mermaid
flowchart TB
    subgraph Clients ["Клиенты и интерфейсы"]
        CLI["Archon CLI (docker compose profile: tools)"]
        TG["Telegram Bot (внешний сервис)"]
        REST["REST API / Swagger UI (:8088/docs)"]
    end

    subgraph ArchonStack ["Docker Compose Sandbox (archon-engine)"]
        subgraph APIService ["api (:8000 -> хост :8088)"]
            FastAPI["FastAPI Application"]
            Pipeline["Engine Pipeline & Lifecycle Recovery"]
            LLM["Ollama Client (think=False, temp=0.1, sem=1)"]
            Sanitizer["Regex Sanitizer & Grammar Validator"]
            Store["ProjectStore (File-based Append-Only)"]
        end

        subgraph RendererService ["renderer (:8081)"]
            NodeServer["Secure HTTP Wrapper (Path Isolation)"]
            MMDC["minlag/mermaid-cli (Chromium / mmdc)"]
        end

        SharedVolume[("Shared Volume ./data:/data")]
    end

    subgraph ExternalInference ["Инференс-сервер"]
        Ollama["Ollama API (gemma4:12b)"]
    end

    CLI -->|HTTP| FastAPI
    TG -->|HTTP| FastAPI
    REST -->|HTTP| FastAPI

    FastAPI --> Pipeline
    Pipeline --> LLM
    Pipeline --> Sanitizer
    Pipeline --> Store

    LLM -->|HTTP /api/generate| Ollama
    Pipeline -->|HTTP /render| NodeServer
    NodeServer --> MMDC

    Store --> SharedVolume
    NodeServer --> SharedVolume
```

---

## 🧩 5 Категорий архитектурных схем

| № | Категория | Формат Mermaid | Содержимое и правила |
|---|---|---|---|
| 1 | **System Context** | `flowchart LR` | Границы системы «вид сверху»: внешние пользователи (акторы), внешние API, платёжные шлюзы, сторонние сервисы и центральный блок платформы. Протоколы на стрелках (HTTPS/REST, Webhooks). |
| 2 | **Container & Services** | `flowchart TB` | Архитектура сервисов с обязательными `subgraph` по слоям (Ingress, Services, Messaging, Data). Базы-цилиндры `DB[("PostgreSQL")]`, очереди `Q[["RabbitMQ"]]`. |
| 3 | **Data Flow & Sequence** | `sequenceDiagram` | Ключевой сквозной бизнес-процесс (оформление заказа, оплата, вебхуки). Порядок вызовов, акторы, стрелки `->>` и `-->>` без `activate/deactivate`. |
| 4 | **Data Model / ERD** | `erDiagram` | Модель данных: сущности (`UPPER_SNAKE_CASE`), типизированные поля с ключами (`PK`/`FK`), кардинальности (`||--o{`, `||--||`, `}o--o{`) с подписями. |
| 5 | **Deployment & Runtime** | `flowchart TB` | Физическая/инфраструктурная топология: хосты, Docker-сети, контейнеры с маппингом портов (`host:container`) и волюмами (без синтаксиса `~~~`). |

---

## ⚡ Двухфазный пайплайн генерации

1. **Фаза 1: Извлечение сущностей (Entity Extraction)**
   - Пользовательский промпт и `research.md` (с защитой от переполнения контекста через `clip_text`) передаются в Ollama.
   - Pydantic-модели компилируются в жесткие JSON Schema и передаются в Ollama через `"format": schema`.
   - Ollama (llama.cpp) использует **GBNF-грамматики (Grammar-Constrained Sampling)**: модель физически не может сгенерировать токен, нарушающий типы или структуру.
   - **Соглашения о направлениях связей:**
     - `relations`: для синхронных вызовов (`calls`) — инициатор → вызываемый (`Service → PostgreSQL`, `Actor → Gateway`); для асинхронных через брокер (`publishes` / `consumes`) — направление потока сообщений: producer → broker → consumer (`Order Service → RabbitMQ → Payment Worker`), где для подписчиков модель указывает `interaction="consumes"`, а код автоматически нормализует в поток `брокер → воркер`; для вебхуков (`webhook`) — отправитель → получатель (`Stripe API → Gateway`).
     - `data_relations`: `source` — всегда родительская таблица (1), `target` — таблица с внешним ключом `FK` (N), кардинальность задаётся со стороны родителя (`1:N`). Направление контролируется кодом по полям с ключом `FK`, а `N:1` автоматически разворачивается в `1:N`.
   - Результат сохраняется в `data/projects/<id>/entities.json` и становится единым источником правды.

2. **Фаза 2: Нарезка и генерация диаграмм (Entity Slicing & Auto-Repair)**
   - Для каждой диаграммы формируется свой минимальный срез данных (`entities_view`). Исходный `research.md` больше не отправляется, что минимизирует окно контекста до ~1000 токенов и исключает галлюцинации.
   - Код Mermaid проходит через регулярный очиститель (`sanitize.py`): экранирование меток в кавычки `Node["..."]`, удаление запрещенных токенов.
   - **Self-Repair Loop (`MAX_REPAIR_ATTEMPTS=2`)**: если компилятор `mmdc` находит синтаксическую ошибку, её точный текст возвращается модели в ремонтном промпте для точечного исправления.

---

## 🚀 Быстрый старт

### Требования
- Docker Engine 24+ и Docker Compose v2+
- Доступный инференс Ollama с моделью `gemma4:12b` (по умолчанию: `http://192.168.1.20:11434`)

### 1. Настройка окружения
Скопируйте пример переменных окружения:
```bash
cp .env.example .env
```

Основные переменные в `.env`:
```env
OLLAMA_URL=http://192.168.1.20:11434
OLLAMA_MODEL=gemma4:12b
OLLAMA_TIMEOUT=600
OLLAMA_NUM_CTX=16384
API_PORT=8088
```

### 2. Запуск сервиса
```bash
docker compose up -d renderer api
```

### 3. Проверка здоровья
```bash
curl -s http://127.0.0.1:8088/health
# {"status":"ok","ollama":{"ok":true,"detail":"ok"},"renderer":{"ok":true,"detail":"ok"}}
```

Документация Swagger UI доступна в браузере: **`http://127.0.0.1:8088/docs`**.

---

## 🖥️ Использование через CLI (Docker)

CLI упакован в профиль `tools` и выполняется внутри контейнера без необходимости ставить Python локально:

```bash
# 1. Проверка здоровья компонентов
docker compose --profile tools run --rm cli health

# 2. Создание проекта и запуск фоновой генерации
docker compose --profile tools run --rm cli create \
  --prompt "Спроектируй архитектуру интернет-магазина: заказы, оплата Stripe, воркеры" \
  --research /samples/research.md \
  --name "Лавка"

# 3. Просмотр текущего статуса проекта и всех 5 схем
docker compose --profile tools run --rm cli status <project_id>

# 4. Просмотр кода Mermaid конкретной диаграммы
docker compose --profile tools run --rm cli show <project_id> container_services

# 5. Итеративное уточнение схемы (создает v0002)
docker compose --profile tools run --rm cli refine <project_id> container_services \
  --instruction "Замени RabbitMQ на Apache Kafka и добавь ClickHouse для логов"

# 6. Откат схемы к предыдущей версии
docker compose --profile tools run --rm cli revert <project_id> container_services --version 1

# 7. Выгрузка готовых PNG и MMD на хост в папку ./out/
docker compose --profile tools run --rm cli fetch <project_id> --out /out
```

---

## 📡 REST API Спецификация

### Управление проектами
| Метод | Эндпоинт | Описание |
|---|---|---|
| `POST` | `/projects` | Создать проект из JSON (`prompt`, `research_md`, `name`) и запустить генерацию |
| `POST` | `/projects/upload` | Создать проект через `multipart/form-data` (загрузка файла `research.md`) |
| `GET` | `/projects` | Список всех проектов с кратким статусом |
| `GET` | `/projects/{id}` | Полная информация о проекте, включая предупреждения и ошибки |
| `DELETE` | `/projects/{id}` | Удалить проект и все связанные файлы |
| `POST` | `/projects/{id}/generate` | Перезапустить генерацию (всех или выбранных диаграмм) |
| `GET` | `/projects/{id}/entities` | Получить извлеченные сущности `entities.json` |

### Работа с диаграммами и версионирование
| Метод | Эндпоинт | Описание |
|---|---|---|
| `GET` | `/projects/{id}/diagrams/{type}` | Текущее состояние и Mermaid-код диаграммы |
| `GET` | `/projects/{id}/diagrams/{type}/mmd` | Скачать чистый файл `.mmd` (параметр `?version=N`) |
| `GET` | `/projects/{id}/diagrams/{type}/png` | Скачать скомпилированный `.png` (параметр `?version=N`) |
| `GET` | `/projects/{id}/diagrams/{type}/history` | История всех версий схемы с инструкциями изменений |
| `POST` | `/projects/{id}/diagrams/{type}/refine` | Итеративная правка схемы по промпту (`{"instruction": "..."}`) |
| `POST` | `/projects/{id}/diagrams/{type}/revert` | Откат схемы к указанной версии (`{"version": 1}`) |

### Мониторинг
| Метод | Эндпоинт | Описание |
|---|---|---|
| `GET` | `/health` | Пинг Ollama API и сервиса рендеринга `mmdc` |

---

## 🗄️ Структура хранилища данных (`./data`)

Все данные персистентны и сохраняются на примонтированном Docker-томе:

```
data/
└── projects/
    └── <project_id>/
        ├── project.json              # Метаданные, статус, warning-логи, версии диаграмм
        ├── research.md               # Исходный документ исследования
        ├── entities.json             # Извлеченная архитектурная модель системы
        └── diagrams/
            ├── system_context/
            │   ├── v0001.mmd
            │   ├── v0001.png
            │   ├── v0002.mmd         # Результат refine-запроса
            │   └── v0002.png
            ├── container_services/
            ├── data_flow_sequence/
            ├── data_model_erd/
            └── deployment_runtime/
```

- **Атомарность**: Запись файлов производится через временные файлы и атомарную замену (`os.replace`), исключая повреждение при сбоях.
- **Блокировки**: Каждая диаграмма защищена отдельным асинхронным локом — одновременные `refine`-запросы для одной схемы корректно сериализуются.

---

## 🧪 Запуск тестов и оценка качества (Eval)

### Запуск unit-тестов
В репозиторий включен полный набор автоматических тестов с моками для Ollama и Renderer:

```bash
docker compose --profile tools run --rm tests
```

Покрытие включает:
- Проверку очистки и валидации синтаксиса всех 5 типов схем (`test_sanitize.py`).
- Полный жизненный цикл генерации, цикла ремонта ошибок, версионирования, refine и revert (`test_engine.py`).
- Логику извлечения сущностей и метрик (`test_extract.py`, `test_engine.py`).
- Расчёт метрик оценки качества (`test_eval.py`).

### Запуск оценки на эталонном датасете (Eval)
Для запуска бенчмарка извлечения сущностей на реальном инференсе Ollama используется сервис `eval`:

```bash
# Прогон по всем кейсам
docker compose --profile tools run --rm eval

# Прогон конкретного кейса
docker compose --profile tools run --rm eval --case lavka
```

---

## ⚙️ Переменные окружения

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `OLLAMA_URL` | `http://192.168.1.20:11434` | Базовый URL API сервера Ollama |
| `OLLAMA_MODEL` | `gemma4:12b` | Архитектурная модель LLM |
| `OLLAMA_TIMEOUT` | `600` | Таймаут ожидания инференса в секундах |
| `OLLAMA_NUM_CTX` | `16384` | Размер контекстного окна LLM в токенах |
| `OLLAMA_NUM_PREDICT` | `4096` | Максимальное количество генерируемых токенов |
| `OLLAMA_CONCURRENCY`| `1` | Семафор параллельных вызовов LLM (для общего GPU) |
| `MAX_RESEARCH_CHARS`| `20000` | Лимит символов `research.md` перед умной обрезкой |
| `MAX_REPAIR_ATTEMPTS`| `2` | Количество попыток автопочинки синтаксиса схемы |
| `API_PORT` | `8088` | Порт публикации FastAPI на хосте |
| `DATA_DIR` | `/data` | Путь к общему каталогу данных внутри контейнера |
| `EVALS_DIR` | `/srv/evals` | Путь к директории с тестовыми кейсами для eval |
