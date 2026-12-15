/**
 * TraceBox Browser / PWA / Capacitor micro-SDK (zero dependencies).
 *
 * Usage:
 *   <script src="/js/tracebox.js"></script>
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
    initialized: false,
  };

  let userContext = null;
  let globalTags = {};
  const breadcrumbs = [];
  const recentTimestamps = [];
  const dedupCache = new Map();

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

  function canSend(dedupKey) {
    if (!config.initialized || !config.ingestUrl || !config.apiKey) return false;
    const now = Date.now();
    while (recentTimestamps.length && now - recentTimestamps[0] > config.windowMs) {
      recentTimestamps.shift();
    }
    if (recentTimestamps.length >= config.maxEventsPerWindow) return false;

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
      .replace(/\b(Bearer|Basic|Token)\s+[A-Za-z0-9\-._~+/]+=*/gi, "$1 " + REDACTED)
      .replace(/\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g, REDACTED)
      .replace(/\btbx_[A-Za-z0-9\-_]{16,}\b/g, REDACTED)
      .replace(/\b(?:GOCSPX-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{30,}|gh[pousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,})\b/g, REDACTED)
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

  function sendPayload(payload) {
    const safePayload = scrubValue(payload, 0);
    const key = `${safePayload.exception_type || ""}:${(safePayload.message || "").slice(0, 120)}`;
    if (!canSend(key)) return;

    try {
      fetch(config.ingestUrl, {
        method: "POST",
        mode: "cors",
        keepalive: true,
        headers: {
          "Content-Type": "application/json",
          "X-API-Key": config.apiKey,
        },
        body: JSON.stringify(safePayload),
      }).catch(function () {});
    } catch (_) {
      // Fail-safe: never disrupt host UI
    }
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
    if (!config.initialized) return;
    const isErrObj = err && typeof err === "object";
    const excType = isErrObj && err.name ? String(err.name) : "Error";
    const message = isErrObj && err.message ? String(err.message) : String(err || "Unknown error");
    const stacktrace = isErrObj && err.stack ? parseStack(err.stack) : [];

    sendPayload({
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
    if (!config.initialized) return;
    sendPayload({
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
