# Sandboxed Web Modules for 3D Slicer — Vision

> This is the long-term vision document. For the near-term MVP scope that is actually
> being built, see [mvp-plan.md](mvp-plan.md).

## 1. What Slicer already gives you (reuse, don't reinvent)

The built-in **WebServer module** (`Modules/Scripted/WebServer/`) is already ~80% of the IO substrate this proposal needs:

| Existing capability | What it is | Why it matters here |
|---|---|---|
| **DICOMweb QIDO/WADO** (`DICOMRequestHandler.py:73-171`) | Queries `ctkDICOMDatabase`, serves studies/series/instances as JSON+DICOM | The "controlled DICOM-based IO" already exists — just bare-bones (only subset of QIDO; no STOW, no WADO-RS RetrieveURL). |
| **Pluggable `BaseRequestHandler`** (`BaseRequestHandler.py`) | `canHandleRequest` / `handleRequest` contract | Natural extension point for a new `/modules/<id>/…` capability API without touching core. |
| **Static serving + URI rewrites** | Bundled OHIF at `/browse.html` | The module-UI host is already a thing — an iframe at `/modules/<id>/ui/` is a trivial extension. |
| **CORS + OPTIONS preflight** (`WebServer.py:475-489`) | Binary global flag, `*` origin | Must become per-capability / per-origin for this proposal; foundation is there. |
| **MRML-over-HTTP** (~25 endpoints in `SlicerRequestHandler.py`) | Nodes/volumes/segmentations/screenshots/tracking as JSON+NRRD | The "expose core Slicer primitives as web API" story is partly done. It's under-documented and unscoped, but the shape is there. |
| **OHIF v3 bundled** | Points at `/dicom` endpoints | OHIF-as-frontend is already a first-class deployment — just needs mode where OHIF is remote and Slicer is the DICOMweb+API server. |

**Critical gap**: `/slicer/exec` calls `exec(source, globals())` with no restriction (`SlicerRequestHandler.py:135-137`). The doc (`webserver.md:536`) explicitly warns "effectively the same as giving the user of the API the password". This is the exact opposite of what we want and must be disabled by default in the sandbox deployment.

**Precedents for remote-kernel Slicer control** already exist: SlicerJupyter runs a ZMQ Jupyter kernel inside Slicer, polled every 10 ms from the Qt event loop — external notebooks already drive Slicer. MONAILabel's Slicer plugin (`MONAILabelLib/client.py`) is a clean REST-over-multipart client for remote inference. Both are reference architectures, not competitors.

---

## 2. The real design question

The sharper framing after the research is:

> **Define a module contract where the module is a web app (HTML/JS/WASM/Pyodide), runs in a CSP-locked iframe, and reaches Slicer functionality *only* through a capability-scoped HTTP/postMessage API. The same module must be able to request compute from three tiers — browser, Slicer host, remote GPU — without knowing which tier actually served it.**

The Extension Index survey shows why this matters:
- **~75% of extensions** define Qt widgets. None of that UI translates — but the *logic* (MRML ops, VTK pipelines, slicer.cli.run) is what we actually want to expose.
- **~20%** shell out to native binaries (elastix, dcm2niix, UKFTractography, ANTs). Pure-Python/Pyodide can't touch those; either WASM ports (ITK-WASM has many of these) or a remote-compute tier is mandatory.
- **VTK operations dominate** (~6,858 grep hits vs 1,454 MRML, 353 array). That's the real API surface to expose — but exposing raw VTK to a sandbox breaks isolation. Instead expose *operations* (resample, decimate, threshold, distance transform) keyed to VTK filters.

---

## 3. Proposed architecture

```
┌────────────────────────────────────────────────────────────────┐
│  Browser (user machine OR OHIF server)                          │
│                                                                  │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │ Module iframe — CSP: sandbox, no same-origin              │  │
│  │   HTML/CSS/JS  +  Pyodide (optional)                      │  │
│  │   └─ postMessage ──┐                                       │  │
│  └────────────────────┼───────────────────────────────────────┘  │
│                       ▼                                           │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │ Host shim (parent page / OHIF extension)                  │  │
│  │  • auth token, capability check, rate limit               │  │
│  │  • rewrites postMessage ↔ fetch(/caps/...)                │  │
│  └─────────────────────┬─────────────────────────────────────┘  │
└────────────────────────┼─────────────────────────────────────────┘
                         │  HTTPS + OAuth2/mTLS
                         ▼
┌────────────────────────────────────────────────────────────────┐
│  Slicer WebServer (localhost or remote)                         │
│   ┌─────────────────┐ ┌────────────────┐ ┌──────────────────┐ │
│   │ /dicomweb       │ │ /caps/<name>   │ │ /modules/<id>/ui │ │
│   │ QIDO/WADO/STOW  │ │ capability API │ │ static bundle    │ │
│   └─────────────────┘ └────────┬───────┘ └──────────────────┘ │
│                                ▼                                │
│   ┌──────────────────────────────────────────────────────────┐│
│   │ Capability router: volumes, segmentations, markups,       ││
│   │   transforms, segment-editor-effects, vtk-ops, cli-ops    ││
│   │   Each capability is whitelisted per module manifest      ││
│   └──────────────────────────────────┬──────────────────────┘ │
│                                       │                         │
└───────────────────────────────────────┼─────────────────────────┘
                                        │
                    ┌───────────────────┼──────────────────┐
                    ▼                   ▼                  ▼
            Browser-local        Slicer host        Remote burst
           (Pyodide + WASM)   (Slicer Python,      (MONAILabel-style
            ITK-WASM,          slicer.cli.run,      REST; AWS Batch,
            WebGPU compute)    existing CLIs)       Modal, Beam, etc.)
```

### The three-tier compute model

| Tier | Runtime | Good for | Today's maturity (Apr 2026) |
|---|---|---|---|
| **T1: Browser sandbox** | Pyodide (numpy/scipy/scikit-image), ITK-WASM, VTK-WASM, WebGPU | Deterministic data prep, small volume ops, interactive 2D seg, visualization, `SlicerCaseIterator`-class iteration UIs | Pyodide is production-ready; ITK-WASM is mature; WebGPU shipped in Chrome/Edge/Safari; VTK-WASM still rough for volume rendering. |
| **T2: Slicer host** | Existing Slicer Python in the running app | Anything that needs MRML/native filters/existing CLIs or the user's GPU driver; low-latency interactive work (nnInteractive-style prompt refinement) | The `slicer.cli.run` + MRML API is already the fast path; this is what `/slicer/*` and `/caps/*` route to. |
| **T3: Remote burst** | Containerized Slicer or model-serving backend, auto-provisioned | Full-study inference (nnU-Net, TotalSegmentator, MONAI bundles), large-cohort Radiomics, training jobs | MONAILabel already does this pattern over REST+NII.GZ. Serverless GPU (Modal, Beam, Runpod) and batch (AWS Batch, Nextflow) are mainstream now; no Slicer-specific wrapper exists. |

The *point* of the architecture is that the module's API calls are tier-agnostic:
```python
# Pyodide side — module code
vol = await slicer.volumes.get(study_uid, series_uid)   # T1 fetch via DICOMweb
seg = await slicer.segment.infer("totalsegmentator", vol, budget="auto")
#    └─ router picks: T1 if wasm model + <300MB volume,
#                     T2 if local GPU available,
#                     T3 otherwise → returns when done
await slicer.segmentations.save(seg, study_uid)         # STOW to PACS
```

### The module manifest (capability declaration)

```yaml
# sandbox-module.yaml — shipped with the web bundle
id: org.example.lesion-tracker
version: 0.3.1
entrypoint: index.html
runtime: [html, pyodide]          # hints, not requirements
capabilities:
  dicomweb:
    scope: [qido, wado]            # no stow unless explicitly needed
  volumes:
    read: [selected-series]        # user-selected only, not all-scene
    write: none
  segmentations:
    read: [own]                    # only segs this module created
    write: [own]
  segment-editor-effects: [threshold, grow-from-seeds, logical-ops]
  compute:
    tiers: [t1-preferred, t2-fallback, t3-if-gpu]
    max-seconds: 120
    max-memory-mb: 2048
  network:
    origins: []                    # pure-local; no third-party calls
signed-by: <cert fingerprint>       # optional: publisher identity
```

User approves capabilities at install/first-run (browser-extension style). Anything outside the manifest is a 403. This is the answer to "safe execution of modules from unknown developers" — not "Python sandbox" (which is nearly impossible to make tight) but "the Python *has no pathways* to anything not granted".

### The IO interface: DICOMweb + capability API, nothing else

Two narrow gates:
1. **DICOMweb** for pixel data in/out (QIDO/WADO/STOW) — the "controlled DICOM-based IO". Extend the existing handler to add STOW-RS and WADO-RS RetrieveURL.
2. **`/caps/<name>`** for Slicer primitives — one route per capability, with JSON request/response schemas. These are *verbs*, not Python bindings:
   - `POST /caps/segment-editor/threshold` `{volume_ref, lo, hi} → {segmentation_ref}`
   - `POST /caps/vtk-ops/resample` `{volume_ref, spacing, interp} → {volume_ref}`
   - `POST /caps/cli/run` `{name, params}` (whitelisted CLIs only)
   - `POST /caps/compute/submit` `{op, payload, budget} → {job_id}` (dispatches T1/T2/T3)

This keeps the attack surface small and auditable. Compare to the current `/slicer/exec`: unbounded Python vs. ~30 schema-bound verbs.

---

## 4. How this scales gracefully

**Case A — SlicerCaseIterator in a sandbox.** The module is an HTML page with Prev/Next buttons and a table. It calls `/dicomweb/studies?PatientID=...`, renders a 2D preview via Cornerstone.js, optionally runs a light check in Pyodide. Zero GPU. Runs offline. This is ~100 lines and mostly parallels the existing Qt widget without any compute.

**Case B — Interactive edit with SegmentEditor effects.** Module loads a series, lets the user paint seeds, calls `POST /caps/segment-editor/grow-from-seeds`. The router picks T1 (WASM-compiled SimpleITK region-growing, <200 MB volume) or T2 (existing Slicer Python `qMRMLSegmentEditorWidget` effect — that's the 1,040 grep hits). User never sees the difference.

**Case C — nnInteractive-style with prompt refinement.** Same module, but each click sends `POST /caps/compute/submit {op: "sam-interactive", volume_ref, prompts}`. Budget says "interactive" (<500 ms), router tries T2 with local GPU; if no GPU, spills to T3 (serverless GPU endpoint). The existing MONAILabel client's multipart upload pattern is exactly this.

**Case D — Full-study nnU-Net / TotalSegmentator.** Module calls `POST /caps/compute/submit {op: "totalsegmentator", budget: "offline-ok"}`. T3 mandatory (model too big for browser, user may not have GPU). Result written back via STOW-RS. Module polls `/caps/compute/status/<job_id>`. This is MONAILabel generalized — same contract, different backend.

The reason this scales is that **the module doesn't change between cases** — only the manifest's `compute.tiers` and `max-*` hints change, and the router decides where work goes.

---

## 5. Security & auth (full version)

- **Transport**: HTTPS mandatory for non-localhost; self-signed accepted for localhost only with first-run TOFU confirmation.
- **Auth**: OAuth2/OIDC at the WebServer boundary. For browser↔WebServer: short-lived bearer tokens bound to user session. For remote OHIF↔Slicer: mTLS or signed JWT with audience=slicer-webserver.
- **Per-capability tokens**: the manifest-approved capability set is encoded in the token claims. Even with a stolen token, the attacker is confined to the capability set.
- **Origin enforcement**: not `*`. Replace the global `enableCORS` bool with a per-module allowlist derived from the manifest's `network.origins` and the served path.
- **Sandbox boundary**: module iframe has `sandbox="allow-scripts"` (no `allow-same-origin`, no `allow-top-navigation`); all calls go through a postMessage bridge in the parent page which adds auth and enforces capability.
- **Kill switch**: `/slicer/exec` remains disabled in sandboxed deployments; `enableExec=False` should become `enableExec=never` when the sandboxed-modules handler is registered.

---

## 6. Minimal prototype — 4-step plan (full vision)

### Step 1 — Harden what's there (1–2 weeks)
- Add STOW-RS and WADO-RS RetrieveURL to `DICOMRequestHandler`.
- Replace the global `enableCORS` with a per-path origin policy structure.
- Add a `/caps/health` capability router and the plumbing for per-module auth tokens.

### Step 2 — Ship a hello-world sandboxed module (1 week)
- Registers a handler at `/modules/<id>/…`.
- Serves a trivial HTML iframe that calls `/dicomweb/studies` and renders a Cornerstone.js viewer.
- Proves the iframe CSP + postMessage bridge + capability manifest plumbing end-to-end.
- Target: SlicerCaseIterator replica as the reference "T1-only" module.

### Step 3 — Expose 3 real capabilities (2–3 weeks)
- `/caps/segment-editor/{threshold, grow-from-seeds, logical-ops}` — dispatches to `qMRMLSegmentEditorWidget` on the Slicer main thread.
- `/caps/vtk-ops/{resample, smooth, decimate}` — direct VTK filter calls.
- `/caps/cli/run` with a whitelist of 2–3 existing CLIs.

### Step 4 — Remote burst tier (2–4 weeks)
- Define `/caps/compute/submit` and `/caps/compute/status/<job>`.
- MONAILabel-compatible REST backend as the default T3.
- Stretch: Modal.com or Runpod serverless GPU recipe.

**Parallel track — module SDK**: a minimal JS client and Python/Pyodide counterpart.

---

## 7. What to borrow, what to build

**Borrow**:
- **MONAILabel client** — exact template for T3 REST.
- **OHIF extension points** — a Slicer-sandbox-modules OHIF extension.
- **ITK-WASM + VTK-WASM** — for T1 heavy lifting in Pyodide.
- **Pyodide `pyodide.http` + `micropip`** — fetch + dynamic install.
- **browser extension permission model** — manifest-approved capabilities UX.

**Build**:
- Capability router + schemas (~30 verbs).
- Module manifest + signing/verification.
- Compute-tier dispatcher.
- Sandbox iframe host + postMessage bridge.
- Three reference modules.

---

## 8. Risks and open questions

1. **Qt event loop blocking**: the WebServer runs synchronously on the main thread. Capability calls that take >50 ms will freeze Slicer's UI. Either add a worker-thread pool for `/caps` or require async dispatch with explicit job IDs. Probably both.
2. **Large volume transport**: Pyodide↔WebServer for a 500 MB NRRD is not free; zero-copy via SharedArrayBuffer (needs COOP/COEP headers on the docroot) is the escape hatch.
3. **Signing & distribution**: who signs modules? Is there a Slicer-hosted registry?
4. **WebGPU portability**: Chrome/Edge/Safari 2026 all ship WebGPU, but subgroups/collective ops vary; Mac/Windows/Linux driver quirks remain.
5. **SlicerJupyter overlap**: worth considering whether the `/caps` router should be the unified transport and SlicerJupyter becomes a client of it.

---

## 9. Project Week lens

A sandboxed-module model would let a team:

- Start from a boilerplate web module and fork it in-browser.
- Develop against a public demo DICOMweb endpoint on day 1 — no Slicer install required for teammates doing frontend.
- Ship a working demo as a URL, not a binary.
- Keep cost zero on T1 prototypes; opt into T3 GPU only when the model works.

That's the "useful code for complex medical workflows" payoff: lower activation energy, browser-first demos, trust boundary so clinical partners can run community modules on real data without security review per module — the manifest *is* the security review.
