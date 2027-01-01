"""Xbox 360 Monitor — live DashLaunch broadcast, history and Aurora files."""

import sqlite3
import sys
import time
from collections import deque

from PySide6.QtCore import ClassInfo, QDateTime, QObject, QRect, Qt, QTimer, Slot
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtNetwork import QAbstractSocket, QHostAddress, QUdpSocket
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from appearance import ASSETS, MINT, STYLE, Banner, Sidebar, Trend, glyph, icon, label
from backup_ui import Backups
from chart import COLORS, GAP, Chart, stamp
from console_config import saved_ip, saved_port
from console_ui import Maintenance
from cover_ui import CoverWindow
from covers import Covers
from diagnostics import Diagnostics
from files import Files
from games import Games
from history import History, database_path
from i18n import other_language, save_language, tr
from library import Library
from monitor_updates import VERSION
from monitor_updates import start as start_updates
from navigation import Navigator, Segments, shortcut
from plugin_ui import Plugins
from review import Review, duration
from specs import Specifications
from starts import Starts
from storage_ui import Storage
from store_ui import Store
from theme_ui import Themes
from tray import Tray
from udp_ui import UdpSetup
from Xbox360 import DEFAULT
from XboxTemp import FAN_HINT, PORT, SENSORS, Telemetry, decode, metadata


def panel():
    frame = QFrame()
    frame.setObjectName("panel")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 11, 16, 11)
    layout.setSpacing(6)
    return frame, layout


APP_ID = "xbox360monitor"
BUS_NAME = "org.xbox360monitor.Monitor"


@ClassInfo(**{"D-Bus Interface": BUS_NAME})
class Launcher(QObject):
    """Only expose window activation on the user's session bus."""

    @Slot()
    def activate(self):
        window = self.parent()
        if window.isMinimized():
            window.showNormal()
        else:
            window.show()
        window.raise_()
        window.activateWindow()


def gamepad():
    icon = QPixmap(48, 48)
    icon.fill(Qt.GlobalColor.transparent)
    p = QPainter(icon)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#243e30"))
    p.drawRoundedRect(0, 0, 48, 48, 12, 12)
    p.setPen(
        QPen(QColor(COLORS[0]), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    )
    shape = QPainterPath()
    shape.moveTo(16, 14)
    shape.lineTo(32, 14)
    shape.cubicTo(39, 14, 39, 24, 40, 30)
    shape.cubicTo(41, 36, 36, 37, 32, 32)
    shape.lineTo(29, 29)
    shape.lineTo(19, 29)
    shape.lineTo(16, 32)
    shape.cubicTo(12, 37, 7, 36, 8, 30)
    shape.cubicTo(9, 24, 9, 14, 16, 14)
    p.drawPath(shape)
    p.drawLine(14, 22, 20, 22)
    p.drawLine(17, 19, 17, 25)
    p.drawEllipse(28, 22, 1, 1)
    p.drawEllipse(32, 19, 1, 1)
    p.end()
    return icon


class Pages(QTabWidget):
    """Only the current page needs to fit under the dashboard's expanded sensors."""

    def minimumSizeHint(self):
        page = self.currentWidget()
        return page.minimumSizeHint() if page else super().minimumSizeHint()


class Window(QWidget):
    def __init__(
        self,
        path=None,
        ip=DEFAULT[0],
        port=PORT,
        settings=DEFAULT,
        *,
        udp_only=False,
        start_store=False,
    ):
        super().__init__()
        self.ip, self.port = ip, port
        self.udp_only = udp_only
        self.telemetry = Telemetry()
        self.sender = ""
        self.path = path or database_path()
        self.history = None
        self.last = self.interval = None
        self.analysis = Diagnostics()
        self.title = ""
        self.title_id = ""
        self.tray = None
        self.was_online = False
        self.peaks = [None] * 4
        self.udp_error = ""
        self.invalid = ""
        self.rows, self.marks = deque(), deque()
        self.setObjectName("root")
        self.setWindowTitle(
            "Xbox 360 Monitor" + (tr(" · Только UDP") if udp_only else "")
        )
        screen = self.screen().availableGeometry()
        self.resize(min(1216, screen.width() - 32), min(780, screen.height() - 52))
        self.setMinimumWidth(900)
        shell = QHBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        root = QVBoxLayout()
        root.setContentsMargins(22, 18, 22, 12)
        root.setSpacing(14)
        self.content = root
        self.setWindowIcon(QIcon(str(ASSETS / f"{APP_ID}.svg")))
        heading = QHBoxLayout()
        heading.setSpacing(10)
        self.visits = []
        self.previous_page = 0
        self.back = QPushButton()
        self.back.setIcon(icon("back"))
        self.back.setToolTip(tr("Назад  ·  Alt+←"))
        self.back.setAccessibleName(tr("Назад"))
        self.back.setObjectName("quiet")
        self.back.clicked.connect(self.go_back)
        heading.addWidget(self.back)
        self.back.hide()
        self.page_title = label(tr("Мониторинг"), "title")
        heading.addWidget(self.page_title)
        heading.addStretch()
        self.signal = QLabel()
        self.signal.setToolTip(
            tr("Состояние приёма температур по UDP. FTP подключается отдельно.")
        )
        heading.addWidget(self.signal)
        self.remote_button = QPushButton(tr(" Пульт"))
        self.remote_button.setIcon(icon("games", MINT))
        self.remote_button.setVisible(not udp_only)
        self.remote_button.setToolTip(tr("Пульт Xbox  ·  Ctrl+R"))
        heading.addWidget(self.remote_button)
        self.cover_button = QPushButton(tr("Обложки"))
        self.cover_button.setVisible(not udp_only)
        heading.addWidget(self.cover_button)
        self.mark_button = QPushButton(tr(" Отметить сбой"))
        self.mark_button.setIcon(icon("flag", "#ffaaa9"))
        self.mark_button.setObjectName("quiet")
        self.mark_button.setToolTip(tr("Отметить сбой в истории  ·  Ctrl+M"))
        self.mark_button.clicked.connect(self.mark)
        heading.addWidget(self.mark_button)
        self.hide_button = QPushButton()
        self.hide_button.setToolTip(tr("Свернуть в трей"))
        self.hide_button.setAccessibleName(tr("Свернуть в трей"))
        self.hide_button.setIcon(icon("tray"))
        self.hide_button.clicked.connect(self.hide)
        self.hide_button.setVisible(QSystemTrayIcon.isSystemTrayAvailable())
        heading.addWidget(self.hide_button)
        root.addLayout(heading)
        self.covers = Covers(
            self.path.parent, self, online=not udp_only and ip != "127.0.0.1"
        )
        self.covers.ready.connect(self.update_cover)
        self.cover_key = None
        self.playing = self.playing_card()
        root.addWidget(self.playing)

        self.card_parts = []
        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.temps, self.maxima, self.rates, self.trends = [], [], [], []
        for name, color, desc in zip(
            SENSORS,
            COLORS,
            (
                tr("Процессор"),
                tr("Графический процессор"),
                tr("Встроенная память"),
                tr("Материнская плата"),
            ),
        ):
            card, column = panel()
            column.setContentsMargins(14, 12, 14, 12)
            column.setSpacing(5)
            top = QHBoxLayout()
            top.setSpacing(6)
            top.addWidget(glyph(name, color, 18))
            sensor = QLabel(name)
            sensor.setStyleSheet(f"color:{color};font-weight:700;font-size:13px;")
            sensor.setToolTip(desc)
            top.addWidget(sensor)
            top.addStretch()
            peak = label(tr("Пик  —"), "small")
            peak.setToolTip(tr("Максимум за текущий сеанс"))
            top.addWidget(peak)
            column.addLayout(top)
            middle = QHBoxLayout()
            middle.setSpacing(4)
            value = label("— °C", "measure")
            middle.addWidget(value)
            trend = Trend(color)
            middle.addWidget(trend, 1)
            column.addLayout(middle)
            rate = label(tr("Темп   —"), "small")
            column.addWidget(rate)
            self.card_parts.append((column, top, middle, peak, value, trend, rate))
            self.temps.append(value)
            self.trends.append(trend)
            self.rates.append(rate)
            self.maxima.append(peak)
            cards.addWidget(card, 1)
        root.addLayout(cards)
        self.warning = QPushButton()
        self.warning.setObjectName("mark")
        self.warning.hide()
        self.warning.clicked.connect(self.show_warnings)
        root.addWidget(self.warning)
        self.tabs = tabs = Pages()
        tabs.addTab(self.monitor_page(), tr("Мониторинг"))
        self.files = Files(settings)
        tabs.addTab(self.files, tr("Файлы Aurora"))
        self.sessions = Review(False)
        self.alerts = Review(True)
        tabs.addTab(self.sessions, tr("Сеансы"))
        tabs.addTab(self.alerts, tr("Диагностика"))
        self.games = Games(self.covers)
        self.starts = Starts()
        self.backups = Backups(self.path.parent, self.ip, self.files)
        tabs.addTab(self.games, tr("Статистика игр"))
        tabs.addTab(self.starts, tr("Сравнить запуски"))
        tabs.addTab(self.backups, tr("Копии сохранений"))
        self.specs = Specifications(ip, port, self.files, udp_only)
        self.specs.configure_udp.clicked.connect(self.configure_udp)
        tabs.addTab(self.specs, tr("Характеристики"))
        self.library = Library(ip, self.files, self.covers, udp_only)
        tabs.addTab(self.library, tr("Библиотека"))
        self.library.jump_to.connect(self.focus_time)
        self.files.catalog_ready.connect(self.review)
        self.store = Store(self.path.parent, ip, self.library)
        self.cover_window = CoverWindow(self, self.store)
        self.cover_button.clicked.connect(self.cover_window.present)
        self.store.art.changed.connect(self.cover_status)
        self.cover_status()
        tabs.addTab(self.store, tr("Магазин"))
        self.themes = Themes(
            self.path.parent, ip, self.files, self.store.art.credentials
        )
        self.themes.configure.connect(lambda: tabs.setCurrentWidget(self.files))
        tabs.addTab(self.themes, tr("Темы Aurora"))
        self.maintenance = Maintenance(self)
        self.maintenance.configure.connect(lambda: tabs.setCurrentWidget(self.files))
        tabs.addTab(self.maintenance, tr("Управление играми"))
        self.storage = Storage(self)
        tabs.addTab(self.storage, tr("Накопители"))
        self.plugins = Plugins(self)
        tabs.addTab(self.plugins, tr("Плагины"))
        self.remote_button.clicked.connect(self.maintenance.remote.show)
        self.library.configure.connect(lambda: tabs.setCurrentWidget(self.files))
        self.library.manage.connect(self.manage_game)
        tabs.tabBar().hide()
        if udp_only:
            self.games.online.setDisabled(True)
            for page in (
                self.files,
                self.backups,
                self.store,
                self.themes,
                self.maintenance,
                self.storage,
                self.plugins,
            ):
                tabs.setTabEnabled(tabs.indexOf(page), False)
        self.rail = Sidebar(tabs, self.windowIcon().pixmap(48, 48), ip, port)
        self.rail.language.clicked.connect(self.switch_language)
        self.palette_dialog = Navigator(self)
        self.rail.find.clicked.connect(self.open_palette)
        shortcut(self, "Ctrl+K", self.open_palette)
        shortcut(self, "Alt+Left", self.go_back)
        shortcut(self, "Ctrl+F", self.find_on_page)
        shortcut(self, "Ctrl+M", self.mark_button.click)
        if not udp_only:
            shortcut(self, "Ctrl+R", self.remote_button.click)
        shell.addWidget(self.rail)
        shell.addLayout(root, 1)
        tabs.currentChanged.connect(self.change_page)
        self.games.jump_to.connect(self.focus_time)
        self.sessions.jump_to.connect(self.focus_time)
        self.alerts.jump_to.connect(self.focus_time)
        self.alerts.changed.connect(self.apply_limits)
        tabs.currentChanged.connect(self.review)
        root.addWidget(tabs, 1)
        footer = QHBoxLayout()
        self.db_status = label("")
        self.db_status.setToolTip(str(self.path))
        self.info = label("")
        footer.addWidget(glyph("database", MINT, 15))
        footer.addWidget(self.db_status)
        footer.addStretch()
        footer.addWidget(self.info)
        root.addLayout(footer)
        try:
            self.history = History(self.path)
            self.library.attach(self.history.db)
            rows, marks = self.history.window(
                ip, time.time() - 3600, time.time(), include_fan=True
            )
            self.rows.extend(rows)
            self.marks.extend(marks)
            self.refresh_marks()
            self.analysis.limit, self.analysis.jump = self.history.thresholds(ip)
            self.alerts.limit.setValue(self.analysis.limit)
            self.alerts.jump.setValue(self.analysis.jump)
            self.saved()
        except (sqlite3.Error, OSError) as exc:
            self.db_error(exc)

        self.chart.limit = self.analysis.limit
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = Tray(self)
            self.tray.display(None, "", False)
        self.mark_button.setEnabled(self.history is not None)
        self.sock = QUdpSocket(self)
        self.sock.readyRead.connect(self.receive)
        if not self.sock.bind(
            QHostAddress.SpecialAddress.AnyIPv4,
            port,
            QAbstractSocket.BindFlag.DontShareAddress,
        ):
            self.udp_error = tr("UDP {0} недоступен", port)
            self.signal.setToolTip(self.sock.errorString())
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.tick()
        if start_store and not udp_only:
            self.store.initialize(start=True)
            self.tabs.setCurrentWidget(self.store)
        elif not udp_only and (
            self.store.settings.exists()
            or self.store.art.outbox.exists()
            or self.store.art.snapshot.exists()
            or self.store.art.auto_enabled
        ):
            self.store.initialize()

    def configure_udp(self):
        dialog = UdpSetup(self)
        if dialog.exec() and dialog.settings != (self.ip, self.port):
            QMessageBox.information(
                self,
                tr("Подключение по UDP"),
                tr(
                    "Настройки сохранены. Закрой монитор и запусти снова, чтобы применить их."
                ),
            )

    def cover_status(self):
        art = self.store.art
        count = len(art.pending)
        busy = art.job is not None
        self.cover_button.setIcon(
            icon("library", "#8bc6ff" if busy else "#ffc480" if count else MINT)
        )
        self.cover_button.setText(
            tr("Обложки · {0}", count) if count else tr("Обложки")
        )
        activity = (
            art.describe(art.job.key)
            if busy
            else tr("Открыть список и результаты сверки")
        )
        self.cover_button.setToolTip(tr("Заданий на Xbox · {0}\n{1}", count, activity))

    def manage_game(self, title):
        self.tabs.setCurrentWidget(self.maintenance)
        self.maintenance.filter.setCurrentIndex(0)
        self.maintenance.search.setText(title)
        if not self.maintenance.scanned and not self.maintenance.worker:
            self.maintenance.message(
                tr("Нажми «Сканировать Xbox», чтобы найти игру и её дополнения.")
            )

    def open_palette(self):
        self.palette_dialog.present()

    def go_back(self):
        if self.visits:
            self.tabs.setCurrentIndex(self.visits[-1])

    def find_on_page(self):
        field = getattr(self.tabs.currentWidget(), "search", None)
        if field and field.isVisible() and field.isEnabled():
            field.setFocus()
            field.selectAll()
        else:
            self.open_palette()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 1080
        self.rail.set_compact(narrow)
        self.fit_header()
        self.mark_button.setText("" if narrow else tr(" Отметить сбой"))
        self.mark_button.setAccessibleName(tr("Отметить сбой"))
        short = self.height() < 735
        self.content.setSpacing(8 if short else 14)
        self.fit_toolbar()
        self.content.setContentsMargins(
            18 if short else 22, 12 if short else 18, 18 if short else 22, 10
        )
        QTimer.singleShot(0, self.fit_title)

    def fit_header(self):
        self.cover_button.setVisible(
            not self.udp_only
            and (
                self.width() >= 1160
                or self.tabs.currentWidget() in (self.store, self.library)
            )
        )

    def switch_language(self):
        target = other_language()
        title = "English / Русский"
        prompt = (
            "Use English after restarting the app?"
            if target == "en"
            else "Перейти на русский язык после перезапуска приложения?"
        )
        if QMessageBox.question(self, title, prompt) == QMessageBox.StandardButton.Yes:
            try:
                save_language(target)
            except OSError:
                QMessageBox.warning(
                    self, title, "Cannot save language / Не удалось сохранить язык"
                )

    def fit_toolbar(self):
        narrow = self.width() < 1210 and not self.live.isChecked()
        for b in self.periods.buttons:
            b.setVisible(not narrow)
        self.span.setVisible(narrow)

    def change_page(self, index):
        if self.visits and index == self.visits[-1]:
            self.visits.pop()
        else:
            self.visits = [*self.visits[-30:], self.previous_page]
        self.previous_page = index
        self.tabs.updateGeometry()
        self.back.setVisible(bool(self.visits))
        self.page_title.setText(self.tabs.tabText(index))
        self.fit_header()
        full = index == 0
        if (self.temps[0].objectName() == "measure") != full:
            self.set_sensor_mode(full)
        if full:
            QTimer.singleShot(0, self.fit_title)
        self.playing.setVisible(index == 0)
        if (
            self.tabs.currentWidget() is self.themes
            and not self.udp_only
            and not self.themes.loader
            and not self.themes.palettes
        ):
            self.themes.load()
        if self.tabs.currentWidget() is self.library:
            self.library.load_art()
        if self.tabs.currentWidget() is self.store and not self.udp_only:
            self.store.initialize()
            self.store.render()

    def set_sensor_mode(self, full):
        for column, top, middle, peak, value, trend, rate in self.card_parts:
            for detail in (peak, trend, rate):
                detail.setVisible(full)
            if full:
                middle.insertWidget(0, value)
            else:
                top.addWidget(value)
            value.setObjectName("measure" if full else "reading")
            value.style().unpolish(value)
            value.style().polish(value)
            column.setContentsMargins(14, 10 if full else 7, 14, 10 if full else 7)
            column.setSpacing(5 if full else 0)

    def fit_title(self):
        if self.was_online:
            name = self.title or tr("Игра не определена")
            self.game.setText(
                self.game.fontMetrics().elidedText(
                    name, Qt.TextElideMode.ElideRight, self.game.width()
                )
            )
            self.game.setToolTip(name)

    def playing_card(self):
        frame = Banner()
        row = QHBoxLayout(frame)
        row.setContentsMargins(18, 12, 208, 12)
        row.setSpacing(14)
        self.cover = QLabel()
        self.cover.setFixedSize(52, 68)
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder = gamepad()
        self.cover.setPixmap(self.placeholder)
        row.addWidget(self.cover)
        self.activity = label(tr("Играет в"), "activity")
        self.game = label("", "game")
        self.game.setTextFormat(Qt.TextFormat.PlainText)
        self.game.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.game_id = label("—", "heading")
        self.session_time = label("—", "heading")
        self.fan_target = label("—", "heading")
        self.fan_target.setToolTip(FAN_HINT)
        fan_label = label(tr("Цель SMC"))
        fan_label.setToolTip(FAN_HINT)
        self.game_metrics = []
        for caption, value, stretch in (
            (self.activity, self.game, 1),
            (label("Title ID"), self.game_id, 0),
            (fan_label, self.fan_target, 0),
            (label(tr("Сеанс")), self.session_time, 0),
        ):
            column = QVBoxLayout()
            column.setSpacing(2)
            column.addStretch()
            column.addWidget(caption)
            column.addWidget(value)
            column.addStretch()
            if not stretch:
                self.game_metrics.extend((caption, value))
                value.setMinimumWidth(78 if value is self.fan_target else 96)
            row.addLayout(column, stretch)
        self.connection_hint = label(f"{self.ip}   ·   UDP {self.port}", "device")
        row.addWidget(self.connection_hint)
        return frame

    def update_cover(self, key):
        if self.cover_key != key:
            return
        pix = self.covers.get(key)
        if pix:
            self.cover.setPixmap(
                pix.scaled(
                    self.cover.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            self.cover.setToolTip(
                f'<img src="{(self.covers.root / (key + ".jpg")).as_uri()}" width="219" height="300">'
                if (self.covers.root / (key + ".jpg")).is_file()
                else self.title
            )
        else:
            self.cover.setPixmap(self.placeholder)
            self.cover.setToolTip("")

    def monitor_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        frame, box = panel()
        outer.addWidget(frame)
        tools = QHBoxLayout()
        self.chart_selector = QComboBox(page)
        self.chart_selector.addItems([tr("Температуры"), tr("Вентилятор · SMC")])
        self.chart_selector.currentIndexChanged.connect(self.redraw)
        self.chart_modes = Segments(
            tools, self.chart_selector, [tr("Температуры"), tr("Вентилятор")]
        )
        tools.addStretch()
        self.span = QComboBox(page)
        for name, seconds in [
            (tr("1 мин"), 60),
            (tr("5 мин"), 300),
            (tr("15 мин"), 900),
            (tr("1 час"), 3600),
        ]:
            self.span.addItem(name, seconds)
        self.span.setCurrentIndex(1)
        self.span.currentIndexChanged.connect(self.redraw)
        self.end = QDateTimeEdit(QDateTime.currentDateTime())
        self.end.setDisplayFormat("dd.MM.yyyy  HH:mm:ss")
        self.end.setCalendarPopup(True)
        self.end.setToolTip(tr("Конец выбранного периода по местному времени"))
        self.end.dateTimeChanged.connect(self.redraw)
        self.end.hide()
        self.live = QPushButton(tr("Сейчас"))
        self.live.setObjectName("mode")
        self.live.setCheckable(True)
        self.live.setChecked(True)
        self.live.toggled.connect(self.toggle_history)
        self.archive = QPushButton(tr("История"))
        self.archive.setObjectName("mode")
        self.archive.setIcon(icon("history"))
        self.archive.clicked.connect(lambda: self.live.setChecked(False))
        tools.addWidget(self.end)
        self.periods = Segments(tools, self.span)
        tools.addWidget(self.span)
        self.span.hide()
        tools.addSpacing(6)
        tools.addWidget(self.live)
        tools.addWidget(self.archive)
        box.addLayout(tools)
        stats = QHBoxLayout()
        self.legend = label(tr("Мин / ср / макс"), "small")
        stats.addWidget(self.legend)
        self.fan_stats = label("", "muted")
        self.fan_stats.setToolTip(FAN_HINT)
        stats.addWidget(self.fan_stats)
        self.series = []
        self.stats_labels = []
        stats.setSpacing(8)
        for i, (name, color) in enumerate(zip(SENSORS, COLORS)):
            button = QCheckBox(name)
            button.setStyleSheet(f"""
            QCheckBox {{font-size:12px; color:{color};font-weight:600;spacing:5px}}
            QCheckBox:unchecked {{color:#8e9ba8;}}
            QCheckBox::indicator {{width:13px;height:4px;border-radius:2px;background:#464f5c;border:none;image:none;}}
            QCheckBox::indicator:checked {{background:{color};image:none;}}
            """)
            button.setChecked(True)
            button.setToolTip(
                tr(
                    "Скрыть или показать линию. Значения за период — минимум / среднее / максимум"
                )
            )
            button.clicked.connect(lambda checked, i=i: self.toggle_series(i, checked))
            stats.addWidget(button)
            numbers = label("—", "small")
            numbers.setToolTip(tr("Минимум / среднее / максимум, °C"))
            self.stats_labels.append(numbers)
            stats.addWidget(numbers, 1)
            self.series.append(button)
        box.addSpacing(2)
        box.addLayout(stats)
        self.chart = Chart()
        self.chart.zoom.connect(self.zoom)
        self.chart.pan.connect(self.seek)
        box.addWidget(self.chart, 1)
        self.welcome = QWidget()
        wrap = QVBoxLayout(self.welcome)
        wrap.setContentsMargins(6, 6, 6, 6)
        wrap.addStretch()
        wire = glyph("console", MINT, 36)
        wrap.addWidget(wire, 0, Qt.AlignmentFlag.AlignCenter)
        self.guide_title = label(tr("Подключение к Xbox"), "heading")
        self.guide = label("")
        self.guide.setWordWrap(True)
        for text in (self.guide_title, self.guide):
            text.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wrap.addWidget(text)
        wrap.addSpacing(9)
        shortcuts = QHBoxLayout()
        shortcuts.addStretch()
        for title, key, action in (
            (tr("Настроить UDP"), "settings", self.configure_udp),
            (
                tr("Файлы Aurora"),
                "files",
                lambda: self.tabs.setCurrentWidget(self.files),
            ),
            (
                tr("Библиотека"),
                "library",
                lambda: self.tabs.setCurrentWidget(self.library),
            ),
        ):
            if self.udp_only and key == "files":
                continue
            b = QPushButton(" " + title)
            b.setIcon(icon(key, "#0b2519" if key == "settings" else MINT))
            b.clicked.connect(action)
            if key == "settings":
                b.setObjectName("primary")
            shortcuts.addWidget(b)
        shortcuts.addStretch()
        wrap.addLayout(shortcuts)
        wrap.addStretch()
        box.addWidget(self.welcome, 1)
        bottom = QHBoxLayout()
        self.range_text = label("")
        bottom.addWidget(self.range_text)
        bottom.addStretch()
        self.events = QComboBox()
        self.events.setMinimumWidth(225)
        self.events.activated.connect(self.show_mark)
        self.events.addItem(tr("Сбои не отмечены"))
        bottom.addWidget(self.events)
        box.addLayout(bottom)
        return page

    def toggle_history(self, live):
        self.end.setVisible(not live)
        self.fit_toolbar()
        self.archive.setVisible(live)
        self.live.setText(tr("Сейчас") if live else tr("К текущим данным"))
        if not live:
            self.end.setDateTime(QDateTime.currentDateTime())
        self.redraw()

    def saved(self):
        self.db_status.setText(tr("История записывается"))
        self.db_status.setStyleSheet("")
        self.db_status.setToolTip(str(self.path))

    def db_error(self, exc):
        self.db_status.setText(tr("Ошибка SQLite   •   Данные могут быть потеряны"))
        self.db_status.setStyleSheet("color: #ff958c")
        self.db_status.setToolTip(str(exc))

    def receive(self):
        while self.sock.hasPendingDatagrams():
            packet = self.sock.receiveDatagram()
            self.accept_packet(
                packet.senderAddress().toString(),
                bytes(packet.data()),
                packet.senderPort(),
            )

    def accept_packet(self, host, data, source_port=None):
        if host != self.ip:
            return
        values = decode(data)
        if not values or len(data) == 8:
            self.invalid = tr("Неизвестный пакет   •   {0} байт", len(data))
            return
        self.invalid = ""
        now = time.time()
        previous = self.analysis.start
        self.telemetry = metadata(data)
        alert = self.analysis.observe(now, values, self.telemetry.fan_target)
        if previous != self.analysis.start:
            self.peaks = [None] * 4
            self.warning.hide()
        self.sender = f"{host}:{source_port}" if source_port is not None else host
        self.title, self.title_id = self.telemetry.title, self.telemetry.title_id
        self.interval = (
            now - self.last
            if self.last is not None and now - self.last <= GAP
            else None
        )
        self.last = now
        self.packet_size = len(data)
        self.rows.append((now, *values, self.telemetry.fan_target))
        for i, value in enumerate(values):
            self.peaks[i] = max(value, self.peaks[i] or 0)
            self.temps[i].setText(f"{value:.1f} °C")
            self.temps[i].setStyleSheet(
                "color:"
                + (
                    "#ff958c"
                    if value >= self.analysis.limit or value < 5
                    else "#eff4fa"
                )
            )
            self.maxima[i].setText(tr("Пик  {0}°", f"{self.peaks[i]:.1f}"))
            trend = self.trends[i]
            trend.points = [
                (r[0], r[i + 1]) for r in self.rows if 0 <= now - r[0] <= 120
            ]
            trend.update()
            rate = self.analysis.rates[i]
            self.rates[i].setText(
                tr("Темп   {0} °C/мин", f"{round(rate, 1) or 0.0:+.1f}")
                if rate is not None
                else tr("Темп   —")
            )
        if alert:
            self.marks.append(now)
        if self.history:
            try:
                self.history.save(
                    host,
                    now,
                    values,
                    data,
                    self.analysis.start,
                    self.title,
                    self.title_id,
                    alert,
                    info=self.telemetry,
                    source_port=source_port,
                )
                if alert:
                    self.refresh_marks()
                self.saved()
                self.review()
            except sqlite3.Error as exc:
                self.db_error(exc)
        self.tick()
        if self.tray:
            self.tray.display(values, self.title, bool(self.analysis.active or alert))
        if alert:
            self.warning.setToolTip(alert)
            self.warning.setText(
                f"{stamp(now)}   •   "
                + self.fontMetrics().elidedText(alert, Qt.TextElideMode.ElideRight, 620)
                + tr("   →   Журнал")
            )
            self.warning.show()
            if self.tray and self.tray.supportsMessages():
                self.tray.showMessage(
                    tr("Xbox 360 • Проверь показания"),
                    alert,
                    QSystemTrayIcon.MessageIcon.Warning,
                    8000,
                )
            try:
                self.snapshot(now, alert)
            except OSError as exc:
                self.warning.setToolTip(alert + tr("\nОшибка PNG — ") + str(exc))

    def snapshot(self, now, alert):
        folder = self.path.parent / "alerts"
        folder.mkdir(exist_ok=True)
        graph = Chart()
        graph.resize(1100, 410)
        graph.setStyleSheet("background:#161c25")
        graph.setAutoFillBackground(True)
        graph.limit = self.analysis.limit
        graph.set_data(
            [row for row in self.rows if row[0] >= now - 300],
            [ts for ts in self.marks if ts >= now - 300],
            now - 300,
            now,
        )
        image = QPixmap(1140, 560)
        image.fill(QColor("#161c25"))
        paint = QPainter(image)
        paint.setPen(QColor("white"))
        paint.drawText(
            28,
            32,
            stamp(now, "%d.%m.%Y  %H:%M:%S")
            + "   •   "
            + self.ip
            + "   •   "
            + tr("Цель SMC {0}   •   ", self.telemetry.fan_label)
            + self.title,
        )

        paint.drawText(QRect(28, 40, 1070, 60), Qt.TextFlag.TextWordWrap, alert)
        for i, (name, value, color) in enumerate(
            zip(SENSORS, self.rows[-1][1:], COLORS)
        ):
            paint.setPen(QColor(color))
            paint.drawText(28 + 260 * i, 119, f"{name}   {value:.2f} °C")
        paint.drawPixmap(20, 132, graph.grab())
        paint.end()
        if not image.save(str(folder / f"{self.ip}-{int(now * 1000)}.png")):
            raise OSError(tr("Не удалось сохранить снимок"))

    def apply_limits(self, high, jump):
        self.chart.limit = self.analysis.limit = high
        self.analysis.jump = jump
        self.analysis.active.clear()
        self.chart.update()
        if self.history:
            try:
                self.history.set_thresholds(self.ip, high, jump)
                self.alerts.apply.setText(tr("Сохранено"))
                QTimer.singleShot(
                    1700, lambda: self.alerts.apply.setText(tr("Применить"))
                )
            except sqlite3.Error as exc:
                self.db_error(exc)

    def review(self):
        if not self.history:
            return
        try:
            page = self.tabs.currentWidget()
            if page is self.games:
                self.games.load(self.games.log.read(self.history.db, self.ip))
            elif page is self.library:
                self.library.update_stats(self.games.log.read(self.history.db, self.ip))
            elif page is self.starts:
                self.starts.load(self.history, self.ip)
            elif page is self.sessions:
                page.load(self.history.sessions(self.ip))
            elif page is self.alerts:
                page.load(self.history.events(self.ip))
        except sqlite3.Error as exc:
            self.db_error(exc)

    def show_warnings(self):
        self.tabs.setCurrentWidget(self.alerts)
        self.warning.hide()

    def toggle_series(self, i, checked):
        if not any(button.isChecked() for button in self.series):
            self.series[i].setChecked(True)
            return
        self.stats_labels[i].setEnabled(checked)
        self.chart.visible_lines[i] = checked
        self.chart.update()

    def focus_time(self, ts):
        self.tabs.setCurrentIndex(0)
        self.seek(ts + self.span.currentData() / 2)

    def seek(self, end):
        self.live.setChecked(False)
        self.end.setDateTime(QDateTime.fromSecsSinceEpoch(int(max(0, end))))

    def zoom(self, direction, anchor):
        index = self.span.currentIndex() + direction
        if 0 <= index < self.span.count():
            end = self.chart.end + (
                self.span.itemData(index) - self.span.currentData()
            ) * (1 - anchor)
            self.span.setCurrentIndex(index)
            self.seek(end)

    def mark(self):
        if self.history:
            now = time.time()
            try:
                self.history.mark(self.ip, now)
                self.marks.append(now)
                self.refresh_marks()
                self.live.setChecked(True)
                self.review()
                self.redraw()
            except sqlite3.Error as exc:
                self.db_error(exc)

    def refresh_marks(self):
        self.events.clear()
        if self.history:
            for ts, detail in self.history.events(self.ip):
                self.events.addItem(
                    stamp(
                        ts,
                        (tr("Авто") if detail else tr("Сбой")) + "  %d.%m.%y  %H:%M:%S",
                    ),
                    ts,
                )
        if not self.events.count():
            self.events.addItem(tr("Сбои не отмечены"))
            self.events.setEnabled(False)
        else:
            self.events.setEnabled(True)

    def show_mark(self, index):
        ts = self.events.itemData(index)
        if ts:
            self.live.setChecked(False)
            self.end.setDateTime(
                QDateTime.fromSecsSinceEpoch(int(ts + self.span.currentData() / 2))
            )

    def tick(self):
        now = time.time()
        if self.last is None or now - self.last > GAP:
            if self.tray and self.was_online:
                self.tray.display(None, "", False)
            self.was_online = False
            self.activity.setText(tr("Связь с Xbox"))
            self.game.setText(tr("Нет сигнала") if self.last else tr("Ожидание данных"))
            self.game.setToolTip("")
            self.game_id.setText("—")
            self.session_time.setText("—")
            for trend in self.trends:
                if trend.points:
                    trend.points = []
                    trend.update()
            for rate in self.rates:
                rate.setText(tr("Темп   —"))
            for temp in self.temps:
                temp.setText("— °C")
                temp.setStyleSheet("")
            self.signal.setStyleSheet(
                "color:#ffc480; background:#30271e; font-weight:600; font-size:13px; border-radius:14px; padding:6px 12px;"
            )
            self.signal.setText(
                self.udp_error
                or self.invalid
                or (tr("Нет сигнала") if self.last else tr("Ожидание UDP"))
            )
        else:
            self.was_online = True
            menu = self.title in ("Aurora", "Xbox 360 Dashboard")
            self.activity.setText(tr("Открыто меню") if menu else tr("Играет в"))
            self.game_id.setText(self.title_id or "—")
            self.session_time.setText(duration(now - self.analysis.start))
            self.signal.setStyleSheet(
                "color:#76eeb6; background:#163229; font-weight:600; font-size:13px; border-radius:14px; padding:6px 12px;"
            )
            self.signal.setText(tr("●  UDP   ·   {0} с назад", int(now - self.last)))
        key = (
            self.title_id
            if self.was_online and self.title not in ("Aurora", "Xbox 360 Dashboard")
            else ""
        )
        if self.cover_key != key or (key and key not in self.covers.cache):
            self.cover_key = key
            self.update_cover(key)
        self.connection_hint.setVisible(not self.was_online)
        for metric in self.game_metrics:
            metric.setVisible(self.was_online)
        if self.was_online:
            # Measure after exchanging the connection hint for the three live fields.
            self.playing.layout().activate()
            self.fit_title()
        self.fan_target.setText(self.telemetry.fan_label if self.was_online else "—")
        self.specs.telemetry(
            self.packet_size if self.was_online else None,
            self.interval,
            self.telemetry,
            self.sender,
        )
        if not self.udp_only:
            self.backups.observe(self.was_online and self.title == "Aurora")
        if self.last:
            interval = (
                tr("   •   Δt {0} с", f"{self.interval:.1f}")
                if self.interval is not None
                else ""
            )
            self.info.setText(
                tr(
                    "Последний пакет   {0}   •   {1} байт{2}",
                    stamp(self.last),
                    self.packet_size,
                    interval,
                )
            )
        else:
            self.info.setText(
                tr("Проверь, не занят ли порт другим приёмником")
                if self.udp_error
                else tr("Приём температур не требует подключения по FTP")
            )
        while self.rows and self.rows[0][0] < now - 3600:
            self.rows.popleft()
        while self.marks and self.marks[0] < now - 3600:
            self.marks.popleft()
        if self.live.isChecked():
            self.redraw()

    def redraw(self):
        if self.live.isChecked():
            end = time.time()
            start = end - self.span.currentData()
            rows = [r for r in self.rows if start <= r[0] <= end]
            marks = [t for t in self.marks if start <= t <= end]
        else:
            end = self.end.dateTime().toSecsSinceEpoch() + 0.999999
            start = end - self.span.currentData()
            try:
                rows, marks = (
                    self.history.window(self.ip, start, end, include_fan=True)
                    if self.history
                    else ([], [])
                )
            except sqlite3.Error as exc:
                self.db_error(exc)
                rows, marks = [], []
        fan_mode = self.chart_selector.currentIndex() == 1
        self.chart.fan_mode = fan_mode
        waiting = self.live.isChecked() and not (rows or marks)
        self.welcome.setVisible(waiting)
        self.chart.setVisible(not waiting)
        if waiting:
            self.guide_title.setText(
                tr("Не удалось открыть порт")
                if self.udp_error
                else tr("Как получить показания")
            )
            self.guide.setText(
                tr("Закрой другой приёмник UDP или выбери свободный порт в настройках.")
                if self.udp_error
                else tr(
                    "Подключи Xbox и ПК к одной сети. Включи отправку температур в DashLaunch.\nГрафик появится автоматически после первого пакета."
                )
            )
        self.legend.setVisible(not waiting and not fan_mode)
        self.fan_stats.setVisible(fan_mode and not waiting)
        if fan_mode:
            targets = [row[5] for row in rows if row[5] is not None]
            stats = (
                tr(
                    "Мин. {0} %    Среднее {1} %    Макс. {2} %",
                    min(targets),
                    f"{sum(targets) / len(targets):.1f}",
                    max(targets),
                )
                if targets
                else tr("Нет данных")
            )
            self.fan_stats.setText(
                tr("Цель вентилятора по расчёту SMC     •     {0}", stats)
            )
        for i, button in enumerate(self.series):
            button.setVisible(not fan_mode and not waiting)
            self.stats_labels[i].setVisible(not fan_mode and not waiting)
            if fan_mode:
                continue
            values = [row[i + 1] for row in rows]
            stats = (
                f"{min(values):.1f} / {sum(values) / len(values):.1f} / {max(values):.1f}"
                if values
                else "—"
            )
            self.stats_labels[i].setText(stats)
            self.stats_labels[i].setEnabled(button.isChecked())
        self.chart.set_data(rows, marks, start, end)
        self.range_text.setText(
            tr(
                "{0} — {1}     •     Измерений  {2}",
                stamp(start, "%d.%m  %H:%M:%S"),
                stamp(end),
                len(targets) if fan_mode else len(rows),
            )
        )

    def closeEvent(self, event):
        if self.themes.worker:
            self.showNormal()
            self.tabs.setCurrentWidget(self.themes)
            QMessageBox.information(
                self,
                tr("Темы Aurora"),
                tr("Дождись завершения установки или нажми «Отменить»."),
            )
            event.ignore()
            return
        if self.themes.motion:
            self.themes.list.setEnabled(False)
            self.themes.stop_motion()
            self.themes.motion.finished.connect(self.close)
            event.ignore()
            return
        if self.themes.loader:
            self.themes.reload_pending = False
            self.themes.loader.requestInterruption()
            self.themes.loader.finished.connect(self.close)
            event.ignore()
            return
        if self.store.art.check:
            self.store.art.check.requestInterruption()
            self.store.art.check.finished.connect(self.close)
            event.ignore()
            return
        if self.store.usb and self.store.usb.worker:
            self.showNormal()
            self.store.usb.present()
            event.ignore()
            return
        if self.store.art.job:
            self.store.art.closing = True
            self.store.art.job.finished.connect(self.close)
            event.ignore()
            return
        self.store.art.closing = False
        if self.store.auto_job:
            self.store.watch.stop()
            self.store.auto_job.requestInterruption()
            self.store.auto_job.finished.connect(self.close)
            event.ignore()
            return
        if self.store.worker:
            self.store.watch.stop()
            self.store.worker.requestInterruption()
            self.store.worker.finished.connect(self.close)
            event.ignore()
            return
        if self.backups.worker:
            self.showNormal()
            self.tabs.setCurrentWidget(self.backups)
            QMessageBox.information(
                self,
                tr("Копии"),
                tr("Дождись завершения копирования или нажми «Остановить»."),
            )
            event.ignore()
            return
        if self.files.worker:
            QMessageBox.information(
                self, "Aurora", tr("Дождись завершения операции FTP.")
            )
            event.ignore()
            return
        self.store.stop()
        self.cover_window.close()
        if self.store.usb:
            self.store.usb.close()
        if self.store.downloads:
            self.store.downloads.timer.stop()
            self.store.downloads.queue.close()
            self.store.downloads.hide()
        if self.tray:
            self.tray.hide()
        self.timer.stop()
        self.sock.close()
        if self.history:
            self.history.close()
        event.accept()


def application():
    QApplication.setApplicationName(APP_ID)
    QApplication.setDesktopFileName(APP_ID)
    app = QApplication(sys.argv)
    app.setApplicationDisplayName("Xbox 360 Monitor")
    app.setApplicationVersion(VERSION)
    app.setStyle("Fusion")
    palette = app.palette()
    for role, color in {
        "Window": "#161c25",
        "WindowText": "#eff4fa",
        "Base": "#10161e",
        "AlternateBase": "#1e2833",
        "Text": "#eff4fa",
        "Button": "#1c2330",
        "ButtonText": "#eff4fa",
        "Highlight": "#315343",
        "HighlightedText": "#ffffff",
    }.items():
        palette.setColor(QPalette.ColorRole[role], QColor(color))
    app.setPalette(palette)
    app.setFont(QFont("Noto Sans"))
    app.setStyleSheet(STYLE)
    return app


def smoke_test():
    """Exercise the packaged GUI, resources, SQLite and loopback UDP in isolation."""
    import socket
    import tempfile
    from pathlib import Path

    from XboxTemp import TITLES

    app = application()
    with tempfile.TemporaryDirectory() as folder:
        window = Window(Path(folder) / "test.sqlite3", ip="127.0.0.1", port=0)
        window.show()
        try:
            if (
                window.udp_error
                or not window.history
                or not TITLES
                or window.windowIcon().pixmap(32, 32).isNull()
            ):
                return 1
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                sender.sendto(
                    bytes.fromhex("07 00 32 00 31 00 30 00 20 19").ljust(512, b"\0"),
                    ("127.0.0.1", window.sock.localPort()),
                )
            end = time.monotonic() + 3
            while not window.rows and time.monotonic() < end:
                app.processEvents()
                time.sleep(0.01)
            row = window.history.db.execute(
                "SELECT cpu,gpu,edram,mobo FROM samples"
            ).fetchone()
            return 0 if row == (50, 49, 48, 32) else 2
        finally:
            window.close()
            app.processEvents()


def main(
    settings=DEFAULT,
    *,
    udp_only=False,
    start_store=False,
    start_themes=False,
    start_backgrounds=False,
    start_live=False,
):
    app = application()
    ordinary = not udp_only and not start_store and settings == DEFAULT
    server = bus = None
    if ordinary and sys.platform == "win32":
        from PySide6.QtNetwork import QLocalServer, QLocalSocket

        server = QLocalServer(app)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(APP_ID):
            client = QLocalSocket()
            client.connectToServer(APP_ID)
            if client.waitForConnected(1000):
                return 0
    elif ordinary:
        from PySide6.QtDBus import QDBusConnection, QDBusMessage

        bus = QDBusConnection.sessionBus()
        if bus.isConnected() and not bus.registerService(BUS_NAME):
            call = QDBusMessage.createMethodCall(
                BUS_NAME, "/Monitor", BUS_NAME, "activate"
            )
            if (
                bus.call(call, timeout=3000).type()
                == QDBusMessage.MessageType.ReplyMessage
            ):
                return 0
    port = saved_port()
    restore_ftp = settings == DEFAULT and not udp_only
    if settings == DEFAULT:
        ip = saved_ip()
        if not ip:
            setup = UdpSetup()
            if not setup.exec():
                return 0
            ip, port = setup.settings
        settings = (ip, *DEFAULT[1:])
    window = Window(
        ip=settings[0],
        port=port,
        settings=settings,
        udp_only=udp_only,
        start_store=start_store,
    )
    if restore_ftp:
        window.files.restore_ftp()
    launcher = Launcher(window)
    if bus and bus.isConnected():
        bus.registerObject(
            "/Monitor", launcher, QDBusConnection.RegisterOption.ExportAllSlots
        )
    if server:

        def restore():
            while server.hasPendingConnections():
                server.nextPendingConnection().deleteLater()
            launcher.activate()

        server.newConnection.connect(restore)
    if start_backgrounds:
        window.themes.backgrounds.setChecked(True)
    if start_live:
        window.themes.live.setChecked(True)
    if start_themes or start_backgrounds or start_live:
        window.tabs.setCurrentWidget(window.themes)
    window.show()
    if not udp_only:
        start_updates()
    return app.exec()
