"""
Introspection of Slicer modules → JSON Schema.

Enumerates installed modules, locates their logic and widget objects, filters
method lists to the public surface, and builds JSON Schemas from Python type
hints and docstrings.

Schema convention:

* Method input is always shaped as ``{"args": [...], "kwargs": {...}}``.
* Positional argument types are encoded in ``properties.args.prefixItems``.
* MRML node parameters become ``{"type": "string", "x-mrml-class": "..."}``
  so clients can render a node picker and the server can resolve the string
  node-ID to a live ``vtkMRMLNode`` before invocation.
* ``x-returns`` on the schema is the return-type schema (informational).

No security / sandbox enforcement — this is MVP introspection for a trusted
client. See ``docs/mvp-plan.md`` § 3 for the rules.
"""

import importlib
import inspect
import logging
import os
import sys
import typing

import slicer

logger = logging.getLogger(__name__)


# Methods we never expose, regardless of class.  Kept very short now that
# base-class filtering below handles the bulk of the noise.
SKIP_METHOD_NAMES = {
    "parent",  # clashes with Qt/CTK hierarchy
}


def _skip_base_classes() -> tuple:
    """Classes whose *names* we treat as framework plumbing.

    A method is hidden if **any** of these classes defines an attribute of
    the same name — this handles both inherited methods (``AddObserver``
    from ``vtkObject``) and overridden framework hooks (``setup`` on a
    scripted widget subclass that was still originally declared by
    ``ScriptedLoadableModuleWidget``).

    The user's own logic classes typically derive from ``object`` directly
    (e.g. ``EndoscopyLogic``), so nothing they define collides with these
    bases — their methods pass through untouched.
    """
    bases = [object]
    try:
        import vtk
        bases.extend([vtk.vtkObjectBase, vtk.vtkObject])
    except ImportError:
        pass
    try:
        import qt
        bases.append(qt.QObject)
        if hasattr(qt, "QWidget"):
            bases.append(qt.QWidget)
    except ImportError:
        pass
    try:
        from slicer.ScriptedLoadableModule import (
            ScriptedLoadableModule,
            ScriptedLoadableModuleWidget,
            ScriptedLoadableModuleTest,
        )
        bases.extend([
            ScriptedLoadableModule,
            ScriptedLoadableModuleWidget,
            ScriptedLoadableModuleTest,
        ])
        # Note: ``ScriptedLoadableModuleLogic`` is intentionally NOT skipped
        # — its method surface is small and potentially useful
        # (``getParameterNode`` etc.), and user logic classes often derive
        # from ``object`` directly anyway.
    except ImportError:
        pass
    return tuple(bases)


# Caches of instantiated Python objects, keyed by ``id(mod)``.  Populated
# lazily; never invalidated during a server session — reloading the
# extension clears the whole module import and rebuilds these.
_LOGIC_CACHE: dict = {}
_TEST_CACHE: dict = {}


_VALID_KINDS = ("logic", "widget", "test")


def list_modules() -> list[dict]:
    """Return a lightweight list of all loaded modules.  No per-method
    introspection yet — the client will call :func:`describe_module` after
    the user picks one."""
    result = []
    try:
        names = slicer.app.moduleManager().factoryManager().loadedModuleNames()
    except Exception:
        names = slicer.util.moduleNames()
    # ``loadedModuleNames()`` returns the canonical (case-preserving) names;
    # but ``slicer.modules`` stores attributes under the lowercase form.
    for name in sorted(names, key=lambda s: s.lower()):
        key = name.lower()
        mod = getattr(slicer.modules, key, None)
        if mod is None:
            continue
        entry = {"name": name, "key": key}
        try:
            info = slicer.app.moduleManager().module(name)
            if info is not None:
                cats = info.categories
                if callable(cats):
                    cats = cats()
                entry["categories"] = list(cats) if cats else []
        except Exception:
            entry["categories"] = []
        # Quick presence flags (cheap — do not force instantiation)
        entry["hasLogic"] = hasattr(mod, "logic")
        entry["hasWidget"] = hasattr(mod, "widgetRepresentation")
        result.append(entry)
    return result


def describe_module(name: str) -> dict:
    """Return ``{logic, widget, test}`` descriptions for the module with
    internal name ``name`` (lowercase).  Each slot is either a
    ``{class, methods}`` dict or ``None`` if not available.  Forces widget
    / logic / test instantiation as needed."""
    mod = getattr(slicer.modules, name, None)
    if mod is None:
        raise KeyError(f"Unknown module: {name}")

    logic = _get_logic(mod)
    widget = _get_widget(mod)
    test = _get_test(mod)

    return {
        "name": _display_name(mod, name),
        "key": name,
        "logic": _describe_object(logic) if logic is not None else None,
        "widget": _describe_object(widget) if widget is not None else None,
        "test": _describe_object(test) if test is not None else None,
    }


def build_method_schema(name: str, kind: str, method_name: str) -> dict:
    """Build the JSON Schema for one (module, kind, method) triple.
    ``kind`` is one of :data:`_VALID_KINDS`."""
    obj = _resolve_obj(name, kind)
    return _schema_for_method(obj, method_name)


def build_all_method_schemas(name: str, kind: str) -> dict:
    """Build ``{method_name: schema}`` for every exposed method of the
    (module, kind) pair."""
    obj = _resolve_obj(name, kind)
    out = {}
    for mname in _public_methods(obj):
        try:
            out[mname] = _schema_for_method(obj, mname)
        except Exception as e:
            out[mname] = {"error": f"introspection failed: {e}"}
    return out


def resolve_target(name: str, kind: str, method_name: str):
    """Return the bound callable for a ``(name, kind, method_name)`` triple.
    Used by the invocation pipeline."""
    obj = _resolve_obj(name, kind)
    if method_name not in _public_methods(obj):
        raise KeyError(f"Method {method_name!r} is not exposed on "
                       f"{type(obj).__name__}")
    return getattr(obj, method_name)


def _resolve_obj(name: str, kind: str):
    if kind not in _VALID_KINDS:
        raise KeyError(f"unknown_kind: {kind}")
    mod = getattr(slicer.modules, name, None)
    if mod is None:
        raise KeyError(f"Unknown module: {name}")
    if kind == "logic":
        obj = _get_logic(mod)
    elif kind == "widget":
        obj = _get_widget(mod)
    else:  # test
        obj = _get_test(mod)
    if obj is None:
        raise KeyError(f"Module {name!r} has no {kind}")
    return obj


# ───────────────────────── private helpers ──────────────────────────


def _display_name(mod, fallback: str) -> str:
    for attr in ("title", "name"):
        v = getattr(mod, attr, None)
        if v and isinstance(v, str):
            return v
    return fallback


def _get_logic(mod):
    """Return the most useful logic object for ``mod``.

    For scripted modules, strongly prefer the *Python* logic instance the
    module author wrote — it lives on the Python widget after ``setup()``
    runs.  Falling back to ``mod.logic()`` for a scripted module returns
    ``vtkSlicerScriptedLoadableModuleLogic``, a C++ container whose
    attribute surface is 100% inherited VTK plumbing (``AddObserver``,
    ``Delete``, …) and contains none of the methods the author wrote.

    Lookup order:

    1. Python widget's ``.logic`` attribute (scripted modules).
    2. Lazily instantiate ``<Name>Logic`` from the Python source file
       ``mod.path``.
    3. ``mod.logic()`` (loadable C++ modules).
    """
    key = id(mod)
    if key in _LOGIC_CACHE:
        return _LOGIC_CACHE[key]

    result = _get_python_logic(mod) or _get_cpp_logic(mod)
    _LOGIC_CACHE[key] = result
    return result


def _get_python_logic(mod):
    # 1. Widget-hosted instance (set by the widget's ``setup()``).
    w = _get_widget(mod)
    if w is not None:
        py_logic = getattr(w, "logic", None)
        if py_logic is not None and not _is_cpp_container(py_logic):
            return py_logic

    # 2. Find the Logic class in the module's Python source and instantiate
    #    it with no arguments.  Cheap; module author controls whether their
    #    constructor has side effects.
    logic_cls = _get_python_logic_class(mod)
    if logic_cls is not None:
        try:
            return logic_cls()
        except TypeError:
            # Constructor needs args — we don't know them; give up.
            logger.debug("Could not default-construct %s", logic_cls)
        except Exception as e:
            logger.debug("Instantiating %s raised %s", logic_cls, e)
    return None


def _get_cpp_logic(mod):
    if hasattr(mod, "logic") and callable(getattr(mod, "logic", None)):
        try:
            logic = mod.logic()
            if logic is not None:
                return logic
        except Exception:
            pass
    return None


def _get_python_logic_class(mod):
    """Look up the ``<Name>Logic`` class defined alongside ``mod`` in the
    scripted module's Python file."""
    module_path = getattr(mod, "path", None)
    if not module_path or not isinstance(module_path, str) or not module_path.endswith(".py"):
        return None
    py_mod_name = os.path.splitext(os.path.basename(module_path))[0]
    py_mod = sys.modules.get(py_mod_name)
    if py_mod is None:
        try:
            py_mod = importlib.import_module(py_mod_name)
        except Exception as e:
            logger.debug("Could not import %s: %s", py_mod_name, e)
            return None
    return getattr(py_mod, f"{py_mod_name}Logic", None)


def _is_cpp_container(obj) -> bool:
    """True for ``vtkSlicerScriptedLoadableModuleLogic`` and similar C++
    wrappers.  Those expose no Python-authored methods."""
    cls_name = type(obj).__name__
    return cls_name.startswith("vtkSlicerScriptedLoadable")


def _get_test(mod):
    """Return a ``<Name>Test`` instance for the module, lazily
    instantiating from the module's Python source file.  Returns ``None``
    for C++-only modules or if no ``<Name>Test`` class exists."""
    key = id(mod)
    if key in _TEST_CACHE:
        return _TEST_CACHE[key]

    result = None
    module_path = getattr(mod, "path", None)
    if module_path and isinstance(module_path, str) and module_path.endswith(".py"):
        py_mod_name = os.path.splitext(os.path.basename(module_path))[0]
        py_mod = sys.modules.get(py_mod_name)
        if py_mod is None:
            try:
                py_mod = importlib.import_module(py_mod_name)
            except Exception as e:
                logger.debug("Could not import %s: %s", py_mod_name, e)
                py_mod = None
        if py_mod is not None:
            test_cls = getattr(py_mod, f"{py_mod_name}Test", None)
            if test_cls is not None:
                try:
                    # ScriptedLoadableModuleTest inherits from unittest.TestCase
                    # which wants a method name — runTest is the conventional one.
                    result = test_cls("runTest")
                except TypeError:
                    try:
                        result = test_cls()
                    except Exception as e:
                        logger.debug("Could not construct %s: %s", test_cls, e)
                except Exception as e:
                    logger.debug("Could not construct %s: %s", test_cls, e)

    _TEST_CACHE[key] = result
    return result


def _get_widget(mod):
    if not hasattr(mod, "widgetRepresentation"):
        return None
    try:
        w = mod.widgetRepresentation()
        if w is None:
            return None
        # Scripted module: the C++ widget wrapper exposes the Python
        # widget via .self().
        if hasattr(w, "self"):
            try:
                py = w.self()
                if py is not None:
                    return py
            except Exception:
                pass
        return w
    except Exception:
        return None


def _public_methods(obj) -> list[str]:
    """Return the callable public attribute names defined on ``obj``'s
    class hierarchy *above* the nearest framework base.

    Walks ``type(obj).__mro__`` from leaf upward, collecting methods
    declared directly on each visited class, and stops as soon as it hits
    a class in :func:`_skip_base_classes`.  This surfaces exactly the
    methods the module author wrote (including overrides like ``runTest``
    on a ``<Name>Test`` subclass) while hiding inherited VTK/Qt/framework
    plumbing.
    """
    stops = set(_skip_base_classes())
    cls = type(obj)
    names = set()
    for ancestor in cls.__mro__:
        if ancestor in stops:
            break
        try:
            ancestor_attrs = vars(ancestor)
        except TypeError:
            # Some C++ wrappers have no real __dict__ but appear in MRO
            # anyway.  Fall back to dir(ancestor) minus dir(next base).
            ancestor_attrs = {a: None for a in dir(ancestor)}
        for n in ancestor_attrs:
            if n.startswith("_"):
                continue
            if n in SKIP_METHOD_NAMES:
                continue
            try:
                attr = getattr(obj, n)
            except Exception:
                continue
            if not callable(attr):
                continue
            names.add(n)
    return sorted(names)


def _describe_object(obj) -> dict:
    return {
        "class": type(obj).__name__,
        "module": type(obj).__module__,
        "methods": _public_methods(obj),
    }


def _schema_for_method(obj, method_name: str) -> dict:
    method = getattr(obj, method_name)
    try:
        sig = inspect.signature(method)
    except (TypeError, ValueError) as e:
        return {
            "title": f"{type(obj).__name__}.{method_name}",
            "description": (_docstring_summary(method) or ""),
            "type": "object",
            "properties": {"args": {"type": "array"}, "kwargs": {"type": "object"}},
            "x-introspection-note": f"signature unavailable: {e}",
        }

    try:
        hints = typing.get_type_hints(method)
    except Exception:
        hints = getattr(method, "__annotations__", {}) or {}

    prefix_items = []
    required_count = 0
    accepts_var_positional = False
    accepts_var_keyword = False

    for pname, param in sig.parameters.items():
        if pname == "self":
            continue
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            accepts_var_positional = True
            continue
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            accepts_var_keyword = True
            continue
        t = hints.get(pname)
        item_schema = _schema_for_type(t) if t is not None else {}
        item_schema["title"] = pname
        if param.default is inspect.Parameter.empty:
            required_count += 1
        else:
            item_schema["default"] = _json_safe_default(param.default)
        prefix_items.append(item_schema)

    args_schema = {
        "type": "array",
        "minItems": required_count,
    }
    # JSON Schema requires prefixItems to be non-empty when present, so
    # only include it for methods that actually declare parameters.
    if prefix_items:
        args_schema["prefixItems"] = prefix_items
    if not accepts_var_positional:
        args_schema["maxItems"] = len(prefix_items)

    return_schema = {}
    ret_hint = hints.get("return")
    if ret_hint is not None:
        return_schema = _schema_for_type(ret_hint)

    return {
        "title": f"{type(obj).__name__}.{method_name}",
        "description": _docstring_summary(method) or "",
        "type": "object",
        "properties": {
            "args": args_schema,
            "kwargs": {"type": "object", "additionalProperties": bool(accepts_var_keyword) or True},
        },
        "required": ["args"],
        "x-returns": return_schema,
        "x-var-positional": accepts_var_positional,
        "x-var-keyword": accepts_var_keyword,
    }


def _docstring_summary(obj) -> str:
    doc = inspect.getdoc(obj)
    if not doc:
        return ""
    # First paragraph only.
    first_blank = doc.find("\n\n")
    return doc if first_blank < 0 else doc[:first_blank]


def _json_safe_default(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe_default(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe_default(v) for k, v in value.items()}
    return repr(value)


# ── type-hint → JSON Schema ──────────────────────────────────────────


def _schema_for_type(tp) -> dict:
    if tp is type(None):
        return {"type": "null"}
    if tp is int:
        return {"type": "integer"}
    if tp is float:
        return {"type": "number"}
    if tp is str:
        return {"type": "string"}
    if tp is bool:
        return {"type": "boolean"}
    if tp is bytes:
        return {"type": "string", "contentEncoding": "base64"}

    origin = typing.get_origin(tp)
    args = typing.get_args(tp)

    if origin in (list, typing.List):  # type: ignore[attr-defined]
        return {"type": "array", "items": _schema_for_type(args[0])} if args else {"type": "array"}
    if origin in (tuple, typing.Tuple):  # type: ignore[attr-defined]
        if args:
            return {"type": "array", "prefixItems": [_schema_for_type(a) for a in args]}
        return {"type": "array"}
    if origin in (dict, typing.Dict):  # type: ignore[attr-defined]
        if len(args) == 2:
            return {"type": "object", "additionalProperties": _schema_for_type(args[1])}
        return {"type": "object"}
    if origin is typing.Union:
        non_none = [a for a in args if a is not type(None)]
        has_none = len(non_none) < len(args)
        if len(non_none) == 1:
            s = _schema_for_type(non_none[0])
            if has_none:
                return {"oneOf": [s, {"type": "null"}]}
            return s
        return {"oneOf": [_schema_for_type(a) for a in non_none] +
                          ([{"type": "null"}] if has_none else [])}
    if origin is typing.Literal:  # type: ignore[attr-defined]
        return {"enum": list(args)}

    # Concrete classes
    if isinstance(tp, type):
        if tp.__name__.startswith("vtkMRML"):
            return {
                "type": "string",
                "x-mrml-class": tp.__name__,
                "description": "MRML node ID",
            }
        if tp.__name__.startswith("vtk"):
            return {
                "type": "string",
                "x-vtk-class": tp.__name__,
                "description": "VTK object (not recommended as an HTTP argument)",
            }

    # Fallback — permissive.
    return {}
