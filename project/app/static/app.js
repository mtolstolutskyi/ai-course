const $ = (id) => document.getElementById(id);
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};

const DELIVERABLES = {
  repo_link: "посилання на репозиторій", file: "файл", report: "звіт", in_person: "особисто",
  test: "тест", comment: "коментар у завданні", other: "інше",
};
const MISSING = { deadline: "терміну", deliverable: "способу здачі", work_number: "номера роботи" };
const FLAGS = {
  date_unresolved: "Термін у тексті є, але дату з нього не вдалося порахувати: впишіть її вручну.",
  date_too_far: "Дата виходить далі ніж на пів року від публікації, тому її не прийнято: перевірте текст.",
  date_before_posted: "Дата раніша за дату публікації: перевірте, чи це справді термін.",
  forbidden_requirement_dropped: "Одну вимогу з відповіді моделі відкинуто як небезпечну (паролі, коди).",
  prompt_leak_dropped: "Частину відповіді моделі відкинуто: вона повторювала службову інструкцію, а не текст оголошення.",
};
const ORIGIN = {
  main: "основна модель", fallback: "запасна модель", cache: "з кешу", mock: "підставний провайдер (без моделі)",
  recorded: "записана відповідь (без мережі)", degraded: "спрощений режим: правила без моделі",
};
const ERRORS = {
  validation: ["Перевірте поля форми.", "Виправте поля з підказками й надішліть знову."],
  unauthorized: ["Токен не підійшов.", "Введіть правильний токен доступу."],
  not_found: ["Не знайдено.", "Оновіть сторінку: можливо, запис уже недоступний."],
  conflict: ["Дія неможлива в поточному стані.", "Оновіть сторінку й спробуйте ще раз."],
  rate_limit: ["Перевищено ліміт запитів до моделі.", "Зачекайте й повторіть."],
  user_limit: ["Забагато розборів за хвилину.", "Зачекайте, кнопка «Повторити» стане активною сама."],
  busy: ["Сервер зайнятий іншими розборами.", "Повторіть за кілька секунд."],
  budget: ["Денний ліміт витрат на модель вичерпано.", "Спробуйте завтра або додайте задачу вручну."],
  invalid_output: ["Модель повернула результат, що не пройшов перевірку.", "Спробуйте ще раз або спростіть текст."],
  timeout: ["Модель не відповіла вчасно.", "Повторіть за хвилину."],
  unavailable: ["Сервіс моделі тимчасово недоступний.", "Повторіть трохи пізніше."],
  auth: ["Сервер не має доступу до моделі.", "Це налаштування сервера: повідомте адміністратора."],
  disabled: ["Розбір моделлю зараз вимкнено.", "Додайте задачу пізніше."],
  interrupted: ["Розбір перервано перезапуском сервера.", "Надішліть оголошення ще раз."],
  internal: ["Внутрішній збій застосунку.", "Спробуйте ще раз; якщо повториться, назвіть код запиту."],
};

let config = null;
let current = null;
let busy = false;
let formKey = crypto.randomUUID();
let streamAbort = null;
const STREAM_IDLE_MS = 40000;
let retryTimer = null;

class ConnectionLost extends Error {}

async function api(path, options = {}) {
  const headers = { "Authorization": "Bearer " + $("token").value.trim(), ...(options.headers || {}) };
  if (options.body) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new ConnectionLost();
  }
  let body = null;
  try { body = await response.json(); } catch (e) { body = null; }
  return { ok: response.ok, status: response.status, body, retryAfter: Number(response.headers.get("Retry-After")) || null,
           requestId: response.headers.get("X-Request-ID") };
}

function setStatus(text) { $("status-line").textContent = text; }

function setBusy(value) {
  busy = value;
  $("send").disabled = value;
  $("progress").setAttribute("aria-busy", String(value));
  $("cancel").hidden = !value || !current;
}

function clearFieldErrors() {
  for (const name of ["subject", "posted", "text"]) {
    $(name + "-error").textContent = "";
    $(name).removeAttribute("aria-invalid");
  }
}

function fieldError(name, message) {
  const box = $(name + "-error");
  if (!box) return false;
  box.textContent = message;
  $(name).setAttribute("aria-invalid", "true");
  return true;
}

function showError(error, onRetry) {
  clearInterval(retryTimer);
  const box = $("error");
  const [human, next] = ERRORS[error.kind] || ["Щось пішло не так.", "Спробуйте ще раз."];
  const message = error.kind in ERRORS && error.message ? error.message : human;
  box.replaceChildren(el("p", message), el("p", next, "hint"));
  if (error.request_id) {
    const rid = el("p", "Код запиту: " + error.request_id + " ", "rid");
    const copy = el("button", "Копіювати", "secondary");
    copy.type = "button";
    copy.addEventListener("click", () => navigator.clipboard && navigator.clipboard.writeText(error.request_id));
    rid.append(copy);
    box.append(rid);
  }
  if (error.retryable && onRetry) {
    const retry = el("button", "Повторити");
    retry.type = "button";
    let left = Math.ceil(error.retry_after || 0);
    const tick = () => {
      retry.disabled = left > 0;
      retry.textContent = left > 0 ? `Повторити (через ${left} с)` : "Повторити";
      left -= 1;
      if (left < 0) clearInterval(retryTimer);
    };
    tick();
    if (left >= 0) retryTimer = setInterval(tick, 1000);
    retry.addEventListener("click", () => { box.hidden = true; onRetry(); });
    box.append(retry);
  }
  box.hidden = false;
}

function connectionError(onRetry) {
  showError({ kind: "connection", message: "", retryable: true }, onRetry);
  $("error").firstChild.textContent = "Немає з'єднання з сервером.";
  $("error").children[1].textContent = "Перевірте, чи запущено сервер, і повторіть. Введений текст збережено.";
}

async function login() {
  $("token-error").textContent = "";
  try {
    const r = await api("/api/ui-config");
    if (!r.ok) {
      $("token-error").textContent = r.body && r.body.error ? r.body.error.message : "Токен не підійшов.";
      $("token").setAttribute("aria-invalid", "true");
      $("app").hidden = true;
      return;
    }
    config = r.body;
  } catch (e) {
    $("token-error").textContent = "Немає з'єднання з сервером.";
    return;
  }
  $("token").removeAttribute("aria-invalid");
  sessionStorage.setItem("token", $("token").value.trim());
  $("app").hidden = false;
  $("mode").hidden = false;
  $("mode").textContent = "режим: " + config.mode;
  $("subject").replaceChildren(...config.subjects.map((s) => new Option(s.name, s.id)));
  $("text").minLength = config.text_min;
  $("text").maxLength = config.text_max;
  $("posted").max = config.posted_max;
  $("posted").min = config.posted_min;
  if (!$("posted").value) $("posted").value = config.posted_max;
  $("limits").textContent = `Обмеження: текст від ${config.text_min} до ${config.text_max} символів, одне оголошення за раз, ` +
    `дата публікації не пізніше сьогодні. До ${config.max_tasks} карток за розбір.`;
  restoreDraft();
  updateCount();
  await Promise.all([loadPlan(), loadRecent()]);
  const saved = localStorage.getItem("analysis");
  if (saved) openAnalysis(saved);
}

function updateCount() {
  if (!config) return;
  const n = $("text").value.trim().length;
  $("text-count").textContent = `${n} з ${config.text_max} символів`;
}

function saveDraft() {
  localStorage.setItem("draft", JSON.stringify({ subject: $("subject").value, posted: $("posted").value, text: $("text").value }));
}

function restoreDraft() {
  try {
    const d = JSON.parse(localStorage.getItem("draft") || "null");
    if (!d) return;
    if (d.subject) $("subject").value = d.subject;
    if (d.posted) $("posted").value = d.posted;
    if (d.text) $("text").value = d.text;
  } catch (e) { localStorage.removeItem("draft"); }
}

function validateLocal() {
  clearFieldErrors();
  let ok = true;
  const text = $("text").value.trim();
  if (text.length < config.text_min) ok = fieldError("text", `Текст закороткий: потрібно щонайменше ${config.text_min} символів.`) && false;
  if (text.length > config.text_max) ok = fieldError("text", `Текст задовгий: не більше ${config.text_max} символів.`) && false;
  const posted = $("posted").value;
  if (!posted) ok = fieldError("posted", "Вкажіть дату публікації.") && false;
  else if (posted > config.posted_max) ok = fieldError("posted", "Дата публікації не може бути в майбутньому.") && false;
  else if (posted < config.posted_min) ok = fieldError("posted", "Оголошення старше за рік.") && false;
  if (!$("subject").value) ok = fieldError("subject", "Оберіть предмет.") && false;
  return ok;
}

async function submit(event, fresh = false) {
  if (event) event.preventDefault();
  if (busy) return;
  $("error").hidden = true;
  if (!validateLocal()) {
    document.querySelector("[aria-invalid=true]").focus();
    return;
  }
  setBusy(true);
  setStatus("Надсилаю...");
  try {
    const r = await api("/api/analyses", { method: "POST", headers: { "Idempotency-Key": formKey },
      body: JSON.stringify({ subject: $("subject").value, posted: $("posted").value, text: $("text").value.trim(), fresh }) });
    if (!r.ok) {
      setBusy(false);
      setStatus("");
      const error = r.body && r.body.error ? r.body.error : { kind: "internal", request_id: r.requestId };
      if (error.kind === "validation" && error.fields) {
        let placed = false;
        for (const f of error.fields) placed = fieldError(f.field, f.message) || placed;
        if (placed) return;
      }
      showError(error, submit);
      return;
    }
    formKey = crypto.randomUUID();
    localStorage.setItem("analysis", r.body.id);
    follow(r.body);
  } catch (e) {
    setBusy(false);
    setStatus("");
    connectionError(submit);
  }
}

function showStages(stage, status) {
  const order = ["extract", "resolve", "similar"];
  $("stages").hidden = !(status === "queued" || status === "running");
  for (const li of $("stages").children) {
    const i = order.indexOf(li.dataset.stage);
    const at = order.indexOf(stage);
    li.className = at < 0 ? "" : i < at ? "done" : i === at ? "current" : "";
  }
}

async function follow(analysis) {
  current = analysis;
  $("result").replaceChildren();
  if (["done", "failed", "cancelled"].includes(analysis.status)) return finish(analysis);
  setBusy(true);
  setStatus(analysis.status === "queued" ? "У черзі..." : "Виконується...");
  showStages(analysis.stage, analysis.status);
  streamAbort = new AbortController();
  const controller = streamAbort;
  let lastId = 0;
  let stalled = false;
  let idle = null;
  const alive = () => {
    clearTimeout(idle);
    idle = setTimeout(() => { stalled = true; controller.abort(); }, STREAM_IDLE_MS);
  };
  try {
    alive();
    const response = await fetch(`/api/analyses/${analysis.id}/events`, {
      headers: { "Authorization": "Bearer " + $("token").value.trim(), "Last-Event-ID": String(lastId) },
      signal: streamAbort.signal });
    if (!response.ok) throw new ConnectionLost();
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      alive();
      buffer += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        const event = parseEvent(block);
        if (event) { lastId = event.id || lastId; handleEvent(event); }
      }
    }
  } catch (e) {
    if (e.name === "AbortError" && !stalled) { clearTimeout(idle); return; }
  }
  clearTimeout(idle);
  if (current && current.id === analysis.id && busy) {
    try {
      const r = await api(`/api/analyses/${analysis.id}`);
      if (r.ok && ["done", "failed", "cancelled"].includes(r.body.status)) finish(r.body);
      else if (r.ok) setTimeout(() => follow(r.body), 1000);
    } catch (e) {
      setBusy(false);
      setStatus("");
      showStages(null, "failed");
      connectionError(() => openAnalysis(analysis.id));
    }
  }
}

function parseEvent(block) {
  const event = { name: "message", data: "" };
  for (const line of block.split("\n")) {
    if (line.startsWith(":")) continue;
    const [key, ...rest] = line.split(":");
    const value = rest.join(":").replace(/^ /, "");
    if (key === "event") event.name = value;
    else if (key === "data") event.data += value;
    else if (key === "id") event.id = Number(value);
  }
  if (!event.data) return null;
  try { event.data = JSON.parse(event.data); } catch (e) { return null; }
  return event;
}

function handleEvent(event) {
  if (event.name === "status") {
    setStatus("Виконується...");
    showStages(event.data.stage, event.data.status);
  } else if (event.name === "result") {
    finish(event.data);
  } else if (event.name === "error") {
    finish({ ...current, status: "failed", error: event.data });
  } else if (event.name === "cancelled") {
    finish({ ...current, status: "cancelled" });
  }
}

function finish(analysis) {
  current = analysis;
  setBusy(false);
  $("stages").hidden = true;
  if (streamAbort) streamAbort.abort();
  if (analysis.status === "cancelled") {
    setStatus("Розбір скасовано. Текст у формі лишився, можна надіслати знову.");
  } else if (analysis.status === "failed") {
    setStatus("Розбір не вдався.");
    showError(analysis.error || { kind: "internal" }, submit);
  } else if (analysis.status === "done") {
    renderResult(analysis);
  }
  loadRecent();
}

async function cancel() {
  if (!current) return;
  $("cancel").disabled = true;
  try {
    const r = await api(`/api/analyses/${current.id}/cancel`, { method: "POST" });
    if (r.ok) finish(r.body);
    else if (r.body && r.body.error) showError(r.body.error);
  } catch (e) {
    connectionError(cancel);
  } finally {
    $("cancel").disabled = false;
  }
}

function deadlineText(card) {
  if (!card.deadline_date) return card.deadline_quote ? "Термін: не вдалося порахувати" : "Термін: у тексті не вказано";
  const left = card.days_left;
  const words = left === null ? "" : left < 0 ? ` (прострочено на ${-left} дн.)` : left === 0 ? " (сьогодні)" : ` (лишилося ${left} дн.)`;
  return `Термін: ${new Date(card.deadline_date).toLocaleDateString("uk-UA")}${words}`;
}

function renderResult(analysis) {
  const result = analysis.result;
  const parts = [];
  const special = ["cache", "fallback", "degraded"].includes(analysis.origin);
  const origin = el("p", "Походження: " + (ORIGIN[analysis.origin] || analysis.origin || "невідомо"), special ? "warning" : "hint");
  parts.push(origin);
  if (special) {
    const again = el("button", analysis.origin === "cache" ? "Розібрати заново без кешу" : "Спробувати основну модель ще раз", "secondary");
    again.type = "button";
    again.addEventListener("click", () => submit(null, true));
    parts.push(again);
  }
  if (result.status === "not_a_task") {
    setStatus("У тексті не знайшов завдання для здачі.");
    parts.push(el("p", "Якщо завдання там є, перевірте, чи вставлено весь текст, або додайте номер роботи й термін."));
  } else {
    setStatus(`Готово: карток ${result.tasks.length}.` + (result.status === "insufficient" ? " Деяких даних у тексті бракує." : ""));
  }
  for (const w of result.warnings) parts.push(el("p", w, "warning"));
  result.tasks.forEach((card, index) => parts.push(renderCard(analysis, card, index)));
  $("result").replaceChildren(...parts);
}

function renderCard(analysis, card, index) {
  const node = $("card-tpl").content.firstElementChild.cloneNode(true);
  node.querySelector(".card-title").textContent = card.title;
  node.querySelector(".numbers").textContent = card.work_numbers.length ? "№ " + card.work_numbers.join(", ") : "без номера";
  const deadline = node.querySelector(".deadline");
  deadline.textContent = deadlineText(card);
  if (card.deadline_quote) deadline.append(el("span", ` - з тексту: «${card.deadline_quote}»`, "quote"));
  if (card.missing.length) {
    const box = node.querySelector(".missing");
    box.hidden = false;
    box.textContent = "Даних не вистачає. У тексті немає: " + card.missing.map((m) => MISSING[m] || m).join(", ") + ". Допишіть у «Виправити картку».";
  }
  const flags = node.querySelector(".flags");
  for (const f of card.flags) flags.append(el("li", FLAGS[f] || f));
  if (!card.similar_checked) flags.append(el("li", "Схожі задачі перевірено лише за номерами робіт."));
  node.querySelector(".deliverables").textContent = "Здати: " + (card.deliverables.map((d) => DELIVERABLES[d] || d).join(", ") || "не вказано");
  const reqs = node.querySelector(".requirements");
  for (const r of card.requirements) reqs.append(el("li", r));

  const title = node.querySelector(".e-title");
  title.value = card.title;
  const date = node.querySelector(".e-date");
  date.value = card.deadline_date || "";
  date.min = analysis.posted;
  const box = node.querySelector(".e-deliverables");
  for (const [value, label] of Object.entries(DELIVERABLES)) {
    const wrap = el("label");
    const check = document.createElement("input");
    check.type = "checkbox";
    check.value = value;
    check.checked = card.deliverables.includes(value);
    wrap.append(check, " " + label);
    box.append(wrap);
  }
  node.querySelector(".e-req").value = card.requirements.join("\n");

  const similar = node.querySelector(".similar");
  const actions = node.querySelector(".actions");
  const add = el("button", "Додати в план");
  add.type = "button";
  add.addEventListener("click", () => confirmCard(analysis, card, index, null, node, add));
  if (card.similar.length) {
    similar.append(el("strong", "Схожі задачі у плані:"));
    for (const s of card.similar) {
      const reason = { same_work: "можливо, це той самий запис", deadline_changed: "можливо, перенесено термін", similar_text: "схожа за змістом" }[s.reason];
      const when = s.deadline_date ? new Date(s.deadline_date).toLocaleDateString("uk-UA") : "не вказано";
      const line = el("p", `${s.title}, термін ${when} - ${reason}`);
      similar.append(line);
      if (s.reason !== "similar_text") {
        const upd = el("button", `Оновити «${s.title}»`, "secondary");
        upd.type = "button";
        upd.addEventListener("click", () => confirmCard(analysis, card, index, s.task_id, node, upd));
        actions.append(upd);
      }
    }
  } else {
    similar.hidden = true;
  }
  actions.prepend(add);
  return node;
}

function editsOf(node, card) {
  const edits = {};
  const title = node.querySelector(".e-title").value.trim();
  if (title !== card.title) edits.title = title;
  const date = node.querySelector(".e-date").value;
  if (date && date !== card.deadline_date) edits.deadline_date = date;
  const chosen = [...node.querySelectorAll(".e-deliverables input:checked")].map((c) => c.value);
  if (chosen.join() !== card.deliverables.join()) edits.deliverables = chosen;
  const reqs = node.querySelector(".e-req").value.split("\n").map((r) => r.trim()).filter(Boolean);
  if (reqs.join("\n") !== card.requirements.join("\n")) edits.requirements = reqs;
  return edits;
}

async function confirmCard(analysis, card, index, replaceId, node, button) {
  const keyName = `confirm:${analysis.id}:${index}:${replaceId || "new"}`;
  const key = sessionStorage.getItem(keyName) || crypto.randomUUID();
  sessionStorage.setItem(keyName, key);
  const buttons = node.querySelectorAll(".actions button");
  buttons.forEach((b) => (b.disabled = true));
  node.querySelector(".edit-error").textContent = "";
  try {
    const r = await api("/api/tasks", { method: "POST", headers: { "Idempotency-Key": key },
      body: JSON.stringify({ analysis_id: analysis.id, card: index, replace_task_id: replaceId, edits: editsOf(node, card) }) });
    if (!r.ok) {
      buttons.forEach((b) => (b.disabled = false));
      sessionStorage.removeItem(keyName);
      const error = r.body && r.body.error ? r.body.error : { kind: "internal" };
      if (error.kind === "validation" && error.fields) {
        node.querySelector(".edit").open = true;
        node.querySelector(".edit-error").textContent = error.fields.map((f) => f.message).join(" ");
        return;
      }
      showError(error);
      return;
    }
    node.querySelector(".actions").replaceChildren(el("p", replaceId ? "Задачу в плані оновлено." : "Додано в план.", "added"));
    loadPlan();
  } catch (e) {
    buttons.forEach((b) => (b.disabled = false));
    connectionError(() => confirmCard(analysis, card, index, replaceId, node, button));
  }
}

async function loadPlan() {
  const r = await api("/api/tasks");
  if (!r.ok) return;
  const names = Object.fromEntries(config.subjects.map((s) => [s.id, s.name]));
  $("plan-empty").hidden = r.body.length > 0;
  $("plan").replaceChildren(...r.body.map((t) => {
    const li = el("li");
    if (t.done) li.className = "done";
    const info = el("div");
    info.append(el("span", `${t.title} - ${names[t.subject] || t.subject}`, "t"));
    let left = "без терміну", cls = "";
    if (t.deadline_date) {
      left = `до ${new Date(t.deadline_date).toLocaleDateString("uk-UA")}`;
      if (!t.done && t.days_left < 0) { left += `, прострочено на ${-t.days_left} дн.`; cls = "left-late"; }
      else if (!t.done && t.days_left <= 2) { left += `, лишилося ${t.days_left} дн.`; cls = "left-soon"; }
      else if (!t.done) left += `, лишилося ${t.days_left} дн.`;
    }
    info.append(el("div", left + (t.edited ? " · правлено" : "") + (t.done ? " · виконано" : ""), "hint " + cls));
    const toggle = el("button", t.done ? "Повернути" : "Виконано", "secondary");
    toggle.type = "button";
    toggle.addEventListener("click", async () => {
      toggle.disabled = true;
      try { await api(`/api/tasks/${t.id}`, { method: "PATCH", body: JSON.stringify({ done: !t.done }) }); }
      catch (e) { connectionError(loadPlan); }
      loadPlan();
    });
    li.append(info, toggle);
    return li;
  }));
}

async function loadRecent() {
  let r;
  try { r = await api("/api/analyses"); } catch (e) { return; }
  if (!r.ok) return;
  const status = { queued: "у черзі", running: "виконується", done: "готово", failed: "помилка", cancelled: "скасовано" };
  const names = Object.fromEntries(config.subjects.map((s) => [s.id, s.name]));
  $("recent").replaceChildren(...r.body.slice(0, 8).map((a) => {
    const li = el("li");
    li.append(el("span", `${new Date(a.created_at).toLocaleString("uk-UA")} · ${names[a.subject] || a.subject} · ${status[a.status] || a.status}` +
      (a.result ? ` · карток ${a.result.tasks.length}` : "")));
    const open = el("button", "Відкрити", "secondary");
    open.type = "button";
    open.addEventListener("click", () => openAnalysis(a.id));
    li.append(open);
    return li;
  }));
}

async function openAnalysis(id) {
  try {
    const r = await api(`/api/analyses/${id}`);
    if (!r.ok) { localStorage.removeItem("analysis"); return; }
    $("error").hidden = true;
    localStorage.setItem("analysis", id);
    follow(r.body);
  } catch (e) {
    connectionError(() => openAnalysis(id));
  }
}

const EXAMPLE = "Нагадую по боргах: ПР5 і ПР6 треба здати до п'ятниці, посилання на репозиторій кидайте в коментар до завдання. Лабораторну 8 показуєте особисто на парі 17 грудня.";

$("login-btn").addEventListener("click", login);
$("token").addEventListener("keydown", (e) => { if (e.key === "Enter") login(); });
$("form").addEventListener("submit", submit);
$("cancel").addEventListener("click", cancel);
$("example").addEventListener("click", () => { $("text").value = EXAMPLE; updateCount(); saveDraft(); $("text").focus(); });
for (const id of ["subject", "posted", "text"]) $(id).addEventListener("input", () => { saveDraft(); updateCount(); $(id + "-error").textContent = ""; $(id).removeAttribute("aria-invalid"); });
const savedToken = sessionStorage.getItem("token");
if (savedToken) { $("token").value = savedToken; login(); }
