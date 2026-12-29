"""Plan, review and copy a selection of packages to a mounted Xbox USB disk."""

import shutil
import subprocess
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QProgressBar,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
)

import usb_install as usb
from appearance import label
from local_check import Checks
from review import tree
from store import Package

YES = Qt.CheckState.Checked
NO = Qt.CheckState.Unchecked
ROLE = Qt.ItemDataRole.UserRole
ERRORS = (ValueError, OSError, subprocess.SubprocessError, KeyError, RuntimeError)


def size(n):
    if n < 1024**2:
        return f"{n / 1024:.0f} КиБ"
    if n < 1024**3:
        return f"{n / 1024**2:.1f} МиБ"
    return f"{n / 1024**3:.2f} ГиБ"


class Work(QThread):
    progress = Signal(object, object, str)

    def __init__(self, source=None, extras=None, volume=None, groups=None, data=None):
        super().__init__()
        self.source, self.extras = source, extras
        self.data = data
        self.volume, self.groups = volume, groups
        self.error = ""
        self.result = None

    def run(self):
        try:
            checks = Checks(self.data) if self.data else None
            if self.volume:
                if checks and any(
                    checks.result(entry.part) in ("Изменён", "Ошибка")
                    for g in self.groups
                    for entry in g.files
                ):
                    raise ValueError(
                        "Есть файлы, не прошедшие сверку. Проверь игру в магазине."
                    )
                self.result = usb.install(
                    self.volume,
                    self.groups,
                    self.progress.emit,
                    self.isInterruptionRequested,
                )
            else:
                plan = (
                    usb.plan(self.source, self.extras, checks)
                    if self.source
                    else ([], [])
                )
                self.result = (*plan, usb.volumes())
        except ERRORS as exc:
            self.error = str(exc)


class UsbWindow(QDialog):
    def __init__(self, store):
        super().__init__(store)
        self.store = store
        self.worker = None
        self.groups = []
        self.setWindowTitle("Установка на USB · Xbox 360 Monitor")
        self.resize(990, 610)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        layout.addWidget(label("Установка на USB", "heading"))
        self.source = QComboBox()
        self.source.setPlaceholderText("Выбери игру или открой папку")
        self.source.currentIndexChanged.connect(self.refresh)
        self.folder = QPushButton("Из папки…")
        self.folder.clicked.connect(self.pick)
        self.drive = QComboBox()
        self.drive.setPlaceholderText("Подключи диск Xbox с FAT32")
        self.drive.currentIndexChanged.connect(self.summary)
        self.reload = QPushButton("Обновить")
        self.reload.clicked.connect(self.refresh)
        for text, combo, button in (
            ("Источник", self.source, self.folder),
            ("USB-диск", self.drive, self.reload),
        ):
            row = QHBoxLayout()
            caption = label(text, "muted")
            caption.setFixedWidth(85)
            row.addWidget(caption)
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setMinimumContentsLength(12)
            row.addWidget(combo, 1)
            button.setFixedWidth(150)
            row.addWidget(button)
            layout.addLayout(row)
        self.table = tree(["Состав", "Размер", "Путь на USB"], [230, 105])
        self.table.empty_state(
            "files",
            "Нет подходящих пакетов",
            "Выбери готовую игру или папку с файлами Xbox.",
        )
        self.table.itemChanged.connect(self.summary)
        self.table.currentItemChanged.connect(self.describe)
        layout.addWidget(self.table, 1)
        self.note = label("", "small")
        self.status = label("", "muted")
        self.detail = label("", "muted")
        for text in (self.detail, self.note, self.status):
            text.setWordWrap(True)
            text.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(text)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setStyleSheet(
            "QProgressBar{border:0;background:#202936;color:#fff;text-align:center;border-radius:4px}QProgressBar::chunk{background:#167254;border-radius:4px}"
        )
        self.bar.hide()
        layout.addWidget(self.bar)
        row = QHBoxLayout()
        self.all = QPushButton("Выбрать всё")
        self.none = QPushButton("Снять выбор")
        self.all.clicked.connect(lambda: self.mark(YES))
        self.none.clicked.connect(lambda: self.mark(NO))
        row.addWidget(self.all)
        row.addWidget(self.none)
        row.addStretch()
        self.cancel = QPushButton("Остановить")
        self.cancel.clicked.connect(self.stop)
        self.cancel.hide()
        row.addWidget(self.cancel)
        self.start = QPushButton("Установить на USB")
        self.start.setObjectName("primary")
        self.start.setStyleSheet(
            "QPushButton#primary:disabled {background:#263443;color:#92a2b3;}"
        )
        self.start.setEnabled(False)
        self.start.clicked.connect(self.copy)
        row.addWidget(self.start)
        layout.addLayout(row)
        note = label(
            "Каждый файл проверяется по SHA-256. Совпадающие копии сохранятся. При конфликте запись остановится. Не отключай диск до завершения.",
            "small",
        )
        note.setWordWrap(True)
        layout.addWidget(note)

    def present(self):
        if not self.worker:
            current = self.store.view.currentItem()
            key = current.data(0, ROLE) if current else None
            self.source.blockSignals(True)
            self.source.clear()
            for g in self.store.ready:
                self.source.addItem(
                    f"{g.name}   ·   {g.title_id}   ·   {size(g.size)}", g
                )
                if g.key == key:
                    self.source.setCurrentIndex(self.source.count() - 1)
            if not key and self.source.count():
                self.source.setCurrentIndex(0)
            elif key and not any(g.key == key for g in self.store.ready):
                self.source.setCurrentIndex(-1)
            self.source.blockSignals(False)
            blocked = (
                self.source.currentIndex() < 0 and key and key in self.store.states
            )
            self.source.setPlaceholderText("Выбери готовую игру или открой папку")
            if blocked:
                self.source.setPlaceholderText(
                    self.store.states[key][0] + " · выбери другую игру или папку"
                )
            self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def pick(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            "Папка с играми, дополнениями или обновлениями",
            self.store.sources.currentText(),
        )
        if folder:
            self.source.blockSignals(True)
            self.source.addItem(folder, Path(folder))
            self.source.setCurrentIndex(self.source.count() - 1)
            self.source.blockSignals(False)
            self.refresh()

    def refresh(self):
        if self.worker:
            return
        self.bar.hide()
        self.groups = []
        self.table.clear()
        self.note.clear()
        self.detail.clear()
        src = self.source.currentData()
        extras = None
        if isinstance(src, Package):
            header = src.parts[-1].path
            for task in self.store.downloads.queue.tasks.values():
                if header.is_relative_to(task.folder):
                    if not task.verified:
                        self.start.setEnabled(False)
                        self.status.setText("Дождись завершения проверки загрузки.")
                        return
                    extras = task.extra_paths(header)
                    break
        self.status.setText("Читаю заголовки пакетов и список USB-дисков…")
        self.run_job(Work(src, extras))

    def busy(self, value):
        for widget in (
            self.source,
            self.folder,
            self.drive,
            self.reload,
            self.table,
            self.all,
            self.none,
        ):
            widget.setDisabled(value)
        self.start.setEnabled(False)
        self.cancel.setVisible(value and bool(self.worker.volume))
        self.cancel.setEnabled(value)

    def run_job(self, job):
        job.data = self.store.settings.parent
        self.worker = job
        self.busy(True)
        job.progress.connect(self.progress)
        job.finished.connect(self.job_finished)
        job.start()

    def job_finished(self):
        job = self.worker
        self.busy(False)
        self.worker = None
        job.deleteLater()
        if job.error or job.result is None:
            self.status.setText(
                job.error or "Не удалось выполнить операцию. Обнови список."
            )
            return
        if job.volume:
            copied, reused, covers = job.result
            for key, digest in covers.items():
                self.store.art.enqueue(key, digest)
            self.bar.setValue(1000)
            self.status.setText(
                f"Готово  ·  Новых файлов {copied}  ·  Совпало {reused}. Безопасно извлеки диск. После подключения к Xbox обнови список игр в Aurora."
            )
            return
        self.groups, skipped, volumes = job.result
        previous = self.drive.currentData()
        self.drive.blockSignals(True)
        self.drive.clear()
        for v in volumes:
            self.drive.addItem(f"{v.model}   ·   {v.uuid}   ·   {v.root}", v)
        self.drive.setCurrentIndex(
            volumes.index(previous)
            if previous in volumes
            else 0
            if len(volumes) == 1
            else -1
        )
        self.drive.blockSignals(False)
        self.table.blockSignals(True)
        for g in self.groups:
            entry = g.files[-1]
            path = str(entry.target.parent if g.key else entry.target)
            text = f"{g.kind}  ·  {len(g.files)} файлов" if g.key else g.kind
            row = QTreeWidgetItem([text, size(g.size), path])
            row.setCheckState(0, YES)
            row.setToolTip(0, str(entry.part.path))
            row.setToolTip(2, str(entry.target))
            self.table.addTopLevelItem(row)
        for message in skipped:
            row = QTreeWidgetItem(["Пропущено", "—", message])
            row.setToolTip(2, message)
            self.table.addTopLevelItem(row)
        self.table.blockSignals(False)
        if self.table.topLevelItemCount():
            self.table.setCurrentItem(self.table.topLevelItem(0))
        if skipped:
            self.note.setText(f"Пропущено · {len(skipped)}   {skipped[0]}")
        self.summary()

    def describe(self, row):
        if not row:
            self.detail.clear()
            return
        i = self.table.indexOfTopLevelItem(row)
        if 0 <= i < len(self.groups):
            group = self.groups[i]
            extra = (
                f"   ·   Media ID {group.media}" if group.media != "00000000" else ""
            )
            self.detail.setText(
                f"{group.name}   ·   {group.title}{extra}   ·   {group.files[-1].part.path.name}"
            )
        else:
            self.detail.setText(row.text(2))

    def mark(self, state):
        self.table.blockSignals(True)
        for i in range(len(self.groups)):
            self.table.topLevelItem(i).setCheckState(0, state)
        self.table.blockSignals(False)
        self.summary()

    def selected(self):
        return [
            g
            for i, g in enumerate(self.groups)
            if self.table.topLevelItem(i).checkState(0) == YES
        ]

    def summary(self):
        if self.worker:
            return
        self.start.setEnabled(False)
        self.bar.hide()
        volume = self.drive.currentData()
        selected = self.selected()
        amount = sum(g.size for g in selected)
        if not selected:
            self.status.setText("Выбери хотя бы один пакет для установки.")
            return
        if not volume:
            self.status.setText(
                f"Выбрано · {size(amount)}. Подключи диск Xbox (FAT32), открой его в проводнике и нажми «Обновить». Затем выбери диск."
            )
            return
        try:
            old, new, needed = usb.inspect(volume, selected)
            free = shutil.disk_usage(volume.root).free
            self.status.setText(
                f"Новых файлов · {len(new)}   Уже есть · {len(old)}   Нужно · {size(needed)}   Свободно · {size(free)}"
            )
            self.start.setText("Установить на USB" if new else "Сверить файлы")
            self.start.setEnabled(True)
        except ERRORS as exc:
            self.status.setText(str(exc))

    def copy(self):
        if not self.worker and self.drive.currentData() and self.selected():
            self.bar.setValue(0)
            self.bar.show()
            self.status.setText("Повторная проверка диска…")
            self.run_job(Work(volume=self.drive.currentData(), groups=self.selected()))

    def progress(self, done, total, msg):
        self.bar.setValue(done * 1000 // total)
        self.status.setText(msg)

    def stop(self):
        if self.worker:
            self.worker.requestInterruption()
            self.cancel.setEnabled(False)
            self.status.setText("Завершаю операцию…")

    def reject(self):
        if not self.worker:
            super().reject()

    def closeEvent(self, event):
        if self.worker:
            event.ignore()
        else:
            super().closeEvent(event)
