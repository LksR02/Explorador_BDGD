"""Turns the assistant's description of a layer into QGIS symbols, classes and labels.

The model describes the appearance with a small vocabulary (``estilo`` and
``rotulos`` in the tool definitions) and may use QGIS expressions.  It never
writes code or QGIS files: every value is checked here and problems come back
as sentences it can act on.  Interface thread only.
"""
from __future__ import annotations

import math
import re

from qgis.core import (
    Qgis, QgsCategorizedSymbolRenderer, QgsClassificationJenks, QgsDataDefinedSizeLegend, QgsExpression, QgsFeatureRequest, QgsFillSymbol,
    QgsGenericNumericTransformer, QgsGradientColorRamp, QgsGradientStop, QgsGraduatedSymbolRenderer, QgsHeatmapRenderer,
    QgsInvertedPolygonRenderer, QgsLinePatternFillSymbolLayer, QgsLineSymbol, QgsMarkerLineSymbolLayer, QgsMarkerSymbol,
    QgsNullSymbolRenderer, QgsPalLayerSettings, QgsPointClusterRenderer, QgsPointPatternFillSymbolLayer, QgsProperty,
    QgsRendererCategory, QgsRendererRange, QgsRuleBasedRenderer, QgsSimpleFillSymbolLayer, QgsSimpleLineCallout,
    QgsSimpleLineSymbolLayer, QgsSimpleMarkerSymbolLayer, QgsSingleSymbolRenderer, QgsSizeScaleTransformer,
    QgsSvgMarkerSymbolLayer, QgsTextBackgroundSettings, QgsTextBufferSettings, QgsTextFormat, QgsUnitTypes,
    QgsVectorLayerSimpleLabeling, QgsWkbTypes,
)
from qgis.PyQt.QtCore import QSizeF, Qt
from qgis.PyQt.QtGui import QColor, QFont, QFontDatabase

from .charts import format_number, number
from .local_base import BaseError
from .map_icons import SHAPES, embedded
from .map_vocabulary import COLORS, DASHES, FILLS, FORMS, POSITIONS, RAMPS

MM = Qgis.RenderUnit.Millimeters if hasattr(Qgis, 'RenderUnit') else QgsUnitTypes.RenderMillimeters
POINTS = Qgis.RenderUnit.Points if hasattr(Qgis, 'RenderUnit') else QgsUnitTypes.RenderPoints
MAX_CATEGORIES = 40
AUTOMATIC_CATEGORIES = 8  # More hues than this cannot be told apart: the rest becomes one class.

# Hues in a fixed order, checked for colour blindness (worst neighbours 8.1) and contrast with a light base map (3:1 or more).
CATEGORY_COLORS = ('#0b62e0', '#d9660a', '#0a7d5c', '#7b2cbf', '#c4202c', '#a87f00', '#0891b2', '#d6336c')
OTHERS = '#9aa7b5'
# Functions a QGIS expression may use: text, numbers, dates, colours and the element's own geometry. Files, other
# layers and the project stay out of reach.
FUNCTIONS = frozenset('''
    coalesce if nullif try round abs sqrt ln log log10 exp floor ceil min max clamp pi radians degrees scale_linear scale_exp
    scale_polynomial scale_exponential to_int to_real to_string to_date to_datetime to_decimal format_number format format_date
    concat upper lower title trim ltrim rtrim left right substr replace regexp_replace regexp_match regexp_substr strpos length
    lpad rpad wordwrap char unaccent reverse color_rgb color_rgba color_hsl color_hsla color_hsv darker lighter set_color_part
    ramp_color $area $length $perimeter $x $y $id area perimeter num_points x y x_min x_max y_min y_max centroid point_on_surface
    year month day now array array_to_string string_to_array array_get array_length maximum minimum sum mean count median
    range concatenate concatenate_unique is_empty_or_null attribute sin cos tan atan2 mod
'''.split())


# ------------------------------------------------------------------- values
def kind_of(layer):
    return {QgsWkbTypes.GeometryType.PointGeometry: 'Point', QgsWkbTypes.GeometryType.LineGeometry: 'LineString',
            QgsWkbTypes.GeometryType.PolygonGeometry: 'Polygon'}.get(layer.geometryType(), '')


def color(value, default=None):
    """``#rrggbb``, a CSS name or one of the Portuguese names above."""
    if value in (None, ''):
        return QColor(default) if default else None
    text = re.sub(r'[\s-]+', '_', str(value).strip().lower())
    found = QColor(COLORS.get(text, str(value).strip()))
    if not found.isValid():
        raise BaseError(f'Cor desconhecida: {value}. Use #rrggbb ou um destes nomes: {", ".join(COLORS)}.')
    return found


def expression(layer, text, what='expressão'):
    """Checked expression; the plain name of a column is quoted."""
    names = {field.name().lower(): field.name() for field in layer.fields()}
    clean = str(text).strip()
    if clean.strip('"').lower() in names:
        return QgsExpression.quotedColumnRef(names[clean.strip('"').lower()])
    parsed = QgsExpression(clean)
    if parsed.hasParserError():
        reason = ' '.join(parsed.parserErrorString().split())[:160]
        raise BaseError(f'A {what} “{clean[:120]}” tem um erro: {reason}. Colunas: {_columns(layer)}.')
    if parsed.referencedVariables() or 'var' in parsed.referencedFunctions():
        raise BaseError('Variáveis (@…) não podem ser usadas em expressões do mapa.')
    for function in parsed.referencedFunctions():
        if function.lower() not in FUNCTIONS:
            raise BaseError(f'A função {function} não pode ser usada em expressões do mapa.')
    for column in parsed.referencedColumns():
        if column.lower() not in names:
            raise BaseError(f'A camada não tem a coluna {column}. Colunas: {_columns(layer)}.')
        if column not in names.values():  # QGIS tells upper from lower case.
            clean = re.sub(rf'"{re.escape(column)}"', f'"{names[column.lower()]}"', clean)
            clean = re.sub(rf'(?<![\w"\']){re.escape(column)}(?![\w"\'(])', f'"{names[column.lower()]}"', clean)
    return clean


def _columns(layer):
    return ', '.join(field.name() for field in layer.fields() if field.name() != 'fid') or 'nenhuma'


def _values(layer, text):
    """Numbers of a column or expression, one for each element."""
    parsed, context = QgsExpression(text), layer.createExpressionContext()
    request = QgsFeatureRequest()
    request.setFlags(getattr(QgsFeatureRequest, 'Flag', QgsFeatureRequest).NoGeometry if '$' not in text else request.flags())
    request.setSubsetOfAttributes(list(parsed.referencedColumns()), layer.fields())
    parsed.prepare(context)
    values = []
    for feature in layer.getFeatures(request):
        context.setFeature(feature)
        value = parsed.evaluate(context)
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            values.append(value)
    return values


def _distinct(layer, text):
    """``{value: elements}`` from the most to the least frequent."""
    parsed, context, found = QgsExpression(text), layer.createExpressionContext(), {}
    request = QgsFeatureRequest()
    request.setSubsetOfAttributes(list(parsed.referencedColumns()), layer.fields())
    parsed.prepare(context)
    for feature in layer.getFeatures(request):
        context.setFeature(feature)
        value = parsed.evaluate(context)
        if value is not None and str(value) not in ('', 'NULL'):
            found[value] = found.get(value, 0) + 1
    return dict(sorted(found.items(), key=lambda item: (-item[1], str(item[0]))))


def ramp(name=None, colors=None, reverse=False):
    """Function from 0–1 to a colour."""
    stops = [color(item) for item in colors] if colors else [QColor('#' + item) for item in RAMPS[name or 'azul'].split()]
    if reverse:
        stops.reverse()

    def pick(position):
        if len(stops) == 1:
            return QColor(stops[0])
        scaled = min(1.0, max(0.0, position)) * (len(stops) - 1)
        index = min(int(scaled), len(stops) - 2)
        low, high, share = stops[index], stops[index + 1], scaled - index
        return QColor(*(round(a + (b - a) * share) for a, b in ((low.red(), high.red()), (low.green(), high.green()), (low.blue(), high.blue()))))

    return pick


# ------------------------------------------------------------------- symbols
def _alpha(value, percent):
    result = QColor(value)
    result.setAlphaF(min(1.0, max(0.0, float(percent) / 100)))
    return result


def _outline(spec, default, width):
    """Colour and width of an outline; ``nenhum`` removes it."""
    chosen = spec.get('contorno')
    if str(chosen).lower() in ('nenhum', 'nenhuma', 'sem'):
        return None, 0.0
    return color(chosen, default), float(spec.get('largura_contorno', width))


def symbol(kind, spec, fallback='#0b62e0'):
    """QGIS symbol for ``Point``, ``LineString`` or ``Polygon``."""
    spec = spec or {}
    base = color(spec.get('cor'), fallback)
    build = {'Point': _marker, 'LineString': _line, 'Polygon': _fill}[kind]
    result = build(spec, base)
    if 'opacidade' in spec and kind != 'Polygon':
        result.setOpacity(min(100.0, max(0.0, float(spec['opacidade']))) / 100)
    return result


def _marker(spec, base):
    icon, form, size = spec.get('icone'), spec.get('forma', 'circulo'), max(0.3, float(spec.get('tamanho', 4.6 if spec.get('icone') else 3)))
    if icon and icon not in SHAPES:
        raise BaseError(f'Ícone desconhecido: {icon}. Ícones: {", ".join(SHAPES)}.')
    if form not in FORMS:
        raise BaseError(f'Forma desconhecida: {form}. Formas: {", ".join(FORMS)}.')
    edge, width = _outline(spec, '#ffffff', 0.35 if size >= 2 else 0.2)
    layers = []
    if spec.get('brilho'):
        glow = color(spec['brilho'])
        layers += [_disc('circle', size * factor, _alpha(glow, share), None, 0) for factor, share in ((2.4, 14), (1.8, 24))]
    empty = spec.get('preenchimento') == 'vazio'
    layers.append(_disc(FORMS[form], size, _alpha(base, 0) if empty else base, base if empty else edge, max(width, 0.5) if empty else width))
    if icon:
        glyph = QgsSvgMarkerSymbolLayer(embedded(icon), size * 0.62)
        glyph.setFillColor(color(spec.get('cor_icone'), '#ffffff' if base.lightnessF() < 0.72 else '#111827'))
        layers.append(glyph)
    result = QgsMarkerSymbol(layers)
    if spec.get('rotacao'):
        result.setAngle(float(spec['rotacao']))
    return result


def _disc(form, size, fill, edge, width):
    layer = QgsSimpleMarkerSymbolLayer.create({'name': form, 'size': str(size)})
    layer.setColor(fill)
    if edge is None or not width:
        layer.setStrokeStyle(Qt.PenStyle.NoPen)
    else:
        layer.setStrokeColor(edge)
        layer.setStrokeWidth(width)
    return layer


def _stroke(value, width, dash='continuo', cap=Qt.PenCapStyle.RoundCap):
    layer = QgsSimpleLineSymbolLayer(value, width)
    layer.setPenCapStyle(cap)
    layer.setPenJoinStyle(Qt.PenJoinStyle.RoundJoin)
    layer.setPenStyle({'continuo': Qt.PenStyle.SolidLine, 'tracejado': Qt.PenStyle.DashLine, 'pontilhado': Qt.PenStyle.DotLine,
                       'traco_ponto': Qt.PenStyle.DashDotLine}[dash])
    return layer


def _line(spec, base):
    width, dash = max(0.05, float(spec.get('largura', 0.6))), spec.get('traco', 'continuo')
    if dash not in DASHES:
        raise BaseError(f'Traço desconhecido: {dash}. Traços: {", ".join(DASHES)}.')
    layers = []
    if spec.get('brilho'):
        glow = color(spec['brilho'])
        layers += [_stroke(_alpha(glow, share), width + extra) for extra, share in ((2.4, 14), (1.2, 26))]
    if spec.get('borda'):
        layers.append(_stroke(color(spec['borda']), width + 0.7))
    # A round end would fill the gaps of a dashed line.
    layers.append(_stroke(base, width, dash, Qt.PenCapStyle.RoundCap if dash == 'continuo' else Qt.PenCapStyle.FlatCap))
    if spec.get('setas'):
        arrows = QgsMarkerLineSymbolLayer(True, 14)
        arrows.setSubSymbol(QgsMarkerSymbol([_disc('filled_arrowhead', max(2.4, width * 3.5), base, None, 0)]))
        layers.append(arrows)
    return QgsLineSymbol(layers)


def _fill(spec, base):
    fill = spec.get('preenchimento', 'solido')
    if fill not in FILLS:
        raise BaseError(f'Preenchimento desconhecido: {fill}. Opções: {", ".join(FILLS)}.')
    edge, width = _outline(spec, '#ffffff' if fill == 'solido' else base.name(), 0.3)
    layers = []
    if fill == 'solido':
        surface = QgsSimpleFillSymbolLayer(_alpha(base, spec.get('opacidade', 60)))
        surface.setStrokeStyle(Qt.PenStyle.NoPen)
        layers.append(surface)
    elif fill.startswith('hachura'):
        for angle in (45, 135) if fill == 'hachura_cruzada' else (45,):
            pattern = QgsLinePatternFillSymbolLayer()
            pattern.setLineAngle(angle)
            pattern.setDistance(1.9)
            pattern.setSubSymbol(QgsLineSymbol([_stroke(_alpha(base, spec.get('opacidade', 100)), 0.3)]))
            layers.append(pattern)
    elif fill == 'pontilhado':
        pattern = QgsPointPatternFillSymbolLayer()
        pattern.setDistanceX(2.2)
        pattern.setDistanceY(2.2)
        pattern.setSubSymbol(QgsMarkerSymbol([_disc('circle', 0.7, _alpha(base, spec.get('opacidade', 100)), None, 0)]))
        layers.append(pattern)
    dash = spec.get('traco', 'continuo')
    if dash not in DASHES:
        raise BaseError(f'Traço desconhecido: {dash}. Traços: {", ".join(DASHES)}.')
    if edge is not None and width:
        if spec.get('borda'):
            layers.append(_stroke(color(spec['borda']), width + 0.8))
        layers.append(_stroke(edge, width, dash, Qt.PenCapStyle.FlatCap))
    if not layers:
        raise BaseError('Um polígono vazio precisa de contorno.')
    return QgsFillSymbol(layers)


# ----------------------------------------------------------- one style per layer
def apply_style(layer, spec):
    """Give the layer a renderer; returns remarks for the model."""
    kind, notes = kind_of(layer), []
    if not kind:
        layer.setRenderer(QgsNullSymbolRenderer())
        return ['A camada não tem geometria para desenhar.']
    choice = spec.get('tipo', 'unico')
    if choice in ('calor', 'agrupado') and kind != 'Point':
        raise BaseError(f'O estilo {choice} só funciona com pontos. Use geometria: ponto.')
    renderer = {'unico': _single, 'categorias': _categories, 'classes': _classes, 'regras': _rules, 'calor': _heat,
                'agrupado': _cluster}[choice](layer, kind, spec, notes)
    if spec.get('tamanho_por') and choice not in ('calor', 'agrupado'):
        _proportional(layer, kind, renderer, spec['tamanho_por'], notes)
    if spec.get('mascara'):
        if kind != 'Polygon':
            raise BaseError('mascara só funciona com polígonos.')
        renderer = QgsInvertedPolygonRenderer(renderer)
        renderer.setPreprocessingEnabled(True)
    layer.setRenderer(renderer)
    return notes


def _merged(spec, item):
    """Base symbol of the layer with what one class changes."""
    return {**(spec.get('simbolo') or {}), **(item.get('simbolo') or {})}


def _single(_layer, kind, spec, _notes):
    return QgsSingleSymbolRenderer(symbol(kind, spec.get('simbolo')))


def _required(spec, name, choice):
    if not spec.get(name):
        raise BaseError(f'O estilo {choice} precisa de {name}.')
    return spec[name]


def _palette(spec, size):
    """Colours of unordered categories: chosen by the model, or the fixed order."""
    if spec.get('cores'):
        chosen = [color(item) for item in spec['cores']]
        return [chosen[index % len(chosen)] for index in range(size)]
    if spec.get('paleta'):
        pick = ramp(spec['paleta'], None, spec.get('inverter', False))
        return [pick(0.15 + 0.85 * index / max(1, size - 1)) for index in range(size)]
    return [QColor(CATEGORY_COLORS[index % len(CATEGORY_COLORS)]) for index in range(size)]


def _categories(layer, kind, spec, notes):
    field = expression(layer, _required(spec, 'campo', 'categorias'), 'coluna de categorias')
    items, found = spec.get('itens'), _distinct(layer, field)
    if not found:
        raise BaseError(f'A coluna de categorias {spec["campo"]} está vazia.')
    if items:
        present = {str(value).strip().lower(): value for value in found}
        unknown = [str(item.get('valor')) for item in items if str(item.get('valor')).strip().lower() not in present]
        if unknown:
            notes.append(f'Sem elementos: {", ".join(unknown[:12])}. Valores existentes: {", ".join(map(str, list(found)[:12]))}.')
        chosen = [(present.get(str(item.get('valor')).strip().lower(), item.get('valor')), item) for item in items[:MAX_CATEGORIES]]
    else:
        chosen = [(value, {}) for value in list(found)[:AUTOMATIC_CATEGORIES]]
    colors = _palette(spec, len(chosen))
    categories = []
    for (value, item), shade in zip(chosen, colors):
        categories.append(QgsRendererCategory(value, symbol(kind, _merged(spec, item), shade), str(item.get('rotulo') or value)))
    named = {str(value) for value, _ in chosen}
    rest = sum(size for value, size in found.items() if str(value) not in named)
    others = spec.get('outros') or {}
    if rest and not others.get('ocultar'):
        look = {**(spec.get('simbolo') or {}), 'cor': OTHERS, **(others.get('simbolo') or {})}
        categories.append(QgsRendererCategory(None, symbol(kind, look, OTHERS), others.get('rotulo') or 'Outros'))
        notes.append(f'{rest} elementos em “{others.get("rotulo") or "Outros"}”.')
    return QgsCategorizedSymbolRenderer(field, categories)


def _nice(value, up):
    """Limit with two significant digits, so that legends read well."""
    if value == 0:
        return 0.0
    step = 10 ** (math.floor(math.log10(abs(value))) - 1)
    return float(f'{(math.ceil if up else math.floor)(round(value / step, 9)) * step:.12g}')


def limits(values, amount=5, method='quantis'):
    """Class limits from the smallest to the largest value."""
    present = sorted(values)
    low, high, distinct = present[0], present[-1], len(set(present))
    amount = min(max(2, int(amount)), 9, max(1, distinct))
    if amount == 1:
        return [low, high]
    if method == 'intervalos_iguais':
        inner = [low + (high - low) * index / amount for index in range(1, amount)]
    elif method == 'naturais' and distinct > amount:
        inner = [item.upperBound() for item in QgsClassificationJenks().classes(present, amount)][:-1]
    else:
        inner = [present[min(len(present) - 1, round(index * len(present) / amount))] for index in range(1, amount)]
    result = [_nice(low, False)]
    for value in inner:
        rounded = float(f'{value:.2g}')
        if result[-1] < rounded < high:
            result.append(rounded)
    top = _nice(high, True)
    return result + [top] if top > result[-1] else result


def _classes(layer, kind, spec, notes):
    field = expression(layer, _required(spec, 'campo', 'classes'), 'coluna de valores')
    items, unit = spec.get('itens'), f' {spec["unidade"]}' if spec.get('unidade') else ''
    values = _values(layer, field)
    if not values:
        raise BaseError(f'A coluna {spec["campo"]} não tem números.')
    if items:
        bounds = [(number(item.get('de')), number(item.get('ate')), item) for item in items]
        if any(low is None and high is None for low, high, _ in bounds):
            raise BaseError('Nas classes, cada item precisa de “de” e/ou “ate”.')
        bounds = [(min(values) if low is None else low, max(values) if high is None else high, item) for low, high, item in bounds]
    else:
        edges = spec.get('limites') or limits(values, spec.get('quantidade', 5), spec.get('metodo', 'quantis'))
        edges = sorted({float(value) for value in edges})
        if edges[0] > min(values):
            edges.insert(0, _nice(min(values), False))
        if edges[-1] < max(values):
            edges.append(_nice(max(values), True))
        if len(edges) < 2:
            edges = [edges[0], edges[0] + 1]
        bounds = [(low, high, {}) for low, high in zip(edges, edges[1:])]
    pick = ramp(spec.get('paleta'), spec.get('cores'), spec.get('inverter', False))
    ranges = []
    for index, (low, high, item) in enumerate(bounds):
        look = _merged(spec, item)
        shade = pick(1.0 if len(bounds) == 1 else index / (len(bounds) - 1))
        if not (item.get('simbolo') or {}).get('cor'):
            look.pop('cor', None)  # The ramp gives the colour, not the base symbol.
        if kind != 'Polygon' and not spec.get('tamanho_por') and not (item.get('simbolo') or {}).keys() & {'tamanho', 'largura'}:
            key, usual = ('tamanho', 3.0) if kind == 'Point' else ('largura', 0.6)
            look[key] = float(look.get(key, usual)) * (0.85 + 0.45 * index / max(1, len(bounds) - 1))
        label = item.get('rotulo') or f'{format_number(low)} a {format_number(high)}{unit}'
        ranges.append(QgsRendererRange(low, high, symbol(kind, look, shade), label))
    missing = layer.featureCount() - len(values)
    if missing > 0:
        notes.append(f'{missing} elementos sem valor não aparecem.')
    return QgsGraduatedSymbolRenderer(field, ranges)


def _rules(layer, kind, spec, notes):
    items = _required(spec, 'itens', 'regras')
    root = QgsRuleBasedRenderer.Rule(None)
    for item, shade in zip(items[:MAX_CATEGORIES], _palette(spec, len(items))):
        condition = expression(layer, _required(item, 'se', 'regras'), 'regra')
        root.appendChild(QgsRuleBasedRenderer.Rule(symbol(kind, _merged(spec, item), shade), 0, 0, condition, str(item.get('rotulo') or item['se'])))
        if not _any(layer, condition):
            notes.append(f'Nenhum elemento atende à regra “{item.get("rotulo") or item["se"]}”.')
    if spec.get('outros'):
        others = spec['outros']
        rule = QgsRuleBasedRenderer.Rule(symbol(kind, {**(spec.get('simbolo') or {}), 'cor': OTHERS, **(others.get('simbolo') or {})}, OTHERS),
                                         0, 0, '', others.get('rotulo') or 'Outros')
        rule.setIsElse(True)
        root.appendChild(rule)
    return QgsRuleBasedRenderer(root)


def _any(layer, condition):
    request = QgsFeatureRequest(QgsExpression(condition))
    request.setLimit(1)
    return next(layer.getFeatures(request), None) is not None


def _heat(layer, _kind, spec, _notes):
    renderer = QgsHeatmapRenderer()
    renderer.setRadius(float((spec.get('simbolo') or {}).get('tamanho', 8)))
    renderer.setRadiusUnit(MM)
    renderer.setRenderQuality(2)
    if spec.get('campo'):
        renderer.setWeightExpression(expression(layer, spec['campo'], 'coluna de peso'))
    pick = ramp(spec.get('paleta') or 'amarelo_vermelho', spec.get('cores'), spec.get('inverter', False))
    clear = pick(0)
    clear.setAlpha(0)
    stops = [QgsGradientStop(share, _alpha(pick(share), 55 + 40 * share)) for share in (0.15, 0.4, 0.7)]
    renderer.setColorRamp(QgsGradientColorRamp(clear, _alpha(pick(1), 95), False, stops))
    return renderer


def _cluster(_layer, _kind, spec, _notes):
    base = spec.get('simbolo') or {}
    renderer = QgsPointClusterRenderer()
    renderer.setEmbeddedRenderer(QgsSingleSymbolRenderer(symbol('Point', base)))
    renderer.setTolerance(float(spec.get('distancia', 6)))
    renderer.setToleranceUnit(MM)
    group = symbol('Point', {**base, 'icone': None, 'forma': 'circulo', 'tamanho': 6.5})
    from qgis.core import QgsFontMarkerSymbolLayer
    text = QgsFontMarkerSymbolLayer(QFont().defaultFamily(), '', 3.4, QColor('#ffffff'))
    text.setDataDefinedProperty(_marker_property('Character', 'PropertyCharacter'), QgsProperty.fromExpression('@cluster_size'))
    group.appendSymbolLayer(text)
    group.setDataDefinedSize(QgsProperty.fromExpression('clamp(5, 4 + 2.2 * ln(@cluster_size), 15)'))
    renderer.setClusterSymbol(group)
    return renderer


def _marker_property(modern, legacy):
    from qgis.core import QgsSymbolLayer
    scope = getattr(QgsSymbolLayer, 'Property', QgsSymbolLayer)
    return getattr(scope, modern, None) or getattr(scope, legacy)


def _symbols(renderer):
    """Every symbol a renderer owns, as ``(symbol, function that stores it back)``."""
    if isinstance(renderer, QgsSingleSymbolRenderer):
        return [(renderer.symbol().clone(), renderer.setSymbol)]
    if isinstance(renderer, QgsCategorizedSymbolRenderer):
        return [(item.symbol().clone(), lambda new, i=index: renderer.updateCategorySymbol(i, new))
                for index, item in enumerate(renderer.categories())]
    if isinstance(renderer, QgsGraduatedSymbolRenderer):
        return [(item.symbol().clone(), lambda new, i=index: renderer.updateRangeSymbol(i, new))
                for index, item in enumerate(renderer.ranges())]
    if isinstance(renderer, QgsRuleBasedRenderer):
        return [(rule.symbol().clone(), rule.setSymbol) for rule in renderer.rootRule().children() if rule.symbol()]
    return []


def _proportional(layer, kind, renderer, spec, notes):
    """Size of points or width of lines given by a value; small ones are drawn on top."""
    if kind == 'Polygon':
        raise BaseError('tamanho_por funciona com pontos e linhas. Para polígonos, use classes ou geometria: ponto.')
    field = expression(layer, _required(spec, 'campo', 'tamanho_por'), 'coluna do tamanho')
    values = [value for value in _values(layer, field) if value > 0]
    if not values:
        raise BaseError(f'A coluna {spec["campo"]} não tem valores positivos para definir o tamanho.')
    top, smallest, largest = max(values), *((2.2, 12.0) if kind == 'Point' else (0.25, 2.6))
    smallest, largest = float(spec.get('minimo', smallest)), float(spec.get('maximo', largest))
    # Legends draw the symbol without any element: the size for "no value" is then the symbol's own, for every part of it.
    property_, usual = QgsProperty.fromExpression(f'coalesce({field}, 0)'), min(largest, max(smallest, 4.2 if kind == 'Point' else 0.8))
    if kind == 'Point':  # Area, not diameter, follows the value.
        scale = getattr(QgsSizeScaleTransformer, 'ScaleType', QgsSizeScaleTransformer)
        property_.setTransformer(QgsSizeScaleTransformer(scale.Area, 0, top, smallest, largest, usual, 1.0))
    else:
        property_.setTransformer(QgsGenericNumericTransformer(0, top, smallest, largest, usual, 0.7))
    for item, store in _symbols(renderer):
        if kind == 'Point':
            item.setSize(usual)
            item.setDataDefinedSize(property_)
        else:
            item.setWidth(usual)
            item.setDataDefinedWidth(property_)
        store(item)
    if kind == 'Point' and hasattr(renderer, 'setDataDefinedSizeLegend'):
        renderer.setDataDefinedSizeLegend(_size_legend(min(values), top, property_, spec))
        if hasattr(renderer, 'setSourceSymbol'):  # Categories and classes only list the sizes when they know the common symbol.
            renderer.setSourceSymbol(_symbols(renderer)[0][0])
    order = QgsFeatureRequest.OrderBy([QgsFeatureRequest.OrderByClause(field, False)])
    renderer.setOrderBy(order)
    renderer.setOrderByEnabled(True)
    layer.setCustomProperty('bdgd/tamanho_por', f'{field}|{top!r}|{smallest!r}|{largest!r}|{spec.get("unidade", "")}|{spec.get("rotulo", "")}|{min(values)!r}')
    if layer.featureCount() > len(values):
        notes.append(f'{layer.featureCount() - len(values)} elementos sem valor positivo usam o tamanho mínimo.')


def _size_legend(low, top, property_, spec):
    """Reference sizes that QGIS shows in its own legends and in print layouts."""
    from .map_legend import reference_values
    kinds = getattr(QgsDataDefinedSizeLegend, 'LegendType', QgsDataDefinedSizeLegend)
    result, unit, values = QgsDataDefinedSizeLegend(), f' {spec["unidade"]}' if spec.get('unidade') else '', reference_values(low, top)
    result.setLegendType(kinds.LegendSeparated)
    result.setTitle(spec.get('rotulo') or '')
    result.setClasses([QgsDataDefinedSizeLegend.SizeClass(value, f'{format_number(value)}{unit}') for value in values])
    result.setSizeScaleTransformer(QgsSizeScaleTransformer(*(getattr(property_.transformer(), name)() for name in (
        'type', 'minValue', 'maxValue', 'minSize', 'maxSize', 'nullSize', 'exponent'))))
    result.setSymbol(QgsMarkerSymbol([_disc('circle', 3, _alpha('#ffffff', 0), QColor('#4b5563'), 0.25)]))
    return result


# -------------------------------------------------------------------- labels
def apply_labels(layer, spec):
    """Turn labels on as described, or off with ``mostrar: false``."""
    if spec.get('mostrar') is False:
        layer.setLabelsEnabled(False)
        layer.triggerRepaint()
        return []
    kind, notes = kind_of(layer), []
    text = expression(layer, _required(spec, 'texto', 'rótulos'), 'expressão do rótulo')
    conditions = []
    if spec.get('se'):
        conditions.append(expression(layer, spec['se'], 'condição do rótulo'))
    if spec.get('maiores'):
        conditions.append(_top(layer, spec['maiores']))
    if conditions:
        text = f'CASE WHEN {" AND ".join(f"({item})" for item in conditions)} THEN {text} END'
    settings = QgsPalLayerSettings()
    settings.enabled, settings.fieldName, settings.isExpression = True, text, True
    settings.setFormat(_text_format(spec))
    settings.priority = int(min(10, max(0, spec.get('prioridade', 6))))
    if spec.get('quebrar_em'):
        settings.autoWrapLength = int(spec['quebrar_em'])
    if spec.get('mais_longe'):
        settings.scaleVisibility, settings.minimumScale, settings.maximumScale = True, float(spec['mais_longe']), 0
    _place(settings, kind, spec.get('posicao', 'ao_redor'))
    if spec.get('sobrepor'):
        if hasattr(Qgis, 'LabelOverlapHandling') and hasattr(settings, 'placementSettings'):
            rules = settings.placementSettings()
            rules.setOverlapHandling(Qgis.LabelOverlapHandling.AllowOverlapIfRequired)
            settings.setPlacementSettings(rules)
        else:
            settings.displayAll = True
    if spec.get('linha_de_chamada'):
        callout = QgsSimpleLineCallout()
        callout.setEnabled(True)
        callout.setLineSymbol(QgsLineSymbol([_stroke(color(spec.get('cor'), '#374151'), 0.25)]))
        settings.setCallout(callout)
        settings.dist = max(settings.dist, 3.0)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)
    return notes


def _top(layer, spec):
    """Condition that keeps the elements with the largest values."""
    field, amount = expression(layer, _required(spec, 'campo', 'maiores'), 'coluna'), max(1, int(spec.get('quantidade', 10)))
    values = sorted(_values(layer, field), reverse=True)
    if not values:
        raise BaseError(f'A coluna {spec["campo"]} não tem números para escolher os maiores.')
    return f'{field} >= {values[min(amount, len(values)) - 1]!r}'


def _text_format(spec):
    style = QgsTextFormat()
    families = QFontDatabase.families() if hasattr(QFontDatabase, 'families') and not isinstance(QFontDatabase.families, property) else []
    font = QFont(next((name for name in ('Segoe UI', 'Open Sans', 'Noto Sans') if name in families), QFont().family()))
    font.setBold(bool(spec.get('negrito')))
    font.setItalic(bool(spec.get('italico')))
    style.setFont(font)
    style.setSize(float(spec.get('tamanho', 9)))
    style.setSizeUnit(POINTS)
    style.setColor(color(spec.get('cor'), '#1f2937'))
    if spec.get('negrito'):
        style.setNamedStyle('Bold Italic' if spec.get('italico') else 'Bold')
    if spec.get('fundo'):
        box = QgsTextBackgroundSettings()
        box.setEnabled(True)
        box.setFillColor(_alpha(color(spec['fundo']), 92))
        box.setSizeUnit(MM)
        box.setSize(QSizeF(1.2, 0.6))
        box.setRadii(QSizeF(0.8, 0.8))
        box.setRadiiUnit(MM)
        style.setBackground(box)
    elif str(spec.get('halo', '')).lower() not in ('nenhum', 'nenhuma', 'sem'):
        halo = QgsTextBufferSettings()
        halo.setEnabled(True)
        halo.setColor(_alpha(color(spec.get('halo'), '#ffffff'), 92))
        halo.setSizeUnit(MM)
        halo.setSize(float(spec.get('espessura_halo', 0.8)))
        style.setBuffer(halo)
    return style


def _place(settings, kind, position):
    if position not in POSITIONS:
        raise BaseError(f'Posição desconhecida: {position}. Posições: {", ".join(POSITIONS)}.')
    placement = getattr(Qgis, 'LabelPlacement', None) or QgsPalLayerSettings
    if kind == 'LineString':
        settings.placement = placement.Curved if position in ('ao_longo_da_linha', 'ao_redor') else placement.Horizontal
        return
    if kind == 'Polygon':
        settings.placement = placement.Horizontal if position in ('centro', 'ao_redor') else placement.AroundPoint
        return
    if position == 'centro':
        settings.placement = placement.OverPoint
        return
    settings.placement = placement.OrderedPositionsAroundPoint
    settings.dist = 0.6
    settings.distUnits = MM
    offset = getattr(Qgis, 'LabelOffsetType', None) or QgsPalLayerSettings
    settings.offsetType = offset.FromSymbolBounds
    # The wanted side first; the others keep a label from disappearing for lack of space.
    side = {'direita': 'MiddleRight', 'esquerda': 'MiddleLeft', 'acima': 'TopMiddle', 'abaixo': 'BottomMiddle'}.get(position, 'MiddleRight')
    names = [side] + [name for name in ('MiddleRight', 'TopMiddle', 'BottomMiddle', 'MiddleLeft', 'TopRight', 'BottomRight', 'TopLeft', 'BottomLeft')
                      if name != side]
    points = getattr(Qgis, 'LabelPredefinedPointPosition', None) or QgsPalLayerSettings
    order = [getattr(points, name) for name in names]
    if hasattr(settings, 'pointSettings'):
        choice = settings.pointSettings()
        choice.setPredefinedPositionOrder(order)
        settings.setPointSettings(choice)
    else:
        settings.predefinedPositionOrder = order


# ------------------------------------------------------------- what is on screen
def describe_style(layer):
    """Short description of how a layer is drawn, for the model."""
    renderer = layer.renderer()
    if isinstance(renderer, QgsInvertedPolygonRenderer):
        return {'tipo': 'mascara'}
    if isinstance(renderer, QgsCategorizedSymbolRenderer):
        items = [f'{item.label()} ({item.symbol().color().name()})' for item in renderer.categories()[:14]]
        result = {'tipo': 'categorias', 'campo': renderer.classAttribute(), 'itens': items}
    elif isinstance(renderer, QgsGraduatedSymbolRenderer):
        items = [f'{item.label()} ({item.symbol().color().name()})' for item in renderer.ranges()[:9]]
        result = {'tipo': 'classes', 'campo': renderer.classAttribute(), 'itens': items}
    elif isinstance(renderer, QgsRuleBasedRenderer):
        result = {'tipo': 'regras', 'itens': [f'{rule.label()}: {rule.filterExpression() or "demais"}' for rule in renderer.rootRule().children()[:14]]}
    elif isinstance(renderer, QgsHeatmapRenderer):
        result = {'tipo': 'calor'}
    elif isinstance(renderer, QgsPointClusterRenderer):
        result = {'tipo': 'agrupado'}
    elif isinstance(renderer, QgsSingleSymbolRenderer):
        result = {'tipo': 'unico', 'cor': renderer.symbol().color().name()}
    else:
        return {'tipo': type(renderer).__name__ if renderer else 'nenhum'}
    size = str(layer.customProperty('bdgd/tamanho_por') or '')
    if size:
        result['tamanho_por'] = size.split('|')[0]
    return result


def describe_labels(layer):
    if not layer.labelsEnabled() or layer.labeling() is None:
        return None
    try:
        return layer.labeling().settings().fieldName
    except (AttributeError, TypeError):
        return 'personalizados'
