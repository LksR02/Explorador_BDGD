"""Static definitions of the assistant's tools.

Kept free of QGIS and database imports: the chat, the MCP server and the MCP
stdio bridge (which runs outside QGIS) all read the tools from here.
"""
from __future__ import annotations

from dataclasses import dataclass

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


BASE = {'type': 'string', 'description': 'Base, como enel_rj_2024. Pode ser omitida quando só há uma.'}

DEFINITIONS = (
    ToolDefinition(
        'listar_bases', 'Listar bases',
        'Lista todas as BDGDs que o usuário tem, com distribuidora, ano, versão (original ou dev), fonte, período de referência e '
        'dialeto SQL. Todas podem ser consultadas a qualquer momento, sem ativar nada. Use quando não souber quais bases existem.',
        {'distribuidora': {'type': 'string', 'description': 'Filtra por parte do nome, como ENEL. Opcional.'}},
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
        {'tabela': {'type': 'string', 'description': 'Código da tabela, como UCBT, CTMT ou UNTRMT.'}, 'base': BASE},
        ('tabela',),
    ),
    ToolDefinition(
        'consultar', 'Consultar os dados',
        'Executa uma consulta SQL somente de leitura (SELECT ou WITH) nas bases e devolve as linhas. É a única '
        'fonte de números: use para toda contagem, soma, média, ranking, comparação ou lista. Escreva as tabelas como '
        'base.TABELA; uma consulta pode reunir várias bases da mesma fonte, por exemplo todos os anos com UNION ALL. As tabelas de códigos da ANEEL (TCLASUBCLA, TGRUTAR, TTEN, TSITATI, TARE, TFASCON, TUNI etc., '
        'com COD_ID, DESCR e às vezes VALOR) e MUNICIPIOS (COD_ID, NOME, UF) podem ser usadas em JOIN, sem prefixo, para '
        'traduzir códigos. Agregue no SQL em vez de pedir muitas linhas: só as primeiras chegam a você, mas o usuário vê '
        'a tabela completa.',
        {'sql': {'type': 'string', 'description': 'Uma única consulta SELECT no dialeto informado no contexto.'},
         'objetivo': {'type': 'string', 'description': 'O que a consulta calcula, em até 12 palavras e em linguagem comum. '
                                                       'O usuário vê este texto.'}},
        ('sql', 'objetivo'),
    ),
    ToolDefinition(
        'criar_grafico', 'Criar gráfico',
        'Desenha, na conversa, um gráfico com o resultado de uma consulta já feita. Use para séries no tempo, '
        'comparações e distribuições em que a forma dos dados ajuda a entender a resposta, ou quando o usuário pedir. '
        'Não use para um ou dois números.',
        {'resultado': {'type': 'string', 'description': 'Identificador devolvido por consultar, como R2.'},
         'tipo': {'type': 'string', 'enum': list(CHART_TYPES),
                  'description': 'linhas para séries no tempo; barras_horizontais para rankings com nomes; barras para '
                                 'poucas categorias; dispersao para relação entre duas medidas; histograma para a '
                                 'distribuição de uma medida.'},
         'eixo_x': {'type': 'string', 'description': 'Coluna das categorias, dos períodos ou da medida do eixo x.'},
         'valores': {'type': 'array', 'items': {'type': 'string'},
                     'description': 'Uma ou mais colunas numéricas (séries). Em histograma, deixe a lista vazia.'},
         'titulo': {'type': 'string', 'description': 'Título curto que diga o que o gráfico mostra.'},
         'rotulo_valores': {'type': 'string', 'description': 'Nome e unidade do eixo de valores, como Energia (MWh).'}},
        ('resultado', 'tipo', 'eixo_x', 'valores', 'titulo'), external=False,
    ),
    ToolDefinition(
        'mostrar_no_mapa', 'Mostrar no mapa',
        'Adiciona ao mapa do QGIS os elementos de um resultado que tenha o código COD_ID (ou outra coluna com o código '
        'do elemento), com as colunas do resultado como atributos. Use quando o usuário pedir para ver no mapa ou onde '
        'ficam os elementos. Consumidores e geradores aparecem no seu ponto de conexão.',
        {'resultado': {'type': 'string', 'description': 'Identificador devolvido por consultar, como R2.'},
         'tabela': {'type': 'string', 'description': 'Tabela a que os códigos pertencem, como UNTRMT, UCBT, SSDMT ou CTMT.'},
         'coluna_codigo': {'type': 'string', 'description': 'Coluna do resultado com o código do elemento. Padrão: COD_ID.'},
         'coluna_valor': {'type': 'string', 'description': 'Coluna numérica usada para colorir os elementos. Opcional.'},
         'titulo': {'type': 'string', 'description': 'Nome da camada no projeto.'}, 'base': BASE},
        ('resultado', 'tabela', 'titulo'), read_only=False,
    ),
    ToolDefinition(
        'alterar_dev', 'Alterar a versão dev',
        'Altera dados ou tabelas na versão dev de uma base no PostgreSQL (nome terminado em _dev). A versão original nunca é '
        'alterada e continua disponível para comparar. Aceita um comando por vez: INSERT, UPDATE, DELETE, CREATE TABLE (inclusive '
        'CREATE TABLE AS SELECT), CREATE INDEX, ALTER TABLE, DROP TABLE ou DROP INDEX. O usuário vê o comando e a quantidade de '
        'linhas e precisa aprovar no QGIS antes da gravação. Use só quando o usuário pedir uma alteração. Antes, confira com '
        'consultar quais linhas serão atingidas.',
        {'sql': {'type': 'string', 'description': 'Um comando PostgreSQL. Tabelas sem prefixo são as da versão dev; as da original '
                                                  'podem ser lidas com o nome completo, como enel_rj_2024.ucbt_tab.'},
         'objetivo': {'type': 'string', 'description': 'O que muda, em linguagem comum e até 15 palavras. O usuário lê isto para aprovar.'},
         'base': {'type': 'string', 'description': 'Versão dev, como enel_rj_2024_dev. Pode ser omitida quando só há uma.'}},
        ('sql', 'objetivo'), read_only=False, destructive=True,
    ),
)
BY_NAME = {definition.name: definition for definition in DEFINITIONS}


def external_definitions():
    return [definition for definition in DEFINITIONS if definition.external]


class InvalidArguments(ValueError):
    pass


_TYPES = {'string': str, 'array': list, 'object': dict, 'boolean': bool}


def validate(definition, arguments):
    """Check model-written arguments against the (simple) schemas above."""
    if not isinstance(arguments, dict):
        raise InvalidArguments('Os argumentos devem ser um objeto JSON.')
    unknown = set(arguments) - set(definition.properties)
    if unknown:
        raise InvalidArguments(f'Argumento desconhecido: {", ".join(sorted(unknown))}.')
    clean = {}
    for name, rule in definition.properties.items():
        value = arguments.get(name)
        if value is None or value == '':
            if name in definition.required:
                raise InvalidArguments(f'Informe o argumento {name}.')
            continue
        if not isinstance(value, _TYPES[rule['type']]):
            raise InvalidArguments(f'O argumento {name} tem tipo inválido.')
        if 'enum' in rule and value not in rule['enum']:
            raise InvalidArguments(f'{name} deve ser um destes valores: {", ".join(rule["enum"])}.')
        if rule['type'] == 'array' and not all(isinstance(item, _TYPES[rule['items']['type']]) for item in value):
            raise InvalidArguments(f'O argumento {name} contém itens inválidos.')
        clean[name] = value
    return clean
