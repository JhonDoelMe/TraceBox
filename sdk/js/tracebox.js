/**
 * TraceBox Browser / PWA / Capacitor micro-SDK (zero dependencies).
 *
 * Usage:
 *   <script src="/sdk/tracebox.js"></script>
 *   <script>
 *     TraceBox.init({
 *       url: "https://tracebox.example.com",
 *       apiKey: "tbx_...",
 *       environment: "production",
 *       release: "1.0.0"
 *     });
 *   </script>
 */
(function (root) {
  "use strict";

  const config = {
    ingestUrl: "",
    apiKey: "",
    environment: "production",
    release: null,
    platform: "javascript",
    maxBreadcrumbs: 20,
    maxEventsPerWindow: 10,
    windowMs: 30000,
    timeoutMs: 4000,
    maxRetries: 1,
    initialized: false,
  };

  let userContext = null;
  let globalTags = {};
  const breadcrumbs = [];
  const recentTimestamps = [];
  const dedupCache = new Map();
  const MAX_DEDUP_ENTRIES = 200;

  function generateUuid4() {
    try {
      if (root.crypto && typeof root.crypto.randomUUID === "function") {
        return root.crypto.randomUUID();
      }
      if (root.crypto && typeof root.crypto.getRandomValues === "function") {
        const bytes = new Uint8Array(16);
        root.crypto.getRandomValues(bytes);
        bytes[6] = (bytes[6] & 0x0f) | 0x40;
        bytes[8] = (bytes[8] & 0x3f) | 0x80;
        const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
        return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
      }
    } catch (_) {}
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (c) {
      const r = (Math.random() * 16) | 0;
      const v = c === "x" ? r : (r & 0x3) | 0x8;
      return v.toString(16);
    });
  }

  function addBreadcrumb(category, message, level, data) {
    breadcrumbs.push({
      timestamp: new Date().toISOString(),
      category: category || "default",
      message: message ? String(message).slice(0, 300) : null,
      level: level || "info",
      data: data || null,
    });
    if (breadcrumbs.length > config.maxBreadcrumbs) {
      breadcrumbs.shift();
    }
  }

  function parseStack(stackStr) {
    if (!stackStr || typeof stackStr !== "string") return [];
    const lines = stackStr.split("\n").slice(0, 40);
    const frames = [];

    for (const raw of lines) {
      const line = raw.trim();
      // Chrome / V8: "at func (https://site/app.js:10:20)" or "at https://site/app.js:10:20"
      let m = line.match(/^at\s+(?:(.+?)\s+\()?(.+?):(\d+):(\d+)\)?$/);
      if (m) {
        frames.push({
          filename: m[2],
          function: m[1] || "<anonymous>",
          lineno: Number(m[3]),
          colno: Number(m[4]),
          in_app: isInApp(m[2]),
        });
        continue;
      }
      // Firefox / Safari: "func@https://site/app.js:10:20"
      m = line.match(/^(.*?)@(.+?):(\d+):(\d+)$/);
      if (m) {
        frames.push({
          filename: m[2],
          function: m[1] || "<anonymous>",
          lineno: Number(m[3]),
          colno: Number(m[4]),
          in_app: isInApp(m[2]),
        });
      }
    }
    return frames.reverse();
  }

  function isInApp(filename) {
    if (!filename) return false;
    try {
      const origin = root.location && root.location.origin;
      if (origin && filename.startsWith(origin)) return true;
    } catch (_) {}
    return !/node_modules|cdn\.|unpkg\.|cdnjs\./i.test(filename);
  }

  function pruneDedupCache(now) {
    if (dedupCache.size < MAX_DEDUP_ENTRIES) return;
    dedupCache.forEach(function (ts, key) {
      if (now - ts >= 5000) dedupCache.delete(key);
    });
    if (dedupCache.size >= MAX_DEDUP_ENTRIES) dedupCache.clear();
  }

  function canSend(dedupKey) {
    if (!config.initialized || !config.ingestUrl || !config.apiKey) return false;
    const now = Date.now();
    while (recentTimestamps.length && now - recentTimestamps[0] > config.windowMs) {
      recentTimestamps.shift();
    }
    if (recentTimestamps.length >= config.maxEventsPerWindow) return false;

    pruneDedupCache(now);
    const lastSame = dedupCache.get(dedupKey);
    if (lastSame && now - lastSame < 5000) return false;

    dedupCache.set(dedupKey, now);
    recentTimestamps.push(now);
    return true;
  }

  const REDACTED = "[REDACTED]";
  const SENSITIVE_KEY_RE = /(password|passwd|pwd|secret|token|authorization|cookie|api_?key|private_?key|access_?key|client_?secret|dsn)/i;

  function scrubString(str) {
    if (typeof str !== "string") return str;
    return str
      .replace(/-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/gi, REDACTED)
      .replace(/\b(Bearer|Basic|Token)\s+[A-Za-z0-9\-._~+/]+=*/gi, "$1 " + REDACTED)
      .replace(/\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g, REDACTED)
      .replace(/\btbx_[A-Za-z0-9\-_]{16,}\b/g, REDACTED)
      .replace(/\b(?:GOCSPX-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{30,}|gh[pousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,})\b/g, REDACTED)
      .replace(/(\b[a-z][a-z0-9+.-]*:\/\/[^:@/\s]{1,64}:)([^@/\s]{1,256})(@)/gi, "$1" + REDACTED + "$3")
      .replace(/([?&](?:token|access_token|api_key|apikey|secret|password|sentry_key|sig)=)([^&#\s]+)/gi, "$1" + REDACTED);
  }

  function scrubValue(val, depth) {
    const d = depth || 0;
    if (d >= 6 || val === null || val === undefined || typeof val === "boolean" || typeof val === "number") {
      return val;
    }
    if (typeof val === "string") return scrubString(val);
    if (Array.isArray(val)) return val.slice(0, 100).map(function (i) { return scrubValue(i, d + 1); });
    if (typeof val === "object") {
      const out = {};
      Object.keys(val).slice(0, 100).forEach(function (k) {
        out[k] = SENSITIVE_KEY_RE.test(k) ? REDACTED : scrubValue(val[k], d + 1);
      });
      return out;
    }
    return scrubString(String(val));
  }

  function postWithRetry(bodyStr, attempt) {
    try {
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timer = controller
        ? setTimeout(function () {
            try { controller.abort(); } catch (_) {}
          }, config.timeoutMs)
        : null;

      fetch(config.ingestUrl, {
        method: "POST",
        mode: "cors",
        keepalive: true,
        signal: controller ? controller.signal : undefined,
        headers: {
          "Content-Type": "application/json",
          "X-API-Key": config.apiKey,
        },
        body: bodyStr,
      })
        .then(function (resp) {
          if (timer) clearTimeout(timer);
          if ((resp.status === 429 || resp.status >= 500) && attempt < config.maxRetries) {
            setTimeout(function () { postWithRetry(bodyStr, attempt + 1); }, 400 * (attempt + 1));
          }
        })
        .catch(function () {
          if (timer) clearTimeout(timer);
          if (attempt < config.maxRetries) {
            setTimeout(function () { postWithRetry(bodyStr, attempt + 1); }, 400 * (attempt + 1));
          }
        });
    } catch (_) {
      // Fail-safe: never disrupt host UI
    }
  }

  function sendPayload(payload) {
    const safePayload = scrubValue(payload, 0);
    const key = `${safePayload.exception_type || ""}:${(safePayload.message || "").slice(0, 120)}`;
    if (!canSend(key)) return null;

    postWithRetry(JSON.stringify(safePayload), 0);
    return safePayload.event_id;
  }

  function buildRequestContext() {
    try {
      return {
        url: root.location ? root.location.href : null,
        user_agent: root.navigator ? root.navigator.userAgent : null,
        viewport: root.innerWidth ? `${root.innerWidth}x${root.innerHeight}` : null,
      };
    } catch (_) {
      return null;
    }
  }

  function captureException(err, extraCtx) {
    if (!config.initialized) return null;
    const isErrObj = err && typeof err === "object";
    const excType = isErrObj && err.name ? String(err.name) : "Error";
    const message = isErrObj && err.message ? String(err.message) : String(err || "Unknown error");
    const stacktrace = isErrObj && err.stack ? parseStack(err.stack) : [];
    const eventId = generateUuid4();

    return sendPayload({
      event_id: eventId,
      timestamp: new Date().toISOString(),
      level: (extraCtx && extraCtx.level) || "error",
      environment: config.environment,
      release: config.release,
      platform: config.platform,
      exception_type: excType,
      message: message,
      stacktrace: stacktrace,
      request: buildRequestContext(),
      user: userContext,
      tags: Object.assign({}, globalTags, (extraCtx && extraCtx.tags) || {}),
      extra: (extraCtx && extraCtx.extra) || null,
      breadcrumbs: breadcrumbs.slice(),
    });
  }

  function captureMessage(message, extraCtx) {
    if (!config.initialized) return null;
    const eventId = generateUuid4();
    return sendPayload({
      event_id: eventId,
      timestamp: new Date().toISOString(),
      level: (extraCtx && extraCtx.level) || "info",
      environment: config.environment,
      release: config.release,
      platform: config.platform,
      message: String(message),
      request: buildRequestContext(),
      user: userContext,
      tags: Object.assign({}, globalTags, (extraCtx && extraCtx.tags) || {}),
      extra: (extraCtx && extraCtx.extra) || null,
      breadcrumbs: breadcrumbs.slice(),
    });
  }

  function installGlobalHandlers() {
    root.addEventListener("error", function (event) {
      if (event.error) {
        captureException(event.error);
      } else {
        captureException({
          name: "ErrorEvent",
          message: event.message || "Script error",
          stack: event.filename ? `at ${event.filename}:${event.lineno || 0}:${event.colno || 0}` : "",
        });
      }
    });

    root.addEventListener("unhandledrejection", function (event) {
      const reason = event.reason;
      if (reason instanceof Error) {
        captureException(reason, { tags: { mechanism: "unhandledrejection" } });
      } else {
        captureException(
          { name: "UnhandledRejection", message: typeof reason === "string" ? reason : JSON.stringify(reason) },
          { tags: { mechanism: "unhandledrejection" } }
        );
      }
    });

    if (root.document) {
      root.document.addEventListener(
        "click",
        function (ev) {
          const el = ev.target && ev.target.closest ? ev.target.closest("button, a, [data-action]") : null;
          if (!el) return;
          const label = (el.id ? `#${el.id}` : el.tagName.toLowerCase()) + (el.textContent ? ` "${el.textContent.trim().slice(0, 40)}"` : "");
          addBreadcrumb("ui.click", label, "info");
        },
        true
      );
    }

    root.addEventListener("hashchange", function () {
      addBreadcrumb("navigation", root.location ? root.location.href : "", "info");
    });
  }

  function init(options) {
    if (!options || !options.url || !options.apiKey) return;
    config.ingestUrl = String(options.url).replace(/\/+$/, "") + "/api/v1/ingest";
    config.apiKey = String(options.apiKey);
    config.environment = options.environment || "production";
    config.release = options.release || null;
    config.platform = options.platform || "javascript";
    if (options.maxBreadcrumbs) config.maxBreadcrumbs = options.maxBreadcrumbs;
    if (typeof options.timeoutMs === "number") config.timeoutMs = options.timeoutMs;
    if (typeof options.maxRetries === "number") config.maxRetries = Math.max(0, options.maxRetries);
    if (!config.initialized) {
      config.initialized = true;
      installGlobalHandlers();
    }
  }

  root.TraceBox = {
    init: init,
    captureException: captureException,
    captureMessage: captureMessage,
    addBreadcrumb: addBreadcrumb,
    setUser: function (user) { userContext = user || null; },
    setTags: function (tags) { globalTags = Object.assign({}, globalTags, tags || {}); },
  };
})(typeof window !== "undefined" ? window : globalThis);
