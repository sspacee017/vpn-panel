"use strict";

const byId = id => document.getElementById(id);
const query = new URLSearchParams(location.search);
const activeTab = ["routes", "events", "compare", "load"].includes(query.get("tab")) ? query.get("tab") : "routes";
const labels = {
  routes: ["routeTool", "Проверка маршрута"],
  events: ["eventTool", "Журнал событий"],
  compare: ["compareTool", "Сравнение расходов"],
  load: ["loadTool", "Нагрузка серверов"]
};
const number = new Intl.NumberFormat("ru", {maximumFractionDigits: 1});
const date = new Intl.DateTimeFormat("ru", {timeZone:"UTC", day:"numeric", month:"short", hour:"2-digit", minute:"2-digit"});
const fullTime = new Intl.DateTimeFormat("ru", {dateStyle:"medium", timeStyle:"medium"});
const units = ["Б", "КиБ", "МиБ", "ГиБ", "ТиБ", "ПиБ"];

function make(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function volume(bytes) {
  if (bytes == null) return "—";
  const exponent = bytes ? Math.min(units.length - 1, Math.floor(Math.log(Math.abs(bytes)) / Math.log(1024))) : 0;
  return number.format(bytes / 1024 ** exponent) + "\u00a0" + units[exponent];
}

function signed(bytes) {
  return bytes > 0 ? "+" + volume(bytes) : volume(bytes);
}

function status(id, text, tone = "") {
  const element = byId(id);
  element.textContent = text;
  element.classList.remove("good", "warn", "error");
  if (tone) element.classList.add(tone);
  element.hidden = !text;
}

async function api(path, init) {
  const response = await fetch(fleet.scoped(path), init);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "unavailable");
  return data;
}

const stepTitles = {
  profile: "Профиль на VPS", tcp: "Доступность адреса · TCP", tls: "Защита соединения",
  client: "Запуск тестового клиента", request: "HTTPS через VPN"
};
const stepReasons = {
  not_active:"Профиль отсутствует в работающей конфигурации Xray.",
  template:"Шаблон маршрута не соответствует настройкам профиля.",
  ssh:"Панель не смогла прочитать настройки сервиса.",
  config:"Работающая конфигурация недоступна.",
  unreachable:"Не удалось подключиться к адресу и порту маршрута с VPS.",
  certificate:"Сертификат не прошёл проверку имени или доверия.",
  handshake:"Не удалось установить TLS-соединение.",
  reality:"REALITY проверяется при передаче HTTPS через VPN.",
  client:"Тестовый клиент не запустился или не принял конфигурацию.",
  timeout:"Контрольное соединение не ответило за отведённое время.",
  proxy:"Удалённый сервер не вернул HTTPS-ответ через профиль."
};

async function routesTool() {
  const profile = byId("diagnosticProfile");
  const route = byId("diagnosticRoute");
  const submit = byId("runDiagnostic");
  const steps = byId("routeSteps");
  const result = byId("routeResult");
  const updateRoutes = preferred => {
    const row = profiles.find(p => p.id === profile.value);
    route.replaceChildren(...(row?.routes || []).map(r => new Option(r.name, r.id)));
    if (row?.routes.some(r => r.id === preferred)) route.value = preferred;
    else if (row?.route) route.value = row.route;
    submit.disabled = !route.value;
  };
  let profiles = [];
  try {
    const data = await api("/api/managed");
    profiles = data.editable.filter(p => p.routes.length);
    profile.replaceChildren(...profiles.map(p => new Option(p.name, p.id)));
    if (profiles.some(p => p.id === query.get("profile"))) profile.value = query.get("profile");
    updateRoutes(query.get("route"));
    if (!profiles.length) {
      result.hidden = false;
      status("routeStatus", "Нет профилей с доступным маршрутом.");
    }
  } catch {
    result.hidden = false;
    status("routeStatus", "Профили не загрузились. Обновите страницу.", "error");
  }

  const clearResult = () => { result.hidden = true; steps.replaceChildren(); };
  profile.addEventListener("change", () => { updateRoutes(); clearResult(); });
  route.addEventListener("change", clearResult);
  byId("routeForm").addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const body = JSON.stringify({id:profile.value, route:route.value});
    [submit, profile, route].forEach(field => field.disabled = true);
    result.hidden = false;
    steps.replaceChildren();
    status("routeStatus", "Проверяем профиль, подключение и передачу HTTPS.");
    try {
      const report = await api("/api/diagnostic", {method:"POST",
        headers:{"Content-Type":"application/json"}, body});
      status("routeStatus", report.passed ? "Контрольный HTTPS-запрос прошёл через VPN." : "Маршрут не прошёл проверку.",
        report.passed ? "good" : "error");
      steps.replaceChildren(...report.stages.map(step => {
        const row = make("li", null, "route-step");
        const copy = make("div");
        copy.append(make("strong", stepTitles[step.key]));
        if (step.reason) copy.append(make("p", stepReasons[step.reason] || "Не удалось подтвердить этот этап."));
        const badge = {
          ok:["Пройдено", "good"], failed:["Ошибка", "bad"], skipped:["В общей проверке", ""]
        }[step.status];
        const right = make("span", badge[0], badge[1]);
        if (step.ms != null) right.append(make("small", number.format(step.ms) + " мс"));
        row.append(copy, right);
        return row;
      }));
    } catch (error) {
      status("routeStatus", error.message === "busy" ? "Уже выполняется другая проверка. Попробуйте чуть позже."
        : "Проверку не удалось выполнить. Повторите попытку.", "error");
    } finally { [submit, profile, route].forEach(field => field.disabled = false); }
  });
}

const eventTitles = {
  collection_ready:"Сбор статистики доступен", collection_lost:"Сбор статистики недоступен",
  service_stats_ready:"Счётчики сервиса снова доступны", service_stats_lost:"Счётчики сервиса недоступны",
  xray_restarted:"Xray перезапустился", profile_added:"Профиль добавлен",
  profile_edited:"Настройки профиля сохранены", profile_deleted:"Профиль удалён",
  profile_add_failed:"Не удалось добавить профиль", profile_delete_failed:"Не удалось удалить профиль"
};
const categories = {service:"Сервисы", profile:"Профили", diagnostic:"Проверки"};

function eventRow(event) {
  const row = make("li", null, "event-row");
  const copy = make("div");
  const title = event.code === "route_checked"
    ? (event.outcome === "ok" ? "Маршрут прошёл проверку" : "Маршрут не прошёл проверку") : eventTitles[event.code];
  copy.append(make("strong", title || "Событие"));
  if (event.subject) copy.append(make("p", event.subject));
  const meta = make("div", null, "event-meta");
  const ts = new Date(event.time * 1000);
  const time = make("time", fullTime.format(ts));
  time.dateTime = ts.toISOString();
  time.title = fullTime.format(ts);
  meta.append(time, make("span", categories[event.category], event.outcome === "failed" ? "bad" : ""));
  row.append(copy, meta);
  return row;
}

function eventsTool() {
  const category = byId("eventCategory");
  const reload = byId("reloadEvents");
  const more = byId("moreEvents");
  const rows = byId("eventRows");
  let next;
  let revision = 0;
  async function load(append = false) {
    const generation = ++revision;
    const params = new URLSearchParams({category:category.value});
    if (append && next) params.set("before", next);
    reload.disabled = more.disabled = true;
    if (!append) rows.replaceChildren();
    status("eventStatus", "Загружаем события.");
    try {
      const data = await api("/api/events?" + params);
      if (generation !== revision) return;
      rows.append(...data.events.map(eventRow));
      next = data.next;
      more.hidden = !next;
      status("eventStatus", rows.childElementCount ? "" : "Пока нет событий для этого фильтра.");
    } catch {
      if (generation === revision) status("eventStatus", "Журнал не загрузился. Повторите попытку.", "error");
    } finally {
      if (generation === revision) reload.disabled = more.disabled = false;
    }
  }
  category.addEventListener("change", () => load());
  reload.addEventListener("click", () => load());
  more.addEventListener("click", () => load(true));
  load();
}

function total(window) {
  return window?.up == null || window?.down == null ? null : window.up + window.down;
}

function compareTool() {
  const buttons = [...document.querySelectorAll("[data-compare]")];
  const result = byId("compareResults");
  let revision = 0;
  async function load(period) {
    const generation = ++revision;
    buttons.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.compare === period)));
    result.hidden = true;
    status("compareStatus", "Считаем расход.");
    try {
      const data = await api("/api/comparison?" + new URLSearchParams({period}));
      if (generation !== revision) return;
      const {current, previous, names} = data;
      const now = total(current);
      const old = total(previous);
      const scale = Math.max(1, now || 0, old || 0);
      const windows = [
        ["current", current, period === "day" ? "Сегодня" : "Эта неделя"],
        ["previous", previous, period === "day" ? "Вчера" : "Прошлая неделя"]
      ];
      for (const [prefix, batch, title] of windows) {
        byId(prefix + "Title").textContent = title;
        byId(prefix + "Dates").textContent = date.format(batch.start * 1000) + " → " + date.format(batch.end * 1000);
        byId(prefix + "Total").textContent = volume(total(batch));
        byId(prefix + "Directions").textContent = batch.measured
          ? "↓ " + volume(batch.down) + " · ↑ " + volume(batch.up) : "Нет замеров";
        const bar = byId(prefix + "Bar");
        bar.value = (total(batch) || 0) / scale;
        bar.hidden = !batch.measured;
      }
      const delta = now == null || old == null ? null : now - old;
      byId("compareDelta").textContent = delta == null ? "Для разницы нужны замеры за оба периода."
        : "Разница " + signed(delta) + (old ? " · " + (delta > 0 ? "+" : "") + number.format(delta / old * 100) + "%" : "");
      const gaps = windows.filter(([, batch]) => batch.measured && !batch.complete).map(([, , title]) => title.toLowerCase());
      status("compareCoverage", gaps.length ? "В истории есть пропуски (" + gaps.join(", ") + "). Показан расход по записанным замерам." : "");
      const keys = [...new Set([...Object.keys(current.rows), ...Object.keys(previous.rows)])];
      keys.sort((a,b) => Math.max(total(current.rows[b]) || 0, total(previous.rows[b]) || 0)
        - Math.max(total(current.rows[a]) || 0, total(previous.rows[a]) || 0));
      byId("compareRows").replaceChildren(...keys.map(key => {
        const row = make("tr");
        const name = make("th", names[key]);
        name.scope = "row";
        const a = total(current.rows[key]);
        const b = total(previous.rows[key]);
        row.append(name, make("td", volume(a), "number"), make("td", volume(b), "number"),
          make("td", a == null || b == null ? "—" : signed(a - b), "number"));
        return row;
      }));
      status("compareStatus", keys.length ? "" : "За выбранные периоды ещё нет измерений.");
      result.hidden = !keys.length;
    } catch {
      if (generation === revision) status("compareStatus", "Сравнение не загрузилось. Выберите период ещё раз.", "error");
    }
  }
  buttons.forEach(button => button.addEventListener("click", () => load(button.dataset.compare)));
  load("day");
}

function loadTool() {
  const clock = new Intl.DateTimeFormat("ru", {timeStyle:"medium"});
  const text = (id, value) => { byId(id).textContent = value; };
  let schedule;
  let active;


  function gauge(id, value) {
    text(id, value == null ? "—" : number.format(value) + " %");
    const meter = byId(id + "Meter");
    meter.hidden = value == null;
    if (value != null) {
      meter.value = value;
      meter.classList.toggle("near-limit", value >= 85);
    }
  }

  function rate(value) {
    if (value == null) return "—";
    const bits = value * 8;
    return bits >= 1e6 ? number.format(bits / 1e6) + " Мбит/с" : number.format(bits / 1e3) + " Кбит/с";
  }

  function render(data) {
    byId("loadMetrics").hidden = false;
    gauge("loadCpu", data.cpu.percent);
    text("loadCpuSteal", data.cpu.steal_percent == null ? "—" : number.format(data.cpu.steal_percent) + " %");
    gauge("loadMemory", data.memory.percent);
    gauge("loadDisk", data.disk.percent);
    text("loadCores", data.cpu.cores + " vCPU" + (data.cpu.percent == null ? " · замеряем загрузку" : ""));
    ["loadAvg1", "loadAvg5", "loadAvg15"].forEach((id, i) => text(id, number.format(data.cpu.load[i])));
    text("loadMemoryDetail", volume(data.memory.used) + " из " + volume(data.memory.total)
      + " · доступно " + volume(data.memory.available));
    const swap = byId("loadSwap");
    swap.hidden = !data.memory.swap_total;
    swap.textContent = "Своп " + volume(data.memory.swap_used) + " из " + volume(data.memory.swap_total);
    text("loadDiskDetail", volume(data.disk.used) + " из " + volume(data.disk.total)
      + " · свободно " + volume(data.disk.available));
    text("loadInterface", data.network ? "Общий трафик через " + data.network.name : "Основной интерфейс недоступен");
    text("loadDown", rate(data.network?.down));
    text("loadUp", rate(data.network?.up));
    const hours = Math.floor(data.uptime / 3600);
    const duration = [hours >= 24 ? Math.floor(hours / 24) + " д" : "", hours % 24 + " ч",
      Math.floor(data.uptime / 60) % 60 + " мин"].filter(Boolean).join(" ");
    text("loadUptime", "Сервер работает " + duration);
    byId("loadUptime").hidden = false;
    status("loadStatus", "Замер в " + clock.format(data.time * 1000));
  }

  function overview(servers) {
    const active = servers.filter(s => s.load);
    status("loadStatus", "На связи " + active.length + " из " + servers.length);
    byId("overview").replaceChildren(...servers.map(server => {
      const row = make("article",null,"load-row");
      const title = make("div");
      const link = make("a",server.name);
      link.href = fleet.scoped("/tools?tab=load",server.id);
      title.append(link,make("p",server.provider,"load-detail"));
      row.append(title);
      if (server.issue && server.load) title.append(make("p",server.issue,"load-detail warn"));
      const data = server.load;
      if (!data) {
        row.append(make("span",server.issue || "Ждём замер","signal warn"));
        return row;
      }
      for (const [label,source] of [["Процессор",data.cpu],["Память",data.memory],["Диск",data.disk]]) {
        const part = make("div","", "gauge");
        const meter = make("meter");
        meter.max = 100;
        meter.value = source.percent ?? 0;
        meter.classList.toggle("near-limit",meter.value >= 85);
        meter.setAttribute("aria-label",label);
        part.append(make("span",label,"load-detail"), make("strong",source.percent == null ? "—" : number.format(source.percent)+" %"), meter);
        row.append(part);
      }
      const net = make("div",null,"network");
      net.append(make("span","↓ " + rate(data.network?.down)),make("span","↑ " + rate(data.network?.up)));
      row.append(net,make("time",clock.format(data.time*1000),"load-detail"));
      return row;
    }));
  }

  async function poll() {
    if (document.hidden || active) return;
    const controller = new AbortController();
    active = controller;
    let delay = 15000;
    try {
      const data = await api("/api/server-load", {signal:controller.signal});
      if (active !== controller) return;
      if (fleet.scope === "all") overview(data.servers);
      else {
        const server = data.servers[0];
        text("loadTitle","Нагрузка · " + server.name);
        if (server.load) {
          render(server.load);
          if (server.issue) status("loadStatus",server.issue,"warn");
        }
        else {
          byId("loadMetrics").hidden = byId("loadUptime").hidden = true;
          status("loadStatus",server.issue || "Ждём замер","error");
        }
      }
    } catch (error) {
      if (error.name !== "AbortError") status("loadStatus", "Свежий замер недоступен", "error");
    } finally {
      if (active === controller) {
        active = undefined;
        if (!document.hidden) schedule = setTimeout(poll, delay);
      }
    }
  }

  function pause() {
    clearTimeout(schedule);
    active?.abort();
    active = undefined;
  }

  document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); else poll(); });
  window.addEventListener("pagehide", pause);
  window.addEventListener("pageshow", event => { if (event.persisted) poll(); });
  poll();
}

byId(labels[activeTab][0]).hidden = false;
document.title = labels[activeTab][1] + " · Space VPN";
document.querySelector('[data-tool="' + activeTab + '"]').setAttribute("aria-current", "page");
fleet.ready.then(() => {
  if (activeTab === "routes" && fleet.scope === "all") {
    byId("routeForm").hidden = true;
    byId("routeTool").querySelector(".tool-lead").textContent = "Выберите сервер, а затем профиль и маршрут для проверки.";
    return;
  }
  ({routes:routesTool, events:eventsTool, compare:compareTool, load:loadTool})[activeTab]();
});
