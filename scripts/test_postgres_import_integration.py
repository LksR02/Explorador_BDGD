"""Import, protection, cleanup of old copies and map queries against a real, isolated PostgreSQL.

Run with OSGeo4W/bin/python-qgis.bat. Needs the official ZIPs in logs/bootstrap_downloads/;
uses synthetic bases only and never touches the user's database.
"""
import os
import secrets
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'plugins'))
from bdgd_aneel_manager.assistant.all_bases import AllBases
from bdgd_aneel_manager.assistant.map_data import from_query, from_rows
from bdgd_aneel_manager.assistant.postgres_base import PostgresEngine
from bdgd_aneel_manager.assistant.tools import Toolbox
from bdgd_aneel_manager.assistant.workspace import Workspace
from bdgd_aneel_manager.postgres_catalog import read_entries
from bdgd_aneel_manager.postgres_import import ImportCancelled, ImportFailed, PostgresImporter
from bdgd_aneel_manager.tests.bdgd_fixture import make_base

# What version 0.22 left in the database for each base.
OLD_COPY = """
CREATE SCHEMA {0}_dev; CREATE TABLE {0}_dev.ctmt AS TABLE {0}.ctmt;
CREATE ROLE {0}_dev NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT; GRANT {0}_dev TO CURRENT_USER;
ALTER SCHEMA {0}_dev OWNER TO {0}_dev; ALTER TABLE {0}_dev.ctmt OWNER TO {0}_dev;
GRANT USAGE ON SCHEMA {0} TO {0}_dev; GRANT SELECT ON ALL TABLES IN SCHEMA {0} TO {0}_dev
"""


def verify(information, folder):
    from osgeo import ogr
    from psycopg2 import connect

    checks, connection = [], connect(information)

    def check(description, condition):
        assert condition, description
        checks.append(description)
        print('ok', description, flush=True)

    def sql(statement):
        with connection, connection.cursor() as cursor:
            cursor.execute(statement)
            return cursor.fetchall() if cursor.description else cursor.rowcount

    def fails(statement):
        try:
            sql(statement)
        except Exception:
            return True
        return False

    gdb = make_base(Path(folder) / 'bases')
    other = make_base(Path(folder) / 'bases', 'TESTE_RJ_2023', seed=3)
    importer = PostgresImporter(information)
    result = importer.import_base('TESTE_RJ_2024', gdb)
    importer.import_base('TESTE_RJ_2023', other)
    entries = read_entries(connection)
    check('cada base ocupa um só schema', {(e['schema'], e['status'], e['protected']) for e in entries}
          == {('teste_rj_2024', 'success', True), ('teste_rj_2023', 'success', True)} and result['schema'] == 'teste_rj_2024')
    check('contagens iguais às da geodatabase', all(sql(f'SELECT count(*) FROM {e["schema"]}."{e["table"]}"')[0][0] == e['rows'] for e in entries))
    check('a base recusa mudanças até do administrador', fails('DELETE FROM teste_rj_2024.ctmt') and fails('TRUNCATE teste_rj_2024.ctmt'))
    check('reimportar substitui a base', importer.import_base('TESTE_RJ_2024', gdb)['rows'] == result['rows'])

    sql(OLD_COPY.format('teste_rj_2024'))
    sql('CREATE SCHEMA sozinha_2020_dev')  # Without its original: not a copy, never deleted.
    check('cópias da versão 0.22 não aparecem como bases', {e['schema'] for e in read_entries(connection)} == {'teste_rj_2024', 'teste_rj_2023'})
    sql('CREATE VIEW public.consulta AS SELECT * FROM teste_rj_2024_dev.ctmt')
    try:
        importer.delete_copies()
        check('cópia usada por uma consulta salva é mantida', False)
    except ImportFailed as error:
        check('cópia usada por uma consulta salva é mantida', 'public.consulta' in str(error) and bool(sql('TABLE teste_rj_2024_dev.ctmt')))
    sql('DROP VIEW public.consulta')
    gone = importer.delete_copies()
    check('apagar cópias libera espaço e não toca na base', gone['schemas'] == ['teste_rj_2024_dev'] and gone['bytes'] > 0 and not gone['remaining']
          and sql('SELECT count(*) FROM teste_rj_2024.ctmt')[0][0] == 3)
    check('papel da cópia também sai', not sql("SELECT 1 FROM pg_roles WHERE rolname = 'teste_rj_2024_dev'"))
    check('schema sem original é preservado', bool(sql("SELECT 1 FROM pg_namespace WHERE nspname = 'sozinha_2020_dev'")))
    sql('DROP SCHEMA sozinha_2020_dev')
    steps = []
    try:
        PostgresImporter(information, cancelled=lambda: steps.append(1) or len(steps) > 25).import_base('OUTRA_2024', gdb)
        check('cancelar não deixa restos', False)
    except ImportCancelled:
        check('cancelar não deixa restos', not sql("SELECT 1 FROM pg_namespace WHERE nspname LIKE 'outra%'"))

    workspace = Workspace()
    engine = PostgresEngine(information, read_entries(connection), activities=[('1012-1/01', '1012101', 'Abate de aves', 'Alimentos', 'Indústria')])
    workspace.activate(AllBases(engine))
    tools, maps = Toolbox(workspace), Path(folder) / 'mapas'

    def query(statement):
        return tools.call('consultar', {'sql': statement, 'objetivo': 'teste'})

    check('atividades econômicas em JOIN', 'Abate de aves' in query("SELECT descr FROM cnaes WHERE cod_id = '1012-1/01'").text)
    check('busca de texto sem depender de acento', '"linhas":[[true]]' in query("SELECT lower(unaccent('ÁGUA')) LIKE '%agua%' AS achou").text.replace(' ', ''))
    for statement in ("UPDATE teste_rj_2024.ctmt SET nome = 'x'", 'DROP TABLE teste_rj_2024.ctmt', 'SELECT * FROM bdgd_admin.import_log', "SELECT pg_read_file('x')",
                      'WITH x AS (DELETE FROM teste_rj_2024.ctmt RETURNING *) SELECT * FROM x', 'SELECT rolname FROM pg_roles'):
        check('IA não consegue: ' + statement[:50], query(statement).error)

    def draw(statement, **options):
        return from_query(workspace.engine, statement, maps, 'Teste', **options)

    def shapes(data):
        source = ogr.Open(data.path)
        layer = source.GetLayer(0)
        return [(feature.items(), feature.GetGeometryRef().Clone()) for feature in layer]

    both = ' UNION ALL '.join(f"SELECT '{year}' AS ano, ctmt, sum(comp)::numeric AS km, ST_LineMerge(ST_Collect(geom)) AS geom FROM teste_rj_{year}.ssdmt GROUP BY ctmt"
                              for year in (2023, 2024))
    data = draw(both)
    items = shapes(data)
    check('rede agrupada de duas bases numa camada', (data.count, data.kind) == (6, 'LineString') and {item['ano'] for item, _ in items} == {'2023', '2024'})
    check('fontes e tipos das colunas são mantidos', data.sources == (('TESTE_RJ_2023', 'SSDMT'), ('TESTE_RJ_2024', 'SSDMT')) and isinstance(items[0][0]['km'], float))
    points = draw('SELECT cod_id, nome, geom FROM teste_rj_2024.sub', as_point=True)
    check('polígono vira ponto', points.kind == 'Point' and abs(shapes(points)[0][1].GetX() + 43.195) < 0.001)
    check('coordenadas sem sistema e em metros viram SIRGAS 2000', all(abs(shapes(draw(f'SELECT 1 AS a, {expression} AS geom FROM teste_rj_2024.sub'))[0][1].GetX() + 43.195) < 0.01
          for expression in ('ST_MakePoint(-43.195, -22.895)', 'ST_Centroid(ST_Transform(geom, 3857))', 'ST_Centroid(geom)::geography')))
    zigzag = "SELECT 'a' AS nome, ST_MakeLine(ST_SetSRID(ST_MakePoint(-43 + n * 0.0001, -22 + (n % 2) * 0.00001), 4674) ORDER BY n) AS geom FROM generate_series(1, 5000) n, teste_rj_2024.sub"
    full, light = shapes(draw(zigzag))[0][1], shapes(draw(zigzag, simplify=100))[0][1]
    check('rede simplificada fica leve e inteira', light.GetGeometryRef(0).GetPointCount() < 20 < 4000 < full.GetGeometryRef(0).GetPointCount()
          and abs(light.Length() - 0.5) < 0.01)
    stored = workspace.run('SELECT cod_id, nome FROM teste_rj_2024.conj', 'x')
    check('código numérico é localizado', from_rows(workspace.engine, workspace.schema, stored, {'tabela': 'CONJ'}, maps, 'x').count == 1)
    consumers = workspace.run('SELECT cod_id FROM teste_rj_2024.ucbt_tab LIMIT 7', 'x')
    check('consumidor aparece no ponto de conexão', from_rows(workspace.engine, workspace.schema, consumers, {'tabela': 'UCBT'}, maps, 'x').kind == 'Point')
    entry, rows = workspace.engine.whole_table('teste_rj_2024', 'SSDMT', "ctmt = 'AL-01'")
    check('tabela inteira com filtro', (entry['geometry'], rows) == ('geom', 4))
    for statement in ('SELECT cod_id FROM teste_rj_2024.ctmt', "SELECT ST_AsBinary(geom), pg_sleep(9) FROM teste_rj_2024.sub", 'SELECT geom FROM public.spatial_ref_sys',
                      'SELECT geom FROM teste_rj_2024.sub WHERE false'):
        try:
            draw(statement)
            check('mapa recusa: ' + statement[:50], False)
        except (ValueError, RuntimeError):
            check('mapa recusa: ' + statement[:50], True)
    check('nada foi escrito no banco', not sql("SELECT 1 FROM pg_class WHERE relname LIKE 'teste%' AND relkind = 'r'"))
    workspace.close()
    connection.close()
    return len(checks)


def main():
    from bdgd_aneel_manager.managed_database import ManagedDatabase

    root = ROOT / 'logs' / ('import-integration-' + secrets.token_hex(6))
    (root / 'downloads').mkdir(parents=True)
    os.environ['PGPASSFILE'] = str(root / 'pgpass.conf')
    for name in ('postgresql.zip', 'postgis.zip'):
        shutil.copyfile(ROOT / 'logs/bootstrap_downloads' / name, root / 'downloads' / name)
    manager = ManagedDatabase(root)
    try:
        ready = manager.prepare()
        information = f"host={ready['host']} port={ready['port']} dbname={ready['database']} user={ready['username']}"
        print(f'PASS: {verify(information, tempfile.mkdtemp(dir=root))} verificações.')
    finally:
        if manager.state and (Path(manager.state['data']) / 'PG_VERSION').exists():
            manager._command('pg_ctl', ['-D', manager.state['data'], '-m', 'fast', '-w', 'stop'], checked=False)


if __name__ == '__main__':
    main()
