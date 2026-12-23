"""Title, legend and guided tour drawn over the QGIS map.

A map is only didactic when it explains itself: this card says what is on
screen, lets the user turn each theme on and off and walks through the scenes
prepared by the assistant.
"""
from __future__ import annotations

from string import Template

from qgis.PyQt.QtCore import QEvent, QPoint, QTimer, Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QToolButton, QVBoxLayout, QWidget

from .. import theme

WIDTH, MARGIN = 286, 12
ROOMY = 760  # Pixels of map from which the open card leaves enough of it in view.
STYLE = Template('''
QFrame#mapCard {background:rgba(255,255,255,244); border:1px solid $LINE; border-radius:10px;}
QFrame#mapCard QLabel {background:transparent; color:$INK_SOFT; font-size:11px;}
QFrame#mapCard QLabel#cardTitle {color:$INK; font-size:14px; font-weight:700;}
QFrame#mapCard QLabel#sceneTitle {color:$INK; font-size:12px; font-weight:700;}
QFrame#mapCard QLabel#cardSource {color:$MUTED; font-size:10px;}
QFrame#mapCard QCheckBox {color:$INK; font-size:11px; font-weight:600; spacing:6px;}
QFrame#mapCard QCheckBox[plain="true"] {font-weight:400;}
QFrame#mapCard QToolButton {background:transparent; border:1px solid transparent; border-radius:5px; color:$INK_SOFT; padding:1px 5px; font-weight:700;}
QFrame#mapCard QToolButton:hover {background:$CANVAS; border-color:$LINE; color:$ACCENT_DARK;}
QFrame#mapCard QToolButton:disabled {color:#b7c3d0;}
QFrame#mapCard QScrollArea, QFrame#mapCard QWidget#cardBody {background:transparent; border:0;}
QFrame#mapCard QScrollBar:vertical {background:transparent; width:8px; margin:0;}
QFrame#mapCard QScrollBar::handle:vertical {background:#c4d0dd; border-radius:4px; min-height:24px;}
QFrame#mapCard QScrollBar::add-line, QFrame#mapCard QScrollBar::sub-line {height:0;}
QFrame#mapCard QScrollBar::add-page, QFrame#mapCard QScrollBar::sub-page {background:transparent;}
QFrame#mapCard QFrame#sceneBar {background:$ACCENT_SOFT; border:0; border-radius:7px;}
''').substitute(vars(theme))


def _label(text, name='', wrap=True):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)  # Written by the model.
    label.setWordWrap(wrap)
    if name:
        label.setObjectName(name)
    return label


class MapCard(QFrame):
    sceneRequested = pyqtSignal(int)
    visibilityRequested = pyqtSignal(str, bool)
    closed = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas, self._collapsed, self._grip, self._place = canvas, None, None, QPoint(MARGIN, MARGIN)
        self.setObjectName('mapCard')
        self.setStyleSheet(STYLE)
        self.setFixedWidth(WIDTH)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 9, 8, 10)
        root.setSpacing(5)
        header = QHBoxLayout()
        header.setSpacing(2)
        self.title = _label('', 'cardTitle')
        header.addWidget(self.title, 1)
        self.fold = QToolButton()
        self.fold.setText('–')
        self.fold.setToolTip('Recolher ou abrir a legenda')
        self.fold.clicked.connect(self.toggle)
        close = QToolButton()
        close.setText('×')
        close.setToolTip('Fechar. Para mostrar de novo, use o cartão do mapa na conversa')
        close.clicked.connect(lambda: (self.hide(), self.closed.emit()))
        for button in (self.fold, close):
            header.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(header)
        self.subtitle = _label('')
        root.addWidget(self.subtitle)
        self.scenes = QFrame()
        self.scenes.setObjectName('sceneBar')
        box = QVBoxLayout(self.scenes)
        box.setContentsMargins(9, 6, 7, 8)
        box.setSpacing(3)
        row = QHBoxLayout()
        row.setSpacing(2)
        self.step = _label('', wrap=False)
        row.addWidget(self.step, 1)
        self.previous, self.next = QToolButton(), QToolButton()
        for button, text, tip, move in ((self.previous, '◀', 'Cena anterior', -1), (self.next, '▶', 'Próxima cena', 1)):
            button.setText(text)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            button.clicked.connect(lambda _=False, change=move: self.sceneRequested.emit(self._scene + change))
            row.addWidget(button)
        box.addLayout(row)
        self.scene_title, self.scene_text = _label('', 'sceneTitle'), _label('')
        box.addWidget(self.scene_title)
        box.addWidget(self.scene_text)
        root.addWidget(self.scenes)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(self.area)
        self.source = _label('', 'cardSource')
        root.addWidget(self.source)
        self._scene, self._body = -1, None
        canvas.installEventFilter(self)
        self.hide()

    # ---------------------------------------------------------------- content
    def show_map(self, title, subtitle, source, layers, scenes, current):
        """``layers``: ``[(id, name, visible, Legend)]`` from top to bottom."""
        self.title.setText(title or 'Mapa')
        self.subtitle.setText(subtitle)
        self.source.setText(source)
        self._scene = current
        self.step.setText(f'Cena {current + 1} de {len(scenes)}' if current >= 0 else f'Roteiro em {len(scenes)} cenas')
        scene = scenes[current] if 0 <= current < len(scenes) else {}
        self.scene_title.setText(scene.get('titulo', 'Mapa completo'))
        self.scene_text.setText(scene.get('texto', 'Avance para ver uma parte de cada vez.'))
        self.previous.setEnabled(current >= 0)
        self.next.setEnabled(current < len(scenes) - 1)
        self._has_scenes = bool(scenes)
        body = QWidget()
        body.setObjectName('cardBody')
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 2, 4, 0)
        column.setSpacing(4)
        for identifier, name, visible, legend in layers:
            self._add_layer(column, identifier, name, visible, legend)
        column.addStretch(1)
        self.area.setWidget(body)  # Deletes the previous one.
        self._body = body
        self._has_layers = bool(layers)
        self._arrange()

    def _add_layer(self, column, identifier, name, visible, legend):
        single = len(legend.items) == 1 and not legend.items[0].label
        box = QCheckBox(name)
        box.setChecked(visible)
        box.setProperty('plain', single)
        box.setToolTip('Mostrar ou ocultar no mapa')
        box.toggled.connect(lambda on: self.visibilityRequested.emit(identifier, on))
        row = QHBoxLayout()
        row.setContentsMargins(0, 3 if not single else 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(box, 1)
        if single:
            row.addWidget(self._picture(legend.items[0]))
        column.addLayout(row)
        if not visible:
            return
        for item in [] if single else legend.items:
            line = QHBoxLayout()
            line.setContentsMargins(20, 0, 0, 0)
            line.setSpacing(8)
            line.addWidget(self._picture(item))
            line.addWidget(_label(item.label), 1)
            column.addLayout(line)
        if legend.sizes:  # Side by side, as they are compared, each one over its value.
            title = _label(legend.size_title)
            title.setContentsMargins(20, 2, 0, 0)
            column.addWidget(title)
            sizes = QGridLayout()
            sizes.setContentsMargins(20, 0, 0, 2)
            sizes.setHorizontalSpacing(14)
            sizes.setVerticalSpacing(1)
            for position, item in enumerate(legend.sizes):
                sizes.addWidget(self._picture(item), 0, position, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
                sizes.addWidget(_label(item.label, wrap=False), 1, position, Qt.AlignmentFlag.AlignHCenter)
            sizes.setColumnStretch(len(legend.sizes), 1)
            column.addLayout(sizes)

    @staticmethod
    def _picture(item):
        label = QLabel()
        label.setPixmap(item.pixmap())
        label.setMinimumWidth(item.size[0])
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return label

    # ---------------------------------------------------------------- geometry
    @property
    def collapsed(self):
        """Until the user chooses, the legend is only open where there is room for it beside the map."""
        return self.canvas.width() < ROOMY if self._collapsed is None else self._collapsed

    def toggle(self):
        self._collapsed = not self.collapsed
        self._arrange()

    def _arrange(self):
        """As tall as its content, within the map."""
        opened = not self.collapsed
        self.fold.setText('–' if opened else '+')
        self.subtitle.setVisible(opened and bool(self.subtitle.text()))
        self.source.setVisible(opened and bool(self.source.text()))
        self.scenes.setVisible(self._has_scenes)
        self.area.setVisible(opened and self._has_layers)
        self.scenes.layout().activate()  # The new text is only measured now; without this the old height would remain.
        if self._body is not None:
            column, sides = self._body.layout(), (self.contentsMargins(), self.layout().contentsMargins())  # The frame and the layout.
            width = WIDTH - sum(margins.left() + margins.right() for margins in sides)
            content = column.heightForWidth(width) if column.hasHeightForWidth() else column.sizeHint().height()
            content += 4
            self.area.setFixedHeight(content)
            self.layout().activate()
            excess = self._height() - max(120, self.canvas.height() - 2 * MARGIN)
            if excess > 0:
                self.area.setFixedHeight(max(60, content - excess))
        self.layout().activate()
        self.resize(WIDTH, self._height())
        self._keep_inside()

    def _height(self):
        layout = self.layout()  # "Total" counts the frame: two pixels less of width can mean one more line of text.
        return layout.totalHeightForWidth(WIDTH) if layout.hasHeightForWidth() else layout.totalSizeHint().height()

    def _keep_inside(self):
        limit = self.canvas.rect()
        x = max(0, min(self._place.x(), limit.width() - self.width()))
        y = max(0, min(self._place.y(), limit.height() - 40))
        self.move(x, y)

    def showEvent(self, event):  # noqa: N802 - Qt API
        super().showEvent(event)
        self._arrange()  # The style, and with it the size of the texts, is applied when the card appears.

    def eventFilter(self, watched, event):  # noqa: N802 - Qt API
        if watched is self.canvas and event.type() == QEvent.Type.Resize and self.isVisible():
            QTimer.singleShot(0, self._arrange)
        return False

    def mousePressEvent(self, event):  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            self._grip = event.pos()
        event.accept()  # The map below must not pan.

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt API
        if self._grip is not None:
            self._place = self.pos() + event.pos() - self._grip
            self._keep_inside()
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt API
        self._grip = None
        self._place = self.pos()
        event.accept()

    def wheelEvent(self, event):  # noqa: N802 - Qt API
        event.accept()

    def mouseDoubleClickEvent(self, event):  # noqa: N802 - Qt API
        self.toggle()
        event.accept()
