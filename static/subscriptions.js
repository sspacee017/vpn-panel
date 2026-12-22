"use strict";

(() => {
  const el = id => document.getElementById(id);
  const api = "/api/subscriptions";
  const fmt = new Intl.DateTimeFormat("ru",{dateStyle:"short",timeStyle:"short"});
  let data, current, busy = false, editing = false;
  const messages = {
    template:"Проверьте серверы и маршруты. На каждом сервере можно выбрать один профиль.",
    invalid:"Проверьте название, лимит устройств и выбранные страны.",
    conflict:"Подписка изменилась в другой вкладке. Обновите страницу.",
    disabled:"Выдача ссылки отключена.",
    not_active:"Профиль больше не доступен. Обновите страницу и выберите другой.",
    unavailable:"Пока нет доступных профилей. Проверьте ограничения и дождитесь следующего замера SSH.",
    slots:"Лимит меньше числа устройств. Сначала заблокируйте лишние устройства."
  };
  function node(tag,text,css) {
    const n=document.createElement(tag);
    if (text) n.textContent=text;
    if (css) n.className=css;
    return n;
  }
  function button(text,action) {
    const b=node("button",text);
    b.type="button"; b.onclick=action; return b;
  }
  function notice(text="",error=false) {
    el("notice").textContent=text;
    el("notice").className=error?"error":"good";
    if(text) el("notice").scrollIntoView({block:"nearest"});
  }
  async function run(task) {
    if(busy) return;
    busy=true;
    el("main").inert=true;
    try {await task();}
    catch(error) {notice(messages[error.message] || "Не удалось получить ответ панели. Обновите страницу.",true);}
    finally {busy=false;el("main").inert=false;}
  }
  async function post(operation,fields={}) {
    const body={operation,id:current?.id,version:current?.version,...fields};
    const response=await fetch(api,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const result=await response.json();
    if(!response.ok) throw new Error(result.error);
    return result;
  }
  function hide() {
    el("subSecret").hidden=true;
    el("subUrl").value="";
    el("subQr").width=0;
  }
  function list() {
    const q=el("searchSub").value.trim().toLocaleLowerCase("ru");
    const rows=data.subscriptions.filter(s=>s.title.toLocaleLowerCase("ru").includes(q)).map(s=>{
      const b=button("",()=>{if(canLeave())show(s);});
      const num=s.devices.filter(d=>!d.blocked).length;
      b.append(node("strong",s.title),node("span",s.enabled?
        "Серверов "+s.destinations.length+" · Устройств "+num+(s.slots?" из "+s.slots:""):"Приостановлена",s.enabled?"":"disabled"));
      if(s.id===current?.id)b.setAttribute("aria-current","true");
      return b;
    });
    el("subList").replaceChildren(...rows);
    if(!rows.length)el("subList").append(node("p",q?"Ничего не найдено":"Подписок пока нет","sub-help"));
  }
  function deviceRow(d) {
    const row=node("div","","sub-device");
    const desc=node("div");
    desc.append(node("strong",d.label),node("span",(d.blocked?"Заблокировано · ":"Последнее обновление · ")+fmt.format(d.last_seen*1000)));
    const controls=node("div","","edit-actions");
    controls.append(button("Переименовать",()=>{
      const label=prompt("Название устройства",d.label)?.trim();
      if(label && label!==d.label)change("rename",{device:d.id,label});
    }),button(d.blocked?"Разрешить":"Заблокировать",()=>{
      if(d.blocked || confirm("Запретить обновление подписки для этого устройства? Скачанные профили продолжат работать."))change(d.blocked?"allow":"block",{device:d.id});
    }),button("Забыть",()=>{
      if(confirm("Удалить запись? При следующем запросе устройство сможет зарегистрироваться заново."))change("forget",{device:d.id});
    }));
    row.append(desc,controls);
    return row;
  }
  function destination(d) {
    const srv=data.servers.find(s=>s.id===d.sid);
    const p=srv?.profiles.find(x=>x.id===d.profile);
    const r=srv?.routes.find(x=>x.id===d.route);
    const div=node("div","","sub-destination");
    const info=node("div");
    info.append(node("strong",d.label),node("span",[srv?.name,p?.name,r?.name].filter(Boolean).join(" · ")));
    const problem=!p?"Нет профиля":!r?"Нет маршрута":p.blocked?"Доступ закрыт":!srv.online?"Нет связи":"";
    div.append(info,node("span",problem,problem?"warn":""));
    return div;
  }
  function show(sub) {
    current=sub;
    editing=false;
    list();hide();notice();
    el("subForm").hidden=true;el("subDetail").hidden=!sub;
    if(!sub) return edit(null);
    el("subTitle").textContent=sub.title;
    el("destList").replaceChildren(...sub.destinations.map(destination));
    el("showLink").hidden=!data.origin;
    el("showLink").disabled=el("exportSub").disabled=!sub.enabled;
    el("rotateSub").hidden=!data.origin;
    el("toggleSub").textContent=sub.enabled?"Приостановить":"Возобновить";
    el("deviceCount").textContent="Устройства · "+sub.devices.filter(d=>!d.blocked).length+(sub.slots?" из "+sub.slots:"");
    el("deviceList").replaceChildren(...sub.devices.map(deviceRow));
    el("hwidHelp").textContent=sub.slots?"Обновления доступны приложениям с X-HWID. Блокировка освобождает место.":"Лимита нет. Здесь видны только приложения, которые передают X-HWID.";
    if(!sub.enabled)notice("Обновления этой подписки приостановлены.");
    else if(!sub.destinations.length)notice("Профили отключены. Выберите новые серверы.",true);
  }
  async function refresh(id) {
    const res=await fetch(api);
    if(!res.ok) throw new Error();
    data=await res.json();
    el("feedMode").textContent=data.demo?"В деморежиме ссылка работает на этом компьютере. Все данные вымышлены.":
      data.origin?"Ссылки обновляются через "+data.origin+". Клиент получит изменения при следующем запросе.":
      "Можно скачать файл с профилями. Для обновлений по ссылке настройте отдельный HTTPS-адрес через --subscription-url.";
    el("newSub").disabled=false;
    show(data.subscriptions.find(s=>s.id===id) || data.subscriptions[0]);
  }
  function change(op,fields={}) {
    run(async()=>{
      const result=await post(op,fields);
      if(op==="save")el("searchSub").value="";
      await refresh(result.id);
      if(op==="save")notice("Подписка сохранена. Новые профили появятся после замера SSH.");
      if(op==="rotate")notice("Старая ссылка отключена. Передайте клиенту новую.");
    });
  }
  function canLeave() {
    return !editing || confirm("Закрыть форму без сохранения изменений?");
  }
  function choice(srv,d) {
    const box=node("div","","sub-choice");
    box.dataset.sid=srv.id;
    const label=node("label","","sub-check");
    const check=node("input");check.type="checkbox";
    label.append(check,document.createTextNode(srv.name));
    box.append(label);
    if(!srv.profiles.length || !srv.routes.length) {
      check.disabled=true;
      const link=node("a",!srv.routes.length?"Настроить маршрут":"Добавить профиль");
      link.href=!srv.routes.length?"/servers?edit="+srv.id:fleet.scoped("/manage",srv.id);
      box.append(link);return box;
    }
    const fields=node("div","","sub-inputs");
    function field(tag,text) {
      const field=node("label",text),control=node(tag);
      field.append(control);fields.append(field);control.required=true;return control;
    }
    const profile=field("select","Профиль"),route=field("select","Маршрут"),country=field("input","Страна или название");
    country.maxLength=48;country.value=d?.label||srv.name;
    profile.add(new Option("Выберите профиль",""));
    for(const p of srv.profiles)profile.add(new Option(p.name+(p.blocked?" · Доступ закрыт":""),p.id));
    if(d)profile.value=d.profile;
    for(const r of srv.routes)route.add(new Option(r.name,r.id));
    if(d)route.value=d.route;
    profile.onchange=()=>{
      const routeId=srv.profiles.find(p=>p.id===profile.value)?.route;
      if(srv.routes.some(r=>r.id===routeId))route.value=routeId;
    };
    check.checked=!!d;
    check.onchange=()=>{
      fields.hidden=!check.checked;
      for(const field of [country,profile,route])field.disabled=!check.checked;
    };
    check.onchange();
    box.append(fields);
    return box;
  }
  function edit(sub) {
    current=sub;
    editing=true;
    hide();list();notice();
    el("subDetail").hidden=true;
    el("subForm").hidden=false;
    el("formHeading").textContent=sub?"Изменить подписку":"Новая подписка";
    el("subName").value=sub?.title||"";
    el("subSlots").value=sub?.slots||0;
    el("cancelSub").hidden=!data.subscriptions.length;
    el("choices").replaceChildren(...data.servers.map(s=>choice(s,sub?.destinations.find(d=>d.sid===s.id))));
    if(!data.servers.length) {
      const link=node("a","Сначала подключите сервер");link.href="/servers";el("choices").append(link);
    }
    el("saveSub").disabled=!data.servers.some(s=>s.profiles.length&&s.routes.length);
  }
  el("subForm").onsubmit=e=>{
    e.preventDefault();
    const destinations=[];
    for(const check of el("choices").querySelectorAll('input[type="checkbox"]:checked')) {
      const box=check.closest(".sub-choice");
      const [profile,route]=box.querySelectorAll("select");
      destinations.push({sid:box.dataset.sid,profile:profile.value,route:route.value,label:box.querySelector(".sub-inputs input").value.trim()});
    }
    if(!destinations.length)return notice("Выберите хотя бы один сервер.",true);
    change("save",{title:el("subName").value.trim(),slots:Number(el("subSlots").value),destinations});
  };
  el("searchSub").oninput=()=>{if(data)list();};
  el("newSub").onclick=()=>{if(canLeave()){edit(null);el("subName").focus();}};
  el("editSub").onclick=()=>{edit(current);el("subName").focus();};
  el("cancelSub").onclick=()=>show(current||data.subscriptions[0]);
  el("refreshSub").onclick=()=>run(()=>refresh(current.id));
  el("rotateSub").onclick=()=>{if(confirm("Заменить ссылку? Старая перестанет выдавать обновления."))change("rotate");};
  el("toggleSub").onclick=()=>change(current.enabled?"pause":"resume");
  el("deleteSub").onclick=()=>{if(confirm("Удалить подписку и список устройств? Профили на серверах останутся."))change("delete");};
  el("showLink").onclick=()=>run(async()=>{
    notice();const result=await post("link");
    el("subSecret").hidden=false;el("subUrl").value=result.url;
    drawQr(el("subQr"),result.url);
    el("subSecret").scrollIntoView({block:"nearest"});
  });
  el("hideLink").onclick=hide;
  el("copySub").onclick=async()=>{
    try {await navigator.clipboard.writeText(el("subUrl").value);notice("Ссылка скопирована.");}
    catch {el("subUrl").select();notice("Скопируйте выделенную ссылку вручную.");}
  };
  el("exportSub").onclick=()=>run(async()=>{
    const result=await post("export");
    const a=node("a");
    a.href=URL.createObjectURL(new Blob([result.text],{type:"text/plain;charset=utf-8"}));
    a.download="space-vpn.txt";document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  });
  window.addEventListener("pagehide",hide);
  fleet.ready.then(()=>run(()=>refresh()));
})();
