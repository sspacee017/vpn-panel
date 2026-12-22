"use strict";

const fleet = (() => {
  const picker = document.getElementById("server");
  const query = new URLSearchParams(location.search);
  let servers = [];
  const scope = query.get("server") || "all";

  function scoped(path, id = scope) {
    const url = new URL(path, location.origin);
    url.searchParams.set("server", id);
    return url.pathname + url.search + url.hash;
  }

  function navigate(id) {
    const query = new URLSearchParams(location.search);
    query.delete("profile");
    query.delete("route");
    query.set("server", id);
    location.assign(location.pathname + "?" + query);
  }

  function navLink(path, text) {
    const link = document.createElement("a");
    link.href = path;
    link.textContent = text;
    return link;
  }
  const header = document.querySelector(".top-inner nav");
  if (header && !header.querySelector('a[href="/subscriptions"]')) {
    header.querySelector('a[href="/manage"]')?.before(navLink("/subscriptions","Подписки"));
  }
  document.querySelector(".tool-links")?.append(navLink("/tools?tab=analytics","Сравнение серверов"));

  async function init() {
    const response = await fetch("/api/servers");
    if (!response.ok) throw new Error();
    const data = await response.json();
    servers = data.servers;
    if (data.demo) {
      const badge = document.createElement("span");
      badge.textContent = "Демо";
      badge.className = "demo";
      document.querySelector(".brand").after(badge);
    }
    if (picker) {
      if (!data.servers.length) return location.replace("/servers");
      if (scope !== "all" && !data.servers.some(s => s.id === scope)) return navigate("all");
      if (picker.required && scope === "all" && data.servers.length === 1) return navigate(data.servers[0].id);
      picker.append(...data.servers.map(s => new Option(s.name, s.id)));
      picker.value = picker.required && scope === "all" ? "" : scope;
      picker.onchange = () => navigate(picker.value);
      document.querySelectorAll("nav a, .tool-links a").forEach(a => {
        if (a.pathname !== "/subscriptions" && (!a.hash || a.pathname !== location.pathname)) a.href = scoped(a.href);
      });
    }
    return data;
  }
  const ready = init().catch(() => {
    const error = document.createElement("p");
    error.className = "error";
    error.textContent = "Список серверов недоступен. Обновите страницу.";
    document.querySelector("main").prepend(error);
  });
  function revision(id = scope) {
    return servers.find(server => server.id === id)?.revision;
  }

  return {ready, scoped, scope, revision};
})();
