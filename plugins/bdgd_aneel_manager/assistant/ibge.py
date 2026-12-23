"""Official names of economic activities (CNAE), from IBGE, kept in a local cache.

The BDGD declares only the code of each consumer's activity.
"""
from __future__ import annotations

import gzip
import json
import os
import time
import urllib.request
from pathlib import Path

URL = 'https://servicodados.ibge.gov.br/api/v2/cnae/subclasses'
MAX_AGE = 180 * 24 * 3600
COLUMNS = ('COD_ID', 'NUMERO', 'DESCR', 'DIVISAO', 'SETOR')


def _sentence(text):
    """IBGE writes in capitals, which reads badly in labels and legends."""
    clean = ' '.join(str(text).split())
    return clean[:1].upper() + clean[1:].lower()


def rows_of(payload):
    """``(1012-1/01, 1012101, Abate de aves, division, sector)`` for each activity."""
    rows = []
    for item in payload:
        number = str(item['id'])
        division = item['classe']['grupo']['divisao']
        rows.append((f'{number[:4]}-{number[4]}/{number[5:]}', number, _sentence(item['descricao']), _sentence(division['descricao']),
                     _sentence(division['secao']['descricao'])))
    return rows


def load_activities(cache):
    """Rows of the activity table; empty when there is neither internet nor cache."""
    cache, saved = Path(cache), []
    try:
        saved = [tuple(row) for row in json.loads(cache.read_text(encoding='utf-8'))['atividades']]
        if len(saved) > 1000 and time.time() - cache.stat().st_mtime < MAX_AGE:
            return saved
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        request = urllib.request.Request(URL, headers={'User-Agent': 'ExploradorBDGD (complemento QGIS)', 'Accept-Encoding': 'gzip'})
        with urllib.request.urlopen(request, timeout=20) as response:
            content = response.read()
        rows = rows_of(json.loads(gzip.decompress(content) if content.startswith(b'\x1f\x8b') else content))
        if len(rows) < 1000:
            return saved
        cache.parent.mkdir(parents=True, exist_ok=True)
        temporary = cache.with_suffix('.tmp')
        temporary.write_text(json.dumps({'fonte': URL, 'atividades': rows}, ensure_ascii=False), encoding='utf-8')
        os.replace(temporary, cache)
        return rows
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return saved  # Codes remain usable without the names.
