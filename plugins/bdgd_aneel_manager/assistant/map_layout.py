"""Print layout of the assistant's map: title, map, legend, scale and sources.

The layout is an ordinary QGIS one, so the user can keep working on it.  With a
guided tour, each scene becomes a page.  Interface thread only.
"""
from __future__ import annotations

import time
from pathlib import Path

from qgis.core import (
    Qgis, QgsLayoutExporter, QgsLayoutItemLabel, QgsLayoutItemLegend, QgsLayoutItemMap, QgsLayoutItemPage, QgsLayoutItemPicture,
    QgsLayoutItemScaleBar, QgsLayoutPoint, QgsLayoutSize, QgsLegendStyle, QgsPrintLayout, QgsProject, QgsRectangle, QgsTextFormat,
    QgsUnitTypes,
)
from qgis.PyQt.QtCore import QRectF, Qt
from qgis.PyQt.QtGui import QColor, QFont
from qgis.PyQt.QtWidgets import QApplication

from .local_base import BaseError
from .map_data import slug

PAPERS = {'A4': (297, 210), 'A3': (420, 297)}
MARGIN, SIDE = 10, 66
MILLIMETRES = Qgis.LayoutUnit.Millimeters if hasattr(Qgis, 'LayoutUnit') else QgsUnitTypes.LayoutMillimeters
KILOMETRES = Qgis.DistanceUnit.Kilometers if hasattr(Qgis, 'DistanceUnit') else QgsUnitTypes.DistanceKilometers
POINTS = Qgis.RenderUnit.Points if hasattr(Qgis, 'RenderUnit') else QgsUnitTypes.RenderPoints


def _text(size, bold=False, shade='#0f2438'):
    style, font = QgsTextFormat(), QFont('Segoe UI')
    font.setBold(bold)
    style.setFont(font)
    style.setSize(size)
    style.setSizeUnit(POINTS)
    style.setColor(QColor(shade))
    return style


class _Page:
    def __init__(self, layout, services, index, width, height, title, text, extent, layers, theme):
        self.layout, self.services, self.width, self.height = layout, services, width, height
        self.top = layout.pageCollection().page(index).pos().y()
        head = 27 if services.subtitle else 21
        self._label(services.title or services.group_name, MARGIN, 7, width - 2 * MARGIN, 10, _text(18, True))
        if services.subtitle:
            self._label(services.subtitle, MARGIN, 16.5, width - 2 * MARGIN, 6, _text(10, shade='#3b4f66'))
        frame = QRectF(MARGIN, head, width - 2 * MARGIN - SIDE - 5, height - head - 15)
        chart = self._map(frame, extent, layers, theme)
        left, down = width - MARGIN - SIDE, head
        if title:
            down += self._label(title, left, down, SIDE, 6 * (1 + len(title) // 34), _text(12, True, '#084bb0')) + 1
        if text:
            down += self._label(text, left, down, SIDE, 4.4 * (1 + len(text) / 46), _text(9, shade='#3b4f66')) + 4
        self._legend(chart, layers, left, down)
        self._scale(chart, left, height - 30)
        arrow = QgsLayoutItemPicture(layout)
        arrow.setPicturePath(':/images/north_arrows/layout_default_north_arrow.svg')
        self._put(arrow, width - MARGIN - 10, height - 31, 10, 12)
        credit = '; '.join(filter(None, (services.source or 'Dados: BDGD, ANEEL', _basemap_credit(layers))))
        self._label(f'{credit}. Elaborado em {time.strftime("%d/%m/%Y")} com o Explorador BDGD.', MARGIN, height - 11, width - 2 * MARGIN, 5,
                    _text(7.5, shade='#64788f'))

    def _put(self, item, x, y, width, height):
        self.layout.addLayoutItem(item)
        item.attemptMove(QgsLayoutPoint(x, self.top + y, MILLIMETRES))
        item.attemptResize(QgsLayoutSize(width, height, MILLIMETRES))
        return item

    def _label(self, text, x, y, width, height, style):
        label = QgsLayoutItemLabel(self.layout)
        label.setText(text)
        label.setTextFormat(style)
        label.setMarginX(0)
        label.setMarginY(0)
        self._put(label, x, y, width, height)
        return height

    def _map(self, frame, extent, layers, theme):
        chart = QgsLayoutItemMap(self.layout)
        self._put(chart, frame.x(), frame.y(), frame.width(), frame.height())
        chart.setCrs(self.services._project_crs())
        chart.setBackgroundColor(QgsProject.instance().backgroundColor())
        if theme:
            chart.setFollowVisibilityPreset(True)
            chart.setFollowVisibilityPresetName(theme)
        else:
            chart.setKeepLayerSet(True)
            chart.setLayers(layers)
        chart.zoomToExtent(extent)
        # Not quite opaque: QGIS then exports the map as an image and the texts as text. A whole network drawn as
        # vectors makes a file of tens of megabytes that few programs open.
        chart.setItemOpacity(0.999)
        chart.setFrameEnabled(True)
        chart.setFrameStrokeColor(QColor('#b9c7d6'))
        return chart

    def _legend(self, chart, layers, x, y):
        legend = QgsLayoutItemLegend(self.layout)
        self.layout.addLayoutItem(legend)
        legend.setLinkedMap(chart)
        legend.setAutoUpdateModel(False)  # From now on it is an independent copy of the layer tree.
        root = legend.model().rootGroup()
        for node in list(root.children()):
            root.removeChildNode(node)
        shown = {identifier for identifier, *_ in self.services._entries()}
        for layer in layers:
            if layer.id() in shown:
                root.addLayer(layer)
        parts = getattr(Qgis, 'LegendComponent', None) or QgsLegendStyle
        for part, style in ((parts.Subgroup, _text(9, True)), (parts.SymbolLabel, _text(8.5, shade='#3b4f66'))):
            legend.rstyle(part).setTextFormat(style)
        legend.setSymbolWidth(6)
        legend.setWrapString('')
        legend.setBackgroundEnabled(False)
        legend.setResizeToContents(True)
        legend.adjustBoxSize()
        legend.attemptMove(QgsLayoutPoint(x - 2, self.top + y, MILLIMETRES))

    def _scale(self, chart, x, y):
        bar = QgsLayoutItemScaleBar(self.layout)
        self.layout.addLayoutItem(bar)
        bar.setLinkedMap(chart)
        bar.setStyle('Single Box')
        bar.applyDefaultSize(KILOMETRES)
        bar.setNumberOfSegments(2)
        bar.setNumberOfSegmentsLeft(0)
        bar.setHeight(1.6)
        bar.setTextFormat(_text(8, shade='#3b4f66'))
        bar.setUnitLabel(' km')
        bar.attemptMove(QgsLayoutPoint(x, self.top + y, MILLIMETRES))


def _basemap_credit(layers):
    credit = next((layer.customProperty('bdgd/credito') for layer in layers if layer.customProperty('bdgd/credito')), '')
    return f'mapa base: {credit}' if credit else ''


def export(services, values, folder):
    """Build the layout and save it; returns where the file is."""
    project, canvas = QgsProject.instance(), services._canvas()
    layers = [node.layer() for node in project.layerTreeRoot().findLayers() if node.layer() is not None and node.isVisible()]
    if canvas is None or not layers:
        raise BaseError('Não há camadas visíveis no mapa para exportar.')
    width, height = PAPERS[values.get('papel', 'A4')]
    if values.get('orientacao') == 'retrato':
        width, height = height, width
    kind, manager = values.get('formato', 'pdf'), project.layoutManager()
    name = f'BDGD · {services.title or services.group_name}'
    previous = manager.layoutByName(name)
    if previous is not None:
        manager.removeLayout(previous)
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(name)
    size = QgsLayoutSize(width, height, MILLIMETRES)
    layout.pageCollection().page(0).setPageSize(size)
    scenes = services.scenes if values.get('com_roteiro') else []
    pages = [('', '', QgsRectangle(canvas.extent()), layers, '')]
    if scenes:
        base = [layer for layer in layers if layer.customProperty('bdgd/mapa_base')]
        whole = services.extent_of(services._map_layers())
        pages = []
        for scene in scenes:
            chosen = [layer for layer in services._map_layers() if layer.id() in scene['camadas']]  # From top to bottom.
            extent = services.scene_extent(scene) or whole
            extent = QgsRectangle(extent)
            extent.scale(1.12)
            pages.append((scene['titulo'], scene['texto'], extent, chosen + base, scene.get('tema', '')))
    for _ in pages[1:]:
        page = QgsLayoutItemPage(layout)
        page.setPageSize(size)
        layout.pageCollection().addPage(page)
    for index, page in enumerate(pages):
        _Page(layout, services, index, width, height, *page)
    if not manager.addLayout(layout):
        raise BaseError('O QGIS não conseguiu criar o layout de impressão.')
    path = _free_path(Path(folder), slug(services.title or services.group_name), kind)
    exporter = QgsLayoutExporter(layout)
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        if kind == 'pdf':
            settings = QgsLayoutExporter.PdfExportSettings()
            settings.dpi = 200
            result = exporter.exportToPdf(str(path), settings)
        else:
            settings = QgsLayoutExporter.ImageExportSettings()
            settings.dpi = 200
            result = exporter.exportToImage(str(path), settings)
    finally:
        QApplication.restoreOverrideCursor()
    code = getattr(QgsLayoutExporter, 'ExportResult', QgsLayoutExporter)
    if result != code.Success:
        raise BaseError(f'O arquivo não pôde ser gravado em {path.parent}. Verifique o espaço livre e a permissão.')
    return {'path': str(path), 'layout': name, 'pages': len(pages)}


def _free_path(folder, name, extension):
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise BaseError(f'A pasta {folder} não pôde ser criada.') from None
    path, suffix = folder / f'{name}.{extension}', 2
    while path.exists():
        path, suffix = folder / f'{name}_{suffix}.{extension}', suffix + 1
    return path
