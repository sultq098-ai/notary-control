const state = {
  notaries: [],
  cases: [],
  filter: "all",
  search: "",
};

const statusText = {
  draft: "Черновик",
  sent: "На контроле",
  overdue: "Просрочено",
  completed: "Исполнено",
};

const docText = {
  statement: "Заявление",
  turnover: "Оборотная ведомость",
  registry: "Реестр",
  personal_file: "Личное дело",
};

const $ = (selector) => document.querySelector(selector);

function toast(message, isError = false) {
  const box = $("#toast");
  box.textContent = message;
  box.className = `toast show${isError ? " error" : ""}`;
  window.setTimeout(() => (box.className = "toast"), 3600);
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (response.status === 401) {
    location.href = "/login";
    throw new Error("Требуется вход по паролю.");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Не удалось выполнить действие.");
  return data;
}

async function loadAll() {
  const [notaries, cases, settings] = await Promise.all([
    api("/api/notaries"),
    api("/api/cases"),
    api("/api/settings"),
  ]);
  state.notaries = notaries;
  state.cases = cases;
  renderNotaries();
  renderCases();
  fillSettings(settings);
}

function renderNotaries() {
  const select = $("#caseNotary");
  select.innerHTML = `<option value="">Не выбран</option>` + state.notaries
    .map((n) => `<option value="${n.id}">${escapeHtml(n.name)} - ${escapeHtml(n.email)}</option>`)
    .join("");

  $("#notaryList").innerHTML = state.notaries.length
    ? state.notaries.map((n) => `
      <div class="mini-item">
        <div><strong>${escapeHtml(n.name)}</strong><span>${escapeHtml(n.email)}</span></div>
        <button class="danger" data-delete-notary="${n.id}" type="button">Удалить</button>
      </div>
    `).join("")
    : `<div class="empty">Список нотариусов пока пуст.</div>`;
}

function renderCases() {
  const counts = { draft: 0, sent: 0, overdue: 0, completed: 0 };
  state.cases.forEach((item) => counts[item.status]++);
  $("#summary").innerHTML = `
    <div class="metric"><strong>${state.cases.length}</strong><span>Всего</span></div>
    <div class="metric"><strong>${counts.sent}</strong><span>На контроле</span></div>
    <div class="metric"><strong>${counts.overdue}</strong><span>Просрочено</span></div>
    <div class="metric"><strong>${counts.completed}</strong><span>Исполнено</span></div>
  `;

  const q = state.search.toLowerCase();
  const items = state.cases.filter((item) => {
    const haystack = [
      item.debtor_name,
      item.creditor_name,
      item.contract_number,
      item.notary?.name,
      item.notary?.email,
    ].join(" ").toLowerCase();
    return (state.filter === "all" || item.status === state.filter) && haystack.includes(q);
  });

  $("#cases").innerHTML = items.length ? items.map(renderCase).join("") : `<div class="empty">Заявок по выбранным условиям нет.</div>`;
}

function renderCase(item) {
  const docs = item.documents.length
    ? item.documents.map((doc) => `<a href="/files/${item.id}/${doc.id}">${docText[doc.doc_type] || doc.original_name}</a>`).join("")
    : `<span class="case-sub">Документы не загружены</span>`;
  const control = item.status === "sent" || item.status === "overdue"
    ? `${formatDate(item.due_at)} (${item.days_left >= 0 ? `осталось ${item.days_left} календ. дн.` : `просрочка ${Math.abs(item.days_left)} календ. дн.`})`
    : "не запущен";
  return `
    <article class="case">
      <div class="case-head">
        <div>
          <div class="case-title">${escapeHtml(item.debtor_name)}</div>
          <div class="case-sub">Взыскатель: ${escapeHtml(item.creditor_name)}</div>
        </div>
        <span class="badge ${item.status}">${statusText[item.status] || item.status}</span>
      </div>
      <div class="details">
        <div class="detail">Нотариус<strong>${escapeHtml(item.notary?.name || "не выбран")}</strong></div>
        <div class="detail">Сумма<strong>${escapeHtml(item.amount || "-")}</strong></div>
        <div class="detail">Отправлено<strong>${formatDate(item.sent_at) || "-"}</strong></div>
        <div class="detail">Контроль<strong>${control}</strong></div>
      </div>
      ${item.comment ? `<div class="case-sub">${escapeHtml(item.comment)}</div>` : ""}
      <div class="doc-list">${docs}</div>
      <div class="actions">
        <button type="button" data-send="${item.id}">Отправить нотариусу</button>
        <button type="button" data-complete="${item.id}">Отметить исполнение</button>
        <button type="button" class="danger" data-delete-case="${item.id}">Удалить</button>
      </div>
    </article>
  `;
}

function fillSettings(settings) {
  const form = $("#settingsForm");
  Object.entries(settings).forEach(([key, value]) => {
    const field = form.elements[key];
    if (!field) return;
    if (field.type === "checkbox") field.checked = String(value) === "true";
    else field.value = value;
  });
  if (!form.elements.mail_body.value) {
    form.elements.mail_body.value = "Здравствуйте.\\n\\nНаправляю пакет документов для вынесения исполнительной надписи.\\nДолжник: {debtor_name}\\nВзыскатель: {creditor_name}\\nСумма: {amount}\\nДоговор: {contract_number}\\n\\nС уважением.";
  }
}

function formatDate(value) {
  if (!value) return "";
  const date = new Date(`${value}T00:00:00`);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString("ru-RU");
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  }[char]));
}

document.addEventListener("click", async (event) => {
  const tab = event.target.closest(".tab");
  if (tab) {
    document.querySelectorAll(".tab").forEach((item) => item.classList.remove("active"));
    document.querySelectorAll(".tab-page").forEach((item) => item.classList.remove("active"));
    tab.classList.add("active");
    document.querySelector(`#${tab.dataset.tab}Form`).classList.add("active");
  }

  const action = event.target.closest("button");
  if (!action) return;
  try {
    if (action.dataset.send) {
      await api(`/api/cases/${action.dataset.send}/send`, { method: "POST" });
      toast("Пакет отправлен, контрольный срок запущен.");
      state.cases = await api("/api/cases");
      renderCases();
    }
    if (action.dataset.complete) {
      await api(`/api/cases/${action.dataset.complete}/complete`, { method: "POST" });
      toast("Исполнение отмечено.");
      state.cases = await api("/api/cases");
      renderCases();
    }
    if (action.dataset.deleteCase && confirm("Удалить заявку и вложенные документы?")) {
      await api(`/api/cases/${action.dataset.deleteCase}`, { method: "DELETE" });
      state.cases = await api("/api/cases");
      renderCases();
    }
    if (action.dataset.deleteNotary && confirm("Удалить нотариуса из справочника?")) {
      await api(`/api/notaries/${action.dataset.deleteNotary}`, { method: "DELETE" });
      state.notaries = await api("/api/notaries");
      state.cases = await api("/api/cases");
      renderNotaries();
      renderCases();
    }
  } catch (error) {
    toast(error.message, true);
  }
});

$("#notaryForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = Object.fromEntries(new FormData(form));
  try {
    state.notaries = await api("/api/notaries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    form.reset();
    renderNotaries();
    toast("Нотариус добавлен.");
  } catch (error) {
    toast(error.message, true);
  }
});

$("#caseForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    await api("/api/cases", { method: "POST", body: new FormData(form) });
    form.reset();
    state.cases = await api("/api/cases");
    renderCases();
    toast("Заявка сохранена.");
  } catch (error) {
    toast(error.message, true);
  }
});

$("#settingsForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = Object.fromEntries(new FormData(form));
  payload.smtp_tls = form.elements.smtp_tls.checked ? "true" : "false";
  try {
    await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    form.elements.smtp_password.value = "";
    toast("Настройки почты сохранены.");
  } catch (error) {
    toast(error.message, true);
  }
});

$("#search").addEventListener("input", (event) => {
  state.search = event.target.value;
  renderCases();
});

$("#filter").addEventListener("change", (event) => {
  state.filter = event.target.value;
  renderCases();
});

loadAll().catch((error) => toast(error.message, true));
