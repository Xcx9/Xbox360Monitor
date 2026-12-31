"""Align two observations on their first packet. A user confirms cold starts."""

import math
from html import escape

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from chart import COLORS, stamp
from diagnostics import GAP
from i18n import tr
from XboxTemp import FAN_HINT, SENSORS


class Overlay(QWidget):
    def __init__(self):
        super().__init__()
        self.lines = [[], []]
        self.fan_mode = False
        self.setMinimumHeight(145)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(50, 14, -30, -30)
        values = [v for line in self.lines for _, v in line if v is not None]
        if not values:
            p.setPen(QColor("#9dabb9"))
            p.drawText(
                r,
                Qt.AlignmentFlag.AlignCenter,
                tr("Нет данных для выбранного показателя"),
            )
            p.end()
            return
        bottom = max(0, math.floor((min(values) - 2) / 5) * 5)
        step = max(1, math.ceil((max(values) + 2 - bottom) / 4))
        if self.fan_mode:
            bottom, step = 0, 25
        for i in range(5):
            y = r.bottom() - r.height() * i / 4
            p.setPen(QColor("#2b363f"))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(QColor("#a1afbc"))
            p.drawText(
                QRectF(0, y - 10, 46, 20),
                Qt.AlignmentFlag.AlignCenter,
                f"{bottom + i * step}{'%' if self.fan_mode else '°'}",
            )
        for i in range(6):
            x = r.left() + r.width() * i / 5
            p.drawText(
                QRectF(x - 25, r.bottom() + 6, 50, 22),
                Qt.AlignmentFlag.AlignCenter,
                f"{i}:00",
            )
        for i, line in enumerate(self.lines):
            color = QColor(COLORS[i])
            p.setPen(
                QPen(color, 2.4, Qt.PenStyle.DashLine if i else Qt.PenStyle.SolidLine)
            )
            last = None
            for t, value in line:
                if value is None:
                    last = None
                    continue
                point = QPointF(
                    r.left() + t * r.width() / 300,
                    r.bottom() - r.height() * (value - bottom) / (4 * step),
                )
                if last and t - last[0] <= GAP:
                    p.drawLine(last[1], point)
                p.setBrush(color)
                p.drawEllipse(point, 2, 2)
                last = (t, point)
        p.end()


class Starts(QWidget):
    def __init__(self):
        super().__init__()
        self.history = None
        self.selectors = []
        self.flags = []
        self.stats = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        bar = QHBoxLayout()
        self.sensor = QComboBox()
        self.sensor.addItems(SENSORS)
        self.sensor.addItem(tr("Цель SMC, %"))
        self.sensor.currentIndexChanged.connect(self.plot)
        bar.addWidget(self.sensor)
        for i in range(2):
            marker = QLabel("●  " + ("A" if i == 0 else "B"))
            marker.setStyleSheet(f"font-weight:600;color:{COLORS[i]}")
            bar.addWidget(marker)
            selector = QComboBox()
            selector.setStyleSheet("font-size:12px;padding-left:6px;")
            selector.currentIndexChanged.connect(self.plot)
            self.selectors.append(selector)
            bar.addWidget(selector, 1)
            flag = QCheckBox(tr("Холодный"))
            flag.clicked.connect(lambda checked, i=i: self.confirm(i, checked))
            self.flags.append(flag)
            bar.addWidget(flag)
            stats = QLabel()
            stats.setWordWrap(True)
            stats.setStyleSheet(f"color:{COLORS[i]};font-size:13px")
            self.stats.append(stats)
        layout.addLayout(bar)
        self.chart = Overlay()
        layout.addWidget(self.chart, 1)
        for stats in self.stats:
            layout.addWidget(stats)
        self.note = QLabel(
            tr(
                "Первые 5 минут с первого пакета. Отметь холодный запуск вручную, если знаешь, что консоль успела остыть."
            )
        )
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

    def load(self, history, ip):
        self.history = history
        self.ip = ip
        self.cold = history.cold_starts(ip)
        starts = [row[0] for row in history.sessions(ip)]
        for i, selector in enumerate(self.selectors):
            selected = selector.currentData()
            with QSignalBlocker(selector):
                selector.clear()
                for ts in starts:
                    selector.addItem(
                        ("❄ " if ts in self.cold else "")
                        + stamp(ts, "%d.%m.%y  %H:%M:%S"),
                        ts,
                    )
                selector.setCurrentIndex(
                    starts.index(selected)
                    if selected in starts
                    else (i if len(starts) > i else -1)
                )
        self.plot()

    def confirm(self, i, checked):
        import sqlite3

        try:
            self.history.set_cold(self.ip, self.selectors[i].currentData(), checked)
            self.load(self.history, self.ip)
        except sqlite3.Error:
            self.flags[i].setChecked(not checked)
            self.note.setText(tr("Ошибка SQLite. Не удалось сохранить отметку."))

    def plot(self):
        if not self.history:
            return
        idx = self.sensor.currentIndex()
        fan = idx == len(SENSORS)
        self.chart.fan_mode = fan
        self.sensor.setToolTip(FAN_HINT if fan else "")
        for i, selector in enumerate(self.selectors):
            start = selector.currentData()
            self.flags[i].setEnabled(start is not None)
            self.flags[i].setChecked(start in self.cold)
            selector.setToolTip("")
            if start is not None:
                details = self.history.startup_details(self.ip, start)
                selector.setToolTip(
                    tr(
                        "{0}<br>Включение · {1}<br>Модуль · {2}<br>Media ID · {3}",
                        stamp(start, "%d.%m.%Y %H:%M:%S"),
                        details.power_label,
                        escape(details.module) or "—",
                        details.media_id or "—",
                    )
                )
            rows = (
                self.history.first_minutes(self.ip, start) if start is not None else []
            )
            line = [(row[0] - start, row[idx + 1]) for row in rows]
            self.chart.lines[i] = line
            line = [(t, v) for t, v in line if v is not None]
            text = "A" if not i else "B"
            if line:
                peak = max(v for _, v in line)
                change = line[-1][1] - line[0][1]
                unit = "%" if fan else "°C"
                delta_unit = tr("п. п.") if fan else "°C"
                text += tr(
                    "    Первое  {0} {1}   •   Пик  {2} {3}   •   Изменение  {4} {5}   •   До {6} с",
                    f"{line[0][1]:.1f}",
                    unit,
                    f"{peak:.1f}",
                    unit,
                    f"{change:+.1f}",
                    delta_unit,
                    f"{line[-1][0]:.0f}",
                )
                if details.power_code is not None:
                    text += "   •   " + details.power_label
            else:
                text += (
                    tr("    Для сравнения нужен второй сеанс")
                    if i and start is None
                    else tr("    Нет данных")
                )
            self.stats[i].setText(text)
        self.chart.update()
