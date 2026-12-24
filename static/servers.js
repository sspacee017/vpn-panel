"use strict";

const el = id => document.getElementById(id);
const form = el("serverForm");
const field = key => form.elements.namedItem(key);
const rows = new Map();
const stamp = new Intl.DateTimeFormat("ru", {dateStyle:"short", timeStyle:"medium"});
let editing = null;
let initial = "";
let busy = false;
let refreshing = false;
let generation = 0;
let initialized = false;

function feedback(text, tone = "") {
  el("feedback").className = tone;
  el("feedback").textContent = text;
}

function formState() {
  return JSON.stringify(Object.fromEntries(new FormData(form)));
}

function unsaved() {
  return !el("settings").hidden && initial !== formState();
}

function discard() {
  return !busy && (!unsaved() || confirm("Закрыть форму без сохранения изменений?"));
}

window.addEventListener("beforeunload", event => {
  if (unsaved()) {
    event.preventDefault();
    event.returnValue = "";
  }
});

function openForm(server, reveal = true) {
  if (!discard()) return;
  editing = server;
  form.reset();
  for (const control of form.elements) {
    control.removeAttribute("aria-invalid");
    control.removeAttribute("aria-errormessage");
    if (server && control.name) control.value = server[control.name] ?? "";
  }
  initial = formState();
  feedback("");
  el("notice").textContent = "";
  el("routeNotice").textContent = "";
  el("remove").hidden = !server;
  el("newServer").hidden = !server;
  el("formTitle").textContent = server ? server.name : "Новый сервер";
  el("settings").hidden = false;
  el("xray").open = true;
  if (reveal) {
    field("name").focus({preventScroll:true});
    el("settings").scrollIntoView({block:"start"});
  }
}

function closeForm() {
  el("settings").hidden = true;
  el("newServer").hidden = false;
  (rows.get(editing?.id)?.edit || el("newServer")).focus();
  editing = null;
}

function make(tag, text, css) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (css) node.className = css;
  return node;
}

function makeRow(id) {
  function link(path, label) {
    const a = make("a", label);
    a.href = fleet.scoped(path, id);
    return a;
  }
  const row = make("article", "", "node panel");
  const title = link("/");
  const info = make("span");
  const label = make("div", "", "node-info");
  label.append(title, info);
  const state = make("span");
  const time = make("time");
  const health = make("div", "", "node-health");
  health.append(state, time);
  const edit = make("button", "Настроить");
  edit.type = "button";
  const actions = make("div", "", "node-actions");
  actions.append(link("/tools?tab=load","Нагрузка"), link("/#profiles","Профили"), link("/manage","Добавить профиль"), edit);
  row.append(label, health, actions);
  el("nodes").append(row);
  return {row,title,info,state,time,edit};
}

function renderNodes(servers) {
  const ids = new Set(servers.map(s => s.id));
  for (const [id, entry] of rows) {
    if (!ids.has(id)) {
      entry.row.remove();
      rows.delete(id);
    }
  }
  for (const server of servers) {
    if (!rows.has(server.id)) rows.set(server.id, makeRow(server.id));
    const {row,title,info,state,time,edit} = rows.get(server.id);
    row.setAttribute("aria-label",server.name);
    title.textContent = server.name;
    info.textContent = [server.provider,server.host].filter(Boolean).join(" · ");
    state.className = "signal " + (server.online ? server.issue ? "warn" : "good" : server.issue ? "bad" : "warn");
    state.textContent = server.issue || (server.online ? "На связи" : server.time ? "Нет свежего замера" : "Ждём первый замер");
    time.textContent = server.time ? "Последний замер " + stamp.format(server.time * 1000) : "";
    edit.setAttribute("aria-label","Настроить сервер «" + server.name + "»");
    edit.onclick = () => openForm(server);
  }
  el("summary").textContent = servers.length ? "На связи " + servers.filter(s => s.online).length + " из " + servers.length : "";
  el("empty").hidden = !!servers.length;
  el("refresh").hidden = !servers.length;
  el("newServer").disabled = busy;
  el("pollError").textContent = "";
  if (initialized) return;
  initialized = true;
  const query = new URLSearchParams(location.search);
  const target = servers.find(s => s.id === query.get("edit"));
  if (query.has("edit") || query.has("new")) {
    history.replaceState(null,"","/servers");
    if (query.has("edit") && !target) {
      el("notice").textContent = "Сервер уже отключён. Обновите список или добавьте его заново.";
      return;
    }
  }
  if (target || !servers.length || query.get("new") === "1") openForm(target || null, servers.length > 0);
}

function stale() {
  el("pollError").textContent = "Не удалось обновить список. Проверьте подключение к панели.";
  el("summary").textContent = "";
  el("refresh").hidden = false;
  for (const {state} of rows.values()) {
    state.className = "signal warn";
    state.textContent = "Нет свежих данных";
  }
}

async function refresh() {
  if (refreshing) return;
  const revision = ++generation;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 9500);
  refreshing = true;
  el("refresh").disabled = true;
  try {
    const response = await fetch("/api/servers", {signal:controller.signal});
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (revision === generation) renderNodes(data.servers);
  } catch {
    if (revision === generation) stale();
  } finally {
    clearTimeout(timeout);
    if (revision === generation) {
      refreshing = false;
      el("refresh").disabled = false;
    }
  }
}

fleet.ready.then(data => {
  if (data) renderNodes(data.servers);
  else stale();
  el("refresh").disabled = false;
  setInterval(() => { if (!document.hidden) refresh(); }, 10000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  window.addEventListener("pageshow", event => { if (event.persisted) refresh(); });
});

const messages = {
  invalid:"Проверьте адрес, порт, пути и шаблоны маршрутов.",
  duplicate:"Такое имя или подключение уже есть.",
  ssh:"Не удалось подключиться по SSH. Проверьте адрес, ключ, known_hosts и наличие Python 3.",
  config:"SSH работает. Проверьте команду запуска Xray, метку VLESS и права на чтение конфигурации.",
  demo:"В деморежиме панель не подключается к серверам и не сохраняет настройки.",
  busy:"Дождитесь завершения операции на сервере.",
  conflict:"Настройки уже изменились. Закройте форму и откройте сервер заново, чтобы увидеть актуальные данные."
};

function invalid(key, text) {
  const input = field(key);
  const details = input.closest("details");
  if (details) details.open = true;
  input.setAttribute("aria-invalid","true");
  input.setAttribute("aria-errormessage","feedback");
  feedback(text,"error");
  input.focus();
  input.setCustomValidity(text);
  input.reportValidity();
  input.setCustomValidity("");
  return false;
}

function hostValid(value) {
  if (value.includes(":")) {
    const address = value.startsWith("[") ? value : "[" + value + "]";
    try {
      return new URL("https://" + address).hostname.startsWith("[") && /^\[[a-f\d:.]+\]$/i.test(address);
    } catch { return false; }
  }
  if (/^[\d.]+$/.test(value)) {
    const parts = value.split(".");
    return parts.length === 4 && parts.every(p => /^(0|[1-9]\d{0,2})$/.test(p) && Number(p) <= 255);
  }
  if (/[^\x00-\x7F]/.test(value)) {
    if (!/^[\p{L}\p{M}\p{N}.-]+$/u.test(value)) return false;
    try { value = new URL("https://" + value).hostname; }
    catch { return false; }
  }
  return value.length <= 253 && value.replace(/\.$/,"").split(".").every(
    label => /^[a-z\d](?:[a-z\d-]{0,61}[a-z\d])?$/i.test(label));
}

function validateRoutes(routes) {
  const names = new Set();
  const templates = new Set();
  for (const [i,line] of routes.split("\n").entries()) {
    if (!line.trim()) continue;
    const fail = text => invalid("routes","Строка " + (i + 1) + ". " + text);
    const split = line.indexOf("|");
    const name = line.slice(0,split).trim();
    const template = line.slice(split+1).trim();
    if (split < 1 || !name || !template.startsWith("vless://{id}@")) {
      return fail("Укажите название и шаблон через |. Шаблон должен начинаться с vless://{id}@.");
    }
    const authority = template.slice("vless://{id}@".length).split(/[/?#]/,1)[0];
    const colon = authority.lastIndexOf(":");
    const port = authority.slice(colon+1);
    if (colon < 1 || !hostValid(authority.slice(0,colon)) || !/^\d+$/.test(port) || +port < 1 || +port > 65535) {
      return fail("После @ укажите адрес и порт маршрута.");
    }
    if (/[\s#]/.test(template) || template.indexOf("{id}",9) !== -1) return fail("Проверьте пробелы, {id} и имя после #.");
    const flows = new URLSearchParams(template.split("?").slice(1).join("?")).getAll("flow");
    if (flows.length > 1 || (flows[0] && flows[0] !== "xtls-rprx-vision")) return fail("Проверьте значение flow. Поддерживается xtls-rprx-vision или пустое поле.");
    if (names.has(name.toLowerCase()) || templates.has(template)) return fail("Название или шаблон маршрута уже встречались.");
    names.add(name.toLowerCase());
    templates.add(template);
  }
  return true;
}

function validate(body) {
  if (!body.name) return invalid("name","Введите название сервера.");
  if (!hostValid(body.host)) return invalid("host","Укажите IP-адрес или домен без протокола и порта.");
  if (!/^\d+$/.test(body.port) || +body.port < 1 || +body.port > 65535) return invalid("port","Укажите порт от 1 до 65535.");
  if (!/^[a-z_][\w.-]*$/i.test(body.user)) return invalid("user","Укажите пользователя SSH без адреса сервера.");
  if (body.identity && !/^~?\/.+/.test(body.identity)) return invalid("identity","Укажите путь к ключу, начиная с / или ~/. Содержимое ключа вводить не нужно.");
  const path = value => /^\/[\p{L}\p{N}_./+-]+$/u.test(value) && !value.split("/").includes("..");
  if (!path(body.config) || !body.config.endsWith(".json")) return invalid("config","Укажите полный путь к файлу .json на VPS.");
  if (!path(body.binary)) return invalid("binary","Укажите полный путь к исполняемому файлу Xray на VPS.");
  if (!/^\w[\w.@-]*\.service$/.test(body.unit)) return invalid("unit","Укажите полное имя сервиса, например xray.service.");
  if (new Blob([JSON.stringify(body)]).size > 32768) return invalid("routes","Слишком много данных в форме. Сократите список маршрутов.");
  return validateRoutes(body.routes);
}

// A pasted VLESS link should never send its client ID or profile name to the registry.
field("routes").addEventListener("paste", event => {
  const links = event.clipboardData?.getData("text/plain");
  if (!links || !/vless:\/\//i.test(links)) return;
  event.preventDefault();
  const area = field("routes");
  const before = area.value.slice(0,area.selectionStart);
  let number = before.split("\n").length;
  const replacement = [];
  for (const line of links.trim().split(/\r?\n/)) {
    if (!line.trim()) continue;
    const match = line.trim().match(/^(?:(.*?)\s*\|\s*)?vless:\/\/[^@\s]+@([^#\s]+)(?:#.*)?$/i);
    if (!match || match[1]?.includes("://") || match[2].split(/[/?]/,1)[0].includes("@")) {
      invalid("routes","Проверьте ссылку VLESS и вставьте по одному маршруту на строку.");
      return;
    }
    const hasPrefix = !replacement.length && /\|\s*$/.test(before);
    const prefix = hasPrefix ? "" : (match[1] || "Маршрут " + number) + " | ";
    replacement.push(prefix + "vless://{id}@" + match[2]);
    number++;
  }
  area.setRangeText(replacement.join("\n"),area.selectionStart,area.selectionEnd,"end");
  area.dispatchEvent(new Event("input",{bubbles:true}));
  el("routeNotice").textContent = "Шаблон вставлен. Проверьте название, адрес и параметры маршрута.";
});

async function send(operation) {
  if (busy) return;
  const body = {id:editing?.id, revision:editing?.revision, operation};
  if (operation === "remove") {
    if (!editing || !confirm("Отключить «" + editing.name + "» от панели? Профили на VPS останутся, история исчезнет из обзора.")) return;
  } else {
    for (const [k,v] of new FormData(form)) body[k] = v.trim();
    if (!validate(body)) return;
    const changed = editing && (body.host.toLowerCase() !== editing.host.toLowerCase() ||
      +body.port !== +editing.port || ["config","unit","tag"].some(k => body[k] !== editing[k]));
    if (operation === "save" && changed &&
        !confirm("Изменились адрес или настройки Xray. Начать отдельную историю для этого подключения? Прежняя история исчезнет из обзора.")) return;
  }
  feedback(operation === "check" ? "Проверяем SSH и Xray…" : operation === "remove" ? "Отключаем сервер…" : "Сохраняем…", "tool-lead");
  busy = true;
  const controls = [...form.elements];
  el("newServer").disabled = true;
  controls.forEach(c => c.disabled = true);
  try {
    const response = await fetch("/api/servers", {method:"POST", headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    if (operation === "check") {
      const stats = result.stats ? "Статистика доступна." : "Проверьте StatsService и счётчики пользователей.";
      feedback("SSH работает. Профилей VLESS — " + result.count + ". " + stats, result.stats ? "good" : "warn");
      return;
    }
    closeForm();
    el("notice").textContent = operation === "remove" ? "Сервер отключён от панели." : "Сервер «" + body.name + "» сохранён.";
    el("notice").className = "good";
    refreshing = false;
    await refresh();
  } catch (error) {
    feedback(messages[error.message] || "Панель не ответила. Проверьте состояние сервера перед повторной попыткой.", "error");
  } finally {
    busy = false;
    el("newServer").disabled = false;
    controls.forEach(c => c.disabled = false);
  }
}

form.addEventListener("input",event => {
  for (const control of form.querySelectorAll("[aria-invalid]")) {
    control.removeAttribute("aria-invalid");
    control.removeAttribute("aria-errormessage");
  }
  feedback("");
  if (event.target === field("routes")) el("routeNotice").textContent = "";
});
el("newServer").onclick = () => openForm(null);
el("refresh").onclick = refresh;
el("cancel").onclick = () => { if (discard()) closeForm(); };
el("remove").onclick = () => send("remove");
el("check").onclick = () => send("check");
form.onsubmit = event => {event.preventDefault(); send("save");};
