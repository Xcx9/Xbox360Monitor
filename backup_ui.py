"""Qt controls and scheduling for read-only Aurora save backups."""

import ipaddress
import time
from zipfile import BadZipFile

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from backups import backup, verify
from chart import stamp
from i18n import tr
from review import tree
from Xbox360 import FTP_ERRORS, explain


class BackupJob(QThread):
    progress = Signal(str)

    def __init__(self, folder, settings, path):
        super().__init__()
        self.folder = folder
        self.settings = settings
        self.path = path
        self.error = False
        self.message = tr("Не удалось завершить копирование.")

    def run(self):
        try:
            if self.path:

                def check():
                    if self.isInterruptionRequested():
                        raise InterruptedError()

                count = len(verify(self.path, check))
                self.message = tr(
                    "Проверка пройдена   •   Файлов {0}   •   {1}",
                    count,
                    self.path.name,
                )
            else:
                path, new, count = backup(
                    self.settings,
                    self.folder,
                    self.progress.emit,
                    self.isInterruptionRequested,
                )
                self.message = (
                    tr("Создана копия") if new else tr("Изменений нет")
                ) + tr("   •   Файлов {0}   •   {1}", count, path.name)
        except InterruptedError:
            self.message = tr("Операция отменена.")
        except FTP_ERRORS + (BadZipFile, KeyError, RuntimeError) as exc:
            self.error = True
            self.message = tr("Ошибка   •   ") + (
                str(exc)
                if isinstance(exc, (ValueError, BadZipFile, KeyError, PermissionError))
                else explain(exc)
            )


class Backups(QWidget):
    def __init__(self, root, ip, files):
        super().__init__()
        self.ip = ip
        self.files = files
        self.folder = root / "backups" / str(ipaddress.IPv4Address(ip))
        self.worker = None
        self.next_run = 0
        self.last_aurora = False
        self.failed = None
        self.flag = self.folder / "disabled"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        bar = QHBoxLayout()
        self.auto = QCheckBox(tr("Автокопирование в Aurora"))
        self.auto.setChecked(not self.flag.exists())
        self.auto.toggled.connect(self.toggle)
        bar.addWidget(self.auto)
        bar.addStretch()
        self.now = QPushButton(tr("Создать копию"))
        self.now.setObjectName("primary")
        self.now.clicked.connect(lambda: self.start())
        self.check_button = QPushButton(tr("Проверить"))
        self.check_button.clicked.connect(self.check)
        self.open = QPushButton(tr("Папка на ПК"))
        self.open.clicked.connect(self.open_folder)
        for button in (self.now, self.check_button, self.open):
            bar.addWidget(button)
        layout.addLayout(bar)
        self.view = tree(
            [tr("Дата создания"), tr("Размер"), tr("Архив сохранений")], [190, 140]
        )
        self.view.empty_state(
            "backups",
            tr("Копий пока нет"),
            tr("После проверки сохранений здесь появятся архивы с датой и размером."),
        )
        layout.addWidget(self.view, 1)
        self.status = QLabel(
            tr(
                "Для копирования открой Aurora и укажи параметры на вкладке «Файлы Aurora»."
            )
        )
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setToolTip(str(self.folder))
        layout.addWidget(self.status)
        note = QLabel(
            tr(
                "Сохранения профилей проверяются при входе в Aurora и каждые 30 минут. Новая версия создаётся при изменении файлов. Старые копии остаются на ПК."
            )
        )
        note.setWordWrap(True)
        note.setObjectName("muted")
        layout.addWidget(note)
        self.refresh()

    def refresh(self):
        self.view.clear()
        for path in sorted(self.folder.glob("saves-*.zip"), reverse=True):
            info = path.stat()
            item = QTreeWidgetItem(
                [
                    stamp(info.st_mtime, "%d.%m.%Y  %H:%M:%S"),
                    tr("{0} МБ", f"{info.st_size / 1024**2:.2f}"),
                    path.name,
                ]
            )
            self.view.addTopLevelItem(item)
        self.check_button.setEnabled(bool(self.view.topLevelItemCount()))
        self.open.setEnabled(self.folder.is_dir())
        if self.view.topLevelItemCount():
            self.view.setCurrentItem(self.view.topLevelItem(0))

    def toggle(self, checked):
        try:
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            if checked:
                self.flag.unlink(missing_ok=True)
                self.next_run = 0
            else:
                self.flag.touch()
        except OSError as exc:
            self.status.setText(str(exc))

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))

    def check(self):
        row = self.view.currentItem()
        if row:
            self.start(self.folder / row.text(2))

    def observe(self, aurora):
        if aurora and not self.last_aurora:
            self.next_run = 0
        self.last_aurora = aurora
        if not aurora or not self.auto.isChecked() or self.worker or self.files.worker:
            return
        credentials = self.files.credentials()
        if (
            credentials not in (self.files.settings, self.files.configured)
            or credentials[0] != self.ip
        ):
            return
        if credentials != self.failed and time.monotonic() >= self.next_run:
            self.start()

    def start(self, path=None):
        if self.worker:
            self.worker.requestInterruption()
            self.status.setText(tr("Остановка…"))
            return
        settings = self.files.credentials()
        if not path and (settings[0] != self.ip or self.files.worker):
            self.status.setText(
                tr("Проверь IP консоли и дождись завершения операции FTP.")
            )
            return
        self.worker = BackupJob(self.folder, settings, path)
        self.worker.progress.connect(self.status.setText)
        self.worker.finished.connect(self.finished)
        self.status.setText(
            tr("Проверка архива…") if path else tr("Подключение к Aurora…")
        )
        self.files.setDisabled(True)
        self.check_button.setDisabled(True)
        self.now.setText(tr("Остановить"))
        self.worker.start()

    def finished(self):
        job = self.worker
        if not job.path:
            self.next_run = time.monotonic() + (120 if job.error else 1800)
            self.failed = job.settings if job.error and "530" in job.message else None
        self.status.setText(job.message)
        self.worker = None
        job.deleteLater()
        self.files.setEnabled(True)
        self.now.setText(tr("Создать копию"))
        self.refresh()
