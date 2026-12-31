"""Configure the UDP source filter and local port without contacting the console."""

from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QSpinBox,
)

from appearance import label
from console_config import save_udp, saved_ip, saved_port
from i18n import tr


class UdpSetup(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Xbox 360 Monitor · Подключение по UDP"))
        self.setMinimumWidth(440)
        layout = QFormLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(14)
        layout.addRow(label(tr("Подключение по UDP"), "title"))
        layout.addRow(
            label(
                tr(
                    "Укажи адрес Xbox из меню BACK в Aurora.\nМонитор будет принимать пакеты только от этой консоли."
                )
            )
        )
        self.ip = QLineEdit(saved_ip() or "")
        self.ip.setPlaceholderText(tr("IPv4 консоли"))
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(saved_port())
        layout.addRow(tr("Адрес Xbox"), self.ip)
        layout.addRow(tr("UDP-порт на ПК"), self.port)
        self.error = label(
            tr("Настройки сохраняются только на этом компьютере."), "small"
        )
        self.error.setWordWrap(True)
        layout.addRow(self.error)
        buttons = QHBoxLayout()
        cancel = QPushButton(tr("Отмена"))
        cancel.clicked.connect(self.reject)
        self.submit = QPushButton(tr("Сохранить") if parent else tr("Начать приём"))
        self.submit.setObjectName("primary")
        self.submit.setDefault(True)
        self.submit.clicked.connect(self.save)
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(self.submit)
        layout.addRow(buttons)
        self.ip.setFocus()

    def save(self):
        try:
            self.settings = save_udp(self.ip.text(), self.port.value())
        except ValueError:
            self.error.setText(tr("Введи локальный адрес Xbox в формате IPv4."))
        except OSError:
            self.error.setText(tr("Не удалось записать настройки в папку приложения."))
        else:
            self.accept()
