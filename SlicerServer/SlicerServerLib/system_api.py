"""
Curated ``slicer.app.*`` and ``slicer.util.*`` allowlists exposed under
``/server/system/{app,util}/<method>``.

This is an explicit deny-by-default list — only the entries here are
callable over HTTP.  Adding a new entry costs one line.  For the full
vision (sandboxed, capability-scoped) this list goes away in favor of
manifests; for the MVP we keep it pragmatic and small.

See ``docs/mvp-plan.md`` § 3.4.
"""

import logging

import slicer

logger = logging.getLogger(__name__)


# ``slicer.app`` methods exposed.  Wrappers are used where returning the live
# object would not round-trip as JSON (QMainWindow, QPythonManager, etc.).
APP_EXPOSED_NAMES = [
    "processEvents",
    "quit",
    "applicationVersion",
    "applicationName",
]


# ``slicer.util`` functions exposed.  These already return JSON-friendly
# values or MRML nodes (which the serializer converts to ``_ref`` descriptors).
UTIL_EXPOSED_NAMES = [
    "loadVolume",
    "loadSegmentation",
    "loadModel",
    "loadTransform",
    "loadMarkups",
    "loadScene",
    "saveNode",
    "getNode",
    "getNodes",
    "getNodesByClass",
    "getFirstNodeByName",
    "arrayFromVolume",
    "updateVolumeFromArray",
    "pip_install",
    "selectModule",
    "moduleNames",
    "delayDisplay",
    "infoDisplay",
    "errorDisplay",
    "warningDisplay",
    "mainWindow",
]


def get_namespace(ns: str):
    """Return the proxy object for ``/server/system/<ns>``.  Raises KeyError
    on unknown namespace."""
    if ns == "app":
        return _AppProxy()
    if ns == "util":
        return _UtilProxy()
    raise KeyError(f"Unknown system namespace: {ns}")


def list_namespaces() -> list[str]:
    return ["app", "util"]


class _AppProxy:
    """Wraps ``slicer.app``, exposing only the whitelisted entries.  The
    introspection layer treats this object just like any logic instance."""

    def processEvents(self) -> None:
        """Process pending Qt events.  Useful to flush the UI after an
        operation."""
        slicer.app.processEvents()

    def quit(self) -> None:
        """Shut down the Slicer application.  Obviously destructive —
        exposed for completeness; avoid calling over HTTP in practice."""
        slicer.app.quit()

    def applicationVersion(self) -> str:
        """Return the Slicer application version string."""
        return slicer.app.applicationVersion

    def applicationName(self) -> str:
        """Return the Slicer application name."""
        return slicer.app.applicationName


class _UtilProxy:
    """Wraps ``slicer.util``, forwarding to the canonical functions by name.

    We construct methods dynamically so that docstrings and signatures come
    straight from the underlying ``slicer.util.*`` functions and feed the
    introspection layer verbatim.
    """

    def __init__(self):
        import slicer.util as _util
        for name in UTIL_EXPOSED_NAMES:
            fn = getattr(_util, name, None)
            if fn is None:
                logger.warning("slicer.util.%s not found — skipping", name)
                continue
            # Bind as an unbound method on self.  ``inspect.signature`` will
            # see the real slicer.util function's signature (no ``self``),
            # which is what we want for schema generation.
            setattr(self, name, fn)
