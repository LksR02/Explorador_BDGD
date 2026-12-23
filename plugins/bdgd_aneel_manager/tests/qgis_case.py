"""QGIS objects for tests that open the interface without touching the user's profile."""
from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
import unittest
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from qgis.core import QgsApplication
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import QBuffer, QByteArray, QCoreApplication, QEvent, QIODevice, QSettings, Qt
from qgis.PyQt.QtGui import QImage
from qgis.PyQt.QtWidgets import QApplication, QMainWindow


class Interface:
    """The part of ``iface`` used by the plugin."""

    def __init__(self):
        self.window, self.canvas = QMainWindow(), QgsMapCanvas()
        self.window.resize(1200, 800)
        self.window.setCentralWidget(self.canvas)
        self.toolbar, self.menu = [], []

    def close(self):
        """QGIS has a single map: the ones of earlier tests would go on drawing every new layer."""
        self.canvas.stopRendering()
        self.canvas.freeze(True)
        self.window.close()
        self.window.deleteLater()

    def mainWindow(self):  # noqa: N802 - QGIS API
        return self.window

    def mapCanvas(self):  # noqa: N802 - QGIS API
        return self.canvas

    def addToolBarIcon(self, action):  # noqa: N802 - QGIS API
        self.toolbar.append(action)

    def removeToolBarIcon(self, action):  # noqa: N802 - QGIS API
        self.toolbar.remove(action)

    def addPluginToDatabaseMenu(self, _name, action):  # noqa: N802 - QGIS API
        self.menu.append(action)

    def removePluginDatabaseMenu(self, _name, action):  # noqa: N802 - QGIS API
        self.menu.remove(action)

    def addDockWidget(self, area, dock):  # noqa: N802 - QGIS API
        self.window.addDockWidget(area, dock)

    def removeDockWidget(self, dock):  # noqa: N802 - QGIS API
        self.window.removeDockWidget(dock)


@lru_cache(maxsize=1)
def tile_server():
    """Address of a base map served by this computer, with the same grey tile everywhere."""
    tile, content = QImage(256, 256, QImage.Format.Format_RGB32), QByteArray()
    tile.fill(0xffeeeeee)
    buffer = QBuffer(content)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    tile.save(buffer, 'PNG')
    answer = bytes(content)

    class Tiles(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - standard library API
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_arguments):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Tiles)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f'http://127.0.0.1:{server.server_port}/{{z}}/{{x}}/{{y}}'


def _only_this_computer(host, *arguments, _resolve=socket.getaddrinfo, **options):
    if host not in ('127.0.0.1', 'localhost'):
        raise OSError('Os testes não usam a internet.')
    return _resolve(host, *arguments, **options)


class QgisCase(unittest.TestCase):
    """Settings, credentials and conversations go to a folder removed at the end."""

    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:  # QGIS does this too, for the browser engine.
            QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        cls.app = QApplication.instance() or QgsApplication([b'testes'], True)  # The engine needs a program name.
        QgsApplication.initQgis()
        # Once, and before any map: the threads that draw maps read these names without a lock.
        if QCoreApplication.organizationName() != 'TesteBDGD':
            QCoreApplication.setOrganizationName('TesteBDGD')
            QCoreApplication.setApplicationName('TesteBDGD')
            QSettings.setDefaultFormat(QSettings.Format.IniFormat)

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='bdgd-perfil-'))
        self.addCleanup(shutil.rmtree, self.folder, True)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(self.folder / 'config'))
        home = patch.dict(os.environ, LOCALAPPDATA=str(self.folder / 'dados'), XDG_DATA_HOME=str(self.folder / 'dados'))
        offline = patch.object(socket, 'getaddrinfo', _only_this_computer)
        # Qt swallows errors raised inside event handlers: make them fail the test.
        self.hidden = []
        errors = patch.object(sys, 'excepthook', lambda *error: self.hidden.append(''.join(traceback.format_exception(*error))))
        self.addCleanup(lambda: self.assertEqual(self.hidden, [], '\n'.join(self.hidden)))
        for item in (home, offline, errors):
            item.start()
            self.addCleanup(item.stop)

    def wait(self, ready, seconds=20):
        """Run the interface until ``ready()``; fail when it never happens."""
        limit = time.monotonic() + seconds
        while not ready():
            self.assertLess(time.monotonic(), limit, 'A interface não chegou ao estado esperado.')
            self.app.processEvents()
            time.sleep(0.004)
        self.settle()

    def settle(self):
        """Let new widgets appear and discarded ones go away."""
        discarded = QEvent.Type.DeferredDelete
        for _ in range(4):
            self.app.processEvents()
            QCoreApplication.sendPostedEvents(None, getattr(discarded, 'value', discarded))
