// Four-up viewer — standalone web app that renders the three slice views
// and the 3D view from the running Slicer instance via the WebServer API.
// Maps mouse/keyboard gestures back to Slicer (crosshair jump, slice scroll,
// 3D orbit/pan) by hitting /server/viewer/* and /slicer/{slice,threeD}.

const SLICE_VIEWS = ["red", "yellow", "green"];

const state = {
  // info for each slice view — populated lazily, refreshed after interactions
  slice: Object.fromEntries(SLICE_VIEWS.map(v => [v, null])),
  // per-image cache-buster counter so <img> reloads on each request
  tick: 0,
};

// Per-image request coalescer: keeps at most one request in flight per <img>,
// always queues only the most recent URL, and fires the queued URL as soon as
// the previous one finishes.  This is what makes slider / drag updates
// actually visible — otherwise the browser fires N concurrent requests, the
// server serialises them on the Qt main thread, and the newest src keeps
// overwriting the previous one before any response lands.
function makeImageLoader(img) {
  let pending = null;     // most-recently-requested URL (awaiting flush)
  let inFlight = false;
  const onDone = () => {
    img.removeEventListener("load", onDone);
    img.removeEventListener("error", onDone);
    inFlight = false;
    if (pending !== null) {
      const next = pending;
      pending = null;
      fire(next);
    }
  };
  const fire = url => {
    inFlight = true;
    img.addEventListener("load", onDone, { once: true });
    img.addEventListener("error", onDone, { once: true });
    img.src = url;
  };
  return url => {
    if (inFlight) pending = url;
    else fire(url);
  };
}

const statusEl = document.getElementById("status");

init();

async function init() {
  setStatus("connecting…");
  try {
    const resp = await fetch("/server/ping");
    if (!resp.ok) throw new Error("ping " + resp.status);
    setStatus("ok", "ok");
  } catch (e) {
    setStatus("offline", "err");
    console.warn(e);
    return;
  }

  // Block the browser's context menu across the whole app.  Right-drag is
  // reserved for window/level (slices) and dolly-zoom (3D).
  document.addEventListener("contextmenu", evt => evt.preventDefault());

  for (const view of SLICE_VIEWS) wireSliceCell(view);
  wire3DCell();
  subscribeSceneEvents();

  // Initial render for all four views.
  for (const view of SLICE_VIEWS) await refreshSlice(view);
  refreshThreeD();
}

// ─── Slice cells ──────────────────────────────────────────────────────

// One loader per image, reused across interactions.
const loaders = new Map();
function loaderFor(img) {
  let l = loaders.get(img);
  if (!l) { l = makeImageLoader(img); loaders.set(img, l); }
  return l;
}

function wireSliceCell(view) {
  const cell = document.querySelector(`.cell[data-view="${view}"]`);
  const img = cell.querySelector(".viewport");
  const slider = cell.querySelector(".offset");
  const offsetVal = cell.querySelector(".offset-val");

  slider.addEventListener("input", () => {
    const offset = parseFloat(slider.value);
    offsetVal.textContent = offset.toFixed(1) + " mm";
    loaderFor(img)(`/slicer/slice?view=${view}&offset=${offset}&t=${++state.tick}`);
  });

  // Shift + mouse-move without any button → jump crosshair (matches
  // Slicer's Shift+MouseMove).
  img.addEventListener("mousemove", evt => {
    if (!evt.shiftKey || evt.buttons !== 0) return;
    jumpCrosshairFromMouse(view, evt, img);
  });

  // Pointer drag state: button 0 = jump crosshair, button 2 = window/level.
  let dragButton = null;
  let last = null;

  img.addEventListener("mousedown", evt => {
    evt.preventDefault();
    dragButton = evt.button;
    last = { x: evt.clientX, y: evt.clientY };
    if (dragButton === 0) jumpCrosshairFromMouse(view, evt, img);
  });
  window.addEventListener("mouseup", () => { dragButton = null; last = null; });

  window.addEventListener("mousemove", evt => {
    if (dragButton === null || !last) return;
    // Only act on drags that started on THIS cell's image.
    const dx = evt.clientX - last.x;
    const dy = evt.clientY - last.y;
    if (dragButton === 0) {
      if (evt.shiftKey || evt.buttons & 1) {
        jumpCrosshairFromMouse(view, evt, img);
      }
    } else if (dragButton === 2) {
      last = { x: evt.clientX, y: evt.clientY };
      adjustWindowLevel(view, dx, dy, img);
    }
  });

  // Wheel → change slice offset by a small increment.
  img.addEventListener("wheel", evt => {
    evt.preventDefault();
    const info = state.slice[view];
    if (!info) return;
    const range = Math.max(1.0, info.maxOffset - info.minOffset);
    const step = (evt.deltaY > 0 ? 1 : -1) * Math.max(range / 100, 0.1);
    const next = clamp(info.offset + step, info.minOffset, info.maxOffset);
    setSliceOffset(view, next);
  }, { passive: false });
}

function adjustWindowLevel(view, dw, dl, img) {
  fetch("/server/viewer/window-level", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ view, dw, dl }),
  }).catch(e => console.warn(e));
  // Refresh just this view immediately; window/level doesn't change
  // geometry, so the other three panes don't need a refresh.
  loaderFor(img)(`/slicer/slice?view=${view}&t=${++state.tick}`);
}

async function refreshSlice(view) {
  try {
    const r = await fetch(`/server/viewer/slice-info?view=${view}`).then(r => r.json());
    if (!r.ok) throw new Error(r.error || "slice-info failed");
    state.slice[view] = r;

    const cell = document.querySelector(`.cell[data-view="${view}"]`);
    const slider = cell.querySelector(".offset");
    const offsetVal = cell.querySelector(".offset-val");
    const img = cell.querySelector(".viewport");

    slider.min = r.minOffset;
    slider.max = r.maxOffset;
    slider.step = Math.max((r.maxOffset - r.minOffset) / 500, 0.05);
    slider.value = r.offset;
    offsetVal.textContent = `${r.offset.toFixed(1)} mm`;

    loaderFor(img)(`/slicer/slice?view=${view}&t=${++state.tick}`);
  } catch (e) {
    console.warn("refreshSlice", view, e);
  }
}

async function setSliceOffset(view, offset) {
  try {
    await fetch("/server/viewer/slice-offset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ view, offset }),
    });
  } catch (e) { console.warn(e); }
  refreshSlice(view);
}

function jumpCrosshairFromMouse(view, evt, img) {
  const rect = img.getBoundingClientRect();
  // Convert from CSS pixel coordinates on the rendered <img> back to the
  // intrinsic image pixel space the server expects.
  const scaleX = img.naturalWidth  ? img.naturalWidth  / rect.width  : 1;
  const scaleY = img.naturalHeight ? img.naturalHeight / rect.height : 1;
  const x = (evt.clientX - rect.left) * scaleX;
  const y = (evt.clientY - rect.top)  * scaleY;
  fetch("/server/viewer/slice-jump", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      view, x, y,
      imageWidth:  img.naturalWidth,
      imageHeight: img.naturalHeight,
    }),
  }).then(() => {
    // Crosshair jump moves all three slice planes; refresh all of them
    // plus the 3D view.
    for (const v of SLICE_VIEWS) refreshSlice(v);
    refreshThreeD();
  }).catch(e => console.warn(e));
}

// ─── 3D cell ──────────────────────────────────────────────────────────

function wire3DCell() {
  const cell = document.querySelector('.cell[data-kind="threed"]');
  const img = cell.querySelector(".viewport");
  const reset = cell.querySelector("button.reset");

  // Pointer drag state: button 0 = orbit (shift = pan), button 2 = dolly.
  let dragButton = null;
  let last = null;

  img.addEventListener("mousedown", evt => {
    evt.preventDefault();
    dragButton = evt.button;
    last = { x: evt.clientX, y: evt.clientY };
  });
  window.addEventListener("mouseup", () => { dragButton = null; last = null; });

  window.addEventListener("mousemove", evt => {
    if (dragButton === null || !last) return;
    const dx = evt.clientX - last.x;
    const dy = evt.clientY - last.y;
    last = { x: evt.clientX, y: evt.clientY };
    let params;
    if (dragButton === 0) {
      params = evt.shiftKey
        ? `panX=${dx}&panY=${dy}`
        : `orbitX=${dx * 0.4}&orbitY=${dy * 0.4}`;
    } else if (dragButton === 2) {
      // Dolly: drag down (dy > 0) = zoom in (factor > 1).  Matches
      // Slicer's native right-drag zoom direction.  Dolly is
      // multiplicative, so each drag frame sends a small factor.
      const f = 1.0 + dy / 200.0;
      params = `dolly=${Math.max(0.5, Math.min(2.0, f))}`;
    } else {
      return;
    }
    loaderFor(img)(`/slicer/threeD?${params}&t=${++state.tick}`);
  });

  reset.addEventListener("click", () => {
    loaderFor(img)(`/slicer/threeD?lookFromAxis=a&t=${++state.tick}`);
  });
}

function refreshThreeD() {
  const cell = document.querySelector('.cell[data-kind="threed"]');
  const img = cell.querySelector(".viewport");
  loaderFor(img)(`/slicer/threeD?t=${++state.tick}`);
}

// ─── Scene event subscription ─────────────────────────────────────────

function subscribeSceneEvents() {
  try {
    const es = new EventSource("/server/events");
    const bump = () => {
      for (const v of SLICE_VIEWS) refreshSlice(v);
      refreshThreeD();
    };
    es.addEventListener("nodeAdded",     bump);
    es.addEventListener("nodeRemoved",   bump);
    es.addEventListener("sceneImported", bump);
  } catch (e) {
    console.warn("SSE not available", e);
  }
}

// ─── helpers ──────────────────────────────────────────────────────────

function setStatus(text, kind) {
  statusEl.textContent = text;
  statusEl.className = "status" + (kind ? " " + kind : "");
}

function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
