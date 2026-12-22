"use strict";

const byId = id => document.getElementById(id);
const clock = new Intl.DateTimeFormat("ru", {hour:"2-digit", minute:"2-digit", second:"2-digit"});
const shortClock = new Intl.DateTimeFormat("ru", {hour:"2-digit", minute:"2-digit"});
const shortDate = new Intl.DateTimeFormat("ru", {day:"2-digit", month:"2-digit"});
const calendarDate = new Intl.DateTimeFormat("ru", {dateStyle:"short"});
const fullDate = new Intl.DateTimeFormat("ru", {dateStyle:"medium", timeStyle:"medium"});
const units = ["Б", "КиБ", "МиБ", "ГиБ", "ТиБ", "ПиБ"];
const intervals = {
  hour: ["за час", "1 мин"], day: ["за сутки", "15 мин"], week: ["за неделю", "1 ч"]
};
const limits = {left:56, right:9, top:10, bottom:26};
const statuses = {
  paused:["Доступ приостановлен", "warn"], unavailable:["Нет данных", ""], disabled:["Нет данных", ""], waiting:["Нет данных", ""],
  recent:["Недавно активен", "fresh"], quiet:["Нет свежего трафика", ""]
};
let dashboard;
const initialPeriod = new URLSearchParams(location.search).get("period");
let period = Object.hasOwn(intervals,initialPeriod) ? initialPeriod : "day";
let selection = new URLSearchParams(location.search).get("profile") || "all";
let activeOnly = false;
let pending;
let editing;
let editBusy = false;
let existingUrl;
let existingLink;
const editor = byId("editDialog");
const editorErrors = {
  blocked: "Доступ приостановлен. Проверьте ограничения профиля.",
  conflict: "Настройки сервера изменились. Обновите страницу.",
  invalid: "Проверьте имя и маршрут. Используйте имя без ссылок и ключей.",
  template: "Шаблон Happ больше не соответствует маршруту профиля.",
  not_active: "Профиля нет в работающей конфигурации Xray.",
  config: "Конфигурация Xray изменилась или недоступна.",
  busy: "Уже выполняется другая операция с профилем.",
  validation: "Xray отклонил изменение при проверке конфигурации.",
  rolled_back: "Сервис не запустился с изменением. Предыдущая конфигурация восстановлена.",
  recovery: "Панель не смогла подтвердить восстановление Xray. Проверьте состояние сервиса.",
  still_active: "Профиль всё ещё есть в конфигурации Xray."
};
let cursor = null;
const plot = byId("plot");

function label(id, value) { byId(id).textContent = value; }

function bytes(value) {
  if (value == null) return "—";
  const exponent = value ? Math.min(units.length - 1, Math.floor(Math.log(value) / Math.log(1024))) : 0;
  return new Intl.NumberFormat("ru", {maximumFractionDigits: exponent ? 1 : 0})
    .format(value / 1024 ** exponent) + "\u00a0" + units[exponent];
}

function setSignal(element, [value, tone]) {
  element.textContent = value;
  element.className = "signal" + (tone ? " " + tone : "");
}

function setDate(element, seconds, format) {
  element.textContent = seconds == null ? "—" : format.format(seconds * 1000);
  if (seconds == null) {
    element.removeAttribute("datetime");
    element.removeAttribute("title");
  } else {
    element.dateTime = new Date(seconds * 1000).toISOString();
    element.title = fullDate.format(seconds * 1000);
  }
}

function speed(rate) {
  if (rate == null) return "—";
  const bits = rate * 8;
  return new Intl.NumberFormat("ru",{maximumFractionDigits:1}).format(bits >= 1e6 ? bits/1e6 : bits/1e3)
    + (bits >= 1e6 ? " Мбит/с" : " Кбит/с");
}

function renderServers(servers) {
  const panel = byId("serverStrip");
  const current = document.activeElement?.dataset.node;
  panel.hidden = !servers.length || (servers.length === 1 && fleet.scope === "all" && !servers[0].alerts.length && !servers[0].issue);
  if (panel.hidden) return;
  const max = Math.max(1,...servers.map(s => s.total || 0));
  const links = servers.map(server => {
    const item = make("a",null,"strip-item");
    item.dataset.node = server.id;
    item.href = fleet.scope === "all" ? fleet.scoped("/?period="+period,server.id) : fleet.scoped("/tools?tab=load");
    const header = make("span", null, "strip-heading");
    const signal = make("span");
    const warning = server.issue || (server.alerts.length ? "Высокая нагрузка · " + server.alerts.join(", ") : "");
    setSignal(signal,[server.name,!server.online ? "bad" : warning ? "warn" : "good"]);
    header.append(signal,make("strong",bytes(server.total)));
    const meter = make("meter");
    meter.max = max;
    meter.value = server.total || 0;
    meter.setAttribute("aria-label","Трафик относительно самого загруженного сервера");
    const caption = make("span",null,"strip-detail");
    const activity = server.measured ? "Активны " + server.recent + " из " + server.count : server.count ? "Нет замеров" : "Нет профилей";
    caption.append(make("span",warning || activity,warning ? "warn" : ""),make("span",speed(server.rate)));
    item.append(header,meter,caption);
    return item;
  });
  panel.replaceChildren(...links);
  links.find(a => a.dataset.node === current)?.focus({preventScroll:true});
}

function render(data) {
  selection = data.selection;
  renderServers(data.by_server);
  const url = new URL(location.href);
  if (selection === "all") url.searchParams.delete("profile");
  else url.searchParams.set("profile",selection);
  if (url.href !== location.href) history.replaceState(null,"",url);
  label("directions",data.rate_down == null ? "Приём и передача" : "↓ " + speed(data.rate_down) + "   ↑ " + speed(data.rate_up));
  label("rate", speed(data.rate));
  const {health, profiles, services} = data;
  label("profileCount", profiles.length);
  const measured = profiles.filter(profile => profile.state === "ok").length;
  const recent = profiles.filter(profile => profile.recent).length;
  label("recentCount", measured ? recent : "—");
  label("metricPeriod", intervals[data.period][0]);
  label("trafficTotal", bytes(data.total));
  const source = [...profiles, ...services].find(p => p.id === data.selection);
  const sourceName = source ? source.server + " · " + source.name : byId("server").selectedOptions[0]?.text + " · Все профили";
  byId("speedLink").href = fleet.scoped("/tools?tab=load",source?.sid || fleet.scope);
  label("trafficSource", sourceName);
  byId("trafficSource").title = sourceName;
  setSignal(byId("vpsStatus"), ["На связи " + health.online + " из " + health.count,
    health.online === health.count ? "good" : "warn"]);
  byId("sshStatus").hidden = true;
  const coverage = "Замеры по " + measured + " из " + profiles.length + " профилей";
  setSignal(byId("collectionStatus"), {
    ok:[coverage, "good"], partial:[coverage, "warn"],
    down:[health.ssh === "down" ? "Синхронизация приостановлена" : "Нет свежих замеров", "bad"],
    waiting:["Ожидаем замеры", ""]
  }[health.collection]);
  if (health.issues.length) {
    byId("sshStatus").hidden = false;
    setSignal(byId("sshStatus"), [health.issues.join(" · "), "warn"]);
  }
  const sameDay = health.success != null && calendarDate.format(health.success * 1000) === calendarDate.format(data.now * 1000);
  setDate(byId("updated"), health.success, sameDay ? clock : fullDate);
  byId("collectionStatus").title = "Опрос по SSH каждые " + data.interval + " с.";
  label("bucketNote", "Шаг " + intervals[data.period][1]);
  const options = [new Option(services.length ? "Все источники" : "Все профили", "all"),
    ...[...profiles, ...services].map(p => new Option(fleet.scope === "all" ? p.server + " · " + p.name : p.name, p.id))];
  const picker = byId("selection");
  if (options.length !== picker.length || options.some((o,i) => o.value !== picker[i].value || o.text !== picker[i].text))
    picker.replaceChildren(...options);
  byId("selection").value = selection;
  renderProfileTraffic(source, data.settings);
  for (const button of document.querySelectorAll("[data-period]")) {
    button.setAttribute("aria-pressed", String(button.dataset.period === period));
  }
  renderTable();
  drawChart();
}

function renderProfileTraffic(source, settings) {
  const details = byId("profileTraffic");
  details.hidden = !source;
  byId("chartLegend").classList.toggle("has-profile", Boolean(source));
  byId("profileDown").hidden = !source;
  byId("profileUp").hidden = !source;
  if (!source || details.dataset.profile !== source.id) details.open = false;
  if (!source) return;
  details.dataset.profile = source.id;
  label("trafficProfileName", source.name);
  label("profileDown", bytes(source.down));
  label("profileUp", bytes(source.up));
  setDate(byId("profileSeen"), source.seen, fullDate);
  const routes = byId("trafficRoutes");
  const names = settings?.routes.map(route => route.name) ?? [];
  routes.replaceChildren(...(names.length ? names : [source.transport]).map(name => make("li", name)));
}

function updateDiagnosticLink() {
  const link = byId("openDiagnostic");
  const route = byId("editRoute").value;
  link.hidden = !route || editing?.restricted;
  if (route) link.href = "/tools?" + new URLSearchParams({tab:"routes", server:editing.sid, profile:editing.id, route});
}

function selectProfile(key) {
  selection = key;
  refresh();
}

document.addEventListener("pointerdown", event => {
  const details = byId("profileTraffic");
  if (details.open && !details.contains(event.target)) details.open = false;
});
byId("profileTraffic").addEventListener("keydown", event => {
  if (event.key !== "Escape" || !event.currentTarget.open) return;
  event.currentTarget.open = false;
  event.currentTarget.querySelector("summary").focus();
});

function make(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function renderTable() {
  if (!dashboard) return;
  const search = byId("search").value.trim().toLocaleLowerCase("ru");
  const matches = p => (p.name + " " + p.server + " " + p.transport).toLocaleLowerCase("ru").includes(search);
  const rows = accessControls.filter(dashboard.profiles).filter(p => matches(p) && (!activeOnly || p.recent));
  const sort = byId("sortProfiles").value;
  const compare = (a,b) => a.localeCompare(b,"ru",{numeric:true});
  const amount = p => p.down == null ? -1 : p.down + p.up;
  if (sort === "name") rows.sort((a,b) => compare(a.name,b.name));
  else if (sort === "default") rows.sort((a,b) => compare(a.server,b.server));
  else if (sort === "total") rows.sort((a,b) => amount(b)-amount(a));
  else rows.sort((a,b) => (b[sort] ?? -1) - (a[sort] ?? -1));
  accessControls.prepare(rows);
  const activeEdit = document.activeElement?.dataset.editId;
  const activeTraffic = document.activeElement?.dataset.trafficId;
  const nextRows = rows.map(profile => {
    const row = make("tr");
    const profileName = make("button", profile.name, "profile-name");
    profileName.type = "button";
    profileName.dataset.trafficId = profile.id;
    profileName.setAttribute("aria-label", "Трафик профиля «" + profile.name + "»");
    profileName.setAttribute("aria-controls", "traffic");
    profileName.addEventListener("click", () => {
      selectProfile(profile.id);
      byId("traffic").scrollIntoView({block:"start"});
    });
    row.insertCell().append(profileName);
    row.append(make("td", profile.server));
    row.cells[1].append(make("small",profile.transport));
    row.cells[1].dataset.label = "Сервер";
    const status = make("span");
    const key = profile.state === "ok" ? (profile.recent ? "recent" : "quiet") : profile.state;
    setSignal(status, statuses[key] ?? statuses.unavailable);
    const statusCell = row.insertCell();
    statusCell.append(status);
    if (profile.state === "ok") {
      const rate = make("small",speed(profile.rate));
      rate.title = "↓ " + speed(profile.rate_down) + " · ↑ " + speed(profile.rate_up);
      statusCell.append(rate);
    }
    if (profile.state !== "ok" && profile.state !== "paused") {
      if (profile.state === "disabled") statusCell.append(make("small", "Нет счётчиков профиля"));
      const measurement = make("small");
      const date = make("time");
      setDate(date, profile.measured, fullDate);
      measurement.append("Замер · ", date);
      statusCell.append(measurement);
    }
    const seen = make("time");
    setDate(seen, profile.seen, fullDate);
    const seenCell = row.insertCell();
    seenCell.dataset.label = "Последняя активность";
    seenCell.append(seen);
    const down = make("td", bytes(profile.down), "number");
    down.dataset.label = "Входящий";
    const up = make("td", bytes(profile.up), "number");
    up.dataset.label = "Исходящий";
    row.append(down, up);
    if (profile.readonly) {
      row.insertCell();
      return row;
    }
    accessControls.decorate(row, profile);
    const button = make("button", null, "edit");
    button.type = "button";
    button.dataset.editId = profile.id;
    button.title = "Настройки и ссылка";
    button.setAttribute("aria-label", "Настройки и ссылка · «" + profile.name + "»");
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-controls", "editDialog");
    const icon = svg("svg", {width:16, height:16, viewBox:"0 0 24 24", fill:"none", stroke:"currentColor",
      "stroke-width":1.6, "stroke-linecap":"round", "stroke-linejoin":"round", "aria-hidden":"true"});
    icon.append(svg("path", {d:"m14 5 5 5M4 20l5-.9L20 8l-4-4L5 15z"}));
    button.append(icon);
    button.addEventListener("click", () => openEditor(profile));
    row.insertCell().append(button);
    return row;
  });
  const table = byId("profileRows");
  table.replaceChildren(...nextRows);
  accessControls.finish();
  if (activeEdit) focusEdit(activeEdit);
  if (activeTraffic) table.querySelector('[data-traffic-id="' + activeTraffic + '"]')?.focus({preventScroll:true});
  byId("emptyProfiles").hidden = Boolean(rows.length);
  const filtered = search || accessControls.filtered();
  label("emptyProfiles", filtered ? "Нет совпадений" : activeOnly ? "Нет активных профилей за последние 60 секунд" : "Профилей пока нет. ");
  if (!filtered && !activeOnly && !rows.length) {
    const link = make("a","Добавить профиль","fresh");
    link.href = fleet.scoped("/manage");
    byId("emptyProfiles").append(link);
  }
  const services = activeOnly || accessControls.filtered() ? [] : dashboard.services.filter(matches);
  byId("serviceSection").hidden = !services.length;
  byId("serviceRows").replaceChildren(...services.map(p => make("li",
    p.name + " · входящий " + bytes(p.down) + " · исходящий " + bytes(p.up)
    + (p.state === "ok" ? "" : " · Нет данных"))));
}

function filterActive(value) {
  activeOnly = value;
  byId("activeFilter").setAttribute("aria-pressed", String(value));
  renderTable();
}

function focusEdit(id) {
  document.querySelector('[data-edit-id="' + id + '"]')?.focus({preventScroll:true});
}

function svg(tag, attributes, text) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  if (text != null) element.textContent = text;
  return element;
}

function drawChart() {
  if (!dashboard) return;
  const width = plot.clientWidth;
  const height = plot.clientHeight;
  if (!width || !height) return;
  plot.setAttribute("viewBox", [0, 0, width, height].join(" "));
  const series = dashboard.chart;
  const found = series.some(Boolean);
  byId("chartEmpty").hidden = found;
  label("chartEmpty", "За этот период нет измерений");
  const max = Math.max(12, ...series.filter(Boolean).flat());
  const magnitude = 10 ** Math.floor(Math.log10(max));
  const top = Math.ceil(max / magnitude) * magnitude;
  const graphWidth = width - limits.left - limits.right;
  const base = height - limits.bottom;
  const x = index => limits.left + index * graphWidth / (series.length - 1);
  const y = value => base - value / top * (base - limits.top);
  const nodes = [];
  for (let i = 0; i <= 3; i++) {
    const value = Math.round(i * top / 3);
    const ordinate = y(value);
    nodes.push(svg("line", {x1:limits.left, x2:width, y1:ordinate, y2:ordinate, class:"grid"}));
    nodes.push(svg("text", {x:limits.left - 7, y:ordinate + 4, "text-anchor":"end"}, bytes(value)));
  }
  const ticks = width < 500 ? 3 : 6;
  for (let i = 0; i <= ticks; i++) {
    const index = Math.round(i * (series.length - 1) / ticks);
    const ts = (dashboard.start + index * dashboard.step) * 1000;
    const timeLabel = dashboard.period === "week" ? shortDate.format(ts) : shortClock.format(ts);
    nodes.push(svg("text", {x:x(index), y:height-4, "text-anchor":i === ticks ? "end" : i ? "middle" : "start"}, timeLabel));
  }
  [1,0].forEach((direction, layer) => {
    const color = layer ? "var(--purple)" : "var(--blue)";
    let path = "";
    series.forEach((point, index) => {
      if (!point) return;
      const previous = series[index - 1];
      path += (previous ? "L" : "M") + x(index) + " " + y(point[direction]) + " ";
      if (!previous && !series[index + 1]) {
        nodes.push(svg("circle", {cx:x(index), cy:y(point[direction]), r:layer ? 2 : 3.5, fill:color}));
      }
    });
    nodes.push(svg("path", {d:path, fill:"none", stroke:color, "stroke-width":layer ? 1.6 : 2.4,
      "stroke-dasharray":layer ? "5 3" : "", "stroke-linecap":"round", "stroke-linejoin":"round"}));
  });
  const tooltip = byId("chartTip");
  tooltip.hidden = cursor == null || !found;
  if (!tooltip.hidden) {
    const point = series[cursor];
    const ts = fullDate.format((dashboard.start + cursor * dashboard.step) * 1000);
    tooltip.textContent = point ? ts + "\nВходящий · " + bytes(point[1])
      + "\nИсходящий · " + bytes(point[0]) : ts + "\nНет измерений";
    nodes.push(svg("line", {x1:x(cursor), x2:x(cursor), y1:limits.top, y2:base, stroke:"var(--dim)", "stroke-dasharray":"3 3"}));
  }
  plot.replaceChildren(...nodes);
}

async function refresh() {
  pending?.abort();
  const controller = new AbortController();
  pending = controller;
  try {
    const result = await fetch("/api/dashboard?" + new URLSearchParams({period, profile:selection, server:fleet.scope}), {signal:controller.signal});
    if (result.status === 400 && fleet.scope !== "all") return location.replace("/");
    if (!result.ok) throw new Error();
    const data = await result.json();
    if (!data.by_server.length) return location.replace("/servers");
    const options = byId("server");
    if (fleet.scope === "all" && (options.length !== data.by_server.length+1 ||
        data.by_server.some((s,i) => options[i+1].value !== s.id || options[i+1].text !== s.name))) {
      options.replaceChildren(new Option("Все серверы","all"),...data.by_server.map(s => new Option(s.name,s.id)));
    }
    if (fleet.scope !== "all") options.selectedOptions[0].text = data.by_server[0].name;
    if (pending !== controller) return;
    if (dashboard?.period !== data.period) cursor = null;
    dashboard = data;
    byId("dashboardError").hidden = true;
    render(data);
  } catch (error) {
    if (error.name === "AbortError" || pending !== controller) return;
    label("dashboardError", "Локальная панель не отвечает. Повторяем запрос.");
    byId("dashboardError").hidden = false;
  } finally {
    if (pending === controller) pending = undefined;
  }
}

function editStatus(text, failed = false) {
  byId("editResult").hidden = false;
  const notice = byId("editMessage");
  notice.textContent = text;
  notice.classList.toggle("error", failed);
}

function clearExistingLink() {
  if (existingUrl) URL.revokeObjectURL(existingUrl);
  existingUrl = undefined;
  existingLink = undefined;
  byId("downloadExisting").removeAttribute("href");
  byId("linkActions").hidden = true;
  hideConnectionQr();
}

function hideConnectionQr() {
  byId("qrPanel").hidden = true;
  byId("profileQr").width = 0;
  byId("profileQr").height = 0;
  byId("showQr").setAttribute("aria-expanded", "false");
  label("showQr", "Показать QR");
}

function showConnectionQr() {
  try {
    drawQr(byId("profileQr"), existingLink);
    byId("qrPanel").hidden = false;
    byId("showQr").setAttribute("aria-expanded", "true");
    label("showQr", "Скрыть QR");
    byId("qrPanel").scrollIntoView({block:"nearest"});
  } catch {
    editStatus("Не удалось построить QR-код. Ссылку можно скопировать или скачать.", true);
  }
}

async function openEditor(profile) {
  editing = profile;
  label("editTitle","Настройки профиля · " + profile.server);
  const name = byId("editName");
  const select = byId("editRoute");
  name.value = profile.name;
  name.placeholder = profile.default_name;
  name.disabled = true;
  select.replaceChildren(new Option("Загрузка", ""));
  select.disabled = true;
  byId("prepareLink").disabled = true;
  byId("showQr").disabled = true;
  byId("saveEdit").disabled = true;
  byId("showDelete").disabled = true;
  byId("openDiagnostic").hidden = true;
  showDeleteConfirmation(false);
  clearExistingLink();
  editStatus("Загружаем настройки профиля");
  editor.showModal();
  try {
    const response = await fetch(fleet.scoped("/api/managed",profile.sid));
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (!editor.open || editing !== profile) return;
    const settings = data.editable.find(item => item.id === profile.id);
    if (!settings) throw new Error();
    editing = {...settings, sid:profile.sid, server:profile.server, restricted:accessControls.restricted(profile)};
    name.value = settings.name;
    name.placeholder = settings.default_name;
    select.replaceChildren(...settings.routes.map(route => new Option(route.name, route.id)));
    if (!settings.routes.length) select.append(new Option("Нет доступного шаблона", ""));
    select.value = settings.route ?? "";
    select.disabled = settings.routes.length < 2;
    name.disabled = false;
    byId("prepareLink").disabled = !settings.route || editing.restricted;
    byId("showQr").disabled = !settings.route || editing.restricted;
    byId("saveEdit").disabled = false;
    byId("showDelete").disabled = false;
    updateDiagnosticLink();
    byId("editResult").hidden = true;
    if (editing.restricted) editStatus(editorErrors.blocked);
    name.select();
  } catch {
    if (editor.open && editing === profile) editStatus("Настройки не загрузились. Откройте профиль ещё раз.", true);
  }
}

async function submitEdit(operation, showQr = false) {
  if (editBusy) return;
  editBusy = true;
  clearExistingLink();
  editStatus(operation === "edit" ? "Сохраняем настройки" : "Проверяем профиль на VPS");
  const buttons = ["prepareLink", "showQr", "cancelEdit", "saveEdit", "showDelete"].map(byId);
  const fields = [byId("editName"), byId("editRoute")];
  const route = byId("editRoute").value || null;
  const name = byId("editName").value;
  [...buttons, ...fields].forEach(element => element.disabled = true);
  try {
    const response = await fetch(fleet.scoped("/api/profile",editing.sid), {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({id:editing.id, revision:fleet.revision(editing.sid), operation, name, route})
    });
    if (!response.ok) {
      const {error} = await response.json();
      editStatus(error === "ssh" ? "Не удалось получить подтверждение от VPS по SSH."
        : editorErrors[error] ?? "Панель не смогла выполнить операцию.", true);
      return;
    }
    if (operation === "edit") {
      editing.name = name.trim() || editing.name;
      editStatus("Настройки сохранены");
      await refresh();
    } else {
      const blob = await response.blob();
      existingLink = (await blob.text()).trim();
      existingUrl = URL.createObjectURL(blob);
      byId("downloadExisting").href = existingUrl;
      byId("linkActions").hidden = false;
      editStatus("Ссылка готова для импорта в Happ.");
      if (showQr) showConnectionQr();
      else byId("copyLink").focus();
    }
  } catch {
    editStatus("Локальная панель не ответила. Повторите попытку.", true);
  } finally {
    editBusy = false;
    [...buttons, ...fields].forEach(element => element.disabled = false);
    byId("prepareLink").disabled = !route || editing.restricted;
    byId("showQr").disabled = !route || editing.restricted;
    byId("showDelete").disabled = false;
    byId("editRoute").disabled = editing.routes.length < 2;
    if (showQr) byId("showQr").focus({preventScroll:true});
  }
}

function showDeleteConfirmation(visible) {
  byId("editForm").hidden = visible;
  byId("deleteConfirm").hidden = !visible;
  editor.setAttribute("aria-labelledby", visible ? "deleteTitle" : "editTitle");
  if (visible) {
    clearExistingLink();
    byId("editResult").hidden = true;
    byId("deleteMessage").hidden = true;
    label("deleteImpact", editing.server + " · Все ссылки профиля «" + editing.name + "» перестанут работать. История его трафика сохранится.");
    byId("cancelDelete").focus();
  }
}

async function submitDelete() {
  if (editBusy) return;
  editBusy = true;
  const controls = [byId("deleteProfile"), byId("cancelDelete")];
  const notice = byId("deleteMessage");
  controls.forEach(button => button.disabled = true);
  notice.classList.remove("error");
  notice.textContent = "Проверяем конфигурацию и удаляем профиль";
  notice.hidden = false;
  try {
    const response = await fetch(fleet.scoped("/api/profile",editing.sid), {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({id:editing.id, revision:fleet.revision(editing.sid), operation:"delete", confirmed:true})
    });
    if (!response.ok) {
      const {error} = await response.json();
      notice.textContent = error === "ssh" ? "Панель не получила подтверждение от VPS по SSH. Повторите проверку позже."
        : editorErrors[error] ?? "Панель не смогла подтвердить удаление.";
      notice.classList.add("error");
      return;
    }
    if (selection === editing.id) selection = "all";
    label("profileNotice", "Профиль «" + editing.name + "» удалён");
    byId("profileNotice").hidden = false;
    editor.close();
    await refresh();
    byId("activeFilter").focus({preventScroll:true});
  } catch {
    notice.textContent = "Локальная панель не получила ответ. Повторите попытку.";
    notice.classList.add("error");
  } finally {
    editBusy = false;
    controls.forEach(button => button.disabled = false);
  }
}

const discardPreview = () => { clearExistingLink(); byId("editResult").hidden = true; };
byId("editName").addEventListener("input", discardPreview);
byId("editRoute").addEventListener("change", discardPreview);
byId("editRoute").addEventListener("change", updateDiagnosticLink);
byId("editForm").addEventListener("submit", event => { event.preventDefault(); submitEdit("edit"); });
byId("prepareLink").addEventListener("click", () => submitEdit("link"));
byId("showQr").addEventListener("click", () => {
  if (!byId("qrPanel").hidden) hideConnectionQr();
  else if (existingLink) showConnectionQr();
  else submitEdit("link", true);
});
byId("cancelEdit").addEventListener("click", () => editor.close());
byId("showDelete").addEventListener("click", () => showDeleteConfirmation(true));
byId("cancelDelete").addEventListener("click", () => {
  showDeleteConfirmation(false);
  byId("showDelete").focus();
});
byId("deleteProfile").addEventListener("click", submitDelete);
editor.addEventListener("cancel", event => { if (editBusy) event.preventDefault(); });
editor.addEventListener("close", () => {
  clearExistingLink();
  if (editing) focusEdit(editing.id);
});
byId("copyLink").addEventListener("click", async () => {
  if (!existingLink) return;
  try {
    await navigator.clipboard.writeText(existingLink);
    editStatus("Ссылка скопирована");
  } catch {
    editStatus("Не удалось скопировать ссылку. Скачайте файл Happ.", true);
  }
});

byId("selection").addEventListener("change", event => selectProfile(event.target.value));
document.querySelectorAll("[data-period]").forEach(button => {
  button.addEventListener("click", () => { period = button.dataset.period;
    const url = new URL(location.href);
    url.searchParams.set("period",period);
    history.replaceState(null,"",url);
    refresh(); });
});
byId("sortProfiles").addEventListener("change", renderTable);
byId("search").addEventListener("input", renderTable);
byId("activeFilter").addEventListener("click", () => filterActive(!activeOnly));
byId("showActive").addEventListener("click", () => {
  byId("search").value = "";
  accessControls.clearFilters();
  filterActive(true);
  byId("profiles").scrollIntoView({block:"start"});
  byId("activeFilter").focus({preventScroll:true});
});
const chart = byId("chart");
chart.addEventListener("pointermove", event => {
  if (!dashboard) return;
  const bounds = plot.getBoundingClientRect();
  const ratio = (event.clientX - bounds.left - limits.left) / (bounds.width - limits.left - limits.right);
  cursor = Math.round(Math.max(0, Math.min(1, ratio)) * (dashboard.chart.length - 1));
  drawChart();
});
chart.addEventListener("pointerleave", () => { cursor = null; drawChart(); });
chart.addEventListener("blur", () => { cursor = null; drawChart(); });
chart.addEventListener("keydown", event => {
  if (!dashboard || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
  event.preventDefault();
  const end = dashboard.chart.length - 1;
  cursor = Math.max(0, Math.min(end, (cursor ?? end) + (event.key === "ArrowRight" ? 1 : -1)));
  drawChart();
});
new ResizeObserver(drawChart).observe(chart);
function pollDashboard() {
  if (!document.hidden && !pending) refresh();
}
document.addEventListener("visibilitychange", pollDashboard);
fleet.ready.then(pollDashboard);
setInterval(pollDashboard, 10000);
