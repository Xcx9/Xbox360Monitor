"""Small dependency-free Qt plot. Times are local, gaps remain visible."""

import math
from bisect import bisect_left
from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from diagnostics import GAP
from i18n import tr
from XboxTemp import SENSORS

COLORS = ("#70edb0", "#69c6ff", "#b69aff", "#ffb673")
CENTER = Qt.AlignmentFlag.AlignCenter


def stamp(ts, fmt="%H:%M:%S"):
    return datetime.fromtimestamp(ts).strftime(fmt)


class Chart(QWidget):
    zoom = Signal(int, float)
    pan = Signal(float)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(158)
        self.setMouseTracking(True)
        self.hover = None
        self.drag = None
        self.visible_lines = [True] * 4
        self.fan_mode = False
        self.limit = None
        self.set_data([], [], 0, 60)

    def set_data(self, rows, marks, start, end):
        self.rows, self.marks = rows, marks
        self.start, self.end = start, end
        self.update()

    def wheelEvent(self, event):
        dy = event.angleDelta().y()
        if dy:
            anchor = (event.position().x() - 48) / max(1, self.width() - 83)
            self.zoom.emit(-1 if dy > 0 else 1, min(1, max(0, anchor)))
            event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag = (event.position().x(), self.end)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseReleaseEvent(self, event):
        self.drag = None
        self.unsetCursor()

    def mouseMoveEvent(self, event):
        if self.drag:
            dx = self.drag[0] - event.position().x()
            self.pan.emit(
                self.drag[1] + dx * (self.end - self.start) / max(1, self.width() - 83)
            )
            return
        self.hover = event.position()
        self.update()

    def leaveEvent(self, event):
        self.hover = None
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            self.draw(p)
        finally:
            p.end()

    def draw(self, p):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(48, 22, -35, -30)
        span = self.end - self.start
        if self.fan_mode:
            indices, bottom, step, unit = [5], 0, 20, "%"
        else:
            unit = "°"
            indices = [i for i, enabled in enumerate(self.visible_lines, 1) if enabled]
            low = min((row[i] for row in self.rows for i in indices), default=30)
            high = max((row[i] for row in self.rows for i in indices), default=80)
            step = max(5, math.ceil((high - low + 6) / 25) * 5)
            bottom = max(0, math.floor((low - 3) / 5) * 5)
            if high > bottom + step * 5:
                step += 5

        def x(t):
            return r.left() + (t - self.start) / span * r.width()

        def y(v):
            return r.bottom() - (v - bottom) / (step * 5) * r.height()

        for i in range(6):
            value = bottom + i * step
            h = y(value)
            p.setPen(QColor("#2b3441"))
            p.drawLine(QPointF(r.left(), h), QPointF(r.right(), h))
            p.setPen(QColor("#a1afbc"))
            p.drawText(QRectF(0, h - 10, 46, 20), CENTER, f"{value}{unit}")
            t = self.start + span * i / 5
            p.drawText(QRectF(x(t) - 35, r.bottom() + 8, 70, 20), CENTER, stamp(t))

        if not self.fan_mode and self.limit and r.top() <= y(self.limit) <= r.bottom():
            p.setPen(QPen(QColor("#e79f64"), 1.2, Qt.PenStyle.DashLine))
            p.drawLine(
                QPointF(r.left(), y(self.limit)), QPointF(r.right(), y(self.limit))
            )
            p.drawText(
                QPointF(r.left() + 6, y(self.limit) - 4), tr("Порог {0}°", self.limit)
            )
        last_label = -100
        for t in self.marks:
            p.setPen(QPen(QColor("#ff8585"), 1.5, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x(t), r.top()), QPointF(x(t), r.bottom()))
            pos = min(x(t) + 5, r.right() - 65)
            if pos - last_label > 70:
                p.drawText(QPointF(pos, r.top() + 14), tr("Событие"))
                last_label = pos

        if not self.rows or (
            self.fan_mode and all(row[5] is None for row in self.rows)
        ):
            p.setPen(QColor("#a1afbc"))
            p.drawText(r, CENTER, tr("Нет измерений за этот период"))
            return

        for idx in indices:
            color = COLORS[0] if self.fan_mode else COLORS[idx - 1]
            p.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            prev = None
            dots = []
            for row in self.rows:
                if row[idx] is None:
                    prev = None
                    continue
                pos = QPointF(x(row[0]), y(row[idx]))
                if prev is None or row[0] - prev > GAP:
                    path.moveTo(pos)
                    dots.append(pos)
                else:
                    path.lineTo(pos)
                prev = row[0]
            p.setPen(QPen(QColor(color), 2.2))
            p.drawPath(path)
            p.setBrush(QColor(color))
            for point in dots:
                p.drawEllipse(point, 1.6, 1.6)
            p.drawEllipse(pos, 2.4, 2.4)

        if self.hover is None or not r.contains(self.hover):
            return
        t = self.start + (self.hover.x() - r.left()) * span / r.width()
        i = bisect_left(self.rows, (t,))
        row = min(self.rows[max(0, i - 1) : i + 1], key=lambda item: abs(item[0] - t))
        px = x(row[0])
        if abs(px - self.hover.x()) > 22:
            return
        p.setPen(QColor("#74828d"))
        p.drawLine(QPointF(px, r.top()), QPointF(px, r.bottom()))
        left = px + 10 if px + 174 < r.right() else px - 174
        rect = QRectF(left, r.top() + 2, 164, 151)
        if rect.bottom() > self.height():
            rect.moveBottom(self.height() - 1)
        p.setBrush(QColor("#10161e"))
        p.drawRoundedRect(rect, 8, 8)
        p.setPen(QColor("#ffffff"))
        p.drawText(
            rect.adjusted(0, 6, 0, -123), CENTER, stamp(row[0], "%d.%m  %H:%M:%S")
        )
        for j, (name, value, color) in enumerate(zip(SENSORS, row[1:], COLORS)):
            p.setPen(QColor(color))
            p.drawText(QPointF(left + 14, rect.top() + 47 + 22 * j), name)
            p.drawText(QPointF(left + 84, rect.top() + 47 + 22 * j), f"{value:.2f} °C")
        p.setPen(QColor("#ffffff"))
        target = f"{row[5]} %" if len(row) > 5 and row[5] is not None else "—"
        p.drawText(QPointF(left + 14, rect.top() + 135), tr("Цель SMC   {0}", target))
