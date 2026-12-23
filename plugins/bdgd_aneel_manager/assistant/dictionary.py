"""ANEEL's BDGD dictionary: entities, fields, relationships and codes.

``dicionario_bdgd.json`` was extracted from the "Manual de Instruções da BDGD",
revision 5 (Despacho 607/2026, in force since 2026-03-01, data model 1.1).
Older publications use other names for a few entities and fields; those are
mapped below so that every published year can be described.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from ..semantic_catalog import FIELD_ALIASES, THEMES, entity_code, entity_info

DICTIONARY_PATH = Path(__file__).with_name('dicionario_bdgd.json')
# Entities and references renamed by ANEEL between data model versions.
HISTORICAL_ENTITIES = {'UNTRD': 'UNTRMT', 'UNTRS': 'UNTRAT', 'EQTRD': 'EQTRMT', 'EQTRS': 'EQTRAT', 'EQTRSX': 'EQTRAT'}
HISTORICAL_FIELDS = {
    'UNI_TR_D': ('Código da unidade transformadora de distribuição (modelo anterior)', ('UNTRD', 'UNTRMT')),
    'UNI_TR_S': ('Código da unidade transformadora de subestação (modelo anterior)', ('UNTRS', 'UNTRAT')),
    'NOM': ('Nome', ()),
    'CEG': ('Código da unidade geradora ou da geração distribuída (modelo anterior)', ()),
    'LON': ('Longitude em graus (SIRGAS 2000), calculada pelo plugin a partir da geometria', ()),
    'LAT': ('Latitude em graus (SIRGAS 2000), calculada pelo plugin a partir da geometria', ()),
}
MUNICIPALITIES, ACTIVITIES = 'MUNICIPIOS', 'CNAES'  # Names from IBGE for codes the BDGD does not explain.
_IBGE = {'MUN': [MUNICIPALITIES], 'CNAE': [ACTIVITIES]}
MONTHLY = re.compile(r'^(.*?)_?(\d{2})$')


@lru_cache(maxsize=1)
def _data():
    return json.loads(DICTIONARY_PATH.read_text(encoding='utf-8'))


def source():
    return dict(_data()['fonte'])


def entities():
    return _data()['entidades']


def domains():
    return _data()['dominios']


def official_entity(name):
    """Resolve a physical table name to its entry in the current data model."""
    code = entity_code(name)
    return entities().get(code) or entities().get(HISTORICAL_ENTITIES.get(code, ''))


def table_summary(name):
    info = entity_info(name)
    official = official_entity(name)
    return {
        'codigo': info['code'],
        'nome': info['name'] if info['known'] or not official else official['nome'],
        'descricao': info['description'],
        'tema': THEMES[info['theme']].split('·')[-1].strip(),
    }


def field_info(entity, field):
    """Return ``(description, references)`` for a physical field name."""
    upper = str(field).upper().rstrip('_')  # CMAX is stored as cmax_ in PostgreSQL.
    official = official_entity(entity) or {}
    for name, (text, reference) in (official.get('campos') or {}).items():
        if name.upper() == upper:
            references = [reference] if isinstance(reference, str) else list(reference or [])
            return text, _IBGE.get(upper, references)
    if upper in HISTORICAL_FIELDS:
        text, references = HISTORICAL_FIELDS[upper]
        return text, list(references)
    return FIELD_ALIASES.get(upper, ''), _IBGE.get(upper, [])


def domain_rows(code):
    """Codes of one domain table as ``(code, description, numeric value)``."""
    rows = []
    for key, value in domains()[code]['valores'].items():
        text, number = (value[0], value[1]) if isinstance(value, list) else (value, None)
        rows.append((key, text, number))
    return rows


def domain_columns(code):
    has_value = any(isinstance(v, list) for v in domains()[code]['valores'].values())
    return ('COD_ID', 'DESCR', 'VALOR') if has_value else ('COD_ID', 'DESCR')


def group_monthly(names):
    """Collapse ``ENE_01`` … ``ENE_12`` into one entry, keeping field order."""
    groups, order = {}, []
    for name in names:
        match = MONTHLY.match(name)
        key = match[1] if match and match[1] and 1 <= int(match[2]) <= 96 else None
        if key is None:
            order.append((name, [name]))
            continue
        if key not in groups:
            groups[key] = []
            order.append((key, groups[key]))
        groups[key].append(name)
    result = []
    for key, members in order:
        if len(members) >= 4:
            result.append((f'{members[0]} … {members[-1]}', members))
        else:
            result.extend((name, [name]) for name in members)
    return result
