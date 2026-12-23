"""Prepares the data of a map layer, away from the interface thread.

What a query finds is written to a GeoPackage beside the downloaded bases, so
that a map survives closing QGIS and drawing it does not repeat the query.
Whole tables are not copied: QGIS reads them from the database or geodatabase.
"""
from __future__ import annotations

import re
import secrets
import struct
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .charts import number
from .local_base import BaseError, Cancelled

MAX_ELEMENTS = 200_000
MAX_BYTES = 400 * 1024**2
FOLDER = '_mapas'
DEGREE_METRES = 111_320  # Length of a degree at the equator; enough to choose a simplification.


@dataclass
class LayerData:
    """A file ready to open (``path``) or a table to read directly (``table``)."""
    path: str = ''
    name: str = ''
    kind: str = ''  # Point, LineString or Polygon.
    count: int = 0
    missing: int = 0
    skipped: int = 0
    sql: str = ''
    sources: tuple = ()
    table: dict = field(default_factory=dict)


class _Collector:
    """Rows and geometries of one layer, before its geometry type is known."""

    def __init__(self, cancelled):
        self.columns, self.rows, self.size, self._cancelled = [], [], 0, cancelled

    def start(self, columns):
        self.columns = columns

    def add(self, values, wkb):
        self.size += len(wkb)
        if self.size > MAX_BYTES:
            raise BaseError('As geometrias somam mais de 400 MB. Use simplificar_m, agrupe os elementos ou mostre a tabela inteira com '
                            'camada_completa.')
        if len(self.rows) % 2000 == 0 and self._cancelled():
            raise Cancelled()
        self.rows.append((values, wkb))


def slug(text, size=40):
    plain = unicodedata.normalize('NFD', str(text)).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]+', '_', plain.lower()).strip('_')[:size].strip('_') or 'camada'


def field_names(columns):
    """Names accepted by every format the user may export the layer to."""
    names, taken = [], {'fid', 'geom'}
    for column in columns:
        base = re.sub(r'\W+', '_', str(column)).strip('_') or 'coluna'
        name, suffix = base, 2
        while name.lower() in taken:
            name, suffix = f'{base}_{suffix}', suffix + 1
        taken.add(name.lower())
        names.append(name)
    return names


def _code(value):
    """Codes are compared as text: the same one may be a number in one place and text in another."""
    if isinstance(value, float) and value == int(value):
        value = int(value)
    return str(value).strip()


# -------------------------------------------------------------- from a query
def from_query(engine, sql, folder, name, simplify=0.0, as_point=False, cancelled=lambda: False):
    """Layer from a query that returns the geometry itself."""
    collector = _Collector(cancelled)
    statement, sources = engine.features(sql, collector.start, collector.add, MAX_ELEMENTS, simplify=simplify / DEGREE_METRES,
                                         as_point=as_point, cancelled=cancelled)
    return _write(collector, folder, name, statement, sources)


def from_rows(engine, schema, stored, place, folder, name, simplify=0.0, as_point=False, cancelled=lambda: False):
    """Layer from a result, located by the code of each element or by its longitude and latitude."""
    data, collector = stored.data, _Collector(cancelled)
    names = [str(column).upper() for column in data.columns]
    found, missing = _places(engine, schema, stored, place, names, simplify, as_point, cancelled)
    collector.start([(column, _type_of([row[index] for row in data.rows])) for index, column in enumerate(data.columns)])
    located = set()
    for index, row in enumerate(data.rows):
        shape = found.get(index)
        if shape is not None:
            collector.add(list(row), shape)
            located.add(index)
    if not collector.rows:
        raise BaseError(missing or 'Nenhum elemento do resultado foi localizado no mapa.')
    result = _write(collector, folder, name, data.sql, data.sources)
    result.missing = sum(1 for index, row in enumerate(data.rows) if index not in located)
    return result


def _type_of(values):
    present = [value for value in values if value is not None]
    if present and all(isinstance(value, int) and not isinstance(value, bool) for value in present):
        return 'integer'
    return 'real' if present and all(number(value) is not None for value in present) else 'text'


def _places(engine, schema, stored, place, names, simplify, as_point, cancelled):
    """``({row: wkb}, explanation when there is none)``."""
    rows = stored.data.rows
    if not place:
        if not {'LON', 'LAT'} <= set(names):
            raise BaseError('Falta dizer onde ficam os elementos: devolva uma coluna geom (PostgreSQL), as colunas LON e LAT, ou informe '
                            f'localizar_por com a tabela e a coluna do código. Colunas do resultado: {", ".join(stored.data.columns)}.')
        lon, lat = names.index('LON'), names.index('LAT')
        return {index: struct.pack('<BIdd', 1, 1, row[lon], row[lat]) for index, row in enumerate(rows)
                if number(row[lon]) is not None and number(row[lat]) is not None}, 'As colunas LON e LAT estão vazias.'
    column = place.get('coluna') or 'COD_ID'
    if column.upper() not in names:
        raise BaseError(f'O resultado não tem a coluna {column}. Colunas: {", ".join(stored.data.columns)}.')
    code, base = names.index(column.upper()), None
    if place.get('coluna_base'):
        if place['coluna_base'].upper() not in names:
            raise BaseError(f'O resultado não tem a coluna {place["coluna_base"]}. Colunas: {", ".join(stored.data.columns)}.')
        base = names.index(place['coluna_base'].upper())
    groups, used = {}, {name for name, _ in stored.data.sources}
    usual = place.get('base') or (next(iter(used)) if len(used) == 1 else None)  # The base the query itself read.
    for index, row in enumerate(rows):
        if row[code] is not None:
            owner = schema(row[base] if base is not None else usual)
            groups.setdefault(owner, []).append((index, row[code]))
    if not groups:
        raise BaseError(f'A coluna {column} está vazia: não há códigos para localizar.')
    found, table = {}, re.sub(r'_TAB$', '', str(place['tabela']).split('.')[-1].strip('"` ').upper())
    for owner, items in groups.items():
        engine.prepare(owner, cancelled)
        places = engine.locate(owner, table, [value for _, value in items], MAX_ELEMENTS)
        if not places.found:
            continue
        shapes = _shapes(engine, owner, places, simplify, as_point, cancelled)
        for index, value in items:
            if _code(value) in shapes:
                found[index] = shapes[_code(value)]
    return found, f'Nenhum dos códigos do resultado foi localizado na tabela {table}.'


def _shapes(engine, schema, places, simplify, as_point, cancelled):
    """``{code: wkb}`` in SIRGAS 2000, joining the parts of the same element."""
    from osgeo import ogr

    if places.kind == 'ponto':
        parts = {code: [ogr.CreateGeometryFromWkb(struct.pack('<BIdd', 1, 1, lon, lat)) for lon, lat in dict.fromkeys(items)]
                 for code, items in places.found.items()}
    elif places.kind == 'wkb':
        parts = {code: [ogr.CreateGeometryFromWkb(bytes(wkb)) for wkb in items] for code, items in places.found.items()}
    else:
        parts = _from_geodatabase(engine.bases[schema].gdb, places, cancelled)
    result = {}
    for code, items in parts.items():
        shape = items[0]
        if len(items) > 1:
            collection = {0: ogr.wkbMultiPoint, 1: ogr.wkbMultiLineString, 2: ogr.wkbMultiPolygon}[shape.GetDimension()]
            shape = ogr.Geometry(collection)
            for item in items:
                for piece in (item.GetGeometryRef(i) for i in range(item.GetGeometryCount())) if item.GetGeometryCount() and \
                        ogr.GT_IsSubClassOf(item.GetGeometryType(), ogr.wkbGeometryCollection) else (item,):
                    shape.AddGeometry(piece)
        if as_point and shape.GetDimension():
            shape = shape.PointOnSurface() or shape.Centroid()
        elif simplify and shape.GetDimension():
            shape = shape.SimplifyPreserveTopology(simplify / DEGREE_METRES) or shape
        result[_code(code)] = bytes(shape.ExportToWkb(ogr.wkbNDR))
    return result


def _from_geodatabase(gdb, places, cancelled):
    from osgeo import gdal, osr

    from .local_base import _to_geographic
    dataset = gdal.OpenEx(str(gdb), gdal.OF_VECTOR | gdal.OF_READONLY, allowed_drivers=['OpenFileGDB'])
    layer = dataset.GetLayerByName(places.layer) if dataset else None
    if layer is None:
        raise BaseError('A geodatabase não pôde ser aberta para desenhar o mapa.')
    transform, shapes = _to_geographic(osr, layer.GetSpatialRef()), {}
    for position, (code, identifiers) in enumerate(places.found.items()):
        if position % 200 == 0 and cancelled():
            raise Cancelled()
        for identifier in identifiers:
            feature = layer.GetFeature(identifier)
            source = feature.GetGeometryRef() if feature else None
            if source is None or source.IsEmpty():
                continue
            shape = source.GetLinearGeometry()
            shape.FlattenTo2D()
            if transform is not None:
                shape.Transform(transform)
            shapes.setdefault(code, []).append(shape)
    if not shapes:
        raise BaseError('Os elementos do resultado não têm geometria nesta base.')
    return shapes


# --------------------------------------------------------------- the new file
def _write(collector, folder, name, sql, sources):
    from osgeo import gdal, ogr, osr

    counts, shapes = {0: 0, 1: 0, 2: 0}, []
    for values, wkb in collector.rows:
        shape = ogr.CreateGeometryFromWkb(wkb)
        if shape is None or shape.IsEmpty():
            continue
        counts[shape.GetDimension()] += 1
        shapes.append((values, shape))
    if not shapes:
        raise BaseError('A consulta não encontrou elementos com geometria. Confira os filtros.')
    dimension = max(counts, key=counts.get)
    chosen = [(values, shape) for values, shape in shapes if shape.GetDimension() == dimension]
    single = dimension == 0 and all(ogr.GT_Flatten(shape.GetGeometryType()) == ogr.wkbPoint for _, shape in chosen)
    kind = ogr.wkbPoint if single else (ogr.wkbMultiPoint, ogr.wkbMultiLineString, ogr.wkbMultiPolygon)[dimension]
    folder = Path(folder)
    path = folder / f'{time.strftime("%Y%m%d-%H%M%S")}_{slug(name)}_{secrets.token_hex(2)}.gpkg'
    options = {'OGR_SQLITE_SYNCHRONOUS': 'OFF', 'OGR_SQLITE_JOURNAL': 'OFF'}
    previous = {key: gdal.GetThreadLocalConfigOption(key) for key in options}
    gdal.PushErrorHandler('CPLQuietErrorHandler')
    dataset = layer = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for key, value in options.items():
            gdal.SetThreadLocalConfigOption(key, value)
        reference = osr.SpatialReference()
        reference.ImportFromEPSG(4674)
        dataset = ogr.GetDriverByName('GPKG').CreateDataSource(str(path))
        layer = dataset.CreateLayer(slug(name), reference, kind, ['GEOMETRY_NAME=geom', 'FID=fid', 'SPATIAL_INDEX=YES'])
        names = field_names([column for column, _ in collector.columns])
        types = {'integer': ogr.OFTInteger64, 'real': ogr.OFTReal, 'text': ogr.OFTString}
        for column, (_, type_) in zip(names, collector.columns):
            layer.CreateField(ogr.FieldDefn(column, types[type_]))
        definition, casts = layer.GetLayerDefn(), [str if type_ == 'text' else None for _, type_ in collector.columns]
        dataset.StartTransaction()
        for values, shape in chosen:
            feature = ogr.Feature(definition)
            for index, value in enumerate(values):
                if value is not None:
                    feature.SetField(index, casts[index](value) if casts[index] else value)
            if ogr.GT_Flatten(shape.GetGeometryType()) != kind:
                shape = ogr.ForceTo(shape, kind)
            feature.SetGeometryDirectly(shape)
            layer.CreateFeature(feature)
        dataset.CommitTransaction()
    except (RuntimeError, OSError, AttributeError) as error:
        raise BaseError(f'A camada não pôde ser gravada em {folder}: {type(error).__name__}. Verifique o espaço livre e a permissão.') from None
    finally:
        layer = dataset = None  # Closes the file.
        gdal.PopErrorHandler()
        for key, value in previous.items():
            gdal.SetThreadLocalConfigOption(key, value)
    return LayerData(str(path), slug(name), ('Point', 'LineString', 'Polygon')[dimension], len(chosen), 0, len(shapes) - len(chosen), sql, sources)
