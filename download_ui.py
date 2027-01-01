"""Non-modal download queue for the local store."""

import shutil
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QMessageBox,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
)

from appearance import label
from downloads import ERRORS, MAX_META, RESERVE, Downloads, gib, selection
from i18n import tr
from review import tree

ROLE = Qt.ItemDataRole.UserRole
YES = Qt.CheckState.Checked
NO = Qt.CheckState.Unchecked


def button(text, slot, primary=False):
    item = QPushButton(text)
    if primary:
        item.setObjectName("primary")
    item.clicked.connect(slot)
    return item


class SelectGames(QDialog):
    def __init__(self, parent, task):
        super().__init__(parent)
        self.setWindowTitle(tr("Выбор игр"))
        self.resize(690, 410)
        self.opts = task.options()
        self.free = shutil.disk_usage(task.root).free
        layout = QVBoxLayout(self)
        heading = label(task.name, "heading")
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setWordWrap(True)
        layout.addWidget(heading)
        self.table = tree([tr("Игры GOD"), "Title ID", tr("Размер")], [360, 110])
        known = {g.key for g in parent.store.games}
        for opt in self.opts:
            present = opt.title + "_" + Path(opt.path).name.upper() in known
            name = opt.name + (tr("  ·  Уже на ПК") if present else "")
            row = QTreeWidgetItem([name, opt.title, gib(opt.size)])
            row.setCheckState(0, YES if len(self.opts) == 1 and not present else NO)
            row.setToolTip(0, opt.path)
            self.table.addTopLevelItem(row)
        layout.addWidget(self.table)
        self.addons = QCheckBox(
            tr("Скачать также DLC и обновления для установки на USB")
        )
        self.addons.setVisible(any(opt.extras for opt in self.opts))
        self.addons.toggled.connect(self.update_selection)
        layout.addWidget(self.addons)
        self.summary = label("", "muted")
        layout.addWidget(self.summary)
        note = label(
            tr(
                "При установке на USB монитор сверит типы пакетов и идентификаторы игр. Пока идёт загрузка, клиент обменивается частями файлов с другими участниками BitTorrent. Им виден твой IP."
            ),
            "small",
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(button(tr("Отмена"), self.reject))
        self.start = button(tr("Скачать"), self.accept, True)
        row.addWidget(self.start)
        layout.addLayout(row)
        self.table.itemChanged.connect(self.update_selection)
        self.update_selection()

    def update_selection(self):
        items = [
            opt
            for i, opt in enumerate(self.opts)
            if self.table.topLevelItem(i).checkState(0) == YES
        ]
        self.paths = [opt.path for opt in items]
        _, size = selection(items, self.paths, self.addons.isChecked())
        fits = size + RESERVE <= self.free
        self.summary.setText(
            tr("Выбрано · {0}    Свободно · {1}", gib(size), gib(self.free))
            + ("" if fits else tr("    Не хватает места с запасом 256 МиБ"))
        )
        self.start.setEnabled(bool(items) and fits)


def remaining(t):
    if not t.speed or t.total <= t.done or t.checking:
        return "—"
    sec = (t.total - t.done) // t.speed
    if sec < 60:
        return tr("{0} с", max(1, sec))
    if sec < 3600:
        return tr("{0} мин", sec // 60)
    return tr("{0} ч {1} мин", sec // 3600, sec // 60 % 60)


class DownloadWindow(QDialog):
    def __init__(self, store):
        super().__init__(store)
        self.store = store
        self.setWindowTitle(tr("Загрузки · Xbox 360 Monitor"))
        self.resize(920, 470)
        self.queue = Downloads(store.settings.parent / ("downloads-" + store.ip))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(label(tr("Загрузки на ПК"), "heading"))
        top.addStretch()
        top.addWidget(button(tr("Magnet-ссылка"), self.magnet))
        top.addWidget(button(tr("Открыть .torrent"), self.open_file, True))
        layout.addLayout(top)
        dest = QHBoxLayout()
        dest.addWidget(label(tr("Папка магазина"), "muted"))
        self.destination = QComboBox()
        self.destination.setMinimumContentsLength(12)
        self.destination.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        dest.addWidget(self.destination, 1)
        self.browse = button(tr("Выбрать папку…"), self.pick_folder)
        self.browse.setToolTip(
            tr(
                "Выбранная папка добавится в магазин. Текущие загрузки останутся на месте."
            )
        )
        dest.addWidget(self.browse)
        self.space = label("", "muted")
        dest.addWidget(self.space)
        self.destination.currentTextChanged.connect(self.show_space)
        layout.addLayout(dest)
        self.view = tree(
            [
                tr("Раздача"),
                tr("Готово"),
                tr("Скорость"),
                tr("Осталось"),
                tr("Состояние"),
            ],
            [245, 90, 116, 100],
        )
        self.view.header().setStretchLastSection(False)
        self.view.header().setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.view.setColumnWidth(4, 193)
        self.view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.view.empty_state(
            "games",
            tr("Очередь пуста"),
            tr("Открой .torrent или вставь magnet-ссылку на свою копию игры GOD."),
        )
        self.view.itemSelectionChanged.connect(self.selection)
        layout.addWidget(self.view, 1)
        self.detail = label(self.queue.warning, "muted")
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        controls = QHBoxLayout()
        self.open_folder = button(tr("Открыть папку"), self.folder)
        self.remove = button(tr("Убрать из очереди"), self.forget)
        self.toggle = button(tr("Продолжить"), self.act, True)
        controls.addWidget(self.open_folder)
        controls.addWidget(self.remove)
        controls.addStretch()
        controls.addWidget(self.toggle)
        layout.addLayout(controls)
        note = label(
            tr(
                "После проверки игра появится в магазине. Можно закрыть это окно. При выходе из монитора загрузки приостановятся."
            ),
            "small",
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.tick)
        self.render()

    def present(self):
        self.destination.clear()
        self.destination.addItems([str(p) for p in self.store.roots])
        self.destination.setCurrentIndex(self.store.sources.currentIndex())
        self.render()
        self.show()
        self.raise_()
        self.activateWindow()

    def pick_folder(self):
        chosen = QFileDialog.getExistingDirectory(
            self, tr("Папка магазина"), self.destination.currentText()
        )
        if not chosen:
            return
        root = Path(chosen).resolve()
        if root not in self.store.roots:
            if self.store.worker or self.store.server:
                self.error(
                    tr(
                        "Дождись завершения сканирования и останови раздачу перед добавлением папки."
                    )
                )
                return
            self.store.set_sources([*self.store.roots, root])
            if root not in self.store.roots:
                self.error(tr("Не удалось сохранить список папок на ПК."))
                return
        if self.destination.findText(str(root)) < 0:
            self.destination.addItem(str(root))
        self.destination.setCurrentText(str(root))

    def show_space(self):
        try:
            self.space.setText(
                tr("Свободно · ")
                + gib(shutil.disk_usage(self.destination.currentText()).free)
            )
        except OSError:
            self.space.setText(tr("Папка недоступна"))

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("Раздача игры"),
            self.destination.currentText(),
            "BitTorrent (*.torrent)",
        )
        if path:
            try:
                with Path(path).open("rb") as f:
                    self.begin(f.read(MAX_META + 1))
            except OSError as exc:
                self.error(exc)

    def magnet(self):
        link, ok = QInputDialog.getText(
            self,
            tr("Magnet-ссылка"),
            tr(
                "Вставь magnet-ссылку. При запросе списка игр пирам будет виден твой IP."
            ),
        )
        if ok and link.strip():
            if not link.strip().startswith("magnet:?"):
                self.error(tr("Нужна ссылка magnet:?…"))
                return
            self.begin(link.strip().encode())

    def error(self, exc):
        QMessageBox.warning(self, tr("Загрузки"), str(exc)[:300])

    def begin(self, raw):
        try:
            if not self.destination.currentText():
                raise ValueError(tr("Добавь папку в магазине."))
            t = self.queue.parse(raw, Path(self.destination.currentText()))
            if t.magnet:
                self.queue.add(t, [])
            else:
                self.choose(t)
        except ERRORS as exc:
            self.error(exc)
        self.update_queue()

    def choose(self, t):
        window = SelectGames(self, t)
        try:
            if window.exec():
                self.queue.add(t, window.paths, window.addons.isChecked())
        finally:
            window.deleteLater()

    def update_queue(self):
        if self.queue.session:
            self.timer.start()
        self.render()
        self.store.rescan(background=True)

    def selected(self):
        row = self.view.currentItem()
        return self.queue.tasks.get(row.data(0, ROLE)) if row else None

    def selection(self):
        t = self.selected()
        self.toggle.setEnabled(bool(t) and not t.checking)
        self.remove.setEnabled(bool(t))
        self.open_folder.setEnabled(bool(t) and t.folder.is_dir())
        if not t:
            self.detail.setText(self.queue.warning)
            return
        if t.verified:
            action = tr("Проверить и докачать")
        elif not t.magnet and not t.selected:
            action = tr("Выбрать игры")
        elif t.handle is not None and not t.paused:
            action = tr("Пауза")
        else:
            action = tr("Продолжить")
        self.toggle.setText(action)
        self.detail.setText(
            tr(
                "{0}   •   {1} из {2}   •   {3}",
                t.name,
                gib(t.done),
                gib(t.total),
                t.state,
            )
        )

    def act(self):
        t = self.selected()
        if not t:
            return
        try:
            if t.handle is not None and not t.paused:
                self.queue.pause(t)
            elif not t.magnet and not t.selected:
                self.choose(t)
            else:
                self.queue.start(t)
        except ERRORS as exc:
            self.error(exc)
        self.update_queue()

    def folder(self):
        t = self.selected()
        if t:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(t.folder)))

    def forget(self):
        t = self.selected()
        if (
            t
            and QMessageBox.question(
                self,
                tr("Убрать загрузку?"),
                tr(
                    "Загрузка исчезнет из очереди и магазина. Скачанные файлы останутся на ПК. Продолжить?"
                ),
            )
            == QMessageBox.StandardButton.Yes
        ):
            try:
                self.queue.forget(t)
            except ERRORS as exc:
                self.error(exc)
            self.update_queue()

    def tick(self):
        changed = self.queue.poll()
        self.render()
        if changed:
            self.store.rescan(background=True)
        if not self.queue.session:
            self.timer.stop()

    def render(self):
        old = self.selected()
        self.view.blockSignals(True)
        self.view.clear()
        active = 0
        for t in self.queue.tasks.values():
            if t.handle is not None and not t.paused:
                active += 1
            pct = f"{100 * t.done / t.total:.1f} %" if t.total else "—"
            speed = tr("{0} МиБ/с", f"{t.speed / 1048576:.2f}") if t.speed else "—"
            row = QTreeWidgetItem([t.name, pct, speed, remaining(t), t.state])
            row.setData(0, ROLE, t.key)
            row.setToolTip(0, str(t.folder))
            row.setToolTip(4, t.state)
            self.view.addTopLevelItem(row)
            if t is old:
                self.view.setCurrentItem(row)
        if self.view.currentItem() is None:
            self.view.setCurrentItem(self.view.topLevelItem(0))
        self.view.blockSignals(False)
        self.selection()
        self.show_space()
        self.store.download.setText(
            tr("Загрузки · {0}", active) if active else tr("Загрузки")
        )
