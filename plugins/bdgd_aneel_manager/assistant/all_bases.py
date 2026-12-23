"""Every base the user has, as one engine: PostgreSQL schemas and downloaded files.

Nothing needs to be activated.  A query goes to the source of the bases it
names; a base imported into PostgreSQL is read from there, so its downloaded
file is not offered twice.
"""
from __future__ import annotations

import re

from .sql_guard import QueryRejected, qualifiers, tokenize

SOURCES = {'postgres': 'PostgreSQL', 'sqlite': 'arquivos locais'}


class AllBases:
    def __init__(self, *engines):
        self.engines, self.bases, self._owner = [engine for engine in engines if engine is not None], {}, {}
        self.other_periods = {}  # Schema -> last day it declares, when it is not December of the published year.
        for engine in self.engines:
            for schema, base in engine.bases.items():
                if schema not in self.bases:
                    self.bases[schema], self._owner[schema] = base, engine

    @property
    def signature(self):
        """Equal when nothing changed since the engines were opened."""
        return tuple(engine.signature for engine in self.engines)

    def check_years(self, cancelled=lambda: False):
        """Compare the published year with the period declared inside each base.

        ANEEL's list has files whose content belongs to another period: CHESP
        2023 repeats 2024, which would create a false jump in a series.
        """
        for schema, base in self.bases.items():
            if cancelled():
                return
            end = _date(self._owner[schema].reference_end(schema))
            if end and end[:2] != (base.year, 12):
                self.other_periods[schema] = '{2:02d}/{1:02d}/{0}'.format(*end)

    def close(self):
        for engine in self.engines:
            engine.close()

    def disconnect(self):
        """Forget database connections, for when the server is restarted."""
        for engine in self.engines:
            if engine.dialect == 'postgres':
                engine.disconnect()

    def interrupt(self):
        for engine in self.engines:
            engine.interrupt()

    def prepare(self, schema, cancelled=lambda: False):
        self._owner[schema].prepare(schema, cancelled)

    def tables(self, schema):
        return self._owner[schema].tables(schema)

    def table(self, schema, name):
        return self._owner[schema].table(schema, name)

    def sample(self, schema, name, size=400):
        return self._owner[schema].sample(schema, name, size)

    def locate(self, schema, name, identifiers, limit=5000):
        return self._owner[schema].locate(schema, name, identifiers, limit)

    def query(self, sql, **options):
        return self._source(sql).query(sql, **options)

    def features(self, sql, *arguments, **options):
        """Rows with geometry; only PostgreSQL calculates geometries in SQL."""
        source = self._source(sql)
        if not hasattr(source, 'features'):
            raise QueryRejected('Bases abertas do arquivo não têm geometria no SQL. Devolva o código do elemento e use localizar_por, ou as '
                                'colunas LON e LAT das tabelas de pontos.')
        return source.features(sql, *arguments, **options)

    def has_geometry(self, sql):
        """Whether the source of a query can return geometries."""
        return hasattr(self._source(sql), 'features')

    def whole_table(self, schema, *arguments):
        return self._owner[schema].whole_table(schema, *arguments)

    def _source(self, sql):
        if len(self.engines) == 1:
            return self.engines[0]
        try:
            names = qualifiers(tokenize(sql, 'postgres'))
        except QueryRejected:  # Quoting only valid in SQLite; its own check decides.
            names = qualifiers(tokenize(sql, 'sqlite'))
        used = {self._owner[schema].dialect: self._owner[schema] for schema in self.bases if schema.upper() in names}
        if len(used) > 1:
            groups = '; '.join(f'{SOURCES[dialect]}: ' + ', '.join(schema for schema in self.bases if schema.upper() in names
                                                                  and self._owner[schema] is engine) for dialect, engine in used.items())
            raise QueryRejected(f'Uma consulta só pode usar bases da mesma fonte ({groups}). Consulte cada fonte separadamente e junte '
                                'os resultados na resposta.')
        return next(iter(used.values()), self.engines[0])


def short_list(names, limit=30):
    """Names for a message, without flooding it when there are hundreds of bases."""
    names = list(names)
    return ', '.join(names[:limit]) + (f' e mais {len(names) - limit}' if len(names) > limit else '')


def _date(text):
    """``(year, month, day)`` from 31/12/2024, 31/01/21 or 2024-12-31."""
    text = str(text or '')
    match = re.match(r'(\d{4})-(\d\d)-(\d\d)', text)
    if match:
        return tuple(map(int, match.groups()))
    match = re.match(r'(\d\d)/(\d\d)/(\d{4}|\d\d)\b', text)
    return (int(match[3]) + (2000 if len(match[3]) == 2 else 0), int(match[2]), int(match[1])) if match else None


def period_warning(schema, base, end):
    return f'{schema} foi publicada pela ANEEL como {base.year}, mas o período declarado dentro dela termina em {end}'


def summary(bases):
    """``chesp: 2019, 2020`` for each distributor."""
    groups = {}
    for schema, base in sorted(bases.items(), key=lambda item: (item[1].distributor, item[1].year)):
        groups.setdefault(schema[:schema.index(f'_{base.year}')], []).append(str(base.year))
    return short_list([f'{prefix}: {", ".join(years)}' for prefix, years in groups.items()], 60)
