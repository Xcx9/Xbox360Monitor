"""Session and alert lists. Clicking a row opens the recorded time range."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from appearance import DataTable, icon
from chart import stamp
from diagnostics import DEFAULT_JUMP, DEFAULT_LIMIT
from i18n import tr


def duration(seconds):
    hours, seconds = divmod(int(seconds), 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def tree(headers, widths):
    view = DataTable()
    view.setRootIsDecorated(False)
    view.setHeaderLabels(headers)
    view.setAlternatingRowColors(True)
    for i, width in enumerate(widths):
        view.setColumnWidth(i, width)
    view.header().setSectionResizeMode(len(headers) - 1, QHeaderView.ResizeMode.Stretch)
    return view


def add(view, fields, ts):
    row = QTreeWidgetItem(fields)
    row.setData(0, Qt.ItemDataRole.UserRole, ts)
    row.setToolTip(len(fields) - 1, fields[-1])
    view.addTopLevelItem(row)


class Review(QWidget):
    jump_to = Signal(float)
    changed = Signal(int, int)

    def __init__(self, alerts):
        super().__init__()
        self.alerts = alerts
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(12)
        top = QHBoxLayout()
        if alerts:
            self.limit = QSpinBox()
            self.jump = QSpinBox()
            for spin, name, minimum, maximum, default in [
                (self.limit, tr("Порог"), 30, 110, DEFAULT_LIMIT),
                (self.jump, tr("Скачок за ≤ 7,5 с"), 2, 60, DEFAULT_JUMP),
            ]:
                spin.setRange(minimum, maximum)
                spin.setValue(default)
                spin.setSuffix(" °C")
                top.addWidget(QLabel(name))
                top.addWidget(spin)
                top.addSpacing(8)
            self.apply = QPushButton(tr("Применить"))
            self.apply.clicked.connect(
                lambda: self.changed.emit(self.limit.value(), self.jump.value())
            )
            top.addWidget(self.apply)
            self.view = tree(
                [tr("Дата и время"), tr("Тип"), tr("Наблюдение")], [178, 148]
            )
            note = tr(
                "Пороги действуют только в приложении. Предупреждение не подтверждает перегрев."
            )
        else:
            top.addWidget(QLabel(tr("Пиковые температуры за сеанс, °C")))
            self.view = tree(
                [
                    tr("Начало"),
                    tr("Длительность"),
                    "CPU",
                    "GPU",
                    "EDRAM",
                    "MOBO",
                    tr("Приложения"),
                ],
                [160, 132, 65, 65, 81, 75],
            )
            note = tr(
                "Новый сеанс начинается после запуска монитора или паузы дольше 15 с. Двойной щелчок откроет начало сеанса."
            )
        if alerts:
            self.view.empty_state(
                "diagnostics",
                tr("Событий пока нет"),
                tr("Здесь появятся предупреждения датчиков и отмеченные вручную сбои."),
            )
        else:
            self.view.empty_state(
                "sessions",
                tr("Сеансов пока нет"),
                tr("Первый сеанс начнётся, когда консоль пришлёт температуру."),
            )
        top.addStretch()
        self.open = QPushButton(tr("На график"))
        self.open.setIcon(icon("diagnostics"))
        self.open.clicked.connect(self.open_row)
        top.addWidget(self.open)
        self.view.itemActivated.connect(self.open_row)
        self.view.itemSelectionChanged.connect(
            lambda: self.open.setEnabled(bool(self.view.selectedItems()))
        )
        self.open.setEnabled(False)
        layout.addLayout(top)
        layout.addWidget(self.view, 1)
        hint = QLabel(note)
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

    def open_row(self):
        item = self.view.currentItem()
        if item:
            self.jump_to.emit(item.data(0, Qt.ItemDataRole.UserRole))

    def load(self, entries):
        selected = self.view.currentItem()
        ts = selected.data(0, Qt.ItemDataRole.UserRole) if selected else None
        offset = self.view.verticalScrollBar().value()
        self.view.clear()
        for i, row in enumerate(entries):
            fields = [stamp(row[0], "%d.%m.%y  %H:%M:%S")]
            if self.alerts:
                fields.extend(
                    [
                        tr("Автоматически") if row[1] else tr("Вручную"),
                        row[1] or tr("Отмечен сбой"),
                    ]
                )
            else:
                start, end, _count, *values, titles = row
                fields.extend(
                    [
                        duration(end - start),
                        *(f"{v:.1f}" for v in values),
                        titles or "—",
                    ]
                )
            add(self.view, fields, row[0])
            if row[0] == ts:
                self.view.setCurrentItem(self.view.topLevelItem(i))
        self.view.verticalScrollBar().setValue(offset)
