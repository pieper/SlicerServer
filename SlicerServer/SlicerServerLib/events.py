"""
Server-Sent Events bus + request handler.

Listens to ``slicer.mrmlScene`` node add/remove/import/close events and
fans them out as ``text/event-stream`` frames to every subscribed browser.
Uses the ``KEEP_OPEN`` socket-takeover hook added to the core WebServer
module (see ``docs/mvp-plan.md`` § 6.5).

Protocol — one SSE connection per ``EventSource`` client:

    GET /server/events?classes=vtkMRMLScalarVolumeNode,vtkMRMLSegmentationNode

The server emits frames like::

    event: nodeAdded
    data: {"id":"vtkMRMLScalarVolumeNode1","class":"vtkMRMLScalarVolumeNode","name":"MRHead"}

    event: nodeRemoved
    data: {"id":"...","class":"...","name":"..."}

    event: sceneImported
    data: {}

    event: sceneClosed
    data: {}

If ``classes`` is supplied, ``nodeAdded`` / ``nodeRemoved`` frames are
filtered to nodes whose class matches one of the listed class names.
Scene-wide events (``sceneImported`` / ``sceneClosed``) are always sent.

For MVP we do blocking socket writes on the Qt main thread.  Acceptable
for one or two local browsers; if clients fall behind we log and drop
them.  Upgrading to non-blocking writes with per-subscriber queues is
deferred.
"""

import json
import logging
import urllib.parse

import qt
import slicer
import vtk

from WebServerLib.BaseRequestHandler import BaseRequestHandler, KEEP_OPEN

logger = logging.getLogger(__name__)


_KEEPALIVE_MS = 20_000


class SSEEventBus:
    """Owns MRML scene observers and the list of SSE subscribers."""

    def __init__(self, logMessage=None):
        self.logMessage = logMessage or (lambda *a: None)
        self.subscribers = []
        self._obsIds = []
        self._install_observers()
        self._keepaliveTimer = qt.QTimer()
        self._keepaliveTimer.setInterval(_KEEPALIVE_MS)
        self._keepaliveTimer.timeout.connect(self._send_keepalive)
        self._keepaliveTimer.start()

    # ── subscriber lifecycle ───────────────────────────────────────

    def add_subscriber(self, socket, writeNotifier, readNotifier, classes):
        sub = {
            "socket": socket,
            "writeNotifier": writeNotifier,
            "readNotifier": readNotifier,
            "classes": set(classes or ()),
        }
        self.subscribers.append(sub)
        self.logMessage(
            f"SSE subscriber +1 (classes={sub['classes'] or 'ALL'}, "
            f"total={len(self.subscribers)})"
        )

    def shutdown(self):
        self._keepaliveTimer.stop()
        for oid in self._obsIds:
            try:
                slicer.mrmlScene.RemoveObserver(oid)
            except Exception:
                pass
        self._obsIds = []
        for sub in list(self.subscribers):
            self._drop(sub)

    # ── MRML observers ─────────────────────────────────────────────

    def _install_observers(self):
        scene = slicer.mrmlScene
        self._obsIds.append(
            scene.AddObserver(slicer.vtkMRMLScene.NodeAddedEvent, self._onNodeAdded))
        self._obsIds.append(
            scene.AddObserver(slicer.vtkMRMLScene.NodeRemovedEvent, self._onNodeRemoved))
        self._obsIds.append(
            scene.AddObserver(slicer.vtkMRMLScene.EndImportEvent, self._onSceneImported))
        self._obsIds.append(
            scene.AddObserver(slicer.vtkMRMLScene.EndCloseEvent, self._onSceneClosed))

    @vtk.calldata_type(vtk.VTK_OBJECT)
    def _onNodeAdded(self, caller, eventId, node):
        self._broadcast_node("nodeAdded", node)

    @vtk.calldata_type(vtk.VTK_OBJECT)
    def _onNodeRemoved(self, caller, eventId, node):
        self._broadcast_node("nodeRemoved", node)

    def _onSceneImported(self, caller, eventId):
        self._broadcast("sceneImported", {})

    def _onSceneClosed(self, caller, eventId):
        self._broadcast("sceneClosed", {})

    # ── fan-out ────────────────────────────────────────────────────

    def _broadcast_node(self, event_name, node):
        data = {
            "id": node.GetID() if hasattr(node, "GetID") else None,
            "class": node.GetClassName() if hasattr(node, "GetClassName") else None,
            "name": node.GetName() if hasattr(node, "GetName") else None,
        }
        self._broadcast(event_name, data, filter_class=data["class"])

    def _broadcast(self, event_name, data, filter_class=None):
        frame = _sse_frame(event_name, data)
        for sub in list(self.subscribers):
            if filter_class and sub["classes"] and filter_class not in sub["classes"]:
                continue
            if not self._send(sub, frame):
                self._drop(sub)

    def _send_keepalive(self):
        frame = b": keepalive\n\n"
        for sub in list(self.subscribers):
            if not self._send(sub, frame):
                self._drop(sub)

    def _send(self, sub, frame: bytes) -> bool:
        try:
            sub["socket"].sendall(frame)
            return True
        except OSError as e:
            self.logMessage(f"SSE send failed, dropping subscriber: {e}")
            return False

    def _drop(self, sub):
        try:
            sub["socket"].close()
        except OSError:
            pass
        if sub in self.subscribers:
            self.subscribers.remove(sub)
            self.logMessage(f"SSE subscriber -1 (total={len(self.subscribers)})")


# ───────────────────────── request handler ──────────────────────────


class EventsRequestHandler(BaseRequestHandler):
    """Request handler for ``GET /server/events``.  Returns ``KEEP_OPEN``
    so the core WebServer hands us the socket; we register it with the
    event bus in :meth:`onConnectionTakeover`."""

    URL_PATH = b"/server/events"

    def __init__(self, event_bus: SSEEventBus, logMessage=None):
        self.event_bus = event_bus
        self.logMessage = logMessage or (lambda *a: None)
        # Queue for params parsed in handleRequest and read back by
        # onConnectionTakeover.  Simple FIFO; safe because the core
        # WebServer is single-threaded (main Qt).
        self._pending = []

    def canHandleRequest(self, method, uri, requestBody) -> float:
        parsed = urllib.parse.urlparse(uri)
        if method == "GET" and parsed.path == self.URL_PATH:
            return 1.0
        return 0.0

    def handleRequest(self, method, uri, requestBody):
        parsed = urllib.parse.urlparse(uri)
        query = urllib.parse.parse_qs(parsed.query.decode(errors="replace"))
        classes = set()
        for entry in query.get("classes", []):
            for cls in entry.split(","):
                cls = cls.strip()
                if cls:
                    classes.add(cls)
        self._pending.append({"classes": classes})
        return (b"text/event-stream", KEEP_OPEN)

    def onConnectionTakeover(self, socket, writeNotifier, readNotifier):
        params = self._pending.pop(0) if self._pending else {"classes": set()}
        try:
            socket.sendall(b": slicer-sse-open\n\n")
        except OSError as e:
            self.logMessage(f"SSE takeover failed before subscribe: {e}")
            try:
                socket.close()
            except OSError:
                pass
            return
        self.event_bus.add_subscriber(socket, writeNotifier, readNotifier,
                                       classes=params["classes"])


# ───────────────────────── helpers ──────────────────────────────────


def _sse_frame(event_name: str, data: dict) -> bytes:
    payload = json.dumps(data, separators=(",", ":"))
    return f"event: {event_name}\ndata: {payload}\n\n".encode()
