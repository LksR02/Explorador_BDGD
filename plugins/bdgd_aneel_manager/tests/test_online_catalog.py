import unittest
from urllib.parse import parse_qs, urlsplit

from bdgd_aneel_manager.catalog import newest_items, online_rows
from bdgd_aneel_manager.online_catalog import OnlineCatalog
from bdgd_aneel_manager.tests.fake_ai import FakeService
from bdgd_aneel_manager.tests.qgis_case import QgisCase


def publication(number, name='TESTE_RJ', date='2024-12-31', modified=1788244355000, **changes):
    """One ArcGIS search result with the fields used by ANEEL."""
    return {'id': f'{number:032x}', 'type': 'File Geodatabase', 'title': f'{name}_382_{date}_V11_20250801-1200',
            'tags': ['BDGD', 'SIG-R', 'Distribuicao', name, date], 'modified': modified, **changes}


class OnlineRowsTests(unittest.TestCase):
    def test_official_results_become_catalog_items(self):
        rows = online_rows([
            publication(1), publication(2, modified=1788244356000), publication(3, date='2023-12-31'),
            publication(4, type='Web Map'), publication(5, id='../../outro'), publication(6, tags=None),
        ])
        items = newest_items(rows)
        self.assertEqual([(item.friendly_name, item.item_id[-1]) for item in items], [('TESTE_RJ_2024', '2'), ('TESTE_RJ_2023', '3')])
        self.assertEqual(items[-1].modified_raw, 'Tue, 01 Sep 2026 06:32:35 GMT')
        self.assertNotIn('../../outro', str(rows))


class OnlineCatalogTests(QgisCase):
    def catalog(self, *script):
        service = FakeService(script)
        self.addCleanup(service.close)
        catalog = OnlineCatalog(self.folder / 'lista.json', address=service.url + '/search')
        self.received, self.failures = [], []
        catalog.loaded.connect(self.received.append)
        catalog.failed.connect(lambda: self.failures.append(1))
        return catalog, service

    def test_every_page_is_read_from_the_official_account_and_kept(self):
        catalog, service = self.catalog({'results': [publication(1)], 'nextStart': 101},
                                        {'results': [publication(2, date='2023-12-31')], 'nextStart': -1})
        self.assertEqual(catalog.cached(), ([], None))
        catalog.refresh()
        catalog.refresh()  # Already running: nothing is asked twice.
        self.wait(lambda: self.received)
        queries = [parse_qs(urlsplit(request['path']).query) for request in service.requests]
        self.assertEqual([query['start'] for query in queries], [['1'], ['101']])
        self.assertIn('owner:aneel_aneel', queries[0]['q'][0])
        rows, age = catalog.cached()
        self.assertEqual(rows, self.received[0])
        self.assertLess(age, 60)
        self.assertEqual([item.year for item in newest_items(rows)], [2024, 2023])

    def test_failures_keep_the_previous_list(self):
        catalog, _ = self.catalog({'results': [publication(1)], 'nextStart': -1}, (500, {}),
                                  {'error': {'code': 400}}, {'results': [], 'nextStart': -1})
        catalog.refresh()
        self.wait(lambda: self.received)
        for expected in (1, 2, 3):
            catalog.refresh()
            self.wait(lambda: len(self.failures) == expected)
        self.assertEqual((len(self.received), len(catalog.cached()[0])), (1, 1))

    def test_cancelled_reading_tells_nobody(self):
        catalog, service = self.catalog(['WAIT'])
        catalog.refresh()
        self.wait(lambda: service.requests)
        catalog.cancel()
        self.settle()
        self.assertEqual((self.received, self.failures, catalog.running), ([], [], False))


if __name__ == '__main__':
    unittest.main()
