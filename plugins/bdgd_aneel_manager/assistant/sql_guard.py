"""Textual SQL checks shared by the SQLite and PostgreSQL engines.

These checks give early, readable errors and are one layer among others.  The
engines enforce the same limits again inside the database: an authorizer
callback in SQLite, and a read-only transaction plus a check of the relations
in the execution plan in PostgreSQL.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


class QueryRejected(ValueError):
    """The statement is outside what the assistant may run."""


@dataclass(frozen=True)
class Token:
    kind: str  # word, quoted, string, number, symbol
    text: str
    position: int

    @property
    def name(self):
        if self.kind == 'quoted':
            return self.text[1:-1].replace(self.text[-1] * 2, self.text[-1])
        return self.text


MAX_SQL_LENGTH = 20_000
_SPACE = re.compile(r'\s+')
_WORD = re.compile(r'[^\W\d]\w*(?:\$\w*)*', re.UNICODE)
_NUMBER = re.compile(r'(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?')
_DOLLAR = re.compile(r'\$(?:[^\W\d]\w*)?\$', re.UNICODE)

WRITE_WORDS = frozenset('''
    insert update delete merge replace upsert truncate create alter drop rename grant revoke copy call do set reset
    lock vacuum analyze reindex cluster listen notify unlisten prepare execute deallocate declare fetch move close
    begin start commit rollback savepoint release into attach detach pragma load import explain comment security
    refresh discard checkpoint
'''.split())
# Words that may precede "(" without being a function call.
SYNTAX_WORDS = frozenset('''
    select from where and or not in exists any all some values as over filter within group by on using case when then
    else end having limit offset union except intersect join inner left right full outer cross natural lateral
    distinct between like ilike glob regexp is null cast interval array row rows range groups partition order with
    recursive materialized window escape collate asc desc similar to return check numeric decimal varchar char
    character float real double precision time timestamp bit
'''.split())
COMMON_FUNCTIONS = frozenset('''
    count sum avg min max total round abs coalesce nullif ifnull iif greatest least upper lower trim ltrim rtrim
    length substr substring replace instr strpos position concat concat_ws left right lpad rpad split_part initcap
    printf format string_agg group_concat array_agg row_number rank dense_rank percent_rank cume_dist ntile lag lead
    first_value last_value nth_value sqrt power pow exp ln log log10 log2 mod sign ceil ceiling floor trunc
    radians degrees sin cos tan asin acos atan atan2 pi width_bucket cast typeof
    median percentile percentile_cont percentile_disc mode stddev stddev_samp stddev_pop variance var_samp var_pop
    corr covar_samp covar_pop regr_slope regr_intercept regr_r2 bool_and bool_or
    date time datetime strftime julianday date_part date_trunc extract to_date to_char to_number make_date age
    generate_series unaccent regexp_replace regexp_match regexp_matches random_sample distancia_km
'''.split())
GEOMETRY_FUNCTIONS = frozenset('''
    st_x st_y st_xmin st_xmax st_ymin st_ymax st_area st_length st_perimeter st_distance st_distancesphere
    st_distancespheroid st_dwithin st_intersects st_contains st_within st_covers st_coveredby st_touches st_crosses
    st_overlaps st_disjoint st_equals st_centroid st_pointonsurface st_buffer st_union st_collect st_intersection
    st_difference st_transform st_setsrid st_srid st_makepoint st_point st_makeenvelope st_envelope st_extent
    st_convexhull st_geomfromtext st_geogfromtext st_astext st_asgeojson st_geometrytype st_isempty st_isvalid
    st_startpoint st_endpoint st_lineinterpolatepoint st_npoints st_numgeometries st_geometryn st_simplify
    st_makevalid st_hexagongrid st_squaregrid geography geometry
'''.split())


def tokenize(sql, dialect='sqlite'):
    """Split a statement, dropping comments; raises on unterminated text."""
    postgres = dialect == 'postgres'
    tokens, position, size = [], 0, len(sql)
    while position < size:
        char, pair = sql[position], sql[position:position + 2]
        match = _SPACE.match(sql, position)
        if match:
            position = match.end()
            continue
        if pair == '--':
            end = sql.find('\n', position)
            position = size if end < 0 else end + 1
            continue
        if pair == '/*':
            position = _skip_comment(sql, position, nested=postgres)
            continue
        start = position
        if char == "'" or (postgres and char in 'eEbBxXnN' and sql[position + 1:position + 2] == "'"):
            escaped = postgres and char in 'eE'
            position = _skip_quoted(sql, position + (char != "'"), "'", backslash=escaped)
            tokens.append(Token('string', sql[start:position], start))
            continue
        if postgres and char == '$':
            tag = _DOLLAR.match(sql, position)
            if tag:
                end = sql.find(tag[0], tag.end())
                if end < 0:
                    raise QueryRejected('Texto entre $$ sem fechamento.')
                position = end + len(tag[0])
                tokens.append(Token('string', sql[start:position], start))
                continue
        closing = {'"': '"', '`': '`', '[': ']'}.get(char)
        if closing and (char == '"' or not postgres):
            position = _skip_quoted(sql, position, closing)
            tokens.append(Token('quoted', sql[start:position], start))
            continue
        for kind, pattern in (('word', _WORD), ('number', _NUMBER)):
            match = pattern.match(sql, position)
            if match:
                position = match.end()
                tokens.append(Token(kind, match[0], start))
                break
        else:
            position += 1
            tokens.append(Token('symbol', char, start))
    return tokens


def _skip_comment(sql, position, nested):
    depth, position = 1, position + 2
    while position < len(sql):
        if sql.startswith('*/', position):
            depth, position = depth - 1, position + 2
            if not depth:
                return position
        elif nested and sql.startswith('/*', position):
            depth, position = depth + 1, position + 2
        else:
            position += 1
    raise QueryRejected('Comentário sem fechamento.')


def _skip_quoted(sql, position, closing, backslash=False):
    position += 1
    while position < len(sql):
        if backslash and sql[position] == '\\':
            position += 2
        elif sql[position] == closing:
            if sql[position + 1:position + 2] != closing:
                return position + 1
            position += 2
        else:
            position += 1
    raise QueryRejected('Texto ou identificador entre aspas sem fechamento.')


def check_statement(sql, dialect='sqlite', functions=COMMON_FUNCTIONS):
    """Accept one read-only query and return ``(sql, tokens)`` ready to run."""
    tokens = _single(sql, dialect)
    if tokens[0].kind != 'word' or tokens[0].text.lower() not in ('select', 'with'):
        raise QueryRejected('Somente consultas de leitura são permitidas: comece com SELECT ou WITH.')
    _check_words(tokens, functions, WRITE_WORDS, cte_names(tokens))
    return _statement(sql, tokens), tokens


# Tables may be changed in a dev copy; everything else in WRITE_WORDS stays forbidden there.
CHANGE_WORDS = frozenset('insert update delete set do into create alter drop add'.split())
CHANGES = (('insert',), ('update',), ('delete',), ('with',), ('create', 'table'), ('create', 'index'), ('create', 'unique', 'index'),
           ('alter', 'table'), ('drop', 'table'), ('drop', 'index'))
KEY_WORDS = frozenset('key unique gist btree conflict include columns values'.split())


def check_change(sql, functions):
    """Accept one PostgreSQL statement that changes tables; returns ``(sql, tokens)``.

    What the statement can reach is limited by the database role it runs under;
    this check keeps it to tables and gives errors the model can act on.
    """
    tokens = _single(sql, 'postgres')
    words = tuple(token.text.lower() for token in tokens[:3])
    if not any(words[:len(start)] == start for start in CHANGES):
        raise QueryRejected('Use INSERT, UPDATE, DELETE, CREATE TABLE, CREATE INDEX, ALTER TABLE, DROP TABLE ou DROP INDEX. Para '
                            'ler dados, use consultar.')
    if words[0] == 'with' and not {'insert', 'update', 'delete'} & {token.text.lower() for token in tokens if token.kind == 'word'}:
        raise QueryRejected('Este comando só lê dados: use consultar.')
    names = cte_names(tokens) | _table_names(tokens, indexing='index' in words[1:3])
    _check_words(tokens, functions, WRITE_WORDS - CHANGE_WORDS, names, KEY_WORDS)
    return _statement(sql, tokens), tokens


def _table_names(tokens, indexing):
    """Indexes of table names, which may be followed by a list of columns."""
    markers, names = {'into', 'table', 'references'} | ({'on'} if indexing else set()), set()
    for index, token in enumerate(tokens):
        if token.kind != 'word' or token.text.lower() not in markers:
            continue
        position = index + 1
        while position < len(tokens) and tokens[position].text.lower() in ('if', 'not', 'exists', 'only'):
            position += 1
        if position + 2 < len(tokens) and tokens[position + 1].text == '.':
            position += 2
        names.add(position)
    return names


def _single(sql, dialect):
    """Tokens of exactly one statement, without the final semicolon."""
    if not isinstance(sql, str) or not sql.strip():
        raise QueryRejected('Escreva uma consulta SQL.')
    if len(sql) > MAX_SQL_LENGTH:
        raise QueryRejected('Consulta longa demais. Divida a pergunta em consultas menores.')
    if '\x00' in sql:
        raise QueryRejected('A consulta contém caracteres inválidos.')
    tokens = tokenize(sql, dialect)
    while tokens and tokens[-1].text == ';':
        tokens.pop()
    if not tokens:
        raise QueryRejected('Escreva uma consulta SQL.')
    if any(token.kind == 'symbol' and token.text == ';' for token in tokens):
        raise QueryRejected('Envie uma consulta por vez.')
    return tokens


def _statement(sql, tokens):
    return sql[:tokens[-1].position + len(tokens[-1].text)]


def _check_words(tokens, functions, forbidden, names, extra=frozenset()):
    """Refuse functions outside the list and commands outside the task."""
    for index, token in enumerate(tokens):
        if index in names:
            continue
        previous = tokens[index - 1] if index else None
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        qualified = previous is not None and previous.text == '.'
        called = following is not None and following.kind == 'symbol' and following.text == '('
        if token.kind == 'word':
            word = token.text.lower()
            if called and word not in SYNTAX_WORDS and word not in extra:
                if qualified or word not in functions:
                    raise QueryRejected(f'A função “{token.text}” não está disponível nesta ferramenta.')
            elif word in forbidden and not qualified and not called:
                aliased = previous is not None and previous.text.lower() == 'as'
                if not aliased:
                    raise QueryRejected(f'O comando “{token.text.upper()}” não é permitido aqui.')
        elif token.kind == 'quoted' and called:
            raise QueryRejected('Chamadas de função entre aspas não são permitidas.')


def _closing(tokens, index):
    """Index of the parenthesis that closes the one at ``index``."""
    depth = 0
    for position in range(index, len(tokens)):
        if tokens[position].kind == 'symbol' and tokens[position].text == '(':
            depth += 1
        elif tokens[position].kind == 'symbol' and tokens[position].text == ')':
            depth -= 1
            if not depth:
                return position
    raise QueryRejected('Parênteses sem fechamento.')


def cte_names(tokens):
    """Indexes of the names declared as ``WITH name [(columns)] AS (query)``.

    The structure is followed exactly: ``name(…) AS alias`` elsewhere in the
    statement is a function call and must not be mistaken for a declaration.
    """
    def text(position):
        return tokens[position].text.lower() if position < len(tokens) else ''

    declared = set()
    for index, token in enumerate(tokens):
        if token.kind != 'word' or token.text.lower() != 'with':
            continue
        position = index + (2 if text(index + 1) == 'recursive' else 1)
        while position < len(tokens) and tokens[position].kind in ('word', 'quoted'):
            name, position = position, position + 1
            if text(position) == '(':
                position = _closing(tokens, position) + 1
            if text(position) != 'as':
                break
            position += 1
            if text(position) == 'not':
                position += 1
            if text(position) == 'materialized':
                position += 1
            if text(position) != '(':
                break
            declared.add(name)
            position = _closing(tokens, position) + 1
            if text(position) != ',':
                break
            position += 1
    return declared


def identifiers(tokens):
    """Upper-case names written in the statement, quoted or not."""
    return {token.name.upper() for token in tokens if token.kind in ('word', 'quoted')}


def qualifiers(tokens):
    """Names used before a dot, such as ``base`` in ``base.UCBT``."""
    return {token.name.upper() for token, following in zip(tokens, tokens[1:])
            if token.kind in ('word', 'quoted') and following.text == '.'}


def prepend_ctes(sql, tokens, definitions):
    """Add constant tables to a query that may already start with WITH."""
    if not definitions:
        return sql
    head = ', '.join(definitions)
    if tokens[0].text.lower() != 'with':
        return f'WITH {head} {sql[tokens[0].position:]}'
    position, keyword = tokens[1].position, 'WITH '
    if tokens[1].text.lower() == 'recursive':
        position, keyword = tokens[2].position, 'WITH RECURSIVE '
    return f'{keyword}{head}, {sql[position:]}'
