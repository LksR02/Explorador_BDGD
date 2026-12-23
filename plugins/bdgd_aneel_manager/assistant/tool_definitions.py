"""Static definitions of the assistant's tools.

Kept free of QGIS and database imports: the chat, the MCP server and the MCP
stdio bridge (which runs outside QGIS) all read the tools from here.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .map_vocabulary import BASEMAPS, DASHES, FILLS, FORMS, ICONS, METHODS, POSITIONS, RAMPS, RENDERERS

CHART_TYPES = ('barras', 'barras_horizontais', 'linhas', 'dispersao', 'histograma')


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    title: str
    description: str
    properties: dict
    required: tuple = ()
    external: bool = True  # Also offered to external AI clients through MCP.
    read_only: bool = True
    destructive: bool = False

    @property
    def schema(self):
        return {'type': 'object', 'properties': self.properties, 'required': list(self.required),
                'additionalProperties': False}


def text(description, options=None):
    return {'type': 'string', 'description': description, **({'enum': list(options)} if options else {})}


def amount(description):
    return {'type': 'number', 'description': description}


def yes_no(description):
    return {'type': 'boolean', 'description': description}


def group(description, required=(), **properties):
    return {'type': 'object', 'description': description, 'properties': properties, **({'required': list(required)} if required else {})}


class Pointer(dict):
    """An object described elsewhere: the model sees a short text and the check uses the full description."""

    def __init__(self, full, description):
        super().__init__(type='object', description=description)
        self.full = full


def several(description, item):
    return {'type': 'array', 'description': description, 'items': item}


BASE = text('Base, como enel_rj_2024. Pode ser omitida quando só há uma.')
RESULT = text('Identificador devolvido por consultar, como R2.')
LAYERS = 'códigos (C2) ou nomes'

SYMBOL = group(
    'Aparência do símbolo; informe só o que importa.',
    cor=text('#rrggbb ou nome: vermelho, laranja, amarelo, verde, azul, azul_escuro, roxo, rosa, marrom, turquesa, cinza, cinza_claro, preto, branco.'),
    opacidade=amount('0 a 100.'),
    tamanho=amount('Pontos, em mm: 2 discreto, 4 normal, 7 destaque.'),
    forma=text('Pontos: forma de fundo.', FORMS),
    icone=text('Pontos: pictograma dentro da forma, para reconhecer o elemento sem ler a legenda. Use tamanho 4,5 ou mais.', ICONS),
    largura=amount('Linhas, em mm: 0,15 fundo, 0,5 normal, 1,2 destaque.'),
    traco=text('Linhas e contornos de polígonos.', DASHES),
    borda=text('Cor de um contorno em volta da linha, que a separa do fundo.'),
    setas={'type': 'boolean', 'description': 'Setas no sentido da linha.'},
    brilho=text('Cor de um halo em volta de pontos ou linhas que merecem atenção.'),
    contorno=text('Cor do contorno de pontos e polígonos, ou nenhum.'),
    largura_contorno=amount('Em mm.'),
    preenchimento=text('Polígonos; vazio deixa só o contorno.', FILLS),
)
CHANGES = Pointer(SYMBOL, 'Mesmos campos de estilo.simbolo; só o que muda.')
STYLE = group(
    'Como desenhar. tipo: unico (tudo igual), categorias (cor ou símbolo por valor de texto), classes (faixas de um número), regras '
    '(condições), calor (densidade de pontos), agrupado (junta pontos próximos com a contagem).',
    tipo=text('Padrão: unico.', RENDERERS),
    campo=text('Coluna ou expressão das categorias, das classes ou do peso do calor.'),
    simbolo=SYMBOL,
    itens=several('Categorias, classes ou regras escolhidas por você; omita para criar automaticamente.', group(
        'Um item.', valor=text('Categorias: valor da coluna.'), de=amount('Classes: limite inferior.'), ate=amount('Classes: limite superior.'),
        se=text('Regras: condição, como "gwh" > 50.'), rotulo=text('Texto da legenda, em linguagem comum.'), simbolo=CHANGES)),
    outros=group('Elementos fora dos itens.', rotulo=text('Texto da legenda.'), ocultar=yes_no('Não desenhar.'), simbolo=CHANGES),
    quantidade={'type': 'integer', 'description': 'Número de classes automáticas, de 2 a 9. Padrão: 5.'},
    metodo=text('Classes automáticas. quantis: mesma quantidade por classe; naturais: respeita saltos nos dados.', METHODS),
    limites=several('Limites das classes, do menor ao maior.', {'type': 'number'}),
    unidade=text('Unidade mostrada na legenda das classes, como GWh ou %.'),
    paleta=text('Cores das classes ou categorias, da mais clara à mais escura; as três últimas opostas a partir de um centro.', RAMPS),
    cores=several('Cores próprias, em vez da paleta.', {'type': 'string'}),
    inverter=yes_no('Inverte a paleta.'),
    tamanho_por=group('Tamanho dos pontos (pela área) ou largura das linhas proporcional a um número. Combina com qualquer tipo.', ('campo',),
                      campo=text('Coluna ou expressão numérica.'), minimo=amount('Menor tamanho, em mm. Padrão: 2,2 (linhas: 0,25).'),
                      maximo=amount('Maior tamanho, em mm. Padrão: 12 (linhas: 2,6).'), unidade=text('Unidade para a legenda.'),
                      rotulo=text('O que o tamanho representa, como “Consumo em 2025”.')),
    mascara=yes_no('Polígonos: pinta tudo o que está fora deles, para destacar uma região.'),
)
LABELS = group(
    'Textos sobre o mapa. Rotule só o que o leitor precisa identificar: use maiores ou se.', (),
    mostrar=yes_no('false desliga os rótulos.'),
    texto=text('Coluna ou expressão do QGIS, como "nome" || \'\\n\' || round("gwh") || \' GWh\'.'),
    maiores=group('Só os elementos com os maiores valores.', ('campo',), campo=text('Coluna numérica.'),
                  quantidade={'type': 'integer', 'description': 'Quantos. Padrão: 10.'}),
    se=text('Condição para mostrar o rótulo.'),
    tamanho=amount('Em pontos: 8 discreto, 10 normal, 13 título.'), cor=text('Cor do texto.'), negrito=yes_no(''), italico=yes_no(''),
    halo=text('Cor do contorno do texto (padrão: branco), ou nenhum.'), fundo=text('Cor de uma caixa atrás do texto.'),
    posicao=text('Posição preferida; o QGIS usa outra quando falta espaço.', POSITIONS),
    mais_longe=amount('Escala a partir da qual o texto aparece, como 500000.'),
    quebrar_em={'type': 'integer', 'description': 'Caracteres por linha.'},
    linha_de_chamada=yes_no('Liga o texto ao elemento quando ficam afastados.'),
    sobrepor=yes_no('Mostra mesmo encostando em outros textos.'),
)
SCALE = group('Faixa de zoom em que a camada aparece.', mais_longe=amount('Maior denominador, como 250000: mais longe que 1:250.000 ela some.'),
              mais_perto=amount('Menor denominador: mais perto que isso ela some.'))
AREA = several('Área em graus: [oeste, sul, leste, norte].', {'type': 'number'})
PURPOSE = text('O que a consulta calcula, em até 12 palavras e em linguagem comum. O usuário vê este texto.')

DEFINITIONS = (
    ToolDefinition(
        'listar_bases', 'Listar bases',
        'Lista todas as BDGDs que o usuário tem, com distribuidora, ano, fonte, período de referência e '
        'dialeto SQL. Todas podem ser consultadas a qualquer momento, sem ativar nada. Use quando não souber quais bases existem.',
        {'distribuidora': text('Filtra por parte do nome, como ENEL. Opcional.')},
    ),
    ToolDefinition(
        'listar_tabelas', 'Listar tabelas',
        'Lista as tabelas de uma base com o significado de cada uma, a quantidade de registros e se há geometria. '
        'Use antes da primeira consulta a uma base e sempre que não souber em que tabela está a informação.',
        {'base': BASE},
    ),
    ToolDefinition(
        'descrever_tabela', 'Descrever tabela',
        'Mostra as colunas de uma tabela: significado oficial da ANEEL, tipo, unidade, tabela relacionada ou de códigos, '
        'preenchimento e exemplos, além de cuidados de interpretação. Use antes de consultar uma tabela pela primeira '
        'vez na conversa; os nomes de colunas mudam entre anos e distribuidoras.',
        {'tabela': text('Código da tabela, como UCBT, CTMT ou UNTRMT.'), 'base': BASE},
        ('tabela',),
    ),
    ToolDefinition(
        'consultar', 'Consultar os dados',
        'Executa uma consulta SQL somente de leitura (SELECT ou WITH) nas bases e devolve as linhas. É a única '
        'fonte de números: use para toda contagem, soma, média, ranking, comparação ou lista. Escreva as tabelas como '
        'base.TABELA; uma consulta pode reunir várias bases da mesma fonte, por exemplo todos os anos com UNION ALL. As tabelas de códigos da '
        'ANEEL (TCLASUBCLA, TGRUTAR, TTEN, TSITATI, TARE, TFASCON, TUNI etc., com COD_ID, DESCR e às vezes VALOR), MUNICIPIOS (COD_ID, NOME, UF) '
        'e CNAES (COD_ID como 1012-1/01, NUMERO como 1012101, DESCR, DIVISAO, SETOR) podem ser usadas em JOIN, sem prefixo, para '
        'traduzir códigos. Agregue no SQL em vez de pedir muitas linhas: só as primeiras chegam a você, mas o usuário vê '
        'a tabela completa.',
        {'sql': text('Uma única consulta SELECT no dialeto informado no contexto.'), 'objetivo': PURPOSE},
        ('sql', 'objetivo'),
    ),
    ToolDefinition(
        'criar_grafico', 'Criar gráfico',
        'Desenha, na conversa, um gráfico com o resultado de uma consulta já feita. Use para séries no tempo, '
        'comparações e distribuições em que a forma dos dados ajuda a entender a resposta, ou quando o usuário pedir. '
        'Não use para um ou dois números.',
        {'resultado': RESULT,
         'tipo': text('linhas para séries no tempo; barras_horizontais para rankings com nomes; barras para poucas categorias; dispersao para '
                      'relação entre duas medidas; histograma para a distribuição de uma medida.', CHART_TYPES),
         'eixo_x': text('Coluna das categorias, dos períodos ou da medida do eixo x.'),
         'valores': several('Uma ou mais colunas numéricas (séries). Em histograma, deixe a lista vazia.', {'type': 'string'}),
         'titulo': text('Título curto que diga o que o gráfico mostra.'),
         'rotulo_valores': text('Nome e unidade do eixo de valores, como Energia (MWh).')},
        ('resultado', 'tipo', 'eixo_x', 'valores', 'titulo'), external=False,
    ),
    ToolDefinition(
        'desenhar_camada', 'Desenhar camada no mapa',
        'Cria uma camada no mapa do QGIS ou muda uma que já existe: dados, símbolos, ícones, cores, tamanhos, rótulos, ordem, escala e nome. '
        'Para criar, informe nome e uma origem (sql, resultado ou camada_completa). Para mudar, informe camada e só o que muda; vale também para '
        'camadas que o usuário já tinha. Chame várias vezes na mesma etapa para montar várias camadas. Em expressões do QGIS, colunas vão entre '
        'aspas duplas e textos entre aspas simples.',
        {'camada': text('Camada existente a mudar: código (C2) ou nome. Omita para criar.'),
         'nome': text('Nome na legenda, em linguagem comum, como “Indústrias do mercado livre”.'),
         'sql': text('Consulta que devolve os elementos. No PostgreSQL, inclua a geometria numa coluna geom: a do elemento, a do ponto de conexão '
                     '(JOIN base.ponnot p ON p.cod_id = u.pn_con) ou uma agregada. UNION ALL junta distribuidoras e anos numa só camada. Traga '
                     'também as colunas de cor, tamanho, rótulo e dica. Até 200 mil elementos.'),
         'resultado': text('R2: usa uma consulta já feita, em vez de sql.'),
         'localizar_por': group('Quando a consulta não traz geom: acha os elementos pelo código. Consumidores e geradores aparecem no ponto de '
                                'conexão e alimentadores, pelos seus trechos.', ('tabela',),
                                tabela=text('Tabela do código, como UNTRMT, UCBT, SUB ou CTMT.'), coluna=text('Coluna com o código. Padrão: COD_ID.'),
                                base=BASE, coluna_base=text('Coluna do resultado com o nome da base de cada linha, se houver mais de uma.')),
         'camada_completa': text('Tabela inteira, como enel_rj_2024.ssdbt, lida direto pelo QGIS, sem limite de elementos e com todas as colunas. Para '
                                 'cadastros enormes, combine com escala para só aparecer de perto.'),
         'filtro': text('Condição SQL sobre camada_completa, como ctmt = \'AL-01\'.'),
         'geometria': text('ponto troca cada polígono ou linha por um ponto: é como subestações e conjuntos ficam visíveis num mapa estadual.',
                           ('original', 'ponto')),
         'simplificar_m': amount('Tolerância, em metros, para simplificar linhas e polígonos: 150 a 300 para ver um estado, 10 a 30 para um município.'),
         'estilo': STYLE, 'rotulos': LABELS,
         'dica': text('Expressão com o texto mostrado ao passar o mouse sobre o elemento.'),
         'opacidade': amount('Da camada inteira, 0 a 100.'), 'escala': SCALE,
         'ordem': text('topo, base, acima:C2 ou abaixo:C2. Por padrão, pontos ficam sobre linhas e linhas sobre polígonos.'),
         'grupo': text('Subgrupo no painel de camadas, para mapas com muitas camadas.'),
         'visivel': yes_no('false desliga a camada.'),
         'legenda': yes_no('false tira a camada da legenda; bom para camadas de fundo.')},
        (), read_only=False,
    ),
    ToolDefinition(
        'compor_mapa', 'Compor o mapa',
        'Cuida do mapa como um todo: começa um mapa novo, põe o mapa base, o título e a legenda sobre o mapa, organiza e enquadra as camadas e '
        'cria um roteiro de cenas, em que cada cena mostra algumas camadas, aproxima a área certa e explica uma ideia. O usuário avança as cenas no '
        'próprio mapa e na conversa.',
        {'mapa_novo': yes_no('true começa outro mapa: as camadas anteriores do assistente ficam guardadas e desligadas. Use quando o assunto mudar, '
                             'antes de criar as camadas.'),
         'titulo': text('Título do mapa.'), 'subtitulo': text('Uma frase com o recorte: área, ano e unidade.'),
         'fonte': text('Fonte dos dados, como “BDGD 2025, Equatorial GO e CHESP (ANEEL)”.'),
         'mapa_base': text('claro (cinza discreto, com os nomes das cidades) é o melhor fundo para temas '
                           'coloridos.', (*BASEMAPS, 'nenhum')),
         'legenda': yes_no('Mostra o cartão com título e legenda sobre o mapa. Padrão: true quando há título.'),
         'ordem': several(f'Camadas de cima para baixo: {LAYERS}.', {'type': 'string'}),
         'mostrar': several(f'Camadas a ligar: {LAYERS}.', {'type': 'string'}), 'ocultar': several('Camadas a desligar.', {'type': 'string'}),
         'remover': several('Camadas a apagar; só as criadas pelo assistente.', {'type': 'string'}),
         'enquadrar_camadas': several('Aproxima o mapa destas camadas.', {'type': 'string'}), 'enquadrar_area': AREA,
         'escala': amount('Denominador da escala, como 100000.'), 'fundo': text('Cor de fundo quando não há mapa base.'),
         'roteiro': several('Cenas na ordem em que o leitor deve ver; 3 a 6 cenas. Lista vazia apaga o roteiro.', group(
             'Uma cena.', ('titulo', 'camadas'), titulo=text('Ideia da cena em poucas palavras.'),
             texto=text('Uma ou duas frases que dizem o que observar.'), camadas=several(f'Camadas visíveis na cena: {LAYERS}.', {'type': 'string'}),
             enquadrar_camadas=several('Aproxima destas camadas. Opcional.', {'type': 'string'}), enquadrar_area=AREA))},
        (), read_only=False,
    ),
    ToolDefinition(
        'ver_mapa', 'Ver o mapa',
        'Mostra a você como o mapa do QGIS está: camadas com seus códigos, ordem, colunas, estilos, área visível e escala. Com imagem, devolve também '
        'a figura do que o usuário vê. Use antes de mudar um mapa que já existe e sempre depois de montar um, para conferir e corrigir.',
        {'imagem': yes_no('true inclui a figura do mapa. Padrão: true.')},
    ),
    ToolDefinition(
        'exportar_mapa', 'Exportar o mapa',
        'Cria um layout de impressão com título, mapa, legenda, escala e fontes, e o salva em PDF ou PNG. O layout fica no projeto para o usuário '
        'ajustar. Use só quando pedirem arquivo, impressão, relatório ou apresentação.',
        {'formato': text('Padrão: pdf.', ('pdf', 'png')), 'papel': text('Padrão: A4.', ('A4', 'A3')),
         'orientacao': text('Padrão: paisagem.', ('paisagem', 'retrato')),
         'com_roteiro': yes_no('Uma página para cada cena do roteiro, com o texto da cena.')},
        (), read_only=False,
    ),
)
BY_NAME = {definition.name: definition for definition in DEFINITIONS}


def external_definitions():
    return [definition for definition in DEFINITIONS if definition.external]


class InvalidArguments(ValueError):
    pass


def validate(definition, arguments):
    """Check model-written arguments against the schemas above; empty values count as omitted."""
    if not isinstance(arguments, dict):
        raise InvalidArguments('Os argumentos devem ser um objeto JSON.')
    return _object({'properties': definition.properties, 'required': definition.required}, arguments, '')


def _object(rule, value, where):
    if not isinstance(value, dict):
        raise InvalidArguments(f'O argumento {where} deve ser um objeto com: {", ".join(rule["properties"])}.')
    unknown = sorted(set(value) - set(rule['properties']))
    if unknown:
        raise InvalidArguments(f'Argumento desconhecido{f" em {where}" if where else ""}: {", ".join(unknown)}. '
                               f'Opções: {", ".join(rule["properties"])}.')
    clean = {}
    for name, inner in rule['properties'].items():
        path = f'{where}.{name}' if where else name
        if value.get(name) is None or value[name] == '':
            if name in rule.get('required', ()):
                raise InvalidArguments(f'Informe o argumento {path}.')
            continue
        clean[name] = _value(inner, value[name], path)
    return clean


def _value(rule, value, where):
    kind, wrong = rule['type'], InvalidArguments(f'O argumento {where} tem tipo inválido.')
    if kind == 'object':
        return _object(rule.full if isinstance(rule, Pointer) else rule, value, where)
    if kind == 'array':
        if not isinstance(value, list):
            raise wrong
        return [_value(rule['items'], item, f'{where}[{index + 1}]') for index, item in enumerate(value)]
    if kind == 'boolean':
        if isinstance(value, str) and value.lower() in ('true', 'false'):
            return value.lower() == 'true'
        if not isinstance(value, bool):
            raise wrong
        return value
    if kind in ('number', 'integer'):
        try:
            number = float(value) if not isinstance(value, bool) else math.nan
        except (TypeError, ValueError):
            raise wrong from None
        if not math.isfinite(number):
            raise wrong
        return int(number) if kind == 'integer' or number == int(number) else number
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)  # A code written as a number.
    if not isinstance(value, str):
        raise wrong
    if 'enum' in rule and value not in rule['enum']:
        raise InvalidArguments(f'{where} deve ser um destes valores: {", ".join(rule["enum"])}.')
    return value
