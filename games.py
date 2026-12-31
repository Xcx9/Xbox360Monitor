"""Game runs from consecutive packets and UI for aggregate and daily activity."""

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QToolTip,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chart import stamp
from diagnostics import GAP
from i18n import tr
from review import duration, tree
from XboxTemp import SENSORS


@dataclass
class Run:
    key: str
    name: str
    start: float
    end: float
    count: int
    sums: list
    peaks: list


class GameLog:
    """Read each appended sample once. One log belongs to one open console."""

    def __init__(self):
        self.runs = []
        self.previous = None
        self.last_id = 0

    def read(self, db, ip):
        rows = db.execute(
            """
            SELECT rowid,ts,started,title_id,title,cpu,gpu,edram,mobo FROM samples
            WHERE ip=? AND rowid>? ORDER BY rowid""",
            (ip, self.last_id),
        )
        for row_id, ts, started, key, name, *values in rows:
            self.last_id = row_id
            if (
                (not key and not name)
                or name in ("Aurora", "Xbox 360 Dashboard")
                or key == "FFFE07D1"
            ):
                self.previous = None
                continue
            identity = (started, key or name)
            if self.previous != identity or not 0 <= ts - self.runs[-1].end <= GAP:
                self.runs.append(Run(key, name or key, ts, ts, 0, [0] * 4, [0] * 4))
            self.previous = identity
            run = self.runs[-1]
            run.end = ts
            run.count += 1
            for i, v in enumerate(values):
                run.sums[i] += v
                run.peaks[i] = max(run.peaks[i], v)
        return self.runs


def summary(runs):
    games = {}
    days = Counter()
    for run in runs:
        group = games.setdefault(run.key or run.name, [])
        group.append(run)
        current = run.start
        while current < run.end:
            day = datetime.fromtimestamp(current).date()
            midnight = datetime.combine(day + timedelta(days=1), time.min).timestamp()
            until = min(midnight, run.end)
            days[day] += until - current
            current = until
    return sorted(games.values(), key=playtime, reverse=True), days


def playtime(group):
    return sum(run.end - run.start for run in group)


class Activity(QWidget):
    """53 calendar weeks ending with the current week."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(124)
        self.setMouseTracking(True)
        self.days = Counter()
        self.cells = []

    def paintEvent(self, event):
        self.cells = []
        p = QPainter(self)
        today = date.today()
        start = today - timedelta(days=364 + today.weekday())
        months = [
            tr("янв"),
            tr("фев"),
            tr("мар"),
            tr("апр"),
            tr("май"),
            tr("июн"),
            tr("июл"),
            tr("авг"),
            tr("сен"),
            tr("окт"),
            tr("ноя"),
            tr("дек"),
        ]
        width = (self.width() - 36) / 53
        p.setPen(QColor("#9dabb9"))
        for day, label in [(0, tr("Пн")), (2, tr("Ср")), (4, tr("Пт")), (6, tr("Вс"))]:
            p.drawText(0, 30 + day * 14, label)
        for i in range((today - start).days + 1):
            day = start + timedelta(days=i)
            x = 34 + width * (i // 7)
            if day.day <= 7 and not day.weekday() and x < self.width() - 36:
                p.drawText(int(x), 14, months[day.month - 1])
            rect = QRectF(x, 20 + day.weekday() * 14, width - 3, 11)
            seconds = self.days[day]
            color = ("#24303c", "#31593e", "#3d8851", "#69be71", "#9df590")[
                sum(seconds > n for n in (0, 900, 3600, 7200))
            ]
            p.fillRect(rect, QColor(color))
            self.cells.append((rect, day))
        p.end()

    def mouseMoveEvent(self, event):
        for rect, day in self.cells:
            if rect.contains(event.position()):
                QToolTip.showText(
                    event.globalPosition().toPoint(),
                    day.strftime("%d.%m.%Y") + "   •   " + duration(self.days[day]),
                    self,
                )
                return
        QToolTip.hideText()


class Games(QWidget):
    jump_to = Signal(float)

    def __init__(self, covers):
        super().__init__()
        self.covers = covers
        self.log = GameLog()
        self.groups = []
        self.runs = []
        self.days = {}
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 10, 0, 0)
        bar = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems([tr("Рейтинг игр"), tr("Последние запуски"), tr("По дням")])
        self.mode.currentIndexChanged.connect(self.render)
        bar.addWidget(self.mode)
        self.total = QLabel()
        bar.addWidget(self.total)
        bar.addStretch()
        self.online = QCheckBox(tr("Обложки из сети"))
        self.online.setToolTip(
            tr(
                "Загрузка из x360db и XboxUnity по Title ID. Данные FTP и история не передаются."
            )
        )
        self.online.setChecked(covers.online)
        self.online.toggled.connect(self.toggle)
        bar.addWidget(self.online)
        box.addLayout(bar)
        self.table = tree(
            [tr("Игра"), tr("Время"), tr("Сеансов"), "CPU", "GPU", "EDRAM", "MOBO"],
            [220, 101, 94, 105, 105, 105],
        )
        self.table.empty_state(
            "games",
            tr("Нет игровой активности"),
            tr("Запусти игру на консоли, чтобы начать сбор статистики."),
        )
        self.table.itemActivated.connect(self.open_row)
        self.table.setIconSize(QSize(32, 44))
        self.activity = Activity()
        self.activity.hide()
        box.addWidget(self.activity)
        box.addWidget(self.table, 1)
        self.note = QLabel()
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        box.addWidget(self.note)
        covers.ready.connect(self.update_icons)

    def toggle(self, checked):
        try:
            self.covers.allow_downloads(checked)
        except OSError:
            self.note.setText(tr("Не удалось сохранить настройку загрузки обложек."))
        self.update_icons()

    def load(self, runs):
        self.runs = runs
        self.groups, self.days = summary(runs)
        self.total.setText(
            tr(
                "Игр  {0}   •   Запусков  {1}   •   Время  {2}",
                len(self.groups),
                len(runs),
                duration(playtime(runs)),
            )
        )
        self.render()

    def render(self):
        view = self.table
        pos = view.verticalScrollBar().value()
        view.clear()
        mode = self.mode.currentIndex()
        self.activity.days = self.days
        self.activity.setVisible(mode == 2)
        self.activity.update()
        if mode == 2:
            view.setColumnCount(2)
            view.setHeaderLabels([tr("Дата"), tr("Время в играх")])
            for day, secs in sorted(self.days.items(), reverse=True):
                item = QTreeWidgetItem([day.strftime("%d.%m.%Y"), duration(secs)])
                item.setBackground(1, QColor(35, min(130, 56 + int(secs / 120)), 76))
                view.addTopLevelItem(item)
            self.note.setText(
                tr(
                    "Игровое время по местным дням. Чем насыщеннее цвет, тем дольше играли."
                )
            )
            return
        view.setColumnCount(7)
        view.header().setStretchLastSection(True)
        view.setHeaderLabels(
            [
                tr("Игра"),
                tr("Время"),
                tr("Начало") if mode else tr("Запусков"),
                *SENSORS,
            ]
        )
        for i, width in enumerate([177, 90, 130 if mode else 90, 95, 95, 95]):
            view.setColumnWidth(i, width)
        groups = ([r] for r in reversed(self.runs[-200:])) if mode else self.groups
        for group in groups:
            last = group[-1]
            n = sum(r.count for r in group)
            stats = [
                f"{sum(r.sums[i] for r in group) / n:.1f} / {max(r.peaks[i] for r in group):.1f}"
                for i in range(4)
            ]
            item = QTreeWidgetItem(
                [
                    last.name,
                    duration(playtime(group)),
                    stamp(last.start, "%d.%m %H:%M:%S") if mode else str(len(group)),
                    *stats,
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, (last.key, last.start))
            item.setToolTip(
                0,
                f"{last.name}   {last.key}  •  {stamp(last.start, '%d.%m.%y %H:%M:%S')}",
            )
            view.addTopLevelItem(item)
        self.note.setText(
            tr(
                "Датчики — среднее / пик, °C. Двойной щелчок откроет график запуска. Учитывается только время между пакетами одной игры."
            )
            if self.runs
            else tr("Пока нет измерений во время игры.")
        )
        self.update_icons()
        view.verticalScrollBar().setValue(pos)

    def update_icons(self):
        if self.mode.currentIndex() == 2:
            return
        for i in range(self.table.topLevelItemCount()):
            row = self.table.topLevelItem(i)
            key, _ = row.data(0, Qt.ItemDataRole.UserRole)
            pix = self.covers.get(key, fetch=i < 8)
            if pix:
                row.setIcon(0, QIcon(pix))

    def open_row(self, item):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data:
            self.jump_to.emit(data[1])
