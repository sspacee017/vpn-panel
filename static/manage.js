"use strict";

const byId = id => document.getElementById(id);
const form = byId("createProfile");
const download = byId("download");
const message = byId("provisionMessage");
const confirmation = byId("confirmed");
let fileUrl;
let busy = false;

const errors = {
  invalid: "Проверьте имя и маршрут. Используйте имя без ссылок и ключей.",
  confirm: "Подтвердите перезапуск выбранного сервиса.",
  busy: "Уже выполняется добавление. Дождитесь окончания операции.",
  ssh: "SSH не подтвердил операцию. Для повторной попытки откройте запись в списке ниже.",
  remote: "Скрипт добавления завершился с ошибкой на VPS. Проверьте незавершённую запись перед повтором.",
  config: "Конфигурация сервиса изменилась или недоступна. Проверьте её перед повтором.",
  template: "Шаблон Happ для этого маршрута недоступен или больше не соответствует VPS.",
  validation: "Xray отклонил конфигурацию при проверке. Рабочий сервис не перезапускался.",
  rolled_back: "Сервис не запустился с новым профилем. Предыдущая конфигурация восстановлена.",
  recovery: "Не удалось подтвердить восстановление сервиса. Проверьте состояние Xray на VPS.",
  not_active: "Профиля пока нет в работающей конфигурации Xray."
};

function status(text, failed = false) {
  byId("provisionResult").hidden = false;
  message.textContent = text;
  message.classList.toggle("error", failed);
}

function clearDownload() {
  if (fileUrl) URL.revokeObjectURL(fileUrl);
  fileUrl = undefined;
  download.hidden = true;
  download.removeAttribute("href");
}

function updateButtons() {
  byId("submitProfile").disabled = busy || !byId("route").options.length;
  for (const button of byId("managedProfiles").querySelectorAll("button")) button.disabled = busy;
}

async function listProfiles() {
  const response = await fetch(fleet.scoped("/api/managed"));
  if (!response.ok) throw new Error();
  const {routes, profiles} = await response.json();
  const select = byId("route");
  if (!routes.length) status("Добавьте шаблон Happ в настройках сервера.",true);
  const current = select.value;
  select.replaceChildren(...routes.map(route => new Option(route.name, route.id)));
  if (routes.some(route => route.id === current)) select.value = current;
  const routeLabels = new Map(routes.map(route => [route.id, route.name]));
  const pending = profiles.filter(profile => !profile.ready);
  byId("pendingProfiles").hidden = !pending.length;
  byId("managedProfiles").replaceChildren(...pending.map(profile => {
    const row = document.createElement("li");
    const detail = document.createElement("div");
    const name = document.createElement("strong");
    name.textContent = profile.name;
    const metadata = document.createElement("span");
    metadata.textContent = routeLabels.get(profile.route) ?? "";
    detail.append(name, metadata);
    const action = document.createElement("button");
    action.type = "button";
    action.textContent = "Повторить";
    action.setAttribute("aria-label", action.textContent + " · " + profile.name);
    action.addEventListener("click", () => {
      if (window.confirm("Перезапустить выбранный сервис Xray и повторить добавление профиля?")) {
        provision({id:profile.id, operation:"add", confirmed:true});
      }
    });
    row.append(detail, action);
    return row;
  }));
  updateButtons();
}

async function provision(payload) {
  if (busy) return;
  busy = true;
  byId("server").disabled = true;
  updateButtons();
  clearDownload();
  status(payload.operation === "download" ? "Готовим файл Happ" : "Xray проверяет конфигурацию и добавляет профиль");
  byId("provisionResult").scrollIntoView({block:"nearest"});
  try {
    const response = await fetch(fleet.scoped("/api/provision"), {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)
    });
    if (!response.ok) {
      const result = await response.json();
      status(errors[result.error] ?? "Не удалось выполнить операцию. Проверьте состояние VPS.", true);
      return;
    }
    fileUrl = URL.createObjectURL(await response.blob());
    download.href = fileUrl;
    download.hidden = false;
    status("Файл готов. Импортируйте ссылку из файла в Happ.");
    if (payload.operation === "add" && payload.name) form.reset();
    download.focus();
  } catch {
    status("Панель не получила ответ. Проверьте запись профиля в списке ниже перед повтором.", true);
  } finally {
    confirmation.checked = false;
    busy = false;
    byId("server").disabled = false;
    updateButtons();
    await listProfiles().catch(() => {});
  }
}

form.addEventListener("submit", event => {
  event.preventDefault();
  const name = byId("name").value.trim();
  if (!name) {
    status("Введите имя профиля.", true);
    byId("name").focus();
    return;
  }
  const id = "panel-" + Array.from(crypto.getRandomValues(new Uint8Array(12)),
    byte => byte.toString(16).padStart(2, "0")).join("");
  provision({id, operation:"add", name, route:byId("route").value, confirmed:confirmation.checked});
});

fleet.ready.then(() => {
  if (fleet.scope === "all") return status("Сначала выберите сервер.");
  listProfiles().catch(() => status("Не удалось загрузить маршруты. Обновите страницу.",true));
});
