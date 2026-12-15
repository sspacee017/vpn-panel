"use strict";

const el = id => document.getElementById(id);
const form = el("serverForm");
let editing = null;

function openForm(server) {
  editing = server;
  form.reset();
  for (const [k,v] of Object.entries(server || {})) {
    if (form.elements.namedItem(k)) form.elements.namedItem(k).value = v;
  }
  el("feedback").textContent = "";
  el("remove").hidden = !server;
  el("formTitle").textContent = server ? server.name : "Новый сервер";
  el("settings").hidden = false;
  form.elements.namedItem("name").focus();
  el("settings").scrollIntoView({block:"nearest"});
}

function renderNodes(data) {
  el("nodes").replaceChildren();
  if (!data) return;
  for (const server of data.servers) {
    const row = document.createElement("article");
    row.className = "node panel";
    const title = document.createElement("a");
    title.textContent = server.name;
    title.href = fleet.scoped("/", server.id);
    const info = document.createElement("span");
    info.textContent = [server.provider,server.host].filter(Boolean).join(" · ");
    const state = document.createElement("span");
    state.className = "signal " + (server.online && !server.issue ? "good" : "warn");
    state.textContent = server.issue || (server.online ? "На связи" : "Ждём замер");
    const time = document.createElement("time");
    time.textContent = server.time ? new Date(server.time * 1000).toLocaleString("ru") : "—";
    const edit = document.createElement("button");
    edit.textContent = "Настроить";
    edit.onclick = () => openForm(server);
    row.append(title, info, state, time, edit);
    el("nodes").append(row);
  }
  el("empty").hidden = !!data.servers.length;
}
fleet.ready.then(data => {
  if (!data) return;
  renderNodes(data);
  if (!data.servers.length) openForm(null);
  setInterval(async () => {
    if (document.hidden || !el("settings").hidden || el("nodes").contains(document.activeElement)) return;
    try {
      const result = await fetch("/api/servers");
      if (result.ok && el("settings").hidden) renderNodes(await result.json());
    } catch { el("empty").hidden = false; el("empty").textContent = "Не удалось обновить состояние серверов."; }
  }, 10000);
});

const messages = {
  invalid:"Проверьте адрес, порт, пути и шаблоны маршрутов.",
  duplicate:"Такое имя или подключение уже есть.",
  ssh:"Не удалось подключиться по SSH. Проверьте адрес, ключ, known_hosts и наличие Python 3.",
  config:"Проверьте файл Xray, метку VLESS и права на чтение.",
  demo:"В деморежиме панель не подключается к серверам и не сохраняет настройки.",
  busy:"Дождитесь завершения операции на сервере."
};
async function send(operation) {
  if (operation !== "remove" && !form.reportValidity()) return;
  if (operation === "remove" && !confirm("Отключить «" + editing.name + "» от панели? Профили на VPS останутся, история исчезнет из обзора.")) return;
  if (operation === "save" && editing && ["host","port","config","unit","tag"].some(k => String(editing[k]) !== form.elements.namedItem(k).value.trim()) &&
      !confirm("Изменились адрес или настройки Xray. Начать отдельную историю для этого подключения? Прежняя история исчезнет из обзора.")) return;
  const body = {...Object.fromEntries(new FormData(form)), id:editing?.id, operation};
  const feedback = el("feedback");
  feedback.textContent = operation === "check" ? "Проверяем подключение…" : "Сохраняем…";
  feedback.className = "tool-lead";
  const buttons = document.querySelectorAll("button");
  buttons.forEach(b => b.disabled = true);
  try {
    const response = await fetch("/api/servers", {method:"POST", headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    if (operation !== "check") return location.reload();
    feedback.className = "good";
    feedback.textContent = "SSH работает. Профилей VLESS — " + result.count + ". " + (result.stats ? "Статистика доступна." : "Проверьте StatsService и счётчики пользователей.");
  } catch (error) {
    feedback.className = "error";
    feedback.textContent = messages[error.message] || "Не удалось выполнить запрос.";
  } finally { buttons.forEach(b => b.disabled = false); }
}
el("newServer").onclick = () => openForm(null);
el("cancel").onclick = () => el("settings").hidden = true;
el("remove").onclick = () => send("remove");
el("check").onclick = () => send("check");
form.onsubmit = event => {event.preventDefault(); send("save");};
