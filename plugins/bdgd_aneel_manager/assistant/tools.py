"""Execution of the assistant's tools over the active bases."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from ..semantic_catalog import entity_code
from .all_bases import SOURCES, period_warning
from .dictionary import (
    MUNICIPALITIES, domains, field_info, group_monthly, official_entity, source, table_summary,
)
from .local_base import BaseError, Cancelled, QueryFailed
from .prompt import DIALECTS
from .sql_guard import QueryRejected
from .tool_definitions import BY_NAME, InvalidArguments, validate

MODEL_ROWS = 100
MODEL_CHARACTERS = 14_000
MAX_MAP_FEATURES = 5000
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


class Toolbox:
    """Runs tools; ``services`` supplies what needs the QGIS interface."""

    def __init__(self, workspace, services=None):
        self.workspace, self.services = workspace, services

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
            row = {'base': schema, 'distribuidora': base.distributor, 'ano': base.year, 'fonte': SOURCES[base.dialect],
                   'versao': 'original' if base.dialect == 'sqlite' or not base.dev else 'dev, pode ser alterada com alterar_dev'}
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
                  'tabelas_de_codigos': sorted(domains()) + [MUNICIPALITIES]}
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
                parts.append('códigos em ' + ' ou '.join(references) if references[0] in domains() or references[0] == MUNICIPALITIES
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

    def _alterar_dev(self, values, cancelled, origin):
        if self.services is None:
            raise BaseError('Alterações precisam do QGIS aberto para o usuário aprovar.')
        schema, engine = self.workspace.dev_schema(values.get('base')), self.workspace.engine
        change = lambda apply: engine.change(schema, values['sql'], apply, values['objetivo'], origin, cancelled=cancelled)  # noqa: E731
        preview = change(False)
        rows = preview.rows[0][0]
        if not self.services.approve_change(schema, values['objetivo'], preview.sql, rows, origin):
            return Outcome('O usuário não aprovou a alteração. Nada foi gravado. Não tente de novo sem que ele peça.', True,
                           {'kind': 'declined', 'message': 'Você não aprovou. Nada foi gravado.'})
        stored = self.workspace.store(change(True), values['objetivo'], origin)
        self.services.refresh_layers(schema)
        count = stored.data.rows[0][0]
        text = f'Alteração gravada em {schema}' + ('.' if count is None else ': 1 linha.' if count == 1 else f': {count} linhas.')
        return Outcome(text, event={'kind': 'change', 'result': stored, 'label': f'{values["objetivo"]} · gravado em {schema}'})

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

    def _mostrar_no_mapa(self, values, cancelled, origin):
        if self.services is None:
            raise BaseError('O mapa do QGIS não está disponível nesta sessão.')
        schema, engine = self.workspace.schema(values.get('base')), self.workspace.engine
        stored = self.workspace.result(values['resultado'])
        try:
            position = stored.column(values.get('coluna_codigo', 'COD_ID'))
        except KeyError:
            raise BaseError(f'O resultado {stored.identifier} não tem a coluna {values.get("coluna_codigo", "COD_ID")}. '
                            f'Colunas: {", ".join(stored.data.columns)}.') from None
        if values.get('coluna_valor'):
            try:
                stored.column(values['coluna_valor'])
            except KeyError:
                raise BaseError(f'O resultado {stored.identifier} não tem a coluna {values["coluna_valor"]}.') from None
        engine.prepare(schema, cancelled)
        table = engine.table(schema, _table_name(values['tabela']))
        if table is None:
            raise BaseError(f'A tabela {values["tabela"]} não existe em {schema}.')
        identifiers = [row[position] for row in stored.data.rows if row[position] is not None]
        if not identifiers:
            raise BaseError('O resultado não tem códigos para localizar no mapa.')
        added = self.services.show_on_map(engine, schema, table, stored, position, values, cancelled)
        text = f'Camada “{added["name"]}” adicionada ao mapa com {added["features"]} elementos.'
        if added['missing']:
            text += f' Códigos sem localização na base: {added["missing"]}.'
        if len(identifiers) > MAX_MAP_FEATURES or stored.data.truncated:
            text += f' O mapa mostra no máximo {MAX_MAP_FEATURES} elementos por vez.'
        return Outcome(text, event={'kind': 'map', 'name': added['name'], 'features': added['features'],
                                    'missing': added['missing'], 'layer_id': added.get('layer_id')})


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
