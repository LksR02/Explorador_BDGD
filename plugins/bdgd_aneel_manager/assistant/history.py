"""Conversations saved on this computer, so an analysis survives closing QGIS."""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from .agent import Exchange
from .charts import Chart
from .local_base import QueryResult
from .secret_store import app_folder
from .workspace import StoredResult

SAVED_ROWS = 500


class History:
    def __init__(self, folder=None):
        self.folder = Path(folder) if folder else app_folder() / 'conversas'

    @staticmethod
    def new_identifier():
        return uuid.uuid4().hex

    def _path(self, identifier):
        if not re.fullmatch(r'[0-9a-f]{32}', identifier):
            raise ValueError('Identificador de conversa inválido.')
        return self.folder / f'{identifier}.json'

    def save(self, identifier, exchanges, bases):
        if not exchanges:
            return
        path = self._path(identifier)
        self.folder.mkdir(parents=True, exist_ok=True)
        content = {'versao': 1, 'titulo': _title(exchanges[0].question), 'bases': list(bases),
                   'atualizada': time.time(), 'trocas': [_dump(exchange) for exchange in exchanges]}
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(content, ensure_ascii=False, default=str), encoding='utf-8')
        os.replace(temporary, path)

    def recent(self, limit=20):
        """``(identifier, title, bases)`` from the newest to the oldest."""
        return [entry[:3] for entry in self.entries(limit)]

    def entries(self, limit=20):
        """``(identifier, title, bases, time)`` from the newest to the oldest."""
        if not self.folder.is_dir():
            return []
        files = sorted(((path.stat().st_mtime, path) for path in self.folder.glob('*.json')), reverse=True)
        items = []
        for moment, path in files[:limit]:
            try:
                content = json.loads(path.read_text(encoding='utf-8'))
                items.append((path.stem, content['titulo'], content.get('bases', []), moment))
            except (OSError, ValueError, KeyError):
                continue
        return items

    def load(self, identifier):
        content = json.loads(self._path(identifier).read_text(encoding='utf-8'))
        return [_load(item) for item in content['trocas']], content.get('bases', [])

    def delete(self, identifier):
        try:
            self._path(identifier).unlink()
        except OSError:
            pass


def _title(question, size=64):
    text = ' '.join(question.split())
    return text if len(text) <= size else text[:size - 1].rstrip() + '…'


def _dump(exchange):
    return {'pergunta': exchange.question, 'resposta': exchange.answer, 'fontes': exchange.sources, 'modelo': exchange.model,
            'graficos': [asdict(chart) for chart in exchange.charts], 'mapa': exchange.mapped, 'arquivos': exchange.files,
            'resultados': [{'id': item.identifier, 'objetivo': item.purpose, 'sql': item.data.sql, 'colunas': item.data.columns,
                            'linhas': item.data.rows[:SAVED_ROWS], 'fontes': item.data.sources, 'tempo': item.data.elapsed,
                            'parcial': item.data.truncated or len(item.data.rows) > SAVED_ROWS} for item in exchange.results]}


def _load(item):
    results = [StoredResult(entry['id'], entry['objetivo'], QueryResult(
        entry['sql'], entry['colunas'], entry['linhas'], entry['parcial'], entry['tempo'],
        tuple(map(tuple, entry['fontes'])))) for entry in item['resultados']]
    charts = [Chart(**{**chart, 'series': [tuple(series) for series in chart['series']]}) for chart in item['graficos']]
    return Exchange(item['pergunta'], item['resposta'], tuple(map(tuple, item['fontes'])), results, item['modelo'], {}, charts,
                    bool(item.get('mapa')), list(item.get('arquivos', [])))
