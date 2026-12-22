"use strict";

const accessControls = (() => {
  const get = id => document.getElementById(id);
  const selected = new Set();
  const maxBatch = 200;
  const gib = 1024 ** 3;
  const groupFilter = get("accessGroupFilter");
  const filter = get("accessFilter");
  const selectAll = get("accessAll");
  const batch = get("accessBatch");
  const dialog = get("accessDialog");
  const form = get("accessForm");
  const action = get("accessAction");
  const quota = get("accessQuota");
  const expires = get("accessExpires");
  const group = get("accessGroup");
  const monthly = get("accessMonthly");
  const confirm = get("accessConfirmed");
  const apply = get("accessApply");
  const message = get("accessMessage");
  const reasons = {blocked:"Блокировка", expired:"Срок истёк", quota:"Лимит исчерпан"};
  const errors = {
    stats:"Нет данных о трафике. Проверьте StatsService и счётчики клиента в Xray.",
    not_active:"Профиль больше не доступен. Обновите список.",
    invalid:"Проверьте срок, лимит и название группы. Ссылки в названии недопустимы.",
    confirm:"Подтвердите перезапуск Xray.",
    ssh:"Нет ответа по SSH. Проверьте соединение и статус профиля."
  };
  const hints = {
    extend:"К действующему сроку прибавятся указанные дни. Для истёкшего или бессрочного профиля отсчёт начнётся сегодня.",
    reset:"Расход по лимиту обнулится. История трафика сохранится.",
    block:"Панель приостановит доступ. Профиль и история трафика сохранятся.",
    unblock:"Если срок истёк или лимит исчерпан, доступ останется закрытым.",
    retry:"Панель повторно применит сохранённые ограничения на сервере."
  };
  let visible = [];
  let focusKey;
  let targets = [];
  let submitted = false;
  let opener;
  let initial;

  function pending(p) {
    return Boolean(p.access?.error || Boolean(p.access?.paused) !== Boolean(p.access?.reason));
  }
  function restricted(p) {
    return Boolean(p.access?.paused || p.access?.reason);
  }
  function expiring(p) {
    const seconds = p.access?.expires - dashboard.now;
    return seconds > 0 && seconds <= 7 * 86400;
  }
  function filtered() {
    return Boolean(groupFilter.value || filter.value);
  }
  function clearFilters() {
    groupFilter.value = filter.value = "";
  }
  function filterProfiles(profiles) {
    const names = [...new Set(profiles.map(p => p.access?.group).filter(Boolean))].sort((a,b) => a.localeCompare(b,"ru"));
    const previous = groupFilter.value;
    if (names.length + 2 !== groupFilter.length || names.some((n,i) => n !== groupFilter[i+2].text)) {
      groupFilter.replaceChildren(new Option("Все группы",""), new Option("Без группы","-"),
        ...names.map(name => new Option(name, "+" + name)));
      groupFilter.value = previous;
      if (groupFilter.selectedIndex < 0) groupFilter.value = "";
      get("accessGroups").replaceChildren(...names.map(name => new Option(name,name)));
    }
    return profiles.filter(p => {
      const policy = p.access ?? {};
      if (groupFilter.value && groupFilter.value !== (policy.group ? "+" + policy.group : "-")) return false;
      switch (filter.value) {
        case "open": return !restricted(p) && !pending(p);
        case "pending": return pending(p);
        case "expiring": return expiring(p);
        case "limited": return Boolean(policy.quota);
        case "blocked": return policy.blocked;
        case "expired": return policy.expires != null && policy.expires <= dashboard.now;
        case "quota": return policy.quota && policy.used >= policy.quota;
        default: return true;
      }
    });
  }

  function prepare(rows) {
    visible = rows.filter(p => !p.readonly);
    const ids = new Set(visible.map(p => p.id));
    for (const id of selected) if (!ids.has(id)) selected.delete(id);
    focusKey = document.activeElement?.dataset.accessKey;
  }

  function updateSelection() {
    const count = selected.size;
    selectAll.disabled = !visible.length || visible.length > maxBatch;
    selectAll.checked = count > 0 && count === visible.length;
    selectAll.indeterminate = count > 0 && !selectAll.checked;
    get("accessCount").textContent = count ? "Выбрано " + count + " из " + visible.length
      : visible.length > maxBatch ? "Выберите до 200 профилей или уточните фильтр" : "";
    get("accessClear").hidden = !count;
    batch.disabled = !count;
    for (const box of document.querySelectorAll("#profileRows .access-choice")) {
      box.checked = selected.has(box.value);
      box.disabled = count >= maxBatch && !box.checked;
      box.closest("tr").classList.toggle("access-selected", box.checked);
    }
  }

  function decorate(row,p) {
    const a = p.access ?? {};
    const wrap = make("div",null,"access-name");
    const box = make("input",null,"access-choice");
    box.type = "checkbox";
    box.value = p.id;
    box.dataset.accessKey = "select-" + p.id;
    box.setAttribute("aria-label","Выбрать «" + p.name + "» · " + p.server);
    box.onchange = () => {
      if (box.checked && selected.size < maxBatch) selected.add(p.id);
      else selected.delete(p.id);
      updateSelection();
    };
    const title = pending(p) ? "Не применено" : reasons[a.reason] || "Доступ";
    const button = make("button",title + (a.group ? " · " + a.group : "") + " ›","access-open");
    button.type = "button";
    button.dataset.accessKey = "open-" + p.id;
    button.setAttribute("aria-label","Изменить доступ · «" + p.name + "» · " + p.server + " · " + title);
    button.setAttribute("aria-haspopup","dialog");
    button.setAttribute("aria-controls","accessDialog");
    if (pending(p) || restricted(p)) button.classList.add(pending(p) ? "bad" : "warn");
    button.onclick = () => open([p],button.dataset.accessKey);
    wrap.append(box,row.cells[0].firstChild);
    row.cells[0].append(wrap,button);
    if (a.quota) {
      const ratio = a.used / a.quota;
      const used = make("small",bytes(a.used) + " из " + bytes(a.quota),"access-info");
      used.title = "Расход по лимиту" + (a.monthly ? " за месяц по UTC" : "");
      if (ratio >= .85) used.classList.add("warn");
      row.cells[2].append(used);
    }
    if (a.expires) {
      const until = make("small","До " + calendarDate.format(a.expires*1000),"access-info");
      until.title = fullDate.format(a.expires*1000);
      if (expiring(p) || a.expires <= dashboard.now) until.classList.add("warn");
      row.cells[0].append(until);
    }
  }
  function restore(key) {
    if (!key) return;
    const target = Array.from(get("profileRows").querySelectorAll("[data-access-key]"))
      .find(element => element.dataset.accessKey === key);
    (target || get("accessFilter")).focus({preventScroll:true});
  }
  function finish() { updateSelection(); restore(focusKey); }

  function localDate(seconds) {
    if (!seconds) return "";
    const date = new Date(seconds * 1000);
    return new Date(+date - date.getTimezoneOffset() * 60000).toISOString().slice(0,16);
  }
  function detail(p) {
    const a = p.access ?? {};
    const lines = [p.server + " · " + p.name];
    if (a.paused || a.reason) lines.push((a.paused ? "Доступ закрыт" : "Требуется блокировка") +
      (a.reason ? " · " + reasons[a.reason] : ""));
    if (a.quota) lines.push("Расход " + bytes(a.used) + " из " + bytes(a.quota));
    if (pending(p)) lines.push(a.error ? errorText(a.error) : "Ждём подтверждения от сервера");
    return lines.join("\n");
  }
  function open(profiles,key) {
    if (!profiles.length || dialog.open || submitted) return;
    targets = profiles;
    opener = key;
    form.reset();
    const many = profiles.length > 1;
    const a = many ? {} : profiles[0].access ?? {};
    get("accessFields").hidden = get("accessFields").disabled = false;
    get("profileNotice").hidden = true;
    apply.hidden = false;
    message.hidden = true;
    label("accessCancel","Отмена");
    label("accessTarget", many ? "Профилей выбрано " + profiles.length + " · Серверов " +
      new Set(profiles.map(p => p.sid)).size : detail(profiles[0]));
    get("accessTargets").hidden = !many;
    get("accessTargets").open = false;
    get("accessList").replaceChildren(...profiles.map(p => make("li",detail(p))));
    action.value = "update";
    for (const option of action.options) {
      option.disabled = (option.value === "retry" && !profiles.some(pending)) ||
        (option.value === "unblock" && !profiles.some(p => p.access?.blocked)) ||
        (option.value === "block" && profiles.every(p => p.access?.blocked)) ||
        (option.value === "reset" && !profiles.some(p => p.access?.quota));
    }
    get("accessBulkHint").hidden = !many;
    for (const name of ["Group","Quota","Expires"]) {
      const choice = get("change" + name);
      choice.hidden = !many;
      choice.checked = !many;
      choice.nextElementSibling.htmlFor = many ? choice.id : "access" + name;
    }
    group.value = a.group ?? "";
    monthly.checked = Boolean(a.monthly);
    quota.value = a.quota ? String(a.quota/gib) : "";
    expires.value = localDate(a.expires);
    label("accessZone","Местное время · " + Intl.DateTimeFormat().resolvedOptions().timeZone);
    initial = {group:group.value, quota:quota.value, monthly:monthly.checked, expires:expires.value};
    updateForm();
    dialog.showModal();
    action.focus({preventScroll:true});
    dialog.scrollTop = 0;
  }

  function changes() {
    const body = {operation:action.value,ids:targets.map(p => p.id)};
    if (action.value === "extend") body.days = get("accessDays").valueAsNumber;
    if (action.value !== "update") return body;
    const many = targets.length > 1;
    if (many ? get("changeGroup").checked : group.value.trim() !== initial.group)
      body.group = group.value.trim();
    if (many ? get("changeQuota").checked :
        quota.value !== initial.quota || monthly.checked !== initial.monthly) {
      body.quota = quota.value ? Math.round(quota.valueAsNumber * gib) : null;
      body.monthly = Boolean(body.quota && monthly.checked);
    }
    if (many ? get("changeExpires").checked : expires.value !== initial.expires)
      body.expires = expires.value ? Math.floor(new Date(expires.value).getTime() / 1000) : null;
    return body;
  }
  function updateForm() {
    const edit = action.value === "update";
    get("accessUpdate").hidden = !edit;
    get("accessExtend").hidden = get("accessDays").disabled = action.value !== "extend";
    get("accessHint").hidden = edit;
    label("accessHint",hints[action.value] || "");
    group.disabled = !edit || !get("changeGroup").checked;
    quota.disabled = !edit || !get("changeQuota").checked;
    expires.disabled = get("clearExpires").disabled = !edit || !get("changeExpires").checked;
    get("accessMonthlyRow").hidden = monthly.disabled = quota.disabled || !quota.value;
    const body = changes();
    const restrictedChange = !edit || "quota" in body || "expires" in body;
    get("accessConsent").hidden = !restrictedChange;
    confirm.required = restrictedChange;
    if (!restrictedChange) confirm.checked = false;
    apply.disabled = !restrictedChange && !("group" in body);
    apply.classList.toggle("danger",action.value === "block");
    apply.classList.toggle("primary",action.value !== "block");
    apply.textContent = edit ? "Сохранить" : action.selectedOptions[0].text;
  }

  function errorText(code) {
    return errors[code] || editorErrors[code] || "Проверьте состояние сервера и профиля.";
  }
  function notify(text,failed = false) {
    message.hidden = false;
    message.textContent = text;
    message.classList.toggle("error",failed);
    if (failed) message.scrollIntoView({block:"nearest"});
  }
  function summary(text) {
    notify(text,true);
    get("accessFields").hidden = apply.hidden = true;
    label("accessCancel","Закрыть");
  }
  form.onsubmit = async event => {
    event.preventDefault();
    if (submitted || apply.disabled || apply.hidden || !form.reportValidity()) return;
    const payload = changes();
    payload.confirmed = confirm.checked;
    if (payload.quota != null && (!Number.isSafeInteger(payload.quota) || payload.quota < 1))
      return notify("Укажите лимит от 1 байта до 8 388 608 ГиБ, не включая верхнюю границу.",true);
    if (payload.expires != null && !(payload.expires > 0 && payload.expires <= 253402300799))
      return notify("Проверьте дату окончания доступа.",true);
    submitted = get("accessFields").disabled = apply.disabled = get("accessCancel").disabled = true;
    notify("Сохраняем изменения…");
    try {
      const response = await fetch("/api/access",{
        method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)
      });
      const result = await response.json();
      if (!response.ok) {
        notify(errorText(result.error),true);
        return;
      }
      const report = "Панель сохранила настройки для " + result.updated + " из " + payload.ids.length + ".";
      if (result.errors.length) {
        const failed = result.errors.map(item => {
          const name = targets.find(p => p.sid === item.sid)?.server ?? "Сервер";
          return name + " · " + errorText(item.error);
        });
        summary([report, "Серверы не подтвердили изменение доступа.", ...failed].join("\n"));
      } else {
        label("profileNotice",report);
        get("profileNotice").hidden = false;
      }
      for (const id of payload.ids) selected.delete(id);
      updateSelection();
      await refresh();
      if (!result.errors.length) dialog.close();
    } catch {
      summary("Подтверждение не получено. Проверьте условия доступа перед повторной попыткой.");
      await refresh();
    } finally {
      submitted = get("accessFields").disabled = apply.disabled = get("accessCancel").disabled = false;
      confirm.checked = false;
      updateForm();
    }
  };
  form.oninput = event => {
    message.hidden = true;
    if (event.target !== confirm) confirm.checked = false;
    updateForm();
  };
  get("clearExpires").onclick = () => {
    expires.value = "";
    expires.dispatchEvent(new Event("input",{bubbles:true}));
  };
  get("accessCancel").onclick = () => dialog.close();
  dialog.oncancel = event => { if (submitted) event.preventDefault(); };
  dialog.onclose = () => {
    if (opener) restore(opener);
    else (batch.disabled ? selectAll.disabled ? filter : selectAll : batch).focus({preventScroll:true});
  };
  groupFilter.onchange = filter.onchange = () => renderTable();
  selectAll.onchange = () => {
    selected.clear();
    if (selectAll.checked && visible.length <= maxBatch) for (const p of visible) selected.add(p.id);
    updateSelection();
  };
  batch.onclick = () => open(visible.filter(p => selected.has(p.id)));
  get("accessClear").onclick = () => {
    selected.clear();
    updateSelection();
    (selectAll.disabled ? filter : selectAll).focus({preventScroll:true});
  };

  return {filter:filterProfiles, prepare, decorate, finish, clearFilters, filtered, restricted};
})();
