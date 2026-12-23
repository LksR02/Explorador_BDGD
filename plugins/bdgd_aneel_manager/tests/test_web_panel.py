import json
import unittest
from unittest.mock import patch

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QEvent, QSettings, Qt, QUrl
from qgis.PyQt.QtGui import QDesktopServices, QKeyEvent
from qgis.PyQt.QtWidgets import QMessageBox

from bdgd_aneel_manager.assistant import http_client, web_panel
from bdgd_aneel_manager.assistant.controller import AssistantController
from bdgd_aneel_manager.assistant.panel import AssistantDock
from bdgd_aneel_manager.assistant.providers import ModelInfo
from bdgd_aneel_manager.plugin import BdgdAneelPlugin
from bdgd_aneel_manager.storage import STORAGE_SETTING
from bdgd_aneel_manager.tests.bdgd_fixture import prepared_storage
from bdgd_aneel_manager.tests.fake_ai import FakeService, chat_answer
from bdgd_aneel_manager.tests.qgis_case import Interface, QgisCase
from bdgd_aneel_manager.tests.test_assistant_panel import CHART, CLASSES, TOP

LAYER = {'nome': 'Transformadores', 'resultado': 'R2', 'localizar_por': {'tabela': 'UNTRMT'}, 'estilo': {
    'tipo': 'categorias', 'campo': 'COD_ID', 'tamanho_por': {'campo': 'n', 'unidade': 'clientes'}}}
TOUR = {'titulo': 'Rede do Centro', 'roteiro': [{'titulo': 'Equipamentos', 'texto': 'Onde estão.', 'camadas': ['Transformadores']}]}


class PageCase(QgisCase):
    def setUp(self):
        super().setUp()
        if not web_panel.available():
            self.skipTest('Este QGIS não traz o motor de páginas.')
        quick = patch.object(http_client, 'RETRY_DELAYS', (0.01, 0.01))
        quick.start()
        self.addCleanup(quick.stop)
        QSettings().setValue(STORAGE_SETTING, str(prepared_storage()))
        self.interface = Interface()
        self.addCleanup(self.interface.close)
        self.interface.window.show()
        self.addCleanup(QgsProject.instance().clear)

    def open(self):
        self.controller = AssistantController(self.interface, 'teste', self.folder)
        self.addCleanup(self.controller.shutdown)
        self.dock = web_panel.WebAssistantDock(self.controller, lambda: None, self.interface.window)
        self.interface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        self.addCleanup(self.dock.release)
        self.wait(lambda: self.dock.loaded)

    def start(self, *script):
        service = FakeService(script)
        self.addCleanup(service.close)
        self.controller.refresh_bases()
        self.wait(lambda: self.controller.workspace.engine is not None)
        self.controller.save_credential('local', {'address': service.url, 'key': ''})
        self.controller.use_model('local', ModelInfo('modelo', 'Modelo de teste', {'efforts': ['low', 'medium', 'high'], 'effort': 'medium'}))
        return service

    def js(self, code):
        answers = []
        self.dock._page.runJavaScript(f'JSON.stringify((() => {{ {code} }})() ?? null)', answers.append)
        self.wait(lambda: answers)
        return json.loads(answers[0])

    def see(self, condition):
        """Wait until the page shows something."""
        self.wait(lambda: self.js(f'return Boolean({condition})'))

    def text(self, selector):
        return self.js(f'return [...document.querySelectorAll({selector!r})].map(node => node.innerText)')

    def ask(self, question):
        self.dock.ask(question)
        self.wait(lambda: self.dock.task is None)


class ConversationTests(PageCase):
    def setUp(self):
        super().setUp()
        self.open()

    def test_first_steps_and_questions_follow_the_state(self):
        self.see("document.querySelector('.welcome')")
        self.assertEqual(self.text('.notice strong'), ['1. Baixe uma base', '2. Conecte sua IA'])
        self.start()
        self.see("document.querySelectorAll('.suggestion').length")
        self.assertEqual((self.text('#bases'), self.text('#ia')), (['2 bases'], ['Modelo de teste']))
        self.assertIn('Monte um mapa didático', self.text('.suggestion')[0])

    def test_answer_brings_chart_map_and_evidence_and_is_kept(self):
        self.start(chat_answer('Vou olhar.', [('a', 'consultar', CLASSES)]), chat_answer('', [('b', 'criar_grafico', CHART)]),
                   chat_answer('', [('c', 'consultar', TOP)]), chat_answer('', [('d', 'desenhar_camada', LAYER)]),
                   chat_answer('', [('e', 'compor_mapa', TOUR)]), chat_answer('São **240** unidades.\n\n| Classe | n |\n|---|---:|\n| RE1 | 90 |'))
        self.ask('Quantas unidades existem?')
        self.see("document.querySelector('.answer.ended .layer')")
        self.assertEqual(self.js("return document.querySelector('.steps').children.length"), 6)  # The remark and five actions.
        self.assertEqual(self.text('.what'), ['5 etapas'])
        for _ in range(2):  # As answered, then as reopened from the history.
            self.assertEqual((self.text('.question'), self.text('.text strong')), (['Quantas unidades existem?'], ['240']))
            self.see("document.querySelector('.plot svg')")
            self.assertEqual(self.text('.chart-head strong'), ['Unidades por classe'])
            self.assertEqual((self.text('.map-head strong'), self.text('.layer label')), (['Rede do Centro'], ['Transformadores']))
            self.assertEqual(self.text('.evidence summary'), ['Dados e SQL (2)'])
            self.assertEqual(self.js("return document.querySelectorAll('.result').length"), 0)  # Built only when opened.
            self.js("document.querySelector('.evidence summary').click()")
            self.see("document.querySelectorAll('.result').length === 2")
            self.assertEqual(self.text('.result code')[0], CLASSES['sql'])
            self.assertIn('Fontes: TESTE RJ 2024 · UCBT', self.text('.sources')[0])
            identifier = self.controller.identifier
            self.controller.new_conversation()
            self.see("document.querySelector('.welcome')")
            self.controller.open_conversation(identifier)
            self.see("document.querySelector('.answer.ended .layer')")

    def test_map_card_commands_qgis(self):
        self.start(chat_answer('', [('c', 'consultar', TOP)]), chat_answer('', [('d', 'desenhar_camada', {**LAYER, 'resultado': 'R1'})]),
                   chat_answer('', [('e', 'compor_mapa', TOUR)]), chat_answer('Pronto.'))
        self.ask('Mapa')
        self.see("document.querySelector('.layer input')")
        node = QgsProject.instance().layerTreeRoot().findLayers()[0]
        self.js("document.querySelector('.layer input').click()")
        self.wait(lambda: not node.isVisible())
        self.js("document.querySelector('.scenes button[title=\"Próxima cena\"]').click()")
        self.wait(lambda: self.controller.map.scene == 0 and node.isVisible())
        self.see("document.querySelector('.scene strong').innerText === 'Equipamentos'")
        self.js("document.querySelector('.layer .icon.tiny').click()")
        self.see("document.querySelectorAll('.legend img').length > 3")

    def test_effort_changes_in_the_middle_of_an_answer(self):
        service = self.start(chat_answer('', [('a', 'consultar', CLASSES)]), ['WAIT'], chat_answer('Fim.'))
        self.js("document.getElementById('esforco').click()")
        self.assertEqual(self.text('.option b'), ['Baixo', 'Médio (padrão do modelo)', 'Alto'])
        self.dock.ask('Pergunta')
        self.wait(lambda: len(service.requests) == 2)
        self.js("document.querySelectorAll('.option')[2].click()")
        self.wait(lambda: self.controller.effort == 'high')
        self.dock.stop()
        self.wait(lambda: self.dock.task is None)
        self.ask('Outra')
        self.assertEqual([request['body'].get('reasoning_effort') for request in service.requests], [None, None, 'high'])

    def test_failed_question_is_replaced_by_the_new_attempt(self):
        self.start((400, {'error': {'message': 'x', 'code': 'x'}}), chat_answer('Agora sim.'))
        self.ask('Pergunta única')
        self.see("document.querySelector('.answer .notice')")
        self.js("document.querySelector('.answer .notice .primary').click()")
        self.see("document.querySelector('.answer.ended .text').innerText === 'Agora sim.'")
        self.assertEqual(self.text('.question'), ['Pergunta única'])

    def test_conversation_is_deleted_only_after_confirmation(self):
        self.start(chat_answer('Oi.'))
        self.ask('Primeira')
        identifier = self.controller.identifier
        self.controller.new_conversation()
        self.js("document.getElementById('historico').click()")
        self.see("document.querySelector('.past .row')")
        for answer, left in ((QMessageBox.StandardButton.No, 1), (QMessageBox.StandardButton.Yes, 0)):
            with patch.object(QMessageBox, 'question', return_value=answer):
                self.dock._receive(json.dumps({'acao': 'excluir', 'id': identifier}))
            self.assertEqual(len(self.controller.history.recent()), left)


class SafetyTests(PageCase):
    def setUp(self):
        super().setUp()
        self.open()

    def test_text_of_the_model_is_never_code(self):
        hostile = ('<img src=x onerror="window.invadido=1"><script>window.invadido=1</script>\n\n[clique](javascript:window.invadido=1) '
                   '[site](https://exemplo.com/a) `<b>x</b>`\n\n![i](https://exemplo.com/i.png)\n\n| <i>a</i> | b |\n|---|---|\n| <svg onload=1> | 2 |')
        self.start(chat_answer(hostile))
        self.ask('<b>negrito</b>')
        self.see("document.querySelector('.answer.ended .text table')")
        self.assertEqual(self.text('.question'), ['<b>negrito</b>'])
        self.assertEqual(self.js("return [document.querySelectorAll('.text img, .text script, .text i, .text svg, .text b').length, window.invadido ?? 0]"), [0, 0])
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No) as asked, patch.object(QDesktopServices, 'openUrl') as opened:
            self.js("document.querySelectorAll('.text a').forEach(link => link.click())")
            self.wait(lambda: asked.call_count == 2)  # The picture became a plain link too.
        self.assertIn('https://exemplo.com/a', asked.call_args_list[0][0][2])
        opened.assert_not_called()

    def test_page_reaches_nothing_but_the_plugin(self):
        result = []
        self.dock.bridge.evento.connect(lambda text: None)
        self.js("window.saida = []; fetch('https://exemplo.com').then(() => saida.push('abriu')).catch(() => saida.push('negado'));"
                "const quadro = document.createElement('iframe'); quadro.src = 'https://exemplo.com'; document.body.append(quadro);"
                "fetch('file:///C:/Windows/win.ini').then(() => saida.push('abriu')).catch(() => saida.push('negado'))")
        self.see('window.saida.length === 2')
        self.assertEqual(self.js('return window.saida'), ['negado', 'negado'])
        self.js("location.href = 'https://exemplo.com'")
        self.settle()
        self.assertEqual(self.dock._page.url().fileName(), 'index.html')
        for message in ('{', '[]', '{"acao": "__init__"}', '{"acao": "abrir", "id": "../../x"}', '{"acao": "copiar", "troca": 9}',
                        '{"acao": "salvar_grafico", "troca": 0, "grafico": 5}'):
            with patch.object(QMessageBox, 'warning', lambda *_: result.append(1)):
                self.dock._receive(message)  # Nothing raises and nothing else runs.
        self.assertEqual(result, [1])
        with patch.object(QMessageBox, 'information') as told, patch.object(QDesktopServices, 'openUrl') as opened:
            self.dock._receive(json.dumps({'acao': 'abrir_arquivo', 'caminho': 'C:/Windows/notepad.exe'}))
        told.assert_called_once()
        opened.assert_not_called()

    def test_markdown_shapes(self):
        cases = {
            '# Um\ntexto': '<h2>Um</h2>|<p>texto</p>', 'a **b** *c* `d` ~~e~~': '<p>a <strong>b</strong> <em>c</em> <code>d</code> <s>e</s></p>',
            'coluna ene_01_kwh e _x_': '<p>coluna ene_01_kwh e <em>x</em></p>', '- a\n  - b\n- c': '<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul>',
            '2. a\n3. b': '<ol start="2"><li>a</li><li>b</li></ol>', '```sql\nSELECT 1\n\n-- x\n```': '<pre><code>SELECT 1\n\n-- x</code></pre>',
            '> a\n> b': '<blockquote>a<br>b</blockquote>', '---': '<hr>', '5 * 3 * 2': '<p>5 * 3 * 2</p>', r'\*a\*': '<p>*a*</p>', '1 < 2': '<p>1 &lt; 2</p>',
            '- [x] a': '<ul><li class="task">☑ a</li></ul>',
        }
        found = self.js(f'const casos = {json.dumps(list(cases))}; return casos.map(texto => {{ const caixa = document.createElement("div"); '
                        'Markdown.update(caixa, texto); return [...caixa.children].map(bloco => bloco.innerHTML).join("|"); })')
        for (source, expected), result_ in zip(cases.items(), found):
            with self.subTest(source):
                self.assertEqual(result_, expected)
        untouched = self.js('const caixa = document.createElement("div"); Markdown.update(caixa, "um\\n\\ndois"); const primeiro = caixa.firstChild;'
                            'Markdown.update(caixa, "um\\n\\ndois e mais\\n\\ntrês"); return [caixa.firstChild === primeiro, caixa.children.length]')
        self.assertEqual(untouched, [True, 3])  # What was already read is not drawn again.

    def test_charts_of_every_kind_are_drawn_and_answer_the_keyboard(self):
        base = {'title': 'T', 'x_label': 'x', 'value_label': 'MWh', 'shown': 3, 'total': 3}
        specs = [{**base, 'kind': kind, 'categories': ['a', 'b', 'c'], 'series': [['s', [1, None, -3]], ['t', [4, 5, 6]]]} for kind in ('barras', 'barras_horizontais', 'linhas')]
        specs += [{**base, 'kind': 'dispersao', 'categories': [1, 2, 3], 'series': [['s', [1, 5, 3]]]}, {**base, 'kind': 'histograma', 'categories': [1, 2, 2, 9], 'series': []},
                  {**base, 'kind': 'barras', 'categories': ['só'], 'series': [['s', [0]]]}, {**base, 'kind': 'linhas', 'categories': ['2024'], 'series': [['s', [7]]]}]
        self.js(f'const area = document.createElement("div"); area.id = "prova"; area.style.width = "420px"; document.body.append(area);'
                f'{json.dumps(specs)}.forEach(dados => area.append(Charts.card(dados, () => {{}})))')
        self.see(f"document.querySelectorAll('#prova svg').length === {len(specs)}")
        self.assertFalse(self.js("return document.querySelector('#prova').innerHTML.includes('NaN')"))
        self.js("document.querySelector('#prova .hit').dispatchEvent(new FocusEvent('focus'))")
        self.assertEqual(self.text('.tip-title'), ['a'])

    def test_typed_keys_belong_to_the_panel(self):
        control, override = Qt.KeyboardModifier.ControlModifier, QEvent.Type.ShortcutOverride
        for key, modifiers, own in ((Qt.Key.Key_S, Qt.KeyboardModifier.NoModifier, True), (Qt.Key.Key_C, control, True), (Qt.Key.Key_S, control, False)):
            event = QKeyEvent(override, key.value if hasattr(key, 'value') else key, modifiers)
            event.ignore()
            self.dock.event(event)
            self.assertEqual(event.isAccepted(), own)


class FallbackTests(PageCase):
    def test_plain_panel_takes_over_when_the_page_does_not_open(self):
        plugin = BdgdAneelPlugin(self.interface)
        plugin.initGui()
        self.addCleanup(plugin.unload)
        with patch.object(web_panel, 'WEB', web_panel.WEB.with_name('inexistente')):
            plugin.assistant_action.trigger()
            self.wait(lambda: isinstance(plugin.dock, AssistantDock))
        self.assertTrue(plugin.dock.isVisible() and plugin.assistant_action.isChecked())
        plugin.assistant_action.trigger()
        plugin.assistant_action.trigger()
        self.assertIsInstance(plugin.dock, AssistantDock)  # It does not insist on the page.

    def test_missing_engine_is_not_an_error(self):
        plugin = BdgdAneelPlugin(self.interface)
        plugin.initGui()
        self.addCleanup(plugin.unload)
        with patch.object(web_panel, 'available', return_value=False):
            plugin.assistant_action.trigger()
        self.assertIsInstance(plugin.dock, AssistantDock)
        self.assertEqual(QUrl.fromLocalFile(str(web_panel.WEB / 'index.html')).isLocalFile(), True)


if __name__ == '__main__':
    unittest.main()
