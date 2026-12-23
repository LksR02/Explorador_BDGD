"""QGIS objects for tests that open the interface without touching the user's profile."""
from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile
import time
import traceback
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from qgis.core import QgsApplication
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import QCoreApplication, QEvent, QSettings
from qgis.PyQt.QtWidgets import QApplication, QMainWindow


class Interface:
    """The part of ``iface`` used by the plugin."""

    def __init__(self):
        self.window, self.canvas = QMainWindow(), QgsMapCanvas()
        self.window.resize(1200, 800)
        self.window.setCentralWidget(self.canvas)
        self.toolbar, self.menu = [], []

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


def _only_this_computer(host, *arguments, _resolve=socket.getaddrinfo, **options):
    if host not in ('127.0.0.1', 'localhost'):
        raise OSError('Os testes não usam a internet.')
    return _resolve(host, *arguments, **options)


class QgisCase(unittest.TestCase):
    """Settings, credentials and conversations go to a folder removed at the end."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QgsApplication([], True)
        QgsApplication.initQgis()

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='bdgd-perfil-'))
        self.addCleanup(shutil.rmtree, self.folder, True)
        names = QCoreApplication.organizationName(), QCoreApplication.applicationName(), QSettings.defaultFormat()

        def restore():
            QCoreApplication.setOrganizationName(names[0])
            QCoreApplication.setApplicationName(names[1])
            QSettings.setDefaultFormat(names[2])

        self.addCleanup(restore)
        ini = QSettings.Format.IniFormat
        QCoreApplication.setOrganizationName('TesteBDGD')
        QCoreApplication.setApplicationName('TesteBDGD')
        QSettings.setDefaultFormat(ini)
        QSettings.setPath(ini, QSettings.Scope.UserScope, str(self.folder / 'config'))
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
