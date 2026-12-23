import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QSettings, Qt
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QLabel, QMessageBox, QPushButton, QToolButton

from bdgd_aneel_manager.assistant import http_client
from bdgd_aneel_manager.assistant.controller import AssistantController
from bdgd_aneel_manager.assistant.dialogs import ConnectDialog, client_settings
from bdgd_aneel_manager.assistant.history import History
from bdgd_aneel_manager.assistant.local_base import BaseError, discover_bases
from bdgd_aneel_manager.assistant.panel import AssistantDock
from bdgd_aneel_manager.assistant.providers import ModelInfo
from bdgd_aneel_manager.assistant.sign_in import ChatGPTAccount
from bdgd_aneel_manager.assistant.widgets import ChartView, ResultView
from bdgd_aneel_manager.storage import STORAGE_SETTING
from bdgd_aneel_manager.tests.bdgd_fixture import make_base, prepared_storage
from bdgd_aneel_manager.tests.fake_ai import CLAUDE_MODELS, FakeService, chat_answer
from bdgd_aneel_manager.tests.qgis_case import Interface, QgisCase
from bdgd_aneel_manager.ui_kit import CollapsibleSection

CLASSES = {'sql': 'SELECT CLAS_SUB AS classe, count(DISTINCT COD_ID) AS unidades FROM teste_rj_2024.UCBT GROUP BY 1 ORDER BY 2 DESC',
           'objetivo': 'Unidades por classe'}
CHART = {'resultado': 'R1', 'tipo': 'barras_horizontais', 'eixo_x': 'classe', 'valores': ['unidades'], 'titulo': 'Unidades por classe'}
TOP = {'sql': 'SELECT UNI_TR_MT AS COD_ID, count(*) AS n FROM teste_rj_2024.UCBT GROUP BY 1', 'objetivo': 'Consumidores por transformador'}
LAYER = {'nome': 'Transformadores', 'resultado': 'R2', 'localizar_por': {'tabela': 'UNTRMT'}, 'estilo': {'tamanho_por': {'campo': 'n'}}}


def texts(widget, kind=QLabel):
    """Texts of the widgets of one kind that the user can see."""
    return [item.text() for item in widget.findChildren(kind) if item.isVisibleTo(widget)]


class PanelCase(QgisCase):
    storage = None

    def setUp(self):
        super().setUp()
        quick = patch.object(http_client, 'RETRY_DELAYS', (0.01, 0.01))
        quick.start()
        self.addCleanup(quick.stop)
        QSettings().setValue(STORAGE_SETTING, str(self.storage or prepared_storage()))
        self.interface = Interface()
        self.addCleanup(self.interface.close)
        self.controller = AssistantController(self.interface, 'teste', self.folder)
        self.addCleanup(self.controller.shutdown)
        self.downloads = []
        self.dock = AssistantDock(self.controller, lambda: self.downloads.append(1), self.interface.window)
        self.interface.window.show()

    def service(self, *script):
        service = FakeService(script)
        self.addCleanup(service.close)
        return service

    def start(self, *script):
        """Leave the panel ready for questions, answered by ``script``."""
        service = self.service(*script)
        self.controller.refresh_bases()
        self.wait(lambda: self.controller.workspace.engine is not None)
        self.controller.save_credential('local', {'address': service.url, 'key': ''})
        self.controller.use_model('local', ModelInfo('modelo', 'Modelo de teste'))
        self.settle()
        return service

    def ask(self, question):
        self.dock.ask(question)
        self.wait(lambda: self.dock.task is None)


class ConversationTests(PanelCase):
    def test_first_steps_end_in_questions_the_base_can_answer(self):
        self.assertIn('1. Baixe uma base', texts(self.dock))
        self.assertIn('2. Conecte sua IA', texts(self.dock))
        self.assertEqual(self.dock.bases_button.text(), 'Baixar base')
        self.dock.ask('Quantas unidades existem?')
        self.dock.bases_button.click()
        self.assertEqual(len(self.downloads), 2)  # Both lead to the catalog.
        self.start()
        self.assertNotIn('1. Baixe uma base', texts(self.dock))
        self.assertIn('Como a TESTE RJ mudou de 2023 a 2024?', texts(self.dock))
        self.assertEqual((self.dock.bases_button.text(), self.dock.ai_button.text()), ('2 bases', 'Modelo de teste'))

    def test_answer_brings_its_evidence_and_is_kept(self):
        service = self.start(
            chat_answer('', [('a', 'consultar', CLASSES)]), chat_answer('', [('b', 'criar_grafico', CHART)]),
            chat_answer('', [('c', 'consultar', TOP)]), chat_answer('', [('d', 'desenhar_camada', LAYER)]),
            chat_answer('São **240** unidades.'))
        self.addCleanup(QgsProject.instance().clear)
        self.ask('Quantas unidades existem?')
        self.assertIn('Unidades por classe', json_text(service.requests[1]))
        for _ in range(2):  # As answered, then as reopened from the history.
            page = self.dock.scroll.widget()
            self.assertIn('Quantas unidades existem?', texts(page))
            self.assertIn('Fontes: TESTE RJ 2024 · UCBT (ANEEL)', texts(page))
            self.assertTrue(self.controller.conversation.exchanges[0].mapped)
            self.assertEqual(len(page.findChildren(ChartView)), 1)
            evidence = next(item for item in page.findChildren(CollapsibleSection) if item.button.text() == 'Dados e SQL (2)')
            self.assertEqual(page.findChildren(ResultView), [])  # Built only when opened.
            evidence.set_expanded(True)
            self.assertEqual([view.stored.data.sql for view in page.findChildren(ResultView)], [CLASSES['sql'], TOP['sql']])
            identifier, title, bases = self.controller.history.recent()[0]
            self.assertEqual((title, bases), ('Quantas unidades existem?', ['TESTE_RJ_2023', 'TESTE_RJ_2024']))
            self.controller.new_conversation()
            self.wait(lambda: 'Quantas unidades existem?' not in texts(page))
            self.controller.open_conversation(identifier)
            self.wait(lambda: page.findChildren(ChartView))

    def test_new_layer_can_be_found_until_it_is_removed(self):
        self.start(chat_answer('', [('a', 'consultar', TOP)]),
                   chat_answer('', [('b', 'desenhar_camada', {**LAYER, 'resultado': 'R1'})]), chat_answer('Pronto.'))
        self.addCleanup(QgsProject.instance().clear)
        self.ask('Mostre os transformadores.')
        button = next(item for item in self.dock.findChildren(QToolButton) if item.text() == 'Ver no mapa')
        with patch.object(QMessageBox, 'information') as told:
            button.click()
            told.assert_not_called()
            QgsProject.instance().clear()
            button.click()
            told.assert_called_once()

    def test_failed_question_is_replaced_by_the_new_attempt(self):
        self.start((400, {'error': {'message': 'x', 'code': 'x'}}), chat_answer('Agora sim.'))
        self.ask('Pergunta única')
        retry = next(item for item in self.dock.findChildren(QPushButton) if item.text() == 'Tentar novamente')
        retry.click()
        self.wait(lambda: self.dock.task is None)
        self.assertEqual(texts(self.dock).count('Pergunta única'), 1)
        self.assertEqual([item.answer for item in self.controller.conversation.exchanges], ['Agora sim.'])

    def test_stop_ends_the_wait(self):
        service = self.start(['WAIT'], chat_answer('Outra resposta.'))
        self.dock.ask('Pergunta demorada')
        self.wait(lambda: service.requests)
        self.assertEqual(self.dock.composer.send.text(), 'Parar')
        self.dock.composer.send.click()
        self.wait(lambda: self.dock.task is None, 5)
        self.assertIn('Interrompido.', texts(self.dock))
        self.ask('Outra pergunta')
        self.assertEqual(len(self.controller.conversation.exchanges), 1)

    def test_conversations_are_deleted_only_after_confirmation(self):
        self.start(chat_answer('Oi.'))
        self.ask('Primeira')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No):
            self.dock._delete_conversation()
        self.assertEqual(len(self.controller.history.recent()), 1)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            self.dock._delete_conversation()
        self.assertEqual((self.controller.history.recent(), self.controller.conversation.exchanges), ([], []))
        with self.assertRaises(ValueError):
            History(self.folder).load('../../segredo')


def json_text(request):
    return str(request['body'])


class BaseTests(PanelCase):
    def setUp(self):
        self.storage = Path(tempfile.mkdtemp(prefix='bdgd-bases-'))
        self.addCleanup(shutil.rmtree, self.storage, True)
        make_base(self.storage)
        super().setUp()

    def prepare(self):
        self.controller.prepare_local(['TESTE_RJ_2024'])
        self.wait(lambda: self.controller.preparation is None and discover_bases(self.storage)[0].ready)

    def test_new_version_of_a_base_in_use_is_prepared_again(self):
        self.prepare()
        engine = self.controller.workspace.engine
        self.assertEqual(engine.query('SELECT count(*) FROM UCBT').rows[0][0], 240)
        shutil.rmtree(self.storage / 'TESTE_RJ_2024' / 'current')
        make_base(self.storage, customers=48)
        self.assertEqual(engine.query('SELECT count(*) FROM UCBT').rows[0][0], 48)  # Even before the plugin notices.
        self.controller.refresh_bases()
        self.wait(lambda: self.controller.preparation is None)
        self.assertIsNot(self.controller.workspace.engine, engine)
        self.assertEqual(self.controller.workspace.engine.query('SELECT count(*) FROM UCBT').rows[0][0], 48)

    def test_cancelled_preparation_leaves_nothing_behind(self):
        failures = []
        self.controller.preparationFailed.connect(failures.append)
        with patch.object(QMessageBox, 'warning') as warning:
            self.controller.prepare_local(['TESTE_RJ_2024'])
            self.wait(lambda: self.controller.workspace.engine is not None and self.dock.preparation.isVisibleTo(self.dock))
            self.dock._cancel_preparation()
            self.wait(lambda: self.controller.preparation is None)
        warning.assert_not_called()
        self.assertEqual([type(item).__name__ for item in failures], ['Cancelled'])
        self.assertEqual(list((self.storage / 'TESTE_RJ_2024' / 'consulta').glob('*')), [])

    def test_reading_the_same_bases_again_changes_nothing(self):
        self.prepare()
        engine, revision = self.controller.workspace.engine, self.controller.workspace.revision
        self.controller.refresh_bases()
        self.wait(lambda: self.controller.preparation is None)
        self.assertEqual((self.controller.workspace.engine, self.controller.workspace.revision), (engine, revision))

    def test_database_out_of_reach_leaves_the_files_available(self):
        def down(_task):
            raise BaseError('Banco desligado.')

        with patch.object(self.controller, '_database', return_value=down):
            self.controller.refresh_bases()
            self.wait(lambda: self.controller.workspace.engine is not None)
        self.assertEqual(list(self.controller.workspace.engine.bases), ['teste_rj_2024'])
        self.assertIn('PostgreSQL indisponível: Banco desligado.', self.dock.bases_button.toolTip())

    def test_bases_and_external_access_return_with_qgis(self):
        self.prepare()
        self.controller.set_mcp(True)
        port = self.controller.server.port
        self.controller.shutdown()
        self.assertFalse(self.controller.server.running)
        again = AssistantController(self.interface, 'teste', self.folder)
        self.addCleanup(again.shutdown)
        again.resume()
        self.wait(lambda: again.workspace.engine is not None)
        self.assertEqual((again.server.running, again.server.port), (True, port))
        second = AssistantController(self.interface, 'teste', self.folder)  # Another QGIS window.
        self.addCleanup(second.shutdown)
        second.resume()
        self.assertNotIn(second.server.port, (None, port))
        self.assertEqual(int(second.value('mcp_porta')), port)


class ConnectTests(PanelCase):
    def dialog(self, key):
        dialog = ConnectDialog(self.controller, 0)
        self.addCleanup(dialog.deleteLater)
        dialog.choose(key)
        return dialog

    def test_only_a_working_key_is_kept(self):
        service = self.service((401, {'type': 'error', 'error': {'type': 'authentication_error', 'message': 'x'}}),
                               CLAUDE_MODELS, CLAUDE_MODELS)
        with patch('bdgd_aneel_manager.assistant.providers.anthropic.API', service.url):
            dialog = self.dialog('claude')
            dialog.fields['key'].setText('errada')
            dialog._save_key()
            self.wait(lambda: dialog.task is None)
            self.assertIsNone(self.controller.store.get('ia_claude'))
            self.assertEqual(dialog.status.level, 'danger')
            dialog.fields['key'].setText('certa')
            dialog.show()
            QTest.keyClick(dialog.fields['key'], Qt.Key.Key_Return)
            self.assertEqual(dialog.key, 'claude')  # Enter connects; it does not press another button.
            self.wait(lambda: self.controller.store.get('ia_claude') and dialog.task is None and dialog.button.isEnabled())
            self.assertEqual(dialog.models.currentText(), 'Claude Opus 5.6')
            dialog._use()
        self.assertEqual((self.controller.provider_key, self.controller.model), ('claude', 'claude-opus-5-6'))
        self.assertNotIn(b'certa', b''.join(path.read_bytes() for path in self.folder.rglob('*') if path.is_file()))

    def test_effort_is_chosen_with_the_model_and_changed_in_the_chat(self):
        self.controller.save_credential('claude', {'key': 'k'})
        service = self.service(CLAUDE_MODELS, CLAUDE_MODELS)
        with patch('bdgd_aneel_manager.assistant.providers.anthropic.API', service.url):
            dialog = self.dialog('claude')
            self.wait(lambda: dialog.task is None and dialog.button.isEnabled())
            self.assertEqual([dialog.efforts.itemText(i) for i in range(dialog.efforts.count())], ['Baixo', 'Médio (padrão do modelo)', 'Alto', 'Máximo'])
            self.assertEqual(dialog.efforts.currentData(), 'medium')
            dialog.models.setCurrentIndex(1)  # Claude Haiku 4.5 has no levels.
            self.assertFalse(dialog.effort_box.isVisibleTo(dialog))
            dialog.models.setCurrentIndex(0)
            dialog.efforts.setCurrentIndex(2)
            dialog._use()
            self.assertEqual((self.controller.effort, self.controller.efforts), ('high', ['low', 'medium', 'high', 'max']))
            composer = self.dock.composer
            self.assertEqual((composer.effort.text(), composer.effort.isVisibleTo(self.dock)), ('Esforço: Alto ▾', True))
            composer.effort.menu().actions()[0].trigger()
            self.assertEqual((self.controller.effort, composer.effort.text()), ('low', 'Esforço: Baixo ▾'))
            again = self.dialog('claude')
            self.wait(lambda: again.task is None and again.button.isEnabled())
            self.assertEqual(again.efforts.currentData(), 'low')  # Both places show the same choice.
        self.controller.use_model('claude', ModelInfo('sem-niveis', 'Outro'))
        self.assertEqual((self.controller.effort, composer.effort.isVisibleTo(self.dock)), ('', False))

    def test_levels_of_a_model_chosen_in_an_earlier_version_are_fetched_once(self):
        self.controller.save_credential('claude', {'key': 'k'})
        for name, value in (('ia', 'claude'), ('modelo/claude', 'claude-opus-5-6'), ('modelo_nome/claude', 'Opus')):
            self.controller.set_value(name, value)
        service = self.service(CLAUDE_MODELS)
        with patch('bdgd_aneel_manager.assistant.providers.anthropic.API', service.url):
            self.controller._complete_model()
            self.wait(lambda: self.controller.efforts)
            self.controller._complete_model()
            self.settle()
        self.assertEqual((len(service.requests), self.controller.traits['vision']), (1, True))

    def test_key_for_the_base_map_is_optional_and_protected(self):
        dialog = self.dialog('chatgpt')
        dialog.carto.setText('chave-carto')
        dialog.carto.returnPressed.emit()
        self.assertEqual((self.controller.carto_key, self.controller.map.carto_key()), ('chave-carto', 'chave-carto'))
        self.assertNotIn(b'chave-carto', b''.join(path.read_bytes() for path in self.folder.rglob('*') if path.is_file()))
        dialog.carto.clear()
        dialog.carto.returnPressed.emit()
        self.assertEqual(self.controller.carto_key, '')

    def test_waiting_for_the_browser_can_be_cancelled(self):
        self.controller.store.set(ChatGPTAccount.RECORD, {'client_id': 'c', 'subject': 's', 'email': 'pessoa@exemplo.com',
                                                 'access_token': 'a', 'refresh_token': 'r', 'expires_at': 9e12})
        waiting, cancelled = threading.Event(), threading.Event()

        def sign_in(_account, _browser, cancellation, _another):
            waiting.set()
            while not cancellation():
                threading.Event().wait(0.01)
            cancelled.set()
            raise http_client.ApiError('cancelled', 'Login cancelado.')

        with patch('bdgd_aneel_manager.assistant.controller.ChatGPTAccount.sign_in', sign_in), \
                patch.object(self.controller, 'list_models', return_value=None):
            dialog = self.dialog('chatgpt')
            next(item for item in dialog.findChildren(QToolButton) if item.text() == 'Conectar outra conta').click()
            self.wait(waiting.is_set)
            self.assertEqual(dialog.button.text(), 'Cancelar')
            dialog.button.click()
            self.wait(cancelled.is_set)
        self.assertEqual(dialog.button.text(), 'Usar esta IA')
        self.assertIsNotNone(self.controller.store.get(ChatGPTAccount.RECORD))

    def test_settings_for_other_programs_start_the_bridge(self):
        commands = {name: content for name, _how, content in client_settings()}
        self.assertIn('claude mcp add --scope user explorador-bdgd -- ', commands['Claude Code'])
        for name in ('Claude Desktop', 'VS Code'):
            self.assertIn('mcp_stdio.py', commands[name])
        address = commands['Outro, por endereço HTTP']
        self.assertIn('Ative a conexão', address(self.controller.server))
        self.controller.set_mcp(True)
        self.assertIn(self.controller.server.url, address(self.controller.server))


if __name__ == '__main__':
    unittest.main()
