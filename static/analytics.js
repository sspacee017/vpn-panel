"use strict";

function analyticsTool() {
  const selector = byId("peakMetric");
  const periods = Array.from(document.querySelectorAll("[data-window]"));
  const graph = byId("peakChart");
  const plot = byId("peakPlot");
  const legend = byId("peakLegend");
  const refresh = byId("refreshPeaks");
  const colors = ["var(--blue)", "var(--purple)", "var(--green)", "var(--amber)", "var(--red)"];
  const steps = {60:"минуту", 900:"15 минут", 3600:"час", 21600:"6 часов"};
  const hidden = new Set();
  const inputs = new Map();
  const clock = new Intl.DateTimeFormat("ru", {hour:"2-digit", minute:"2-digit"});
  const day = new Intl.DateTimeFormat("ru", {day:"numeric", month:"short"});
  const month = new Intl.DateTimeFormat("ru", {month:"long", year:"numeric", timeZone:"UTC"});
  const utc = new Intl.DateTimeFormat("ru", {day:"numeric", month:"short", timeZone:"UTC"});
  let period = periods.some(b => b.dataset.window === query.get("period")) ? query.get("period") : "hour";
  if (Array.from(selector.options).some(o => o.value === query.get("metric"))) selector.value = query.get("metric");
  let active;
  let data;
  let selected = null;
  let updateCursor;
  let fromX;
  let saving = false;

  function svg(tag, attrs, value) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k,v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (value) node.textContent = value;
    return node;
  }

  function buildLegend() {
    legend.replaceChildren(...data.servers.map((s, i) => {
      const button = make("button");
      button.type = "button";
      button.style.setProperty("--series", colors[i] || "hsl(" + (i*137.5)%360 + " 75% 73%)");
      button.setAttribute("aria-pressed", String(!hidden.has(s.id)));
      button.append(make("span", s.name), make("strong"));
      button.addEventListener("click", () => {
        if (hidden.has(s.id)) hidden.delete(s.id);
        else hidden.add(s.id);
        button.setAttribute("aria-pressed", String(!hidden.has(s.id)));
        draw();
      });
      return button;
    }));
  }

  function draw() {
    if (!data || !graph.clientWidth) return;
    const {servers, count, step, start, metric} = data;
    const speed = metric === "down" || metric === "up";
    const visible = servers.filter(r => !hidden.has(r.id)).length;
    const lines = servers.map((s,i) => {
      const item = legend.children[i];
      item.disabled = !hidden.has(s.id) && visible === 1;
      item.title = item.disabled ? "На графике должен остаться хотя бы один сервер" : "";
      item.lastElementChild.hidden = hidden.has(s.id);
      return {...s, color:item.style.getPropertyValue("--series"), label:item.lastElementChild};
    }).filter(s => !hidden.has(s.id));
    const max = speed ? lines.reduce((peak,s) => Math.max(peak,...s.values), 125) : 100;
    const factor = max >= 125e6 ? 1e9 : max >= 125000 ? 1e6 : 1000;
    const unit = factor === 1e9 ? " Гбит/с" : factor === 1e6 ? " Мбит/с" : " Кбит/с";
    const fmt = v => v == null ? "—" : speed ? number.format(v*8/factor)+unit : number.format(v)+" %";
    const width = graph.clientWidth;
    const left = speed ? 98 : 48;
    const span = Math.max(width-left-6,1);
    const x = i => left + i*span/(count-1);
    const y = v => 182-v*168/max;
    fromX = clientX => Math.max(0, Math.min(count-1,Math.round((clientX-graph.getBoundingClientRect().left-left)*(count-1)/span)));
    const stamp = i => 1000*(start+i*step);
    const marks = [];
    plot.setAttribute("viewBox", "0 0 "+width+" 216");
    plot.setAttribute("aria-label", selector.selectedOptions[0].text+" · максимум за "+steps[step]);
    for (const pct of [0,.25,.5,.75,1]) {
      marks.push(svg("line",{x1:left,x2:width,y1:y(max*pct),y2:y(max*pct),class:"grid"}));
      marks.push(svg("text",{x:left-6,y:y(max*pct)+4,"text-anchor":"end"},fmt(max*pct)));
    }
    const divisions = span < 185 ? 1 : span < 400 ? 2 : 4;
    for (let part=0;part<=divisions;part++) {
      const i = Math.round((count-1)*part/divisions);
      const tick = (step>=3600 ? day : clock).format(stamp(i));
      marks.push(svg("text",{x:x(i),y:207,"text-anchor":i===0?"start":i===count-1?"end":"middle"},tick));
    }
    for (const s of lines) {
      let path = "";
      const dots = [];
      s.values.forEach((v,i) => {
        if (v == null) return;
        const connected = s.values[i-1] != null;
        path += (connected ? "L" : "M")+x(i)+" "+y(v);
        if (!connected && s.values[i+1] == null) dots.push(svg("circle",{cx:x(i),cy:y(v),r:3,fill:s.color}));
      });
      marks.push(svg("path",{d:path,stroke:s.color,"stroke-width":2,fill:"none"}),...dots);
    }
    const cursor = svg("g",{});
    marks.push(cursor);
    plot.replaceChildren(...marks);
    updateCursor = () => {
      const i = selected ?? count-1;
      const markers = [svg("line",{x1:x(i),x2:x(i),y1:6,y2:182,stroke:"var(--dim)"})];
      const time = day.format(stamp(i))+" · "+clock.format(stamp(i));
      const expected = Math.min(step/60, Math.floor((data.now-start-i*step)/60)+1);
      const values = [];
      for (const s of lines) {
        const value = s.values[i];
        s.label.textContent = fmt(value);
        if (value != null) markers.push(svg("circle",{cx:x(i),cy:y(value),r:3.5,fill:s.color}));
        values.push(s.name+" · "+(value == null ? "нет замера" : s.minutes[i]+" из "+expected+" мин"));
      }
      cursor.replaceChildren(...markers);
      byId("peakHint").textContent = time+" · "+values.join("  /  ");
    };
    updateCursor();
  }

  graph.addEventListener("pointermove", e => {
    if (!updateCursor) return;
    const next = fromX(e.clientX);
    if (next !== selected) {selected = next; updateCursor();}
  });
  const reset = () => {selected = null; updateCursor?.();};
  graph.addEventListener("pointerleave", reset);
  graph.addEventListener("blur", reset);
  graph.addEventListener("keydown", e => {
    if (!updateCursor || !["ArrowLeft","ArrowRight"].includes(e.key)) return;
    e.preventDefault();
    selected = Math.max(0,Math.min(data.count-1,(selected ?? data.count-1)+(e.key==="ArrowLeft"?-1:1)));
    updateCursor();
  });
  new ResizeObserver(draw).observe(graph);

  function card(server) {
    const box = make("article",null,"load-card");
    const header = make("div",null,"tool-header");
    const title = make("h3");
    const link = make("a",server.name);
    link.href = fleet.scoped("/tools?tab=load",server.id);
    title.append(link);
    header.append(title);
    if (!server.online || server.issue) header.append(make("span",server.issue || "Нет замера","signal warn"));
    const facts = make("dl",null,"load-facts");
    const meter = make("meter");
    meter.setAttribute("aria-label","Учтённый трафик относительно ориентира");
    const note = make("p", null, "load-detail");
    const summary = make("p", null, "load-detail");
    const form = make("form");
    const label = make("label","Ориентир в ГиБ","load-detail");
    const field = make("input");
    Object.assign(field,{type:"number",min:"1",max:"1000000",step:"1",placeholder:"Не задан"});
    field.value = inputs.get(server.id) ?? server.forecast.gib ?? "";
    field.addEventListener("input", () => {inputs.set(server.id,field.value); message.hidden = true;});
    label.append(field);
    const save = make("button","Сохранить");
    save.type = "submit";
    form.append(label,save);
    const message = make("p", null, "load-detail");
    message.setAttribute("role","status");
    message.hidden = true;
    box.append(header, facts, meter, note, summary, form, message);

    function render(f) {
      const amount = f.gib == null ? null : f.gib*2**30;
      const exceeded = amount != null && f.observed >= amount;
      facts.replaceChildren();
      for (const [name,val] of [["Учтено",f.observed],["Прогноз за месяц",f.projected],
         ["В среднем за сутки",f.daily_rate],["Ориентир",amount]]) {
        const pair = make("div");
        pair.append(make("dt",name),make("dd",volume(val)));
        facts.append(pair);
      }
      meter.hidden = amount == null || f.observed == null;
      if (!meter.hidden) {
        meter.max = amount;
        meter.value = Math.min(amount, f.observed);
        meter.classList.toggle("near-limit", f.observed >= amount*.85);
      }
      const coverage = f.elapsed ? 100*f.minutes/f.elapsed : null;
      note.classList.toggle("warn",coverage != null && coverage < 90);
      note.textContent = (coverage != null ? "Покрытие за месяц "+number.format(coverage)+" %" : "Месяц только начался")
        +" · Дней для прогноза "+f.days+" из 7";
      summary.classList.toggle("warn",exceeded || f.exhaust != null);
      summary.textContent = exceeded ? "Расход достиг ориентира."
        : f.exhaust != null ? "При таком темпе расход достигнет ориентира "+utc.format(f.exhaust*1000)+" (UTC)."
        : f.days < 3 ? "Для прогноза нужно три дня с покрытием от 90 %."
        : f.projected == null ? "В этом месяце ещё нет замеров."
        : amount == null ? "Задайте ориентир, чтобы сравнить его с прогнозом."
        : "До ориентира по прогнозу останется "+volume(amount-f.projected)+".";
    }

    render(server.forecast);
    form.onsubmit = async e => {
      e.preventDefault();
      if (saving || active) return;
      const gib = field.value === "" ? null : field.valueAsNumber;
      const body = JSON.stringify({operation:"budget",gib,revision:fleet.revision(server.id)});
      saving = true;
      const controls = [selector,refresh,...periods,...document.querySelectorAll("#forecastRows input, #forecastRows button")];
      controls.forEach(c => c.disabled = true);
      message.hidden = false;
      message.className = "load-detail";
      message.textContent = "Сохраняем…";
      try {
        const response = await fetch(fleet.scoped("/api/analytics",server.id),{
          method:"POST",headers:{"Content-Type":"application/json"},body
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error);
        inputs.delete(server.id);
        render(result.forecast);
        message.textContent = gib == null ? "Ориентир снят." : "Ориентир сохранён.";
        message.classList.add("good");
      } catch (error) {
        message.textContent = error.message === "conflict" ? "Сервер изменился. Обновите страницу."
          : "Не удалось сохранить ориентир. Проверьте соединение и повторите попытку.";
        message.classList.add("error");
      } finally {
        saving = false;
        controls.forEach(c => c.disabled = false);
      }
    };
    return box;
  }

  async function load() {
    if (saving) return;
    active?.abort();
    const controller = active = new AbortController();
    const metric = selector.value;
    const params = new URLSearchParams(location.search);
    params.set("metric",metric);
    params.set("period",period);
    history.replaceState(null,"","?"+params);
    periods.forEach(b => b.setAttribute("aria-pressed",String(period===b.dataset.window)));
    byId("peakResults").hidden = true;
    refresh.disabled = true;
    data = updateCursor = selected = null;
    status("peakStatus","Собираем историю замеров…");
    const timeout = setTimeout(() => controller.abort(),20000);
    try {
      const response = await api("/api/analytics?period="+period+"&metric="+metric,{signal:controller.signal});
      if (active !== controller) return;
      data = response;
      if (!data.servers.length) {
        data = null;
        return status("peakStatus","Добавьте сервер, чтобы увидеть статистику.");
      }
      const any = data.servers.some(s => s.values.some(v => v != null));
      const note = "Максимум за "+steps[data.step]+". Пробелы на графике означают, что замеров нет.";
      status("peakStatus",(any ? note : "За этот период замеров нет.")+" Обновлено в "+clock.format(data.now*1000));
      byId("forecastTitle").textContent = "Трафик профилей · "+month.format(data.now*1000);
      byId("forecastRows").replaceChildren(...data.servers.map(card));
      if (!data.servers.some(s => !hidden.has(s.id))) hidden.clear();
      buildLegend();
      byId("peakResults").hidden = false;
      graph.hidden = byId("peakHint").hidden = legend.hidden = !any;
      draw();
    } catch {
      if (active === controller) status("peakStatus","Не удалось загрузить историю. Нажмите «Обновить».","error");
    } finally {
      clearTimeout(timeout);
      if (active === controller) {active = undefined; refresh.disabled = false;}
    }
  }
  selector.onchange = load;
  periods.forEach(b => b.onclick = () => {period=b.dataset.window;load();});
  refresh.onclick = load;
  load();
}
