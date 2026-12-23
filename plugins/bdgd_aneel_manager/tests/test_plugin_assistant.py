import gc
import shutil
import socket
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from qgis.core import QgsProject, QgsVectorLayer
from qgis.PyQt.QtCore import QObject, QSettings, Qt, pyqtSignal
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QFileDialog, QLabel, QMessageBox, QToolButton

from bdgd_aneel_manager import online_catalog, plugin as plugin_module
from bdgd_aneel_manager.assistant.providers import ModelInfo
from bdgd_aneel_manager.catalog import CatalogItem
from bdgd_aneel_manager.destination_dialog import DestinationDialog
from bdgd_aneel_manager.plugin import PAGE_DATA, BdgdAneelPlugin
from bdgd_aneel_manager.postgres_catalog import catalog_entries
from bdgd_aneel_manager.storage import STORAGE_SETTING, find_gdb, write_state
from bdgd_aneel_manager.tests.bdgd_fixture import make_base, prepared_storage
from bdgd_aneel_manager.tests.fake_ai import FakeService, chat_answer
from bdgd_aneel_manager.tests.qgis_case import Interface, QgisCase
from bdgd_aneel_manager.tests.test_online_catalog import publication


class PluginCase(QgisCase):
    def setUp(self):
        super().setUp()
        no_csv = patch.object(plugin_module, 'DEFAULT_CATALOG', str(self.folder / 'inexistente.csv'))
        # The real thread downloads PostgreSQL: tests only watch when it is asked for.
        database = patch.object(plugin_module.BdgdDialog, 'prepare_database')
        no_csv.start()
        self.addCleanup(no_csv.stop)
        self.database = database.start()
        self.addCleanup(database.stop)
        self.interface = Interface()
        self.addCleanup(self.interface.close)
        self.interface.window.show()
        self.plugin = BdgdAneelPlugin(self.interface)
        self.plugin.plain_panel = True  # The page has its own tests, in test_web_panel.

    def official_list(self, *publications):
        service = FakeService([{'results': list(publications), 'nextStart': -1}])
        self.addCleanup(service.close)
        address = patch.object(online_catalog, 'SEARCH_URL', service.url)
        address.start()
        self.addCleanup(address.stop)
        return service


class PluginAssistantTests(PluginCase):
    def test_panel_is_created_on_demand_and_removed_with_the_plugin(self):
        QSettings().setValue(STORAGE_SETTING, str(self.folder / 'vazia'))
        self.plugin.initGui()
        self.assertEqual([action.text() for action in self.interface.toolbar], ['Explorador BDGD', 'Assistente BDGD'])
        self.assertEqual(len(self.interface.menu), 2)
        self.settle()
        self.assertIsNone(self.plugin.assistant)
        action = self.plugin.assistant_action
        action.trigger()
        self.settle()
        dock = self.plugin.dock
        self.assertTrue(dock.isVisible() and action.isChecked())
        dock.close()  # The user closes the panel by its own button.
        self.assertFalse(action.isChecked())
        action.trigger()
        self.assertTrue(dock.isVisible())
        self.plugin.unload()
        self.settle()
        self.assertEqual((self.interface.toolbar, self.interface.menu, self.plugin.dock, self.plugin.assistant), ([], [], None, None))

    def test_downloads_open_without_installing_the_database(self):
        QSettings().setValue(STORAGE_SETTING, str(self.folder / 'bases'))
        service = self.official_list(publication(1), publication(2, name='OUTRA', date='2023-12-31'))
        self.plugin.initGui()
        self.addCleanup(self.plugin.unload)
        self.plugin.open_downloads()
        dialog = self.plugin.dialog
        self.wait(lambda: dialog.items)
        self.assertEqual((dialog.tabs.currentIndex(), dialog.base_sources.currentIndex()), (PAGE_DATA, 0))
        self.assertEqual([dialog.distributor_combo.itemText(i) for i in range(2)], ['OUTRA', 'TESTE_RJ'])
        self.database.assert_not_called()
        self.assertIn('não depende dele', dialog.database_status.text())
        dialog.base_sources.setCurrentIndex(1)
        self.database.assert_called_once()
        dialog.distributor_combo.setCurrentText('TESTE_RJ')
        dialog.base_sources.setCurrentIndex(0)
        self.assertEqual((len(service.requests), dialog.distributor_combo.currentText()), (1, 'TESTE_RJ'))

    def test_without_internet_the_window_explains_what_to_do(self):
        service = FakeService([(503, {})])
        self.addCleanup(service.close)
        with patch.object(online_catalog, 'SEARCH_URL', service.url), patch.object(QMessageBox, 'critical') as critical:
            self.plugin.initGui()
            self.addCleanup(self.plugin.unload)
            self.plugin.open_downloads()
            self.wait(lambda: self.plugin.dialog.status.level == 'warning')
        self.assertIn('Atualizar catálogo', self.plugin.dialog.status.text())
        critical.assert_not_called()

    def test_pausing_before_the_server_answers_stops_the_download(self):
        silent = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(silent.close)
        address = property(lambda _item: f'http://127.0.0.1:{silent.getsockname()[1]}/base.zip')
        QSettings().setValue(STORAGE_SETTING, str(self.folder / 'bases'))
        self.official_list(publication(1))
        self.plugin.initGui()
        self.addCleanup(self.plugin.unload)
        self.plugin.open_downloads()
        dialog = self.plugin.dialog
        self.wait(lambda: dialog.items)
        with patch.object(CatalogItem, 'download_url', address), patch.object(QMessageBox, 'critical') as critical, \
                patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            dialog.sync_button.click()
            self.assertIsNotNone(dialog.head_reply)
            dialog.pause_sync_button.click()
            self.settle()
        critical.assert_not_called()
        self.assertEqual((dialog.head_reply, dialog.current_reply, dialog.sync_button.isEnabled()), (None, None, True))
        self.assertFalse((self.folder / 'bases').exists())

    def test_folder_chosen_for_the_bases_is_shared_with_the_assistant(self):
        self.official_list(publication(1))
        self.plugin.initGui()
        self.addCleanup(self.plugin.unload)
        self.plugin.open_downloads()
        self.plugin.dialog.storage_edit.setText(str(prepared_storage()))
        QTest.keyClick(self.plugin.dialog.storage_edit, Qt.Key.Key_Return)
        self.assertTrue(self.plugin.dialog.isVisible())
        self.plugin.show_assistant()
        self.wait(lambda: self.plugin.assistant.workspace.engine is not None)
        self.assertEqual(list(self.plugin.assistant.workspace.engine.bases), ['teste_rj_2023', 'teste_rj_2024'])
        self.plugin.dialog = None
        self.plugin.open_downloads()
        self.assertEqual(self.plugin.dialog.storage_edit.text(), str(prepared_storage()))

    def test_access_for_other_programs_returns_with_qgis(self):
        QSettings().setValue(STORAGE_SETTING, str(prepared_storage()))
        QSettings().setValue('bdgd_aneel_manager/assistant/mcp_ativo', True)
        self.plugin.initGui()
        self.wait(lambda: self.plugin.assistant and self.plugin.assistant.workspace.engine)
        server = self.plugin.assistant.server
        self.assertTrue(server.running)
        self.assertIsNone(self.plugin.dock)
        self.plugin.unload()
        self.assertFalse(server.running)


class DestinationTests(PluginCase):
    """The import itself is tested against a real server in scripts/test_postgres_import_integration.py."""

    def setUp(self):
        super().setUp()
        storage = self.folder / 'bases'
        make_base(storage)
        write_state(storage, 'TESTE_RJ_2024', {'item_id': publication(1)['id']})
        QSettings().setValue(STORAGE_SETTING, str(storage))
        self.official_list(publication(1))
        self.plugin.initGui()
        self.addCleanup(self.plugin.unload)
        self.plugin.run()
        self.window = self.plugin.dialog
        self.wait(lambda: self.window.items)

    def test_window_opens_in_the_catalog_and_offers_to_use_what_was_downloaded(self):
        self.assertEqual(self.window.base_sources.currentIndex(), 0)
        self.assertFalse(self.window.database_card.isVisible())
        self.assertEqual((self.window.use_button.isVisible(), self.window.sync_button.isVisible()), (True, False))
        self.database.assert_not_called()  # Not installed: nothing is downloaded before it is needed.

    def test_import_installs_the_database_first_and_ends_with_the_base_for_the_ai(self):
        threads = []

        class Import(QObject):
            progress, succeeded = pyqtSignal(str, int), pyqtSignal(list)
            failed, finished = pyqtSignal(str), pyqtSignal()

            def __init__(self, information, bases):
                super().__init__()
                self.bases = bases
                threads.append(self)

            def start(self):
                self.progress.emit('Importando', 40)

        offered = []
        self.window.databaseChanged.connect(offered.append)
        with patch.object(DestinationDialog, 'exec', lambda window: window._choose('import')), \
                patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes) as asked:
            self.window.use_button.click()
        asked.assert_called_once()
        self.database.assert_called_once()
        self.assertFalse(self.window.use_button.isEnabled())
        connection = patch.object(plugin_module.QgsProviderRegistry.instance().providerMetadata('postgres').__class__, 'findConnection',
                                  lambda *_: SimpleNamespace(uri=lambda: "dbname='x'"))
        with patch.object(plugin_module, 'ImportThread', Import), connection:
            self.window.database_ready = True
            self.window._start_import()
            self.assertEqual([name for name, _ in threads[0].bases], ['TESTE_RJ_2024'])
            with patch.object(self.window.postgres_browser, 'select_connection'):
                threads[0].succeeded.emit([{'schema': 'teste_rj_2024', 'tables': 1, 'rows': 3}])
            threads[0].finished.emit()
        browser = self.window.postgres_browser
        browser.connection_combo.addItem('BDGD automático')
        browser.catalog_loaded(catalog_entries([('teste_rj_2024', 'ctmt', 3, '', 'objectid', True)], []), '')
        self.assertEqual(offered, ['BDGD automático'])
        self.assertEqual(browser.selected_scope()['schemas'], ['teste_rj_2024'])
        self.assertEqual((self.window.base_sources.currentIndex(), browser.imported_bases()), (1, {'TESTE_RJ_2024': 'teste_rj_2024'}))
        self.assertIn('no PostgreSQL', self.window.base_table.item(0, 1).text())

    def test_database_is_moved_from_the_storage_options(self):
        started = []

        class Move(QObject):
            progress, succeeded = pyqtSignal(str, int), pyqtSignal(object)
            failed, finished = pyqtSignal(str), pyqtSignal()

            def __init__(self, folder=None):
                super().__init__()
                started.append((self, folder))

            def start(self):
                self.progress.emit('Copiando', 40)

        self.assertFalse(self.window.move_database_button.isEnabled())  # Nothing installed yet.
        yes = patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes)
        with patch.object(plugin_module, 'MoveThread', Move), yes, \
                patch.object(QFileDialog, 'getExistingDirectory', return_value='F:/Dados'):
            self.window.move_database()
            thread, folder = started[0]
            self.assertEqual((folder, self.window.pause_sync_button.text(), self.window.use_button.isEnabled()), ('F:/Dados', 'Cancelar mudança', False))
            with patch.object(QMessageBox, 'information') as told:
                self.window.move_database()
            told.assert_called_once()
            self.assertEqual(len(started), 1)
            thread.failed.emit('Sem espaço.')
            thread.finished.emit()
        self.assertEqual((self.window.status.text(), self.window.move_thread, self.window.use_button.isEnabled()), ('Sem espaço.', None, True))

    def test_window_opens_before_reading_the_disk_or_loading_the_charts(self):
        self.assertIsNone(self.window._results_panel)
        table = self.window.base_table
        self.wait(lambda: 'iB' in table.item(0, 3).text())  # The size arrives by itself.
        self.wait(lambda: self.window.estimate_population.text() not in ('Calculando…', '—'))
        slow, read = threading.Event(), []

        def measure():
            slow.wait(5)
            read.append(threading.current_thread() is threading.main_thread())
            return 1024

        self.window._measure('size', 'x', measure)
        self.window._measure('size', 'x', measure)  # Asked twice, read once.
        slow.set()
        self.wait(lambda: 'x' in self.window.local_size_cache)
        self.assertEqual(read, [False])
        self.window.stop_reading()
        self.window._reader.join(5)
        self.assertFalse(self.window._reader.is_alive())

    def test_copies_of_version_022_are_deleted_only_after_confirmation(self):
        started = []

        class Copies(QObject):
            progress, succeeded = pyqtSignal(str, int), pyqtSignal(object)
            failed, finished = pyqtSignal(str), pyqtSignal()

            def __init__(self, information):
                super().__init__()
                started.append(self)

            def start(self):
                self.progress.emit('Apagando', 40)

        browser = self.window.postgres_browser
        self.assertFalse(browser.copies_card.isVisibleTo(browser))
        browser.show_copies([('teste_rj_2024_dev', 30 * 1024**3)])
        self.assertTrue(browser.copies_card.isVisibleTo(browser))
        self.assertIn('ocupam 30 GiB', browser.copies_status.text())
        layer = QgsVectorLayer('Point?crs=EPSG:4674', 'Da cópia', 'memory')
        layer.setCustomProperty('bdgd/schema', 'teste_rj_2024_dev')
        QgsProject.instance().addMapLayer(layer)
        self.addCleanup(QgsProject.instance().clear)
        connection = patch.object(plugin_module.QgsProviderRegistry.instance().providerMetadata('postgres').__class__, 'findConnection',
                                  lambda *_: SimpleNamespace(uri=lambda: "dbname='x'"))
        with patch.object(plugin_module, 'CopiesThread', Copies), connection, patch.object(browser, 'select_connection'):
            for answer in (QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes):
                with patch.object(QMessageBox, 'question', return_value=answer) as asked:
                    browser.copies_button.click()
                self.assertIn('As bases originais não são tocadas', asked.call_args[0][2])
            self.assertEqual((len(started), self.window.pause_sync_button.text()), (1, 'Cancelar limpeza'))
            started[0].succeeded.emit({'schemas': ['teste_rj_2024_dev'], 'bytes': 30 * 1024**3, 'remaining': 0})
            started[0].finished.emit()
        self.assertEqual((QgsProject.instance().mapLayers(), self.window.import_thread), ({}, None))
        self.assertIn('30.0 GiB liberados', self.window.status.text())


class WholeJourneyTests(PluginCase):
    """What a new user does: download, connect an AI, ask."""

    def test_from_download_to_answer(self):
        site = Path(tempfile.mkdtemp(prefix='bdgd-site-'))
        self.addCleanup(shutil.rmtree, site, True)
        make_base(site)
        shutil.make_archive(str(site / 'base'), 'zip', site / 'TESTE_RJ_2024' / 'current')
        handler = partial(SimpleHTTPRequestHandler, directory=str(site))
        with patch.object(SimpleHTTPRequestHandler, 'log_message'):
            files = ThreadingHTTPServer(('127.0.0.1', 0), handler)
            self.addCleanup(files.server_close)
            self.addCleanup(files.shutdown)
            threading.Thread(target=files.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
            address = property(lambda _item: f'http://127.0.0.1:{files.server_address[1]}/base.zip')
            storage = self.folder / 'bases'
            QSettings().setValue(STORAGE_SETTING, str(storage))
            self.official_list(publication(1))
            self.plugin.initGui()
            self.addCleanup(self.plugin.unload)
            self.plugin.assistant_action.trigger()
            next(item for item in self.plugin.dock.findChildren(QLabel) if item.text() == '1. Baixe uma base')
            self.plugin.open_downloads()
            dialog = self.plugin.dialog
            self.wait(lambda: dialog.items)
            with patch.object(CatalogItem, 'download_url', address), \
                    patch.object(DestinationDialog, 'exec', lambda window: window._choose('local')), \
                    patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
                dialog.base_table.selectRow(0)
                dialog.sync_button.click()
                gc.collect()  # Python may do this at any moment while the server is answering.
                self.wait(lambda: self.plugin.assistant.workspace.engine is not None)
        self.assertIsNotNone(find_gdb(storage, 'TESTE_RJ_2024'))
        self.assertTrue(dialog.use_button.isVisible() and not dialog.sync_button.isVisible())
        self.assertTrue(any(layer.name().endswith('(CTMT)') for layer in QgsProject.instance().mapLayers().values()))
        self.addCleanup(QgsProject.instance().clear)
        dialog.assistant_button.click()
        self.assertFalse(dialog.isVisible())
        assistant, dock = self.plugin.assistant, self.plugin.dock
        self.assertTrue(dock.isVisible())
        count = {'sql': "SELECT count(DISTINCT COD_ID) AS n FROM UCBT WHERE SIT_ATIV = 'AT'", 'objetivo': 'Unidades ativas'}
        service = FakeService([chat_answer('', [('a', 'consultar', count)]), chat_answer('São 234 unidades ativas.')])
        self.addCleanup(service.close)
        assistant.save_credential('local', {'address': service.url, 'key': ''})
        assistant.use_model('local', ModelInfo('modelo', 'Modelo'))
        dock.ask('Quantas unidades ativas existem?')
        self.wait(lambda: dock.task is None)
        self.assertIn('234', str(service.requests[1]['body']['messages'][-1]))
        self.assertIn('Fontes: TESTE RJ 2024 · UCBT (ANEEL)', [item.text() for item in dock.findChildren(QLabel)])
        self.assertEqual([item.text() for item in dock.findChildren(QToolButton) if item.text() == 'Copiar'], ['Copiar'])


if __name__ == '__main__':
    unittest.main()
