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


class UdpSetup(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Xbox 360 Monitor · Подключение по UDP")
        self.setMinimumWidth(440)
        layout = QFormLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(14)
        layout.addRow(label("Подключение по UDP", "title"))
        layout.addRow(
            label(
                "Укажи адрес Xbox из меню BACK в Aurora.\nМонитор будет принимать пакеты только от этой консоли."
            )
        )
        self.ip = QLineEdit(saved_ip() or "")
        self.ip.setPlaceholderText("IPv4 консоли")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(saved_port())
        layout.addRow("Адрес Xbox", self.ip)
        layout.addRow("UDP-порт на ПК", self.port)
        self.error = label("Настройки сохраняются только на этом компьютере.", "small")
        self.error.setWordWrap(True)
        layout.addRow(self.error)
        buttons = QHBoxLayout()
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        self.submit = QPushButton("Сохранить" if parent else "Начать приём")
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
            self.error.setText("Введи локальный адрес Xbox в формате IPv4.")
        except OSError:
            self.error.setText("Не удалось записать настройки в папку приложения.")
        else:
            self.accept()
