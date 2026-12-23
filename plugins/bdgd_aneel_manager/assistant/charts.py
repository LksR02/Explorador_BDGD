"""Charts drawn from query results.

The model only names a result and its columns; every plotted number comes from
the query.  Values and order are never rewritten by the model.

Palette validated for colour-vision deficiency in this exact order (worst
adjacent CVD distance 11.8). Orange, green, yellow and pink have less contrast
than 3:1 on white, so series are also named in a legend or at the line end, and
the full table is always available below the chart.
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass, field, replace

from ..theme import INK, INK_SOFT, LINE, MUTED, SURFACE

SERIES = ('#0b62e0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17')
LIMITS = {'barras': 24, 'barras_horizontais': 20, 'linhas': 400, 'dispersao': 5000, 'histograma': 5000}
MAX_SERIES = {'barras': 4, 'barras_horizontais': 4, 'linhas': 6, 'dispersao': 1, 'histograma': 0}
MAX_SCALE_RATIO = 200
BAR, GAP, RADIUS = 24, 2, 4  # Pixels: thickest bar, space between neighbours, rounded end.


class ChartError(ValueError):
    """The result cannot be drawn as asked; the text tells the model why."""


@dataclass
class Chart:
    kind: str
    title: str
    x_label: str
    value_label: str
    categories: list
    series: list = field(default_factory=list)  # (name, values)
    shown: int = 0
    total: int = 0


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def chart_data(stored, request):
    """Extract and check the columns asked for by the model."""
    kind, rows, columns = request['tipo'], stored.data.rows, stored.data.columns
    if not rows:
        raise ChartError('O resultado está vazio: não há o que desenhar.')

    def position(name):
        try:
            return stored.column(name)
        except KeyError:
            raise ChartError(f'O resultado {stored.identifier} não tem a coluna {name}. Colunas: {", ".join(columns)}.') from None

    x, names = position(request['eixo_x']), request['valores']
    if len(names) > MAX_SERIES[kind]:
        raise ChartError(f'Este gráfico aceita até {MAX_SERIES[kind]} séries. Agrupe as demais ou faça mais de um gráfico.'
                         if MAX_SERIES[kind] else 'O histograma usa só eixo_x: deixe valores vazio.')
    if kind != 'histograma' and not names:
        raise ChartError('Informe em valores ao menos uma coluna numérica.')
    limited = rows[:LIMITS[kind]]
    chart = Chart(kind, request['titulo'], str(columns[x]), request.get('rotulo_valores', ''), [], [], len(limited), len(rows))
    if kind in ('histograma', 'dispersao'):
        chart.categories = [number(row[x]) for row in limited]
        if all(value is None for value in chart.categories):
            raise ChartError(f'A coluna {columns[x]} não é numérica.')
        if kind == 'histograma':
            chart.value_label = chart.value_label or 'Quantidade'
            return chart
    else:
        chart.categories = ['(não informado)' if row[x] in (None, '') else _short(row[x]) for row in limited]
    for name in names:
        index = position(name)
        values = [number(row[index]) for row in limited]
        if all(value is None for value in values):
            raise ChartError(f'A coluna {columns[index]} não é numérica ou está vazia.')
        chart.series.append((str(columns[index]), values))
    peaks = [max(abs(value) for value in values if value is not None) for _, values in chart.series]
    positive = [peak for peak in peaks if peak > 0]
    if len(positive) > 1 and max(positive) / min(positive) > MAX_SCALE_RATIO:
        raise ChartError('As colunas têm escalas muito diferentes e uma delas sumiria. Faça um gráfico para cada uma.')
    if not chart.value_label and len(chart.series) == 1:
        chart.value_label = chart.series[0][0]
    return chart


def _short(value, size=34):
    text = format_number(value) if isinstance(value, float) and value != int(value) else str(int(value) if isinstance(value, float) else value)
    return text if len(text) <= size else text[:size - 1].rstrip() + '…'


def format_number(value, _position=None):
    """1.234 · 12,5 mil · 3,2 mi · 1,1 bi, as read in Brazil."""
    if value is None:
        return ''
    size = abs(value)
    for limit, suffix in ((1e9, ' bi'), (1e6, ' mi'), (1e4, ' mil')):
        if size >= limit:
            scaled = value / (1e3 if suffix == ' mil' else limit)
            return _brazilian(scaled, 0 if abs(scaled) >= 100 or scaled == int(scaled) else 1) + suffix
    return _brazilian(value, 0 if value == int(value) or size >= 1000 else 1 if size >= 10 else 2)


def _brazilian(value, decimals):
    text = f'{value:,.{decimals}f}'
    if decimals:
        text = text.rstrip('0').rstrip('.')
    return text.translate(str.maketrans({',': '.', '.': ','}))


# ------------------------------------------------------------------- drawing
def render(chart, width=640, scale=2.0):
    """PNG bytes of the chart, ``width`` logical pixels wide."""
    from matplotlib import font_manager, rc_context
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    available = {font.name for font in font_manager.fontManager.ttflist}
    fonts = [name for name in ('Segoe UI', 'Noto Sans', 'Helvetica Neue', 'DejaVu Sans') if name in available]
    width = max(300, int(width))
    if chart.kind == 'barras' and not _names_fit(chart, width):
        chart = replace(chart, kind='barras_horizontais')
    with rc_context({'font.family': fonts, 'font.size': 8.5, 'svg.fonttype': 'none', 'axes.unicode_minus': False}):
        figure = Figure(figsize=(width / 100, _height(chart, width) / 100), dpi=100, facecolor=SURFACE)
        canvas = FigureCanvasAgg(figure)
        axes = figure.add_axes([0.1, 0.1, 0.8, 0.8])
        _style(axes, chart)
        {'barras': _columns, 'barras_horizontais': _bars, 'linhas': _lines, 'dispersao': _scatter,
         'histograma': _histogram}[chart.kind](figure, axes, canvas, chart)
        output = io.BytesIO()
        figure.savefig(output, format='png', dpi=100 * scale, facecolor=SURFACE)
    return output.getvalue()


def _names_fit(chart, width):
    """Category names stay level: when they do not fit, the bars lie down."""
    slot = (width - 70) / len(chart.categories)
    longest = max(map(len, chart.categories))
    period = longest <= 7 and any(character.isdigit() for name in chart.categories for character in name)
    return longest * 5.2 + 6 <= slot or period


def _height(chart, width):
    if chart.kind == 'barras_horizontais':
        each = min(BAR, 18) * len(chart.series) + 12
        return 92 + each * len(chart.categories) + (22 if len(chart.series) > 1 else 0)
    return max(240, min(380, int(width * 0.56)))


def _style(axes, chart):
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    horizontal = chart.kind == 'barras_horizontais'
    values, base = (axes.xaxis, axes.yaxis) if horizontal else (axes.yaxis, axes.xaxis)
    values.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 2.5, 5, 10]))
    values.set_major_formatter(FuncFormatter(format_number))
    axes.set_axisbelow(True)
    values.grid(True, color=LINE, linewidth=0.8, linestyle='-')
    for side, spine in axes.spines.items():
        spine.set_visible(side == ('left' if horizontal else 'bottom'))
        spine.set_color(LINE)
    axes.tick_params(length=0, colors=MUTED, labelsize=8)
    for label in base.get_ticklabels():
        label.set_color(INK_SOFT)


def _frame(figure, axes, canvas, chart, bottom=0, left=0, right=12):
    """Title, unit, legend and margins measured from the real text sizes."""
    renderer = canvas.get_renderer()
    height, width = figure.get_size_inches()[1] * 100, figure.get_size_inches()[0] * 100
    title = figure.text(12 / width, 1 - 12 / height, chart.title, ha='left', va='top', color=INK, fontsize=10.5, fontweight='bold',
                        wrap=False)
    while title.get_window_extent(renderer).width > width - 24 and len(title.get_text()) > 12:
        title.set_text(title.get_text().rstrip('…')[:-2].rstrip() + '…')
    top = 34
    if chart.value_label:
        figure.text(12 / width, 1 - 31 / height, chart.value_label, ha='left', va='top', color=MUTED, fontsize=8)
        top = 50
    if len(chart.series) > 1:
        from matplotlib.lines import Line2D
        line = chart.kind == 'linhas'
        handles = [Line2D([], [], color=SERIES[i], linewidth=2 if line else 0, marker=None if line else 's', markersize=7, label=name)
                   for i, (name, _) in enumerate(chart.series)]
        figure.legend(handles=handles, loc='upper left', bbox_to_anchor=(6 / width, 1 - (top - 6) / height), ncol=len(handles),
                      frameon=False, fontsize=8, labelcolor=INK_SOFT, handlelength=1.3, columnspacing=1.4, handletextpad=0.5)
        top += 20
    tight = axes.get_tightbbox(renderer)
    inner = axes.get_window_extent(renderer)
    left = max(left, inner.x0 - tight.x0) + 12
    bottom = max(bottom, inner.y0 - tight.y0) + 10
    if chart.shown < chart.total:
        noun = 'pontos' if chart.kind in ('dispersao', 'histograma') else 'itens'
        figure.text(1 - 12 / width, 6 / height, f'Exibidos {format_number(chart.shown)} de {format_number(chart.total)} {noun}',
                    ha='right', va='bottom', color=MUTED, fontsize=7.5)
        bottom += 12
    axes.set_position([left / width, bottom / height, (width - left - right) / width, (height - top - bottom) / height])


def _limits(chart):
    values = [value for _, items in chart.series for value in items if value is not None]
    low, high = min(0, *values), max(0, *values)
    return low, high if high > low else low + 1


def _bar(axes, start, end, center, thickness, horizontal, color):
    """One bar with a square base and a rounded data end.

    Measured in pixels at 100 dpi and stored in inches, so the shape follows
    the resolution chosen when the image is saved.
    """
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path

    transform = axes.transData.transform
    if horizontal:
        (x0, middle), (x1, _) = transform((start, center)), transform((end, center))
    else:
        (middle, x0), (_, x1) = transform((center, start)), transform((center, end))
    half, length = thickness / 2, abs(x1 - x0)
    if length < 0.5:
        return
    sign = 1 if x1 > x0 else -1
    r = min(RADIUS, half, length)
    a, b, c = middle - half, middle + half, 0.4477
    points = [(x0, a), (x1 - sign * r, a), (x1 - sign * r * c, a), (x1, a + r * c), (x1, a + r), (x1, b - r),
              (x1, b - r * c), (x1 - sign * r * c, b), (x1 - sign * r, b), (x0, b), (x0, a)]
    codes = [Path.MOVETO, Path.LINETO, Path.CURVE4, Path.CURVE4, Path.CURVE4, Path.LINETO, Path.CURVE4, Path.CURVE4, Path.CURVE4,
             Path.LINETO, Path.CLOSEPOLY]
    points = [((x, y) if horizontal else (y, x)) for x, y in points]
    patch = PathPatch(Path([(x / 100, y / 100) for x, y in points], codes), facecolor=color, linewidth=0,
                      transform=axes.figure.dpi_scale_trans)
    patch.set_clip_on(False)
    axes.add_patch(patch)


def _place_bars(figure, axes, chart, horizontal):
    """Draw bars once the final axes size is known, and return their tips."""
    box = axes.get_window_extent()
    slot = (box.height if horizontal else box.width) / len(chart.categories)
    count = len(chart.series)
    thickness = min(BAR, max(2.0, (slot * 0.72 - GAP * (count - 1)) / count))
    tips = []
    for series, (_, values) in enumerate(chart.series):
        offset = (series - (count - 1) / 2) * (thickness + GAP) / slot
        for index, value in enumerate(values):
            if value is None:
                continue
            center = index + offset
            _bar(axes, 0, value, center, thickness, horizontal, SERIES[series])
            tips.append((center, value))
    return tips


def _bars(figure, axes, canvas, chart):
    low, high = _limits(chart)
    axes.set_yticks(range(len(chart.categories)), chart.categories)
    axes.set_ylim(len(chart.categories) - 0.5, -0.5)
    axes.set_xlim(low, high)
    for label in axes.get_yticklabels():
        label.set_color(INK_SOFT)
    labelled = len(chart.series) == 1  # Every value is written at its bar, so the axis is not needed.
    if labelled:
        axes.xaxis.set_visible(False)
        axes.grid(False)
    _frame(figure, axes, canvas, chart, right=62 if labelled else 16)
    for center, value in _place_bars(figure, axes, chart, True):
        if labelled:
            axes.annotate(format_number(value), (value, center), xytext=(5 if value >= 0 else -5, 0), textcoords='offset points',
                          ha='left' if value >= 0 else 'right', va='center', color=INK, fontsize=8, annotation_clip=False)


def _columns(figure, axes, canvas, chart):
    low, high = _limits(chart)
    axes.set_xticks(range(len(chart.categories)), chart.categories)
    axes.set_xlim(-0.5, len(chart.categories) - 0.5)
    axes.set_ylim(low, high * 1.08 if high > 0 else high)
    _thin_labels(axes, canvas)
    _frame(figure, axes, canvas, chart)
    tips = _place_bars(figure, axes, chart, False)
    if len(chart.series) == 1 and len(tips) <= 8:
        for center, value in tips:
            axes.annotate(format_number(value), (center, value), xytext=(0, 3 if value >= 0 else -3), textcoords='offset points',
                          ha='center', va='bottom' if value >= 0 else 'top', color=INK, fontsize=8, annotation_clip=False)


def _thin_labels(axes, canvas):
    """Skip names so that the remaining ones never touch."""
    renderer, labels = canvas.get_renderer(), axes.get_xticklabels()
    slot = axes.get_window_extent(renderer).width / max(1, len(labels))
    widest = max((label.get_window_extent(renderer).width for label in labels), default=0)
    step = max(1, math.ceil((widest + 8) / slot))
    for index, label in enumerate(labels):
        label.set_color(INK_SOFT)
        label.set_visible(index % step == 0)


def _lines(figure, axes, canvas, chart):
    count = len(chart.categories)
    values = [value for _, items in chart.series for value in items if value is not None]
    low, high = min(values), max(values)
    margin = (high - low) * 0.12 or abs(high) * 0.1 or 1
    # A line shows change, so it may start above zero; near zero it includes it.
    bottom = 0 if low >= 0 and low < high * 0.45 else low - margin
    axes.set_ylim(bottom, high + margin)
    axes.set_xlim(-0.3, count - 1 + 0.3 if count > 1 else 0.5)
    axes.set_xticks(range(count), chart.categories)
    _thin_labels(axes, canvas)
    ends = []
    for index, (name, items) in enumerate(chart.series):
        y = [float('nan') if value is None else value for value in items]
        axes.plot(range(count), y, color=SERIES[index], linewidth=2, solid_capstyle='round', solid_joinstyle='round', zorder=3)
        last = max((i for i, value in enumerate(items) if value is not None), default=0)
        axes.plot([last], [items[last]], marker='o', markersize=8, markerfacecolor=SERIES[index], markeredgecolor=SURFACE,
                  markeredgewidth=2, zorder=4, clip_on=False)
        ends.append((items[last], last))
    _frame(figure, axes, canvas, chart, right=58)
    scale = axes.get_window_extent().height / (high + margin - bottom)
    placed = []
    for value, last in sorted(ends, reverse=True):
        if all(abs(value - other) * scale >= 13 for other in placed):  # Overlapping labels are left to the table.
            axes.annotate(format_number(value), (last, value), xytext=(8, 0), textcoords='offset points', ha='left', va='center',
                          color=INK, fontsize=8, annotation_clip=False)
            placed.append(value)


def _pad(low, high):
    margin = (high - low) * 0.05 or abs(high) * 0.05 or 1
    return low - margin, high + margin


def _scatter(figure, axes, canvas, chart):
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    pairs = [(x, y) for x, y in zip(chart.categories, chart.series[0][1]) if x is not None and y is not None]
    if not pairs:
        raise ChartError('Nenhuma linha tem as duas medidas preenchidas.')
    xs, ys = zip(*pairs)
    crowded = len(pairs) > 400
    axes.scatter(xs, ys, s=16 if crowded else 40, color=SERIES[0], alpha=0.35 if crowded else 0.85, edgecolors=SURFACE,
                 linewidths=0.3 if crowded else 1.2, zorder=3)
    axes.set_xlim(*_pad(min(xs), max(xs)))
    axes.set_ylim(*_pad(min(ys), max(ys)))
    axes.xaxis.set_major_locator(MaxNLocator(nbins=6))
    axes.xaxis.set_major_formatter(FuncFormatter(format_number))
    axes.set_xlabel(chart.x_label, color=MUTED, fontsize=8)
    _frame(figure, axes, canvas, chart, right=16)


def _histogram(figure, axes, canvas, chart):
    import numpy as np
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    values = np.array([value for value in chart.categories if value is not None], dtype='float64')
    edges = np.histogram_bin_edges(values, bins='auto')
    if len(edges) > 41:
        edges = np.linspace(values.min(), values.max(), 41)
    counts, edges = np.histogram(values, bins=edges)
    axes.set_xlim(edges[0], edges[-1] if edges[-1] > edges[0] else edges[0] + 1)
    axes.set_ylim(0, max(1, counts.max()) * 1.08)
    axes.xaxis.set_major_locator(MaxNLocator(nbins=6))
    axes.xaxis.set_major_formatter(FuncFormatter(format_number))
    axes.set_xlabel(chart.x_label, color=MUTED, fontsize=8)
    _frame(figure, axes, canvas, chart, right=20)
    for count, start, end in zip(counts, edges, edges[1:]):
        if count:
            width = abs(axes.transData.transform((end, 0))[0] - axes.transData.transform((start, 0))[0])
            _bar(axes, 0, count, (start + end) / 2, max(1.0, width - GAP), False, SERIES[0])
