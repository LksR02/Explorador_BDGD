"""Execution of the assistant's tools over the user's bases and the QGIS map."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..semantic_catalog import entity_code
from .all_bases import SOURCES, period_warning
from .dictionary import (
    ACTIVITIES, MUNICIPALITIES, domains, field_info, group_monthly, official_entity, source, table_summary,
)
from .local_base import BaseError, Cancelled, QueryFailed
from .map_data import FOLDER, MAX_ELEMENTS, LayerData, from_query, from_rows
from .prompt import DIALECTS
from .sql_guard import QueryRejected
from .tool_definitions import BY_NAME, InvalidArguments, validate

MODEL_ROWS = 100
MODEL_CHARACTERS = 14_000
MAX_LISTED, MAX_DETAILED = 120, 16

CAUTIONS = (
    (('UCBT', 'UCMT', 'UCAT'), 'A mesma unidade pode ter mais de uma linha no ano, quando muda de classe ou de grupo tarifário: '
     'conte com COUNT(DISTINCT COD_ID). SIT_ATIV = \'AT\' só aparece na linha do último período; a tabela inclui unidades '
     'desativadas. O consumo anual soma ENE_01 a ENE_12 de todas as linhas.'),
    (('UCAT',), 'Energia e demanda vêm separadas em ponta (_P_) e fora de ponta (_F_): some as duas para o total de energia.'),
    (('UGBT', 'UGMT', 'UGAT'), 'Cada linha é uma unidade geradora. Na geração distribuída, COD_ID coincide com o da unidade '
     'consumidora e CEG_GD identifica o empreendimento. ENE_xx é a energia medida na geradora, não a compensada.'),
    (('PIP',), 'Contém só a iluminação pública sem medição individual. A iluminação com medição está nas tabelas de '
     'consumidores, com CLAS_SUB = \'IP\'.'),
    (('CTMT',), 'ENE_xx é a energia medida no alimentador (kWh). PERD_* são perdas técnicas e PNT*, perdas não técnicas estimadas.'),
    (('UNTRMT',), 'POT_NOM está em kVA. POS informa o proprietário (PD: a própria distribuidora). Há transformadores desativados.'),
    (('UNTRAT',), 'POT_NOM está em MVA e as perdas, em porcentagem.'),
    (('EQTRMT', 'EQTRAT', 'EQRE'), 'POT_NOM é um código: junte com TPOTAPRT para obter a potência em VALOR (kVA).'),
    (('SSDAT', 'SSDMT', 'SSDBT', 'RAMLIG'), 'COMP é o comprimento do trecho em metros.'),
    (('BE', 'EP', 'PT', 'PNT'), 'Energia em MWh, e não em kWh como nas demais tabelas.'),
    (('CRVCRG',), 'Potência em intervalos de 15 minutos ao longo do dia (POT_01 a POT_96), por tipo de dia.'),
)


@dataclass
class Outcome:
    """What the model reads (``text``) and what the interface shows (``event``)."""
    text: str
    error: bool = False
    event: dict = field(default_factory=dict)
    image: tuple = ()  # ``(bytes, type)``, for models that can see.


class Toolbox:
    """Runs tools; ``services`` supplies what needs the QGIS interface and ``storage`` the folder of the bases."""

    def __init__(self, workspace, services=None, storage=None):
        self.workspace, self.services, self._storage = workspace, services, storage

    def call(self, name, arguments, cancelled=lambda: False, origin='chat'):
        definition = BY_NAME.get(name)
        if definition is None or (origin != 'chat' and not definition.external):
            return Outcome(f'A ferramenta {name} não existe.', True)
        try:
            values = validate(definition, arguments)
            return getattr(self, '_' + name)(values, cancelled, origin)
        except Cancelled:
            raise
        except (InvalidArguments, BaseError, QueryRejected, QueryFailed) as error:
            return Outcome(str(error), True, {'kind': 'error', 'message': str(error)})

    # ------------------------------------------------------------- catalogue
    def _listar_bases(self, values, _cancelled, _origin):
        bases = self.workspace.engine.bases if self.workspace.engine else {}
        wanted = re.sub(r'\W+', '_', values.get('distribuidora', '')).strip('_').upper()
        chosen = {schema: base for schema, base in bases.items() if wanted in base.distributor.upper()}
        rows = []
        for schema, base in list(chosen.items())[:MAX_LISTED]:
            row = {'base': schema, 'distribuidora': base.distributor, 'ano': base.year, 'fonte': SOURCES[base.dialect]}
            end = getattr(self.workspace.engine, 'other_periods', {}).get(schema)
            if end:
                row['atencao'] = period_warning(schema, base, end)
            if len(chosen) <= MAX_DETAILED:
                row.update(self._reference_period(self.workspace.engine, schema))
            rows.append(row)
        answer = {'bases': rows, 'dialetos_sql': {SOURCES[name]: DIALECTS[name] for name in dict.fromkeys(b.dialect for b in chosen.values())}}
        if len(chosen) > len(rows):
            answer['aviso'] = f'Mostradas {len(rows)} de {len(chosen)} bases. Informe a distribuidora para ver as demais.'
        if not chosen:
            answer['aviso'] = 'Nenhuma base' + (f' de {wanted}' if wanted else '') + ' foi baixada. O usuário pode baixá-la no catálogo do Explorador BDGD.'
        return Outcome(_json(answer), event={'kind': 'catalogue', 'label': 'Bases disponíveis'})

    @staticmethod
    def _reference_period(engine, schema):
        table = engine.table(schema, 'BASE')
        if table is None:
            return {}
        columns = {name.upper(): index for index, (name, _) in enumerate(table.columns)}
        rows = engine.sample(schema, table.name, 1)
        if not rows:
            return {}
        return {key: rows[0][columns[name]] for key, name in
                (('inicio', 'DAT_INC'), ('fim', 'DAT_FNL'), ('extracao', 'DAT_EXT')) if name in columns and rows[0][columns[name]]}

    def _listar_tabelas(self, values, cancelled, _origin):
        schema = self.workspace.schema(values.get('base'))
        self.workspace.engine.prepare(schema, cancelled)
        rows = []
        for table in sorted(self.workspace.engine.tables(schema), key=lambda item: item.name):
            summary = table_summary(table.name)
            rows.append([table.name, summary['nome'], summary['descricao'], table.rows, table.geometry or 'sem geometria'])
        answer = {'base': schema, 'colunas': ['tabela', 'nome', 'descricao', 'registros', 'geometria'], 'tabelas': rows,
                  'tabelas_de_codigos': sorted(domains()) + [MUNICIPALITIES, ACTIVITIES]}
        return Outcome(_json(answer), event={'kind': 'catalogue', 'label': f'Tabelas de {schema}'})

    def _descrever_tabela(self, values, cancelled, _origin):
        schema, engine = self.workspace.schema(values.get('base')), self.workspace.engine
        engine.prepare(schema, cancelled)
        table = engine.table(schema, _table_name(values['tabela']))
        if table is None:
            names = ', '.join(sorted(item.name for item in engine.tables(schema)))
            raise BaseError(f'A tabela {values["tabela"]} não existe em {schema}. Tabelas: {names}.')
        summary, sample = table_summary(table.name), engine.sample(schema, table.name)
        positions = {name: index for index, (name, _) in enumerate(table.columns)}
        types = dict(table.columns)
        lines = [f'{schema}.{table.name} — {summary["nome"]}. {summary["descricao"]}',
                 f'Registros: {table.rows}. Geometria: {table.geometry or "não tem"}.']
        code = entity_code(table.name)
        lines += [f'Cuidado: {text}' for codes, text in CAUTIONS if code in codes]
        lines.append(f'Colunas (preenchimento e exemplos de {len(sample)} linhas sorteadas):')
        for label, members in group_monthly([name for name, _ in table.columns]):
            meaning, references = field_info(table.name, members[0])
            parts = [label, types[members[0]]]
            if meaning:
                parts.append(re.sub(r'\b1º período\b', '1º ao último período', meaning) if len(members) > 1 else meaning)
            if references:
                parts.append('códigos em ' + ' ou '.join(references) if references[0] in domains() or references[0] in (MUNICIPALITIES, ACTIVITIES)
                             else 'liga a ' + ' ou '.join(f'{item}.COD_ID' for item in references))
            if sample:
                parts.append(_filling([row[positions[members[0]]] for row in sample]))
            lines.append('- ' + ' · '.join(parts))
        if official_entity(table.name) is None:
            lines.append('Esta tabela não consta do modelo de dados atual da ANEEL; confira o significado dos campos.')
        reference = source()
        lines.append(f'Significados: Manual de Instruções da BDGD, revisão {reference["revisao"]} (ANEEL). '
                     'Bases de anos anteriores podem seguir versões mais antigas do modelo.')
        return Outcome('\n'.join(lines), event={'kind': 'catalogue', 'label': f'Colunas de {table.name}'})

    # --------------------------------------------------------------- queries
    def _consultar(self, values, cancelled, origin):
        stored = self.workspace.run(values['sql'], values['objetivo'], cancelled, origin)
        data = stored.data
        shown, size = [], 0
        for row in data.rows[:MODEL_ROWS]:
            compact = [round(value, 6) if isinstance(value, float) else value for value in row]
            size += len(_json(compact))
            if size > MODEL_CHARACTERS and shown:
                break
            shown.append(compact)
        total = f'mais de {len(data.rows)}' if data.truncated else len(data.rows)
        answer = {'resultado': stored.identifier, 'total_de_linhas': total, 'colunas': data.columns, 'linhas': shown,
                  'fontes': [f'{base}.{table}' for base, table in data.sources]}
        if len(shown) < len(data.rows) or data.truncated:
            answer['aviso'] = (f'Só as primeiras {len(shown)} linhas estão aqui. Não calcule totais a partir delas: '
                               'agregue no SQL.')
        if not data.rows:
            answer['aviso'] = 'A consulta não encontrou linhas. Confira os filtros e os códigos antes de concluir.'
        return Outcome(_json(answer), event={'kind': 'query', 'result': stored})

    # -------------------------------------------------------------- displays
    def _criar_grafico(self, values, _cancelled, _origin):
        from .charts import ChartError, chart_data
        stored = self.workspace.result(values['resultado'])
        try:
            chart = chart_data(stored, values)
        except ChartError as error:
            return Outcome(str(error), True, {'kind': 'error', 'message': str(error)})
        note = f' Exibidos {chart.shown} de {chart.total} itens.' if chart.shown < chart.total else ''
        return Outcome(f'Gráfico exibido ao usuário.{note}', event={'kind': 'chart', 'chart': chart, 'result': stored})

    # ------------------------------------------------------------------- map
    def _map(self):
        if self.services is None:
            raise BaseError('O mapa do QGIS não está disponível nesta sessão.')
        return self.services

    @property
    def folder(self):
        """Where the layers and files of the assistant's maps are kept."""
        return Path(self._storage() if self._storage else Path.home()) / FOLDER

    def _desenhar_camada(self, values, cancelled, _origin):
        services = self._map()
        origins = [name for name in ('sql', 'resultado', 'camada_completa') if values.get(name)]
        if len(origins) > 1:
            raise BaseError(f'Use só uma origem de dados. Você informou {" e ".join(origins)}.')
        if not values.get('camada') and not (origins and values.get('nome')):
            raise BaseError('Para criar uma camada, informe nome e uma origem: sql, resultado ou camada_completa. Para mudar uma existente, informe '
                            'camada.')
        data = self._layer_data(values, cancelled) if origins else None
        added = services.draw(values, data)
        count = added['features']
        text = (f'Camada {added["alias"]} “{added["name"]}” {"criada" if added["created"] else "atualizada"}: {count} '
                f'{ {"Point": "pontos", "LineString": "linhas", "Polygon": "polígonos"}.get(added["kind"], "elementos")}.')
        if data is not None and data.missing:
            text += f' Códigos sem localização na base: {data.missing}.'
        if data is not None and data.skipped:
            text += f' {data.skipped} elementos de outro tipo de geometria ficaram de fora.'
        if added['notes']:
            text += ' ' + ' '.join(added['notes'])
        if added['created'] and added['fields']:
            text += f' Colunas: {", ".join(added["fields"][:40])}.'
        event = {'kind': 'map', 'label': f'{added["name"]} · {count} no mapa' if added['created'] else f'{added["name"]} · ajustada',
                 'name': added['name'], 'features': count, 'layer_id': added['layer_id'], 'created': added['created']}
        if data is not None:
            event['sources'] = data.sources
        return Outcome(text, event=event)

    def _layer_data(self, values, cancelled):
        """Read the elements in this thread, before the map is touched."""
        engine, name = self.workspace.require_engine(), values.get('nome') or values.get('camada')
        options = {'simplify': float(values.get('simplificar_m', 0)), 'as_point': values.get('geometria') == 'ponto', 'cancelled': cancelled}
        if values.get('camada_completa'):
            return self._whole_table(values, cancelled)
        place = values.get('localizar_por')
        if values.get('sql'):
            if not place and engine.has_geometry(values['sql']):
                return from_query(engine, values['sql'], self.folder, name, **options)
            stored = self.workspace.store(engine.query(values['sql'], max_rows=MAX_ELEMENTS, timeout=240, cancelled=cancelled), name)
        else:
            stored = self.workspace.result(values['resultado'])
            shown = not place and any('(geometria)' in row for row in stored.data.rows[:20])
            if shown and engine.has_geometry(stored.data.sql):  # Results keep numbers and texts only.
                return from_query(engine, stored.data.sql, self.folder, name, **options)
            if stored.data.truncated:
                stored = self.workspace.store(engine.query(stored.data.sql, max_rows=MAX_ELEMENTS, timeout=240, cancelled=cancelled), name)
        if not stored.data.rows:
            raise BaseError('A consulta não encontrou linhas: não há o que desenhar.')
        return from_rows(engine, self.workspace.schema, stored, place, self.folder, name, **options)

    def _whole_table(self, values, cancelled):
        base, _, table = str(values['camada_completa']).strip().strip('"').rpartition('.')
        schema, engine = self.workspace.schema(base), self.workspace.engine
        condition = values.get('filtro', '')
        if '--' in condition or '/*' in condition or ';' in condition:
            raise BaseError('Escreva o filtro sem comentários nem ponto e vírgula.')
        engine.prepare(schema, cancelled)
        entry, rows = engine.whole_table(schema, _table_name(table), condition)
        if not rows:
            raise BaseError('Nenhum elemento atende ao filtro.')
        base_info, entry = engine.bases[schema], {**entry, 'condition': condition}
        if base_info.dialect == 'sqlite':
            entry['gdb'] = str(base_info.gdb)
        statement = f'SELECT * FROM {schema}.{entry["table"]}' + (f' WHERE {condition}' if condition else '')
        return LayerData(count=rows, sql=statement, sources=((base_info.name, _table_name(table)),), table=entry)

    def _compor_mapa(self, values, _cancelled, _origin):
        if not values:
            raise BaseError('Informe o que mudar no mapa.')
        done = self._map().compose(values)
        text = f'Mapa atualizado: {done["layers"]} camadas' + (f', roteiro com {done["scenes"]} cenas' if done['scenes'] else '') + '.'
        label = 'Roteiro do mapa pronto' if values.get('roteiro') else 'Mapa organizado'
        return Outcome(' '.join([text, *done['notes']]), event={'kind': 'composition', 'label': label})

    def _ver_mapa(self, values, _cancelled, _origin):
        services = self._map()
        state = services.describe()
        image = services.snapshot() if values.get('imagem', True) else ()
        return Outcome(_json(state), event={'kind': 'catalogue', 'label': 'Mapa conferido'}, image=image)

    def _exportar_mapa(self, values, _cancelled, _origin):
        done = self._map().export(values, self.folder)
        pages = f' com {done["pages"]} páginas' if done['pages'] > 1 else ''
        return Outcome(f'Arquivo salvo{pages}: {Path(done["path"]).name}. O usuário vê os botões para abrir o arquivo e editar o layout “{done["layout"]}”.',
                       event={'kind': 'file', 'label': f'Mapa exportado: {Path(done["path"]).name}', 'path': done['path'], 'layout': done['layout']})


def _table_name(value):
    """Accept ``base.TABELA``, quoted names and the published ``_tab`` suffix."""
    name = str(value).strip().split('.')[-1].strip('"` ')
    return re.sub(r'_TAB$', '', name.upper())


def _filling(values):
    present = [value for value in values if value not in (None, '')]
    share = round(100 * len(present) / len(values)) if values else 0
    examples = list(dict.fromkeys(str(value)[:24] for value in present))
    text = f'{share}% preenchido'
    if present:
        text += ', ex.: ' + ', '.join(examples[:4 if len(examples) > 8 else 8])
    return text


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=str)
