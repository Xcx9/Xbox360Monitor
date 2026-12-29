"""Aurora file browser. A worker thread keeps the UDP event loop responsive."""

import re
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QStyle,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from appearance import DataTable, icon
from aurora_info import read_specs
from catalog import read_catalog
from Xbox360 import DEFAULT, FTP_ERRORS, explain, load_settings, request


class Transfer(QThread):
    def __init__(self, settings, path, save, catalog=False):
        super().__init__()
        self.settings, self.path, self.save = settings, path, save
        self.catalog = catalog

    def run(self):
        try:
            if self.catalog:
                self.result = read_catalog(self.settings)
                return
            self.result = (
                read_specs(self.settings)
                if self.path is None
                else request(self.settings, self.path, self.save)
            )
        except FTP_ERRORS as exc:
            self.result = exc


class Files(QWidget):
    specs_ready = Signal(object)
    catalog_ready = Signal(object)

    def __init__(self, settings=DEFAULT):
        super().__init__()
        self.worker = None
        self.settings = None
        self.configured = settings if all(settings) else None
        self.path = ()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 10, 0, 0)
        box.setSpacing(14)
        form = QGridLayout()
        self.fields = []
        for i, (name, value) in enumerate(
            zip(("Адрес Xbox", "Порт", "Логин", "Пароль"), settings)
        ):
            field = QLineEdit(value)
            form.addWidget(QLabel(name), 0, i)
            form.addWidget(field, 1, i)
            self.fields.append(field)
        self.fields[1].setValidator(QIntValidator(1, 65535))
        self.fields[1].setMaximumWidth(76)
        self.fields[3].setEchoMode(QLineEdit.EchoMode.Password)
        self.fields[3].returnPressed.connect(lambda: self.start(()))
        self.connect_button = QPushButton("Подключиться")
        self.connect_button.setObjectName("primary")
        self.connect_button.clicked.connect(lambda: self.start(()))
        form.addWidget(self.connect_button, 1, 4)
        self.load_button = QPushButton("Из файла…")
        self.load_button.clicked.connect(self.choose_config)
        form.addWidget(self.load_button, 1, 5)
        box.addLayout(form)

        bar = QHBoxLayout()
        self.up = QPushButton("↑  Выше")
        self.up.clicked.connect(lambda: self.start(self.path[:-1]))
        self.refresh = QPushButton("Обновить")
        self.refresh.clicked.connect(lambda: self.start(self.path))
        self.location = QLabel("/")
        self.location.setTextFormat(Qt.TextFormat.PlainText)
        self.location.setWordWrap(True)
        self.copy = QPushButton("Сохранить на ПК")
        self.copy.setIcon(icon("tray"))
        self.copy.clicked.connect(self.open_item)
        bar.addWidget(self.up)
        bar.addWidget(self.refresh)
        bar.addSpacing(8)
        bar.addWidget(self.location, 1)
        bar.addWidget(self.copy)
        box.addLayout(bar)

        self.tree = DataTable()
        self.tree.empty_state(
            "files", "Файлы консоли", "Открой Aurora на Xbox и нажми «Подключиться»."
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels(["Имя", "Тип", "Размер, байт"])
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(2, 155)
        self.tree.itemActivated.connect(self.open_item)
        self.tree.itemSelectionChanged.connect(self.controls)
        box.addWidget(self.tree, 1)
        self.status = QLabel("Подключись к Aurora, чтобы посмотреть файлы.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        note = QLabel(
            "Только чтение   •   FTP без шифрования   •   Используй доверенную локальную сеть"
        )
        note.setObjectName("muted")
        box.addWidget(note)
        for field in self.fields:
            field.textChanged.connect(self.controls)
        self.controls()

    def choose_config(self):
        path, _ = QFileDialog.getOpenFileName(self, "Параметры FTP", str(Path.home()))
        if path:
            try:
                for field, value in zip(self.fields, load_settings(path)):
                    field.setText(value)
                self.configured = self.credentials()
                self.status.setText(
                    "Параметры загружены. Проверь адрес и нажми «Подключиться»."
                )
            except (OSError, ValueError) as exc:
                self.status.setText("Ошибка файла. " + str(exc))

    def credentials(self):
        return tuple(f.text() for f in self.fields)

    def controls(self):
        idle = self.worker is None
        for field in [*self.fields, self.connect_button, self.load_button]:
            field.setEnabled(idle)
        ready = idle and self.credentials() == self.settings
        self.refresh.setEnabled(ready)
        self.up.setEnabled(ready and bool(self.path))
        self.tree.setEnabled(ready)
        item = self.tree.currentItem()
        self.copy.setEnabled(ready and item is not None and item.text(1) == "Файл")

    def start(self, path, save=None, *, settings=None, catalog=False):
        if self.worker:
            return
        self.worker = Transfer(settings or self.credentials(), path, save, catalog)
        self.worker.finished.connect(self.finish)
        if path is not None:
            self.status.setText("Копирование…" if save else "Подключение к Aurora…")
        self.controls()
        self.worker.start()

    def finish(self):
        job = self.worker
        result = job.result
        if job.catalog:
            self.catalog_ready.emit(result)
        elif job.path is None:
            self.specs_ready.emit(result)
        elif isinstance(result, Exception):
            self.status.setText("Ошибка FTP. " + explain(result))
        elif job.save:
            self.status.setText("Копия сохранена в " + result)
        else:
            self.settings, self.path = job.settings, job.path
            self.location.setText(self.settings[0] + "   /" + "/".join(self.path))
            self.tree.clear()
            self.tree.empty_state(
                "files", "Папка пуста", "Выбери другую папку или обнови список."
            )
            for name, folder, size in result:
                item = QTreeWidgetItem([name, "Папка" if folder else "Файл", size])
                item_icon = (
                    QStyle.StandardPixmap.SP_DirIcon
                    if folder
                    else QStyle.StandardPixmap.SP_FileIcon
                )
                item.setIcon(0, self.style().standardIcon(item_icon))
                self.tree.addTopLevelItem(item)
            self.status.setText(
                f"Объектов — {len(result)}. Двойной щелчок открывает папку или сохраняет файл на ПК."
            )
        self.worker = None
        job.deleteLater()
        self.controls()

    def open_item(self):
        item = self.tree.currentItem()
        if not item or self.worker or self.settings != self.credentials():
            return
        name = item.text(0)
        if item.text(1) == "Папка":
            self.start(self.path + (name,))
        else:
            local = Path.home() / re.sub(r"[^\w. -]", "_", name)
            dest, _ = QFileDialog.getSaveFileName(
                self, "Сохранить копию на ПК", str(local)
            )
            if dest:
                self.start(self.path, (name, dest))
