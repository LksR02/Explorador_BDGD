"""Shows query results on the QGIS map.

Runs in two halves: geometries are read in the worker thread and the layer is
created in the interface thread, the only one allowed to touch the project.
"""
from __future__ import annotations

import re
import struct
import threading

from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsFillSymbol, QgsGeometry,
    QgsGraduatedSymbolRenderer, QgsLineSymbol, QgsMarkerSymbol, QgsProject, QgsRendererRange,
    QgsSingleSymbolRenderer, QgsVectorLayer, QgsWkbTypes,
)
from qgis.PyQt.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import QCheckBox, QMessageBox

from .charts import format_number, number
from .local_base import BaseError, Cancelled

GROUP = 'Assistente BDGD'
GEOGRAPHIC = 'EPSG:4674'  # SIRGAS 2000, the reference system of the BDGD.
RAMP = ('#9dc8f7', '#6aabf1', '#338ced', '#1b64be', '#0e3d7e')  # One hue, light to dark.
SINGLE = '#0b62e0'
APPROVAL_SECONDS = 225  # Below the time external AI programs wait for an answer.


class InterfaceCalls(QObject):
    """Runs a function in the interface thread and waits for its result."""

    _requested = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._closed = threading.Event()
        self._requested.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def close(self):
        """Release whoever is waiting; used when the plugin is unloaded."""
        self._closed.set()

    def run(self, function, timeout=60):
        if QThread.currentThread() == self.thread():
            return function()
        box, done = {}, threading.Event()
        self._requested.emit((function, box, done))
        for _ in range(int(timeout / 0.1)):
            if done.wait(0.1):
                break
            if self._closed.is_set():
                raise Cancelled()
        if 'error' in box:
            raise box['error']
        if 'value' not in box:
            raise BaseError('O QGIS está ocupado e não respondeu a tempo. Tente novamente.')
        return box['value']

    @staticmethod
    def _run(request):
        function, box, done = request
        try:
            box['value'] = function()
        except Exception as error:
            box['error'] = error if isinstance(error, BaseError) else BaseError('O QGIS não conseguiu criar a camada.')
        finally:
            done.set()


class MapServices:
    """The map operations offered to the assistant's tools."""

    def __init__(self, iface, calls):
        self.iface, self.calls, self._approved = iface, calls, set()

    def show_on_map(self, engine, schema, table, stored, position, values, cancelled):
        codes = [row[position] for row in stored.data.rows if row[position] is not None]
        places = engine.locate(schema, table.name, codes)
        if not places.found:
            raise BaseError(f'Nenhum dos códigos do resultado foi localizado na tabela {table.name}.')
        geometries = _read_geometries(engine, schema, places, cancelled)
        color = stored.column(values['coluna_valor']) if values.get('coluna_valor') else None
        return self.calls.run(lambda: self._add_layer(engine.bases[schema], table, stored, position, color, values['titulo'],
                                                      geometries))

    def _add_layer(self, base, table, stored, position, color, title, geometries):
        kinds = [_kind(items[0]) for items in geometries.values()]
        kind = max(set(kinds), key=kinds.count)
        columns = _field_names(stored.data.columns)
        types = ['double' if any(number(row[i]) is not None for row in stored.data.rows)
                 and all(row[i] is None or number(row[i]) is not None for row in stored.data.rows) else 'string'
                 for i in range(len(columns))]
        fields = '&'.join(f'field={column}:{kind_}' for column, kind_ in zip(columns, types))
        layer = QgsVectorLayer(f'Multi{kind}?crs={GEOGRAPHIC}&{fields}', title, 'memory')
        if not layer.isValid():
            raise BaseError('O QGIS não conseguiu criar a camada.')
        features = []
        for row in stored.data.rows:
            parts = geometries.get(row[position])
            if not parts:
                continue
            geometry = QgsGeometry.collectGeometry(parts)
            geometry.convertToMultiType()
            feature = QgsFeature(layer.fields())
            feature.setAttributes([str(value) if kind_ == 'string' and value is not None else value
                                   for value, kind_ in zip(row, types)])
            feature.setGeometry(geometry)
            features.append(feature)
        layer.dataProvider().addFeatures(features)
        layer.updateExtents()
        _style(layer, kind, columns[color] if color is not None else None,
               [number(row[color]) for row in stored.data.rows] if color is not None else [])
        layer.setCustomProperty('bdgd/assistente_sql', stored.data.sql)
        layer.setAbstract(f'{stored.purpose}\nBase: {base.name}. Elementos: {table.name}.\n'
                          f'Camada criada pelo Assistente BDGD a partir da consulta:\n{stored.data.sql}')
        self._insert(layer)
        located = {row[position] for row in stored.data.rows if row[position] in geometries}
        missing = len({row[position] for row in stored.data.rows if row[position] is not None}) - len(located)
        return {'name': title, 'features': len(features), 'missing': missing, 'layer_id': layer.id()}

    def _insert(self, layer):
        project = QgsProject.instance()
        empty = not project.mapLayers()
        root = project.layerTreeRoot()
        group = root.findGroup(GROUP) or root.insertGroup(0, GROUP)
        project.addMapLayer(layer, False)
        group.insertLayer(0, layer)
        if empty:
            project.setCrs(QgsCoordinateReferenceSystem(GEOGRAPHIC))
        self.zoom(layer)

    def zoom(self, layer):
        canvas = self.iface.mapCanvas() if self.iface else None
        if canvas is None:
            return
        extent = QgsGeometry.fromRect(layer.extent())
        extent.transform(QgsCoordinateTransform(layer.crs(), canvas.mapSettings().destinationCrs(), QgsProject.instance()))
        box = extent.boundingBox()
        if box.width() == 0 and box.height() == 0:
            box.grow(0.005 if canvas.mapSettings().destinationCrs().isGeographic() else 500)
        box.scale(1.15)
        canvas.setExtent(box)
        canvas.refresh()

    def refresh_layers(self, schema):
        """Show in the open layers what changed in a dev copy."""
        def refresh():
            for layer in QgsProject.instance().mapLayers().values():
                if layer.customProperty('bdgd/schema') == schema and not layer.isEditable():
                    layer.dataProvider().reloadData()
                    layer.updateFields()
                    layer.triggerRepaint()

        self.calls.run(refresh)

    def approve_change(self, schema, purpose, sql, rows, origin):
        """Ask the user, in the interface thread, before anything is written."""
        if schema in self._approved:
            return True
        return self.calls.run(lambda: self._ask(schema, purpose, sql, rows, origin), timeout=APPROVAL_SECONDS + 15)

    def _ask(self, schema, purpose, sql, rows, origin):
        box = QMessageBox(self.iface.mainWindow() if self.iface else None)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle('Aprovar alteração na versão dev')
        box.setTextFormat(Qt.TextFormat.PlainText)
        who = 'O assistente' if origin == 'chat' else 'Outro programa de IA (MCP)'
        size = '' if rows is None else f'\nLinhas atingidas: {rows:,}.'.replace(',', '.')
        box.setText(f'{who} quer alterar {schema}:\n{purpose}{size}')
        box.setInformativeText('A versão original não muda, e a dev pode ser refeita a partir dela.\n\n'
                               + (sql if len(sql) <= 1200 else sql[:1200] + '…'))
        box.setDetailedText(sql)
        always = QCheckBox('Aprovar as próximas alterações nesta base até fechar o QGIS')
        box.setCheckBox(always)
        apply = box.addButton('Gravar na dev', QMessageBox.ButtonRole.AcceptRole)
        refuse = box.addButton('Não gravar', QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(refuse)
        limit = QTimer(box, singleShot=True, interval=APPROVAL_SECONDS * 1000)
        limit.timeout.connect(box.reject)  # An answer after the AI gave up would do nothing.
        limit.start()
        box.exec()
        approved = box.clickedButton() is apply
        if approved and always.isChecked():
            self._approved.add(schema)
        box.deleteLater()
        return approved

    def zoom_to(self, layer_id):
        layer = QgsProject.instance().mapLayer(layer_id)
        if layer is not None:
            self.zoom(layer)
        return layer is not None


def _kind(geometry):
    """``Point``, ``LineString`` or ``Polygon``, for single and multi geometries."""
    return QgsWkbTypes.displayString(QgsWkbTypes.flatType(QgsWkbTypes.singleType(geometry.wkbType())))


def _field_names(columns):
    """Names accepted by every format the user may export the layer to."""
    names = []
    for column in columns:
        base = re.sub(r'\W+', '_', str(column)).strip('_') or 'coluna'
        name, suffix = base, 2
        while name.lower() in {item.lower() for item in names}:
            name, suffix = f'{base}_{suffix}', suffix + 1
        names.append(name)
    return names


def _geometry(wkb):
    geometry = QgsGeometry()
    geometry.fromWkb(bytes(wkb))
    return geometry


def _read_geometries(engine, schema, places, cancelled):
    """``{code: [QgsGeometry, …]}`` in geographic coordinates."""
    if places.kind == 'ponto':
        return {code: [_geometry(struct.pack('<BIdd', 1, 1, lon, lat)) for lon, lat in dict.fromkeys(items)]
                for code, items in places.found.items()}
    if places.kind == 'wkb':
        return {code: [_geometry(wkb) for wkb in items] for code, items in places.found.items()}
    from osgeo import gdal, osr

    dataset = gdal.OpenEx(str(engine.bases[schema].gdb), gdal.OF_VECTOR | gdal.OF_READONLY, allowed_drivers=['OpenFileGDB'])
    layer = dataset.GetLayerByName(places.layer) if dataset else None
    if layer is None:
        raise BaseError('A geodatabase não pôde ser aberta para desenhar o mapa.')
    from .local_base import _to_geographic
    transform, geometries = _to_geographic(osr, layer.GetSpatialRef()), {}
    for number_, (code, identifiers) in enumerate(places.found.items()):
        if number_ % 200 == 0 and cancelled():
            raise Cancelled()
        for identifier in identifiers:
            feature = layer.GetFeature(identifier)
            source = feature.GetGeometryRef() if feature else None
            if source is None or source.IsEmpty():
                continue
            source = source.GetLinearGeometry()
            source.FlattenTo2D()
            if transform is not None:
                source.Transform(transform)
            geometries.setdefault(code, []).append(_geometry(source.ExportToIsoWkb()))
    if not geometries:
        raise BaseError('Os elementos do resultado não têm geometria nesta base.')
    return geometries


def _symbol(kind, color, size=1.0):
    if kind == 'Point':
        return QgsMarkerSymbol.createSimple({'name': 'circle', 'color': color, 'size': str(2.6 * size),
                                             'outline_color': '#ffffff', 'outline_width': '0.3'})
    if kind == 'LineString':
        return QgsLineSymbol.createSimple({'color': color, 'width': str(0.7 * size), 'capstyle': 'round'})
    red, green, blue = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return QgsFillSymbol.createSimple({'color': f'{red},{green},{blue},150', 'outline_color': '#ffffff', 'outline_width': '0.3'})


def _style(layer, kind, column, values):
    """One colour, or five quantile classes from light to dark."""
    present = sorted(value for value in values if value is not None)
    if column is None or len(set(present)) < 2:
        layer.setRenderer(QgsSingleSymbolRenderer(_symbol(kind, SINGLE)))
        return
    classes = min(len(RAMP), len(set(present)))
    limits = [present[0]] + [present[min(len(present) - 1, round(i * len(present) / classes))] for i in range(1, classes)] + [present[-1]]
    limits = list(dict.fromkeys(limits))
    if len(limits) == 2:
        limits.insert(1, (limits[0] + limits[1]) / 2)
    colors = RAMP[-(len(limits) - 1):]
    ranges = [QgsRendererRange(low, high, _symbol(kind, colors[i], 0.9 + 0.12 * i), f'{format_number(low)} a {format_number(high)}')
              for i, (low, high) in enumerate(zip(limits, limits[1:]))]
    layer.setRenderer(QgsGraduatedSymbolRenderer(column, ranges))
