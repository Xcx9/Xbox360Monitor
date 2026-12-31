"""Offline gallery for the console's Aurora catalog and the monitor's own sessions."""

import sqlite3
from html import escape
from pathlib import Path

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from appearance import MINT, icon, label
from catalog import load_catalog, save_catalog
from chart import stamp
from games import playtime
from i18n import tr
from review import duration
from Xbox360 import explain, load_settings
from XboxTemp import SENSORS

ROLE = Qt.ItemDataRole.UserRole
CENTER = Qt.AlignmentFlag.AlignCenter


class Artwork(QStyledItemDelegate):
    def __init__(self, library):
        super().__init__(library)
        self.library = library
        self.fallback = icon("games", MINT, 44)

    def sizeHint(self, option, index):
        return self.library.shelf.gridSize()

    def paint(self, p, option, index):
        key = index.data(ROLE)
        game = self.library.entries[key]
        group = self.library.stats.get(key, [])
        hot = option.state & (
            QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver
        )
        p.save()
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        area = option.rect.adjusted(5, 4, -5, -6)
        p.setPen(QColor(MINT if hot else "#2b3441"))
        p.setBrush(QColor("#1a322f" if hot else "#161c25"))
        p.drawRoundedRect(area, 10, 10)
        image = area.adjusted(7, 7, -7, -53)
        pix = self.library.covers.get(key, fetch=False)
        if pix:
            dest = QRect(image)
            dest.setSize(
                pix.size().scaled(image.size(), Qt.AspectRatioMode.KeepAspectRatio)
            )
            dest.moveCenter(image.center())
            clip = QPainterPath()
            clip.addRoundedRect(dest.toRectF(), 5, 5)
            p.save()
            p.setClipPath(clip)
            p.drawPixmap(dest, pix)
            p.restore()
        else:
            self.fallback.paint(
                p,
                image.adjusted(
                    (image.width() - 40) // 2,
                    (image.height() - 40) // 2,
                    -(image.width() - 40) // 2,
                    -(image.height() - 40) // 2,
                ),
            )
            p.setPen(QColor("#9aabbe"))
            p.drawText(image.adjusted(0, 65, 0, 0), CENTER, key)
        font = option.font
        for line, value in enumerate(
            (
                game.name,
                duration(playtime(group)) + "  ·  " + str(len(group)) + tr(" зап.")
                if group
                else "  ·  ".join(filter(None, [game.released[:4], game.publisher]))
                or game.key,
            )
        ):
            font.setBold(line == 0)
            font.setPixelSize(13 if line == 0 else 12)
            p.setFont(font)
            p.setPen(QColor("#f1f5fa" if not line else MINT if group else "#9aabbe"))
            r = QRect(
                area.x() + 9, area.bottom() - 48 + line * 21, area.width() - 18, 21
            )
            p.drawText(
                r,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                QFontMetrics(font).elidedText(
                    value, Qt.TextElideMode.ElideRight, r.width()
                ),
            )
        p.restore()


class Shelf(QListWidget):
    def __init__(self):
        super().__init__()
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setStyleSheet("QListWidget{background:transparent;border:none}")
        self.setGridSize(QSize(155, 242))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(100, self.viewport().width() - 3)
        cell = width // max(1, width // 150)
        size = QSize(cell, int((cell - 24) * 1.37) + 70)
        if self.gridSize() != size:
            self.setGridSize(size)


class Library(QWidget):
    manage = Signal(str)
    configure = Signal()
    jump_to = Signal(float)

    def __init__(self, ip, files, covers, udp_only):
        super().__init__()
        self.ip, self.files, self.covers, self.udp_only = ip, files, covers, udp_only
        self.db = None
        self.entries = {}
        self.synced = None
        self.stats = {}
        self.busy = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setPlaceholderText(tr("Название, издатель или Title ID"))
        bar.addWidget(self.search, 1)
        self.order = QComboBox()
        self.order.addItems(
            [
                tr("По названию"),
                tr("По времени игры"),
                tr("Недавние запуски"),
                tr("По дате в Aurora"),
            ]
        )
        bar.addWidget(self.order)
        self.refresh = QPushButton(tr("Обновить по FTP"))
        self.refresh.setObjectName("primary")
        self.refresh.setToolTip(tr("Чтение content.db по параметрам из «Файлы Aurora»"))
        self.refresh.clicked.connect(lambda: self.fetch(files.credentials()))
        self.choose = QPushButton(tr("Из файла…"))
        self.choose.setToolTip(tr("Разовый запрос по файлу с реквизитами FTP"))
        self.choose.clicked.connect(self.choose_config)
        for button in (self.refresh, self.choose):
            bar.addWidget(button)
            button.setVisible(not udp_only)
        layout.addLayout(bar)
        self.status = label("", "muted")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.shelf = Shelf()
        self.shelf.setItemDelegate(Artwork(self))
        layout.addWidget(self.shelf, 1)
        self.empty = label("", "heading")
        self.empty.setAlignment(CENTER)
        self.empty.setWordWrap(True)
        self.blank = QWidget()
        center = QVBoxLayout(self.blank)
        center.addStretch()
        center.addWidget(self.empty)
        self.setup = QPushButton(tr("Настроить FTP"))
        self.setup.clicked.connect(self.configure.emit)
        self.setup.setIcon(icon("link"))
        center.addWidget(self.setup, 0, CENTER)
        center.addStretch()
        layout.addWidget(self.blank, 1)
        self.search.textChanged.connect(self.render)
        self.order.currentIndexChanged.connect(self.render)
        self.shelf.itemActivated.connect(self.details)
        self.shelf.itemClicked.connect(self.details)
        covers.ready.connect(self.art_ready)
        files.catalog_ready.connect(self.received)
        self.render()

    def art_ready(self, key):
        if key in self.entries:
            self.shelf.viewport().update()

    def attach(self, db):
        self.db = db
        games, self.synced = load_catalog(db, self.ip)
        self.entries = {game.key: game for game in games}
        self.render()

    def choose_config(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Параметры FTP для библиотеки"), str(Path.home())
        )
        if path:
            try:
                self.fetch(load_settings(path))
            except (OSError, ValueError):
                self.status.setText(
                    tr("Проверь файл с параметрами IP, Port, Login и Password.")
                )

    def fetch(self, settings):
        if self.udp_only or self.busy:
            return
        if settings[0].strip() != self.ip:
            self.status.setText(tr("Выбери параметры FTP для {0}.", self.ip))
            return
        if self.files.worker or not self.files.isEnabled():
            self.status.setText(tr("FTP занят. Дождись завершения текущей операции."))
            return
        self.busy = True
        self.refresh.setDisabled(True)
        self.choose.setDisabled(True)
        self.status.setText(tr("Чтение каталога Aurora…"))
        self.files.start(None, settings=settings, catalog=True)

    def received(self, result):
        self.busy = False
        self.refresh.setEnabled(True)
        self.choose.setEnabled(True)
        if isinstance(result, Exception):
            self.status.setText(tr("Каталог не обновлён. ") + explain(result))
            return
        try:
            if self.db is None:
                raise sqlite3.Error()
            self.synced = save_catalog(self.db, self.ip, result)
        except sqlite3.Error:
            self.status.setText(
                tr("Не удалось сохранить каталог в SQLite. Проверь доступ к базе.")
            )
            return
        self.entries = {game.key: game for game in result}
        self.render()
        self.load_art()

    def load_art(self):
        if self.isVisible() and self.covers.online and not self.udp_only:
            self.covers.prefetch(self.entries)

    def update_stats(self, runs):
        self.stats = {}
        for run in runs:
            if run.key in self.entries:
                self.stats.setdefault(run.key, []).append(run)
        if self.order.currentIndex() in (1, 2):
            self.render(update_status=False)
        else:
            self.shelf.viewport().update()

    def render(self, *, update_status=True):
        text = self.search.text().strip().casefold()
        games = sorted(
            (
                g
                for g in self.entries.values()
                if text in f"{g.name} {g.key} {g.publisher} {g.developer}".casefold()
            ),
            key=lambda g: g.name.casefold().lstrip("["),
        )
        mode = self.order.currentIndex()
        if mode == 1:
            games.sort(key=lambda g: playtime(self.stats.get(g.key, [])), reverse=True)
        if mode == 2:
            games.sort(
                key=lambda g: self.stats[g.key][-1].start if g.key in self.stats else 0,
                reverse=True,
            )
        if mode == 3:
            games.sort(key=lambda g: g.released, reverse=True)
        keys = [g.key for g in games]
        if keys != [self.shelf.item(i).data(ROLE) for i in range(self.shelf.count())]:
            self.shelf.clear()
            for g in games:
                item = QListWidgetItem()
                item.setData(ROLE, g.key)
                item.setData(Qt.ItemDataRole.AccessibleTextRole, g.name)
                item.setToolTip(escape(g.name) + "  ·  " + g.key)
                self.shelf.addItem(item)
        self.shelf.viewport().update()
        self.shelf.setVisible(bool(games))
        self.blank.setVisible(not games)
        self.setup.setVisible(not self.entries and not self.udp_only)
        self.empty.setText(
            tr("Ничего не найдено")
            if self.entries
            else tr("Библиотека пуста\nЗапусти без --udp-only для загрузки каталога.")
            if self.udp_only
            else tr(
                "Открой Aurora на Xbox и нажми «Обновить по FTP».\nЕсли подключаешься впервые, укажи данные консоли."
            )
        )
        if update_status and not self.busy:
            self.status.setText(
                tr(
                    "Игр  {0} из {1}    •    Записей Aurora  {2}    •    Обновлено {3}    •    Нажми на обложку для подробностей",
                    len(games),
                    len(self.entries),
                    sum(g.entries for g in self.entries.values()),
                    stamp(self.synced, "%d.%m.%Y  %H:%M"),
                )
                if self.synced
                else tr(
                    "Каталог Aurora сохраняется на ПК и доступен без подключения к консоли."
                )
            )

    def details(self, item):
        if getattr(self, "dialog", None) is not None:
            return
        key = item.data(ROLE)
        game = self.entries[key]
        group = self.stats.get(key, [])
        self.dialog = d = QDialog(self)
        d.setWindowTitle(tr("Библиотека · ") + game.name)
        d.setStyleSheet(
            "QDialog {background:#11161e} QTextBrowser {background:#161c25;border:1px solid #29313e;border-radius:9px;padding:9px}"
        )
        d.resize(710, 437)
        layout = QVBoxLayout(d)
        title = label(game.name, "title")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        layout.addWidget(title)
        line = QHBoxLayout()
        line.setSpacing(18)
        art = QLabel()
        art.setFixedSize(219, 300)
        art.setAlignment(CENTER)

        def fill(changed):
            if changed == key:
                pix = self.covers.get(key)
                art.setPixmap(
                    pix.scaled(
                        art.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    if pix
                    else icon("games", MINT, 52).pixmap(52, 52)
                )

        self.covers.ready.connect(fill)
        fill(key)
        line.addWidget(art, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        for field, value in (
            ("Title ID", key),
            (tr("Издатель"), game.publisher),
            (tr("Разработка"), game.developer),
            (tr("Дата в Aurora"), game.released),
            (
                tr("Диски в каталоге"),
                game.discs if game.entries > 1 or game.discs != "1" else "",
            ),
        ):
            if value:
                widget = QLabel(
                    f"<span style='color:#9caabe'>{field}</span>　{escape(value)}"
                )
                widget.setWordWrap(True)
                col.addWidget(widget)
        description = QTextBrowser()
        description.setPlainText(
            game.description or tr("Aurora не содержит описания этой игры.")
        )
        col.addWidget(description, 1)
        if group:
            stats = label(
                tr(
                    "Запусков  {0}    •    Время  {1}    •    {2}",
                    len(group),
                    duration(playtime(group)),
                    stamp(group[-1].start, "%d.%m.%y %H:%M"),
                ),
                "activity",
            )
            col.addWidget(stats)
            temps = label(
                tr("Пики в °C    ")
                + "    ".join(
                    f"{n} {max(r.peaks[i] for r in group):.1f}"
                    for i, n in enumerate(SENSORS)
                ),
                "small",
            )
            temps.setWordWrap(True)
            col.addWidget(temps)
        else:
            col.addWidget(
                label(tr("Монитор ещё не записал запусков этой игры."), "muted")
            )
        line.addLayout(col, 1)
        layout.addLayout(line, 1)
        row = QHBoxLayout()
        row.addStretch()
        if group:
            graph = QPushButton(tr("График последнего запуска"))
            graph.clicked.connect(d.accept)
            row.addWidget(graph)
        close = QPushButton(tr("Закрыть"))
        close.clicked.connect(d.reject)
        if not self.udp_only:
            manage = QPushButton(tr("Управление игрой"))
            manage.setIcon(icon("shield", MINT))
            manage.clicked.connect(d.reject)
            manage.clicked.connect(lambda: self.manage.emit(key))
            row.addWidget(manage)
        row.addWidget(close)
        layout.addLayout(row)

        def done(result):
            self.covers.ready.disconnect(fill)
            self.dialog = None
            d.deleteLater()
            if result and group:
                self.jump_to.emit(group[-1].start)

        d.finished.connect(done)
        d.open()
