"""Presentation components shared by the Xbox 360 Monitor pages."""

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from console_config import profile
from diagnostics import GAP

ASSETS = Path(__file__).resolve().with_name("ui")
STYLE = (
    (ASSETS / "style.qss")
    .read_text(encoding="utf-8")
    .replace("@dir", ASSETS.as_posix())
)
MINT = "#70edb0"
PATHS = {
    "store": "M3 10 L5 4 H19 L21 10 M3 10 Q5 15 9 10 Q12 15 15 10 Q19 15 21 10 M5 13 V21 H19 V13 M10 21 V16 H14 V21",
    "library": "M3 4H7V20H3Z M10 4H14V20H10Z M16 5L19 4L23 19L20 20Z",
    "monitor": "M3 3h7v8H3z M14 3h7v5h-7z M3 15h7v6H3z M14 12h7v9h-7z",
    "files": "M2 7V5Q2 4 4 4H9L12 7H20Q22 7 22 9V18Q22 20 20 20H4Q2 20 2 18Z M2 10H22",
    "sessions": "M3 5v5h5 M3 10a9 9 0 1 1 1 7 M12 7v5l4 2",
    "diagnostics": "M2 12h5l3-9 4 18 3-9h5",
    "games": "M8 6h8q4 0 5 5l1 6q0 5-6-1H8q-6 6-6 1l1-6Q4 6 8 6Z M6 11h4m-2-2v4 M15 12h.2M18 10h.2",
    "starts": "M3 20V4m0 16h18 M6 15l4-7 4 4 6-8 M8 18l4-3 3 2 5-5",
    "backups": "M3 8h18v13H3z M2 3h20v5H2z M9 12h6",
    "flag": "M5 22V3q4-2 8 0t7 0v11q-3 2-7 0t-8 0",
    "tray": "M12 3v12m-5-5 5 5 5-5 M4 15v5h16v-5",
    "console": "M4 3h16v18H4z M8 7h8 M8 10h8 M11 17h2",
    "database": "M3 6C3 1 21 1 21 6S3 11 3 6 M3 6v12c0 5 18 5 18 0V6M3 12c0 5 18 5 18 0",
    "CPU": "M5 5h14v14H5z M9 9h6v6H9z M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3",
    "GPU": "M2 4h20v13H2z M12 17v4M8 21h8M6 13l4-5 3 4 2-2 3 3",
    "EDRAM": "M2 5h20v12H2z M6 9v4m4-4v4m4-4v4m4-4v4M6 17v3m4-3v3m4-3v3m4-3v3",
    "MOBO": "M3 3h18v18H3zM7 7h6v6H7zM17 7v6M7 17h10",
    "history": "M3 5h18v16H3zM7 3v4m10-4v4M3 10h18M8 14h1m5 0h1m-7 3h1",
    "time": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 6v6l4 2",
}


def icon(key, color="#aab7ca", size=20):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{PATHS[key]}" fill="none" stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    renderer = QSvgRenderer(svg.encode())
    px = QPixmap(2 * size, 2 * size)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    renderer.render(p)
    p.end()
    px.setDevicePixelRatio(2)
    return QIcon(px)


def label(text, style="muted"):
    widget = QLabel(text)
    widget.setObjectName(style)
    return widget


def glyph(key, color="#aab7ca", size=20):
    widget = QLabel()
    widget.setPixmap(icon(key, color, size).pixmap(QSize(size, size)))
    return widget


class Sidebar(QFrame):
    def __init__(self, tabs, logo, ip, port):
        super().__init__()
        self.setObjectName("rail")
        self.compact = None
        self.labels = []
        self.buttons = {}
        self.layout_box = box = QVBoxLayout(self)
        box.setSpacing(3)
        brand = QHBoxLayout()
        brand.setSpacing(10)
        badge = QLabel()
        badge.setPixmap(
            logo.scaledToWidth(40, Qt.TransformationMode.SmoothTransformation)
        )
        brand.addWidget(badge, 0, Qt.AlignmentFlag.AlignCenter)
        text = QVBoxLayout()
        text.setSpacing(0)
        self.brand = label("Xbox 360", "brand")
        self.subtitle = label("Monitor", "muted")
        text.addWidget(self.brand)
        text.addWidget(self.subtitle)
        self.labels.extend([self.brand, self.subtitle])
        brand.addLayout(text, 1)
        self.brand_layout = brand
        box.addLayout(brand)
        box.addSpacing(12)
        self.group = QButtonGroup(self)
        for header, pages in [
            (
                "КОНСОЛЬ",
                [
                    (0, "monitor"),
                    (7, "console"),
                    (8, "library"),
                    (9, "store"),
                    (4, "games"),
                    (2, "sessions"),
                ],
            ),
            ("АНАЛИЗ", [(3, "diagnostics"), (5, "starts")]),
            ("ХРАНИЛИЩЕ", [(1, "files"), (6, "backups")]),
        ]:
            pages = [(i, key) for i, key in pages if tabs.isTabEnabled(i)]
            if not pages:
                continue
            section = label(header, "section")
            self.labels.append(section)
            box.addWidget(section)
            box.addSpacing(2)
            for i, key in pages:
                b = QPushButton()
                b.setObjectName("nav")
                b.setCheckable(True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setIconSize(QSize(19, 19))
                image = icon(key)
                image.addPixmap(
                    icon(key, MINT).pixmap(20, 20), QIcon.Mode.Normal, QIcon.State.On
                )
                b.setIcon(image)
                title = tabs.tabText(i)
                b.setToolTip(title)
                b.setAccessibleName(title)
                self.buttons[i] = b
                self.group.addButton(b, i)
                box.addWidget(b)
            box.addSpacing(6)
        self.group.idClicked.connect(tabs.setCurrentIndex)
        self.buttons[0].setChecked(True)
        tabs.currentChanged.connect(lambda index: self.buttons[index].setChecked(True))
        box.addStretch()
        device = QFrame()
        device.setObjectName("panel")
        details = QVBoxLayout(device)
        details.setContentsMargins(12, 13, 12, 13)
        details.setSpacing(5)
        line = QHBoxLayout()
        line.addWidget(glyph("console", MINT, 17))
        model = profile(ip).get("model", "Xbox 360")
        line.addWidget(label(model, "device"), 1)
        details.addLayout(line)
        details.addWidget(label(f"UDP {port}", "small"))
        details.addWidget(label(ip, "small"))
        box.addWidget(device)
        self.labels.append(device)
        self.mini = glyph("console", MINT)
        self.mini.setToolTip(f"{model}\n{ip}   ·   UDP {port}")
        box.addWidget(self.mini, 0, Qt.AlignmentFlag.AlignHCenter)
        self.set_compact(False)

    def set_compact(self, compact):
        if self.compact == compact:
            return
        self.compact = compact
        self.setFixedWidth(70 if compact else 202)
        pad = 10 if compact else 14
        self.layout_box.setContentsMargins(pad, 20, pad, 16)
        self.brand_layout.setSpacing(0 if compact else 10)
        self.brand_layout.setStretch(0, int(compact))
        self.brand_layout.setStretch(1, int(not compact))
        self.mini.setVisible(compact)
        for item in self.labels:
            item.setVisible(not compact)
        for b in self.buttons.values():
            b.setText("" if compact else "  " + b.accessibleName())
            b.setProperty("compact", compact)
            b.style().unpolish(b)
            b.style().polish(b)


class Banner(QFrame):
    def __init__(self):
        super().__init__()
        self.pad = QSvgRenderer(str(ASSETS / "pad.svg"))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, 14, 14)
        bg = QLinearGradient(0, 0, r.width(), r.height())
        for at, color in [
            (0, "#15332e"),
            (0.35, "#122621"),
            (0.74, "#173e35"),
            (1, "#164437"),
        ]:
            bg.setColorAt(at, QColor(color))
        p.fillPath(path, bg)
        p.setClipPath(path)
        # Receding contour lines behind the controller.
        w = r.width()
        for i in range(24):
            line = QPainterPath(QPointF(w - 465, 120 + i * 4))
            line.cubicTo(
                w - 260, -94 + i * 8, w - 185, 190 - i * 6, w + 12, -78 + i * 6
            )
            p.setPen(QPen(QColor(102, 238, 172, 26), 0.8))
            p.drawPath(line)
        p.save()
        p.translate(w - 126, r.center().y() + 7)
        p.rotate(-12)
        p.setOpacity(0.84)
        self.pad.render(p, QRectF(-104, -56, 208, 112))
        p.restore()
        p.setPen(QPen(QColor("#2b5045"), 1))
        p.drawPath(path)
        p.end()


class Trend(QWidget):
    """Two minutes of actual packets. Missing intervals break the curve."""

    def __init__(self, color):
        super().__init__()
        self.color = QColor(color)
        self.points = []
        self.setFixedHeight(34)
        self.setMinimumWidth(36)
        self.setToolTip("Изменения за 2 минуты · индивидуальный масштаб")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.points:
            p.end()
            return
        low = min(v for _, v in self.points)
        high = max(v for _, v in self.points)
        height = max(high - low, 1.5)
        prev = None
        path = QPainterPath()
        area = QPainterPath()
        for ts, v in self.points:
            x = self.width() - 4 - (self.points[-1][0] - ts) / 120 * (self.width() - 8)
            y = 15 - (v - (low + high) * 0.5) * 22 / height
            if prev is None or ts - prev > GAP:
                if prev is not None:
                    area.lineTo(area.currentPosition().x(), 34)
                    area.closeSubpath()
                path.moveTo(x, y)
                area.moveTo(x, 34)
            else:
                path.lineTo(x, y)
            area.lineTo(x, y)
            prev = ts
        area.lineTo(x, 34)
        area.closeSubpath()
        gradient = QLinearGradient(0, 0, 0, 34)
        shade = QColor(self.color)
        shade.setAlpha(85)
        gradient.setColorAt(0, shade)
        shade.setAlpha(0)
        gradient.setColorAt(1, shade)
        p.fillPath(area, gradient)
        p.setPen(QPen(self.color, 1.7))
        p.drawPath(path)
        p.setBrush(self.color)
        p.drawEllipse(QPointF(x, y), 1.6, 1.6)
        p.end()


class DataTable(QTreeWidget):
    """Show an empty state without inserting selectable placeholder rows."""

    def __init__(self):
        super().__init__()
        self.empty = None

    def empty_state(self, symbol, heading, hint):
        self.empty = icon(symbol, MINT, 30), heading, hint
        self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.topLevelItemCount() or not self.empty:
            return
        image, heading, hint = self.empty
        viewport = self.viewport()
        painter = QPainter(viewport)
        width, height = viewport.width(), viewport.height()
        y = height // 2
        if height > 115:
            image.paint(painter, width // 2 - 15, y - 50, 30, 30)
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#cdd9e7"))
        painter.drawText(0, y - 10, width, 22, Qt.AlignmentFlag.AlignCenter, heading)
        if height >= 75:
            font.setBold(False)
            font.setPixelSize(13)
            painter.setFont(font)
            painter.setPen(QColor("#9caabe"))
            painter.drawText(0, y + 14, width, 21, Qt.AlignmentFlag.AlignCenter, hint)
        painter.end()
