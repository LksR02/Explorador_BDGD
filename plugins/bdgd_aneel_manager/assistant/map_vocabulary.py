"""Words the assistant uses to describe maps, shared by the tool definitions and the drawing code.

No QGIS imports: the MCP bridge, which runs outside QGIS, reads them too.
"""
from __future__ import annotations

from .map_icons import SHAPES

COLORS = {
    'preto': '#111827', 'branco': '#ffffff', 'cinza': '#6b7280', 'cinza_claro': '#d1d5db', 'cinza_escuro': '#374151',
    'vermelho': '#d62828', 'laranja': '#ee7b1a', 'amarelo': '#f2b705', 'verde': '#2a9d4a', 'verde_escuro': '#14532d',
    'azul': '#0b62e0', 'azul_claro': '#7cb8f2', 'azul_escuro': '#0d2f5c', 'turquesa': '#0f8f8c', 'roxo': '#7b2cbf',
    'rosa': '#d6336c', 'marrom': '#7f5539',
}
# Light to dark, or one hue to another; well-known ColorBrewer and Matplotlib ramps.
RAMPS = {
    'azul': 'deebf7 9ecae1 4292c6 2171b5 08306b', 'verde': 'e5f5e0 a1d99b 41ab5d 238b45 00441b',
    'vermelho': 'fee0d2 fc9272 ef3b2c cb181d 67000d', 'laranja': 'fee6ce fdae6b f16913 d94801 7f2704',
    'roxo': 'efedf5 bcbddc 807dba 6a51a3 3f007d', 'cinza': 'e5e7eb b6bcc6 7c8594 4b5563 111827',
    'amarelo_vermelho': 'ffeda0 feb24c fc4e2a bd0026 800026', 'amarelo_azul': 'edf8b1 7fcdbb 1d91c0 225ea8 081d58',
    'viridis': 'fde725 6ece58 1f9e89 31688e 440154', 'magma': 'fecf92 f1605d 9e2f7f 440f76 120d32',
    'azul_vermelho': '2166ac 92c5de f2f2f2 f4a582 b2182b', 'verde_vermelho': '1a9850 a6d96a fff3b0 fdae61 d73027',
    'marrom_turquesa': '8c510a dfc27d f5f5f5 80cdc1 01665e',
}
ICONS = tuple(SHAPES)
FORMS = {'circulo': 'circle', 'quadrado': 'square', 'losango': 'diamond', 'triangulo': 'equilateral_triangle', 'estrela': 'star',
         'pentagono': 'pentagon', 'hexagono': 'hexagon', 'cruz': 'cross_fill', 'x': 'cross2', 'seta': 'filled_arrowhead'}
DASHES = ('continuo', 'tracejado', 'pontilhado', 'traco_ponto')
FILLS = ('solido', 'hachura', 'hachura_cruzada', 'pontilhado', 'vazio')
RENDERERS = ('unico', 'categorias', 'classes', 'regras', 'calor', 'agrupado')
METHODS = ('quantis', 'naturais', 'intervalos_iguais')
POSITIONS = ('ao_redor', 'direita', 'esquerda', 'acima', 'abaixo', 'centro', 'ao_longo_da_linha')

OSM, CARTO, ESRI = '© OpenStreetMap', '© OpenStreetMap, © CARTO', '© Esri, TomTom, Garmin e colaboradores'
ESRI_URL = 'https://services.arcgisonline.com/ArcGIS/rest/services/{}/MapServer/tile/{{z}}/{{y}}/{{x}}'
CARTO_URL = 'https://basemaps.cartocdn.com/{}/{{z}}/{{x}}/{{y}}.png?key={{key}}'
CARTO_KEY_PAGE = 'https://carto.com/basemaps/apikey'  # Free for non-commercial use; without a key the tiles carry a warning.
BASEMAPS = {  # Name, address of the background, address of the names drawn over areas and lines, closest zoom level and credit.
    'claro': ('claro', ESRI_URL.format('Canvas/World_Light_Gray_Base'), ESRI_URL.format('Canvas/World_Light_Gray_Reference'), 16, ESRI),
    'claro_sem_nomes': ('claro, sem nomes', ESRI_URL.format('Canvas/World_Light_Gray_Base'), '', 16, ESRI),
    'escuro': ('escuro', ESRI_URL.format('Canvas/World_Dark_Gray_Base'), ESRI_URL.format('Canvas/World_Dark_Gray_Reference'), 16, ESRI),
    'ruas': ('OpenStreetMap', 'https://tile.openstreetmap.org/{z}/{x}/{y}.png', '', 19, OSM),
    'satelite': ('imagem de satélite', ESRI_URL.format('World_Imagery'), '', 19, ESRI),
    'relevo': ('relevo e topografia', ESRI_URL.format('World_Topo_Map'), '', 19, ESRI),
}
CARTO_BASEMAPS = {  # Used instead of the ones above when the user saved a CARTO key.
    'claro': ('CARTO claro', CARTO_URL.format('light_nolabels'), CARTO_URL.format('light_only_labels'), 20, CARTO),
    'claro_sem_nomes': ('CARTO claro, sem nomes', CARTO_URL.format('light_nolabels'), '', 20, CARTO),
    'escuro': ('CARTO escuro', CARTO_URL.format('dark_nolabels'), CARTO_URL.format('dark_only_labels'), 20, CARTO),
}
