// SlicerServer module explorer — top-level client.

import { renderForm } from "./schema-form.js";

const state = {
  kind: "module",       // "module" | "system"
  target: null,         // module name, e.g. "endoscopy"  OR  system namespace, e.g. "app"
  subkind: "logic",     // "logic" | "widget" — only for modules
  methodName: null,
  lastModules: [],
  lastSystem: [],
};

const els = {
  status: document.getElementById("status"),
  modulesFilter: document.getElementById("modulesFilter"),
  modulesList: document.getElementById("modulesList"),
  systemList: document.getElementById("systemList"),
  breadcrumb: document.getElementById("breadcrumb"),
  methods: document.getElementById("methods"),
  form: document.getElementById("form"),
  response: document.getElementById("response"),
};

init();

async function init() {
  setStatus("connecting…");
  try {
    const ping = await jget("/server/ping");
    setStatus("ok", "ok");
    console.log("SlicerServer version", ping.version);
  } catch (e) {
    setStatus("offline", "err");
    els.response.textContent = `Could not reach /server/ping — is the server started?\n${e}`;
    return;
  }

  const [modsResp, sysResp] = await Promise.all([
    jget("/server/modules"),
    jget("/server/system"),
  ]);
  state.lastModules = modsResp.modules || [];
  state.lastSystem = sysResp.namespaces || [];

  renderSystemList();
  renderModulesList();

  els.modulesFilter.addEventListener("input", renderModulesList);
}

function setStatus(text, kind) {
  els.status.textContent = text;
  els.status.className = "status" + (kind ? ` ${kind}` : "");
}

function renderSystemList() {
  els.systemList.innerHTML = "";
  for (const ns of state.lastSystem) {
    const li = document.createElement("li");
    li.textContent = `slicer.${ns}`;
    li.addEventListener("click", () => selectSystem(ns, li));
    els.systemList.appendChild(li);
  }
}

function renderModulesList() {
  const q = (els.modulesFilter.value || "").trim().toLowerCase();
  els.modulesList.innerHTML = "";

  // Bucket by primary category; "" means uncategorised.  A module with
  // multiple categories appears under each (mirrors the Slicer module
  // panel behaviour).
  const buckets = new Map();
  for (const m of state.lastModules) {
    if (q && !m.name.toLowerCase().includes(q) && !m.key.toLowerCase().includes(q)) continue;
    const cats = (m.categories && m.categories.length) ? m.categories : [""];
    for (const c of cats) {
      if (!buckets.has(c)) buckets.set(c, []);
      buckets.get(c).push(m);
    }
  }

  // Sort categories; "" (uncategorised) sinks to the bottom.
  const catNames = [...buckets.keys()].sort((a, b) => {
    if (a === "" && b !== "") return 1;
    if (b === "" && a !== "") return -1;
    return a.localeCompare(b);
  });

  for (const cat of catNames) {
    const mods = buckets.get(cat);
    mods.sort((a, b) => a.name.localeCompare(b.name));
    const catLi = document.createElement("li");
    catLi.className = "cat-header";
    catLi.textContent = cat || "Uncategorized";
    els.modulesList.appendChild(catLi);
    for (const m of mods) {
      const li = document.createElement("li");
      li.className = "module-item";
      li.textContent = m.name;
      if (m.categories && m.categories.length > 1) {
        const extra = document.createElement("span");
        extra.className = "cat";
        extra.textContent = "also: " + m.categories.filter(c => c !== cat).join(", ");
        li.appendChild(extra);
      }
      li.addEventListener("click", () => selectModule(m, li));
      els.modulesList.appendChild(li);
    }
  }
}

async function selectModule(m, liEl) {
  markActive(els.modulesList, liEl);
  markActive(els.systemList, null);
  state.kind = "module";
  state.target = m.key;
  state.subkind = "logic";
  state.methodName = null;
  els.form.classList.remove("visible");
  els.response.textContent = "";

  setBreadcrumb([m.name]);
  try {
    const desc = await jget(`/server/modules/${encodeURIComponent(m.key)}`);
    renderMethodsForModule(desc);
  } catch (e) {
    els.methods.innerHTML = "";
    els.response.className = "response err";
    els.response.textContent = `Failed to describe module: ${e}`;
  }
}

async function selectSystem(ns, liEl) {
  markActive(els.systemList, liEl);
  markActive(els.modulesList, null);
  state.kind = "system";
  state.target = ns;
  state.subkind = null;
  state.methodName = null;
  els.form.classList.remove("visible");
  els.response.textContent = "";

  setBreadcrumb([`slicer.${ns}`]);
  try {
    const desc = await jget(`/server/system/${encodeURIComponent(ns)}`);
    renderMethodsForSystem(ns, desc);
  } catch (e) {
    els.methods.innerHTML = "";
    els.response.className = "response err";
    els.response.textContent = `Failed to describe namespace: ${e}`;
  }
}

function renderMethodsForModule(desc) {
  els.methods.innerHTML = "";
  for (const kind of ["logic", "widget", "test"]) {
    const section = desc[kind];
    if (!section) continue;
    const wrap = document.createElement("div");
    wrap.className = "method-section";
    const h = document.createElement("h4");
    h.textContent = `${kind} — ${section.class}`;
    wrap.appendChild(h);
    const list = document.createElement("div");
    list.className = "method-list";
    for (const mname of section.methods) {
      const btn = document.createElement("button");
      btn.textContent = mname;
      btn.type = "button";
      btn.addEventListener("click", () => selectMethod(kind, mname, btn));
      list.appendChild(btn);
    }
    wrap.appendChild(list);
    els.methods.appendChild(wrap);
  }
}

function renderMethodsForSystem(ns, desc) {
  els.methods.innerHTML = "";
  const wrap = document.createElement("div");
  wrap.className = "method-section";
  const h = document.createElement("h4");
  h.textContent = `${desc.class} — slicer.${ns}.*`;
  wrap.appendChild(h);
  const list = document.createElement("div");
  list.className = "method-list";
  for (const mname of desc.methods) {
    const btn = document.createElement("button");
    btn.textContent = mname;
    btn.type = "button";
    btn.addEventListener("click", () => selectMethod(null, mname, btn));
    list.appendChild(btn);
  }
  wrap.appendChild(list);
  els.methods.appendChild(wrap);
}

async function selectMethod(kind, methodName, btnEl) {
  // Highlight
  for (const b of els.methods.querySelectorAll("button")) b.classList.remove("active");
  btnEl.classList.add("active");

  state.methodName = methodName;
  state.subkind = kind;
  setBreadcrumb([
    state.kind === "module" ? state.lastModules.find(m => m.key === state.target)?.name || state.target : `slicer.${state.target}`,
    ...(kind ? [kind] : []),
    methodName,
  ]);

  let schemaUrl;
  if (state.kind === "module") {
    schemaUrl = `/server/modules/${encodeURIComponent(state.target)}/${kind}/${encodeURIComponent(methodName)}/schema`;
  } else {
    schemaUrl = `/server/system/${encodeURIComponent(state.target)}/${encodeURIComponent(methodName)}/schema`;
  }

  let schema;
  try {
    schema = await jget(schemaUrl);
  } catch (e) {
    els.form.classList.remove("visible");
    els.response.className = "response err";
    els.response.textContent = `Failed to fetch schema: ${e}`;
    return;
  }

  renderForm(els.form, schema, async (payload) => {
    let invokeUrl;
    if (state.kind === "module") {
      invokeUrl = `/server/modules/${encodeURIComponent(state.target)}/${kind}/${encodeURIComponent(methodName)}`;
    } else {
      invokeUrl = `/server/system/${encodeURIComponent(state.target)}/${encodeURIComponent(methodName)}`;
    }
    try {
      const resp = await jpost(invokeUrl, payload);
      showResponse(resp);
      return resp;
    } catch (e) {
      showResponse({ ok: false, error: String(e) });
    }
  });
}

function setBreadcrumb(parts) {
  els.breadcrumb.innerHTML = "";
  parts.forEach((p, i) => {
    if (i > 0) {
      const s = document.createElement("span");
      s.className = "sep";
      s.textContent = "›";
      els.breadcrumb.appendChild(s);
    }
    const span = document.createElement("span");
    if (p === "logic" || p === "widget") span.className = "kind";
    span.textContent = p;
    els.breadcrumb.appendChild(span);
  });
}

function markActive(ul, liEl) {
  if (!ul) return;
  for (const li of ul.querySelectorAll("li")) li.classList.remove("active");
  if (liEl) liEl.classList.add("active");
}

function showResponse(resp) {
  const ok = resp && resp.ok;
  els.response.className = "response " + (ok ? "ok" : "err");
  els.response.textContent = JSON.stringify(resp, null, 2);
}

async function jget(url) {
  const r = await fetch(url, { headers: { "Accept": "application/json" } });
  const body = await r.json();
  if (body.ok === false) throw new Error(body.error || `HTTP ${r.status}`);
  return body;
}

async function jpost(url, payload) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "Accept": "application/json" },
    body: JSON.stringify(payload || {}),
  });
  // Keep the body even on ok:false — caller will render it.
  return r.json();
}
