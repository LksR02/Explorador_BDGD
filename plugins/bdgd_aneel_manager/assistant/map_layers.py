"""The assistant's hand on the QGIS map: layers, order, base map, scenes and views.

Data is prepared in the worker thread (``map_data``); everything here runs in
the interface thread, the only one allowed to touch the project, and is reached
through :class:`InterfaceCalls`.
"""
from __future__ import annotations

import json
import re
import threading
from urllib.parse import quote

from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsMapRendererParallelJob, QgsMapSettings, QgsMapThemeCollection,
    QgsProject, QgsRasterLayer, QgsRectangle, QgsVectorLayer,
)
from qgis.PyQt.QtCore import QBuffer, QByteArray, QEventLoop, QIODevice, QObject, QSize, Qt, QThread, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QPainter

from .basemaps import answering
from .local_base import BaseError, Cancelled
from .map_legend import legend
from .map_style import apply_labels, apply_style, color, describe_labels, describe_style, expression, kind_of
from .map_vocabulary import BASEMAPS

GROUP = 'Assistente BDGD'
MINE, BASEMAP, HIDDEN = 'bdgd/assistente', 'bdgd/mapa_base', 'bdgd/fora_da_legenda'
GEOGRAPHIC, MERCATOR = 'EPSG:4674', 'EPSG:3857'  # SIRGAS 2000, used by the BDGD, and the system of web maps.
STATE = ('ExploradorBDGD', 'mapa')
BACKUP_STYLE = 'Antes do assistente'
SNAPSHOT_SECONDS = 25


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
        return self._wait(lambda finish: finish(function()), timeout)

    def run_async(self, start, timeout):
        """``start(finish)`` begins something in the interface thread; ``finish(value)`` ends the wait."""
        if QThread.currentThread() != self.thread():
            return self._wait(start, timeout)
        box, loop = [], QEventLoop()
        start(lambda value: (box.append(value), loop.quit()))
        if not box:
            QTimer.singleShot(int(timeout * 1000), loop.quit)
            loop.exec()
        if not box:
            raise BaseError('O QGIS está ocupado e não respondeu a tempo. Tente novamente.')
        return box[0]

    def _wait(self, start, timeout):
        box, done = {}, threading.Event()

        def finish(value):
            box['value'] = value
            done.set()

        self._requested.emit((start, finish, box, done))
        for _ in range(int(timeout / 0.05)):
            if done.wait(0.05):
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
        start, finish, box, done = request
        try:
            start(finish)
        except Exception as error:
            box['error'] = error if isinstance(error, (BaseError, Cancelled)) else BaseError(
                f'O QGIS não conseguiu fazer isso no mapa ({type(error).__name__}: {str(error)[:200]}).')
            done.set()


class MapServices(QObject):
    """The map operations offered to the assistant's tools and to the chat panel."""
    changed = pyqtSignal()  # Layers, legend, scenes or title of the assistant's map.

    def __init__(self, iface, calls, database_uri=lambda: '', parent=None, carto_key=lambda: ''):
        super().__init__(parent)
        self.iface, self.calls, self.database_uri, self.carto_key = iface, calls, database_uri, carto_key
        self._aliases, self._counter, self._card, self._job = {}, 0, None, None
        self._reset()
        self._later = QTimer(self, singleShot=True, interval=120)
        self._later.timeout.connect(self._refresh)
        project = QgsProject.instance()
        project.layerTreeRoot().visibilityChanged.connect(self._schedule)
        project.layersRemoved.connect(self._schedule)
        project.readProject.connect(self._restore)
        project.cleared.connect(self._cleared)
        self._restore()

    def close(self):
        """Take the card off the map; the layers stay in the project."""
        project = QgsProject.instance()
        for signal, slot in ((project.layerTreeRoot().visibilityChanged, self._schedule), (project.layersRemoved, self._schedule),
                             (project.readProject, self._restore), (project.cleared, self._cleared)):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._later.stop()
        if self._job is not None:
            self._job.cancelWithoutBlocking()
        if self._card is not None:
            self._card.deleteLater()
            self._card = None

    # ----------------------------------------------------------- map in progress
    def _reset(self):
        self.title = self.subtitle = self.source = ''
        self.scenes, self.scene, self.show_legend, self.group_name = [], -1, False, GROUP

    def _cleared(self):
        self._reset()
        self._aliases.clear()
        self._schedule()

    def _save(self):
        """Kept in the project, so that title, legend and scenes return with it."""
        QgsProject.instance().writeEntry(*STATE, json.dumps({
            'titulo': self.title, 'subtitulo': self.subtitle, 'fonte': self.source, 'grupo': self.group_name,
            'legenda': self.show_legend, 'cenas': self.scenes}, ensure_ascii=False))

    def _restore(self, *_):
        self._reset()
        text, found = QgsProject.instance().readEntry(*STATE, '')
        try:
            saved = json.loads(text) if found and text else {}
        except ValueError:
            saved = {}
        if saved:
            self.title, self.subtitle, self.source = (str(saved.get(key, '')) for key in ('titulo', 'subtitulo', 'fonte'))
            self.group_name, self.show_legend = saved.get('grupo') or GROUP, bool(saved.get('legenda'))
            self.scenes = [scene for scene in saved.get('cenas', []) if isinstance(scene, dict)]
        self._schedule()

    def _schedule(self, *_):
        self._later.start()

    def _refresh(self):
        self._draw_card()
        self.changed.emit()

    # ------------------------------------------------------------ finding layers
    @staticmethod
    def _layers():
        """Every layer of the project from top to bottom."""
        root = QgsProject.instance().layerTreeRoot()
        return [node.layer() for node in root.findLayers() if node.layer() is not None]

    def _alias(self, layer):
        if layer.id() not in self._aliases:
            self._counter += 1
            self._aliases[layer.id()] = f'C{self._counter}'
        return self._aliases[layer.id()]

    def _find(self, reference):
        """Layer by its ``C3`` handle or by its name."""
        text, layers = str(reference).strip(), self._layers()
        if re.fullmatch(r'[Cc]\d+', text):
            for layer in layers:
                if self._aliases.get(layer.id()) == text.upper():
                    return layer
        named = [layer for layer in layers if layer.name().strip().lower() == text.lower()]
        mine = [layer for layer in named if self._mine(layer)]
        if len(mine or named) == 1:
            return (mine or named)[0]
        if named:
            raise BaseError(f'Há mais de uma camada “{text}”: {", ".join(self._alias(layer) for layer in named)}. Use o código.')
        known = ', '.join(f'{self._alias(layer)} ({layer.name()})' for layer in layers[:30]) or 'nenhuma'
        raise BaseError(f'A camada {text} não está no projeto. Camadas: {known}.')

    @staticmethod
    def _mine(layer):
        """Created by the assistant; version 0.22 only marked the query."""
        return bool(layer.customProperty(MINE) or layer.customProperty('bdgd/assistente_sql'))

    def _origin(self, layer):
        if layer.customProperty(BASEMAP):
            return 'mapa base'
        if self._mine(layer):
            return 'assistente'
        return 'base BDGD' if layer.customProperty('bdgd/schema') or layer.customProperty('bdgd/local_identity') else 'usuário'

    def _group(self, create=True):
        root = QgsProject.instance().layerTreeRoot()
        return root.findGroup(self.group_name) or (root.insertGroup(0, self.group_name) if create else None)

    def _map_layers(self):
        """Layers of the assistant's map, from top to bottom, without the base map."""
        group = self._group(create=False)
        return [node.layer() for node in group.findLayers()
                if node.layer() is not None and not node.layer().customProperty(BASEMAP)] if group else []

    @staticmethod
    def _node(layer):
        return QgsProject.instance().layerTreeRoot().findLayer(layer.id())

    # ------------------------------------------------------------ drawing layers
    def draw(self, values, data=None):
        """Create a layer from ``data`` or change an existing one; called by the tools."""
        return self.calls.run(lambda: self._draw(values, data))

    def _draw(self, values, data):
        layer = self._find(values['camada']) if values.get('camada') else None
        if layer is not None and not isinstance(layer, QgsVectorLayer):
            raise BaseError('Só camadas de pontos, linhas e polígonos podem ser personalizadas. Para o mapa base, use compor_mapa.')
        created, empty = layer is None, not self._map_layers()
        if created:
            layer = self._open(data, values['nome'])
        elif data is not None:
            self._replace_source(layer, data)
        foreign = self._origin(layer) == 'usuário'
        if not created and not self._mine(layer) and BACKUP_STYLE not in layer.styleManager().styles():
            layer.styleManager().addStyle(BACKUP_STYLE, layer.styleManager().style(layer.styleManager().currentStyle()))
        try:
            notes = self._appearance(layer, values, created)
        except Exception:
            if created:
                layer.deleteLater()  # Never reached the project.
            raise
        if values.get('nome') and not created:
            layer.setName(values['nome'])
        if created:
            QgsProject.instance().addMapLayer(layer, False)
            self._insert(layer, values)
        elif values.keys() & {'ordem', 'grupo'}:
            self._move(layer, values)
        if values.get('visivel') is not None:
            self._node(layer).setItemVisibilityCheckedParentRecursive(True) if values['visivel'] else self._node(layer).setItemVisibilityChecked(False)
        layer.triggerRepaint()
        if created and empty:
            self._zoom([layer])
        self._save()
        self._schedule()
        if foreign:  # Values of the user's own layers are not repeated to the AI.
            notes = [note.split(' Valores existentes')[0] for note in notes]
        return {'alias': self._alias(layer), 'name': layer.name(), 'layer_id': layer.id(), 'features': layer.featureCount(),
                'created': created, 'kind': kind_of(layer), 'notes': notes, 'fields': [] if foreign else self._fields(layer)}

    @staticmethod
    def _fields(layer):
        return [field.name() for field in layer.fields() if field.name() != 'fid']

    def _open(self, data, name):
        if data is None:
            raise BaseError('Informe de onde vêm os elementos: sql, resultado ou camada_completa.')
        if data.table:
            layer = self._open_table(data)
        else:
            layer = QgsVectorLayer(f'{data.path}|layername={data.name}', name, 'ogr')
            layer.setReadOnly(True)
        if not layer.isValid():
            raise BaseError('O QGIS não conseguiu abrir a camada.')
        layer.setName(name)
        layer.setCustomProperty(MINE, True)
        self._explain(layer, data)
        return layer

    @staticmethod
    def _explain(layer, data):
        layer.setCustomProperty('bdgd/assistente_sql', data.sql)
        where = '; '.join(sorted({f'{base}.{table}' if table else base for base, table in data.sources}))
        layer.setAbstract(f'Camada criada pelo Assistente BDGD. Fonte: {where or "BDGD"} (ANEEL).\n{data.sql}')

    def _open_table(self, data):
        table = data.table
        if 'gdb' in table:
            layer = QgsVectorLayer(f'{table["gdb"]}|layername={table["layer"]}', table['table'], 'ogr')
            if table.get('condition'):
                layer.setSubsetString(table['condition'])
            return layer
        from ..postgres_browser import postgres_layer
        layer, _derived = postgres_layer(table, self.database_uri())
        if table.get('condition') and layer.isValid():
            layer.setSubsetString(table['condition'])
        layer.setReadOnly(True)
        return layer

    def _replace_source(self, layer, data):
        """New data under the same look, place and name."""
        if not self._mine(layer):
            raise BaseError('Os dados desta camada não são do assistente. Crie uma camada nova em vez de trocá-los.')
        fresh = self._open(data, layer.name())
        layer.setDataSource(fresh.source(), layer.name(), fresh.providerType())
        fresh.deleteLater()
        layer.setReadOnly(True)
        self._explain(layer, data)

    def _appearance(self, layer, values, created):
        notes = []
        if 'estilo' in values or created:
            layer.removeCustomProperty('bdgd/tamanho_por')
            notes += apply_style(layer, values.get('estilo') or {})
        if 'rotulos' in values:
            notes += apply_labels(layer, values['rotulos'])
        if 'opacidade' in values:
            layer.setOpacity(min(100.0, max(0.0, float(values['opacidade']))) / 100)
        if 'escala' in values:
            far, near = values['escala'].get('mais_longe'), values['escala'].get('mais_perto')
            layer.setScaleBasedVisibility(bool(far or near))
            layer.setMinimumScale(float(far or 0))
            layer.setMaximumScale(float(near or 0))
        if 'legenda' in values:
            layer.setCustomProperty(HIDDEN, not values['legenda'])
        if values.get('dica'):
            tip = values['dica']
            layer.setDisplayExpression(expression(layer, tip, 'dica'))
            action = self.iface.actionMapTips() if self.iface and hasattr(self.iface, 'actionMapTips') else None
            if action is not None and not action.isChecked():
                action.trigger()  # Shows the text when the mouse rests on an element.
        if hasattr(layer, 'legendChanged'):
            layer.legendChanged.emit()
        return notes

    # -------------------------------------------------------------------- order
    @staticmethod
    def _rank(layer):
        """Points over names of places, names over lines and lines over polygons: nothing important is covered."""
        if layer.customProperty(BASEMAP) == 'nomes':
            return 0.5
        return {'Point': 0, 'LineString': 1, 'Polygon': 2}.get(kind_of(layer) if isinstance(layer, QgsVectorLayer) else '', 3)

    def _insert(self, layer, values):
        group = self._group()
        if values.get('grupo'):
            group = group.findGroup(values['grupo']) or group.insertGroup(0, values['grupo'])
        if values.get('ordem'):
            group, position = self._position(group, layer, values['ordem'])
        else:
            position = len(group.children())
            for index, node in enumerate(group.children()):
                other = node.layer() if hasattr(node, 'layer') else None
                if other is not None and self._rank(other) >= self._rank(layer):
                    position = index
                    break
        group.insertLayer(position, layer).setExpanded(False)  # The legend is on the map and in the chat.
        self._group().setItemVisibilityChecked(True)

    def _position(self, group, layer, order):
        text = str(order).strip()
        if text in ('topo', 'base'):
            return group, 0 if text == 'topo' else len(group.children())
        side, _, reference = text.partition(':')
        if side not in ('acima', 'abaixo') or not reference:
            raise BaseError('ordem deve ser topo, base, acima:C2 ou abaixo:C2.')
        other = self._find(reference)
        if other is layer:
            raise BaseError('Uma camada não pode ficar acima ou abaixo dela mesma.')
        node = self._node(other)
        parent = node.parent()
        return parent, parent.children().index(node) + (side == 'abaixo')

    def _move(self, layer, values):
        node = self._node(layer)
        visible, parent = node.itemVisibilityChecked(), node.parent()
        group = parent
        if values.get('grupo'):
            top = self._group()
            group = top.findGroup(values['grupo']) or top.insertGroup(0, values['grupo'])
        copy = node.clone()
        if values.get('ordem'):
            group, position = self._position(group, layer, values['ordem'])
        else:
            position = 0
        group.insertChildNode(position, copy)
        parent.removeChildNode(node)
        copy.setItemVisibilityChecked(visible)

    # ------------------------------------------------------------- whole map
    def compose(self, values):
        """Title, base map, order, visibility, view and scenes; called by the tools."""
        choice, key = self.calls.run(lambda: (self._wanted_basemap(values), self.carto_key()))
        basemap, note = answering(choice, key) if choice in BASEMAPS else (None, '')
        return self.calls.run(lambda: self._compose(values, choice, basemap, note))

    def _wanted_basemap(self, values):
        """The one asked for or, for a new map, the current one: the names of places belong to the group of each map."""
        current = next((layer.customProperty(BASEMAP) for layer in self._layers() if layer.customProperty(BASEMAP) not in (None, 'nomes')), None)
        return values.get('mapa_base') or (current if values.get('mapa_novo') else None)

    def _compose(self, values, choice, basemap, note):
        notes, references = [note] if note else [], {}
        for name in ('ordem', 'mostrar', 'ocultar', 'remover', 'enquadrar_camadas'):  # A wrong name must change nothing.
            references[name] = [self._find(item) for item in values.get(name, ())]
        scenes = [self._scene(item) for item in values.get('roteiro', ())]
        for layer in references['remover']:
            if not self._mine(layer) and not layer.customProperty(BASEMAP):
                raise BaseError(f'“{layer.name()}” não foi criada pelo assistente e não pode ser removida. Use ocultar.')
        if values.get('mapa_novo'):
            self._start_map(values.get('titulo'))
        for key, attribute in (('titulo', 'title'), ('subtitulo', 'subtitle'), ('fonte', 'source')):
            if key in values:
                setattr(self, attribute, values[key])
        if values.get('titulo') and not values.get('mapa_novo'):
            self._name_group(values['titulo'])
        if choice == 'nenhum' or basemap:
            self._basemap(choice, basemap)
        if values.get('fundo'):
            background = color(values['fundo'])
            QgsProject.instance().setBackgroundColor(background)
            if self._canvas() is not None:
                self._canvas().setCanvasColor(background)
        if references['remover']:
            names = [layer.name() for layer in references['remover']]
            QgsProject.instance().removeMapLayers([layer.id() for layer in references['remover']])
            notes.append(f'Removidas: {", ".join(names)}.')
        for layer in references['ocultar']:
            self._node(layer).setItemVisibilityChecked(False)
        for layer in references['mostrar']:
            self._node(layer).setItemVisibilityCheckedParentRecursive(True)
        if references['ordem']:
            self._reorder(references['ordem'])
        if 'roteiro' in values:
            self.scenes, self.scene = scenes, -1
            self._save_themes()
        if 'legenda' in values or values.get('titulo') or scenes:
            self.show_legend = values.get('legenda', True)
        if self.show_legend and self._canvas() is not None:
            self._draw_card()
        if references['enquadrar_camadas']:
            self._zoom(references['enquadrar_camadas'])
        elif values.get('enquadrar_area'):
            self._zoom_to(self._area(values['enquadrar_area']))
        elif scenes:
            self._zoom([layer for layer in self._map_layers() if self._node(layer).isVisible()])
        if values.get('escala') and self._canvas() is not None:
            self._canvas().zoomScale(float(values['escala']))
        if self._canvas() is not None:
            self._canvas().refresh()
        self._save()
        self._schedule()
        return {'notes': notes, 'title': self.title, 'scenes': len(self.scenes), 'layers': len(self._map_layers())}

    def _start_map(self, title):
        """A new group for a new subject; the earlier map stays in the project, switched off."""
        root = QgsProject.instance().layerTreeRoot()
        for node in root.children():
            if hasattr(node, 'findLayers') and not hasattr(node, 'layer') and node.findLayers() and all(
                    item.layer() is not None and (self._mine(item.layer()) or item.layer().customProperty(BASEMAP))
                    for item in node.findLayers()):
                node.setItemVisibilityChecked(False)
        self._reset()
        self.group_name = self._free_name(title or GROUP)

    @staticmethod
    def _free_name(wanted):
        taken = {node.name() for node in QgsProject.instance().layerTreeRoot().findGroups()}
        name, suffix = wanted, 2
        while name in taken:
            name, suffix = f'{wanted} ({suffix})', suffix + 1
        return name

    def _name_group(self, title):
        """The layer panel shows the map by its title."""
        group = self._group(create=False)
        if title and title != self.group_name:
            self.group_name = self._free_name(title)
            if group is not None:
                group.setName(self.group_name)

    def _basemap(self, choice, basemap):
        """Replace the base map; ``basemap`` is None to leave the map without one."""
        project, root = QgsProject.instance(), QgsProject.instance().layerTreeRoot()
        project.removeMapLayers([layer.id() for layer in project.mapLayers().values() if layer.customProperty(BASEMAP)])
        if basemap is None:
            return
        name, background, names, zoom, credit = basemap
        for address, title in ((background, f'Mapa base · {name}'), (names, 'Nomes de lugares')):
            if not address:
                continue
            layer = QgsRasterLayer(f'type=xyz&url={quote(address, safe="")}&zmin=0&zmax={zoom}', title, 'wms')
            if not layer.isValid():
                raise BaseError('O mapa base não pôde ser aberto.')
            layer.setCustomProperty(BASEMAP, choice if address is background else 'nomes')
            layer.setCustomProperty('bdgd/credito', credit)
            layer.setAttribution(credit) if hasattr(layer, 'setAttribution') else None
            project.addMapLayer(layer, False)
            if address is background:
                root.insertLayer(len(root.children()), layer)
            else:
                self._insert(layer, {})
        if project.crs().isGeographic() or not project.crs().isValid():
            project.setCrs(QgsCoordinateReferenceSystem(MERCATOR))  # The system of the tiles: names stay sharp and shapes undistorted.

    def _reorder(self, layers):
        """The listed layers, from top to bottom, before the remaining ones."""
        group = self._group()
        for layer in reversed(layers):
            node = self._node(layer)
            if node.parent() is None:
                continue
            copy, parent, visible = node.clone(), node.parent(), node.itemVisibilityChecked()
            (group if self._mine(layer) else parent).insertChildNode(0, copy)
            parent.removeChildNode(node)
            copy.setItemVisibilityChecked(visible)
        for node in group.findLayers():  # Names of places stay readable over areas and lines.
            if node.layer() is not None and node.layer().customProperty(BASEMAP) == 'nomes':
                names = node.layer()
                copy, parent = node.clone(), node.parent()
                index = next((i for i, item in enumerate(group.children()) if hasattr(item, 'layer') and item.layer() not in (None, names)
                              and self._rank(item.layer()) > 0.5), len(group.children()))
                group.insertChildNode(index, copy)
                parent.removeChildNode(node)
                break

    # -------------------------------------------------------------------- views
    def _canvas(self):
        return self.iface.mapCanvas() if self.iface else None

    def _project_crs(self):
        crs = QgsProject.instance().crs()
        return crs if crs.isValid() else QgsCoordinateReferenceSystem(GEOGRAPHIC)

    def _zoom(self, layers):
        extent = self.extent_of(layers)
        if not extent.isNull():
            self._zoom_to(extent)

    def extent_of(self, layers):
        """Limits of the layers in the project's system."""
        extent = QgsRectangle()
        for layer in layers:
            if layer.customProperty(BASEMAP) or layer.extent().isNull():
                continue
            transform = QgsCoordinateTransform(layer.crs(), self._project_crs(), QgsProject.instance())
            box = transform.transformBoundingBox(layer.extent())
            extent = QgsRectangle(box) if extent.isNull() else extent
            extent.combineExtentWith(box)
        return extent

    def scene_extent(self, scene):
        """Where a scene looks at, or None to keep the view."""
        if scene.get('area'):
            return self._area(scene['area'])
        layers = [QgsProject.instance().mapLayer(identifier) for identifier in scene.get('foco') or ()]
        extent = self.extent_of([layer for layer in layers if layer is not None])
        return None if extent.isNull() else extent

    def _zoom_to(self, extent):
        canvas = self._canvas()
        if canvas is None:
            return
        if extent.width() == 0 and extent.height() == 0:
            extent.grow(0.005 if self._project_crs().isGeographic() else 500)
        extent.scale(1.12)
        canvas.setExtent(self._beside_card(extent, canvas))
        canvas.refresh()

    def _beside_card(self, extent, canvas):
        """Room on the left for the card, so that it does not cover what the map is about."""
        from .map_card import MARGIN, WIDTH
        taken, width, height = WIDTH + 2 * MARGIN, canvas.width(), canvas.height()
        if not self.show_legend or self._card is None or self._card.collapsed or height < 200:
            return extent
        unit = max(extent.width() / (width - taken), extent.height() / height)  # Map units for each pixel.
        center = extent.center()
        left = center.x() - unit * (taken + (width - taken) / 2)
        return QgsRectangle(left, center.y() - unit * height / 2, left + unit * width, center.y() + unit * height / 2)

    def _area(self, values):
        """``[oeste, sul, leste, norte]`` in degrees."""
        if len(values) != 4 or not (values[0] < values[2] and values[1] < values[3]) or max(map(abs, values)) > 180:
            raise BaseError('enquadrar_area deve ter quatro números em graus: [oeste, sul, leste, norte].')
        transform = QgsCoordinateTransform(QgsCoordinateReferenceSystem(GEOGRAPHIC), self._project_crs(), QgsProject.instance())
        return transform.transformBoundingBox(QgsRectangle(*map(float, values)))

    def zoom_to(self, layer_id):
        """Show one layer; False when it is no longer in the project."""
        layer = QgsProject.instance().mapLayer(layer_id)
        if layer is not None:
            self._node(layer).setItemVisibilityCheckedParentRecursive(True)
            self._zoom([layer])
        return layer is not None

    def set_visible(self, layer_id, visible):
        layer = QgsProject.instance().mapLayer(layer_id)
        if layer is not None:
            node = self._node(layer)
            node.setItemVisibilityCheckedParentRecursive(True) if visible else node.setItemVisibilityChecked(False)

    # ------------------------------------------------------------------- scenes
    def _scene(self, item):
        layers = [self._find(reference) for reference in item['camadas']]
        focus = [self._find(reference) for reference in item.get('enquadrar_camadas', ())]
        if item.get('enquadrar_area'):
            self._area(item['enquadrar_area'])
        return {'titulo': item['titulo'], 'texto': item.get('texto', ''), 'camadas': [layer.id() for layer in layers],
                'foco': [layer.id() for layer in focus], 'area': item.get('enquadrar_area')}

    def show_scene(self, index):
        """One scene of the tour, or the whole map with ``-1``; called by the card and by the panel."""
        if not -1 <= index < len(self.scenes):
            return
        self.scene = index
        scene = self.scenes[index] if index >= 0 else None
        for layer in self._map_layers():
            node = self._node(layer)
            shown = layer.id() in scene['camadas'] if scene else any(layer.id() in item['camadas'] for item in self.scenes)
            node.setItemVisibilityCheckedParentRecursive(True) if shown else node.setItemVisibilityChecked(False)
        extent = self.scene_extent(scene) if scene else self.extent_of(self._map_layers())
        if extent is not None and not extent.isNull():
            self._zoom_to(extent)
        self._schedule()

    def _save_themes(self):
        """Each scene is also a QGIS map theme, usable in the layer panel and in layouts."""
        project = QgsProject.instance()
        themes, prefix = project.mapThemeCollection(), 'Cena '
        for name in themes.mapThemes():
            if name.startswith(prefix):
                themes.removeMapTheme(name)
        base = [layer for layer in project.mapLayers().values() if layer.customProperty(BASEMAP)]
        for number_, scene in enumerate(self.scenes, 1):
            record = QgsMapThemeCollection.MapThemeRecord()
            for layer in [project.mapLayer(identifier) for identifier in scene['camadas']] + base:
                if layer is not None:
                    item = QgsMapThemeCollection.MapThemeLayerRecord(layer)
                    item.isVisible, item.usingCurrentStyle, item.currentStyle = True, True, layer.styleManager().currentStyle()
                    record.addLayerRecord(item)
            scene['tema'] = f'{prefix}{number_} · {scene["titulo"]}'
            themes.insert(scene['tema'], record)

    # --------------------------------------------------------- card and summary
    def _entries(self):
        entries = []
        for layer in self._map_layers():
            if isinstance(layer, QgsVectorLayer) and not layer.customProperty(HIDDEN):
                node, items = self._node(layer), legend(layer)
                if items is not None:
                    entries.append((layer.id(), layer.name(), node.isVisible(), items))
        return entries

    def _draw_card(self):
        canvas, entries = self._canvas(), self._entries() if self.show_legend else []
        if canvas is None or not self.show_legend or not (entries or self.title):
            if self._card is not None:
                self._card.hide()
            return
        if self._card is None:
            from .map_card import MapCard
            self._card = MapCard(canvas)
            self._card.sceneRequested.connect(self.show_scene)
            self._card.visibilityRequested.connect(self.set_visible)
            self._card.closed.connect(lambda: self.set_legend(False))
        scene = self.scenes[self.scene] if 0 <= self.scene < len(self.scenes) else None
        if scene:  # Only what the scene is about.
            entries = [entry for entry in entries if entry[0] in scene['camadas']]
        credit = next((layer.customProperty('bdgd/credito') for layer in self._layers() if layer.customProperty('bdgd/credito')
                       and self._node(layer).isVisible()), '')
        source = ' · '.join(filter(None, (self.source, f'Mapa base: {credit}' if credit else '')))
        self._card.show_map(self.title, self.subtitle, source, entries, self.scenes, self.scene)
        self._card.show()
        self._card.raise_()

    def set_legend(self, shown):
        self.show_legend = shown
        self._save()
        self._schedule()

    def summary(self):
        """What the chat shows about the map being built."""
        return {
            'titulo': self.title or self.group_name, 'subtitulo': self.subtitle, 'legenda': self.show_legend, 'cena': self.scene,
            'cenas': [{'titulo': scene['titulo'], 'texto': scene['texto']} for scene in self.scenes],
            'camadas': [{'id': identifier, 'nome': name, 'visivel': visible,
                         'itens': [{'imagem': item.data_uri(), 'largura': item.size[0], 'altura': item.size[1], 'rotulo': item.label}
                                   for item in items.items],
                         'tamanhos': [{'imagem': item.data_uri(), 'largura': item.size[0], 'altura': item.size[1], 'rotulo': item.label}
                                      for item in items.sizes], 'titulo_tamanhos': items.size_title}
                        for identifier, name, visible, items in self._entries()],
        }

    # ------------------------------------------------------------ for the model
    def describe(self):
        """State of the project's map, for the AI; called by the tools."""
        return self.calls.run(self._describe)

    def _describe(self):
        canvas, layers = self._canvas(), []
        for layer in self._layers()[:80]:
            node, origin = self._node(layer), self._origin(layer)
            item = {'camada': self._alias(layer), 'nome': layer.name(), 'origem': origin, 'visivel': node.isVisible()}
            if node.parent() is not None and node.parent().name():
                item['grupo'] = node.parent().name()
            if isinstance(layer, QgsVectorLayer):
                item.update(desenho={'Point': 'pontos', 'LineString': 'linhas', 'Polygon': 'polígonos'}.get(kind_of(layer), 'sem geometria'),
                            elementos=layer.featureCount(), estilo=describe_style(layer))
                if origin != 'usuário':
                    item['colunas'] = self._fields(layer)[:40]
                text = describe_labels(layer)
                if text:
                    item['rotulos'] = text
                if layer.opacity() < 1:
                    item['opacidade'] = round(layer.opacity() * 100)
                if layer.hasScaleBasedVisibility():
                    item['escala'] = {'mais_longe': round(layer.minimumScale()), 'mais_perto': round(layer.maximumScale())}
            layers.append(item)
        answer = {'camadas_do_topo_para_a_base': layers, 'titulo': self.title, 'legenda_no_mapa': self.show_legend,
                  'roteiro': [scene['titulo'] for scene in self.scenes]}
        if canvas is not None:
            transform = QgsCoordinateTransform(self._project_crs(), QgsCoordinateReferenceSystem(GEOGRAPHIC), QgsProject.instance())
            try:
                box = transform.transformBoundingBox(canvas.extent())
                answer['area_visivel'] = [round(value, 3) for value in (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum())]
            except Exception:
                pass  # The view may be outside the limits of the coordinate system.
            answer['escala'] = f'1:{canvas.scale():.0f}'
        return answer

    def snapshot(self, width=1100):
        """``(bytes, type)`` of the map as the user sees it, without blocking QGIS; called by the tools."""
        return self.calls.run_async(lambda finish: self._snapshot(finish, width), SNAPSHOT_SECONDS + 10)

    def _snapshot(self, finish, width):
        canvas = self._canvas()
        if canvas is None:
            raise BaseError('O mapa do QGIS não está disponível.')
        settings = QgsMapSettings(canvas.mapSettings())
        shape = settings.outputSize()
        height = max(300, min(1100, round(width * shape.height() / max(1, shape.width()))))
        settings.setOutputDpi(settings.outputDpi() * width / max(1, shape.width()))
        settings.setOutputSize(QSize(width, height))
        settings.setLayers([node.layer() for node in QgsProject.instance().layerTreeRoot().findLayers()
                            if node.layer() is not None and node.isVisible()])
        if settings.backgroundColor().alpha() == 0:
            settings.setBackgroundColor(QColor('#ffffff'))
        job = self._job = QgsMapRendererParallelJob(settings)
        limit = QTimer(self, singleShot=True, interval=SNAPSHOT_SECONDS * 1000)

        def done():
            limit.stop()
            image, content = job.renderedImage(), QByteArray()
            if self._card is not None and self._card.isVisible():  # The model checks the legend too.
                painter, share = QPainter(image), width / max(1, shape.width())
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.scale(share, share)
                painter.drawPixmap(self._card.pos(), self._card.grab())
                painter.end()
            buffer = QBuffer(content)
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buffer, 'JPEG', 82)
            buffer.close()
            self._job = None
            for finished in (limit, job):  # With their pictures, they would otherwise wait for Python to notice them.
                finished.deleteLater()
            finish((bytes(content), 'image/jpeg'))

        job.finished.connect(done)
        limit.timeout.connect(job.cancelWithoutBlocking)  # A slow base map must not hold the answer.
        job.start()
        limit.start()

    # ------------------------------------------------------------------- export
    def export(self, values, folder):
        """Print layout with title, legend and sources, saved as PDF or image; called by the tools and the panel."""
        from .map_layout import export
        return self.calls.run(lambda: export(self, values, folder), timeout=240)
