# Замер читаемости схем (фаза 7)

Масштаб текста = ширина PNG / (2 × ширина viewBox SVG); ниже 0.5 — схема не читается в Telegram без зума.

Запуск из корня репозитория (renderer должен быть запущен):

    docker compose up -d renderer
    docker compose --profile tools run --rm --no-deps -T tests python /srv/evals/render_review/render_review.py --compare now

Таблица — в stdout и в `data/test_tmp/review_render/sizes.md` (контейнер не пишет в `evals/`, копию сохранить вручную
в `evals/render_review/AFTER_7.N.md`). `--compare now|7.2|7.3|7.4` сравнивает с колонками `BEFORE.md`.
Источники entities: `baseline_v7_long.json` (длинные кейсы), `baseline_v6.json` (остальные 6).
