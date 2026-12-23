import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from osgeo import ogr
from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject, QgsRectangle, QgsVectorLayer
from qgis.gui import QgsLayerTreeMapCanvasBridge
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtGui import QImage

from bdgd_aneel_manager.assistant import basemaps, map_layers, map_style
from bdgd_aneel_manager.assistant.all_bases import AllBases
from bdgd_aneel_manager.assistant.local_base import LocalEngine, discover_bases
from bdgd_aneel_manager.assistant.map_layers import BACKUP_STYLE, GROUP, InterfaceCalls, MapServices
from bdgd_aneel_manager.assistant.map_legend import legend
from bdgd_aneel_manager.assistant.tools import Toolbox
from bdgd_aneel_manager.assistant.workspace import Workspace
from bdgd_aneel_manager.tests.bdgd_fixture import prepared_storage
from bdgd_aneel_manager.tests.qgis_case import Interface, QgisCase, tile_server

BASE = 'teste_rj_2024'
TRANSFORMERS = f'SELECT COD_ID, POT_NOM, CTMT, LON, LAT FROM {BASE}.UNTRMT'
ABSENT = 'http://127.0.0.1:9/{z}/{x}/{y}'  # Nothing answers at this address.


class MapCase(QgisCase):
    def setUp(self):
        super().setUp()
        project = QgsProject.instance()
        project.clear()
        self.addCleanup(project.clear)
        tiles = tile_server()  # Tests never use the internet.
        local = patch.dict(map_layers.BASEMAPS, {'claro': ('claro', tiles, tiles + '/nomes', 16, '© Teste'), 'ruas': ('ruas', tiles, '', 19, '© Teste')})
        local.start()
        self.addCleanup(local.stop)
        workspace = Workspace()
        workspace.activate(AllBases(LocalEngine(discover_bases(prepared_storage()))))
        self.addCleanup(workspace.close)
        self.interface, self.calls = Interface(), InterfaceCalls()
        self.addCleanup(self.interface.close)
        self.bridge = QgsLayerTreeMapCanvasBridge(project.layerTreeRoot(), self.interface.canvas, self.interface.canvas)
        project.crsChanged.connect(self._follow)
        self.addCleanup(project.crsChanged.disconnect, self._follow)
        self.interface.window.show()
        self.map = MapServices(self.interface, self.calls)
        self.addCleanup(self.map.close)
        self.folder_ = tempfile.mkdtemp(dir=self.folder)
        self.toolbox = Toolbox(workspace, self.map, lambda: self.folder_)

    def _follow(self):  # QGIS itself does this.
        self.interface.canvas.setDestinationCrs(QgsProject.instance().crs())

    def tool(self, name, threaded=False, **arguments):
        """Call a tool, optionally from a worker thread as the chat does."""
        outcomes = []
        if threaded:
            worker = threading.Thread(target=lambda: outcomes.append(self.toolbox.call(name, arguments)))
            worker.start()
            while worker.is_alive():
                QCoreApplication.processEvents()
                worker.join(0.005)
        else:
            outcomes.append(self.toolbox.call(name, arguments))
        return outcomes[0]

    def draw(self, name='Camada', **arguments):
        outcome = self.tool('desenhar_camada', nome=name, **arguments)
        self.assertFalse(outcome.error, outcome.text)
        return self.layer(name)

    def refused(self, expected, name='desenhar_camada', **arguments):
        outcome = self.tool(name, **arguments)
        self.assertTrue(outcome.error, outcome.text)
        self.assertIn(expected, outcome.text)

    @staticmethod
    def layer(name):
        return next(layer for layer in QgsProject.instance().mapLayers().values() if layer.name() == name)

    @staticmethod
    def order():
        return [node.name() for node in QgsProject.instance().layerTreeRoot().findLayers()]

    def shown(self):
        return [node.name() for node in QgsProject.instance().layerTreeRoot().findLayers() if node.isVisible()]


class DataTests(MapCase):
    """Where the elements come from."""

    def test_result_becomes_a_file_with_its_columns(self):
        self.tool('consultar', sql=f'SELECT t.COD_ID, count(u.COD_ID) AS "Unidades (qtd)", t.TIP_TRAFO FROM {BASE}.UNTRMT t JOIN {BASE}.UCBT u '
                  "ON u.UNI_TR_MT = t.COD_ID GROUP BY 1, 3 HAVING t.COD_ID < 'TR-00006'", objetivo='x')
        outcome = self.tool('desenhar_camada', threaded=True, nome='Camada', resultado='R1', localizar_por={'tabela': 'UNTRMT'},
                            estilo={'tipo': 'classes', 'campo': 'Unidades_qtd'})
        self.assertFalse(outcome.error, outcome.text)
        layer = self.layer('Camada')
        self.assertEqual((layer.featureCount(), layer.crs().authid(), layer.providerType()), (6, 'EPSG:4674', 'ogr'))
        self.assertEqual([field.name() for field in layer.fields()], ['fid', 'COD_ID', 'Unidades_qtd', 'TIP_TRAFO'])
        feature = next(layer.getFeatures("COD_ID = 'TR-00002'"))
        self.assertAlmostEqual(feature.geometry().asPoint().x(), -43.28, 5)
        self.assertEqual(feature['Unidades_qtd'], 20)
        self.assertTrue(Path(layer.source().split('|')[0]).is_relative_to(Path(self.folder_) / '_mapas'))
        self.assertIsNotNone(QgsProject.instance().layerTreeRoot().findGroup(GROUP))
        self.assertTrue(self.interface.canvas.extent().contains(feature.geometry().asPoint()))
        self.assertIn('SELECT t.COD_ID', layer.abstract())
        self.assertEqual(outcome.event['sources'], (('TESTE_RJ_2024', 'UCBT'), ('TESTE_RJ_2024', 'UNTRMT')))

    def test_elements_without_geometry_are_located_through_the_network(self):
        feeder = self.draw('Alimentador', sql=f"SELECT COD_ID, NOME FROM {BASE}.CTMT WHERE COD_ID = 'AL-01'", localizar_por={'tabela': 'CTMT'})
        self.assertEqual((feeder.featureCount(), len(next(feeder.getFeatures()).geometry().asMultiPolyline())), (1, 4))
        consumers = self.draw('Consumidores', sql=f'SELECT COD_ID, ENE_01 FROM {BASE}.UCBT ORDER BY 1 LIMIT 30', localizar_por={'tabela': 'UCBT_tab'})
        self.assertEqual(consumers.featureCount(), 30)

    def test_bases_can_share_a_layer(self):
        sql = ' UNION ALL '.join(f"SELECT COD_ID, 'teste_rj_{year}' AS base FROM teste_rj_{year}.CTMT" for year in (2023, 2024))
        self.assertEqual(self.draw(sql=sql, localizar_por={'tabela': 'CTMT', 'coluna_base': 'base'}).featureCount(), 6)
        self.refused('Informe a base', nome='x', sql=sql, localizar_por={'tabela': 'CTMT'})

    def test_codes_match_as_numbers_or_texts_and_missing_ones_are_counted(self):
        outcome = self.tool('desenhar_camada', nome='Conjuntos', sql=f"SELECT COD_ID, NOME FROM {BASE}.CONJ UNION ALL SELECT '16001', 'texto' UNION ALL SELECT 9, 'x'",
                            localizar_por={'tabela': 'CONJ'})
        self.assertIn('2 polígonos. Códigos sem localização na base: 1.', outcome.text)
        self.assertGreater(next(self.layer('Conjuntos').getFeatures()).geometry().area(), 0.1)
        point = self.draw('Ponto', sql=f'SELECT COD_ID FROM {BASE}.CONJ', localizar_por={'tabela': 'CONJ'}, geometria='ponto')
        self.assertEqual(map_style.kind_of(point), 'Point')
        self.refused('Nenhum dos códigos', nome='x', sql="SELECT 'nada' AS COD_ID", localizar_por={'tabela': 'UNTRMT', 'base': BASE})

    def test_whole_table_is_read_from_the_source_with_a_checked_filter(self):
        layer = self.draw('Rede', camada_completa=f'{BASE}.SSDMT', filtro="CTMT = 'AL-01'", escala={'mais_longe': 50000})
        self.assertEqual((layer.featureCount(), layer.hasScaleBasedVisibility(), layer.minimumScale()), (4, True, 50000))
        self.assertIn('.gdb', layer.source())
        for condition, expected in (('1=1) OR (1=1', 'Erro no SQL'), ('1=1 -- x', 'sem comentários'), ("CTMT = 'z'", 'Nenhum elemento'),
                                    ('COD_ID IN (SELECT name FROM sqlite_master)', 'fora das bases')):
            with self.subTest(condition):
                self.refused(expected, nome='x', camada_completa=f'{BASE}.SSDMT', filtro=condition)
        self.refused('localizar_por', nome='x', camada_completa=f'{BASE}.UCBT')

    def test_missing_origin_or_place_is_explained(self):
        self.refused('informe nome e uma origem', nome='x')
        self.refused('Use só uma origem', nome='x', sql='SELECT 1', camada_completa='a.B')
        self.refused('Falta dizer onde ficam', nome='x', sql=f'SELECT COD_ID FROM {BASE}.UCBT')
        self.refused('não encontrou linhas', nome='x', sql=f"SELECT COD_ID FROM {BASE}.UCBT WHERE COD_ID = 'z'", localizar_por={'tabela': 'UCBT'})
        self.assertEqual(QgsProject.instance().mapLayers(), {})


def first_symbol(layer):
    """Copy of the first symbol; the original only lives as long as the list it came from."""
    categories = layer.renderer().categories()
    return categories[0].symbol().clone()


class StyleTests(MapCase):
    def style(self, style, **extra):
        QgsProject.instance().removeAllMapLayers()
        return self.draw(sql=TRANSFORMERS, estilo=style, **extra)

    def test_each_kind_of_style(self):
        for style, renderer in (({'simbolo': {'icone': 'transformador', 'brilho': 'azul'}}, 'QgsSingleSymbolRenderer'),
                                ({'tipo': 'categorias', 'campo': 'CTMT'}, 'QgsCategorizedSymbolRenderer'),
                                ({'tipo': 'classes', 'campo': 'pot_nom', 'metodo': 'intervalos_iguais', 'quantidade': 3}, 'QgsGraduatedSymbolRenderer'),
                                ({'tipo': 'regras', 'itens': [{'se': '"POT_NOM" > 70', 'rotulo': 'Grandes'}], 'outros': {}}, 'QgsRuleBasedRenderer'),
                                ({'tipo': 'calor', 'campo': 'POT_NOM'}, 'QgsHeatmapRenderer'), ({'tipo': 'agrupado'}, 'QgsPointClusterRenderer')):
            with self.subTest(renderer):
                layer = self.style(style)
                self.assertEqual(type(layer.renderer()).__name__, renderer)
                self.assertTrue(legend(layer).items)

    def test_categories_are_named_by_the_model_and_the_rest_is_kept(self):
        outcome = self.tool('desenhar_camada', nome='Por circuito', sql=TRANSFORMERS, estilo={'tipo': 'categorias', 'campo': 'CTMT', 'itens': [
            {'valor': 'AL-01', 'rotulo': 'Centro', 'simbolo': {'cor': 'vermelho', 'icone': 'raio'}}, {'valor': 'AL-99'}]})
        self.assertIn('Sem elementos: AL-99. Valores existentes: AL-01', outcome.text)
        categories = self.layer('Por circuito').renderer().categories()
        self.assertEqual([item.label() for item in categories], ['Centro', 'AL-99', 'Outros'])
        self.assertEqual(categories[0].symbol().color().name(), '#d62828')

    def test_size_follows_the_value_by_area_and_has_reference_sizes(self):
        layer = self.style({'tipo': 'categorias', 'campo': 'CTMT', 'tamanho_por': {'campo': 'POT_NOM', 'minimo': 2, 'maximo': 10, 'unidade': 'kVA'}})
        size = first_symbol(layer).dataDefinedSize()
        self.assertEqual((size.transformer().maxValue(), size.transformer().maxSize()), (112.5, 10))
        self.assertTrue(layer.renderer().orderByEnabled())  # Small ones stay visible over the large.
        self.assertEqual([item.label for item in legend(layer).sizes], ['110 kVA', '58 kVA', '30 kVA'])
        self.assertGreater(legend(layer).sizes[0].size[0], legend(layer).sizes[2].size[0])

    def test_legend_limits_are_round_and_cover_every_value(self):
        values = [5.13, 7, 9, 15.6, 20, 30, 42.3, 50, 62.1, 80, 98.3, 120, 200.8]
        edges = map_style.limits(values, 5)
        self.assertEqual(edges, [5.1, 16, 30, 62, 98, 210])
        self.assertTrue(edges[0] <= min(values) and edges[-1] >= max(values))
        for sample, amount in (([1, 1, 2], 5), ([3], 5), ([0, 0, 0, 10], 4), ([-5, 0, 5], 3)):
            edges = map_style.limits(sample, amount)
            self.assertTrue(edges[0] <= min(sample) and edges[-1] >= max(sample) and edges == sorted(edges), (sample, edges))

    def test_labels_only_for_the_largest(self):
        layer = self.style({}, rotulos={'texto': 'COD_ID', 'maiores': {'campo': 'POT_NOM', 'quantidade': 2}, 'posicao': 'acima', 'negrito': True})
        self.assertTrue(layer.labelsEnabled())
        self.assertIn('"POT_NOM" >= 112.5', layer.labeling().settings().fieldName)
        self.tool('desenhar_camada', camada='Camada', rotulos={'mostrar': False})
        self.assertFalse(layer.labelsEnabled())

    def test_expressions_reach_only_the_layer(self):
        for expression, expected in (("env('PATH')", 'env não pode'), ('"nada" + 1', 'não tem a coluna nada'), ('"POT_NOM" +', 'tem um erro'),
                                     ('@user_full_name', 'Variáveis'), ("layer_property('x', 'path')", 'layer_property não pode'),
                                     ("file_exists('C:/x')", 'file_exists não pode'), ("aggregate('x', 'count', 1)", 'aggregate não pode')):
            with self.subTest(expression):
                self.refused(expected, nome='x', sql=TRANSFORMERS, estilo={'tipo': 'classes', 'campo': expression})
                self.assertEqual(QgsProject.instance().mapLayers(), {})
        self.refused('Cor desconhecida: azulado', nome='x', sql=TRANSFORMERS, estilo={'simbolo': {'cor': 'azulado'}})

    def test_lines_and_polygons(self):
        line = self.draw('Rede', sql=f'SELECT COD_ID, NOME, ENE_01 FROM {BASE}.CTMT', localizar_por={'tabela': 'CTMT'}, estilo={
            'tipo': 'categorias', 'campo': 'NOME', 'simbolo': {'borda': 'branco', 'setas': True}, 'tamanho_por': {'campo': 'ENE_01'}})
        self.assertTrue(first_symbol(line).dataDefinedWidth().isActive())
        area = self.draw('Área', sql=f'SELECT COD_ID, NOME FROM {BASE}.CONJ', localizar_por={'tabela': 'CONJ'}, estilo={
            'mascara': True, 'simbolo': {'preenchimento': 'hachura', 'contorno': 'preto'}})
        self.assertEqual(type(area.renderer()).__name__, 'QgsInvertedPolygonRenderer')
        self.refused('só funciona com pontos', camada='Área', estilo={'tipo': 'calor'})
        self.assertEqual(type(area.renderer()).__name__, 'QgsInvertedPolygonRenderer')  # A refused change leaves it as it was.


class CompositionTests(MapCase):
    def setUp(self):
        super().setUp()
        self.draw('Área', sql=f'SELECT COD_ID, NOME FROM {BASE}.CONJ', localizar_por={'tabela': 'CONJ'})
        self.draw('Pontos', sql=TRANSFORMERS)
        self.draw('Linhas', sql=f'SELECT COD_ID, NOME FROM {BASE}.CTMT', localizar_por={'tabela': 'CTMT'})
        self.settle()  # QGIS prepares the project for its first layer in its own time.

    def compose(self, **values):
        outcome = self.tool('compor_mapa', **values)
        self.assertFalse(outcome.error, outcome.text)
        self.settle()
        return outcome

    def test_nothing_important_is_covered(self):
        self.assertEqual(self.order(), ['Pontos', 'Linhas', 'Área'])
        self.compose(mapa_base='claro')
        self.assertEqual(self.order(), ['Pontos', 'Nomes de lugares', 'Linhas', 'Área', 'Mapa base · claro'])
        self.assertEqual(QgsProject.instance().crs().authid(), 'EPSG:3857')
        self.compose(mapa_base='ruas', ordem=['Área', 'Pontos'])
        self.assertEqual(self.order(), ['Área', 'Pontos', 'Linhas', 'Mapa base · ruas'])
        self.compose(mapa_base='nenhum', ocultar=['Linhas'])
        self.assertEqual((self.order(), self.shown()), (['Área', 'Pontos', 'Linhas'], ['Área', 'Pontos']))

    def test_base_map_is_only_added_when_its_service_answers(self):
        self.compose(mapa_base='ruas')
        absent = {name: (name, ABSENT, '', 16, '') for name in ('claro', 'escuro')}
        with patch.dict(basemaps.BASEMAPS, absent), patch.object(basemaps, 'SECONDS', 0.3):
            outcome = self.tool('compor_mapa', titulo='Sem internet', mapa_base='claro')
        self.assertFalse(outcome.error, outcome.text)
        self.assertIn('sem o fundo pedido', outcome.text)
        self.assertEqual((self.order()[-1], self.map.title), ('Mapa base · ruas', 'Sem internet'))  # The rest of the request is done.
        self.map.carto_key = lambda: 'chave'
        with patch.dict(basemaps.CARTO_BASEMAPS, {'claro': ('CARTO', ABSENT + '?key={key}', '', 20, '')}), patch.object(basemaps, 'SECONDS', 0.3):
            outcome = self.tool('compor_mapa', mapa_base='claro')
        self.assertIn('usei o fundo sem cadastro', outcome.text)
        self.assertEqual(self.order()[-1], 'Mapa base · claro')

    def test_changing_a_layer_touches_only_what_was_asked(self):
        layer = self.layer('Pontos')
        self.tool('desenhar_camada', camada='Pontos', rotulos={'texto': 'COD_ID'}, estilo={'simbolo': {'cor': 'verde'}})
        outcome = self.tool('desenhar_camada', camada='C2', nome='Transformadores', opacidade=50, sql=TRANSFORMERS + " WHERE CTMT = 'AL-01'", ordem='base')
        self.assertIn('Camada C2 “Transformadores” atualizada: 4 pontos.', outcome.text)
        self.assertEqual((layer.name(), layer.featureCount(), layer.opacity(), layer.labelsEnabled(), layer.renderer().symbol().color().name()),
                         ('Transformadores', 4, 0.5, True, '#2a9d4a'))
        self.assertEqual(self.order()[-1], 'Transformadores')

    def test_a_wrong_name_changes_nothing(self):
        before = self.order(), self.shown()
        self.refused('Camadas: C2 (Pontos)', 'compor_mapa', titulo='Novo', ocultar=['Pontos'], remover=['Inexistente'])
        self.assertEqual((self.order(), self.shown(), self.map.title), (*before, ''))

    def test_layers_of_the_user_are_restyled_but_never_removed(self):
        own = QgsVectorLayer('Point?crs=EPSG:4674&field=segredo:string', 'Meus pontos', 'memory')
        QgsProject.instance().addMapLayer(own)
        outcome = self.tool('desenhar_camada', camada='Meus pontos', estilo={'simbolo': {'cor': 'rosa'}})
        self.assertFalse(outcome.error, outcome.text)
        self.assertEqual(own.renderer().symbol().color().name(), '#d6336c')
        self.assertIn(BACKUP_STYLE, own.styleManager().styles())  # The earlier look is one click away.
        self.refused('não pode ser removida', 'compor_mapa', remover=['Meus pontos'])
        self.refused('não são do assistente', camada='Meus pontos', sql=TRANSFORMERS)
        described = next(item for item in self.map.describe()['camadas_do_topo_para_a_base'] if item['nome'] == 'Meus pontos')
        self.assertEqual((described['origem'], 'colunas' in described), ('usuário', False))

    def test_new_map_puts_the_previous_one_away(self):
        self.compose(titulo='Primeiro', mapa_base='claro')
        self.compose(mapa_novo=True, titulo='Segundo')
        self.draw('Outra', sql=TRANSFORMERS)
        root = QgsProject.instance().layerTreeRoot()
        self.assertEqual([root.findGroup(name).isVisible() for name in ('Primeiro', 'Segundo')], [False, True])
        self.assertEqual(self.shown(), ['Outra', 'Nomes de lugares', 'Mapa base · claro'])
        self.compose(remover=['Outra'])
        self.assertNotIn('Outra', self.order())

    def test_layers_left_by_version_022_are_recognized(self):
        QgsProject.instance().clear()
        old = QgsVectorLayer('Point?crs=EPSG:4674', 'Antiga', 'memory')
        old.setCustomProperty('bdgd/assistente_sql', 'SELECT 1')
        QgsProject.instance().addMapLayer(old, False)
        QgsProject.instance().layerTreeRoot().insertGroup(0, GROUP).addLayer(old)
        self.compose(mapa_novo=True, titulo='Novo')
        self.draw('Outra', sql=TRANSFORMERS)
        self.assertEqual(self.shown(), ['Outra'])
        self.compose(remover=['Antiga'])
        self.assertEqual(self.order(), ['Outra'])

    def test_tour_shows_one_idea_at_a_time_and_returns_with_the_project(self):
        self.compose(titulo='Rede do Centro', subtitulo='2024', fonte='ANEEL', mapa_base='ruas', roteiro=[
            {'titulo': 'Linhas', 'texto': 'Veja os circuitos.', 'camadas': ['Área', 'Linhas']},
            {'titulo': 'Transformadores', 'camadas': ['Pontos'], 'enquadrar_area': [-43.31, -22.91, -43.2, -22.8]}])
        self.wait(lambda: self.map._card is not None and self.map._card.isVisible())
        self.assertEqual(self.map._card.source.text(), 'ANEEL · Mapa base: © Teste')
        self.assertEqual((self.map._card.title.text(), self.map._card.step.text()), ('Rede do Centro', 'Roteiro em 2 cenas'))
        self.map._card.next.click()
        self.settle()
        self.assertEqual((self.shown(), self.map.scene), (['Linhas', 'Área', 'Mapa base · ruas'], 0))
        self.map.show_scene(1)
        self.assertEqual(self.shown(), ['Pontos', 'Mapa base · ruas'])
        view = QgsCoordinateTransform(QgsProject.instance().crs(), QgsCoordinateReferenceSystem('EPSG:4674'), QgsProject.instance()).transformBoundingBox(
            self.interface.canvas.extent())
        self.assertTrue(view.contains(QgsRectangle(-43.31, -22.91, -43.2, -22.8)) and view.width() < 0.5)
        self.assertLess(view.center().x(), -43.255)  # Room on the left for the card.
        self.assertEqual(QgsProject.instance().mapThemeCollection().mapThemes(), ['Cena 1 · Linhas', 'Cena 2 · Transformadores'])
        path = str(Path(self.folder_) / 'projeto.qgz')
        self.wait(lambda: QgsProject.instance().write(path))  # Compressing the file may fail for a moment on a busy disk.
        QgsProject.instance().clear()
        self.wait(lambda: not self.map._card.isVisible())
        self.assertEqual((self.map.title, self.map.scenes), ('', []))
        self.assertTrue(QgsProject.instance().read(path))
        self.wait(lambda: self.map._card.isVisible())
        self.assertEqual((self.map.title, [scene['titulo'] for scene in self.map.scenes]), ('Rede do Centro', ['Linhas', 'Transformadores']))
        self.map.show_scene(-1)
        self.assertEqual(self.shown(), ['Pontos', 'Linhas', 'Área', 'Mapa base · ruas'])

    def test_card_is_as_tall_as_its_text(self):
        self.compose(titulo='Rede', roteiro=[{'titulo': 'Curta', 'texto': 'Só isto.', 'camadas': ['Linhas']},
                                             {'titulo': 'Longa', 'texto': 'Explica com calma o que está no mapa. ' * 5, 'camadas': ['Linhas']}])
        card, heights = self.map._card, []
        if not card.collapsed:
            card.toggle()  # Open, it would take the whole height of this small map.
        for scene, title in ((0, 'Curta'), (1, 'Longa'), (0, 'Curta')):
            self.map.show_scene(scene)
            self.wait(lambda: card.scene_title.text() == title)
            self.assertGreaterEqual(card.scene_text.height(), card.scene_text.heightForWidth(card.scene_text.width()))
            heights.append(card.height())
        self.assertEqual(heights[0], heights[2])
        self.assertGreater(heights[1], heights[0])

    def test_card_and_chat_turn_layers_on_and_off(self):
        self.compose(titulo='Rede')
        self.tool('desenhar_camada', camada='Área', legenda=False)
        summary = self.map.summary()
        self.assertEqual([(item['nome'], item['visivel']) for item in summary['camadas']], [('Pontos', True), ('Linhas', True)])
        self.assertTrue(summary['camadas'][0]['itens'][0]['imagem'].startswith('data:image/png;base64,'))
        changes = []
        self.map.changed.connect(lambda: changes.append(1))
        self.map.set_visible(summary['camadas'][1]['id'], False)
        self.wait(lambda: changes)
        self.assertEqual(self.shown(), ['Pontos', 'Área'])
        self.assertTrue(self.map.zoom_to(summary['camadas'][1]['id']))
        self.assertIn('Linhas', self.shown())
        self.assertFalse(self.map.zoom_to('inexistente'))

    def test_model_sees_the_map_as_the_user_does(self):
        self.compose(titulo='Rede')
        outcome = self.tool('ver_mapa', threaded=True)
        self.assertFalse(outcome.error, outcome.text)
        self.assertIn('"titulo":"Rede"', outcome.text)
        picture, kind = outcome.image
        image = QImage.fromData(picture)
        self.assertEqual((kind, image.width()), ('image/jpeg', 1100))
        self.assertGreater(len({image.pixelColor(x, y).name() for x in range(0, 1100, 10) for y in range(0, image.height(), 10)}), 20)
        self.assertEqual(self.tool('ver_mapa', imagem=False).image, ())

    def test_exported_tour_has_a_page_for_each_scene(self):
        self.compose(titulo='Rede do Centro', roteiro=[{'titulo': name, 'camadas': [name]} for name in ('Linhas', 'Pontos')])
        outcome = self.tool('exportar_mapa', com_roteiro=True)
        self.assertFalse(outcome.error, outcome.text)
        path = Path(outcome.event['path'])
        self.assertEqual((path.name, path.read_bytes()[:4]), ('rede_do_centro.pdf', b'%PDF'))
        self.assertLess(path.stat().st_size, 5_000_000)
        layout = QgsProject.instance().layoutManager().layoutByName(outcome.event['layout'])
        self.assertEqual(layout.pageCollection().pageCount(), 2)
        again = self.tool('exportar_mapa', formato='png', papel='A3', orientacao='retrato')
        self.assertEqual(Path(again.event['path']).suffix, '.png')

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


class FileTests(unittest.TestCase):
    def test_mixed_geometries_keep_the_most_common_kind(self):
        from bdgd_aneel_manager.assistant.map_data import _Collector, _write, field_names, slug
        collector = _Collector(lambda: False)
        collector.start([('fid', 'integer'), ('Nome çã', 'text'), ('nome çã', 'real')])
        for wkt in ('LINESTRING(0 0,1 1)', 'MULTILINESTRING((0 0,1 1),(2 2,3 3))', 'POINT(0 0)', 'LINESTRING EMPTY'):
            collector.add([1, 'a', 2.5], bytes(ogr.CreateGeometryFromWkt(wkt).ExportToWkb()))
        with tempfile.TemporaryDirectory() as folder:
            data = _write(collector, folder, 'Rede de média tensão', 'SELECT 1', ())
            self.assertEqual((data.kind, data.count, data.skipped, data.name), ('LineString', 2, 1, 'rede_de_media_tensao'))
        self.assertEqual(field_names(['fid', 'Nome çã', 'nome çã']), ['fid_2', 'Nome_çã', 'nome_çã_2'])
        self.assertEqual(slug('  ???  '), 'camada')


if __name__ == '__main__':
    unittest.main()
