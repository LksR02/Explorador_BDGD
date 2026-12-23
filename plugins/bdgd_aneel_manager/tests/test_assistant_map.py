import threading
import unittest
from unittest.mock import patch

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtWidgets import QMessageBox

from bdgd_aneel_manager.assistant.local_base import LocalEngine, discover_bases
from bdgd_aneel_manager.assistant.map_layers import GROUP, InterfaceCalls, MapServices
from bdgd_aneel_manager.assistant.tools import Toolbox
from bdgd_aneel_manager.assistant.workspace import Workspace
from bdgd_aneel_manager.tests.bdgd_fixture import prepared_storage
from bdgd_aneel_manager.tests.qgis_case import Interface, QgisCase


class MapTests(QgisCase):
    def setUp(self):
        super().setUp()
        QgsProject.instance().clear()
        self.addCleanup(QgsProject.instance().clear)
        workspace = Workspace()
        workspace.activate(LocalEngine([base for base in discover_bases(prepared_storage()) if base.year == 2024]))
        self.addCleanup(workspace.close)
        self.interface, self.calls = Interface(), InterfaceCalls()
        self.toolbox = Toolbox(workspace, MapServices(self.interface, self.calls))

    def show(self, sql, table, threaded=False, **extra):
        """Query and map, optionally from a worker thread as the chat does."""
        outcomes = []

        def work():
            self.toolbox.call('consultar', {'sql': sql, 'objetivo': 'Teste'})
            identifier = list(self.toolbox.workspace.results)[-1]
            outcomes.append(self.toolbox.call('mostrar_no_mapa', {'resultado': identifier, 'tabela': table, 'titulo': 'Camada', **extra}))

        if threaded:
            worker = threading.Thread(target=work)
            worker.start()
            while worker.is_alive():
                QCoreApplication.processEvents()
                worker.join(0.01)
        else:
            work()
        layers = list(QgsProject.instance().mapLayers().values())
        return outcomes[0], layers[-1] if layers else None

    def test_points_keep_attributes_and_are_coloured_by_value(self):
        outcome, layer = self.show('SELECT t.COD_ID, count(u.COD_ID) AS "Unidades (qtd)", t.TIP_TRAFO FROM UNTRMT t '
                                   'JOIN UCBT u ON u.UNI_TR_MT = t.COD_ID GROUP BY 1, 3 HAVING t.COD_ID < \'TR-00006\'',
                                   'UNTRMT', threaded=True, coluna_valor='Unidades (qtd)')
        self.assertFalse(outcome.error, outcome.text)
        self.assertEqual((layer.featureCount(), layer.crs().authid()), (6, 'EPSG:4674'))
        self.assertEqual([field.name() for field in layer.fields()], ['COD_ID', 'Unidades_qtd', 'TIP_TRAFO'])
        feature = next(layer.getFeatures("COD_ID = 'TR-00002'"))
        point = feature.geometry().asMultiPoint()[0]
        self.assertAlmostEqual(point.x(), -43.28, 5)
        self.assertEqual(feature['Unidades_qtd'], 20)
        self.assertIsNotNone(QgsProject.instance().layerTreeRoot().findGroup(GROUP))
        self.assertTrue(self.interface.canvas.extent().contains(point))
        self.assertIn('SELECT t.COD_ID', layer.abstract())

    def test_feeder_is_drawn_from_its_segments(self):
        outcome, layer = self.show("SELECT COD_ID, NOME FROM CTMT WHERE COD_ID = 'AL-01'", 'CTMT')
        self.assertFalse(outcome.error, outcome.text)
        geometry = next(layer.getFeatures()).geometry()
        self.assertEqual((layer.featureCount(), len(geometry.asMultiPolyline())), (1, 4))

    def test_consumers_appear_at_their_connection_point(self):
        outcome, layer = self.show("SELECT COD_ID, ENE_01 FROM UCBT ORDER BY 1 LIMIT 30", 'UCBT_tab', coluna_valor='ENE_01')
        self.assertFalse(outcome.error, outcome.text)
        self.assertEqual(layer.featureCount(), 30)
        self.assertEqual(type(layer.renderer()).__name__, 'QgsGraduatedSymbolRenderer')

    def test_polygons_and_unknown_codes(self):
        outcome, layer = self.show("SELECT COD_ID, NOME FROM CONJ UNION ALL SELECT 99999, 'x'", 'CONJ')
        self.assertIn('sem localização na base: 1', outcome.text)
        self.assertEqual(layer.featureCount(), 1)
        self.assertGreater(next(layer.getFeatures()).geometry().area(), 0.1)
        outcome, _ = self.show("SELECT 'nada' AS COD_ID", 'UNTRMT')
        self.assertTrue(outcome.error)

    def test_change_is_written_only_when_the_user_accepts(self):
        services = self.toolbox.services
        answers = iter(['Não gravar', 'Gravar na dev'])

        def answer(box):
            wanted = next(answers)
            self.assertIn('Linhas atingidas: 1.200.', box.text())
            box.checkBox().setChecked(wanted == 'Gravar na dev')
            next(button for button in box.buttons() if button.text() == wanted).click()

        with patch.object(QMessageBox, 'exec', answer):
            results = [services.approve_change('x_2024_dev', 'Corrigir nomes', 'UPDATE t SET a = 1', 1200, 'chat') for _ in range(3)]
        self.assertEqual(results, [False, True, True])  # The third was covered by the box checked in the second.

    def test_closing_the_plugin_releases_a_waiting_worker(self):
        failures = []

        def work():
            try:
                self.calls.run(lambda: None, timeout=20)
            except Exception as error:
                failures.append(type(error).__name__)

        worker = threading.Thread(target=work)
        worker.start()
        self.calls.close()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, ['Cancelled'])


if __name__ == '__main__':
    unittest.main()
