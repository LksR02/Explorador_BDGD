"""What each colour, shape and size of a layer means, as small pictures and texts.

Shown over the map and in the chat.  Interface thread only.
"""
from __future__ import annotations

import base64
import math
from dataclasses import dataclass, field

from qgis.core import (
    QgsHeatmapRenderer, QgsInvertedPolygonRenderer, QgsPointClusterRenderer, QgsProperty, QgsRenderContext, QgsSingleSymbolRenderer, QgsSymbol,
)
from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from qgis.PyQt.QtGui import QImage, QLinearGradient, QPainter, QPixmap, QPolygonF

from .charts import format_number

SCALE = 2.0  # Pictures are drawn at twice their size, for sharp screens.
PIXELS_PER_MM = 96 / 25.4
MAX_ITEMS = 12


@dataclass
class LegendItem:
    label: str
    image: QImage

    @property
    def size(self):
        return round(self.image.width() / SCALE), round(self.image.height() / SCALE)

    def pixmap(self):
        result = QPixmap.fromImage(self.image)
        result.setDevicePixelRatio(SCALE)
        return result

    def data_uri(self):
        content = QByteArray()
        buffer = QBuffer(content)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self.image.save(buffer, 'PNG')
        buffer.close()
        return 'data:image/png;base64,' + base64.b64encode(bytes(content)).decode('ascii')


@dataclass
class Legend:
    """Entries of one layer; a single unnamed entry stands for the layer itself."""
    items: list = field(default_factory=list)
    sizes: list = field(default_factory=list)
    size_title: str = ''


def legend(layer):
    """Legend of a vector layer, or None when it has nothing to show."""
    renderer = layer.renderer() if hasattr(layer, 'renderer') else None
    if renderer is None or not hasattr(renderer, 'legendSymbolItems'):
        return None
    if isinstance(renderer, QgsInvertedPolygonRenderer):
        renderer = renderer.embeddedRenderer()
    if isinstance(renderer, QgsPointClusterRenderer):
        renderer = renderer.embeddedRenderer()
    if isinstance(renderer, QgsHeatmapRenderer):
        return Legend([LegendItem('menos → mais', _gradient(renderer.colorRamp()))])
    result = Legend()
    if isinstance(renderer, QgsSingleSymbolRenderer):
        entries = [('', renderer.symbol().clone())]
    else:  # Each symbol belongs to its item, which only lives inside this expression: keep copies.
        entries = [(item.label(), item.symbol().clone()) for item in renderer.legendSymbolItems()
                   if item.symbol() is not None and item.ruleKey()]  # Without a key: the reference sizes, treated below.
    for label, symbol in entries[:MAX_ITEMS]:
        result.items.append(LegendItem(label if len(entries) > 1 else '', picture(symbol)))
    if len(entries) > MAX_ITEMS:
        result.items.append(LegendItem(f'e mais {len(entries) - MAX_ITEMS}', _blank(22, 14)))
    size = str(layer.customProperty('bdgd/tamanho_por') or '').split('|')
    if len(size) == 7 and entries:
        result.size_title = size[5] or f'Tamanho: {size[0].strip(chr(34))}'
        result.sizes = _sizes(entries[0][1], *map(float, (*size[1:4], size[6])), size[4])
    return result


def reference_values(low, top):
    """Up to three round values between the smallest and the largest, for legends of size."""
    from .map_style import _nice
    values = []
    for value in (top, math.sqrt(max(low, top / 400) * top), low):
        rounded = _nice(value, False)
        if rounded > 0 and rounded not in values and rounded <= top:
            values.append(rounded)
    return values


def _sizes(symbol, top, smallest, largest, low, unit):
    items, point = [], symbol.type() == _type('Marker')
    for value in reference_values(low, top):
        size = smallest + (largest - smallest) * (value / top) ** (0.5 if point else 0.7)
        items.append(LegendItem(f'{format_number(value)}{" " + unit if unit else ""}', picture(symbol, size)))
    return items


def _type(name):
    from qgis.core import Qgis
    return getattr(Qgis.SymbolType, name) if hasattr(Qgis, 'SymbolType') else getattr(QgsSymbol, name)


def _blank(width, height):
    image = QImage(int(width * SCALE), int(height * SCALE), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    return image


def picture(symbol, size=None):
    """One symbol drawn as it appears on the map; ``size`` in millimetres replaces its own."""
    symbol = symbol.clone()
    marker, line = symbol.type() == _type('Marker'), symbol.type() == _type('Line')
    width, height = 24, 15
    if marker:
        symbol.setDataDefinedSize(QgsProperty())
        symbol.setSize(size if size else min(max(symbol.size(), 2.2), 4.4))
        side = symbol.size() * PIXELS_PER_MM + 3
        width, height = max(width, side), max(height, side)
    elif line:
        symbol.setDataDefinedWidth(QgsProperty())
        symbol.setWidth(size if size else min(max(symbol.width(), 0.5), 2.2))
    image = _blank(width, height)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    context = QgsRenderContext.fromQPainter(painter)
    context.setScaleFactor(PIXELS_PER_MM * SCALE)
    context.setFlag(_flag('Antialiasing'), True)
    w, h = image.width(), image.height()
    symbol.startRender(context)
    if marker:
        symbol.renderPoint(QPointF(w / 2, h / 2), None, context)
    elif line and size:
        symbol.renderPolyline(QPolygonF([QPointF(3, h / 2), QPointF(w - 3, h / 2)]), None, context)
    elif line:
        symbol.renderPolyline(QPolygonF([QPointF(3, h * 0.72), QPointF(w * 0.4, h * 0.36), QPointF(w * 0.62, h * 0.62), QPointF(w - 3, h * 0.28)]),
                              None, context)
    else:
        box = QRectF(3, 3, w - 6, h - 6)
        symbol.renderPolygon(QPolygonF([box.topLeft(), box.topRight(), box.bottomRight(), box.bottomLeft(), box.topLeft()]), None, None, context)
    symbol.stopRender(context)
    painter.end()
    return image


def _flag(name):
    from qgis.core import Qgis
    return getattr(Qgis.RenderContextFlag, name) if hasattr(Qgis, 'RenderContextFlag') else getattr(QgsRenderContext, name)


def _gradient(colors):
    image = _blank(72, 12)
    painter = QPainter(image)
    fade = QLinearGradient(0, 0, image.width(), 0)
    for step in range(11):
        fade.setColorAt(step / 10, colors.color(step / 10))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fade)
    painter.drawRoundedRect(QRectF(0, 0, image.width(), image.height()), 5, 5)
    painter.end()
    return image
