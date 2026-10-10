# Исследование: IoT-платформа мониторинга автопарка FleetPulse

## Контекст
Платформа FleetPulse собирает потоковую телеметрию с 50 000 автомобильных GPS/OBD-II трекеров.
Система отслеживает текущее положение машин, расход топлива, превышения скорости и въезд/выезд из заданных географических зон (геозон).

## Роли (Акторы)
- **Fleet Dispatcher**: диспетчер автопарка, следит за картой в реальном времени, реагирует на тревоги и настраивает геозоны.
- **Driver**: водитель транспортного средства, получает назначенные маршруты и путевые листы через мобильное приложение.

## Внешние системы
- **Mapbox API**: картографический сервис для рендеринга тайлов, обратного геокодирования и оптимизации маршрутов.
- **Firebase Cloud Messaging**: облачный сервис Google для отправки push-уведомлений в мобильные приложения водителей.
- **Telegram Bot API**: шлюз мгновенных оповещений для дежурной службы диспетчеров при авариях и критических сбоях.

## Архитектура системы
- Входящие TCP-соединения от трекеров принимает **MQTT Broker** (EMQX), поддерживающий до 100 000 одновременных подключений.
- **Ingestion Service** (Go) слушает топики брокера MQTT, валидирует контрольные суммы пакетов и отправляет нормализованные JSON-события в шину данных.
- **Apache Kafka** — центральный распределённый брокер потоков сообщений (топики `telemetry.raw`, `telemetry.normalized`, `alerts`).
- **Geofence Worker** (Python) выполняет потоковый пространственный анализ координат, сверяя их с полигонами активных геозон и лимитами скорости.
- **Aggregator Worker** (Python) с интервалом в 1 минуту рассчитывает накопительный пробег, средний расход топлива и моточасы.
- **Fleet API** (FastAPI) предоставляет REST эндпоинты для фронтенда и push-обновления по WebSocket.
- **TimescaleDB** (расширение PostgreSQL для time-series) сохраняет весь массив сырых телеметрических точек с автоматическим партиционированием.
- **PostgreSQL** хранит справочные данные: автомобили, водители, полигоны геозон и учетные записи.
- **Redis** хранит актуальное последнее положение (last-known location) для каждой машины, обеспечивая мгновенную отдачу на карту.

## Модель данных
- `vehicles` (id uuid PK, vin, plate_number, model, status, created_at)
- `drivers` (id uuid PK, full_name, phone, license_number, created_at)
- `vehicle_assignments` (id uuid PK, vehicle_id FK -> vehicles, driver_id FK -> drivers, start_time, end_time)
- `telemetry_points` (id uuid PK, vehicle_id FK -> vehicles, latitude, longitude, speed, fuel_level, recorded_at)
- `geofences` (id uuid PK, name, polygon_geojson, speed_limit, is_active)
- `alerts` (id uuid PK, vehicle_id FK -> vehicles, alert_type, message, severity, created_at)

## Развёртывание
Один выделенный сервер Ubuntu 24.04 с Docker Compose.
Сети: `iot-ingress-net` (mqtt-broker) и `fleet-internal-net` (mqtt-broker, ingestion-service, kafka, geofence-worker, aggregator-worker, fleet-api, timescaledb, postgres, redis).
Тома: `ts_data` -> `/var/lib/postgresql/data`, `pg_data` -> `/var/lib/postgresql/data`, `kafka_data` -> `/var/lib/kafka/data`, `redis_data` -> `/data`.
Публичные порты: 1883/8883 (MQTT Broker), 80/443 (Fleet API).
Переменные окружения: `KAFKA_BROKERS`, `TIMESCALE_URL`, `DATABASE_URL`, `REDIS_URL`, `TELEGRAM_BOT_TOKEN`, `MAPBOX_KEY`.
