"""Chooses a base map whose service is answering, away from the interface thread.

While a service is down, QGIS asks for each tile several times, whenever it
draws the map: the map and the picture sent to the AI wait for nothing.  So a
base map is only added after one of its tiles arrives.
"""
from __future__ import annotations

import re
import time

from qgis.core import QgsBlockingNetworkRequest
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtGui import QImage
from qgis.PyQt.QtNetwork import QNetworkRequest

from .map_vocabulary import BASEMAPS, CARTO_BASEMAPS

SECONDS = 6
REMEMBER = 600  # Seconds during which a service that answered is not asked again.
ABSENT = ('O mapa ficou sem o fundo pedido: o serviço não respondeu ou não há internet. As camadas não dependem dele. Avise o usuário e, '
          'se ele quiser, tente de novo mais tarde.')
_answered = {}


def answering(choice, key=''):
    """``((name, background, names, closest zoom, credit), note)``; the first is None when no service answers."""
    options = [CARTO_BASEMAPS[choice]] if key and choice in CARTO_BASEMAPS else []
    for option in (*options, BASEMAPS[choice]):
        name, background, names, zoom, credit = option
        background, names = background.replace('{key}', key), names.replace('{key}', key)
        if _tile_arrives(background):
            return (name, background, names, zoom, credit), 'O CARTO não respondeu: usei o fundo sem cadastro.' if options and option not in options else ''
    return None, ABSENT


def _tile_arrives(address):
    """Ask for the tile with the whole world, with the network settings of QGIS."""
    if time.monotonic() - _answered.get(address, -REMEMBER) < REMEMBER:
        return True
    request = QNetworkRequest(QUrl(re.sub(r'\{[xyz]\}', '0', address)))
    if hasattr(request, 'setTransferTimeout'):  # Qt 5.15 or later.
        request.setTransferTimeout(int(SECONDS * 1000))
    query, codes = QgsBlockingNetworkRequest(), getattr(QgsBlockingNetworkRequest, 'ErrorCode', QgsBlockingNetworkRequest)
    if query.get(request, True) != codes.NoError or QImage.fromData(query.reply().content()).isNull():
        return False
    _answered[address] = time.monotonic()
    return True
