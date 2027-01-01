"""Keyboard navigation and context shortcuts shared by the main window."""

from functools import partial

from PySide6.QtCore import QEvent, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from appearance import MINT, icon, label
from i18n import tr
from monitor_updates import REPO, VERSION


class Navigator(QDialog):
    """Only navigate or open another window. Never dispatch a console command here."""

    def __init__(self, window):
        super().__init__(window)
        self.setWindowTitle(tr("Быстрый переход"))
        self.setObjectName("navigator")
        self.resize(540, 466)
        box = QVBoxLayout(self)
        box.setContentsMargins(18, 18, 18, 14)
        box.setSpacing(12)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Найти раздел или действие…"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(
            icon("search", MINT), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search.setAccessibleName(tr("Поиск по разделам и действиям"))
        self.search.installEventFilter(self)
        box.addWidget(self.search)
        self.entries = QListWidget()
        self.entries.setSpacing(1)
        self.entries.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.entries.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        box.addWidget(self.entries, 1)
        self.hint = label(
            tr("↑ ↓   Выбор       Enter   Открыть       Esc   Закрыть"), "small"
        )
        box.addWidget(self.hint)
        self.actions = []
        for b in window.rail.buttons.values():
            tags = b.toolTip()
            if b is window.rail.buttons.get(window.tabs.indexOf(window.plugins)):
                tags += " plugins плагины dashlaunch aurora"
            self.add(b.accessibleName(), tags, b.icon(), b.click)
        self.add(
            tr("Настроить UDP"),
            tr("адрес консоли сеть порт"),
            icon("settings"),
            window.configure_udp,
        )
        self.add(
            "English / Русский",
            "language язык",
            icon("settings"),
            window.switch_language,
        )
        if not window.udp_only:
            self.add(
                tr("Xbox 360 Monitor · Последняя версия на GitHub"),
                "xbox360monitor xbox360 иксбокс монитор приложение приложения последняя версия последней версии "
                "скачать обновление обновить релиз latest version download update release "
                f"v{VERSION}",
                icon("tray"),
                lambda: QDesktopServices.openUrl(
                    QUrl(f"https://github.com/{REPO}/releases/latest")
                ),
            )
            self.add(
                tr("Пульт Xbox"),
                tr("запуск питание скриншот nova геймпад"),
                icon("games"),
                window.maintenance.remote.show,
            )
            self.add(
                tr("Обложки игр"),
                tr("передача сверка очередь"),
                icon("library"),
                window.cover_button.click,
            )
            self.add(
                tr("Загрузки магазина"),
                tr("torrent скачать"),
                icon("tray"),
                partial(self.open_store, "download"),
            )
            self.add(
                tr("Установка на USB"),
                tr("флешка копировать"),
                icon("files"),
                partial(self.open_store, "to_usb"),
            )
            for key, title, tags in [
                (2, tr("Проблемы с играми"), tr("повреждение ремонт")),
                (3, tr("DLC и TU · дополнения и обновления"), "dlc tu title update"),
                (4, tr("Дубликаты"), tr("повторы")),
                (5, tr("Корзина"), tr("удалить восстановить")),
            ]:
                self.add(title, tags, icon("cleanup"), partial(self.open_filter, key))
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.choose)
        self.entries.itemClicked.connect(self.choose)
        self.entries.itemActivated.connect(self.choose)

    def open_store(self, action):
        w = self.parent()
        w.tabs.setCurrentWidget(w.store)
        getattr(w.store, action).click()

    def open_filter(self, index):
        w = self.parent()
        w.tabs.setCurrentWidget(w.maintenance)
        w.maintenance.search.clear()
        w.maintenance.filter.setCurrentIndex(index)

    def add(self, title, tags, image, callback):
        self.actions.append((title, (title + " " + tags).casefold(), image, callback))

    def filter(self):
        terms = self.search.text().casefold().split()
        self.entries.clear()
        ranked = sorted(
            enumerate(self.actions),
            key=lambda pair: sum(t not in pair[1][0].casefold() for t in terms),
        )
        for i, (title, tags, image, _) in ranked:
            if all(term in tags for term in terms):
                row = QListWidgetItem(image, title)
                row.setData(Qt.ItemDataRole.UserRole, i)
                self.entries.addItem(row)
        if self.entries.count():
            self.entries.setCurrentRow(0)
        else:
            row = QListWidgetItem(tr("Ничего не найдено. Попробуй другое название."))
            row.setFlags(Qt.ItemFlag.NoItemFlags)
            self.entries.addItem(row)

    def eventFilter(self, obj, event):
        if (
            obj is self.search
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
        ):
            delta = 1 if event.key() == Qt.Key.Key_Down else -1
            if self.entries.count():
                self.entries.setCurrentRow(
                    (self.entries.currentRow() + delta) % self.entries.count()
                )
            return True
        return super().eventFilter(obj, event)

    def choose(self, *_args):
        row = self.entries.currentItem()
        if self.isVisible() and row and row.data(Qt.ItemDataRole.UserRole) is not None:
            callback = self.actions[row.data(Qt.ItemDataRole.UserRole)][3]
            self.accept()
            callback()

    def present(self):
        self.search.clear()
        self.filter()
        self.open()
        self.search.setFocus()


def shortcut(parent, keys, callback):
    action = QShortcut(QKeySequence(keys), parent)
    action.activated.connect(callback)


class Segments:
    """Expose short sets of choices directly, retaining a single QComboBox model."""

    def __init__(self, layout, combo, options=None):
        combo.hide()
        self.buttons = []
        self.group = QButtonGroup(combo)
        bar = QHBoxLayout()
        bar.setSpacing(4)
        layout.addLayout(bar)
        for i in range(combo.count()):
            text = options[i] if options else combo.itemText(i)
            b = QPushButton(text)
            b.setObjectName("segment")
            b.setCheckable(True)
            self.group.addButton(b, i)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(combo.itemText(i))
            b.clicked.connect(lambda checked, index=i: combo.setCurrentIndex(index))
            bar.addWidget(b)
            self.buttons.append(b)
        self.buttons[combo.currentIndex()].setChecked(True)
        combo.currentIndexChanged.connect(self.select)

    def select(self, index):
        if 0 <= index < len(self.buttons):
            self.buttons[index].setChecked(True)
