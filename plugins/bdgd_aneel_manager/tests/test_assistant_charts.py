import struct
import unittest

from bdgd_aneel_manager.assistant.charts import ChartError, chart_data, format_number, render
from bdgd_aneel_manager.assistant.local_base import QueryResult
from bdgd_aneel_manager.assistant.workspace import StoredResult


def stored(columns, rows):
    return StoredResult('R1', 'Teste', QueryResult('SELECT 1', columns, rows, False, 0.0))


def request(kind, x, values, **extra):
    return {'tipo': kind, 'eixo_x': x, 'valores': values, 'titulo': 'Título', **extra}


MONTHLY = stored(['mes', 'residencial', 'comercial', 'classe'],
                 [[f'2024-{month:02d}', 1000.0 + 10 * month, 600.0 - month if month != 5 else None, 'RE1'] for month in range(1, 13)])


class ChartDataTests(unittest.TestCase):
    def test_columns_become_series_and_gaps_are_kept(self):
        chart = chart_data(MONTHLY, request('linhas', 'MES', ['residencial', 'comercial']))
        self.assertEqual((chart.x_label, [name for name, _ in chart.series]), ('mes', ['residencial', 'comercial']))
        self.assertEqual((chart.series[1][1][4], chart.shown, chart.total), (None, 12, 12))

    def test_requests_that_would_mislead_are_refused_with_the_reason(self):
        big = stored(['x', 'consumo', 'unidades'], [[1, 5_000_000.0, 3], [2, 6_000_000.0, 4]])
        for data, asked, reason in (
            (stored(['x', 'y'], []), request('linhas', 'x', ['y']), 'vazio'),
            (MONTHLY, request('linhas', 'mes', ['inexistente']), 'não tem a coluna'),
            (MONTHLY, request('linhas', 'mes', ['classe']), 'não é numérica'),
            (MONTHLY, request('linhas', 'mes', []), 'ao menos uma coluna'),
            (MONTHLY, request('histograma', 'classe', []), 'não é numérica'),
            (big, request('barras', 'x', ['consumo', 'unidades']), 'escalas muito diferentes'),
        ):
            with self.subTest(reason), self.assertRaisesRegex(ChartError, reason):
                chart_data(data, asked)

    def test_long_results_say_how_much_is_drawn(self):
        chart = chart_data(stored(['nome', 'n'], [[f'Município {i}', i + 1] for i in range(500)]), request('barras_horizontais', 'nome', ['n']))
        self.assertLess(chart.shown, chart.total)
        self.assertEqual(chart.total, 500)

    def test_numbers_are_written_as_in_brazil(self):
        self.assertEqual([format_number(value) for value in (1234, 12_500, 3_200_000, 1.1e9, 0.25, None)],
                         ['1.234', '12,5 mil', '3,2 mi', '1,1 bi', '0,25', ''])


class RenderTests(unittest.TestCase):
    def test_every_kind_is_drawn_at_the_requested_width(self):
        pairs = stored(['a', 'b'], [[float(i), float(i * i % 17)] for i in range(60)])
        for kind, data, x, values in (
            ('linhas', MONTHLY, 'mes', ['residencial', 'comercial']), ('barras', MONTHLY, 'mes', ['residencial']),
            ('barras_horizontais', MONTHLY, 'mes', ['residencial', 'comercial']), ('dispersao', pairs, 'a', ['b']),
            ('histograma', pairs, 'b', []),
        ):
            with self.subTest(kind):
                image = render(chart_data(data, request(kind, x, values)), width=360, scale=2)
                self.assertEqual(image[:8], b'\x89PNG\r\n\x1a\n')
                width, height = struct.unpack('>II', image[16:24])
                self.assertAlmostEqual(width, 720, delta=2)
                self.assertGreater(height, 300)


if __name__ == '__main__':
    unittest.main()
