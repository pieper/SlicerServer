"""
Result serialization + MRML node-reference resolution.

Rule for this MVP: bulk data never rides over ``/server/modules/.../...``.
A method that returns a numpy array, a VTK object, or a MRML node gets
represented by a small ``{"_ref": ...}`` descriptor; the client is expected
to fetch the actual payload through the built-in Slicer WebServer's
``/slicer/*`` endpoints if it needs bytes.

See ``docs/mvp-plan.md`` § 5.
"""

import logging

import qt
import slicer
import vtk

logger = logging.getLogger(__name__)


# ───────────────────────── result serialization ─────────────────────


def serialize(value):
    """Return a JSON-encodable representation of ``value``.  Large objects
    become small reference descriptors instead of being inlined."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value

    if isinstance(value, (list, tuple)):
        return [serialize(v) for v in value]

    if isinstance(value, dict):
        return {str(k): serialize(v) for k, v in value.items()}

    # MRML node → ID ref (client follows up via /slicer/mrml if needed).
    if isinstance(value, slicer.vtkMRMLNode):
        return {
            "_ref": "mrml",
            "id": value.GetID(),
            "class": value.GetClassName(),
            "name": value.GetName(),
        }

    # Arbitrary VTK object → class name ref only.
    if isinstance(value, vtk.vtkObjectBase):
        return {"_ref": "vtk", "class": value.GetClassName()}

    # numpy array → shape + dtype summary (never inline bytes).
    try:
        import numpy as np
        if isinstance(value, np.ndarray):
            return {
                "_ref": "ndarray",
                "shape": list(value.shape),
                "dtype": str(value.dtype),
                "size": int(value.size),
            }
    except ImportError:
        pass

    # Qt object → class name ref.
    try:
        if isinstance(value, qt.QObject):
            return {"_ref": "qt", "class": value.__class__.__name__}
    except Exception:
        pass

    # Fallback — make it clear the value is opaque.
    return {
        "_ref": "opaque",
        "type": type(value).__name__,
        "repr": repr(value)[:200],
    }


# ───────────────────────── argument resolution ──────────────────────


def resolve_args(args: list, kwargs: dict, schema: dict) -> tuple[list, dict]:
    """Walk ``schema`` and replace MRML node-ID strings with live
    ``vtkMRMLNode`` instances.  Raises ``ValueError`` on missing or
    class-mismatched nodes."""
    props = (schema or {}).get("properties", {})
    prefix_items = props.get("args", {}).get("prefixItems", [])

    resolved_args = list(args)
    for i, item_schema in enumerate(prefix_items):
        if i >= len(resolved_args):
            break
        resolved_args[i] = _maybe_resolve(resolved_args[i], item_schema)

    # For kwargs we look up by parameter name in prefixItems (title field)
    # since JSON Schema doesn't give us a name→schema map for positional-only
    # parameters.
    name_to_schema = {it.get("title"): it for it in prefix_items if it.get("title")}
    resolved_kwargs = {
        k: _maybe_resolve(v, name_to_schema.get(k, {}))
        for k, v in kwargs.items()
    }

    return resolved_args, resolved_kwargs


def _maybe_resolve(value, item_schema: dict):
    mrml_class = (item_schema or {}).get("x-mrml-class")
    if mrml_class and isinstance(value, str):
        node = slicer.mrmlScene.GetNodeByID(value)
        if node is None:
            raise ValueError(f"No MRML node with ID {value!r}")
        if not node.IsA(mrml_class):
            raise ValueError(
                f"MRML node {value!r} is a {node.GetClassName()}, "
                f"not the expected {mrml_class}"
            )
        return node
    return value
