// Render a JSON Schema method spec into an HTML form, and read the form
// back into {args, kwargs}.
//
// Schema shape (produced by SlicerServerLib/introspection.py):
//
//   {
//     title, description,
//     properties: {
//       args:   { type: "array", prefixItems: [ <paramSchema>, ... ],
//                 minItems, maxItems },
//       kwargs: { type: "object", additionalProperties: true },
//     },
//     "x-returns": <typeSchema>,
//     "x-var-positional": bool,
//     "x-var-keyword": bool,
//   }
//
// Each paramSchema has a "title" (parameter name) and a type specifier.

export function renderForm(container, schema, onSubmit) {
  container.innerHTML = "";
  container.classList.add("visible");

  const h = document.createElement("h5");
  h.textContent = schema.title || "(method)";
  container.appendChild(h);

  const sig = document.createElement("div");
  sig.className = "sig";
  sig.textContent = signatureString(schema);
  container.appendChild(sig);

  if (schema.description) {
    const d = document.createElement("div");
    d.className = "doc";
    d.textContent = schema.description;
    container.appendChild(d);
  }

  const prefixItems = ((schema.properties || {}).args || {}).prefixItems || [];
  const inputs = [];

  for (const paramSchema of prefixItems) {
    const row = document.createElement("div");
    row.className = "row";

    const label = document.createElement("label");
    label.textContent = paramSchema.title || "(arg)";
    row.appendChild(label);

    const valueCell = document.createElement("div");
    const input = buildInput(paramSchema);
    valueCell.appendChild(input.el);

    const hint = typeHintString(paramSchema);
    if (hint) {
      const h = document.createElement("span");
      h.className = "hint";
      h.textContent = " " + hint;
      valueCell.appendChild(h);
    }

    row.appendChild(valueCell);
    container.appendChild(row);
    inputs.push({ name: paramSchema.title, paramSchema, read: input.read });
  }

  if (schema["x-var-keyword"]) {
    const row = document.createElement("div");
    row.className = "row";
    const label = document.createElement("label");
    label.textContent = "kwargs (JSON)";
    row.appendChild(label);
    const ta = document.createElement("textarea");
    ta.placeholder = "{}";
    row.appendChild(ta);
    container.appendChild(row);
    inputs.push({ name: "__kwargs__", read: () => {
      const t = ta.value.trim();
      if (!t) return { __kwargs__: {} };
      try { return { __kwargs__: JSON.parse(t) }; }
      catch { throw new Error("kwargs must be valid JSON"); }
    }});
  }

  const actions = document.createElement("div");
  actions.className = "actions";
  const callBtn = document.createElement("button");
  callBtn.textContent = "Call";
  callBtn.type = "button";
  const elapsed = document.createElement("span");
  elapsed.className = "elapsed";
  actions.appendChild(callBtn);
  actions.appendChild(elapsed);
  container.appendChild(actions);

  callBtn.addEventListener("click", async () => {
    let args = [];
    let kwargs = {};
    try {
      for (const inp of inputs) {
        if (inp.name === "__kwargs__") {
          kwargs = inp.read().__kwargs__;
        } else {
          args.push(inp.read());
        }
      }
    } catch (e) {
      onSubmit({ ok: false, error: String(e) }, 0);
      return;
    }
    callBtn.disabled = true;
    const t0 = performance.now();
    try {
      const r = await onSubmit({ args, kwargs });
      const ms = Math.round(performance.now() - t0);
      elapsed.textContent = `${ms} ms`;
    } finally {
      callBtn.disabled = false;
    }
  });
}

function signatureString(schema) {
  const items = ((schema.properties || {}).args || {}).prefixItems || [];
  const parts = items.map(p => {
    const name = p.title || "?";
    const hint = typeHintString(p);
    return hint ? `${name}: ${hint}` : name;
  });
  if (schema["x-var-positional"]) parts.push("*args");
  if (schema["x-var-keyword"]) parts.push("**kwargs");
  const ret = typeHintString(schema["x-returns"] || {});
  return `(${parts.join(", ")})${ret ? " → " + ret : ""}`;
}

function typeHintString(paramSchema) {
  if (!paramSchema) return "";
  if (paramSchema["x-mrml-class"]) return paramSchema["x-mrml-class"];
  if (paramSchema["x-vtk-class"])  return paramSchema["x-vtk-class"];
  if (paramSchema.enum)            return `Literal[${paramSchema.enum.map(JSON.stringify).join(",")}]`;
  if (paramSchema.type === "array") {
    const items = paramSchema.items || {};
    return `list[${typeHintString(items) || "any"}]`;
  }
  if (paramSchema.type === "object")   return "dict";
  if (paramSchema.type === "integer")  return "int";
  if (paramSchema.type === "number")   return "float";
  if (paramSchema.type === "string")   return "str";
  if (paramSchema.type === "boolean")  return "bool";
  if (paramSchema.type === "null")     return "None";
  if (paramSchema.oneOf)               return paramSchema.oneOf.map(typeHintString).filter(Boolean).join(" | ");
  return "";
}

function buildInput(paramSchema) {
  // MRML node picker.
  if (paramSchema["x-mrml-class"]) {
    const combo = document.createElement("mrml-combo");
    combo.setAttribute("class-name", paramSchema["x-mrml-class"]);
    return {
      el: combo,
      read: () => combo.value || null,
    };
  }

  // Enum → select.
  if (paramSchema.enum) {
    const sel = document.createElement("select");
    for (const v of paramSchema.enum) {
      const opt = document.createElement("option");
      opt.value = JSON.stringify(v);
      opt.textContent = String(v);
      sel.appendChild(opt);
    }
    if ("default" in paramSchema) sel.value = JSON.stringify(paramSchema.default);
    return { el: sel, read: () => JSON.parse(sel.value) };
  }

  // Boolean → checkbox.
  if (paramSchema.type === "boolean") {
    const cb = document.createElement("input");
    cb.type = "checkbox";
    if (paramSchema.default === true) cb.checked = true;
    return { el: cb, read: () => cb.checked };
  }

  // Number / integer → numeric input.
  if (paramSchema.type === "integer" || paramSchema.type === "number") {
    const input = document.createElement("input");
    input.type = "number";
    if (paramSchema.type === "integer") input.step = "1";
    if ("default" in paramSchema) input.value = String(paramSchema.default);
    return {
      el: input,
      read: () => {
        if (input.value === "") return null;
        const n = paramSchema.type === "integer" ? parseInt(input.value, 10) : parseFloat(input.value);
        if (Number.isNaN(n)) throw new Error(`${paramSchema.title}: not a number`);
        return n;
      },
    };
  }

  // Arrays / dicts → JSON textarea fallback.
  if (paramSchema.type === "array" || paramSchema.type === "object") {
    const ta = document.createElement("textarea");
    ta.placeholder = paramSchema.type === "array" ? "[]" : "{}";
    if ("default" in paramSchema) ta.value = JSON.stringify(paramSchema.default, null, 2);
    return {
      el: ta,
      read: () => {
        const t = ta.value.trim();
        if (!t) return paramSchema.type === "array" ? [] : {};
        try { return JSON.parse(t); }
        catch { throw new Error(`${paramSchema.title}: invalid JSON`); }
      },
    };
  }

  // Default: string.
  const input = document.createElement("input");
  input.type = "text";
  if ("default" in paramSchema && paramSchema.default !== null) {
    input.value = String(paramSchema.default);
  }
  return {
    el: input,
    read: () => input.value === "" ? null : input.value,
  };
}
