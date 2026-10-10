# Исследование: B2B SaaS-платформа TeamFlow с поддержкой мультитенантности

## Контекст
Платформа TeamFlow предоставляет организациям рабочие пространства (tenants) для ведения проектов и задач.
Каждая организация изолирована на уровне данных (tenant_id). Пользователи входят через SSO корпоративного провайдера или логин/пароль.

## Роли (Акторы)
- **Tenant Admin**: администратор компании, управляет тарифным планом, пользователями и настройками интеграций.
- **Member**: рядовой сотрудник компании, создаёт проекты и перемещает задачи на досках.
- **Platform Admin**: внутренний администратор платформы, следит за глобальным состоянием сервисов и метриками.

## Внешние интеграции
- **Auth0**: внешний сервис идентификации и SSO (OAuth 2.0 / SAML).
- **Stripe Billing**: внешний платёжный провайдер для рекуррентного списания подписок по тарифам.
- **Slack API**: внешняя платформа мессенджера для отправки уведомлений о событиях в корпоративные каналы тенанта.

## Архитектура сервисов
- Входящий трафик принимает **API Gateway** (Traefik / Nginx) с проверкой JWT-токенов, разрешением tenant_id и защитой от перегрузки (Rate Limiting).
- Статический фронтенд отдаёт **Web SPA** (React в Nginx).
- **Tenant Manager** (FastAPI) обрабатывает регистрацию организаций, приглашения пользователей и проверку прав доступа.
- **Task Service** (FastAPI) отвечает за управление проектами, канбан-досками, задачами и комментариями.
- **Billing Worker** (Python) синхронизирует события оплаты из Stripe, проверяет статус подписки и блокирует функции при неоплате.
- **Webhook Worker** (Python) асинхронно доставляет уведомления в Slack API и отправляет вебхуки во внешние системы клиентов.
- **Tenant PostgreSQL** (PostgreSQL 16) — реляционная СУБД с Row-Level Security и индексацией по tenant_id.
- **Redis** используется для распределённого кэширования сессий, прав пользователей и лимитов запросов.
- **RabbitMQ** выступает брокером сообщений для внутренних событий (`TenantCreated`, `TaskUpdated`, `InvoicePaid`).
- **MinIO** — объектное хранилище S3 для прикрепляемых к задачам файлов и аватаров.

## Модель данных
- `tenants` (id uuid PK, name, plan, status, created_at)
- `users` (id uuid PK, tenant_id FK -> tenants, email, role, created_at)
- `projects` (id uuid PK, tenant_id FK -> tenants, name, status, created_at)
- `tasks` (id uuid PK, project_id FK -> projects, title, assignee_id FK -> users, status, priority)
- `subscriptions` (id uuid PK, tenant_id FK -> tenants, stripe_customer_id, plan, status, current_period_end)

## Инфраструктура и развёртывание
Развёртывание на одном хосте Ubuntu 24.04 в Docker Compose.
Сети: `public-net` (api-gateway, web-spa) и `internal-net` (api-gateway, tenant-manager, task-service, billing-worker, webhook-worker, postgres, redis, rabbitmq, minio).
Тома: `tenant_pg_data` -> `/var/lib/postgresql/data`, `redis_data` -> `/data`, `minio_data` -> `/data`.
Публичные порты: 80 и 443 на API Gateway.
Переменные окружения: `DATABASE_URL`, `REDIS_URL`, `RABBITMQ_URL`, `STRIPE_SECRET_KEY`, `AUTH0_DOMAIN`, `JWT_SECRET`.
