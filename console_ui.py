"""Xbox storage maintenance and the optional remote, sharing the Aurora FTP lock."""

import time
from functools import partial
from http.client import HTTPException

from PIL.Image import DecompressionBombError
from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from appearance import MINT, DataTable, icon, label
from console_remote import POWER, aurora_path, capture, home, launch, running, site, tap
from console_repair import repair
from console_scan import scan, verify
from console_trash import Receipt, allowed, change, receipts
from diagnostics import GAP
from i18n import tr
from navigation import Segments
from Xbox360 import FTP_ERRORS, explain


def size_text(size):
    if size < 1024:
        return tr("{0} Б", size)
    if size < 2**20:
        return tr("{0} КиБ", f"{size / 1024:.1f}")
    if size < 2**30:
        return tr("{0} МиБ", f"{size / 2**20:.1f}")
    return tr("{0} ГиБ", f"{size / 2**30:.2f}")


def button(layout, text, slot, style=""):
    b = QPushButton(text)
    if style:
        b.setObjectName(style)
    b.clicked.connect(lambda: slot())
    layout.addWidget(b)
    return b


def plain():
    w = QLabel()
    w.setWordWrap(True)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return w


def confirm(parent, title, text, details=""):
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    if details:
        box.setDetailedText(details)
    accept = box.addButton(title, QMessageBox.ButtonRole.AcceptRole)
    cancel = box.addButton(tr("Отмена"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is accept


class Job(QThread):
    progress = Signal(str)

    def __init__(self, kind, operation):
        super().__init__()
        self.kind, self.operation = kind, operation
        self.result = self.error = None

    def check(self):
        if self.isInterruptionRequested():
            raise InterruptedError(tr("Операция остановлена."))

    def run(self):
        try:
            if self.kind in ("scan", "verify", "transfer"):
                self.result = self.operation(
                    progress=self.progress.emit, check=self.check
                )
            elif self.kind in ("trash", "restore", "purge", "repair"):
                self.result = self.operation(progress=self.progress.emit)
            else:
                self.result = self.operation()
        except FTP_ERRORS + (
            HTTPException,
            TypeError,
            RecursionError,
            DecompressionBombError,
            KeyError,
            IndexError,
            OverflowError,
        ) as exc:
            self.error = str(exc) if isinstance(exc, InterruptedError) else explain(exc)


class Remote(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.setWindowTitle(tr("Пульт Xbox 360"))
        self.resize(630, 520)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        title = QHBoxLayout()
        title.addWidget(label("Aurora   ·   FTP   ·   " + page.ip, "heading"), 1)
        button(title, tr("Настроить FTP"), self.ftp, "quiet").setIcon(icon("link"))
        layout.addLayout(title)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        for key, title in POWER.items():
            button(
                bar,
                title,
                partial(self.power, key),
                "mark" if key == "SHUTDOWN" else "",
            )
        layout.addWidget(label("Nova WebUI   ·   HTTP 9999", "heading"))
        login = QHBoxLayout()
        layout.addLayout(login)
        self.user = QLineEdit()
        self.user.setPlaceholderText(tr("Логин Nova"))
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText(tr("Пароль Nova"))
        login.addWidget(self.user)
        login.addWidget(self.password)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        button(
            bar,
            tr("Игра и версия TU"),
            lambda: page.run("title", partial(running, page.ip, self.login(), True)),
        )
        button(
            bar,
            tr("Скриншот"),
            lambda: page.run(
                "capture", partial(capture, page.ip, self.login(), page.shots)
            ),
        )
        button(bar, tr("Папка снимков"), self.open_folder)
        self.path = None
        self.home_button = button(bar, tr("В Aurora"), self.home)
        self.home_button.setToolTip(
            tr("Сначала нажми «Игра и версия TU», пока на Xbox открыта Aurora.")
        )
        note = label(
            tr(
                "Запуск GOD и XBLA использует эти же данные. Пароль хранится только в памяти. Используй доверенную локальную сеть."
            )
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.enabled_pad = QCheckBox(
            tr("Включить кнопки XBDM · порт 730 · геймпад 1 (экспериментально)")
        )
        layout.addWidget(self.enabled_pad)
        pad = QWidget()
        grid = QGridLayout(pad)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        pad.setMinimumHeight(124)
        grid.setVerticalSpacing(4)
        colors = {"A": "#73ecac", "B": "#ff8b89", "X": "#80c5ff", "Y": "#ffce70"}
        for row, col, name in (
            (0, 1, "↑"),
            (1, 0, "←"),
            (1, 2, "→"),
            (2, 1, "↓"),
            (0, 3, "LB"),
            (0, 4, "RB"),
            (1, 3, "Back"),
            (1, 4, "Start"),
            (0, 6, "Y"),
            (1, 5, "X"),
            (1, 7, "B"),
            (2, 6, "A"),
        ):
            b = QPushButton(name)
            b.setAccessibleName(tr("Геймпад · ") + name)
            if name in colors:
                b.setStyleSheet("color:" + colors[name] + ";font-weight:700;")
            b.clicked.connect(
                lambda checked=False, key=name: page.run(
                    "tap", partial(tap, page.ip, key)
                )
            )
            grid.addWidget(b, row, col)
        pad.hide()
        self.enabled_pad.toggled.connect(pad.setVisible)
        layout.addWidget(pad)
        self.status = plain()
        self.status.setText(
            tr(
                "Для возврата в Aurora сначала нажми «Игра и версия TU», пока открыта оболочка."
            )
        )
        layout.addWidget(self.status, 1)
        button(layout, tr("Закрыть пульт"), self.close)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)

    def ftp(self):
        self.close()
        self.page.configure.emit()

    def closeEvent(self, event):
        self.enabled_pad.setChecked(False)
        super().closeEvent(event)

    def home(self):
        if not self.path:
            self.page.message(
                tr(
                    "Открой Aurora на Xbox и нажми «Игра и версия TU», чтобы запомнить путь до закрытия монитора."
                )
            )
            return
        if confirm(
            self,
            tr("В Aurora"),
            self.path + tr("\nТекущая игра закроется. Сохрани прогресс."),
        ):
            self.page.run("home", partial(home, self.page.ip, self.login(), self.path))

    def open_folder(self):
        self.page.shots.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.page.shots)))

    def login(self):
        return self.user.text(), self.password.text()

    def power(self, key):
        if confirm(
            self,
            POWER[key],
            tr(
                "{0} · {1}?\nНесохранённый прогресс и текущие передачи могут быть потеряны.",
                POWER[key],
                self.page.ip,
            ),
        ):
            self.page.ftp_job("power", site, key)


class Maintenance(QWidget):
    storage_changed = Signal()
    configure = Signal()

    def __init__(self, window):
        super().__init__()
        self.main = window
        self.ip = window.ip
        self.files = window.files
        self.root = window.path.parent / "console-trash" / self.ip
        self.shots = window.path.parent / "screenshots" / self.ip
        self.items = []
        self.errors = []
        self.results = {}
        self.plans = {}
        self.worker = None
        self.scanned = False
        self.remote = Remote(self)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        top = QHBoxLayout()
        box.addLayout(top)
        self.scan_button = button(
            top, tr("Сканировать Xbox"), self.start_scan, "primary"
        )
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(tr("Название, Title ID или путь"))
        top.addWidget(self.search, 1)
        self.filter = QComboBox(self)
        self.filter.addItems(
            [
                tr("Все объекты"),
                tr("Игры"),
                tr("Проблемы"),
                tr("DLC и TU"),
                tr("Дубликаты"),
                tr("Корзина"),
            ]
        )
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.scan_button.setIcon(icon("refresh", "#0c281d"))
        button(top, tr("Настроить FTP"), self.configure.emit).setIcon(icon("link"))
        self.log = button(top, tr("Журнал"), self.report)
        modes = QHBoxLayout()
        box.addLayout(modes)
        self.filters = Segments(
            modes,
            self.filter,
            [
                tr("Все"),
                tr("Игры"),
                tr("Проблемы"),
                tr("DLC и TU"),
                tr("Дубликаты"),
                tr("Корзина"),
            ],
        )
        self.filters.buttons[-1].setIcon(icon("cleanup"))
        modes.addStretch()
        self.reset_search = button(modes, tr("Сбросить"), self.search.clear, "quiet")
        bar = QHBoxLayout()
        box.addLayout(bar)
        self.summary = label("")
        bar.addWidget(self.summary, 1)
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        self.table = DataTable()
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setHeaderLabels(
            [tr("Игра / пакет"), tr("Тип"), tr("Диск"), tr("Размер"), tr("Состояние")]
        )
        head = self.table.header()
        head.setStretchLastSection(False)
        for i in (0, 4):
            head.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
        for i, width in ((1, 78), (2, 82), (3, 104)):
            self.table.setColumnWidth(i, width)
        box.addWidget(self.table, 1)
        self.detail = plain()
        self.detail.setObjectName("muted")
        self.detail.setMinimumHeight(38)
        self.detail.setMaximumHeight(64)
        box.addWidget(self.detail)
        bar = QHBoxLayout()
        box.addLayout(bar)
        self.verify_button = button(bar, tr("Проверить файлы"), self.verify)
        self.fix = button(bar, tr("Восстановить Data"), self.fix_data)
        self.play = button(bar, tr("Запустить"), self.play_game)
        self.keep = button(bar, tr("Оставить этот TU"), self.keep_tu)
        self.restore = button(bar, tr("Восстановить"), lambda: self.modify("restore"))
        self.info = button(bar, tr("Состав"), self.inventory)
        bar.addStretch()
        self.remove = button(
            bar,
            tr("В корзину"),
            lambda: self.modify("purge" if self.trash() else "trash"),
            "mark",
        )
        self.status = plain()
        self.status.setObjectName("muted")
        self.status.setMinimumHeight(22)
        self.status.setMaximumHeight(58)
        box.addWidget(self.status)
        self.restore.setIcon(icon("back"))
        self.play.setIcon(icon("play", MINT))
        self.verify_button.setIcon(icon("shield", MINT))
        self.remove.setIcon(icon("cleanup", "#ff9999"))
        self.search.textChanged.connect(self.render)
        self.filter.currentIndexChanged.connect(self.render)
        self.table.itemSelectionChanged.connect(self.selection)
        self.table.setAccessibleName(tr("Объекты на Xbox"))
        self.table.itemDoubleClicked.connect(self.inventory)
        self.message(
            tr(
                "Сканирование только читает файлы. Для выбора нескольких пакетов используй Ctrl или Shift."
            )
        )
        self.render()

    def message(self, text):
        self.status.setToolTip(text)
        self.status.setText(text[:250])
        if self.remote.isVisible():
            self.remote.status.setText(text[:350])

    def trash(self):
        return self.filter.currentIndex() == 5

    def selected(self):
        return [r.data(0, Qt.ItemDataRole.UserRole) for r in self.table.selectedItems()]

    def render(self):
        mode = self.filter.currentIndex()
        query = self.search.text().strip().casefold()
        self.reset_search.setVisible(bool(query))
        self.table.clear()
        data = self.items
        if self.trash():
            try:
                data = receipts(self.root)
            except ValueError as exc:
                self.message(str(exc))
                data = []
        count = total = issues = 0
        for entry in data:
            x = entry.item if self.trash() else entry
            result = self.results.get(x.location, "")
            warning = bool(
                x.issue
                or x.note
                and x.note != tr("Media ID совпадает")
                or "\n" in result
                or result.startswith(
                    (
                        tr("Отличается"),
                        tr("Нет на"),
                        tr("Только на"),
                        tr("Пустой"),
                        tr("Не удалось"),
                    )
                )
            )
            if (
                mode == 1
                and x.kind not in ("GOD", "XBLA", "XEX")
                or mode == 2
                and not warning
                or mode == 3
                and x.kind not in ("DLC", "TU")
                or mode == 4
                and tr("дубликат") not in x.note
            ):
                continue
            description = " · ".join(
                filter(
                    None,
                    (
                        x.name,
                        x.caption,
                        x.title,
                        x.media,
                        x.location,
                        x.note,
                        x.issue,
                        result,
                    ),
                )
            )
            if query not in description.casefold():
                continue
            count += 1
            total += x.size
            issues += warning
            name = x.name
            if x.kind in ("DLC", "TU"):
                caption = x.caption if x.caption != x.name else ""
                if x.kind == "TU":
                    caption = " · ".join(filter(None, (caption, x.launch)))
                if caption:
                    name += " · " + caption
            state = " · ".join(
                filter(None, (x.issue, x.note, result.split("\n")[0]))
            ) or tr("Структура в порядке")
            if self.trash():
                state = tr("В корзине · ") + entry.key[:8]
            row = QTreeWidgetItem(
                [
                    name,
                    x.kind,
                    x.folder[0] if x.tree else "—",
                    size_text(x.size) if x.tree else "—",
                    state,
                ]
            )
            row.setData(0, Qt.ItemDataRole.UserRole, entry)
            row.setForeground(4, QColor("#ffc480" if warning else MINT))
            for i in range(5):
                row.setToolTip(i, description[:700])
            self.table.addTopLevelItem(row)
        if self.scanned and not self.trash() or self.trash() and query:
            title = tr("Ничего не найдено")
            hint = tr("Измени поиск или выбери другой фильтр.")
        elif self.trash():
            title, hint = (
                tr("Корзина пуста"),
                tr("Здесь появятся пакеты, перемещённые на этой консоли."),
            )
        else:
            title = tr("Проверь игры на Xbox")
            hint = tr("Открой Aurora, настрой FTP и нажми «Сканировать Xbox».")
        self.table.empty_state("cleanup" if self.trash() else "shield", title, hint)
        self.summary.setVisible(self.trash() or self.scanned)
        self.filters.buttons[2].setText(
            tr("Проблемы")
            if self.trash() or mode != 0 or not issues
            else tr("Проблемы · {0}", issues)
        )
        self.filters.buttons[-1].setText(tr("Корзина"))
        if self.trash() and not query:
            self.filters.buttons[-1].setText(tr("Корзина · {0}", count))
        self.summary.setText(
            tr(
                "Объектов  {0}     •     {1}     •     Требуют внимания  {2}",
                count,
                size_text(total),
                issues,
            )
            if not self.trash()
            else tr(
                "В корзине  {0}    •    {1}    •    Место освободится после удаления",
                count,
                size_text(total),
            )
        )
        self.log.setText(tr("Журнал · {0}", len(self.errors)))
        self.selection()

    def selection(self):
        selected = self.selected()
        items = [r.item if isinstance(r, Receipt) else r for r in selected]
        single = items[0] if len(items) == 1 else None
        idle = self.worker is None
        trash = self.trash()
        if single:
            x = single
            text = f"{x.title}   ·   Media ID {x.media or '—'}   ·   {x.caption or x.name}\n{x.location}"
            if x.tree and not allowed(x):
                text += tr(" · Только чтение")
        elif selected:
            text = tr(
                "Выбрано {0} · {1}", len(items), size_text(sum(x.size for x in items))
            )
        else:
            text = tr(
                "Выбери объекты в таблице. Двойной щелчок открывает состав пакета."
            )
        self.detail.setText(text[:245].replace("/", "/\u200b"))
        self.detail.setToolTip(text)
        self.detail.setVisible(bool(items))
        self.info.setVisible(bool(items))
        self.remove.setVisible(bool(items))
        self.remove.setText(tr("Удалить навсегда") if trash else tr("В корзину"))
        self.remove.setEnabled(idle and bool(items) and all(map(allowed, items)))
        self.remove.setToolTip(
            tr("В выборке есть объекты только для чтения.")
            if items and not all(map(allowed, items))
            else tr("Показать список перед подтверждением")
        )
        self.verify_button.setToolTip(
            tr(
                "Полное чтение по FTP. При наличии копии в магазине файлы сравниваются с ПК."
            )
        )
        self.info.setEnabled(bool(single))
        self.restore.setVisible(trash and bool(items))
        self.restore.setEnabled(idle and bool(items))
        self.verify_button.setVisible(not trash and bool(items))
        self.verify_button.setEnabled(
            idle and bool(items) and all(x.tree for x in items)
        )
        self.fix.setVisible(
            bool(
                not trash
                and single
                and single.location in self.plans
                and allowed(single)
            )
        )
        self.fix.setEnabled(idle)
        self.play.setVisible(
            bool(not trash and single and single.kind in ("GOD", "XEX", "XBLA"))
        )
        self.play.setEnabled(
            bool(
                idle
                and single
                and single.kind in ("XEX", "GOD", "XBLA")
                and not single.issue
                and allowed(single)
            )
        )
        self.keep.setVisible(bool(not trash and single and single.kind == "TU"))
        self.keep.setEnabled(bool(idle and single and self.others(single)))

    def others(self, item):
        if item.kind != "TU" or item.issue or tr("Media ID совпадает") not in item.note:
            return []
        return [
            x
            for x in self.items
            if x.kind == "TU"
            and x.title == item.title
            and x.media == item.media
            and x != item
            and allowed(x)
        ]

    def keep_tu(self):
        item = self.selected()[0]
        self.modify("trash", self.others(item), keep=item)

    def show_text(self, title, text):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(760, 460)
        layout = QVBoxLayout(dialog)
        field = QPlainTextEdit()
        field.setReadOnly(True)
        field.setPlainText(text)
        layout.addWidget(field)
        button(layout, tr("Закрыть"), dialog.close)
        dialog.exec()

    def inventory(self):
        selected = self.selected()
        if len(selected) != 1:
            return
        r = selected[0]
        x = r.item if isinstance(r, Receipt) else r
        lines = [
            x.name,
            x.caption,
            x.location,
            x.issue,
            x.note,
            self.results.get(x.location, ""),
        ]
        if isinstance(r, Receipt):
            lines.append(tr("Корзина · /") + "/".join(r.folder))
        lines.extend(
            f"{n}   {size_text(s) if s >= 0 else tr('папка')}" for n, s in x.tree
        )
        self.show_text(tr("Состав · ") + x.title, "\n".join(filter(None, lines)))

    def report(self):
        lines = [
            *self.errors,
            *(f"{path}\n{result}" for path, result in self.results.items()),
        ]
        self.show_text(
            tr("Журнал проверки"), "\n\n".join(lines) or tr("Нет сообщений.")
        )

    def start_scan(self):
        if self.worker:
            self.worker.requestInterruption()
            self.message(tr("Остановка…"))
        else:
            self.ftp_job("scan", scan)

    def verify(self):
        items = self.selected()
        local = tuple(self.main.store.games)

        def verify_all(settings, progress, check):
            results = {}
            plans = {}
            for item in items:
                check()
                try:
                    results[item.location] = verify(
                        settings, item, local, progress, check, plans
                    )
                except InterruptedError:
                    raise
                except FTP_ERRORS as exc:
                    results[item.location] = tr("Не удалось прочитать · ") + explain(
                        exc
                    )
            return results, plans

        self.ftp_job("verify", verify_all)

    def fix_data(self):
        item = self.selected()[0]
        plan = self.plans[item.location]
        names = [part.path.name for part, _ in plan[1]]
        if confirm(
            self,
            tr("Восстановить Data"),
            tr(
                "{0} · {1}\nЧастей для замены или добавления · {2}. Старые части останутся в XMRepair. Останови игру и установки.",
                item.name,
                item.location,
                len(names),
            ),
            "\n".join(names),
        ):
            self.ftp_job("repair", repair, item, plan, self.main.path.parent)

    def play_game(self):
        item = self.selected()[0]
        if item.kind != "XEX" and not all(self.remote.login()):
            self.remote.show()
            self.message(
                tr(
                    "Введи логин и пароль Nova. Затем вернись к играм и нажми «Запустить»."
                )
            )
            return
        if confirm(
            self,
            tr("Запустить"),
            item.name + "\n" + item.location + tr("\nТекущее приложение закроется."),
        ):
            self.ftp_job("launch", launch, item, self.remote.login())

    def modify(self, action, selected=None, keep=None):
        targets = selected if selected is not None else self.selected()
        items = [r.item if isinstance(r, Receipt) else r for r in targets]
        if not targets or not all(map(allowed, items)):
            return
        if (
            self.main.last
            and time.time() - self.main.last < GAP
            and self.main.title != "Aurora"
            and self.main.title_id
        ):
            self.message(tr("Выйди из игры и открой Aurora перед изменением файлов."))
            return
        title, hint = {
            "trash": (
                tr("В корзину"),
                tr(
                    "Файлы останутся на том же диске в XMTrash. Закрой игру и останови установки. Сохранения профиля останутся на месте."
                ),
            ),
            "restore": (
                tr("Восстановить"),
                tr("Файлы вернутся в исходный каталог без перезаписи."),
            ),
            "purge": (
                tr("Удалить навсегда"),
                tr(
                    "Файлы будут безвозвратно удалены из XMTrash. Отменить это действие нельзя."
                ),
            ),
        }[action]
        if keep:
            hint = (
                tr("Останется ")
                + keep.location
                + tr(
                    ". Другие выбранные TU с этим Media ID уйдут в корзину. Проверь активацию в Aurora."
                )
            )
        paths = [
            f"{x.kind} · {x.name} · {size_text(x.size)}\n{x.location}" for x in items
        ]
        preview = "\n".join(paths[:3]) + (
            tr("\n… см. подробности") if len(items) > 3 else ""
        )
        details = "\n\n".join(
            p + "\n" + "\n".join(n for n, _ in x.tree) for p, x in zip(paths, items)
        )
        if confirm(
            self,
            title,
            tr(
                "{0} · {1} объект(ов) · {2}\n{3}\n\n{4}",
                self.ip,
                len(items),
                size_text(sum(x.size for x in items)),
                preview,
                hint,
            ),
            details,
        ):
            self.ftp_job(action, change, self.root, action, targets, keep)

    def ftp_job(self, kind, operation, *args):
        settings = self.files.credentials()
        if not all(settings) or settings[0] != self.ip:
            self.message(
                tr("В разделе «Файлы Aurora» введи FTP-данные для ") + self.ip + "."
            )
            return
        self.run(kind, partial(operation, settings, *args))

    def run(self, kind, operation):
        if self.main.udp_only:
            return
        if (
            kind in ("trash", "restore", "purge", "repair")
            and self.main.last
            and time.time() - self.main.last < GAP
            and self.main.title != "Aurora"
            and self.main.title_id
        ):
            self.message(tr("Выйди из игры и открой Aurora."))
            return
        if self.worker or self.files.worker or not self.files.isEnabled():
            self.message(tr("Дождись завершения операции FTP."))
            return
        if (
            kind not in ("scan", "verify", "title", "capture")
            and self.main.store.server
        ):
            self.message(tr("Сначала останови раздачу в «Магазине»."))
            return
        if kind == "verify":
            self.plans.clear()
        self.worker = self.files.worker = Job(kind, operation)
        self.files.controls()
        self.remote.setEnabled(False)
        self.scan_button.setEnabled(kind in ("scan", "verify"))
        self.scan_button.setText(
            tr("Остановить") if kind in ("scan", "verify") else tr("Выполняется…")
        )
        self.message(tr("Подключение к Xbox…"))
        self.selection()
        self.worker.progress.connect(self.message)
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def invalidate(self):
        self.items = []
        self.results.clear()
        self.plans.clear()
        self.scanned = False
        self.render()

    def finished(self):
        job = self.worker
        self.worker = self.files.worker = None
        self.files.controls()
        self.remote.setEnabled(True)
        self.scan_button.setEnabled(True)
        self.scan_button.setText(tr("Сканировать Xbox"))
        job.deleteLater()
        if job.kind in ("trash", "purge", "restore", "repair"):
            self.invalidate()
            self.storage_changed.emit()
        if job.error:
            if job.kind == "scan":
                self.items = []
                self.scanned = False
                self.results.clear()
                self.render()
            hint = (
                tr(" Проверь корзину и повтори сканирование.")
                if job.kind in ("trash", "purge", "restore", "repair")
                else ""
            )
            if job.kind == "repair":
                hint = tr(" Проверь XMRepair на диске и повтори сканирование.")
            self.errors.append(job.error)
            self.log.setText(tr("Журнал · {0}", len(self.errors)))
            self.message(job.error + hint)
        elif job.kind == "scan":
            self.items, self.errors = job.result
            self.results.clear()
            self.plans.clear()
            self.scanned = True
            if self.trash():
                self.filter.setCurrentIndex(0)
            self.render()
            self.message(
                tr("Есть пропуски. Подробности в журнале.")
                if self.errors
                else tr(
                    "Структура проверена. Для полной проверки выбери игру и нажми «Проверить файлы»."
                )
            )
        elif job.kind == "title":
            text, path = job.result
            try:
                if aurora_path(path):
                    self.remote.path = path
                    text += tr(" · Путь Aurora запомнен")
            except ValueError:
                text += tr(" · Неподдерживаемый путь")
            self.message(text)
        elif job.kind == "verify":
            results, plans = job.result
            self.results.update(results)
            for key in results:
                self.plans.pop(key, None)
            self.plans.update(plans)
            self.render()
            self.message(
                tr("Проверка завершена. Открой «Журнал» для просмотра результатов.")
            )
        elif job.kind in ("trash", "restore", "purge", "repair"):
            if job.kind == "trash":
                self.filter.setCurrentIndex(5)
                self.search.clear()
            self.message(
                job.result + tr(". Обнови каталог Aurora и повтори сканирование.")
            )
        else:
            self.message(job.result)
        self.selection()
