"""Pieces of the conversation: questions, answers, evidence and the message box."""
from __future__ import annotations

import csv
import html
import math
from pathlib import Path

from qgis.PyQt.QtCore import QAbstractTableModel, QModelIndex, QSize, Qt, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import (
    QBrush, QColor, QDesktopServices, QFont, QGuiApplication, QPixmap, QTextCharFormat, QTextCursor, QTextDocument,
    QTextFrameFormat, QTextLength, QTextTable,
)
from qgis.PyQt.QtWidgets import (
    QButtonGroup, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
    QSizePolicy, QTableView, QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

from ..theme import LINE, STATUS_COLORS
from ..ui_kit import CollapsibleSection, item_alignment
from .charts import render
from .dictionary import table_summary
from .style import DIALOG_STYLE

PREVIEW_ROWS = 200


def count(number, singular, plural):
    return f'{display(number)} {singular if number == 1 else plural}'


def seconds(value):
    return 'menos de 0,1 s' if value < 0.1 else f'{display(round(value, 1), "").rstrip("0").rstrip(",")} s'


def small(text='', wrap=True):
    label = QLabel(text)
    label.setObjectName('small')
    label.setTextFormat(Qt.TextFormat.PlainText)  # May carry names written by the model.
    label.setWordWrap(wrap)
    return label


def link_button(text, callback):
    button = QToolButton()
    button.setObjectName('link')
    button.setText(text)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(lambda *_: callback())
    return button


def copy_text(text):
    QGuiApplication.clipboard().setText(text)


def open_address(parent, url):
    """Open a link from an answer only after showing where it goes."""
    address = url if isinstance(url, QUrl) else QUrl(url)
    if address.scheme() not in ('https', 'http'):
        return
    if QMessageBox.question(parent, 'Abrir endereço', f'Abrir este endereço no navegador?\n\n{address.toDisplayString()}') \
            == QMessageBox.StandardButton.Yes:
        QDesktopServices.openUrl(address)


class MarkdownView(QTextBrowser):
    """Formatted answer that grows with its text and loads nothing by itself."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setOpenLinks(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)
        self.document().setDocumentMargin(1)
        font = QFont(self.font())
        font.setPointSizeF(max(9.5, font.pointSizeF()))
        self.document().setDefaultFont(font)
        self.anchorClicked.connect(lambda url: open_address(self, url))
        self.document().documentLayout().documentSizeChanged.connect(lambda *_: self._fit())

    def loadResource(self, _kind, _url):  # noqa: N802 - Qt API
        return None  # Images and other references written by the model are never fetched.

    def set_markdown(self, text):
        dialect = QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML
        if isinstance(dialect, int):  # PyQt5 combines the options into a plain number.
            dialect = QTextDocument.MarkdownFeatures(dialect)
        self.document().setMarkdown(text, dialect)
        self._polish()
        self._fit()

    def _polish(self):
        base = self.document().defaultFont().pointSizeF()
        cursor, block = QTextCursor(self.document()), self.document().begin()
        cursor.beginEditBlock()
        while block.isValid():
            if block.blockFormat().headingLevel():
                cursor.setPosition(block.position())
                cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                style = QTextCharFormat()
                style.setFontPointSize(base + 1.5)
                style.setFontWeight(QFont.Weight.Bold)
                cursor.mergeCharFormat(style)
            block = block.next()
        for frame in self.document().rootFrame().childFrames():
            if isinstance(frame, QTextTable):
                self._style_table(frame)
        cursor.endEditBlock()

    @staticmethod
    def _style_table(table):
        style = table.format()
        style.setBorder(1)
        style.setBorderCollapse(True)
        style.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        style.setBorderBrush(QBrush(QColor(LINE)))
        style.setCellPadding(5)
        style.setCellSpacing(0)
        style.setTopMargin(4)
        style.setBottomMargin(6)
        style.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
        table.setFormat(style)
        for column in range(table.columns()):
            cell = table.cellAt(0, column)
            shade = cell.format()
            shade.setBackground(QBrush(QColor('#f3f6fa')))
            cell.setFormat(shade)

    def _fit(self):
        bar = self.horizontalScrollBar()
        extra = bar.sizeHint().height() if bar.maximum() > 0 else 0
        height = math.ceil(self.document().size().height()) + extra + 2
        if self.height() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        QTimer.singleShot(0, self._fit)

    def wheelEvent(self, event):  # noqa: N802 - Qt API
        event.ignore()  # The conversation scrolls, not the answer.


class Question(QFrame):
    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.setObjectName('question')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        label = QLabel(html.escape(text).replace('\n', '<br>'))
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(label)


# -------------------------------------------------------------------- results
CODE_WORDS = ('cod', 'mun', 'cep', 'dist', 'conj', 'id', 'ano', 'cnae', 'pac', 'ponto', 'objectid')


def display(value, column=''):
    """Brazilian format, leaving codes and years untouched."""
    if value is None:
        return '—'
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, int) and (abs(value) < 10_000 or str(column).lower().startswith(CODE_WORDS)):
        return str(value)
    decimals = 0 if isinstance(value, int) else 2 if abs(value) >= 1 or value == 0 else 4
    return f'{value:,.{decimals}f}'.translate(str.maketrans({',': '.', '.': ','}))


class ResultModel(QAbstractTableModel):
    def __init__(self, data, limit=None, parent=None):
        super().__init__(parent)
        self.columns, self.rows = data.columns, data.rows if limit is None else data.rows[:limit]

    def rowCount(self, parent=QModelIndex()):  # noqa: N802, B008 - Qt API
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):  # noqa: N802, B008 - Qt API
        return 0 if parent.isValid() else len(self.columns)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        value = self.rows[index.row()][index.column()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return display(value, self.columns[index.column()])
        if role == Qt.ItemDataRole.TextAlignmentRole and isinstance(value, (int, float)):
            return item_alignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802 - Qt API
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        return str(self.columns[section]) if orientation == Qt.Orientation.Horizontal else section + 1


def write_csv(data, path):
    """Same CSV convention as the plugin's other exports."""
    with Path(path).open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.writer(handle)
        writer.writerow(data.columns)
        writer.writerows(data.rows)


def result_table(data, limit=None):
    table = QTableView()
    table.setModel(ResultModel(data, limit, table))
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.verticalHeader().setDefaultSectionSize(24)
    table.verticalHeader().setVisible(False)
    table.horizontalHeader().setStretchLastSection(True)
    table.resizeColumnsToContents()
    for column in range(len(data.columns)):
        table.setColumnWidth(column, max(60, min(260, table.columnWidth(column) + 12)))
    return table


class ResultView(QWidget):
    """What one query calculated: rows, SQL and ways to take them away."""

    def __init__(self, stored, parent=None):
        super().__init__(parent)
        self.stored = stored
        data = stored.data
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 8)
        layout.setSpacing(5)
        heading = QLabel(stored.purpose)
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setObjectName('strong')
        heading.setWordWrap(True)
        layout.addWidget(heading)
        rows = ('mais de ' if data.truncated else '') + count(len(data.rows), 'linha', 'linhas')
        layout.addWidget(small(f'{rows} · {seconds(data.elapsed)}'))
        if data.rows:
            table = result_table(data, PREVIEW_ROWS)
            table.setFixedHeight(min(190, 34 + 24 * min(len(data.rows), 6) + 14))
            layout.addWidget(table)
        code = QPlainTextEdit(data.sql)
        code.setObjectName('code')
        code.setReadOnly(True)
        lines = sum(1 + len(line) // 62 for line in data.sql.splitlines())
        code.setFixedHeight(22 + 14 * min(10, max(1, lines)))
        layout.addWidget(code)
        actions = QHBoxLayout()
        actions.setSpacing(2)
        for text, callback in (('Copiar SQL', lambda: copy_text(data.sql)), ('Abrir tabela', self.enlarge),
                               ('Exportar CSV', self.export)):
            actions.addWidget(link_button(text, callback))
        actions.addStretch(1)
        layout.addLayout(actions)

    def enlarge(self):
        dialog = QDialog(self.window())
        dialog.setObjectName('BdgdAssistantDialog')
        dialog.setStyleSheet(DIALOG_STYLE)
        dialog.setWindowTitle(self.stored.purpose)
        dialog.resize(900, 560)
        layout = QVBoxLayout(dialog)
        layout.addWidget(result_table(self.stored.data))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, 'Exportar resultado', str(Path.home() / 'resultado_bdgd.csv'), 'CSV (*.csv)')
        if path:
            try:
                write_csv(self.stored.data, path)
            except OSError as error:
                QMessageBox.warning(self, 'Exportar resultado', f'Não foi possível salvar o arquivo: {error}')


class ChartView(QLabel):
    """A chart redrawn at the width of the panel; click to enlarge."""

    def __init__(self, chart, parent=None):
        super().__init__(parent)
        self.chart, self._drawn = chart, 0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip('Clique para ampliar ou salvar')
        self.setAccessibleName(f'Gráfico: {chart.title}')
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._timer = QTimer(self, singleShot=True, interval=140)
        self._timer.timeout.connect(self.draw)

    def draw(self):
        width = max(300, self.width())
        if width == self._drawn:
            return
        self._drawn = width
        scale = max(1.5, self.devicePixelRatioF())
        image = QPixmap()
        image.loadFromData(render(self.chart, width, scale))
        image.setDevicePixelRatio(scale)
        self.setPixmap(image)
        self.setFixedHeight(math.ceil(image.height() / scale))

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if self._drawn:
            self._timer.start()
        else:
            self.draw()

    def minimumSizeHint(self):  # noqa: N802 - Qt API
        return QSize(120, 60)

    def mousePressEvent(self, event):  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            self.enlarge()

    def enlarge(self):
        dialog = QDialog(self.window())
        dialog.setObjectName('BdgdAssistantDialog')
        dialog.setStyleSheet(DIALOG_STYLE)
        dialog.setWindowTitle(self.chart.title)
        layout = QVBoxLayout(dialog)
        label, image = QLabel(), QPixmap()
        image.loadFromData(render(self.chart, 920, 2))
        image.setDevicePixelRatio(2)
        label.setPixmap(image)
        layout.addWidget(label)
        row = QHBoxLayout()
        row.addStretch(1)
        button = QPushButton('Salvar imagem…')
        button.clicked.connect(lambda: self._save(dialog))
        row.addWidget(button)
        layout.addLayout(row)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()

    def _save(self, parent):
        path, _ = QFileDialog.getSaveFileName(parent, 'Salvar gráfico', str(Path.home() / 'grafico_bdgd.png'), 'PNG (*.png)')
        if path:
            try:
                Path(path).write_bytes(render(self.chart, 920, 2.5))
            except OSError as error:
                QMessageBox.warning(parent, 'Salvar gráfico', f'Não foi possível salvar o arquivo: {error}')


# -------------------------------------------------------------------- answers
class Step(QLabel):
    """One action of the assistant, in plain words."""
    SYMBOLS = {'running': ('○', 'running'), 'done': ('✓', 'success'), 'error': ('!', 'warning')}

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.setObjectName('small')
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.RichText)
        self.text_ = text
        self.set_state('running')

    def set_state(self, state, text=None):
        self.text_ = text or self.text_
        symbol, tone = self.SYMBOLS[state]
        self.setText(f'<span style="color:{STATUS_COLORS[tone][0]}; font-weight:700;">{symbol}</span>&nbsp;&nbsp;{html.escape(self.text_)}')


class Answer(QFrame):
    """The assistant's turn: steps, text, charts and the evidence behind it."""
    mapRequested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('answer')
        self._text, self._steps, self._results, self._evidence = '', {}, [], None
        self._refresh = QTimer(self, singleShot=True, interval=80)
        self._refresh.timeout.connect(lambda: self.view.set_markdown(self._text))
        self._pulse = QTimer(self, interval=420)
        self._pulse.timeout.connect(self._animate)
        self._dots = 0
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(13, 11, 13, 10)
        self.body.setSpacing(7)
        self._step_box = QWidget()
        self._step_layout = QVBoxLayout(self._step_box)
        self._step_layout.setContentsMargins(0, 0, 0, 0)
        self._step_layout.setSpacing(3)
        self._step_section = None
        self._step_box.hide()
        self.body.addWidget(self._step_box)
        self.waiting = small('Pensando')
        self.body.addWidget(self.waiting)
        self.view = MarkdownView()
        self.view.hide()
        self.body.addWidget(self.view)
        self._pulse.start()

    # Streaming -------------------------------------------------------------
    def _animate(self):
        self._dots = (self._dots + 1) % 4
        self.waiting.setText('Pensando' + '.' * self._dots)

    def add_text(self, text):
        self._text += text
        self.waiting.hide()
        self.view.show()
        if not self._refresh.isActive():
            self._refresh.start()

    def end_of_turn(self, text):
        """Text written before a tool call is a remark, not the answer."""
        self._refresh.stop()
        self._text = ''
        self.view.set_markdown('')
        self.view.hide()
        self.waiting.show()
        if text:
            self._add_step(object(), ' '.join(text.split())[:240]).set_state('done')

    def _add_step(self, key, text):
        step = Step(text)
        self._steps[key] = step
        self._step_layout.addWidget(step)
        self._step_box.show()
        return step

    def tool_started(self, info):
        self._add_step(info['id'], describe_call(info['name'], info['arguments']))

    def tool_finished(self, info):
        step, event = self._steps.get(info['id']), info['outcome'].event
        kind = event.get('kind')
        if step is None:
            return
        if kind == 'query':
            stored = event['result']
            step.set_state('done', f'{stored.purpose} · {seconds(stored.data.elapsed)}')
        elif kind == 'declined':
            step.set_state('error', f'{step.text_}: {event["message"]}')
        elif kind == 'error' or info['outcome'].error:
            step.set_state('error', f'{step.text_}: a IA vai corrigir o pedido')
            step.setToolTip(event.get('message', ''))
        else:
            step.set_state('done', event.get('label'))
        if kind == 'chart':
            self.add_chart(event['chart'])
        elif kind == 'map':
            self.add_map(event)

    # Final content ---------------------------------------------------------
    def add_chart(self, chart):
        view = ChartView(chart)
        self.body.addWidget(view)

    def add_map(self, event):
        text = f'Camada “{event["name"]}” no mapa · {count(event["features"], "elemento", "elementos")}'
        row = QHBoxLayout()
        row.addWidget(small(text), 1)
        if event.get('layer_id'):
            row.addWidget(link_button('Ver no mapa', lambda: self.mapRequested.emit(event['layer_id'])))
        self.body.addLayout(row)

    def finish(self, exchange):
        self._stop()
        self._text = exchange.answer
        self.view.show()
        self.view.set_markdown(self._text)
        # Charts and maps come after the text they illustrate, as they were added.
        self.body.removeWidget(self.view)
        self.body.insertWidget(1, self.view)
        self._fold_steps()
        self._add_evidence(exchange)

    def _stop(self):
        self._pulse.stop()
        self._refresh.stop()
        self.waiting.hide()

    def _fold_steps(self):
        if self._steps:
            self.body.removeWidget(self._step_box)
            section = CollapsibleSection(count(len(self._steps), 'etapa', 'etapas'), self._step_box, expanded=False)
            self.body.insertWidget(0, section)

    def _add_evidence(self, exchange):
        if exchange.results:
            self._results = exchange.results
            holder = QWidget()
            QVBoxLayout(holder).setContentsMargins(0, 0, 0, 0)
            section = CollapsibleSection(f'Dados e SQL ({len(exchange.results)})', holder, expanded=False)
            section.toggled.connect(lambda expanded: self._fill_evidence(holder) if expanded else None)
            self.body.addWidget(section)
        row = QHBoxLayout()
        row.setSpacing(4)
        label = small(sources_text(exchange.sources))
        if not exchange.sources:
            label.setStyleSheet(f'color:{STATUS_COLORS["warning"][0]};')
        row.addWidget(label, 1)
        row.addWidget(link_button('Copiar', lambda: copy_text(answer_text(exchange))), 0, Qt.AlignmentFlag.AlignTop)
        self.body.addLayout(row)

    def _fill_evidence(self, holder):
        """Tables are only built when the user opens them."""
        if holder.layout().count() == 0:
            for stored in self._results:
                holder.layout().addWidget(ResultView(stored))

    def fail(self, title, message, tone='danger', actions=()):
        """Turn the card into an explanation with a way out."""
        self._stop()
        self.view.setVisible(bool(self._text))
        self._fold_steps()
        self.setProperty('tone', tone)
        self.style().unpolish(self)
        self.style().polish(self)
        self.body.addWidget(Notice(title, message, actions, framed=False))


def describe_call(name, arguments):
    table = str(arguments.get('tabela', '')).split('.')[-1].upper().replace('_TAB', '')
    readable = f'{table_summary(table)["nome"]} ({table})' if table else ''
    return {
        'listar_bases': 'Verificando as bases disponíveis', 'listar_tabelas': 'Conhecendo as tabelas da base',
        'descrever_tabela': f'Conhecendo os campos de {readable}', 'consultar': str(arguments.get('objetivo') or 'Consultando os dados'),
        'alterar_dev': f'Alterando a versão dev: {arguments.get("objetivo", "")}',
        'criar_grafico': f'Desenhando o gráfico “{arguments.get("titulo", "")}”',
        'mostrar_no_mapa': f'Levando ao mapa: {arguments.get("titulo", readable)}',
    }.get(name, 'Trabalhando nos dados')


def sources_text(sources):
    if not sources:
        return 'Resposta sem consulta às bases.'
    groups = {}
    for base, table in sources:
        groups.setdefault(base, []).append(table)
    return 'Fontes: ' + '; '.join(f'{base.replace("_", " ")} · {", ".join(tables)}'.rstrip(' ·') for base, tables in groups.items()) + ' (ANEEL)'


def answer_text(exchange):
    """Plain copy of an answer that keeps its provenance."""
    parts = [exchange.answer, '', sources_text(exchange.sources)]
    parts += [f'\n-- {stored.purpose}\n{stored.data.sql}' for stored in exchange.results]
    return '\n'.join(parts)


class Suggestion(QPushButton):
    """A question to click; unlike a plain button, long ones wrap."""

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.setObjectName('suggestion')
        self.setAccessibleName(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.addWidget(label)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)


class Notice(QFrame):
    """A message with its next steps."""

    def __init__(self, title, text, actions=(), framed=True, parent=None):
        super().__init__(parent)
        self.setObjectName('notice' if framed else 'inline')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*((12, 10, 12, 10) if framed else (0, 0, 0, 2)))
        layout.setSpacing(6)
        if title:
            heading = QLabel(title)
            heading.setObjectName('strong')
            heading.setWordWrap(True)
            layout.addWidget(heading)
        self.label = QLabel(text)
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.label)
        if actions:
            row = QHBoxLayout()
            for index, (caption, callback) in enumerate(actions):
                button = QPushButton(caption)
                if index == 0:
                    button.setObjectName('primaryAction')
                button.clicked.connect(lambda _=False, run=callback: run())
                row.addWidget(button)
            row.addStretch(1)
            layout.addLayout(row)


# ---------------------------------------------------------------- message box
class QuestionEdit(QPlainTextEdit):
    submitted = pyqtSignal()
    focusChanged = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setPlaceholderText('Pergunte sobre as suas bases…')
        self.setTabChangesFocus(True)
        self.setAccessibleName('Pergunta')
        self.textChanged.connect(self._fit)
        self._fit()

    def _fit(self):
        lines = max(2, min(7, int(self.document().size().height())))
        self.setFixedHeight(lines * self.fontMetrics().lineSpacing() + 14)

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._fit()

    def keyPressEvent(self, event):  # noqa: N802 - Qt API
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if enter and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.submitted.emit()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event):  # noqa: N802 - Qt API
        super().focusInEvent(event)
        self.focusChanged.emit(True)

    def focusOutEvent(self, event):  # noqa: N802 - Qt API
        super().focusOutEvent(event)
        self.focusChanged.emit(False)


class Composer(QFrame):
    """Message box with the answer mode and the send/stop button."""
    asked = pyqtSignal(str)
    stopped = pyqtSignal()
    modeChanged = pyqtSignal(str)

    def __init__(self, mode='direta', parent=None):
        super().__init__(parent)
        self.setObjectName('composer')
        self.running = False
        mode = mode if mode in ('direta', 'detalhada') else 'direta'
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 7, 7, 7)
        layout.setSpacing(3)
        self.edit = QuestionEdit()
        self.edit.submitted.connect(self._submit)
        self.edit.textChanged.connect(self._update)
        self.edit.focusChanged.connect(self._focus)
        layout.addWidget(self.edit)
        row = QHBoxLayout()
        row.setSpacing(2)
        self.modes = QButtonGroup(self)
        for key, text, tip in (('direta', 'Direta', 'Só a resposta, em poucas linhas'),
                               ('detalhada', 'Detalhada', 'Resposta com o raciocínio, o recorte e as limitações')):
            button = QPushButton(text)
            button.setObjectName('mode')
            button.setCheckable(True)
            button.setChecked(key == mode)
            button.setToolTip(tip)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, value=key: self.modeChanged.emit(value))
            self.modes.addButton(button)
            button.setProperty('mode', key)
            row.addWidget(button)
        row.addStretch(1)
        self.send = QPushButton('Enviar')
        self.send.setObjectName('primaryAction')
        self.send.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send.setToolTip('Enter envia · Shift+Enter quebra a linha')
        self.send.clicked.connect(self._click)
        row.addWidget(self.send)
        layout.addLayout(row)
        self._update()

    @property
    def mode(self):
        return self.modes.checkedButton().property('mode')

    def _focus(self, focused):
        self.setProperty('focused', focused)
        self.style().unpolish(self)
        self.style().polish(self)

    def _update(self):
        self.send.setEnabled(self.running or bool(self.edit.toPlainText().strip()))

    def _click(self):
        if self.running:
            self.send.setEnabled(False)
            self.stopped.emit()
        else:
            self._submit()

    def _submit(self):
        text = self.edit.toPlainText().strip()
        if text and not self.running:
            self.asked.emit(text)

    def set_running(self, running):
        self.running = running
        self.send.setText('Parar' if running else 'Enviar')
        self.send.setObjectName('stopAction' if running else 'primaryAction')
        self.send.style().unpolish(self.send)
        self.send.style().polish(self.send)
        self._update()
