(() => {
  const tg = window.Telegram?.WebApp;

  const state = {
    apiBase: "",
    initData: "",
    profile: null,
    permissions: {
      is_admin: false,
      can_clean: false,
      can_lead: false,
      can_protocol: false,
    },
    roles: [],
    takenRoles: [],
    workplanUrl: "",
    botUsername: "",
    taskFilter: "my",
    selectedTaskRoles: [],
    extendTaskId: null,
    protoMode: "ai",
    latestMeeting: null,
  };

  // --- Helpers ---
  const $ = (id) => document.getElementById(id);
  const esc = (str) =>
    String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function haptic(type = "light") {
    try {
      if (type === "success" || type === "error" || type === "warning") {
        tg?.HapticFeedback?.notificationOccurred(type);
      } else {
        tg?.HapticFeedback?.impactOccurred(type);
      }
    } catch (_) {}
  }

  let toastTimer = null;
  function showToast(msg, variant = "") {
    const el = $("toast");
    el.textContent = msg;
    el.className = "toast" + (variant ? ` ${variant}` : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function openExternal(url) {
    if (!url) return;
    if (tg?.openLink) {
      tg.openLink(url);
    } else {
      window.open(url, "_blank", "noopener");
    }
  }

  function openTelegramLink(url) {
    if (!url) return;
    if (tg?.openTelegramLink) {
      tg.openTelegramLink(url);
    } else {
      window.open(url, "_blank", "noopener");
    }
  }

  function openModal(id) {
    $(id)?.classList.add("open");
  }

  function closeModal(id) {
    $(id)?.classList.remove("open");
  }

  async function resolveApiBase() {
    const params = new URLSearchParams(window.location.search);
    const paramApi = (params.get("api") || "").trim().replace(/\/+$/, "");
    if (paramApi) {
      try {
        localStorage.setItem("proftools_api_base", paramApi);
      } catch (_) {}
      return paramApi;
    }

    // Если открыто напрямую с бэкенда (не github.io), API на том же origin
    if (!window.location.hostname.endsWith("github.io")) {
      return window.location.origin.replace(/\/+$/, "");
    }

    // Пробуем config.json рядом с index.html
    try {
      const resp = await fetch(`./config.json?t=${Date.now()}`, { cache: "no-store" });
      if (resp.ok) {
        const cfg = await resp.json();
        const cfgUrl = (cfg.apiBaseUrl || "").trim().replace(/\/+$/, "");
        if (cfgUrl) return cfgUrl;
      }
    } catch (_) {}

    // Запасной вариант — сохранённый в localStorage
    try {
      const saved = (localStorage.getItem("proftools_api_base") || "").trim().replace(/\/+$/, "");
      if (saved) return saved;
    } catch (_) {}

    return "";
  }

  async function apiRequest(path, options = {}) {
    if (!state.apiBase) {
      throw new Error("Не задан адрес API-сервера. Откройте приложение через кнопку в Telegram-боте.");
    }
    const headers = { ...(options.headers || {}) };
    if (state.initData) {
      headers["X-Telegram-Init-Data"] = state.initData;
    }
    if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }

    const resp = await fetch(`${state.apiBase}${path}`, {
      ...options,
      headers,
    });

    let data = null;
    try {
      data = await resp.json();
    } catch (_) {}

    if (!resp.ok) {
      throw new Error(data?.detail || `Ошибка сервера (HTTP ${resp.status})`);
    }
    return data;
  }

  function showFatal(title, text) {
    $("fatalTitle").textContent = title;
    $("fatalText").textContent = text;
    $("fatalBanner").classList.remove("hidden");
    $("mainContent").classList.add("hidden");
  }

  function hideFatal() {
    $("fatalBanner").classList.add("hidden");
    $("mainContent").classList.remove("hidden");
  }

  // --- UI Visibility by Permissions ---
  function applyPermissions() {
    const p = state.permissions;
    document.querySelectorAll(".admin-only").forEach((el) => el.classList.toggle("hidden", !p.is_admin));
    document.querySelectorAll(".cleaning-only").forEach((el) => el.classList.toggle("hidden", !p.can_clean));
    document.querySelectorAll(".leadership-only").forEach((el) => el.classList.toggle("hidden", !p.can_lead));
    document.querySelectorAll(".protocol-only").forEach((el) => el.classList.toggle("hidden", !p.can_protocol));
  }

  // --- Load Profile & Bootstrap ---
  async function loadMe() {
    const data = await apiRequest("/api/me");
    state.roles = data.roles || [];
    state.takenRoles = data.taken_roles || [];
    state.permissions = data.permissions || state.permissions;
    state.workplanUrl = data.workplan_url || "";
    state.botUsername = data.bot_username || "";

    applyPermissions();

    if (!data.registered) {
      state.profile = null;
      $("userName").textContent = "Новый участник";
      $("userRoleBadge").textContent = "Требуется регистрация";
      $("userAvatar").textContent = "+";
      openProfileModal(false, data.tg_user || {});
      return false;
    }

    state.profile = data.user;
    const fullName = `${state.profile.first_name} ${state.profile.last_name}`.trim();
    $("userName").textContent = fullName;
    $("userRoleBadge").textContent = state.profile.role;
    $("userAvatar").textContent = (state.profile.first_name || "П")[0].toUpperCase();

    if (state.profile.patronymic && !$("roomMemoPatronymic").value) {
      $("roomMemoPatronymic").value = state.profile.patronymic;
    }

    renderProfileDetails();
    return true;
  }

  function renderProfileDetails() {
    const u = state.profile;
    if (!u) return;
    const fio = [u.last_name, u.first_name, u.patronymic].filter(Boolean).join(" ");
    $("profileDetails").innerHTML = `
      <div class="info-line"><span class="info-key">ФИО</span><span class="info-val">${esc(fio)}</span></div>
      <div class="info-line"><span class="info-key">Должность</span><span class="info-val">${esc(u.role)}</span></div>
      <div class="info-line"><span class="info-key">Учебная группа</span><span class="info-val">${esc(u.group_number || "не указана")}</span></div>
      <div class="info-line"><span class="info-key">Telegram</span><span class="info-val">${u.username ? "@" + esc(u.username) : "—"}</span></div>
    `;
  }

  function openProfileModal(isEdit, tgUser = {}) {
    const u = state.profile;
    $("profileModalTitle").textContent = isEdit ? "✏️ Редактировать профиль" : "👋 Регистрация в команде";
    $("profileModalSub").textContent = isEdit
      ? "Обновите данные вашего профиля:"
      : "Заполните профиль для работы в ПРОФ.ИСПО:";
    $("closeProfileModalBtn").classList.toggle("hidden", !isEdit);

    $("regFirstName").value = isEdit && u ? u.first_name : tgUser.first_name || "";
    $("regLastName").value = isEdit && u ? u.last_name : tgUser.last_name || "";
    $("regPatronymic").value = isEdit && u ? u.patronymic || "" : "";
    $("regGroup").value = isEdit && u ? u.group_number || "" : "";

    const select = $("regRoleSelect");
    const currentRole = isEdit && u ? u.role : "";
    const takenSet = new Set(state.takenRoles);
    const available = state.roles.filter((r) => !takenSet.has(r) || r === currentRole);

    if (available.length === 0) {
      select.innerHTML = `<option value="">Все должности заняты</option>`;
      $("submitProfileBtn").disabled = true;
    } else {
      $("submitProfileBtn").disabled = false;
      select.innerHTML = available
        .map((r) => `<option value="${esc(r)}" ${r === currentRole ? "selected" : ""}>${esc(r)}</option>`)
        .join("");
    }
    openModal("profileModal");
  }

  // --- Tasks ---
  async function loadTasks() {
    const container = $("tasksList");
    container.innerHTML = `<div class="empty-state">Загрузка задач…</div>`;
    try {
      const data = await apiRequest(`/api/tasks?filter_type=${encodeURIComponent(state.taskFilter)}`);
      const tasks = data.tasks || [];
      if (!tasks.length) {
        const emptyText =
          state.taskFilter === "completed"
            ? "Пока нет выполненных задач."
            : "🎉 Активных задач нет!";
        container.innerHTML = `<div class="empty-state">${emptyText}</div>`;
        return;
      }

      container.innerHTML = tasks
        .map((t) => {
          const isCompleted = t.badge_type === "completed";
          const isOverdue = t.badge_type === "overdue";
          const adminButtons =
            state.permissions.is_admin && !isCompleted
              ? `<div class="task-actions">
                  <button class="btn btn-sm btn-success" data-complete-task="${t.id}">✅ Выполнено</button>
                  <button class="btn btn-sm btn-secondary" data-extend-task="${t.id}" data-extend-title="${esc(t.title)}" data-extend-dl="${esc(t.deadline_input || "")}">⏳ Продлить</button>
                </div>`
              : "";
          return `
            <div class="task-card ${isOverdue ? "overdue" : ""} ${isCompleted ? "completed" : ""}">
              <div class="task-head">
                <span class="task-id">Задача #${t.id}</span>
                <span class="badge badge-${esc(t.badge_type)}">${esc(t.badge_text)}</span>
              </div>
              <div class="task-title">${esc(t.title)}</div>
              <div class="task-meta">
                <div>👥 Кому: <b>${esc(t.target_roles_display)}</b></div>
                <div>⏰ Дедлайн: <b>${esc(t.formatted_deadline)}</b></div>
                <div>👤 Поставил: ${esc(t.creator_name)}</div>
              </div>
              ${adminButtons}
            </div>
          `;
        })
        .join("");
    } catch (err) {
      container.innerHTML = `<div class="empty-state">⚠️ ${esc(err.message)}</div>`;
    }
  }

  function renderRolesSelectionGrid() {
    const isAll = state.selectedTaskRoles.includes("ALL");
    $("toggleAllRolesBtn").textContent = isAll ? "Снять «ВСЕ»" : "⭐ Выбрать ВСЕ";
    $("rolesGrid").innerHTML = state.roles
      .map((role) => {
        const selected = isAll || state.selectedTaskRoles.includes(role);
        return `<button type="button" class="role-chip ${selected ? "selected" : ""}" data-role-chip="${esc(role)}">${esc(role)}</button>`;
      })
      .join("");
  }

  // --- Meetings & Cleaning ---
  async function loadMeetings() {
    const container = $("meetingsList");
    try {
      const data = await apiRequest("/api/meetings");
      const meetings = data.meetings || [];
      state.latestMeeting = data.latest || null;
      if (!meetings.length) {
        container.innerHTML = `<div class="empty-state">Собрания ещё не назначались.</div>`;
        return;
      }
      container.innerHTML = meetings
        .slice(0, 5)
        .map(
          (m) => `
          <div class="item-row-col">
            <div class="item-title">📅 ${esc(m.meeting_time)} — ${esc(m.meeting_place)}</div>
            <div class="item-sub">${esc(m.agenda)}</div>
            <div class="item-sub">Организатор: ${esc(m.creator_name)}</div>
          </div>
        `
        )
        .join("");
    } catch (err) {
      container.innerHTML = `<div class="empty-state">⚠️ ${esc(err.message)}</div>`;
    }
  }

  async function loadCleaning() {
    const container = $("cleaningList");
    try {
      const data = await apiRequest("/api/cleaning");
      const dates = data.dates || [];
      if (!dates.length) {
        container.innerHTML = `<div class="empty-state">Даты уборки пока не запланированы.</div>`;
        return;
      }
      container.innerHTML = dates
        .map((d) => {
          const delBtn = state.permissions.can_clean
            ? `<button class="btn btn-sm btn-danger" data-del-clean="${d.id}">🗑️</button>`
            : "";
          return `
            <div class="item-row">
              <div>
                <div class="item-title">📅 ${esc(d.cleaning_date)}</div>
                ${d.comment ? `<div class="item-sub">${esc(d.comment)}</div>` : ""}
              </div>
              ${delBtn}
            </div>
          `;
        })
        .join("");
    } catch (err) {
      container.innerHTML = `<div class="empty-state">⚠️ ${esc(err.message)}</div>`;
    }
  }

  // --- Team ---
  async function loadTeam() {
    const container = $("teamList");
    try {
      const data = await apiRequest("/api/team");
      const roster = data.team || [];
      const occupiedCount = roster.filter((r) => r.occupied).length;
      $("teamCountBadge").textContent = `${occupiedCount} / ${roster.length}`;

      container.innerHTML = roster
        .map((item) => {
          if (!item.occupied || !item.user) {
            return `
              <div class="item-row">
                <div>
                  <div class="item-title">${esc(item.role)}</div>
                  <div class="item-sub">Свободная должность</div>
                </div>
              </div>
            `;
          }
          const u = item.user;
          const fio = `${u.first_name} ${u.last_name}`.trim();
          const metaParts = [];
          if (u.group_number) metaParts.push(`Гр. ${u.group_number}`);
          if (u.username) metaParts.push(`@${u.username}`);

          const canRemove =
            state.permissions.is_admin && state.profile && u.user_id !== state.profile.user_id;
          const rmBtn = canRemove
            ? `<button class="btn btn-sm btn-danger" data-remove-user="${u.user_id}" data-remove-name="${esc(fio)}" data-remove-role="${esc(item.role)}">Снять</button>`
            : "";

          return `
            <div class="item-row">
              <div>
                <div class="item-title">${esc(item.role)}</div>
                <div class="item-sub"><b>${esc(fio)}</b>${metaParts.length ? " · " + esc(metaParts.join(" · ")) : ""}</div>
              </div>
              ${rmBtn}
            </div>
          `;
        })
        .join("");
    } catch (err) {
      container.innerHTML = `<div class="empty-state">⚠️ ${esc(err.message)}</div>`;
    }
  }

  // --- Topics (Chairman) ---
  async function loadTopics() {
    if (!state.permissions.is_admin) return;
    try {
      const data = await apiRequest("/api/topics");
      const activeId = String(data.active_topic_id || "").trim();
      const chatId = data.chat_id || "";
      $("boundChatInfo").innerHTML = chatId
        ? `Привязанная группа: <code>${esc(chatId)}</code>`
        : `Группа ещё не привязана (отправьте <code>/set_group</code> в рабочем чате).`;

      const items = [
        { thread_id: "none", title: "💬 Основной чат / без темы", active: activeId === "" },
        ...(data.topics || []).map((t) => ({
          thread_id: String(t.thread_id),
          title: `📌 ${t.title} (ID: ${t.thread_id})`,
          active: activeId === String(t.thread_id),
        })),
      ];

      $("topicsList").innerHTML = items
        .map(
          (t) => `
          <div class="item-row topic-row ${t.active ? "active" : ""}" data-select-topic="${esc(t.thread_id)}">
            <span class="item-title">${esc(t.title)}</span>
            <span>${t.active ? "✅" : "◻️"}</span>
          </div>
        `
        )
        .join("");
    } catch (err) {
      $("topicsList").innerHTML = `<div class="empty-state">⚠️ ${esc(err.message)}</div>`;
    }
  }

  async function refreshAllData() {
    const ok = await loadMe();
    if (!ok) return;
    await Promise.all([loadTasks(), loadMeetings(), loadCleaning(), loadTeam(), loadTopics()]);
  }

  // --- Event Listeners ---
  function bindEvents() {
    // Bottom navigation
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        haptic("light");
        const target = btn.dataset.tab;
        document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === target));
      });
    });

    // Header profile click -> Info tab
    $("headerProfileBtn").addEventListener("click", () => {
      document.querySelector('.nav-item[data-tab="tab-info"]')?.click();
    });

    // Refresh button
    $("refreshBtn").addEventListener("click", async () => {
      haptic("light");
      try {
        await refreshAllData();
        showToast("Данные обновлены", "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("retryInitBtn").addEventListener("click", () => init());

    // Close modals
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });
    $("closeProfileModalBtn").addEventListener("click", () => closeModal("profileModal"));

    document.querySelectorAll(".modal-overlay").forEach((overlay) => {
      overlay.addEventListener("click", (e) => {
        if (e.target === overlay && overlay.id !== "profileModal") {
          overlay.classList.remove("open");
        }
      });
    });

    // Task filters
    $("tasksFilterBar").addEventListener("click", (e) => {
      const btn = e.target.closest(".filter-pill");
      if (!btn) return;
      haptic("light");
      state.taskFilter = btn.dataset.filter;
      document.querySelectorAll(".filter-pill").forEach((p) => p.classList.toggle("active", p === btn));
      loadTasks();
    });

    // Task actions (complete / extend)
    $("tasksList").addEventListener("click", async (e) => {
      const completeBtn = e.target.closest("[data-complete-task]");
      if (completeBtn) {
        const taskId = Number(completeBtn.dataset.completeTask);
        if (!confirm(`Отметить задачу #${taskId} как выполненную?`)) return;
        completeBtn.disabled = true;
        try {
          await apiRequest(`/api/tasks/${taskId}/complete`, { method: "POST" });
          haptic("success");
          showToast("Задача выполнена!", "success");
          await loadTasks();
        } catch (err) {
          haptic("error");
          showToast(err.message, "error");
          completeBtn.disabled = false;
        }
        return;
      }

      const extendBtn = e.target.closest("[data-extend-task]");
      if (extendBtn) {
        state.extendTaskId = Number(extendBtn.dataset.extendTask);
        $("extendTaskTitle").textContent = `Задача #${state.extendTaskId}: ${extendBtn.dataset.extendTitle}`;
        $("extendDeadlineInput").value = extendBtn.dataset.extendDl || "";
        openModal("extendModal");
      }
    });

    // Open create task modal
    $("openCreateTaskBtn").addEventListener("click", () => {
      state.selectedTaskRoles = [];
      $("taskTitleInput").value = "";
      const tomorrow = new Date(Date.now() + 24 * 3600 * 1000);
      tomorrow.setMinutes(0, 0, 0);
      const localIso = new Date(tomorrow.getTime() - tomorrow.getTimezoneOffset() * 60000)
        .toISOString()
        .slice(0, 16);
      $("taskDeadlineInput").value = localIso;
      renderRolesSelectionGrid();
      openModal("createTaskModal");
    });

    $("toggleAllRolesBtn").addEventListener("click", () => {
      haptic("light");
      if (state.selectedTaskRoles.includes("ALL")) {
        state.selectedTaskRoles = [];
      } else {
        state.selectedTaskRoles = ["ALL"];
      }
      renderRolesSelectionGrid();
    });

    $("rolesGrid").addEventListener("click", (e) => {
      const chip = e.target.closest("[data-role-chip]");
      if (!chip) return;
      haptic("light");
      const role = chip.dataset.roleChip;
      if (state.selectedTaskRoles.includes("ALL")) {
        state.selectedTaskRoles = [];
      }
      if (state.selectedTaskRoles.includes(role)) {
        state.selectedTaskRoles = state.selectedTaskRoles.filter((r) => r !== role);
      } else {
        state.selectedTaskRoles.push(role);
      }
      renderRolesSelectionGrid();
    });

    // Submit create task
    $("createTaskForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.selectedTaskRoles.length) {
        showToast("Выберите хотя бы одну должность или «ВСЕ»", "error");
        return;
      }
      const btn = $("submitTaskBtn");
      btn.disabled = true;
      try {
        await apiRequest("/api/tasks", {
          method: "POST",
          body: JSON.stringify({
            title: $("taskTitleInput").value.trim(),
            target_roles: state.selectedTaskRoles,
            deadline: $("taskDeadlineInput").value,
          }),
        });
        haptic("success");
        closeModal("createTaskModal");
        showToast("Задача опубликована!", "success");
        await loadTasks();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    // Submit extend task
    $("extendTaskForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("confirmExtendBtn");
      btn.disabled = true;
      try {
        await apiRequest(`/api/tasks/${state.extendTaskId}/extend`, {
          method: "POST",
          body: JSON.stringify({ new_deadline: $("extendDeadlineInput").value }),
        });
        haptic("success");
        closeModal("extendModal");
        showToast("Дедлайн продлён!", "success");
        await loadTasks();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    // Docs mode switch (Memo vs Protocol)
    $("docsModeSwitch").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-doc-panel]");
      if (!btn) return;
      haptic("light");
      const panel = btn.dataset.docPanel;
      document.querySelectorAll("#docsModeSwitch .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      $("doc-panel-memo").classList.toggle("hidden", panel !== "memo");
      $("doc-panel-protocol").classList.toggle("hidden", panel !== "protocol");
    });

    // Memo type switch (Room vs Empty)
    $("memoTypeSwitch").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-memo-type]");
      if (!btn) return;
      haptic("light");
      const t = btn.dataset.memoType;
      document.querySelectorAll("#memoTypeSwitch .sub-tab").forEach((b) => b.classList.toggle("active", b === btn));
      $("roomMemoForm").classList.toggle("hidden", t !== "room");
      $("emptyMemoForm").classList.toggle("hidden", t !== "empty");
      $("memoResultBox").classList.add("hidden");
    });

    // Quick address chips
    document.querySelectorAll("[data-addr]").forEach((btn) => {
      btn.addEventListener("click", () => {
        haptic("light");
        $("roomMemoAddress").value = btn.dataset.addr;
      });
    });

    // Submit Room Memo
    $("roomMemoForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitRoomMemoBtn");
      btn.disabled = true;
      btn.textContent = "⏳ Формирую документ…";
      try {
        const res = await apiRequest("/api/memos/room", {
          method: "POST",
          body: JSON.stringify({
            title: $("roomMemoTitle").value.trim(),
            room: $("roomMemoRoom").value.trim(),
            address: $("roomMemoAddress").value.trim(),
            target_date: $("roomMemoDate").value.trim(),
            time_range: $("roomMemoTime").value.trim(),
            patronymic: $("roomMemoPatronymic").value.trim(),
            purpose: $("roomMemoPurpose").value.trim(),
          }),
        });
        haptic("success");
        showDocResult($("memoResultBox"), res, "Служебная записка готова и отправлена в чат!");
        showToast("Служебная записка создана!", "success");
        await loadMe();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "📄 Сформировать и отправить";
      }
    });

    // Submit Empty Memo
    $("emptyMemoForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitEmptyMemoBtn");
      btn.disabled = true;
      btn.textContent = "⏳ Формирую документ…";
      try {
        const res = await apiRequest("/api/memos/empty", {
          method: "POST",
          body: JSON.stringify({
            purpose: $("emptyMemoPurpose").value.trim(),
            target_date: $("emptyMemoDate").value.trim(),
            body_text: $("emptyMemoBody").value.trim(),
          }),
        });
        haptic("success");
        showDocResult($("memoResultBox"), res, "Служебная записка готова и отправлена в чат!");
        showToast("Служебная записка создана!", "success");
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "📄 Сформировать и отправить";
      }
    });

    // Protocol mode switch & Pull latest agenda
    $("protoModeSwitch").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-proto-mode]");
      if (!btn) return;
      haptic("light");
      state.protoMode = btn.dataset.protoMode;
      document.querySelectorAll("#protoModeSwitch .sub-tab").forEach((b) => b.classList.toggle("active", b === btn));
      $("protoTranscriptBlock").classList.toggle("hidden", state.protoMode !== "transcript");
    });

    $("pullLatestAgendaBtn").addEventListener("click", () => {
      haptic("light");
      if (!state.latestMeeting) {
        showToast("В базе пока нет сохранённых собраний", "error");
        return;
      }
      $("protoAgenda").value = state.latestMeeting.agenda || "";
      $("protoTime").value = state.latestMeeting.meeting_time || "";
      $("protoPlace").value = state.latestMeeting.meeting_place || "";
      showToast("Повестка подтянута!", "success");
    });

    $("protocolForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitProtoBtn");
      btn.disabled = true;
      btn.textContent = "⏳ Генерирую протокол… (до 1–2 мин)";
      try {
        const fd = new FormData();
        fd.append("agenda", $("protoAgenda").value.trim());
        fd.append("mode", state.protoMode);
        fd.append("meeting_time", $("protoTime").value.trim());
        fd.append("meeting_place", $("protoPlace").value.trim());
        fd.append("protocol_number", $("protoNumber").value.trim() || "___");
        fd.append("transcript_text", $("protoTranscriptText").value.trim());
        const fileInput = $("protoFile");
        if (fileInput.files && fileInput.files[0]) {
          fd.append("file", fileInput.files[0]);
        }
        const res = await apiRequest("/api/protocols/generate", {
          method: "POST",
          body: fd,
        });
        haptic("success");
        showDocResult($("protoResultBox"), res, "Протокол готов и отправлен в чат!");
        showToast("Протокол сформирован!", "success");
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "📑 Сформировать протокол";
      }
    });

    // Meetings modal
    $("openMeetingModalBtn").addEventListener("click", () => openModal("meetingModal"));
    $("meetingForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitMeetingBtn");
      btn.disabled = true;
      try {
        await apiRequest("/api/meetings", {
          method: "POST",
          body: JSON.stringify({
            meeting_time: $("meetingTimeInput").value.trim(),
            meeting_place: $("meetingPlaceInput").value.trim(),
            agenda: $("meetingAgendaInput").value.trim(),
          }),
        });
        haptic("success");
        closeModal("meetingModal");
        $("meetingForm").reset();
        showToast("Собрание опубликовано!", "success");
        await loadMeetings();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    // Cleaning modal & delete
    $("openCleaningModalBtn").addEventListener("click", () => openModal("cleaningModal"));
    $("cleaningForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitCleaningBtn");
      btn.disabled = true;
      try {
        await apiRequest("/api/cleaning", {
          method: "POST",
          body: JSON.stringify({
            cleaning_date: $("newCleaningDateInput").value.trim(),
            comment: $("newCleaningCommentInput").value.trim(),
          }),
        });
        haptic("success");
        closeModal("cleaningModal");
        $("cleaningForm").reset();
        showToast("Дата уборки добавлена!", "success");
        await loadCleaning();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    $("cleaningList").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-del-clean]");
      if (!btn) return;
      if (!confirm("Удалить эту дату из графика уборки?")) return;
      const cid = Number(btn.dataset.delClean);
      try {
        await apiRequest(`/api/cleaning/${cid}`, { method: "DELETE" });
        haptic("success");
        showToast("Дата удалена", "success");
        await loadCleaning();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      }
    });

    // Team remove member
    $("teamList").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-remove-user]");
      if (!btn) return;
      const uid = Number(btn.dataset.removeUser);
      const name = btn.dataset.removeName;
      const role = btn.dataset.removeRole;
      if (!confirm(`Снять ${name} с должности «${role}»? Профиль участника будет сброшен.`)) return;
      try {
        await apiRequest("/api/team/remove", {
          method: "POST",
          body: JSON.stringify({ target_user_id: uid }),
        });
        haptic("success");
        showToast("Сотрудник снят с должности", "success");
        await Promise.all([loadTeam(), loadMe()]);
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      }
    });

    // Topics select
    $("topicsList").addEventListener("click", async (e) => {
      const row = e.target.closest("[data-select-topic]");
      if (!row) return;
      const tid = row.dataset.selectTopic;
      try {
        await apiRequest("/api/topics/active", {
          method: "POST",
          body: JSON.stringify({ thread_id: tid }),
        });
        haptic("success");
        showToast("Активная тема обновлена!", "success");
        await loadTopics();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      }
    });

    // Profile edit & submit
    $("editProfileBtn").addEventListener("click", () => openProfileModal(true));
    $("profileForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitProfileBtn");
      btn.disabled = true;
      try {
        await apiRequest("/api/register", {
          method: "POST",
          body: JSON.stringify({
            first_name: $("regFirstName").value.trim(),
            last_name: $("regLastName").value.trim(),
            patronymic: $("regPatronymic").value.trim(),
            group_number: $("regGroup").value.trim(),
            role: $("regRoleSelect").value,
          }),
        });
        haptic("success");
        closeModal("profileModal");
        showToast("Профиль сохранён!", "success");
        await refreshAllData();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    // Workplan & Add to group links
    $("openWorkplanBtn").addEventListener("click", () => openExternal(state.workplanUrl));
    $("addToGroupBtn").addEventListener("click", () => {
      if (!state.botUsername) {
        showToast("Не удалось определить имя бота", "error");
        return;
      }
      openTelegramLink(`https://t.me/${state.botUsername}?startgroup=true`);
    });
  }

  function showDocResult(box, res, title) {
    const dlUrl = res.download_token ? `${state.apiBase}/api/files/${encodeURIComponent(res.download_token)}` : "";
    const driveBtn = res.file_url
      ? `<button type="button" class="btn btn-sm btn-primary" data-ext-url="${esc(res.file_url)}">🔗 Google Диск</button>`
      : "";
    const dlBtn = dlUrl
      ? `<button type="button" class="btn btn-sm btn-secondary" data-ext-url="${esc(dlUrl)}">⬇️ Скачать .docx</button>`
      : "";
    const numLine = res.memo_number != null ? `<div>№ документа: <b>${esc(res.memo_number)}</b></div>` : "";
    const warn =
      res.google_error || res.drive_error || res.ai_error
        ? `<div class="hint-text">⚠️ ${esc(res.google_error || res.drive_error || res.ai_error)}</div>`
        : "";

    box.innerHTML = `
      <div><b>✅ ${esc(title)}</b></div>
      <div>Файл: <code>${esc(res.filename)}</code></div>
      ${numLine}
      ${warn}
      <div class="result-actions">${driveBtn}${dlBtn}</div>
    `;
    box.classList.remove("hidden");
    box.querySelectorAll("[data-ext-url]").forEach((b) => {
      b.addEventListener("click", () => openExternal(b.dataset.extUrl));
    });
  }

  // --- Init ---
  async function init() {
    if (tg) {
      tg.ready();
      tg.expand();
      state.initData = tg.initData || "";
    }

    state.apiBase = await resolveApiBase();
    if (!state.apiBase) {
      showFatal(
        "Сервер API не настроен",
        "Откройте мини-приложение через кнопку в Telegram-боте, чтобы автоматически подключиться к серверу."
      );
      return;
    }

    if (!state.initData) {
      showFatal(
        "Откройте через Telegram",
        "Это мини-приложение работает внутри Telegram-бота. Нажмите кнопку «📱 Открыть приложение» в чате с ботом."
      );
      return;
    }

    try {
      hideFatal();
      await refreshAllData();
    } catch (err) {
      showFatal("Не удалось подключиться к серверу", err.message);
    }
  }

  bindEvents();
  init();
})();
