"""Chat panel docked in the QGIS window."""
from __future__ import annotations

import re

from qgis.PyQt.QtCore import Qt, QTime, QTimer
from qgis.PyQt.QtWidgets import (
    QDockWidget, QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox, QProgressBar, QScrollArea, QToolButton,
    QVBoxLayout, QWidget,
)

from .all_bases import SOURCES, period_warning, summary
from .dialogs import ConnectDialog, open_page
from .local_base import Cancelled
from .providers import PROVIDERS
from .sign_in import USAGE_URL
from .style import PANEL_STYLE
from .widgets import Answer, Composer, Notice, Question, Suggestion, link_button, small

DISCLAIMER = 'Respostas geradas por IA podem conter erros. Confira os dados e o SQL.'


def suggestions(engine):
    """First questions that the user's bases can really answer."""
    originals = [(base.distributor, base.year, schema) for schema, base in engine.bases.items() if not getattr(base, 'dev', False)]
    if not originals:
        return []
    distributor, year, schema = max(originals, key=lambda item: item[1])
    tables = {re.sub('_TAB$', '', table.name.upper()) for table in engine.tables(schema)} or {'UCBT', 'UNTRMT', 'UGBT', 'CTMT'}
    years, where = sorted({y for name, y, _ in originals if name == distributor}), f'{distributor.replace("_", " ")} em {year}'
    texts = []
    if 'UCBT' in tables:
        if len(years) > 1:
            texts.append(f'Como a {distributor.replace("_", " ")} mudou de {years[0]} a {years[-1]}?')
        others = sorted({name for name, y, _ in originals if y == year and name != distributor})
        if others:
            texts.append(f'Compare o consumo residencial de {distributor} e {others[0]} em {year}.'.replace('_', ' '))
        texts.append(f'Quantas unidades consumidoras ativas existem em cada classe na {where}?')
    if {'UNTRMT', 'UCBT'} <= tables:
        texts.append(f'Mostre no mapa os vinte transformadores com mais consumidores da {where}.')
    if {'UGBT', 'CTMT'} <= tables:
        texts.append(f'Quais alimentadores têm mais geração distribuída na {where}?')
    return texts[:4] or [f'Quais tabelas a base {where} tem e o que elas representam?']


class AssistantDock(QDockWidget):
    def __init__(self, controller, open_downloads, parent=None):
        super().__init__('Assistente BDGD', parent)
        self.setObjectName('BdgdAssistantDock')  # Lets QGIS restore the panel's place.
        self.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.controller, self.open_downloads = controller, open_downloads
        self.answer = self.task = self._exchange_widgets = None
        self._follow = True
        root = QWidget()
        root.setObjectName('BdgdAssistant')
        root.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        root.setStyleSheet(PANEL_STYLE)
        root.setMinimumWidth(340)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._header())
        layout.addWidget(self._messages(), 1)
        layout.addWidget(self._footer())
        self.setWidget(root)
        controller.changed.connect(self.refresh)
        controller.conversationReplaced.connect(self.show_conversation)
        controller.preparing.connect(self._preparing)
        controller.prepared.connect(self._prepared)
        controller.preparationFailed.connect(self._preparation_failed)
        controller.externalCall.connect(self._external_call)
        self.refresh()
        self.show_conversation()

    # ----------------------------------------------------------------- frame
    def _header(self):
        header = QFrame()
        header.setObjectName('header')
        row = QHBoxLayout(header)
        row.setContentsMargins(10, 8, 8, 8)
        row.setSpacing(6)
        self.bases_button, self.ai_button = QToolButton(), QToolButton()
        for button, action in ((self.bases_button, self.open_downloads), (self.ai_button, self.connect_ai)):
            button.setObjectName('pill')
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, run=action: run())
            row.addWidget(button)
        row.addStretch(1)
        new = QToolButton()
        new.setObjectName('plain')
        new.setText('+')
        new.setAccessibleName('Nova conversa')
        new.setToolTip('Nova conversa')
        new.setCursor(Qt.CursorShape.PointingHandCursor)
        new.clicked.connect(lambda: self.new_conversation())
        row.addWidget(new)
        more = QToolButton()
        more.setObjectName('plain')
        more.setText('…')
        more.setAccessibleName('Mais opções')
        more.setToolTip('Conversas anteriores e mais opções')
        more.setCursor(Qt.CursorShape.PointingHandCursor)
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(more)
        self.menu.aboutToShow.connect(self._fill_menu)
        more.setMenu(self.menu)
        row.addWidget(more)
        return header

    def _messages(self):
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        page.setObjectName('messages')
        self.list = QVBoxLayout(page)
        self.list.setContentsMargins(12, 12, 12, 12)
        self.list.setSpacing(10)
        self.list.addStretch(1)
        self.scroll.setWidget(page)
        bar = self.scroll.verticalScrollBar()
        bar.rangeChanged.connect(lambda _low, high: bar.setValue(high) if self._follow else None)
        bar.valueChanged.connect(lambda value: setattr(self, '_follow', value >= bar.maximum() - 40))
        return self.scroll

    def _footer(self):
        footer = QFrame()
        footer.setObjectName('footer')
        layout = QVBoxLayout(footer)
        layout.setContentsMargins(12, 8, 12, 9)
        layout.setSpacing(6)
        self.preparation = QWidget()
        box = QVBoxLayout(self.preparation)
        box.setContentsMargins(0, 0, 0, 2)
        box.setSpacing(4)
        row = QHBoxLayout()
        self.preparation_text = small('')
        row.addWidget(self.preparation_text, 1)
        row.addWidget(link_button('Cancelar', self._cancel_preparation))
        box.addLayout(row)
        self.preparation_bar = QProgressBar()
        self.preparation_bar.setTextVisible(False)
        box.addWidget(self.preparation_bar)
        self.preparation.hide()
        layout.addWidget(self.preparation)
        self.composer = Composer(self.controller.value('modo', 'direta'))
        self.composer.asked.connect(self.ask)
        self.composer.stopped.connect(self.stop)
        self.composer.modeChanged.connect(lambda mode: self.controller.set_value('modo', mode))
        layout.addWidget(self.composer)
        row = QHBoxLayout()
        row.setSpacing(2)
        self.plan_label = small('Usando o plano ChatGPT', wrap=False)
        self.plan_link = link_button('Gerenciar uso', lambda: open_page(USAGE_URL))
        row.addWidget(self.plan_label)
        row.addWidget(self.plan_link)
        row.addStretch(1)
        layout.addLayout(row)
        self.disclaimer = small(DISCLAIMER)
        layout.addWidget(self.disclaimer)
        return footer

    def _fill_menu(self):
        menu, controller = self.menu, self.controller
        menu.clear()
        recent = controller.history.recent()
        if recent:
            menu.addSection('Conversas anteriores')
            for identifier, title, bases in recent[:12]:
                action = menu.addAction(title.replace('&', '&&'))
                action.setToolTip(', '.join(bases))
                action.setCheckable(True)
                action.setChecked(identifier == controller.identifier)
                action.setEnabled(self.task is None)
                action.triggered.connect(lambda _=False, value=identifier: self._open_conversation(value))
        menu.addSeparator()
        for text, run, enabled in (
            ('Catálogo de bases…', self.open_downloads, True),
            ('Conectar IA…', self.connect_ai, True), ('Usar em outra IA (MCP)…', lambda: self.connect_ai(1), True),
            ('Excluir esta conversa', self._delete_conversation, bool(controller.conversation.exchanges) and self.task is None),
        ):
            action = menu.addAction(text)
            action.setEnabled(enabled)
            action.triggered.connect(lambda _=False, call=run: call())

    # ----------------------------------------------------------------- state
    def refresh(self):
        """Reflect the active bases and the connected AI."""
        engine = self.controller.workspace.engine
        bases = engine.bases if engine else {}
        names = sorted({f'{base.distributor} {base.year}'.replace('_', ' ') for base in bases.values()})
        self.bases_button.setText(names[0] if len(names) == 1 else f'{len(names)} bases' if names else 'Baixar base')
        lines = [f'{SOURCES[dialect]}: ' + summary({schema: base for schema, base in bases.items() if base.dialect == dialect})
                 for dialect in dict.fromkeys(base.dialect for base in bases.values())]
        self.wrong_periods = [period_warning(schema, bases[schema], end) for schema, end in getattr(engine, 'other_periods', {}).items()
                              if not getattr(bases[schema], 'dev', False)]
        lines += [f'Atenção: {text}.' for text in self.wrong_periods]
        if self.controller.database_problem:
            lines.append(f'PostgreSQL indisponível: {self.controller.database_problem}')
        self.bases_button.setToolTip('\n'.join(['A IA consulta todas as suas bases.', *lines]) if names else 'Abrir o catálogo da ANEEL')
        key = self.controller.provider_key
        label = self.controller.model_label
        self.ai_button.setText((label if len(label) <= 28 else label[:27] + '…') if key and label else 'Conectar IA')
        self.ai_button.setToolTip(f'{PROVIDERS[key].label}: {label}' if key else 'Conecte a IA que vai responder')
        for button, pending in ((self.bases_button, not names), (self.ai_button, not (key and label))):
            button.setProperty('pending', pending)
            button.style().unpolish(button)
            button.style().polish(button)
        self.composer.edit.setPlaceholderText('Pergunte sobre as suas bases…' if self.ready else
                                              'Baixe uma base e conecte a IA para começar')
        for widget in (self.plan_label, self.plan_link):
            widget.setVisible(key == 'chatgpt')
        if not self.controller.conversation.exchanges and self.task is None:
            self.show_conversation()

    @property
    def ready(self):
        return self.controller.workspace.engine is not None and bool(self.controller.provider_key and self.controller.model)

    def connect_ai(self, tab=0):
        ConnectDialog(self.controller, tab, self.window()).exec()

    # ----------------------------------------------------------- preparation
    def _preparing(self, message, percent):
        self.preparation.setVisible(percent < 100)
        self.preparation_text.setText(message)
        self.preparation_bar.setRange(0, 0 if percent < 0 else 100)
        if percent >= 0:
            self.preparation_bar.setValue(percent)

    def _prepared(self):
        self.preparation.hide()

    def _cancel_preparation(self):
        if self.controller.preparation is not None:
            self.controller.preparation.cancellation.cancel()
            self.preparation_text.setText('Cancelando…')

    def _preparation_failed(self, error):
        self.preparation.hide()
        if not isinstance(error, Cancelled):
            QMessageBox.warning(self.window(), 'Assistente BDGD', str(error))

    def _external_call(self, _name, _failed):
        self.disclaimer.setText(f'Outra IA usou as bases às {QTime.currentTime().toString("HH:mm")}. {DISCLAIMER}')

    # ---------------------------------------------------------- conversation
    def _clear(self):
        while self.list.count() > 1:  # The last item is the stretch.
            item = self.list.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

    def _add(self, widget):
        self.list.insertWidget(self.list.count() - 1, widget)
        return widget

    def _add_question(self, text):
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(36, 2, 0, 0)
        row.addStretch(1)
        row.addWidget(Question(text), 6)
        return self._add(holder)

    def _add_answer(self):
        answer = Answer()
        answer.mapRequested.connect(self._show_layer)
        return self._add(answer)

    def show_conversation(self):
        """Draw the saved exchanges, or the first steps when there are none."""
        self._clear()
        self.answer = None
        exchanges = self.controller.conversation.exchanges
        if not exchanges:
            self._add(self._welcome())
            return
        for exchange in exchanges:
            self._add_question(exchange.question)
            answer = self._add_answer()
            for chart in exchange.charts:
                answer.add_chart(chart)
            answer.finish(exchange)
        self._follow = True

    def _welcome(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 18, 2, 0)
        layout.setSpacing(9)
        title = QLabel('Pergunte às bases da ANEEL')
        title.setObjectName('title')
        layout.addWidget(title)
        text = QLabel('Escreva em português, sem SQL. As respostas usam somente as suas BDGDs, todas ao mesmo tempo, e mostram de onde veio '
                      'cada número.')
        text.setWordWrap(True)
        layout.addWidget(text)
        engine = self.controller.workspace.engine
        connected = bool(self.controller.provider_key and self.controller.model)
        if engine is None:
            layout.addWidget(Notice('1. Baixe uma base', 'No catálogo da ANEEL, escolha a distribuidora e o ano. Tudo o que você baixar ou '
                                    'importar fica disponível aqui.', [('Abrir catálogo de bases', self.open_downloads)]))
        if not connected:
            layout.addWidget(Notice(('2. ' if engine is None else '') + 'Conecte sua IA', 'Use sua conta do ChatGPT ou do '
                                    'OpenRouter, uma chave do Claude, do Gemini ou da OpenAI, ou um modelo no seu computador.',
                                    [('Conectar IA', self.connect_ai)]))
        if self.wrong_periods:
            layout.addWidget(Notice('Período diferente do publicado', '; '.join(self.wrong_periods) + '. A IA foi avisada para não tratar '
                                    'esses dados como se fossem do ano publicado.'))
        if engine is not None and connected:
            layout.addWidget(small('Para começar:'))
            for question in suggestions(engine):
                button = Suggestion(question)
                button.clicked.connect(lambda _=False, value=question: self.ask(value))
                layout.addWidget(button)
        return page

    def new_conversation(self):
        self.stop()
        self.controller.new_conversation()
        self.composer.edit.setFocus()

    def _open_conversation(self, identifier):
        try:
            self.controller.open_conversation(identifier)
        except (OSError, ValueError, KeyError, TypeError):
            QMessageBox.warning(self.window(), 'Assistente BDGD', 'Esta conversa não pôde ser aberta.')

    def _delete_conversation(self):
        if QMessageBox.question(self.window(), 'Excluir conversa', 'Excluir esta conversa do computador? Não é possível desfazer.') \
                == QMessageBox.StandardButton.Yes:
            self.controller.delete_conversation()

    def _show_layer(self, identifier):
        if not self.controller.map.zoom_to(identifier):
            QMessageBox.information(self.window(), 'Assistente BDGD', 'Esta camada não está mais no projeto.')

    # ------------------------------------------------------------- questions
    def ask(self, text):
        if self.task is not None:
            return
        if not self.ready:
            self.show_conversation() if not self.controller.conversation.exchanges else None
            if self.controller.workspace.engine is None:
                self.open_downloads()
            else:
                self.connect_ai()
            return
        if not self.controller.conversation.exchanges:
            self._clear()
        self.composer.edit.clear()
        self._follow = True
        question, answer = self._add_question(text), self._add_answer()
        self.answer, self._exchange_widgets = answer, (question, answer)
        self.composer.set_running(True)
        self.task = self.controller.ask(text, self.composer.mode, self._reported, self._answered,
                                        lambda error: self._question_failed(text, error))

    def stop(self):
        if self.task is not None:
            self.task.cancellation.cancel()
            engine = self.controller.workspace.engine
            if engine is not None:
                engine.interrupt()

    def _reported(self, kind, value):
        handler = {'text': 'add_text', 'progress': 'end_of_turn', 'tool_start': 'tool_started', 'tool_end': 'tool_finished'}.get(kind)
        if self.answer is not None and handler:
            getattr(self.answer, handler)(value)

    def _finished(self):
        answer, self.answer, self.task = self.answer, None, None
        self.composer.set_running(False)
        return answer

    def _answered(self, exchange):
        answer = self._finished()
        if answer is not None:
            answer.finish(exchange)
        QTimer.singleShot(0, lambda: self.composer.edit.setFocus() if self.isActiveWindow() else None)

    def _question_failed(self, text, error):
        answer, kind = self._finished(), getattr(error, 'kind', '')
        if answer is None:
            return
        if kind == 'cancelled' or isinstance(error, Cancelled):
            answer.fail('', 'Interrompido.', 'info', [('Perguntar de novo', lambda: self._ask_again(text))])
            return
        retry, reconnect = ('Tentar novamente', lambda: self._ask_again(text)), ('Conectar IA', self.connect_ai)
        spec = PROVIDERS.get(self.controller.provider_key or self.controller.value('ia'))
        titles = {
            'limit': ('Limite de uso atingido', [('Gerenciar uso', lambda: open_page(USAGE_URL)), ('Trocar de IA', self.connect_ai)]),
            'billing': ('Conta de IA sem créditos', [('Ver a conta', lambda: open_page(spec.link)), ('Trocar de IA', self.connect_ai)]
                        if spec and spec.link else [('Trocar de IA', self.connect_ai)]),
            'auth': ('Conecte a IA novamente', [reconnect]), 'permission': ('Sem permissão', [reconnect]),
            'model': ('Modelo indisponível', [('Escolher modelo', self.connect_ai)]),
            'context': ('Conversa longa demais', [('Nova conversa', self.new_conversation)]),
            'refusal': ('Pergunta não respondida', []), 'rate': ('Aguarde um instante', [retry]), 'busy': ('Serviço ocupado', [retry]),
        }
        title, actions = titles.get(kind, ('Não foi possível responder', [retry]))
        answer.fail(title, str(error), 'warning' if kind in ('rate', 'busy', 'limit', 'context', 'refusal') else 'danger', actions)

    def _ask_again(self, text):
        """Replace the failed attempt instead of repeating the question on screen."""
        if self.task is not None:
            return
        for widget in self._exchange_widgets or ():
            self.list.removeWidget(widget)
            widget.hide()
            widget.deleteLater()
        self._exchange_widgets = None
        self.ask(text)
