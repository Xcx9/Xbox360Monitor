"""Aurora file browser. A worker thread keeps the UDP event loop responsive."""

import re
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QCheckBox,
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

import ftp_profile
from appearance import DataTable, icon
from aurora_info import read_specs
from catalog import read_catalog
from i18n import tr
from Xbox360 import DEFAULT, FTP_ERRORS, explain, load_settings, request


class Transfer(QThread):
    def __init__(self, settings, path, save, catalog=False, action=None):
        super().__init__()
        self.settings, self.path, self.save = settings, path, save
        self.catalog = catalog
        self.action = action
        self.notice = ""
        self.remembered = False
        self.loaded = False

    def run(self):
        try:
            if self.action == "forget":
                self.result = ftp_profile.forget(self.settings[0])
                return
            if self.action == "restore":
                self.settings = ftp_profile.restore(self.settings[0])
                self.loaded = True
            if self.catalog:
                self.result = read_catalog(self.settings)
                return
            self.result = (
                read_specs(self.settings)
                if self.path is None
                else request(self.settings, self.path, self.save)
            )
        except FTP_ERRORS + (ftp_profile.ProfileError,) as exc:
            self.result = exc
            return
        if self.action == "remember":
            try:
                ftp_profile.remember(self.settings)
                self.remembered = True
            except ftp_profile.ProfileError as exc:
                self.notice = str(exc)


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
            zip((tr("Адрес Xbox"), tr("Порт"), tr("Логин"), tr("Пароль")), settings)
        ):
            field = QLineEdit(value)
            form.addWidget(QLabel(name), 0, i)
            form.addWidget(field, 1, i)
            self.fields.append(field)
        self.fields[1].setValidator(QIntValidator(1, 65535))
        self.fields[1].setMaximumWidth(76)
        self.fields[3].setEchoMode(QLineEdit.EchoMode.Password)
        self.fields[3].returnPressed.connect(self.connect_ftp)
        self.connect_button = QPushButton(tr("Подключиться"))
        self.connect_button.setObjectName("primary")
        self.connect_button.clicked.connect(self.connect_ftp)
        form.addWidget(self.connect_button, 1, 4)
        self.load_button = QPushButton(tr("Из файла…"))
        self.load_button.clicked.connect(self.choose_config)
        form.addWidget(self.load_button, 1, 5)
        box.addLayout(form)
        options = QHBoxLayout()
        self.remember = QCheckBox(tr("Запомнить FTP и подключаться при запуске"))
        self.remember.setChecked(not all(settings))
        self.remember.setToolTip(
            tr("После успешного входа данные сохранятся в системном хранилище паролей.")
        )
        options.addWidget(self.remember)
        options.addStretch()
        self.forget = QPushButton(tr("Забыть FTP"))
        self.forget.setObjectName("quiet")
        self.forget.clicked.connect(lambda: self.start((), action="forget"))
        options.addWidget(self.forget)
        box.addLayout(options)
        self.initial_ip = settings[0]
        self.bound = settings[:3] if all(settings) else None
        for field in self.fields[:3]:
            field.textChanged.connect(self.check_binding)

        bar = QHBoxLayout()
        self.up = QPushButton(tr("↑  Выше"))
        self.up.clicked.connect(lambda: self.start(self.path[:-1]))
        self.refresh = QPushButton(tr("Обновить"))
        self.refresh.clicked.connect(lambda: self.start(self.path))
        self.location = QLabel("/")
        self.location.setTextFormat(Qt.TextFormat.PlainText)
        self.location.setWordWrap(True)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setPlaceholderText(tr("Поиск в этой папке"))
        self.search.setMaximumWidth(228)
        self.search.setVisible(False)
        self.search.textChanged.connect(self.filter_items)
        self.copy = QPushButton(tr("Сохранить на ПК"))
        self.copy.setIcon(icon("tray"))
        self.copy.clicked.connect(self.open_item)
        bar.addWidget(self.up)
        bar.addWidget(self.refresh)
        bar.addSpacing(8)
        bar.addWidget(self.location, 1)
        bar.addWidget(self.search)
        bar.addWidget(self.copy)
        box.addLayout(bar)

        self.tree = DataTable()
        self.tree.empty_state(
            "files",
            tr("Файлы консоли"),
            tr("Открой Aurora на Xbox и нажми «Подключиться»."),
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels([tr("Имя"), tr("Тип"), tr("Размер, байт")])
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(2, 155)
        self.tree.itemActivated.connect(self.open_item)
        self.tree.itemSelectionChanged.connect(self.controls)
        box.addWidget(self.tree, 1)
        self.status = QLabel(tr("Подключись к Aurora, чтобы посмотреть файлы."))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        note = QLabel(
            tr(
                "Только чтение   •   FTP без шифрования   •   Используй доверенную локальную сеть"
            )
        )
        note.setObjectName("muted")
        box.addWidget(note)
        for field in self.fields:
            field.textChanged.connect(self.controls)
        self.controls()

    def check_binding(self):
        # Never submit the previous console's password to an edited host or port.
        if self.bound and self.credentials()[:3] != self.bound:
            self.bound = None
            self.fields[3].clear()

    def connect_ftp(self):
        action = "remember" if self.remember.isChecked() else "connect"
        self.start((), action=action)

    def restore_ftp(self):
        if self.fields[0].text() == self.initial_ip and ftp_profile.enabled(
            self.initial_ip
        ):
            self.start((), action="restore")

    def filter_items(self):
        query = self.search.text().strip().casefold()
        matches = 0
        for i in range(self.tree.topLevelItemCount()):
            row = self.tree.topLevelItem(i)
            visible = query in row.text(0).casefold()
            row.setHidden(not visible)
            matches += int(visible)
        current = self.tree.currentItem()
        if current and current.isHidden():
            self.tree.setCurrentItem(None)
        self.tree.filtered_empty = not matches
        if query:
            self.tree.empty_state(
                "search",
                tr("Нет совпадений"),
                tr("Попробуй другое имя файла или папки."),
            )
        else:
            self.tree.empty_state(
                "files", tr("Папка пуста"), tr("Выбери другую папку или обнови список.")
            )
        self.tree.viewport().update()
        self.controls()

    def choose_config(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Параметры FTP"), str(Path.home())
        )
        if path:
            try:
                for field, value in zip(self.fields, load_settings(path)):
                    field.setText(value)
                self.configured = self.credentials()
                self.bound = self.configured[:3]
                self.status.setText(
                    tr("Параметры загружены. Проверь адрес и нажми «Подключиться».")
                )
            except (OSError, ValueError) as exc:
                self.status.setText(tr("Ошибка файла. ") + str(exc))

    def credentials(self):
        return tuple(f.text() for f in self.fields)

    def controls(self):
        idle = self.worker is None
        for field in [*self.fields, self.connect_button, self.load_button]:
            field.setEnabled(idle)
        self.remember.setEnabled(idle)
        self.forget.setEnabled(idle and ftp_profile.enabled(self.fields[0].text()))
        ready = idle and self.credentials() == self.settings
        self.refresh.setEnabled(ready)
        self.up.setEnabled(ready and bool(self.path))
        self.tree.setEnabled(ready)
        self.search.setEnabled(ready)
        item = self.tree.currentItem()
        self.copy.setEnabled(ready and item is not None and item.text(1) == tr("Файл"))

    def start(self, path, save=None, *, settings=None, catalog=False, action=None):
        if self.worker:
            return
        self.worker = Transfer(
            settings or self.credentials(), path, save, catalog, action
        )
        self.worker.finished.connect(self.finish)
        if action == "forget":
            self.status.setText(tr("Удаление данных FTP…"))
        elif path is not None:
            self.status.setText(
                tr("Копирование…") if save else tr("Подключение к Aurora…")
            )
        self.controls()
        self.worker.start()

    def finish(self):
        job = self.worker
        result = job.result
        if job.loaded:
            for field, value in zip(self.fields, job.settings):
                field.setText(value)
            self.bound = job.settings[:3]
        if job.action == "forget" and not isinstance(result, Exception):
            self.settings = self.configured = self.bound = None
            self.path = ()
            self.tree.clear()
            self.search.clear()
            self.search.hide()
            self.location.setText("/")
            self.fields[2].clear()
            self.fields[3].clear()
            self.fields[1].setText(DEFAULT[1])
            self.remember.setChecked(False)
            self.status.setText(
                tr("Данные FTP удалены. Адрес консоли для мониторинга сохранён.")
            )
        elif job.catalog:
            self.catalog_ready.emit(result)
        elif job.path is None:
            self.specs_ready.emit(result)
        elif isinstance(result, Exception):
            self.status.setText(tr("Ошибка FTP. ") + explain(result))
        elif job.save:
            self.status.setText(tr("Копия сохранена в ") + result)
        else:
            if job.path != self.path or job.settings != self.settings:
                self.search.clear()
            self.search.show()
            self.settings, self.path = job.settings, job.path
            if job.action:
                self.configured = job.settings
                self.bound = job.settings[:3]
            self.location.setText(self.settings[0] + "   /" + "/".join(self.path))
            self.tree.clear()
            self.tree.empty_state(
                "files", tr("Папка пуста"), tr("Выбери другую папку или обнови список.")
            )
            for name, folder, size in result:
                item = QTreeWidgetItem(
                    [name, tr("Папка") if folder else tr("Файл"), size]
                )
                item_icon = (
                    QStyle.StandardPixmap.SP_DirIcon
                    if folder
                    else QStyle.StandardPixmap.SP_FileIcon
                )
                item.setIcon(0, self.style().standardIcon(item_icon))
                self.tree.addTopLevelItem(item)
            self.filter_items()
            if job.remembered:
                job.notice = tr("Подключение FTP сохранено.")
                if job.settings[0].strip() != self.initial_ip:
                    job.notice += tr(
                        " Мониторинг переключится на эту Xbox после перезапуска."
                    )
            self.status.setText(
                tr("Объектов — {0}. ", len(result))
                + (
                    job.notice
                    or tr("Двойной щелчок открывает папку или сохраняет файл на ПК.")
                )
            )
        self.worker = None
        job.deleteLater()
        self.controls()

    def open_item(self):
        item = self.tree.currentItem()
        if (
            not item
            or item.isHidden()
            or self.worker
            or self.settings != self.credentials()
        ):
            return
        name = item.text(0)
        if item.text(1) == tr("Папка"):
            self.start(self.path + (name,))
        else:
            local = Path.home() / re.sub(r"[^\w. -]", "_", name)
            dest, _ = QFileDialog.getSaveFileName(
                self, tr("Сохранить копию на ПК"), str(local)
            )
            if dest:
                self.start(self.path, (name, dest))
