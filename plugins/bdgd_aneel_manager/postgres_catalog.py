"""What the BDGD schemas of a PostgreSQL database contain. No QGIS imports.

Each base is one schema, such as ``enel_rj_2024``.  Version 0.22 also created an
editable copy, ``enel_rj_2024_dev``; copies are no longer used and are only
listed so that the user can delete them.
"""
from __future__ import annotations

import re

COPIES_SQL = r"""
SELECT n.nspname, COALESCE(sum(pg_total_relation_size(c.oid)), 0)::bigint
FROM pg_namespace n LEFT JOIN pg_class c ON c.relnamespace=n.oid AND c.relkind='r'
WHERE n.nspname ~ '^[a-zA-Z0-9_]+_[0-9]{4}_dev$'
  AND EXISTS (SELECT 1 FROM pg_namespace o WHERE o.nspname=left(n.nspname, -4))
GROUP BY n.nspname ORDER BY n.nspname
"""
IMPORTS_SQL = ("SELECT schema_destino,tabela_destino,distribuidora,ano,status,row_count "
               "FROM bdgd_admin.import_log")
CATALOG_SQL = """
SELECT n.nspname, c.relname, c.reltuples::bigint,
       COALESCE(g.attname, ''),
       COALESCE((
         SELECT string_agg(a.attname, ',' ORDER BY a.attnum)
         FROM pg_index i JOIN pg_attribute a
           ON a.attrelid=i.indrelid AND a.attnum=ANY(i.indkey)
         WHERE i.indrelid=c.oid AND i.indisprimary
       ), ''),
       has_table_privilege(c.oid, 'SELECT'),
       EXISTS (
         SELECT 1 FROM pg_attribute r
         WHERE r.attrelid=c.oid AND r.attnum>0 AND NOT r.attisdropped
           AND lower(r.attname)='pn_con'
       ),
       COALESCE((
         SELECT pg.attname
         FROM pg_class pc
         JOIN pg_attribute pg ON pg.attrelid=pc.oid
           AND pg.attnum>0 AND NOT pg.attisdropped
           AND pg.atttypid IN (SELECT oid FROM pg_type WHERE typname IN ('geometry','geography'))
         WHERE pc.relnamespace=n.oid AND lower(pc.relname)='ponnot'
         ORDER BY pg.attnum LIMIT 1
       ), ''),
       EXISTS (SELECT 1 FROM pg_trigger tg WHERE tg.tgrelid=c.oid AND tg.tgname='bdgd_original')
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
LEFT JOIN pg_attribute g ON g.attrelid=c.oid AND g.attnum>0 AND NOT g.attisdropped
  AND g.atttypid IN (SELECT oid FROM pg_type WHERE typname IN ('geometry','geography'))
WHERE c.relkind IN ('r','p')
  AND n.nspname ~ '^[a-zA-Z0-9_]+_[0-9]{4}$'
  AND has_schema_privilege(n.oid, 'USAGE')
ORDER BY n.nspname DESC, c.relname, g.attname
"""


def catalog_entries(rows, imports):
    """Combine actual relations with optional import provenance."""
    provenance = {(str(r[0]), str(r[1])): r for r in imports}
    entries = []
    for row in rows:
        schema, table, estimate, geometry, key, readable, *semantic = row
        references_ponnot = (
            semantic[0] is True or str(semantic[0]).lower() in ("true", "t", "1")
        ) if semantic else False
        ponnot_geometry = str(semantic[1] or '') if len(semantic) > 1 else ''
        protected = str(semantic[2]).lower() in ("true", "t", "1") if len(semantic) > 2 else False
        match = re.fullmatch(r"(.+)_(\d{4})", str(schema))
        if not match:
            continue
        logged = provenance.get((str(schema), str(table)))
        counted = bool(logged) and logged[4] == "success" and logged[5] is not None
        entries.append({
            "schema": str(schema), "table": str(table),
            "distributor": str(logged[2]) if logged else match[1].upper(),
            "year": int(logged[3]) if logged else int(match[2]),
            "rows": int(logged[5]) if counted else int(estimate or 0),
            "count_source": "na importação" if counted else "estimativa",
            "status": str(logged[4]) if logged else "sem registro de importação",
            "protected": protected,
            "geometry": str(geometry or ""), "key": str(key or ""),
            "references_ponnot": references_ponnot and bool(ponnot_geometry),
            "ponnot_geometry": ponnot_geometry,
            "readable": readable is True or str(readable).lower() in ("true", "t", "1"),
        })
    return entries


def quote_identifier(value):
    """Quote a PostgreSQL identifier without treating it as SQL text."""
    return '"' + str(value).replace('"', '""') + '"'


def read_entries(connection) -> list[dict]:
    """Catalog of an open psycopg2 connection, leaving no transaction behind."""
    try:
        with connection.cursor() as cursor:
            cursor.execute(CATALOG_SQL)
            rows = cursor.fetchall()
            cursor.execute("SELECT to_regclass('bdgd_admin.import_log') IS NOT NULL")
            imports = []
            if cursor.fetchone()[0]:
                cursor.execute(IMPORTS_SQL)
                imports = cursor.fetchall()
        return catalog_entries(rows, imports)
    finally:
        connection.rollback()
