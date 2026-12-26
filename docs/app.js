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
    selectedTaskReminders: [120, 72, 24],
    extendTaskId: null,
    selectedExtendReminders: [120, 72, 24],
    protoMode: "manual",
    protoMembers: [],
    protoPresentIds: [],
    protoItems: [],
    agendaOnlyItems: [{ title: "", speaker: "" }],
    transcriptAgendaItems: [],
    lastProtoPreview: null,
    lastMemoPreview: null,
    latestMeeting: null,
    calYear: new Date().getFullYear(),
    calMonth: new Date().getMonth() + 1,
    calToday: "",
    calSelectedDate: "",
    calView: "day",
    calEvents: [],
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
    const method = (options.method || "GET").toUpperCase();
    const isGet = method === "GET";
    const isLongAi =
      path.startsWith("/api/protocols/from-transcript") ||
      path.startsWith("/api/protocols/from-agenda");
    const timeoutMs = options.timeoutMs || (isLongAi ? 150000 : 15000);
    const maxRetries = isGet ? 2 : 0;
    const retryDelays = [600, 1500];

    const headers = { ...(options.headers || {}) };
    if (state.initData) {
      headers["X-Telegram-Init-Data"] = state.initData;
    }
    if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }

    const fetchOpts = { ...options };
    delete fetchOpts.timeoutMs;

    for (let attempt = 0; attempt <= maxRetries; attempt++) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      let resp = null;
      try {
        resp = await fetch(`${state.apiBase}${path}`, {
          ...fetchOpts,
          headers,
          signal: controller.signal,
        });
      } catch (fetchErr) {
        clearTimeout(timer);
        const isAbort = fetchErr?.name === "AbortError";
        const isNet = isAbort || fetchErr instanceof TypeError;
        if (isNet && attempt < maxRetries) {
          await new Promise((r) => setTimeout(r, retryDelays[attempt] || 1000));
          continue;
        }
        const msg = isAbort
          ? "Превышено время ожидания ответа от сервера."
          : "Не удалось установить соединение с сервером API.";
        const err = new Error(fetchErr?.message ? `${msg} (${fetchErr.message})` : msg);
        err.isNetworkError = true;
        err.cause = fetchErr;
        throw err;
      } finally {
        clearTimeout(timer);
      }

      let data = null;
      try {
        data = await resp.json();
      } catch (_) {}

      if (!resp.ok) {
        throw new Error(data?.detail || `Ошибка сервера (HTTP ${resp.status})`);
      }
      return data;
    }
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

  const REMINDER_PRESETS = [
    { hours: 168, label: "За 7 дней" },
    { hours: 120, label: "За 5 дней" },
    { hours: 72, label: "За 3 дня" },
    { hours: 48, label: "За 2 дня" },
    { hours: 24, label: "За 1 день" },
    { hours: 12, label: "За 12 часов" },
    { hours: 3, label: "За 3 часа" },
    { hours: 1, label: "За 1 час" },
  ];

  function checkAutoUpdate(serverVersion) {
    const sv = String(serverVersion || "").trim();
    const lv = String(window.APP_UI_VERSION || "").trim();
    if (!sv || !lv) return false;
    const svNum = parseInt(sv, 10);
    const lvNum = parseInt(lv, 10);
    const shouldUpdate = !isNaN(svNum) && !isNaN(lvNum) ? svNum > lvNum : sv !== lv;
    if (!shouldUpdate) return false;
    try {
      const key = "proftools_auto_reloaded_v";
      if (sessionStorage.getItem(key) === sv) return false;
      sessionStorage.setItem(key, sv);
    } catch (_) {}
    const url = new URL(window.location.href);
    url.searchParams.set("v", sv);
    url.searchParams.set("_t", String(Date.now()));
    window.location.replace(url.toString());
    return true;
  }

  // --- Load Profile & Bootstrap ---
  async function loadMe() {
    const data = await apiRequest("/api/me");
    if (checkAutoUpdate(data.ui_version)) {
      return false;
    }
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
      <div class="info-line"><span class="info-key">Дата рождения</span><span class="info-val">${esc(u.birth_date || "не указана")}</span></div>
      <div class="info-line"><span class="info-key">Телефон</span><span class="info-val">${esc(u.phone || "не указан")}</span></div>
      <div class="info-line"><span class="info-key">Telegram</span><span class="info-val">${u.username ? "@" + esc(u.username) : "—"}</span></div>
    `;
  }

  function openProfileModal(isEdit, tgUser = {}) {
    const u = state.profile;
    $("profileModalTitle").textContent = isEdit ? "Редактировать профиль" : "Регистрация в команде";
    $("profileModalSub").textContent = isEdit
      ? "Обновите данные вашего профиля:"
      : "Заполните профиль для работы в ПРОФ.ИСПО:";
    $("closeProfileModalBtn").classList.toggle("hidden", !isEdit);

    $("regFirstName").value = isEdit && u ? u.first_name : tgUser.first_name || "";
    $("regLastName").value = isEdit && u ? u.last_name : tgUser.last_name || "";
    $("regPatronymic").value = isEdit && u ? u.patronymic || "" : "";
    $("regGroup").value = isEdit && u ? u.group_number || "" : "";
    $("regBirthDate").value = isEdit && u ? u.birth_date || "" : "";
    $("regPhone").value = isEdit && u ? u.phone || "" : "";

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
            : "Активных задач нет.";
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
                  <button class="btn btn-sm btn-success" data-complete-task="${t.id}">Выполнено</button>
                  <button class="btn btn-sm btn-secondary" data-extend-task="${t.id}" data-extend-title="${esc(t.title)}" data-extend-dl="${esc(t.deadline_input || "")}" data-extend-rem="${esc(JSON.stringify(t.reminder_hours || [120, 72, 24]))}">Продлить</button>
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
                <div>Кому: <b>${esc(t.target_roles_display)}</b></div>
                <div>Дедлайн: <b>${esc(t.formatted_deadline)}</b></div>
                ${t.reminders_display ? `<div>Напоминания: <b>${esc(t.reminders_display)}</b></div>` : ""}
                <div>Поставил: ${esc(t.creator_name)}</div>
              </div>
              ${adminButtons}
            </div>
          `;
        })
        .join("");
    } catch (err) {
      container.innerHTML = `<div class="empty-state">Ошибка: ${esc(err.message)}</div>`;
    }
  }

  function renderRolesSelectionGrid() {
    const isAll = state.selectedTaskRoles.includes("ALL");
    $("toggleAllRolesBtn").textContent = isAll ? "Снять «ВСЕ»" : "Выбрать ВСЕ";
    $("rolesGrid").innerHTML = state.roles
      .map((role) => {
        const selected = isAll || state.selectedTaskRoles.includes(role);
        return `<button type="button" class="role-chip ${selected ? "selected" : ""}" data-role-chip="${esc(role)}">${esc(role)}</button>`;
      })
      .join("");
  }

  function renderRemindersGrid(containerId, selectedArr, kind) {
    const container = $(containerId);
    if (!container) return;
    const noneSelected = selectedArr.length === 0;
    const chips = REMINDER_PRESETS.map((p) => {
      const sel = selectedArr.includes(p.hours);
      return `<button type="button" class="role-chip ${sel ? "selected" : ""}" data-rem-kind="${kind}" data-rem-hours="${p.hours}">${esc(p.label)}</button>`;
    });
    chips.push(
      `<button type="button" class="role-chip ${noneSelected ? "selected" : ""}" data-rem-kind="${kind}" data-rem-hours="0">Без напоминаний</button>`
    );
    container.innerHTML = chips.join("");
  }

  // --- Calendar (Unified Events, Meetings, Room Bookings, Cleaning) ---
  const MONTHS_NOM = [
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
  ];

  function toIsoDateLocal(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function formatIsoToRu(iso) {
    if (!iso || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso || "";
    const [y, m, d] = iso.split("-");
    return `${d}.${m}.${y}`;
  }

  function initCalendarDefaults() {
    const now = new Date();
    state.calYear = now.getFullYear();
    state.calMonth = now.getMonth() + 1;
    state.calToday = toIsoDateLocal(now);
    if (!state.calSelectedDate) {
      state.calSelectedDate = state.calToday;
    }
    if ($("roomMemoDate") && !$("roomMemoDate").value) {
      $("roomMemoDate").value = state.calToday;
    }
  }

  async function loadCalendar() {
    const grid = $("calendarGrid");
    const list = $("calendarEventsList");
    if (!grid || !list) return;

    $("calMonthTitle").textContent = `${MONTHS_NOM[state.calMonth - 1]} ${state.calYear}`;
    try {
      const data = await apiRequest(`/api/calendar?year=${state.calYear}&month=${state.calMonth}`);
      state.calEvents = data.events || [];
      if (data.today) state.calToday = data.today;
      if (!state.calSelectedDate) state.calSelectedDate = state.calToday;
      renderCalendarGrid();
      renderCalendarEventsList();
    } catch (err) {
      list.innerHTML = `<div class="empty-state">Ошибка: ${esc(err.message)}</div>`;
    }
  }

  function renderCalendarGrid() {
    const grid = $("calendarGrid");
    if (!grid) return;

    const byDate = {};
    for (const ev of state.calEvents) {
      if (!byDate[ev.date]) byDate[ev.date] = [];
      byDate[ev.date].push(ev);
    }

    const firstDay = new Date(state.calYear, state.calMonth - 1, 1);
    const daysInMonth = new Date(state.calYear, state.calMonth, 0).getDate();
    // Понедельник = 0 ... Воскресенье = 6
    const startOffset = (firstDay.getDay() + 6) % 7;

    const cells = [];
    for (let i = 0; i < startOffset; i++) {
      cells.push(`<div class="cal-cell empty"></div>`);
    }

    for (let day = 1; day <= daysInMonth; day++) {
      const iso = `${state.calYear}-${String(state.calMonth).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
      const dayEvents = byDate[iso] || [];
      const types = [...new Set(dayEvents.map((e) => e.type))].slice(0, 4);
      const isToday = iso === state.calToday;
      const isSel = iso === state.calSelectedDate;
      const cls = [
        "cal-cell",
        isToday ? "today" : "",
        isSel ? "selected" : "",
        dayEvents.length ? "has-events" : "",
      ].filter(Boolean).join(" ");

      const dotsHtml = types.map((t) => `<span class="cal-dot dot-${esc(t)}"></span>`).join("");
      cells.push(`
        <button type="button" class="${cls}" data-cal-date="${iso}">
          <span class="cal-day-num">${day}</span>
          <span class="cal-dots">${dotsHtml}</span>
        </button>
      `);
    }

    grid.innerHTML = cells.join("");

    // Обновляем подписи вкладок «Выбранный день» / «Весь месяц»
    const selShort = state.calSelectedDate ? formatIsoToRu(state.calSelectedDate).slice(0, 5) : "день";
    const dayCount = (byDate[state.calSelectedDate] || []).length;
    $("calDayTabBtn").textContent = `День ${selShort} (${dayCount})`;
    $("calMonthTabBtn").textContent = `Весь месяц (${state.calEvents.length})`;
  }

  function renderCalendarEventsList() {
    const list = $("calendarEventsList");
    if (!list) return;

    const shown =
      state.calView === "month"
        ? state.calEvents
        : state.calEvents.filter((e) => e.date === state.calSelectedDate);

    if (!shown.length) {
      const msg =
        state.calView === "month"
          ? `В месяце ${MONTHS_NOM[state.calMonth - 1].toLowerCase()} ${state.calYear} событий пока нет.`
          : `На ${formatIsoToRu(state.calSelectedDate)} событий нет.`;
      list.innerHTML = `<div class="empty-state">${esc(msg)}</div>`;
      return;
    }

    list.innerHTML = shown
      .map((ev) => {
        const delBtn = ev.can_delete
          ? `<button type="button" class="btn btn-sm btn-danger" data-del-cal-source="${esc(ev.source)}" data-del-cal-id="${ev.source_id}">Удалить</button>`
          : "";
        const dateTimeStr = [formatIsoToRu(ev.date), ev.time].filter(Boolean).join(" · ");
        return `
          <div class="cal-event-card ev-${esc(ev.type)}">
            <div class="cal-event-head">
              <span class="cal-type-badge">${esc(ev.type_label)}</span>
              <span class="cal-event-date-tag">${esc(dateTimeStr)}</span>
            </div>
            <div class="item-title">${esc(ev.title)}</div>
            ${ev.location ? `<div class="item-sub">Место / кабинет: <b>${esc(ev.location)}</b></div>` : ""}
            ${ev.description ? `<div class="item-sub">${esc(ev.description)}</div>` : ""}
            <div class="card-header-row">
              <span class="item-sub">${ev.creator_name ? esc(ev.creator_name) : ""}</span>
              ${delBtn}
            </div>
          </div>
        `;
      })
      .join("");
  }

  async function loadLatestMeetingOnly() {
    try {
      const data = await apiRequest("/api/meetings");
      state.latestMeeting = data.latest || null;
    } catch (_) {}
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
          const fio = [u.last_name, u.first_name, u.patronymic].filter(Boolean).join(" ");
          const detailsLines = [];
          const grpBd = [];
          if (u.group_number) grpBd.push(`Гр. ${esc(u.group_number)}`);
          if (u.birth_date) grpBd.push(`Д.р. ${esc(u.birth_date)}`);
          if (grpBd.length) detailsLines.push(grpBd.join(" · "));

          const contactParts = [];
          if (u.phone) {
            const cleanTel = u.phone.replace(/[^\d+]/g, "");
            contactParts.push(`<a href="tel:${esc(cleanTel)}" style="color:inherit;text-decoration:none;">${esc(u.phone)}</a>`);
          }
          if (u.username) contactParts.push(`@${esc(u.username)}`);
          if (contactParts.length) detailsLines.push(contactParts.join(" · "));

          const canRemove =
            state.permissions.is_admin && state.profile && u.user_id !== state.profile.user_id;
          const rmBtn = canRemove
            ? `<button class="btn btn-sm btn-danger" data-remove-user="${u.user_id}" data-remove-name="${esc(fio)}" data-remove-role="${esc(item.role)}">Снять</button>`
            : "";

          return `
            <div class="item-row">
              <div>
                <div class="item-title">${esc(item.role)}</div>
                <div class="item-sub"><b>${esc(fio)}</b></div>
                ${detailsLines.map((l) => `<div class="item-sub">${l}</div>`).join("")}
              </div>
              ${rmBtn}
            </div>
          `;
        })
        .join("");
    } catch (err) {
      container.innerHTML = `<div class="empty-state">Ошибка: ${esc(err.message)}</div>`;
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
        { thread_id: "none", title: "Основной чат / без темы", active: activeId === "" },
        ...(data.topics || []).map((t) => ({
          thread_id: String(t.thread_id),
          title: `${t.title} (ID: ${t.thread_id})`,
          active: activeId === String(t.thread_id),
        })),
      ];

      $("topicsList").innerHTML = items
        .map(
          (t) => `
          <div class="item-row topic-row ${t.active ? "active" : ""}" data-select-topic="${esc(t.thread_id)}">
            <span class="item-title">${esc(t.title)}</span>
            <span class="topic-dot"></span>
          </div>
        `
        )
        .join("");
    } catch (err) {
      $("topicsList").innerHTML = `<div class="empty-state">Ошибка: ${esc(err.message)}</div>`;
    }
  }

  // --- Protocol Builder (Manual & AI Transcript) ---
  function createEmptyProtoItem(agendaTitle = "") {
    const defFor = Math.max(1, state.protoPresentIds.length || state.protoMembers.length || 1);
    return {
      agenda_title: agendaTitle,
      speaker: "",
      body: "",
      vote: {
        enabled: false,
        question: "",
        votes_for: defFor,
        votes_against: 0,
        votes_abstained: 0,
      },
    };
  }

  async function loadProtocolContext() {
    if (!state.permissions.can_protocol) return;
    try {
      const data = await apiRequest("/api/protocols/context");
      state.protoMembers = data.members || [];
      if (data.latest_meeting) {
        state.latestMeeting = data.latest_meeting;
      }
      if (!$("protoDate").value && data.today) {
        $("protoDate").value = data.today;
      }
      if (!state.protoPresentIds.length && state.protoMembers.length) {
        state.protoPresentIds = state.protoMembers.map((m) => m.user_id);
      }
      if (!state.protoItems.length) {
        state.protoItems = [createEmptyProtoItem("")];
      }
      renderProtoAttendees();
      syncClosingVoteCount();
      renderProtoItems();
      renderSimpleAgendaList("protoAgendaOnlyList", state.agendaOnlyItems, "agendaOnly");
      renderSimpleAgendaList("protoTranscriptAgendaList", state.transcriptAgendaItems, "transcriptAgenda");
    } catch (err) {
      console.warn("Protocol context error:", err);
    }
  }

  function renderSimpleAgendaList(containerId, itemsArr, listKey) {
    const container = $(containerId);
    if (!container) return;
    if (!itemsArr.length) {
      container.innerHTML = `<div class="hint-text">Пункты не добавлены — ИИ выделит повестку из расшифровки сам.</div>`;
      return;
    }
    const speakerOptions = state.protoMembers
      .map((m) => `<option value="${esc(m.last_first)}">${esc(m.last_first)} (${esc(m.role)})</option>`)
      .join("");

    container.innerHTML = itemsArr
      .map(
        (item, idx) => `
        <div class="agenda-mini-row" data-slist="${listKey}" data-sidx="${idx}">
          <div class="agenda-mini-top">
            <span class="agenda-mini-num">${idx + 1}.</span>
            <input type="text" class="form-input" data-sinput="${listKey}" value="${esc(item.title || "")}" placeholder="Пункт повестки…">
            <button type="button" class="btn btn-sm btn-danger" data-sdel="${listKey}" data-sidx="${idx}">✕</button>
          </div>
          <select class="form-input" data-sspeaker="${listKey}">
            <option value="">— Выступающий (авто по должности / ИИ) —</option>
            ${speakerOptions}
          </select>
        </div>
      `
      )
      .join("");

    itemsArr.forEach((item, idx) => {
      const sel = container.querySelector(`[data-slist="${listKey}"][data-sidx="${idx}"] select[data-sspeaker="${listKey}"]`);
      if (sel && item.speaker) {
        sel.value = item.speaker;
      }
    });
  }

  function formatSimpleAgendaForAi(itemsArr) {
    const valid = itemsArr.filter((it) => (it.title || "").trim().length > 0);
    return valid
      .map((it, i) => {
        const title = it.title.trim();
        const sp = (it.speaker || "").trim();
        if (sp) {
          const member = state.protoMembers.find((m) => m.last_first === sp);
          const rolePart = member ? ` (${member.role})` : "";
          return `${i + 1}. ${title} [Выступающий: ${sp}${rolePart}]`;
        }
        return `${i + 1}. ${title}`;
      })
      .join("\n");
  }

  // --- Document Preview Renderers ---
  const MONTHS_RU = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
  ];

  function pluralizeVotes(n) {
    const num = Math.max(0, Number(n) || 0);
    if (num === 0) return "нет голосов";
    const r100 = num % 100;
    const r10 = num % 10;
    if (r100 >= 11 && r100 <= 14) return `${num} голосов`;
    if (r10 === 1) return `${num} голос`;
    if (r10 >= 2 && r10 <= 4) return `${num} голоса`;
    return `${num} голосов`;
  }

  function formatVoteLineJs(vFor, vAg, vAb) {
    const f = Math.max(0, Number(vFor) || 0);
    const a = Math.max(0, Number(vAg) || 0);
    const ab = Math.max(0, Number(vAb) || 0);
    let dec = "Решение не принято.";
    if (f > 0 && a === 0 && ab === 0) dec = "Решение принято единогласно.";
    else if (f > a) dec = "Решение принято большинством голосов.";
    return `«за» — ${pluralizeVotes(f)}; «против» — ${pluralizeVotes(a)}; «воздержались» — ${pluralizeVotes(ab)}. ${dec}`;
  }

  function openProtocolPreview(payload) {
    const num = (payload.protocol_number || "").trim() || "___";
    const dStr = payload.meeting_date || $("protoDate").value || "";
    const dt = dStr ? new Date(dStr + "T12:00:00") : new Date();
    const validDt = isNaN(dt.getTime()) ? new Date() : dt;
    const dateLine = `№${num} от ${validDt.getDate()} ${MONTHS_RU[validDt.getMonth()]} ${validDt.getFullYear()} г.`;

    const chairman = state.protoMembers.find((m) => m.role === "Председатель ПРОФ.ИСПО" || m.role === "Председатель");
    const secretary = state.protoMembers.find((m) => m.role === "Секретарь ПРОФ.ИСПО" || m.role === "Секретарь");
    const chairShort = chairman ? chairman.initials_surname : "О.А. Соколенко";
    const chairSpaced = chairman
      ? `${(chairman.first_name || "О")[0]}. ${chairman.patronymic ? chairman.patronymic[0] + ". " : ""}${chairman.last_name}`
      : "О. А. Соколенко";
    const chairLF = chairman ? chairman.last_first : "Соколенко Олег";
    const secShort = secretary ? secretary.initials_surname : "Л.В. Петлеван";

    const presentMembers = state.protoMembers.filter((m) => state.protoPresentIds.includes(m.user_id));
    const extras = getProtoExtraAttendeesList();
    const attendeesAll = [...presentMembers.map((m) => m.initials_surname), ...extras];
    const attendeesStr = attendeesAll.length ? attendeesAll.join(", ") : "члены профбюро ПРОФ.ИСПО";

    const items = payload.items || [];
    const agendaHtml = items
      .map((it, idx) => `<div class="doc-p-left">${idx + 1}. ${esc((it.agenda_title || "").replace(/^\d+[\.\)]\s*/, "") || `Вопрос ${idx + 1}.`)}</div>`)
      .join("");

    const heardHtml = items
      .map((it, idx) => {
        const bodyLines = (it.body || "").split("\n").map((s) => s.trim()).filter(Boolean);
        const bodyHtml = bodyLines.length
          ? bodyLines.map((ln) => `<div class="doc-p">${esc(ln)}</div>`).join("")
          : `<div class="doc-p">Вопрос рассмотрен, информация принята к сведению.</div>`;
        let voteHtml = "";
        if (it.vote && it.vote.enabled !== false) {
          const q = (it.vote.question || "").trim();
          if (q) voteHtml += `<div class="doc-p">${esc(q)}</div>`;
          voteHtml += `<div class="doc-p"><span class="doc-vote-label">Результаты голосования: </span>${esc(formatVoteLineJs(it.vote.votes_for, it.vote.votes_against, it.vote.votes_abstained))}</div>`;
        }
        return `<div class="doc-section-head">${idx + 1}. Слушали:</div>${bodyHtml}${voteHtml}`;
      })
      .join("");

    const cv = payload.closing_vote || {
      votes_for: Number($("protoCloseFor").value || presentMembers.length),
      votes_against: Number($("protoCloseAgainst").value || 0),
      votes_abstained: Number($("protoCloseAbstained").value || 0),
    };

    $("docPreviewTitle").textContent = "Предпросмотр протокола";
    $("docPreviewPaper").innerHTML = `
      <table class="doc-tbl">
        <tr><td>Первичная профсоюзная организация обучающихся СПбПУ Петра Великого Общероссийского профсоюза образования</td></tr>
        <tr><td>Профсоюзная организация Института среднего профессионального образования</td></tr>
      </table>
      <div class="doc-center doc-title">ПРОТОКОЛ ЗАСЕДАНИЯ</div>
      <div class="doc-center">заседания профбюро ПРОФ.ИСПО</div>
      <div class="doc-center" style="margin-bottom:10px;">${esc(dateLine)}</div>
      <div class="doc-p-left">Председательствующий — ${esc(chairShort)}, председатель ПРОФ.ИСПО.</div>
      <div class="doc-p-left">Секретарь — ${esc(secShort)}.</div>
      <div class="doc-p-left" style="margin-bottom:8px;">Присутствовали: ${esc(attendeesStr)}.</div>
      <div class="doc-section-head">Повестка собрания:</div>
      ${agendaHtml}
      ${heardHtml}
      <div class="doc-p doc-indent" style="margin-top:12px;">${esc(chairLF)} поставил вопрос о закрытии собрания ПРОФ.ИСПО на голосование:</div>
      <div class="doc-p"><span class="doc-vote-label">Результаты голосования: </span>${esc(formatVoteLineJs(cv.votes_for, cv.votes_against, cv.votes_abstained))}</div>
      <div class="doc-sign">
        <div>Председатель</div>
        <div>${esc(chairSpaced)}</div>
      </div>
    `;
    openModal("docPreviewModal");
  }

  function openMemoPreview(payload) {
    const today = new Date();
    const dd = String(today.getDate()).padStart(2, "0");
    const mm = String(today.getMonth() + 1).padStart(2, "0");
    const dateStr = payload.date_str || `${dd}.${mm}.${today.getFullYear()}`;
    const numStr = payload.memo_number != null ? payload.memo_number : "___";
    const u = state.profile || {};
    const officialRole = payload.official_role || `${u.role || "Активист"} ПРОФ.ИСПО`;
    const sigName = payload.signature_name || `${(u.first_name || "")[0] || ""}. ${u.patronymic ? u.patronymic[0] + ". " : ""}${u.last_name || ""}`.trim();
    const bodyLines = (payload.body_text || "").split("\n").map((s) => s.trim()).filter(Boolean);

    $("docPreviewTitle").textContent = "Предпросмотр служебной записки";
    $("docPreviewPaper").innerHTML = `
      <div class="doc-right" style="margin-bottom:12px;">
        Директору ИСПО СПбПУ<br>Р. А. Байбикову
      </div>
      <div class="doc-center doc-title">СЛУЖЕБНАЯ ЗАПИСКА</div>
      <div class="doc-center" style="margin-bottom:12px;">№ ${esc(numStr)} от ${esc(dateStr)}</div>
      <div class="doc-center" style="margin-bottom:8px;">Уважаемый Роман Анатольевич!</div>
      ${bodyLines.map((ln) => `<div class="doc-p doc-indent">${esc(ln)}</div>`).join("")}
      <div class="doc-sign doc-right">
        <div>${esc(officialRole)}</div>
        <div style="margin-top:8px;">________________ ${esc(sigName)}</div>
      </div>
    `;
    openModal("docPreviewModal");
  }

  function syncClosingVoteCount() {
    const count = state.protoPresentIds.length;
    $("protoPresentCount").textContent = `${count} чел.`;
    $("protoCloseFor").value = count;
    $("protoCloseAgainst").value = 0;
    $("protoCloseAbstained").value = 0;
  }

  function renderProtoAttendees() {
    const grid = $("protoAttendeesGrid");
    if (!grid) return;
    const allSelected = state.protoMembers.length > 0 && state.protoPresentIds.length === state.protoMembers.length;
    $("protoToggleAllPresentBtn").textContent = allSelected ? "Снять всех" : "Отметить всех";

    grid.innerHTML = state.protoMembers
      .map((m) => {
        const selected = state.protoPresentIds.includes(m.user_id);
        return `
          <button type="button" class="attendee-chip ${selected ? "selected" : ""}" data-att-uid="${m.user_id}">
            <span>${esc(m.initials_surname)}</span>
            <span class="att-role">${esc(m.role)}</span>
          </button>
        `;
      })
      .join("");
  }

  function renderProtoItems() {
    const container = $("protoItemsContainer");
    if (!container) return;
    const speakerOptions = state.protoMembers
      .map((m) => `<option value="${esc(m.last_first)}">${esc(m.last_first)} (${esc(m.role)})</option>`)
      .join("");

    container.innerHTML = state.protoItems
      .map((item, idx) => {
        const v = item.vote || { enabled: false, question: "", votes_for: state.protoPresentIds.length, votes_against: 0, votes_abstained: 0 };
        const canRemove = state.protoItems.length > 1;
        return `
          <div class="proto-item-card" data-proto-idx="${idx}">
            <div class="proto-item-head">
              <span class="proto-item-num">Пункт ${idx + 1}</span>
              ${canRemove ? `<button type="button" class="btn btn-sm btn-danger" data-del-proto-item="${idx}">✕</button>` : ""}
            </div>

            <div class="form-group">
              <label class="form-label">Вопрос повестки</label>
              <input type="text" class="form-input" data-pf="agenda_title" value="${esc(item.agenda_title)}" placeholder="Например: Отчет о работе event-отдела." required>
            </div>

            <div class="form-group">
              <label class="form-label">Выступающий (из состава профбюро)</label>
              <select class="form-input" data-pf="speaker">
                <option value="">— Выберите выступающего (необязательно) —</option>
                ${speakerOptions}
              </select>
            </div>

            <div class="form-group">
              <label class="form-label">Слушали (текст выступления и решения)</label>
              <textarea class="form-input" rows="3" data-pf="body" placeholder="Например: Шакирова Дана доложила информацию о…" required>${esc(item.body)}</textarea>
            </div>

            <label class="proto-vote-toggle">
              <input type="checkbox" data-pf="vote_enabled" ${v.enabled ? "checked" : ""}>
              <span>По этому пункту было голосование</span>
            </label>

            <div class="proto-vote-fields ${v.enabled ? "" : "hidden"}">
              <div class="form-group">
                <label class="form-label">Формулировка вопроса на голосование</label>
                <input type="text" class="form-input" data-pf="vote_question" value="${esc(v.question || "")}" placeholder="Например: Соколенко Олег поставил вопрос на голосование о…:">
              </div>
              <div class="vote-row-3">
                <div class="form-group">
                  <label class="form-label">За</label>
                  <input type="number" min="0" class="form-input" data-pf="votes_for" value="${v.votes_for ?? state.protoPresentIds.length}">
                </div>
                <div class="form-group">
                  <label class="form-label">Против</label>
                  <input type="number" min="0" class="form-input" data-pf="votes_against" value="${v.votes_against ?? 0}">
                </div>
                <div class="form-group">
                  <label class="form-label">Воздерж.</label>
                  <input type="number" min="0" class="form-input" data-pf="votes_abstained" value="${v.votes_abstained ?? 0}">
                </div>
              </div>
            </div>
          </div>
        `;
      })
      .join("");

    // Восстанавливаем выбранные значения select для выступающих
    state.protoItems.forEach((item, idx) => {
      const sel = container.querySelector(`[data-proto-idx="${idx}"] select[data-pf="speaker"]`);
      if (sel && item.speaker) {
        sel.value = item.speaker;
      }
    });
  }

  function switchProtoMode(mode) {
    state.protoMode = mode;
    document.querySelectorAll("#protoModeSwitch .sub-tab").forEach((b) =>
      b.classList.toggle("active", b.dataset.protoMode === mode)
    );
    $("protoManualForm").classList.toggle("hidden", mode !== "manual");
    $("protoAgendaAiForm").classList.toggle("hidden", mode !== "agenda_ai");
    $("protoAiForm").classList.toggle("hidden", mode !== "transcript");
  }

  function applyParsedItemsToManualForm(res) {
    const defFor = Math.max(1, state.protoPresentIds.length);
    state.protoItems = res.items.map((it) => ({
      agenda_title: it.agenda_title || "",
      speaker: it.speaker || "",
      body: it.body || "",
      vote: it.vote
        ? {
            enabled: true,
            question: it.vote.question || "",
            votes_for: it.vote.votes_for ?? defFor,
            votes_against: it.vote.votes_against ?? 0,
            votes_abstained: it.vote.votes_abstained ?? 0,
          }
        : {
            enabled: false,
            question: "",
            votes_for: defFor,
            votes_against: 0,
            votes_abstained: 0,
          },
    }));
    if (res.closing_vote) {
      $("protoCloseFor").value = res.closing_vote.votes_for ?? defFor;
      $("protoCloseAgainst").value = res.closing_vote.votes_against ?? 0;
      $("protoCloseAbstained").value = res.closing_vote.votes_abstained ?? 0;
    }
    renderProtoItems();
    switchProtoMode("manual");
    showToast(`ИИ заполнил пунктов: ${state.protoItems.length}. Проверьте и сохраните!`, "success");
  }

  function getProtoExtraAttendeesList() {
    return ($("protoExtraAttendees").value || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  }

  async function refreshAllData() {
    const ok = await loadMe();
    if (!ok) return;
    await loadTasks();
    await Promise.allSettled([loadCalendar(), loadLatestMeetingOnly()]);
    await Promise.allSettled([loadTeam(), loadTopics()]);
    await Promise.allSettled([loadProtocolContext()]);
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
        try {
          state.selectedExtendReminders = JSON.parse(extendBtn.dataset.extendRem || "[120,72,24]");
        } catch (_) {
          state.selectedExtendReminders = [120, 72, 24];
        }
        renderRemindersGrid("extendRemindersGrid", state.selectedExtendReminders, "extend");
        openModal("extendModal");
      }
    });

    // Open create task modal
    $("openCreateTaskBtn").addEventListener("click", () => {
      state.selectedTaskRoles = [];
      state.selectedTaskReminders = [120, 72, 24];
      $("taskTitleInput").value = "";
      const tomorrow = new Date(Date.now() + 24 * 3600 * 1000);
      tomorrow.setMinutes(0, 0, 0);
      const localIso = new Date(tomorrow.getTime() - tomorrow.getTimezoneOffset() * 60000)
        .toISOString()
        .slice(0, 16);
      $("taskDeadlineInput").value = localIso;
      renderRolesSelectionGrid();
      renderRemindersGrid("taskRemindersGrid", state.selectedTaskReminders, "create");
      openModal("createTaskModal");
    });

    function bindReminderGridEvents(containerId, resetBtnId, kind, getArr, setArr) {
      $(containerId).addEventListener("click", (e) => {
        const chip = e.target.closest(`[data-rem-kind="${kind}"]`);
        if (!chip) return;
        haptic("light");
        const hrs = Number(chip.dataset.remHours);
        if (hrs === 0) {
          setArr([]);
        } else {
          let arr = getArr().slice();
          if (arr.includes(hrs)) arr = arr.filter((x) => x !== hrs);
          else arr.push(hrs);
          arr.sort((a, b) => b - a);
          setArr(arr);
        }
        renderRemindersGrid(containerId, getArr(), kind);
      });

      $(resetBtnId).addEventListener("click", () => {
        haptic("light");
        setArr([120, 72, 24]);
        renderRemindersGrid(containerId, getArr(), kind);
      });
    }

    bindReminderGridEvents(
      "taskRemindersGrid",
      "resetTaskRemindersBtn",
      "create",
      () => state.selectedTaskReminders,
      (v) => { state.selectedTaskReminders = v; }
    );

    bindReminderGridEvents(
      "extendRemindersGrid",
      "resetExtendRemindersBtn",
      "extend",
      () => state.selectedExtendReminders,
      (v) => { state.selectedExtendReminders = v; }
    );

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
            reminder_hours: state.selectedTaskReminders,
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
          body: JSON.stringify({
            new_deadline: $("extendDeadlineInput").value,
            reminder_hours: state.selectedExtendReminders,
          }),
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
        scheduleRoomAvailabilityCheck();
      });
    });

    // Live check: is room already booked on this date?
    let roomCheckTimer = null;
    let roomHasConflict = false;
    function scheduleRoomAvailabilityCheck() {
      clearTimeout(roomCheckTimer);
      roomCheckTimer = setTimeout(checkRoomAvailabilityNow, 280);
    }

    async function checkRoomAvailabilityNow() {
      const box = $("roomConflictBox");
      const submitBtn = $("submitRoomMemoBtn");
      const room = $("roomMemoRoom").value.trim();
      const targetDate = $("roomMemoDate").value.trim();
      const address = $("roomMemoAddress").value.trim();
      if (!room || !targetDate) {
        roomHasConflict = false;
        box.classList.add("hidden");
        box.textContent = "";
        submitBtn.disabled = false;
        return;
      }
      try {
        const qs = new URLSearchParams({ target_date: targetDate, room, address }).toString();
        const res = await apiRequest(`/api/memos/room/check?${qs}`);
        if (res.conflict) {
          roomHasConflict = true;
          box.textContent = res.message;
          box.classList.remove("hidden");
          submitBtn.disabled = true;
          haptic("warning");
        } else {
          roomHasConflict = false;
          box.classList.add("hidden");
          box.textContent = "";
          submitBtn.disabled = false;
        }
      } catch (_) {}
    }

    $("roomMemoRoom").addEventListener("input", scheduleRoomAvailabilityCheck);
    $("roomMemoDate").addEventListener("change", scheduleRoomAvailabilityCheck);
    $("roomMemoDate").addEventListener("input", scheduleRoomAvailabilityCheck);
    $("roomMemoAddress").addEventListener("input", scheduleRoomAvailabilityCheck);

    // Preview Room Memo before sending
    $("previewRoomMemoBtn").addEventListener("click", () => {
      haptic("light");
      const u = state.profile || {};
      const fioFull = [u.last_name, u.first_name, u.patronymic].filter(Boolean).join(" ").trim();
      const room = $("roomMemoRoom").value.trim() || "___";
      const address = $("roomMemoAddress").value.trim() || "пр. Энгельса, 23";
      const rawDate = $("roomMemoDate").value.trim();
      const targetDate = rawDate ? formatIsoToRu(rawDate) : "___";
      const timeRaw = $("roomMemoTime").value.trim() || "___";
      const timeFmt = /^(\d{1,2}[:.]\d{2})\s*[-–—]\s*(\d{1,2}[:.]\d{2})$/.test(timeRaw)
        ? timeRaw.replace(/^(\d{1,2})[:.](\d{2})\s*[-–—]\s*(\d{1,2})[:.](\d{2})$/, "с $1:$2 до $3:$4")
        : timeRaw;
      const roomPhrase = room.includes(",") || room.toLowerCase().includes(" и ") ? `к аудиториям ${room}` : `к аудитории ${room}`;
      const pClean = ($("roomMemoPurpose").value.trim() || "проведения мероприятия").replace(/\.$/, "");
      const pLow = pClean.toLowerCase();
      const purposeSentence = pLow.startsWith("для ")
        ? pClean[0].toUpperCase() + pClean.slice(1)
        : pLow.startsWith("проведения ")
        ? `Для ${pClean}`
        : `Для проведения ${pClean}`;

      const bodyText = `Я, ${fioFull}, прошу предоставить доступ ${roomPhrase} в корпусе по адресу: ${address} на ${targetDate} ${timeFmt}. ${purposeSentence}. Обязуюсь взять на себя все обязательства по сохранению чистоты и целостности аудитории.`;
      openMemoPreview({ body_text: bodyText });
    });

    // Preview Empty Memo before sending
    $("previewEmptyMemoBtn").addEventListener("click", () => {
      haptic("light");
      openMemoPreview({ body_text: $("emptyMemoBody").value.trim() || "(текст служебной записки не заполнен)" });
    });

    // Submit Room Memo
    $("roomMemoForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (roomHasConflict) {
        showToast($("roomConflictBox").textContent || "Этот кабинет уже забронирован на выбранную дату", "error");
        return;
      }
      const btn = $("submitRoomMemoBtn");
      btn.disabled = true;
      btn.textContent = "Формирую…";
      try {
        const res = await apiRequest("/api/memos/room", {
          method: "POST",
          body: JSON.stringify({
            event_name: $("roomMemoEventName").value.trim(),
            title: $("roomMemoTitle").value.trim(),
            room: $("roomMemoRoom").value.trim(),
            address: $("roomMemoAddress").value.trim(),
            target_date: $("roomMemoDate").value.trim(),
            time_range: $("roomMemoTime").value.trim(),
            purpose: $("roomMemoPurpose").value.trim(),
          }),
        });
        haptic("success");
        state.lastMemoPreview = res;
        const msg = res.calendar_added
          ? "Служебная записка готова, отправлена в чат и добавлена в календарь."
          : "Служебная записка готова и отправлена в чат.";
        showDocResult($("memoResultBox"), res, msg, () => openMemoPreview(res));
        showToast("Служебная записка создана", "success");
        await Promise.all([loadMe(), loadCalendar()]);
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Сформировать";
      }
    });

    // Submit Empty Memo
    $("emptyMemoForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitEmptyMemoBtn");
      btn.disabled = true;
      btn.textContent = "Формирую…";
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
        state.lastMemoPreview = res;
        showDocResult($("memoResultBox"), res, "Служебная записка готова и отправлена в чат.", () => openMemoPreview(res));
        showToast("Служебная записка создана", "success");
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Сформировать";
      }
    });

    // Protocol mode switch (Manual vs AI Transcript)
    $("protoModeSwitch").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-proto-mode]");
      if (!btn) return;
      haptic("light");
      switchProtoMode(btn.dataset.protoMode);
    });

    // Attendees selection chips
    $("protoAttendeesGrid").addEventListener("click", (e) => {
      const chip = e.target.closest("[data-att-uid]");
      if (!chip) return;
      haptic("light");
      const uid = Number(chip.dataset.attUid);
      if (state.protoPresentIds.includes(uid)) {
        state.protoPresentIds = state.protoPresentIds.filter((x) => x !== uid);
      } else {
        state.protoPresentIds.push(uid);
      }
      renderProtoAttendees();
      syncClosingVoteCount();
    });

    $("protoToggleAllPresentBtn").addEventListener("click", () => {
      haptic("light");
      if (state.protoPresentIds.length === state.protoMembers.length) {
        state.protoPresentIds = [];
      } else {
        state.protoPresentIds = state.protoMembers.map((m) => m.user_id);
      }
      renderProtoAttendees();
      syncClosingVoteCount();
    });

    // Dynamic manual protocol items
    $("addProtoItemBtn").addEventListener("click", () => {
      haptic("light");
      state.protoItems.push(createEmptyProtoItem(""));
      renderProtoItems();
    });

    $("protoItemsContainer").addEventListener("click", (e) => {
      const delBtn = e.target.closest("[data-del-proto-item]");
      if (!delBtn) return;
      const idx = Number(delBtn.dataset.delProtoItem);
      state.protoItems.splice(idx, 1);
      if (!state.protoItems.length) state.protoItems.push(createEmptyProtoItem(""));
      renderProtoItems();
    });

    $("protoItemsContainer").addEventListener("input", (e) => {
      const card = e.target.closest("[data-proto-idx]");
      if (!card) return;
      const idx = Number(card.dataset.protoIdx);
      const field = e.target.dataset.pf;
      const item = state.protoItems[idx];
      if (!item || !field) return;

      if (field === "agenda_title") item.agenda_title = e.target.value;
      else if (field === "body") item.body = e.target.value;
      else if (field === "vote_question") item.vote.question = e.target.value;
      else if (field === "votes_for") item.vote.votes_for = Number(e.target.value || 0);
      else if (field === "votes_against") item.vote.votes_against = Number(e.target.value || 0);
      else if (field === "votes_abstained") item.vote.votes_abstained = Number(e.target.value || 0);
    });

    $("protoItemsContainer").addEventListener("change", (e) => {
      const card = e.target.closest("[data-proto-idx]");
      if (!card) return;
      const idx = Number(card.dataset.protoIdx);
      const field = e.target.dataset.pf;
      const item = state.protoItems[idx];
      if (!item || !field) return;

      if (field === "speaker") {
        item.speaker = e.target.value;
        const bodyEl = card.querySelector('textarea[data-pf="body"]');
        if (item.speaker && bodyEl && !bodyEl.value.trim()) {
          const prefix = `${item.speaker} `;
          bodyEl.value = prefix;
          item.body = prefix;
        }
      } else if (field === "vote_enabled") {
        item.vote.enabled = e.target.checked;
        if (item.vote.enabled && !item.vote.votes_for) {
          item.vote.votes_for = Math.max(1, state.protoPresentIds.length);
        }
        renderProtoItems();
      }
    });

    // Pull latest agenda into manual items
    $("pullLatestAgendaManualBtn").addEventListener("click", () => {
      haptic("light");
      if (!state.latestMeeting || !state.latestMeeting.agenda) {
        showToast("В базе пока нет сохранённых собраний", "error");
        return;
      }
      const lines = state.latestMeeting.agenda
        .split("\n")
        .map((l) => l.replace(/^\d+[\.\)]\s*/, "").trim())
        .filter(Boolean);
      if (!lines.length) {
        showToast("Повестка пуста", "error");
        return;
      }
      state.protoItems = lines.map((line) => createEmptyProtoItem(line));
      renderProtoItems();
      showToast(`Подтянуто пунктов: ${lines.length}`, "success");
    });

    // Preview Manual Protocol before generating
    $("previewProtoManualBtn").addEventListener("click", () => {
      haptic("light");
      openProtocolPreview({
        protocol_number: $("protoNumber").value.trim(),
        meeting_date: $("protoDate").value,
        items: state.protoItems,
        closing_vote: {
          votes_for: Number($("protoCloseFor").value || 0),
          votes_against: Number($("protoCloseAgainst").value || 0),
          votes_abstained: Number($("protoCloseAbstained").value || 0),
        },
      });
    });

    // Dynamic agenda lists for AI-by-agenda and AI-by-transcript modes
    function bindSimpleAgendaHandlers(containerId, addBtnId, pullBtnId, listKey, getArr, setArr, minOne) {
      $(addBtnId).addEventListener("click", () => {
        haptic("light");
        const arr = getArr();
        arr.push({ title: "", speaker: "" });
        setArr(arr);
        renderSimpleAgendaList(containerId, arr, listKey);
      });

      $(containerId).addEventListener("input", (e) => {
        const row = e.target.closest(`[data-slist="${listKey}"]`);
        if (!row) return;
        const idx = Number(row.dataset.sidx);
        const arr = getArr();
        if (e.target.matches(`[data-sinput="${listKey}"]`)) {
          arr[idx].title = e.target.value;
        }
      });

      $(containerId).addEventListener("change", (e) => {
        const row = e.target.closest(`[data-slist="${listKey}"]`);
        if (!row) return;
        const idx = Number(row.dataset.sidx);
        const arr = getArr();
        if (e.target.matches(`[data-sspeaker="${listKey}"]`)) {
          arr[idx].speaker = e.target.value;
        }
      });

      $(containerId).addEventListener("click", (e) => {
        const del = e.target.closest(`[data-sdel="${listKey}"]`);
        if (!del) return;
        const idx = Number(del.dataset.sidx);
        const arr = getArr();
        arr.splice(idx, 1);
        if (minOne && !arr.length) arr.push({ title: "", speaker: "" });
        setArr(arr);
        renderSimpleAgendaList(containerId, arr, listKey);
      });

      $(pullBtnId).addEventListener("click", () => {
        haptic("light");
        if (!state.latestMeeting || !state.latestMeeting.agenda) {
          showToast("В базе пока нет сохранённых собраний", "error");
          return;
        }
        const lines = state.latestMeeting.agenda
          .split("\n")
          .map((l) => l.replace(/^\d+[\.\)]\s*/, "").trim())
          .filter(Boolean);
        if (!lines.length) {
          showToast("Повестка пуста", "error");
          return;
        }
        const mapped = lines.map((title) => ({ title, speaker: "" }));
        setArr(mapped);
        renderSimpleAgendaList(containerId, mapped, listKey);
        showToast(`Подтянуто пунктов: ${mapped.length}`, "success");
      });
    }

    bindSimpleAgendaHandlers(
      "protoAgendaOnlyList",
      "addAgendaOnlyItemBtn",
      "pullLatestAgendaOnlyBtn",
      "agendaOnly",
      () => state.agendaOnlyItems,
      (v) => { state.agendaOnlyItems = v; },
      true
    );

    bindSimpleAgendaHandlers(
      "protoTranscriptAgendaList",
      "addTranscriptAgendaItemBtn",
      "pullLatestAgendaAiBtn",
      "transcriptAgenda",
      () => state.transcriptAgendaItems,
      (v) => { state.transcriptAgendaItems = v; },
      false
    );

    async function runAgendaAiParse() {
      const agendaVal = formatSimpleAgendaForAi(state.agendaOnlyItems);
      if (!agendaVal) {
        showToast("Добавьте хотя бы один пункт повестки", "error");
        return;
      }
      const btnParse = $("parseProtoAgendaToFormBtn");
      btnParse.disabled = true;
      const origParse = btnParse.textContent;
      btnParse.textContent = "ИИ заполняет форму…";

      try {
        const res = await apiRequest("/api/protocols/from-agenda", {
          method: "POST",
          body: JSON.stringify({
            action: "parse",
            protocol_number: $("protoNumber").value.trim(),
            meeting_date: $("protoDate").value || "",
            present_user_ids: state.protoPresentIds,
            extra_attendees: getProtoExtraAttendeesList(),
            agenda: agendaVal,
          }),
        });
        haptic("success");
        if (res.items) {
          applyParsedItemsToManualForm(res);
        }
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btnParse.disabled = false;
        btnParse.textContent = origParse;
      }
    }

    $("protoAgendaAiForm").addEventListener("submit", (e) => {
      e.preventDefault();
      runAgendaAiParse();
    });

    // Submit Manual Protocol
    $("protoManualForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.protoItems.length) {
        showToast("Добавьте хотя бы один пункт повестки", "error");
        return;
      }
      const btn = $("submitProtoManualBtn");
      btn.disabled = true;
      btn.textContent = "Формирую…";
      try {
        const res = await apiRequest("/api/protocols/manual", {
          method: "POST",
          body: JSON.stringify({
            protocol_number: $("protoNumber").value.trim(),
            meeting_date: $("protoDate").value,
            present_user_ids: state.protoPresentIds,
            extra_attendees: getProtoExtraAttendeesList(),
            items: state.protoItems,
            closing_votes: {
              enabled: true,
              votes_for: Number($("protoCloseFor").value || 0),
              votes_against: Number($("protoCloseAgainst").value || 0),
              votes_abstained: Number($("protoCloseAbstained").value || 0),
            },
          }),
        });
        haptic("success");
        state.lastProtoPreview = res.preview || null;
        showDocResult(
          $("protoResultBox"),
          res,
          "Протокол сформирован и отправлен в чат.",
          res.preview ? () => openProtocolPreview(res.preview) : null
        );
        showToast("Протокол готов", "success");
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Сформировать";
      }
    });

    async function runTranscriptAiParse() {
      const fileInput = $("protoAiFile");
      const textVal = $("protoAiTranscript").value.trim();
      if ((!fileInput.files || !fileInput.files[0]) && !textVal) {
        showToast("Загрузите аудио/файл или вставьте текст расшифровки", "error");
        return;
      }

      const btnParse = $("parseProtoAiToFormBtn");
      btnParse.disabled = true;
      const origParse = btnParse.textContent;
      btnParse.textContent = "ИИ разбирает расшифровку… (до 1–2 мин)";

      try {
        const hintStr = formatSimpleAgendaForAi(state.transcriptAgendaItems);

        const fd = new FormData();
        fd.append("action", "parse");
        fd.append("protocol_number", $("protoNumber").value.trim());
        fd.append("meeting_date", $("protoDate").value || "");
        fd.append("present_user_ids", JSON.stringify(state.protoPresentIds));
        fd.append("extra_attendees", JSON.stringify(getProtoExtraAttendeesList()));
        fd.append("agenda_hint", hintStr);
        fd.append("transcript_text", textVal);
        if (fileInput.files && fileInput.files[0]) {
          fd.append("file", fileInput.files[0]);
        }

        const res = await apiRequest("/api/protocols/from-transcript", {
          method: "POST",
          body: fd,
        });

        haptic("success");
        if (res.items) {
          applyParsedItemsToManualForm(res);
        }
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btnParse.disabled = false;
        btnParse.textContent = origParse;
      }
    }

    $("protoAiForm").addEventListener("submit", (e) => {
      e.preventDefault();
      runTranscriptAiParse();
    });

    // Calendar navigation & day selection
    function jumpCalendarMonth(deltaMonths) {
      const d = new Date(state.calYear, state.calMonth - 1 + deltaMonths, 1);
      state.calYear = d.getFullYear();
      state.calMonth = d.getMonth() + 1;
      state.calSelectedDate = toIsoDateLocal(d);
      loadCalendar();
    }

    $("calPrevMonthBtn").addEventListener("click", () => { haptic("light"); jumpCalendarMonth(-1); });
    $("calNextMonthBtn").addEventListener("click", () => { haptic("light"); jumpCalendarMonth(1); });
    $("calPrevYearBtn").addEventListener("click", () => { haptic("light"); jumpCalendarMonth(-12); });
    $("calNextYearBtn").addEventListener("click", () => { haptic("light"); jumpCalendarMonth(12); });
    $("calTodayBtn").addEventListener("click", () => {
      haptic("light");
      const now = new Date();
      state.calYear = now.getFullYear();
      state.calMonth = now.getMonth() + 1;
      state.calSelectedDate = toIsoDateLocal(now);
      state.calView = "day";
      document.querySelectorAll("#calViewSwitch .filter-pill").forEach((b) =>
        b.classList.toggle("active", b.dataset.calView === "day")
      );
      loadCalendar();
    });

    $("calendarGrid").addEventListener("click", (e) => {
      const cell = e.target.closest("[data-cal-date]");
      if (!cell) return;
      haptic("light");
      state.calSelectedDate = cell.dataset.calDate;
      state.calView = "day";
      document.querySelectorAll("#calViewSwitch .filter-pill").forEach((b) =>
        b.classList.toggle("active", b.dataset.calView === "day")
      );
      renderCalendarGrid();
      renderCalendarEventsList();
    });

    $("calViewSwitch").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-cal-view]");
      if (!btn) return;
      haptic("light");
      state.calView = btn.dataset.calView;
      document.querySelectorAll("#calViewSwitch .filter-pill").forEach((b) => b.classList.toggle("active", b === btn));
      renderCalendarEventsList();
    });

    // Add general event (for ALL profburo members)
    function openNewEventModal(prefillDate) {
      $("eventForm").reset();
      $("newEventDate").value = prefillDate || state.calSelectedDate || state.calToday;
      openModal("eventModal");
    }
    $("openEventModalBtn").addEventListener("click", () => openNewEventModal());
    $("addEventOnSelectedDayBtn").addEventListener("click", () => openNewEventModal(state.calSelectedDate));

    $("eventForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitEventBtn");
      btn.disabled = true;
      try {
        const res = await apiRequest("/api/calendar/events", {
          method: "POST",
          body: JSON.stringify({
            title: $("newEventTitle").value.trim(),
            event_date: $("newEventDate").value,
            event_time: $("newEventTime").value.trim(),
            location: $("newEventLocation").value.trim(),
            description: $("newEventDesc").value.trim(),
          }),
        });
        haptic("success");
        closeModal("eventModal");
        if (res.date && /^\d{4}-\d{2}-\d{2}$/.test(res.date)) {
          const [y, m] = res.date.split("-").map(Number);
          state.calYear = y;
          state.calMonth = m;
          state.calSelectedDate = res.date;
        }
        showToast("Событие добавлено в календарь", "success");
        await loadCalendar();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    // Delete event from unified calendar list
    $("calendarEventsList").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-del-cal-source]");
      if (!btn) return;
      const src = btn.dataset.delCalSource;
      const id = Number(btn.dataset.delCalId);
      if (!confirm("Удалить это событие из календаря?")) return;
      try {
        if (src === "calendar_event") {
          await apiRequest(`/api/calendar/events/${id}`, { method: "DELETE" });
        } else if (src === "meeting") {
          await apiRequest(`/api/meetings/${id}`, { method: "DELETE" });
        } else if (src === "cleaning") {
          await apiRequest(`/api/cleaning/${id}`, { method: "DELETE" });
        }
        haptic("success");
        showToast("Удалено из календаря", "success");
        await Promise.all([loadCalendar(), loadLatestMeetingOnly()]);
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      }
    });

    // Meetings modal
    $("openMeetingModalBtn").addEventListener("click", () => {
      $("meetingForm").reset();
      $("meetingDateInput").value = state.calSelectedDate || state.calToday;
      openModal("meetingModal");
    });
    $("meetingForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitMeetingBtn");
      btn.disabled = true;
      try {
        const res = await apiRequest("/api/meetings", {
          method: "POST",
          body: JSON.stringify({
            meeting_date: $("meetingDateInput").value,
            meeting_time: $("meetingTimeInput").value.trim(),
            meeting_place: $("meetingPlaceInput").value.trim(),
            agenda: $("meetingAgendaInput").value.trim(),
          }),
        });
        haptic("success");
        closeModal("meetingModal");
        $("meetingForm").reset();
        if (res.meeting_date && /^\d{4}-\d{2}-\d{2}$/.test(res.meeting_date)) {
          const [y, m] = res.meeting_date.split("-").map(Number);
          state.calYear = y;
          state.calMonth = m;
          state.calSelectedDate = res.meeting_date;
        }
        showToast("Собрание опубликовано и добавлено в календарь", "success");
        await Promise.all([loadCalendar(), loadLatestMeetingOnly()]);
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    // Cleaning modal
    $("openCleaningModalBtn").addEventListener("click", () => {
      $("cleaningForm").reset();
      $("newCleaningDateInput").value = state.calSelectedDate || state.calToday;
      openModal("cleaningModal");
    });
    $("cleaningForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("submitCleaningBtn");
      btn.disabled = true;
      try {
        const res = await apiRequest("/api/cleaning", {
          method: "POST",
          body: JSON.stringify({
            cleaning_date: $("newCleaningDateInput").value.trim(),
            comment: $("newCleaningCommentInput").value.trim(),
          }),
        });
        haptic("success");
        closeModal("cleaningModal");
        $("cleaningForm").reset();
        if (res.date && /^\d{4}-\d{2}-\d{2}$/.test(res.date)) {
          const [y, m] = res.date.split("-").map(Number);
          state.calYear = y;
          state.calMonth = m;
          state.calSelectedDate = res.date;
        }
        showToast("Дата уборки добавлена в календарь", "success");
        await loadCalendar();
      } catch (err) {
        haptic("error");
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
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
            birth_date: $("regBirthDate").value.trim(),
            phone: $("regPhone").value.trim(),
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

  function showDocResult(box, res, title, onPreview = null) {
    const dlUrl = res.download_token ? `${state.apiBase}/api/files/${encodeURIComponent(res.download_token)}` : "";
    const previewBtn = onPreview
      ? `<button type="button" class="btn btn-sm btn-secondary" data-preview-result="1">Предпросмотр</button>`
      : "";
    const driveBtn = res.file_url
      ? `<button type="button" class="btn btn-sm btn-primary" data-ext-url="${esc(res.file_url)}">Google Диск</button>`
      : "";
    const dlBtn = dlUrl
      ? `<button type="button" class="btn btn-sm btn-secondary" data-ext-url="${esc(dlUrl)}">Скачать .docx</button>`
      : "";
    const numLine = res.memo_number != null ? `<div>№ документа: <b>${esc(res.memo_number)}</b></div>` : "";
    const warn =
      res.google_error || res.drive_error || res.ai_error
        ? `<div class="hint-text">Примечание: ${esc(res.google_error || res.drive_error || res.ai_error)}</div>`
        : "";

    box.innerHTML = `
      <div><b>${esc(title)}</b></div>
      <div>Файл: <code>${esc(res.filename)}</code></div>
      ${numLine}
      ${warn}
      <div class="result-actions">${previewBtn}${driveBtn}${dlBtn}</div>
    `;
    box.classList.remove("hidden");
    box.querySelectorAll("[data-ext-url]").forEach((b) => {
      b.addEventListener("click", () => openExternal(b.dataset.extUrl));
    });
    const pv = box.querySelector("[data-preview-result]");
    if (pv && onPreview) {
      pv.addEventListener("click", () => {
        haptic("light");
        onPreview();
      });
    }
  }

  function applyBrandTheme() {
    const scheme = tg?.colorScheme || (window.matchMedia?.("(prefers-color-scheme: dark)")?.matches ? "dark" : "light");
    document.documentElement.dataset.theme = scheme === "dark" ? "dark" : "light";
    try {
      tg?.setHeaderColor?.("#1A1719");
      tg?.setBackgroundColor?.(scheme === "dark" ? "#141213" : "#F3F4F3");
      tg?.setBottomBarColor?.(scheme === "dark" ? "#242022" : "#FFFFFF");
    } catch (_) {}
  }

  function applySafeAreas() {
    try {
      const sa = tg?.safeAreaInset || {};
      const csa = tg?.contentSafeAreaInset || {};
      if (sa.top != null) document.documentElement.style.setProperty("--tg-safe-area-inset-top", `${sa.top}px`);
      if (sa.bottom != null) document.documentElement.style.setProperty("--tg-safe-area-inset-bottom", `${sa.bottom}px`);
      if (csa.top != null) document.documentElement.style.setProperty("--tg-content-safe-area-inset-top", `${csa.top}px`);
      if (csa.bottom != null) document.documentElement.style.setProperty("--tg-content-safe-area-inset-bottom", `${csa.bottom}px`);
    } catch (_) {}
  }

  // --- Init ---
  async function init() {
    if (tg) {
      tg.ready();
      tg.expand();
      try {
        tg.requestFullscreen?.();
      } catch (_) {}
      try {
        tg.disableVerticalSwipes?.();
      } catch (_) {}
      state.initData = tg.initData || "";
      tg.onEvent?.("themeChanged", applyBrandTheme);
      tg.onEvent?.("safeAreaChanged", applySafeAreas);
      tg.onEvent?.("contentSafeAreaChanged", applySafeAreas);
      tg.onEvent?.("fullscreenChanged", applySafeAreas);
    }
    applyBrandTheme();
    applySafeAreas();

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
        "Это мини-приложение работает внутри Telegram-бота. Нажмите кнопку «Открыть приложение ПРОФ.ИСПО» в чате с ботом."
      );
      return;
    }

    try {
      hideFatal();
      await refreshAllData();
    } catch (err) {
      const rawMsg = String(err?.message || "");
      const isNetErr =
        Boolean(err?.isNetworkError) ||
        err instanceof TypeError ||
        /Load failed|Failed to fetch|AbortError|NetworkError/i.test(rawMsg);

      if (isNetErr) {
        let host = state.apiBase;
        try {
          host = new URL(state.apiBase).host;
        } catch (_) {}

        let healthOk = false;
        let healthErrText = "";
        const hc = new AbortController();
        const ht = setTimeout(() => hc.abort(), 6000);
        try {
          const hr = await fetch(`${state.apiBase}/api/health`, {
            cache: "no-store",
            signal: hc.signal,
          });
          healthOk = hr.ok;
          if (!hr.ok) healthErrText = `HTTP ${hr.status}`;
        } catch (he) {
          healthErrText = he?.name === "AbortError" ? "таймаут" : (he?.message || "нет соединения");
        } finally {
          clearTimeout(ht);
        }

        if (!healthOk) {
          showFatal(
            "Нет доступа к серверу API",
            `Не удалось подключиться к ${host} (${healthErrText}). На сотовой связи мобильный оператор может ограничивать доступ к туннелю CloudPub. Попробуйте Wi-Fi, VPN или нажмите «Повторить».`
          );
          return;
        }

        showFatal(
          "Не удалось загрузить профиль",
          `API (${host}) доступен, но не прошёл запрос /api/me: ${rawMsg}`
        );
        return;
      }

      showFatal("Не удалось подключиться к серверу", rawMsg);
    }
  }

  initCalendarDefaults();
  bindEvents();
  init();
})();
