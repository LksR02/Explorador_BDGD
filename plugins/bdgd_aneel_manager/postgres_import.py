"""Import a downloaded geodatabase into PostgreSQL/PostGIS as original and dev.

No QGIS imports.  Tables are written to temporary schemas that the catalog does
not list and take their final names in a single transaction, so an interrupted
import never leaves half a base.  Two protections keep the original intact:
triggers refuse changes to its rows, and each dev schema belongs to a role of
its own, without write access to anything else.  The assistant changes data only
under that role.
"""
from __future__ import annotations

import os
import re
import shutil
import threading
from pathlib import Path

from .postgres_catalog import DEV_SUFFIX, quote_identifier as q

TEMPORARY = "__importando"
# PostgreSQL keeps these names for itself (SEGCON has a CMAX field): stored with a final underscore.
RESERVED = {"tableoid", "xmin", "cmin", "xmax", "cmax", "ctid"}
INDEXED = ("cod_id", "pn_con", "ctmt", "uni_tr_mt", "uni_tr_d", "mun")
ADMIN_SQL = """
CREATE SCHEMA IF NOT EXISTS bdgd_admin;
CREATE TABLE IF NOT EXISTS bdgd_admin.import_log (
  distribuidora text NOT NULL, ano integer NOT NULL, camada_origem text NOT NULL,
  schema_destino text NOT NULL, tabela_destino text NOT NULL, status text NOT NULL,
  started_at timestamptz DEFAULT now(), finished_at timestamptz, row_count bigint,
  error_message text, PRIMARY KEY(distribuidora, ano, camada_origem));
CREATE TABLE IF NOT EXISTS bdgd_admin.dev_log (
  id bigserial PRIMARY KEY, feito_em timestamptz NOT NULL DEFAULT now(), schema_dev text NOT NULL,
  origem text NOT NULL, objetivo text NOT NULL, comando text NOT NULL, linhas bigint);
CREATE OR REPLACE FUNCTION bdgd_admin.proteger_original() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'A versão original da BDGD não pode ser alterada. Faça a alteração na versão dev.';
END $$;
"""
# Views elsewhere (often in the dev copy) that a DROP ... CASCADE would silently remove.
DEPENDENTS_SQL = """
SELECT DISTINCT vn.nspname || '.' || v.relname
FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid AND d.classid = 'pg_rewrite'::regclass
JOIN pg_class v ON v.oid = r.ev_class JOIN pg_namespace vn ON vn.oid = v.relnamespace
JOIN pg_class t ON t.oid = d.refobjid AND d.refclassid = 'pg_class'::regclass JOIN pg_namespace tn ON tn.oid = t.relnamespace
WHERE tn.nspname = %s AND vn.nspname <> %s ORDER BY 1
"""


class ImportFailed(RuntimeError):
    """A readable failure, without connection details."""


class ImportCancelled(ImportFailed):
    pass


def split_name(name: str) -> tuple[str, int]:
    match = re.fullmatch(r"([A-Za-z0-9_]+)_((?:19|20)\d{2})", name)
    if not match or len(name) > 40:
        raise ImportFailed(f"O nome {name} não pode ser usado no PostgreSQL.")
    return match[1], int(match[2])


class PostgresImporter:
    def __init__(self, connection_info: str, progress=None, cancelled=None):
        self._info = connection_info
        self.progress = progress or (lambda message, percent: None)
        self.cancelled = cancelled or (lambda: False)

    # ------------------------------------------------------------- operations
    def import_base(self, name: str, gdb: str | Path) -> dict:
        """Create or update the original; the dev copy is created only when missing."""
        distributor, year = split_name(name)
        original, dev = name.lower(), name.lower() + DEV_SUFFIX
        connection = self._connect()
        try:
            self._check_space(connection, Path(gdb))
            self._prepare_admin(connection)
            keeps_dev = self._exists(connection, dev)
            staged, staged_dev = original + TEMPORARY, dev + TEMPORARY
            self._discard(connection, staged, staged_dev)
            try:
                self._execute(connection, f"CREATE SCHEMA {q(staged)}")
                layers = self._copy_geodatabase(gdb, staged, name)
                self._index(connection, staged, [table for _, table, _ in layers], 72, 80)
                if not keeps_dev:
                    self._copy_schema(connection, staged, staged_dev, 80, 97)
                self._check()
                self.progress("Concluindo a importação…", 98)
                with connection, connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '15s'")
                    self._drop(cursor, original)
                    cursor.execute(f"ALTER SCHEMA {q(staged)} RENAME TO {q(original)}")
                    self._protect(cursor, original, [table for _, table, _ in layers])
                    if keeps_dev:
                        self._grant(cursor, original, dev)
                    else:
                        cursor.execute(f"ALTER SCHEMA {q(staged_dev)} RENAME TO {q(dev)}")
                        self._own(cursor, original, dev)
                    self._log(cursor, distributor, year, original, layers)
            finally:
                self._discard(connection, staged, staged_dev)
        except Exception as error:
            raise self._readable(error) from None
        finally:
            connection.close()
        self.progress("Base importada: original e dev prontas.", 100)
        return {"original": original, "dev": dev, "kept_dev": keeps_dev, "tables": len(layers),
                "rows": sum(count for _, _, count in layers)}

    def reset_dev(self, name: str) -> dict:
        """Create the dev copy again from the original, discarding its changes."""
        distributor, year = split_name(name)
        original, dev = name.lower(), name.lower() + DEV_SUFFIX
        connection = self._connect()
        try:
            self._prepare_admin(connection)
            if not self._exists(connection, original):
                raise ImportFailed(f"A versão original {original} não existe neste banco.")
            staged = dev + TEMPORARY
            self._discard(connection, staged)
            try:
                self._copy_schema(connection, original, staged, 0, 95)
                self._check()
                with connection, connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '15s'")
                    self._drop(cursor, dev)
                    cursor.execute(f"ALTER SCHEMA {q(staged)} RENAME TO {q(dev)}")
                    self._protect(cursor, original, self._tables(cursor, original))
                    self._own(cursor, original, dev)
            finally:
                self._discard(connection, staged)
        except Exception as error:
            raise self._readable(error) from None
        finally:
            connection.close()
        self.progress("Versão dev pronta, igual à original.", 100)
        return {"original": original, "dev": dev}

    # ---------------------------------------------------------------- helpers
    def _check(self):
        if self.cancelled():
            raise ImportCancelled("Importação cancelada. Nada foi alterado no banco.")

    def _connect(self):
        try:
            from psycopg2 import connect
        except ImportError:
            raise ImportFailed("O Python deste QGIS não tem o componente psycopg2, necessário para importar.") from None
        try:
            connection = connect(self._info)
        except Exception:
            raise ImportFailed("Não foi possível conectar ao PostgreSQL. Verifique se o banco está ligado.") from None
        return connection

    @staticmethod
    def _readable(error):
        if isinstance(error, ImportFailed):
            return error
        code = getattr(error, "pgcode", None)
        if code == "55P03":
            return ImportFailed("A base está em uso por outra janela ou edição. Salve ou cancele as edições e tente novamente.")
        if code == "42501":
            return ImportFailed("O usuário desta conexão não pode criar bases e papéis neste banco.")
        if code == "53100":
            return ImportFailed("O disco ficou sem espaço. Nada foi alterado na base.")
        if code == "57014":
            return ImportCancelled("Importação cancelada. Nada foi alterado no banco.")
        message = getattr(getattr(error, "diag", None), "message_primary", None)
        return ImportFailed(f"A importação falhou: {message or type(error).__name__}. Nada foi alterado na base.")

    @staticmethod
    def _check_space(connection, gdb):
        """The drive that matters is the database's, often not the one with the downloads."""
        with connection, connection.cursor() as cursor:
            cursor.execute("SELECT host(inet_server_addr()), pg_has_role('pg_read_all_settings', 'USAGE')")
            address, allowed = cursor.fetchone()
            if not allowed or address not in (None, "127.0.0.1", "::1"):
                return  # Another computer or a restricted user: the server itself reports a full disk.
            cursor.execute("SHOW data_directory")
            folder = cursor.fetchone()[0]
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            return
        # Both versions take about three times the geodatabase; the rest is for indexing.
        size = sum(entry.stat().st_size for entry in os.scandir(gdb) if entry.is_file())
        needed = size * 4 + 2 * 1024**3
        if free < needed:
            raise ImportFailed(f"São necessários cerca de {needed / 1024**3:.0f} GiB livres em {Path(folder).drive or folder}, onde está o "
                               f"banco, para guardar original e dev; há {free / 1024**3:.0f} GiB. Em Opções avançadas de armazenamento "
                               "você pode mover o banco para outra unidade.")

    def _execute(self, connection, sql, parameters=None):
        """Run in its own transaction; cancelling interrupts the server too."""
        self._check()
        finished = threading.Event()

        def watch():
            while not finished.wait(0.25):
                if self.cancelled():
                    connection.cancel()
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute(sql, parameters)
                return cursor.fetchall() if cursor.description else None
        finally:
            finished.set()
            watcher.join()

    def _prepare_admin(self, connection):
        self._execute(connection, ADMIN_SQL)

    @staticmethod
    def _exists(connection, schema):
        with connection, connection.cursor() as cursor:
            cursor.execute("SELECT to_regnamespace(%s) IS NOT NULL", (q(schema),))
            return cursor.fetchone()[0]

    @staticmethod
    def _discard(connection, *schemas):
        """Remove leftovers of an interrupted import; only names with the temporary suffix."""
        try:
            with connection, connection.cursor() as cursor:
                for schema in schemas:
                    assert schema.endswith(TEMPORARY)
                    cursor.execute(f"DROP SCHEMA IF EXISTS {q(schema)} CASCADE")
        except Exception:
            pass  # Found and removed by the next import.

    @staticmethod
    def _drop(cursor, schema):
        cursor.execute(DEPENDENTS_SQL, (schema, schema))
        views = [name for (name,) in cursor.fetchall()]
        if views:
            raise ImportFailed(f"Há consultas salvas no banco que dependem de {schema}: {', '.join(views[:5])}. "
                               "Remova-as antes de substituir esta versão.")
        cursor.execute(f"DROP SCHEMA IF EXISTS {q(schema)} CASCADE")

    @staticmethod
    def _tables(cursor, schema):
        cursor.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                       "WHERE n.nspname = %s AND c.relkind = 'r' ORDER BY 1", (schema,))
        return [name for (name,) in cursor.fetchall()]

    def _copy_geodatabase(self, gdb, schema, name):
        """Copy every layer with GDAL; returns ``(layer, table, rows)``."""
        from osgeo import gdal

        options = {"PG_USE_COPY": "YES", "OGR_TRUNCATE": "NO"}
        previous = {key: gdal.GetThreadLocalConfigOption(key) for key in options}
        gdal.PushErrorHandler("CPLQuietErrorHandler")  # Driver messages may repeat the connection string.
        source = target = None
        try:
            for key, value in options.items():
                gdal.SetThreadLocalConfigOption(key, value)
            source = gdal.OpenEx(str(gdb), gdal.OF_VECTOR | gdal.OF_READONLY, allowed_drivers=["OpenFileGDB"])
            if source is None:
                raise ImportFailed("A geodatabase não pôde ser aberta. Baixe a base novamente.")
            layers = []
            for index in range(source.GetLayerCount()):
                layer = source.GetLayer(index)
                table = re.sub(r"\W+", "_", layer.GetName().lower())
                layers.append((layer.GetName(), table, max(0, layer.GetFeatureCount())))
            total, done = sum(max(1, count) for _, _, count in layers), 0
            for layer, table, count in layers:
                def report(fraction, _message, _data, done=done, count=count, layer=layer):
                    self.progress(f"Importando {name}: {layer}…", int((done + fraction * max(1, count)) * 72 / total))
                    return 0 if self.cancelled() else 1

                self._check()
                target = gdal.OpenEx("PG:" + self._info, gdal.OF_VECTOR | gdal.OF_UPDATE, allowed_drivers=["PostgreSQL"])
                if target is None:
                    raise ImportFailed("A conexão com o PostgreSQL foi interrompida.")
                origin = source.GetLayerByName(layer)
                spatial = origin.GetGeomType() != 100  # wkbNone
                names = [field.GetName() for field in origin.schema]
                selection = {"layers": [layer]}
                if RESERVED & {column.lower() for column in names}:
                    columns = ", ".join(f'"{column}" AS "{column}_"' if column.lower() in RESERVED else f'"{column}"' for column in names)
                    selection = {"SQLStatement": f'SELECT {columns} FROM "{layer}"', "SQLDialect": "OGRSQL"}
                try:
                    copied = gdal.VectorTranslate(target, source, options=gdal.VectorTranslateOptions(
                        **selection, layerName=table, accessMode="overwrite",
                        geometryType="PROMOTE_TO_MULTI" if spatial else "NONE",
                        layerCreationOptions=[f"SCHEMA={schema}", "LAUNDER=YES", "PRECISION=NO", "GEOMETRY_NAME=geom",
                                              "FID=objectid", "SPATIAL_INDEX=NONE"],
                        options=["-gt", "100000", "-preserve_fid"], callback=report))
                except RuntimeError:
                    copied = None
                self._check()
                if not copied:
                    raise ImportFailed(f"A camada {layer} não pôde ser gravada no PostgreSQL.")
                copied = target = origin = None  # Closing the dataset commits the layer.
                done += max(1, count)
            return layers
        finally:
            source = target = None
            gdal.PopErrorHandler()
            for key, value in previous.items():
                gdal.SetThreadLocalConfigOption(key, value)

    def _index(self, connection, schema, tables, start, end):
        """Primary key, spatial and join indexes, and statistics."""
        for position, table in enumerate(tables):
            self.progress(f"Organizando {table}…", int(start + (end - start) * position / max(1, len(tables))))
            columns = dict(self._execute(connection, """
                SELECT a.attname, t.typname FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
                WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped""", (f"{q(schema)}.{q(table)}",)))
            relation, commands = f"{q(schema)}.{q(table)}", []
            keyed = self._execute(connection, "SELECT EXISTS (SELECT 1 FROM pg_index WHERE indrelid = %s::regclass AND indisprimary)",
                                  (relation,))[0][0]
            if not keyed and "objectid" in columns:
                sequence = f"{q(schema)}.{q(table + '_objectid_seq')}"
                commands += [
                    f"ALTER TABLE {relation} ADD PRIMARY KEY (objectid)", f"CREATE SEQUENCE {sequence} OWNED BY {relation}.objectid",
                    f"SELECT setval('{sequence}', (SELECT coalesce(max(objectid), 0) + 1 FROM {relation}), false)",
                    f"ALTER TABLE {relation} ALTER COLUMN objectid SET DEFAULT nextval('{sequence}')"]
            commands += [f"CREATE INDEX ON {relation} USING gist ({q(column)})" for column, kind in columns.items()
                         if kind in ("geometry", "geography")]
            commands += [f"CREATE INDEX ON {relation} ({q(column)})" for column in INDEXED if column in columns]
            self._execute(connection, "; ".join(commands + [f"ANALYZE {relation}"]))

    def _copy_schema(self, connection, source, target, start, end):
        with connection, connection.cursor() as cursor:
            tables = self._tables(cursor, source)
        middle = start + (end - start) * 0.6
        self._execute(connection, f"CREATE SCHEMA {q(target)}")
        for position, table in enumerate(tables):
            self.progress(f"Criando a versão dev: {table}…", int(start + (middle - start) * position / max(1, len(tables))))
            self._execute(connection, f"CREATE TABLE {q(target)}.{q(table)} AS TABLE {q(source)}.{q(table)}")
        self._index(connection, target, tables, middle, end)

    @staticmethod
    def _protect(cursor, schema, tables):
        for table in tables:
            relation = f"{q(schema)}.{q(table)}"
            cursor.execute(f"DROP TRIGGER IF EXISTS bdgd_original ON {relation}")
            cursor.execute(f"CREATE TRIGGER bdgd_original BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON {relation} "
                           "FOR EACH STATEMENT EXECUTE FUNCTION bdgd_admin.proteger_original()")

    @staticmethod
    def _grant(cursor, original, dev):
        cursor.execute(f"GRANT USAGE ON SCHEMA {q(original)} TO {q(dev)}; "
                       f"GRANT SELECT ON ALL TABLES IN SCHEMA {q(original)} TO {q(dev)}")

    def _own(self, cursor, original, dev):
        """Give the dev schema to a role of the same name that can reach nothing else."""
        cursor.execute("SELECT rolsuper OR rolcanlogin FROM pg_roles WHERE rolname = %s", (dev,))
        existing = cursor.fetchone()
        if existing is None:
            cursor.execute(f"CREATE ROLE {q(dev)} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT")
        elif existing[0]:
            raise ImportFailed(f"Já existe um usuário {dev} neste banco com acesso próprio. Renomeie-o antes de criar a versão dev.")
        cursor.execute(f"GRANT {q(dev)} TO CURRENT_USER")
        cursor.execute(f"ALTER SCHEMA {q(dev)} OWNER TO {q(dev)}")
        for table in self._tables(cursor, dev):
            cursor.execute(f"ALTER TABLE {q(dev)}.{q(table)} OWNER TO {q(dev)}")
        self._grant(cursor, original, dev)

    @staticmethod
    def _log(cursor, distributor, year, schema, layers):
        cursor.execute("DELETE FROM bdgd_admin.import_log WHERE schema_destino = %s OR (distribuidora = %s AND ano = %s)",
                       (schema, distributor, year))
        for layer, table, count in layers:
            cursor.execute("INSERT INTO bdgd_admin.import_log (distribuidora, ano, camada_origem, schema_destino, tabela_destino, "
                           "status, finished_at, row_count) VALUES (%s, %s, %s, %s, %s, 'success', now(), %s)",
                           (distributor, year, layer, schema, table, count))
