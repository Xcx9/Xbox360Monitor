"""Small local cover cache. The only lookup key sent to x360db is a public title ID."""

import re
import time
from collections import deque

from PySide6.QtCore import QIODevice, QObject, QSaveFile, Qt, QUrl, Signal
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from XboxTemp import TITLES

MAX_BYTES = 2 * 1024 * 1024


class Covers(QObject):
    ready = Signal(str)

    def __init__(self, root, parent=None, online=True):
        super().__init__(parent)
        self.root = root / "covers"
        self.online = online and not (self.root / "offline").exists()
        self.network = QNetworkAccessManager(self)
        self.pending = {}
        self.queue = deque()
        self.retry = {}
        self.cache = {}

    def allow_downloads(self, enabled):
        self.online = enabled
        self.root.mkdir(parents=True, exist_ok=True)
        flag = self.root / "offline"
        if enabled:
            flag.unlink(missing_ok=True)
        else:
            flag.touch()
            self.queue.clear()
            for reply in list(self.pending.values()):
                reply.abort()

    def prefetch(self, keys):
        if self.online:
            self.queue = deque(keys)
            self.pump()

    def pump(self):
        while self.queue and self.online and len(self.pending) < 3:
            self.get(self.queue.popleft())

    def get(self, key, fetch=True):
        if not re.fullmatch("[0-9A-F]{8}", key):
            return None
        if key in self.cache:
            return self.cache[key]
        for ext in (".png", ".jpg"):
            path = self.root / (key + ext)
            if path.is_file():
                reader = QImageReader(str(path))
                size = reader.size()
                if not size.isEmpty() and max(size.width(), size.height()) <= 4096:
                    reader.setScaledSize(
                        size.scaled(360, 480, Qt.AspectRatioMode.KeepAspectRatio)
                    )
                    img = reader.read()
                    if not img.isNull():
                        if len(self.cache) >= 64:
                            self.cache.pop(next(iter(self.cache)))
                        self.cache[key] = QPixmap.fromImage(img)
                        return self.cache[key]
        if (
            self.online
            and fetch
            and key in TITLES
            and key not in self.pending
            and self.retry.get(key, 0) <= time.monotonic()
            and len(self.pending) < 3
        ):
            url = f"https://raw.githubusercontent.com/xenia-manager/x360db/main/titles/{key}/artwork/boxart.jpg"
            req = QNetworkRequest(QUrl(url))
            req.setTransferTimeout(12000)
            req.setAttribute(
                QNetworkRequest.Attribute.RedirectPolicyAttribute,
                QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy,
            )
            reply = self.network.get(req)
            self.pending[key] = reply
            reply.downloadProgress.connect(
                lambda n, total: reply.abort() if max(n, total) > MAX_BYTES else None
            )
            reply.finished.connect(lambda: self.finish(key, reply))
        return None

    def finish(self, key, reply):
        self.pending.pop(key, None)
        self.retry[key] = time.monotonic() + 1800
        self.pump()
        reply.deleteLater()
        if reply.error() != QNetworkReply.NetworkError.NoError or not self.online:
            return
        data = bytes(reply.readAll())
        if len(data) > MAX_BYTES or not data.startswith(b"\xff\xd8"):
            return
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            out = QSaveFile(str(self.root / (key + ".jpg")))
            if (
                out.open(QIODevice.OpenModeFlag.WriteOnly)
                and out.write(data) == len(data)
                and out.commit()
                and self.get(key, False)
            ):
                self.ready.emit(key)
        except OSError:
            return
