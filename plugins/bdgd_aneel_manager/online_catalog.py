"""Official list of BDGD publications, read from ANEEL's public ArcGIS account."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from urllib.parse import urlencode

from qgis.PyQt.QtCore import QByteArray, QObject, QUrl, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest
from qgis.core import QgsNetworkAccessManager

from .catalog import online_rows

SEARCH_URL = "https://www.arcgis.com/sharing/rest/search"
# Only ANEEL's own account: anyone can publish an item with the same tags.
QUERY = 'owner:aneel_aneel AND type:"File Geodatabase" AND tags:"SIG-R"'
PAGE_SIZE, MAX_PAGES = 100, 60
MAX_AGE_SECONDS = 12 * 3600


class OnlineCatalog(QObject):
    """Reads the list page by page without blocking QGIS and keeps a local copy."""

    loaded = pyqtSignal(list)
    failed = pyqtSignal()

    def __init__(self, cache: str | Path, parent=None, address: str = ""):
        super().__init__(parent)
        self.cache, self.address = Path(cache), address or SEARCH_URL
        self._reply, self._rows, self._pages = None, [], 0

    @property
    def running(self) -> bool:
        return self._reply is not None

    def cached(self) -> tuple[list[dict], float | None]:
        """Last list received and its age in seconds; ``([], None)`` without one."""
        try:
            rows = json.loads(self.cache.read_text(encoding="utf-8"))["publicacoes"]
            return rows, max(0.0, time.time() - self.cache.stat().st_mtime)
        except (OSError, ValueError, KeyError, TypeError):
            return [], None

    def refresh(self):
        if self._reply is None:
            self._rows, self._pages = [], 0
            self._request(1)

    def cancel(self):
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()
            reply.deleteLater()

    def _request(self, start: int):
        query = urlencode({"q": QUERY, "num": PAGE_SIZE, "start": start, "f": "json"})
        request = QNetworkRequest(QUrl.fromEncoded(QByteArray(f"{self.address}?{query}".encode("ascii"))))
        self._reply = QgsNetworkAccessManager.instance().get(request)
        self._reply.finished.connect(self._finished)

    def _finished(self):
        reply, self._reply = self._reply, None
        if reply is None:  # Cancelled.
            return
        reply.deleteLater()
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                raise ValueError("network")
            page = json.loads(bytes(reply.readAll()).decode("utf-8"))
            self._rows += online_rows(page["results"])
            following = int(page["nextStart"])
        except (ValueError, KeyError, TypeError):
            self.failed.emit()
            return
        self._pages += 1
        if following > 0 and self._pages < MAX_PAGES:
            self._request(following)
        elif self._rows:
            self._save()
            self.loaded.emit(self._rows)
        else:
            self.failed.emit()

    def _save(self):
        try:
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.cache.with_suffix(".tmp")
            temporary.write_text(json.dumps({"publicacoes": self._rows}, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, self.cache)
        except OSError:
            pass  # The list still works; it is only read again next time.
