"""Console components and links to community scripts."""

import time
from functools import partial

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import plugins
from appearance import label
from console_ui import Job, button, confirm, plain
from i18n import tr


class Plugins(QScrollArea):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.worker = self.reference = None
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        self.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setSpacing(14)
        top = QHBoxLayout()
        layout.addLayout(top)
        top.addWidget(label(main.ip, "section"))
        top.addStretch()
        button(top, tr("Настроить FTP"), lambda: main.tabs.setCurrentWidget(main.files))
        self.panels = []
        self.status = []

        def text(box, message):
            field = plain()
            field.setText(message)
            box.addWidget(field)
            return field

        def card(title, description):
            panel = QFrame()
            panel.setObjectName("card")
            self.panels.append(panel)
            layout.addWidget(panel)
            box = QVBoxLayout(panel)
            box.setSpacing(9)
            box.addWidget(label(title, "section"))
            text(box, description)
            return box

        store = card(
            "XMStore   ·   Aurora",
            tr(
                "Выбирай и устанавливай игры из «Магазина» ПК прямо на Xbox. Укажи папку с Aurora.xex."
            ),
        )
        self.root = QLineEdit("/Hdd1/Aurora")
        store.addWidget(self.root)
        self.live = text(store, "")
        bridge = card(
            "XMBridge   ·   DashLaunch   ·   0.1",
            tr(
                "Показывает объём и свободное место в «Накопителях». Экспериментальный модуль для RGH/JTAG, ядро 17559. Проверка записывает запрос и ждёт свежий ответ."
            ),
        )
        text(
            bridge,
            tr(
                "Собери XEX из исходников и выбери его для установки или сверки. Протокол 1 не сообщает версию сборки."
            ),
        )
        tools = QHBoxLayout()
        bridge.addLayout(tools)
        button(
            tools,
            tr("Сборка и запуск"),
            lambda: self.open_url("Xcx9/Xbox360Monitor/tree/main/xmbridge"),
        )
        button(tools, tr("Выбрать XMBridge.xex…"), self.choose)
        tools.addStretch()
        self.source = text(bridge, tr("Эталон не выбран."))
        for index, box in enumerate((store, bridge)):
            self.status.append(text(box, tr("Ещё не проверено.")))
            row = QHBoxLayout()
            box.addLayout(row)
            button(row, tr("Проверить"), partial(self.run, index, False))
            button(
                row,
                tr("Установить на Xbox") if index else tr("Установить / обновить"),
                partial(self.run, index, True),
            )
            row.addStretch()
        extra = card(
            tr("Другие скрипты Aurora"),
            tr(
                "Сторонние проекты на GitHub. Проверь совместимость и разрешения перед ручной установкой."
            ),
        )
        links = QHBoxLayout()
        extra.addLayout(links)
        for repo in (
            "XboxUnity/AuroraScripts",
            "lihaifeng-dev/Aurora-Batch-TU-Downloader",
        ):
            button(links, repo.split("/")[-1] + " ↗", partial(self.open_url, repo))
        links.addStretch()
        layout.addStretch()
        self.root.textChanged.connect(
            lambda: self.status[0].setText(tr("Ещё не проверено."))
        )
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    def open_url(self, repo):
        QDesktopServices.openUrl(QUrl("https://github.com/" + repo))

    def refresh(self):
        if not self.isVisible():
            return
        server = self.main.store.server
        if not server:
            message = tr(
                "Для проверки связи запусти «Магазин» на ПК и открой XMStore через BACK → Scripts."
            )
        elif server.catalog_request is None:
            message = tr("Ожидание запроса каталога с Xbox. Открой XMStore в Aurora.")
        else:
            age = int(time.monotonic() - server.catalog_request)
            message = tr("Xbox запросила каталог {0} с назад.", age)
        self.live.setText(message)

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "XMBridge", "", "XMBridge (XMBridge.xex)"
        )
        if not path:
            return
        self.reference = None
        self.status[1].setText(tr("Ещё не проверено."))
        try:
            self.reference = plugins.bridge_files(path)
            self.source.setText(path)
        except (ValueError, OSError) as exc:
            self.source.setText(str(exc))

    def run(self, index, install):
        files = self.main.files
        status = self.status[index]
        if self.worker or files.worker or not files.isEnabled() or self.main.udp_only:
            status.setText(tr("Дождись завершения операции FTP."))
            return
        settings = files.credentials()
        if not all(settings) or settings[0] != self.main.ip:
            status.setText(tr("В разделе «Файлы Aurora» введи FTP-данные этой Xbox."))
            return
        try:
            dest = (
                plugins.bridge_client.FOLDER
                if index
                else plugins.location(self.root.text())
            )
        except ValueError as exc:
            status.setText(str(exc))
            return
        if install:
            if self.main.store.server:
                status.setText(tr("Сначала останови раздачу в «Магазине»."))
                return
            if index and not self.reference:
                status.setText(tr("Выбери собранный XMBridge.xex."))
                return
            warning = (
                tr(
                    "Только для собственной доверенной сборки. Проверка заголовка не подтверждает происхождение. Автозагрузка не изменится. Перед ручным подключением сделай копию launch.ini и проверь способ восстановления без Aurora. Возможны зависания при загрузке."
                )
                if index
                else tr(
                    "Закрой XMStore на Xbox. При замене прежняя папка сохранится в User."
                )
            )
            if not confirm(
                self,
                tr("Установить на Xbox"),
                f"{settings[0]}  ·  {plugins.absolute(dest)}\n\n{warning}",
            ):
                return
            if (
                files.worker
                or files.credentials() != settings
                or self.main.store.server
            ):
                return
        self.target = status
        status.setText(tr("Передача и проверка…") if install else tr("Проверка…"))
        self.worker = files.worker = Job(
            "plugins", partial(plugins.operate, settings, dest, install, self.reference)
        )
        files.controls()
        self.main.maintenance.remote.setEnabled(False)
        for panel in self.panels[:2]:
            panel.setEnabled(False)
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def finished(self):
        self.target.setText(
            self.worker.error or self.worker.result or tr("Ошибка проверки.")
        )
        self.worker.deleteLater()
        self.worker = self.main.files.worker = None
        self.main.files.controls()
        self.main.maintenance.remote.setEnabled(True)
        for panel in self.panels[:2]:
            panel.setEnabled(True)
