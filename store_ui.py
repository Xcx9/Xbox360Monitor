"""User-selected GOD sources and a manually started, single-console LAN service."""

import json
from dataclasses import replace
from ipaddress import IPv4Address
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from appearance import MINT, icon, label
from download_ui import DownloadWindow
from local_check import Checks, find_manifest, verify
from review import tree
from store import MAX_TITLES, PORT, StoreServer, package, scan
from store_queue import ArtQueue
from usb_ui import UsbWindow


class VerifyGame(QThread):
    progress = Signal(str)

    def __init__(self, game, root, selected=None):
        super().__init__()
        self.game, self.root, self.selected = game, root, selected
        self.choose = False
        self.message = ""
        self.success = False

    def report(self, done, total, bad):
        self.progress.emit(
            f"{self.game.name}   ·   Сверка {done * 100 // total}%   ·   Блоки {done}/{total}   ·   Ошибок {bad}"
        )

    def run(self):
        try:
            self.game = package(self.game.parts[-1].path)
            manifest = find_manifest(
                self.game, self.selected, self.isInterruptionRequested
            )
            if not manifest:
                self.choose = self.selected is None
                self.message = "Не найден подходящий .torrent с хешами v1. Выбери исходную раздачу этой игры."
                return
            bad, total = verify(
                self.game,
                manifest,
                Checks(self.root),
                self.report,
                self.isInterruptionRequested,
            )
            self.success = True
            self.message = f"{self.game.name} · Проверено блоков {total} · Ошибок {bad}"
        except (
            ValueError,
            OSError,
            RuntimeError,
            TypeError,
            IndexError,
            OverflowError,
            KeyError,
        ) as exc:
            self.message = f"Сверка · {exc}"


class Scan(QThread):
    def __init__(self, roots, tasks=(), data=None):
        super().__init__()
        self.roots = roots
        self.data = data
        self.states = {}
        self.tasks = [replace(t) for t in tasks if t.verified and t.root in roots]
        self.invalid = []
        self.ready = []
        self.result = ([], ["Не удалось открыть выбранные папки."])

    def run(self):
        try:
            games, warnings = scan(self.roots)
            verified = {}
            for task in self.tasks:
                try:
                    verified.update((g.key, g) for g in task.games())
                except (ValueError, OSError) as exc:
                    self.invalid.append(task.key)
                    warnings.append(f"{task.name} · {exc}")
            merged = {g.key: g for g in games}
            merged.update(verified)
            if len(merged) > MAX_TITLES:
                raise ValueError("Слишком много игр в магазине")
            games = sorted(merged.values(), key=lambda g: g.name.casefold())
            checks = Checks(self.data) if self.data else None
            for game in games:
                if game.key in verified:
                    status = ("Проверено", "Файлы проверены встроенным клиентом.")
                else:
                    status = checks.status(game) if checks else None
                if status is None:
                    status = game.readiness()
                self.states[game.key] = status
                if status[0] in ("Готово", "Проверено"):
                    self.ready.append(game)
            self.result = games, warnings
        except (ValueError, OSError, TypeError, KeyError) as exc:
            self.ready = []
            self.states = {}
            self.result = ([], [str(exc)])


class Store(QWidget):
    progress = Signal(str)

    def __init__(self, root, ip, library):
        super().__init__()
        self.ip, self.library = ip, library
        self.settings = Path(root) / f"store-{IPv4Address(ip)}.json"
        self.art = ArtQueue(root, ip, library)
        self.watch = QTimer(self)
        self.watch.setInterval(15000)
        self.watch.timeout.connect(lambda: self.rescan(background=True))
        self.worker = self.server = None
        self.downloads = None
        self.usb = None
        self.rescan_pending = False
        self.roots = []
        self.games = []
        self.ready = []
        self.states = {}
        self.initialized = False
        self.auto_start = False
        top = QVBoxLayout(self)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(10)
        panel = QFrame()
        panel.setObjectName("panel")
        row = QHBoxLayout(panel)
        row.setContentsMargins(15, 10, 15, 10)
        info = QVBoxLayout()
        self.status = label("Магазин выключен", "heading")
        self.target = label(f"Доступ только для Xbox {ip}   ·   TCP {PORT}", "muted")
        info.addWidget(self.status)
        info.addWidget(self.target)
        row.addLayout(info, 1)
        self.download = QPushButton("Загрузки")
        self.download.clicked.connect(self.open_downloads)
        row.addWidget(self.download)
        self.to_usb = QPushButton("На USB…")
        self.to_usb.clicked.connect(self.open_usb)
        row.addWidget(self.to_usb)
        self.toggle = QPushButton("Запустить магазин")
        self.toggle.setObjectName("primary")
        self.toggle.clicked.connect(self.switch)
        self.toggle.setEnabled(False)
        row.addWidget(self.toggle)
        top.addWidget(panel)
        controls = QHBoxLayout()
        self.sources = QComboBox()
        self.sources.setPlaceholderText("Выбери папку с копиями игр GOD")
        self.sources.setMinimumContentsLength(12)
        self.sources.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.sources.currentTextChanged.connect(self.sources.setToolTip)
        controls.addWidget(self.sources, 1)
        self.add = QPushButton("Добавить папку")
        self.add.setIcon(icon("files"))
        self.add.clicked.connect(self.select_folder)
        self.remove = QPushButton("Исключить")
        self.remove.setToolTip("Убрать папку из магазина, сохранив файлы на ПК")
        self.remove.clicked.connect(self.exclude)
        self.refresh = QPushButton("Обновить")
        self.refresh.clicked.connect(self.rescan)
        self.verify = QPushButton("Проверить")
        self.verify.setToolTip(
            "Побайтная сверка по блокам исходного .torrent без подключения к сети"
        )
        self.verify.clicked.connect(self.verify_game)
        self.ftp = QPushButton("FTP обложек…")
        self.ftp.setToolTip(
            "Выбрать файл параметров FTP для передачи недостающих обложек"
        )
        self.ftp.clicked.connect(self.choose_ftp)
        for button in (self.add, self.remove, self.refresh, self.verify, self.ftp):
            controls.addWidget(button)
        top.addLayout(controls)
        self.view = tree(
            ["Игра на ПК", "Title ID", "Размер", "Aurora", "Обложка", "Состояние"],
            [252, 98, 102, 110],
        )
        self.view.setIconSize(QSize(46, 63))
        self.view.header().setStretchLastSection(False)
        self.view.header().setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.view.setColumnWidth(4, 176)
        self.view.header().setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.view.setColumnWidth(5, 136)
        self.view.header().moveSection(5, 2)
        self.view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.view.empty_state(
            "library",
            "Нет готовых игр",
            "Добавь папку с каталогами Title ID / 00007000 и файлами Data0000, Data0001…",
        )
        top.addWidget(self.view, 1)
        self.notice = label("", "muted")
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        top.addWidget(self.notice)
        self.detail = label("", "small")
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        self.detail.hide()
        top.addWidget(self.detail)
        self.view.currentItemChanged.connect(self.describe_selection)
        self.art_info = label("", "muted")
        self.art_info.setWordWrap(True)
        self.art_info.setTextFormat(Qt.TextFormat.PlainText)
        top.addWidget(self.art_info)
        self.instructions = label(
            "Выбери игру и нажми «На USB…» для копирования на подключённый диск. Для установки по сети открой BACK → Scripts → Xbox360Monitor Store в Aurora.",
            "small",
        )
        self.instructions.setWordWrap(True)
        top.addWidget(self.instructions)
        self.progress.connect(self.show_progress)
        library.covers.ready.connect(self.update_art)
        self.art.changed.connect(self.art_changed)
        self.art_changed()
        self.controls()

    def current_game(self):
        row = self.view.currentItem()
        if row:
            key = row.data(0, Qt.ItemDataRole.UserRole)
            return next((g for g in self.games if g.key == key), None)

    def describe_selection(self):
        game = self.current_game()
        text = self.states[game.key][1] if game else ""
        self.detail.setText(text)
        self.detail.setVisible(bool(text))

    def verify_game(self, checked=False, *, game=None, selected=None):
        if isinstance(self.worker, VerifyGame):
            self.worker.requestInterruption()
            return
        if self.worker or self.server:
            return
        game = game or self.current_game()
        if not game:
            self.notice.setText("Выбери игру для сверки.")
            return
        if any(
            game.parts[-1].path.is_relative_to(t.folder)
            for t in self.downloads.queue.tasks.values()
        ):
            self.notice.setText(
                "Для встроенной загрузки открой «Загрузки» и запусти проверку там."
            )
            return
        self.notice.setText("Ищу исходный .torrent на ПК…")
        self.worker = VerifyGame(game, self.settings.parent, selected)
        self.worker.progress.connect(self.notice.setText)
        self.worker.finished.connect(self.verified)
        self.controls()
        self.worker.start()

    def verified(self):
        job = self.worker
        self.worker = None
        job.deleteLater()
        self.rescan_pending = False
        self.controls()
        self.notice.setText(job.message)
        if job.isInterruptionRequested():
            return
        if job.choose:
            path, _ = QFileDialog.getOpenFileName(
                self,
                "Выбери исходный .torrent",
                str(job.game.parts[-1].path.parents[2]),
                "BitTorrent (*.torrent)",
            )
            if path:
                self.verify_game(game=job.game, selected=Path(path))
        elif job.success:
            self.rescan(background=True)

    def open_usb(self):
        game = self.current_game()
        if game and game not in self.ready:
            self.notice.setText(
                "Эта игра пока недоступна для установки. Можно выбрать другую игру или папку."
            )
        if self.usb is None:
            self.usb = UsbWindow(self)
        self.usb.present()

    def open_downloads(self):
        if not self.roots:
            self.select_folder()
        if self.roots:
            self.downloads.present()

    def choose_ftp(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Файл параметров FTP Aurora", str(Path.home())
        )
        if path:
            try:
                self.art.configure(path)
                self.art_changed()
            except (OSError, ValueError) as exc:
                self.notice.setText("Ошибка файла FTP. " + str(exc))

    def art_changed(self):
        for i in range(self.view.topLevelItemCount()):
            row = self.view.topLevelItem(i)
            key = row.data(0, Qt.ItemDataRole.UserRole)
            message = self.art.describe(key)
            row.setText(4, message)
            row.setToolTip(4, message)
        if self.art.pending:
            key = next(iter(self.art.pending))
            text = f"Обложек в очереди · {len(self.art.pending)}   •   {key[:8]}   ·   {self.art.describe(key)}"
        else:
            linked = (
                self.art.config.is_file()
                or self.library.files.configured
                or self.library.files.settings
            )
            text = "Проверка папок каждые 15 с   •   " + (
                "Обложки по FTP · только отсутствующие"
                if linked
                else "Для отправки обложек выбери «FTP обложек…»"
            )
        self.art_info.setText(text)

    def initialize(self, start=False):
        if self.initialized:
            return
        self.initialized = True
        self.downloads = DownloadWindow(self)
        self.auto_start = start
        self.watch.start()
        try:
            self.art.restore()
        except (OSError, ValueError):
            self.notice.setText("Не удалось прочитать очередь обложек.")
        if self.settings.is_file():
            try:
                roots = json.loads(self.settings.read_text(encoding="utf-8"))
                if not isinstance(roots, list) or not all(
                    isinstance(s, str) and Path(s).is_absolute() for s in roots
                ):
                    raise ValueError()
                self.roots = [Path(s).resolve() for s in roots]
            except (OSError, ValueError):
                self.notice.setText("Не удалось прочитать список папок магазина.")
                self.auto_start = False
                return
        self.fill_sources()
        self.rescan()

    def fill_sources(self):
        self.sources.clear()
        for root in self.roots:
            self.sources.addItem(str(root))
        self.sources.setCurrentIndex(len(self.roots) - 1)
        self.controls()

    def set_sources(self, paths):
        if self.worker or self.server:
            return
        try:
            paths = list(dict.fromkeys(Path(p).resolve() for p in paths))
            self.settings.parent.mkdir(exist_ok=True, parents=True)
            out = QSaveFile(str(self.settings))
            body = json.dumps([str(p) for p in paths], ensure_ascii=False).encode(
                "utf-8"
            )
            if (
                not out.open(QIODevice.OpenModeFlag.WriteOnly)
                or out.write(body) != len(body)
                or not out.commit()
            ):
                raise OSError()
        except OSError:
            self.notice.setText("Не удалось сохранить список папок на ПК.")
            return
        self.roots = paths
        self.fill_sources()
        self.rescan()

    def select_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Папка с играми GOD", str(Path.home())
        )
        if folder:
            root = Path(folder)
            if root.name.lower().endswith(".data") and root.parent.name == "00007000":
                root = root.parent
            if root not in self.roots:
                self.set_sources([*self.roots, root])

    def exclude(self):
        index = self.sources.currentIndex()
        if index >= 0:
            self.set_sources(self.roots[:index] + self.roots[index + 1 :])

    def controls(self):
        available = not self.worker and not self.server
        checking = isinstance(self.worker, VerifyGame)
        self.verify.setText("Остановить" if checking else "Проверить")
        self.verify.setEnabled(checking or (available and bool(self.games)))
        self.to_usb.setEnabled(not checking)
        self.add.setEnabled(available)
        for widget in (self.remove, self.sources):
            widget.setEnabled(available and bool(self.roots))
        self.refresh.setEnabled(not self.worker and bool(self.roots))
        self.toggle.setEnabled(
            bool(self.server)
            or (self.worker is None and any(g.network_compatible for g in self.ready))
        )

    def rescan(self, *, background=False):
        if self.worker or self.art.closing:
            self.rescan_pending = True
            return
        if not self.roots:
            self.games = []
            self.ready = []
            self.art.refresh([])
            if background:
                return
            self.auto_start = False
            self.view.clear()
            self.notice.setText(
                "Укажи папку с играми в формате Games on Demand. ISO, DLC и обновления не публикуются."
            )
            self.controls()
            return
        self.worker = Scan(
            list(self.roots), self.downloads.queue.tasks.values(), self.settings.parent
        )
        self.worker.background = background
        self.controls()
        if not background:
            self.notice.setText("Проверка заголовков и состава пакетов…")
        self.worker.finished.connect(self.scanned)
        self.worker.start()

    def scanned(self):
        job = self.worker
        self.worker = None
        games, warnings = job.result
        job.deleteLater()
        if self.rescan_pending:
            self.rescan_pending = False
            self.rescan(background=job.background)
            return
        tasks = self.downloads.queue.tasks
        for key in job.invalid:
            if key in tasks:
                tasks[key].state = "Файлы изменились · проверь загрузку"
        ready = job.ready
        changed = (self.games, self.ready, self.states) != (games, ready, job.states)
        self.states = job.states
        self.games, self.ready = games, ready
        extra = [
            Path(p).parts[-3].upper()
            for t in tasks.values()
            if t.root in self.roots
            for p in t.selected
        ]
        self.art.refresh(self.games, manual=not job.background, extra=extra)
        if self.server and changed:
            self.server.publish(self.ready)
        if job.background and not changed and not warnings:
            self.controls()
            return
        self.render()
        if warnings:
            self.notice.setText("Пропущено " + str(len(warnings)) + " · " + warnings[0])
        elif len(self.ready) < len(self.games):
            self.notice.setText(
                f"Готово · {len(self.ready)} из {len(self.games)}. Выбери игру, чтобы увидеть причину. Кнопка «Проверить» сверит файлы с .torrent."
            )
        elif not self.games:
            self.notice.setText(
                "Нет комплектов GOD. Нужен контейнер и одноимённая папка .data внутри 00007000."
            )
        else:
            biggest = max(p.size for g in self.games for p in g.parts)
            self.notice.setText(
                f"Готово пакетов  {len(self.games)}    •    Временно на диске Aurora до {(biggest + 1048575) // 1048576} МиБ    •    Проверь свободное место перед установкой."
            )
        self.notice.setToolTip("\n".join(warnings[:10]))
        self.controls()
        if self.auto_start and any(g.network_compatible for g in self.ready):
            self.switch()
            self.auto_start = False

    def render(self):
        old = self.view.currentItem()
        selected = old.data(0, Qt.ItemDataRole.UserRole) if old else None
        self.view.clear()
        for g in self.games:
            game = self.library.entries.get(g.title_id)
            title = (game.name if game else g.name) + (
                "" if g.network_compatible else " · Только USB"
            )
            row = QTreeWidgetItem(
                [
                    title,
                    g.title_id,
                    f"{g.size / 1073741824:.2f} ГиБ",
                    "Есть" if game else "Нет в базе",
                    self.art.describe(g.key),
                    self.states[g.key][0],
                ]
            )
            row.setData(0, Qt.ItemDataRole.UserRole, g.key)
            row.setToolTip(0, f"{title}\n{g.parts[-1].path}\nФайлов · {len(g.parts)}")
            row.setToolTip(
                3,
                "По последнему чтению библиотеки. Наличие файлов проверит скрипт на Xbox.",
            )
            row.setToolTip(5, self.states[g.key][1])
            row.setForeground(5, QColor(MINT if g in self.ready else "#ffc480"))
            self.view.addTopLevelItem(row)
            if selected == g.key:
                self.view.setCurrentItem(row)
            self.set_art(row)
        if not self.view.currentItem() and self.games:
            self.view.setCurrentItem(self.view.topLevelItem(0))

    def set_art(self, row):
        pix = self.library.covers.get(row.text(1), fetch=False)
        row.setIcon(0, QIcon(pix) if pix else icon("games", MINT))

    def update_art(self, key):
        for i in range(self.view.topLevelItemCount()):
            row = self.view.topLevelItem(i)
            if row.text(1) == key:
                self.set_art(row)

    def show_progress(self, message):
        if self.server:
            self.notice.setText(message)

    def switch(self):
        if self.server:
            self.stop()
            return
        if not any(g.network_compatible for g in self.ready) or self.worker:
            return
        try:
            self.server = StoreServer(self.ip, self.ready, self.progress.emit)
            self.server.delivered = self.art.received.emit
            self.server.start()
        except (ValueError, OSError) as exc:
            self.server = None
            self.notice.setText("Не удалось запустить магазин. " + str(exc))
            return
        host, port = self.server.server_address
        self.status.setText(f"●  Магазин работает    {host}:{port}")
        self.status.setStyleSheet(f"color:{MINT}")
        self.toggle.setText("Остановить")
        self.notice.setText(
            "Ожидание Xbox. Оставь монитор открытым до завершения загрузки."
        )
        self.controls()

    def stop(self):
        if self.server:
            self.server.stop()
            self.server = None
            self.status.setText("Магазин выключен")
            self.status.setStyleSheet("")
            self.toggle.setText("Запустить магазин")
            self.notice.setText("Сервер остановлен. Файлы больше не раздаются.")
            self.controls()
