"""Interactive disk usage and verified inter-drive transfers."""

import time
from functools import partial

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QSplitter,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import bridge_client
import storage
from appearance import MINT, DataTable, icon, label
from console_ui import Job, button, confirm, plain, size_text
from diagnostics import GAP
from i18n import tr

COLORS = {
    storage.GAMES: MINT,
    "DLC": "#79bafa",
    "TU": "#c4a4ff",
    storage.SAVES: "#f5cf7a",
    storage.TRASH: "#ff968c",
    storage.TEMP: "#e5a5d4",
    storage.OTHER: "#8da3b8",
    storage.FREE: "#405365",
}


class Usage(QWidget):
    """The full bar represents known bytes only when capacity is unavailable."""

    selected = Signal(str)

    def __init__(self):
        super().__init__()
        self.values = {}
        self.regions = []
        self.setMouseTracking(True)
        self.setFixedHeight(72)

    def paintEvent(self, event):
        painter = QPainter(self)
        self.regions = []
        offset = 0
        total = sum(self.values.values())
        painter.fillRect(0, 0, self.width(), 14, QColor("#24323f"))
        columns = 4 if len(self.values) > 6 else 3
        for i, (key, value) in enumerate(self.values.items()):
            x = i % columns * self.width() // columns
            y = 21 + i // columns * 25
            area = QRect(x, y, self.width() // columns, 24)
            start = round(offset * self.width() / max(total, 1))
            offset += value
            end = round(offset * self.width() / max(total, 1))
            bar = QRect(start, 0, end - start, 14)
            color = QColor(COLORS[key])
            painter.fillRect(bar, color)
            painter.fillRect(x, y + 8, 8, 8, color)
            painter.setPen(QColor("#cddbe7"))
            text = f"{key}   {size_text(value)}"
            painter.drawText(
                area.adjusted(14, 0, -2, 0),
                Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(
                    text, Qt.TextElideMode.ElideRight, area.width() - 16
                ),
            )
            self.regions.extend([(area, key), (bar, key)])

    def hit(self, event):
        return next(
            (
                k
                for rect, k in self.regions
                if rect.contains(event.position().toPoint())
            ),
            None,
        )

    def mouseMoveEvent(self, event):
        key = self.hit(event)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if key else Qt.CursorShape.ArrowCursor
        )
        self.setToolTip(f"{key} · {size_text(self.values[key])}" if key else "")

    def mousePressEvent(self, event):
        if (key := self.hit(event)) and event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(key)


def rectangles(entries, area):
    """Split near half the bytes, always along the longer axis."""
    if len(entries) == 1:
        yield area, entries[0]
        return
    total = sum(s for s, _ in entries)
    subtotal = entries[0][0]
    split = 1
    while split < len(entries) - 1 and subtotal < total / 2:
        subtotal += entries[split][0]
        split += 1
    a, b = QRect(area), QRect(area)
    if area.width() >= area.height():
        a.setWidth(round(area.width() * subtotal / total))
        b.setLeft(a.right() + 1)
    else:
        a.setHeight(round(area.height() * subtotal / total))
        b.setTop(a.bottom() + 1)
    yield from rectangles(entries[:split], a)
    yield from rectangles(entries[split:], b)


class GameMap(QWidget):
    selected = Signal(int)

    def __init__(self):
        super().__init__()
        self.items = []
        self.active = -1
        self.regions = []
        self.setMouseTracking(True)
        self.setMinimumWidth(210)
        self.setAccessibleName(tr("Карта пакетов по размеру"))

    def paintEvent(self, event):
        painter = QPainter(self)
        entries = [
            (item.size, i) for i, item in enumerate(self.items[:30]) if item.size
        ]
        tail = sum(x.size for x in self.items[30:])
        if tail:
            entries.append((tail, -1))
        self.regions = list(rectangles(entries, self.rect())) if entries else []
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for rect, (size, i) in self.regions:
            rect = rect.adjusted(2, 2, -2, -2)
            if rect.isEmpty():
                continue
            item = self.items[i] if i >= 0 else None
            key = storage.category(item) if item else storage.OTHER
            color = QColor(COLORS[key] if not item or not item.issue else "#ff968c")
            selected = i >= 0 and i == self.active
            painter.setBrush(color if selected else color.darker(275 + i % 4 * 39))
            painter.setPen(color if selected else color.darker(200))
            painter.drawRoundedRect(rect, 5, 5)
            if rect.width() < 45 or rect.height() < 20:
                continue
            painter.setPen(QColor("#09231e" if selected else "#e2eff7"))
            name = item.name if item else tr("Ещё {0}", len(self.items) - 30)
            title = painter.fontMetrics().elidedText(
                name, Qt.TextElideMode.ElideRight, rect.width() - 12
            )
            flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
            inner = rect.adjusted(4, 2, -4, -2)
            full = name + "\n" + size_text(size)
            bounds = painter.fontMetrics().boundingRect(inner, flags, full)
            if bounds.width() <= inner.width() and bounds.height() <= inner.height():
                painter.drawText(inner, flags, full)
            else:
                if rect.height() > 45 and rect.width() > 85:
                    title += "\n" + size_text(size)
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, title)

    def hit(self, event):
        return next(
            (i for r, (_, i) in self.regions if r.contains(event.position().toPoint())),
            -1,
        )

    def mouseMoveEvent(self, event):
        index = self.hit(event)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if index >= 0
            else Qt.CursorShape.ArrowCursor
        )
        self.setToolTip("")
        if index >= 0:
            item = self.items[index]
            self.setToolTip(f"{item.name} · {item.kind} · {size_text(item.size)}")

    def mousePressEvent(self, event):
        index = self.hit(event)
        if index >= 0 and event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(index)


class Storage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.main, self.files = window, window.files
        self.worker = None
        self.completed = ""
        self.moving = False
        self.disks, self.errors = {}, []
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        top = QHBoxLayout()
        box.addLayout(top)
        self.scan_button = button(top, tr("Сканировать Xbox"), self.scan, "primary")
        self.scan_button.setIcon(icon("refresh", "#0c281d"))
        self.source = QComboBox()
        self.source.setAccessibleName(tr("Источник данных о свободном месте"))
        self.source.addItems([tr("Только FTP"), "FTP + XBDM", "FTP + XMBridge"])
        self.source.setToolTip(
            tr(
                "XMBridge v1 запрашивает место через служебный файл Hdd1/XMBridge/request.bin. Требуется установленный плагин."
            )
        )
        top.addWidget(self.source)
        self.ping = button(top, tr("Проверить связь"), self.probe)
        self.ping.setVisible(False)
        self.source.currentIndexChanged.connect(self.source_changed)
        top.addStretch()
        button(
            top, tr("Настроить FTP"), lambda: window.tabs.setCurrentWidget(self.files)
        ).setIcon(icon("link"))
        self.log = button(top, tr("Журнал"), self.report)
        self.panel = QFrame()
        self.panel.setObjectName("panel")
        box.addWidget(self.panel)
        card = QVBoxLayout(self.panel)
        card.setContentsMargins(16, 10, 16, 10)
        row = QHBoxLayout()
        card.addLayout(row)
        self.drive = QComboBox()
        self.drive.setAccessibleName(tr("Исходный диск"))
        row.addWidget(self.drive)
        self.summary = label("", "reading")
        row.addWidget(self.summary, 1)
        self.usage = Usage()
        card.addWidget(self.usage)
        self.filters = QFrame()
        filters = QHBoxLayout(self.filters)
        filters.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.filters)
        self.group = QComboBox()
        self.group.addItems([tr("Все пакеты"), storage.GAMES, "DLC", "TU"])
        filters.addWidget(self.group)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(tr("Название, Title ID или путь"))
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        filters.addWidget(self.search, 1)
        self.count = label("")
        filters.addWidget(self.count)
        button(
            filters, tr("Корзина"), lambda: self.choose(storage.TRASH), "quiet"
        ).setIcon(icon("cleanup"))
        self.table = DataTable()
        self.table.setHeaderLabels([tr("Игра или пакет"), tr("Тип"), tr("Размер")])
        self.table.setRootIsDecorated(False)
        self.table.header().setStretchLastSection(False)
        self.table.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 68)
        self.table.setColumnWidth(2, 110)
        self.table.setMinimumWidth(300)
        self.map = GameMap()
        split = QSplitter()
        split.addWidget(self.map)
        split.addWidget(self.table)
        split.setSizes([410, 550])
        split.setChildrenCollapsible(False)
        box.addWidget(split, 1)
        self.detail = plain()
        self.detail.setMaximumHeight(42)
        box.addWidget(self.detail)
        bottom = QHBoxLayout()
        box.addLayout(bottom)
        self.to = label(tr("Куда"), "reading")
        bottom.addWidget(self.to)
        self.destination = QComboBox()
        self.destination.setAccessibleName(tr("Диск назначения"))
        bottom.addWidget(self.destination)
        self.game_path = QLineEdit()
        self.game_path.setAccessibleName(tr("Папка игр"))
        self.game_path.setPlaceholderText(tr("Авто или Games/Racing"))
        self.game_path.setClearButtonEnabled(True)
        self.game_path.setToolTip(
            tr(
                "Папка GOD и XEX на выбранном диске Xbox. Нестандартные пути могут не отображаться после сканирования."
            )
        )
        bottom.addWidget(self.game_path, 1)
        self.available = label("")
        bottom.addWidget(self.available, 1)
        self.copy = button(bottom, tr("Копировать"), lambda: self.start(False))
        self.move = button(bottom, tr("Перенести"), lambda: self.start(True), "primary")
        self.status = plain()
        self.status.setObjectName("muted")
        self.status.setMaximumHeight(46)
        box.addWidget(self.status)
        self.usage.selected.connect(self.choose)
        self.drive.currentIndexChanged.connect(self.render)
        self.search.textChanged.connect(self.populate)
        self.group.currentIndexChanged.connect(self.populate)
        self.table.currentItemChanged.connect(self.selection)
        self.destination.currentIndexChanged.connect(self.game_path.clear)
        self.destination.currentIndexChanged.connect(self.selection)
        self.game_path.textChanged.connect(self.selection)
        self.map.selected.connect(
            lambda i: self.table.setCurrentItem(self.table.topLevelItem(i))
        )
        window.maintenance.storage_changed.connect(self.invalidate)
        self.invalidate()

    def report(self):
        self.main.maintenance.show_text(
            tr("Журнал накопителей"), "\n".join(self.errors)
        )

    def message(self, text):
        self.status.setToolTip(text)
        self.status.setText(text[:220])

    def invalidate(self):
        self.update_disks({}, [])
        self.message(
            tr(
                "Сканирование читает список файлов и заголовки игр. Сохранения учитываются только по размеру."
            )
        )

    def update_disks(self, disks, errors):
        current = self.drive.currentText()
        self.disks, self.errors = disks, errors
        self.drive.blockSignals(True)
        self.drive.clear()
        self.drive.addItems(sorted(disks))
        self.drive.setCurrentText(current)
        self.drive.blockSignals(False)
        self.log.setText(tr("Журнал · {0}", len(errors)) if errors else tr("Журнал"))
        self.log.setEnabled(bool(errors))
        self.render()

    def choose(self, key):
        if key == storage.TRASH:
            p = self.main.maintenance
            p.search.clear()
            p.filter.setCurrentIndex(5)
            p.render()
            self.main.tabs.setCurrentWidget(p)
        elif key in (storage.GAMES, "DLC", "TU"):
            self.search.clear()
            self.group.setCurrentText(
                key if self.group.currentText() != key else tr("Все пакеты")
            )
        else:
            self.message(
                {
                    storage.OTHER: tr(
                        "Прочее включает системные файлы, нераспознанные папки и разницу в учёте места."
                    ),
                    storage.FREE: tr(
                        "Оценка свободного места на момент сканирования. Перед записью программа повторит запрос."
                    ),
                    storage.SAVES: tr(
                        "Открой «Копии сохранений» для резервного копирования. Перенос игр не затрагивает сохранения."
                    ),
                    storage.TEMP: tr(
                        "Временные файлы в папках XMTransfer и XMRepair. Их можно осмотреть в «Файлах Aurora»."
                    ),
                }[key]
            )

    def render(self):
        disk = self.disks.get(self.drive.currentText())
        for widget in (
            self.panel,
            self.filters,
            self.to,
            self.destination,
            self.game_path,
            self.copy,
            self.move,
            self.available,
            self.detail,
        ):
            widget.setVisible(bool(disk))
        self.destination.clear()
        if disk:
            self.usage.values = disk.usage()
            self.usage.update()
            if disk.capacity:
                total, free = disk.capacity
                self.summary.setText(
                    tr(
                        "Занято {0} из {1}   ·   Свободно {2}",
                        size_text(total - free),
                        size_text(total),
                        size_text(free),
                    )
                )
            else:
                self.summary.setText(
                    tr(
                        "Найдено {0}   ·   Ёмкость и свободное место неизвестны",
                        size_text(sum(self.usage.values.values())),
                    )
                )
            self.destination.addItems(sorted(set(self.disks) - {disk.name}))
        self.populate()

    def populate(self):
        self.table.clear()
        disk = self.disks.get(self.drive.currentText())
        rows = []
        if disk:
            q = self.search.text().strip().casefold()
            for item in disk.items:
                if (
                    self.group.currentIndex()
                    and storage.category(item) != self.group.currentText()
                ):
                    continue
                if (
                    q
                    in f"{item.name} {item.title} {item.caption} {item.location}".casefold()
                ):
                    rows.append(item)
        rows.sort(key=lambda i: -i.size)
        if disk:
            self.table.empty_state(
                "database",
                tr("Нет подходящих пакетов"),
                tr("Проверь фильтры и журнал сканирования"),
            )
        else:
            self.table.empty_state(
                "database",
                tr("Карта накопителей Xbox"),
                tr("Открой Aurora и нажми «Сканировать Xbox»"),
            )
        self.map.items = rows
        self.map.setVisible(any(x.size for x in rows))
        self.count.setText(
            tr("{0} шт.  ·  {1}", len(rows), size_text(sum(x.size for x in rows)))
        )
        for item in rows:
            text = item.name + (
                " · " + item.caption
                if item.caption and item.caption != item.name
                else ""
            )
            row = QTreeWidgetItem(
                [("⚠  " if item.issue else "") + text, item.kind, size_text(item.size)]
            )
            row.setForeground(1, QColor(COLORS[storage.category(item)]))
            row.setToolTip(0, item.location + "\n" + (item.issue or item.note))
            self.table.addTopLevelItem(row)
        self.selection()

    def selected(self):
        return self.map.items[self.map.active] if self.map.active >= 0 else None

    def selection(self):
        self.map.active = (
            self.table.indexOfTopLevelItem(self.table.currentItem())
            if self.table.currentItem()
            else -1
        )
        self.map.update()
        item = self.selected()
        disk = self.disks.get(self.destination.currentText())
        self.game_path.setEnabled(
            bool(item and disk and item.kind in ("GOD", "XEX") and not self.worker)
        )
        ok = False
        self.available.setText(
            tr("Подключи второй диск")
            if not disk
            else tr("Свободное место неизвестно")
            if not disk.capacity
            else tr("Свободно ") + size_text(disk.capacity[1])
        )
        info = tr(
            "Выбери пакет на карте или в списке. Площадь плитки зависит от размера."
        )
        if item:
            info = item.issue or item.location
            if disk and not item.issue:
                try:
                    dest = storage.target(item, disk.name, self.game_path.text())
                    info += "  →  " + dest.location
                    if self.source.currentIndex() == 2 and not disk.capacity:
                        info = tr(
                            "Нет данных XMBridge. Проверь связь и повтори сканирование или выбери «Только FTP»."
                        )
                    elif disk.capacity and item.size > disk.capacity[1]:
                        info = tr("Недостаточно места на ") + disk.name
                    else:
                        ok = True
                except ValueError as exc:
                    info = str(exc)
        self.detail.setText(info)
        self.detail.setToolTip(info)
        for b in self.copy, self.move:
            b.setEnabled(ok and not self.worker)

    def source_changed(self):
        bridge = self.source.currentIndex() == 2
        self.ping.setVisible(bridge)
        self.invalidate()
        if bridge:
            self.message(
                tr(
                    "Для запроса обновляется только Hdd1/XMBridge/request.bin. Нужен плагин XMBridge v1 и доступ FTP на запись."
                )
            )

    def probe(self):
        self.completed = ""
        self.run("verify", bridge_client.probe)

    def scan_disks(self):
        mode = self.source.currentIndex()
        self.run("scan", partial(storage.inventory, bridge=mode == 2), mode == 1)

    def scan(self):
        if self.worker:
            self.worker.requestInterruption()
            self.scan_button.setEnabled(False)
            self.message(tr("Остановка после текущей операции…"))
            return
        self.completed = ""
        self.scan_disks()

    def start(self, move):
        item = self.selected()
        disk = self.disks.get(self.destination.currentText())
        if not item or not disk or self.worker:
            return
        game_path = self.game_path.text()
        dest = storage.target(item, disk.name, game_path)
        text = f"{item.name} · {item.kind} · {size_text(item.size)}\n{item.location}\n→ {dest.location}\n\n"
        text += (
            tr("Переносится только выбранный пакет. Сохранения останутся на месте.\n")
            if move
            else tr("Копируется только выбранный пакет. Исходник останется на месте.\n")
        )
        text += (
            tr("Понадобится до ")
            + size_text(max(s for _, s in item.tree))
            + tr(" во временной папке ПК.\n")
        )
        if self.source.currentIndex() == 2 and not disk.capacity:
            self.message(
                tr("Нет ответа XMBridge. Повтори сканирование или выбери «Только FTP».")
            )
            return
        if not disk.capacity:
            text += tr("Проверь вручную, что на {0} достаточно места.\n", disk.name)
        if move:
            text += tr(
                "После сверки SHA-256 исходник попадёт в корзину. Место освободится после её очистки."
            )
        if confirm(
            self,
            tr("Перенести") if move else tr("Копировать"),
            text,
            "\n".join(n for n, _ in item.tree),
        ):
            self.moving = move
            self.run(
                "transfer",
                partial(
                    storage.transfer,
                    bridge=disk.provider == "XMBridge",
                    game_path=game_path,
                ),
                self.main.maintenance.root,
                item,
                disk.name,
                move,
                disk.provider == "XBDM" and bool(disk.capacity),
            )

    def run(self, kind, operation, *args):
        if self.main.udp_only:
            return
        if self.worker or self.files.worker or not self.files.isEnabled():
            self.message(tr("Дождись завершения операции FTP."))
            return
        settings = self.files.credentials()
        if not all(settings) or settings[0] != self.main.ip:
            self.message(tr("В разделе «Файлы Aurora» введи FTP-данные этой Xbox."))
            return
        if kind == "transfer":
            if self.main.store.server:
                self.message(tr("Сначала останови раздачу в «Магазине»."))
                return
            if (
                self.main.last
                and time.time() - self.main.last < GAP
                and self.main.title != "Aurora"
                and self.main.title_id
            ):
                self.message(tr("Выйди из игры и открой Aurora."))
                return
        self.worker = self.files.worker = Job(kind, partial(operation, settings, *args))
        self.files.controls()
        self.main.maintenance.remote.setEnabled(False)
        self.scan_button.setText(tr("Остановить"))
        self.selection()
        for w in (
            self.source,
            self.ping,
            self.panel,
            self.filters,
            self.destination,
            self.game_path,
            self.table,
            self.map,
        ):
            w.setEnabled(False)
        self.message(tr("Подключение к Xbox…"))
        self.worker.progress.connect(self.progress)
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def progress(self, text):
        if text.startswith(tr("Завершение ·")):
            self.scan_button.setEnabled(False)
        self.message(self.completed + text)

    def finished(self):
        job = self.worker
        self.worker = self.files.worker = None
        job.deleteLater()
        self.files.controls()
        self.main.maintenance.remote.setEnabled(True)
        self.scan_button.setText(tr("Сканировать Xbox"))
        self.scan_button.setEnabled(True)
        for w in (
            self.source,
            self.ping,
            self.panel,
            self.filters,
            self.destination,
            self.game_path,
            self.table,
            self.map,
        ):
            w.setEnabled(True)
        if job.kind == "transfer":
            self.main.maintenance.invalidate()
        if job.kind == "verify":
            if job.error:
                self.message(job.error)
            else:
                report = job.result
                summary = " · ".join(
                    tr("{0} свободно {1}", n, size_text(free))
                    for n, (_, free) in report.disks.items()
                )
                self.message(
                    tr("XMBridge v1 · ответ №{0} · ", report.sequence)
                    + (summary or tr("Нет доступных накопителей"))
                )
                self.main.maintenance.show_text(
                    tr("Проверка XMBridge"),
                    self.status.text()
                    + "\n\n"
                    + "\n".join(
                        f"{name} · {error}" for name, error in report.errors.items()
                    ),
                )
            return
        if job.error:
            self.update_disks({}, [job.error])
            self.message(self.completed + job.error + tr(" · Повтори сканирование."))
        elif job.kind == "scan":
            self.update_disks(*job.result)
            notice = tr("Есть замечания. Подробности в журнале.") if self.errors else ""
            self.message(
                (self.completed + notice) or tr("Карта готова. Выбери игру или пакет.")
            )
        else:
            self.main.maintenance.message(
                tr("Содержимое дисков изменилось. Повтори сканирование.")
            )
            self.completed = (
                tr("Копия на {0} проверена по SHA-256. ", job.result.folder[0])
                + (
                    tr("Исходник в корзине. ")
                    if self.moving
                    else tr("Исходник сохранён. ")
                )
                + tr("Обнови каталог Aurora. ")
            )
            self.scan_disks()
            self.message(self.completed + tr("Обновляю карту…"))
