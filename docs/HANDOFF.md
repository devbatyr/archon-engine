# Handoff: стартовые промты для исполнителя

Каждый промт вставляется в новую сессию исполнителя целиком. После фазы исполнитель останавливается, ревьюер проверяет его работу и пишет `REVIEW:` в журнал `ROADMAP.md`. Исправления по ревью исполнитель получает отдельным коротким промтом: «Исправь пункты REVIEW фазы N, коммиты `fix(review N.M): …`, затем короткий отчёт и стоп».

---

## Фаза 6 — Порядок

```
Ты — исполнитель в проекте Archon Engine (/home/arendator/workspace/repos/archonlab/archon-engine).
Архитектурные решения уже приняты ревьюером. Твоя задача — выполнить их ровно так, как записано.

Прочитай сначала, в этом порядке:
1. CLAUDE.md — правила (обязательны).
2. ROADMAP.md — шапка и «Фаза 6» целиком.
3. README.md — разделы «Быстрый старт», «Тесты и оценка качества», «Хранилище», «Переменные окружения».
4. docker-compose.yml и .env.example.

Задача: фаза 6, задачи 6.1 → 6.2 → 6.3 по порядку. Начни с 6.1.
- 6.1 — только деплой: правишь .env (не в git), пересобираешь api и renderer, коммита нет.
  Выполни все команды из «Приёмки» и вставь их вывод в отчёт. Значение токена не печатай нигде.
- 6.2 и 6.3 — по одному коммиту `phase 6.N: …`.
- Перед каждым коммитом: `docker compose build && docker compose --profile tools run --rm tests`.
  Сначала смотришь результат (должно быть 265 passed), потом коммитишь.

Нельзя: менять код в api/ и renderer/, трогать data/projects/*, делать push.
Если команда приёмки даёт не то, что написано в ROADMAP, не чини обходным путём: запиши фактический вывод в отчёт.

В конце: отчёт в раздел «Журнал» ROADMAP.md по формату из CLAUDE.md, коммит `docs(phase 6): report`, стоп. Фазу 7 не начинай.
```

**Как ревьюеру проверить фазу 6:**
- `curl -s 127.0.0.1:8088/health` → `ok`, модель `gemma4:12b`;
- `curl -s -o /dev/null -w '%{http_code}' 127.0.0.1:8088/projects` → `401`;
- `docker compose exec renderer printenv MAX_PNG_WIDTH` → `2400`;
- `git log --oneline` — два коммита `phase 6.2`, `phase 6.3` и отчёт;
- тесты 265 passed.

---

## Фаза 7 — Читаемость схем

```
Ты — исполнитель в проекте Archon Engine (/home/arendator/workspace/repos/archonlab/archon-engine).
Архитектурные решения и все пороги уже приняты ревьюером по замеру. Выполняй правила дословно,
числа не подбирай.

Прочитай сначала, в этом порядке:
1. CLAUDE.md — правила (обязательны).
2. evals/render_review/BEFORE.md — метрика «масштаб текста», эксперимент, таблица «до».
3. ROADMAP.md — «Фаза 7» целиком (решения ревьюера над задачами тоже обязательны).
4. api/app/render/utils.py, container_services.py, system_context.py; renderer/server.js, renderer/Dockerfile.
5. api/tests/test_render.py — тесты test_render_container_services, test_container_services_sanitizes_tech_labels_and_truncates_edge_descriptions и test_real_renderer_caps_png_size_and_renders_svg.

Задача: фаза 7, задачи 7.1 → 7.2 → 7.3 → 7.4 → 7.5 по порядку, один коммит `phase 7.N: …` на задачу. Начни с 7.1.
- 7.1 — инструмент замера. Прежде чем двигаться дальше, он должен воспроизвести таблицу из BEFORE.md
  (размеры ±4 px, масштаб ±0.03, «ниже 0.5: 16 из 40»). Если не воспроизводит — стоп, опиши расхождение в отчёте.
- После 7.2, 7.3, 7.4 и 7.5 запускай инструмент и сохраняй таблицу в evals/render_review/AFTER_7.N.md
  (после 7.5 — в AFTER.md). Сравни с колонками «Ожидаемо после…» в BEFORE.md. Расхождение больше ±0.05 — в отчёт.
- После изменений в renderer/: `docker compose build renderer && docker compose up -d renderer`.
- Перед каждым коммитом: `docker compose build && docker compose --profile tools run --rm tests`.
  Сначала смотришь результат, потом коммитишь. Если render-тесты падают с ConnectionClosedError
  или timeout — `docker compose restart renderer` и повтор.

Нельзя:
- добавлять `-w` в mmdc (его нет в 12.0.0);
- менять flowchart TB на LR;
- трогать extract.py, entities_check.py, chunking.py, промпты;
- запускать eval на Ollama;
- трогать data/projects/*; делать push.

В конце: отчёт в «Журнал» ROADMAP.md по формату из CLAUDE.md:
- итоговая таблица AFTER.md и сравнение с BEFORE.md (сколько схем ниже 0.5 до и после);
- пути к трём PNG для глазной проверки: lavka/container_services, long_document/container_services,
  lavka/data_flow_sequence в data/test_tmp/review_render/.
Коммит `docs(phase 7): report`, стоп. Фазу 8 не начинай.
```

**Как ревьюеру проверить фазу 7:**
- запустить инструмент 7.1 самому и сравнить с `AFTER.md` исполнителя;
- проверить AC 7: 0/30 коротких ниже 0.5, длинные ≥ 0.4, все PNG ≤ 2400×4800;
- открыть 3 PNG из отчёта;
- `grep -l "implied\|Webhook / webhook" data/test_tmp/review_render/*/*.mmd` — пусто;
- тесты зелёные.

---

## Фаза 8 — Telegram-бот

Промт пишется после приёмки фазы 7 по тому же образцу: CLAUDE.md → «Фаза 8» с решениями ревьюера → README «Контракт для бота». Задачи 8.1–8.6 по порядку. Живой прогон 8.6 делает пользователь со своим токеном бота.
