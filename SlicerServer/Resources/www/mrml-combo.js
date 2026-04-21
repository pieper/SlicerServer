// <mrml-combo class-name="vtkMRMLScalarVolumeNode"> — a <select> populated
// from /slicer/mrml, kept live via /server/events (see events.js wiring).

const BUS = new EventTarget();   // shared pub/sub for all combos

let _eventSource = null;

function ensureEventSource() {
  if (_eventSource) return _eventSource;
  try {
    _eventSource = new EventSource("/server/events");
    _eventSource.addEventListener("nodeAdded",     e => BUS.dispatchEvent(new CustomEvent("scene", { detail: JSON.parse(e.data) })));
    _eventSource.addEventListener("nodeRemoved",   e => BUS.dispatchEvent(new CustomEvent("scene", { detail: JSON.parse(e.data) })));
    _eventSource.addEventListener("sceneImported", e => BUS.dispatchEvent(new CustomEvent("scene", { detail: { class: "*" } })));
    _eventSource.addEventListener("sceneClosed",   e => BUS.dispatchEvent(new CustomEvent("scene", { detail: { class: "*" } })));
    _eventSource.onerror = () => { /* EventSource auto-reconnects */ };
  } catch (e) {
    console.warn("SSE unavailable — falling back to 5s polling", e);
    setInterval(() => BUS.dispatchEvent(new CustomEvent("scene", { detail: { class: "*" } })), 5000);
  }
  return _eventSource;
}

async function fetchNodes(className) {
  const qs = `?class=${encodeURIComponent(className)}`;
  const [ids, names] = await Promise.all([
    fetch(`/slicer/mrml/ids${qs}`).then(r => r.ok ? r.json() : []),
    fetch(`/slicer/mrml${qs}`).then(r => r.ok ? r.json() : []),
  ]);
  return ids.map((id, i) => ({ id, name: names[i] || id }));
}

class MrmlCombo extends HTMLElement {
  static get observedAttributes() { return ["class-name"]; }

  constructor() {
    super();
    this._select = null;
    this._refresh = null;
    this._onScene = this._onScene.bind(this);
  }

  connectedCallback() {
    ensureEventSource();
    this._render();
    BUS.addEventListener("scene", this._onScene);
    this._reload();
  }

  disconnectedCallback() {
    BUS.removeEventListener("scene", this._onScene);
  }

  attributeChangedCallback(name, _old, _new) {
    if (name === "class-name") this._reload();
  }

  get value() { return this._select ? this._select.value : ""; }
  set value(v) { if (this._select) this._select.value = v; }

  _render() {
    this.innerHTML = "";
    this._select = document.createElement("select");
    this._refresh = document.createElement("button");
    this._refresh.textContent = "↻";
    this._refresh.className = "refresh";
    this._refresh.title = "Refresh node list";
    this._refresh.type = "button";
    this._refresh.addEventListener("click", () => this._reload());
    this.appendChild(this._select);
    this.appendChild(this._refresh);
  }

  _onScene(e) {
    const cls = this.getAttribute("class-name") || "";
    const evClass = e.detail && e.detail.class;
    if (!evClass || evClass === "*" || evClass === cls || cls === "") {
      this._reload();
    }
  }

  async _reload() {
    const cls = this.getAttribute("class-name") || "vtkMRMLNode";
    const prev = this.value;
    try {
      const nodes = await fetchNodes(cls);
      this._select.innerHTML = "";
      const emptyOpt = document.createElement("option");
      emptyOpt.value = "";
      emptyOpt.textContent = nodes.length ? "— select —" : "(none)";
      this._select.appendChild(emptyOpt);
      for (const n of nodes) {
        const opt = document.createElement("option");
        opt.value = n.id;
        opt.textContent = `${n.name} — ${n.id}`;
        this._select.appendChild(opt);
      }
      if (prev) this._select.value = prev;
    } catch (e) {
      console.warn("mrml-combo reload failed", e);
    }
  }
}

customElements.define("mrml-combo", MrmlCombo);
