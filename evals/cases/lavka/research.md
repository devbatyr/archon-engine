# Исследование: сервис приёма заказов и фоновой обработки

## Контекст
Интернет-магазин «Лавка». Покупатели оформляют заказы через веб-сайт, администраторы управляют каталогом через админ-панель.

## Предлагаемая архитектура
- Весь внешний трафик проходит через **API Gateway** (Nginx + проверка JWT).
- **Order Service** (FastAPI) принимает заказы, сохраняет их в **PostgreSQL 16** со статусом `PENDING` и публикует событие `OrderCreated` в **RabbitMQ**.
- **Payment Worker** читает `OrderCreated` из RabbitMQ, вызывает внешний платёжный шлюз **Stripe API** (HTTPS/REST), после подтверждения переводит заказ в `PAID`.
- Stripe присылает результат платежа также вебхуком `POST /webhooks/stripe` на API Gateway.
- **Notification Worker** отправляет покупателю чек по email через **SendGrid**.
- **Redis** хранит сессии и кэш каталога товаров.
- Фото товаров лежат в **MinIO** (S3-совместимое хранилище).

## Данные
- `users` (id uuid PK, email, password_hash, created_at)
- `orders` (id uuid PK, user_id FK -> users, status, total_amount, created_at)
- `order_items` (id uuid PK, order_id FK -> orders, product_id FK -> products, quantity, price)
- `products` (id uuid PK, name, sku, price, stock_quantity)
- `payments` (id uuid PK, order_id FK -> orders, amount, provider, status, paid_at)

## Развёртывание
Один сервер Ubuntu 24.04, Docker Compose. Сети: `frontend-net` (gateway, order-service), `backend-net` (order-service, workers, postgres, redis, rabbitmq, minio).
Порты наружу: gateway 80/443. Тома: `pg_data` -> `/var/lib/postgresql/data`, `redis_data` -> `/data`, `minio_data` -> `/data`.
Переменные окружения: `DATABASE_URL`, `RABBITMQ_URL`, `STRIPE_API_KEY`, `SENDGRID_API_KEY`, `JWT_SECRET`.
