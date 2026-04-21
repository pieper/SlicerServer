"""
Viewer-integration helpers for the Four-up demo.

Exposes a small surface under ``/server/viewer/*`` that the standalone
four-up web app needs but that the built-in ``/slicer/*`` API does not
cover:

* ``GET  /server/viewer/slice-info?view=red|yellow|green`` — metadata for
  a named slice view (current offset, scroll range, orientation, logical
  dimensions, the 4×4 XYToRAS matrix) so the client can build a slider
  and convert click pixels to RAS coordinates.

* ``POST /server/viewer/crosshair`` ``{ras: [x,y,z]}`` — move the 3D
  crosshair and jump all three slice views through that point.  Mirrors
  Slicer's Shift+MouseMove behaviour.

* ``POST /server/viewer/slice-jump`` ``{view, x, y, imageWidth,
  imageHeight}`` — client sends pixel coordinates on the slice image it
  just fetched; server converts to RAS via the slice's XYToRAS matrix
  and calls the crosshair jump above.  Saves the client from having to
  invert the matrix itself.

Image rendering (``/slicer/slice?view=red&offset=X``,
``/slicer/threeD?orbitX=…``) is already handled by the built-in
``SlicerRequestHandler`` and is used directly by the client.
"""

import logging

import slicer

logger = logging.getLogger(__name__)


_VIEW_NAMES = ("red", "yellow", "green")


def slice_info(view: str) -> dict:
    """Return slice-view metadata the client needs for its slider and for
    interpreting mouse events on the slice image."""
    name = _normalize_view(view)
    sw = slicer.app.layoutManager().sliceWidget(name)
    if sw is None:
        raise KeyError(f"no slice view: {view}")
    sl = sw.sliceLogic()
    sn = sl.GetSliceNode()
    offset = sl.GetSliceOffset()

    min_offset, max_offset = 0.0, 0.0
    bg_vol = sl.GetBackgroundLayer().GetVolumeNode()
    if bg_vol is not None:
        bounds = [0.0] * 6
        sl.GetVolumeSliceBounds(bg_vol, bounds)
        # Index 4/5 in the slice bounds are along the scroll axis
        # regardless of the volume's RAS axis orientation — that's what
        # GetVolumeSliceBounds guarantees.
        min_offset, max_offset = bounds[4], bounds[5]

    dims = sn.GetDimensions()
    xy_to_ras = sn.GetXYToRAS()
    m = [[xy_to_ras.GetElement(i, j) for j in range(4)] for i in range(4)]

    return {
        "view": name.lower(),
        "orientation": sn.GetOrientationString(),
        "offset": float(offset),
        "minOffset": float(min_offset),
        "maxOffset": float(max_offset),
        "dimensions": {"width": int(dims[0]), "height": int(dims[1])},
        "xyToRAS": m,
        "hasBackground": bg_vol is not None,
    }


def set_crosshair_ras(ras) -> dict:
    """Move the 3D crosshair to a RAS position and jump all three slices
    through that point.  Matches Slicer's Shift+MouseMove jump."""
    if not (isinstance(ras, (list, tuple)) and len(ras) >= 3):
        raise ValueError("ras must be a list of 3 numbers")
    rx, ry, rz = float(ras[0]), float(ras[1]), float(ras[2])

    crosshair = slicer.mrmlScene.GetFirstNodeByClass("vtkMRMLCrosshairNode")
    if crosshair is not None:
        crosshair.SetCrosshairRAS([rx, ry, rz])
        # JumpSlices = show mode that actually repositions the linked slice
        # planes.  Without this the crosshair moves but slices don't scroll.
        crosshair.SetCrosshairMode(slicer.vtkMRMLCrosshairNode.ShowBasic)

    lm = slicer.app.layoutManager()
    for name in ("Red", "Yellow", "Green"):
        sw = lm.sliceWidget(name)
        if sw is None:
            continue
        sn = sw.sliceLogic().GetSliceNode()
        sn.JumpSlice(rx, ry, rz)

    return {"ras": [rx, ry, rz]}


def slice_jump(view: str, x: float, y: float,
               imageWidth: float, imageHeight: float) -> dict:
    """Map an image-pixel click on the slice image to RAS and jump."""
    name = _normalize_view(view)
    sw = slicer.app.layoutManager().sliceWidget(name)
    if sw is None:
        raise KeyError(f"no slice view: {view}")
    sn = sw.sliceLogic().GetSliceNode()

    dims = sn.GetDimensions()
    dw, dh = float(dims[0]), float(dims[1])
    iw = float(imageWidth) if imageWidth else dw
    ih = float(imageHeight) if imageHeight else dh
    # Scale from image pixels to slice widget XY.  No Y-flip: the PNG from
    # ``/slicer/slice`` comes out top-down (vtkPNGWriter handles VTK's
    # bottom-up convention automatically) and slice widget XY is also
    # top-down.
    wx = (float(x) / iw) * dw
    wy = (float(y) / ih) * dh

    xy_to_ras = sn.GetXYToRAS()
    out = [0.0, 0.0, 0.0, 0.0]
    xy_to_ras.MultiplyPoint([wx, wy, 0.0, 1.0], out)
    ras = [out[0], out[1], out[2]]
    return set_crosshair_ras(ras)


def set_slice_offset(view: str, offset: float) -> dict:
    """Set the absolute slice offset (mm) for a named view."""
    name = _normalize_view(view)
    sw = slicer.app.layoutManager().sliceWidget(name)
    if sw is None:
        raise KeyError(f"no slice view: {view}")
    sw.sliceLogic().SetSliceOffset(float(offset))
    return {"view": name.lower(), "offset": float(offset)}


def adjust_window_level(view: str, dw: float, dl: float) -> dict:
    """Nudge the window/level of the slice's background volume by pixel
    deltas.  dw is horizontal drag in pixels, dl is vertical drag in
    pixels.  Matches Slicer's right-mouse-drag behaviour on a slice."""
    name = _normalize_view(view)
    sw = slicer.app.layoutManager().sliceWidget(name)
    if sw is None:
        raise KeyError(f"no slice view: {view}")
    sl = sw.sliceLogic()
    bg = sl.GetBackgroundLayer().GetVolumeNode()
    if bg is None:
        raise RuntimeError(f"no background volume in {view} view")
    dn = bg.GetDisplayNode()
    if dn is None:
        raise RuntimeError(f"no display node on {bg.GetName()}")
    # Scale pixel delta by the volume's scalar range so the gesture feels
    # right whether the data is HU (~4000 span) or 8-bit (~255 span).
    img = bg.GetImageData()
    if img is not None:
        lo, hi = img.GetScalarRange()
        span = max(1.0, float(hi) - float(lo))
    else:
        span = float(max(1.0, dn.GetWindow()))
    scale = span * 0.002  # one pixel ≈ 0.2 % of scalar range
    new_window = max(1.0, dn.GetWindow() + float(dw) * scale)
    new_level = dn.GetLevel() + float(dl) * scale
    dn.SetAutoWindowLevel(False)
    dn.SetWindowLevel(new_window, new_level)
    return {
        "view": name.lower(),
        "window": float(new_window),
        "level": float(new_level),
    }


def _normalize_view(view: str) -> str:
    v = (view or "").strip().lower()
    if v not in _VIEW_NAMES:
        raise ValueError(f"view must be one of {_VIEW_NAMES}; got {view!r}")
    return v.capitalize()
