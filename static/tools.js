"use strict";

const byId = id => document.getElementById(id);
const query = new URLSearchParams(location.search);
const activeTab = ["routes", "events", "compare", "load", "analytics"].includes(query.get("tab")) ? query.get("tab") : "routes";
const labels = {
  routes: ["routeTool", "Проверка маршрута"],
  events: ["eventTool", "Журнал событий"],
  compare: ["compareTool", "Сравнение расходов"],
  load: ["loadTool", "Нагрузка серверов"],
  analytics: ["analyticsTool", "Сравнение серверов"]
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
    const body = JSON.stringify({id:profile.value, route:route.value, revision:fleet.revision()});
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
        : error.message === "blocked" ? "Доступ по профилю приостановлен. Проверьте срок действия, лимит и блокировку."
        : error.message === "conflict" ? "Настройки сервера изменились. Обновите страницу."
        : "Проверку не удалось выполнить. Повторите попытку.", "error");
    } finally { [submit, profile, route].forEach(field => field.disabled = false); }
  });
}

const eventTitles = {
  access_changed:"Настройки доступа сохранены", access_applied:"Xray применил изменения доступа",
  access_failed:"Не удалось применить изменения доступа на сервере",
  limit_high:"Высокая нагрузка", limit_clear:"Нагрузка снизилась",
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
  if (event.subject) {
    const subject = ["access_applied","access_failed"].includes(event.code)
      ? event.subject.replace(/ · (\d+)$/, " · Профилей в запросе — $1") : event.subject;
    copy.append(make("p", subject));
  }
  const meta = make("div", null, "event-meta");
  const ts = new Date(event.time * 1000);
  const time = make("time", fullTime.format(ts));
  time.dateTime = ts.toISOString();
  time.title = fullTime.format(ts);
  meta.append(time, make("span", categories[event.category], event.outcome === "failed" ? "bad" : event.outcome === "warning" ? "warn" : ""));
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
      if (current.start === current.end) return status("compareStatus","С начала периода ещё не прошла минута.");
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

  let historyData;
  let mode = "resources";
  let minute = null;
  const graph = byId("historyChart");
  const shortTime = new Intl.DateTimeFormat("ru",{hour:"2-digit",minute:"2-digit"});
  const draw = (tag,attrs,text) => {
    const element = document.createElementNS("http://www.w3.org/2000/svg",tag);
    for (const [key,value] of Object.entries(attrs)) element.setAttribute(key,value);
    if (text) element.textContent = text;
    return element;
  };
  function renderHistory() {
    if (!historyData || !graph.clientWidth) return;
    const plot = byId("loadPlot");
    const {points,start} = historyData;
    const rows = new Map(points.map(p => [(p.time-start)/60,p]));
    const lines = mode === "resources"
      ? [["cpu","Процессор","var(--blue)"],["memory","Память","var(--purple)"],["disk","Диск","var(--green)"]]
      : [["down","Входящий","var(--blue)"],["up","Исходящий","var(--purple)"]];
    const max = mode === "resources" ? 100 : Math.max(125,...points.flatMap(p => [p.down,p.up]));
    const fmt = value => value == null ? "—" : mode === "resources" ? number.format(value)+" %" : rate(value);
    const time = i => shortTime.format((start+i*60)*1000);
    const width = graph.clientWidth;
    const left = mode === "resources" ? 48 : 95;
    const x = i => left + i * (width-left-6)/59;
    const y = v => 124 - v * 112/max;
    plot.setAttribute("viewBox","0 0 "+width+" 154");
    const marks = [];
    for (const pct of [0,.5,1]) {
      marks.push(draw("line",{x1:left,x2:width,y1:y(max*pct),y2:y(max*pct),class:"grid"}));
      marks.push(draw("text",{x:left-6,y:y(max*pct)+4,"text-anchor":"end"},fmt(max*pct)));
    }
    for (const i of width < 500 ? [0,30,59] : [0,15,30,45,59]) {
      marks.push(draw("text",{x:x(i),y:147,"text-anchor":i===59?"end":i===0?"start":"middle"},time(i)));
    }
    const selected = minute ?? 59;
    const row = rows.get(selected);
    if (minute !== null) marks.push(draw("line",{x1:x(minute),x2:x(minute),y1:6,y2:124,stroke:"var(--dim)"}));
    byId("historyLegend").replaceChildren(...lines.map(([key,name,color]) => {
      let path = "";
      for (let i=0;i<60;i++) {
        const value = rows.get(i)?.[key];
        if (value == null) continue;
        const connected = rows.get(i-1)?.[key] != null;
        path += (connected ? "L":"M")+x(i)+" "+y(value);
        if (i===selected || (!connected && rows.get(i+1)?.[key]==null))
          marks.push(draw("circle",{cx:x(i),cy:y(value),r:3,fill:color}));
      }
      marks.push(draw("path",{d:path,stroke:color,fill:"none","stroke-width":2}));
      const label = make("span",name+" · "+fmt(row?.[key]));
      label.style.color = color;
      return label;
    }));
    plot.replaceChildren(...marks);
    text("loadHint",time(selected)+" · "+(row ? "Максимум за минуту" : "Нет замера"));
  }
  for (const button of document.querySelectorAll("[data-load]")) {
    button.addEventListener("click",() => {
      mode = button.dataset.load;
      document.querySelectorAll("[data-load]").forEach(b=>b.setAttribute("aria-pressed",String(b===button)));
      renderHistory();
    });
  }
  graph.addEventListener("pointermove",e=>{
    const rect = graph.getBoundingClientRect();
    const left = mode === "resources" ? 48 : 95;
    minute = Math.max(0,Math.min(59,Math.round((e.clientX-rect.left-left)*59/(rect.width-left-6))));
    renderHistory();
  });
  const reset = () => {minute=null;renderHistory();};
  graph.addEventListener("pointerleave",reset);
  graph.addEventListener("blur",reset);
  graph.addEventListener("keydown",event=>{
    if (!["ArrowLeft","ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    minute = Math.max(0,Math.min(59,(minute ?? 59)+(event.key==="ArrowLeft"?-1:1)));
    renderHistory();
  });
  new ResizeObserver(renderHistory).observe(graph);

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
      if (server.alerts.length) title.append(make("p","Высокая нагрузка · " + server.alerts.join(", "),"load-detail warn"));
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
    const delay = 10000;
    try {
      const data = await api("/api/server-load", {signal:controller.signal});
      if (active !== controller) return;
      if (fleet.scope === "all") overview(data.servers);
      else {
        const server = data.servers[0];
        text("loadTitle","Нагрузка · " + server.name);
        historyData = server.history;
        byId("hostHistory").hidden = !historyData?.points.length;
        renderHistory();
        if (server.load) {
          render(server.load);
          const notices = [server.issue,server.alerts.length ? "Высокая нагрузка · "+server.alerts.join(", ") : ""].filter(Boolean);
          if (notices.length) status("loadStatus",notices.join(" · "),"warn");
        }
        else {
          byId("loadMetrics").hidden = byId("loadUptime").hidden = true;
          status("loadStatus",server.issue || "Ждём замер","error");
        }
      }
    } catch (error) {
      if (error.name !== "AbortError") {
        byId("loadMetrics").hidden = byId("loadUptime").hidden = true;
        byId("overview").replaceChildren();
        status("loadStatus", "Свежий замер недоступен", "error");
      }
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
document.title = labels[activeTab][1] + " · Space VPN Panel";
document.querySelector('[data-tool="' + activeTab + '"]').setAttribute("aria-current", "page");
fleet.ready.then(() => {
  if (activeTab === "routes" && fleet.scope === "all") {
    byId("routeForm").hidden = true;
    byId("routeTool").querySelector(".tool-lead").textContent = "Выберите сервер, а затем профиль и маршрут для проверки.";
    return;
  }
  ({routes:routesTool, events:eventsTool, compare:compareTool, load:loadTool, analytics:analyticsTool})[activeTab]();
});
