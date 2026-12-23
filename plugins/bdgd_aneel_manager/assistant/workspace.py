"""Bases in use and the results already obtained from them.

One workspace is shared by the chat and by the MCP server, so an external AI
sees exactly the BDGD bases the user has and nothing else.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field

from .all_bases import short_list
from .local_base import BaseError, QueryResult

MAX_RESULTS = 60
MAX_ROWS = 5000


@dataclass
class StoredResult:
    identifier: str
    purpose: str
    data: QueryResult
    origin: str = 'chat'
    extra: dict = field(default_factory=dict)

    def column(self, name):
        """Position of a result column, ignoring letter case."""
        wanted = str(name).strip().strip('"').upper()
        for index, column in enumerate(self.data.columns):
            if str(column).upper() == wanted:
                return index
        raise KeyError(name)


class Workspace:
    def __init__(self):
        self.engine = None
        self.revision = 0
        self.results = OrderedDict()
        self._counter = 0
        self._lock = threading.RLock()

    def activate(self, engine):
        """Replace the engine; results of the previous one remain readable. Returns the previous one, to be closed."""
        with self._lock:
            previous, self.engine = self.engine, engine
            self.revision += 1
        return previous if previous is not engine else None

    def require_engine(self):
        engine = self.engine
        if engine is None:
            raise BaseError('Nenhuma base disponível. O usuário precisa baixar uma no catálogo do Explorador BDGD, no QGIS.')
        return engine

    def schema(self, name=None):
        """Resolve a base written by the model or fall back to the only one."""
        engine = self.require_engine()
        if not name:
            if len(engine.bases) == 1:
                return next(iter(engine.bases))
            raise BaseError(f'Informe a base. Disponíveis: {short_list(engine.bases)}.')
        wanted = str(name).strip().strip('"').lower()
        for schema, base in engine.bases.items():
            if wanted in (schema.lower(), base.name.lower()):
                return schema
        raise BaseError(f'A base {name} não foi baixada nem importada. Disponíveis: {short_list(engine.bases)}. O usuário pode baixar '
                        'outras no catálogo do Explorador BDGD.')

    def dev_schema(self, name=None):
        """Resolve the dev copy to change; the original is never an answer."""
        bases = self.require_engine().bases
        copies = [schema for schema, base in bases.items() if getattr(base, 'dev', False)]
        if not copies:
            raise BaseError('Não há versão dev. Só bases importadas para o PostgreSQL têm uma: o usuário pode importar a base no '
                            'complemento.')
        if name:
            schema = self.schema(name)
            if schema in copies:
                return schema
            raise BaseError(f'{schema} não pode ser alterada. Versões dev: {short_list(copies)}.')
        if len(copies) > 1:
            raise BaseError(f'Informe a base. Versões dev: {short_list(copies)}.')
        return copies[0]

    def run(self, sql, purpose, cancelled=lambda: False, origin='chat'):
        return self.store(self.require_engine().query(sql, max_rows=MAX_ROWS, cancelled=cancelled), purpose, origin)

    def store(self, data, purpose, origin='chat'):
        with self._lock:
            self._counter += 1
            stored = StoredResult(f'R{self._counter}', purpose, data, origin)
            self.results[stored.identifier] = stored
            while len(self.results) > MAX_RESULTS:
                self.results.popitem(last=False)
        return stored

    def result(self, identifier):
        stored = self.results.get(str(identifier).strip().upper())
        if stored is None:
            raise BaseError(f'O resultado {identifier} não existe. Faça a consulta novamente.')
        return stored

    def close(self):
        previous = self.activate(None)
        if previous is not None:
            previous.close()
        self.results.clear()
