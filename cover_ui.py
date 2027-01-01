"""Live view of the store's artwork, including games removed from PC sources."""

import re

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
)

from appearance import MINT, icon, label
from chart import stamp
from console_ui import confirm
from i18n import tr
from review import tree
from store import XexPackage
from store_queue import XexDigest
from XboxTemp import TITLES

AMBER = "#ffc480"
MUTED = "#9caabe"


RED = "#ff9999"
BLUE = "#8bc6ff"
COMPLETE = {tr("Передана на Xbox"), tr("Совпадает с ПК"), tr("Уже есть на Xbox")}
LOCAL_ISSUES = {tr("Ошибка обложки"), tr("Нет обложки"), tr("Сеть отключена")}
FTP_ISSUES = {tr("Укажи файл FTP"), tr("Проверь FTP"), tr("Проверь логин FTP")}
HELP = {
    tr("Жду XEX на USB"): tr(
        "Подключи диск к Xbox. Проверь default.xex на Usb0 и доступ к нему через FTP."
    ),
    tr("Копия XEX отличается"): tr(
        "Файл default.xex на Xbox отличается от проверенного. Сверь копию игры на USB. Запись обложки пропущена."
    ),
    tr("Другое издание XEX"): tr(
        "Title ID или Media ID файла на USB не совпадает с записью Aurora. Обнови каталог на Xbox."
    ),
    tr("Несколько записей XEX"): tr(
        "В Aurora есть несколько записей этой версии XEX. Устрани дубликаты и повтори сканирование."
    ),
    tr("Другой путь XEX"): tr(
        "Проверь, что игра находится в Content/GAMES_FREEBOT на Usb0. Обнови каталог Aurora."
    ),
    tr("Жду сканирования Aurora"): tr(
        "Обнови список игр в Aurora. Монитор ждёт запись об установленной игре."
    ),
    tr("Жду игру на USB"): tr(
        "Проверь USB в Xbox. Монитор не нашёл на Usb0 нужный контейнер игры с совпадающей контрольной суммой."
    ),
    tr("Жду FTP Aurora"): tr("Проверь подключение к сети и открой Aurora на консоли."),
    tr("Проверь FTP Aurora"): tr(
        "Проверь доступ к папке обложек и права учётной записи в FTP Server."
    ),
    tr("Сеть отключена"): tr(
        "Включи «Статистика игр → Обложки из сети» или добавь свой разворот на ПК."
    ),
    tr("Ошибка обложки"): tr(
        "Не удалось получить или подготовить обложку. Проверь интернет, доступ к XboxUnity и место на ПК."
    ),
    tr("Нет обложки"): tr(
        "В XboxUnity не нашлось разворота для этой игры. Можно добавить свой файл на ПК."
    ),
    tr("Неполная обложка"): tr(
        "Файл оборван или не содержит изображения. Нажми «Загрузить и восстановить»."
    ),
    tr("Формат обложки неизвестен"): tr(
        "Неизвестный формат файла обложки Aurora. Если изображение повреждено, нажми «Заменить обложку»."
    ),
    tr("Пустая обложка"): tr(
        "При последней сверке на Xbox была стандартная пустая картинка."
    ),
    tr("Нет в каталоге"): tr(
        "На момент сверки игры не было в каталоге Aurora. Обнови список игр на консоли и повтори сверку."
    ),
    tr("Несколько записей"): tr(
        "В Aurora найдено несколько копий игры. Сверка не выбрала одну из них."
    ),
    tr("Нет копии для сверки"): tr("Для сравнения не хватило проверенной копии на ПК."),
    tr("Файл не прочитан"): tr(
        "Монитор не смог прочитать обложку на Xbox. Проверь FTP и повтори сверку."
    ),
    tr("Файл отличается"): tr(
        "На Xbox другая обложка. Монитор не заменяет существующие изображения."
    ),
    tr("Уже есть на Xbox"): tr(
        "На Xbox уже была непустая обложка. Она сохранена без изменений."
    ),
    tr("Совпадает с ПК"): tr(
        "При последней проверке файл на Xbox совпал с копией на ПК."
    ),
    tr("Передана на Xbox"): tr(
        "Монитор отправил обложку на Xbox и проверил содержимое файла."
    ),
    tr("Нужна сверка"): tr(
        "Есть резервная копия пустой обложки. Нажми «Сверить с Xbox», чтобы узнать результат."
    ),
}


def describe_cover(art, title, keys, last):
    """Separate work in progress from the historical Xbox result."""
    local = art.prepared.get(title)
    job = art.job
    if job and job.key[:8] == title:
        if isinstance(job, XexDigest):
            return (
                art.status[job.key],
                BLUE,
                tr("Считаю контрольную сумму default.xex для очереди обложек."),
                False,
            )
        if job.settings:
            return (
                art.status[job.key],
                BLUE,
                tr("Дождись проверки записанного файла на Xbox."),
                False,
            )
        return (
            local,
            BLUE,
            (
                tr(
                    "После подготовки монитор проверит, можно ли отправить обложку на Xbox."
                )
                if keys
                else tr("Готовится файл на ПК. Задания на отправку на Xbox нет.")
            ),
            False,
        )
    if (keys or title in art.titles) and local != tr("Готова"):
        if local in LOCAL_ISSUES:
            delay = art.seconds_left(title)
            text = HELP[local]
            if local != tr("Сеть отключена"):
                text += (
                    tr(" Повтор через {0} с.", delay)
                    if delay
                    else tr(" Ожидается повтор.")
                )
            text += (
                tr(" Задание на Xbox сохранено.")
                if keys
                else tr(" Отправки на Xbox в очереди нет.")
            )
            return local, RED if local == tr("Ошибка обложки") else AMBER, text, True
        return (
            tr("В очереди на ПК"),
            AMBER,
            (
                tr(
                    "После подготовки монитор проверит игру на Xbox и попробует отправить обложку."
                )
                if keys
                else tr(
                    "Сначала монитор подготовит обложку на ПК. Отправки на Xbox в очереди нет."
                )
            ),
            False,
        )
    if not keys:
        if last in COMPLETE:
            return tr("Завершено"), MINT, HELP[last] + tr(" Новых заданий нет."), False
        if last in HELP:
            return (
                tr("Нет отправки"),
                AMBER,
                HELP[last] + tr(" Автоматическая отправка не запланирована."),
                False,
            )
        return (
            tr("Нет отправки"),
            MUTED,
            tr(
                "Для поиска недостающих обложек в Aurora нажми «Загрузить и восстановить»."
            ),
            False,
        )
    key = min(keys, key=art.seconds_left)
    reason = art.status.get(key, tr("В очереди на Xbox"))
    if reason in FTP_ISSUES:
        return (
            reason,
            RED,
            tr(
                "Отправка приостановлена. Нажми «Настроить FTP» и выбери файл с параметрами этой Xbox."
            ),
            False,
        )
    delay = art.seconds_left(key)
    if not delay and (art.files.worker or not art.files.isEnabled()):
        return (
            tr("FTP занят"),
            AMBER,
            tr("Обложка в очереди. Отправка продолжится, когда освободится FTP."),
            False,
        )
    text = HELP.get(reason, reason + ".")
    if reason == tr("В очереди на Xbox"):
        text = tr(
            "Загрузка на ПК завершена. Монитор проверит наличие игры в Aurora и отправит недостающую обложку."
        )
    normal = reason in (
        tr("В очереди на Xbox"),
        tr("Жду сканирования Aurora"),
        tr("Жду игру на USB"),
        tr("Жду XEX на USB"),
    )
    text += (
        tr(" Следующая попытка через {0} с.", delay)
        if delay
        else tr(" Монитор продолжит автоматически.")
    )
    return reason, AMBER if normal else RED, text, True


class CoverWindow(QDialog):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.setWindowTitle(tr("Обложки игр"))
        self.setObjectName("root")
        self.resize(1100, 640)
        self.store = store
        self.art = store.art
        self.cached = set()
        self.previous = set()
        self.rows = {}
        self.states = {}
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.render)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(label(tr("Обложки игр"), "title"))
        self.summary = label("")
        top.addWidget(self.summary)
        top.addStretch()
        self.ftp = QPushButton(tr("Настроить FTP"))
        self.ftp.clicked.connect(self.configure)
        top.addWidget(self.ftp)
        self.verify = QPushButton(tr("Сверить с Xbox"))
        self.verify.setIcon(icon("console", MINT))
        self.verify.setToolTip(
            tr("Проверить обложки всех игр из каталога Aurora без записи на Xbox.")
        )
        self.verify.clicked.connect(lambda: self.art.verify())
        top.addWidget(self.verify)
        layout.addLayout(top)
        self.auto = QCheckBox(
            tr("Автоматически восстанавливать повреждённые обложки на этой Xbox")
        )
        self.auto.setChecked(self.art.auto_enabled)
        self.auto.setToolTip(
            tr(
                "После подключения FTP и каждый час. Перед заменой сохраняется копия на ПК. Пустые и неизвестные обложки остаются без изменений."
            )
        )
        self.auto.clicked.connect(self.toggle_auto)
        layout.addWidget(self.auto)
        self.view = tree(
            [
                tr("Игра"),
                tr("На ПК"),
                tr("Сейчас"),
                tr("Xbox · последняя проверка"),
                tr("Проверено"),
            ],
            [232, 173, 232, 228],
        )
        self.view.header().setStretchLastSection(False)
        self.view.header().setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.view.setColumnWidth(4, 114)
        self.view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.view.header().setMinimumSectionSize(96)
        self.view.setIconSize(QSize(36, 48))
        self.view.empty_state(
            "library",
            tr("Пока нет обложек"),
            tr(
                "Нажми «Сверить с Xbox» или «Загрузить и восстановить», чтобы прочитать каталог Aurora."
            ),
        )
        layout.addWidget(self.view, 1)
        self.view.currentItemChanged.connect(self.details)
        line = QHBoxLayout()
        self.headline = label("", "heading")
        self.headline.setTextFormat(Qt.TextFormat.PlainText)
        self.headline.setWordWrap(True)
        line.addWidget(self.headline, 1)
        self.repair = QPushButton(tr("Загрузить и восстановить"))
        self.repair.setObjectName("primary")
        self.repair.setToolTip(
            tr(
                "Загрузить отсутствующие обложки на Xbox и заменить повреждённые после резервного копирования."
            )
        )
        self.repair.clicked.connect(lambda: self.art.verify(repair=True))
        line.addWidget(self.repair)
        self.replace_button = QPushButton(tr("Заменить обложку…"))
        self.replace_button.clicked.connect(self.replace_selected)
        line.addWidget(self.replace_button)
        self.send_xex = QPushButton(tr("Отправить обложку XEX"))
        self.send_xex.setObjectName("primary")
        self.send_xex.setToolTip(
            tr(
                "Проверить default.xex и добавить только недостающую обложку игры на Xbox"
            )
        )
        self.send_xex.clicked.connect(self.send_selected)
        self.send_xex.hide()
        line.addWidget(self.send_xex)
        self.retry = QPushButton(tr("Повторить сейчас"))
        self.retry.clicked.connect(lambda: self.art.retry_title(self.selected()))
        line.addWidget(self.retry)
        layout.addLayout(line)
        self.hint = label("")
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.message = label("", "activity")
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.art.changed.connect(self.render)
        self.art.covers.ready.connect(self.update_icon)

    def toggle_auto(self, enabled):
        try:
            self.art.set_auto(enabled)
        except OSError:
            self.auto.setChecked(self.art.auto_enabled)
            self.art.check_message = tr(
                "Не удалось сохранить настройку автовосстановления."
            )
            self.render()

    def configure(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Файл параметров FTP Aurora"))
        if not path:
            return
        try:
            self.art.configure(path)
            self.art.check_message = tr("Настройки FTP обновлены.")
        except (OSError, ValueError) as error:
            self.art.check_message = tr("Ошибка настроек FTP. {0}", error)
        self.render()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def present(self):
        self.cached = {
            p.stem
            for p in (self.art.root / "covers" / "aurora").glob("*.asset")
            if re.fullmatch("[0-9A-F]{8}", p.stem) and p.is_file()
        }
        # A saved placeholder predates the upload, so it cannot prove success.
        backups = self.art.root / "cover-backups" / self.art.ip
        self.previous = {
            p.stem[:8]
            for p in backups.glob("*.asset")
            if re.fullmatch("[0-9A-F]{8}_[0-9A-F]{8}", p.stem)
        }
        self.show()
        self.timer.start()
        self.render()
        self.raise_()
        self.activateWindow()

    def update_icon(self, title):
        if title in self.rows:
            pix = self.art.covers.get(title, fetch=False)
            self.rows[title].setIcon(0, QIcon(pix) if pix else icon("games", MINT))

    def selected(self):
        item = self.view.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def xex_source(self, title):
        if not title or any(k[:8] == title for k in self.art.pending):
            return None
        local = {
            g.key: g.parts[-1]
            for g in self.store.games
            if isinstance(g, XexPackage) and g.title_id == title
        }
        remote = self.art.xex.get(title)
        if remote:
            return remote, local.get(remote)
        if len(local) == 1:
            return next(iter(local.items()))
        return None

    def replace_selected(self):
        title = self.selected()
        if not title or self.art.check or self.art.job:
            return
        if (
            confirm(
                self,
                tr("Заменить обложку"),
                tr(
                    "Заменить обложку «{0}» ({1}) на Xbox? Даже если файл исправен, он будет заменён. Копия исходника сохранится на ПК в cover-backups.",
                    self.rows[title].text(0),
                    title,
                ),
            )
            and not self.art.check
            and not self.art.job
        ):
            self.art.verify(repair=True, replacement=title)

    def send_selected(self):
        source = self.xex_source(self.selected())
        if source:
            self.art.request_xex(*source)

    def details(self):
        title = self.selected()
        self.replace_button.setEnabled(
            bool(
                title
                and self.art.console_titles
                and title in self.art.console_titles
                and not self.art.job
                and not self.art.check
            )
        )
        info = self.states.get(title)
        source = self.xex_source(title)
        offer = bool(info and source and not self.art.job and not self.art.check)
        self.send_xex.setVisible(offer)
        self.send_xex.setEnabled(bool(offer and info[0] != tr("Завершено")))
        self.retry.setVisible(not offer)
        if not info:
            self.headline.setText(tr("Выбери игру, чтобы узнать подробности."))
            self.hint.clear()
            self.retry.setEnabled(False)
            return
        status, color, why, can_retry = info
        self.headline.setStyleSheet(f"color:{color};font-weight:600;")
        self.headline.setText(f"{self.rows[title].text(0)}  ·  {status}")
        if offer and status == tr("Нет отправки"):
            why = HELP.get(self.rows[title].text(3), "") + tr(
                " Нажми «Отправить обложку XEX». Переносить игру заново не нужно."
            )
        self.hint.setText(why.strip())
        self.retry.setEnabled(
            bool(can_retry and not self.art.job and not self.art.check)
        )

    def render(self):
        if not self.isVisible():
            return
        art = self.art
        pending = {}
        for key in art.pending:
            pending.setdefault(key[:8], []).append(key)
        titles = self.cached.union(art.titles, pending, art.results, self.previous)
        if art.console_titles is not None:
            titles = art.console_titles.union(pending)
        names = {
            t: art.console_names[t]
            if t in art.console_names
            else self.store.library.entries[t].name
            if t in self.store.library.entries
            else TITLES.get(t, t)
            for t in titles
        }
        ordered = sorted(
            titles, key=lambda t: (t not in pending, names[t].casefold(), t)
        )
        if list(self.rows) != ordered:
            selected = self.selected()
            self.view.clear()
            self.rows = {}
            for title in ordered:
                row = QTreeWidgetItem(self.view)
                row.setData(0, Qt.ItemDataRole.UserRole, title)
                self.rows[title] = row
                self.update_icon(title)
            if ordered:
                self.view.setCurrentItem(self.rows.get(selected, self.rows[ordered[0]]))
        self.states = {}
        for title, row in self.rows.items():
            keys = pending.get(title, [])
            local = art.prepared.get(
                title,
                tr("В кэше")
                if title in self.cached
                else tr("В очереди")
                if title in art.titles or keys
                else tr("Нет данных"),
            )
            ts, last = art.results.get(
                title,
                (
                    0,
                    tr("Нужна сверка")
                    if title in self.previous
                    else tr("Не проверено"),
                ),
            )
            if last == tr("Другой формат · пропущено"):
                last = tr("Формат обложки неизвестен")
            info = describe_cover(art, title, keys, last)
            if art.console_titles is not None and not keys and last in HELP:
                info = (last, MINT if last in COMPLETE else AMBER, HELP[last], False)
            if info[0] == tr("Нет отправки") and self.xex_source(title):
                info = (
                    tr("Нет отправки"),
                    AMBER,
                    HELP.get(last, "") + tr(" Обложку XEX можно отправить вручную."),
                    False,
                )
            self.states[title] = info
            status, color, why, _ = info
            fields = [
                names[title],
                local,
                status,
                last,
                stamp(ts, "%d.%m %H:%M") if ts else "—",
            ]
            for i, text in enumerate(fields):
                row.setText(i, text)
                row.setToolTip(i, text)
            row.setToolTip(0, f"{names[title]} · {title}")
            row.setToolTip(
                2,
                why
                + (
                    "\n" + "\n".join(f"{k} · {art.describe(k)}" for k in keys)
                    if keys
                    else ""
                ),
            )
            row.setForeground(
                1,
                QColor(
                    MINT
                    if local == tr("Готова")
                    else RED
                    if local in LOCAL_ISSUES
                    else MUTED
                ),
            )
            row.setForeground(2, QColor(color))
            row.setForeground(
                3,
                QColor(
                    MINT
                    if last in COMPLETE
                    else AMBER
                    if ts or title in self.previous
                    else MUTED
                ),
            )
            row.setForeground(4, QColor(MUTED))
        active = sum(x[1] == BLUE for x in self.states.values())
        errors = sum(x[1] == RED for x in self.states.values())
        self.summary.setText(
            tr(
                "В работе  {0}     В очереди на Xbox  {1}     Ошибки  {2}",
                active,
                len(art.pending) - int(bool(art.job and art.job.key in art.pending)),
                errors,
            )
        )
        self.ftp.setEnabled(not art.check and not (art.job and art.job.settings))
        self.verify.setText(
            tr("Остановить сверку") if art.check else tr("Сверить с Xbox")
        )
        self.verify.setEnabled(bool(art.check or not art.job))
        self.repair.setEnabled(not art.check and not art.job)
        self.message.setText("  ".join(filter(None, [art.check_message, art.warning])))
        self.message.setVisible(bool(self.message.text()))
        self.details()
