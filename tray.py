"""Linux status icon. Hiding the monitor is opt-in and requires a working tray."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from i18n import tr
from XboxTemp import SENSORS


class Tray(QSystemTrayIcon):
    def __init__(self, window):
        super().__init__(window.windowIcon(), window)
        self.window = window
        self.menu = QMenu(window)
        self.menu.addAction(tr("Открыть монитор"), self.restore)
        self.menu.addAction(tr("Отметить сбой"), window.mark)
        self.menu.addSeparator()
        self.menu.addAction(tr("Выйти"), self.quit_monitor)
        self.setContextMenu(self.menu)
        self.activated.connect(self.activate)
        self.messageClicked.connect(self.restore)
        self.show()

    def activate(self, reason):
        if reason in (self.ActivationReason.Trigger, self.ActivationReason.DoubleClick):
            self.restore()

    def restore(self):
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def quit_monitor(self):
        if self.window.files.worker:
            self.restore()
        self.window.close()

    def display(self, values, title, warning):
        if not values:
            self.setIcon(self.window.windowIcon())
            self.setToolTip(tr("Xbox 360 • Нет данных"))
            return
        pix = QPixmap(64, 64)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ff958c" if warning else "#90e885"))
        p.drawRoundedRect(pix.rect(), 12, 12)
        p.setPen(QColor("#101b16"))
        f = p.font()
        f.setBold(True)
        f.setPixelSize(41 if values[0] < 99.5 else 28)
        p.setFont(f)
        p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, f"{values[0]:.0f}")
        p.end()
        self.setIcon(QIcon(pix))
        self.setToolTip(
            "Xbox 360 • "
            + title
            + "\n"
            + "   ".join(f"{n} {v:.1f} °C" for n, v in zip(SENSORS, values))
        )
