"""Local GOD/XEX catalog and a manually started, single-console GOD service."""

import json
import time
from dataclasses import replace
from ipaddress import IPv4Address
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from appearance import MINT, icon, label
from download_ui import DownloadWindow
from i18n import tr
from local_check import Checks, ManifestIndex, find_manifest, verify
from review import tree
from store import MAX_TITLES, PORT, StoreServer, XexPackage, package, scan
from store_art import save
from store_queue import ArtQueue
from usb_ui import UsbWindow


class VerifyGame(QThread):
    progress = Signal(str)

    def __init__(self, game, root, selected=None, *, automatic=False):
        super().__init__()
        self.game, self.root, self.selected = game, root, selected
        self.choose = False
        self.message = ""
        self.success = False
        self.automatic = automatic

    def report(self, done, total, bad):
        self.progress.emit(
            tr(
                "{0}   ·   Сверка {1}%   ·   Блоки {2}/{3}   ·   Ошибок {4}",
                self.game.name,
                done * 100 // total,
                done,
                total,
                bad,
            )
        )

    def run(self):
        try:
            current = package(self.game.parts[-1].path)
            if self.automatic and current != self.game:
                raise ValueError(tr("Файл изменился. Обнови список."))
            self.game = current
            manifest = find_manifest(
                self.game, self.selected, self.isInterruptionRequested
            )
            if not manifest:
                self.choose = self.selected is None
                self.message = tr(
                    "Не найден подходящий .torrent с хешами v1. Выбери исходную раздачу этой игры."
                )
                return
            bad, total = verify(
                self.game,
                manifest,
                Checks(self.root),
                self.report,
                self.isInterruptionRequested,
            )
            self.success = True
            self.message = tr(
                "{0} · Проверено блоков {1} · Ошибок {2}", self.game.name, total, bad
            )
        except (
            ValueError,
            OSError,
            RuntimeError,
            TypeError,
            IndexError,
            OverflowError,
            KeyError,
        ) as exc:
            self.message = tr("Сверка · {0}", exc)


class Scan(QThread):
    def __init__(self, roots, tasks=(), data=None, *, index=None):
        super().__init__()
        self.roots = roots
        self.data = data
        self.states = {}
        self.index = index
        self.queue = []
        self.tasks = [replace(t) for t in tasks if t.verified and t.root in roots]
        self.invalid = []
        self.ready = []
        self.result = ([], [tr("Не удалось открыть выбранные папки.")])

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
                raise ValueError(tr("Слишком много игр в магазине"))
            games = sorted(merged.values(), key=lambda g: g.name.casefold())
            checks = Checks(self.data) if self.data else None
            folders = {}
            cutoff = time.time_ns() - 45_000_000_000
            for game in games:
                if self.isInterruptionRequested():
                    return
                if game.key in verified:
                    status = (
                        tr("Проверено"),
                        tr("Файлы проверены встроенным клиентом."),
                    )
                else:
                    status = checks.status(game) if checks else None
                    if self.index and (status is None or status[0] == tr("Повторить")):
                        if all(p.identity[2] <= cutoff for p in game.parts):
                            source = self.index.lookup(
                                game, self.roots, folders, self.isInterruptionRequested
                            )
                            if source:
                                self.queue.append((game, source))
                                status = (
                                    tr("В очереди"),
                                    tr(
                                        "Магазин автоматически сверит файлы с исходным .torrent."
                                    ),
                                )
                        else:
                            status = (
                                tr("Ожидание"),
                                tr(
                                    "Автосверка начнётся через 45 секунд без изменений."
                                ),
                            )
                if status is None:
                    status = game.readiness()
                self.states[game.key] = status
                if status[0] in (tr("Готово"), tr("Проверено")):
                    self.ready.append(game)
            self.result = games, warnings
        except (ValueError, OSError, TypeError, KeyError) as exc:
            self.queue.clear()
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
        # A scan of a large drive may take longer than the timer interval.
        # Only explicit changes should supersede a scan already in flight.
        self.watch.timeout.connect(self.poll_sources)
        self.worker = self.server = None
        self.auto_job = None
        self.auto_retry = {}
        self.manifests = ManifestIndex()
        self.auto_off = Path(root) / "auto-verify.off"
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
        self.status = label(tr("Магазин выключен"), "heading")
        self.target = label(
            tr("Доступ только для Xbox {0}   ·   TCP {1}", ip, PORT), "muted"
        )
        info.addWidget(self.status)
        info.addWidget(self.target)
        row.addLayout(info, 1)
        self.download = QPushButton(tr("Загрузки"))
        self.download.setIcon(icon("tray"))
        self.download.clicked.connect(self.open_downloads)
        row.addWidget(self.download)
        self.to_usb = QPushButton(tr("На USB…"))
        self.to_usb.setIcon(icon("database"))
        self.to_usb.clicked.connect(self.open_usb)
        row.addWidget(self.to_usb)
        self.toggle = QPushButton(tr("Запустить магазин"))
        self.toggle.setObjectName("primary")
        self.toggle.clicked.connect(self.switch)
        self.toggle.setEnabled(False)
        row.addWidget(self.toggle)
        top.addWidget(panel)
        controls = QHBoxLayout()
        self.sources = QComboBox()
        self.sources.setPlaceholderText(tr("Выбери папку с играми GOD или XEX"))
        self.sources.setMinimumContentsLength(12)
        self.sources.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.sources.currentTextChanged.connect(self.sources.setToolTip)
        controls.addWidget(self.sources, 1)
        self.add = QPushButton(tr("Добавить папку"))
        self.add.setIcon(icon("add"))
        self.add.clicked.connect(self.select_folder)
        self.remove = QPushButton(tr("Убрать папку"))
        self.remove.setToolTip(tr("Убрать папку из магазина, сохранив файлы на ПК"))
        self.remove.clicked.connect(self.exclude)
        self.refresh = QPushButton(tr("Обновить"))
        self.refresh.clicked.connect(self.rescan)
        self.verify = QPushButton(tr("Проверить"))
        self.verify.setToolTip(
            tr("Побайтная сверка по блокам исходного .torrent без подключения к сети")
        )
        self.verify.clicked.connect(self.verify_game)
        self.ftp = QPushButton(tr("FTP обложек…"))
        self.ftp.setToolTip(
            tr("Выбрать файл параметров FTP для передачи недостающих обложек")
        )
        self.ftp.clicked.connect(self.choose_ftp)
        for button in (self.add, self.remove, self.refresh):
            controls.addWidget(button)
        top.addLayout(controls)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Поиск игр на ПК по названию или Title ID"))
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_games)
        actions = QHBoxLayout()
        actions.addWidget(self.search, 1)
        self.auto_verify = QCheckBox(tr("Автосверка"))
        self.auto_verify.setToolTip(
            tr(
                "Проверять новые и изменённые игры по локальным .torrent без подключения к пирам."
            )
        )
        self.auto_verify.setChecked(not self.auto_off.is_file())
        self.auto_verify.clicked.connect(self.set_auto_verify)
        actions.addWidget(self.auto_verify)
        actions.addWidget(self.verify)
        actions.addWidget(self.ftp)
        top.addLayout(actions)
        self.view = tree(
            [
                tr("Игра на ПК"),
                "Title ID",
                tr("Размер"),
                "Aurora",
                tr("Обложка"),
                tr("Состояние"),
            ],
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
            tr("Нет готовых игр"),
            tr("Добавь папку с играми GOD (00007000) или XEX (default.xex)."),
        )
        top.addWidget(self.view, 1)
        self.auto_progress = label("", "small")
        self.auto_progress.setTextFormat(Qt.TextFormat.PlainText)
        self.auto_progress.setWordWrap(True)
        self.auto_progress.hide()
        top.addWidget(self.auto_progress)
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
            tr(
                "Установка по сети в Aurora    ·    BACK → Scripts → Xbox360Monitor Store"
            ),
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
        if isinstance(game, XexPackage):
            text = tr("XEX · Для установки выбери «На USB…». {0}", text)
        self.detail.setText(text)
        self.detail.setVisible(bool(text))

    def poll_sources(self):
        if not self.worker and not self.art.closing:
            self.rescan(background=True)

    def set_auto_verify(self, enabled):
        try:
            if enabled:
                self.auto_off.unlink(missing_ok=True)
            else:
                save(self.auto_off, b"")
        except OSError:
            self.auto_verify.setChecked(not enabled)
            self.notice.setText(tr("Не удалось сохранить настройку автосверки."))
            return
        self.auto_retry.clear()
        self.manifests = ManifestIndex()
        if not enabled:
            if self.auto_job:
                self.auto_job.requestInterruption()
            self.auto_progress.hide()
        self.rescan(background=True)

    def start_next(self, queue):
        if not self.auto_verify.isChecked() or self.auto_job or self.art.closing:
            return
        if self.usb and self.usb.worker:
            return
        now = time.monotonic()
        self.auto_retry = {
            g: t for g, t in self.auto_retry.items() if t > now and g in self.games
        }
        for game, source in queue:
            if game in self.auto_retry or any(
                game.parts[-1].path.is_relative_to(task.folder)
                for task in self.downloads.queue.tasks.values()
            ):
                continue
            self.auto_job = VerifyGame(
                game, self.settings.parent, source, automatic=True
            )
            self.auto_progress.setText(tr("Автосверка · {0}", game.name))
            self.auto_progress.show()
            self.auto_job.progress.connect(self.auto_progress.setText)
            self.auto_job.finished.connect(self.auto_finished)
            self.auto_job.start(QThread.Priority.LowPriority)
            break
        self.controls()

    def auto_finished(self):
        job = self.auto_job
        self.auto_job = None
        job.deleteLater()
        if (
            self.auto_verify.isChecked()
            and not job.success
            and job.message
            and job.game in self.games
        ):
            self.auto_retry[job.game] = time.monotonic() + 300
            self.auto_progress.setText(job.message)
        else:
            self.auto_progress.hide()
        self.controls()
        if self.auto_verify.isChecked() and self.watch.isActive() and self.roots:
            self.rescan(background=True)

    def verify_game(self, checked=False, *, game=None, selected=None):
        if self.auto_job:
            return
        if isinstance(self.worker, VerifyGame):
            self.worker.requestInterruption()
            return
        if self.worker or self.server:
            return
        game = game or self.current_game()
        if not game:
            self.notice.setText(tr("Выбери игру для сверки."))
            return
        if any(
            game.parts[-1].path.is_relative_to(t.folder)
            for t in self.downloads.queue.tasks.values()
        ):
            self.notice.setText(
                tr("Для встроенной загрузки открой «Загрузки» и запусти проверку там.")
            )
            return
        self.notice.setText(tr("Ищу исходный .torrent на ПК…"))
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
                tr("Выбери исходный .torrent"),
                str(job.game.parts[-1].path.parent.parent),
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
                tr(
                    "Эта игра пока недоступна для установки. Можно выбрать другую игру или папку."
                )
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
            self, tr("Файл параметров FTP Aurora"), str(Path.home())
        )
        if path:
            try:
                self.art.configure(path)
                self.art_changed()
            except (OSError, ValueError) as exc:
                self.notice.setText(tr("Ошибка файла FTP. ") + str(exc))

    def art_changed(self):
        for i in range(self.view.topLevelItemCount()):
            row = self.view.topLevelItem(i)
            key = row.data(0, Qt.ItemDataRole.UserRole)
            message = self.art.describe(key)
            row.setText(4, message)
            row.setToolTip(4, message)
        if self.art.job or self.art.pending:
            key = self.art.job.key if self.art.job else next(iter(self.art.pending))
            name = next((g.name for g in self.games if g.title_id == key[:8]), key[:8])
            text = tr(
                "Обложки · заданий на Xbox {0}   •   {1}   ·   {2}",
                len(self.art.pending),
                name,
                self.art.describe(key),
            )
        else:
            linked = (
                self.art.config.is_file()
                or self.library.files.configured
                or self.library.files.settings
            )
            text = tr("Проверка папок каждые 15 с   •   ") + (
                tr("Обложки по FTP · только отсутствующие")
                if linked
                else tr("Для отправки обложек выбери «FTP обложек…»")
            )
        self.art_info.setText(text)
        self.art_info.setVisible(bool(self.art.pending or self.art.job or self.roots))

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
            self.notice.setText(tr("Не удалось прочитать очередь обложек."))
        if self.settings.is_file():
            try:
                roots = json.loads(self.settings.read_text(encoding="utf-8"))
                if not isinstance(roots, list) or not all(
                    isinstance(s, str) and Path(s).is_absolute() for s in roots
                ):
                    raise ValueError()
                self.roots = [Path(s).resolve() for s in roots]
            except (OSError, ValueError):
                self.notice.setText(tr("Не удалось прочитать список папок магазина."))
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
            self.notice.setText(tr("Не удалось сохранить список папок на ПК."))
            return
        self.roots = paths
        if self.auto_job:
            self.auto_job.requestInterruption()
        self.fill_sources()
        self.rescan()

    def select_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, tr("Папка с играми GOD или XEX"), str(Path.home())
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
        self.verify.setText(tr("Остановить") if checking else tr("Проверить"))
        self.verify.setEnabled(
            checking
            or (available and not self.auto_job and self.current_game() is not None)
        )
        self.to_usb.setEnabled(not checking)
        self.instructions.setVisible(bool(self.server))
        self.add.setToolTip(tr("Добавить папку с играми на ПК"))
        self.search.setVisible(bool(self.games or self.search.text()))
        self.verify.setVisible(bool(self.games or checking))
        self.ftp.setVisible(bool(self.roots or self.art.pending))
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
            self.auto_progress.hide()
            self.art.refresh([])
            if background:
                return
            self.auto_start = False
            self.view.clear()
            self.notice.setText(
                tr(
                    "GOD можно устанавливать по сети или на USB. Для XEX доступна установка на USB."
                )
            )
            self.controls()
            return
        self.worker = Scan(
            list(self.roots),
            self.downloads.queue.tasks.values(),
            self.settings.parent,
            index=self.manifests if self.auto_verify.isChecked() else None,
        )
        self.worker.background = background
        self.controls()
        if not background:
            self.notice.setText(tr("Проверка заголовков и состава пакетов…"))
        self.worker.finished.connect(self.scanned)
        self.worker.start()

    def scanned(self):
        job = self.worker
        self.worker = None
        games, warnings = job.result
        job.deleteLater()
        if not self.watch.isActive():
            return
        if self.rescan_pending:
            self.rescan_pending = False
            self.rescan(background=job.background)
            return
        tasks = self.downloads.queue.tasks
        for key in job.invalid:
            if key in tasks:
                tasks[key].state = tr("Файлы изменились · проверь загрузку")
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
        self.start_next(job.queue)
        if job.background and not changed and not warnings:
            self.controls()
            return
        self.render()
        if job.queue and self.auto_verify.isChecked():
            self.notice.setText(
                tr(
                    "Готово · {0} из {1}. В очереди автосверки · {2}.",
                    len(self.ready),
                    len(self.games),
                    len(job.queue),
                )
                + (" " + tr("Пропущено ") + str(len(warnings)) if warnings else "")
            )
        elif warnings:
            self.notice.setText(
                tr("Пропущено ") + str(len(warnings)) + " · " + warnings[0]
            )
        elif len(self.ready) < len(self.games):
            self.notice.setText(
                tr(
                    "Готово · {0} из {1}. Выбери игру, чтобы увидеть причину. Кнопка «Проверить» сверит файлы с .torrent.",
                    len(self.ready),
                    len(self.games),
                )
            )
        elif not self.games:
            self.notice.setText(
                tr("Не найдены игры GOD (00007000) или XEX (default.xex).")
            )
        elif not any(g.network_compatible for g in self.games):
            self.notice.setText(tr("Эти игры доступны только через «На USB…»."))
        else:
            biggest = max(
                p.size for g in self.games if g.network_compatible for p in g.parts
            )
            self.notice.setText(
                tr(
                    "Готово пакетов  {0}    •    Временно на диске Aurora до {1} МиБ    •    Проверь свободное место перед установкой.",
                    len(self.games),
                    (biggest + 1048575) // 1048576,
                )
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
            title = game.name if game else g.name
            if isinstance(g, XexPackage):
                title += tr(" · XEX · Только USB")
            elif not g.network_compatible:
                title += tr(" · Только USB")
            row = QTreeWidgetItem(
                [
                    title,
                    g.title_id,
                    tr("{0} ГиБ", f"{g.size / 1073741824:.2f}"),
                    tr("Есть") if game else tr("Нет в базе"),
                    self.art.describe(g.key),
                    self.states[g.key][0],
                ]
            )
            row.setData(0, Qt.ItemDataRole.UserRole, g.key)
            row.setToolTip(
                0, tr("{0}\n{1}\nФайлов · {2}", title, g.parts[-1].path, len(g.parts))
            )
            row.setToolTip(
                3,
                tr(
                    "По последнему чтению библиотеки. Наличие файлов проверит скрипт на Xbox."
                ),
            )
            row.setToolTip(5, self.states[g.key][1])
            row.setForeground(5, QColor(MINT if g in self.ready else "#ffc480"))
            self.view.addTopLevelItem(row)
            if selected == g.key:
                self.view.setCurrentItem(row)
            self.set_art(row)
        self.filter_games()

    def filter_games(self):
        query = self.search.text().strip().casefold()
        first = None
        for i in range(self.view.topLevelItemCount()):
            row = self.view.topLevelItem(i)
            hit = query in (row.text(0) + " " + row.text(1)).casefold()
            row.setHidden(not hit)
            if hit and first is None:
                first = row
        selected = self.view.currentItem()
        if not selected or selected.isHidden():
            self.view.setCurrentItem(first)
        self.view.filtered_empty = first is None
        if self.games and first is None:
            self.view.empty_state(
                "search", tr("Игр не найдено"), tr("Измени название или Title ID.")
            )
        elif not self.games:
            self.view.empty_state(
                "library",
                tr("Добавь игры с компьютера"),
                tr("Выбери папку с играми GOD или XEX."),
            )
        self.view.viewport().update()
        self.controls()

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
            self.notice.setText(tr("Не удалось запустить магазин. ") + str(exc))
            return
        host, port = self.server.server_address
        self.status.setText(tr("●  Магазин работает    {0}:{1}", host, port))
        self.status.setStyleSheet(f"color:{MINT}")
        self.toggle.setText(tr("Остановить"))
        self.notice.setText(
            tr("Ожидание Xbox. Оставь монитор открытым до завершения загрузки.")
        )
        self.controls()

    def stop(self):
        if self.server:
            self.server.stop()
            self.server = None
            self.status.setText(tr("Магазин выключен"))
            self.status.setStyleSheet("")
            self.toggle.setText(tr("Запустить магазин"))
            self.notice.setText(tr("Сервер остановлен. Файлы больше не раздаются."))
            self.controls()
