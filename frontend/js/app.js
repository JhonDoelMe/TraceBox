(() => {
  "use strict";

  const state = {
    user: null,
    projects: [],
    selectedProjectId: null,
    issuesPage: 1,
    issuesStatus: "unresolved",
    currentIssueDetail: null,
    currentEventsList: [],
    currentEventIdx: 0,
    currentEventDetail: null,
    showLibFrames: false,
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

  let toastTimer = null;
  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  function formatTimeAgo(iso) {
    if (!iso) return "—";
    const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
    if (diffSec < 60) return `${diffSec}с тому`;
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}хв тому`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}год тому`;
    return `${Math.floor(diffSec / 86400)}дн тому`;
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

  /* Theme */
  function initTheme() {
    const saved = localStorage.getItem("tracebox_theme");
    if (saved === "light" || saved === "dark") {
      document.documentElement.setAttribute("data-theme", saved);
    } else if (window.matchMedia("(prefers-color-scheme: light)").matches) {
      document.documentElement.setAttribute("data-theme", "light");
    }
    $("themeToggleBtn").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") || "dark";
      const next = cur === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      localStorage.setItem("tracebox_theme", next);
    });
  }

  /* Auth & Shell */
  function showLogin() {
    state.user = null;
    $("appShell").classList.add("hidden");
    $("loginView").classList.remove("hidden");
  }

  async function enterApp(user) {
    state.user = user;
    $("loginView").classList.add("hidden");
    $("appShell").classList.remove("hidden");
    $("currentUserBadge").textContent = `${user.username} (${user.role})`;

    const isAdmin = user.role === "admin";
    $("createProjectBox").classList.toggle("hidden", !isAdmin);
    $("adminUsersCard").classList.toggle("hidden", !isAdmin);
    $("btnDeleteIssue").classList.toggle("hidden", !isAdmin);

    await loadProjects();
    switchTab("issues");
  }

  async function boot() {
    initTheme();
    bindEvents();
    try {
      const user = await api("/api/v1/auth/me");
      await enterApp(user);
    } catch {
      showLogin();
    }
  }

  function switchTab(tabName) {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    $("tabIssues").classList.toggle("hidden", tabName !== "issues");
    $("issueDetailView").classList.add("hidden");
    $("tabProjects").classList.toggle("hidden", tabName !== "projects");
    $("tabProfile").classList.toggle("hidden", tabName !== "profile");

    if (tabName === "issues") loadIssues();
    if (tabName === "projects") loadProjects(true);
    if (tabName === "profile" && state.user?.role === "admin") loadUsers();
  }

  /* Projects & Keys */
  async function loadProjects(renderPanel = false) {
    state.projects = await api("/api/v1/projects");
    const select = $("filterProject");
    const prev = select.value;
    select.innerHTML =
      '<option value="">Усі проєкти</option>' +
      state.projects
        .map(
          (p) =>
            `<option value="${p.id}">${escapeHtml(p.name)} (${p.unresolved_count})</option>`
        )
        .join("");
    if (prev) select.value = prev;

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
        renderProjectsPanel();
        loadProjectKeys(state.selectedProjectId);
      });
    });
  }

  async function loadProjectKeys(projectId) {
    const proj = state.projects.find((p) => p.id === projectId);
    $("keysPanelTitle").textContent = proj ? `API-ключі: ${proj.name}` : "API-ключі проєкту";
    $("newKeyBanner").classList.add("hidden");

    if (state.user?.role !== "admin") {
      $("keysList").innerHTML = '<p class="muted">Керування ключами доступне лише адміністратору.</p>';
      $("createKeyBox").classList.add("hidden");
      return;
    }

    $("createKeyBox").classList.remove("hidden");
    const keys = await api(`/api/v1/projects/${projectId}/keys`);
    const container = $("keysList");
    if (!keys.length) {
      container.innerHTML = '<p class="muted">Ключів ще немає. Згенеруйте перший нижче.</p>';
      return;
    }
    container.innerHTML = keys
      .map(
        (k) => `
        <div class="list-item">
          <div>
            <strong>${escapeHtml(k.label)}</strong>
            <span class="badge">${escapeHtml(k.key_type)}</span>
            ${k.is_active ? "" : '<span class="badge badge-error">відкликано</span>'}
            <div class="muted mono">${escapeHtml(k.key_prefix)}•••••••• · ${k.rate_limit_rpm} rpm</div>
            ${k.allowed_origins ? `<div class="muted">Origins: ${escapeHtml(k.allowed_origins)}</div>` : ""}
            <div class="muted">Останнє використання: ${k.last_used_at ? formatTimeAgo(k.last_used_at) : "ніколи"}</div>
          </div>
          <div>
            ${
              k.is_active
                ? `<button class="btn btn-danger btn-sm" data-revoke-key="${k.id}">Відкликати</button>`
                : `<button class="btn btn-ghost btn-sm" data-delete-key="${k.id}">Видалити</button>`
            }
          </div>
        </div>`
      )
      .join("");

    container.querySelectorAll("[data-revoke-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/v1/projects/${projectId}/keys/${btn.dataset.revokeKey}/revoke`, {
          method: "POST",
        });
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

  /* Issues List */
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
    renderIssuesList(data);
  }

  function renderIssuesList(data) {
    const list = $("issuesList");
    if (!data.items.length) {
      list.innerHTML = '<div class="card"><p class="muted">Помилок за обраними фільтрами не знайдено.</p></div>';
      $("issuesPagination").innerHTML = "";
      return;
    }

    list.innerHTML = data.items
      .map(
        (it) => `
        <div class="issue-row level-${escapeHtml(it.level)} status-${escapeHtml(it.status)}" data-issue-id="${it.id}">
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

    list.querySelectorAll("[data-issue-id]").forEach((row) => {
      row.addEventListener("click", () => openIssueDetail(Number(row.dataset.issueId)));
    });

    const totalPages = Math.max(1, Math.ceil(data.total / data.page_size));
    $("issuesPagination").innerHTML = `
      <span>Усього: ${data.total}</span>
      <div>
        <button class="btn btn-ghost btn-sm" id="pgPrev" ${data.page <= 1 ? "disabled" : ""}>← Попередня</button>
        <span>${data.page} / ${totalPages}</span>
        <button class="btn btn-ghost btn-sm" id="pgNext" ${data.page >= totalPages ? "disabled" : ""}>Наступна →</button>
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

  /* Issue Detail */
  async function openIssueDetail(issueId) {
    const [detail, eventsResp] = await Promise.all([
      api(`/api/v1/issues/${issueId}`),
      api(`/api/v1/issues/${issueId}/events?limit=50`),
    ]);
    state.currentIssueDetail = detail;
    state.currentEventsList = eventsResp.items;
    state.currentEventIdx = 0;
    state.currentEventDetail = detail.latest_event;
    state.showLibFrames = false;

    $("tabIssues").classList.add("hidden");
    $("issueDetailView").classList.remove("hidden");
    renderIssueDetail();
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
        return `<rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="2" fill="${fill}"><title>${b.hour} UTC: ${b.count}</title></rect>`;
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
        ? `<button id="toggleLibFramesBtn" class="btn btn-ghost btn-sm" style="margin-bottom:10px;">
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
        <div>
          <button id="evPrevBtn" class="btn btn-ghost btn-sm" ${state.currentEventIdx >= evCount - 1 ? "disabled" : ""}>← Старіша</button>
          <button id="evNextBtn" class="btn btn-ghost btn-sm" ${state.currentEventIdx <= 0 ? "disabled" : ""}>Новіша →</button>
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
      contextBlocks.push(`<h3>HTTP Request</h3><pre class="json-block">${escapeHtml(JSON.stringify(ev.request, null, 2))}</pre>`);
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
          <span class="badge ${issue.status === "resolved" ? "badge-resolved" : ""}">${escapeHtml(issue.status)}</span>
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
      `## TraceBox Issue #${issue.id}: ${issue.title}`,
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

  /* Users (Admin) */
  async function loadUsers() {
    const users = await api("/api/v1/users");
    $("usersList").innerHTML = users
      .map(
        (u) => `
        <div class="list-item">
          <div><strong>${escapeHtml(u.username)}</strong> <span class="badge">${escapeHtml(u.role)}</span></div>
          <span class="muted">${formatDateTime(u.created_at)}</span>
        </div>`
      )
      .join("");
  }

  /* Event Bindings */
  function bindEvents() {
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

    $("logoutBtn").addEventListener("click", async () => {
      await api("/api/v1/auth/logout", { method: "POST" }).catch(() => {});
      showLogin();
    });

    $("brandHomeLink").addEventListener("click", (e) => {
      e.preventDefault();
      switchTab("issues");
    });

    document.querySelectorAll(".nav-tab").forEach((btn) => {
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

    $("refreshIssuesBtn").addEventListener("click", () => loadIssues());

    $("backToIssuesBtn").addEventListener("click", () => {
      $("issueDetailView").classList.add("hidden");
      $("tabIssues").classList.remove("hidden");
      loadIssues();
    });

    async function setIssueStatus(newStatus) {
      const id = state.currentIssueDetail.issue.id;
      const updated = await api(`/api/v1/issues/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: newStatus }),
      });
      state.currentIssueDetail.issue = updated;
      renderIssueDetail();
      loadProjects();
      showToast(`Статус змінено на: ${newStatus}`);
    }

    $("btnResolveIssue").addEventListener("click", () => setIssueStatus("resolved"));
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
      await loadIssues();
    });

    $("copyAiReportBtn").addEventListener("click", async () => {
      const md = buildAiMarkdownReport();
      try {
        await navigator.clipboard.writeText(md);
        showToast("Markdown-звіт скопійовано в буфер");
      } catch {
        showToast("Не вдалося скопіювати");
      }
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
            retention_days: Number($("projRetention").value) || 30,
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
        await loadProjectKeys(state.selectedProjectId);

        const banner = $("newKeyBanner");
        banner.innerHTML = `
          <strong>Збережіть цей ключ зараз — повторно він не відображатиметься:</strong>
          <code class="secret-code">${escapeHtml(created.raw_key)}</code>
          <button id="copyRawKeyBtn" class="btn btn-primary btn-sm">Скопіювати ключ</button>
        `;
        banner.classList.remove("hidden");
        $("copyRawKeyBtn").addEventListener("click", async () => {
          await navigator.clipboard.writeText(created.raw_key);
          showToast("API-ключ скопійовано");
        });
      } catch (err) {
        showToast(err.message);
      }
    });

    $("changePasswordForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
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
            password: $("newUserPassword").value,
            role: $("newUserRole").value,
          }),
        });
        $("newUsername").value = "";
        $("newUserPassword").value = "";
        await loadUsers();
        showToast("Користувача створено");
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  boot();
})();
