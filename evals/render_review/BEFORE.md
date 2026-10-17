# Читаемость схем — замер «до» фазы 7

Снято 2026-10-17 на коде `4ca3b81` (фазы 0–5), mermaid-cli 12.0.0 в контейнере `renderer`.

## Источник схем

40 схем = 8 eval-кейсов × 5 диаграмм. Entities взяты из `runs[0]`:
- `long_document`, `long_logistics` — из `evals/results/baseline_v7_long.json`;
- остальные 6 кейсов — из `evals/results/baseline_v6.json`.

Генерация: `data/test_tmp/review_render/render_all.py` (вне git), рендер — `mmdc -s 2 -b white` без `-c`, как сейчас делает `renderer/server.js`. LLM-fallback не срабатывал, все 40 схем валидны.

## Метрика: масштаб текста

`масштаб = ширина PNG / (2 × ширина viewBox SVG)`. `viewBox` — естественный размер схемы в CSS px, `2` — `-s 2` в renderer.
- `1.00` — текст отрисован в полный размер, шрифт 16 px CSS ≈ 32 px в PNG.
- `0.50` — 1 CSS px = 1 px PNG, шрифт ≈ 16 px. **Это порог читаемости в Telegram-документе.**
- `0.25` — шрифт ≈ 8 px, читается только с сильным зумом.

Сейчас mermaid рисует SVG с `useMaxWidth: true` и вписывает его в окно 800 CSS px (окно mmdc по умолчанию). Поэтому почти все PNG имеют ширину 1568 px, а у широких схем текст ужимается.

## Что показал эксперимент (2026-10-17, файлы в `data/test_tmp/review_render/_exp/`)

1. **В mmdc 12.0.0 нет опции `-w`** (`error: unknown option '-w'`), есть только `--size`. Окно 800 px снимается конфигом `-c` с `useMaxWidth: false` для `flowchart`, `sequence` и `er`. После этого схема рисуется в естественном размере, а существующий лимит 2400×4800 в `server.js` перерисовывает её с меньшим `-s`.
2. **«Столб» container_services вызван не подписями, а раскладкой TB:** слои Ingress → Services → Messaging → Workers → Data → «Внешние системы» идут друг под другом. Подписи только из протокола уменьшают естественную высоту всего на 5–13% (lavka 3684 → 3432), зато ширину — на 12–43% (long_document 5788 → 4224, long_logistics 4984 → 2848), и масштаб текста растёт.
   - Если оставить `useMaxWidth`, подписи только из протокола делают PNG **выше**, а не ниже (lavka 2476 → 2616 px): схема становится уже, и её меньше ужимает.
   - Раскладка `flowchart LR` проверена и отвергнута: схема в 3–4 раза шире высоты, масштаб текста падает до 0.45–0.59 (lavka 0.53, hr_booking 0.56).
3. **Хуже всех читается `data_flow_sequence`, а не container_services:** во всех 8 кейсах масштаб 0.25–0.43. Сообщения рисуются в одну строку, ширина схемы — 3600–6300 px. `sequence.wrap: true, width: 180` поднимает масштаб в 1.4–1.5 раза.

## Таблица

«Ожидаемо после…» — замер тех же схем в экспериментальных вариантах:
- 7.2 — `-c` с `useMaxWidth: false` и лимит 2400×4800;
- 7.3 — для container_services подписи только из протокола (первый протокол до запятой);
- 7.4 — для sequence `wrap: true, width: 180`.

Задачи — в `ROADMAP.md`, фаза 7. ⚠ — масштаб ниже порога 0.5.

| Кейс | Диаграмма | PNG сейчас, px | Естеств. размер (scale 2), px | Масштаб текста сейчас | Ожидаемо после 7.2 | Ожидаемо после 7.2 + 7.3/7.4 |
|---|---|---|---|---|---|---|
| hr_booking | system_context | 1568×448 | 1822×520 | 0.86 | 1.00 | — |
| hr_booking | container_services | 1568×2918 | 2054×3820 | 0.76 | 1.00 | 1.00 (7.3) |
| hr_booking | data_flow_sequence | 1568×324 | 6344×1246 | 0.25 ⚠ | 0.37 | 0.56 (7.4) |
| hr_booking | data_model_erd | 1032×2546 | 1032×2546 | 1.00 | 1.00 | — |
| hr_booking | deployment_runtime | 1568×1092 | 2820×1962 | 0.56 | 0.84 | — |
| iot_streaming | system_context | 1568×658 | 1922×808 | 0.82 | 1.00 | — |
| iot_streaming | container_services | 1568×1334 | 3842×3264 | 0.41 ⚠ | 0.62 | 0.92 (7.3) |
| iot_streaming | data_flow_sequence | 1568×398 | 3638×862 | 0.43 ⚠ | 0.65 | 0.98 (7.4) |
| iot_streaming | data_model_erd | 1568×888 | 2522×1428 | 0.62 | 0.94 | — |
| iot_streaming | deployment_runtime | 1568×906 | 3438×1986 | 0.46 ⚠ | 0.69 | — |
| lavka | system_context | 1568×394 | 2058×516 | 0.76 | 1.00 | — |
| lavka | container_services | 1568×2476 | 2334×3684 | 0.67 | 1.00 | 1.00 (7.3) |
| lavka | data_flow_sequence | 1568×446 | 4596×1246 | 0.34 ⚠ | 0.52 | 0.71 (7.4) |
| lavka | data_model_erd | 1264×1868 | 1264×1868 | 1.00 | 1.00 | — |
| lavka | deployment_runtime | 1568×1186 | 2572×1944 | 0.61 | 0.92 | — |
| long_document | system_context | 1568×1440 | 1572×1444 | 1.00 | 1.00 | — |
| long_document | container_services | 1568×1038 | 5788×3830 | 0.27 ⚠ | 0.41 | 0.56 (7.3) |
| long_document | data_flow_sequence | 1568×424 | 5546×1438 | 0.28 ⚠ | 0.43 | 0.56 (7.4) |
| long_document | data_model_erd | 1568×2624 | 2974×4972 | 0.53 | 0.80 | — |
| long_document | deployment_runtime | 1568×1414 | 4424×3984 | 0.35 ⚠ | 0.54 | — |
| long_logistics | system_context | 1568×682 | 2164×938 | 0.72 | 1.00 | — |
| long_logistics | container_services | 1568×1406 | 4984×4466 | 0.31 ⚠ | 0.48 | 0.83 (7.3) |
| long_logistics | data_flow_sequence | 1568×400 | 5122×1246 | 0.31 ⚠ | 0.46 | 0.56 (7.4) |
| long_logistics | data_model_erd | 1184×2626 | 1184×2626 | 1.00 | 1.00 | — |
| long_logistics | deployment_runtime | 1568×554 | 5720×2020 | 0.27 ⚠ | 0.42 | — |
| media_streaming | system_context | 1568×440 | 1778×498 | 0.88 | 1.00 | — |
| media_streaming | container_services | 1568×2212 | 2838×4004 | 0.55 | 0.84 | 1.00 (7.3) |
| media_streaming | data_flow_sequence | 1568×392 | 5246×1246 | 0.30 ⚠ | 0.45 | 0.63 (7.4) |
| media_streaming | data_model_erd | 1334×1868 | 1334×1868 | 1.00 | 1.00 | — |
| media_streaming | deployment_runtime | 1568×1102 | 2952×2072 | 0.53 | 0.80 | — |
| monolith_db | system_context | 1568×614 | 1654×646 | 0.95 | 1.00 | — |
| monolith_db | container_services | 1568×1432 | 2752×2514 | 0.57 | 0.86 | 1.00 (7.3) |
| monolith_db | data_flow_sequence | 1568×366 | 4774×1054 | 0.33 ⚠ | 0.50 | 0.72 (7.4) |
| monolith_db | data_model_erd | 1034×2186 | 1034×2186 | 1.00 | 1.00 | — |
| monolith_db | deployment_runtime | 1568×986 | 2200×1384 | 0.71 | 1.00 | — |
| saas_multitenant | system_context | 1568×624 | 2124×844 | 0.74 | 1.00 | — |
| saas_multitenant | container_services | 1568×2090 | 3194×4258 | 0.49 ⚠ | 0.74 | 0.98 (7.3) |
| saas_multitenant | data_flow_sequence | 1568×316 | 6022×1150 | 0.26 ⚠ | 0.39 | 0.63 (7.4) |
| saas_multitenant | data_model_erd | 1568×1794 | 1772×2026 | 0.88 | 1.00 | — |
| saas_multitenant | deployment_runtime | 1568×952 | 3410×2070 | 0.46 ⚠ | 0.70 | — |

Итог «до»: 16 из 40 схем ниже порога 0.5. По эксперименту после 7.2–7.4 — 0 из 30 на коротких кейсах и 1 из 10 на длинных (`long_logistics/deployment_runtime` 0.42).

## Мусор в подписях (тот же набор схем)

| Что | Где | Откуда |
|---|---|---|
| `Payment Worker<br/>(Python (implied))` | lavka, container_services, 2 узла | `Component.tech = "Python (implied)"` из извлечения |
| ребро `Webhook / webhook` | lavka, saas_multitenant | `protocol == interaction` без учёта регистра |
| `FIX/FAST, FIX 4.4 over SSL/TLS, External Gateway`, `AMQP/Kafka Protocol, AMQP, Kafka Protocol`, `gRPC/REST, gRPC` и ещё 9 пар | long_document, long_logistics | `entities_check.deduplicate_relations` склеивает протоколы через `", "`, описания — через `"; "` |
| обрезка посреди слова: `через веб/мобил...`, `кэширован...` | hr_booking и другие | `container_services.py`: `desc[:37] + "..."` |
