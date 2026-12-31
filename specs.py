"""Separate live UDP fields, FTP snapshots, PC observations and manual details."""

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QWidget,
)

from appearance import glyph, label
from chart import COLORS
from console_config import profile
from i18n import tr
from Xbox360 import explain, load_settings
from XboxTemp import FAN_HINT, Telemetry


class SpecCard(QFrame):
    def __init__(self, symbol, heading, source, color):
        super().__init__()
        self.setObjectName("panel")
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(16, 13, 16, 13)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(7)
        self.grid.setColumnStretch(1, 1)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(glyph(symbol, color, 19))
        header.addWidget(label(heading, "heading"))
        header.addStretch()
        origin = label(source, "small")
        origin.setStyleSheet(f"color:{color}")
        header.addWidget(origin)
        self.grid.addLayout(header, 0, 0, 1, 2)
        rule = QFrame()
        rule.setFixedHeight(1)
        rule.setStyleSheet("background:#2b3441")
        self.grid.addWidget(rule, 1, 0, 1, 2)

    def field(self, name, text="—", hint=""):
        row = self.grid.rowCount()
        key = label(name, "muted")
        value = QLabel()
        value.setTextFormat(Qt.TextFormat.PlainText)
        value.setText(text)
        value.setWordWrap(True)
        value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        key.setToolTip(hint)
        value.setToolTip(hint)
        self.grid.addWidget(key, row, 0, Qt.AlignmentFlag.AlignTop)
        self.grid.addWidget(value, row, 1)
        return value


class Specifications(QScrollArea):
    def __init__(self, ip, udp_port, files, udp_only=False):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        body = QWidget()
        self.setWidget(body)
        self.viewport().setAutoFillBackground(False)
        body.setAutoFillBackground(False)
        grid = QGridLayout(body)
        grid.setContentsMargins(0, 0, 6, 0)
        grid.setSpacing(12)
        for column in range(2):
            grid.setColumnStretch(column, 1)

        live = SpecCard("console", tr("Данные консоли"), "Xbox · UDP", COLORS[0])
        grid.addWidget(live, 0, 0)
        self.fan = live.field(tr("Цель вентилятора"), hint=FAN_HINT)
        self.power = live.field(
            tr("Включение"),
            hint=tr(
                "Код причины включения от SMC. Может повторяться во многих пакетах."
            ),
        )
        self.title_id = live.field("Title ID")
        self.media_id = live.field("Media ID")
        self.module = live.field(tr("Модуль"))
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.path.setPlaceholderText("—")
        self.path.setToolTip(
            tr("Полный путь из текущего пакета. В историю не записывается.")
        )
        line = live.grid.rowCount()
        live.grid.addWidget(label(tr("Путь XEX"), "muted"), line, 0)
        live.grid.addWidget(self.path, line, 1)

        measured = SpecCard("diagnostics", tr("Приём пакетов"), tr("На ПК"), COLORS[1])
        grid.addWidget(measured, 0, 1)
        self.sender = measured.field(tr("Отправитель"))
        self.packet = measured.field(tr("Пакет UDP"))
        self.interval = measured.field(
            tr("Интервал приёма"),
            hint=tr("Время между двумя последними пакетами по часам ПК."),
        )
        self.name = measured.field(
            tr("Игра / меню"),
            hint=tr(
                "Название по локальному справочнику Title ID, имени модуля или пути."
            ),
        )
        measured.field(
            tr("Охлаждение"),
            tr("SMC сообщает расчётную цель. Фактические обороты в пакет не входят."),
        )

        row = 1
        ftp_cards = ()
        if not udp_only:
            self.ip, self.files = ip, files
            ftp_cards = self.ftp_cards()
            for col, card in enumerate(ftp_cards):
                grid.addWidget(card, row, col)
            row += 1

        config = profile(ip)
        console = SpecCard("console", tr("Профиль консоли"), tr("Вручную"), COLORS[0])
        grid.addWidget(console, row, 0)
        for key, name in (
            ("model", tr("Модель")),
            ("year", tr("Год выпуска")),
            ("board", tr("Плата")),
            ("mod", tr("Модификация")),
            ("dashboard", tr("Оболочка")),
            ("dashlaunch", "DashLaunch"),
        ):
            console.field(name, config.get(key, "—"))

        chips = SpecCard("CPU", tr("Процессор и графика"), tr("Справочно"), COLORS[1])
        grid.addWidget(chips, row, 1)
        chips.field(tr("Чип"), tr("XCGPU Vejle  ·  45 нм"))
        chips.field("CPU", "IBM Xenon  ·  PowerPC")
        chips.field(tr("Частота CPU"), tr("3,2 ГГц  ·  3 ядра / 6 потоков"))
        chips.field(tr("Кэш L2"), tr("1 МБ  ·  общий"))
        chips.field("GPU", tr("ATI Xenos  ·  500 МГц"))
        chips.field(tr("Шейдеры"), tr("48 унифицированных блоков"))

        memory = SpecCard("EDRAM", tr("Память и порты"), tr("Справочно"), COLORS[2])
        grid.addWidget(memory, row + 1, 0)
        memory.field(
            tr("ОЗУ"),
            tr("512 МБ GDDR3  ·  700 МГц"),
            tr("Общая память процессора и графического ядра."),
        )
        memory.field(
            tr("Обмен с ОЗУ"),
            tr("22,4 ГБ/с"),
            tr("Пропускная способность общей памяти."),
        )
        memory.field("eDRAM", tr("10 МБ  ·  буфер кадра"))
        memory.field(tr("Сеть"), tr("Ethernet и Wi-Fi"))
        memory.field(tr("Видео"), tr("HDMI и композитный AV"))
        memory.field(tr("Разъёмы"), "4 × USB 2.0  ·  Kinect")

        network = SpecCard("diagnostics", tr("Подключение"), tr("Настройки"), COLORS[3])
        grid.addWidget(network, row + 1, 1)
        network.field(tr("Фильтр IP"), ip)
        network.field(tr("Порт приёма"), str(udp_port))
        self.configure_udp = QPushButton(tr("Настроить UDP…"))
        network.grid.addWidget(self.configure_udp, network.grid.rowCount(), 0, 1, 2)
        self.ftp = network.field(
            tr("Адрес FTP"),
            hint=tr("Текущие параметры проводника. Подключение не требуется."),
        )

        def update_address():
            host, port = files.fields[:2]
            self.ftp.setText(
                tr("Отключён")
                if udp_only
                else f"{host.text().strip() or '—'}:{port.text() or '—'}"
            )

        for field in files.fields[:2]:
            field.textChanged.connect(update_address)
        update_address()
        network.field(
            tr("Источник"),
            "DashLaunch",
            tr("Фактический интервал измеряется по UDP."),
        )
        note = label(
            tr(
                "DashLaunch не передаёт ревизию платы, версии ПО, размер диска, загрузку CPU и ОЗУ в температурной рассылке."
            ),
            "muted",
        )
        note.setWordWrap(True)
        grid.addWidget(note, row + 2, 0, 1, 2)
        grid.setRowStretch(row + 3, 1)
        self.cards = (live, measured, *ftp_cards, console, chips, memory, network)

    def ftp_cards(self):
        software = SpecCard("console", tr("Версии ПО"), "FTP · debug.log", COLORS[0])
        config = SpecCard("files", tr("Носители и рассылка"), "FTP", COLORS[1])
        self.remote = {
            "dash": software.field("Aurora"),
            "kernel": software.field(tr("Ядро Xbox")),
            "dashlaunch": software.field("DashLaunch"),
            "skin": software.field(tr("Скин")),
            "plugin": software.field(tr("Плагин")),
            "drives": config.field(
                tr("Носители"),
                hint=tr(
                    "Имена доступных накопителей в корне FTP. Ёмкость здесь не указана."
                ),
            ),
            "tempbcast": config.field("tempbcast"),
            "temptime": config.field(tr("temptime, с")),
            "tempport": config.field("tempport"),
        }
        self.ini_note = label("", "small")
        self.ini_note.setWordWrap(True)
        config.grid.addWidget(self.ini_note, config.grid.rowCount(), 0, 1, 2)
        self.ftp_status = label(
            tr("Открой Aurora на консоли и выбери способ чтения."), "small"
        )
        self.ftp_status.setWordWrap(True)
        self.ftp_status.setTextFormat(Qt.TextFormat.PlainText)
        software.grid.addWidget(self.ftp_status, software.grid.rowCount(), 0, 1, 2)
        actions = QHBoxLayout()
        self.refresh = QPushButton(tr("Обновить по FTP"))
        self.refresh.setObjectName("primary")
        self.refresh.setToolTip(
            tr("Использовать адрес и данные входа из раздела «Файлы Aurora».")
        )
        self.refresh.clicked.connect(lambda: self.fetch(self.files.credentials()))
        self.from_file = QPushButton(tr("Из файла…"))
        self.from_file.setToolTip(
            tr(
                "Разово прочитать данные Xbox по параметрам из файла без запуска автокопирования."
            )
        )
        self.from_file.clicked.connect(self.choose)
        actions.addWidget(self.refresh)
        actions.addWidget(self.from_file)
        software.grid.addLayout(actions, software.grid.rowCount(), 0, 1, 2)
        self.files.specs_ready.connect(self.show_snapshot)
        self.broadcast = ""
        self.receiving = False
        self.update_ini_note()
        return software, config

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Параметры FTP для разового чтения"), str(Path.home())
        )
        if not path:
            return
        try:
            self.fetch(load_settings(path))
        except (ValueError, OSError):
            self.ftp_status.setText(
                tr("Проверь файл с параметрами IP, Port, Login и Password.")
            )

    def fetch(self, settings):
        if settings[0].strip() != self.ip:
            self.ftp_status.setText(tr("Выбери параметры FTP для {0}.", self.ip))
            return
        if self.files.worker or not self.files.isEnabled():
            self.ftp_status.setText(
                tr("FTP занят. Дождись завершения текущей операции.")
            )
            return
        self.refresh.setEnabled(False)
        self.from_file.setEnabled(False)
        self.ftp_status.setText(tr("Чтение сведений Aurora…"))
        self.files.start(None, settings=settings)

    def show_snapshot(self, result):
        self.refresh.setEnabled(True)
        self.from_file.setEnabled(True)
        if isinstance(result, Exception):
            self.ftp_status.setText(explain(result))
            result = {}
        else:
            status = datetime.now().strftime(tr("Прочитано %H:%M:%S"))
            if not result.get("dash"):
                status += tr(" · Нет версии в debug.log")
            self.ftp_status.setText(status)
        for key, field in self.remote.items():
            field.setText(result.get(key) or "—")
        self.broadcast = result.get("tempbcast", "")
        self.update_ini_note()

    def update_ini_note(self):
        mismatch = self.broadcast == "false" and self.receiving
        self.ini_note.setStyleSheet("color:#ffc480" if mismatch else "")
        self.ini_note.setText(
            tr(
                "В Hdd1/launch.ini рассылка выключена, но пакеты поступают. Фактический интервал показан выше."
            )
            if mismatch
            else tr(
                "Параметры из Hdd1/launch.ini могут отличаться от действующих настроек консоли."
            )
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.height() < 505
        for card in self.cards:
            pad = 8 if compact else 13
            card.grid.setContentsMargins(16, pad, 16, pad)
            card.grid.setVerticalSpacing(3 if compact else 7)

    def telemetry(self, size, interval, info, sender):
        if hasattr(self, "ini_note") and self.receiving != bool(size):
            self.receiving = bool(size)
            self.update_ini_note()
        if not size:
            info = Telemetry()
        self.fan.setText(info.fan_label)
        self.power.setText(info.power_label)
        self.title_id.setText(info.title_id or "—")
        self.media_id.setText(info.media_id or "—")
        self.module.setText(info.module or "—")
        self.name.setText(info.title or "—")
        self.sender.setText(sender if size else "—")
        if self.path.text() != info.path:
            self.path.setText(info.path)
            self.path.setCursorPosition(0)
        self.packet.setText(tr("{0} байт", size) if size else "—")
        self.interval.setText(
            tr("{0} с", f"{interval:.1f}").replace(".", ",")
            if size and interval is not None
            else "—"
        )
