"""Query index for a downloaded geodatabase, and its read-only SQL engine.

ANEEL publishes each base as a File Geodatabase, which has no usable SQL
engine or attribute indexes.  ``build_index`` copies the attributes of every
layer to a GeoPackage beside the original (a GeoPackage is a SQLite file);
geometries stay in the geodatabase and are read by feature id when a result
goes to the map.  The geodatabase itself is never changed.

``LocalEngine`` runs model-written SQL.  The limits are enforced by SQLite, not
by instructions given to the model: files are opened read-only, and an
authorizer callback only lets a statement read BDGD tables and the reference
tables, using a fixed set of functions.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import shutil
import sqlite3
import threading
import time
import unicodedata
from array import array
from dataclasses import dataclass, field
from pathlib import Path

from ..storage import find_gdb, read_state
from .dictionary import ACTIVITIES, MUNICIPALITIES, domain_columns, domain_rows, domains, table_summary
from .ibge import COLUMNS as ACTIVITY_COLUMNS
from .sql_guard import COMMON_FUNCTIONS, QueryRejected, check_statement, qualifiers

INDEX_VERSION = 1
FID = '_FID'
META = '_BDGD_INDICE'
MAX_ATTACHED = 10  # SQLite's default limit, for a single query.
BASE_NAME = re.compile(r'^(?P<distributor>.+)_(?P<year>(?:19|20)\d{2})$')
JOIN_COLUMNS = ('CTMT', 'UNI_TR_MT', 'UNI_TR_D')
INDEXED_ENTITIES = ('UC', 'UG', 'SSDBT', 'SSDMT', 'RAMLIG', 'PIP')
# Circuits have no geometry of their own: they are drawn from their segments.
CIRCUITS = {'CTMT': 'SSDMT', 'CTAT': 'SSDAT'}
MAX_SEGMENTS = 60_000


class BaseError(RuntimeError):
    """A problem with a base, described for the user."""


class QueryFailed(RuntimeError):
    """A valid read request that the database could not answer."""


class Cancelled(RuntimeError):
    pass


@dataclass(frozen=True)
class TableInfo:
    name: str
    rows: int
    geometry: str = ''
    source: str = ''
    columns: tuple = ()  # (name, type)


@dataclass(frozen=True)
class QueryResult:
    sql: str
    columns: list
    rows: list
    truncated: bool
    elapsed: float
    sources: tuple = ()  # (base, table)


@dataclass(frozen=True)
class Places:
    """Where the elements of a result are.

    ``kind`` says what ``found`` holds for each code: feature ids of ``layer``
    in the geodatabase (``fid``), longitude and latitude (``ponto``) or WKB
    geometries in SIRGAS 2000 (``wkb``).
    """
    kind: str
    found: dict
    layer: str = ''


@dataclass
class LocalBase:
    """One downloaded base: ``ENEL_RJ_2024`` and its query index."""

    name: str
    gdb: Path
    index: Path
    title: str = ''
    meta: dict = field(default_factory=dict)
    dialect = 'sqlite'

    @property
    def distributor(self):
        return BASE_NAME.match(self.name)['distributor']

    @property
    def year(self):
        return int(BASE_NAME.match(self.name)['year'])

    @property
    def schema(self):
        return self.name.lower()

    @property
    def ready(self):
        return bool(self.meta) and self.meta.get('assinatura') == signature(self.gdb)

    @property
    def tables(self):
        return [TableInfo(t['nome'], t['linhas'], t['geometria'], t['origem'], tuple(map(tuple, t['colunas'])))
                for t in self.meta.get('tabelas', [])]


def signature(gdb):
    """Cheap fingerprint that changes when the geodatabase is replaced."""
    files = [entry.stat() for entry in os.scandir(gdb) if entry.is_file() and not entry.name.endswith('.lock')]
    return f'{INDEX_VERSION}:{len(files)}:{sum(s.st_size for s in files)}:{max((s.st_mtime_ns for s in files), default=0)}'


def read_meta(index):
    if not Path(index).is_file():
        return {}
    try:
        connection = sqlite3.connect(Path(index).resolve().as_uri() + '?mode=ro', uri=True)
        try:
            return json.loads(connection.execute(f'SELECT conteudo FROM {META}').fetchone()[0])
        finally:
            connection.close()
    except (sqlite3.Error, ValueError, TypeError):
        return {}


def discover_bases(storage):
    """Bases already downloaded to the plugin's storage folder."""
    root = Path(storage)
    bases = []
    if not root.is_dir():
        return bases
    for folder in sorted(root.iterdir(), key=lambda path: path.name):
        if not folder.is_dir() or not BASE_NAME.match(folder.name):
            continue
        gdb = find_gdb(root, folder.name)
        if gdb is None:
            continue
        index = folder / 'consulta' / f'{folder.name}.gpkg'
        bases.append(LocalBase(folder.name, gdb, index, read_state(root, folder.name).get('original_title', ''),
                               read_meta(index)))
    return bases


# ---------------------------------------------------------------- index build
def folder_size(path):
    return sum(entry.stat().st_size for entry in os.scandir(path) if entry.is_file())


def build_index(base, progress=lambda message, percent: None, cancelled=lambda: False):
    """Create or refresh the query index of ``base``; safe to interrupt."""
    from osgeo import gdal

    base.index.parent.mkdir(parents=True, exist_ok=True)
    needed = int(folder_size(base.gdb) * 1.3) + 200 * 1024**2
    free = shutil.disk_usage(base.index.parent).free
    if free < needed:
        raise BaseError(f'Espaço insuficiente para preparar {base.name}: são necessários cerca de '
                        f'{needed / 1024**3:.1f} GiB e há {free / 1024**3:.1f} GiB livres.')
    partial = base.index.with_name(f'{base.name}.parcial.gpkg')
    _remove(partial)
    mark = signature(base.gdb)
    options = {'OGR_SQLITE_SYNCHRONOUS': 'OFF', 'OGR_SQLITE_JOURNAL': 'OFF', 'OGR_SQLITE_CACHE': '256',
               'OGR2OGR_USE_ARROW_API': 'YES'}
    previous = {key: gdal.GetThreadLocalConfigOption(key) for key in options}
    gdal.PushErrorHandler('CPLQuietErrorHandler')
    try:
        for key, value in options.items():
            gdal.SetThreadLocalConfigOption(key, value)
        source = _open_gdb(gdal, base.gdb)
        tables = _copy_layers(gdal, source, partial, base.name, progress, cancelled)
        progress(f'Finalizando {base.name}…', 90)
        _finish(source, partial, tables, mark, progress, cancelled)
        source = None
        try:
            os.replace(partial, base.index)
        except OSError:
            raise BaseError(f'O índice de {base.name} está em uso. Feche outras janelas do QGIS que usem esta base '
                            'e tente novamente.') from None
    except Cancelled:
        _remove(partial)
        raise
    except BaseError:
        _remove(partial)
        raise
    except (RuntimeError, sqlite3.Error, OSError) as error:
        _remove(partial)
        raise BaseError(f'Não foi possível preparar {base.name} para consulta: {error}') from error
    finally:
        gdal.PopErrorHandler()
        for key, value in previous.items():
            gdal.SetThreadLocalConfigOption(key, value)
    base.meta = read_meta(base.index)
    progress(f'{base.name} pronta para consulta.', 100)
    return base


def _remove(path):
    for candidate in (path, path.with_name(path.name + '-journal'), path.with_name(path.name + '-wal'),
                      path.with_name(path.name + '-shm')):
        try:
            candidate.unlink()
        except OSError:
            pass


def _open_gdb(gdal, path):
    dataset = gdal.OpenEx(str(path), gdal.OF_VECTOR | gdal.OF_READONLY, allowed_drivers=['OpenFileGDB'])
    if dataset is None:
        raise BaseError('A geodatabase não pôde ser aberta. Baixe a base novamente.')
    return dataset


def _geometry_kind(ogr, layer):
    kind = ogr.GT_Flatten(layer.GetGeomType())
    if kind in (ogr.wkbPoint, ogr.wkbMultiPoint):
        return 'ponto'
    if kind in (ogr.wkbLineString, ogr.wkbMultiLineString, ogr.wkbCompoundCurve, ogr.wkbMultiCurve):
        return 'linha'
    if kind in (ogr.wkbPolygon, ogr.wkbMultiPolygon, ogr.wkbCurvePolygon, ogr.wkbMultiSurface):
        return 'polígono'
    return ''


def _copy_layers(gdal, source, partial, name, progress, cancelled):
    from osgeo import ogr

    layers, used = [], set()
    for position in range(source.GetLayerCount()):
        layer = source.GetLayer(position)
        code = table_summary(layer.GetName())['codigo']
        if code in used:  # Both "X" and "X_tab" published: keep the two.
            code = re.sub(r'\W+', '_', layer.GetName().upper())
        used.add(code)
        layers.append((code, layer.GetName(), max(0, layer.GetFeatureCount()), _geometry_kind(ogr, layer)))
    if not layers:
        raise BaseError('A geodatabase não contém camadas.')
    total, done, target, translated, tables = sum(max(1, layer[2]) for layer in layers), 0, None, None, []
    try:
        for code, physical, count, geometry in layers:
            weight = max(1, count)

            def report(fraction, _message, _data, done=done, weight=weight, code=code):
                progress(f'Preparando {name} para consulta: {code}…', int((done + fraction * weight) * 88 / total))
                return 0 if cancelled() else 1

            if not report(0, '', None):
                raise Cancelled()
            try:
                translated = gdal.VectorTranslate(
                    str(partial) if target is None else target, source,
                    options=gdal.VectorTranslateOptions(
                        format='GPKG', layers=[physical], layerName=code, geometryType='NONE',
                        accessMode=None if target is None else 'append',
                        layerCreationOptions=[f'FID={FID}', 'ASPATIAL_VARIANT=NOT_REGISTERED'],
                        options=['-preserve_fid', '-gt', '200000'], callback=report))
            except RuntimeError:
                if not cancelled():
                    raise
            if cancelled():
                raise Cancelled()
            if translated is None or translated == 0:
                raise BaseError(f'A camada {physical} não pôde ser lida.')
            if target is None:  # Later calls append and return a success flag.
                target = translated
            done += weight
            tables.append({'nome': code, 'origem': physical, 'linhas': count, 'geometria': geometry})
        return tables
    finally:
        # Closes the file: a reference kept by a traceback would lock it on Windows.
        target = translated = None


def _finish(source, partial, tables, mark, progress, cancelled):
    connection = sqlite3.connect(str(partial))
    try:
        connection.executescript('PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-262144;')
        for table in tables:
            if cancelled():
                raise Cancelled()
            name = table['nome']
            if table['geometria'] in ('ponto', 'polígono'):
                progress(f'Localizando {name} no mapa…', 92)
                _add_coordinates(source, connection, table, cancelled)
            columns = connection.execute(f'PRAGMA table_info("{name}")').fetchall()
            table['colunas'] = [(row[1], row[2] or 'TEXT') for row in columns if row[1] != FID]
            present = {column.upper(): column for column, _ in table['colunas']}
            wanted = ['COD_ID'] + (list(JOIN_COLUMNS) if name.startswith(INDEXED_ENTITIES) else [])
            for column in wanted:
                if column in present and name != column:
                    connection.execute(f'CREATE INDEX "ix_{name}_{column}" ON "{name}"("{present[column]}")')
            if name in JOIN_COLUMNS and 'COD_ID' in present and 'COD_ID' not in wanted:
                connection.execute(f'CREATE INDEX "ix_{name}_COD_ID" ON "{name}"("{present["COD_ID"]}")')
        progress('Calculando estatísticas de consulta…', 97)
        connection.executescript('PRAGMA analysis_limit=2000; ANALYZE;')
        connection.execute(f'CREATE TABLE {META} (conteudo TEXT)')
        connection.execute(f'INSERT INTO {META} VALUES (?)', (json.dumps(
            {'versao': INDEX_VERSION, 'assinatura': mark, 'criado_em': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
             'tabelas': tables}, ensure_ascii=False),))
        connection.commit()
    finally:
        connection.close()


def _add_coordinates(source, connection, table, cancelled):
    """Store a representative point so results can be located without a GIS join."""
    from osgeo import osr

    layer = source.GetLayerByName(table['origem'])
    definition = layer.GetLayerDefn()
    transform = _to_geographic(osr, layer.GetSpatialRef())
    ignored = [definition.GetFieldDefn(i).GetName() for i in range(definition.GetFieldCount())]
    layer.SetIgnoredFields(ignored)
    connection.execute(f'ALTER TABLE "{table["nome"]}" ADD COLUMN "LON" REAL')
    connection.execute(f'ALTER TABLE "{table["nome"]}" ADD COLUMN "LAT" REAL')

    def points():
        layer.ResetReading()
        for number, feature in enumerate(layer):
            if number % 20_000 == 0 and cancelled():
                raise Cancelled()
            geometry = feature.GetGeometryRef()
            if geometry is None or geometry.IsEmpty():
                continue
            if table['geometria'] == 'polígono' or geometry.GetPointCount() != 1:
                geometry = geometry.Centroid()
            if transform is not None:
                geometry = geometry.Clone()
                geometry.Transform(transform)
            x, y = geometry.GetX(), geometry.GetY()
            if math.isfinite(x) and math.isfinite(y):
                yield x, y, feature.GetFID()

    try:
        connection.executemany(f'UPDATE "{table["nome"]}" SET LON=?, LAT=? WHERE {FID}=?', points())
    finally:
        layer.SetIgnoredFields([])


def _to_geographic(osr, spatial_ref):
    if spatial_ref is None or spatial_ref.IsGeographic():
        return None
    target = osr.SpatialReference()
    target.ImportFromEPSG(4674)
    for reference in (spatial_ref, target):
        reference.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return osr.CoordinateTransformation(spatial_ref, target)


# ---------------------------------------------------------- SQL extra functions
def _numeric(function):
    def call(*values):
        try:
            result = function(*(float(value) for value in values))
        except (TypeError, ValueError, OverflowError, ZeroDivisionError):
            return None
        return result if math.isfinite(result) else None
    return call


def distance_km(lat1, lon1, lat2, lon2):
    """Great-circle distance between two points in degrees."""
    a, b = math.radians(lat1), math.radians(lat2)
    h = math.sin((b - a) / 2)**2 + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon1) / 2)**2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


def _unaccent(value):
    if value is None:
        return None
    return ''.join(c for c in unicodedata.normalize('NFD', str(value)) if not unicodedata.combining(c))


SCALARS = {
    'sqrt': (1, math.sqrt), 'power': (2, math.pow), 'pow': (2, math.pow), 'exp': (1, math.exp), 'ln': (1, math.log),
    'log': (1, math.log10), 'log10': (1, math.log10), 'log2': (1, math.log2), 'mod': (2, math.fmod),
    'ceil': (1, math.ceil), 'ceiling': (1, math.ceil), 'floor': (1, math.floor), 'trunc': (1, math.trunc),
    'radians': (1, math.radians), 'degrees': (1, math.degrees), 'sin': (1, math.sin), 'cos': (1, math.cos),
    'tan': (1, math.tan), 'asin': (1, math.asin), 'acos': (1, math.acos), 'atan': (1, math.atan),
    'atan2': (2, math.atan2), 'pi': (0, lambda: math.pi),
}


class _Values:
    def __init__(self):
        self.values, self.fraction = array('d'), 0.5

    def step(self, value, fraction=None):
        if fraction is not None:
            self.fraction = float(fraction) / 100
        try:
            number = float(value)
        except (TypeError, ValueError):
            return
        if math.isfinite(number):
            self.values.append(number)

    def finalize(self):
        if not self.values or not 0 <= self.fraction <= 1:
            return None
        import numpy as np
        return float(np.quantile(np.frombuffer(self.values, dtype='float64'), self.fraction))


class _Spread:
    """Welford's online variance: stable and constant in memory."""
    sample, root = True, True

    def __init__(self):
        self.count, self.mean, self.total = 0, 0.0, 0.0

    def step(self, value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return
        self.count += 1
        delta = number - self.mean
        self.mean += delta / self.count
        self.total += delta * (number - self.mean)

    def finalize(self):
        divisor = self.count - 1 if self.sample else self.count
        if divisor <= 0:
            return None
        variance = self.total / divisor
        return math.sqrt(variance) if self.root else variance


def _spread(sample, root):
    return type('Spread', (_Spread,), {'sample': sample, 'root': root})


AGGREGATES = {
    'median': (1, _Values), 'percentile': (2, _Values),
    'stddev': (1, _spread(True, True)), 'stddev_samp': (1, _spread(True, True)), 'stddev_pop': (1, _spread(False, True)),
    'variance': (1, _spread(True, False)), 'var_samp': (1, _spread(True, False)), 'var_pop': (1, _spread(False, False)),
}
SQLITE_FUNCTIONS = COMMON_FUNCTIONS - {'percentile_cont', 'percentile_disc', 'to_char', 'to_date', 'to_number'}
_SELECT, _READ, _FUNCTION, _RECURSIVE = 21, 20, 31, 33  # Authorizer action codes.


class LocalEngine:
    """Read-only SQL over any number of downloaded bases.

    A base is prepared and attached when something needs it, so having many
    costs nothing; ``progress`` follows a preparation started by a question.
    """

    dialect = 'sqlite'

    def __init__(self, bases, municipalities=None, progress=lambda message, percent: None, activities=()):
        if not bases:
            raise BaseError('Nenhuma base baixada.')
        self.bases, self.progress = {base.schema: base for base in bases}, progress
        self.signature = tuple((base.name, signature(base.gdb)) for base in bases)
        self._tables, self._hidden_by = {}, {}  # Only of attached bases, the least recently used first.
        self._lock = threading.RLock()
        self._internal, self._read = False, set()
        self._connection = sqlite3.connect(':memory:', uri=True, check_same_thread=False, cached_statements=0)
        try:
            self._references = self._load_references(municipalities or {}, activities)
            self._connection.execute('PRAGMA trusted_schema=OFF')
            self._connection.execute('PRAGMA temp_store=DEFAULT')
            self._register_functions()
            self._connection.execute('PRAGMA query_only=ON')
            self._connection.set_authorizer(self._authorize)
        except Exception:
            self._connection.close()
            raise

    def close(self):
        with self._lock:
            self._connection.close()

    def interrupt(self):
        self._connection.interrupt()

    def _load_references(self, municipalities, activities):
        names = set()
        for code in domains():
            columns = domain_columns(code)
            types = {'VALOR': 'REAL'}
            self._connection.execute(
                f'CREATE TABLE "{code}" (' + ', '.join(f'"{c}" {types.get(c, "TEXT")}' for c in columns) + ')')
            self._connection.executemany(f'INSERT INTO "{code}" VALUES ({", ".join("?" * len(columns))})',
                                         [row[:len(columns)] for row in domain_rows(code)])
            names.add(code)
        self._connection.execute(f'CREATE TABLE {MUNICIPALITIES} (COD_ID TEXT PRIMARY KEY, NOME TEXT, UF TEXT)')
        rows = []
        for code, label in municipalities.items():
            match = re.fullmatch(r'(.*) \((\w\w)\)', label)
            rows.append((code, match[1], match[2]) if match else (code, label, None))
        self._connection.executemany(f'INSERT INTO {MUNICIPALITIES} VALUES (?, ?, ?)', rows)
        self._connection.execute(f'CREATE TABLE {ACTIVITIES} ({" TEXT, ".join(ACTIVITY_COLUMNS)} TEXT)')
        self._connection.executemany(f'INSERT INTO {ACTIVITIES} VALUES (?, ?, ?, ?, ?)', activities)
        self._connection.commit()
        return names | {MUNICIPALITIES, ACTIVITIES}

    def reference_end(self, schema):
        """Last day of the reference period, read from the geodatabase without preparing it."""
        from osgeo import gdal
        gdal.PushErrorHandler('CPLQuietErrorHandler')
        try:
            dataset = _open_gdb(gdal, self.bases[schema].gdb)
            layer = dataset.GetLayerByName('BASE')
            feature = layer.GetNextFeature() if layer is not None else None
            return feature.GetFieldAsString('DAT_FNL') if feature is not None else None
        except (RuntimeError, BaseError, KeyError):
            return None
        finally:
            gdal.PopErrorHandler()

    def prepare(self, schema, cancelled=lambda: False):
        """Make sure a base has an index of its current download."""
        self._open([schema], cancelled)

    def _open(self, schemas, cancelled=lambda: False):
        """Prepare and attach the bases of the next statement, read-only."""
        if len(schemas) > MAX_ATTACHED:
            raise QueryRejected(f'Uma consulta usa até {MAX_ATTACHED} bases abertas do arquivo. Divida em consultas menores.')
        with self._lock:
            for schema in schemas:
                base = self.bases[schema]
                if not base.ready:
                    self._detach(schema)
                    build_index(base, self.progress, cancelled)
            while len(set(self._tables) | set(schemas)) > MAX_ATTACHED:
                self._detach(next(name for name in self._tables if name not in schemas))
            for schema in schemas:
                if schema in self._tables:
                    self._tables[schema] = self._tables.pop(schema)  # Most recently used.
                    continue
                self._internal = True
                try:
                    uri = self.bases[schema].index.resolve().as_uri() + '?mode=ro'
                    self._connection.execute(f'ATTACH DATABASE ? AS "{schema}"', (uri,))
                    names = self._connection.execute(
                        f'SELECT name FROM "{schema}".sqlite_master WHERE type IN (\'table\', \'view\')').fetchall()
                finally:
                    self._internal = False
                tables = {table.name.upper(): table for table in self.bases[schema].tables}
                self._tables[schema], self._hidden_by[schema] = tables, {name.upper() for (name,) in names} - set(tables)

    def _detach(self, schema):
        if self._tables.pop(schema, None) is not None:
            self._hidden_by.pop(schema)
            self._internal = True
            try:
                self._connection.execute(f'DETACH DATABASE "{schema}"')
            finally:
                self._internal = False

    def _register_functions(self):
        for name, (arguments, function) in SCALARS.items():
            try:
                self._connection.execute(f'SELECT {name}({", ".join(["1"] * arguments)})').fetchone()
            except sqlite3.OperationalError:
                self._connection.create_function(name, arguments, _numeric(function), deterministic=True)
        self._connection.create_function('distancia_km', 4, _numeric(distance_km), deterministic=True)
        self._connection.create_function('unaccent', 1, _unaccent, deterministic=True)
        for name, (arguments, factory) in AGGREGATES.items():
            self._connection.create_aggregate(name, arguments, factory)
        if hasattr(self._connection, 'setlimit'):
            self._connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 32 * 1024**2)
        if hasattr(self._connection, 'setconfig'):
            # A mistyped "column" must fail instead of becoming a text literal.
            self._connection.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)

    def _authorize(self, action, first, second, database, _origin):
        if self._internal or action in (_SELECT, _RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == _FUNCTION:
            return sqlite3.SQLITE_OK if (second or '').lower() in SQLITE_FUNCTIONS else sqlite3.SQLITE_DENY
        if action != _READ:
            return sqlite3.SQLITE_DENY
        name, schema = (first or '').upper(), (database or '').lower()
        if schema in self._tables:
            if name not in self._tables[schema]:
                return sqlite3.SQLITE_DENY
            self._read.add((schema, name))
            return sqlite3.SQLITE_OK
        if schema == 'main':
            return sqlite3.SQLITE_OK if name in self._references else sqlite3.SQLITE_DENY
        if schema:
            return sqlite3.SQLITE_DENY
        # Without a database name SQLite reports a table read only for its row
        # count, or a CTE/subquery alias. Internal tables stay out of reach.
        if name.startswith('SQLITE_') or any(name in names for names in self._hidden_by.values()):
            return sqlite3.SQLITE_DENY
        owner = next((s for s, tables in self._tables.items() if name in tables), None)
        if owner and name not in self._references:
            self._read.add((owner, name))
        return sqlite3.SQLITE_OK

    # ------------------------------------------------------------- catalogue
    def tables(self, schema):
        base = self.bases[schema]
        return base.tables if base.meta else []

    def table(self, schema, name):
        return next((table for table in self.tables(schema) if table.name.upper() == name.upper()), None)

    def sample(self, schema, name, size=400):
        """Rows picked at random by id, so wide tables are not scanned."""
        with self._lock:
            self._open([schema])
            table = self._tables[schema][name.upper()]
            self._internal = True
            try:
                low, high = self._connection.execute(
                    f'SELECT min({FID}), max({FID}) FROM "{schema}"."{table.name}"').fetchone()
                if low is None:
                    return []
                chooser = random.Random(0)
                ids = range(low, high + 1) if high - low < size else chooser.sample(range(low, high + 1), size)
                columns = ', '.join(f'"{c}"' for c, _ in table.columns)
                rows = []
                ids = list(ids)
                for start in range(0, len(ids), 200):
                    part = ids[start:start + 200]
                    rows += self._connection.execute(
                        f'SELECT {columns} FROM "{schema}"."{table.name}" WHERE {FID} IN ({", ".join("?" * len(part))})',
                        part).fetchall()
                return rows
            finally:
                self._internal = False

    # --------------------------------------------------------------- queries
    def query(self, sql, max_rows=5000, timeout=90, cancelled=lambda: False):
        statement, tokens = check_statement(sql, 'sqlite', SQLITE_FUNCTIONS)
        named = [schema for schema in self.bases if schema.upper() in qualifiers(tokens)]
        started = time.monotonic()
        stopped = []

        def watch():
            if cancelled():
                stopped.append('cancel')
            elif time.monotonic() - started > timeout:
                stopped.append('timeout')
            return 1 if stopped else 0

        with self._lock:
            self._open(named or list(self.bases)[:1 if len(self.bases) == 1 else 0], cancelled)
            started = time.monotonic()
            self._read = set()
            self._connection.set_progress_handler(watch, 20_000)
            try:
                cursor = self._connection.execute(statement)
                rows = cursor.fetchmany(max_rows + 1)
                columns = [item[0] for item in cursor.description or []]
                cursor.close()
            except sqlite3.Error as error:
                if 'cancel' in stopped:
                    raise Cancelled() from None
                if 'timeout' in stopped:
                    raise QueryFailed(f'A consulta passou de {timeout} segundos e foi interrompida. '
                                      'Filtre ou agregue antes de juntar tabelas grandes.') from None
                raise self._explain(error) from None
            except sqlite3.Warning as error:
                raise QueryRejected('Envie uma consulta por vez.') from error
            finally:
                self._connection.set_progress_handler(None, 0)
            read = set(self._read)
        self._check_ambiguity(read, tokens)
        clean = [[_plain(value) for value in row] for row in rows[:max_rows]]
        sources = tuple(sorted((self.bases[schema].name, name) for schema, name in read))
        return QueryResult(statement, columns, clean, len(rows) > max_rows, time.monotonic() - started, sources)

    def _check_ambiguity(self, read, tokens):
        if len(self.bases) < 2:
            return
        named = qualifiers(tokens)
        for schema, name in read:
            if schema.upper() not in named:
                raise QueryRejected(f'Há mais de uma base: escreva a base antes da tabela, como em {schema}.{name}.')

    def _explain(self, error):
        message = str(error)
        if 'not authorized' in message or 'prohibited' in message:
            return QueryRejected('A consulta tenta usar algo fora das bases BDGD. Use somente as tabelas listadas '
                                 'e funções de leitura.')
        if 'no such table' in message:
            wanted = message.rsplit(':', 1)[-1].strip()
            return QueryFailed(f'Tabela inexistente: {wanted}. Escreva base.TABELA, com uma base de listar_bases e uma tabela de '
                               'listar_tabelas.')
        return QueryFailed(f'Erro no SQL: {message}')

    # ------------------------------------------------------------ map support
    def whole_table(self, schema, name, condition=''):
        """``(entry, rows)`` of a layer to be drawn from the geodatabase, after checking the filter."""
        self.prepare(schema)
        table = self.table(schema, name)
        if table is None:
            raise QueryFailed(f'A tabela {name} não existe em {schema}.')
        if not table.geometry:
            raise QueryFailed(f'{table.name} não tem geometria própria no arquivo. Use sql com localizar_por.')
        entry = {'table': table.name, 'layer': table.source}
        if not condition:
            return entry, table.rows
        return entry, self.query(f'SELECT count(*) FROM {schema}.{table.name} WHERE {condition}').rows[0][0]

    def locate(self, schema, name, identifiers, limit=5000):
        """Find the elements with the given ``COD_ID`` values; see :class:`Places`."""
        self.prepare(schema)
        tables = {table.name.upper(): table for table in self.bases[schema].tables}
        table = tables.get(name.upper())
        if table is None:
            raise QueryFailed(f'A tabela {name} não existe em {schema}.')
        columns = {c.upper(): c for c, _ in table.columns}
        if 'COD_ID' not in columns:
            raise QueryFailed(f'A tabela {table.name} não tem COD_ID para ser localizada no mapa.')
        wanted, segments = list(dict.fromkeys(identifiers))[:limit], tables.get(CIRCUITS.get(table.name, ''))
        prefix = f'"{schema}".'
        if table.geometry:
            kind, layer = 'fid', table.source
            sql = f'SELECT "COD_ID", {FID} FROM {prefix}"{table.name}" WHERE "COD_ID" IN ({{marks}})'
        elif segments is not None:
            kind, layer = 'fid', segments.source
            sql = (f'SELECT "{table.name}", {FID} FROM {prefix}"{segments.name}" WHERE "{table.name}" IN ({{marks}}) '
                   f'LIMIT {MAX_SEGMENTS}')
        elif 'PN_CON' in columns and 'PONNOT' in tables:
            kind, layer = 'ponto', ''
            sql = (f'SELECT t."COD_ID", p.LON, p.LAT FROM {prefix}"{table.name}" t JOIN {prefix}"PONNOT" p '
                   f'ON p."COD_ID" = t."{columns["PN_CON"]}" WHERE t."COD_ID" IN ({{marks}}) AND p.LON IS NOT NULL')
        else:
            raise QueryFailed(f'{table.name} não tem geometria nem ponto de conexão (PN_CON) nesta base.')
        found = {}
        with self._lock:
            self._open([schema])
            self._internal = True
            try:
                for start in range(0, len(wanted), 400):
                    part = wanted[start:start + 400]
                    for code, *place in self._connection.execute(sql.format(marks=', '.join('?' * len(part))), part):
                        found.setdefault(code, []).append(place[0] if kind == 'fid' else tuple(place))
            finally:
                self._internal = False
        return Places(kind, found, layer)


def _plain(value):
    if isinstance(value, bytes):
        return '(dado binário)'
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value
