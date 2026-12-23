"""Import, original/dev protections and AI changes against a real, isolated PostgreSQL.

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
root = ROOT / 'logs' / ('import-integration-' + secrets.token_hex(6))
(root / 'downloads').mkdir(parents=True)
os.environ['PGPASSFILE'] = str(root / 'pgpass.conf')
from bdgd_aneel_manager.assistant.postgres_base import PostgresEngine
from bdgd_aneel_manager.assistant.tools import Toolbox
from bdgd_aneel_manager.assistant.workspace import Workspace
from bdgd_aneel_manager.managed_database import ManagedDatabase
from bdgd_aneel_manager.postgres_catalog import read_entries
from bdgd_aneel_manager.postgres_import import ImportCancelled, ImportFailed, PostgresImporter
from bdgd_aneel_manager.tests.bdgd_fixture import make_base
from psycopg2 import connect

for name in ('postgresql.zip', 'postgis.zip'):
    shutil.copyfile(ROOT / 'logs/bootstrap_downloads' / name, root / 'downloads' / name)
checks = 0


def check(description, condition):
    global checks
    assert condition, description
    checks += 1
    print('ok', description, flush=True)


class Approval:
    accepts, asked = True, 0

    def approve_change(self, *_):
        self.asked += 1
        return self.accepts

    def refresh_layers(self, _schema):
        pass


manager = ManagedDatabase(root)
try:
    ready = manager.prepare()
    information = f"host={ready['host']} port={ready['port']} dbname={ready['database']} user={ready['username']}"
    gdb = make_base(Path(tempfile.mkdtemp(dir=root)))
    connection = connect(information)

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

    importer = PostgresImporter(information)
    result = importer.import_base('TESTE_RJ_2024', gdb)
    entries = read_entries(connection)
    check('original e dev aparecem no catálogo', {(e['schema'], e['dev'], e['status']) for e in entries}
          == {('teste_rj_2024', False, 'success'), ('teste_rj_2024_dev', True, 'success')} and not result['kept_dev'])
    check('contagens iguais às da geodatabase', all(sql(f'SELECT count(*) FROM teste_rj_2024."{e["table"]}"')[0][0] == e['rows']
                                                 for e in entries if not e['dev']))
    check('dev nasce igual à original', not sql('TABLE teste_rj_2024.ucbt_tab EXCEPT TABLE teste_rj_2024_dev.ucbt_tab'))
    check('original recusa mudanças até do administrador', fails('DELETE FROM teste_rj_2024.ctmt') and fails('TRUNCATE teste_rj_2024.ctmt'))
    check('dev aceita edição e numera linhas novas', sql("INSERT INTO teste_rj_2024_dev.ctmt (cod_id) VALUES ('novo') RETURNING objectid")[0][0] == 4)
    check('reimportar mantém a dev', importer.import_base('TESTE_RJ_2024', gdb)['kept_dev']
          and sql("SELECT count(*) FROM teste_rj_2024_dev.ctmt WHERE cod_id = 'novo'")[0][0] == 1)
    importer.reset_dev('TESTE_RJ_2024')
    check('refazer a dev descarta as mudanças', sql('SELECT count(*) FROM teste_rj_2024_dev.ctmt')[0][0] == 3)
    sql('CREATE VIEW teste_rj_2024_dev.v AS SELECT * FROM teste_rj_2024.ctmt')
    try:
        importer.import_base('TESTE_RJ_2024', gdb)
        check('consulta salva não é apagada em silêncio', False)
    except ImportFailed as error:
        check('consulta salva não é apagada em silêncio', 'teste_rj_2024_dev.v' in str(error))
    sql('DROP VIEW teste_rj_2024_dev.v')
    steps = []
    try:
        PostgresImporter(information, cancelled=lambda: steps.append(1) or len(steps) > 25).import_base('OUTRA_2024', gdb)
        check('cancelar não deixa restos', False)
    except ImportCancelled:
        check('cancelar não deixa restos', not sql("SELECT 1 FROM pg_namespace WHERE nspname LIKE 'outra%'"))

    workspace, approval = Workspace(), Approval()
    workspace.activate(PostgresEngine(information, read_entries(connection)))
    tools = Toolbox(workspace, approval)

    def change(statement):
        return tools.call('alterar_dev', {'sql': statement, 'objetivo': 'teste'})

    for statement in ("UPDATE ctmt SET nome = upper(nome)", 'CREATE TABLE resumo AS SELECT mun, count(*) AS n FROM teste_rj_2024.ucbt_tab GROUP BY 1',
                      'ALTER TABLE untrmt ADD COLUMN revisado boolean', "INSERT INTO resumo (mun, n) VALUES ('x', 1)", 'DROP TABLE resumo'):
        outcome = change(statement)
        check('IA altera a dev: ' + statement[:50], not outcome.error)
    asked = approval.asked
    for statement in ("UPDATE teste_rj_2024.ctmt SET nome = 'x'", 'DROP TABLE teste_rj_2024.ctmt', 'ALTER TABLE teste_rj_2024.ctmt DISABLE TRIGGER ALL',
                      'CREATE TABLE public.x (a int)', 'DELETE FROM bdgd_admin.dev_log', 'INSERT INTO ctmt (nome) SELECT rolname FROM pg_roles',
                      "UPDATE ctmt SET nome = pg_read_file('x')", 'RESET ROLE', 'DROP SCHEMA teste_rj_2024 CASCADE', 'ALTER TABLE ctmt SET SCHEMA public',
                      'WITH x AS (DELETE FROM teste_rj_2024.ctmt RETURNING *) INSERT INTO ctmt SELECT * FROM x'):
        check('IA não consegue: ' + statement[:50], change(statement).error)
    check('nada disso chegou a pedir aprovação', approval.asked == asked)
    approval.accepts = False
    check('sem aprovação nada é gravado', change('DELETE FROM ctmt').error and sql('SELECT count(*) FROM teste_rj_2024_dev.ctmt')[0][0] == 3)
    check('mudanças ficam registradas', len(sql('SELECT * FROM bdgd_admin.dev_log')) == 5)
    workspace.close()
    connection.close()
    print(f'PASS: {checks} verificações.')
finally:
    if manager.state and (Path(manager.state['data']) / 'PG_VERSION').exists():
        manager._command('pg_ctl', ['-D', manager.state['data'], '-m', 'fast', '-w', 'stop'], checked=False)
