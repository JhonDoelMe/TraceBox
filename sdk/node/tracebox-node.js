/**
 * TraceBox Node.js / Express / Fastify micro-SDK (single file, zero dependencies, Node 18+).
 *
 * Usage:
 *   const tracebox = require("./tracebox-node");
 *   tracebox.init({
 *     url: "https://tracebox.example.com",
 *     apiKey: "tbx_YOUR_SERVER_KEY",
 *     environment: "production",
 *     release: "1.0.0",
 *   });
 *   tracebox.installGlobalHandlers();
 *   app.use(tracebox.expressErrorHandler());
 */
"use strict";

const crypto = require("crypto");
const http = require("http");
const https = require("https");

const SDK_USER_AGENT = "tracebox-node/0.8.2";
const REDACTED = "[REDACTED]";
const SENSITIVE_KEY_RE = /(password|passwd|pwd|secret|token|authorization|cookie|api_?key|private_?key|access_?key|client_?secret|dsn)/i;
const MAX_DEDUP_ENTRIES = 500;

const state = {
  ingestUrl: "",
  apiKey: "",
  environment: "production",
  release: null,
  timeoutMs: 3000,
  maxRetries: 1,
  retryBackoffMs: 250,
  dedupWindowMs: 2000,
  initialized: false,
  user: null,
  tags: {},
};

const inFlight = new Set();
const dedupCache = new Map();

function scrubString(str) {
  if (typeof str !== "string") return str;
  return str
    .replace(/-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/gi, REDACTED)
    .replace(/\b(Bearer|Basic|Token)\s+[A-Za-z0-9\-._~+/]+=*/gi, "$1 " + REDACTED)
    .replace(/\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g, REDACTED)
    .replace(/\btbx_[A-Za-z0-9\-_]{16,}\b/g, REDACTED)
    .replace(/\b\d{8,11}:AA[A-Za-z0-9_-]{28,}\b/g, REDACTED)
    .replace(/\b(?:GOCSPX-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{30,}|gh[pousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,})\b/g, REDACTED)
    .replace(/(\b[a-z][a-z0-9+.-]*:\/\/[^:@/\s]{1,64}:)([^@/\s]{1,256})(@)/gi, "$1" + REDACTED + "$3")
    .replace(/([?&](?:token|access_token|api_key|apikey|secret|password|sentry_key|sig)=)([^&#\s]+)/gi, "$1" + REDACTED);
}

function scrubValue(val, depth = 0) {
  if (depth >= 6 || val === null || val === undefined || typeof val === "boolean" || typeof val === "number") {
    return val;
  }
  if (typeof val === "string") return scrubString(val);
  if (Array.isArray(val)) return val.slice(0, 100).map((item) => scrubValue(item, depth + 1));
  if (typeof val === "object") {
    const out = {};
    for (const k of Object.keys(val).slice(0, 100)) {
      out[k] = SENSITIVE_KEY_RE.test(k) ? REDACTED : scrubValue(val[k], depth + 1);
    }
    return out;
  }
  return scrubString(String(val));
}

function parseStack(stack) {
  if (!stack || typeof stack !== "string") return [];
  const frames = [];
  for (const raw of stack.split("\n").slice(0, 40)) {
    const line = raw.trim();
    const m = line.match(/^at\s+(?:(.+?)\s+\()?(.+?):(\d+):(\d+)\)?$/);
    if (m) {
      const filename = m[2];
      frames.push({
        filename,
        function: m[1] || "<anonymous>",
        lineno: Number(m[3]),
        colno: Number(m[4]),
        in_app: !filename.includes("node_modules") && !filename.startsWith("node:"),
      });
    }
  }
  return frames.reverse();
}

function shouldDropDuplicate(payload) {
  if (state.dedupWindowMs <= 0) return false;
  const now = Date.now();
  if (dedupCache.size >= MAX_DEDUP_ENTRIES) {
    for (const [k, ts] of dedupCache.entries()) {
      if (now - ts >= state.dedupWindowMs) dedupCache.delete(k);
    }
    if (dedupCache.size >= MAX_DEDUP_ENTRIES) dedupCache.clear();
  }
  const key = `${payload.exception_type || ""}:${String(payload.message || "").slice(0, 120)}`;
  const prev = dedupCache.get(key);
  if (prev && now - prev < state.dedupWindowMs) {
    return true;
  }
  dedupCache.set(key, now);
  return false;
}

function postOnce(parsed, body) {
  return new Promise((resolve) => {
    try {
      const transport = parsed.protocol === "https:" ? https : http;
      const req = transport.request(
        {
          hostname: parsed.hostname,
          port: parsed.port || (parsed.protocol === "https:" ? 443 : 80),
          path: parsed.pathname + parsed.search,
          method: "POST",
          timeout: state.timeoutMs,
          headers: {
            "Content-Type": "application/json",
            "Content-Length": body.length,
            "X-API-Key": state.apiKey,
            "User-Agent": SDK_USER_AGENT,
          },
        },
        (res) => {
          res.resume();
          resolve({ ok: res.statusCode >= 200 && res.statusCode < 300, statusCode: res.statusCode });
        }
      );
      req.on("error", () => resolve({ ok: false, statusCode: 0 }));
      req.on("timeout", () => {
        req.destroy();
        resolve({ ok: false, statusCode: 0 });
      });
      req.write(body);
      req.end();
    } catch (_) {
      resolve({ ok: false, statusCode: 0 });
    }
  });
}

function sendPayload(payload) {
  if (!state.initialized || !state.ingestUrl || !state.apiKey) return null;
  if (shouldDropDuplicate(payload)) return null;

  let body;
  let parsed;
  try {
    body = Buffer.from(JSON.stringify(scrubValue(payload)), "utf8");
    parsed = new URL(state.ingestUrl);
  } catch (_) {
    return null;
  }

  const job = (async () => {
    const attempts = 1 + Math.max(0, state.maxRetries);
    for (let attempt = 1; attempt <= attempts; attempt++) {
      const res = await postOnce(parsed, body);
      if (res.ok) return;
      const retryable = res.statusCode === 0 || res.statusCode === 429 || res.statusCode >= 500;
      if (!retryable || attempt >= attempts) return;
      await new Promise((r) => setTimeout(r, state.retryBackoffMs * attempt));
    }
  })();

  inFlight.add(job);
  job.finally(() => inFlight.delete(job));
  return payload.event_id;
}

async function flush(timeoutMs = 2000) {
  if (!inFlight.size) return true;
  const allDone = Promise.allSettled(Array.from(inFlight)).then(() => true);
  const timedOut = new Promise((resolve) => setTimeout(() => resolve(false), timeoutMs));
  return Promise.race([allDone, timedOut]);
}

async function close(timeoutMs = 2000) {
  state.initialized = false;
  return flush(timeoutMs);
}

function init(options = {}) {
  const url = String(options.url || "").trim().replace(/\/+$/, "");
  const apiKey = String(options.apiKey || options.api_key || "").trim();
  if (!url || !apiKey) {
    state.initialized = false;
    return;
  }
  state.ingestUrl = `${url}/api/v1/ingest`;
  state.apiKey = apiKey;
  state.environment = String(options.environment || process.env.NODE_ENV || "production");
  state.release = options.release ? String(options.release) : null;
  state.timeoutMs = Number(options.timeoutMs || 3000);
  state.maxRetries = typeof options.maxRetries === "number" ? Math.max(0, options.maxRetries) : 1;
  state.retryBackoffMs = typeof options.retryBackoffMs === "number" ? Math.max(0, options.retryBackoffMs) : 250;
  state.dedupWindowMs = typeof options.dedupWindowMs === "number" ? Math.max(0, options.dedupWindowMs) : 2000;
  state.initialized = true;
}

function captureException(err, ctx = {}) {
  if (!state.initialized) return null;
  const error = err instanceof Error ? err : new Error(String(err));
  const eventId = crypto.randomUUID();
  return sendPayload({
    event_id: eventId,
    timestamp: new Date().toISOString(),
    level: ctx.level || "error",
    environment: state.environment,
    release: state.release,
    platform: "node",
    exception_type: error.name || "Error",
    message: error.message || String(err),
    stacktrace: parseStack(error.stack),
    request: ctx.request || null,
    user: ctx.user || state.user,
    tags: Object.assign({}, state.tags, ctx.tags || {}),
    extra: ctx.extra || null,
  });
}

function captureMessage(message, ctx = {}) {
  if (!state.initialized) return null;
  const eventId = crypto.randomUUID();
  return sendPayload({
    event_id: eventId,
    timestamp: new Date().toISOString(),
    level: ctx.level || "info",
    environment: state.environment,
    release: state.release,
    platform: "node",
    exception_type: null,
    message: String(message),
    request: ctx.request || null,
    user: ctx.user || state.user,
    tags: Object.assign({}, state.tags, ctx.tags || {}),
    extra: ctx.extra || null,
  });
}

function expressErrorHandler() {
  return function traceboxExpressMiddleware(err, req, res, next) {
    captureException(err, {
      request: {
        method: req.method,
        url: req.originalUrl || req.url,
      },
    });
    next(err);
  };
}

function installGlobalHandlers() {
  process.on("unhandledRejection", (reason) => {
    captureException(reason, { tags: { mechanism: "unhandledRejection" } });
  });
  process.on("uncaughtExceptionMonitor", (err) => {
    captureException(err, { level: "fatal", tags: { mechanism: "uncaughtException" } });
  });
}

module.exports = {
  init,
  flush,
  close,
  captureException,
  captureMessage,
  expressErrorHandler,
  installGlobalHandlers,
  setUser: (u) => { state.user = u || null; },
  setTags: (t) => { state.tags = Object.assign({}, state.tags, t || {}); },
};
