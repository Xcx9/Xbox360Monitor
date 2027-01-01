"""Prepare artwork and serialize FTP transfers for verified GOD and XEX installations."""

import ftplib
import hashlib
import json
import math
import re
import sqlite3
import time
from http.client import HTTPException
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from i18n import tr
from store_art import (
    PACKAGE,
    XEX_KEY,
    check_covers,
    deliver,
    installed_xex_digest,
    prepare,
    save,
)
from Xbox360 import FTP_ERRORS, load_settings


class CoverCheck(QThread):
    checked = Signal(str, str)

    def __init__(
        self,
        root,
        settings,
        titles,
        repair=False,
        online=False,
        *,
        automatic=False,
        replacement=None,
    ):
        super().__init__()
        self.root, self.settings, self.titles = root, settings, titles
        self.message = ""
        self.xex = {}
        self.complete = False
        self.replacement = replacement
        self.repair, self.online = repair, online
        self.automatic = automatic
        self.auth_failed = False
        self.names = {}
        self.scanned = set()
        self.sent = 0

    def run(self):
        try:
            for title, state in check_covers(
                self.root,
                self.settings,
                self.titles,
                self.isInterruptionRequested,
                self.xex,
                repair=self.repair,
                online=self.online,
                names=self.names,
                damaged_only=self.automatic,
                replacement=self.replacement,
            ):
                self.scanned.add(title)
                self.sent += state == tr("Передана на Xbox")
                self.checked.emit(title, state)
            self.complete = not self.isInterruptionRequested()
            self.message = (
                tr("Проверка остановлена")
                if self.isInterruptionRequested()
                else tr(
                    "Проверено игр · {0}   Загружено на Xbox · {1}",
                    len(self.scanned),
                    self.sent,
                )
                if self.repair
                else tr("Сверка завершена")
            )
        except ftplib.error_perm as exc:
            self.auth_failed = str(exc).startswith("530")
            self.message = tr("Проверь доступ к FTP Aurora")
        except FTP_ERRORS + (sqlite3.Error,):
            self.message = tr(
                "Не удалось завершить сверку. Проверь FTP и открой Aurora."
            )


class XexDigest(QThread):
    """Manual requests for games that predate the USB outbox."""

    progress = Signal(str)

    def __init__(self, key, part, settings):
        super().__init__()
        self.key, self.part, self.settings = key, part, settings
        self.digest = None
        self.message = tr("Не удалось проверить default.xex.")

    def run(self):
        try:
            if self.part is None:
                self.digest = installed_xex_digest(
                    self.settings, self.key, self.progress.emit
                )
            else:
                with self.part.open() as stream:
                    self.digest = hashlib.file_digest(stream, "sha256").hexdigest()
        except FTP_ERRORS + (sqlite3.Error,) as exc:
            self.message = (
                str(exc)
                if isinstance(exc, ValueError)
                else (
                    tr("Проверь доступ к default.xex на ПК.")
                    if self.part
                    else tr("Проверь FTP и подключение USB к Xbox.")
                )
            )


class ArtJob(QThread):
    progress = Signal(str)

    def __init__(self, root, key, online, settings=None, digest=None):
        super().__init__()
        self.root, self.key, self.online = root, key, online
        self.settings, self.digest = settings, digest
        self.message = tr("Ошибка обложки")
        self.done = False
        self.auth_failed = False

    def run(self):
        try:
            if self.settings:
                self.message, self.done = deliver(
                    self.root, self.settings, self.key, self.digest, self.progress.emit
                )
            else:
                self.message = prepare(
                    self.root / "covers", self.key, self.online, self.progress.emit
                )
        except ftplib.error_perm as exc:
            self.auth_failed = str(exc).startswith("530")
            self.message = (
                tr("Проверь логин FTP")
                if self.auth_failed
                else tr("Проверь FTP Aurora")
            )
        except FTP_ERRORS + (
            sqlite3.Error,
            HTTPException,
            TypeError,
            RecursionError,
        ) as exc:
            if self.settings:
                self.message = (
                    str(exc) if isinstance(exc, ValueError) else tr("Жду FTP Aurora")
                )
            else:
                self.message = tr("Ошибка обложки")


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
        self.auto_path = self.root / f"cover-repair-{ip}.enabled"
        self.auto_timer = QTimer(self)
        self.auto_timer.setSingleShot(True)
        self.auto_timer.timeout.connect(self.auto_scan)
        self.auto_enabled = self.auto_path.is_file()
        self.auto_failed = None
        self.results = {}
        self.console_titles = None
        self.console_names = {}
        self.xex = {}
        self.check = None
        self.check_message = self.warning = ""
        self.pending = {}
        self.titles = []
        self.prepared = {}
        self.status = {}
        self.retry = {}
        self.job = self.failed = None
        self.closing = False
        self.wakeup = QTimer(self)
        self.wakeup.setSingleShot(True)
        self.wakeup.timeout.connect(self.pump)
        self.checked_count = 0
        self.received.connect(self.enqueue)

    def restore(self):
        if self.auto_enabled:
            self.auto_timer.start(15000)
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
                self.warning = tr("Не удалось прочитать историю обложек.")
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
            self.warning = tr("Результаты сверки сохранены только в памяти.")

    def set_auto(self, enabled):
        if enabled:
            save(self.auto_path, b"1")
        else:
            self.auto_path.unlink(missing_ok=True)
        self.auto_enabled = enabled
        self.auto_failed = None
        self.auto_timer.stop()
        if enabled:
            self.auto_timer.start(1000)
        elif self.check and self.check.automatic:
            self.check.requestInterruption()
        self.changed.emit()

    def auto_scan(self):
        if not self.auto_enabled or self.closing:
            return
        # Wait for a successful FTP connection. Never probe saved credentials
        # in the background or interrupt a manual operation.
        if (
            self.job
            or self.check
            or self.files.worker
            or not self.files.isEnabled()
            or not self.files.settings
            or self.files.settings[0] != self.ip
        ):
            self.auto_timer.start(30000)
            return
        if self.files.settings in (self.failed, self.auto_failed):
            self.auto_timer.start(30000)
            return
        self.verify(repair=True, automatic=True)
        if not self.check:
            self.auto_timer.start(30000)

    def verify(self, titles=None, *, repair=False, automatic=False, replacement=None):
        if self.check:
            self.check.requestInterruption()
            return
        try:
            settings = self.files.settings if automatic else self.credentials()
        except (ValueError, OSError):
            settings = None
        if not settings or settings[0] != self.ip or settings == self.failed:
            self.check_message = tr(
                "Проверь настройки в разделе «Магазин» → «FTP обложек…»."
            )
        elif self.files.worker or not self.files.isEnabled():
            self.check_message = tr(
                "FTP занят. Повтори сверку после завершения операции."
            )
        else:
            self.check_message = tr("Сверяю файлы по FTP…")
            self.check = CoverCheck(
                self.root,
                settings,
                titles,
                repair,
                self.covers.online,
                automatic=automatic,
                replacement=replacement,
            )
            self.files.worker = self.check
            self.files.controls()
            self.checked_count = 0
            self.check.checked.connect(self.checked_one)
            self.check.finished.connect(self.checked)
            self.check.start()
        self.changed.emit()

    def checked_one(self, title, state):
        self.checked_count += 1
        self.check_message = (
            tr("Автовосстановление · проверено {0}", self.checked_count)
            if self.check and self.check.automatic
            else tr("Сверяю с Xbox · проверено {0}", self.checked_count)
        )
        if state == tr("Передана на Xbox"):
            self.prepared[title] = tr("Готова")
        self.record(title, state)

    def checked(self):
        if self.check.automatic and self.auto_enabled and not self.closing:
            if self.check.auth_failed:
                self.auto_failed = self.check.settings
            delay = (
                3600
                if self.check.complete or self.check.isInterruptionRequested()
                else 300
            )
            self.auto_timer.start(delay * 1000)
        if self.check.complete:
            self.xex = self.check.xex
            if self.check.titles is None and self.check.replacement is None:
                self.console_titles = self.check.scanned
                self.console_names = self.check.names
        self.check_message = self.check.message
        self.check.deleteLater()
        self.check = self.files.worker = None
        self.files.controls()
        self.save_results()
        self.changed.emit()
        self.pump()

    def request_xex(self, key, part=None):
        if (
            not XEX_KEY.fullmatch(key)
            or self.job
            or self.check
            or self.closing
            or key in self.pending
        ):
            return
        settings = None
        if part is None:
            if self.xex.get(key[:8]) != key:
                return
            try:
                settings = self.credentials()
            except (OSError, ValueError):
                settings = None
            if not settings or self.files.worker or not self.files.isEnabled():
                self.check_message = tr(
                    "Проверь настройки FTP и дождись завершения других передач."
                )
                self.changed.emit()
                return
        self.check_message = ""
        self.status[key] = (
            tr("Проверяю XEX на Xbox") if settings else tr("Проверяю XEX на ПК")
        )
        self.job = XexDigest(key, part, settings)
        if settings:
            self.files.worker = self.job
            self.files.controls()
        self.job.progress.connect(self.progress)
        self.job.finished.connect(self.xex_ready)
        self.changed.emit()
        self.job.start()

    def xex_ready(self):
        job = self.job
        self.job = None
        job.deleteLater()
        if job.settings:
            self.files.worker = None
            self.files.controls()
        if job.key in self.pending:
            self.changed.emit()
            self.pump()
        elif job.digest:
            self.retry.pop(job.key[:8], None)
            self.enqueue(job.key, job.digest, immediate=True)
        else:
            self.check_message = job.message
            self.changed.emit()
            self.pump()

    def enqueue(self, key, digest, *, immediate=False):
        if not PACKAGE.fullmatch(key) or not re.fullmatch("[0-9a-f]{64}", digest):
            return
        self.pending[key] = digest
        self.status[key] = tr("В очереди на Xbox")
        self.retry[key] = time.monotonic() + (0 if immediate else 5)
        try:
            save(self.outbox / (key + ".sha256"), digest.encode("ascii"))
        except OSError:
            self.status[key] = tr("Очередь только в памяти")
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
            raise ValueError(tr("IP в файле не совпадает с адресом Xbox."))
        save(self.config, str(path).encode("utf-8"))
        self.failed = None
        self.retry.clear()
        self.changed.emit()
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

    def retry_title(self, title):
        """Retry existing work only. Never create an upload from a past check."""
        if self.job or self.check or self.closing:
            return
        keys = [k for k in self.pending if k[:8] == title]
        if not keys and title not in self.titles:
            return
        if self.prepared.get(title) != tr("Готова"):
            self.prepared.pop(title, None)
            self.retry.pop(title, None)
        for key in keys:
            self.retry.pop(key, None)
            self.status[key] = tr("В очереди на Xbox")
        self.changed.emit()
        self.pump()

    def progress(self, text):
        if self.job and self.sender() is self.job:
            target = self.status if self.job.settings else self.prepared
            target[self.job.key] = text
            self.changed.emit()

    def seconds_left(self, key):
        return max(0, math.ceil(self.retry.get(key, 0) - time.monotonic()))

    def pump(self):
        if self.job or self.check or self.closing:
            return
        self.wakeup.stop()
        now = time.monotonic()
        if self.files.isEnabled() and not self.files.worker:
            for key, digest in self.pending.items():
                if (
                    self.prepared.get(key[:8]) != tr("Готова")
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
                            tr("Проверь FTP") if settings else tr("Укажи файл FTP")
                        )
                    self.changed.emit()
                    break
                self.status[key] = tr("Проверяю Xbox…")
                self.job = ArtJob(self.root, key, False, settings, digest)
                self.files.worker = self.job
                self.files.controls()
                break
        if not self.job:
            for title in [*(key[:8] for key in self.pending), *self.titles]:
                state = self.prepared.get(title)
                if state == tr("Готова") or (
                    self.retry.get(title, 0) > now
                    and not (state == tr("Сеть отключена") and self.covers.online)
                ):
                    continue
                self.prepared[title] = tr("Подбираю…")
                self.job = ArtJob(self.root, title, self.covers.online)
                break
        if self.job:
            self.job.progress.connect(self.progress)
            self.job.finished.connect(self.finished)
            self.changed.emit()
            self.job.start()
        else:
            # Retry even when a long store scan postpones its next refresh.
            todo = {
                k if self.prepared.get(k[:8]) == tr("Готова") else k[:8]
                for k in self.pending
            }
            todo.update(t for t in self.titles if self.prepared.get(t) != tr("Готова"))
            if todo:
                delay = min(self.seconds_left(k) for k in todo)
                self.wakeup.start(1000 * (delay or 5))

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
                    self.status[key] = tr("Проверь очередь на ПК")
            else:
                self.retry[key] = time.monotonic() + 30
        else:
            self.prepared[key] = job.message
            self.retry[key] = time.monotonic() + 600
            if job.message == tr("Готова"):
                self.covers.ready.emit(key)
        self.job = None
        job.deleteLater()
        self.changed.emit()
        self.pump()

    def describe(self, key):
        if isinstance(self.job, XexDigest) and self.job.key == key:
            return self.status[key]
        state = self.prepared.get(key[:8], tr("В очереди"))
        if state == tr("Готова"):
            if key in self.pending:
                return self.status.get(key, tr("В очереди на Xbox"))
            if XEX_KEY.fullmatch(key) and key[:8] not in self.results:
                return tr("Готова · отправить в «Обложках»")
            return self.results.get(key[:8], (0, tr("Готова на ПК")))[1]
        return state
