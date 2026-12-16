/**
 * TraceBox Browser / PWA / Capacitor micro-SDK (zero dependencies).
 *
 * Features:
 * - Automatic capture: window.error, unhandledrejection, optional console.warn/error,
 *   and controlled HTTP 5xx / network fetch failures (never spams handled 4xx).
 * - Client-side Zero-Leak secret scrubbing before payloads leave the browser.
 * - Stable UUIDv4 event_id, bounded deduplication, rate window, payload size cap,
 *   AbortController timeout, bounded retry on 429/5xx, keepalive / optional sendBeacon.
 * - Never stores API keys in localStorage or sessionStorage.
 */
(function (root) {
  "use strict";

  const config = {
    ingestUrl: "",
    beaconUrl: "",
    apiKey: "",
    environment: "production",
    release: null,
    platform: "javascript",
    maxBreadcrumbs: 20,
    maxEventsPerWindow: 15,
    windowMs: 30000,
    dedupWindowMs: 5000,
    timeoutMs: 4000,
    maxRetries: 1,
    maxPayloadBytes: 58000, // Safely below browser 64 KB fetch keepalive limit
    captureConsole: true,
    consoleLevels: ["warn", "error"],
    captureFetch: true,
    initialized: false,
  };

  let userContext = null;
  let globalTags = {};
  let globalHandlersInstalled = false;
  let consoleInstalled = false;
  let fetchInstalled = false;
  let inConsoleCapture = false;
  let origConsoleWarn = null;
  let origConsoleError = null;
  let origFetch = null;

  const breadcrumbs = [];
  const recentTimestamps = [];
  const dedupCache = new Map();
  const MAX_DEDUP_ENTRIES = 250;

  const REDACTED = "[REDACTED]";
  const SENSITIVE_KEY_RE = /(password|passwd|pwd|secret|token|authorization|cookie|set_?cookie|api_?key|private_?key|access_?key|client_?secret|refresh_?token|id_?token|session_?id|csrf|dsn|signature|credit_?card|card_?number|cvv|cvc|ssn|otp)/i;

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

  function luhnValid(digits) {
    if (digits.length < 13 || digits.length > 19 || !/^\d+$/.test(digits)) return false;
    let total = 0;
    for (let i = 0; i < digits.length; i++) {
      let n = Number(digits[digits.length - 1 - i]);
      if (i % 2 === 1) {
        n *= 2;
        if (n > 9) n -= 9;
      }
      total += n;
    }
    return total % 10 === 0;
  }

  function scrubString(str) {
    if (typeof str !== "string") return str;
    let out = str
      .replace(/-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/gi, REDACTED)
      .replace(/\b(Bearer|Basic|Token)\s+[A-Za-z0-9\-._~+/]+=*/gi, "$1 " + REDACTED)
      .replace(/\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g, REDACTED)
      .replace(/\btbx_[A-Za-z0-9\-_]{16,}\b/g, REDACTED)
      .replace(/\b\d{8,11}:AA[A-Za-z0-9_-]{28,}\b/g, REDACTED)
      .replace(/\b(?:GOCSPX-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{30,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{30,}|glpat-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}|rk_(?:live|test)_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{16,})\b/g, REDACTED)
      .replace(/(\b[a-z][a-z0-9+.-]*:\/\/[^:@/\s]{1,64}:)([^@/\s]{1,256})(@)/gi, "$1" + REDACTED + "$3")
      .replace(/([?&](?:token|access_token|refresh_token|id_token|api_key|apikey|key|secret|password|passwd|pwd|sentry_key|sig|signature|auth|code)=)([^&#\s]+)/gi, "$1" + REDACTED)
      .replace(/(\b(?:password|passwd|pwd|secret|api_key|apikey|access_token|refresh_token|client_secret|private_key)\b\s*[:=]\s*['"]?)([^\s'",;}{)\]]{4,})/gi, "$1" + REDACTED);

    out = out.replace(/\b(?:\d[ -]?){13,19}\b/g, function (match) {
      const digits = match.replace(/[ -]/g, "");
      return luhnValid(digits) ? REDACTED : match;
    });
    return out.length > 2048 ? out.slice(0, 2033) + "...[TRUNCATED]" : out;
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

  function sanitizeUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== "string") return "";
    try {
      const base = root.location && root.location.origin ? root.location.origin : "https://localhost";
      const parsed = new URL(rawUrl, base);
      parsed.username = "";
      parsed.password = "";
      const params = parsed.searchParams;
      const keys = [];
      params.forEach(function (_v, k) { keys.push(k); });
      keys.forEach(function (k) {
        if (SENSITIVE_KEY_RE.test(k) || /^(key|auth|code|sig|sentry_key)$/i.test(k)) {
          params.set(k, REDACTED);
        }
      });
      const qs = params.toString();
      const isRelative = !/^https?:\/\//i.test(rawUrl);
      if (isRelative) {
        return parsed.pathname + (qs ? "?" + qs : "");
      }
      return parsed.origin + parsed.pathname + (qs ? "?" + qs : "");
    } catch (_) {
      return scrubString(String(rawUrl)).slice(0, 512);
    }
  }

  function addBreadcrumb(category, message, level, data) {
    breadcrumbs.push({
      timestamp: new Date().toISOString(),
      category: category || "default",
      message: message ? scrubString(String(message)).slice(0, 300) : null,
      level: level || "info",
      data: data ? scrubValue(data, 0) : null,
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
      let m = line.match(/^at\s+(?:(.+?)\s+\()?(.+?):(\d+):(\d+)\)?$/);
      if (m) {
        frames.push({
          filename: sanitizeUrl(m[2]),
          function: m[1] || "<anonymous>",
          lineno: Number(m[3]),
          colno: Number(m[4]),
          in_app: isInApp(m[2]),
        });
        continue;
      }
      m = line.match(/^(.*?)@(.+?):(\d+):(\d+)$/);
      if (m) {
        frames.push({
          filename: sanitizeUrl(m[2]),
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
      if (now - ts >= config.dedupWindowMs) dedupCache.delete(key);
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
    if (lastSame && now - lastSame < config.dedupWindowMs) return false;

    dedupCache.set(dedupKey, now);
    recentTimestamps.push(now);
    return true;
  }

  function serializeBoundedPayload(payload) {
    const safePayload = scrubValue(payload, 0);
    let bodyStr = JSON.stringify(safePayload);
    if (bodyStr.length <= config.maxPayloadBytes) {
      return { safePayload: safePayload, bodyStr: bodyStr };
    }
    const trimmed = Object.assign({}, safePayload);
    delete trimmed.breadcrumbs;
    if (trimmed.extra && typeof trimmed.extra === "object") {
      trimmed.extra = { _truncated: "payload trimmed to fit maxPayloadBytes" };
    }
    if (Array.isArray(trimmed.stacktrace) && trimmed.stacktrace.length > 25) {
      trimmed.stacktrace = trimmed.stacktrace.slice(-25);
    }
    if (typeof trimmed.message === "string" && trimmed.message.length > 1500) {
      trimmed.message = trimmed.message.slice(0, 1485) + "...[TRUNCATED]";
    }
    return { safePayload: trimmed, bodyStr: JSON.stringify(trimmed) };
  }

  function transportFetch() {
    // Always use unwrapped fetch so SDK traffic is never re-intercepted
    return origFetch || root.fetch;
  }

  function postWithRetry(bodyStr, attempt) {
    const doFetch = transportFetch();
    if (typeof doFetch !== "function") return;

    try {
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timer = controller
        ? setTimeout(function () {
            try { controller.abort(); } catch (_) {}
          }, config.timeoutMs)
        : null;

      doFetch.call(root, config.ingestUrl, {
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
            const retryAfter = Number(resp.headers && resp.headers.get && resp.headers.get("Retry-After"));
            const delayMs = retryAfter > 0 ? Math.min(retryAfter * 1000, 10000) : 400 * (attempt + 1);
            setTimeout(function () { postWithRetry(bodyStr, attempt + 1); }, delayMs);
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

  function sendViaBeaconIfConfigured(bodyStr) {
    try {
      if (config.beaconUrl && root.navigator && typeof root.navigator.sendBeacon === "function") {
        const blob = new Blob([bodyStr], { type: "application/json" });
        return root.navigator.sendBeacon(config.beaconUrl, blob);
      }
    } catch (_) {}
    return false;
  }

  function sendPayload(payload, options) {
    const serialized = serializeBoundedPayload(payload);
    const sp = serialized.safePayload;
    const topFrame = Array.isArray(sp.stacktrace) && sp.stacktrace.length
      ? sp.stacktrace[sp.stacktrace.length - 1].filename
      : "";
    const reqUrl = sp.request && sp.request.url ? sp.request.url : "";
    const key = [
      sp.level || "error",
      sp.exception_type || "",
      String(sp.message || "").slice(0, 120),
      topFrame || "",
      reqUrl.slice(0, 120),
    ].join("|");

    if (!canSend(key)) return null;

    if (options && options.preferBeacon && sendViaBeaconIfConfigured(serialized.bodyStr)) {
      return sp.event_id;
    }
    postWithRetry(serialized.bodyStr, 0);
    return sp.event_id;
  }

  function buildRequestContext(overrides) {
    try {
      const base = {
        url: root.location ? sanitizeUrl(root.location.href) : null,
        user_agent: root.navigator ? root.navigator.userAgent : null,
        viewport: root.innerWidth ? `${root.innerWidth}x${root.innerHeight}` : null,
      };
      return overrides ? Object.assign(base, overrides) : base;
    } catch (_) {
      return overrides || null;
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
      request: buildRequestContext(extraCtx && extraCtx.request),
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
      request: buildRequestContext(extraCtx && extraCtx.request),
      user: userContext,
      tags: Object.assign({}, globalTags, (extraCtx && extraCtx.tags) || {}),
      extra: (extraCtx && extraCtx.extra) || null,
      breadcrumbs: breadcrumbs.slice(),
    });
  }

  function captureApiError(info) {
    if (!config.initialized || !info) return null;
    const status = typeof info.status === "number" ? info.status : null;
    const method = String(info.method || "GET").toUpperCase();
    const cleanUrl = sanitizeUrl(String(info.url || ""));
    const level = info.level || (status && status >= 500 ? "error" : "warning");
    const msg = info.message || (status ? `API ${method} ${cleanUrl} failed with HTTP ${status}` : `API ${method} ${cleanUrl} network error`);
    const eventId = generateUuid4();

    return sendPayload({
      event_id: eventId,
      timestamp: new Date().toISOString(),
      level: level,
      environment: config.environment,
      release: config.release,
      platform: config.platform,
      exception_type: status ? `HTTP${status}Error` : "ApiNetworkError",
      message: String(msg),
      culprit: `${method} ${cleanUrl}`.slice(0, 255),
      request: buildRequestContext({
        method: method,
        url: cleanUrl,
        status_code: status,
      }),
      user: userContext,
      tags: Object.assign(
        { source: "api", http_method: method },
        status ? { http_status: String(status) } : {},
        globalTags,
        info.tags || {}
      ),
      extra: info.extra || null,
      breadcrumbs: breadcrumbs.slice(),
    });
  }

  function formatConsoleArgs(args) {
    const parts = [];
    for (let i = 0; i < args.length; i++) {
      const a = args[i];
      if (a instanceof Error) {
        parts.push(`${a.name}: ${a.message}`);
      } else if (typeof a === "string") {
        parts.push(a);
      } else {
        try {
          parts.push(JSON.stringify(a));
        } catch (_) {
          parts.push(String(a));
        }
      }
    }
    return parts.join(" ").trim();
  }

  function installConsoleInterception() {
    if (consoleInstalled || !root.console) return;
    origConsoleWarn = typeof root.console.warn === "function" ? root.console.warn.bind(root.console) : null;
    origConsoleError = typeof root.console.error === "function" ? root.console.error.bind(root.console) : null;

    function wrap(origFn, levelName) {
      if (!origFn) return origFn;
      return function traceboxConsoleWrapper() {
        const args = Array.prototype.slice.call(arguments);
        // Always invoke original console method untouched
        origFn.apply(root.console, args);

        if (!config.initialized || !config.captureConsole || inConsoleCapture) return;
        const allowed = Array.isArray(config.consoleLevels) ? config.consoleLevels : ["warn", "error"];
        const wantKey = levelName === "warning" ? "warn" : "error";
        if (allowed.indexOf(wantKey) === -1) return;

        inConsoleCapture = true;
        try {
          const text = formatConsoleArgs(args);
          if (!text || text.indexOf("[TraceBox]") !== -1 || (config.ingestUrl && text.indexOf(config.ingestUrl) !== -1)) {
            return;
          }
          const errObj = args.find(function (a) { return a instanceof Error; });
          if (errObj) {
            captureException(errObj, {
              level: levelName,
              tags: { source: "console." + wantKey },
              extra: text !== errObj.message ? { console_message: text.slice(0, 1000) } : null,
            });
          } else {
            captureMessage(text.slice(0, 2000), {
              level: levelName,
              tags: { source: "console." + wantKey },
            });
          }
        } catch (_) {
        } finally {
          inConsoleCapture = false;
        }
      };
    }

    if (origConsoleWarn) root.console.warn = wrap(origConsoleWarn, "warning");
    if (origConsoleError) root.console.error = wrap(origConsoleError, "error");
    consoleInstalled = true;
  }

  function isOwnMonitoringUrl(urlStr) {
    if (!urlStr) return false;
    if (config.ingestUrl && urlStr.indexOf(config.ingestUrl) !== -1) return true;
    if (config.beaconUrl && urlStr.indexOf(config.beaconUrl) !== -1) return true;
    if (urlStr.indexOf("/api/tracebox-config") !== -1) return true;
    return false;
  }

  function installFetchInterception() {
    if (fetchInstalled || typeof root.fetch !== "function") return;
    origFetch = root.fetch;

    root.fetch = function traceboxFetchWrapper(input, initOpts) {
      const rawUrl = typeof input === "string"
        ? input
        : (input && typeof input.url === "string" ? input.url : String(input || ""));
      const method = String((initOpts && initOpts.method) || (input && input.method) || "GET").toUpperCase();

      if (!config.initialized || !config.captureFetch || isOwnMonitoringUrl(rawUrl)) {
        return origFetch.apply(this, arguments);
      }

      const cleanUrl = sanitizeUrl(rawUrl);
      const promise = origFetch.apply(this, arguments);

      return promise.then(
        function (resp) {
          try {
            if (resp) {
              if (resp.status >= 500) {
                addBreadcrumb("http", `${method} ${cleanUrl} -> ${resp.status}`, "error");
                captureApiError({
                  method: method,
                  url: cleanUrl,
                  status: resp.status,
                  level: "error",
                  tags: { source: "fetch" },
                });
              } else if (resp.status >= 400) {
                // Handled 4xx responses are recorded only as breadcrumbs (no noisy error events)
                addBreadcrumb("http", `${method} ${cleanUrl} -> ${resp.status}`, "warning");
              }
            }
          } catch (_) {}
          return resp;
        },
        function (err) {
          try {
            const isOnline = !root.navigator || root.navigator.onLine !== false;
            const isAbort = err && err.name === "AbortError";
            addBreadcrumb("http", `${method} ${cleanUrl} -> network error`, "warning");
            if (isOnline && !isAbort) {
              captureApiError({
                method: method,
                url: cleanUrl,
                status: null,
                level: "warning",
                message: `Fetch ${method} ${cleanUrl} failed: ${(err && err.message) || "NetworkError"}`,
                tags: { source: "fetch" },
              });
            }
          } catch (_) {}
          throw err;
        }
      );
    };

    fetchInstalled = true;
  }

  function installGlobalHandlers() {
    if (globalHandlersInstalled) return;
    globalHandlersInstalled = true;

    root.addEventListener("error", function (event) {
      if (event.error) {
        captureException(event.error, { tags: { mechanism: "window.onerror" } });
      } else {
        captureException(
          {
            name: "ErrorEvent",
            message: event.message || "Script error",
            stack: event.filename ? `at ${event.filename}:${event.lineno || 0}:${event.colno || 0}` : "",
          },
          { tags: { mechanism: "window.onerror" } }
        );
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
      addBreadcrumb("navigation", root.location ? sanitizeUrl(root.location.href) : "", "info");
    });
  }

  function init(options) {
    if (!options || !options.url || !options.apiKey) return;
    config.ingestUrl = String(options.url).replace(/\/+$/, "") + "/api/v1/ingest";
    config.beaconUrl = options.beaconUrl ? String(options.beaconUrl) : "";
    config.apiKey = String(options.apiKey);
    config.environment = options.environment || "production";
    config.release = options.release || null;
    config.platform = options.platform || "javascript";
    if (options.maxBreadcrumbs) config.maxBreadcrumbs = options.maxBreadcrumbs;
    if (typeof options.timeoutMs === "number") config.timeoutMs = options.timeoutMs;
    if (typeof options.maxRetries === "number") config.maxRetries = Math.max(0, options.maxRetries);
    if (typeof options.maxPayloadBytes === "number") config.maxPayloadBytes = Math.max(4096, options.maxPayloadBytes);
    if (typeof options.captureConsole === "boolean") config.captureConsole = options.captureConsole;
    if (Array.isArray(options.consoleLevels)) config.consoleLevels = options.consoleLevels.slice();
    if (typeof options.captureFetch === "boolean") config.captureFetch = options.captureFetch;

    config.initialized = true;
    installGlobalHandlers();
    if (config.captureConsole) installConsoleInterception();
    if (config.captureFetch) installFetchInterception();
  }

  function setOptions(partial) {
    if (!partial || typeof partial !== "object") return;
    if (typeof partial.captureConsole === "boolean") {
      config.captureConsole = partial.captureConsole;
      if (config.captureConsole && config.initialized) installConsoleInterception();
    }
    if (Array.isArray(partial.consoleLevels)) config.consoleLevels = partial.consoleLevels.slice();
    if (typeof partial.captureFetch === "boolean") {
      config.captureFetch = partial.captureFetch;
      if (config.captureFetch && config.initialized) installFetchInterception();
    }
  }

  root.TraceBox = {
    init: init,
    setOptions: setOptions,
    captureException: captureException,
    captureMessage: captureMessage,
    captureApiError: captureApiError,
    addBreadcrumb: addBreadcrumb,
    sanitizeUrl: sanitizeUrl,
    setUser: function (user) { userContext = user || null; },
    setTags: function (tags) { globalTags = Object.assign({}, globalTags, tags || {}); },
  };
})(typeof window !== "undefined" ? window : globalThis);
