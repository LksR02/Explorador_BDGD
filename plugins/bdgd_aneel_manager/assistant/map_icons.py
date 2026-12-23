"""Pictograms for map symbols, drawn for this plugin on a 24 x 24 grid.

They are embedded in the symbol itself (``base64:``), so a saved project keeps
them on computers without the plugin.  ``param(fill)`` is the colour QGIS gives
to the symbol layer.
"""
from __future__ import annotations

import base64
from functools import lru_cache

F = 'fill="param(fill) #ffffff"'
S = 'fill="none" stroke="param(fill) #ffffff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"'

SHAPES = {
    'raio': f'<path {F} d="M13.5 1.5 4 13.8h6.4L9 22.5 19.8 9.4h-6.9z"/>',
    'subestacao': f'<g {S}><circle cx="12" cy="8.4" r="5"/><circle cx="12" cy="15.6" r="5"/><path d="M12 1v2M12 21v2"/></g>',
    'transformador': f'<g {S}><path d="M3 7h3M3 17h3M18 7h3M18 17h3"/><path d="M6 5v14M10 5v14M14 5v14M18 5v14"/></g>',
    'torre': f'<g {S}><path d="M8 22 11 2h2l3 20M4.5 7h15M3 12h18M9.3 13l5.4 8M14.7 13l-5.4 8"/></g>',
    'poste': f'<g {S}><path d="M12 2v20M5 6h14M7 10h10M5 4v2M19 4v2"/></g>',
    'sol': f'<circle {F} cx="12" cy="12" r="4.6"/><g {S}><path d="M12 1.8v2.6M12 19.6v2.6M1.8 12h2.6M19.6 12h2.6M4.8 4.8l1.8 1.8'
           'M17.4 17.4l1.8 1.8M19.2 4.8l-1.8 1.8M6.6 17.4l-1.8 1.8"/></g>',
    'agua': f'<path {F} d="M12 1.6C8 7.4 5.2 11 5.2 15a6.8 6.8 0 0 0 13.6 0C18.8 11 16 7.4 12 1.6z"/>',
    'vento': f'<circle {F} cx="12" cy="9" r="1.9"/><path {F} d="M11.2 11h1.6l1.1 11h-3.8zM13 7.6C13.400 4.600 12.800 2.400 11.200 1.200'
             ' 10.600 3.600 10.800 5.800 12 7.400zM10.600 9.900C7.800 11 6.200 12.600 5.900 14.600 8.300 14.100 10.100 12.800 11.100 11'
             'zM13.800 9.300C16.300 10.900 18.500 11.300 20.400 10.500 18.900 8.700 16.900 7.800 14 8z"/>',
    'folha': f'<path {F} d="M20.500 3C10.500 3 4 7.200 4 14c0 1.700.5 3.200 1.400 4.300L3 21l1.500 1.400 2.500-2.600c1.200.8 2.700 1.200 4.400 1.200'
             'C18.500 21 21.500 13.500 20.500 3z"/>',
    'chama': f'<path {F} d="M13 1.500c.6 4-5.900 6.700-5.900 13a5.900 7.200 0 0 0 11.800 0c0-2.600-1.200-4.600-2.500-6-.2 1.600-.9 2.600-1.900 3'
             'C15 7.600 14.900 4.200 13 1.500z"/>',
    'industria': f'<path {F} d="M2.500 21.500V11.500l5.500 3.600v-3.600l5.500 3.600V3.500h4l1.200 9.800h2.800v8.200z"/>',
    'mineracao': f'<g {S}><path d="M4 21 15.500 9.500"/><path d="M6.500 5.200c5.200-2.400 11.800.6 13.200 12.300"/></g>',
    'agro': f'<g {S}><path d="M12 22V10"/></g><path {F} d="M12 11C12 6.500 8.500 3.500 3 3.500 3 8.500 6.500 11.500 12 11zM12 14c0-3.800 3-6.300 9-6.300'
            ' 0 4.700-3.500 7.300-9 6.300z"/>',
    'comercio': f'<path {F} d="M3 3h18l1.500 6.500a3 3 0 0 1-4.200 2.400 3.400 3.400 0 0 1-4.200 0 3.400 3.400 0 0 1-4.200 0 3.400 3.400 0 0 1-4.200 0'
                ' 3 3 0 0 1-4.200-2.400zM4 14h2v5.500h12V14h2v8H4z"/>',
    'casa': f'<path {F} d="M12 2.200 1.800 11.500H5V21.500h5.200V15h3.600v6.500H19V11.500h3.200z"/>',
    'predio': f'<path {F} fill-rule="evenodd" d="M5 2h14v20h-5v-4h-4v4H5zM8 5v2.500h2.500V5zM13.500 5v2.500H16V5zM8 9.500V12h2.500V9.500zM13.500 9.500V12H16'
              'V9.500zM8 14v2.500h2.500V14zM13.500 14v2.500H16V14z"/>',
    'medidor': f'<g {S}><circle cx="12" cy="12" r="9.300"/><path d="M12 13.500 16 8.500M7 15.500h10"/></g>',
    'tomada': f'<g {S}><path d="M8.500 2v5M15.500 2v5M12 17v5"/></g><path {F} d="M5 7h14v3.500a7 7 0 0 1-14 0z"/>',
    'chave': f'<g {S}><path d="M2 16h5M17 16h5M7 16 16.500 7"/></g><circle {F} cx="7" cy="16" r="2.100"/><circle {F} cx="17" cy="16" r="2.100"/>',
    'alerta': f'<path {F} fill-rule="evenodd" d="M12 1.800 23.200 21.500H.8zM10.800 8.500v6.700h2.400V8.500zM10.800 16.700v2.400h2.400v-2.400z"/>',
}


@lru_cache(maxsize=None)
def embedded(name):
    """Value QGIS accepts as the path of an SVG symbol."""
    document = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24">{SHAPES[name]}</svg>'
    return 'base64:' + base64.b64encode(document.encode('utf-8')).decode('ascii')
