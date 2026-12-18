(() => {
  "use strict";

  const PWA_DISMISS_KEY = "tracebox_pwa_dismissed_until";
  const PWA_DISMISS_DAYS = 7;

  const state = {
    user: null,
    publicConfig: {
      instance_name: "TraceBox",
      version: "0.8.2",
      public_url: "",
      org_name: "TraceBox Self-Hosted",
      contact_email: "",
      repo_url: "",
      default_retention_days: 30,
      key_reveal_hours: 48,
    },
    projects: [],
    selectedProjectId: null,
    issuesPage: 1,
    issuesStatus: "unresolved",
    issuesItems: [],
    selectedIssueIds: new Set(),
    currentIssueDetail: null,
    currentEventsList: [],
    currentEventIdx: 0,
    currentEventDetail: null,
    currentNotes: [],
    showLibFrames: false,
    quickstartLang: "python",
    revealedKeys: new Map(),
    deferredInstallPrompt: null,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function safeHttpUrl(value) {
    const raw = String(value || "").trim();
    if (!raw) return "";
    try {
      const parsed = new URL(raw);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return parsed.href;
      }
    } catch (_) {}
    return "";
  }

  let toastTimer = null;
  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  async function copyText(text, okMsg = "Скопійовано в буфер") {
    try {
      await navigator.clipboard.writeText(text);
      showToast(okMsg);
    } catch {
      showToast("Не вдалося скопіювати");
    }
  }

  function formatTimeAgo(iso) {
    if (!iso) return "—";
    const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
    if (diffSec < 60) return `${diffSec}с тому`;
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}хв тому`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}год тому`;
    return `${Math.floor(diffSec / 86400)}дн тому`;
  }

  function formatRemaining(seconds) {
    if (!seconds || seconds <= 0) return "";
    const hours = Math.floor(seconds / 3600);
    const mins = Math.floor((seconds % 3600) / 60);
    if (hours >= 1) return `${hours} год ${mins} хв`;
    return `${Math.max(1, mins)} хв`;
  }

  function formatDateTime(iso) {
    if (!iso) return "—";
    return new Date(iso).toLocaleString("uk-UA");
  }

  async function api(path, options = {}) {
    const opts = {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const resp = await fetch(path, opts);
    if (resp.status === 401 && !path.includes("/auth/login")) {
      showLogin();
      throw new Error("Unauthorized");
    }
    if (resp.status === 204) return null;
    const data = await resp.json().catch(() => null);
    if (!resp.ok) {
      const detail = data?.detail;
      const msg = typeof detail === "string" ? detail : `HTTP ${resp.status}`;
      throw new Error(msg);
    }
    return data;
  }

  /* Dynamic Public Config (Zero-Hardcode Branding & Footer) */
  function applyPublicConfig(cfg) {
    if (!cfg) return;
    state.publicConfig = { ...state.publicConfig, ...cfg };
    const name = state.publicConfig.instance_name || "TraceBox";
    const ver = `v${state.publicConfig.version || "0.8.2"}`;
    const org = state.publicConfig.org_name || "TraceBox Self-Hosted";
    const email = (state.publicConfig.contact_email || "").trim();
    const repo = safeHttpUrl(state.publicConfig.repo_url);

    document.title = `${name} — Error Tracker`;
    document.querySelectorAll(".js-brand-name").forEach((el) => { el.textContent = name; });
    document.querySelectorAll(".js-app-version").forEach((el) => { el.textContent = ver; });
    document.querySelectorAll(".js-reveal-hours").forEach((el) => {
      el.textContent = String(state.publicConfig.key_reveal_hours || 48);
    });

    const projRet = $("projRetention");
    if (projRet && !projRet.dataset.touched) {
      projRet.value = String(state.publicConfig.default_retention_days || 30);
    }

    const emailHtml = email
      ? ` · <a href="mailto:${escapeHtml(email)}">${escapeHtml(email)}</a>`
      : "";
    document.querySelectorAll(".js-footer-copy").forEach((el) => {
      el.innerHTML = `© <strong>${escapeHtml(org)}</strong>, 2026${emailHtml}`;
    });

    const repoLink = repo
      ? `<span class="footer-dot">•</span><a href="${escapeHtml(repo)}" target="_blank" rel="noopener">Репозиторій</a>`
      : "";
    document.querySelectorAll(".js-legal-links").forEach((el) => {
      el.innerHTML = `
        <a href="/downloads">Плагіни</a>
        <span class="footer-dot">•</span>
        <a href="/guides">Інструкції</a>
        <span class="footer-dot">•</span>
        <a href="/license" target="_blank" rel="noopener">Ліцензія MIT</a>
        <span class="footer-dot">•</span>
        <a href="/privacy" target="_blank" rel="noopener">Конфіденційність</a>
        <span class="footer-dot">•</span>
        <a href="/terms" target="_blank" rel="noopener">Умови використання</a>
        ${repoLink}
      `;
    });
  }

  async function loadPublicConfig() {
    try {
      const cfg = await api("/api/v1/public-config");
      applyPublicConfig(cfg);
    } catch (_) {}
  }

  /* 3-Mode Theme: auto -> dark -> light */
  const THEME_LABELS = { auto: "Авто", dark: "Темна", light: "Світла" };
  const THEME_ICONS = {
    auto: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 3v18a9 9 0 0 0 0-18z" fill="currentColor"/></svg>',
    dark: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>',
    light: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>',
  };

  function applyTheme(mode) {
    const effective =
      mode === "auto"
        ? window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches
          ? "light"
          : "dark"
        : mode;
    document.documentElement.setAttribute("data-theme", effective);
    const meta = $("metaThemeColor");
    if (meta) meta.setAttribute("content", effective === "light" ? "#fafafa" : "#141415");

    const btn = $("themeToggleBtn");
    if (btn) {
      const isNarrow = window.innerWidth <= 820;
      btn.innerHTML = isNarrow ? THEME_ICONS[mode] : `${THEME_ICONS[mode]} ${THEME_LABELS[mode]}`;
      btn.title = `Тема: ${THEME_LABELS[mode]}`;
    }
    document.querySelectorAll("#drawerThemeGroup .pill, #profileThemeGroup .pill").forEach((p) => {
      p.classList.toggle("active", p.dataset.themeSet === mode);
    });
  }

  function setThemeMode(mode) {
    localStorage.setItem("tracebox_theme_mode", mode);
    applyTheme(mode);
    showToast(`Тема: ${THEME_LABELS[mode]}`);
  }

  function initTheme() {
    let mode = localStorage.getItem("tracebox_theme_mode") || "auto";
    if (!THEME_LABELS[mode]) mode = "auto";
    applyTheme(mode);

    if (window.matchMedia) {
      window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => {
        if ((localStorage.getItem("tracebox_theme_mode") || "auto") === "auto") {
          applyTheme("auto");
        }
      });
    }
    window.addEventListener("resize", () => {
      applyTheme(localStorage.getItem("tracebox_theme_mode") || "auto");
    });

    $("themeToggleBtn").addEventListener("click", () => {
      const order = ["auto", "dark", "light"];
      const cur = localStorage.getItem("tracebox_theme_mode") || "auto";
      setThemeMode(order[(order.indexOf(cur) + 1) % order.length]);
    });

    document.querySelectorAll("#drawerThemeGroup .pill, #profileThemeGroup .pill").forEach((btn) => {
      btn.addEventListener("click", () => setThemeMode(btn.dataset.themeSet));
    });
  }

  /* PWA Service Worker & Top Install Banner with "Пізніше" */
  function isPwaDismissed() {
    try {
      const until = Number(localStorage.getItem(PWA_DISMISS_KEY) || "0");
      return until > Date.now();
    } catch {
      return false;
    }
  }

  function initPwa() {
    if ("serviceWorker" in navigator) {
      window.addEventListener("load", () => {
        navigator.serviceWorker.register("/sw.js").catch(() => {});
      });
    }
    window.addEventListener("beforeinstallprompt", (e) => {
      e.preventDefault();
      state.deferredInstallPrompt = e;
      if (!isPwaDismissed()) {
        $("pwaInstallBanner")?.classList.remove("hidden");
      }
    });
    window.addEventListener("appinstalled", () => {
      $("pwaInstallBanner")?.classList.add("hidden");
      state.deferredInstallPrompt = null;
    });
    $("pwaInstallBtn")?.addEventListener("click", async () => {
      if (!state.deferredInstallPrompt) return;
      state.deferredInstallPrompt.prompt();
      await state.deferredInstallPrompt.userChoice;
      state.deferredInstallPrompt = null;
      $("pwaInstallBanner")?.classList.add("hidden");
    });
    $("pwaDismissBtn")?.addEventListener("click", () => {
      const until = Date.now() + PWA_DISMISS_DAYS * 24 * 3600 * 1000;
      try { localStorage.setItem(PWA_DISMISS_KEY, String(until)); } catch (_) {}
      $("pwaInstallBanner")?.classList.add("hidden");
    });
  }

  /* Mobile Drawer */
  function openDrawer() {
    $("mobileDrawer").classList.remove("hidden");
    $("drawerBackdrop").classList.remove("hidden");
  }
  function closeDrawer() {
    $("mobileDrawer").classList.add("hidden");
    $("drawerBackdrop").classList.add("hidden");
  }

  /* Auth & Shell */
  function clearSessionState() {
    state.user = null;
    state.projects = [];
    state.selectedProjectId = null;
    state.issuesItems = [];
    state.selectedIssueIds.clear();
    state.currentIssueDetail = null;
    state.currentEventsList = [];
    state.currentEventDetail = null;
    state.currentNotes = [];
    state.revealedKeys.clear();
    if (notifPollTimer) {
      clearInterval(notifPollTimer);
      notifPollTimer = null;
    }
    $("notifPanel")?.classList.add("hidden");
    $("notifBadge")?.classList.add("hidden");
  }

  function showSetup() {
    clearSessionState();
    closeDrawer();
    $("appShell").classList.add("hidden");
    $("loginView").classList.add("hidden");
    $("setupView").classList.remove("hidden");
  }

  function applyAuthProvidersUI(providers) {
    const allowReg = providers ? Boolean(providers.allow_self_registration) : Boolean(state.publicConfig?.allow_self_registration ?? true);
    const googleEnabled = providers
      ? Boolean(providers.google_enabled)
      : Boolean(state.publicConfig?.google_oauth_enabled && state.publicConfig?.google_client_id && state.publicConfig?.google_client_secret_set);
    state.authProviders = { allow_self_registration: allowReg, google_enabled: googleEnabled };

    if ($("authModeTabs")) {
      $("authModeTabs").classList.toggle("hidden", !allowReg);
      if (!allowReg) {
        $("loginForm")?.classList.remove("hidden");
        $("registerForm")?.classList.add("hidden");
      }
    }
    if ($("googleAuthBlock")) {
      $("googleAuthBlock").classList.toggle("hidden", !googleEnabled);
    }
  }

  async function loadAuthProviders() {
    try {
      const p = await api("/api/v1/auth/providers");
      applyAuthProvidersUI(p);
    } catch (_) {
      applyAuthProvidersUI(null);
    }
  }

  function handleOAuthRedirectParams() {
    const params = new URLSearchParams(window.location.search);
    const ok = params.get("oauth");
    const err = params.get("oauth_error");
    if (!ok && !err) return;
    const cleanUrl = window.location.pathname + window.location.hash;
    window.history.replaceState({}, "", cleanUrl);
    if (ok === "registered") {
      showToast("Реєстрація через Google успішна! Ваша роль: user");
    } else if (ok === "linked") {
      showToast("Google-акаунт успішно прив'язано");
    } else if (ok === "ok") {
      showToast("Успішний вхід через Google");
    } else if (err) {
      const errMap = {
        cancelled: "Вхід через Google скасовано",
        invalid_state: "Недійсний стан OAuth (спробуйте ще раз)",
        disabled: "Google OAuth вимкнено адміністратором",
        registration_disabled: "Самостійна реєстрація вимкнена адміністратором",
        account_disabled: "Ваш обліковий запис заблоковано адміністратором",
        google_already_linked: "Цей Google-акаунт уже прив'язаний до іншого користувача",
        unverified_email: "Email у Google не підтверджено",
      };
      showToast(errMap[err] || `Помилка Google OAuth: ${err}`);
    }
  }

  function showLogin() {
    clearSessionState();
    closeDrawer();
    $("appShell").classList.add("hidden");
    $("setupView").classList.add("hidden");
    $("loginView").classList.remove("hidden");
    loadAuthProviders();
  }

  async function enterApp(user) {
    state.user = user;
    $("setupView").classList.add("hidden");
    $("loginView").classList.add("hidden");
    $("appShell").classList.remove("hidden");
    const label = `${user.username} (${user.role})`;
    $("currentUserBadge").textContent = label;
    $("drawerUserLabel").textContent = label;

    const isAdmin = user.role === "admin";
    const canMutateIssues = user.role === "admin" || user.role === "member";
    document.querySelectorAll(".js-admin-only").forEach((el) => {
      el.classList.toggle("hidden", !isAdmin);
    });
    $("createProjectBox").classList.remove("hidden");
    $("adminUsersCard").classList.toggle("hidden", !isAdmin);
    $("btnDeleteIssue").classList.toggle("hidden", !isAdmin);
    $("bulkDeleteBtn").classList.toggle("hidden", !isAdmin);
    ["btnResolve", "btnIgnore", "btnReopen", "bulkResolveBtn", "bulkIgnoreBtn", "bulkReopenBtn"].forEach((id) => {
      if ($(id)) $(id).classList.toggle("hidden", !canMutateIssues);
    });

    await loadProjects();
    startNotifPolling();
    refreshPushUi();
    applyInitialRouteFromHash();
  }

  function buildRouteHash(route) {
    if (!route) return "#issues";
    if (route.issueId) return `#issue-${route.issueId}`;
    if (route.tab === "settings" && route.subtab && route.subtab !== "general") {
      return `#settings/${route.subtab}`;
    }
    return `#${route.tab || "issues"}`;
  }

  function syncHistory(route, mode = "push") {
    if (!window.history || typeof window.history.pushState !== "function") return;
    const normalized = {
      tab: route.tab || "issues",
      subtab: route.tab === "settings" ? (route.subtab || "general") : null,
      issueId: route.issueId ? Number(route.issueId) : null,
    };
    const nextHash = buildRouteHash(normalized);
    const cur = window.history.state;
    const isSame =
      cur &&
      cur.tab === normalized.tab &&
      (cur.subtab || null) === normalized.subtab &&
      (cur.issueId || null) === normalized.issueId &&
      window.location.hash === nextHash;

    if (mode === "replace") {
      window.history.replaceState(normalized, "", nextHash);
    } else if (!isSame) {
      window.history.pushState(normalized, "", nextHash);
    }
  }

  function parseRouteHash(rawHash) {
    const h = String(rawHash || "").replace(/^#/, "").trim();
    const issueMatch = h.match(/^issue-(\d+)$/);
    if (issueMatch) {
      return { tab: "issues", subtab: null, issueId: Number(issueMatch[1]) };
    }
    const settingsMatch = h.match(/^settings(?:\/([a-z-]+))?$/);
    if (settingsMatch && state.user?.role === "admin") {
      const allowedSubs = new Set(["general", "storage", "users", "audit"]);
      const sub = settingsMatch[1] && allowedSubs.has(settingsMatch[1]) ? settingsMatch[1] : "general";
      return { tab: "settings", subtab: sub, issueId: null };
    }
    const allowedTabs = new Set(["issues", "projects", "reports", "profile"]);
    if (allowedTabs.has(h)) {
      return { tab: h, subtab: null, issueId: null };
    }
    return { tab: "issues", subtab: null, issueId: null };
  }

  function applyRoute(route, opts = {}) {
    const r = route || { tab: "issues", subtab: null, issueId: null };
    if (r.issueId) {
      openIssueDetail(r.issueId, { pushHistory: false });
      return;
    }
    const targetTab = r.tab === "settings" && state.user?.role !== "admin" ? "issues" : (r.tab || "issues");
    switchTab(targetTab, { pushHistory: false });
    if (targetTab === "settings" && r.subtab) {
      switchSettingsSubTab(r.subtab, { pushHistory: false });
    }
    if (opts.replaceHistory) {
      syncHistory({ tab: targetTab, subtab: targetTab === "settings" ? (r.subtab || "general") : null, issueId: null }, "replace");
    }
  }

  function applyInitialRouteFromHash() {
    const parsed = parseRouteHash(window.location.hash);
    if (parsed.issueId) {
      // Seed #issues below deep-linked issue so Back returns to the issues list instead of closing the tab
      syncHistory({ tab: "issues", subtab: null, issueId: null }, "replace");
      openIssueDetail(parsed.issueId, { pushHistory: true });
      return;
    }
    applyRoute(parsed, { replaceHistory: true });
  }

  async function boot() {
    initTheme();
    initPwa();
    bindEvents();
    await loadPublicConfig();
    await loadAuthProviders();
    handleOAuthRedirectParams();
    try {
      const setup = await api("/api/v1/setup/status");
      if (setup && setup.setup_required) {
        showSetup();
        return;
      }
    } catch (_) {}
    try {
      const user = await api("/api/v1/auth/me");
      await enterApp(user);
    } catch {
      showLogin();
    }
  }

  function switchSettingsSubTab(subName, opts = {}) {
    state.activeSettingsSubTab = subName;
    document.querySelectorAll("#settingsSubTabs [data-subtab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.subtab === subName);
    });
    document.querySelectorAll(".settings-subpanel").forEach((panel) => {
      panel.classList.toggle("hidden", panel.id !== `subtab-${subName}`);
    });
    if (opts.pushHistory !== false) {
      syncHistory({ tab: "settings", subtab: subName, issueId: null }, opts.replaceHistory ? "replace" : "push");
    }
    if (subName === "storage") loadSystemStatusOnly();
    if (subName === "users") loadUsers();
    if (subName === "audit") loadAuditLogOnly();
  }

  function switchTab(tabName, opts = {}) {
    closeDrawer();
    state.activeTab = tabName;
    state.activeIssueId = null;
    document.querySelectorAll(".nav-tab, .drawer-item").forEach((btn) => {
      if (btn.dataset && btn.dataset.tab) {
        btn.classList.toggle("active", btn.dataset.tab === tabName);
      }
    });
    $("tabIssues").classList.toggle("hidden", tabName !== "issues");
    $("issueDetailView").classList.add("hidden");
    $("tabProjects").classList.toggle("hidden", tabName !== "projects");
    $("tabReports").classList.toggle("hidden", tabName !== "reports");
    $("tabSettings").classList.toggle("hidden", tabName !== "settings");
    $("tabProfile").classList.toggle("hidden", tabName !== "profile");

    if (opts.pushHistory !== false) {
      syncHistory(
        { tab: tabName, subtab: tabName === "settings" ? (state.activeSettingsSubTab || "general") : null, issueId: null },
        opts.replaceHistory ? "replace" : "push"
      );
    }

    if (tabName === "issues") {
      loadStats();
      loadIssues();
    }
    if (tabName === "projects") loadProjects(true);
    if (tabName === "reports") {
      loadProjects(false).then(() => loadReportPreview());
    }
    if (tabName === "settings" && state.user?.role === "admin") {
      loadAdminSettings();
      loadSystemStatusOnly();
    }
    if (tabName === "profile") {
      loadProfileSummary();
      refreshPushUi();
    }
  }

  /* Admin Instance Settings */
  async function loadAdminSettings() {
    const cfg = await api("/api/v1/settings");
    applyPublicConfig(cfg);
    $("setInstanceName").value = cfg.instance_name || "TraceBox";
    $("setOrgName").value = cfg.org_name || "";
    $("setPublicUrl").value = cfg.public_url || "";
    $("setContactEmail").value = cfg.contact_email || "";
    $("setRepoUrl").value = cfg.repo_url || "";
    $("setRetentionDays").value = String(cfg.default_retention_days || 30);
    $("setKeyRevealHours").value = String(cfg.key_reveal_hours || 48);
    $("setMaxBodyBytes").value = String(cfg.max_event_body_bytes || 262144);
    $("setMaxEventsPerIssue").value = String(cfg.max_events_per_issue || 500);
    $("setDefaultRpm").value = String(cfg.default_rate_limit_rpm || 120);
    $("setRetentionInterval").value = String(cfg.retention_interval_hours || 6);
    if ($("setCustomScrubPatterns")) {
      $("setCustomScrubPatterns").value = cfg.custom_scrub_patterns || "";
    }
    if ($("setNotifyEnabled")) $("setNotifyEnabled").checked = Boolean(cfg.notify_enabled);
    if ($("setNotifyNewIssue")) $("setNotifyNewIssue").checked = Boolean(cfg.notify_new_issue);
    if ($("setNotifyRegression")) $("setNotifyRegression").checked = Boolean(cfg.notify_regression);
    if ($("setNotifyMinLevel")) $("setNotifyMinLevel").value = cfg.notify_min_level || "error";
    if ($("setNotifyCooldown")) $("setNotifyCooldown").value = String(cfg.notify_cooldown_seconds ?? 60);
    if ($("setAllowSelfReg")) $("setAllowSelfReg").checked = cfg.allow_self_registration !== false;
    if ($("setGoogleOAuthEnabled")) $("setGoogleOAuthEnabled").checked = Boolean(cfg.google_oauth_enabled);
    if ($("setGoogleClientId")) $("setGoogleClientId").value = cfg.google_client_id || "";
    if ($("setGoogleClientSecret")) {
      $("setGoogleClientSecret").value = "";
      $("setGoogleClientSecret").placeholder = cfg.google_client_secret_set
        ? "Збережено (залиште порожнім, щоб не змінювати)"
        : "GOCSPX-...";
    }
    if ($("googleRedirectUriHint")) {
      const base = (cfg.public_url || window.location.origin).replace(/\/+$/, "");
      $("googleRedirectUriHint").value = `${base}/api/v1/auth/google/callback`;
    }
  }

  /* Notification Center (Bell) + Web Push (VAPID) */
  let notifPollTimer = null;

  function urlBase64ToUint8Array(base64String) {
    const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    const raw = window.atob(base64);
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function startNotifPolling() {
    loadNotifications(false);
    if (notifPollTimer) clearInterval(notifPollTimer);
    notifPollTimer = setInterval(() => {
      if (state.user) loadNotifications(false);
    }, 30000);
  }

  async function loadNotifications(renderList = true) {
    try {
      const res = await api("/api/v1/notifications?limit=30");
      const badge = $("notifBadge");
      if (badge) {
        if (res.unread_count > 0) {
          badge.textContent = res.unread_count > 99 ? "99+" : String(res.unread_count);
          badge.classList.remove("hidden");
        } else {
          badge.classList.add("hidden");
        }
      }
      if (!renderList) return;
      const list = $("notifList");
      if (!res.items.length) {
        list.innerHTML = '<p class="muted" style="margin:8px;">Сповіщень поки немає.</p>';
        return;
      }
      list.innerHTML = res.items
        .map(
          (n) => `
          <div class="notif-item ${n.is_read ? "" : "unread"}" data-notif-id="${n.id}" data-issue-id="${n.issue_id || ""}">
            <div style="font-weight:600;font-size:0.86rem;">${escapeHtml(n.title)}</div>
            <div class="muted" style="font-size:0.82rem;margin-top:2px;">${escapeHtml(n.body)}</div>
            <div class="muted" style="font-size:0.74rem;margin-top:4px;">${formatDateTime(n.created_at)}</div>
          </div>`
        )
        .join("");

      list.querySelectorAll(".notif-item").forEach((el) => {
        el.addEventListener("click", async () => {
          const nid = Number(el.dataset.notifId);
          const iid = el.dataset.issueId ? Number(el.dataset.issueId) : null;
          try {
            await api(`/api/v1/notifications/${nid}/read`, { method: "POST" });
          } catch (_) {}
          $("notifPanel").classList.add("hidden");
          loadNotifications(false);
          if (iid) openIssueDetail(iid);
        });
      });
    } catch (_) {}
  }

  async function refreshPushUi() {
    const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
    const btns = [$("notifPushToggleBtn"), $("profilePushToggleBtn")].filter(Boolean);
    const statusEl = $("profilePushStatus");
    if (!supported) {
      btns.forEach((b) => { b.textContent = "Push недоступний"; b.disabled = true; });
      if (statusEl) statusEl.textContent = "Браузер не підтримує Web Push";
      return;
    }
    try {
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.getSubscription();
      const active = Boolean(sub);
      btns.forEach((b) => {
        b.disabled = false;
        b.textContent = active ? "Вимкнути Push" : "Увімкнути Push";
      });
      if (statusEl) {
        statusEl.textContent = active ? "Підписано на цьому пристрої" : "Вимкнено на цьому пристрої";
      }
    } catch (_) {}
  }

  async function togglePushSubscription() {
    if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
      showToast("Ваш браузер не підтримує Web Push");
      return;
    }
    try {
      const reg = await navigator.serviceWorker.ready;
      const existing = await reg.pushManager.getSubscription();
      if (existing) {
        await api("/api/v1/notifications/unsubscribe", {
          method: "POST",
          body: JSON.stringify({ endpoint: existing.endpoint }),
        });
        await existing.unsubscribe();
        showToast("Web Push вимкнено на цьому пристрої");
        await refreshPushUi();
        return;
      }

      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        showToast("Дозвіл на сповіщення у браузері відхилено");
        return;
      }
      const vapid = await api("/api/v1/notifications/vapid-public-key");
      const sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(vapid.public_key),
      });
      const subJson = sub.toJSON();
      await api("/api/v1/notifications/subscribe", {
        method: "POST",
        body: JSON.stringify({
          endpoint: subJson.endpoint,
          keys: { p256dh: subJson.keys.p256dh, auth: subJson.keys.auth },
        }),
      });
      showToast("Web Push успішно увімкнено!");
      await refreshPushUi();
    } catch (err) {
      showToast(err.message || "Помилка підписки Web Push");
    }
  }

  async function sendTestPushNotification() {
    try {
      const res = await api("/api/v1/notifications/test-push", { method: "POST" });
      showToast(`Тест надіслано: Центр ✓, Web Push: ${res.sent} (помилок: ${res.failed})`);
      loadNotifications(!$("notifPanel").classList.contains("hidden"));
    } catch (err) {
      showToast(err.message);
    }
  }

  /* PDF Reports Constructor & Preview */
  function buildReportQueryString() {
    const params = new URLSearchParams();
    const pid = $("repProject")?.value;
    const days = $("repDays")?.value || "7";
    const st = $("repStatus")?.value || "all";
    const lvl = $("repLevel")?.value;
    const df = $("repDateFrom")?.value;
    const dt = $("repDateTo")?.value;
    if (pid) params.set("project_id", pid);
    params.set("days", days);
    if (st) params.set("status", st);
    if (lvl) params.set("level", lvl);
    if (df) params.set("date_from", df);
    if (dt) params.set("date_to", dt);
    return params.toString();
  }

  async function loadReportPreview() {
    try {
      const qs = buildReportQueryString();
      const data = await api(`/api/v1/reports/summary?${qs}`);
      $("repKpiTotal").textContent = String(data.kpi.total_issues);
      $("repKpiUnresolved").textContent = String(data.kpi.unresolved);
      $("repKpiResolved").textContent = String(data.kpi.resolved);
      $("repKpiRegressions").textContent = String(data.kpi.regressions);
      $("repKpiEvents").textContent = String(data.kpi.events_in_period);
      $("repPreviewTitle").textContent = `Звіт: ${data.project_name} (${data.period_start} — ${data.period_end})`;

      const fmtMap = (m) => Object.entries(m || {}).map(([k, v]) => `${k}: ${v}`).join(", ") || "—";
      $("repBreakdowns").innerHTML =
        `<div><strong>Рівні:</strong> ${escapeHtml(fmtMap(data.by_level))} · <strong>Середовища:</strong> ${escapeHtml(fmtMap(data.by_environment))} · <strong>Релізи:</strong> ${escapeHtml(fmtMap(data.by_release))}</div>`;

      const list = $("repIssuesPreview");
      if (!data.issues.length) {
        list.innerHTML = '<p class="muted">За обраними параметрами помилок не знайдено.</p>';
        return;
      }
      list.innerHTML = data.issues
        .map(
          (i) => `
          <div class="list-item clickable" data-rep-issue-id="${i.id}">
            <div style="flex:1;min-width:0;">
              <div>
                <span class="badge badge-${escapeHtml(i.level)}">${escapeHtml(i.level)}</span>
                <strong>${escapeHtml(i.title)}</strong>
                ${i.is_regression ? '<span class="badge badge-warning">регресія</span>' : ""}
              </div>
              <div class="muted" style="margin-top:4px;">
                ${escapeHtml(i.project_name)} · ${escapeHtml(i.culprit)} · Реліз: ${escapeHtml(i.release)} · Остання: ${escapeHtml(i.last_seen)}
              </div>
            </div>
            <div class="mono"><strong>${i.events_period}</strong> / ${i.events_total}</div>
          </div>`
        )
        .join("");

      list.querySelectorAll("[data-rep-issue-id]").forEach((el) => {
        el.addEventListener("click", () => openIssueDetail(Number(el.dataset.repIssueId)));
      });
    } catch (err) {
      showToast(err.message);
    }
  }

  /* System Status, Backups & Audit Log */
  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined) return "—";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  async function loadSystemStatusOnly() {
    const sys = await api("/api/v1/system/status");
    const metrics = [
      ["Версія", `v${sys.version} (${sys.app_env})`],
      ["База даних", sys.db_dialect],
      ["Розмір БД", formatBytes(sys.db_size_bytes)],
      ["Redis", sys.redis_status],
      ["Режим конфіга", `${sys.bootstrap_mode}${sys.env_file_present ? " + .env" : " (Zero-.env)"}`],
      ["Проєкти / Issues", `${sys.projects_count} / ${sys.issues_count}`],
      ["Події в БД", String(sys.events_count)],
      ["Користувачі / Аудит", `${sys.users_count} / ${sys.audit_logs_count}`],
    ];
    $("systemStatusGrid").innerHTML = metrics
      .map(
        ([k, v]) =>
          `<div class="kv-item"><div class="kv-key">${escapeHtml(k)}</div><div class="mono">${escapeHtml(v)}</div></div>`
      )
      .join("");
  }

  async function loadAuditLogOnly() {
    const actionVal = ($("auditActionFilter")?.value || "").trim();
    const qs = actionVal ? `?limit=50&action=${encodeURIComponent(actionVal)}` : "?limit=50";
    const audit = await api(`/api/v1/system/audit${qs}`);
    const auditEl = $("auditLogsList");
    if (!audit.items.length) {
      auditEl.innerHTML = '<p class="muted">Записів аудиту за обраним фільтром не знайдено.</p>';
      return;
    }
    auditEl.innerHTML = audit.items
      .map(
        (a) => `
        <div class="list-item">
          <div style="flex:1;min-width:0;">
            <div>
              <span class="badge badge-info">${escapeHtml(a.action)}</span>
              <strong>${escapeHtml(a.actor_username)}</strong>
              <span class="muted">→ ${escapeHtml(a.entity_type)}${a.entity_id ? ` #${escapeHtml(a.entity_id)}` : ""}</span>
            </div>
            ${a.details ? `<div class="muted mono" style="margin-top:4px;">${escapeHtml(JSON.stringify(a.details))}</div>` : ""}
            <div class="muted" style="margin-top:2px;">${formatDateTime(a.created_at)}${a.ip_address ? ` · IP: ${escapeHtml(a.ip_address)}` : ""}</div>
          </div>
        </div>`
      )
      .join("");
  }

  async function loadSystemTab() {
    await Promise.all([loadSystemStatusOnly(), loadAuditLogOnly()]);
  }

  /* Rich Profile Summary */
  async function loadProfileSummary() {
    try {
      const prof = await api("/api/v1/auth/profile");
      if ($("profileRoleBadge")) {
        $("profileRoleBadge").textContent = prof.role;
      }
      const acctRows = [
        ["Логін", prof.username],
        ["Email", state.user?.email || "—"],
        ["Роль / Статус", `${prof.role} · ${prof.is_active ? "активний" : "заблоковано"}`],
        ["Авторизація", state.user?.auth_provider === "both" ? "Google + Пароль" : state.user?.auth_provider === "google" ? "Google OAuth" : "Локальний пароль"],
        ["Створено", formatDateTime(prof.created_at)],
        ["Останній вхід", prof.last_login_at ? `${formatDateTime(prof.last_login_at)}${prof.last_login_ip ? ` (${prof.last_login_ip})` : ""}` : "—"],
        ["Проєкти / Ключі", `${prof.projects_count} / ${prof.active_keys_count} активн.`],
        ["Відкриті помилки", String(prof.unresolved_issues_count)],
      ];
      $("profileSummaryGrid").innerHTML = acctRows
        .map(([k, v]) => `<div class="kv-item"><div class="kv-key">${escapeHtml(k)}</div><div class="mono">${escapeHtml(v)}</div></div>`)
        .join("");

      const googleLinked = Boolean(state.user?.google_linked);
      const googleEnabled = Boolean(state.authProviders?.google_enabled);
      if ($("profileGoogleStatus")) {
        $("profileGoogleStatus").textContent = googleLinked ? "Прив'язано" : "Не прив'язано";
        $("profileGoogleStatus").className = googleLinked ? "badge badge-resolved" : "badge";
      }
      if ($("profileGoogleLinkBtn")) {
        $("profileGoogleLinkBtn").classList.toggle("hidden", googleLinked || !googleEnabled);
      }
      if ($("profileGoogleUnlinkBtn")) {
        $("profileGoogleUnlinkBtn").classList.toggle("hidden", !googleLinked || state.user?.auth_provider === "google");
      }
      const isGoogleOnly = state.user?.auth_provider === "google";
      if ($("curPasswordField")) $("curPasswordField").classList.toggle("hidden", isGoogleOnly);
      if ($("curPassword")) $("curPassword").required = !isGoogleOnly;
      if ($("passwordFormTitle")) $("passwordFormTitle").textContent = isGoogleOnly ? "Встановити локальний пароль" : "Зміна пароля";
      if ($("passwordSubmitBtn")) $("passwordSubmitBtn").textContent = isGoogleOnly ? "Встановити пароль" : "Оновити пароль";

      const sessRows = [
        ["Поточний IP", prof.session_ip || "—"],
        ["ID сесії (jti)", prof.session_jti_prefix ? `${prof.session_jti_prefix}…` : "—"],
        ["Видано", prof.session_issued_at ? formatDateTime(prof.session_issued_at) : "—"],
        ["Дійсна до", prof.session_expires_at ? formatDateTime(prof.session_expires_at) : "—"],
        ["Пристрій", (prof.session_user_agent || "—").slice(0, 72)],
      ];
      $("profileSessionGrid").innerHTML = sessRows
        .map(([k, v]) => `<div class="kv-item"><div class="kv-key">${escapeHtml(k)}</div><div class="mono">${escapeHtml(v)}</div></div>`)
        .join("");

      const actEl = $("profileActivityList");
      if (!prof.recent_activity || !prof.recent_activity.length) {
        actEl.innerHTML = '<p class="muted">Особистих записів активності ще немає.</p>';
      } else {
        actEl.innerHTML = prof.recent_activity
          .map(
            (a) => `
            <div class="list-item">
              <div style="flex:1;min-width:0;">
                <span class="badge badge-info">${escapeHtml(a.action)}</span>
                <span class="muted">${escapeHtml(a.entity_type)}${a.entity_id ? ` #${escapeHtml(a.entity_id)}` : ""}</span>
                <div class="muted" style="margin-top:2px;">${formatDateTime(a.created_at)}${a.ip_address ? ` · IP: ${escapeHtml(a.ip_address)}` : ""}</div>
              </div>
            </div>`
          )
          .join("");
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  /* KPI Stats */
  async function loadStats() {
    const projId = $("filterProject").value;
    const qs = projId ? `?project_id=${encodeURIComponent(projId)}` : "";
    try {
      const st = await api(`/api/v1/issues/stats${qs}`);
      $("kpiUnresolved").textContent = String(st.unresolved_count);
      $("kpiEvents24h").textContent = String(st.events_24h);
      $("kpiRegressions").textContent = String(st.regressions_count);
      $("kpiProjects").textContent = String(st.active_projects_count);
    } catch (_) {}
  }

  /* Projects & Keys (with 48h Reveal + Rotate + Edit Type + Test Event + Quickstart) */
  async function loadProjects(renderPanel = false) {
    state.projects = await api("/api/v1/projects");
    const select = $("filterProject");
    const prev = select.value;
    const optionsHtml =
      '<option value="">Усі проєкти</option>' +
      state.projects
        .map(
          (p) =>
            `<option value="${p.id}">${escapeHtml(p.name)} (${p.unresolved_count})</option>`
        )
        .join("");
    select.innerHTML = optionsHtml;
    if (prev) select.value = prev;

    const repSel = $("repProject");
    if (repSel) {
      const prevRep = repSel.value;
      repSel.innerHTML = optionsHtml;
      if (prevRep) repSel.value = prevRep;
    }

    if (renderPanel) renderProjectsPanel();
  }

  function renderProjectsPanel() {
    const list = $("projectsList");
    if (!state.projects.length) {
      list.innerHTML = '<p class="muted">Проєктів ще немає. Створіть перший проєкт нижче.</p>';
      return;
    }
    list.innerHTML = state.projects
      .map(
        (p) => `
        <div class="list-item clickable ${state.selectedProjectId === p.id ? "selected" : ""}" data-proj-id="${p.id}">
          <div>
            <strong>${escapeHtml(p.name)}</strong>
            <div class="muted mono">${escapeHtml(p.slug)} · ${escapeHtml(p.platform)} · ${p.retention_days}д</div>
          </div>
          <span class="badge">${p.unresolved_count} відкр.</span>
        </div>`
      )
      .join("");

    list.querySelectorAll("[data-proj-id]").forEach((el) => {
      el.addEventListener("click", () => {
        state.selectedProjectId = Number(el.dataset.projId);
        state.revealedKeys.clear();
        renderProjectsPanel();
        loadProjectKeys(state.selectedProjectId);
      });
    });
  }

  function effectiveBaseUrl() {
    return (state.publicConfig.public_url || window.location.origin).replace(/\/+$/, "");
  }

  function buildSentryDsn(rawKey, projectId) {
    try {
      const u = new URL(effectiveBaseUrl());
      const pathPrefix = u.pathname && u.pathname !== "/" ? u.pathname.replace(/\/+$/, "") : "";
      return `${u.protocol}//${rawKey}@${u.host}${pathPrefix}/${projectId}`;
    } catch {
      return `https://${rawKey}@${window.location.host}/${projectId}`;
    }
  }

  function renderQuickstart(apiKeyPlaceholder = "tbx_YOUR_API_KEY") {
    const origin = effectiveBaseUrl();
    const pid = state.selectedProjectId || 1;
    const dsn = buildSentryDsn(apiKeyPlaceholder, pid);
    const snippets = {
      python: `import tracebox\n\ntracebox.init(\n    url="${origin}",\n    api_key="${apiKeyPlaceholder}",\n    environment="production",\n    release="1.0.0",\n)\ntracebox.install_fastapi(app)`,
      js: `<script src="${origin}/sdk/tracebox.js"></script>\n<script>\n  TraceBox.init({\n    url: "${origin}",\n    apiKey: "${apiKeyPlaceholder}",\n    environment: "production",\n    release: "1.0.0"\n  });\n</script>`,
      node: `const tracebox = require("./tracebox-node");\n\ntracebox.init({\n  url: "${origin}",\n  apiKey: "${apiKeyPlaceholder}",\n  environment: "production",\n  release: "1.0.0",\n});\ntracebox.installGlobalHandlers();\napp.use(tracebox.expressErrorHandler());`,
      php: `<?php\nrequire_once __DIR__ . '/tracebox.php';\n\nTraceBox::init([\n    'url'         => '${origin}',\n    'api_key'     => '${apiKeyPlaceholder}',\n    'environment' => 'production',\n    'release'     => '1.0.0',\n]);\nTraceBox::installHandlers();`,
      sentry: `# Python (pip install sentry-sdk)\nimport sentry_sdk\n\nsentry_sdk.init(\n    dsn="${dsn}",\n    environment="production",\n    release="1.0.0",\n)\n\n// JavaScript / React / Vue (@sentry/browser)\nSentry.init({\n  dsn: "${dsn}",\n  environment: "production",\n  release: "1.0.0",\n});`,
      curl: `curl -X POST "${origin}/api/v1/ingest" \\\n  -H "Content-Type: application/json" \\\n  -H "X-API-Key: ${apiKeyPlaceholder}" \\\n  -d '{"level":"error","environment":"production","exception_type":"TestError","message":"Hello TraceBox"}'`,
    };
    $("quickstartCode").textContent = snippets[state.quickstartLang] || snippets.python;
  }

  function roleLabel(role) {
    if (role === "admin") return "Адмін";
    if (role === "member") return "Учасник";
    return "Користувач";
  }

  function keyTypeLabel(keyType) {
    return keyType === "browser" ? "Браузер" : "Сервер";
  }

  async function loadProjectKeys(projectId) {
    const proj = state.projects.find((p) => p.id === projectId);
    $("keysPanelTitle").textContent = proj ? `API-ключі: ${proj.name}` : "API-ключі проєкту";
    $("newKeyBanner").classList.add("hidden");

    const canManage = Boolean(proj?.can_manage || state.user?.role === "admin");
    $("sendTestEventBtn").classList.toggle("hidden", !canManage);

    if (!canManage) {
      $("keysList").innerHTML = '<p class="muted">Керування ключами доступне власнику проєкту або адміністратору.</p>';
      $("createKeyBox").classList.add("hidden");
      $("quickstartBox").classList.add("hidden");
      $("webhooksBox").classList.add("hidden");
      return;
    }

    $("createKeyBox").classList.remove("hidden");
    $("quickstartBox").classList.remove("hidden");
    $("webhooksBox").classList.remove("hidden");
    renderQuickstart();
    loadProjectWebhooks(projectId);

    const keys = await api(`/api/v1/projects/${projectId}/keys`);
    const container = $("keysList");
    if (!keys.length) {
      container.innerHTML = '<p class="muted">Ключів ще немає. Згенеруйте перший нижче.</p>';
      return;
    }
    const revealHours = state.publicConfig.key_reveal_hours || 48;
    container.innerHTML = keys
      .map((k) => {
        const revealed = state.revealedKeys.get(k.id);
        const icoLock = '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>';
        const icoRefresh = '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg>';
        const icoEye = '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>';
        const icoCopy = '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>';
        const revealMeta = k.can_reveal
          ? `<span class="badge badge-info">ще ${escapeHtml(formatRemaining(k.reveal_remaining_seconds))}</span>`
          : k.is_active
          ? `<span class="badge" title="Ключ створено до появи 48-годинного вікна або термін вичерпано. Натисніть 'Оновити ключ', щоб згенерувати новий із доступом на ${revealHours} год.">${icoLock} прев'ю недоступне</span>`
          : "";

        return `
        <div class="list-item">
          <div style="flex: 1; min-width: 0; width: 100%;">
            <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:4px;">
              <strong>${escapeHtml(k.label)}</strong>
              <span class="badge">${escapeHtml(keyTypeLabel(k.key_type))}</span>
              ${k.is_active ? revealMeta : '<span class="badge badge-error">відкликано</span>'}
            </div>
            <div class="muted mono">${escapeHtml(k.key_prefix)}•••••••• · ${k.rate_limit_rpm} зап/хв</div>
            ${k.allowed_origins ? `<div class="muted">Дозволені домени: ${escapeHtml(k.allowed_origins)}</div>` : ""}
            <div class="muted">Використано: ${k.last_used_at ? formatTimeAgo(k.last_used_at) : "ніколи"}</div>
            ${revealed ? `<div class="revealed-key-box">${escapeHtml(revealed)}</div>` : ""}
          </div>
          <div class="key-actions">
            ${
              k.can_reveal
                ? `<button type="button" class="btn btn-secondary btn-sm" data-reveal-key="${k.id}">${revealed ? "Сховати" : `${icoEye} Показати`}</button>
                   <button type="button" class="btn btn-secondary btn-sm" data-copy-key="${k.id}">${icoCopy} Ключ</button>
                   <button type="button" class="btn btn-secondary btn-sm" data-copy-dsn="${k.id}" title="Скопіювати Sentry DSN для офіційного sentry-sdk">${icoCopy} Sentry DSN</button>
                   <button type="button" class="btn btn-ghost btn-sm" data-lock-key="${k.id}" title="Знищити прев'ю назавжди (ключ залишиться активним)" aria-label="Знищити прев'ю">${icoLock}</button>`
                : ""
            }
            ${
              k.is_active
                ? `<button type="button" class="btn btn-secondary btn-sm" data-rotate-key="${k.id}" title="Згенерувати новий ключ і відкрити доступ на ${revealHours} год">${icoRefresh} Оновити ключ</button>
                   <button type="button" class="btn btn-ghost btn-sm" data-toggle-type="${k.id}" data-cur-type="${escapeHtml(k.key_type)}" title="Змінити тип ключа">⇄ ${k.key_type === "server" ? "Браузер" : "Сервер"}</button>
                   <button type="button" class="btn btn-danger btn-sm" data-revoke-key="${k.id}">Відкликати</button>`
                : `<button type="button" class="btn btn-ghost btn-sm" data-delete-key="${k.id}">Видалити</button>`
            }
          </div>
        </div>`;
      })
      .join("");

    container.querySelectorAll("[data-reveal-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const keyId = Number(btn.dataset.revealKey);
        if (state.revealedKeys.has(keyId)) {
          state.revealedKeys.delete(keyId);
          loadProjectKeys(projectId);
          return;
        }
        try {
          const data = await api(`/api/v1/projects/${projectId}/keys/${keyId}/reveal`);
          state.revealedKeys.set(keyId, data.raw_key);
          renderQuickstart(data.raw_key);
          loadProjectKeys(projectId);
        } catch (err) {
          showToast(err.message);
          loadProjectKeys(projectId);
        }
      });
    });

    container.querySelectorAll("[data-copy-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const keyId = Number(btn.dataset.copyKey);
        try {
          let raw = state.revealedKeys.get(keyId);
          if (!raw) {
            const data = await api(`/api/v1/projects/${projectId}/keys/${keyId}/reveal`);
            raw = data.raw_key;
          }
          await copyText(raw, "API-ключ скопійовано");
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    container.querySelectorAll("[data-copy-dsn]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const keyId = Number(btn.dataset.copyDsn);
        try {
          let raw = state.revealedKeys.get(keyId);
          if (!raw) {
            const data = await api(`/api/v1/projects/${projectId}/keys/${keyId}/reveal`);
            raw = data.raw_key;
          }
          await copyText(buildSentryDsn(raw, projectId), "Sentry DSN скопійовано");
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    container.querySelectorAll("[data-rotate-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("Оновити (перегенерувати) цей API-ключ? Старий ключ перестане працювати, а новий буде доступний для копіювання 48 год.")) return;
        const keyId = Number(btn.dataset.rotateKey);
        const rotated = await api(`/api/v1/projects/${projectId}/keys/${keyId}/rotate`, { method: "POST" });
        state.revealedKeys.set(rotated.id, rotated.raw_key);
        renderQuickstart(rotated.raw_key);
        await loadProjectKeys(projectId);
        showToast("Ключ оновлено — тепер доступний для перегляду й копіювання!");
      });
    });

    container.querySelectorAll("[data-toggle-type]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const keyId = Number(btn.dataset.toggleType);
        const nextType = btn.dataset.curType === "server" ? "browser" : "server";
        await api(`/api/v1/projects/${projectId}/keys/${keyId}`, {
          method: "PATCH",
          body: JSON.stringify({ key_type: nextType }),
        });
        showToast(`Тип ключа змінено на ${nextType}`);
        loadProjectKeys(projectId);
      });
    });

    container.querySelectorAll("[data-lock-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("Сховати прев'ю ключа назавжди? Сам ключ продовжить працювати.")) return;
        const keyId = Number(btn.dataset.lockKey);
        await api(`/api/v1/projects/${projectId}/keys/${keyId}/lock`, { method: "POST" });
        state.revealedKeys.delete(keyId);
        showToast("Прев'ю ключа назавжди видалено");
        loadProjectKeys(projectId);
      });
    });

    container.querySelectorAll("[data-revoke-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/v1/projects/${projectId}/keys/${btn.dataset.revokeKey}/revoke`, {
          method: "POST",
        });
        state.revealedKeys.delete(Number(btn.dataset.revokeKey));
        showToast("Ключ відкликано");
        loadProjectKeys(projectId);
      });
    });

    container.querySelectorAll("[data-delete-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/v1/projects/${projectId}/keys/${btn.dataset.deleteKey}`, {
          method: "DELETE",
        });
        showToast("Ключ видалено");
        loadProjectKeys(projectId);
      });
    });
  }

  async function loadProjectWebhooks(projectId) {
    $("newWebhookBanner").classList.add("hidden");
    const hooks = await api(`/api/v1/projects/${projectId}/webhooks`);
    const container = $("webhooksList");
    if (!hooks.length) {
      container.innerHTML = '<p class="muted">Webhooks ще не налаштовані.</p>';
      return;
    }
    container.innerHTML = hooks
      .map(
        (h) => `
        <div class="list-item">
          <div style="flex:1;min-width:0;">
            <div>
              <strong>${escapeHtml(h.name)}</strong>
              <span class="badge ${h.is_active ? "badge-resolved" : ""}">${h.is_active ? "активний" : "вимкнено"}</span>
              ${h.last_status_code ? `<span class="badge">HTTP ${h.last_status_code}</span>` : ""}
            </div>
            <div class="muted mono">${escapeHtml(h.url)}</div>
            <div class="muted">Події: ${escapeHtml(h.events.join(", "))}${h.last_triggered_at ? ` · ${formatTimeAgo(h.last_triggered_at)}` : ""}</div>
          </div>
          <div class="key-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-wh-test="${h.id}">Тест</button>
            <button type="button" class="btn btn-ghost btn-sm" data-wh-toggle="${h.id}" data-wh-active="${h.is_active ? "1" : "0"}">${h.is_active ? "Вимкнути" : "Увімкнути"}</button>
            <button type="button" class="btn btn-danger btn-sm" data-wh-del="${h.id}">Видалити</button>
          </div>
        </div>`
      )
      .join("");

    container.querySelectorAll("[data-wh-test]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/v1/projects/${projectId}/webhooks/${btn.dataset.whTest}/test`, {
            method: "POST",
          });
          showToast(res.ok ? `Webhook OK (HTTP ${res.status_code})` : `Помилка: ${res.error || res.status_code}`);
          loadProjectWebhooks(projectId);
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    container.querySelectorAll("[data-wh-toggle]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextActive = btn.dataset.whActive !== "1";
        await api(`/api/v1/projects/${projectId}/webhooks/${btn.dataset.whToggle}`, {
          method: "PATCH",
          body: JSON.stringify({ is_active: nextActive }),
        });
        showToast(nextActive ? "Webhook увімкнено" : "Webhook вимкнено");
        loadProjectWebhooks(projectId);
      });
    });

    container.querySelectorAll("[data-wh-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("Видалити цей Webhook?")) return;
        await api(`/api/v1/projects/${projectId}/webhooks/${btn.dataset.whDel}`, { method: "DELETE" });
        showToast("Webhook видалено");
        loadProjectWebhooks(projectId);
      });
    });
  }

  /* Issues List & Bulk Actions */
  function updateBulkBar() {
    const count = state.selectedIssueIds.size;
    const hasItems = state.issuesItems.length > 0;
    $("bulkBar").classList.toggle("hidden", !hasItems);
    $("bulkSelectedLabel").textContent = count > 0 ? `Вибрано: ${count} з ${state.issuesItems.length}` : "Вибрати все";
    const allCb = $("bulkSelectAll");
    if (allCb) {
      allCb.checked = hasItems && count === state.issuesItems.length;
      allCb.indeterminate = count > 0 && count < state.issuesItems.length;
    }
    const aiBtn = $("bulkAiReportBtn");
    if (aiBtn) aiBtn.disabled = count === 0;
    document.querySelectorAll("#bulkBar [data-bulk]").forEach((btn) => {
      btn.disabled = count === 0;
    });
  }

  let aiReportContext = null;
  let aiReportLastData = null;

  function closeAiReportModal() {
    $("aiReportModal")?.classList.add("hidden");
  }

  async function fetchAndRenderAiReport() {
    if (!aiReportContext) return;
    const groupSimilar = Boolean($("aiReportGroupToggle")?.checked);
    const metaEl = $("aiReportMeta");
    const ta = $("aiReportTextarea");
    const copyBtn = $("copyBulkAiReportBtn");
    const dlBtn = $("downloadBulkAiReportBtn");
    if (metaEl) metaEl.textContent = "Формування звіту...";
    if (ta) ta.value = "";
    if (copyBtn) copyBtn.disabled = true;
    if (dlBtn) dlBtn.disabled = true;

    try {
      let data;
      if (aiReportContext.mode === "bulk") {
        data = await api("/api/v1/issues/ai-report", {
          method: "POST",
          body: JSON.stringify({
            issue_ids: aiReportContext.issueIds,
            group_similar: groupSimilar,
            include_breadcrumbs: true,
            include_notes: true,
          }),
        });
      } else {
        const qs = buildReportQueryString();
        data = await api(`/api/v1/reports/ai-markdown?${qs}&group_similar=${groupSimilar ? "true" : "false"}`);
      }
      aiReportLastData = data;
      if (ta) ta.value = data.markdown || "";
      const clusterPart = data.clusters_count < data.issues_count ? ` · Груп: ${data.clusters_count}` : "";
      if (metaEl) {
        metaEl.textContent = `Помилок: ${data.issues_count}${clusterPart} · Подій: ${data.total_events} · ${data.char_count} симв. (~${data.approx_tokens} токенів)`;
      }
      if (copyBtn) copyBtn.disabled = !data.markdown;
      if (dlBtn) dlBtn.disabled = !data.markdown;
    } catch (err) {
      if (metaEl) metaEl.textContent = `Помилка: ${err.message || "не вдалося сформувати звіт"}`;
      showToast(err.message || "Помилка формування звіту для ШІ");
    }
  }

  async function openAiReportModal(ctx) {
    aiReportContext = ctx;
    aiReportLastData = null;
    $("aiReportModal")?.classList.remove("hidden");
    await fetchAndRenderAiReport();
  }

  async function loadIssues() {
    const params = new URLSearchParams();
    params.set("status", state.issuesStatus);
    params.set("sort", $("filterSort").value);
    params.set("page", String(state.issuesPage));
    params.set("page_size", "25");

    const projId = $("filterProject").value;
    if (projId) params.set("project_id", projId);
    const level = $("filterLevel").value;
    if (level) params.set("level", level);
    const q = $("filterQuery").value.trim();
    if (q) params.set("q", q);

    const data = await api(`/api/v1/issues?${params.toString()}`);
    state.issuesItems = data.items;
    state.selectedIssueIds.clear();
    updateBulkBar();
    renderIssuesList(data);
  }

  function renderIssuesList(data) {
    const list = $("issuesList");
    if (!data.items.length) {
      list.innerHTML = '<div class="card" style="text-align:center;"><p class="muted">Помилок за обраними фільтрами не знайдено.</p></div>';
      $("issuesPagination").innerHTML = "";
      return;
    }

    list.innerHTML = data.items
      .map(
        (it) => `
        <div class="issue-row level-${escapeHtml(it.level)} status-${escapeHtml(it.status)}" data-issue-id="${it.id}">
          <div class="issue-check-wrap">
            <input type="checkbox" class="issue-cb" data-cb-id="${it.id}" aria-label="Вибрати Issue #${it.id}" />
          </div>
          <div class="issue-main">
            <div class="issue-title">${escapeHtml(it.title)}</div>
            <div class="issue-meta">
              <span class="badge badge-${escapeHtml(it.level)}">${escapeHtml(it.level)}</span>
              ${it.is_regression ? '<span class="badge badge-regression">REGRESSION</span>' : ""}
              ${it.status === "resolved" ? '<span class="badge badge-resolved">resolved</span>' : ""}
              <span class="badge">${escapeHtml(it.project_name || it.project_slug)}</span>
              <span>${escapeHtml(it.last_environment)}</span>
              ${it.last_release ? `<span class="mono">v:${escapeHtml(it.last_release)}</span>` : ""}
              ${it.culprit ? `<span class="mono">${escapeHtml(it.culprit)}</span>` : ""}
            </div>
          </div>
          <div class="issue-stats">
            <div class="issue-count">${it.events_count}</div>
            <div class="muted">${formatTimeAgo(it.last_seen)}</div>
          </div>
        </div>`
      )
      .join("");

    list.querySelectorAll(".issue-cb").forEach((cb) => {
      cb.addEventListener("click", (e) => e.stopPropagation());
      cb.addEventListener("change", () => {
        const id = Number(cb.dataset.cbId);
        if (cb.checked) state.selectedIssueIds.add(id);
        else state.selectedIssueIds.delete(id);
        updateBulkBar();
      });
    });

    list.querySelectorAll("[data-issue-id]").forEach((row) => {
      row.addEventListener("click", () => openIssueDetail(Number(row.dataset.issueId)));
    });

    const totalPages = Math.max(1, Math.ceil(data.total / data.page_size));
    $("issuesPagination").innerHTML = `
      <span>Усього: ${data.total}</span>
      <div style="display:flex;align-items:center;gap:8px;">
        <button type="button" class="btn btn-ghost btn-sm" id="pgPrev" ${data.page <= 1 ? "disabled" : ""}>← Попередня</button>
        <span>${data.page} / ${totalPages}</span>
        <button type="button" class="btn btn-ghost btn-sm" id="pgNext" ${data.page >= totalPages ? "disabled" : ""}>Наступна →</button>
      </div>
    `;
    $("pgPrev")?.addEventListener("click", () => {
      if (state.issuesPage > 1) {
        state.issuesPage--;
        loadIssues();
      }
    });
    $("pgNext")?.addEventListener("click", () => {
      if (state.issuesPage < totalPages) {
        state.issuesPage++;
        loadIssues();
      }
    });
  }

  /* Issue Detail & Notes & Copy as cURL */
  async function openIssueDetail(issueId, opts = {}) {
    const [detail, eventsResp, notes] = await Promise.all([
      api(`/api/v1/issues/${issueId}`),
      api(`/api/v1/issues/${issueId}/events?limit=50`),
      api(`/api/v1/issues/${issueId}/notes`),
    ]);
    state.activeIssueId = Number(issueId);
    state.currentIssueDetail = detail;
    state.currentEventsList = eventsResp.items;
    state.currentEventIdx = 0;
    state.currentEventDetail = detail.latest_event;
    state.currentNotes = notes;
    state.showLibFrames = false;

    $("tabIssues").classList.add("hidden");
    $("tabProjects").classList.add("hidden");
    if ($("tabReports")) $("tabReports").classList.add("hidden");
    $("tabSettings").classList.add("hidden");
    $("tabProfile").classList.add("hidden");
    $("issueDetailView").classList.remove("hidden");
    if (opts.pushHistory !== false) {
      syncHistory({ tab: state.activeTab || "issues", subtab: null, issueId: Number(issueId) }, opts.replaceHistory ? "replace" : "push");
    }
    renderIssueDetail();
    renderIssueNotes();
  }

  function renderIssueNotes() {
    const list = $("issueNotesList");
    if (!state.currentNotes.length) {
      list.innerHTML = '<p class="muted">Нотаток ще немає.</p>';
      return;
    }
    const isAdmin = state.user?.role === "admin";
    list.innerHTML = state.currentNotes
      .map((n) => {
        const canDel = isAdmin || n.author_id === state.user?.id;
        return `
        <div class="note-item">
          <div class="note-header">
            <span><strong>${escapeHtml(n.author_username)}</strong> · <span class="muted">${formatDateTime(n.created_at)}</span></span>
            ${canDel ? `<button type="button" class="btn btn-ghost btn-sm" data-del-note="${n.id}">✕</button>` : ""}
          </div>
          <div class="note-body">${escapeHtml(n.body)}</div>
        </div>`;
      })
      .join("");

    list.querySelectorAll("[data-del-note]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const issueId = state.currentIssueDetail.issue.id;
        await api(`/api/v1/issues/${issueId}/notes/${btn.dataset.delNote}`, { method: "DELETE" });
        state.currentNotes = await api(`/api/v1/issues/${issueId}/notes`);
        renderIssueNotes();
        showToast("Нотатку видалено");
      });
    });
  }

  function buildCurlCommand(reqObj) {
    if (!reqObj || typeof reqObj !== "object") return "";
    const method = String(reqObj.method || "GET").toUpperCase();
    const url = reqObj.url || (reqObj.path ? `https://example.local${reqObj.path}${reqObj.query_string ? "?" + reqObj.query_string : ""}` : "");
    if (!url) return "";
    const parts = [`curl -X ${method} '${url.replace(/'/g, "'\\''")}'`];
    if (reqObj.headers && typeof reqObj.headers === "object") {
      for (const [k, v] of Object.entries(reqObj.headers)) {
        if (String(v) === "[REDACTED]") continue;
        parts.push(`  -H '${String(k)}: ${String(v).replace(/'/g, "'\\''")}'`);
      }
    }
    return parts.join(" \\\n");
  }

  function renderSparklineSvg(buckets) {
    const maxVal = Math.max(1, ...buckets.map((b) => b.count));
    const width = 480;
    const height = 44;
    const barW = Math.floor(width / buckets.length) - 2;
    const rects = buckets
      .map((b, i) => {
        const h = b.count > 0 ? Math.max(4, Math.round((b.count / maxVal) * (height - 4))) : 2;
        const x = i * (barW + 2);
        const y = height - h;
        const fill = b.count > 0 ? "#38bdf8" : "#1e293b";
        return `<rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="2" fill="${fill}"><title>${escapeHtml(b.hour)} UTC: ${escapeHtml(b.count)}</title></rect>`;
      })
      .join("");
    return `<svg class="sparkline-svg" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">${rects}</svg>`;
  }

  function renderStacktrace(frames) {
    if (!frames || !frames.length) {
      return '<p class="muted">Stack trace відсутній для цієї події.</p>';
    }
    const libCount = frames.filter((f) => f.in_app === false).length;
    const visible = state.showLibFrames ? frames : frames.filter((f) => f.in_app !== false);
    const listToShow = visible.length ? visible : frames;

    const toggleHtml =
      libCount > 0
        ? `<button type="button" id="toggleLibFramesBtn" class="btn btn-ghost btn-sm" style="margin-bottom:10px;">
             ${state.showLibFrames ? "Сховати бібліотечні фрейми" : `Показати всі фрейми (+${libCount} бібліотечних)`}
           </button>`
        : "";

    const framesHtml = [...listToShow]
      .reverse()
      .map(
        (f) => `
        <div class="stack-frame ${f.in_app === false ? "lib-frame" : "in-app"}">
          <div class="frame-header">
            <span><strong>${escapeHtml(f.filename)}</strong>${f.lineno != null ? `:${f.lineno}` : ""}</span>
            <span class="muted">${escapeHtml(f.function || "<anonymous>")}</span>
          </div>
          ${f.context_line ? `<pre class="frame-code">${escapeHtml(f.context_line)}</pre>` : ""}
        </div>`
      )
      .join("");

    return toggleHtml + framesHtml;
  }

  function renderIssueDetail() {
    const { issue, sparkline_24h, total_stored_events } = state.currentIssueDetail;
    const ev = state.currentEventDetail;

    $("btnResolveIssue").classList.toggle("hidden", issue.status === "resolved");
    $("btnResolveInRelease").classList.toggle("hidden", issue.status === "resolved");
    $("btnIgnoreIssue").classList.toggle("hidden", issue.status === "ignored");
    $("btnReopenIssue").classList.toggle("hidden", issue.status === "unresolved");

    const evCount = state.currentEventsList.length;
    const navHtml = ev
      ? `
      <div class="event-nav">
        <div>
          <span class="mono">Event ${state.currentEventIdx + 1} / ${evCount}</span>
          <span class="muted"> · ${formatDateTime(ev.timestamp)} · ${escapeHtml(ev.environment)}${ev.release ? ` · ${escapeHtml(ev.release)}` : ""}</span>
        </div>
        <div style="display:flex;gap:6px;">
          <button type="button" id="evPrevBtn" class="btn btn-ghost btn-sm" ${state.currentEventIdx >= evCount - 1 ? "disabled" : ""}>← Старіша</button>
          <button type="button" id="evNextBtn" class="btn btn-ghost btn-sm" ${state.currentEventIdx <= 0 ? "disabled" : ""}>Новіша →</button>
        </div>
      </div>`
      : "";

    const contextBlocks = [];
    if (ev?.tags && Object.keys(ev.tags).length) {
      contextBlocks.push(
        `<h3>Теги</h3><div class="kv-grid">` +
          Object.entries(ev.tags)
            .map(
              ([k, v]) =>
                `<div class="kv-item"><div class="kv-key">${escapeHtml(k)}</div><div class="mono">${escapeHtml(v)}</div></div>`
            )
            .join("") +
          `</div>`
      );
    }
    if (ev?.request) {
      const curlCmd = buildCurlCommand(ev.request);
      contextBlocks.push(
        `<div class="card-header" style="margin-bottom:8px;">
           <h3 style="margin:0;">HTTP Request</h3>
           ${curlCmd ? '<button type="button" id="copyCurlBtn" class="btn btn-ghost btn-sm">Copy as cURL</button>' : ""}
         </div>
         <pre class="json-block">${escapeHtml(JSON.stringify(ev.request, null, 2))}</pre>`
      );
    }
    if (ev?.user) {
      contextBlocks.push(`<h3>Користувач</h3><pre class="json-block">${escapeHtml(JSON.stringify(ev.user, null, 2))}</pre>`);
    }
    if (ev?.extra) {
      contextBlocks.push(`<h3>Extra</h3><pre class="json-block">${escapeHtml(JSON.stringify(ev.extra, null, 2))}</pre>`);
    }
    if (ev?.breadcrumbs?.length) {
      contextBlocks.push(
        `<h3>Breadcrumbs (${ev.breadcrumbs.length})</h3><pre class="json-block">${escapeHtml(JSON.stringify(ev.breadcrumbs, null, 2))}</pre>`
      );
    }

    $("issueDetailContent").innerHTML = `
      <div class="detail-header-card">
        <h2>${escapeHtml(issue.title)}</h2>
        <div class="issue-meta">
          <span class="badge badge-${escapeHtml(issue.level)}">${escapeHtml(issue.level)}</span>
          <span class="badge ${issue.status === "resolved" ? "badge-resolved" : ""}">${escapeHtml(issue.status)}${issue.resolved_in_release ? ` ≤ ${escapeHtml(issue.resolved_in_release)}` : ""}</span>
          ${issue.is_regression ? '<span class="badge badge-regression">REGRESSION</span>' : ""}
          <span class="badge">${escapeHtml(issue.project_name)}</span>
          <span>Усього подій: <strong>${issue.events_count}</strong> (у БД: ${total_stored_events})</span>
          <span>Вперше: ${formatDateTime(issue.first_seen)}</span>
          <span>Востаннє: ${formatDateTime(issue.last_seen)}</span>
        </div>
        <div class="sparkline-wrap">
          <div class="muted" style="margin-bottom:6px;">Частота за останні 24 години (UTC)</div>
          ${renderSparklineSvg(sparkline_24h)}
        </div>
      </div>

      ${navHtml}

      ${
        ev
          ? `
        <div class="card" style="margin-bottom:14px;">
          <div class="card-header"><h2>Повідомлення та Stack Trace</h2></div>
          <pre class="json-block" style="margin-bottom:14px;">${escapeHtml(ev.message)}</pre>
          ${renderStacktrace(ev.stacktrace)}
        </div>
        ${
          contextBlocks.length
            ? `<div class="card" style="margin-bottom:14px;">${contextBlocks.join('<div class="divider-top"></div>')}</div>`
            : ""
        }
        <div class="card">
          <div class="card-header"><h2>Raw Event JSON</h2></div>
          <pre class="json-block">${escapeHtml(JSON.stringify(ev, null, 2))}</pre>
        </div>`
          : '<div class="card"><p class="muted">Збережених подій не залишилось (очищено за retention).</p></div>'
      }
    `;

    $("toggleLibFramesBtn")?.addEventListener("click", () => {
      state.showLibFrames = !state.showLibFrames;
      renderIssueDetail();
    });
    $("evPrevBtn")?.addEventListener("click", () => switchEventOffset(1));
    $("evNextBtn")?.addEventListener("click", () => switchEventOffset(-1));
    $("copyCurlBtn")?.addEventListener("click", () => {
      const cmd = buildCurlCommand(state.currentEventDetail?.request);
      if (cmd) copyText(cmd, "cURL команду скопійовано");
    });
  }

  async function switchEventOffset(delta) {
    const nextIdx = state.currentEventIdx + delta;
    if (nextIdx < 0 || nextIdx >= state.currentEventsList.length) return;
    const issueId = state.currentIssueDetail.issue.id;
    const target = state.currentEventsList[nextIdx];
    state.currentEventDetail = await api(`/api/v1/issues/${issueId}/events/${target.event_id}`);
    state.currentEventIdx = nextIdx;
    renderIssueDetail();
  }

  function buildAiMarkdownReport() {
    const { issue } = state.currentIssueDetail;
    const ev = state.currentEventDetail;
    const lines = [
      `## ${state.publicConfig.instance_name} Issue #${issue.id}: ${issue.title}`,
      `- **Project:** ${issue.project_name} (\`${issue.project_slug}\`)`,
      `- **Level:** ${issue.level} | **Status:** ${issue.status}${issue.is_regression ? " (REGRESSION)" : ""}`,
      `- **Environment:** ${ev?.environment || issue.last_environment} | **Release:** ${ev?.release || issue.last_release || "—"}`,
      `- **Occurrences:** ${issue.events_count} (first: ${issue.first_seen}, last: ${issue.last_seen})`,
    ];
    if (ev) {
      lines.push("", "### Message", "```", ev.message, "```");
      if (ev.stacktrace?.length) {
        lines.push("", "### Stack Trace", "```");
        for (const f of ev.stacktrace) {
          lines.push(`  at ${f.filename}:${f.lineno ?? "?"} in ${f.function || "<anonymous>"}${f.in_app === false ? " [lib]" : ""}`);
          if (f.context_line) lines.push(`    ${f.context_line.trim()}`);
        }
        lines.push("```");
      }
      if (ev.request) {
        lines.push("", "### Request", "```json", JSON.stringify(ev.request, null, 2), "```");
      }
      if (ev.extra) {
        lines.push("", "### Extra", "```json", JSON.stringify(ev.extra, null, 2), "```");
      }
    }
    return lines.join("\n");
  }

  /* Team & Access Management (Admin) */
  async function loadUsers() {
    const users = await api("/api/v1/users");
    const projects = state.projects || [];

    const statsEl = $("teamStatsBar");
    if (statsEl) {
      const admins = users.filter((u) => u.role === "admin").length;
      const members = users.filter((u) => u.role === "member").length;
      const regular = users.filter((u) => u.role === "user").length;
      const googleCnt = users.filter((u) => u.google_linked).length;
      statsEl.innerHTML = [
        ["Усього", users.length],
        ["Адміни", admins],
        ["Учасники", members],
        ["Користувачі", regular],
        ["Через Google", googleCnt],
      ]
        .map(([lbl, val]) => `<div class="team-stat-chip"><span class="label">${escapeHtml(lbl)}</span><span class="val">${val}</span></div>`)
        .join("");
    }

    const container = $("usersList");
    container.innerHTML = users
      .map((u) => {
        const isSelf = u.id === state.user?.id;
        const initials = (u.full_name || u.username || "?").slice(0, 2).toUpperCase();
        const avatarHtml = u.avatar_url
          ? `<img src="${escapeHtml(u.avatar_url)}" alt="" referrerpolicy="no-referrer" data-fallback="${escapeHtml(initials)}" onerror="this.replaceWith(document.createTextNode(this.dataset.fallback || '?'))" />`
          : escapeHtml(initials);
        const providerBadge = u.google_linked
          ? (u.auth_provider === "both" ? '<span class="badge badge-info">Google + Пароль</span>' : '<span class="badge badge-info">Google</span>')
          : '<span class="badge">Локальний</span>';
        const roleBadgeClass = u.role === "admin" ? "badge-error" : u.role === "member" ? "badge-resolved" : "badge-warning";
        const assignedSet = new Set(u.project_ids || []);
        const projectChecks = projects
          .map(
            (p) => `
              <label class="team-project-check">
                <input type="checkbox" data-user-proj="${u.id}" value="${p.id}" ${assignedSet.has(p.id) ? "checked" : ""} ${u.all_projects_access ? "disabled" : ""} />
                <span>${escapeHtml(p.name)}</span>
              </label>`
          )
          .join("");

        return `
        <div class="team-member-card" data-member-card="${u.id}">
          <div class="team-member-top">
            <div class="team-member-ident">
              <div class="team-avatar">${avatarHtml}</div>
              <div>
                <div>
                  <strong>${escapeHtml(u.username)}</strong>
                  ${u.full_name ? `<span class="muted">(${escapeHtml(u.full_name)})</span>` : ""}
                  <span class="badge ${roleBadgeClass}">${escapeHtml(roleLabel(u.role))}</span>
                  ${providerBadge}
                  ${u.is_active ? "" : '<span class="badge badge-error">заблоковано</span>'}
                  ${isSelf ? '<span class="badge badge-info">ви</span>' : ""}
                </div>
                <div class="muted" style="font-size: 0.78rem;">
                  ${u.email ? `${escapeHtml(u.email)} · ` : ""}Створено: ${formatDateTime(u.created_at)}${u.last_login_at ? ` · Вхід: ${formatDateTime(u.last_login_at)}` : ""}
                </div>
              </div>
            </div>
            ${
              isSelf
                ? ""
                : `<div class="team-member-controls">
                     <select class="input-sm" data-user-role-select="${u.id}" aria-label="Роль користувача">
                       <option value="user" ${u.role === "user" ? "selected" : ""}>Користувач</option>
                       <option value="member" ${u.role === "member" ? "selected" : ""}>Учасник</option>
                       <option value="admin" ${u.role === "admin" ? "selected" : ""}>Адмін</option>
                     </select>
                     <button type="button" class="btn btn-secondary btn-sm" data-user-toggle="${u.id}" data-cur-active="${u.is_active ? "1" : "0"}">${u.is_active ? "Заблокувати" : "Розблокувати"}</button>
                     <button type="button" class="btn btn-ghost btn-sm" data-user-reset="${u.id}" data-uname="${escapeHtml(u.username)}">Пароль</button>
                     <button type="button" class="btn btn-danger btn-sm" data-user-del="${u.id}" data-uname="${escapeHtml(u.username)}">Видалити</button>
                   </div>`
            }
          </div>
          ${
            u.role === "admin"
              ? '<div class="team-projects-box"><span class="muted">Адміністратор має повний доступ до всіх проєктів та налаштувань.</span></div>'
              : `<div class="team-projects-box">
                   <label class="checkbox-row" style="margin:0;">
                     <input type="checkbox" data-user-all-proj="${u.id}" ${u.all_projects_access ? "checked" : ""} />
                     <span><strong>Усі проєкти</strong></span>
                   </label>
                   ${projects.length ? projectChecks : '<span class="muted">Проєктів ще немає</span>'}
                 </div>`
          }
        </div>`;
      })
      .join("");

    container.querySelectorAll("[data-user-role-select]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        try {
          await api(`/api/v1/users/${sel.dataset.userRoleSelect}`, {
            method: "PATCH",
            body: JSON.stringify({ role: sel.value }),
          });
          showToast(`Роль змінено на ${sel.value}`);
          loadUsers();
        } catch (err) {
          showToast(err.message);
          loadUsers();
        }
      });
    });

    container.querySelectorAll("[data-user-all-proj]").forEach((chk) => {
      chk.addEventListener("change", async () => {
        const uid = chk.dataset.userAllProj;
        const allAccess = chk.checked;
        const selectedIds = Array.from(container.querySelectorAll(`[data-user-proj="${uid}"]:checked`)).map((el) => Number(el.value));
        try {
          await api(`/api/v1/users/${uid}`, {
            method: "PATCH",
            body: JSON.stringify({ all_projects_access: allAccess, project_ids: selectedIds }),
          });
          showToast(allAccess ? "Надано доступ до всіх проєктів" : "Увімкнено вибірковий доступ по проєктах");
          loadUsers();
        } catch (err) {
          showToast(err.message);
          loadUsers();
        }
      });
    });

    container.querySelectorAll("[data-user-proj]").forEach((chk) => {
      chk.addEventListener("change", async () => {
        const uid = chk.dataset.userProj;
        const selectedIds = Array.from(container.querySelectorAll(`[data-user-proj="${uid}"]:checked`)).map((el) => Number(el.value));
        try {
          await api(`/api/v1/users/${uid}`, {
            method: "PATCH",
            body: JSON.stringify({ all_projects_access: false, project_ids: selectedIds }),
          });
          showToast("Доступ до проєктів оновлено");
        } catch (err) {
          showToast(err.message);
          loadUsers();
        }
      });
    });

    container.querySelectorAll("[data-user-toggle]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextActive = btn.dataset.curActive !== "1";
        await api(`/api/v1/users/${btn.dataset.userToggle}`, {
          method: "PATCH",
          body: JSON.stringify({ is_active: nextActive }),
        });
        showToast(nextActive ? "Користувача розблоковано" : "Користувача заблоковано");
        loadUsers();
      });
    });

    container.querySelectorAll("[data-user-reset]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pw = prompt(`Введіть новий пароль для "${btn.dataset.uname}" (мін. 8 символів):`);
        if (!pw || pw.length < 8) {
          if (pw !== null) showToast("Пароль має бути від 8 символів");
          return;
        }
        await api(`/api/v1/users/${btn.dataset.userReset}`, {
          method: "PATCH",
          body: JSON.stringify({ new_password: pw }),
        });
        showToast("Пароль користувача скинуто");
      });
    });

    container.querySelectorAll("[data-user-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm(`Видалити користувача "${btn.dataset.uname}" назавжди?`)) return;
        await api(`/api/v1/users/${btn.dataset.userDel}`, { method: "DELETE" });
        showToast("Користувача видалено");
        loadUsers();
      });
    });
  }

  /* Event Bindings */
  function bindEvents() {
    $("mobileMenuBtn").addEventListener("click", openDrawer);
    $("drawerCloseBtn").addEventListener("click", closeDrawer);
    $("drawerBackdrop").addEventListener("click", closeDrawer);

    $("setupForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      $("setupError").classList.add("hidden");
      try {
        const res = await api("/api/v1/setup/complete", {
          method: "POST",
          body: JSON.stringify({
            admin_username: $("setupUsername").value.trim(),
            admin_password: $("setupPassword").value,
            instance_name: $("setupInstanceName").value.trim(),
            org_name: $("setupOrgName").value.trim(),
            contact_email: $("setupContactEmail").value.trim() || null,
          }),
        });
        $("setupPassword").value = "";
        await loadPublicConfig();
    await loadAuthProviders();
    handleOAuthRedirectParams();
        await enterApp(res.user);
        showToast("Налаштування завершено! Ласкаво просимо.");
      } catch (err) {
        $("setupError").textContent = err.message;
        $("setupError").classList.remove("hidden");
      }
    });

    document.querySelectorAll("#authModeTabs [data-auth-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.authMode;
        document.querySelectorAll("#authModeTabs [data-auth-mode]").forEach((b) => {
          b.classList.toggle("active", b === btn);
        });
        $("loginForm").classList.toggle("hidden", mode !== "login");
        $("registerForm").classList.toggle("hidden", mode !== "register");
        $("loginError").classList.add("hidden");
        $("registerError").classList.add("hidden");
      });
    });

    if ($("registerForm")) {
      $("registerForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        $("registerError").classList.add("hidden");
        try {
          const res = await api("/api/v1/auth/register", {
            method: "POST",
            body: JSON.stringify({
              username: $("regUsername").value.trim(),
              email: $("regEmail").value.trim(),
              full_name: $("regFullName").value.trim() || null,
              password: $("regPassword").value,
            }),
          });
          $("regPassword").value = "";
          showToast("Реєстрація успішна! Ваша роль: user");
          await enterApp(res.user);
        } catch (err) {
          $("registerError").textContent = err.message;
          $("registerError").classList.remove("hidden");
        }
      });
    }

    if ($("copyGoogleRedirectBtn")) {
      $("copyGoogleRedirectBtn").addEventListener("click", () => {
        const uri = $("googleRedirectUriHint")?.value || "";
        if (uri) copyText(uri, "Redirect URI скопійовано");
      });
    }

    if ($("profileGoogleUnlinkBtn")) {
      $("profileGoogleUnlinkBtn").addEventListener("click", async () => {
        if (!confirm("Відв'язати Google-акаунт від вашого профілю?")) return;
        try {
          const updated = await api("/api/v1/auth/google/unlink", { method: "POST" });
          state.user = updated;
          showToast("Google-акаунт відв'язано");
          loadProfileSummary();
        } catch (err) {
          showToast(err.message);
        }
      });
    }

    $("loginForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      $("loginError").classList.add("hidden");
      try {
        const res = await api("/api/v1/auth/login", {
          method: "POST",
          body: JSON.stringify({
            username: $("loginUsername").value.trim(),
            password: $("loginPassword").value,
            remember_me: $("loginRemember").checked,
          }),
        });
        $("loginPassword").value = "";
        await enterApp(res.user);
      } catch (err) {
        $("loginError").textContent = err.message;
        $("loginError").classList.remove("hidden");
      }
    });

    async function doLogout() {
      await api("/api/v1/auth/logout", { method: "POST" }).catch(() => {});
      showLogin();
    }
    $("logoutBtn").addEventListener("click", doLogout);
    $("drawerLogoutBtn").addEventListener("click", doLogout);

    $("brandHomeLink").addEventListener("click", (e) => {
      e.preventDefault();
      switchTab("issues");
    });

    document.querySelectorAll(".nav-tab[data-tab], .drawer-item[data-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("filterStatusGroup").querySelectorAll(".pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        $("filterStatusGroup").querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        state.issuesStatus = pill.dataset.status;
        state.issuesPage = 1;
        loadIssues();
      });
    });

    ["filterProject", "filterLevel", "filterSort"].forEach((id) => {
      $(id).addEventListener("change", () => {
        state.issuesPage = 1;
        if (id === "filterProject") loadStats();
        loadIssues();
      });
    });

    let searchTimer = null;
    $("filterQuery").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.issuesPage = 1;
        loadIssues();
      }, 280);
    });

    $("refreshIssuesBtn").addEventListener("click", () => {
      loadStats();
      loadIssues();
    });

    $("bulkSelectAll").addEventListener("change", (e) => {
      const checked = e.target.checked;
      state.selectedIssueIds.clear();
      document.querySelectorAll(".issue-cb").forEach((cb) => {
        cb.checked = checked;
        if (checked) state.selectedIssueIds.add(Number(cb.dataset.cbId));
      });
      updateBulkBar();
    });

    document.querySelectorAll("[data-bulk]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const ids = Array.from(state.selectedIssueIds);
        if (!ids.length) return;
        const action = btn.dataset.bulk;
        if (action === "delete" && !confirm(`Видалити вибрані Issues (${ids.length} шт.) назавжди?`)) return;
        try {
          const res = await api("/api/v1/issues/bulk", {
            method: "POST",
            body: JSON.stringify({ issue_ids: ids, action }),
          });
          showToast(`Оновлено Issues: ${res.affected}`);
          await loadProjects();
          await loadStats();
          await loadIssues();
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    $("backToIssuesBtn").addEventListener("click", () => {
      if (window.history && window.history.state && window.history.state.issueId) {
        window.history.back();
        return;
      }
      switchTab("issues");
    });

    window.addEventListener("popstate", (ev) => {
      if (!state.user) return;
      closeDrawer();
      const target = ev.state && (ev.state.tab || ev.state.issueId)
        ? ev.state
        : parseRouteHash(window.location.hash);
      applyRoute(target);
    });

    async function setIssueStatus(newStatus, resolvedInRelease = null) {
      const id = state.currentIssueDetail.issue.id;
      const body = { status: newStatus };
      if (resolvedInRelease) body.resolved_in_release = resolvedInRelease;
      const updated = await api(`/api/v1/issues/${id}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      state.currentIssueDetail.issue = updated;
      renderIssueDetail();
      loadProjects();
      showToast(
        resolvedInRelease
          ? `Вирішено до релізу ${resolvedInRelease} (старі версії ігноруються)`
          : `Статус змінено на: ${newStatus}`
      );
    }

    $("btnResolveIssue").addEventListener("click", () => setIssueStatus("resolved"));
    $("btnResolveInRelease").addEventListener("click", () => {
      const defRel = state.currentIssueDetail?.issue?.last_release || "";
      const rel = prompt(
        "Вкажіть версію релізу, в якій виправлено помилку (події зі старіших або цієї версії не відкриватимуть регресію):",
        defRel
      );
      if (rel && rel.trim()) {
        setIssueStatus("resolved", rel.trim());
      }
    });
    $("btnIgnoreIssue").addEventListener("click", () => setIssueStatus("ignored"));
    $("btnReopenIssue").addEventListener("click", () => setIssueStatus("unresolved"));

    $("btnDeleteIssue").addEventListener("click", async () => {
      if (!confirm("Видалити цей Issue та всі його події?")) return;
      const id = state.currentIssueDetail.issue.id;
      await api(`/api/v1/issues/${id}`, { method: "DELETE" });
      showToast("Issue видалено");
      $("issueDetailView").classList.add("hidden");
      $("tabIssues").classList.remove("hidden");
      await loadProjects();
      await loadStats();
      await loadIssues();
    });

    $("copyAiReportBtn").addEventListener("click", () => {
      copyText(buildAiMarkdownReport(), "Markdown-звіт скопійовано в буфер");
    });

    $("addNoteForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = $("noteBodyInput").value.trim();
      if (!body || !state.currentIssueDetail) return;
      const issueId = state.currentIssueDetail.issue.id;
      try {
        await api(`/api/v1/issues/${issueId}/notes`, {
          method: "POST",
          body: JSON.stringify({ body }),
        });
        $("noteBodyInput").value = "";
        state.currentNotes = await api(`/api/v1/issues/${issueId}/notes`);
        renderIssueNotes();
        showToast("Нотатку додано");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("projRetention")?.addEventListener("input", () => {
      $("projRetention").dataset.touched = "1";
    });

    $("createProjectForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const proj = await api("/api/v1/projects", {
          method: "POST",
          body: JSON.stringify({
            name: $("projName").value.trim(),
            slug: $("projSlug").value.trim(),
            platform: $("projPlatform").value,
            retention_days: Number($("projRetention").value) || state.publicConfig.default_retention_days || 30,
          }),
        });
        $("projName").value = "";
        $("projSlug").value = "";
        state.selectedProjectId = proj.id;
        await loadProjects(true);
        await loadProjectKeys(proj.id);
        showToast(`Проєкт "${proj.name}" створено`);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("createKeyForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.selectedProjectId) return;
      try {
        const created = await api(`/api/v1/projects/${state.selectedProjectId}/keys`, {
          method: "POST",
          body: JSON.stringify({
            label: $("keyLabel").value.trim(),
            key_type: $("keyType").value,
            allowed_origins: $("keyOrigins").value.trim() || null,
            rate_limit_rpm: Number($("keyRpm").value) || 120,
          }),
        });
        $("keyLabel").value = "";
        $("keyOrigins").value = "";
        state.revealedKeys.set(created.id, created.raw_key);
        await loadProjectKeys(state.selectedProjectId);
        renderQuickstart(created.raw_key);

        const hours = state.publicConfig.key_reveal_hours || 48;
        const banner = $("newKeyBanner");
        banner.innerHTML = `
          <strong>Ключ створено (доступний для перегляду й копіювання протягом ${hours} год):</strong>
          <code class="secret-code">${escapeHtml(created.raw_key)}</code>
          <button type="button" id="copyRawKeyBtn" class="btn btn-primary btn-sm">Скопіювати ключ</button>
        `;
        banner.classList.remove("hidden");
        $("copyRawKeyBtn").addEventListener("click", () => copyText(created.raw_key, "API-ключ скопійовано"));
      } catch (err) {
        showToast(err.message);
      }
    });

    $("sendTestEventBtn").addEventListener("click", async () => {
      if (!state.selectedProjectId) return;
      try {
        const res = await api(`/api/v1/projects/${state.selectedProjectId}/test-event`, {
          method: "POST",
        });
        await loadProjects(true);
        showToast(`Тестову подію створено (Issue #${res.issue_id})`);
        await openIssueDetail(res.issue_id);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("quickstartTabs").querySelectorAll(".pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        $("quickstartTabs").querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        state.quickstartLang = pill.dataset.lang;
        renderQuickstart();
      });
    });

    $("copySnippetBtn").addEventListener("click", () => {
      copyText($("quickstartCode").textContent || "", "Код інтеграції скопійовано");
    });

    $("createWebhookForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.selectedProjectId) return;
      const events = [];
      if ($("whEvNew").checked) events.push("new_issue");
      if ($("whEvReg").checked) events.push("regression");
      try {
        const created = await api(`/api/v1/projects/${state.selectedProjectId}/webhooks`, {
          method: "POST",
          body: JSON.stringify({
            name: $("whName").value.trim(),
            url: $("whUrl").value.trim(),
            secret: $("whSecret").value.trim() || null,
            events,
          }),
        });
        $("whName").value = "";
        $("whUrl").value = "";
        $("whSecret").value = "";
        await loadProjectWebhooks(state.selectedProjectId);
        const banner = $("newWebhookBanner");
        banner.innerHTML = `
          <strong>Webhook створено! Секрет підпису (X-TraceBox-Signature, збережіть зараз):</strong>
          <code class="secret-code">${escapeHtml(created.signing_secret)}</code>
          <button type="button" id="copyWhSecretBtn" class="btn btn-primary btn-sm">Скопіювати секрет</button>
        `;
        banner.classList.remove("hidden");
        $("copyWhSecretBtn").addEventListener("click", () => copyText(created.signing_secret, "Секрет підпису скопійовано"));
      } catch (err) {
        showToast(err.message);
      }
    });

    $("instanceSettingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const updated = await api("/api/v1/settings", {
          method: "PUT",
          body: JSON.stringify({
            instance_name: $("setInstanceName").value.trim(),
            org_name: $("setOrgName").value.trim(),
            public_url: $("setPublicUrl").value.trim(),
            contact_email: $("setContactEmail").value.trim(),
            repo_url: $("setRepoUrl").value.trim(),
            default_retention_days: Number($("setRetentionDays").value) || 30,
            key_reveal_hours: Number($("setKeyRevealHours").value) || 48,
            max_event_body_bytes: Number($("setMaxBodyBytes").value) || 262144,
            max_events_per_issue: Number($("setMaxEventsPerIssue").value) || 500,
            default_rate_limit_rpm: Number($("setDefaultRpm").value) || 120,
            retention_interval_hours: Number($("setRetentionInterval").value) || 6,
            custom_scrub_patterns: $("setCustomScrubPatterns") ? $("setCustomScrubPatterns").value : "",
            notify_enabled: $("setNotifyEnabled") ? $("setNotifyEnabled").checked : true,
            notify_new_issue: $("setNotifyNewIssue") ? $("setNotifyNewIssue").checked : true,
            notify_regression: $("setNotifyRegression") ? $("setNotifyRegression").checked : true,
            notify_min_level: $("setNotifyMinLevel") ? $("setNotifyMinLevel").value : "error",
            notify_cooldown_seconds: $("setNotifyCooldown") ? Number($("setNotifyCooldown").value) : 60,
            allow_self_registration: $("setAllowSelfReg") ? $("setAllowSelfReg").checked : true,
            google_oauth_enabled: $("setGoogleOAuthEnabled") ? $("setGoogleOAuthEnabled").checked : false,
            google_client_id: $("setGoogleClientId") ? $("setGoogleClientId").value.trim() : "",
            ...($("setGoogleClientSecret") && $("setGoogleClientSecret").value.trim()
              ? { google_client_secret: $("setGoogleClientSecret").value.trim() }
              : {}),
          }),
        });
        applyPublicConfig(updated);
        await loadAuthProviders();
        if ($("setGoogleClientSecret")) {
          $("setGoogleClientSecret").value = "";
          $("setGoogleClientSecret").placeholder = updated.google_client_secret_set
            ? "Збережено (залиште порожнім, щоб не змінювати)"
            : "GOCSPX-...";
        }
        showToast("Налаштування інстансу збережено");
      } catch (err) {
        showToast(err.message);
      }
    });

    document.querySelectorAll("#settingsSubTabs [data-subtab]").forEach((btn) => {
      btn.addEventListener("click", () => switchSettingsSubTab(btn.dataset.subtab));
    });

    if ($("testSanitizerBtn")) {
      $("testSanitizerBtn").addEventListener("click", async () => {
        const sample = ($("sanitizerSampleInput").value || "").trim();
        if (!sample) {
          showToast("Вставте тестовий текст або JSON для перевірки");
          return;
        }
        try {
          const res = await api("/api/v1/system/test-sanitizer", {
            method: "POST",
            body: JSON.stringify({
              sample,
              extra_patterns: $("setCustomScrubPatterns") ? $("setCustomScrubPatterns").value : "",
            }),
          });
          const out = $("sanitizerTestOutput");
          const formatted = res.parsed_as_json ? JSON.stringify(res.sanitized, null, 2) : String(res.sanitized);
          out.textContent = `// Замасковано фрагментів [REDACTED]: ${res.redactions_count}\n${formatted}`;
          out.classList.remove("hidden");
        } catch (err) {
          showToast(err.message);
        }
      });
    }

    $("refreshSystemBtn").addEventListener("click", () => loadSystemStatusOnly());
    if ($("refreshAuditBtn")) {
      $("refreshAuditBtn").addEventListener("click", () => loadAuditLogOnly());
    }
    if ($("auditActionFilter")) {
      let auditTimer = null;
      $("auditActionFilter").addEventListener("input", () => {
        clearTimeout(auditTimer);
        auditTimer = setTimeout(() => loadAuditLogOnly(), 300);
      });
    }
    if ($("refreshProfileBtn")) {
      $("refreshProfileBtn").addEventListener("click", () => loadProfileSummary());
    }
    if ($("logoutAllBtn")) {
      $("logoutAllBtn").addEventListener("click", async () => {
        if (!confirm("Завершити всі активні сесії на всіх пристроях (включно з поточною)?")) return;
        try {
          await api("/api/v1/auth/logout-all", { method: "POST" });
          showToast("Усі сесії завершено");
          showLogin();
        } catch (err) {
          showToast(err.message);
        }
      });
    }

    /* Notification Center & Push Events */
    if ($("notifBellBtn")) {
      $("notifBellBtn").addEventListener("click", () => {
        const panel = $("notifPanel");
        const willOpen = panel.classList.contains("hidden");
        panel.classList.toggle("hidden");
        if (willOpen) {
          const hdrRect = document.querySelector(".app-header")?.getBoundingClientRect();
          panel.style.top = hdrRect ? `${Math.round(hdrRect.bottom + 8)}px` : "";
          loadNotifications(true);
          refreshPushUi();
        }
      });
    }
    if ($("notifCloseBtn")) {
      $("notifCloseBtn").addEventListener("click", () => $("notifPanel").classList.add("hidden"));
    }
    if ($("notifMarkAllBtn")) {
      $("notifMarkAllBtn").addEventListener("click", async () => {
        try {
          await api("/api/v1/notifications/read-all", { method: "POST" });
          $("notifPanel").classList.add("hidden");
          loadNotifications(false);
          showToast("Усі сповіщення позначено прочитаними");
        } catch (err) {
          showToast(err.message);
        }
      });
    }
    if ($("notifClearBtn")) {
      $("notifClearBtn").addEventListener("click", async () => {
        try {
          await api("/api/v1/notifications/clear", { method: "DELETE" });
          loadNotifications(true);
          showToast("Історію сповіщень очищено");
        } catch (err) {
          showToast(err.message);
        }
      });
    }
    [$("notifPushToggleBtn"), $("profilePushToggleBtn")].forEach((b) => {
      if (b) b.addEventListener("click", togglePushSubscription);
    });
    [$("notifTestPushBtn"), $("profileTestPushBtn")].forEach((b) => {
      if (b) b.addEventListener("click", sendTestPushNotification);
    });

    /* PDF Reports Events */
    if ($("refreshReportBtn")) {
      $("refreshReportBtn").addEventListener("click", loadReportPreview);
    }
    ["repProject", "repDays", "repStatus", "repLevel"].forEach((id) => {
      if ($(id)) $(id).addEventListener("change", loadReportPreview);
    });
    async function downloadAuthenticatedFile(url, fallbackName) {
      try {
        const resp = await fetch(url, { credentials: "same-origin" });
        if (resp.status === 401) {
          showLogin();
          return;
        }
        if (!resp.ok) {
          const errData = await resp.json().catch(() => null);
          throw new Error(errData?.detail || `HTTP ${resp.status}`);
        }
        const blob = await resp.blob();
        const cd = resp.headers.get("Content-Disposition") || "";
        const match = cd.match(/filename="?([^";]+)"?/i);
        const filename = match ? match[1] : fallbackName;
        const objUrl = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = objUrl;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objUrl), 10000);
      } catch (err) {
        showToast(err.message || "Не вдалося завантажити файл");
      }
    }

    if ($("bulkAiReportBtn")) {
      $("bulkAiReportBtn").addEventListener("click", () => {
        const ids = Array.from(state.selectedIssueIds);
        if (!ids.length) return;
        openAiReportModal({ mode: "bulk", issueIds: ids });
      });
    }

    if ($("openReportAiBtn")) {
      $("openReportAiBtn").addEventListener("click", () => {
        openAiReportModal({ mode: "report" });
      });
    }

    $("closeAiReportModalBtn")?.addEventListener("click", closeAiReportModal);
    $("closeAiReportModalFooterBtn")?.addEventListener("click", closeAiReportModal);
    $("aiReportModal")?.addEventListener("click", (e) => {
      if (e.target === $("aiReportModal")) closeAiReportModal();
    });
    $("aiReportGroupToggle")?.addEventListener("change", () => {
      fetchAndRenderAiReport();
    });
    $("copyBulkAiReportBtn")?.addEventListener("click", () => {
      if (!aiReportLastData?.markdown) return;
      copyText(aiReportLastData.markdown, "Звіт для ШІ скопійовано в буфер");
    });
    $("downloadBulkAiReportBtn")?.addEventListener("click", () => {
      if (!aiReportLastData?.markdown) return;
      const blob = new Blob([aiReportLastData.markdown], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = aiReportLastData.filename || "tracebox-ai-report.md";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showToast("Markdown-звіт завантажено");
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && $("aiReportModal") && !$("aiReportModal").classList.contains("hidden")) {
        closeAiReportModal();
      }
    });

    if ($("downloadReportPdfBtn")) {
      $("downloadReportPdfBtn").addEventListener("click", () => {
        const qs = buildReportQueryString();
        downloadAuthenticatedFile(`/api/v1/reports/export-pdf?${qs}`, "tracebox-report.pdf");
      });
    }

    $("runMaintenanceBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/v1/system/maintenance", { method: "POST" });
        showToast(`Очищено подій: ${res.purged_events}, ключів: ${res.purged_key_reveals}${res.vacuum_ran ? ", VACUUM ✓" : ""}`);
        loadSystemTab();
      } catch (err) {
        showToast(err.message);
      }
    });

    $("downloadBackupBtn").addEventListener("click", () => {
      downloadAuthenticatedFile("/api/v1/system/backup", "tracebox-backup.zip");
    });

    $("changePasswordForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        if (state.user?.auth_provider === "google") {
          await api("/api/v1/auth/set-password", {
            method: "POST",
            body: JSON.stringify({ new_password: $("newPassword").value }),
          });
          state.user.auth_provider = "both";
          $("newPassword").value = "";
          showToast("Локальний пароль встановлено");
          loadProfileSummary();
        } else {
          await api("/api/v1/auth/change-password", {
            method: "POST",
            body: JSON.stringify({
              current_password: $("curPassword").value,
              new_password: $("newPassword").value,
            }),
          });
          $("curPassword").value = "";
          $("newPassword").value = "";
          showToast("Пароль оновлено");
        }
      } catch (err) {
        showToast(err.message);
      }
    });

    $("createUserForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/v1/users", {
          method: "POST",
          body: JSON.stringify({
            username: $("newUsername").value.trim(),
            email: $("newUserEmail") ? ($("newUserEmail").value.trim() || null) : null,
            full_name: $("newUserFullName") ? ($("newUserFullName").value.trim() || null) : null,
            password: $("newUserPassword").value,
            role: $("newUserRole").value,
          }),
        });
        $("newUsername").value = "";
        if ($("newUserEmail")) $("newUserEmail").value = "";
        if ($("newUserFullName")) $("newUserFullName").value = "";
        $("newUserPassword").value = "";
        await loadUsers();
        showToast("Учасника додано");
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  boot();
})();
