"""Connecting an AI to the chat, and other AI programs to the bases."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from qgis.PyQt.QtCore import Qt, QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QCompleter, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QStackedWidget, QVBoxLayout,
    QWidget,
)

from ..ui_kit import SegmentedControl, StatusLine
from .map_vocabulary import CARTO_KEY_PAGE
from .panel_logic import EFFORTS
from .providers import PROVIDERS, ModelInfo
from .providers.catalog import LOCAL_URL, connected
from .sign_in import USAGE_URL, ChatGPTAccount
from .style import DIALOG_STYLE
from .widgets import copy_text, link_button, small


def open_page(address):
    """Pages chosen by the plugin itself, never by a model."""
    QDesktopServices.openUrl(QUrl(address))


class AssistantDialog(QDialog):
    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.setObjectName('BdgdAssistantDialog')
        self.setStyleSheet(DIALOG_STYLE)
        self.setWindowTitle(title)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(18, 16, 18, 14)
        self.body.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName('title')
        self.body.addWidget(heading)

    def keyPressEvent(self, event):  # noqa: N802 - Qt API
        """Enter belongs to the field in use, not to a button Qt takes as default."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
        else:
            super().keyPressEvent(event)


class ConnectDialog(AssistantDialog):
    """The AI that answers in the chat, and access for external AI programs."""

    def __init__(self, controller, tab=0, parent=None):
        super().__init__('Conectar IA', parent)
        self.controller, self.task, self.key = controller, None, controller.provider_key or 'chatgpt'
        self.resize(700, 560)
        self.tabs = SegmentedControl([('IA do chat', 'Quem responde dentro do QGIS'),
                                      ('Usar em outra IA', 'Consultar as bases a partir do Claude, do Codex e de outros programas'),
                                      ('Mapa base', 'Fundo dos mapas que a IA monta')])
        self.tabs.changed.connect(self._show_tab)
        self.body.addWidget(self.tabs)
        self.pages = QStackedWidget()
        self.body.addWidget(self.pages, 1)
        self.pages.addWidget(self._chat_page())
        self.pages.addWidget(self._external_page())
        self.pages.addWidget(self._basemap_page())
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.button(QDialogButtonBox.StandardButton.Close).setText('Fechar')
        close.rejected.connect(self.reject)
        self.body.addWidget(close)
        self.tabs.setCurrentIndex(tab)
        self._show_tab(tab)
        self.choose(self.key)

    def _show_tab(self, index):
        self.pages.setCurrentIndex(index)

    # ---------------------------------------------------------- AI services
    def _chat_page(self):
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(16)
        names = QVBoxLayout()
        names.setSpacing(6)
        self.choices, group = {}, QButtonGroup(self)
        for key, spec in PROVIDERS.items():
            button = QPushButton(spec.label)
            button.setObjectName('choice')
            button.setCheckable(True)
            button.setMinimumWidth(200)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, value=key: self.choose(value))
            group.addButton(button)
            names.addWidget(button)
            self.choices[key] = button
        names.addStretch(1)
        layout.addLayout(names)
        self.details = QWidget()
        layout.addWidget(self.details, 1)
        QVBoxLayout(self.details).setContentsMargins(0, 0, 0, 0)
        return page

    def choose(self, key):
        """Rebuild the right side for one service."""
        self._cancel()
        self.key, spec = key, PROVIDERS[key]
        for name, button in self.choices.items():
            button.setChecked(name == key)
            mark = '  ✓' if connected(name, self.controller.store) else ''
            button.setText(PROVIDERS[name].label + mark)
        layout = self.details.layout()
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        panel = QWidget()
        form = QVBoxLayout(panel)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(9)
        heading = QLabel(spec.label)
        heading.setObjectName('strong')
        form.addWidget(heading)
        summary = QLabel(spec.summary)
        summary.setWordWrap(True)
        form.addWidget(summary)
        self.status = StatusLine('')
        self.status.hide()
        if connected(key, self.controller.store):
            self._connected_form(form, spec)
        else:
            self._access_form(form, spec)
        form.addWidget(self.status)
        form.addStretch(1)
        form.addWidget(small(f'Suas perguntas, os trechos das bases usados nas respostas e, nos mapas, uma imagem da tela do mapa são enviados a: '
                             f'{spec.destination}. As credenciais ficam protegidas neste computador, fora dos projetos do QGIS.'))
        layout.addWidget(panel)

    def _access_form(self, form, spec):
        self.fields = {}
        if spec.access in ('account', 'login'):
            chatgpt = spec.key == 'chatgpt'
            button = QPushButton('Continuar com ChatGPT' if chatgpt else f'Entrar com {spec.label}')
            button.setObjectName('dark' if chatgpt else 'primaryAction')
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda: self._sign_in())
            form.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            self.button = button
        else:
            if spec.access == 'address':
                self.fields['address'] = QLineEdit(LOCAL_URL)
                form.addWidget(QLabel('Endereço do serviço'))
                form.addWidget(self.fields['address'])
            secret = QLineEdit()
            secret.setEchoMode(QLineEdit.EchoMode.Password)
            secret.setPlaceholderText('Opcional para modelos locais' if spec.access == 'address' else 'Cole a chave aqui')
            self.fields['key'] = secret
            form.addWidget(QLabel('Chave de API'))
            form.addWidget(secret)
            self.button = QPushButton('Conectar')
            self.button.setObjectName('primaryAction')
            self.button.clicked.connect(self._save_key)
            secret.returnPressed.connect(self._save_key)
            form.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft)
        if spec.link:
            form.addWidget(link_button(spec.link_label, lambda: open_page(spec.link)), 0, Qt.AlignmentFlag.AlignLeft)

    def _connected_form(self, form, spec):
        if spec.key == 'chatgpt':
            email = ChatGPTAccount(self.controller.store).email
            form.addWidget(small(f'Conectado{f" como {email}" if email else ""}.'))
        else:
            form.addWidget(small('Conectado.'))
        form.addWidget(QLabel('Modelo'))
        self.models = QComboBox()
        self.models.setEditable(True)
        self.models.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.models.lineEdit().setPlaceholderText('Carregando modelos…')
        self.models.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.models.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        form.addWidget(self.models)
        self.effort_box = QWidget()
        choice = QVBoxLayout(self.effort_box)
        choice.setContentsMargins(0, 0, 0, 0)
        choice.setSpacing(6)
        choice.addWidget(QLabel('Nível de esforço'))
        self.efforts = QComboBox()
        choice.addWidget(self.efforts)
        self.effort_tip = small('')
        choice.addWidget(self.effort_tip)
        self.efforts.currentIndexChanged.connect(lambda *_: self.effort_tip.setText(
            f'{EFFORTS[self.efforts.currentData()][1]} Você também pode mudar no chat, a qualquer momento.' if self.efforts.currentData() else ''))
        self.effort_box.hide()
        form.addWidget(self.effort_box)
        self._infos = {}
        self.models.currentIndexChanged.connect(lambda *_: self._fill_efforts())
        row = QHBoxLayout()
        self.button = QPushButton('Usar esta IA')
        self.button.setObjectName('primaryAction')
        self.button.setEnabled(False)
        self.button.clicked.connect(self._use)
        row.addWidget(self.button)
        if spec.key == 'chatgpt':
            row.addWidget(link_button('Gerenciar uso', lambda: open_page(USAGE_URL)))
            row.addWidget(link_button('Conectar outra conta', lambda: self._sign_in(another=True)))
        elif spec.link:
            row.addWidget(link_button(spec.link_label, lambda: open_page(spec.link)))
        row.addWidget(link_button('Desconectar', self._disconnect))
        row.addStretch(1)
        form.addLayout(row)
        self._load_models()

    def _load_models(self):
        key, current = self.key, self.controller.value(f'modelo/{self.key}')

        def loaded(models):
            if key != self.key:
                return
            self.task = None
            self._infos = {model.id: model for model in models}
            self.models.clear()
            for model in models:
                self.models.addItem(model.label, model.id)
                self.models.setItemData(self.models.count() - 1, model.id, Qt.ItemDataRole.ToolTipRole)
            position = self.models.findData(current) if current else -1
            preselect = position if position >= 0 else 0 if key in ('chatgpt', 'claude', 'openai', 'gemini', 'local') else -1
            self.models.setCurrentIndex(preselect)
            self.models.lineEdit().setPlaceholderText('Escolha ou digite o modelo')
            self.button.setEnabled(True)
            if not models:
                self._tell('O serviço não listou modelos. Digite o nome do modelo.', 'warning')

        def failed(error):
            if key == self.key:
                self.task = None
                self.models.lineEdit().setPlaceholderText('Digite o nome do modelo')
                self.button.setEnabled(True)
                self._tell(str(error), 'danger')

        self.task = self.controller.list_models(key, loaded, failed)

    def _fill_efforts(self):
        """Levels of the model on screen, starting from the user's choice or the model's default."""
        model = self._infos.get(self.models.currentData())
        traits = model.traits if model else {}
        self.efforts.clear()
        for level in traits.get('efforts', ()):
            self.efforts.addItem(EFFORTS[level][0] + (' (padrão do modelo)' if level == traits.get('effort') else ''), level)
        wanted = self.efforts.findData(self.controller.value(f'esforco/{self.key}'))
        self.efforts.setCurrentIndex(wanted if wanted >= 0 else max(0, self.efforts.findData(traits.get('effort'))))
        self.effort_box.setVisible(self.efforts.count() > 0)

    def _use(self):
        text, index = self.models.currentText().strip(), self.models.currentIndex()
        if not text:
            self._tell('Escolha um modelo.', 'warning')
            return
        known = index >= 0 and self.models.itemText(index) == text
        model = self._infos.get(self.models.itemData(index)) if known else None
        self.controller.use_model(self.key, model or ModelInfo(text, text), self.efforts.currentData() if model and self.efforts.count() else None)
        self.accept()

    # -------------------------------------------------------------- actions
    def _tell(self, text, tone='info'):
        self.status.setText(text, tone)
        self.status.show()

    def _cancel(self):
        if self.task is not None:
            self.task.cancellation.cancel()
            self.task = None

    def _sign_in(self, another=False):
        self._cancel()
        key = self.key
        self.button.clicked.disconnect()
        self.button.clicked.connect(lambda: self.choose(key))  # Rebuilds the form and ends the wait.
        self.button.setText('Cancelar')
        self.button.setEnabled(True)
        self._tell('Conclua o login na página que abriu no navegador.', 'running')

        def done(first):
            if self.task is not task:
                return
            self.task = None
            self.controller.changed.emit()
            if first:
                QMessageBox.information(self, 'Você está usando seu plano ChatGPT',
                                        'As perguntas feitas no Assistente BDGD usam o seu plano ChatGPT. Você pode gerenciar o '
                                        'uso nas configurações do ChatGPT.')
            self.choose(key)

        def failed(error):
            if self.task is task:
                self.task = None
                self.choose(key)
                if getattr(error, 'kind', '') != 'cancelled':
                    self._tell(str(error), 'danger')

        task = self.task = self.controller.sign_in(key, done, failed, another)

    def _save_key(self):
        values = {name: field.text().strip() for name, field in self.fields.items()}
        required = 'address' if 'address' in values else 'key'
        if not values[required]:
            self._tell('Preencha o campo para continuar.', 'warning')
            return
        key = self.key
        self.controller.save_credential(key, values)
        self.button.setEnabled(False)
        self._tell('Verificando a conexão…', 'running')

        def loaded(_models):
            if self.key == key:
                self.task = None
                self.controller.changed.emit()
                self.choose(key)

        def failed(error):
            self.controller.store.delete(f'ia_{key}')  # Do not keep a credential that does not work.
            if self.key == key:
                self.task = None
                self.button.setEnabled(True)
                self._tell(str(error), 'danger')

        self.task = self.controller.list_models(key, loaded, failed)

    def _disconnect(self):
        key = self.key

        def done(confirmed):
            if self.key == key:
                self.choose(key)
                if not confirmed:
                    self._tell('A conta foi removida deste computador, mas a OpenAI não confirmou o encerramento da sessão. Para '
                               'encerrá-la, desconecte o complemento nas configurações do ChatGPT.', 'warning')

        self._cancel()
        self.controller.disconnect_ai(key, done)

    def done(self, result):
        self._cancel()
        super().done(result)

    # -------------------------------------------------------------- base map
    def _basemap_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(9)
        text = QLabel('Os mapas da IA usam um fundo claro com os nomes das cidades, que não precisa de cadastro. Se você prefere o CARTO, cole aqui a '
                      'sua chave: desde 2026 ele marca com “API key required” os mapas de quem não tem uma. A chave é gratuita para uso não comercial '
                      'e chega por e-mail.')
        text.setWordWrap(True)
        layout.addWidget(text)
        layout.addWidget(QLabel('Chave do CARTO (opcional)'))
        self.carto = QLineEdit(self.controller.carto_key)
        self.carto.setPlaceholderText('Vazio: fundo claro sem cadastro')
        layout.addWidget(self.carto)
        row = QHBoxLayout()
        save = QPushButton('Salvar')
        save.setObjectName('primaryAction')
        row.addWidget(save)
        row.addWidget(link_button('Pedir uma chave gratuita', lambda: open_page(CARTO_KEY_PAGE)))
        row.addStretch(1)
        layout.addLayout(row)
        self.carto_status = StatusLine('')
        self.carto_status.hide()
        layout.addWidget(self.carto_status)
        layout.addStretch(1)
        layout.addWidget(small('A chave fica protegida neste computador, mas o QGIS a guarda também no endereço da camada, dentro dos projetos que você '
                               'salvar com esse mapa base.'))

        def store():
            key = self.carto.text().strip()
            self.controller.set_carto_key(key)
            self.carto_status.setText('Próximos mapas com o fundo do CARTO.' if key else 'Próximos mapas com o fundo claro sem cadastro.', 'success')
            self.carto_status.show()

        save.clicked.connect(store)
        self.carto.returnPressed.connect(store)
        return page

    # ---------------------------------------------------------- external AI
    def _external_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(9)
        text = QLabel('Se você já usa o Claude, o Codex, o Cursor ou outro programa com MCP, ele pode consultar as suas bases '
                      'com a sua própria conta. O QGIS precisa estar aberto.')
        text.setWordWrap(True)
        layout.addWidget(text)
        self.allow = QCheckBox('Permitir que outras IAs deste computador consultem as bases (MCP)')
        self.allow.setChecked(self.controller.server.running)
        self.allow.toggled.connect(self._toggle_server)
        layout.addWidget(self.allow)
        self.server_status = StatusLine('')
        layout.addWidget(self.server_status)
        row = QHBoxLayout()
        row.addWidget(QLabel('Programa'))
        self.clients = QComboBox()
        for name, how, content in client_settings():
            self.clients.addItem(name, (how, content))
        self.clients.currentIndexChanged.connect(self._show_client)
        row.addWidget(self.clients, 1)
        layout.addLayout(row)
        self.how = small('')
        layout.addWidget(self.how)
        self.code = QPlainTextEdit()
        self.code.setObjectName('code')
        self.code.setReadOnly(True)
        layout.addWidget(self.code, 1)
        row = QHBoxLayout()
        copy = QPushButton('Copiar')
        copy.clicked.connect(lambda: copy_text(self.code.toPlainText()))
        row.addWidget(copy)
        row.addWidget(link_button('Revogar acessos concedidos', self._renew))
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(small('Como o chat, as outras IAs podem consultar todas as bases e montar mapas no QGIS. Não alteram os dados nem acessam '
                               'outros arquivos.'))
        self._show_client()
        self._show_server()
        return page

    def _toggle_server(self, enabled):
        try:
            self.controller.set_mcp(enabled)
        except OSError:
            self.allow.blockSignals(True)
            self.allow.setChecked(False)
            self.allow.blockSignals(False)
        self._show_server()
        self._show_client()

    def _show_server(self):
        running = self.controller.server.running
        self.server_status.setText(f'Ativa em {self.controller.server.url}' if running else 'Desativada. Nenhum programa consegue '
                                   'consultar as bases.', 'success' if running else 'info')

    def _show_client(self, *_):
        how, content = self.clients.currentData()
        if callable(content):
            content = content(self.controller.server)
        self.how.setText(how)
        self.code.setPlainText(content)

    def _renew(self):
        if QMessageBox.question(self, 'Revogar acessos', 'Programas configurados com endereço e chave deixarão de funcionar até '
                                'receberem a nova chave. Os configurados com o comando do complemento continuam funcionando. '
                                'Continuar?') == QMessageBox.StandardButton.Yes:
            self.controller.server.renew_token()
            self._show_server()
            self._show_client()


def python_program():
    """Interpreter shipped with QGIS, able to run the bridge by itself."""
    prefix = Path(sys.base_prefix)
    candidates = [prefix / 'python.exe'] if os.name == 'nt' else [
        prefix / 'bin' / 'python3', Path(sys.executable).parent / 'bin' / 'python3']
    if Path(sys.executable).name.lower().startswith('python'):
        candidates.append(Path(sys.executable))
    found = next((path for path in candidates if path.is_file()), None)
    return os.path.realpath(found) if found else 'python3'


def client_settings():
    """``(name, instructions, text to copy)`` for the usual MCP clients."""
    program, script = python_program(), str(Path(__file__).resolve().with_name('mcp_stdio.py'))
    entry = {'command': program, 'args': [script]}
    command = f'explorador-bdgd -- "{program}" "{script}"'

    def http(server):
        if not server.running:
            return 'Ative a conexão acima para ver o endereço e a chave.'
        return f'Endereço: {server.url}\nCabeçalho: Authorization: Bearer {server.token}'

    return (
        ('Claude Code', 'Execute este comando no terminal:', f'claude mcp add --scope user {command}'),
        ('Claude Desktop', 'Em Configurações → Desenvolvedor → Editar configuração, inclua no arquivo e reinicie o programa:',
         json.dumps({'mcpServers': {'explorador-bdgd': entry}}, indent=2, ensure_ascii=False)),
        ('Codex', 'Execute este comando no terminal:', f'codex mcp add {command}'),
        ('Cursor e outros com “mcpServers”', 'Inclua no arquivo de configuração MCP do programa:',
         json.dumps({'mcpServers': {'explorador-bdgd': entry}}, indent=2, ensure_ascii=False)),
        ('VS Code', 'No comando “MCP: Open User Configuration”, inclua:',
         json.dumps({'servers': {'explorador-bdgd': {'type': 'stdio', **entry}}}, indent=2, ensure_ascii=False)),
        ('Outro, por endereço HTTP', 'Para programas que aceitam Streamable HTTP. Trate a chave como uma senha:', http),
    )
