# Archon Engine — ROADMAP

Что уже работает — `docs/README.ru.md`. Правила для исполнителя — `CLAUDE.md`, они обязательны.
Полные журналы прошлых фаз с ревью хранятся в git: фазы 0–3 — коммит `e3ea5ba`, фазы 3b–5 — коммит `4ca3b81` (`git show 4ca3b81:ROADMAP.md`).

**Состояние на 2026-10-17:** фазы 0–5 приняты, 265 тестов зелёные. Работают извлечение по чанкам (`gemma4:12b`), детерминированная генерация 5 диаграмм, refine/revert через патч entities, владельцы, токен, очередь job'ов и события. Цифры качества — `evals/BASELINE.md` §8–§9 (`baseline_v6.json`, `baseline_v7_long.json`). Бота Telegram нет.

Порядок: **6 → 7 → 8 → 9**. Фаза 6 приводит деплой в соответствие с кодом. Фаза 7 делает схемы читаемыми до того, как их увидят в Telegram. Фаза 8 — сам бот. Фаза 9 планируется по данным живого использования бота.

Формат задачи: **Цель** — **Файлы** — **Правило** — **Приёмка** — **Тесты** — **Не делать**. Одна задача = один коммит, diff до ~200 строк. Все числа и пороги уже выбраны ревьюером; если правило не сходится с кодом — записать в отчёт, не менять правило самостоятельно.

---

## Фаза 6 — Порядок

Цель фазы: запущенный сервис соответствует коду и README, расхождения README ↔ код закрыты.

### 6.1 Деплой и токен
- **Цель:** запущенный api собран из текущего кода, работает на `gemma4:12b`, авторизация включена.
- **Файлы:** только `.env` (не в git). Коммита нет — результат в отчёт.
- **Правило:**
  1. В `.env` добавить `ARCHON_API_TOKEN=<64 hex>`, сгенерированный `python3 -c "import secrets; print(secrets.token_hex(32))"`. Проверить `OLLAMA_MODEL=gemma4:12b`.
  2. `docker compose up -d --build renderer api`.
- **Приёмка** (вывод команд — в отчёт, сам токен не печатать):
  - `curl -s -o /dev/null -w '%{http_code}' 127.0.0.1:8088/health` → `200`;
  - `curl -s 127.0.0.1:8088/health` → `"status":"ok"`, Ollama и renderer `ok:true`;
  - `docker compose exec api printenv OLLAMA_MODEL` → `gemma4:12b`;
  - `curl -s -o /dev/null -w '%{http_code}' 127.0.0.1:8088/projects` → `401`; с `-H "Authorization: Bearer $ARCHON_API_TOKEN"` → `200`;
  - `docker compose --profile tools run --rm cli list` отрабатывает без 401.
- **Тесты:** нет (деплой).
- **Не делать:** не коммитить `.env`; не трогать `data/projects/*`; не менять код.

### 6.2 Лимит PNG доходит до renderer
- **Цель:** `MAX_PNG_WIDTH`/`MAX_PNG_HEIGHT` из README действительно настраиваются. Сейчас `docker-compose.yml` не передаёт их в renderer: значения из `.env` игнорируются, хотя README их описывает.
- **Файлы:** `docker-compose.yml`, `.env.example`.
- **Правило:** в сервис `renderer` добавить `environment:` с `MAX_PNG_WIDTH: ${MAX_PNG_WIDTH:-2400}` и `MAX_PNG_HEIGHT: ${MAX_PNG_HEIGHT:-4800}`. В `.env.example` — две строки с этими значениями и комментарием «предел PNG в renderer, px».
- **Приёмка:** `docker compose config` показывает обе переменные у `renderer`; после `docker compose up -d renderer` команда `docker compose exec renderer printenv MAX_PNG_WIDTH` выводит `2400`; тесты зелёные.
- **Тесты:** нет (конфигурация); существующий `test_real_renderer_caps_png_size_and_renders_svg` должен остаться зелёным.
- **Не делать:** не менять значения по умолчанию и `renderer/server.js`.

### 6.3 Расхождения README с кодом
- **Цель:** README не обещает того, чего нет.
- **Файлы:** `README.md`.
- **Правило:**
  1. Раздел «Тесты и оценка качества», абзац про `verify_phase3_live.py`: файл результата — `evals/results/phase3b_live_verification.json` (по умолчанию, переопределяется `VERIFY_OUT`), а не `phase3_live_verification.json`.
  2. Раздел «Хранилище (`./data`)»: после дерева добавить строку «`data/test_tmp/` — ручная песочница (скрипты ревью рендера и т. п.), код сервиса её не читает, в git не попадает; можно очистить».
  3. Таблица переменных: у `MAX_PNG_WIDTH` / `MAX_PNG_HEIGHT` дописать «(сервис `renderer`)».
- **Приёмка:** `grep -n "phase3b_live_verification" README.md` находит строку в разделе тестов; `grep -n "data/test_tmp" README.md` — строку в разделе хранилища.
- **Тесты:** нет.
- **Не делать:** не переписывать другие разделы README.

**AC 6:** все команды приёмки 6.1–6.3 выполнены, их вывод — в отчёте; 265 тестов зелёные.

---

## Фаза 7 — Читаемость схем

Цель фазы: каждая схема в PNG читается без зума. Метрика и замер «до» — `evals/render_review/BEFORE.md`.
- **Масштаб текста** = ширина PNG / (2 × ширина `viewBox` SVG). При `0.5` шрифт 16 px CSS = 16 px PNG, это порог читаемости.
- Сейчас 16 из 40 схем ниже порога. Хуже всех — `data_flow_sequence` (0.25–0.43 во всех кейсах), а не `container_services`.

Без LLM и без изменений извлечения: только `api/app/render/`, `renderer/` и тесты.

Решения ревьюера по замеру (обоснование в `BEFORE.md`):
- в mmdc 12.0.0 нет `-w`, окно 800 px снимается конфигом `useMaxWidth: false`;
- `container_services` остаётся `flowchart TB`: LR проверен, текст падает до ×0.45–0.59;
- длинная высота TB при полном масштабе текста допустима: в Telegram PNG уходит документом и прокручивается.

### 7.1 Инструмент замера в репозитории
- **Цель:** замер «до/после» воспроизводится одной командой, а не ручным скриптом из `data/test_tmp`.
- **Файлы:** `evals/render_review/render_review.py` (новый), `evals/render_review/README.md` (новый, до 20 строк: как запускать).
- **Правило:**
  - Источники entities — как в `data/test_tmp/review_render/render_all.py`: `runs[0]` из `/srv/evals/results/baseline_v7_long.json` для `long_document`, `long_logistics` и из `/srv/evals/results/baseline_v6.json` для остальных 6 кейсов.
  - Для каждой из 40 схем: `render_diagram` → `sanitize.clean` → `sanitize.validate`; записать `.mmd` в `/data/test_tmp/review_render/<кейс>/<тип>.mmd`.
  - Рендерить **через HTTP renderer** (`app.renderer_client.RendererClient`, `RENDERER_URL`), чтобы работала логика `server.js`: в `.png` и в `.svg`.
  - Масштаб = `png_w / (2 × viewBox_w)`, где `viewBox_w` — третье число атрибута `viewBox` первого `<svg>`.
  - Вывод: markdown-таблица `| Кейс | Диаграмма | PNG, px | viewBox, px | Масштаб текста |` в stdout и в `/data/test_tmp/review_render/sizes.md`. Последняя строка — «ниже 0.5: N из 40»; масштаб < 0.5 помечать ⚠.
  - Запуск: `docker compose up -d renderer && docker compose --profile tools run --rm --no-deps -T tests python /srv/evals/render_review/render_review.py`.
- **Приёмка:** на текущем коде (до 7.2) размеры PNG совпадают с колонкой «PNG сейчас» в `BEFORE.md` ±4 px, масштаб — с колонкой «Масштаб текста сейчас» ±0.03, итог «ниже 0.5: 16 из 40». Таблицу приложить к отчёту.
- **Тесты:** pytest не нужен (инструмент замера, не логика сервиса); приёмка — воспроизведение `BEFORE.md`.
- **Не делать:** не менять `api/app/*`; не запускать Ollama; не писать в `evals/` из контейнера (там read-only mount).

### 7.2 Естественный размер вместо окна 800 px
- **Цель:** широкие схемы рисуются в естественном размере и ужимаются только существующим лимитом 2400×4800.
- **Файлы:** `renderer/mermaid-config.json` (новый), `renderer/Dockerfile`, `renderer/server.js`, `api/tests/test_render.py`, `README.md` (строка про PNG в таблице REST).
- **Правило:**
  - `renderer/mermaid-config.json`: `{"flowchart": {"useMaxWidth": false}, "sequence": {"useMaxWidth": false}, "er": {"useMaxWidth": false}}`.
  - `Dockerfile`: `COPY mermaid-config.json /mermaid-config.json`.
  - `server.js`: `const MERMAID_CFG = process.env.MERMAID_CONFIG || '/mermaid-config.json';` и `'-c', MERMAID_CFG` в аргументах `mmdc()` для всех форматов (png и svg).
  - Алгоритм лимита (`render()`, `-s 2`, `MAX_W`/`MAX_H`, множитель 0.99, минимум 0.25) не менять.
- **Приёмка:**
  - `docker compose build renderer && docker compose up -d renderer`, затем инструмент 7.1;
  - масштаб каждой схемы — как в колонке «Ожидаемо после 7.2» в `BEFORE.md` ±0.05;
  - ни один PNG не больше 2400×4800;
  - таблица — в `evals/render_review/AFTER_7.2.md`; тесты зелёные.
- **Тесты** (в `test_render.py`, маркер `render`, через настоящий renderer, по образцу `test_real_renderer_caps_png_size_and_renders_svg`):
  - `flowchart LR` из 8 узлов `N{i}["Service number {i} with a long label"]` цепочкой → PNG шириной `> 1600` и `≤ 2400` (сейчас ширина упирается в 1568);
  - SVG той же схемы не содержит `width="100%"`.
- **Не делать:** не добавлять `-w` (в mmdc 12.0.0 его нет); не менять `-s 2` и пределы; не трогать генераторы в `api/app/render/`.

### 7.3 Подписи рёбер container_services
- **Цель:** подписи короткие и не режутся посреди слова, широкие схемы сужаются.
- **Файлы:** `api/app/render/utils.py`, `api/app/render/container_services.py`, `api/tests/test_render.py`, `README.md` (строка `container_services` в таблице «Генерация диаграмм»).
- **Правило:**
  - В `utils.py` добавить `short_protocol(p: str) -> str`: `p.split(",")[0].strip()`. Протоколы склеиваются через `", "` в `entities_check.deduplicate_relations`.
  - В `utils.py` добавить `short_text(s: str, limit: int = 24) -> str`: взять часть до первого `"; "` (описания тоже склеиваются через `"; "`) и `strip()`. Если длина ≤ `limit` — вернуть как есть. Иначе обрезать до `limit` символов, затем по последнему пробелу (если он есть), убрать хвостовые знаки `,.;:/-` и пробелы, добавить `…` (U+2026). Пример: `"Отправка заказов и просмотр каталога"` → `"Отправка заказов и…"`.
  - В `render_container_services` подпись ребра:
    - `short_protocol(r.protocol)`;
    - плюс `" / " + short_text(r.description)`, **только если `len(entities.relations) <= 8`** и описание не пустое;
    - `interaction` в подпись не выводить никогда (стиль стрелки уже показывает async);
    - пустая подпись → ребро без `|"…"|`, как сейчас.
- **Приёмка:**
  - инструмент 7.1: масштаб `container_services` — как в колонке «Ожидаемо после 7.2 + 7.3/7.4» в `BEFORE.md` ±0.05;
  - `grep -h -o '|"[^"]*"|' /data/test_tmp/review_render/*/container_services.mmd | grep -c '\.\.\."'` → `0`;
  - таблица — в `evals/render_review/AFTER_7.3.md`.
- **Тесты:**
  - 9 связей с описаниями → ни в одной подписи нет `" / "`;
  - 3 связи, описание `"Отправка заказов и просмотр каталога"` → подпись `"HTTPS / Отправка заказов и…"`;
  - `protocol="gRPC/REST, gRPC"` → `"gRPC/REST"`;
  - описание `"Публикация события; Повтор при сбое"` при ≤ 8 связях → `"… / Публикация события"`;
  - старый тест `test_container_services_sanitizes_tech_labels_and_truncates_edge_descriptions` (проверка `"This is a very long edge description ..."`) переписать под новое правило.
- **Не делать:** не менять направление `flowchart TB`; не менять `entities_check.py` и извлечение; не трогать другие диаграммы.

### 7.4 Перенос сообщений в sequence
- **Цель:** `data_flow_sequence` перестаёт быть самой нечитаемой схемой.
- **Файлы:** `renderer/mermaid-config.json`, `api/tests/test_render.py`.
- **Правило:** в `"sequence"` добавить `"wrap": true, "width": 180`, итог: `"sequence": {"useMaxWidth": false, "wrap": true, "width": 180}`. Код генератора `data_flow_sequence.py` не менять.
- **Приёмка:** инструмент 7.1 → масштаб `data_flow_sequence` как в колонке «Ожидаемо после 7.2 + 7.3/7.4» ±0.05; таблица — в `evals/render_review/AFTER_7.4.md`.
- **Тесты** (маркер `render`, настоящий renderer): `sequenceDiagram` из двух участников и одного сообщения из 200 символов (слова через пробел) → PNG шириной `< 1600` (без переноса — больше 2300). Если на настоящем mermaid порог 1600 не выполняется, записать фактическую ширину с переносом и без него в отчёт и поставить порог посередине между ними; config при этом не подбирать.
- **Не делать:** не вставлять `<br/>` в сообщения в коде; не менять `width` у других типов.

### 7.5 Мусор в подписях
- **Цель:** в узлах и рёбрах нет `(Python (implied))`, `Webhook / webhook` и склейки протоколов.
- **Файлы:** `api/app/render/utils.py`, `api/app/render/container_services.py`, `api/app/render/system_context.py`, `api/tests/test_render.py`.
- **Правило:**
  - `utils.clean_tech(t: str) -> str`: повторять `re.sub(r"\s*\([^()]*\)", "", t)`, пока строка меняется, затем схлопнуть пробелы и `strip()`. Примеры: `"Python (implied)"` → `"Python"`, `"PostgreSQL 16 (Patroni, PgBouncer)"` → `"PostgreSQL 16"`. В `container_services.render_node` применять к `comp.tech` **до** существующих проверок «tech совпадает с именем» и «заглушка».
  - `system_context`, подпись одной связи до агрегации: `short_protocol(r.protocol)`. Плюс `" / " + r.interaction`, только если `interaction` не в `("calls", "publishes", "consumes")` **и** `interaction.lower() != short_protocol(r.protocol).lower()`.
  - `system_context`, агрегированное ребро: уникальные подписи без учёта регистра, в порядке появления. Первые 2 через `", "`; если уникальных больше 2 — дописать `" +N"`, где N — число остальных.
- **Приёмка:** после инструмента 7.1 команды `grep -l "implied" /data/test_tmp/review_render/*/*.mmd` и `grep -l "Webhook / webhook" /data/test_tmp/review_render/*/*.mmd` ничего не выводят; таблица — в `evals/render_review/AFTER.md` (итог фазы).
- **Тесты:**
  - `tech="Python (implied)"` → узел `Payment Worker<br/>(Python)`;
  - `protocol="Webhook", interaction="webhook"` → `system_context` подпись `"Webhook"`;
  - агрегирование протоколов `["FIX/FAST, FIX 4.4 over SSL/TLS", "HTTPS", "https", "gRPC", "AMQP"]` на одном ребре → `"FIX/FAST, HTTPS +2"`;
  - `tech="(implied)"` → узел без скобок с tech.
- **Не делать:** не менять `deduplicate_relations` и данные entities (в entities склейка остаётся, укорачивается только отображение); не трогать ERD, sequence, deployment.

**AC 7:**
- `evals/render_review/AFTER.md` (инструмент 7.1 на итоговом коде): на 6 коротких кейсах 0 из 30 схем ниже 0.5; на длинных — не больше 1 из 10 и все ≥ 0.4 (по эксперименту ожидается `long_logistics/deployment_runtime` ≈ 0.42);
- 40/40 схем валидны, все PNG ≤ 2400×4800;
- тесты зелёные, README обновлён в строках, указанных в задачах;
- в отчёте — 3 PNG «до/после» на выбор ревьюера: `lavka/container_services`, `long_document/container_services`, `lavka/data_flow_sequence` (пути в `data/test_tmp`).

---

## Фаза 8 — Telegram-бот

**Решения ревьюера:**
- Бот живёт **в этом репозитории**, каталог `bot/`, отдельный сервис compose `bot` (profile `bot`). Причины:
  - api слушает только `127.0.0.1` хоста, а бот в той же compose-сети ходит на `http://api:8000` без открытия порта;
  - контракт API и клиент меняются одним коммитом;
  - тесты запускаются тем же способом.
- Python 3.12, `aiogram` 3.x и `httpx`. Версию aiogram закрепить `==` на последнем релизе 3.x, вышедшем не менее 2 недель назад на момент задачи 8.1, и записать её в отчёт.
- Telegram — long polling (`getUpdates`), без вебхука: публичного адреса нет.
- События Archon — **поллинг** `GET /projects/{id}/events?after=n`, `callback_url` не используется.
- Владелец = `tg:<chat_id>`. Токен API — `ARCHON_API_TOKEN` из того же `.env`.
- Доступ: `TELEGRAM_ALLOWED_CHATS` — chat id через запятую. **Пустой список = доступ закрыт всем**: бот отвечает «доступ закрыт, ваш chat_id: N», чтобы администратор мог его добавить. GPU общая, бот приватный.
- Состояния на диске нет. «Текущий проект» чата — в памяти; если его нет — самый новый проект владельца по `created_at` из `GET /projects`. После рестарта выбор сбрасывается к самому новому, это допустимо.
- Структура `bot/archon_bot/`:
  - `config.py` — env;
  - `api.py` — `ArchonClient` на httpx, без aiogram;
  - `flows.py` — сценарии без aiogram; работают через интерфейс `Messenger` (`send_text`, `edit_text`, `send_document`);
  - `tg.py` — тонкие aiogram-хендлеры и реализация `Messenger`;
  - `__main__.py`.
  - Тесты `bot/tests/` используют `httpx.MockTransport` и фейковый `Messenger`, без сети и без Telegram.

### 8.1 Каркас бота
- **Цель:** сервис `bot` собирается, стартует, отвечает на `/start` и соблюдает allowlist.
- **Файлы:** `bot/Dockerfile`, `bot/requirements.txt`, `bot/pytest.ini`, `bot/archon_bot/{__init__,__main__,config,tg}.py`, `bot/tests/{__init__,test_config}.py`, `docker-compose.yml` (сервисы `bot`, profile `bot`, и `bot-tests`, profile `tools`), `.env.example`.
- **Правило:**
  - env: `TELEGRAM_BOT_TOKEN` (обязателен), `TELEGRAM_ALLOWED_CHATS` (по умолчанию пусто), `ARCHON_URL` (по умолчанию `http://api:8000`), `ARCHON_API_TOKEN`, `BOT_POLL_INTERVAL` (по умолчанию `3`, секунды), `BOT_JOB_TIMEOUT` (по умолчанию `1800`, секунды).
  - Без `TELEGRAM_BOT_TOKEN` — выход с понятной ошибкой.
  - `/start` и `/help` — текст из 8.6 (пока заглушка в 3 строки).
  - Чат вне allowlist на любое сообщение получает «Доступ закрыт. Ваш chat_id: N».
- **Приёмка:** `docker compose --profile tools run --rm bot-tests` зелёный; `docker compose --profile bot config` валиден.
- **Тесты:** разбор `TELEGRAM_ALLOWED_CHATS` (`""` → пусто, `"1, 2"` → `{1, 2}`, мусор → ошибка конфигурации); проверка доступа: пусто → отказ, есть в списке → да.
- **Не делать:** не трогать `api/`; не добавлять БД или файлы состояния.

### 8.2 Клиент API
- **Цель:** все вызовы Archon, нужные боту, в одном классе с понятными ошибками.
- **Файлы:** `bot/archon_bot/api.py`, `bot/tests/test_api.py`.
- **Правило:**
  - `ArchonClient(base_url, api_token, http=None)`; методы принимают `owner: str` и шлют `Authorization: Bearer …` и `X-Archon-Owner`.
  - Методы:
    - `create_from_file(owner, prompt, filename, content: bytes) -> (project_id, job_id)` — `POST /projects/upload`;
    - `list_projects`, `get_project`, `get_job`, `events(owner, pid, after) -> (events, last)`;
    - `png(owner, pid, dtype) -> bytes`;
    - `refine(owner, pid, instruction) -> job_id`, `revert(owner, pid, version) -> job_id`;
    - `history(owner, pid)`.
  - Ошибки — исключение `ArchonError(status, user_message)`. Тексты:

    | HTTP | Текст |
    |---|---|
    | 401 | «Бот настроен неверно (токен API)» |
    | 404 | «Проект не найден» |
    | 409 | «Проект сейчас занят — дождитесь окончания текущей задачи» |
    | 413 | «Файл больше 1 МБ» |
    | 429 | «У вас уже 2 задачи в очереди — дождитесь их окончания» |
    | 400/422 | `detail` из ответа |
    | 5xx и ошибки соединения | «Сервис недоступен, попробуйте позже» |
- **Приёмка:** тесты зелёные.
- **Тесты:** на каждый метод через `httpx.MockTransport`: путь, метод, оба заголовка, разбор ответа; на каждую строку таблицы ошибок.
- **Не делать:** не вызывать `?wait=true`; не использовать `callback_url`.

### 8.3 Ожидание job'а по событиям
- **Цель:** бот показывает прогресс и узнаёт о завершении job'а без вебхука.
- **Файлы:** `bot/archon_bot/flows.py`, `bot/tests/test_wait.py`.
- **Правило:**
  - `wait_job(api, msgr, owner, pid, job_id, progress_msg) -> dict | None`: каждые `BOT_POLL_INTERVAL` с вызывать `events(after=last)`.
  - На `stage_started` с этим `job_id` — `edit_text(progress_msg, …)`, только если текст изменился. Тексты стадий:

    | Стадия | Текст |
    |---|---|
    | `extract_system` | «Читаю документ: компоненты» |
    | `extract_relations` | «Связи» |
    | `extract_data` | «Модель данных» |
    | `extract_scenarios` | «Сценарии» |
    | `extract_deployment` | «Развёртывание» |
    | `localize_labels` | «Перевод подписей» |
    | `patch` | «Применяю правку» |
    | `render` | «Рисую диаграммы» |

    Неизвестная стадия — без изменения текста.
  - На `job_done` с этим `job_id` вернуть `get_job(...)`.
  - По истечении `BOT_JOB_TIMEOUT` — `None` и сообщение «Задача идёт дольше 30 минут. Проверьте позже: /status».
- **Приёмка:** тесты зелёные.
- **Тесты:**
  - последовательность событий с чужим `job_id` в середине — чужие игнорируются;
  - `after` растёт;
  - повторная стадия не редактирует сообщение второй раз;
  - таймаут с фейковыми часами (интервал и время передать параметрами).
- **Не делать:** не опрашивать `GET /jobs/{id}` в цикле вместо событий; не держать цикл внутри хендлера — запуск через `asyncio.create_task`.

### 8.4 Создание проекта из документа и выдача 5 PNG
- **Цель:** пользователь присылает `.md` и получает 5 схем документами.
- **Файлы:** `bot/archon_bot/flows.py`, `bot/archon_bot/tg.py`, `bot/tests/test_create.py`.
- **Правило:**
  - Принимать документ с расширением `.md` или `.txt` и размером ≤ 1 000 000 байт; иначе ответ «Пришлите .md или .txt до 1 МБ».
  - `prompt` = подпись к документу; если её нет — `"Архитектура системы по документу <имя файла>"`.
  - Сообщение прогресса: «Принято, проект <id>. В очереди: <position>». `position` берётся из `get_job`.
  - Затем `wait_job`, и после `done` — `get_project`. Для каждой диаграммы в порядке `system_context, container_services, data_flow_sequence, data_model_erd, deployment_runtime`:
    - статус `ready` → `send_document(png, filename=f"{type}.png", caption=<русское название>)`;
    - остальные — одним сообщением «Не построены: <тип> — <первая строка last_error>».
  - Русские названия: «Контекст системы», «Контейнеры и сервисы», «Поток данных», «Модель данных», «Развёртывание».
  - При `failed` job — текст `error`.
  - Созданный проект становится текущим для чата.
- **Приёмка:** тесты зелёные.
- **Тесты:**
  - полный сценарий на фейках: 4 ready + 1 failed → 4 документа и одно сообщение со списком;
  - отказ по расширению и размеру;
  - подпись по умолчанию;
  - 429 при создании → текст из 8.2.
- **Не делать:** не слать PNG как photo (Telegram пережимает картинку); не слать SVG/MMD.

### 8.5 Правка, откат, история, выбор проекта
- **Цель:** минимальный цикл работы с проектом в чате.
- **Файлы:** `bot/archon_bot/flows.py`, `bot/archon_bot/tg.py`, `bot/tests/test_commands.py`.
- **Правило:**
  - `/refine <текст>` и любое текстовое сообщение без `/` → refine текущего проекта. После `done`:
    - если `changed=false` — «Изменений нет: <summary>»;
    - иначе — сообщение `summary`, затем PNG из `rendered_diagrams` по правилу 8.4, затем «Не перерисованы: …» по `unrendered_diagrams`, если список не пуст.
  - `/history` — последние 10 версий entities: `vN — <instruction до 60 символов или «исходная»>`.
  - `/revert N` — откат entities, после `done` — как refine. `N` не число → «Использование: /revert <номер версии>».
  - `/projects` — 10 последних проектов владельца: `<id> — <name> — <status>`, текущий отмечен `•`.
  - `/use <id>` — сделать текущим (проверка через `get_project`).
  - `/status` — статус текущего проекта, статусы 5 диаграмм и активный job с позицией, если он есть.
  - Нет текущего проекта и нет ни одного проекта у владельца — «Сначала пришлите документ .md».
- **Приёмка:** тесты зелёные.
- **Тесты:** каждый пункт правила на фейках, включая `changed=false`, `unrendered_diagrams`, 409 при refine во время job'а, `/use` чужого id → «Проект не найден».
- **Не делать:** не добавлять ручную правку отдельной диаграммы, reattach, regenerate — это после живых тестов.

### 8.6 Документация и живой прогон
- **Цель:** бот запускается по README, сценарий проверен на настоящем Telegram.
- **Файлы:** `README.md` (раздел «Telegram-бот»: запуск, переменные, команды; строка статуса), `.env.example`, текст `/help` в `tg.py`.
- **Правило:**
  - Запуск: `docker compose --profile bot up -d --build bot`.
  - Живой прогон делает **пользователь** (нужны токен бота и его chat_id). Исполнитель готовит в отчёте чек-лист:
    1. `/start`;
    2. отправка `samples/research.md`;
    3. 5 PNG;
    4. «Замени RabbitMQ на Kafka»;
    5. `/history`;
    6. `/revert 1`;
    7. `/projects`;
    8. чат вне allowlist.
  - Без токена бота живой прогон помечается «не выполнен», без выдуманных результатов.
- **Приёмка:** `docker compose --profile tools run --rm bot-tests` и тесты api зелёные; README-раздел есть; чек-лист в отчёте.
- **Тесты:** нет новых.
- **Не делать:** не добавлять вебхуки, HMAC и прочие пункты бэклога.

**AC 8:** тесты бота и api зелёные; бот проходит чек-лист 8.6 на живом Telegram (отмечает пользователь); `ARCHON_API_TOKEN` используется, `X-Archon-Owner = tg:<chat_id>`.

---

## Фаза 9 — Качество извлечения на длинных документах (после живых тестов бота)

Детальные задачи пишутся после фазы 8 по реальным документам пользователей. Известные проблемы на сейчас (`evals/results/baseline_v7_long.json`, `long_document`, ×3):
- дубли томов при слиянии чанков: `pg_ledger_data` и `db_data` на одном `/var/lib/postgresql/data`, `redis_data`/`redis_cache_data`, `kafka_data`/`kafka_stream_data`;
- precision таблиц 0.73 и FK-связей 0.55 (не разбирались);
- recall связей 0.81 — цена лексического фильтра 5.3b (`evals/BASELINE.md` §9); направление — сопоставление по синонимам и алиасам вместо слов.

Каждое изменение — с eval `--repeat 3` на обоих длинных кейсах и сравнением с `baseline_v7_long.json`.

---

## Бэклог (не планировать без решения ревьюера)
- HMAC-подпись вебхука и allowlist хостов для `callback_url` — нужны только если вебхуки понадобятся внешнему клиенту (бот в фазе 8 их не использует).
- Ротация `events.jsonl` и `jobs/`, выгрузка завершённых job'ов из памяти.
- `long_logistics/deployment_runtime` после фазы 7 ожидается с масштабом 0.42: 12 контейнеров в одной сети дают строку шириной 5720 px.

---

## Журнал

### Отчёт: фаза 6 — Деплой и README

**Итог:** 6.2 и 6.3 выполнены и закоммичены. 6.1 выполнена, кроме одного пункта приёмки: `cli list` отвечает 401 (причина ниже, не обходилась).

**Сделано**
- **6.1 (без коммита):** в `.env` добавлен `ARCHON_API_TOKEN` (64 hex, сгенерирован `secrets.token_hex(32)`; значение нигде не выведено). `OLLAMA_MODEL=gemma4:12b` уже стоял. Выполнено `docker compose up -d --build renderer api`.
- **6.2 (`aa095ab`):** в сервис `renderer` в `docker-compose.yml` добавлен `environment:` с `MAX_PNG_WIDTH`/`MAX_PNG_HEIGHT` (дефолты 2400/4800), в `.env.example` — две строки с комментарием.
- **6.3 (`6edeff1`):** в README исправлен путь результата `verify_phase3_live.py` (`phase3b_live_verification.json`, переопределяется `VERIFY_OUT`), добавлена строка про `data/test_tmp/` в раздел «Хранилище», у `MAX_PNG_*` дописано «(сервис `renderer`)». Перед записью проверено: сервисный код не упоминает `test_tmp`, каталог под `data/*` в `.gitignore`, дефолт `VERIFY_OUT` в `verify_phase3_live.py` — `phase3b_live_verification.json`.

**Команды приёмки 6.1 — фактический вывод (финальное состояние, после 6.2)**
- `curl -s -o /dev/null -w '%{http_code}' 127.0.0.1:8088/health` → `200` ✓
- `curl -s 127.0.0.1:8088/health` → `{"status":"ok","ollama":{"ok":true,"detail":"ok"},"renderer":{"ok":true,"detail":"ok"}}` ✓
- `docker compose exec api printenv OLLAMA_MODEL` → `gemma4:12b` ✓
- `curl -s -o /dev/null -w '%{http_code}' 127.0.0.1:8088/projects` → `401` ✓; с `Authorization: Bearer <token>` → `200` ✓; с неверным токеном → `401` ✓
- `docker compose --profile tools run --rm cli list` → **`HTTP 401: {"detail":"invalid or missing API token"}`, exit 1 ✗** (ожидалось: список без 401)

**Состояние до деплоя** (для сравнения): `/health` → `{"status":"degraded","ollama":{"ok":false,"detail":"model qwen3.5:9b not found on server"},...}`; `/projects` без токена → `200` (авторизация была выключена, в `.env` токена не было). Запущенный api стоял со старым окружением (`OLLAMA_MODEL=qwen3.5:9b`), на сервере Ollama такой модели нет; `gemma4:12b` там есть.

**Отклонение: `cli list` даёт 401. Причина установлена, не исправлена.** Образ `archon-engine-cli:latest` собран 7 дней назад (`docker images`), до того, как в `api/app/cli.py` появилась отправка заголовка `Authorization` (фаза 4.2). В этом образе `cli.py` не содержит `ARCHON_API_TOKEN` (проверено `docker run --rm --entrypoint sh archon-engine-cli -c 'grep ...'`), а в `api/app/cli.py` на диске он есть. Переменная до контейнера `cli` доходит (длина 64, как в api). Команда `docker compose up -d --build renderer api` образ `cli` не пересобирает, а правило 6.1 и `CLAUDE.md` пересборку `cli` не перечисляют. По инструкции обходным путём не чинил. Предлагаемое исправление одной командой, на решение ревьюера: `docker compose --profile tools build cli`, после чего `cli list` должен пройти. Также стоит добавить `cli` в список пересборки в `CLAUDE.md`.

**Известные проблемы**
- Образ `cli` отстаёт от кода при `up --build renderer api` (см. выше).
- `.env` содержит токен; `.env` в `.gitignore`, в git не попадает. Токен не менялся после генерации.
- Тесты: 265 passed перед каждым коммитом (`aa095ab`, `6edeff1`).

**Коммиты**
- `aa095ab` phase 6.2: pass MAX_PNG_WIDTH/MAX_PNG_HEIGHT to the renderer service
- `6edeff1` phase 6.3: README matches the code (phase3b live result path, data/test_tmp, renderer PNG limits)
- `docs(phase 6): report` — этот отчёт (коммит ниже)


### REVIEW: фаза 6 (2026-10-17) — фаза 6 принята

Проверено ревьюером: `/health` → `ok` (Ollama и renderer), `/projects` без токена → 401, `renderer` получает `MAX_PNG_WIDTH=2400`/`MAX_PNG_HEIGHT=4800`, README-правки соответствуют коду. Коммиты `aa095ab`, `6edeff1`, `9ef61a2` приняты.
- Отклонение по `cli list` (401) — пробел плана, а не исполнителя: правило 6.1 не включало пересборку образа `cli`. Ревьюер выполнил `docker compose --profile tools build cli`, после чего `cli list` проходит (`5c0f4aff6ff0 ready Лавка`). В `CLAUDE.md` добавлена строка о пересборке CLI. Отказ чинить обходным путём и точная диагностика — правильное поведение.


### Отчёт: фаза 7 — Читаемость схем

**Итог:** все пять задач (7.1–7.5) выполнены и закоммичены, AC 7 выполнен по файлу `evals/render_review/AFTER.md`. Тесты: 278 passed перед последним коммитом (было 265; добавлено 13 тестов). Ollama не запускалась, `api/app/extract.py`, `entities_check.py`, `chunking.py`, промпты, `-w` и `LR` не трогал, `data/projects/*` не трогал.

**Сделано**
- **7.1 (`f361bda`):** `evals/render_review/render_review.py` + `README.md`. Рендерит 40 схем через HTTP renderer, считает масштаб, `--compare now|7.2|7.3|7.4` сверяет с `BEFORE.md`. Воспроизводит `BEFORE.md`: размеры PNG совпали во всех 40 схемах (`evals/render_review/REPRODUCTION_7.1.md`), расхождений масштаба больше ±0.03 нет, «ниже 0.5: 16 из 40».
- **7.2 (`f18affe`):** `renderer/mermaid-config.json` (`useMaxWidth: false` для flowchart, sequence, er), `COPY` в Dockerfile, флаг `-c` в `server.js` для png и svg; лимит 2400×4800 не менялся. Тест `test_real_renderer_draws_wide_flowchart_at_natural_width`: до правки 1568 px (падал), после — больше 1600 и ≤ 2400. Масштаб 40 из 40 совпал с колонкой «Ожидаемо после 7.2» (±0.05; `AFTER_7.2.md`).
- **7.3 (`286f020`):** `short_protocol`, `short_text` (в `utils.py`), подписи рёбер `container_services`: первый протокол, при ≤ 8 связях — первая фраза описания ≤ 24 символа, обрезка по слову с «…», `interaction` не выводится. Тесты написаны до реализации (падали на старом коде); старый тест на «...» переписан. В подписях `container_services` `...` — 0 (`grep`). Масштаб `container_services` совпал с «Ожидаемо после 7.2 + 7.3» (`AFTER_7.3.md`, 0 расхождений).
- **7.4 (`8b38cc5`):** в `renderer/mermaid-config.json` для sequence `wrap: true, width: 180`. Тест `test_real_renderer_wraps_long_sequence_message` (200-символьное сообщение): **без переноса 2375 px** (после лимита; натуральная больше 2300, падал), **с переносом 1020 px**. Порог 1600 выполнен, середину не подбирал, конфиг не менял. Масштаб `data_flow_sequence` совпал с «Ожидаемо после 7.2 + 7.4» (`AFTER_7.4.md`, 0 расхождений).
- **7.5 (`cbcf8b5`):** `clean_tech` (в `utils.py`) применяется к `comp.tech` в `render_node` до проверок; на рёбрах `system_context` interaction добавляется только если не в (`calls`, `publishes`, `consumes`) и не равен протоколу без регистра; агрегированные подписи уникальны без учёта регистра, первые две через «, », остальные — «+N». Тесты: 4, падали на старом коде. `grep implied` и `grep "Webhook / webhook"` по всем `.mmd` — пусто.

**Сравнение с BEFORE** (`evals/render_review/AFTER.md`, `BEFORE.md`):
- **Схем ниже 0.5: до 16 из 40, после 1 из 40.** Единственная — `long_logistics/deployment_runtime` 0.42 (ожидаемо по ROADMAP).
- AC 7 по `AFTER.md`: на 6 коротких кейсах 0 из 30 ниже 0.5 ✓; на длинных 1 из 10 ниже 0.5, минимум 0.42 (не ниже 0.4) ✓; 40 из 40 валидны ✓; максимальный PNG 2377×3973, все в пределах 2400×4800 ✓.

| Кейс | Диаграмма | PNG до, px | PNG после, px | Масштаб до | Масштаб после |
|---|---|---|---|---|---|
| hr_booking | container_services | 1568×2918 | 1734×3360 | 0.76 | 1.00 |
| hr_booking | data_flow_sequence | 1568×324 | 2377×890 | 0.25 ⚠ | 0.56 |
| hr_booking | data_model_erd | 1032×2546 | 1032×2546 | 1.00 | 1.00 |
| hr_booking | deployment_runtime | 1568×1092 | 2376×1653 | 0.56 | 0.84 |
| hr_booking | system_context | 1568×448 | 1822×520 | 0.86 | 1.00 |
| iot_streaming | container_services | 1568×1334 | 2377×2853 | 0.41 ⚠ | 0.92 |
| iot_streaming | data_flow_sequence | 1568×398 | 2376×996 | 0.43 ⚠ | 0.98 |
| iot_streaming | data_model_erd | 1568×888 | 2376×1345 | 0.62 | 0.94 |
| iot_streaming | deployment_runtime | 1568×906 | 2376×1372 | 0.46 ⚠ | 0.69 |
| iot_streaming | system_context | 1568×658 | 1922×808 | 0.82 | 1.00 |
| lavka | container_services | 1568×2476 | 2058×3432 | 0.67 | 1.00 |
| lavka | data_flow_sequence | 1568×446 | 2376×1026 | 0.34 ⚠ | 0.71 |
| lavka | data_model_erd | 1264×1868 | 1264×1868 | 1.00 | 1.00 |
| lavka | deployment_runtime | 1568×1186 | 2377×1796 | 0.61 | 0.92 |
| lavka | system_context | 1568×394 | 1938×516 | 0.76 | 1.00 |
| long_document | container_services | 1568×1038 | 2376×1918 | 0.27 ⚠ | 0.56 |
| long_document | data_flow_sequence | 1568×424 | 2377×976 | 0.28 ⚠ | 0.56 |
| long_document | data_model_erd | 1568×2624 | 2376×3973 | 0.53 | 0.80 |
| long_document | deployment_runtime | 1568×1414 | 2376×2139 | 0.35 ⚠ | 0.54 |
| long_document | system_context | 1568×1440 | 1454×1392 | 1.00 | 1.00 |
| long_logistics | container_services | 1568×1406 | 2377×3275 | 0.31 ⚠ | 0.84 |
| long_logistics | data_flow_sequence | 1568×400 | 2377×826 | 0.31 ⚠ | 0.56 |
| long_logistics | data_model_erd | 1184×2626 | 1184×2626 | 1.00 | 1.00 |
| long_logistics | deployment_runtime | 1568×554 | 2377×839 | 0.27 ⚠ | 0.42 ⚠ |
| long_logistics | system_context | 1568×682 | 2080×938 | 0.72 | 1.00 |
| media_streaming | container_services | 1568×2212 | 2076×3546 | 0.55 | 1.00 |
| media_streaming | data_flow_sequence | 1568×392 | 2376×926 | 0.30 ⚠ | 0.63 |
| media_streaming | data_model_erd | 1334×1868 | 1334×1868 | 1.00 | 1.00 |
| media_streaming | deployment_runtime | 1568×1102 | 2376×1668 | 0.53 | 0.80 |
| media_streaming | system_context | 1568×440 | 1778×498 | 0.88 | 1.00 |
| monolith_db | container_services | 1568×1432 | 1860×2182 | 0.57 | 1.00 |
| monolith_db | data_flow_sequence | 1568×366 | 2375×944 | 0.33 ⚠ | 0.72 |
| monolith_db | data_model_erd | 1034×2186 | 1034×2186 | 1.00 | 1.00 |
| monolith_db | deployment_runtime | 1568×986 | 2200×1384 | 0.71 | 1.00 |
| monolith_db | system_context | 1568×614 | 1654×646 | 0.95 | 1.00 |
| saas_multitenant | container_services | 1568×2090 | 2376×3664 | 0.49 ⚠ | 0.98 |
| saas_multitenant | data_flow_sequence | 1568×316 | 2376×912 | 0.26 ⚠ | 0.63 |
| saas_multitenant | data_model_erd | 1568×1794 | 1772×2026 | 0.88 | 1.00 |
| saas_multitenant | deployment_runtime | 1568×952 | 2377×1443 | 0.46 ⚠ | 0.70 |
| saas_multitenant | system_context | 1568×624 | 2038×844 | 0.74 | 1.00 |

Ниже 0.5: до 16 из 40, после 1 из 40.

**Три PNG для глазной проверки** (файлы последнего прогона, `AFTER.md`-состояние):
- `data/test_tmp/review_render/lavka/container_services.png`
- `data/test_tmp/review_render/long_document/container_services.png`
- `data/test_tmp/review_render/lavka/data_flow_sequence.png`

«До»-версии этих картинок не сохранены: замер 7.1 перезаписал файлы в `data/test_tmp`. Сравнение «до» — только размеры и масштаб из `BEFORE.md` (таблица выше). Если нужна картинка «до», её можно пересобрать из коммита `4ca3b81` отдельным шагом; предлагаю решить это ревьюеру.

**Отклонения от ROADMAP**
- Инструмент пишет таблицу в `data/test_tmp/review_render/sizes.md` (контейнер не пишет в `evals/`), копии сохранены вручную в `evals/render_review/*.md`.
- В таблице замера колонка «viewBox» (ширина×высота), а не «Естеств. размер» из `BEFORE.md`. Сравнение делается по PNG и масштабу, как того требует приёмка 7.1.
- 7.3: тест `test_empty_label_gives_plain_arrow` проходит и на старом коде; это страховка поведения, а не тест на баг.
- 7.5: после очистки подписей **размеры `container_services` не изменились** (`AFTER_7.4.md` → `AFTER.md`, построчно совпадают); изменились только ширины `system_context` (например, `lavka` 2058 → 1938 px) при масштабе 1.00.

**Известные проблемы**
- `long_logistics/deployment_runtime` — масштаб 0.42, ниже порога 0.5. По ROADMAP это ожидаемо, на 7.x не исправлялось.
- Полный прогон тестов стал долгим: 6.9–7.3 мин против 4.5 до фазы 7. Причину не выяснял; тесты проходят.
- Замер занимает около 3 минут и требует запущенного renderer.

**Коммиты**
- `f361bda` phase 7.1: reproducible text-scale measurement (render_review.py) reproduces BEFORE.md
- `f18affe` phase 7.2: render mermaid at natural size (no 800 px window: useMaxWidth false for flowchart, sequence, er); PNG still capped at 2400x4800
- `286f020` phase 7.3: short edge labels in container_services
- `8b38cc5` phase 7.4: wrap long sequence messages (wrap true, width 180); 200-char message 2375 px -> 1020 px
- `cbcf8b5` phase 7.5: no noise in diagram labels
- итоговый коммит `docs(phase 7): report` — этот отчёт

**REVIEW: фаза 7 принята.**

Ревьюер проверил сам:
- `render_review.py` перезапущен на `cbcf8b5`: таблица построчно совпадает с `evals/render_review/AFTER.md`, ниже 0.5 — 1 из 40.
- AC 7 выполнен:
  - короткие кейсы: 0 из 30 ниже 0.5;
  - длинные: 1 из 10 ниже 0.5 (`long_logistics/deployment_runtime` 0.42 ≥ 0.4);
  - 40 из 40 схем валидны, максимальный PNG 2377×3973.
- `grep -l "implied\|Webhook / webhook"` по `.mmd` — пусто; `...` в подписях `container_services` — 0.
- Тесты: 278 passed (6:55).
- Три PNG из отчёта открыты, текст читается.
- Диф кода соответствует правилам 7.2–7.5; запрещённые файлы (`extract.py`, `entities_check.py`, `chunking.py`, промпты) не тронуты.

Отклонения приняты: копии таблиц в `evals/render_review/`, колонка viewBox. PNG «до» не нужны: цифр из `BEFORE.md` достаточно.

На заметку, не блокер:
- Время тестов выросло до ~7 мин из-за новых тестов с настоящим renderer. Строку «около 4.5 мин» в `CLAUDE.md` стоит обновить при следующей правке документов.
- На `long_document/container_services` акторы без связей висят отдельно. Это вопрос извлечения (фаза 9), а не рендера.


### Отчёт: фаза 8 — Telegram-бот

**Итог:** задачи 8.1–8.6 выполнены, по одному коммиту на задачу. Бот запущен и polling стартовал. **Живой чек-лист в Telegram не проходил: ожидает пользователя.** Сообщений в Telegram не отправлялось.

**Версии и дата релиза.** `aiogram==3.31.0`. Дата взята из PyPI JSON (`https://pypi.org/pypi/aiogram/json`, поле `upload_time`): версия выпущена **2026-08-26**. Это последний стабильный релиз 3.x, вышедший не позже 2026-10-03 (правило: не менее 2 недель на момент 8.1); на сегодня он же последний на PyPI. Также закреплены `httpx==0.28.1` и `pytest==8.4.2` — те же версии, что в образе api.

**Сделано**
- **8.1 (`790a040`):** `bot/` (Dockerfile, requirements, config, точка входа), `AllowlistMiddleware`, `/start` и `/help`. Compose: сервис `bot` (profile `bot`, без портов) и `bot-tests` (profile `tools`). Без токена бот выходит с кодом 2 и текстом «TELEGRAM_BOT_TOKEN is not set…».
- **8.2 (`3585036`):** `ArchonClient` (`api.py`) — все методы из правила, заголовки `Authorization` и `X-Archon-Owner`, таблица ошибок `ArchonError(status, user_message)`; сетевые ошибки и таймауты → «Сервис недоступен…» (status 0).
- **8.3 (`767c024`):** `wait_job` (`flows.py`) — поллинг событий с `after`, чужие `job_id` игнорируются, сообщение правится только при смене текста, таймаут с фейковыми часами.
- **8.4 (`1805bdb`):** `create_project` — документ `.md`/`.txt` ≤ 1 000 000 байт, подпись или дефолтный prompt, сообщение «Принято, проект … В очереди: N», 5 PNG документами (не photo), одно сообщение «Не построены: …»; `Messenger` на aiogram в `tg.py`; задача через `asyncio.create_task`.
- **8.5 (`8c57790`):** `/refine` и текст без `/`, `/history`, `/revert`, `/projects`, `/use`, `/status`; текущий проект — в памяти (`App.current`).
- **8.6 (`1f98c9a`):** раздел README «Telegram-бот», строка статуса, тексты `/start` и `/help`. Бот поднят командой из правила.
- Отчёт — коммит `docs(phase 8): report` (ниже).

**Тесты.** `bot-tests`: 50 passed (10 + 18 + 6 + 6 + 10). Тесты api: 278 passed (без изменений). Перед коммитами 8.1 и 8.6 — оба набора; перед остальными — бот (api и compose не менялись).

**Живой запуск (8.6)** — вывод `docker compose logs bot` (без токена; числовой id бота в строке замазан):
```
bot-1  | 2026-10-17 19:29:16,414 INFO archon_bot: polling started; allowed chats: 1
bot-1  | 2026-10-17 19:29:16,415 INFO aiogram.dispatcher: Start polling
bot-1  | 2026-10-17 19:29:20,495 INFO aiogram.dispatcher: Run polling for bot @batyrarchonlabbot id=<redacted> - 'ArchonLAB'
```
Ошибок и трейсбеков в логе нет; в логе нет строки с токеном. `curl 127.0.0.1:8088/health` → 200.

**Живой чек-лист (ожидает пользователя)**
1. `/start`
2. отправить `samples/research.md`
3. получить 5 PNG
4. «Замени RabbitMQ на Kafka»
5. `/history`
6. `/revert 1`
7. `/projects`
8. написать из чата вне allowlist — ответ «Доступ закрыт. Ваш chat_id: N»

**Отклонения и решения, которые я принял сам**
- **`ArchonClient.project_jobs`** — добавлен метод `GET /projects/{id}/jobs`, в перечне 8.2 его не было. Нужен для `/status` (активная задача и позиция). В `api/` ничего не менялось.
- **Порядок `/history`:** новые версии сверху (в правиле не указано).
- **«Не построены: <тип>»** — показываю русское название диаграммы (как в подписях PNG), а не её код.
- **Неизвестные команды** игнорируются молча; `/refine` без текста отвечает подсказкой по использованию (правило этого не задаёт).
- **`.env.example`**: добавлены только пустые `TELEGRAM_BOT_TOKEN` и `TELEGRAM_ALLOWED_CHATS` (по правилу «только пустые переменные»). Значения `BOT_POLL_INTERVAL`, `BOT_JOB_TIMEOUT`, `ARCHON_URL` заданы по умолчанию в `docker-compose.yml` и описаны в README.
- **`TgMessenger.edit_text`** глотает `TelegramBadRequest` (косметическая правка прогресса не должна ронять задачу).
- Ошибки фоновой задачи логируются и приходят в чат текстом «Не удалось обработать документ, попробуйте позже».

**Побочные эффекты и известные проблемы**
- **Пересоздание api.** `docker compose --profile bot up -d --build bot` пересоздал контейнер `api` (его аптайм на момент проверки 30 секунд), хотя код api не менялся. Health после этого 200. Причину не выяснял.
- **Секрет в scratch-файле.** Один раз я выполнил `docker compose config` без маскировки, и вывод с токеном попал во временный файл в scratchpad. Файл удалён сразу, в git он не попадал. Токена в отчёте и коммитах нет. Рекомендую ротировать токен, если эта сессия считается небезопасной.
- **Текущий проект** сбрасывается к самому новому проекту владельца после рестарта бота (по правилу, так и задумано).
- **Не проверено живьём:** реальные ответы Telegram на `send_document`, `edit_text`, `download` и полный сценарий. Проверены только старт polling и логика на фейках.
- Бот по умолчанию работает с `ARCHON_URL=http://api:8000`; без api он отвечает «Сервис недоступен, попробуйте позже».

**Коммиты**
- `790a040` phase 8.1: bot skeleton (aiogram==3.31.0 released 2026-08-26), allowlist middleware, /start and /help stubs, compose services bot and bot-tests
- `3585036` phase 8.2: ArchonClient (every Archon call the bot needs, owner and API token headers, user-facing error table)
- `767c024` phase 8.3: wait for a job by polling project events (stage texts, foreign jobs ignored, timeout with /status hint)
- `1805bdb` phase 8.4: create a project from a .md/.txt document, follow the job, send ready diagrams as documents; aiogram Messenger and handler
- `8c57790` phase 8.5: refine (command and plain text), revert, history, projects, use, status on the current project; ArchonClient.project_jobs for status
- `1f98c9a` phase 8.6: README section Telegram-bot (run, variables, commands, limits); /start and /help texts list the commands
- `docs(phase 8): report` — этот отчёт

**REVIEW: фаза 8 принята по коду; AC 8 ждёт живой прогон пользователя.**

Ревьюер проверил сам:
- `bot-tests`: 50 passed.
- Бот запущен; в логе `Run polling for bot @batyrarchonlabbot`, ошибок нет.
- Токена нет ни в истории git, ни в выводе; в `.env.example` переменные пустые.
- Allowlist сделан как outer middleware, поэтому отказ получает любое сообщение, а не только команды.
- Владелец `tg:<chat_id>`, долгие сценарии запускаются через `create_task` и не блокируют хендлер.
- PNG отправляются через `send_document`; `api/` не тронут.

На заметку, не блокер: `wait_job` начинает с `after=0` и при каждой правке перечитывает весь `events.jsonl` проекта. Это корректно, чужие job отфильтрованы. При ротации events (бэклог) стоит начинать с текущего `last`.
