"""What both versions of the panel say and do: the page and the plain Qt widgets."""
from __future__ import annotations

import re

from .all_bases import SOURCES, period_warning
from .dictionary import table_summary
from .local_base import Cancelled
from .providers import PROVIDERS

DISCLAIMER = 'Respostas geradas por IA podem conter erros. Confira os dados e o SQL.'
MODES = (('direta', 'Direta', 'Só a resposta, em poucas linhas'),
         ('detalhada', 'Detalhada', 'Resposta com o raciocínio, o recorte e as limitações'))
EFFORTS = {
    'none': ('Nenhum', 'Responde sem raciocinar antes; o mais rápido.'),
    'minimal': ('Mínimo', 'Quase sem raciocínio; para perguntas simples.'),
    'low': ('Baixo', 'Rápido e econômico; bom para perguntas diretas.'),
    'medium': ('Médio', 'Equilíbrio entre rapidez e profundidade.'),
    'high': ('Alto', 'Pensa mais; bom para mapas e análises em etapas.'),
    'xhigh': ('Muito alto', 'Para problemas difíceis; demora e gasta mais.'),
    'max': ('Máximo', 'O mais profundo; pode levar vários minutos.'),
}


def count(number, singular, plural):
    return f'{number:,} {singular if number == 1 else plural}'.replace(',', '.')


def seconds(value):
    return 'menos de 0,1 s' if value < 0.1 else f'{value:.1f}'.rstrip('0').rstrip('.').replace('.', ',') + ' s'


def suggestions(engine):
    """``(question, is it a map)``: first requests that the user's bases can really answer."""
    bases = [(base.distributor, base.year, schema) for schema, base in engine.bases.items()]
    if not bases:
        return []
    distributor, year, schema = max(bases, key=lambda item: item[1])
    tables = {re.sub('_TAB$', '', table.name.upper()) for table in engine.tables(schema)} or {'UCBT', 'UNTRMT', 'UGBT', 'CTMT', 'SUB'}
    name = distributor.replace('_', ' ')
    years, others = sorted({y for n, y, _ in bases if n == distributor}), sorted({n for n, y, _ in bases if y == year and n != distributor})
    items = []
    if {'SUB', 'CTMT'} <= tables:
        items.append((f'Monte um mapa didático da rede da {name} em {year}: linhas, subestações, geração e maiores consumidores.', True))
    if 'UCBT' in tables:
        if len(years) > 1:
            items.append((f'Como a {name} mudou de {years[0]} a {years[-1]}?', False))
        if others:
            items.append((f'Compare o consumo residencial de {name} e {others[0].replace("_", " ")} em {year}.', False))
        items.append((f'Quantas unidades consumidoras ativas existem em cada classe na {name} em {year}?', False))
    if {'UGBT', 'CTMT'} <= tables:
        items.append((f'Mostre no mapa os alimentadores com mais geração distribuída na {name} em {year}.', True))
    return items[:4] or [(f'Quais tabelas a base {name} de {year} tem e o que elas representam?', False)]


def groups_of(engine):
    """``(distributor, [years], source)`` of every base, for the list in the header."""
    groups = {}
    for base in engine.bases.values() if engine else ():
        groups.setdefault((base.distributor, base.dialect), set()).add(base.year)
    return [(name.replace('_', ' '), sorted(years), SOURCES[dialect]) for (name, dialect), years in sorted(groups.items())]


def warnings_of(engine):
    return [period_warning(schema, engine.bases[schema], end) for schema, end in getattr(engine, 'other_periods', {}).items()] if engine else []


def describe_call(name, arguments):
    """What a tool call does, in plain words."""
    table = str(arguments.get('tabela', '')).split('.')[-1].upper().replace('_TAB', '')
    readable = f'{table_summary(table)["nome"]} ({table})' if table else ''
    layer = arguments.get('nome') or arguments.get('camada') or 'camada'
    return {
        'listar_bases': 'Verificando as bases disponíveis', 'listar_tabelas': 'Conhecendo as tabelas da base',
        'descrever_tabela': f'Conhecendo os campos de {readable}', 'consultar': str(arguments.get('objetivo') or 'Consultando os dados'),
        'criar_grafico': f'Desenhando o gráfico “{arguments.get("titulo", "")}”',
        'desenhar_camada': f'{"Ajustando" if arguments.get("camada") else "Desenhando"} no mapa: {layer}',
        'compor_mapa': 'Preparando o roteiro do mapa' if arguments.get('roteiro') else 'Organizando o mapa',
        'ver_mapa': 'Conferindo o mapa', 'exportar_mapa': 'Gerando o arquivo do mapa',
    }.get(name, 'Trabalhando nos dados')


def finished_step(text, outcome):
    """``(state, text)`` of a call that ended."""
    event = outcome.event
    if event.get('kind') == 'query':
        stored = event['result']
        return 'done', f'{stored.purpose} · {seconds(stored.data.elapsed)}'
    if event.get('kind') == 'error' or outcome.error:
        return 'error', f'{text}: a IA vai corrigir o pedido'
    return 'done', event.get('label') or text


def sources_text(sources):
    if not sources:
        return ''
    groups = {}
    for base, table in sources:
        groups.setdefault(base, []).append(re.sub('_TAB$', '', table))
    return 'Fontes: ' + '; '.join(f'{base.replace("_", " ")} · {", ".join(tables)}'.rstrip(' ·') for base, tables in groups.items()) + ' (ANEEL)'


def answer_text(exchange):
    """Plain copy of an answer that keeps its provenance."""
    parts = [exchange.answer, '', sources_text(exchange.sources) or 'Resposta sem consulta às bases.']
    parts += [f'\n-- {stored.purpose}\n{stored.data.sql}' for stored in exchange.results]
    return '\n'.join(parts)


def failure(error, controller):
    """``(title, text, tone, [(caption, action)])`` that explains a failed question and offers a way out."""
    kind = getattr(error, 'kind', '')
    if kind == 'cancelled' or isinstance(error, Cancelled):
        return '', 'Interrompido.', 'info', [('Perguntar de novo', 'repetir')]
    retry, switch = ('Tentar novamente', 'repetir'), ('Trocar de IA', 'conectar')
    spec = PROVIDERS.get(controller.provider_key or controller.value('ia'))
    title, actions = {
        'limit': ('Limite de uso atingido', [('Gerenciar uso', 'uso'), switch]),
        'billing': ('Conta de IA sem créditos', [('Ver a conta', 'conta'), switch] if spec and spec.link else [switch]),
        'auth': ('Conecte a IA novamente', [('Conectar IA', 'conectar')]), 'permission': ('Sem permissão', [('Conectar IA', 'conectar')]),
        'model': ('Modelo indisponível', [('Escolher modelo', 'conectar')]), 'context': ('Conversa longa demais', [('Nova conversa', 'nova')]),
        'refusal': ('Pergunta não respondida', []), 'rate': ('Aguarde um instante', [retry]), 'busy': ('Serviço ocupado', [retry]),
    }.get(kind, ('Não foi possível responder', [retry]))
    return title, str(error), 'warning' if kind in ('rate', 'busy', 'limit', 'context', 'refusal') else 'danger', actions
