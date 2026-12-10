(() => {
  "use strict";

  const tg = window.Telegram?.WebApp;
  const apiBaseUrl = String(window.MINIAPP_API_BASE_URL || "").replace(/\/+$/, "");
  const appRoot = document.getElementById("app");
  const navRoot = document.getElementById("navigation");
  const toastRoot = document.getElementById("toast");
  const state = {
    data: null,
    tab: "home",
    booking: { mode: "new", stage: "slots", serviceId: "", masterId: "", date: localDateInput(), slots: [], slot: null, target: null },
    admin: { bookings: [], slots: [] },
    busy: false,
    toastTimer: null,
  };
  let primaryAction = null;

  if (tg) {
    tg.ready();
    tg.expand();
    document.documentElement.style.colorScheme = tg.colorScheme || "light";
    document.body.classList.add("in-telegram");
    tg.onEvent("themeChanged", () => {
      document.documentElement.style.colorScheme = tg.colorScheme || "light";
    });
    if (tg.MainButton) {
      tg.MainButton.onClick(() => primaryAction?.());
      tg.MainButton.setParams({ is_visible: false, is_active: false });
    }
  }

  function localDateInput(date = new Date()) {
    const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
    return local.toISOString().slice(0, 10);
  }

  function formatDate(value) {
    const [year, month, day] = value.split("-");
    return `${day}.${month}.${year}`;
  }

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[char]);
  }

  async function api(path, options = {}) {
    if (!tg?.initData) throw new Error("Открой Mini App через Telegram, чтобы продолжить.");
    const headers = new Headers(options.headers || {});
    headers.set("Authorization", `tma ${tg.initData}`);
    if (options.body && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
    const response = await fetch(`${apiBaseUrl}${path}`, { ...options, headers });
    const contentType = response.headers.get("content-type") || "";
    const payload = contentType.includes("application/json") ? await response.json() : {};
    if (!response.ok) throw new Error(payload.error || `Ошибка запроса (${response.status})`);
    return payload;
  }

  function showToast(message) {
    toastRoot.textContent = message;
    toastRoot.classList.add("visible");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toastRoot.classList.remove("visible"), 3000);
  }

  function configureMainButton(label, action, enabled = true) {
    primaryAction = action;
    if (!tg?.MainButton) return;
    if (!label) {
      tg.MainButton.hide();
      return;
    }
    tg.MainButton.setText(label);
    tg.MainButton.setParams({ is_visible: true, is_active: enabled && !state.busy, is_progress_visible: state.busy });
  }

  function runPrimary() {
    if (state.busy || !primaryAction) return;
    primaryAction();
  }

  function getNavItems() {
    const items = [
      ["home", "⌂", "Главная"], ["book", "+", "Запись"], ["appointments", "▤", "Записи"],
      ["services", "✳", "Услуги"], ["promos", "%", "Акции"],
    ];
    if (state.data?.user?.is_admin) items.push(["admin", "⚙", "Админ"]);
    return items;
  }

  function renderNavigation() {
    navRoot.innerHTML = getNavItems().map(([id, icon, label]) =>
      `<button class="nav-item" type="button" data-tab="${id}" aria-current="${state.tab === id ? "page" : "false"}"><span class="nav-icon" aria-hidden="true">${icon}</span><span>${label}</span></button>`
    ).join("");
  }

  function serviceCard(service) {
    return `<article class="card service-row"><div><h3>${escapeHtml(service.name)}</h3><p class="service-meta">${escapeHtml(service.duration_label || "Длительность уточняется")}</p></div><strong class="price">${escapeHtml(service.price)}</strong></article>`;
  }

  function promoCard(promo) {
    return `<article class="card promo-card"><h3>${escapeHtml(promo.title)}</h3><p>${escapeHtml(promo.description)}</p></article>`;
  }

  function primaryFallback(label, action) {
    configureMainButton(label, action);
    return `<button class="button full inline-primary" type="button" data-action="primary">${escapeHtml(label)}</button>`;
  }

  function renderHome() {
    const userName = state.data.user.first_name ? `, ${escapeHtml(state.data.user.first_name)}` : "";
    const active = state.data.active_booking;
    return `<section class="page">
      <div class="hero"><p class="eyebrow">Hair Studio · запись онлайн</p><h1>Красота начинается с заботы</h1><p class="lead">Подберём услугу и удобное время у мастера${userName}.</p></div>
      ${active ? `<section class="section"><div class="section-heading"><h2>Ваша запись</h2><span class="badge">${active.attendance_confirmed ? "✓ Визит подтверждён" : "Ждём подтверждение"}</span></div>${bookingCard(active)}</section>` : `<section class="section"><div class="card"><p class="eyebrow">Онлайн-запись</p><h2>Выберите удобное время</h2><p class="lead">Услуга, мастер, свободное окошко — всё в несколько шагов.</p><button class="button" data-tab="book" type="button">Подобрать время <span aria-hidden="true">→</span></button></div></section>`}
      <section class="section"><div class="section-heading"><h2>Услуги</h2><button class="text-button" data-tab="services" type="button">Весь прайс →</button></div><div class="stack">${state.data.services.slice(0, 3).map(serviceCard).join("") || emptyState("Пока нет услуг", "Здесь появится актуальный прайс.")}</div></section>
      ${state.data.promos.length ? `<section class="section"><div class="section-heading"><h2>Акции</h2><button class="text-button" data-tab="promos" type="button">Все акции →</button></div><div class="stack">${state.data.promos.slice(0, 2).map(promoCard).join("")}</div></section>` : ""}
      ${contactCard()}
    </section>`;
  }

  function emptyState(title, text) {
    return `<div class="empty"><strong>${escapeHtml(title)}</strong>${escapeHtml(text)}</div>`;
  }

  function contactCard() {
    const business = state.data.business || {};
    const username = String(business.master_username || "").replace(/^@/, "");
    const telegramUrl = username ? `https://t.me/${encodeURIComponent(username)}` : "";
    return `<section class="section"><div class="section-heading"><h2>Связаться с мастером</h2></div><div class="card"><p class="lead">Нужно уточнить детали? Напишите мастеру или посмотрите примеры работ.</p><div class="button-row">${telegramUrl ? `<a class="small-button" href="${escapeHtml(telegramUrl)}" target="_blank" rel="noreferrer">Написать мастеру ↗</a>` : ""}${business.instagram_url ? `<a class="quiet-button small-button" href="${escapeHtml(business.instagram_url)}" target="_blank" rel="noreferrer">Портфолио в Instagram ↗</a>` : ""}</div></div></section>`;
  }

  function bookingCard(booking) {
    return `<article class="card"><div class="booking-top"><div><p class="eyebrow">${booking.status === "active" ? "Ближайший визит" : "Запись"}</p><h3>${escapeHtml(booking.service)}</h3></div><span class="badge">${booking.attendance_confirmed ? "✓ Подтверждена" : "Ожидает ответа"}</span></div><div class="booking-detail"><div><span>Дата и время</span><strong>${escapeHtml(booking.date)} · ${escapeHtml(booking.time)}</strong></div><div><span>Мастер</span><strong>${escapeHtml(booking.master_name)}</strong></div><div><span>Длительность</span><strong>${escapeHtml(booking.duration_label || "")}</strong></div><div><span>Статус</span><strong>${booking.attendance_confirmed ? "Вы придёте" : "Подтвердите визит"}</strong></div></div><div class="button-row">${!booking.attendance_confirmed ? `<button class="small-button" data-action="confirm-booking" data-id="${booking.id}" data-version="${booking.version}" type="button">Подтверждаю визит</button>` : ""}<button class="quiet-button small-button" data-action="reschedule-booking" data-id="${booking.id}" type="button">Перенести</button><button class="danger-button" data-action="cancel-booking" data-id="${booking.id}" data-version="${booking.version}" type="button">Отказаться</button></div></article>`;
  }

  function renderServices() {
    return `<section class="page"><p class="eyebrow">Прайс</p><h1>Услуги и цены</h1><p class="lead">Продолжительность указана примерно и может зависеть от исходных данных.</p><div class="stack section">${state.data.services.map(serviceCard).join("") || emptyState("Услуги скоро появятся", "Свяжитесь с мастером, чтобы уточнить детали.")}</div><button class="button" data-tab="book" type="button">Записаться →</button></section>`;
  }

  function renderPromos() {
    return `<section class="page"><p class="eyebrow">Для вас</p><h1>Акции и предложения</h1><p class="lead">Актуальные предложения студии.</p><div class="stack section">${state.data.promos.map(promoCard).join("") || emptyState("Акций пока нет", "Загляните сюда позже или подпишитесь на новости мастера.")}</div></section>`;
  }

  function renderBooking() {
    const booking = state.booking;
    const services = state.data.services;
    const masters = state.data.masters;
    const serviceId = booking.serviceId || services[0]?.id || "";
    const masterId = booking.masterId || masters[0]?.id || "";
    const selectedService = services.find((item) => String(item.id) === String(serviceId));
    const selectedSlot = booking.slots.find((item) => String(item.id) === String(booking.slot));
    const slotDate = booking.date ? formatDate(booking.date) : "";
    let slotsMarkup = "";
    if (booking.stage === "slots" && booking.slots.length) {
      const byDate = booking.slots.filter((slot) => slot.date === slotDate);
      slotsMarkup = `<div class="section"><div class="section-heading"><h2>Свободное время</h2></div>${byDate.length ? `<div class="slot-list">${byDate.map((slot) => `<button class="choice" type="button" data-action="choose-slot" data-slot="${slot.id}" aria-pressed="${String(booking.slot) === String(slot.id)}">${escapeHtml(slot.time)}</button>`).join("")}</div>` : `<div class="notice">На эту дату окошек нет. Выберите другой день.</div>`}</div>`;
    } else if (booking.stage === "slots" && booking.didSearch) {
      slotsMarkup = `<div class="notice">На эту дату нет свободного времени для выбранной услуги. Попробуйте соседний день.</div>`;
    }
    const detailsMarkup = booking.stage === "details" ? `<section class="section"><div class="notice"><strong>${escapeHtml(selectedService?.name || "Услуга")}</strong><br>${escapeHtml(state.data.masters.find((item) => String(item.id) === String(masterId))?.name || "Мастер")} · ${escapeHtml(slotDate)} в ${escapeHtml(selectedSlot?.time || "")}</div><div class="form-grid section"><label class="field">Ваше имя<input id="client-name" name="client_name" autocomplete="name" maxlength="100" required value="${escapeHtml(state.data.user.first_name || "")}" /></label><label class="field">Номер телефона<input id="client-phone" name="phone" type="tel" autocomplete="tel" inputmode="tel" maxlength="40" placeholder="+375 …" required /></label></div>${primaryFallback(booking.mode === "reschedule" ? "Подтвердить перенос" : "Подтвердить запись", submitBooking)}</section>` : "";
    const title = booking.mode === "reschedule" ? "Перенос записи" : "Запись на услугу";
    return `<section class="page"><p class="eyebrow">Онлайн-запись · шаг ${booking.stage === "details" ? "2" : "1"} из 2</p><h1>${title}</h1><p class="lead">Выберите услугу, мастера и свободное время.</p>${booking.mode === "reschedule" ? `<div class="notice section">Переносится запись «${escapeHtml(booking.target?.service || "") }». Выберите новое время.</div>` : ""}
      <div class="form-grid two section"><label class="field">Услуга<select id="service-select" ${booking.mode === "reschedule" ? "disabled" : ""}>${services.map((service) => `<option value="${service.id}" ${String(service.id) === String(serviceId) ? "selected" : ""}>${escapeHtml(service.name)} · ${escapeHtml(service.price)}</option>`).join("")}</select><span class="service-meta">${escapeHtml(selectedService?.duration_label || "")}</span></label><label class="field">Мастер<select id="master-select">${masters.map((master) => `<option value="${master.id}" ${String(master.id) === String(masterId) ? "selected" : ""}>${escapeHtml(master.name)}</option>`).join("")}</select></label><label class="field">Дата<input id="slot-date" type="date" min="${localDateInput()}" value="${escapeHtml(booking.date)}" /></label></div>
      ${booking.stage === "slots" ? `<button class="button" data-action="load-slots" type="button">Показать свободное время</button>${slotsMarkup}` : detailsMarkup}
    </section>`;
  }

  async function loadSlots() {
    const serviceId = document.getElementById("service-select")?.value || state.booking.serviceId || state.data.services[0]?.id;
    const masterId = document.getElementById("master-select")?.value || state.booking.masterId || state.data.masters[0]?.id;
    const date = document.getElementById("slot-date")?.value || state.booking.date;
    if (!serviceId || !masterId || !date) return showToast("Выберите услугу, мастера и дату.");
    state.busy = true;
    render();
    try {
      const result = await api(`/api/slots?service_id=${encodeURIComponent(serviceId)}&master_id=${encodeURIComponent(masterId)}`);
      Object.assign(state.booking, { serviceId, masterId, date, slots: result.slots, slot: null, didSearch: true });
    } catch (error) {
      showToast(error.message);
    } finally {
      state.busy = false;
      render();
    }
  }

  async function submitBooking() {
    const name = document.getElementById("client-name")?.value.trim();
    const phone = document.getElementById("client-phone")?.value.trim();
    const slot = state.booking.slots.find((item) => String(item.id) === String(state.booking.slot));
    if (!name || name.length < 2) return showToast("Укажите имя.");
    if (!phone) return showToast("Укажите номер телефона.");
    if (!slot) return showToast("Выберите время.");
    state.busy = true;
    configureMainButton("Отправляем…", null, false);
    try {
      if (state.booking.mode === "reschedule") {
        const target = state.booking.target;
        await api(`/api/bookings/${target.id}/reschedule`, { method: "POST", body: JSON.stringify({ version: target.version, slot_id: slot.id }) });
        showToast("Запись перенесена.");
      } else {
        const result = await api("/api/bookings", {
          method: "POST",
          body: JSON.stringify({ service_id: Number(state.booking.serviceId), master_id: Number(state.booking.masterId), slot_id: Number(slot.id), client_name: name, phone }),
        });
        showToast(`Запись создана №${result.booking_id}.`);
      }
      await refreshData();
      state.booking = freshBookingState();
      state.tab = "appointments";
    } catch (error) {
      showToast(error.message);
      if (error.message.includes("уже заняли") || error.message.includes("недоступно")) {
        state.booking.stage = "slots";
        state.booking.slot = null;
        state.booking.didSearch = false;
      }
    } finally {
      state.busy = false;
      render();
    }
  }

  function freshBookingState() {
    return { mode: "new", stage: "slots", serviceId: "", masterId: "", date: localDateInput(), slots: [], slot: null, target: null, didSearch: false };
  }

  async function renderAppointments() {
    try {
      const result = await api("/api/bookings");
      const bookings = result.bookings;
      const active = bookings.filter((booking) => booking.status === "active");
      const previous = bookings.filter((booking) => booking.status !== "active");
      return `<section class="page"><p class="eyebrow">Ваш кабинет</p><h1>Мои записи</h1><div class="section"><div class="section-heading"><h2>Активные</h2></div><div class="stack">${active.map(bookingCard).join("") || emptyState("Активных записей нет", "Выберите услугу и удобное время.")}</div></div>${active.length ? `<section class="section"><div class="card"><h3>Нужна консультация?</h3><p class="service-meta">Пришлите фото волос, чтобы мастер мог подготовиться.</p><form id="photo-form" class="form-grid"><label class="field">Фото<input class="photo-input" type="file" name="photo" accept="image/*" capture="environment" required /></label><button class="small-button" type="submit">Отправить фото</button></form></div></section>` : ""}<div class="section"><div class="section-heading"><h2>Прошлые записи</h2></div><div class="stack">${previous.map(bookingCard).join("") || emptyState("История появится здесь", "После визита запись будет доступна в истории.")}</div></div></section>`;
    } catch (error) {
      return `<section class="page"><p class="eyebrow">Ваш кабинет</p><h1>Мои записи</h1><div class="notice error">${escapeHtml(error.message)}</div><button class="button section" data-action="refresh" type="button">Обновить</button></section>`;
    }
  }

  function adminBookingCard(booking) {
    return `<article class="admin-item"><div class="booking-top"><div><h3>${escapeHtml(booking.service)}</h3><p class="service-meta">${escapeHtml(booking.date)} · ${escapeHtml(booking.time)} · ${escapeHtml(booking.master_name)}</p></div><span class="badge">${booking.attendance_confirmed ? "✓ Подтвердил" : "Ожидает"}</span></div><p class="service-meta">${escapeHtml(booking.client_name)} · ${escapeHtml(booking.phone)}</p><button class="small-button" data-action="complete-booking" data-id="${booking.id}" type="button">Отметить выполненной</button></article>`;
  }

  async function loadAdminData() {
    const [bookings, slots] = await Promise.all([api("/api/admin/bookings"), api("/api/admin/slots")]);
    state.admin = { bookings: bookings.bookings, slots: slots.slots };
  }

  function renderAdmin() {
    const masters = state.data.masters;
    return `<section class="page"><p class="eyebrow">Управление студией</p><h1>Админ-панель</h1><p class="lead">Данные берутся из той же базы, что и у бота.</p>
      <details class="admin-section" open><summary>Активные записи (${state.admin.bookings.length})</summary>${state.admin.bookings.map(adminBookingCard).join("") || `<p class="service-meta">Активных записей нет.</p>`}</details>
      <details class="admin-section"><summary>Свободные окошки (${state.admin.slots.length})</summary><form id="slot-form" class="form-grid"><label class="field">Мастер<select name="master_id" required>${masters.map((master) => `<option value="${master.id}">${escapeHtml(master.name)}</option>`).join("")}</select></label><div class="form-grid two"><label class="field">Дата<input type="date" name="date" min="${localDateInput()}" required /></label><label class="field">Время<input type="time" name="time" required /></label></div><button class="small-button" type="submit">Добавить время</button></form>${state.admin.slots.map((slot) => `<div class="admin-item"><span>${escapeHtml(slot.date)} · ${escapeHtml(slot.time)} · ${escapeHtml(slot.master_name || "Мастер")}</span><button class="danger-button" data-action="delete-slot" data-id="${slot.id}" type="button">Удалить</button></div>`).join("") || `<p class="service-meta">Свободных окошек пока нет.</p>`}</details>
      <details class="admin-section"><summary>Мастера</summary><div class="stack">${masters.map((master) => `<span class="badge">${escapeHtml(master.name)}</span>`).join(" ") || "Нет мастеров"}</div><form id="master-form" class="form-grid section"><label class="field">Имя мастера<input name="name" maxlength="100" required /></label><button class="small-button" type="submit">Добавить мастера</button></form></details>
      <details class="admin-section"><summary>Цены и длительность</summary>${state.data.services.map((service) => `<form class="admin-item service-form" data-service-id="${service.id}"><strong>${escapeHtml(service.name)}</strong><div class="form-grid two"><label class="field">Цена<input name="price" value="${escapeHtml(service.price)}" maxlength="80" required /></label><label class="field">Минуты<input name="duration_minutes" type="number" min="5" max="1440" value="${service.duration_minutes}" required /></label></div><button class="small-button" type="submit">Сохранить</button></form>`).join("")}</details>
      <details class="admin-section"><summary>Акции</summary>${state.data.promos.map((promo) => `<div class="admin-item"><div><strong>${escapeHtml(promo.title)}</strong><p class="service-meta">${escapeHtml(promo.description)}</p></div><button class="danger-button" data-action="delete-promo" data-id="${promo.id}" type="button">Удалить</button></div>`).join("") || `<p class="service-meta">Акций пока нет.</p>`}<form id="promo-form" class="form-grid section"><label class="field">Заголовок<input name="title" maxlength="150" required /></label><label class="field">Описание<textarea name="description" maxlength="2000" required></textarea></label><button class="small-button" type="submit">Добавить акцию</button></form></details>
      <details class="admin-section"><summary>Рассылка клиентам</summary><form id="broadcast-form" class="form-grid"><label class="field">Сообщение<textarea name="text" maxlength="4000" required></textarea></label><button class="small-button" type="submit">Отправить рассылку</button><p class="service-meta">Сообщение получат пользователи, принявшие политику конфиденциальности.</p></form></details>
    </section>`;
  }

  function renderConsent() {
    configureMainButton("Принимаю политику", acceptConsent);
    return `<section class="page"><p class="eyebrow">Перед началом</p><h1>Конфиденциальность</h1><p class="lead">Ознакомьтесь с политикой обработки данных и подтвердите согласие, чтобы пользоваться записью.</p><div class="consent-copy">${escapeHtml(state.data.business.privacy_text || "Политика конфиденциальности доступна по запросу у мастера.")}</div>${primaryFallback("Принимаю политику", acceptConsent)}</section>`;
  }

  async function acceptConsent() {
    state.busy = true;
    configureMainButton("Сохраняем…", null, false);
    try {
      await api("/api/consent", { method: "POST", body: "{}" });
      await refreshData();
      showToast("Согласие сохранено.");
    } catch (error) {
      showToast(error.message);
    } finally {
      state.busy = false;
      render();
    }
  }

  async function refreshData() {
    state.data = await api("/api/bootstrap");
    const businessName = state.data.business?.name;
    if (businessName) {
      document.title = `${businessName} · запись`;
      const brandName = document.querySelector(".brand strong");
      if (brandName) brandName.textContent = businessName;
    }
    if (state.data.business?.instagram_url) {
      document.getElementById("instagram-link").href = state.data.business.instagram_url;
    }
  }

  function render() {
    if (!state.data) return;
    renderNavigation();
    configureMainButton(null, null);
    if (!state.data.user.agreed) {
      appRoot.innerHTML = renderConsent();
      return;
    }
    if (state.tab === "home") appRoot.innerHTML = renderHome();
    else if (state.tab === "services") appRoot.innerHTML = renderServices();
    else if (state.tab === "promos") appRoot.innerHTML = renderPromos();
    else if (state.tab === "book") appRoot.innerHTML = renderBooking();
    else if (state.tab === "admin" && state.data.user.is_admin) appRoot.innerHTML = renderAdmin();
    else if (state.tab === "appointments") {
      appRoot.innerHTML = `<div class="loading-state" role="status"><span class="loader"></span><p>Загружаем записи…</p></div>`;
      renderAppointments().then((markup) => { if (state.tab === "appointments") appRoot.innerHTML = markup; });
    } else {
      state.tab = "home";
      appRoot.innerHTML = renderHome();
    }
  }

  async function refreshCurrentData() {
    state.busy = true;
    try {
      await refreshData();
      if (state.data.user.is_admin && state.tab === "admin") await loadAdminData();
      showToast("Данные обновлены.");
    } catch (error) {
      showToast(error.message);
    } finally {
      state.busy = false;
      render();
    }
  }

  async function sendBookingAction(id, version, action, successText) {
    try {
      await api(`/api/bookings/${id}/${action}`, { method: "POST", body: JSON.stringify({ version: Number(version) }) });
      await refreshData();
      showToast(successText);
      render();
    } catch (error) { showToast(error.message); }
  }

  async function startReschedule(id) {
    try {
      const result = await api("/api/bookings");
      const target = result.bookings.find((booking) => String(booking.id) === String(id));
      if (!target) throw new Error("Запись не найдена. Обновите список.");
      const service = state.data.services.find((item) => item.name === target.service);
      if (!service) throw new Error("Услуга этой записи больше недоступна.");
      state.booking = { ...freshBookingState(), mode: "reschedule", target, serviceId: service.id, masterId: target.master_id };
      state.tab = "book";
      render();
    } catch (error) { showToast(error.message); }
  }

  async function completeBooking(id) {
    try {
      await api(`/api/admin/bookings/${id}/complete`, { method: "POST", body: "{}" });
      await loadAdminData();
      await refreshData();
      render();
      showToast("Запись отмечена выполненной.");
    } catch (error) { showToast(error.message); }
  }

  async function deleteSlot(id) {
    try {
      await api(`/api/admin/slots/${id}`, { method: "DELETE" });
      await loadAdminData();
      render();
      showToast("Окошко удалено.");
    } catch (error) { showToast(error.message); }
  }

  async function deletePromo(id) {
    try {
      await api(`/api/admin/promos/${id}`, { method: "DELETE" });
      await refreshData();
      render();
      showToast("Акция удалена.");
    } catch (error) { showToast(error.message); }
  }

  async function handleFormSubmit(event) {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    const data = new FormData(form);
    const values = Object.fromEntries(data.entries());
    try {
      if (form.id === "photo-form") {
        event.preventDefault();
        const photo = data.get("photo");
        if (!(photo instanceof File) || !photo.size) throw new Error("Выберите изображение.");
        if (photo.size > 10 * 1024 * 1024) throw new Error("Размер файла — до 10 МБ.");
        await api("/api/consultation/photo", { method: "POST", body: data });
        form.reset();
        showToast("Фото отправлено мастеру.");
      } else if (form.id === "slot-form") {
        event.preventDefault();
        await api("/api/admin/slots", { method: "POST", body: JSON.stringify({ ...values, master_id: Number(values.master_id), date: formatDate(values.date) }) });
        await loadAdminData();
        render();
        showToast("Свободное время добавлено.");
      } else if (form.id === "master-form") {
        event.preventDefault();
        await api("/api/admin/masters", { method: "POST", body: JSON.stringify(values) });
        await refreshData();
        render();
        showToast("Мастер добавлен.");
      } else if (form.classList.contains("service-form")) {
        event.preventDefault();
        await api(`/api/admin/services/${form.dataset.serviceId}`, { method: "PATCH", body: JSON.stringify({ price: values.price, duration_minutes: Number(values.duration_minutes) }) });
        await refreshData();
        render();
        showToast("Настройки услуги сохранены.");
      } else if (form.id === "promo-form") {
        event.preventDefault();
        await api("/api/admin/promos", { method: "POST", body: JSON.stringify(values) });
        await refreshData();
        render();
        showToast("Акция добавлена.");
      } else if (form.id === "broadcast-form") {
        event.preventDefault();
        if (!window.confirm("Отправить это сообщение всем клиентам, принявшим политику?")) return;
        const result = await api("/api/admin/broadcast", { method: "POST", body: JSON.stringify(values) });
        showToast(`Доставлено ${result.sent} из ${result.total}.`);
        form.reset();
      } else {
        return;
      }
    } catch (error) { showToast(error.message); }
  }

  document.addEventListener("click", async (event) => {
    const tabButton = event.target.closest("[data-tab]");
    if (tabButton) {
      const tab = tabButton.dataset.tab;
      if (tab === "admin" && !state.data.user.is_admin) return showToast("Недостаточно прав.");
      if (tab === "book") state.booking = freshBookingState();
      state.tab = tab;
      if (tab === "admin") {
        try { await loadAdminData(); } catch (error) { showToast(error.message); }
      }
      render();
      appRoot.focus({ preventScroll: true });
      return;
    }
    const button = event.target.closest("[data-action]");
    if (!button) return;
    const { action } = button.dataset;
    if (action === "primary") return runPrimary();
    if (action === "load-slots") return loadSlots();
    if (action === "choose-slot") {
      state.booking.slot = button.dataset.slot;
      render();
      const slot = state.booking.slots.find((item) => String(item.id) === String(state.booking.slot));
      configureMainButton("Продолжить", () => {
        if (!slot) return showToast("Выберите время.");
        state.booking.stage = "details";
        render();
      });
      return;
    }
    if (action === "confirm-booking") return sendBookingAction(button.dataset.id, button.dataset.version, "confirm", "Визит подтверждён.");
    if (action === "cancel-booking") {
      if (window.confirm("Отказаться от этой записи?")) return sendBookingAction(button.dataset.id, button.dataset.version, "cancel", "Запись отменена.");
      return;
    }
    if (action === "reschedule-booking") return startReschedule(button.dataset.id);
    if (action === "complete-booking") return completeBooking(button.dataset.id);
    if (action === "delete-slot") return deleteSlot(button.dataset.id);
    if (action === "delete-promo") {
      if (window.confirm("Удалить эту акцию?")) return deletePromo(button.dataset.id);
      return;
    }
    if (action === "refresh") return refreshCurrentData();
  });

  document.addEventListener("submit", handleFormSubmit);

  document.addEventListener("change", (event) => {
    if (event.target.id === "service-select" || event.target.id === "master-select" || event.target.id === "slot-date") {
      state.booking.serviceId = document.getElementById("service-select")?.value || state.booking.serviceId;
      state.booking.masterId = document.getElementById("master-select")?.value || state.booking.masterId;
      state.booking.date = document.getElementById("slot-date")?.value || state.booking.date;
      state.booking.slots = [];
      state.booking.slot = null;
      state.booking.didSearch = false;
      render();
    }
  });

  async function init() {
    if (!tg?.initData) {
      appRoot.innerHTML = `<section class="page"><p class="eyebrow">Telegram Mini App</p><h1>Откройте через Telegram</h1><div class="notice">Для защиты записи приложение получает подтверждённые данные Telegram. Откройте его по кнопке в боте.</div></section>`;
      navRoot.hidden = true;
      return;
    }
    try {
      await refreshData();
      if (state.data.user.is_admin) await loadAdminData();
      render();
    } catch (error) {
      appRoot.innerHTML = `<section class="page"><p class="eyebrow">Не удалось загрузить</p><h1>Попробуйте ещё раз</h1><div class="notice error">${escapeHtml(error.message)}</div><button class="button section" data-action="refresh" type="button">Повторить</button></section>`;
    }
  }

  init();
})();

