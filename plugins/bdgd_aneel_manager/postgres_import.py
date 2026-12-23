"""Import a downloaded geodatabase into PostgreSQL/PostGIS.

No QGIS imports.  Tables are written to a temporary schema that the catalog does
not list and take their final name in a single transaction, so an interrupted
import never leaves half a base.  Bases are only queried: triggers refuse
changes to their rows.
"""
from __future__ import annotations

import os
import re
import shutil
import threading
from pathlib import Path

from .postgres_catalog import COPIES_SQL, quote_identifier as q

TEMPORARY = "__importando"
COPY_SHARE = 78  # Percentage of the import spent copying; the rest is indexing.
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
CREATE OR REPLACE FUNCTION bdgd_admin.proteger_original() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'As bases da BDGD são somente para consulta. Para editar, exporte a camada para outro arquivo.';
END $$;
"""
# Views elsewhere that a DROP ... CASCADE would silently remove.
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
        """Create the base or replace it with the downloaded file."""
        distributor, year = split_name(name)
        schema = name.lower()
        staged = schema + TEMPORARY
        connection = self._connect()
        try:
            self._check_space(connection, Path(gdb))
            self._execute(connection, ADMIN_SQL)
            self._discard(connection, staged)
            try:
                self._execute(connection, f"CREATE SCHEMA {q(staged)}")
                layers = self._copy_geodatabase(gdb, staged, name)
                self._index(connection, staged, [table for _, table, _ in layers])
                self._check()
                self.progress("Concluindo a importação…", 98)
                with connection, connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '15s'")
                    self._drop(cursor, schema)
                    cursor.execute(f"ALTER SCHEMA {q(staged)} RENAME TO {q(schema)}")
                    self._protect(cursor, schema, [table for _, table, _ in layers])
                    self._log(cursor, distributor, year, schema, layers)
            finally:
                self._discard(connection, staged)
        except Exception as error:
            raise self._readable(error) from None
        finally:
            connection.close()
        self.progress("Base pronta no PostgreSQL.", 100)
        return {"schema": schema, "tables": len(layers), "rows": sum(count for _, _, count in layers)}

    def delete_copies(self) -> dict:
        """Remove the dev copies made by version 0.22, which nothing uses any more."""
        connection, removed, freed = self._connect(), [], 0
        try:
            copies = self._execute(connection, COPIES_SQL)
            for position, (schema, size) in enumerate(copies):
                self.progress(f"Apagando {schema}…", int(100 * position / len(copies)))
                self._check()
                with connection, connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '15s'")
                    self._drop(cursor, schema)
                self._drop_role(connection, schema)
                removed.append(schema)
                freed += int(size)
        except ImportCancelled:
            pass  # Each copy is removed as a whole: report the ones already gone.
        except Exception as error:
            raise self._readable(error, "Não foi possível apagar todas as cópias") from None
        finally:
            connection.close()
        self.progress("Cópias dev apagadas.", 100)
        return {"schemas": removed, "bytes": freed, "remaining": len(copies) - len(removed)}

    @staticmethod
    def _drop_role(connection, name):
        """Version 0.22 gave each copy a role without login, of the same name."""
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute("SELECT NOT (rolsuper OR rolcanlogin) FROM pg_roles WHERE rolname = %s", (name,))
                if (cursor.fetchone() or [False])[0]:
                    cursor.execute(f"REASSIGN OWNED BY {q(name)} TO CURRENT_USER")  # Nothing else is deleted with it.
                    cursor.execute(f"DROP OWNED BY {q(name)}")
                    cursor.execute(f"DROP ROLE {q(name)}")
        except Exception:
            pass  # In use by another database of this server; harmless without the schema.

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
    def _readable(error, subject="A importação falhou"):
        if isinstance(error, ImportFailed):
            return error
        code = getattr(error, "pgcode", None)
        if code == "55P03":
            return ImportFailed("A base está em uso por outra janela ou edição. Salve ou cancele as edições e tente novamente.")
        if code == "42501":
            return ImportFailed("O usuário desta conexão não pode criar nem apagar bases neste banco.")
        if code == "53100":
            return ImportFailed("O disco ficou sem espaço. Nada foi alterado na base.")
        if code == "57014":
            return ImportCancelled("Importação cancelada. Nada foi alterado no banco.")
        message = getattr(getattr(error, "diag", None), "message_primary", None)
        return ImportFailed(f"{subject}: {message or type(error).__name__}. As bases existentes não foram alteradas.")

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
        # A base takes about one and a half times its geodatabase; the rest is for indexing.
        size = sum(entry.stat().st_size for entry in os.scandir(gdb) if entry.is_file())
        needed = size * 2 + 2 * 1024**3
        if free < needed:
            raise ImportFailed(f"São necessários cerca de {needed / 1024**3:.0f} GiB livres em {Path(folder).drive or folder}, onde está o "
                               f"banco; há {free / 1024**3:.0f} GiB. Em Opções avançadas de armazenamento "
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

    @staticmethod
    def _discard(connection, schema):
        """Remove leftovers of an interrupted import; only names with the temporary suffix."""
        assert schema.endswith(TEMPORARY)
        try:
            with connection, connection.cursor() as cursor:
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
                    self.progress(f"Importando {name}: {layer}…", int((done + fraction * max(1, count)) * COPY_SHARE / total))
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

    def _index(self, connection, schema, tables):
        """Primary key, spatial and join indexes, and statistics."""
        for position, table in enumerate(tables):
            self.progress(f"Organizando {table}…", int(COPY_SHARE + (97 - COPY_SHARE) * position / max(1, len(tables))))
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

    @staticmethod
    def _protect(cursor, schema, tables):
        for table in tables:
            relation = f"{q(schema)}.{q(table)}"
            cursor.execute(f"DROP TRIGGER IF EXISTS bdgd_original ON {relation}")
            cursor.execute(f"CREATE TRIGGER bdgd_original BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON {relation} "
                           "FOR EACH STATEMENT EXECUTE FUNCTION bdgd_admin.proteger_original()")

    @staticmethod
    def _log(cursor, distributor, year, schema, layers):
        cursor.execute("DELETE FROM bdgd_admin.import_log WHERE schema_destino = %s OR (distribuidora = %s AND ano = %s)",
                       (schema, distributor, year))
        for layer, table, count in layers:
            cursor.execute("INSERT INTO bdgd_admin.import_log (distribuidora, ano, camada_origem, schema_destino, tabela_destino, "
                           "status, finished_at, row_count) VALUES (%s, %s, %s, %s, %s, 'success', now(), %s)",
                           (distributor, year, layer, schema, table, count))
