# Архитектурное исследование: Платформа видеостриминга StreamWave

## 1. Введение и бизнес-контекст
Платформа StreamWave предназначена для публикации, хранения и адаптивной доставки видеоконтента пользователям. Авторы видеоконтента (Creators) загружают исходные медиафайлы через веб-студию или мобильное приложение, а зрители (Viewers) просматривают видеопотоки в форматах HLS/DASH с адаптивным битрейтом (ABR). Система должна обеспечивать отказоустойчивость, защиту авторских прав (DRM) и высокую скорость отдачи через CDN.

## 2. Действующие лица и внешние системы
### Пользователи (акторы):
- **Зрители** (Viewers): просматривают видеокаталог, запускают воспроизведение видеопотока, ставят лайки и сохраняют историю просмотров.
- **Авторы контента** (Creators): управляют своими каналами, загружают видеоролики, настраивают метаданные (название, описание, превью).

### Внешние интеграции:
- **CDN Provider** (внешняя сеть доставки контента, например Fastly/Cloudflare): кэширует манифесты и видеосегменты (.m3u8, .ts, .m4s) на edge-узлах близко к пользователю для минимизации задержек.
- **DRM License API** (внешний сервис шифрования и лицензирования Widevine/FairPlay): генерирует ключи шифрования контента и проверяет права на выдачу лицензий воспроизведения.

## 3. Архитектура сервисов и компонентов
Вся архитектура строится на микросервисных принципах и асинхронной обработке «тяжёлых» медиафайлов:
- **Edge Proxy**: входной обратный прокси и шлюз API на базе Nginx. Терминирует HTTPS/TLS, выполняет маршрутизацию запросов к внутренним сервисам и проксирует раздачу статических манифестов.
- **Catalog Service**: бэкенд-сервис на Go/Gin. Управляет каталогом видео, поиском, рекомендациями, каналами и пользовательскими метаданными.
- **Upload Service**: сервис приёма медиафайлов на Python FastAPI. Валидирует входящие видеофайлы, генерирует presigned URL или принимает чанковые загрузки и сохраняет исходные медиафайлы в объектное хранилище. По завершении загрузки публикует событие `VideoUploaded` в брокер сообщений.
- **Transcoding Worker**: масштабируемый воркер фоновой обработки (FFmpeg + Python). Слушает события `VideoUploaded` из Kafka, скачивает исходное видео из объектного хранилища, нарезает его на мультибитрейтные профили (1080p, 720p, 480p) с HLS-плейлистами, обращается к **DRM License API** для шифрования сегментов, загружает готовые чанки обратно в хранилище и обновляет статус публикации в базе данных.
- **Apache Kafka**: распределённый брокер сообщений для асинхронных очередей обработки видео (`video.uploads`, `video.transcoded`).
- **PostgreSQL**: реляционная база данных для хранения информации о каналах, видео, плейлистах и просмотрах.
- **Redis**: оперативный кэш горячих метаданных каталога и сессий зрителей.
- **MinIO Storage**: S3-совместимое распределённое объектное хранилище для исходных видеофайлов (`raw-videos`) и нарезанных адаптивных HLS-сегментов (`streaming-assets`).

## 4. Модель данных
В базе данных PostgreSQL выделены следующие сущности:
- `channels` (id uuid PK, author_name string, description string, created_at timestamp)
- `videos` (id uuid PK, channel_id uuid FK -> channels, title string, duration_sec int, status string, created_at timestamp)
- `video_assets` (id uuid PK, video_id uuid FK -> videos, resolution string, bitrate int, manifest_path string)
- `playlists` (id uuid PK, channel_id uuid FK -> channels, name string, is_public boolean)
- `views` (id uuid PK, video_id uuid FK -> videos, user_ip string, watched_sec int, watched_at timestamp)

Связи внешних ключей:
- `channels` -> `videos` (1:N)
- `videos` -> `video_assets` (1:N)
- `channels` -> `playlists` (1:N)
- `videos` -> `views` (1:N)

## 5. Взаимодействие компонентов и сетевые потоки
1. Зрители отправляют запросы через HTTPS в **Edge Proxy**, который перенаправляет запросы чтения в **Catalog Service** или обращается к **CDN Provider** за сегментами потока.
2. Авторы загружают видеоролики через **Edge Proxy** в **Upload Service**.
3. **Upload Service** сохраняет бинарный файл в **MinIO Storage** через протокол S3 API, после чего публикует событие в **Apache Kafka**.
4. **Transcoding Worker** вычитывает задачу из **Apache Kafka**, забирает файл из **MinIO Storage**, запрашивает ключи у **DRM License API** через HTTPS, складывает нарезанные чанки обратно в **MinIO Storage** и обновляет статус в **PostgreSQL** через SQL.
5. **Catalog Service** читает и обновляет метаданные в **PostgreSQL** по протоколу SQL, а также кэширует ответы в **Redis**.

## 6. Развёртывание и Docker
Инфраструктура разворачивается на хосте Ubuntu 24.04 с помощью Docker Compose:
- Сети:
  - `edge-net`: объединяет Edge Proxy с публичными клиентами и внутренними шлюзами.
  - `media-net`: внутренняя изолированная сеть для Catalog Service, Upload Service, воркеров, баз данных и хранилища.
- Тома:
  - `stream_pg_data`: персистентные данные PostgreSQL (`/var/lib/postgresql/data`).
  - `stream_minio_data`: хранилище медиафайлов MinIO (`/data`).
  - `stream_redis_data`: персистентность Redis (`/data`).
- Контейнеры:
  - `edge-proxy` (Nginx, порты 80:80, 443:443, сети: `edge-net`, `media-net`)
  - `catalog-service` (Go, сеть: `media-net`)
  - `upload-service` (FastAPI, сеть: `media-net`)
  - `transcoding-worker` (Python/FFmpeg, сеть: `media-net`)
  - `kafka` (Confluent Kafka, сеть: `media-net`)
  - `postgres` (PostgreSQL 16, сеть: `media-net`)
  - `redis` (Redis 7, сеть: `media-net`)
  - `minio` (MinIO, сеть: `media-net`)
