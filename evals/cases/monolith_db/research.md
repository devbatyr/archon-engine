# Исследование: монолитная система базы знаний DocuWiki

## Контекст
DocuWiki — внутренняя корпоративная база знаний компании.
Система построена по классической монолитной архитектуре без микросервисного разделения для простоты поддержки небольшой командой.

## Роли (Акторы)
- **Employee**: рядовой сотрудник компании, читает документацию и оставляет комментарии.
- **Editor**: автор статей, создаёт новые материалы, правит разделы и прикрепляет документы.
- **Admin**: администратор системы, управляет категориями, правами доступа и глобальными настройками.

## Внешние интеграции
- **Corporate LDAP**: сервер Active Directory / OpenLDAP для сквозной аутентификации сотрудников по корпоративным учётным записям.
- **SMTP Mail Server**: почтовый шлюз компании для отправки дайджестов изменений и уведомлений о подписках на статьи.

## Архитектура системы
- Входной точкой служит **Nginx Reverse Proxy**, который терминирует HTTPS-соединения, раздаёт статические файлы и проксирует трафик на приложение.
- **DocuWiki Monolith** (Django + Gunicorn) объединяет серверный рендеринг HTML-страниц, бизнес-логику управления статьями, версионирование и права доступа.
- **Celery Worker** (Python) выполняет ресурсоёмкие асинхронные задачи: полнотекстовую переиндексацию, сборку PDF-архивов статей и отправку email.
- **PostgreSQL 16** выступает единым реляционным хранилищем для всех пользователей, категорий, статей и истории правок.
- **Redis** используется одновременно как кэш страниц и объектов, а также в роли легковесного брокера сообщений для Celery.

## Модель данных
- `users` (id uuid PK, username, email, full_name, is_admin, created_at)
- `categories` (id uuid PK, title, slug, description)
- `articles` (id uuid PK, category_id FK -> categories, author_id FK -> users, title, slug, content, created_at)
- `revisions` (id uuid PK, article_id FK -> articles, author_id FK -> users, content_diff, comment, created_at)
- `attachments` (id uuid PK, article_id FK -> articles, filename, file_path, file_size)

## Развёртывание
Развёртывание на одном виртуальном сервере Ubuntu 24.04 в Docker Compose.
Сеть: единая внутренняя сеть `docu-net`.
Тома: `pg_data` -> `/var/lib/postgresql/data`, `redis_data` -> `/data`, `media_data` -> `/media`.
Публичные порты: 80 и 443 на Nginx.
Переменные окружения: `DATABASE_URL`, `REDIS_URL`, `LDAP_SERVER_URI`, `SECRET_KEY`, `EMAIL_HOST`.
