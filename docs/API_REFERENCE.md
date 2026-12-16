# Довідник REST API TraceBox (`v0.8.1`)

Базовий префікс більшості ендпоінтів: `/api/v1`.  
Інтерактивна OpenAPI-документація доступна за адресами `/docs` та `/openapi.json` у режимі `APP_ENV=development` (у `production` за замовчуванням вимкнена для зменшення поверхні атаки).

---

## 1. Механізми автентифікації

| Контекст | Заголовок / параметр | Де використовується |
|---|---|---|
| **Web UI / Адмін-API** | `Authorization: Bearer <jwt_access_token>` | Усі ендпоінти керування проєктами, Issues, ключами, налаштуваннями, користувачами, системою. |
| **Нативний Ingest** | `X-API-Key: tbx_<key>` | `POST /api/v1/ingest` |
| **Sentry-сумісний Ingest** | `X-Sentry-Auth: Sentry sentry_key=tbx_<key>, ...`, або `Authorization`, або `?sentry_key=tbx_<key>`, або `X-API-Key` | `POST /api/{project_id}/envelope/`, `POST /api/{project_id}/store/` |

Усі мутуючі запити Web UI проходять перевірку `Origin` / `Referer` (CSRF-захист).

---

## 2. Health та Setup

| Метод | Шлях | Доступ | Опис |
|---|---|---|---|
| `GET` | `/health/live` | Публічний | Liveness-проба (`status`, `service`, `version`). |
| `GET` | `/health/ready` | Публічний | Readiness-проба (перевіряє з'єднання з БД). |
| `GET` | `/api/v1/setup/status` | Публічний | Повертає `{ "needs_setup": bool }` для запуску Web Setup Wizard. |
| `POST` | `/api/v1/setup/complete` | Публічний (одноразово) | Створює першого адміністратора та стартові налаштування інстансу. Повертає `409`, якщо система вже налаштована. |
| `GET` | `/api/v1/public-config` | Публічний | Повертає безпечні публічні параметри брендингу (`instance_name`, `version`, `public_url`, `org_name`, `contact_email`, `repo_url`). |
| `GET` | `/downloads`, `/guides` | Публічний | Публічні сторінки завантаження SDK/шаблонів (із SHA-256) та інтерактивних інструкцій підключення. |
| `GET` | `/sdk/tracebox.js`, `/downloads/file/{file_id}`, `/api/v1/downloads/catalog` | Публічний | Allowlisted скачування SDK (`python-sdk`, `js-sdk`, `php-sdk`, `node-sdk`, `docker-compose`, `nginx-example`, `server-zip`) та пряме підключення JS SDK (CORS `*`). |
| `GET` | `/license`, `/privacy`, `/terms` | Публічний | HTML-сторінки ліцензії MIT, політики конфіденційності та умов використання з підстановкою реквізитів із БД. |

---

## 3. Автентифікація та користувачі

| Метод | Шлях | Роль | Опис |
|---|---|---|---|
| `POST` | `/api/v1/auth/login` | Публічний | Логін (`username`, `password`) → повертає JWT `access_token`. Захищений Dual-Key Lockout (`429` + `Retry-After`). |
| `POST` | `/api/v1/auth/logout` | Будь-яка | Додає `jti` поточного JWT до `revoked_tokens` (+ Redis). |
| `GET` | `/api/v1/auth/me` | Будь-яка | Профіль поточного користувача. |
| `GET` | `/api/v1/auth/profile` | Будь-яка | Розширений профіль: метадані поточної сесії (IP, `jti`, User-Agent, термін дії), лічильники та 10 останніх дій з аудиту. |
| `POST` | `/api/v1/auth/logout-all` | Будь-яка | Негайно завершує **всі** активні сесії користувача на всіх пристроях (`tokens_valid_after` + `revoked_tokens`). |
| `POST` | `/api/v1/auth/change-password` | Будь-яка | Зміна власного пароля з відкликанням поточного токена. |
| `GET` | `/api/v1/users` | `admin` | Список користувачів. |
| `POST` | `/api/v1/users` | `admin` | Створення користувача (`username`, `password`, `role`: `admin` \| `viewer`). |
| `PATCH` | `/api/v1/users/{user_id}` | `admin` | Оновлення ролі, статусу `is_active` або скидання пароля. |
| `DELETE` | `/api/v1/users/{user_id}` | `admin` | Видалення користувача (захист від видалення останнього активного адміна). |

---

## 4. Прийом подій (Ingest & Sentry Compatibility)

### 4.1. Нативний інгест: `POST /api/v1/ingest`

- **Заголовки:** `X-API-Key: tbx_...`, `Content-Type: application/json` (та `Origin` для `browser`-ключів).
- **Тіло запиту (основні поля):**

```json
{
  "level": "error",
  "platform": "python",
  "environment": "production",
  "release": "6.6.5",
  "exception_type": "ValueError",
  "message": "Invalid fuel quantity",
  "culprit": "app/services/fuel.py:42",
  "stacktrace": [
    { "filename": "app/services/fuel.py", "function": "log_refill", "lineno": 42, "in_app": true }
  ],
  "request": { "method": "POST", "url": "/api/v1/fuel" },
  "user": { "id": "42", "username": "operator" },
  "tags": { "module": "fuel" },
  "extra": {},
  "breadcrumbs": []
}
```

- **Відповідь `202 Accepted`:** `{ "event_id": "...", "issue_id": 12, "is_new_issue": false, "is_regression": false }`.
- **Помилки:** `401` (невірний/відкликаний ключ), `403` (заборонений `Origin`), `413` (перевищено `max_event_body_bytes`), `429` (перевищено `rate_limit_rpm`).

### 4.2. Sentry-сумісний інгест

| Метод | Шлях | Опис |
|---|---|---|
| `POST` | `/api/{project_id}/envelope/` | Прийом стандартних Sentry Envelopes (NDJSON; підтримка `Content-Encoding: gzip` і `deflate` із захистом від zip-bomb). Ігнорує non-error елементи (sessions/transactions) і зберігає error-події. |
| `POST` | `/api/{project_id}/store/` | Прийом класичного Sentry JSON Event payload (`gzip`/`deflate` підтримуються). |

Обидва маршрути приймають запити як із кінцевим `/`, так і без нього, та повертають `200 OK` із `{ "id": "<event_id>" }` (формат, очікуваний офіційними Sentry SDK).

---

## 5. Проєкти та API-ключі

| Метод | Шлях | Роль | Опис |
|---|---|---|---|
| `GET` | `/api/v1/projects` | Будь-яка | Список проєктів із кількістю відкритих Issues та активних ключів. |
| `POST` | `/api/v1/projects` | `admin` | Створення проєкту (`name`, `slug`, `platform`, `retention_days`). |
| `PATCH` | `/api/v1/projects/{project_id}` | `admin` | Оновлення назви, платформи, `retention_days`. |
| `DELETE` | `/api/v1/projects/{project_id}` | `admin` | Каскадне видалення проєкту, ключів, Issues, подій та webhooks. |
| `GET` | `/api/v1/projects/{project_id}/keys` | Будь-яка | Список API-ключів проєкту (масковані префікси + прапор `can_reveal` і `reveal_until`). |
| `POST` | `/api/v1/projects/{project_id}/keys` | `admin` | Генерація нового API-ключа (`label`, `key_type`: `server`\|`browser`, `allowed_origins`, `rate_limit_rpm`). Відповідь містить повний `raw_key` (`Cache-Control: no-store`). |
| `GET` | `/api/v1/projects/{project_id}/keys/{key_id}/reveal` | `admin` | Повертає розшифрований ключ у межах 48-годинного вікна (`Cache-Control: no-store`). Повертає `410 Gone` після завершення вікна або блокування. |
| `PATCH` | `/api/v1/projects/{project_id}/keys/{key_id}` | `admin` | Редагування `label`, `allowed_origins`, `rate_limit_rpm`. |
| `POST` | `/api/v1/projects/{project_id}/keys/{key_id}/rotate` | `admin` | Генерує нове значення ключа зі збереженням метаданих і новим вікном перегляду (`Cache-Control: no-store`). |
| `POST` | `/api/v1/projects/{project_id}/keys/{key_id}/lock` | `admin` | Достроково знищує зашифроване прев'ю ключа (`encrypted_key = NULL`). |
| `POST` | `/api/v1/projects/{project_id}/keys/{key_id}/revoke` | `admin` | Деактивує ключ (`is_active = false`). |
| `DELETE` | `/api/v1/projects/{project_id}/keys/{key_id}` | `admin` | Повне видалення запису ключа. |
| `POST` | `/api/v1/projects/{project_id}/test-event` | `admin` | Надсилає тестову подію у проєкт для швидкої перевірки UI/Webhooks. |

---

## 6. Issues, події та нотатки

| Метод | Шлях | Роль | Опис |
|---|---|---|---|
| `GET` | `/api/v1/issues/stats` | Будь-яка | KPI-метрики: відкриті Issues, події за 24 год, регресії, проєкти. |
| `GET` | `/api/v1/issues` | Будь-яка | Пагінований список Issues із фільтрами `project_id`, `status`, `level`, `environment`, `q`, `sort`. |
| `POST` | `/api/v1/issues/bulk` | `admin` | Масові дії (`resolve`, `reopen`, `ignore`, `delete`) з опціональним `resolved_in_release`. |
| `GET` | `/api/v1/issues/{issue_id}` | Будь-яка | Деталі Issue, остання подія, 24-годинний sparkline та список нотаток. |
| `PATCH` | `/api/v1/issues/{issue_id}` | `admin` | Зміна статусу (`open` \| `resolved` \| `ignored`) та опціональне поле `resolved_in_release`. |
| `DELETE` | `/api/v1/issues/{issue_id}` | `admin` | Видалення Issue та всіх його подій. |
| `GET` | `/api/v1/issues/{issue_id}/events` | Будь-яка | Пагінований список подій конкретного Issue. |
| `GET` | `/api/v1/issues/{issue_id}/events/{event_id}` | Будь-яка | Повний JSON-знімок конкретної події (stacktrace, request, breadcrumbs, extra). |
| `GET` | `/api/v1/issues/{issue_id}/notes` | Будь-яка | Список нотаток до Issue. |
| `POST` | `/api/v1/issues/{issue_id}/notes` | Будь-яка | Додавання нотатки (`body`). |
| `DELETE` | `/api/v1/issues/{issue_id}/notes/{note_id}` | Автор / `admin` | Видалення нотатки. |

---

## 7. Webhooks

| Метод | Шлях | Роль | Опис |
|---|---|---|---|
| `GET` | `/api/v1/projects/{project_id}/webhooks` | Будь-яка | Список webhooks проєкту (секрет не повертається). |
| `POST` | `/api/v1/projects/{project_id}/webhooks` | `admin` | Створення webhook (`name`, `url`, `secret` опціонально — автогенерується, `events`: `["new_issue", "regression"]`). Повертає секрет один раз. |
| `PATCH` | `/api/v1/projects/{project_id}/webhooks/{webhook_id}` | `admin` | Оновлення URL, назви, списку подій, `is_active` або зміна секрету. |
| `DELETE` | `/api/v1/projects/{project_id}/webhooks/{webhook_id}` | `admin` | Видалення webhook. |
| `POST` | `/api/v1/projects/{project_id}/webhooks/{webhook_id}/test` | `admin` | Синхронна тестова відправка `webhook.test` із поверненням HTTP-статусу або тексту помилки. |

---

## 8. Налаштування інстансу та система

| Метод | Шлях | Роль | Опис |
|---|---|---|---|
| `GET` | `/api/v1/settings` | `admin` | Повний набір ефективних налаштувань інстансу (11 редагованих ключів + версія). |
| `PUT` | `/api/v1/settings` | `admin` | Збереження налаштувань інстансу в таблицю `instance_settings` (діє миттєво без рестарту). |
| `GET` | `/api/v1/system/status` | `admin` | Діагностика: версія, рушій БД (SQLite WAL / PostgreSQL), статус Redis, розмір БД, лічильники таблиць, `uptime`. |
| `POST` | `/api/v1/system/maintenance` | `admin` | Ручний запуск retention-очищення подій і прострочених токенів. |
| `GET` | `/api/v1/system/backup` | `admin` | WAL-безпечне вивантаження резервної копії SQLite у `.zip` (з файлом `SHA256SUMS.txt`). |
| `GET` | `/api/v1/system/audit` | `admin` | Пагінований перегляд журналу аудиту `audit_logs` із фільтром за дією. |
| `POST` | `/api/v1/system/test-sanitizer` | `admin` | Інтерактивна перевірка Zero-Leak скраббера на тестовому тексті чи JSON (повертає замаскований результат і лічильник `[REDACTED]`). |

---

## 9. Сповіщення (`🔔` + Web Push VAPID) та PDF-звіти (`v0.8.0`)

| Метод | Шлях | Роль | Опис |
|---|---|---|---|
| `GET` | `/api/v1/notifications` | Будь-яка | Список сповіщень поточного користувача + `unread_count`. |
| `POST` | `/api/v1/notifications/{id}/read` | Будь-яка | Позначити сповіщення прочитаним. |
| `POST` | `/api/v1/notifications/read-all` | Будь-яка | Позначити всі сповіщення прочитаними. |
| `DELETE` | `/api/v1/notifications/clear` | Будь-яка | Очистити історію сповіщень користувача. |
| `GET` | `/api/v1/notifications/vapid-public-key` | Будь-яка | Публічний VAPID-ключ для підписки браузера/PWA (автогенерується в БД). |
| `POST` | `/api/v1/notifications/subscribe` | Будь-яка | Реєстрація HTTPS Push-підписки пристрою (`endpoint`, `p256dh`, `auth`). |
| `POST` | `/api/v1/notifications/unsubscribe` | Будь-яка | Видалення Push-підписки пристрою. |
| `POST` | `/api/v1/notifications/test-push` | Будь-яка | Тестове сповіщення одночасно в Центр сповіщень і на підписані Web Push пристрої. |
| `GET` | `/api/v1/reports/summary` | Будь-яка | JSON-прев'ю KPI та Issues за фільтрами (`project_id`, `days`/`date_from`/`date_to`, `status`, `level`). |
| `GET` | `/api/v1/reports/export-pdf` | Будь-яка | Завантаження структурованого A4 PDF-звіту (`application/pdf` + `X-Report-SHA256`). |
