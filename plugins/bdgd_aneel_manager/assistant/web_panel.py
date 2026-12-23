"""The conversation panel drawn by the browser engine that comes with QGIS (Qt WebEngine).

QGIS stays responsive while an answer arrives because the page is laid out in
another process.  The page is part of the plugin: it loads nothing from the
internet, and Python only accepts from it the actions listed in ``ACTIONS``.
Where the engine is missing, ``panel.AssistantDock`` is used instead.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict
from pathlib import Path

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QCoreApplication, QEvent, QFile, QIODevice, QObject, Qt, QTime, QTimer, QUrl, pyqtSignal, pyqtSlot
from qgis.PyQt.QtGui import QDesktopServices, QKeySequence
from qgis.PyQt.QtWidgets import QDockWidget, QMenu, QMessageBox

from .dialogs import ConnectDialog, open_page
from .local_base import BaseError, Cancelled
from .panel_logic import (
    DISCLAIMER, EFFORTS, MODES, answer_text, count, describe_call, failure, finished_step, groups_of, seconds, sources_text, suggestions,
    warnings_of,
)
from .providers import PROVIDERS
from .sign_in import USAGE_URL
from .widgets import copy_text, display, export_table, open_address, save_chart, show_table

WEB = Path(__file__).with_name('web')
PREVIEW_ROWS = 40
START_SECONDS = 15


def _repair_path():
    """Chromium hands its protected processes the variable written ``Path``, exactly.

    When QGIS was started from a shell that writes ``PATH``, those processes do
    not find the libraries in QGIS's ``bin`` folder and the page never opens.
    Windows itself does not tell the two spellings apart.
    """
    if os.name != 'nt':
        return
    import ctypes
    kernel = ctypes.WinDLL('kernel32')
    kernel.GetEnvironmentStringsW.restype = ctypes.c_void_p
    kernel.FreeEnvironmentStringsW.argtypes = [ctypes.c_void_p]
    start = place = kernel.GetEnvironmentStringsW()
    names = set()
    while True:
        entry = ctypes.wstring_at(place)
        if not entry:
            break
        names.add(entry.split('=', 1)[0])
        place += 2 * (len(entry) + 1)
    kernel.FreeEnvironmentStringsW(start)
    if 'Path' not in names and 'PATH' in os.environ:
        kernel.SetEnvironmentVariableW('PATH', None)
        kernel.SetEnvironmentVariableW('Path', os.environ['PATH'])


def available():
    """Whether this QGIS has the engine and prepared Qt for it."""
    shared = getattr(Qt, 'ApplicationAttribute', Qt).AA_ShareOpenGLContexts
    if not QCoreApplication.testAttribute(shared):
        return False
    try:
        from qgis.PyQt import QtWebChannel, QtWebEngineCore, QtWebEngineWidgets  # noqa: F401
    except ImportError:
        return False
    return True


class Bridge(QObject):
    """The only object the page can reach."""
    evento = pyqtSignal(str)

    def __init__(self, receive, parent):
        super().__init__(parent)
        self._receive = receive

    @pyqtSlot(str)
    def acao(self, text):
        self._receive(text)


def _engine():
    """Classes of the engine, whose modules changed between Qt 5 and Qt 6."""
    from qgis.PyQt import QtWebEngineCore, QtWebEngineWidgets
    return {name: getattr(QtWebEngineCore, name, None) or getattr(QtWebEngineWidgets, name)
            for name in ('QWebEnginePage', 'QWebEngineProfile', 'QWebEngineScript', 'QWebEngineSettings', 'QWebEngineUrlRequestInterceptor',
                         'QWebEngineView') if hasattr(QtWebEngineCore, name) or hasattr(QtWebEngineWidgets, name)}


class WebAssistantDock(QDockWidget):
    unavailable = pyqtSignal()  # The page did not open or stopped: use the plain panel.

    def __init__(self, controller, open_downloads, parent=None):
        super().__init__('Assistente BDGD', parent)
        self.setObjectName('BdgdAssistantDock')  # Lets QGIS restore the panel's place.
        self.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.controller, self.open_downloads = controller, open_downloads
        self.task, self.loaded, self._question = None, False, ''
        self._steps, self._charts, self._files, self._text, self._models = {}, [], [], '', {}
        self._external = ''
        self.bridge = Bridge(self._receive, self)
        self._build()
        self._typing = QTimer(self, singleShot=True, interval=45)  # Pieces of text travel together.
        self._typing.timeout.connect(self._send_text)
        self._mapping = QTimer(self, singleShot=True, interval=60)
        self._mapping.timeout.connect(self._send_map)
        QTimer.singleShot(START_SECONDS * 1000, lambda: None if self.loaded else self._give_up())
        controller.changed.connect(self.refresh)
        controller.conversationReplaced.connect(self.show_conversation)
        controller.preparing.connect(self._preparing)
        controller.prepared.connect(lambda: self._send('preparo', texto=None))
        controller.preparationFailed.connect(self._preparation_failed)
        controller.externalCall.connect(self._external_call)
        controller.map.changed.connect(lambda: self._mapping.start())

    # ------------------------------------------------------------------ page
    def _build(self):
        _repair_path()
        from qgis.PyQt.QtWebChannel import QWebChannel
        kit = _engine()

        class Guard(kit['QWebEngineUrlRequestInterceptor']):
            """Nothing but the plugin's own files is ever requested."""

            def interceptRequest(self, info):  # noqa: N802 - Qt API
                address = info.requestUrl()
                own = address.isLocalFile() and WEB in Path(address.toLocalFile()).resolve().parents
                if not own and address.scheme() not in ('data', 'qrc'):
                    info.block(True)

        class Page(kit['QWebEnginePage']):
            def acceptNavigationRequest(self, address, _kind, _main):  # noqa: N802 - Qt API
                return address.isLocalFile() and Path(address.toLocalFile()).resolve() == WEB / 'index.html'

            def javaScriptConsoleMessage(self, level, message, line, source):  # noqa: N802 - Qt API
                from .controller import log
                if getattr(level, 'value', level) == 2:
                    log(f'Painel do assistente: {message} ({Path(source).name}:{line})')

        self.view = kit['QWebEngineView'](self)
        self._profile = kit['QWebEngineProfile'](self)  # Without a name: nothing is kept on disk.
        self._guard = Guard(self)
        self._profile.setUrlRequestInterceptor(self._guard)
        self._page = Page(self._profile, self.view)
        options, choice = self._page.settings(), getattr(kit['QWebEngineSettings'], 'WebAttribute', kit['QWebEngineSettings'])
        options.setAttribute(choice.LocalContentCanAccessRemoteUrls, False)
        options.setAttribute(choice.LocalStorageEnabled, False)
        self.channel = QWebChannel(self._page)
        self.channel.registerObject('ponte', self.bridge)
        self._page.setWebChannel(self.channel)
        library = QFile(':/qtwebchannel/qwebchannel.js')
        library.open(getattr(QIODevice, 'OpenModeFlag', QIODevice).ReadOnly)
        script, moment = kit['QWebEngineScript'](), getattr(kit['QWebEngineScript'], 'InjectionPoint', kit['QWebEngineScript'])
        script.setSourceCode(bytes(library.readAll()).decode('utf-8'))
        script.setInjectionPoint(moment.DocumentCreation)
        script.setWorldId(getattr(kit['QWebEngineScript'], 'ScriptWorldId', kit['QWebEngineScript']).MainWorld.value
                          if hasattr(getattr(kit['QWebEngineScript'], 'ScriptWorldId', kit['QWebEngineScript']).MainWorld, 'value') else 0)
        self._page.scripts().insert(script)
        self._page.renderProcessTerminated.connect(lambda status, _code: self._give_up() if getattr(status, 'value', status) else None)
        self._page.loadFinished.connect(lambda done: None if done else self._give_up())
        self.view.setPage(self._page)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._context_menu)
        self._web_action = getattr(kit['QWebEnginePage'], 'WebAction', kit['QWebEnginePage'])
        self.view.setMinimumWidth(320)
        self.setWidget(self.view)
        self.view.setUrl(QUrl.fromLocalFile(str(WEB / 'index.html')))

    def _give_up(self):
        if self.unavailable is not None and not getattr(self, '_gone', False):
            self._gone = True
            self.unavailable.emit()

    def release(self):
        """Close the page before its profile, as the engine requires."""
        self._gone = True
        self.bridge.blockSignals(True)
        self.view.setPage(None) if hasattr(self.view, 'setPage') else None
        self._page.deleteLater()

    def event(self, event):
        """Keys typed in the panel are the panel's, even when QGIS has a shortcut for them."""
        if event.type() == QEvent.Type.ShortcutOverride:
            plain = not event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier)
            keys = getattr(QKeySequence, 'StandardKey', QKeySequence)
            if plain or any(event.matches(key) for key in (keys.Copy, keys.Cut, keys.Paste, keys.SelectAll, keys.Undo, keys.Redo)):
                event.accept()
                return True
        return super().event(event)

    def _context_menu(self, place):
        menu, action = QMenu(self), self._web_action
        for text, kind in (('Copiar', action.Copy), ('Recortar', action.Cut), ('Colar', action.Paste), ('Selecionar tudo', action.SelectAll)):
            if self._page.action(kind).isEnabled():
                menu.addAction(text).triggered.connect(lambda _=False, chosen=kind: self._page.triggerAction(chosen))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.view.mapToGlobal(place))

    def _send(self, kind, **data):
        if self.loaded:
            self.bridge.evento.emit(json.dumps({'tipo': kind, **data}, ensure_ascii=False, default=str))

    def _receive(self, text):
        try:
            message = json.loads(text)
        except ValueError:
            return
        action = ACTIONS.get(message.pop('acao', '')) if isinstance(message, dict) else None
        if action is not None:
            action(self, message)

    def _ready(self, _message):
        self.loaded = True
        self.refresh()
        self.show_conversation()
        self._send_map()

    # ----------------------------------------------------------------- state
    @property
    def ready(self):
        return self.controller.workspace.engine is not None and bool(self.controller.provider_key and self.controller.model)

    def refresh(self):
        controller, engine = self.controller, self.controller.workspace.engine
        groups, wrong, key, label = groups_of(engine), warnings_of(engine), controller.provider_key, controller.model_label
        if controller.database_problem:
            wrong = [*wrong, f'PostgreSQL indisponível: {controller.database_problem}']
        total = len(engine.bases) if engine else 0
        names = [f'{name} {years[0]}' for name, years, _ in groups]
        connected, steps = bool(key and label), []
        if engine is None:
            steps.append({'titulo': '1. Baixe uma base', 'texto': 'No catálogo da ANEEL, escolha a distribuidora e o ano. Tudo o que você baixar ou importar '
                          'fica disponível aqui.', 'botao': 'Abrir catálogo de bases', 'acao': 'bases'})
        if not connected:
            steps.append({'titulo': ('2. ' if engine is None else '') + 'Conecte sua IA', 'texto': 'Use sua conta do ChatGPT ou do OpenRouter, uma chave do '
                          'Claude, do Gemini ou da OpenAI, ou um modelo no seu computador.', 'botao': 'Conectar IA', 'acao': 'conectar'})
        if wrong:
            steps.append({'titulo': 'Período diferente do publicado', 'texto': '; '.join(wrong) + '. A IA foi avisada.', 'botao': '', 'acao': ''})
        self._send('estado', bases={
            'texto': names[0] if total == 1 else f'{total} bases' if total else 'Baixar base', 'pendente': not total,
            'dica': 'Bases que a IA consulta' if total else 'Abrir o catálogo da ANEEL', 'avisos': wrong,
            'grupos': [{'nome': name, 'anos': years, 'fonte': source} for name, years, source in groups],
        }, ia={'texto': label if connected else 'Conectar IA', 'pendente': not connected, 'servico': PROVIDERS[key].label if key else '',
               'dica': f'{PROVIDERS[key].label}: trocar o modelo' if connected else 'Conecte a IA que vai responder'},
            modos=[{'id': identifier, 'nome': name, 'dica': tip} for identifier, name, tip in MODES], modo=self.mode,
            esforcos=[{'id': level, 'nome': EFFORTS[level][0], 'dica': EFFORTS[level][1]} for level in controller.efforts],
            esforco=controller.effort or controller.traits.get('effort', ''), esforco_padrao=controller.traits.get('effort', ''),
            pronto=self.ready, trabalhando=self.task is not None, plano=key == 'chatgpt', aviso=self._external + DISCLAIMER, passos=steps,
            sugestoes=[{'texto': text, 'mapa': is_map} for text, is_map in suggestions(engine)] if self.ready else [])

    @property
    def mode(self):
        saved = self.controller.value('modo', 'direta')
        return saved if saved in [identifier for identifier, *_ in MODES] else 'direta'

    def _preparing(self, message, percent):
        self._send('preparo', texto=message if percent < 100 else None, percentual=percent)

    def _preparation_failed(self, error):
        self._send('preparo', texto=None)
        if not isinstance(error, Cancelled):
            QMessageBox.warning(self.window(), 'Assistente BDGD', str(error))

    def _external_call(self, _name, _failed):
        self._external = f'Outra IA usou as bases às {QTime.currentTime().toString("HH:mm")}. '
        self.refresh()

    def _send_map(self):
        self._send('mapa', mapa=self.controller.map.summary())

    # ---------------------------------------------------------- conversation
    def show_conversation(self):
        self._send('conversa', trocas=[self._exchange(item, number) for number, item in enumerate(self.controller.conversation.exchanges)])

    @staticmethod
    def _exchange(exchange, number):
        return {
            'numero': number, 'pergunta': exchange.question, 'resposta': exchange.answer, 'graficos': [asdict(chart) for chart in exchange.charts],
            'mapa': exchange.mapped, 'arquivos': [_file(item) for item in exchange.files], 'fontes': sources_text(exchange.sources),
            'resultados': [_result(stored) for stored in exchange.results],
        }

    def ask(self, text):
        if self.task is not None or not text.strip():
            return
        if not self.ready:
            self.open_downloads() if self.controller.workspace.engine is None else self.connect_ai()
            return
        self._question, self._steps, self._charts, self._files, self._text, self._started = text, {}, [], [], '', time.monotonic()
        self._send('pergunta', texto=text)
        self.task = self.controller.ask(text, self.mode, self._reported, self._answered, self._failed)
        self.refresh()

    def stop(self):
        if self.task is not None:
            self.task.cancellation.cancel()
            engine = self.controller.workspace.engine
            if engine is not None:
                engine.interrupt()

    def _reported(self, kind, value):
        if self.task is None:
            return
        if kind == 'text':
            self._text += value
            if not self._typing.isActive():
                self._typing.start()
        elif kind == 'progress':
            self._typing.stop()
            self._text = ''
            self._send('observacao', texto=' '.join(value.split())[:240])
        elif kind == 'tool_start':
            self._steps[value['id']] = text = describe_call(value['name'], value['arguments'])
            self._send('etapa', id=value['id'], texto=text, estado='running')
        elif kind == 'tool_end':
            state, text = finished_step(self._steps.get(value['id'], ''), value['outcome'])
            self._send('etapa', id=value['id'], texto=text, estado=state)
            self._show(value['outcome'].event)

    def _show(self, event):
        """Charts, maps and files appear as soon as they are ready."""
        kind = event.get('kind')
        if kind == 'chart':
            self._charts.append(event['chart'])
            self._send('grafico', grafico=asdict(event['chart']),
                       lugar={'troca': len(self.controller.conversation.exchanges), 'grafico': len(self._charts) - 1})
        elif kind in ('map', 'composition'):
            self._send('mapeou')
        elif kind == 'file':
            self._files.append(event)
            self._send('arquivo', arquivo=_file(event))

    def _send_text(self):
        if self._text:
            text, self._text = self._text, ''
            self._send('texto', texto=text)

    def _answered(self, exchange):
        self._typing.stop()
        self.task = None
        number = len(self.controller.conversation.exchanges) - 1
        spent = time.monotonic() - self._started
        self._send('resposta', troca=self._exchange(exchange, number), resumo=f'· {seconds(round(spent)) if spent < 60 else f"{spent / 60:.0f} min"}')
        self.refresh()

    def _failed(self, error):
        self._typing.stop()
        self.task = None
        title, text, tone, actions = failure(error, self.controller)
        self._send('falha', titulo=title, texto=text, tom=tone, pergunta=self._question, acoes=[{'texto': caption, 'acao': action} for caption, action in actions])
        self.refresh()

    # --------------------------------------------------------------- actions
    def connect_ai(self, tab=0):
        ConnectDialog(self.controller, tab, self.window()).exec()

    def _again(self, message):
        if self.task is None:
            self._send('refazer')
            self.ask(str(message.get('texto', '')))

    def _new(self, _message=None):
        self.stop()
        self.controller.new_conversation()

    def _set_mode(self, message):
        self.controller.set_value('modo', message.get('valor'))
        self.refresh()

    def _list_models(self, _message):
        key = self.controller.provider_key

        def loaded(models):
            self._models = {model.id: model for model in models}
            self._send('modelos', lista=[{'id': model.id, 'nome': model.label, 'atual': model.id == self.controller.model} for model in models], erro='')

        self.controller.list_models(key, loaded, lambda error: self._send('modelos', lista=[], erro=str(error)))

    def _choose_model(self, message):
        model = self._models.get(message.get('id'))
        if model is not None and self.task is None:
            self.controller.use_model(self.controller.provider_key, model)

    def _history(self, _message):
        items = [{'id': identifier, 'titulo': title, 'quando': _when(moment), 'atual': identifier == self.controller.identifier}
                 for identifier, title, _bases, moment in self.controller.history.entries(60)]
        self._send('historico', conversas=items)

    def _open(self, message):
        if self.task is not None:
            return
        try:
            self.controller.open_conversation(str(message.get('id', '')))
        except (OSError, ValueError, KeyError, TypeError):
            QMessageBox.warning(self.window(), 'Assistente BDGD', 'Esta conversa não pôde ser aberta.')

    def _delete(self, message):
        if self.task is not None or QMessageBox.question(
                self.window(), 'Excluir conversa', 'Excluir esta conversa do computador? Não é possível desfazer.') != QMessageBox.StandardButton.Yes:
            return
        identifier = message.get('id')
        if identifier and identifier != self.controller.identifier:
            try:
                self.controller.history.delete(identifier)
            except ValueError:
                pass
        else:
            self.controller.delete_conversation()

    def _from(self, message, field, name):
        """An item of an exchange named by its numbers, or None."""
        exchanges = self.controller.conversation.exchanges
        try:
            exchange = exchanges[int(message['troca'])]
            return getattr(exchange, field)[int(message[name])] if name else exchange
        except (KeyError, IndexError, TypeError, ValueError):
            return None

    def _with_result(self, use):
        def run(message):
            stored = self._from(message, 'results', 'resultado')
            if stored is not None:
                use(stored)
        return run

    def _save_chart(self, message):
        chart = self._from(message, 'charts', 'grafico')
        if chart is None and str(message.get('grafico', '')).isdigit() and int(message['grafico']) < len(self._charts):
            chart = self._charts[int(message['grafico'])]  # Of the answer still being written.
        if chart is not None:
            save_chart(self.window(), chart)

    def _copy(self, message):
        exchange = self._from(message, '', None)
        if exchange is not None:
            copy_text(answer_text(exchange))

    def _open_file(self, message):
        """Only files the assistant itself exported can be opened from the page."""
        known = [item['path'] for exchange in self.controller.conversation.exchanges for item in exchange.files] + [item['path'] for item in self._files]
        path = next((path for path in known if Path(path).name == message.get('caminho')), None)
        if path is None or not Path(path).exists():
            QMessageBox.information(self.window(), 'Assistente BDGD', 'O arquivo não está mais na pasta em que foi salvo.')
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _edit_layout(self, message):
        layout = QgsProject.instance().layoutManager().layoutByName(str(message.get('nome', '')))
        if layout is None:
            QMessageBox.information(self.window(), 'Assistente BDGD', 'Este layout não está mais no projeto.')
        else:
            self.controller.iface.openLayoutDesigner(layout)

    def _export(self, message):
        try:
            done = self.controller.map.export({'formato': message.get('formato', 'pdf'), 'com_roteiro': bool(message.get('roteiro'))},
                                              self.controller.toolbox.folder)
        except BaseError as error:
            QMessageBox.warning(self.window(), 'Exportar o mapa', str(error))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(done['path']))
        pages = f' ({count(done["pages"], "página", "páginas")})' if done['pages'] > 1 else ''
        self._send('aviso', texto=f'Salvo{pages}: {done["path"]}')

    def _zoom(self, message):
        if not self.controller.map.zoom_to(str(message.get('id', ''))):
            QMessageBox.information(self.window(), 'Assistente BDGD', 'Esta camada não está mais no projeto.')

    def _account(self, _message):
        spec = PROVIDERS.get(self.controller.provider_key or self.controller.value('ia'))
        if spec and spec.link:
            open_page(spec.link)

    def _cancel_preparation(self, _message):
        if self.controller.preparation is not None:
            self.controller.preparation.cancellation.cancel()


ACTIONS = {
    'pronto': WebAssistantDock._ready, 'perguntar': lambda dock, message: dock.ask(str(message.get('texto', ''))),
    'parar': lambda dock, _: dock.stop(), 'repetir': WebAssistantDock._again, 'nova': WebAssistantDock._new, 'modo': WebAssistantDock._set_mode,
    'esforco': lambda dock, message: dock.controller.set_effort(str(message.get('valor', ''))), 'modelos': WebAssistantDock._list_models,
    'modelo': WebAssistantDock._choose_model, 'historico': WebAssistantDock._history, 'abrir': WebAssistantDock._open,
    'excluir': WebAssistantDock._delete, 'bases': lambda dock, _: dock.open_downloads(), 'conectar': lambda dock, _: dock.connect_ai(),
    'mcp': lambda dock, _: dock.connect_ai(1), 'uso': lambda _dock, _: open_page(USAGE_URL), 'conta': WebAssistantDock._account,
    'cancelar_preparo': WebAssistantDock._cancel_preparation, 'copiar': WebAssistantDock._copy,
    'copiar_sql': lambda dock, message: dock._with_result(lambda stored: copy_text(stored.data.sql))(message),
    'tabela': lambda dock, message: dock._with_result(lambda stored: show_table(dock.window(), stored))(message),
    'csv': lambda dock, message: dock._with_result(lambda stored: export_table(dock.window(), stored))(message),
    'salvar_grafico': WebAssistantDock._save_chart, 'abrir_arquivo': WebAssistantDock._open_file, 'editar_layout': WebAssistantDock._edit_layout,
    'exportar': WebAssistantDock._export, 'aproximar': WebAssistantDock._zoom,
    'camada': lambda dock, message: dock.controller.map.set_visible(str(message.get('id', '')), bool(message.get('visivel'))),
    'cena': lambda dock, message: dock.controller.map.show_scene(int(message.get('numero', -1))),
    'legenda': lambda dock, message: dock.controller.map.set_legend(bool(message.get('mostrar'))),
    'link': lambda dock, message: open_address(dock.window(), str(message.get('endereco', ''))),
}


def _file(item):
    return {'nome': Path(item['path']).name, 'layout': item['layout']}


def _result(stored):
    data = stored.data
    rows = ('mais de ' if data.truncated else '') + count(len(data.rows), 'linha', 'linhas')
    kinds = [next((isinstance(row[index], (int, float)) for row in data.rows if row[index] is not None), False) for index in range(len(data.columns))]
    return {'objetivo': stored.purpose, 'resumo': f'{rows} · {seconds(data.elapsed)}', 'sql': data.sql, 'colunas': [str(name) for name in data.columns],
            'numericas': kinds, 'amostra': [[display(value, name) for value, name in zip(row, data.columns)] for row in data.rows[:PREVIEW_ROWS]]}


def _when(moment):
    now, then = time.localtime(), time.localtime(moment)
    if then[:3] == now[:3]:
        return time.strftime('Hoje, %H:%M', then)
    return time.strftime('%d/%m, %H:%M' if then[0] == now[0] else '%d/%m/%Y', then)
