"""Read-only SQL over BDGD schemas already imported into PostgreSQL.

Same interface as ``local_base.LocalEngine``.  PostgreSQL has no per-statement
authorizer, so the limits are layered:

1. ``sql_guard`` accepts a single SELECT and a fixed set of functions;
2. the transaction is read-only, has a time limit, and gives up superuser
   rights (``pg_read_all_data`` can read tables but not server files);
3. the execution plan is inspected before running, and every relation in it
   must belong to one of the selected BDGD schemas.
"""
from __future__ import annotations

import datetime
import decimal
import json
import re
import threading
import time
from dataclasses import dataclass

from ..postgres_catalog import read_entries
from .dictionary import ACTIVITIES, MUNICIPALITIES, domain_columns, domain_rows, domains
from .ibge import COLUMNS as ACTIVITY_COLUMNS
from .local_base import (
    CIRCUITS, MAX_SEGMENTS, BaseError, Cancelled, Places, QueryFailed, QueryResult, TableInfo, _plain,
)
from .sql_guard import (
    COMMON_FUNCTIONS, GEOMETRY_FUNCTIONS, QueryRejected, check_statement, identifiers, prepend_ctes, qualifiers,
)

POSTGRES_FUNCTIONS = (COMMON_FUNCTIONS | GEOMETRY_FUNCTIONS) - {'median', 'percentile', 'distancia_km', 'typeof',
                                                                'group_concat', 'total', 'instr', 'strftime',
                                                                'julianday', 'datetime', 'printf', 'ifnull', 'iif'}
# Functions written by the database's own users that answer to a name the guard trusts. Extensions
# such as PostGIS are fine, and immutable functions cannot depend on other tables.
REDEFINED_SQL = """
SELECT DISTINCT upper(p.proname) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname <> 'pg_catalog' AND p.proname = ANY(%s) AND (p.provolatile <> 'i' OR p.prosecdef)
AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e')
"""
UNAVAILABLE = 'Não foi possível conectar ao PostgreSQL. Verifique se o banco está ligado e a conexão salva no QGIS.'
LOST_CONNECTION = {None, '57P01', '57P02', '57P03', '08000', '08003', '08006'}
# Kinds of the columns kept in a map layer, by PostgreSQL type; the others become text.
TYPES = {16: 'integer', 20: 'integer', 21: 'integer', 23: 'integer', 700: 'real', 701: 'real', 1700: 'real'}
HEX_GEOMETRY = re.compile(r'^0[01][0-9A-Fa-f]{40,}$')
COLUMNS_SQL = """
SELECT a.attname, format_type(a.atttypid, a.atttypmod)
FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum
"""


@dataclass(frozen=True)
class PostgresBase:
    distributor: str
    year: int
    schema: str
    title: str = 'PostgreSQL'
    ready, dialect = True, 'postgres'

    @property
    def name(self):
        return f'{self.distributor}_{self.year}'


def quote(name):
    return '"' + str(name).replace('"', '""') + '"'


def literal(value):
    if value is None:
        return 'NULL'
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


class PostgresEngine:
    dialect = 'postgres'

    def __init__(self, connection_info, entries, municipalities=None, connect=None, activities=()):
        if not entries:
            raise BaseError('Selecione ao menos uma base no PostgreSQL.')
        self._connection_info, self._connect = connection_info, connect
        self._municipalities, self._activities = municipalities or {}, activities
        self._entries, self.bases = {}, {}
        for entry in sorted(entries, key=lambda item: item['schema']):
            if not entry.get('readable', True) or entry.get('status') in ('running', 'failed'):
                continue
            schema = entry['schema']
            self.bases[schema] = PostgresBase(entry['distributor'], entry['year'], schema)
            self._entries.setdefault(schema, {})[entry['table'].upper()] = entry
        if not self.bases:
            raise BaseError('As bases selecionadas não têm tabelas legíveis no PostgreSQL.')
        self._columns, self._lock, self._connection = {}, threading.RLock(), None
        self._unprivileged, self._redefined = False, set()

    @classmethod
    def of_database(cls, connection_info, municipalities=None, activities=()):
        """Engine for every BDGD schema of a database; None when it has none."""
        try:
            from psycopg2 import connect
            connection = connect(connection_info)
        except Exception:
            raise BaseError(UNAVAILABLE) from None
        try:
            entries = [entry for entry in read_entries(connection)
                       if entry['readable'] and entry['status'] not in ('running', 'failed')]
        finally:
            connection.close()
        return cls(connection_info, entries, municipalities, activities=activities) if entries else None

    @property
    def signature(self):
        return self._connection_info, tuple(sorted((schema, name, entry['rows']) for schema, tables in self._entries.items()
                                                   for name, entry in tables.items()))

    def reference_end(self, schema):
        """Last day of the reference period declared in the BASE table."""
        table = self.table(schema, 'BASE')
        column = next((name for name, _ in table.columns if name.upper() == 'DAT_FNL'), None) if table else None
        if column is None:
            return None
        try:
            rows = self._internal(f'SELECT max({quote(column)}::text) FROM {quote(schema)}.{quote(table.name)}')
        except QueryFailed:
            return None
        return rows[0][0]

    def prepare(self, _schema, _cancelled=lambda: False):
        """Imported bases are always ready."""

    # ------------------------------------------------------------ connection
    def _session(self):
        if self._connection is not None and not self._connection.closed:
            return self._connection
        connection = self._open()
        try:
            connection.set_session(readonly=True, autocommit=False)
            with connection.cursor() as cursor:
                cursor.execute("SELECT rolsuper, EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pg_read_all_data') "
                               'FROM pg_roles WHERE rolname = current_user')
                superuser, available = cursor.fetchone()
                cursor.execute(REDEFINED_SQL, (sorted(POSTGRES_FUNCTIONS),))
                self._redefined = {name for (name,) in cursor.fetchall()}
            connection.rollback()
        except Exception:
            raise BaseError(UNAVAILABLE) from None
        if superuser and not available:
            connection.close()
            raise BaseError('Esta conexão usa um superusuário em uma versão antiga do PostgreSQL. Crie uma conexão com '
                            'um usuário somente leitura para usar o assistente.')
        self._unprivileged = bool(superuser)
        self._connection = connection
        return connection

    def _open(self):
        connect = self._connect
        if connect is None:
            try:
                from psycopg2 import connect
            except ImportError:
                raise BaseError('O Python deste QGIS não tem o componente psycopg2, necessário para o PostgreSQL. '
                                'Use as bases baixadas em Arquivos da ANEEL.') from None
        try:
            return connect(self._connection_info)
        except Exception:
            raise BaseError(UNAVAILABLE) from None  # Driver errors can repeat the connection string.

    def _begin(self, cursor, timeout):
        cursor.execute(f'SET LOCAL statement_timeout = {int(timeout * 1000)}')
        cursor.execute('SET LOCAL lock_timeout = 3000')
        cursor.execute('SET LOCAL standard_conforming_strings = on')
        if len(self.bases) == 1:
            cursor.execute(f'SET LOCAL search_path = {quote(next(iter(self.bases)))}, public')
        if self._unprivileged:
            cursor.execute('SET LOCAL ROLE pg_read_all_data')

    @staticmethod
    def _end(connection):
        """Leave the read-only transaction, also when the server is already gone."""
        try:
            connection.rollback()
        except Exception:
            pass  # The next query opens a new connection.

    def close(self):
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    disconnect = close  # The next query opens a new connection.

    def interrupt(self):
        connection = self._connection
        if connection is not None:
            connection.cancel()

    # ------------------------------------------------------------- catalogue
    def tables(self, schema):
        return [self._table(schema, entry, columns=False) for entry in self._entries[schema].values()]

    def table(self, schema, name):
        entry = self._entries[schema].get(name.upper()) or self._entries[schema].get(name.upper() + '_TAB')
        return self._table(schema, entry) if entry else None

    def _table(self, schema, entry, columns=True):
        key = (schema, entry['table'])
        if columns and key not in self._columns:
            self._columns[key] = tuple(self._internal(COLUMNS_SQL, key))
        return TableInfo(entry['table'], max(0, int(entry.get('rows') or 0)),
                         'geometria' if entry.get('geometry') else '', entry['table'], self._columns.get(key, ()))

    def _internal(self, sql, parameters=()):
        with self._lock:
            connection = self._session()
            try:
                with connection.cursor() as cursor:
                    self._begin(cursor, 30)
                    cursor.execute(sql, parameters)
                    return cursor.fetchall()
            except BaseError:
                raise
            except Exception as error:
                raise QueryFailed(f'Erro ao ler o PostgreSQL: {_message(error)}') from None
            finally:
                self._end(connection)

    def sample(self, schema, name, size=400):
        table = self.table(schema, name)
        columns = [c for c, kind in table.columns if not kind.startswith(('geometry', 'geography'))]
        share = min(100.0, max(0.01, 100.0 * size * 4 / max(table.rows, 1)))
        selection = ', '.join(quote(c) for c, _ in table.columns if c in columns)
        rows = self._internal(f'SELECT {selection} FROM {quote(schema)}.{quote(table.name)} '
                              f'TABLESAMPLE SYSTEM ({share:.4f}) LIMIT {int(size)}')
        by_name = [columns.index(c) if c in columns else None for c, _ in table.columns]
        return [tuple(None if i is None else row[i] for i in by_name) for row in rows]

    # --------------------------------------------------------------- queries
    def _references(self, tokens):
        """Reference tables become constant CTEs: nothing is written to the database."""
        used, definitions = identifiers(tokens), []
        for code in sorted(set(domains()) & used):
            columns = domain_columns(code)
            values = ', '.join('(' + ', '.join(literal(v) for v in row[:len(columns)]) + ')' for row in domain_rows(code))
            definitions.append(f'{code.lower()}({", ".join(c.lower() for c in columns)}) AS (VALUES {values})')
        if MUNICIPALITIES in used:
            rows = []
            for code, label in self._municipalities.items():
                match = re.fullmatch(r'(.*) \((\w\w)\)', label)
                rows.append((code, match[1], match[2]) if match else (code, label, None))
            values = ', '.join('(' + ', '.join(map(literal, row)) + ')' for row in rows or [('', None, None)])
            definitions.append(f'{MUNICIPALITIES.lower()}(cod_id, nome, uf) AS (VALUES {values})')
        if ACTIVITIES in used:
            values = ', '.join('(' + ', '.join(map(literal, row)) + ')' for row in self._activities or [('',) + (None,) * 4])
            definitions.append(f'{ACTIVITIES.lower()}({", ".join(ACTIVITY_COLUMNS).lower()}) AS (VALUES {values})')
        return definitions

    def query(self, sql, max_rows=5000, timeout=90, cancelled=lambda: False):
        statement, tokens = check_statement(sql, 'postgres', POSTGRES_FUNCTIONS)
        prepared = prepend_ctes(statement, tokens, self._references(tokens))
        with self._lock:
            connection = self._session()
            redefined = self._redefined & identifiers(tokens)
            if redefined:
                raise QueryRejected(f'A função {min(redefined).lower()} foi redefinida neste banco e não pode ser usada.')
            started, finished = time.monotonic(), threading.Event()
            watcher = threading.Thread(target=self._watch, args=(cancelled, finished, connection), daemon=True)
            watcher.start()
            try:
                with connection.cursor() as cursor:
                    self._begin(cursor, timeout)
                    cursor.execute('EXPLAIN (VERBOSE, FORMAT JSON) ' + prepared)
                    sources = self._check_plan(cursor.fetchone()[0], tokens)
                with connection.cursor(name='bdgd_consulta') as cursor:
                    cursor.execute(prepared)
                    rows = cursor.fetchmany(max_rows + 1)
                    columns = [item[0] for item in cursor.description or []]
            except (QueryRejected, QueryFailed):
                raise
            except Exception as error:
                if cancelled():
                    raise Cancelled() from None
                raise self._explain(error, timeout) from None
            finally:
                finished.set()
                self._end(connection)
        clean = [[_value(value) for value in row] for row in rows[:max_rows]]
        return QueryResult(statement, columns, clean, len(rows) > max_rows, time.monotonic() - started, sources)

    @staticmethod
    def _watch(cancelled, finished, connection):
        while not finished.wait(0.2):
            if cancelled():
                connection.cancel()
                return

    def _check_plan(self, plan, tokens):
        """Every relation the query would read must be a selected BDGD table."""
        if isinstance(plan, str):
            plan = json.loads(plan)
        relations, functions, pending = set(), set(), [item['Plan'] for item in plan]
        while pending:
            node = pending.pop()
            pending += node.get('Plans', [])
            if 'Relation Name' in node:
                relations.add((node.get('Schema', ''), node['Relation Name']))
            if 'Function Name' in node:
                functions.add(node['Function Name'])
        outside = [f'{schema}.{name}' for schema, name in relations
                   if name.upper() not in self._entries.get(schema, {})]
        if outside or functions - POSTGRES_FUNCTIONS:
            raise QueryRejected('A consulta tenta usar algo fora das bases BDGD. Use somente as tabelas listadas '
                                'e funções de leitura.')
        if len(self.bases) > 1:
            named = qualifiers(tokens)
            for schema, name in relations:
                if schema.upper() not in named:
                    raise QueryRejected(f'Há mais de uma base: escreva a base antes da tabela, como em {schema}.{name}.')
        return tuple(sorted((self.bases[schema].name, name.upper()) for schema, name in relations))

    def _explain(self, error, timeout):
        code = getattr(error, 'pgcode', None)
        if code == '57014':
            return QueryFailed(f'A consulta passou de {timeout} segundos e foi interrompida. '
                               'Filtre ou agregue antes de juntar tabelas grandes.')
        if code == '42501':
            return QueryRejected('A conexão não tem permissão para ler o que a consulta pede.')
        if code == '42P01':
            return QueryFailed(f'{_message(error)}. Escreva base.tabela, com uma base de listar_bases e uma tabela de listar_tabelas.')
        if code in LOST_CONNECTION:
            self.close()
            return QueryFailed('A conexão com o PostgreSQL foi interrompida. Tente novamente.')
        return QueryFailed(f'Erro no SQL: {_message(error)}')

    # ------------------------------------------------------------ map support
    def features(self, sql, start, add, limit, simplify=0.0, as_point=False, timeout=300, cancelled=lambda: False):
        """Send to ``add(values, wkb)`` each row of a query that returns a geometry.

        ``start(columns)`` receives ``(name, type)`` first.  Same checks as
        :meth:`query`, on a connection of its own: a map of a whole network
        may take a while and must not hold the other questions.
        """
        statement, tokens = check_statement(sql, 'postgres', POSTGRES_FUNCTIONS)
        prepared = prepend_ctes(statement, tokens, self._references(tokens))
        with self._lock:
            self._session()  # Verifies the connection and the functions rewritten in this database.
        redefined = self._redefined & identifiers(tokens)
        if redefined:
            raise QueryRejected(f'A função {min(redefined).lower()} foi redefinida neste banco e não pode ser usada.')
        connection, finished = self._open(), threading.Event()
        connection.set_session(readonly=True, autocommit=False)
        threading.Thread(target=self._watch, args=(cancelled, finished, connection), daemon=True).start()
        try:
            with connection.cursor() as cursor:
                self._begin(cursor, timeout)
                cursor.execute('EXPLAIN (VERBOSE, FORMAT JSON) ' + prepared)
                sources = self._check_plan(cursor.fetchone()[0], tokens)
                cursor.execute("SELECT oid, typname FROM pg_type WHERE typname IN ('geometry', 'geography')")
                spatial = dict(cursor.fetchall())
                cursor.execute(f'SELECT * FROM ({prepared}) AS q LIMIT 0')
                columns = [(item[0], item[1]) for item in cursor.description]
                shapes = [index for index, (_, kind) in enumerate(columns) if kind in spatial]
                if not shapes:
                    raise QueryRejected('A consulta não devolve geometria. Inclua uma coluna geom (como t.geom ou ST_Collect(t.geom) AS geom) '
                                        'ou use localizar_por para achar os elementos pelo código.')
                chosen = next((index for index in shapes if columns[index][0].lower() == 'geom'), shapes[0])
                plain = [index for index in range(len(columns)) if index not in shapes]
                shape = f'ST_Force2D(q.c{chosen}{"::geometry" if spatial[columns[chosen][1]] == "geography" else ""})'
                shape = f'CASE WHEN ST_SRID({shape}) IN (0, 4674) THEN {shape} ELSE ST_Transform({shape}, 4674) END'
                if as_point:
                    shape = f'ST_PointOnSurface({shape})'
                elif simplify:
                    shape = _simplified(shape, float(simplify))
                start([(columns[index][0], TYPES.get(columns[index][1], 'text')) for index in plain])
            names = ', '.join(f'c{index}' for index in range(len(columns)))
            selection = ', '.join([f'q.c{index}' for index in plain] + [f'ST_AsBinary({shape})'])
            with connection.cursor(name='bdgd_mapa') as cursor:
                cursor.itersize = 2000
                cursor.execute(f'SELECT {selection} FROM ({prepared}) AS q({names}) LIMIT {int(limit) + 1}')
                for count, row in enumerate(cursor, 1):
                    if count > limit:
                        raise QueryFailed(f'O resultado passa de {limit} elementos. Agrupe (por exemplo, ST_Collect por alimentador), filtre, '
                                          'ou mostre a tabela inteira com camada_completa.')
                    if row[-1] is not None:
                        add([_value(value) for value in row[:-1]], bytes(row[-1]))
        except (QueryRejected, QueryFailed):
            raise
        except Exception as error:
            if cancelled():
                raise Cancelled() from None
            raise self._explain(error, timeout) from None
        finally:
            finished.set()
            self._end(connection)
            connection.close()
        return statement, sources

    def whole_table(self, schema, name, condition=''):
        """``(entry, rows)`` of a table to be drawn directly, after checking the filter."""
        table = self.table(schema, name)
        if table is None:
            raise QueryFailed(f'A tabela {name} não existe em {schema}.')
        entry = self._entries[schema][table.name.upper()]
        if not entry.get('geometry') and not entry.get('references_ponnot'):
            raise QueryFailed(f'{table.name} não tem geometria nem ponto de conexão (PN_CON) nesta base.')
        if not condition:
            return entry, table.rows
        return entry, self.query(f'SELECT count(*) FROM {schema}.{table.name} WHERE {condition}').rows[0][0]

    def locate(self, schema, name, identifiers, limit=5000):
        """Find the elements with the given ``COD_ID`` values; see :class:`Places`."""
        table = self.table(schema, name)
        if table is None:
            raise QueryFailed(f'A tabela {name} não existe em {schema}.')
        entries, code = self._entries[schema], table.name.upper()
        entry, columns = entries[code], {c.upper(): c for c, _ in table.columns}
        if 'COD_ID' not in columns:
            raise QueryFailed(f'A tabela {table.name} não tem COD_ID para ser localizada no mapa.')
        key, segments = f't.{quote(columns["COD_ID"])}', entries.get(CIRCUITS.get(code, ''))
        origin = f'{quote(schema)}.{quote(table.name)} t'
        if entry.get('geometry'):
            geometry = f't.{quote(entry["geometry"])}'
        elif segments and segments.get('geometry'):
            key, geometry = f't.{quote(code.lower())}', f't.{quote(segments["geometry"])}'
            origin = f'{quote(schema)}.{quote(segments["table"])} t'
        elif entry.get('ponnot_geometry') and 'PN_CON' in columns:
            geometry = f'p.{quote(entry["ponnot_geometry"])}'
            origin += f' JOIN {quote(schema)}."ponnot" p ON p."cod_id" = t.{quote(columns["PN_CON"])}'
        else:
            raise QueryFailed(f'{table.name} não tem geometria nem ponto de conexão (PN_CON) nesta base.')
        found, wanted = {}, [str(value) for value in dict.fromkeys(identifiers)][:limit]
        for start in range(0, len(wanted), 1000):
            rows = self._internal(
                f'SELECT {key}::text, ST_AsBinary(ST_Transform(ST_Force2D({geometry}), 4674)) FROM {origin} '
                f'WHERE {key}::text = ANY(%s) AND {geometry} IS NOT NULL LIMIT {MAX_SEGMENTS}', (wanted[start:start + 1000],))
            for identifier, wkb in rows:
                found.setdefault(identifier, []).append(bytes(wkb))
        return Places('wkb', found)


def _simplified(shape, tolerance):
    """Fewer vertices; the network of a whole feeder also loses the repeated paths a small scale cannot show.

    Snapping to a grid before joining keeps it connected, which dropping short
    branches would not.
    """
    simple = f'ST_Simplify({shape}, {tolerance!r}, true)'
    network = f'ST_LineMerge(ST_UnaryUnion(ST_SnapToGrid({simple}, {tolerance!r})))'
    return f'CASE WHEN ST_Dimension({shape}) = 1 AND ST_NPoints({shape}) > 1000 THEN {network} ELSE {simple} END'


def _message(error):
    """First line of a server message; never the connection details."""
    diagnostics = getattr(error, 'diag', None)
    text = getattr(diagnostics, 'message_primary', None) or (str(error).splitlines() or [''])[0]
    hint = getattr(diagnostics, 'message_hint', None)
    return text + (f' ({hint})' if hint else '')


def _value(value):
    if isinstance(value, decimal.Decimal):
        return int(value) if value == value.to_integral_value() and abs(value) < 2**53 else float(value)
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)):
        return value.isoformat()
    if isinstance(value, memoryview):
        return '(dado binário)'
    if isinstance(value, str) and HEX_GEOMETRY.match(value):
        return '(geometria)'
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return _plain(value)
