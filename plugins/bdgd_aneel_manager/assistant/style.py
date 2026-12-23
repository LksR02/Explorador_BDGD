"""Qt style of the assistant panel, built on the plugin's own colour tokens."""
from string import Template

from .. import theme

# "@" is the container of each rule, so QGIS itself is never restyled, and
# "$NAME" is a colour from ``theme``.
_RULES = '''
@ {background:$CANVAS;}
@ QLabel {color:$INK_SOFT; background:transparent;}
@ QFrame#header, @ QFrame#footer {background:$SURFACE; border:0;}
@ QFrame#header {border-bottom:1px solid $LINE;}
@ QToolButton#pill {background:$CANVAS; color:$INK; border:1px solid $LINE_STRONG; border-radius:12px;
    min-height:17px; padding:4px 11px; font-weight:600;}
@ QToolButton#pill:hover {background:$ACCENT_SOFT; border-color:$ACCENT; color:$ACCENT_DARK;}
@ QToolButton#pill[pending="true"] {background:#fff3dc; border-color:#e0b25a; color:#7a4700;}
@ QToolButton#pill::menu-indicator {image:none; width:0;}
@ QToolButton#plain {background:transparent; color:$INK_SOFT; border:1px solid transparent; border-radius:6px; padding:1px 6px 3px 6px;
    font-size:17px; font-weight:600; min-width:14px;}
@ QToolButton#plain:hover {background:$CANVAS; border-color:$LINE; color:$ACCENT_DARK;}
@ QToolButton#plain::menu-indicator {image:none; width:0;}
@ QToolButton#link, @ QPushButton#link {background:transparent; border:0; color:$ACCENT_DARK; padding:2px 4px; font-weight:600;}
@ QToolButton#link:hover, @ QPushButton#link:hover {color:$ACCENT; text-decoration:underline;}
@ QScrollArea {background:transparent; border:0;}
@ QWidget#messages {background:transparent;}
@ QFrame#question {background:$ACCENT_SOFT; border:0; border-radius:12px;}
@ QFrame#question QLabel {color:$INK;}
@ QFrame#answer {background:$SURFACE; border:1px solid $LINE; border-radius:12px;}
@ QTextBrowser {background:transparent; color:$INK; border:0; selection-background-color:#bcd6ff; selection-color:$INK;}
@ QLabel#small {color:$MUTED; font-size:11px;}
@ QLabel#strong {color:$INK; font-weight:700;}
@ QLabel#title {color:$INK; font-size:16px; font-weight:700;}
@ QFrame#composer {background:$SURFACE; border:1px solid $LINE_STRONG; border-radius:12px;}
@ QFrame#composer[focused="true"] {border:1px solid $ACCENT;}
@ QFrame#composer QPlainTextEdit {background:transparent; color:$INK; border:0; padding:2px;}
@ QPushButton {background:$SURFACE; color:#1d3a58; border:1px solid $LINE_STRONG; border-radius:6px; padding:6px 12px;}
@ QPushButton:hover {background:$ACCENT_SOFT; border-color:$ACCENT;}
@ QPushButton:disabled {background:#eef1f5; color:#8a99aa; border-color:$LINE;}
@ QPushButton#primaryAction {background:$ACCENT; color:white; border:1px solid $ACCENT; font-weight:700;}
@ QPushButton#primaryAction:hover {background:$ACCENT_DARK; border-color:$ACCENT_DARK;}
@ QPushButton#primaryAction:disabled {background:#c9d6e6; border-color:#c9d6e6; color:white;}
@ QPushButton#stopAction {background:$SURFACE; color:#b42318; border:1px solid #f0b4ae; font-weight:700;}
@ QPushButton#stopAction:hover {background:#fde8e6; border-color:#b42318;}
@ QPushButton#dark {background:#111111; color:white; border:1px solid #111111; border-radius:8px; padding:9px 18px; font-weight:600;}
@ QPushButton#dark:hover {background:#2b2b2b;}
@ QPushButton#dark:disabled {background:#8d8d8d; border-color:#8d8d8d;}
@ QPushButton#suggestion {background:$SURFACE; color:$INK; border:1px solid $LINE; border-radius:10px; padding:9px 12px; text-align:left;}
@ QPushButton#suggestion:hover {border-color:$ACCENT; background:$ACCENT_SOFT;}
@ QPushButton#mode {background:transparent; border:0; border-radius:6px; padding:3px 9px; color:$MUTED; font-weight:600;}
@ QPushButton#mode:hover {color:$ACCENT_DARK;}
@ QPushButton#mode:checked {background:$ACCENT_SOFT; color:$ACCENT_DARK;}
@ QPushButton#choice {background:$SURFACE; color:$INK_SOFT; border:1px solid $LINE; border-radius:8px; padding:9px 12px; text-align:left; font-weight:600;}
@ QPushButton#choice:hover {border-color:$ACCENT;}
@ QPushButton#choice:checked {background:$ACCENT_SOFT; border-color:$ACCENT; color:$ACCENT_DARK;}
@ QToolButton#collapseHeader {background:transparent; border:0; color:$INK_SOFT; font-weight:600; padding:2px 0;}
@ QToolButton#collapseHeader:hover {color:$ACCENT_DARK;}
@ QFrame#segmented {background:$CANVAS; border:1px solid $LINE; border-radius:9px;}
@ QPushButton#segment {background:transparent; border:1px solid transparent; border-radius:7px; padding:6px 13px; color:$INK_SOFT; font-weight:600;}
@ QPushButton#segment:hover {background:#e4ebf3;}
@ QPushButton#segment:checked {background:$SURFACE; color:$ACCENT_DARK; border:1px solid $LINE_STRONG;}
@ QFrame#notice {background:$SURFACE; border:1px solid $LINE; border-radius:10px;}
@ QFrame#inline {background:transparent; border:0;}
@ QFrame#answer[tone="danger"] {background:#fff6f5; border-color:#f0b4ae;}
@ QFrame#answer[tone="warning"] {background:#fffaf0; border-color:#ecd29a;}
@ QPlainTextEdit#code {background:#0f1d2c; color:#d5e2f0; border:0; border-radius:8px; padding:7px;
    font-family:'Cascadia Mono','Consolas','DejaVu Sans Mono',monospace; font-size:11px;}
@ QLineEdit, @ QComboBox {background:white; color:#203a55; border:1px solid $LINE_STRONG; border-radius:6px; padding:5px 8px; min-height:20px;}
@ QLineEdit:focus, @ QComboBox:focus {border:1px solid $ACCENT;}
@ QComboBox::drop-down {border:0; width:22px;}
@ QCheckBox {color:$INK; spacing:7px;}
@ QTreeWidget::item {padding:4px 2px;}
@ QTableView, @ QTreeWidget {background:white; alternate-background-color:#f6f9fc; color:#203a55; gridline-color:#edf1f6;
    border:1px solid $LINE; border-radius:8px; selection-background-color:#d7e6ff; selection-color:$INK;}
@ QHeaderView::section {background:#f3f6fa; color:$INK_SOFT; padding:5px 7px; border:0; border-bottom:1px solid $LINE; font-weight:600;}
@ QProgressBar {background:#e5ebf2; border:0; border-radius:4px; min-height:8px; max-height:8px; color:transparent;}
@ QProgressBar::chunk {background:$ACCENT; border-radius:4px;}
@ QScrollBar:vertical {background:transparent; width:10px; margin:2px;}
@ QScrollBar::handle:vertical {background:#c4d0dd; border-radius:4px; min-height:30px;}
@ QScrollBar:horizontal {background:transparent; height:10px; margin:2px;}
@ QScrollBar::handle:horizontal {background:#c4d0dd; border-radius:4px; min-width:30px;}
@ QScrollBar::add-line, @ QScrollBar::sub-line {width:0; height:0;}
@ QScrollBar::add-page, @ QScrollBar::sub-page {background:transparent;}
'''


def _style(container):
    return Template(_RULES.replace('@', container)).substitute(vars(theme))


PANEL_STYLE = _style('QWidget#BdgdAssistant')
DIALOG_STYLE = _style('QDialog#BdgdAssistantDialog')
