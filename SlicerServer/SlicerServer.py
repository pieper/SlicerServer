"""
SlicerServer — exposes module logic/widget APIs over HTTP.

Runs its own ``SlicerHTTPServer`` on port ``2016`` by default, populated
with:

* ``SlicerServerRequestHandler`` — the introspected ``/server/modules/*``
  and ``/server/system/*`` surface (see ``SlicerServerLib/...``).
* ``EventsRequestHandler`` — live MRML scene events streamed to browsers
  over Server-Sent Events at ``/server/events``.
* ``SlicerRequestHandler`` — the built-in ``/slicer/*`` MRML endpoints,
  reused as-is for bulk node I/O.
* ``DICOMRequestHandler`` — DICOMweb, when the DICOM module is loaded.
* ``StaticPagesRequestHandler`` — serves the bundled web client from
  ``Resources/www/``.

See ``docs/mvp-plan.md`` for scope.
"""

import logging
import os

import qt

import slicer
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import (
    ScriptedLoadableModule,
    ScriptedLoadableModuleWidget,
    ScriptedLoadableModuleLogic,
    ScriptedLoadableModuleTest,
)

logger = logging.getLogger(__name__)


# Ensure jsonschema is importable — used for request validation in the
# invocation pipeline.  ``slicer.util.pip_install`` is the canonical way to
# install into Slicer's bundled Python.
try:
    import jsonschema  # noqa: F401
except ImportError:
    try:
        slicer.util.pip_install("jsonschema")
    except Exception as e:
        logger.warning("jsonschema install failed; request validation disabled: %s", e)


#
# SlicerServer (module)
#


class SlicerServer(ScriptedLoadableModule):
    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        parent.title = _("Slicer Server")
        parent.categories = [translate("qSlicerAbstractCoreModule", "Servers")]
        parent.dependencies = ["WebServer"]
        parent.contributors = ["Steve Pieper (Isomics, Inc.)"]
        parent.helpText = _(
            "Exposes the logic and widget APIs of every installed Slicer "
            "module as schema-described HTTP endpoints, plus live MRML scene "
            "events over Server-Sent Events. Trusted-client/developer-tool "
            "use only."
        )
        parent.acknowledgementText = _("Part of the SlicerServer prototype.")


#
# SlicerServerWidget
#


class SlicerServerWidget(ScriptedLoadableModuleWidget):
    def __init__(self, parent=None):
        ScriptedLoadableModuleWidget.__init__(self, parent)
        # GUI log is off by default — it's a significant perf drag during
        # high-frequency interactions (each HTTP request emits ~10 log lines,
        # and slider drags fire ~60 req/s).  Toggle on for debugging only.
        self.logToGUI = False
        self.logic = SlicerServerLogic(logMessage=self.logMessage)

    def setup(self):
        ScriptedLoadableModuleWidget.setup(self)

        self.portSpinBox = qt.QSpinBox()
        self.portSpinBox.setRange(1024, 65535)
        self.portSpinBox.setValue(self.logic.port)
        portRow = qt.QHBoxLayout()
        portRow.addWidget(qt.QLabel(_("Port:")))
        portRow.addWidget(self.portSpinBox)
        self.layout.addLayout(portRow)

        self.startButton = qt.QPushButton(_("Start SlicerServer"))
        self.layout.addWidget(self.startButton)

        self.stopButton = qt.QPushButton(_("Stop SlicerServer"))
        self.layout.addWidget(self.stopButton)

        self.openClientButton = qt.QPushButton(_("Open web client"))
        self.openClientButton.toolTip = _("Open the bundled web client in the system browser.")
        self.layout.addWidget(self.openClientButton)

        self.openFourUpButton = qt.QPushButton(_("Open four-up"))
        self.openFourUpButton.toolTip = _(
            "Open a standalone four-up viewer in the browser that mirrors "
            "Slicer's Red/Yellow/Green/3D views and routes mouse gestures "
            "back to Slicer.")
        self.layout.addWidget(self.openFourUpButton)

        self.logToGUICheck = qt.QCheckBox(_("Log to GUI (slow during drags)"))
        self.logToGUICheck.checked = self.logToGUI
        self.logToGUICheck.toolTip = _(
            "Mirror server log messages into the panel below.  Expensive "
            "during continuous interactions because every HTTP request "
            "emits several log lines; leave off for performance.")
        self.layout.addWidget(self.logToGUICheck)

        self.log = qt.QTextEdit()
        self.log.readOnly = True
        self.log.setSizePolicy(qt.QSizePolicy.Expanding, qt.QSizePolicy.Expanding)
        self.layout.addWidget(self.log)

        self.startButton.connect("clicked(bool)", self.onStart)
        self.stopButton.connect("clicked(bool)", self.onStop)
        self.openClientButton.connect("clicked(bool)", self.onOpenClient)
        self.openFourUpButton.connect("clicked(bool)", self.onOpenFourUp)
        self.logToGUICheck.connect("toggled(bool)", self.onLogToGUIChanged)

        self.updateButtonStates()

    def onStart(self):
        self.logic.port = self.portSpinBox.value
        try:
            self.logic.start()
        except Exception as e:
            self.logMessage(_("Failed to start: %s") % e)
            logger.exception("SlicerServer start failed")
        self.updateButtonStates()

    def onStop(self):
        self.logic.stop()
        self.updateButtonStates()

    def onOpenClient(self):
        qt.QDesktopServices.openUrl(qt.QUrl(f"http://localhost:{self.logic.port}/"))

    def onOpenFourUp(self):
        qt.QDesktopServices.openUrl(qt.QUrl(f"http://localhost:{self.logic.port}/fourup.html"))

    def updateButtonStates(self):
        running = self.logic.serverStarted
        self.startButton.setEnabled(not running)
        self.stopButton.setEnabled(running)
        self.portSpinBox.setEnabled(not running)
        self.openClientButton.setEnabled(running)
        self.openFourUpButton.setEnabled(running)

    def onLogToGUIChanged(self, on):
        self.logToGUI = bool(on)

    def logMessage(self, *args):
        if not self.logToGUI:
            return
        for arg in args:
            self.log.insertPlainText(str(arg) + "\n")
        self.log.ensureCursorVisible()

    def cleanup(self):
        try:
            self.logic.stop()
        except Exception:
            pass

    def onReload(self):
        """Re-import this module *and* its ``SlicerServerLib`` submodules so
        that iterative development can pick up edits without a full Slicer
        restart.  The stock ``ScriptedLoadableModuleWidget.onReload`` only
        reloads the top-level ``SlicerServer.py`` — submodules stay cached
        in ``sys.modules`` and keep running the old code.  Mirror the
        ``WebServer.onReload`` pattern."""
        import importlib
        import sys as _sys

        was_started = self.logic.serverStarted
        try:
            self.logic.stop()
        except Exception:
            pass

        # Invalidate the SlicerServerLib package and all submodules so the
        # next import walks fresh source.  Also invalidate WebServerLib —
        # we depend on it (SlicerRequestHandler, StaticPagesRequestHandler,
        # BaseRequestHandler) and edits to those files must land on the
        # next start() without requiring a full Slicer restart.
        for prefix in ("SlicerServerLib", "WebServerLib"):
            for name in [n for n in list(_sys.modules)
                         if n == prefix or n.startswith(prefix + ".")]:
                try:
                    del _sys.modules[name]
                except KeyError:
                    pass
        importlib.invalidate_caches()

        ScriptedLoadableModuleWidget.onReload(self)

        if was_started:
            try:
                slicer.modules.SlicerServerWidget.onStart()
            except Exception as e:
                logger.exception("Restart after reload failed: %s", e)


#
# SlicerServerLogic
#


class SlicerServerLogic(ScriptedLoadableModuleLogic):
    def __init__(self, logMessage=None, port: int = 2016):
        ScriptedLoadableModuleLogic.__init__(self)
        self.logMessage = logMessage or (lambda *a: logger.info(" ".join(str(x) for x in a)))
        self.port = port
        self.server = None
        self.event_bus = None

    @property
    def serverStarted(self) -> bool:
        return self.server is not None

    def start(self):
        if self.server is not None:
            self.logMessage(_("SlicerServer already running on port %d") % self.port)
            return

        from WebServer import SlicerHTTPServer
        from WebServerLib.SlicerRequestHandler import SlicerRequestHandler
        from WebServerLib.StaticPagesRequestHandler import StaticPagesRequestHandler
        from SlicerServerLib.request_handler import SlicerServerRequestHandler
        from SlicerServerLib.events import SSEEventBus, EventsRequestHandler

        # Event bus (MRML observers + SSE subscribers) lives for the
        # lifetime of the server.
        self.event_bus = SSEEventBus(logMessage=self.logMessage)

        handlers = [
            # IMPORTANT: EventsRequestHandler must come before
            # SlicerServerRequestHandler because the dispatcher explicitly
            # yields /server/events to the SSE handler — both would return
            # non-zero confidence otherwise, and we want the event handler
            # to win.
            EventsRequestHandler(event_bus=self.event_bus, logMessage=self.logMessage),
            SlicerServerRequestHandler(logMessage=self.logMessage),
            SlicerRequestHandler(logMessage=self.logMessage, enableExec=False),
        ]

        if hasattr(slicer.modules, "dicom"):
            try:
                from WebServerLib.DICOMRequestHandler import DICOMRequestHandler
                handlers.append(DICOMRequestHandler(logMessage=self.logMessage))
            except Exception as e:
                self.logMessage(_("Skipped DICOMRequestHandler: %s") % e)

        # Static pages — point at our bundled web client.
        docroot = _docroot_path()
        if docroot and os.path.isdir(docroot):
            handlers.append(StaticPagesRequestHandler(docroot, logMessage=self.logMessage))
            self.logMessage(_("Static pages from %s") % docroot)
        else:
            self.logMessage(_("No web client docroot found at %s") % docroot)

        self.server = SlicerHTTPServer(
            server_address=("", self.port),
            requestHandlers=handlers,
            docroot=".",
            logMessage=self.logMessage,
            enableCORS=False,
        )
        self.server.start()
        self.logMessage(_("SlicerServer listening on http://localhost:%d/") % self.port)

    def stop(self):
        if self.server is None:
            return
        try:
            if hasattr(self.server, "stop"):
                self.server.stop()
            elif hasattr(self.server, "socket"):
                self.server.socket.close()
        except Exception as e:
            self.logMessage(_("Error stopping SlicerServer: %s") % e)
        finally:
            self.server = None

        if self.event_bus is not None:
            try:
                self.event_bus.shutdown()
            except Exception as e:
                self.logMessage(_("Error shutting down event bus: %s") % e)
            finally:
                self.event_bus = None
        self.logMessage(_("SlicerServer stopped"))


def _docroot_path() -> str:
    """Return the absolute path to the bundled web client directory.

    Looks next to this file; works both in a built extension layout and
    when loading the module via "Additional module paths"."""
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "Resources", "www")


#
# SlicerServerTest
#


class SlicerServerTest(ScriptedLoadableModuleTest):
    def runTest(self):
        self.setUp()
        self.test_ping()

    def setUp(self):
        slicer.mrmlScene.Clear(0)

    def test_ping(self):
        self.delayDisplay("Starting test_ping")
        logic = SlicerServerLogic(port=2018)
        logic.start()
        try:
            import urllib.request
            import json
            with urllib.request.urlopen(f"http://localhost:{logic.port}/server/ping", timeout=2) as resp:
                body = json.loads(resp.read().decode())
                self.assertTrue(body.get("ok"))
                self.assertEqual(body.get("service"), "SlicerServer")
        finally:
            logic.stop()
        self.delayDisplay("Finished test_ping")
