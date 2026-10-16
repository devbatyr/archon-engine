# Archon Engine — ROADMAP

Что осталось сделать до подключения к Telegram. Что уже сделано, описано в `README.md`. Полная история аудита, фаз 0–3 и ревью хранится в git (последняя версия старого журнала — коммит `e3ea5ba`).

**Состояние на 2026-10-13:** фазы 0–3 приняты. Работают поэтапное извлечение (`gemma4:12b`), детерминированная генерация 5 диаграмм и refine проекта через патч entities с версиями. Тесты: 126 passed.

---

## Фаза 3b — исправления по ревью фазы 3 (первыми коммитами фазы 4)

Ревью проверено живым прогоном на `gemma4:12b`: «Лавка», 6 инструкций. Все патчи применились с первой попытки, перерисовка выборочная, но:

- **3b.1 Rename применяет payload.** «Замени RabbitMQ на Kafka» сейчас даёт узел `Kafka (RabbitMQ)`, а контейнер `kafka` остаётся с образом `rabbitmq` и `RABBITMQ_URL`. Rename обязан применять `tech`/`kind`/`description` из payload. Устаревшие image/env связанного контейнера: либо обновлять, либо выдавать ошибку патча, чтобы модель исправила их в цикле починки.
- **3b.2 Операция без цели — ошибка, а не тишина.** Если `target` не найден (например, `"API Gateway -> Order Service"` после переименования, или формат `"X to Y"`), операция сейчас молча пропускается, а версия entities всё равно создаётся. Нужно:
  - ненайденная цель → ошибка в цикл починки;
  - внутри одного патча старые имена разрешаются через карту переименований;
  - патч, который ничего не изменил (тот же sha), версию не создаёт;
  - неподдерживаемая пара op/section → ошибка.
- **3b.3 Каскад rename не трогает имя Docker-контейнера.** Сейчас `Order Service` → `Сервис заказов` превращает контейнер в `сервис-заказов`. Технические имена (container, image, network, volume) кириллицей не становятся.
- **3b.4 Reextract не ломает историю entities.** `generate` с `reextract=true` перезаписывает `entities/v0001.json` и сбрасывает `entities_version=1`, а записи v2…vN остаются. Следующий refine перезапишет `v0002.json`. Reextract должен создавать новую версию N+1.
- **3b.5 Сериализация refine.** Проверка lock в `refine_project`/`revert_entities` не защищает от гонки: два параллельных refine за время LLM-вызова получат одинаковый `new_ver`. Нужна блокировка на уровне проекта на весь refine. В фазе 4 это перейдёт в очередь.
- **3b.6 Честные данные:**
  - Регрессия после 2.6. В 3 прогонах recall связей на `iot_streaming` упал с 0.76 до 0.64, precision на `saas_multitenant` — с 0.79 до 0.73. В отчёте при этом написано «не просело». Нужно разобрать, вернуть recall и перезаписать baseline (v4, `--repeat 3`, 7 кейсов) с обновлением `evals/BASELINE.md`.
  - Живой скрипт фазы 3 ставил `consistency_verified=true`, хотя проверка диаграммы не прошла. Нужно переписать `api/tests/verify_phase3_live.py`: проверять все 5 диаграмм на отсутствие старых имён, tech и image, и прогнать инструкции из ревью (rename на кириллицу, «убери MinIO», «добавь уведомления в Telegram», «добавь таблицу reviews»).
- **3b.7 Мелочи:**
  - язык для refine определять по `research.md`, а не по prompt+instruction;
  - предупреждение валидатора, если связанные компоненты не имеют общей сети (после «перенеси БД в isolated-db-net» сервисы теряют доступ к Postgres);
  - ответ `POST /refine` должен содержать диаграммы, которые не отрисовались.

**AC 3b:** живая проверка на 6+ инструкциях — во всех 5 диаграммах нет следов старых имён и tech; recall связей на 5 старых кейсах ≥ 0.83 (уровень baseline v3) при `label_language_match` ≥ 0.9.

---

## Фаза 4 — Готовность к Telegram

Цель: бот может безопасно работать с API от имени многих пользователей на одной общей GPU.

- **4.1 Владелец проекта:** `Project.owner` (`tg:<chat_id>`) задаётся заголовком `X-Archon-Owner`; чужие проекты → 404; без заголовка — режим админа/CLI.
- **4.2 Авторизация:** `ARCHON_API_TOKEN` → `Authorization: Bearer` на всех эндпоинтах, кроме `/health`; CLI читает тот же env.
- **4.3 Очередь job'ов:** одна очередь с одним воркером для `generate`, `refine_project`, `refine_diagram`, `revert_entities`:
  - `GET /jobs/{id}`, `GET /projects/{id}/jobs`;
  - позиция в очереди;
  - лимит активных job'ов на владельца (`MAX_JOBS_PER_OWNER=2`) → 429.
- **4.4 Асинхронный refine:** все долгие операции возвращают `202 {job_id}`; `?wait=true` оставить для CLI.
- **4.5 События:** `stage_started/stage_done/diagram_ready/diagram_failed/job_done`:
  - поллинг `GET /projects/{id}/events?after=n`;
  - опциональный `callback_url` с ретраями, который не влияет на пайплайн.
- **4.6 Восстановление после рестарта:** `queued` возвращаются в очередь, `running` → `failed` с понятной ошибкой.
- **4.7 Выдача:** `GET .../svg`; PNG ограничен по ширине, чтобы Telegram не превращал его в кашу (бот шлёт как document).
- **4.8 CLI и README:** в CLI добавить refine проекта, историю/revert entities, reattach, jobs; в README — контракт для бота (последовательность вызовов, события, ошибки).

**AC 4:** тесты на изоляцию владельцев, токен, очередь (порядок, позиции, лимит), async refine, события и callback (мок httpx).

---

## Фаза 5 — Длинные документы

Цель: документ любого размера извлекается без потери середины.

- **5.1** Заменить `clip_text` разбиением по markdown-заголовкам на чанки. Этап 1 идёт по чанкам, затем результат сливается кодом (дедупликация по нормализованному имени). Последующие этапы получают объединённый список имён и релевантные чанки.
- **5.2** Документ, который влезает целиком, обрабатывается как сейчас (один чанк).

**AC 5:** на кейсах > 20k символов recall не ниже, чем на коротких; предупреждение «shortened» больше не появляется.

---


## Правила для исполнителя

1. Фазы по порядку. После фазы — стоп, отчёт и ожидание ревью.
2. Коммит на задачу: `phase N.M: …`, исправления по ревью — `fix(review N.M): …`. Не сквошить, без push.
3. Тесты только в Docker: `docker compose build && docker compose --profile tools run --rm tests`. Новая логика без тестов не принимается.
4. Совместимость: существующие эндпоинты не ломать без пометки; старые `project.json`/`entities.json` должны читаться.
5. Стиль как в коде: компактно, type hints, `from __future__ import annotations`, без тяжёлых зависимостей.
6. Eval-цифры не подделывать. Если Ollama недоступна, так и написать. Цифры — из файла результатов, с путём к нему.
7. `data/projects/*` только читать.
8. Отчёт — в раздел «Журнал» ниже: что сделано, отклонения, цифры до/после, известные проблемы, коммиты. Ревьюер дописывает замечания туда же с префиксом `REVIEW:`.

---

## Журнал

### Фаза 3b — отчёт исполнителя (2026-10-13)

Тесты: **193 passed** (было 126), `docker compose build && docker compose --profile tools run --rm tests`. Один раз в середине работы полный прогон дал `2 failed, 165 passed` (я запускал два прогона на общем `./data` одновременно); повторить не удалось, следующие прогоны зелёные. Ollama (`gemma4:12b`) была доступна на всём протяжении.

**Результат AC 3b.** Живая проверка — 8 инструкций, 8/8 прошли, во всех 5 диаграммах и entities нет следов старых имён/tech/image: `evals/results/phase3b_live_verification.json`. Но это **третий прогон** скрипта: первый дал 0/8, второй 4/8 (логи: `evals/results/exp3b6/live_run1_0of8.log`, `live_run2_4of8.log`, `live_run3_8of8.log`). Между прогонами я чинил код по найденным следам (3.2 ниже) и ошибку собственной проверки (версия «устаревшей» диаграммы сравнивалась некорректно). Каждый прогон — один запуск, не среднее. Recall связей на старых 5 кейсах **0.839** (≥ 0.83), `label_language_match` **1.00** (≥ 0.9): `evals/results/baseline_v4.json`. Запас по recall 0.009, подробности и непройденные частности — в пункте 3b.6.

**3b.1 Rename применяет payload** (`4702620`). Rename/update компонента применяет `tech`/`kind`/`description` из payload. Для устаревших image/env выбран вариант **ошибка патча**, а не автообновление: правильный образ и имена переменных (`KAFKA_BROKERS`, `apache/kafka:3.7`) код угадать не может, а подбор «по шаблону» дал бы выдуманные значения. Ошибка попадает в цикл починки с точной инструкцией (какой контейнер, какое поле, что добавить). Проверка включается только при смене `tech` (перевод имени на кириллицу образ не трогает). Слова «service/server/api…» не считаются следами технологии. После живого прогона проверка расширена с «контейнер этого компонента» на **все** контейнеры (`RABBITMQ_URL` оставался в env сервисов). Тесты: 4 + 1.

**3b.2 Операция без цели** (`5648ca9`, доработки `22fc788`, `63c9b01`). `apply_entities_patch` переписан: `PatchError` для ненайденной цели (в тексте — список существующих имён), для пары op/section вне матрицы `SUPPORTED_OPS`, для rename без `new_name`, для rename в уже существующее имя. Старые имена внутри одного патча разрешаются картой переименований (компоненты/акторы/внешние системы, таблицы, контейнеры, сценарии), в том числе в payload связей, шагов и `component` контейнера; формат связи — `A -> B`, JSON в `target` тоже понимается. Патч без изменений (тот же sha) не создаёт версию: ответ `{"changed": false, "entities_version": <прежняя>, "record": null}`. Отклонения/решения: (а) `rename` для `scenarios` и `containers` я поддержал как `update` с новым именем, а не как ошибку; `rename`/`update` для `hosts`/`networks`/`volumes` и `rename` для связей — ошибка; (б) по живому прогону добавлено то, чего нет в ROADMAP: перезапись старого имени в свободном тексте (`description`, `message`, `summary`, `assumptions`) при rename и терпимость к «удалению связи/контейнера, которые уже ушли вместе с удалённым компонентом в этом же патче» — иначе «Убери MinIO» и «Удали Redis» не проходили (модель всегда добавляет такую операцию). Тесты: ~45.

**3b.3 Технические имена** (`73401d8`). Каскад не меняет имя контейнера, если новое имя компонента не ASCII (`order-service` остаётся). Явные операции с не-ASCII именем контейнера, image, сети или тома → `PatchError`. Тесты: 8.

**3b.4 Reextract** (`7714061`). Создаёт версию N+1 (`parent_version=N`, `instruction="re-extract from research document"`), v0001…vN не перезаписываются; для старых проектов без `v0001.json` сначала сохраняется `entities.json` как неизменяемая версия. Диаграммы получают корректный `entities_version` (раньше брался устаревший). Тесты: 2.

**3b.5 Сериализация** (`a3e2f25`). Новый `ProjectStore.op_lock`, удерживается на весь `run_generation`, `refine_project`, `revert_entities`. Выбрано **fail-fast: второй параллельный refine получает 409 (`DiagramBusy`)**, а не ждёт — иначе HTTP-запрос висит минутами и его инструкция исполнится над неожиданным состоянием; в фазе 4 заменится очередью. `is_busy` и `POST /generate` учитывают этот lock. Тесты: параллельные refine (до исправления оба получали `new_ver=2`), refine/revert при занятом lock.

**3b.6 Честные данные** (`30a14f0`, `927d8ef`, `25e8305`, `d60880e`, `22fc788`..., `01fdf44`).
- *Разбор регрессии.* Причина — языковой блок «пиши description по-русски» с русскими примерами внутри стадии связей (2.6): модель выдавала 13 связей вместо 15–16 и переворачивала часть направлений. Контрольный эксперимент: стадия 2 без языка возвращает 15 связей, но `label_language_match` ≈ 0.4. Перепробованы 4 варианта (таблица в `evals/BASELINE.md` §6.1, файлы `evals/results/exp3b6/`). Решение: стадия 2 дословно как в v3, перевод описаний связей и сообщений сценариев — отдельным вызовом `localize_labels` после извлечения (+1 вызов, ~300 токенов; пропущенные пункты запрашиваются повторно; сбой перевода оставляет оригинальные подписи и пишет warning).
- *Цифры* (из `baseline_v3.json` → `baseline_v4.json`, repeat 3, 7 кейсов; старые 5): relations recall/precision **0.832 / 0.824 → 0.839 / 0.812**, containers 0.867/0.910 → 0.917/0.960, components и остальное без изменений, `label_language_match` — / — → **1.00**. Все 7 кейсов: relations 0.880 / 0.874 → 0.885 / 0.866. Repair-попыток извлечения 0 на всех 21 прогоне.
- *Что не восстановлено.* Recall связей `iot_streaming` 0.756 → **0.711** (precision 0.739 → 0.696) и `saas_multitenant` 0.804 → 0.784 остались чуть ниже v3, precision связей на старых 5 — на 0.012 ниже. Это в пределах разброса между прогонами (в самом v3 `iot_streaming` по прогонам 0.80/0.80/0.67; E при том же промпте стадии 2, что контроль B, дал 0.71 против 0.78), но «регрессия полностью устранена» я не утверждаю: устранена причина, итог AC проходит с запасом 0.009. Время кейса выросло в среднем на 7.3 с.
- *Живой скрипт.* `api/tests/verify_phase3_live.py` переписан: 8 инструкций (Kafka, rename на кириллицу, «убери MinIO», Telegram, таблица reviews, «удали Redis», `isolated-db-net`, сервис аналитики); для каждой проверяются все 5 диаграмм и entities на следы старого (`gone`), наличие нового, ASCII-имена контейнеров/image/сетей/томов, неотрисованные диаграммы; `ok` по умолчанию не ставится. Шаг, упавший с исключением, — провал шага, а не всего прогона.
- *Замечание к метрике.* В сводке `averages` самого `eval.py` по-прежнему нет `label_language_match` (он считается только по кейсам); я `eval.py` не менял, значения в BASELINE.md взяты из `scores`.

**3b.7 Мелочи** (`dd11f06`). Язык refine определяется по `research.md`; предупреждение валидатора «компоненты связаны, но их контейнеры не имеют общей сети»; `POST /refine` и `POST /entities/revert` возвращают `unrendered_diagrams: [{diagram, reason: "detached"|"failed", error}]`, а `rendered_diagrams` теперь содержит только реально отрисованные (раньше туда попадали и упавшие). `_generate_one` возвращает bool. Новое предупреждение сработало на фикстуре `make_valid_entities` (шлюз в `frontend-net`, сервис только в `backend-net`) — фикстуру исправил (сервис подключён к обеим сетям). Тесты: 5.

**Известные проблемы / вопросы ревьюеру.**
1. Живая проверка — один успешный запуск после двух неудачных; стабильность между запусками не измерена (модель недетерминирована). Рекомендую повторить скрипт при ревью.
2. При замене технологии модель получает `PatchError` и обычно исправляет env_vars на второй попытке (шаг 1: 2 вызова). На слабой модели 3 попыток может не хватить — тогда refine вернёт 422, версия не создаётся.
3. Модель в шаге 8 перевела `Analytics Service` в «Сервис аналитики»; проверка принимает оба варианта. Правило «имена не переводить» в refine-промпте не усилено (вне задачи).
4. Эксперименты A/B/D/E и промежуточные прогоны лежат в `evals/results/exp3b6/` (1.5 МБ, добавлены в `.gitignore`-исключения). Если лишние — удалить.
5. Фаза 4 не начата.

**Коммиты (`984e870..HEAD`):**
- `984e870` docs: restructure ROADMAP and README after phase 3
- `4702620` phase 3b.1: rename applies tech/kind/description; stale container image/env is a patch error
- `5648ca9` phase 3b.2: missing target / unsupported op is a patch error; old names resolve within a patch; no-op patch creates no version
- `73401d8` phase 3b.3: technical names (container, image, network, volume) never become Cyrillic
- `7714061` phase 3b.4: reextract appends entities version N+1 instead of overwriting v0001
- `a3e2f25` phase 3b.5: project-wide op lock for generate/refine/revert (parallel refine gets 409)
- `30a14f0` phase 3b.6: stage 2 stays language-free (it dropped edges); relation labels are localized in a separate call
- `dd11f06` phase 3b.7: refine language from research.md; no-shared-network warning; unrendered diagrams in refine/revert response
- `927d8ef` phase 3b.6: localize scenario messages too and re-ask for skipped labels (label_language_match)
- `25e8305` phase 3b.6: baseline v4 (repeat 3, 7 cases), regression analysis, BASELINE.md
- `d60880e` phase 3b.6: fix duration overhead figure in BASELINE.md
- `22fc788` phase 3b.2: live-run fixes: rename rewrites old name in free text, stale tech check covers all containers, edges removed with their endpoint are not errors; rewrite verify_phase3_live.py
- `63c9b01` phase 3b.2: rename also rewrites assumptions; container remove after component remove is not an error; verifier accepts translated names
- `01fdf44` phase 3b.6: live verification report (8/8) and logs of the two earlier runs

### REVIEW: фаза 3b (2026-10-15)

Проверено: 193 passed в Docker (повтор ревьюера); цифры `baseline_v4.json` пересчитаны и сходятся (relations на старых 5: R 0.839 / P 0.812), `phase3b_live_verification.json` — 8/8. Решения «ошибка патча вместо автообновления image/env» и «второй refine → 409» приняты. Фаза **не принята** из-за пункта 1.

- REVIEW 3b.1 (блокер): `_check_stale_containers` даёт ложные ошибки, которые модель не может исправить корректно. Проверено пробным тестом:
  - `Order Service` и `Notification Service` на Python (`image: python:3.12`). Патч `update Order Service tech=Go` вместе с обновлением своего контейнера на `golang:1.22` → PatchError: `container 'notification-service': image mention 'python'`. Чтобы пройти, модели придётся испортить чужой контейнер.
  - `rename Order Service → Сервис заказов` + `tech=Go` → PatchError: `container 'order-service': env_vars mention 'order'` (слово из имени компонента, а не технология).
  Причина: в «устаревшие слова» попадают слова имени компонента, а image проверяется у всех контейнеров. Нужно: image проверять только у контейнеров этого компонента; env_vars всех контейнеров — только по словам, которые являются технологией (старый tech, и старое имя только если оно совпадает с tech, как у `RabbitMQ`). Оба сценария выше добавить в тесты как «ошибки нет»; существующие тесты на RabbitMQ→Kafka должны остаться зелёными. Заодно `raise` вынести из цикла по `replaced`, чтобы ошибка перечисляла все замены сразу.
- REVIEW 3b.5 (мелочь): `POST /refine` и `POST /entities/revert` не проверяют `pid in running`. Между `_start()` генерации и захватом `op_lock` фоновой задачей refine может проскочить. Нужно добавить ту же проверку, что в `regenerate`, и тест.
- REVIEW 3b.6 (мелочь): в `verify_phase3_live.py` `llm_calls_total` накопительный (2, 3, 4, …), хотя выглядит как число вызовов на шаг. Считать дельту на шаг.
- REVIEW 3b.6 (к сведению, без правки кода): `label_language_match = 1.00` частично обеспечен самим кодом (`localize_labels` переспрашивает, пока нет кириллицы), качество перевода метрика не мерит. Приложить в журнал 10 случайных пар «до → после» из `baseline_v4.json` (или из нового прогона) для глазной проверки.
- REVIEW AC 3b: после исправления пункта 1 прогнать `verify_phase3_live.py` **дважды** и записать оба результата (стабильность). Recall-запас 0.009 принимаю как есть, перезапуск baseline не нужен, если не трогаются промпты извлечения.

Коммиты: `fix(review 3b.N): …`. После исправлений — короткий отчёт ниже и стоп.

#### Отчёт по REVIEW фазы 3b

Исправлено (тесты: 197 passed в Docker, было 193):
- `b35955f` fix(review 3b.1): проверка устаревших контейнеров считает только слова технологии (старый `tech` минус новый), слова имени компонента не учитываются; `image` проверяется только у контейнеров самого компонента, `env_vars` — у всех; ошибка перечисляет все замены сразу. Добавлены оба сценария ревьюера как «ошибки нет» и тест на «все замены сразу». Тест на 409 из пункта 3b.5 по ошибке попал в этот коммит. Новые тесты я не гонял на старом коде для подтверждения падения «до».
- `05a7dc7` fix(review 3b.5): `/refine` и `/entities/revert` возвращают 409, пока есть фоновая генерация (`pid in running`); тест в `test_refine.py`.
- `d1b7d90` fix(review 3b.6): `verify_phase3_live.py` пишет `llm_calls` на шаг (дельта), а не накопительно.

Промпты извлечения не менялись, baseline не перезапускался.

AC 3b, два прогона `verify_phase3_live.py` (gemma4:12b) после исправления:
- прогон 1: 8/8, `evals/results/phase3b_review_live_run1.json` (лог `.log` рядом); на шаге 1 первая попытка патча отклонена проверкой остатков `RABBITMQ_*` и исправлена в цикле починки (`llm_calls` = 2), на остальных шагах 1 вызов;
- прогон 2: 8/8, `evals/results/phase3b_review_live_run2.json`.
Оба прогона шли заметно быстрее прежнего (модель была прогрета), поэтому длительности с прежним отчётом не сравнивать. Два прогона дают 16/16 шагов, но это всё ещё малая выборка.

10 случайных пар «до → после» `localize_labels` (новое извлечение кейса `lavka`, всего переведено 13; `evals/results/phase3b_review_translations_lavka.json`, скрипт `api/tests/sample_translations.py`):
1. Forward requests to order service → Пересылка запросов в Order Service
2. Consume notification events → Обработка событий уведомлений в RabbitMQ
3. Manage product catalog → Управление каталогом товаров
4. Cache catalog and session data → Кеширование данных в Redis
5. Send receipt email → Отправка чека через SendGrid
6. Process payment → Обработка платежа через Stripe API
7. Consume OrderCreated event → Обработка события OrderCreated в RabbitMQ
8. Save order and product data → Сохранение данных в PostgreSQL 16
9. Publish OrderCreated event → Публикация события OrderCreated в RabbitMQ
10. Access product images → Доступ к изображениям в MinIO

Наблюдение: переводы читаемые, но модель в 7 из 10 случаев сама добавляет название технологии («в RabbitMQ», «через Stripe API»), которого не было в исходной подписи. Здесь это совпадает с контекстом связи, но это добавление, а не чистый перевод.

### REVIEW: исправления фазы 3b (2026-10-16) — фаза 3b принята

Проверено: 197 passed в Docker (повтор ревьюера); оба сценария ложной ошибки из прошлого ревью теперь проходят (пробный тест ревьюера); `phase3b_review_live_run1/2.json` — 8/8 и 8/8, неотрисованных диаграмм нет; на шаге 1 починка `RABBITMQ_*` срабатывает как задумано (2 вызова). Коммиты `b35955f`, `05a7dc7`, `d1b7d90`, `0e83b64` приняты.

Перенос в фазу 4 (первым коммитом, `fix(review 3b): …`):
- REVIEW: `localize_labels` дописывает в подписи названия технологий, которых не было в исходнике («Сохранение данных в PostgreSQL 16»). При `update tech` без rename (`PostgreSQL 16 → 17`) такие подписи устаревают, и `_rename_in_texts` их не трогает. В промпт `localize_prompt` добавить правило «не добавляй имена и технологии, которых нет в исходной подписи»; повторить `sample_translations.py` на `lavka` и приложить результат. Baseline не перезапускать, если `label_language_match` на этом кейсе не упадёт ниже 0.9.
- К сведению, без правки: проверка устаревших контейнеров теперь смотрит только на слова старого `tech`. Если у брокера `name=RabbitMQ`, а `tech="AMQP"`, переменная `RABBITMQ_URL` не будет поймана. Это допустимый компромисс в пользу отсутствия ложных ошибок.

#### Выполнение переноса из REVIEW 3b (`fix(review 3b)`)
- В `localize_prompt` добавлено правило «переводи только то, что сказано в подписи, не добавляй имена, технологии, версии». Тест на наличие правила в `test_extract.py`.
- Повтор `sample_translations.py` на `lavka` (13 подписей, `evals/results/review3b_translations_lavka.json`): технологии больше не дописываются. Примеры: «Save order and product data → Сохранение данных заказов и товаров» (было «…в PostgreSQL 16»), «Consume OrderCreated event → Потребление события OrderCreated» (было «…в RabbitMQ»), «Process payment → Обработка платежа» (было «…через Stripe API»).
- Eval `lavka`, repeat 3 (`evals/results/review3b_lavka_lang.json`, лог `.log`): `label_language_match` 1.00 (min 1.00), recall связей 0.92. Порог 0.9 не нарушен, baseline не перезапускался.

### Отчёт: фаза 4 — Готовность к Telegram

Тесты: 229 passed в Docker (было 198 после `fix(review 3b)`). Ollama для фазы 4 не нужна (все тесты на фейках); живой прогон очереди на настоящей gemma я не делал.

**Сделано**
- **4.1** `Project.owner`, заголовок `X-Archon-Owner` (`^[A-Za-z0-9:_.-]{1,64}$`). Чужой проект, его job'ы, события, диаграммы → 404; список фильтруется. Без заголовка — админ, видит всё; проекты без владельца (в том числе старые) видны только админу.
- **4.2** `ARCHON_API_TOKEN` → `Authorization: Bearer` (сравнение через `hmac.compare_digest`) на всех путях, кроме `/health` (включая `/docs`, `/openapi.json`). Пустой токен = авторизация выключена. CLI читает `ARCHON_API_TOKEN` и `ARCHON_OWNER`.
- **4.3** `jobs.py`: одна очередь (FIFO), один воркер для `generate`, `refine_project`, `refine_diagram`, `revert_entities`; `GET /jobs/{id}`, `GET /projects/{id}/jobs`, `position` (0 — идёт, 1 — следующий, `null` — завершён); лимит `MAX_JOBS_PER_OWNER=2` → 429 (`Retry-After`). Job хранится в `projects/<id>/jobs/<job_id>.json`.
- **4.4** `/refine`, `/entities/revert`, `/diagrams/{t}/refine` → `202 {job_id,…}`; `?wait=true` возвращает прежнее тело и прежние HTTP-коды ошибок.
- **4.5** `events.py`: журнал `events.jsonl` (`stage_started/stage_done/diagram_ready/diagram_failed/job_done`), `GET /projects/{id}/events?after=n`; `callback_url` в теле запроса, доставка по порядку, 3 попытки (1 и 2 с), сбой вебхука на пайплайн не влияет.
- **4.6** После рестарта `queued` возвращаются в очередь по `created_at`, `running` → `failed` («interrupted by service restart…») + событие `job_done`.
- **4.7** `GET …/svg[?version=]` (рендер по первому запросу, кэш `vNNNN.svg`); renderer ограничивает PNG 2400×4800 px (повторный рендер с меньшим масштабом), интеграционный тест на настоящем mmdc: до правки высота была 14962 px, после — в пределах лимита.
- **4.8** CLI: `refine-project`, `entities-history`, `entities-revert`, `reattach`, `jobs`, `job`, `events`, `fetch --svg`; README: контракт для бота (заголовки, последовательность вызовов, события, вебхук, ошибки), таблицы эндпоинтов и переменных.

**Изменение контракта (отмечено в README и в сообщении коммита 4.4):** `POST /projects/{id}/refine` теперь отвечает `202 {job_id}`. По той же причине (пункт 4.4 «все долгие операции») так же изменились `POST …/entities/revert` и `POST …/diagrams/{type}/refine`; это шире, чем явно названный `/refine`. Старое поведение — `?wait=true`. `POST /projects` и `/generate` остались 202 с телом проекта, к которому добавлено `job_id`. Остальные эндпоинты и формат старых `project.json`/`entities.json` не менялись (новые поля `owner`, `jobs/`, `events.jsonl` необязательны).

**Решения по неоднозначным местам (прошу подтвердить на ревью)**
1. У проекта не больше одного активного job'а: второй запрос → 409 (как раньше было для refine), а не очередь из нескольких job'ов одного проекта.
2. Лимит `MAX_JOBS_PER_OWNER` применяется только к запросам с `X-Archon-Owner`; админ/CLI не ограничен.
3. Reattach и revert отдельной диаграммы остались синхронными (не в списке 4.3 и быстрые); их события приходят без `job_id`.
4. `callback_url` — поле тела запроса (у `/projects/upload` — form-поле), а не заголовок. Пользовательский URL вызывается сервером: защиты от SSRF (список разрешённых хостов) нет, только проверка схемы `http(s)`. Для бота за токеном это приемлемо, при публичном API нужен allowlist.
5. SVG рендерится по первому запросу, а не при каждой генерации, чтобы не удваивать работу Chromium и покрыть старые версии.
6. Позиция в очереди и лимит считаются по job'ам в памяти, восстановленным при старте со всех проектов; история job'ов не чистится.

**Известные проблемы**
- В `events.jsonl` и `jobs/` нет ротации/очистки.
- Доставка вебхука не переживает рестарт сервиса (для пропущенных событий есть поллинг по `after`).
- Старые PNG (до 4.7) не пересоздаются и могут быть шире лимита.
- Падение трёх тестов с реальным рендерером (`test_render.py`: `ConnectionClosedError`, `render timed out`) один раз случилось в полном прогоне перед коммитом 4.6: контейнер renderer завис после многих запусков. После `docker compose restart renderer` тот же код дал 224 passed. Коммит 4.6 я по ошибке выполнил в той же команде, что и прогон тестов, то есть до просмотра результата; код при этом не менялся и повторный полный прогон был зелёным.
- Живую проверку очереди на настоящей Ollama и вебхука на настоящем получателе не проводил.

**Коммиты**
- `dc4c5d1` fix(review 3b): localize_labels must not add names or technologies absent from the source label
- `0be9e7b` phase 4.1: project owner (X-Archon-Owner), foreign projects are 404
- `fb2ce23` phase 4.2: ARCHON_API_TOKEN bearer auth on all endpoints except /health; CLI reads token and owner from env
- `675b798` phase 4.3: single job queue with one worker, GET /jobs/{id}, GET /projects/{id}/jobs, queue positions, per-owner limit (429)
- `703421f` phase 4.4: refine, entities revert and diagram refine return 202 {job_id}; ?wait=true keeps the old synchronous response
- `8154d72` phase 4.5: project events (polling with ?after=n) and optional callback_url with retries
- `7490b05` phase 4.6: restart recovery: queued jobs return to the queue in order, running jobs become failed
- `0c0e6f8` phase 4.7: GET .../svg (rendered on demand, cached); PNG capped at 2400x4800 by the renderer
- `e748fcf` phase 4.8: CLI (refine-project, entities history/revert, reattach, jobs, events, fetch --svg) and README bot contract

### REVIEW: фаза 4 (2026-10-16)

Проверено: 229 passed в Docker (повтор ревьюера). Прочитаны `jobs.py`, `events.py`, `main.py`, изменения `pipeline.py`/`storage.py`/`renderer/server.js`. Очередь, лимиты, изоляция владельцев, токен, события, восстановление после рестарта и `?wait=true` сделаны аккуратно и покрыты тестами. `fix(review 3b)` принят: `review3b_lavka_lang.json` — `label_language_match` 1.00. Фаза **не принята** из-за пунктов 1 и 2.

Решения из отчёта: 1, 2, 4, 5, 6 приняты. Решение 3 принято для revert диаграммы, для reattach — нет (см. пункт 2).

- REVIEW 4.7 (блокер): в контейнере renderer копятся зомби-процессы. После полного прогона тестов у ревьюера: 1428 процессов в состоянии `Z` (714 `chromium` + 714 `chrome_crashpad`, родитель — PID 1). PID 1 — `node /app/server.js` без init, он не подбирает осиротевших потомков mmdc/Chromium. Это наиболее вероятная причина «зависшего renderer» из отчёта, и на долгоживущем сервисе для бота он гарантированно упрётся в лимит процессов. Исправить: `init: true` у сервиса `renderer` в `docker-compose.yml` (или tini в `ENTRYPOINT`). Проверка: полный прогон тестов, затем `docker compose exec renderer ps -o stat | grep -c Z` → 0. Цифры до/после — в отчёт.
- REVIEW 4.3 (блокер): `POST …/diagrams/{type}/reattach` выполняется вне очереди, но вызывает `_generate_one`, а тот при сбое детерминированного генератора уходит в LLM. Получается вызов на общей GPU параллельно с воркером. Кроме того, reattach проверяет только lock диаграммы и проходит, пока у проекта есть `queued`-job или `running` refine на стадии патча. Нужно: reattach — отдельный `JobKind.reattach` через очередь (`202 {job_id}`, `?wait=true` — прежнее тело), CLI и README обновить. `POST …/diagrams/{type}/revert` остаётся синхронным (копия файла, без LLM), но при активном job'е проекта → 409. Тесты на оба случая.
- REVIEW 4.8 (обязательно до приёмки): живой smoke-прогон на настоящих Ollama и renderer через HTTP API с токеном и `X-Archon-Owner`. Порядок: создать проект («Лавка»), опросить `events?after=n` до `job_done`; затем refine проекта (202) с `callback_url` на локальный приёмник внутри скрипта, `GET /jobs/{id}` с позицией; второй запрос того же владельца во время job'а → 409/429 по правилам; `GET …/svg` и `…/png` (проверить размер PNG ≤ 2400×4800). Скрипт — `api/tests/smoke_phase4_live.py`, результат — `evals/results/phase4_smoke.json`: события по порядку, полученные вебхуки, коды ответов, размеры PNG. Если Ollama недоступна — так и написать.
- REVIEW (процесс, к сведению): коммит 4.6 сделан до просмотра результата тестов. Это нарушение правила 3, хорошо, что ты сам его отметил. Дальше: сначала результат тестов, потом коммит.
- Бэклог (не делать сейчас): подпись вебхука (HMAC-заголовок с общим секретом) и allowlist хостов для `callback_url` — перед любым публичным доступом к API; ротация `events.jsonl`/`jobs/`; выгрузка завершённых job'ов из памяти.

Коммиты: `fix(review 4.N): …`. После — короткий отчёт ниже и стоп. Фазу 5 не начинать.

#### Отчёт по REVIEW фазы 4

Тесты: 234 passed в Docker (результат смотрел до каждого коммита).

**Исправлено**
- `fe21c49` fix(review 4.7): `init: true` у сервиса `renderer`. **Зомби в контейнере renderer: 1428 до (измерено `ps -eo stat | grep -c Z` перед правкой) → 0 после** полного прогона тестов и 0 после живого smoke-прогона.
- `6bc3168` fix(review 4.3): `reattach` — отдельный `JobKind.reattach` через очередь (`202 {job_id}`, `?wait=true` возвращает прежнее тело `{status, state}`); `POST …/diagrams/{type}/revert` остался синхронным, но при активном job'е проекта отвечает 409. Тесты: reattach как job и `?wait=true`; LLM-fallback при reattach выполняется внутри воркера (все вызовы LLM несут id этого job'а); 409 для reattach и revert при активном job'е. CLI (`reattach` с `?wait=true`) и README обновлены.
- `59318be` fix(review 4.8): добавлен `api/tests/smoke_phase4_live.py`. Первый smoke-прогон нашёл дефект кода: когда не отрисовалась ни одна диаграмма, job завершался `done` при проекте `failed`. Теперь такой job `failed` с текстом ошибки (при `partial` остаётся `done`); два теста.

**Живой smoke-прогон** (`gemma4:12b`, настоящие Ollama и renderer, API поднят в процессе скрипта с токеном и `X-Archon-Owner`, данные в `/data/smoke_p4`, `data/projects` не затрагивался)
- Итог: **34/34 проверок**, `evals/results/phase4_smoke.json`, лог `evals/results/phase4_smoke.log`.
- Первый прогон дал 25/34 и сохранён: `evals/results/phase4_smoke_run1_harness_bug.json` (`.log`). Причина — две вещи: ошибка скрипта (пути для renderer считались относительно `/data/smoke_p4`, а renderer ждёт относительно `/data`; исправлено переопределением `ProjectStore.rel`, как в `verify_phase3_live.py`) и дефект «job `done` при проекте `failed`» (исправлен в `59318be`).
- Что подтверждено наблюдением: токен (401 без него, `/health` без токена отвечает); события идут подряд 1..N с `job_id`, 5 стадий извлечения и `render`, `diagram_ready` ×5, `job_done`; чужой владелец получает 404 на проект, события и job; refine → 202, позиция job'а 0 (running) / 1 (queued), второй refine того же проекта, reattach и revert диаграммы во время job'а → 409; вторая генерация того же владельца принята (позиция 1), третья → 429 с `Retry-After` и без созданного проекта; другой владелец → 202; вебхуки refine-job'а совпадают с поллингом по порядку и содержат `project_id`/`job_id`, для job'ов без `callback_url` вебхуков нет; refine «RabbitMQ → Kafka»: в `container_services` есть Kafka и нет RabbitMQ.
- Размеры PNG (px, все в пределах 2400×4800): system_context 1568×388, container_services 1568×2402, data_flow_sequence 1568×446, data_model_erd 1264×1868, deployment_runtime 1568×1212. SVG `container_services`: 227 334 байт, `image/svg+xml`.
- Ограничения: один проект и один сценарий («Лавка»); время ожидания в smoke не измерялось как метрика; вебхук проверен на локальном приёмнике, а не на внешнем.

Бэклог из ревью (HMAC-подпись вебхука, allowlist хостов, ротация `events.jsonl`/`jobs/`, выгрузка завершённых job'ов из памяти) не трогал.

### REVIEW: исправления фазы 4 (2026-10-16) — фаза 4 принята

Проверено: 234 passed в Docker (повтор ревьюера). Зомби в renderer после полного прогона: **0** (было 1428). Коммиты `fe21c49`, `6bc3168`, `59318be`, `f23206d` приняты. Reattach идёт через очередь, revert диаграммы при активном job'е → 409. Дефект «job `done` при проекте `failed`», найденный smoke-прогоном, исправлен с тестами. `phase4_smoke.json` — 34/34. Неудачный первый прогон сохранён вместе с объяснением, так и надо.

Бэклог (не блокирует, к фазе 5 не относится):
- Читаемость PNG широких диаграмм: mmdc рендерит в ширину 800 × scale 2, поэтому sequence с 9 участниками даёт 1568×~450 px с шрифтом ~9 px. Рассмотреть `-w` по числу участников или узлов в пределах лимита 2400 px.
- Из прошлого ревью: HMAC-подпись вебхука, allowlist хостов для `callback_url`, ротация `events.jsonl`/`jobs/`, выгрузка завершённых job'ов из памяти.
