# SlicerServer MVP — Plan

> Scope-down of [vision.md](vision.md). Goal: a small, useful, demo-able slice
> that proves the "Slicer-as-web-service" shape.  **Trusted client only** — no auth,
> no sandbox, no origin policy.  Restrictions come later in the full vision.

---

## 1. What we're building

A Slicer scripted loadable module named `SlicerServer` that, once loaded, exposes a
Slicer instance's **live module APIs** over HTTP so a browser client can drive it:

- **Logic slots** — every method of every installed module's `*Logic` class.
- **Widget slots** — every method of every installed module's widget (some modules only
  do interesting things here, e.g. `onApplyButton`).
- **System namespaces** — curated pass-throughs for `slicer.app.*` and `slicer.util.*`
  (things like `processEvents`, `getNode`, `loadVolume`, `arrayFromVolume` where it makes
  sense to expose them directly for convenience).
- **MRML data I/O** — handled by the built-in Slicer WebServer's existing `/slicer/*`
  endpoints (GET/POST nodes, volumes, transforms).  `SlicerServer` ensures WebServer
  is started and its relevant handlers are enabled.
- **Live scene events** via Server-Sent Events — `/server/events` streams MRML
  scene changes (node add/remove/modify) to the browser so the client never polls.
  Requires a small hook added to the core WebServer (§ 6.5).
- **Introspected JSON Schema** — every callable advertises a JSON schema derived from
  type hints + docstrings.  The same schema validates incoming requests.
- **A static web client** bundled in `Resources/` — module selector on the left,
  schema-driven auto-generated form on the right, MRML combo boxes populated live
  from the MRML endpoints.

Both pieces ship together so that loading the extension and pointing a browser at
`http://localhost:2016/SlicerServer/` gets you a working demo.

---

## 2. URL layout

All SlicerServer-owned routes live under `/server/`. The built-in Slicer WebServer
`/slicer/*` and `/dicom/*` routes stay as-is.

```
# Discovery
GET  /server/modules                         → { modules: [{name, hasLogic, hasWidget, categories}] }
GET  /server/modules/<Name>                  → { logic: {class, methods:[…]}, widget: {class, methods:[…]} }
GET  /server/modules/<Name>/<kind>/schema    → JSON Schema for all methods on logic|widget
GET  /server/modules/<Name>/<kind>/<method>/schema  → JSON Schema for one method

# Invocation
POST /server/modules/<Name>/<kind>/<method>  body: {args: [...], kwargs: {...}}
                                              → {ok, result, warnings, elapsed_ms}

# System namespaces (curated)
GET  /server/system                          → { namespaces: ["app", "util"] }
GET  /server/system/<ns>/schema              → schemas for all exposed members
POST /server/system/<ns>/<method>            → same response shape as module calls

# Live scene events (Server-Sent Events)
GET  /server/events?classes=vtkMRMLScalarVolumeNode,…   long-lived text/event-stream
     events: nodeAdded, nodeRemoved, nodeModified, sceneClosed, sceneImported

# Static client
GET  /SlicerServer/                          → index.html (Resources/www/index.html)
GET  /SlicerServer/<path>                    → other static assets
```

`<kind>` is `logic` or `widget`. Keeping them separate in the URL makes it obvious
which object the call targets and avoids name collisions (both define `setup`, `cleanup`,
etc.).

---

## 3. Introspection rules

### 3.1 Which modules get exposed

Walk `slicer.app.moduleManager().modulesNames()`. For each name:

- Logic object: `slicer.modules.<name>.logic()` when present (for loadable and scripted
  modules), else `slicer.util.getModuleLogic(<Name>)` fallback, else `None`.
- Widget object: `slicer.modules.<name>.widgetRepresentation()` is a C++ widget; for
  scripted modules use `slicer.modules.<name>.widgetRepresentation().self()` to get the
  Python `ScriptedLoadableModuleWidget` instance. Non-scripted modules expose no Python
  widget → `widget` section is absent.

### 3.2 Which methods get exposed

For each object, enumerate `dir(obj)` and keep members that pass all of:

- Callable (`callable(getattr(obj, name))`).
- Does not start with `_` (no dunders or private).
- Not inherited from the `object` / `QObject` / `vtkObjectBase` hierarchy (filter by
  walking `type(obj).__mro__` and excluding anything whose defining class is in a
  built-in base).
- Not listed in `SKIP_METHODS` — a small hardcoded deny list for things we know
  don't round-trip cleanly (`setup`, `cleanup`, `exit`, `enter`, anything returning a
  `QWidget` subclass, etc.). Keep this short; default-allow is the MVP philosophy.

### 3.3 Method schemas

Use `inspect.signature()` + `typing.get_type_hints()`:

| Python annotation | JSON Schema |
|---|---|
| `int` | `{"type": "integer"}` |
| `float` | `{"type": "number"}` |
| `str` | `{"type": "string"}` |
| `bool` | `{"type": "boolean"}` |
| `list[T]` / `List[T]` | `{"type": "array", "items": <T>}` |
| `dict[str, T]` | `{"type": "object", "additionalProperties": <T>}` |
| `Optional[T]` / `T \| None` | `<T>` with `"nullable": true` (OpenAPI) or `oneOf: [<T>, {type: "null"}]` |
| `Literal["a", "b"]` | `{"enum": ["a", "b"]}` |
| `vtkMRMLXxxNode` | `{"type": "string", "x-mrml-class": "vtkMRMLXxxNode", "description": "MRML node ID"}` |
| `vtkObject` subclass | `{"type": "string", "x-vtk-class": "<className>", "description": "not recommended for MVP"}` |
| No annotation | `{}` (permissive; runtime will coerce strings for common primitives) |

Docstrings populate `description`. For parameter descriptions, parse Google/NumPy-style
docstrings with a tiny regex pass (fall back to empty).

The per-method schema:

```json
{
  "title": "EndoscopyLogic.saveOrientationAtIndex",
  "description": "Save the camera orientation at the given resampled-curve index.",
  "type": "object",
  "properties": {
    "args": {
      "type": "array",
      "prefixItems": [
        {"type": "integer", "title": "resampledCurvePointIndex"}
      ],
      "minItems": 1, "maxItems": 1
    },
    "kwargs": {"type": "object", "additionalProperties": true}
  },
  "required": ["args"],
  "x-returns": {"type": "null"}
}
```

### 3.4 System namespace exposure

Hand-curated allowlists shipped in the module:

```python
APP_EXPOSED = {
    "processEvents": slicer.app.processEvents,
    "applicationLogic": slicer.app.applicationLogic,   # wrapper returns class name
    "mainWindow": lambda: slicer.app.mainWindow().__class__.__name__,
    "pythonManager": lambda: slicer.app.pythonManager().__class__.__name__,
    "layoutManager": lambda: slicer.app.layoutManager().__class__.__name__,
    "quit": slicer.app.quit,                           # dangerous-but-useful
}

UTIL_EXPOSED = {
    "loadVolume", "loadSegmentation", "loadModel", "loadTransform",
    "saveNode", "getNode", "getNodes", "getNodesByClass",
    "arrayFromVolume", "updateVolumeFromArray",
    "pip_install",
    "tryWithErrorDisplay",
    "delayDisplay",
    "confirmOkCancelDisplay",
    "errorDisplay", "infoDisplay", "warningDisplay",
    "openAddDataDialog",
    "mainWindow", "selectedModule", "selectModule", "moduleNames",
}
```

Schemas for these are introspected from `slicer.util.*` the same way module methods are.
Additions cost one line each — the list grows as demos need them.

---

## 4. Request pipeline

```
HTTP request
   └─> BaseRequestHandler.handleRequest   (Slicer main thread, synchronous)
         │
         ├─ parse URL → (Name, kind, method) tuple
         ├─ load schema from cache (rebuilt when module list changes)
         ├─ jsonschema.validate(body, schema)    # 400 on fail
         ├─ resolve MRML refs: for each arg whose schema has "x-mrml-class",
         │       replace string ID with slicer.mrmlScene.GetNodeByID(id)
         │       → 404 on missing / class mismatch
         ├─ obj.<method>(*args, **kwargs)        # runs on main Qt thread
         ├─ serialize_result(returned)            # § 5
         └─ JSON response {ok, result, elapsed_ms}
```

Errors become `{ok: false, error: {type, message, traceback?}}` with HTTP 4xx/5xx.
Tracebacks only included when a debug flag on the module's logic is set — default on in
MVP because there's no security concern.

### Threading

Slicer's WebServer already dispatches on the Qt main thread via `QSocketNotifier`, so
the module method runs inline with the UI thread — same as if the user had clicked a
button. This is **intentional for MVP**: long-running methods will freeze the UI, and
that's acceptable feedback. Later we add a `POST /server/jobs` async dispatch.

---

## 5. Result serialization

```python
def serialize_result(value):
    # Pass-through for JSON primitives
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [serialize_result(v) for v in value]
    if isinstance(value, dict):
        return {str(k): serialize_result(v) for k, v in value.items()}

    # MRML nodes → ID reference (client re-fetches via /slicer/mrml)
    if isinstance(value, slicer.vtkMRMLNode):
        return {"_ref": "mrml", "id": value.GetID(), "class": value.GetClassName(),
                "name": value.GetName()}

    # VTK objects → class name + repr, no payload
    if isinstance(value, vtk.vtkObjectBase):
        return {"_ref": "vtk", "class": value.GetClassName()}

    # numpy arrays → shape + dtype summary, no payload
    try:
        import numpy as np
        if isinstance(value, np.ndarray):
            return {"_ref": "ndarray", "shape": list(value.shape), "dtype": str(value.dtype)}
    except ImportError: pass

    # Qt objects → class name
    if isinstance(value, qt.QObject):
        return {"_ref": "qt", "class": value.__class__.__name__}

    # Fallback: repr, clearly marked
    return {"_ref": "opaque", "type": type(value).__name__, "repr": repr(value)[:200]}
```

This is the rule from your prompt: "nothing big like a numpy array or vtk object would
be returned" — we return descriptors instead, and the client can fetch bulk data through
the MRML endpoints if needed.

---

## 6. Ensuring the MRML endpoints are up

On module startup, `SlicerServerLogic.startServer()`:

1. Import `WebServer` module via `slicer.modules.webserver` (load it if not loaded via
   `slicer.util.selectModule("WebServer")` then reselect previous).
2. Start the server via `slicer.modules.WebServerWidget.logic.start()` (or whatever the
   precise API is — will confirm during implementation).
3. Register our `SlicerServerRequestHandler` by appending to
   `webServerLogic.requestHandlers`. Mirrors the pattern in `slicer-mcp-server.py`.
4. Ensure the `SlicerRequestHandler` (MRML) and `StaticPagesRequestHandler` are also
   in the list — they are by default.
5. `enableExec` stays off. We don't need it; our introspection gives structured access.

Stopping the module reverses these steps and deregisters our handler.

---

## 6.5. Core WebServer hook for long-lived connections

Today the `SlicerHTTPServer.SlicerRequestCommunicator` runs the handler, writes a
single `Content-Length`-bounded response, and unconditionally closes the socket
([`WebServer.py:473-516`](../../../slicer/slicer-skill/slicer-source/Modules/Scripted/WebServer/WebServer.py#L473)).
No existing handler — in Slicer or in any extension — keeps a connection open.

For SSE (and later, WebSocket), add a small hook that lets a handler take ownership
of the socket:

```python
# In WebServerLib/BaseRequestHandler.py — new sentinel
KEEP_OPEN = object()   # handleRequest may return (contentType, KEEP_OPEN)

# In WebServer.py SlicerRequestCommunicator.onReadable (~line 454), after handleRequest:
if responseBody is KEEP_OPEN:
    # Handler has taken ownership; write initial headers (200 + contentType + no
    # Content-Length) and transfer the socket + QSocketNotifier to the handler.
    self._writeHeadersForStream(contentType)
    handler.onConnectionTakeover(
        socket=self.connectionSocket,
        writeNotifier=self.writeNotifier,
        readNotifier=self.readNotifier,
    )
    del self.server.requestCommunicators[self.connectionSocket.fileno()]
    return  # no further lifecycle on this connection from the communicator
```

The handler is then responsible for closing the socket when the client disconnects or
the scene shuts down. `BaseRequestHandler` grows one optional method:

```python
def onConnectionTakeover(self, socket, writeNotifier, readNotifier):
    """Called when handleRequest returned (contentType, KEEP_OPEN).
    Default: close immediately (the handler forgot to override)."""
    socket.close()
```

**Scope**: ~30 lines split across `BaseRequestHandler.py` and `WebServer.py`. Fully
backward-compatible — every existing handler returns a real body, not the sentinel.
Ship as one PR against `Slicer/Slicer` core; the second PR brings SlicerServer's
SSE handler that consumes the hook.

This hook is not SSE-specific. A later WebSocket handler would use the same
takeover path to do the HTTP→WS upgrade and own the socket from then on.

### SSE handler inside SlicerServer

```python
class EventsRequestHandler(BaseRequestHandler):
    def canHandleRequest(self, uri, method, requestBody):
        return 1.0 if method == b"GET" and uri.path == b"/server/events" else 0.0

    def handleRequest(self, uri, method, requestBody):
        self._subscribers_pending.append({"classes": parse_classes(uri.query)})
        return (b"text/event-stream", KEEP_OPEN)

    def onConnectionTakeover(self, socket, writeNotifier, readNotifier):
        sub = self._subscribers_pending.pop()
        sub["socket"] = socket
        sub["writeNotifier"] = writeNotifier
        self._subscribers.append(sub)
        # Observers are installed once at startup; each relevant scene event
        # iterates self._subscribers and writes "event: nodeAdded\ndata: {...}\n\n"
        # to each matching socket.
```

On module startup the handler installs three MRML scene observers:

```python
scene = slicer.mrmlScene
self._obsIds = [
    scene.AddObserver(slicer.vtkMRMLScene.NodeAddedEvent,   self._onNodeAdded),
    scene.AddObserver(slicer.vtkMRMLScene.NodeRemovedEvent, self._onNodeRemoved),
    scene.AddObserver(slicer.vtkMRMLScene.EndImportEvent,   self._onSceneImported),
]
```

`nodeModified` is tricky — per-node observers on every node would be heavy. MVP emits
only `nodeAdded` / `nodeRemoved` / `sceneImported` / `sceneClosed`. Per-node
modify events become a later capability subscription (matching the vision-doc
capability scoping); the client falls back to a refetch on user action for now.

### Why not WebSocket for MVP

WebSocket requires the HTTP→WS upgrade handshake (RFC 6455), masked-frame parsing,
ping/pong, close codes — maybe 300 lines of protocol code. SSE needs zero protocol
code beyond `data: <json>\n\n`, works through any proxy, auto-reconnects in
`EventSource`, and is perfect for one-way server→client push which is 100% of the
MVP need. Take the WebSocket path when we need client→server streaming (e.g.
collaborative cursors or XR pose streams), not before.

---

## 7. The web client

Minimal, framework-light. **Vanilla JS + fetch + a tiny JSON-Schema form renderer** —
no build step, no bundler. All under `SlicerServer/Resources/www/`:

```
www/
├── index.html
├── app.js              # router, state, fetch helpers
├── schema-form.js      # renders a form from a JSON Schema
├── mrml-combo.js       # custom element <mrml-combo class="vtkMRMLScalarVolumeNode">
├── style.css
└── icon.svg
```

### 7.1 Layout

```
┌───────────────┬───────────────────────────────────┐
│ Modules       │  [Endoscopy  ▸  EndoscopyLogic]   │
│ (searchable)  │  ────────────────────────────     │
│ - CropVolume  │  Methods:                          │
│ - DICOM       │  ▸ getNumberOfControlPoints        │
│ - Endoscopy  ▸│  ▸ saveOrientationAtIndex          │
│ - SegmentEdit │  ▾ setControlPointsByResampling…   │
│ - …           │                                    │
│               │  ┌────── form ──────────────────┐ │
│ [system]      │  │ inputCurve: [vol combo     ▾]│ │
│  - app        │  │                               │ │
│  - util       │  │        [ Call ]               │ │
│               │  └───────────────────────────────┘ │
│               │  Response:                          │
│               │  { "_ref": "opaque", "type": ...}   │
└───────────────┴───────────────────────────────────┘
```

### 7.2 Behavior

- On load: `GET /server/modules`, `GET /server/system` → populate left pane.
- Click module → `GET /server/modules/<Name>` → show logic + widget sections, each
  with a collapsible list of methods.
- Click method → `GET /server/modules/<Name>/<kind>/<method>/schema` →
  `schema-form.js` builds `<input>` / `<select>` / `<textarea>` / `<mrml-combo>`
  elements recursively from the schema.
- `<mrml-combo>` fetches `/slicer/mrml?class=<x-mrml-class>` at mount time and
  subscribes to `/server/events` via `EventSource` (§ 6.5). On `nodeAdded` /
  `nodeRemoved` / `sceneImported` events whose class matches the combo's
  `x-mrml-class`, the combo rebuilds its `<option>` list. No polling. A single
  `EventSource` connection is shared across all combos via a tiny pub/sub singleton
  in `app.js`.
- "Call" button: `POST` with `{args, kwargs}`, display the JSON response in a pretty
  view, with clickable links for `_ref: "mrml"` entries that open the MRML node's raw
  JSON in a side panel (re-using `/slicer/mrml/<id>`).
- Tiny status bar at the bottom showing last call latency + HTTP code.
- Schema-form renderer covers: object, string, integer, number, boolean, enum, array
  (add/remove rows), `x-mrml-class`. That's enough for ~90% of logic methods and all of
  the curated system calls.

### 7.3 Why vanilla

- No framework install step — a real Slicer extension author can open one HTML file.
- Trivially inspectable and hackable at Project Week.
- Keeps the demo reproducible years from now — no version-pinning of a JS framework.

---

## 8. File layout of the extension

```
SlicerServer/
├── CMakeLists.txt                 # extension top-level
├── SlicerServer.png               # extension icon
├── README.md
├── LICENSE
├── docs/
│   ├── vision.md                  # the big plan (already present)
│   └── mvp-plan.md                # this file
├── SlicerServer/                  # the scripted loadable module
│   ├── CMakeLists.txt
│   ├── SlicerServer.py            # module + widget + logic
│   ├── SlicerServerLib/
│   │   ├── __init__.py
│   │   ├── introspection.py       # module/logic/widget enumeration + schema builder
│   │   ├── serializer.py          # serialize_result
│   │   ├── system_api.py          # APP_EXPOSED, UTIL_EXPOSED
│   │   ├── request_handler.py     # SlicerServerRequestHandler(BaseRequestHandler)
│   │   └── validator.py           # thin wrapper around jsonschema
│   ├── Resources/
│   │   ├── Icons/SlicerServer.png
│   │   └── www/                   # static web client (§ 7)
│   └── Testing/
│       └── Python/
│           └── test_SlicerServer.py
```

`slicer.util.pip_install("jsonschema")` happens in the module's `__init__` to pull in
the one runtime dep we need. `jsonschema` is already on PyPI for the Slicer Python
version.

---

## 9. Milestones

Each milestone is runnable end-to-end.

### M0 — Extension stub boots (½ day)
- `CMakeLists.txt`, empty `SlicerServer.py` that registers a module with a one-button
  widget: "Start SlicerServer". Verifies the extension loads cleanly.

### M1 — Request handler wired to WebServer (½ day)
- `SlicerServerRequestHandler` that handles `/server/ping` returning `{ok: true}`.
- "Start" button starts the Slicer WebServer (if needed) and registers the handler.
- Browser-testable: `curl http://localhost:2016/server/ping`.

### M2 — Module discovery + schema (1–2 days)
- Implement `introspection.py`: enumerate modules, classify logic vs widget, filter
  methods, build per-method JSON Schema from type hints and docstrings.
- Endpoints: `/server/modules`, `/server/modules/<Name>`, `/server/modules/<Name>/<kind>/schema`.
- One acceptance test: Endoscopy's `EndoscopyLogic.saveOrientationAtIndex` produces
  the expected schema.

### M3 — Invocation pipeline (1 day)
- Validate request against schema; resolve MRML refs; call method on main thread;
  serialize result; return JSON.
- Acceptance test: invoke `util.getNodesByClass("vtkMRMLScalarVolumeNode")` via HTTP
  after loading the MRHead sample, get back a list of `{_ref: mrml, …}` entries.

### M3.5 — Core WebServer takeover hook + SSE (1 day)
- Upstream PR against `Slicer/Slicer` adding `KEEP_OPEN` sentinel and
  `onConnectionTakeover` to `BaseRequestHandler` / `SlicerHTTPServer` (§ 6.5).
- `EventsRequestHandler` in SlicerServer installs MRML scene observers, fans out
  `nodeAdded` / `nodeRemoved` / `sceneImported` events as SSE frames to every
  subscribed client, filtered by the `classes` query parameter.
- Acceptance test: `curl -N http://localhost:2016/server/events?classes=vtkMRMLScalarVolumeNode`
  then in another shell trigger `POST /server/system/util/loadVolume` — a
  `nodeAdded` SSE frame appears on the curl stream within ~10 ms.

### M4 — System namespaces (½ day)
- Expose `APP_EXPOSED` + `UTIL_EXPOSED` under `/server/system/app/*` and
  `/server/system/util/*`.
- Acceptance test: `POST /server/system/util/loadVolume {args: [".../MRHead.nrrd"]}`
  loads a volume and returns its MRML ref.

### M5 — Web client (2–3 days)
- Build the vanilla JS UI as described in § 7. Serve it via a `StaticPagesRequestHandler`
  rooted at `Resources/www/`.
- Demo script: load MRHead via the form, list volumes, call a SegmentStatistics or
  SampleData method, confirm results.

### M6 — Polish + demo recording (½ day)
- Fix the top 5 rough edges discovered during M5.
- Short screencast of the end-to-end flow for sharing.

**Total budget: ~1 week of focused work + small upstream Slicer PR in M3.5.**
Serious slippage risks are (a) type-hint coverage in real Logic classes (many
methods have no annotations — permissive fallback handles it, but the form UX will
be thin) and (b) finding out that certain Qt widget methods error when called
outside an active user interaction (we deny-list and move on).

---

## 10. Explicit non-goals (for this MVP)

These all belong to the vision doc, not this MVP:

- ❌ AuthN/AuthZ, per-capability tokens, signed manifests.
- ❌ Sandbox iframe, CSP, postMessage bridge, origin policy.
- ❌ Remote compute tier / MONAILabel generalization.
- ❌ STOW-RS / WADO-RS RetrieveURL extensions to DICOMweb.
- ❌ Async job queue (everything is synchronous main-thread).
- ❌ Streaming / binary payloads (use the existing `/slicer/volumes/…` endpoints).
- ❌ Pyodide on the client side (vanilla JS is enough).
- ❌ Cross-machine deployment (localhost trusted only).

If we need any of these mid-MVP, we're over scope — stop and revise.

---

## 11. Why this is still impactful

Three reasons this scoped-down version is worth building now:

1. **It exposes an honest API surface.** The current Slicer WebServer has `/slicer/exec`
   (unbounded Python) on one end and a hand-maintained set of endpoints on the other.
   An introspected, schema-documented endpoint per module method is a new abstraction
   that didn't exist before and that the sandbox vision depends on.

2. **It's a concrete integration target.** Anyone (OHIF plugin dev, browser-based
   workflow tool, test harness, remote automation script) can drive Slicer through a
   documented, self-describing JSON API *today* with no Slicer-specific client code.
   The schema response is the contract.

3. **The web client is the seed of the sandbox module UX.** The same schema-form
   renderer and MRML-combo custom element become the reference implementation that
   sandboxed modules will later consume via the postMessage bridge. Nothing about the
   client in § 7 is MVP-throwaway — it promotes directly into the vision.
