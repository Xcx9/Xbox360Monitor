"""Live view of the store's artwork, including games removed from PC sources."""

import re

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
)

from appearance import MINT, icon, label
from chart import stamp
from review import tree
from XboxTemp import TITLES

AMBER = "#ffc480"
MUTED = "#9caabe"


class CoverWindow(QDialog):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.setWindowTitle("Обложки игр")
        self.setObjectName("root")
        self.resize(1010, 596)
        self.store = store
        self.art = store.art
        self.cached = set()
        self.previous = set()
        self.rows = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(label("Обложки игр", "title"))
        self.summary = label("")
        top.addWidget(self.summary)
        top.addStretch()
        self.verify = QPushButton("Сверить с Xbox")
        self.verify.setIcon(icon("console", MINT))
        self.verify.setToolTip(
            "Сравнить файлы обложек с копиями на ПК по FTP. Только чтение."
        )
        self.verify.clicked.connect(lambda: self.art.verify(list(self.rows)))
        top.addWidget(self.verify)
        layout.addLayout(top)
        self.view = tree(
            ["Игра", "На ПК", "Очередь отправки", "Xbox · результат", "Проверено"],
            [240, 132, 220, 196],
        )
        self.view.header().setStretchLastSection(False)
        self.view.header().setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.view.setColumnWidth(4, 114)
        self.view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.view.header().setMinimumSectionSize(96)
        self.view.setIconSize(QSize(36, 48))
        self.view.empty_state(
            "library", "Пока нет обложек", "Добавь папку с играми в магазине."
        )
        layout.addWidget(self.view, 1)
        self.hint = label("")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.message = label("", "activity")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.art.changed.connect(self.render)
        self.art.covers.ready.connect(self.update_icon)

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
        self.render()
        self.raise_()
        self.activateWindow()

    def update_icon(self, title):
        if title in self.rows:
            pix = self.art.covers.get(title, fetch=False)
            self.rows[title].setIcon(0, QIcon(pix) if pix else icon("games", MINT))

    def render(self):
        if not self.isVisible():
            return
        art = self.art
        pending = {}
        for key in art.pending:
            pending.setdefault(key[:8], []).append(key)
        titles = self.cached.union(art.titles, pending, art.results)
        names = {
            t: self.store.library.entries[t].name
            if t in self.store.library.entries
            else TITLES.get(t, t)
            for t in titles
        }
        ordered = sorted(
            titles, key=lambda t: (t not in pending, names[t].casefold(), t)
        )
        if list(self.rows) != ordered:
            self.view.clear()
            self.rows = {}
            for title in ordered:
                self.rows[title] = QTreeWidgetItem(self.view)
                self.update_icon(title)
        for title, row in self.rows.items():
            local = art.prepared.get(title, "В кэше" if title in self.cached else "—")
            keys = pending.get(title, [])
            queue = list(dict.fromkeys(art.describe(k) for k in keys))
            previous = title in self.previous and not keys
            ts, state = art.results.get(
                title, (0, "Нужна сверка" if previous else "Не проверено")
            )
            fields = [
                names[title],
                local,
                " · ".join(queue) or "—",
                state,
                stamp(ts, "%d.%m %H:%M") if ts else "—",
            ]
            for i, text in enumerate(fields):
                row.setText(i, text)
                row.setToolTip(i, text)
            row.setToolTip(0, f"{names[title]} · {title}")
            if keys:
                row.setToolTip(2, "\n".join(f"{k} · {art.describe(k)}" for k in keys))
            if previous and not ts:
                row.setToolTip(
                    3,
                    "Перед отправкой монитор сохранил пустую обложку Aurora. Нажми «Сверить с Xbox», чтобы проверить результат.",
                )
            row.setForeground(1, QColor(MINT if local == "Готова" else MUTED))
            row.setForeground(2, QColor(AMBER if keys else MUTED))
            color = (
                MINT
                if state in ("Передана на Xbox", "Совпадает с ПК")
                else AMBER
                if ts or previous
                else MUTED
            )
            row.setForeground(3, QColor(color))
            row.setForeground(4, QColor(MUTED))
        self.summary.setText(
            f"Игр  {len(titles)}    •    В очереди  {len(art.pending)}"
        )
        self.verify.setText("Остановить сверку" if art.check else "Сверить с Xbox")
        self.verify.setEnabled(bool(titles or art.check))
        self.hint.setText(
            "После копирования подключи USB к Xbox и обнови список игр в Aurora. Монитор повторит отправку автоматически."
            if pending
            else "Для проверки прошлых передач открой Aurora и нажми «Сверить с Xbox». Сверка только читает файлы."
        )
        self.message.setText("  ".join(filter(None, [art.check_message, art.warning])))
        self.message.setVisible(bool(self.message.text()))
