# Керівництво з SDK, Sentry-сумісності та Webhooks

TraceBox підтримує два рівноправних способи інтеграції клієнтських проєктів:
1. **Офіційні Sentry SDK** (рекомендовано для екосистем із готовими інтеграціями — Python, JS/TS, React, Vue, Flutter, Go, PHP, Java/.NET).
2. **Власні мікро-SDK із нульовими залежностями** (`sdk/python/tracebox.py`, `sdk/js/tracebox.js`) — мінімальний розмір і повний контроль.

---

## 1. Підключення через офіційний Sentry SDK

У картці кожного API-ключа (протягом 48-годинного вікна перегляду) TraceBox автоматично формує готовий **Sentry DSN**:

```text
https://<API_KEY>@<YOUR_TRACEBOX_HOST>/<PROJECT_ID>
```

### Python (`sentry-sdk`)
```python
import sentry_sdk

sentry_sdk.init(
    dsn="https://tbx_YOUR_SERVER_KEY@tracebox.example.com/1",
    environment="production",
    release="1.2.0",
    traces_sample_rate=0.0,  # TraceBox фокусується на зборі помилок
)
```

### JavaScript / Browser (`@sentry/browser`)
> Для браузера обов'язково створіть ключ типу **`browser`** і вкажіть домен сайту в `Allowed Origins` (наприклад, `https://app.example.com`).

```javascript
import * as Sentry from "@sentry/browser";

Sentry.init({
  dsn: "https://tbx_YOUR_BROWSER_KEY@tracebox.example.com/1",
  environment: "production",
  release: "1.2.0",
});
```

### Flutter / Dart (`sentry_flutter`)
```dart
await SentryFlutter.init((options) {
  options.dsn = 'https://tbx_YOUR_KEY@tracebox.example.com/1';
  options.environment = 'production';
  options.release = '1.2.0';
});
```

---

## 2. Нативний Python / FastAPI SDK (`sdk/python/tracebox.py`)

- **Залежності:** `0` (використовує лише Python stdlib: `urllib.request`, `threading`, `queue`, `traceback`).
- **Неблокуюча відправка:** події ставляться в обмежену чергу й відправляються фоновим daemon-потоком із таймаутом. Збої мережі ніколи не зупиняють основний додаток.

```python
from fastapi import FastAPI
import tracebox

app = FastAPI()

tracebox.init(
    url="https://tracebox.example.com",
    api_key="tbx_YOUR_SERVER_KEY",
    environment="production",
    release="1.0.0",
    in_app_prefixes=("app/", "backend/"),
)

# Автоматичний перехоплювач необроблених 5xx-винятків FastAPI / Starlette
tracebox.install_fastapi(app)
```

Ручне логування винятків і повідомлень:

```python
try:
    process_payment()
except Exception as exc:
    tracebox.capture_exception(
        exc,
        level="error",
        tags={"module": "billing"},
        extra={"order_id": 123},
        user={"id": "42"},
    )

tracebox.capture_message("Fallback provider activated", level="warning")

# За потреби дочекатися відправки черги при завершенні процесу
tracebox.flush(timeout=2.0)
```

---

## 3. Нативний Browser / PWA / Capacitor SDK (`sdk/js/tracebox.js`)

- **Залежності:** `0` (ES5-сумісний IIFE, підключається звичайним `<script src="/js/tracebox.js"></script>`).
- **Що перехоплює автоматично:**
  - `window.onerror` (синхронні JS-винятки),
  - `window.onunhandledrejection` (необроблені Promise),
  - breadcrumbs кліків і змін `hashchange`.
- **Дедуплікація на клієнті:** вбудований анти-флуд фільтр не відправляє однакові помилки частіше ніж раз на кілька секунд.

```html
<script src="/js/tracebox.js"></script>
<script>
  window.TraceBox.init({
    url: "https://tracebox.example.com",
    apiKey: "tbx_YOUR_BROWSER_KEY",
    environment: "production",
    release: "1.0.0",
  });

  // Опціонально: контекст користувача та теги
  window.TraceBox.setUser({ id: "42", username: "operator" });
  window.TraceBox.setTags({ client: "pwa" });
</script>
```

Доступні методи `window.TraceBox`:
- `init(options)` — ініціалізація та встановлення глобальних перехоплювачів.
- `captureException(error, extraCtx)` — ручна відправка винятку.
- `captureMessage(message, extraCtx)` — відправка текстової події.
- `addBreadcrumb(category, message, level, data)` — додавання кроку перед помилкою.
- `setUser(user)` / `setTags(tags)` — глобальний контекст.

> **Важливо щодо CSP:** якщо ваш веб-додаток використовує `Content-Security-Policy`, додайте домен TraceBox до директиви `connect-src`.

---

## 4. Пряма відправка через cURL

```bash
curl -X POST "https://tracebox.example.com/api/v1/ingest" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: tbx_YOUR_SERVER_KEY" \
  -d '{
    "level": "error",
    "platform": "python",
    "environment": "production",
    "release": "1.0.0",
    "exception_type": "RuntimeError",
    "message": "Manual test error from cURL"
  }'
```

---

## 5. Прийом і перевірка Webhooks (HMAC-SHA256)

TraceBox надсилає HTTP `POST` (таймаут, без редіректів) на події `new_issue` та `regression` (і `webhook.test` при ручному тесті).

### Заголовки запиту
- `X-TraceBox-Event`: `new_issue` | `regression` | `webhook.test`
- `X-TraceBox-Timestamp`: Unix timestamp у секундах (рядок)
- `X-TraceBox-Signature`: `sha256=<hex_hmac>`

### Алгоритм перевірки підпису

Підписується рядок: `f"{timestamp}.".encode("utf-8") + raw_request_body_bytes` за допомогою HMAC-SHA256 та вашого Webhook Secret.

#### Приклад перевірки на Python
```python
import hashlib
import hmac
import time


def verify_tracebox_signature(
    secret: str, timestamp: str, raw_body: bytes, signature_header: str, max_skew_sec: int = 300
) -> bool:
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(int(time.time()) - ts) > max_skew_sec:
        return False

    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        f"{ts}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header or "")
```

#### Приклад перевірки на Node.js
```javascript
const crypto = require("crypto");

function verifyTraceBoxSignature(secret, timestamp, rawBodyBuffer, signatureHeader) {
  const payload = Buffer.concat([Buffer.from(`${timestamp}.`, "utf8"), rawBodyBuffer]);
  const expected = "sha256=" + crypto.createHmac("sha256", secret).update(payload).digest("hex");
  const a = Buffer.from(expected, "utf8");
  const b = Buffer.from(signatureHeader || "", "utf8");
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}
```
