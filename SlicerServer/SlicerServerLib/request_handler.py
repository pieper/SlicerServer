"""Dispatcher for all non-SSE ``/server/*`` routes.

The SSE endpoint (``/server/events``) has its own handler in
:mod:`.events` because it has to return ``KEEP_OPEN``.  Everything else
— ``/server/ping``, ``/server/modules/...``, ``/server/system/...`` — is
handled here as normal request/response JSON.
"""

import json
import logging
import time
import traceback
import urllib.parse

from WebServerLib.BaseRequestHandler import BaseRequestHandler

from . import introspection, serializer, system_api, viewer

logger = logging.getLogger(__name__)


class SlicerServerRequestHandler(BaseRequestHandler):
    URL_PREFIX = b"/server"

    def __init__(self, logMessage=None, **kwargs):
        self.logMessage = logMessage or (lambda *a: None)

    # ── routing ────────────────────────────────────────────────────

    def canHandleRequest(self, method, uri, requestBody) -> float:
        parsed = urllib.parse.urlparse(uri)
        path = parsed.path
        # Let the SSE handler claim /server/events itself.
        if path == b"/server/events":
            return 0.0
        if path == self.URL_PREFIX or path.startswith(self.URL_PREFIX + b"/"):
            return 1.0
        return 0.0

    def handleRequest(self, method, uri, requestBody):
        parsed = urllib.parse.urlparse(uri)
        path = parsed.path.decode(errors="replace")
        query = urllib.parse.parse_qs(parsed.query.decode(errors="replace"))
        parts = [p for p in path.strip("/").split("/") if p]

        try:
            return self._route(method, parts, query, requestBody)
        except KeyError as e:
            return _json_error(str(e) or "not_found", status=404)
        except ValueError as e:
            return _json_error(str(e), status=400)
        except Exception as e:
            self.logMessage(f"Unhandled error in {method} {path}: {e}")
            self.logMessage(traceback.format_exc())
            return _json_error(str(e), status=500, trace=traceback.format_exc())

    def _route(self, method, parts, query, body):
        # parts[0] == "server"
        if parts == ["server", "ping"]:
            return _json_ok({"service": "SlicerServer", "version": "0.0.1"})

        if parts == ["server", "modules"]:
            return _json_ok({"modules": introspection.list_modules()})

        if len(parts) >= 3 and parts[:2] == ["server", "modules"]:
            return self._route_module(method, parts[2:], body)

        if parts == ["server", "system"]:
            return _json_ok({"namespaces": system_api.list_namespaces()})

        if len(parts) >= 3 and parts[:2] == ["server", "system"]:
            return self._route_system(method, parts[2:], body)

        if len(parts) >= 3 and parts[:2] == ["server", "viewer"]:
            return self._route_viewer(method, parts[2:], query, body)

        raise KeyError(f"no_route: {'/'.join(parts)}")

    # ── /server/modules/... ────────────────────────────────────────

    def _route_module(self, method, rest, body):
        # rest = [name] | [name, kind] | [name, kind, "schema"] | [name, kind, method] | [name, kind, method, "schema"]
        name = rest[0]
        if len(rest) == 1:
            return _json_ok(introspection.describe_module(name))

        kind = rest[1]
        if kind not in ("logic", "widget", "test"):
            raise KeyError(f"unknown_kind: {kind}")

        if len(rest) == 2:
            # Alias for describe_module filtered to one kind.
            desc = introspection.describe_module(name)
            return _json_ok({kind: desc.get(kind)})

        if len(rest) == 3 and rest[2] == "schema":
            return _json_ok(introspection.build_all_method_schemas(name, kind))

        method_name = rest[2]
        if len(rest) == 4 and rest[3] == "schema":
            return _json_ok(introspection.build_method_schema(name, kind, method_name))

        if len(rest) == 3 and method == "POST":
            return self._invoke_module(name, kind, method_name, body)

        raise KeyError(f"no_route_under_modules: {'/'.join(rest)}")

    def _invoke_module(self, name, kind, method_name, body):
        callable_ = introspection.resolve_target(name, kind, method_name)
        schema = introspection.build_method_schema(name, kind, method_name)
        return _invoke(callable_, schema, body, logMessage=self.logMessage)

    # ── /server/system/... ─────────────────────────────────────────

    def _route_system(self, method, rest, body):
        # rest = [ns] | [ns, "schema"] | [ns, method] | [ns, method, "schema"]
        ns = rest[0]
        proxy = system_api.get_namespace(ns)

        if len(rest) == 1:
            return _json_ok({
                "namespace": ns,
                "class": type(proxy).__name__,
                "methods": introspection._public_methods(proxy),
            })

        if len(rest) == 2 and rest[1] == "schema":
            out = {}
            for mname in introspection._public_methods(proxy):
                try:
                    out[mname] = introspection._schema_for_method(proxy, mname)
                except Exception as e:
                    out[mname] = {"error": f"introspection failed: {e}"}
            return _json_ok(out)

        method_name = rest[1]
        if len(rest) == 3 and rest[2] == "schema":
            return _json_ok(introspection._schema_for_method(proxy, method_name))

        if len(rest) == 2 and method == "POST":
            if method_name not in introspection._public_methods(proxy):
                raise KeyError(f"method_not_exposed: {ns}.{method_name}")
            callable_ = getattr(proxy, method_name)
            schema = introspection._schema_for_method(proxy, method_name)
            return _invoke(callable_, schema, body, logMessage=self.logMessage)

        raise KeyError(f"no_route_under_system: {'/'.join(rest)}")

    # ── /server/viewer/... ─────────────────────────────────────────

    def _route_viewer(self, method, rest, query, body):
        # rest[0] identifies the operation.  Kept as a shallow dispatch —
        # this surface is the Four-up demo's RPC, not a general-purpose API.
        op = rest[0]

        if op == "slice-info" and method == "GET":
            v = (query.get("view", ["red"]) or ["red"])[0]
            return _json_ok(viewer.slice_info(v))

        if op == "crosshair" and method == "POST":
            payload = _parse_json(body)
            return _json_ok(viewer.set_crosshair_ras(payload.get("ras", [])))

        if op == "slice-jump" and method == "POST":
            payload = _parse_json(body)
            return _json_ok(viewer.slice_jump(
                payload.get("view", "red"),
                payload.get("x", 0),
                payload.get("y", 0),
                payload.get("imageWidth", 0),
                payload.get("imageHeight", 0),
            ))

        if op == "slice-offset" and method == "POST":
            payload = _parse_json(body)
            return _json_ok(viewer.set_slice_offset(
                payload.get("view", "red"),
                payload.get("offset", 0.0),
            ))

        if op == "window-level" and method == "POST":
            payload = _parse_json(body)
            return _json_ok(viewer.adjust_window_level(
                payload.get("view", "red"),
                payload.get("dw", 0.0),
                payload.get("dl", 0.0),
            ))

        raise KeyError(f"no_route_under_viewer: {'/'.join(rest)}")


# ───────────────────────── helpers ──────────────────────────────────


def _parse_json(body: bytes) -> dict:
    if not body:
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except Exception as e:
        raise ValueError(f"bad_json: {e}")


def _invoke(callable_, schema, body: bytes, logMessage=None) -> tuple[bytes, bytes]:
    log = logMessage or (lambda *a: None)
    # Parse request body
    if body:
        try:
            req = json.loads(body.decode("utf-8"))
        except Exception as e:
            return _json_error(f"bad_json: {e}", status=400)
    else:
        req = {}
    args = req.get("args", [])
    kwargs = req.get("kwargs", {})
    if not isinstance(args, list):
        return _json_error("args must be a list", status=400)
    if not isinstance(kwargs, dict):
        return _json_error("kwargs must be an object", status=400)

    # Optional JSON Schema validation when jsonschema is available.
    try:
        import jsonschema
        jsonschema.validate({"args": args, "kwargs": kwargs}, schema)
    except ImportError:
        log("jsonschema not installed — skipping request validation")
    except Exception as e:
        # `jsonschema.ValidationError` or similar
        return _json_error(f"validation: {e}", status=400)

    # Resolve MRML node-ID strings to live nodes
    try:
        args, kwargs = serializer.resolve_args(args, kwargs, schema)
    except ValueError as e:
        return _json_error(str(e), status=404)

    t0 = time.monotonic()
    try:
        ret = callable_(*args, **kwargs)
    except Exception as e:
        return _json_error(str(e), status=500, trace=traceback.format_exc())
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    result = serializer.serialize(ret)
    return _json_ok({"result": result, "elapsed_ms": elapsed_ms})


def _json_ok(payload: dict) -> tuple[bytes, bytes]:
    body = json.dumps({"ok": True, **payload}).encode()
    return (b"application/json", body)


def _json_error(message: str, status: int = 400, trace: str = None) -> tuple[bytes, bytes]:
    # Note: all non-KEEP_OPEN responses currently get HTTP 200 from the core
    # WebServer regardless of body contents.  ``status`` here only affects
    # the JSON payload — clients check ``ok`` rather than HTTP status.
    err = {"ok": False, "status": status, "error": message}
    if trace:
        err["traceback"] = trace
    body = json.dumps(err).encode()
    return (b"application/json", body)
