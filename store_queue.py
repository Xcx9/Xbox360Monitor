"""One background job at a time. Only completed XMStore transfers enter the outbox."""

import ftplib
import json
import re
import sqlite3
import time
from http.client import HTTPException
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from store_art import PACKAGE, check_covers, deliver, prepare, save
from Xbox360 import FTP_ERRORS, load_settings


class CoverCheck(QThread):
    checked = Signal(str, str)

    def __init__(self, root, settings, titles):
        super().__init__()
        self.root, self.settings, self.titles = root, settings, titles
        self.message = ""

    def run(self):
        try:
            for title, state in check_covers(
                self.root, self.settings, self.titles, self.isInterruptionRequested
            ):
                self.checked.emit(title, state)
            self.message = (
                "Проверка остановлена"
                if self.isInterruptionRequested()
                else "Сверка завершена"
            )
        except ftplib.error_perm:
            self.message = "Проверь доступ к FTP Aurora"
        except FTP_ERRORS + (sqlite3.Error,):
            self.message = "Не удалось завершить сверку. Проверь FTP и открой Aurora."


class ArtJob(QThread):
    def __init__(self, root, key, online, settings=None, digest=None):
        super().__init__()
        self.root, self.key, self.online = root, key, online
        self.settings, self.digest = settings, digest
        self.message = "Ошибка обложки"
        self.done = False
        self.auth_failed = False

    def run(self):
        try:
            if self.settings:
                self.message, self.done = deliver(
                    self.root, self.settings, self.key, self.digest
                )
            else:
                self.message = prepare(self.root / "covers", self.key, self.online)
        except ftplib.error_perm as exc:
            self.auth_failed = str(exc).startswith("530")
            self.message = (
                "Проверь логин FTP" if self.auth_failed else "Проверь FTP Aurora"
            )
        except FTP_ERRORS + (
            sqlite3.Error,
            HTTPException,
            TypeError,
            RecursionError,
        ) as exc:
            if self.settings:
                self.message = (
                    str(exc) if isinstance(exc, ValueError) else "Жду FTP Aurora"
                )
            else:
                self.message = "Ошибка обложки"


class ArtQueue(QObject):
    changed = Signal()
    received = Signal(str, str)

    def __init__(self, root, ip, library):
        super().__init__(library)
        self.root, self.ip = Path(root), ip
        self.covers, self.files = library.covers, library.files
        self.outbox = self.root / "cover-queue" / ip
        self.config = self.root / f"cover-ftp-{ip}.path"
        self.snapshot = self.root / f"cover-status-{ip}.json"
        self.results = {}
        self.check = None
        self.check_message = self.warning = ""
        self.pending = {}
        self.titles = []
        self.prepared = {}
        self.status = {}
        self.retry = {}
        self.job = self.failed = None
        self.closing = False
        self.received.connect(self.enqueue)

    def restore(self):
        if self.snapshot.is_file():
            try:
                data = json.loads(self.snapshot.read_text("utf-8"))
                if not isinstance(data, dict):
                    raise TypeError()
                for title, record in data.items():
                    if (
                        re.fullmatch("[0-9A-F]{8}", title)
                        and isinstance(record, list)
                        and len(record) == 2
                        and isinstance(record[0], int)
                        and 0 < record[0] < 2**33
                        and isinstance(record[1], str)
                    ):
                        self.results[title] = tuple(record)
            except (OSError, ValueError, TypeError, RecursionError):
                self.warning = "Не удалось прочитать историю обложек."
        for path in self.outbox.glob("*.sha256"):
            if PACKAGE.fullmatch(path.stem):
                digest = path.read_text("ascii")
                if re.fullmatch("[0-9a-f]{64}", digest):
                    self.pending[path.stem] = digest
        self.changed.emit()
        self.pump()

    def record(self, title, state):
        self.results[title] = (int(time.time()), state)
        self.changed.emit()

    def save_results(self):
        try:
            save(self.snapshot, json.dumps(self.results, ensure_ascii=False).encode())
            self.warning = ""
        except OSError:
            self.warning = "Результаты сверки сохранены только в памяти."

    def verify(self, titles):
        if self.check:
            self.check.requestInterruption()
            return
        try:
            settings = self.credentials()
        except (ValueError, OSError):
            settings = None
        if not settings or settings == self.failed:
            self.check_message = (
                "Проверь настройки в разделе «Магазин» → «FTP обложек…»."
            )
        elif self.files.worker or not self.files.isEnabled():
            self.check_message = "FTP занят. Повтори сверку после завершения операции."
        elif titles:
            self.check_message = "Сверяю файлы по FTP…"
            self.check = CoverCheck(self.root, settings, titles)
            self.files.worker = self.check
            self.files.controls()
            self.check.checked.connect(self.record)
            self.check.finished.connect(self.checked)
            self.check.start()
        self.changed.emit()

    def checked(self):
        self.check_message = self.check.message
        self.check.deleteLater()
        self.check = self.files.worker = None
        self.files.controls()
        self.save_results()
        self.changed.emit()

    def enqueue(self, key, digest):
        if not PACKAGE.fullmatch(key) or not re.fullmatch("[0-9a-f]{64}", digest):
            return
        self.pending[key] = digest
        self.status[key] = "Жду сканирования Aurora"
        self.retry[key] = time.monotonic() + 5
        try:
            save(self.outbox / (key + ".sha256"), digest.encode("ascii"))
        except OSError:
            self.status[key] = "Очередь только в памяти"
        self.changed.emit()
        self.pump()

    def credentials(self):
        if self.config.is_file():
            settings = load_settings(Path(self.config.read_text("utf-8")))
            if settings[0] == self.ip:
                return settings
            return None
        for settings in (self.files.settings, self.files.configured):
            if settings and settings[0] == self.ip:
                return settings

    def configure(self, path):
        if load_settings(path)[0] != self.ip:
            raise ValueError("IP в файле не совпадает с адресом Xbox.")
        save(self.config, str(path).encode("utf-8"))
        self.failed = None
        self.retry.clear()
        self.pump()

    def refresh(self, games, manual=False, extra=()):
        titles = list(dict.fromkeys([*(g.title_id for g in games), *extra]))
        if self.titles != titles:
            self.titles = titles
            self.changed.emit()
        if manual:
            self.retry.clear()
            self.failed = None
        self.pump()

    def pump(self):
        if self.job or self.closing:
            return
        now = time.monotonic()
        if self.files.isEnabled() and not self.files.worker:
            for key, digest in self.pending.items():
                if (
                    self.prepared.get(key[:8]) != "Готова"
                    or self.retry.get(key, 0) > now
                ):
                    continue
                try:
                    settings = self.credentials()
                except (ValueError, OSError):
                    settings = None
                if not settings or settings == self.failed:
                    for pending in self.pending:
                        self.status[pending] = (
                            "Проверь FTP" if settings else "Укажи файл FTP"
                        )
                    self.changed.emit()
                    break
                self.status[key] = "Проверяю Xbox…"
                self.job = ArtJob(self.root, key, False, settings, digest)
                self.files.worker = self.job
                self.files.controls()
                break
        if not self.job:
            for title in [*(key[:8] for key in self.pending), *self.titles]:
                state = self.prepared.get(title)
                if state == "Готова" or (
                    self.retry.get(title, 0) > now
                    and not (state == "Сеть отключена" and self.covers.online)
                ):
                    continue
                self.prepared[title] = "Подбираю…"
                self.job = ArtJob(self.root, title, self.covers.online)
                break
        if self.job:
            self.job.finished.connect(self.finished)
            self.changed.emit()
            self.job.start()

    def finished(self):
        job = self.job
        key = job.key
        if job.settings:
            self.files.worker = None
            self.files.controls()
            self.status[key] = job.message
            if job.auth_failed:
                self.failed = job.settings
            if job.done and self.pending.get(key) == job.digest:
                del self.pending[key]
                self.record(key[:8], job.message)
                self.save_results()
                try:
                    (self.outbox / (key + ".sha256")).unlink(missing_ok=True)
                except OSError:
                    self.status[key] = "Проверь очередь на ПК"
            else:
                self.retry[key] = time.monotonic() + 30
        else:
            self.prepared[key] = job.message
            self.retry[key] = time.monotonic() + 600
            if job.message == "Готова":
                self.covers.ready.emit(key)
        self.job = None
        job.deleteLater()
        self.changed.emit()
        self.pump()

    def describe(self, key):
        state = self.prepared.get(key[:8], "В очереди")
        if state == "Готова":
            return self.status.get(
                key, "В очереди" if key in self.pending else "Готова на ПК"
            )
        return state
