"""Asked after a download: keep the base local or import it into PostgreSQL."""
from __future__ import annotations

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .theme import WORKSPACE_STYLE
from .ui_kit import Badge, Card, hint


class DestinationDialog(QDialog):
    """``choice`` is ``local``, ``import``, ``open`` or empty; ``imported`` maps base name to its schemas."""

    def __init__(self, names, imported, profile_title, parent=None):
        super().__init__(parent)
        self.choice = ""
        self.setObjectName("BdgdWorkspace")
        self.setStyleSheet(WORKSPACE_STYLE)
        self.setWindowTitle("Usar a base")
        self.setMinimumWidth(620)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)
        readable = ", ".join(name.replace("_", " ") for name in names)
        title = QLabel(f"Como usar {readable}?")
        title.setObjectName("pageTitle")
        title.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(hint("A IA do assistente e o MCP consultam a base nas duas opções, junto com todas as outras que você tem."))

        existing = [name for name in names if name in imported]
        everything = len(existing) == len(names)
        card = Card("PostgreSQL com PostGIS", "Duas versões de cada base: a original, protegida contra mudanças, e a dev, "
                    "para editar no QGIS ou pedir alterações à IA. Mapa por temas e análises funcionam nas duas.")
        if existing:
            card.add_header_widget(Badge("Já importada" if everything else f"{len(existing)} já importada(s)", "success"))
        row = QHBoxLayout()
        if everything:
            row.addWidget(self._button("Abrir no PostgreSQL", "open", primary=True))
            row.addWidget(self._button("Atualizar a original", "import"))
            row.addStretch(1)
            card.add(row)
            card.add(hint("Atualizar importa de novo a original a partir do arquivo baixado e mantém a dev como está."))
        else:
            row.addWidget(self._button("Importar para o PostgreSQL", "import", primary=True))
            row.addStretch(1)
            card.add(row)
        root.addWidget(card)

        card = Card("Local, direto do arquivo", "Abre a geodatabase baixada, somente leitura, sem usar o banco. A IA consulta por um índice criado ao lado do arquivo.")
        self.on_map = QCheckBox(f"Adicionar as camadas ao mapa ({profile_title})")
        self.on_map.setChecked(True)
        card.add(self.on_map)
        row = QHBoxLayout()
        row.addWidget(self._button("Usar localmente", "local"))
        row.addStretch(1)
        card.add(row)
        root.addWidget(card)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self._button("Agora não", ""))
        root.addLayout(row)

    def _button(self, text, choice, primary=False):
        button = QPushButton(text)
        button.setAutoDefault(False)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary:
            button.setObjectName("primaryAction")
        button.clicked.connect(lambda *_: self._choose(choice))
        return button

    def _choose(self, choice):
        self.choice = choice
        self.accept() if choice else self.reject()
