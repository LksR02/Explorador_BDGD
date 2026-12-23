import json
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

from bdgd_aneel_manager.assistant import dictionary
from bdgd_aneel_manager.assistant.all_bases import AllBases, _date
from bdgd_aneel_manager.assistant.ibge import rows_of
from bdgd_aneel_manager.assistant.local_base import (
    Cancelled, LocalEngine, QueryFailed, build_index, discover_bases,
)
from bdgd_aneel_manager.assistant.postgres_base import POSTGRES_FUNCTIONS, PostgresBase, PostgresEngine
from bdgd_aneel_manager.assistant.prompt import context
from bdgd_aneel_manager.assistant.sql_guard import QueryRejected, check_statement, prepend_ctes
from bdgd_aneel_manager.postgres_catalog import catalog_entries
from bdgd_aneel_manager.assistant.tool_definitions import BY_NAME, validate
from bdgd_aneel_manager.assistant.tools import Toolbox
from bdgd_aneel_manager.assistant.workspace import Workspace
from bdgd_aneel_manager.tests.bdgd_fixture import make_base, prepared_storage

CITIES = {'3304557': 'Rio de Janeiro (RJ)', '3303302': 'Niterói (RJ)', '3301702': 'Duque de Caxias (RJ)'}
FORBIDDEN = (
    'DELETE FROM UCBT', 'UPDATE UCBT SET DIST = 1', 'INSERT INTO UCBT VALUES (1)', 'DROP TABLE UCBT',
    'WITH x AS (DELETE FROM UCBT RETURNING *) SELECT * FROM x', 'SELECT 1; SELECT 2', "ATTACH DATABASE 'x' AS y",
    'PRAGMA table_info(UCBT)', "SELECT * FROM pragma_table_info('UCBT')", "SELECT load_extension('x')",
    "SELECT readfile('C:/x')", "SELECT 1, readfile('C:/x') AS y", "SELECT writefile('a', 'b')", 'SELECT randomblob(9)',
    'SELECT * FROM sqlite_master', 'SELECT count(*) FROM sqlite_master', 'SELECT * FROM teste_rj_2024.sqlite_master',
    'SELECT * FROM _BDGD_INDICE', 'SELECT count(*) FROM _BDGD_INDICE', 'SELECT * FROM gpkg_contents',
    'SELECT * FROM (SELECT name FROM main.sqlite_schema)', '',
)


class PreparedBases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bases = {base.name: base for base in discover_bases(prepared_storage())}

    def engine(self, *names):
        engine = LocalEngine([self.bases[name] for name in names or ('TESTE_RJ_2024',)], CITIES)
        self.addCleanup(engine.close)
        return engine


class LocalBaseTests(PreparedBases):
    def test_index_keeps_every_record_and_locates_points(self):
        tables = {table.name: table for table in self.bases['TESTE_RJ_2024'].tables}
        self.assertEqual((tables['UCBT'].rows, tables['UCBT'].source, tables['UCBT'].geometry), (240, 'UCBT_tab', ''))
        self.assertEqual(tables['UNTRMT'].geometry, 'ponto')
        row = self.engine().query("SELECT round(LON, 4), round(LAT, 4) FROM UNTRMT WHERE COD_ID = 'TR-00002'").rows[0]
        self.assertEqual(row, [-43.28, -22.89])

    def test_index_is_refreshed_only_when_the_geodatabase_changes(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        gdb = make_base(root, 'OUTRA_2024')
        base = discover_bases(root)[0]
        self.assertFalse(base.ready)
        build_index(base)
        self.assertTrue(discover_bases(root)[0].ready)
        (gdb / 'novo.gdbtable').write_bytes(b'alterado')
        self.assertFalse(discover_bases(root)[0].ready)
        engine = LocalEngine(discover_bases(root))
        self.addCleanup(engine.close)
        self.assertEqual(engine.query('SELECT count(*) FROM UCBT').rows, [[240]])  # Prepared again by itself.
        self.assertTrue(discover_bases(root)[0].ready)

    def test_cancelled_preparation_leaves_no_partial_index(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        make_base(root, 'OUTRA_2024')
        base, calls = discover_bases(root)[0], []
        with self.assertRaises(Cancelled):
            build_index(base, lambda *step: calls.append(step), lambda: len(calls) > 3)
        self.assertEqual(list(base.index.parent.iterdir()), [])
        self.assertTrue(base.gdb.is_dir())

    def test_codes_and_cities_are_translated_in_sql(self):
        result = self.engine().query(
            'SELECT d.DESCR, m.NOME, m.UF, count(DISTINCT u.COD_ID) FROM UCBT u JOIN TCLASUBCLA d ON d.COD_ID = u.CLAS_SUB '
            "JOIN MUNICIPIOS m ON m.COD_ID = u.MUN WHERE u.CLAS_SUB = 'RE1' GROUP BY 1, 2, 3 ORDER BY 2")
        self.assertEqual(result.rows[0], ['Residencial', 'Duque de Caxias', 'RJ', 30])
        self.assertEqual(result.sources, (('TESTE_RJ_2024', 'UCBT'),))

    def test_statistics_match_known_values(self):
        row = self.engine().query('SELECT median(x), percentile(x, 25), round(stddev(x), 6), stddev_pop(x), sqrt(16) FROM '
                                  '(SELECT 1 AS x UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4)').rows[0]
        self.assertEqual(row, [2.5, 1.75, 1.290994, 1.118033988749895, 4.0])
        self.assertAlmostEqual(self.engine().query('SELECT distancia_km(-22.9, -43.2, -23.9, -43.2)').rows[0][0], 111.195, 2)

    def test_anything_beyond_reading_bdgd_tables_is_refused(self):
        engine = self.engine()
        for sql in FORBIDDEN:
            with self.subTest(sql), self.assertRaises((QueryRejected, QueryFailed)):
                engine.query(sql)
        self.assertEqual(engine.query('SELECT count(*) FROM UCBT').rows, [[240]])

    def test_database_refuses_by_itself_when_the_text_check_is_bypassed(self):
        engine = self.engine()
        for sql in ('DELETE FROM teste_rj_2024.UCBT', 'CREATE TABLE x (a)', "ATTACH DATABASE ':memory:' AS z",
                    'PRAGMA query_only = OFF', 'SELECT * FROM _BDGD_INDICE', 'SELECT randomblob(4)',
                    'INSERT INTO TCLASUBCLA VALUES (1, 2)'):
            with self.subTest(sql), self.assertRaises(sqlite3.DatabaseError):
                engine._connection.execute(sql).fetchall()

    def test_mistyped_column_is_an_error_and_not_a_text(self):
        with self.assertRaisesRegex(QueryFailed, 'no such column'):
            self.engine().query('SELECT CONSUMO_X FROM UCBT')

    def test_long_query_stops_by_time_and_by_request(self):
        endless = 'WITH RECURSIVE a(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM a) SELECT count(*) FROM a'
        engine, started = self.engine(), time.monotonic()
        with self.assertRaisesRegex(QueryFailed, 'interrompida'):
            engine.query(endless, timeout=0.3)
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        with self.assertRaises(Cancelled):
            engine.query(endless, cancelled=stop.is_set)
        self.assertLess(time.monotonic() - started, 5)

    def test_several_bases_require_the_base_name(self):
        engine = self.engine('TESTE_RJ_2023', 'TESTE_RJ_2024')
        with self.assertRaisesRegex((QueryRejected, QueryFailed), '(?i)escreva (a base|base.TABELA)'):
            engine.query('SELECT count(*) FROM UCBT')
        result = engine.query('SELECT 2023, sum(ENE_01) FROM teste_rj_2023.UCBT UNION ALL '
                              'SELECT 2024, sum(ENE_01) FROM teste_rj_2024.UCBT ORDER BY 1')
        self.assertNotEqual(result.rows[0][1], result.rows[1][1])
        self.assertEqual(result.sources, (('TESTE_RJ_2023', 'UCBT'), ('TESTE_RJ_2024', 'UCBT')))

    def test_elements_without_geometry_are_located_through_the_network(self):
        engine = self.engine()
        places = engine.locate('teste_rj_2024', 'UNTRMT', ['TR-00001'])
        self.assertEqual((places.kind, places.layer, places.found), ('fid', 'UNTRMT', {'TR-00001': [2]}))
        places = engine.locate('teste_rj_2024', 'UCBT', ['UC000000001', 'inexistente'])
        self.assertEqual((places.kind, list(places.found)), ('ponto', ['UC000000001']))
        places = engine.locate('teste_rj_2024', 'CTMT', ['AL-01'])
        self.assertEqual((places.layer, len(places.found['AL-01'])), ('SSDMT', 4))
        with self.assertRaises(QueryFailed):
            engine.locate('teste_rj_2024', 'BASE', ['1'])


class ManyBasesTests(unittest.TestCase):
    """Everything the user has is available at once, however many bases there are."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix='bdgd-muitas-'))
        cls.addClassCleanup(shutil.rmtree, cls.root, True)
        for number in range(13):
            make_base(cls.root, f'D{number:02d}_2024', customers=24)

    def test_more_files_than_sqlite_attaches_are_opened_as_needed(self):
        steps = []
        engine = LocalEngine(discover_bases(self.root), CITIES, lambda message, percent: steps.append(percent))
        self.addCleanup(engine.close)
        pending = sum(not base.ready for base in engine.bases.values())
        self.assertGreater(pending, 10)  # Opening them prepared nothing.
        for number in (*range(13), 0, 5):
            result = engine.query(f'SELECT count(*) FROM d{number:02d}_2024.UCBT')
            self.assertEqual((result.rows, result.sources), ([[24]], ((f'D{number:02d}_2024', 'UCBT'),)))
        self.assertEqual(steps.count(100), pending)  # Each was prepared once.
        union = ' UNION ALL '.join(f'SELECT count(*) AS n FROM d{number:02d}_2024.UCBT' for number in range(3, 13))
        self.assertEqual(engine.query(f'SELECT sum(n) FROM ({union})').rows, [[240]])
        with self.assertRaisesRegex(QueryRejected, 'até 10 bases'):
            engine.query(union + ' UNION ALL SELECT count(*) FROM d00_2024.UCBT')
        with self.assertRaises((QueryRejected, QueryFailed)):
            engine.query('SELECT * FROM d01_2024._BDGD_INDICE')

    def test_each_query_goes_to_the_source_of_its_bases(self):
        class Imported:
            dialect, signature = 'postgres', ('x',)
            bases = {f'd00_{year}': PostgresBase('D00', year, f'd00_{year}') for year in (2023, 2024)}

            def query(self, sql, **_options):
                return 'postgres'

            def reference_end(self, _schema):
                return None

            def close(self):
                pass

        engine = AllBases(Imported(), LocalEngine(discover_bases(self.root)[:3], CITIES))
        self.addCleanup(engine.close)
        self.assertEqual(list(engine.bases), ['d00_2023', 'd00_2024', 'd01_2024', 'd02_2024'])
        self.assertEqual(engine.query('SELECT 1 FROM d00_2024.ucbt_tab JOIN "d00_2023".ctmt ON true'), 'postgres')
        self.assertEqual(engine.query('SELECT count(*) FROM d01_2024.UCBT').rows, [[24]])
        with self.assertRaisesRegex(QueryRejected, 'mesma fonte'):
            engine.query('SELECT 1 FROM d00_2024.ctmt, d01_2024.CTMT')
        engine.check_years()
        self.assertEqual(engine.other_periods, {})
        workspace = Workspace()
        workspace.activate(engine)
        text = context(workspace)
        self.assertIn('PostgreSQL: d00: 2023, 2024.', text)
        self.assertIn('arquivos locais: d01: 2024, d02: 2024', text)


class PublishedYearTests(unittest.TestCase):
    def test_base_with_data_of_another_year_is_pointed_out(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        make_base(root, 'TESTE_RJ_2024')
        folder = root / 'TESTE_RJ_2023' / 'current'
        folder.mkdir(parents=True)
        shutil.copytree(root / 'TESTE_RJ_2024' / 'current' / 'TESTE_RJ_2024.gdb', folder / 'TESTE_RJ_2023.gdb')
        engine = AllBases(LocalEngine(discover_bases(root), CITIES))
        self.addCleanup(engine.close)
        engine.check_years()
        self.assertEqual(engine.other_periods, {'teste_rj_2023': '31/12/2024'})
        self.assertEqual([_date(text) for text in ('31/01/21', '2024-12-31', '31/12/2024', '', None)],
                         [(2021, 1, 31), (2024, 12, 31), (2024, 12, 31), None, None])
        self.assertFalse(any(base.ready for base in engine.bases.values()))  # Checked without preparing.
        workspace = Workspace()
        workspace.activate(engine)
        self.assertIn('ATENÇÃO: teste_rj_2023 foi publicada pela ANEEL como 2023, mas o período declarado dentro dela termina em 31/12/2024', context(workspace))
        rows = json.loads(Toolbox(workspace).call('listar_bases', {}).text)['bases']
        self.assertEqual(['atencao' in row for row in rows], [True, False])


class ToolTests(PreparedBases):
    def toolbox(self, *names, services=None):
        workspace = Workspace()
        if names:
            workspace.activate(self.engine(*names))
        return Toolbox(workspace, services)

    def test_without_an_active_base_the_model_is_told_what_to_ask(self):
        outcome = self.toolbox().call('consultar', {'sql': 'SELECT 1', 'objetivo': 'teste'})
        self.assertTrue(outcome.error)
        self.assertIn('Nenhuma base disponível', outcome.text)

    def test_catalogue_describes_meaning_links_and_care(self):
        toolbox = self.toolbox('TESTE_RJ_2024')
        bases = json.loads(toolbox.call('listar_bases', {}).text)
        self.assertEqual(bases['bases'][0]['fim'], '31/12/2024')
        self.assertIn('Nenhuma base de LIGHT', toolbox.call('listar_bases', {'distribuidora': 'Light'}).text)
        text = toolbox.call('descrever_tabela', {'tabela': 'teste_rj_2024.UCBT_tab'}).text
        for expected in ('COUNT(DISTINCT COD_ID)', 'códigos em TCLASUBCLA', 'liga a CTMT.COD_ID', 'ENE_01 … ENE_12',
                         'número de interrupções', 'SIT_ATIV'):
            self.assertIn(expected, text)

    def test_model_sees_few_rows_and_the_user_all_of_them(self):
        toolbox = self.toolbox('TESTE_RJ_2024')
        outcome = toolbox.call('consultar', {'sql': 'SELECT * FROM UCBT', 'objetivo': 'Todas as unidades'})
        answer = json.loads(outcome.text)
        self.assertLess(len(answer['linhas']), 101)
        self.assertIn('agregue no SQL', answer['aviso'])
        self.assertEqual(len(outcome.event['result'].data.rows), 240)

    def test_invalid_arguments_and_unknown_tools_return_readable_errors(self):
        toolbox = self.toolbox('TESTE_RJ_2024')
        for name, arguments in (('consultar', {'sql': 'SELECT 1'}), ('consultar', {'sql': 1, 'objetivo': 'x'}),
                                ('consultar', {'sql': 'SELECT 1', 'objetivo': 'x', 'outro': 1}), ('apagar', {}),
                                ('criar_grafico', {'resultado': 'R9', 'tipo': 'barras', 'eixo_x': 'a', 'valores': [], 'titulo': 't'})):
            with self.subTest(name=name, arguments=arguments):
                self.assertTrue(toolbox.call(name, arguments).error)
        self.assertTrue(toolbox.call('criar_grafico', {}, origin='mcp').error)

    def test_tools_that_need_the_map_say_so_without_it(self):
        toolbox = self.toolbox('TESTE_RJ_2024')
        for name, arguments in (('desenhar_camada', {'nome': 'x', 'sql': 'SELECT 1'}), ('compor_mapa', {'titulo': 'x'}), ('ver_mapa', {}), ('exportar_mapa', {})):
            with self.subTest(name):
                self.assertIn('mapa do QGIS não está disponível', toolbox.call(name, arguments).text)

    def test_nested_arguments_are_checked_with_their_place(self):
        toolbox = self.toolbox('TESTE_RJ_2024')
        layer = {'nome': 'x', 'sql': 'SELECT 1'}
        for style, expected in (({'tipo': 'bolhas'}, 'estilo.tipo deve ser um destes valores: unico'),
                                ({'itens': [{'simbolo': {'kor': 1}}]}, 'estilo.itens[1].simbolo: kor. Opções: cor'),
                                ({'tamanho_por': {'minimo': 1}}, 'Informe o argumento estilo.tamanho_por.campo'),
                                ({'quantidade': 'muitas'}, 'estilo.quantidade tem tipo inválido'), ('azul', 'estilo deve ser um objeto')):
            with self.subTest(expected):
                self.assertIn(expected, toolbox.call('desenhar_camada', {**layer, 'estilo': style}).text)
        clean = validate(BY_NAME['desenhar_camada'], {**layer, 'opacidade': '80', 'visivel': 'false', 'estilo': {'itens': [{'valor': 5}]}, 'dica': ''})
        self.assertEqual((clean['opacidade'], clean['visivel'], clean['estilo']['itens'], 'dica' in clean), (80, False, [{'valor': '5'}], False))


class DictionaryTests(unittest.TestCase):
    def test_official_codes_and_references(self):
        self.assertEqual((dictionary.source()['revisao'], len(dictionary.entities()), len(dictionary.domains())), (5, 43, 43))
        classes = dict((code, text) for code, text, _ in dictionary.domain_rows('TCLASUBCLA'))
        self.assertEqual((classes['RE1'], classes['RE2'], classes['CO1'], classes['IP']),
                         ('Residencial', 'Residencial baixa renda', 'Comercial', 'Iluminação pública'))
        voltages = {code: value for code, _, value in dictionary.domain_rows('TTEN')}
        self.assertEqual((voltages['49'], voltages['10']), (13800.0, 220.0))
        self.assertEqual(dictionary.field_info('UCBT_tab', 'CTMT'), ('Código do circuito de média tensão', ['CTMT']))
        self.assertEqual(dictionary.field_info('UCBT', 'MUN')[1], ['MUNICIPIOS'])
        self.assertIn('modelo anterior', dictionary.field_info('UCBT', 'UNI_TR_D')[0])

    def test_every_reference_exists(self):
        known = set(dictionary.entities()) | set(dictionary.domains())
        for code, entity in dictionary.entities().items():
            for name, (text, reference) in entity['campos'].items():
                with self.subTest(f'{code}.{name}'):
                    self.assertTrue(text)
                    for item in [reference] if isinstance(reference, str) else reference or []:
                        self.assertIn(item, known)

    def test_monthly_columns_are_grouped(self):
        names = ['COD_ID'] + [f'ENE_{month:02d}' for month in range(1, 13)] + ['A1', 'A2']
        self.assertEqual([label for label, _ in dictionary.group_monthly(names)], ['COD_ID', 'ENE_01 … ENE_12', 'A1', 'A2'])


class FakeCursor:
    def __init__(self, connection, name=None):
        self.connection, self.name, self.description, self.result = connection, name, [('n',)], []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, parameters=None):
        self.connection.statements.append(sql)
        if sql.startswith('SELECT rolsuper'):
            self.result = [(self.connection.superuser, True)]
        elif 'pg_proc' in sql:
            self.result = [(name,) for name in self.connection.redefined]
        elif sql.startswith('EXPLAIN'):
            if self.connection.plan is None:  # The server went away.
                self.connection.closed = 2
                raise OSError('server closed the connection: host=segredo')
            self.result = [([{'Plan': self.connection.plan}],)]
        else:
            self.result = [(7,)]

    def fetchone(self):
        return self.result[0]

    def fetchmany(self, _size=None):
        return self.result

    fetchall = fetchmany


class FakeConnection:
    closed, redefined = 0, ()

    def __init__(self, plan, superuser=True):
        self.plan, self.superuser, self.statements, self.readonly = plan, superuser, [], None

    def set_session(self, readonly, autocommit):
        self.readonly = readonly and not autocommit

    def cursor(self, name=None):
        return FakeCursor(self, name)

    def rollback(self):
        if self.closed:
            raise OSError('connection already closed')
        self.statements.append('ROLLBACK')

    def cancel(self):
        pass

    def close(self):
        self.closed = 1


class PostgresTests(unittest.TestCase):
    ENTRIES = [{'schema': 'enel_rj_2024', 'table': name, 'distributor': 'ENEL_RJ', 'year': 2024, 'rows': 5, 'geometry': '',
                'readable': True, 'status': 'success'} for name in ('ucbt_tab', 'ctmt')]

    def query(self, sql, plan, superuser=True, redefined=()):
        self.connection = FakeConnection(plan, superuser)
        self.connection.redefined = redefined
        return PostgresEngine('dsn', self.ENTRIES, CITIES, connect=lambda _: self.connection).query(sql)

    def test_plan_is_checked_before_running_with_reduced_rights(self):
        plan = {'Node Type': 'Aggregate', 'Plans': [{'Node Type': 'Seq Scan', 'Schema': 'enel_rj_2024', 'Relation Name': 'ucbt_tab'}]}
        result = self.query('SELECT count(*) FROM ucbt_tab', plan)
        self.assertEqual((result.rows, result.sources), ([[7]], (('ENEL_RJ_2024', 'UCBT_TAB'),)))
        log = self.connection.statements
        self.assertTrue(self.connection.readonly)
        order = [next(i for i, sql in enumerate(log) if sql.startswith(start)) for start in
                 ('SET LOCAL statement_timeout', 'SET LOCAL ROLE pg_read_all_data', 'EXPLAIN', 'SELECT count(*)')]
        self.assertEqual(order, sorted(order))
        self.assertEqual(log[-1], 'ROLLBACK')

    def test_lost_connection_is_explained_without_its_details(self):
        with self.assertRaisesRegex(QueryFailed, 'foi interrompida') as caught:
            self.query('SELECT count(*) FROM ucbt_tab', None)
        self.assertNotIn('segredo', str(caught.exception))

    def test_functions_rewritten_in_the_database_are_not_trusted(self):
        plan = {'Node Type': 'Seq Scan', 'Schema': 'enel_rj_2024', 'Relation Name': 'ucbt_tab'}
        self.query('SELECT upper(cod_id) FROM ucbt_tab', plan)
        with self.assertRaisesRegex(QueryRejected, 'upper foi redefinida'):
            self.query('SELECT upper(1) FROM ucbt_tab', plan, redefined=('UPPER',))

    def test_relation_outside_the_selected_schemas_never_runs(self):
        for schema, name in (('bdgd_admin', 'import_log'), ('public', 'clientes'), ('light_2024', 'ucbt_tab'), ('enel_rj_2024', 'outra')):
            plan = {'Node Type': 'Result', 'Plans': [{'Node Type': 'Seq Scan', 'Schema': schema, 'Relation Name': name}]}
            with self.subTest(f'{schema}.{name}'), self.assertRaises(QueryRejected):
                self.query('SELECT * FROM ucbt_tab', plan)
            self.assertFalse([sql for sql in self.connection.statements if sql.startswith('SELECT *')])

    def test_server_functions_and_writes_are_refused(self):
        for sql in ("SELECT pg_read_file('x')", "SELECT 1, pg_read_file('x') AS y", "SELECT * FROM t, dblink('x') AS (a int)",
                    'SELECT "pg_read_file"(\'x\')', "SELECT pg_catalog.pg_read_file('x')", "SELECT set_config('role', 'none', true)",
                    'SELECT * INTO y FROM x', 'SELECT * FROM x FOR UPDATE', "SELECT query_to_xml('select 1', true, true, '')",
                    "COPY x TO PROGRAM 'y'", 'WITH a AS (INSERT INTO x VALUES (1) RETURNING 1) SELECT * FROM a',
                    "SELECT $$a$$; DROP TABLE x", "SELECT E'\\''; DROP TABLE x --'"):
            with self.subTest(sql), self.assertRaises(QueryRejected):
                check_statement(sql, 'postgres', POSTGRES_FUNCTIONS)

    def test_catalog_ignores_the_copies_of_version_022(self):
        rows = [(schema, 'ctmt', 7, '', 'objectid', True, False, '', protected) for schema, protected in (
            ('enel_rj_2024', True), ('light_2023', False), ('enel_rj_2024_dev', False), ('enel_rj_2024__importando', False))]
        entries = catalog_entries(rows, [('enel_rj_2024', 'ctmt', 'ENEL_RJ', 2024, 'success', 9)])
        self.assertEqual([(e['schema'], e['distributor'], e['year'], e['rows'], e['status'], e['protected']) for e in entries],
                         [('enel_rj_2024', 'ENEL_RJ', 2024, 9, 'success', True),
                          ('light_2023', 'LIGHT', 2023, 7, 'sem registro de importação', False)])

    def test_reference_tables_are_added_as_constants(self):
        sql, tokens = check_statement('WITH a AS (SELECT 1) SELECT * FROM a', 'postgres', POSTGRES_FUNCTIONS)
        self.assertEqual(prepend_ctes(sql, tokens, ['z(c) AS (VALUES (1))']),
                         'WITH z(c) AS (VALUES (1)), a AS (SELECT 1) SELECT * FROM a')
        self.query('SELECT d.descr FROM ctmt c JOIN tgrutar d ON true',
                   {'Node Type': 'Seq Scan', 'Schema': 'enel_rj_2024', 'Relation Name': 'ctmt'})
        executed = next(sql for sql in self.connection.statements if sql.startswith('WITH'))
        self.assertIn("tgrutar(cod_id, descr) AS (VALUES ('0', 'Não informado')", executed)

    def test_activity_names_are_available_to_both_engines(self):
        activities = rows_of([{'id': '1012101', 'descricao': 'ABATE DE AVES', 'classe': {'grupo': {'divisao': {
            'descricao': 'FABRICAÇÃO DE PRODUTOS ALIMENTÍCIOS', 'secao': {'descricao': 'INDÚSTRIAS DE TRANSFORMAÇÃO'}}}}}])
        self.assertEqual(activities, [('1012-1/01', '1012101', 'Abate de aves', 'Fabricação de produtos alimentícios', 'Indústrias de transformação')])
        self.connection = FakeConnection({'Node Type': 'Seq Scan', 'Schema': 'enel_rj_2024', 'Relation Name': 'ctmt'})
        PostgresEngine('dsn', self.ENTRIES, CITIES, connect=lambda _: self.connection, activities=activities).query('SELECT c.descr FROM ctmt JOIN cnaes c ON true')
        self.assertTrue(any("cnaes(cod_id, numero, descr, divisao, setor) AS (VALUES ('1012-1/01'" in sql for sql in self.connection.statements))
        local = LocalEngine([base for base in discover_bases(prepared_storage()) if base.year == 2024], CITIES, activities=activities)
        self.addCleanup(local.close)
        self.assertEqual(local.query("SELECT DESCR FROM CNAES WHERE NUMERO = '1012101'").rows, [['Abate de aves']])


if __name__ == '__main__':
    unittest.main()
