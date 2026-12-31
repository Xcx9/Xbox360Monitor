"""Browse and transfer Aurora skins and backgrounds."""

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from queue import SimpleQueue

from PIL import Image
from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from appearance import label
from full_background import CHANGEABLE, FULL_FILE, FullBackground, deliver_full
from i18n import tr
from live_themes import (
    FPS,
    LiveSkin,
    convert,
    deliver_live,
    layer_preview,
    live_catalog,
)
from themes import (
    WEB_ERRORS,
    Background,
    Palette,
    background_catalog,
    catalog,
    deliver,
    deliver_background,
    download,
    media_catalog,
    media_preview,
    prepare_background,
)
from Xbox360 import FTP_ERRORS, explain

# Representative accent swatches for the variant picker.
SWATCHES = {
    "Blue": "89b4fa",
    "Flamingo": "f2cdcd",
    "Gray": "9399b2",
    "Green": "a6e3a1",
    "Lavender": "b4befe",
    "Maroon": "eba0ac",
    "Mauve": "cba6f7",
    "Peach": "fab387",
    "Pink": "f5c2e7",
    "Red": "f38ba8",
    "Rosewater": "f5e0dc",
    "Sapphire": "74c7ec",
    "Sky": "89dceb",
    "Teal": "94e2d5",
    "Yellow": "f9e2af",
}


class CatalogJob(QThread):
    loaded = Signal(object, str)
    preview = Signal(int, QImage)

    picture = Signal(int, object)

    def __init__(self, root, community, backgrounds=False, live=False):
        super().__init__()
        self.root = root
        self.community = community
        self.live = live
        self.backgrounds = backgrounds
        self.error = ""
        self.priority = SimpleQueue()

    def run(self):
        try:
            if self.live:
                palettes, cached = live_catalog(), ""
            elif self.backgrounds:
                palettes, cached = background_catalog(), ""
            elif self.community:
                palettes, cached = media_catalog(), ""
                # Share the original screenshot and package source, but install
                # the switchable version under its own name.
                for i, base in enumerate(palettes):
                    if base.colors[""].name == FULL_FILE:
                        palettes.insert(
                            i, replace(base, name=CHANGEABLE, menu=CHANGEABLE)
                        )
                        break
            else:
                palettes, cached = catalog(self.root)
        except WEB_ERRORS:
            self.error = tr("Каталог недоступен. Проверь интернет и нажми «Обновить».")
            return
        self.loaded.emit(palettes, cached)
        waiting = dict(enumerate(palettes))
        while waiting and not self.isInterruptionRequested():
            row = next(iter(waiting))
            while not self.priority.empty():
                selected = self.priority.get()
                if selected in waiting:
                    row = selected
            palette = waiting.pop(row)
            if self.backgrounds:
                try:
                    data = download(self.root / "backgrounds", palette.preview)
                    picture = prepare_background(data, palette.preview.name[:-4])
                except WEB_ERRORS:
                    picture = None
                self.picture.emit(row, picture)
                continue
            image = QImage()
            try:
                if palette.thumbnail:
                    data = media_preview(self.root, palette)
                    with Image.open(
                        BytesIO(data), formats=("BMP", "JPEG", "DDS", "PNG")
                    ) as im:
                        if max(im.size) <= 2048:
                            rgb = im.convert("RGB")
                            image = QImage(
                                rgb.tobytes(),
                                rgb.width,
                                rgb.height,
                                rgb.width * 3,
                                QImage.Format.Format_RGB888,
                            ).copy()
                elif palette.preview:
                    image = QImage.fromData(
                        download(self.root, palette.preview), "WEBP"
                    )
            except WEB_ERRORS + (Image.DecompressionBombError, NotImplementedError):
                pass
            self.preview.emit(row, image)


class MotionJob(QThread):
    changed = Signal(str, int)

    def __init__(self, root, palette=None, path=None, start_at=0):
        super().__init__()
        self.root, self.palette, self.path, self.start_at = (
            root,
            palette,
            path,
            start_at,
        )
        self.frames = []
        self.cancelled = False
        self.skin = None
        self.message = ""

    def progress(self, stage, done, total):
        if self.isInterruptionRequested():
            raise InterruptedError
        self.changed.emit(stage, done * 100 // total)

    def run(self):
        try:
            if self.palette:
                self.frames = layer_preview(self.root, self.palette, self.progress)
            else:
                self.skin, self.frames = convert(
                    self.root, self.path, self.start_at, self.progress
                )
        except InterruptedError:
            self.cancelled = True
            self.message = tr("Подготовка отменена.")
        except (
            RuntimeError,
            KeyError,
            StopIteration,
            OverflowError,
            Image.DecompressionBombError,
        ) + WEB_ERRORS as exc:
            self.message = (
                str(exc)
                if isinstance(exc, ValueError)
                else (
                    tr("Превью недоступно. Проверь интернет и нажми «Обновить».")
                    if self.palette
                    else tr(
                        "Не удалось собрать скин. Проверь видео и доступ к шаблону на GitHub."
                    )
                )
            )


class ImportJob(QThread):
    def __init__(self, path):
        super().__init__()
        self.path = Path(path)
        self.picture = None
        self.message = ""

    def run(self):
        try:
            if not self.path.is_file():
                raise ValueError(tr("Выбери файл изображения."))
            with self.path.open("rb") as stream:
                self.picture = prepare_background(
                    stream.read(32 * 1024**2 + 1), "Wallpaper"
                )
        except ValueError as exc:
            self.message = str(exc)
        except OSError:
            self.message = tr("Не удалось открыть картинку на ПК.")


class InstallJob(QThread):
    changed = Signal(str, int)

    def __init__(self, root, asset, settings):
        super().__init__()
        self.root, self.asset, self.settings = root, asset, settings
        self.message = ""

    def progress(self, stage, done, total):
        if self.isInterruptionRequested():
            raise InterruptedError
        self.changed.emit(stage, done * 100 // total)

    def run(self):
        if isinstance(self.asset, FullBackground):
            try:
                new = deliver_full(self.root, self.settings, self.asset, self.progress)
                self.message = (
                    tr("Скин передан. Выбери его в Aurora.")
                    if new
                    else tr("Скин уже на Xbox.")
                )
            except InterruptedError:
                self.message = tr("Установка отменена.")
            except (
                FTP_ERRORS
                + WEB_ERRORS
                + (KeyError, StopIteration, Image.DecompressionBombError)
            ) as exc:
                self.message = (
                    explain(exc)
                    if isinstance(exc, FTP_ERRORS)
                    else tr("Проверь доступ к шаблону Full Background.")
                )
            return
        if isinstance(self.asset, LiveSkin):
            try:
                new = deliver_live(self.settings, self.asset, self.progress)
                self.message = (
                    tr("Скин передан. Выбери его в Aurora.")
                    if new
                    else tr("Скин уже на Xbox.")
                )
            except InterruptedError:
                self.message = tr("Установка отменена.")
            except FTP_ERRORS as exc:
                self.message = explain(exc)
            return
        if isinstance(self.asset, Background):
            try:
                new = deliver_background(self.settings, self.asset, self.progress)
                self.message = (
                    tr("Фон передан. Выбери его в Aurora.")
                    if new
                    else tr("Фон уже на Xbox. Выбери его в Aurora.")
                )
            except InterruptedError:
                self.message = tr("Отправка фона отменена.")
            except FTP_ERRORS as exc:
                self.message = explain(exc)
            return
        try:
            data = download(self.root, self.asset, self.progress)
        except InterruptedError:
            self.message = tr("Загрузка отменена.")
            return
        except WEB_ERRORS as exc:
            self.message = (
                str(exc)
                if isinstance(exc, ValueError)
                else tr("Не удалось загрузить тему. Проверь интернет и место на ПК.")
            )
            return
        try:
            new = deliver(self.settings, self.asset, data, self.progress)
            self.message = (
                tr("Тема установлена.") if new else tr("Тема уже установлена.")
            )
        except InterruptedError:
            self.message = tr("Установка отменена. Копия осталась на ПК.")
        except FTP_ERRORS as exc:
            self.message = tr("Копия на ПК. ") + explain(exc)


class Themes(QWidget):
    configure = Signal()

    def __init__(self, root, ip, files, saved_ftp):
        super().__init__()
        self.root, self.ip, self.files = root / "themes", ip, files
        self.loader = self.worker = None
        self.saved_ftp = saved_ftp
        self.reload_pending = False
        self.palettes = []
        self.previews = {}
        self.pictures = {}
        self.custom = None
        self.motion = self.video_skin = None
        self.clip = []
        self.frames = []
        self.frame = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.advance)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 10, 0, 0)
        box.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.modes = QButtonGroup(self)
        self.skins = QPushButton(tr("Скины"))
        self.backgrounds = QPushButton(tr("Фоны"))
        self.live = QPushButton(tr("Живые фоны"))
        for button in (self.skins, self.backgrounds, self.live):
            button.setCheckable(True)
            button.setObjectName("mode")
            self.modes.addButton(button)
            top.addWidget(button)
        self.skins.setChecked(True)
        self.modes.buttonToggled.connect(self.switch_mode)
        self.video = QPushButton(tr("Своё видео…"))
        self.video.setToolTip(tr("Выбрать MP4 на ПК и собрать скин без звука"))
        self.video.clicked.connect(self.pick_video)
        self.start_at = QDoubleSpinBox()
        self.start_at.setRange(0, 86400)
        self.start_at.setDecimals(1)
        self.start_at.setPrefix(tr("Старт "))
        self.start_at.setSuffix(tr(" с"))
        self.start_at.setToolTip(
            tr("Начало фрагмента в секундах. Укажи перед выбором MP4.")
        )
        for widget in (self.start_at, self.video):
            widget.hide()
            top.addWidget(widget)
        self.pick = QPushButton(tr("Своя картинка…"))
        self.pick.setToolTip(tr("Выбрать JPG, PNG, WebP или BMP с ПК"))
        self.pick.clicked.connect(self.pick_image)
        self.pick.hide()
        top.addWidget(self.pick)
        self.source = QComboBox()
        self.source.addItems([tr("Тематические"), "Catppuccin"])
        self.source.currentIndexChanged.connect(self.load)
        self.source.setMinimumWidth(181)
        top.addWidget(self.source)
        self.search = QLineEdit()
        self.search.setMinimumWidth(72)
        self.search.setPlaceholderText(tr("Поиск темы…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_list)
        top.addWidget(self.search, 1)
        self.ftp = ftp = QPushButton(tr("Настроить FTP"))
        ftp.clicked.connect(self.configure)
        self.refresh = QPushButton("↻")
        self.refresh.setAccessibleName(tr("Обновить каталог"))
        self.refresh.setToolTip(tr("Обновить каталог и превью"))
        self.refresh.clicked.connect(self.load)
        top.addWidget(ftp)
        top.addWidget(self.refresh)
        box.addLayout(top)
        content = QHBoxLayout()
        content.setSpacing(18)
        self.list = QListWidget()
        self.list.setIconSize(QSize(80, 45))
        self.list.setWordWrap(True)
        self.list.setFixedWidth(302)
        self.list.setSpacing(4)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self.choose)
        content.addWidget(self.list)
        detail = QVBoxLayout()
        self.title = label("", "heading")
        heading = QHBoxLayout()
        self.title.setWordWrap(True)
        heading.addWidget(self.title, 1)
        self.full = QCheckBox(tr("В Full Background"))
        self.full.setToolTip(
            tr(
                "Собрать отдельный скин. Фон будет виден за обложками даже при смене игры."
            )
        )
        self.full.toggled.connect(self.update_destination)
        self.full.hide()
        heading.addWidget(self.full)
        self.pick_full = QPushButton(tr("Выбрать фон…"))
        self.pick_full.clicked.connect(self.open_full)
        self.pick_full.hide()
        heading.addWidget(self.pick_full)
        detail.addLayout(heading)
        self.preview = QLabel(tr("Загрузка каталога…"))
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored
        )
        self.preview.setMinimumHeight(120)
        self.preview.setStyleSheet(
            "background:#11161e;border-radius:10px;color:#a5b2c4;"
        )
        self.preview.installEventFilter(self)
        detail.addWidget(self.preview, 1)
        self.caption = label(
            tr("Превью палитры общее для всех акцентных цветов."), "small"
        )
        self.caption.setWordWrap(True)
        detail.addWidget(self.caption)
        controls = QHBoxLayout()
        self.accent_label = QLabel(tr("Акцент"))
        controls.addWidget(self.accent_label)
        self.accent = QComboBox()
        self.accent.setMinimumWidth(146)
        self.accent.currentIndexChanged.connect(self.variant)
        controls.addWidget(self.accent)
        self.filesize = label("")
        controls.addWidget(self.filesize)
        controls.addStretch()
        self.pause = QPushButton(tr("Пауза"))
        self.pause.clicked.connect(self.toggle_play)
        self.pause.hide()
        controls.addWidget(self.pause)
        self.install = QPushButton(tr("Установить на Xbox"))
        self.install.setObjectName("primary")
        self.install.setStyleSheet(
            "QPushButton#primary:disabled {background:#141a23;color:#738196;border-color:#27303b;}"
        )
        self.install.clicked.connect(self.start)
        self.install.setEnabled(False)
        controls.addWidget(self.install)
        detail.addLayout(controls)
        content.addLayout(detail, 1)
        box.addLayout(content, 1)
        self.apply_hint = label("", "activity")
        self.apply_hint.setWordWrap(True)
        self.apply_hint.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.apply_hint)
        self.status = label(tr("Загрузка каталога…"))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(8)
        self.bar.setTextVisible(False)
        self.bar.setStyleSheet(
            "QProgressBar {background:#29313e;border:0;border-radius:4px} QProgressBar::chunk {background:#69e8ad;border-radius:4px}"
        )
        self.bar.hide()
        box.addWidget(self.bar)

    def open_full(self):
        if self.palettes[self.list.currentRow()].menu == CHANGEABLE:
            self.backgrounds.click()
        else:
            self.search.clear()
            row = next(i for i, p in enumerate(self.palettes) if p.menu == CHANGEABLE)
            self.list.setCurrentRow(row)

    def full_mode(self):
        return self.full.isChecked() and self.live.isChecked()

    def full_selection(self):
        row = self.list.currentRow()
        if row < 0 or not self.full_mode():
            return None
        palette = self.palettes[row]
        source = palette if palette.colors else self.video_skin
        return FullBackground(source) if source else None

    def update_destination(self):
        if self.worker or not self.list.isEnabled():
            return
        self.connection_hint()
        row = self.list.currentRow()
        if row < 0:
            return
        if self.live.isChecked():
            self.live_hint(row)

    def live_hint(self, row):
        entry = self.palettes[row]
        choice = self.full_selection()
        if choice:
            self.filesize.setText("Full Background")
            self.install.setToolTip(choice.name)
            self.skin_hint(choice.menu)
            return
        asset = entry.colors.get("") or self.video_skin
        size = asset.size if entry.colors else len(asset.data)
        self.filesize.setText(tr("{0} МиБ", f"{size / 1024**2:.1f}"))
        self.install.setToolTip(asset.name)
        self.skin_hint(entry.menu)

    def switch_mode(self, button, checked):
        if not checked:
            return
        live = button is self.live
        backgrounds = button is self.backgrounds
        self.full.setVisible(live)
        self.pick_full.hide()
        self.video.setVisible(live)
        self.start_at.setVisible(live)
        self.source.setVisible(button is self.skins)
        self.search.setVisible(not live)
        self.refresh.setText("↻" if not live else tr("Обновить"))
        self.refresh.setAccessibleName(tr("Обновить каталог"))
        self.pick.setVisible(backgrounds)
        self.search.setPlaceholderText(
            tr("Поиск фона…") if backgrounds else tr("Поиск темы…")
        )
        self.install.setText(
            tr("Отправить фон на Xbox") if backgrounds else tr("Установить на Xbox")
        )
        self.load()

    def pick_video(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("Выбрать фрагмент для живого фона"),
            "",
            tr("Видео MP4 (*.mp4 *.MP4)"),
        )
        if not path or self.worker:
            return
        self.stop_motion()
        self.caption.setText(tr("Готовлю фрагмент MP4 для Aurora…"))
        self.worker = MotionJob(
            self.root, path=Path(path), start_at=self.start_at.value()
        )
        self.worker.changed.connect(self.import_progress)
        self.worker.finished.connect(self.video_ready)
        self.set_editable(False)
        self.bar.show()
        self.install.setText(tr("Отменить"))
        self.install.setEnabled(True)
        self.import_progress(tr("Читаю MP4"), 0)
        self.worker.start()

    def import_progress(self, stage, percent):
        if not isinstance(self.worker, MotionJob) or self.worker.cancelled:
            return
        self.status.setText(f"{stage}  ·  {percent}%")
        self.bar.setValue(percent)

    def video_ready(self):
        job = self.worker
        self.worker = None
        job.deleteLater()
        self.set_editable(True)
        self.bar.hide()
        self.install.setText(tr("Установить на Xbox"))
        if job.cancelled or not job.skin:
            self.choose(self.list.currentRow())
            self.status.setText(job.message or tr("Подготовка отменена."))
            return
        self.video_skin, self.clip = job.skin, job.frames
        if not self.palettes[-1].colors:
            self.list.blockSignals(True)
            self.list.takeItem(self.list.count() - 1)
            self.list.blockSignals(False)
            self.palettes.pop()
        self.add_clip()
        row = self.list.count() - 1
        self.list.setCurrentRow(row)
        self.list.scrollToItem(self.list.item(row))
        self.status.setText(
            tr("Скин собран на ПК. Проверь анимацию и нажми «Установить на Xbox».")
        )

    def add_clip(self):
        entry = Palette(tr("Моё видео"), None, {}, self.video_skin.menu)
        self.palettes.append(entry)
        self.add_item(entry)
        pix = QPixmap()
        pix.loadFromData(self.clip[0], "JPEG")
        self.list.item(self.list.count() - 1).setIcon(QIcon(pix))

    def stop_motion(self):
        if self.motion:
            self.motion.cancelled = True
            self.motion.requestInterruption()
        self.timer.stop()
        self.frames = []
        self.pause.hide()

    def choose_live(self, row):
        entry = self.palettes[row]
        self.accent.hide()
        self.accent_label.hide()
        self.live_hint(row)
        if not entry.colors:
            self.play(self.clip)
            self.caption.setText(
                tr("51 кадр без звука. Скорость на Xbox может отличаться.")
            )
            return
        self.render()
        self.caption.setText(tr("Загружаю кадры фона…"))
        if not self.motion:
            self.motion = MotionJob(self.root, palette=entry)
            self.motion.changed.connect(self.motion_progress)
            self.motion.finished.connect(self.motion_ready)
            self.motion.start()

    def motion_progress(self, stage, percent):
        if self.motion and not self.motion.cancelled:
            self.caption.setText(f"{stage}  ·  {percent}%")

    def motion_ready(self):
        job = self.motion
        self.motion = None
        job.deleteLater()
        row = self.list.currentRow()
        if (
            not self.live.isChecked()
            or self.reload_pending
            or (not self.list.isEnabled() and not isinstance(self.worker, InstallJob))
            or row < 0
            or not self.palettes[row].colors
        ):
            return
        if job.cancelled or job.palette != self.palettes[row]:
            self.choose_live(row)
            return
        if not job.frames:
            self.caption.setText(job.message or tr("Нет анимированного превью."))
            return
        self.play(job.frames)
        hint = tr("Анимация фона")
        if job.palette.menu == "Halo":
            hint = tr("Отдельный анимированный слой Halo")
        elif job.palette.menu.startswith("Matrix"):
            hint = tr("У обоих скинов Matrix одинаковый фон")
        elif "Black Flag" in job.palette.menu:
            hint = tr("Серия изображений фона")
        self.caption.setText(
            tr(
                "{0} · Кадров в превью — {1}. Скорость на Xbox может отличаться.",
                hint,
                len(job.frames),
            )
        )

    def play(self, frames):
        self.frames = frames
        self.frame = 0
        self.pause.show()
        self.pause.setText(tr("Пауза"))
        self.advance()
        self.timer.setInterval(250 if len(frames) <= 8 else round(1000 / FPS))
        if self.isVisible():
            self.timer.start()

    def advance(self):
        if not self.frames:
            return
        pix = QPixmap()
        pix.loadFromData(self.frames[self.frame], "JPEG")
        self.frame = (self.frame + 1) % len(self.frames)
        self.draw(pix)

    def toggle_play(self):
        if self.timer.isActive():
            self.timer.stop()
            self.pause.setText(tr("Пуск"))
        elif self.frames:
            self.timer.start()
            self.pause.setText(tr("Пауза"))

    def pick_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("Выбрать фон"),
            "",
            tr(
                "Изображения (*.jpg *.jpeg *.png *.webp *.bmp *.JPG *.JPEG *.PNG *.WEBP *.BMP)"
            ),
        )
        if not path or self.worker:
            return
        self.worker = ImportJob(path)
        self.worker.finished.connect(self.imported)
        self.set_editable(False)
        self.install.setEnabled(False)
        self.status.setText(tr("Подготовка фона на ПК…"))
        self.worker.start()

    def imported(self):
        job = self.worker
        self.worker = None
        job.deleteLater()
        self.set_editable(True)
        if not job.picture:
            self.status.setText(job.message)
            self.choose(self.list.currentRow())
            return
        self.custom = job.picture
        self.search.clear()
        if self.palettes and self.palettes[-1].preview:
            self.add_custom()
        row = self.list.count() - 1
        self.show_background(row, self.custom)
        self.list.setCurrentRow(row)
        self.list.scrollToItem(self.list.item(row))
        self.connection_hint()

    def add_custom(self):
        entry = Palette(tr("Своя картинка"), None, {})
        self.palettes.append(entry)
        self.add_item(entry)

    def set_editable(self, enabled):
        for widget in (
            self.skins,
            self.live,
            self.full,
            self.pick_full,
            self.video,
            self.start_at,
            self.backgrounds,
            self.pick,
            self.source,
            self.search,
            self.ftp,
            self.list,
            self.accent,
        ):
            widget.setEnabled(enabled)
        self.refresh.setEnabled(enabled and not self.loader)

    def credentials(self):
        settings = self.files.credentials()
        if settings[0] != self.ip:
            return None
        if all(settings):
            return settings
        if not any(settings[2:]):
            try:
                saved = self.saved_ftp()
                if saved and saved[0] == self.ip:
                    return saved
            except (OSError, ValueError):
                pass
        return None

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self.frames and self.pause.text() == tr("Пауза"):
            self.timer.start()
        if not self.worker:
            self.connection_hint()

    def connection_hint(self):
        ready = bool(self.credentials())
        self.ftp.setText(tr("Настройки FTP") if ready else tr("Настроить FTP"))
        if self.full_mode() and ready:
            self.status.setText(
                tr(
                    "Фон будет встроен в копию Full Background. Оригинал сохранится. Для MP4 укажи «Старт» и нажми «Своё видео…»."
                )
            )
            return
        if self.live.isChecked() and ready:
            self.status.setText(
                tr(
                    "Живой фон меняет скин. Для MP4 укажи «Старт» и нажми «Своё видео…». В петлю войдёт до 4,25 с без звука."
                )
            )
            return
        if self.backgrounds.isChecked() and ready:
            self.status.setText(
                tr(
                    "Выбери фон из каталога или с ПК. После отправки примени его на Xbox."
                )
            )
            return
        self.status.setText(
            tr(
                "FTP настроен. Открой Aurora на Xbox и нажми «Установить на Xbox». Скачивание и отправка пройдут автоматически."
            )
            if ready
            else tr(
                "Нажми «Настроить FTP». Введи данные Xbox в «Файлы Aurora», затем вернись сюда."
            )
        )

    def load(self):
        if self.worker:
            return
        self.stop_motion()
        self.video.setEnabled(False)
        self.install.setEnabled(False)
        self.pick.setEnabled(False)
        self.full.setEnabled(False)
        self.list.setEnabled(False)
        self.search.setEnabled(False)
        self.refresh.setEnabled(False)
        self.status.setText(tr("Загрузка каталога…"))
        if self.loader:
            self.reload_pending = True
            self.loader.requestInterruption()
            return
        self.reload_pending = False
        self.loader = CatalogJob(
            self.root,
            self.source.currentIndex() == 0,
            self.backgrounds.isChecked(),
            self.live.isChecked(),
        )
        self.loader.picture.connect(self.show_background)
        self.loader.loaded.connect(self.populate)
        self.loader.preview.connect(self.show_preview)
        self.loader.finished.connect(self.loaded)
        self.loader.start()

    def populate(self, palettes, cached):
        if self.reload_pending:
            return
        old = self.list.currentRow()
        name = self.palettes[old].name if old >= 0 else ""
        self.list.clear()
        self.list.setEnabled(True)
        self.full.setEnabled(True)
        self.search.setEnabled(True)
        self.previews.clear()
        self.pictures.clear()
        self.palettes = list(palettes)
        self.search.clear()
        for palette in palettes:
            self.add_item(palette)
        if self.live.isChecked():
            self.video.setEnabled(True)
            if self.video_skin:
                self.add_clip()
        elif self.backgrounds.isChecked():
            self.pick.setEnabled(True)
            self.backgrounds.setText(tr("Фоны · {0}", len(palettes)))
            if self.custom:
                self.add_custom()
                self.show_background(len(palettes), self.custom)
        else:
            count = sum(len(p.colors) for p in palettes)
            group = self.source.currentIndex()
            self.source.setItemText(
                group, ("Catppuccin" if group else tr("Тематические")) + f"  ·  {count}"
            )
            self.source.setToolTip(
                cached
                or ("GitHub · Catppuccin" if group else "GitHub · Aurora Media Browser")
            )
        self.list.setCurrentRow(
            next((i for i, p in enumerate(self.palettes) if p.name == name), 0)
        )
        self.connection_hint()

    def add_item(self, palette):
        item = QListWidgetItem(palette.name)
        item.setSizeHint(QSize(280, 62))
        item.setToolTip(palette.name)
        self.list.addItem(item)

    def show_background(self, row, picture):
        if self.reload_pending:
            return
        self.pictures[row] = picture
        if picture:
            pix = QPixmap()
            pix.loadFromData(picture.data, "JPEG")
            self.list.item(row).setIcon(
                QIcon(
                    pix.scaled(
                        160,
                        90,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
            )
        if self.list.currentRow() == row:
            self.choose_background(row)

    def choose_background(self, row):
        picture = self.pictures.get(row)
        self.install.setText(tr("Отправить фон на Xbox"))
        self.install.setEnabled(
            bool(picture and not self.worker and not self.reload_pending)
        )
        self.accent.hide()
        self.accent_label.hide()
        self.previews.clear()
        self.filesize.clear()
        self.apply_hint.clear()
        self.install.setToolTip("")
        if not picture:
            failed = row in self.pictures
            self.preview.setText(
                tr("Фон недоступен") if failed else tr("Подготовка фона…")
            )
            self.caption.setText(
                tr("Проверь интернет и нажми «Обновить» или выбери свою картинку.")
                if failed
                else tr("Загрузка на ПК и подготовка превью…")
            )
            return
        pix = QPixmap()
        pix.loadFromData(picture.data, "JPEG")
        self.previews[row] = pix
        self.render()
        self.filesize.setText(
            tr("1280 × 720  ·  JPG  ·  {0} КиБ", len(picture.data) // 1024)
        )
        self.install.setToolTip(picture.name)
        self.caption.setText(
            tr(
                "На Xbox уйдёт кадр 16∶9 из центра картинки. Оригинал на ПК останется без изменений."
            )
            if self.palettes[row].preview is None
            else tr("Aurora Media Browser  ·  Фон для текущего скина")
        )
        self.apply_hint.setText(
            tr(
                "На Xbox нажми B → Theme (Тема) → Background (Фон).\nНажми X, чтобы обновить список, выбери «{0}» и нажми A.",
                picture.name,
            )
        )

    def filter_list(self, text):
        if not self.list.count():
            return
        first = -1
        query = text.strip().casefold().replace("’", "").replace("'", "")
        for row, p in enumerate(self.palettes):
            show = query in (p.name + " " + p.menu).casefold().replace("’", "").replace(
                "'", ""
            )
            self.list.item(row).setHidden(not show)
            if show and first < 0:
                first = row
        current = self.list.currentItem()
        if not current or current.isHidden():
            self.list.setCurrentRow(first)

    def show_preview(self, row, image):
        if self.reload_pending:
            return
        pix = QPixmap.fromImage(image)
        self.previews[row] = pix
        if not pix.isNull():
            self.list.item(row).setIcon(QIcon(pix))
        if self.list.currentRow() == row:
            self.render()

    def loaded(self):
        if self.loader.error:
            self.install.setEnabled(False)
            self.palettes = []
            self.list.clear()
            self.status.setText(self.loader.error)
            if self.list.currentRow() < 0:
                self.preview.setText(tr("Нет данных"))
        self.loader.deleteLater()
        self.loader = None
        if self.reload_pending:
            self.load()
            return
        self.refresh.setEnabled(not self.worker)

    def choose(self, row):
        self.stop_motion()
        self.pick_full.hide()
        self.install.setEnabled(
            row >= 0 and not self.reload_pending and not self.worker
        )
        if row < 0:
            self.title.setText(
                tr("Фоны не найдены")
                if self.backgrounds.isChecked()
                else tr("Темы не найдены")
            )
            self.preview.clear()
            self.caption.clear()
            self.apply_hint.clear()
            self.filesize.clear()
            self.accent.clear()
            return
        palette = self.palettes[row]
        if self.loader:
            self.loader.priority.put(row)
        self.title.setText(palette.name)
        if self.live.isChecked():
            if not self.worker:
                self.connection_hint()
            self.choose_live(row)
            return
        if self.backgrounds.isChecked():
            self.choose_background(row)
            return
        is_full = any(asset.name == FULL_FILE for asset in palette.colors.values())
        self.pick_full.setVisible(is_full)
        self.accent.setVisible(not palette.menu)
        self.accent_label.setVisible(not palette.menu)
        self.caption.setText(
            (
                tr("Aurora 0.7 · ревизия 1595. На новых версиях возможны отличия.")
                if palette.menu
                else tr("Одно превью для всех акцентных цветов.")
            )
            if palette.menu != "Default"
            else tr("В меню название совпадает со штатным. Сверь превью перед выбором.")
        )
        if is_full:
            native = palette.menu == CHANGEABLE
            self.pick_full.setText(tr("Добавить фон…") if native else tr("Сменный фон"))
            self.caption.setText(
                tr(
                    "Установи скин один раз. В Aurora меняй картинки через B → Theme (Тема) → Background (Фон). Кнопка X обновляет список."
                )
                if native
                else tr(
                    "Исходная тема. Для выбора картинки из меню Aurora открой «Сменный фон»."
                )
            )
        old = self.accent.currentText()
        self.accent.clear()
        for name, asset in self.palettes[row].colors.items():
            swatch = QPixmap(16, 16)
            swatch.fill(QColor("#" + SWATCHES.get(name, "9399b2")))
            self.accent.addItem(QIcon(swatch), name, asset)
        self.accent.setCurrentText(old)
        self.render()

    def variant(self):
        asset = self.accent.currentData()
        if asset:
            if self.palettes[self.list.currentRow()].menu == CHANGEABLE:
                self.filesize.setText(tr("Сменный фон"))
                self.install.setToolTip(FullBackground().name)
                self.skin_hint(CHANGEABLE)
                return
            self.filesize.setText(tr("{0} МиБ", f"{asset.size / 1024**2:.1f}"))
            self.install.setToolTip(asset.name)
            menu = self.palettes[self.list.currentRow()].menu or asset.name[
                :-4
            ].replace("-", " ")
            self.skin_hint(menu)

    def skin_hint(self, menu):
        self.apply_hint.setText(
            tr(
                "На Xbox после установки    B → Skin (Скин) → Change (Сменить) → «{0}»\nЗатем нажми BACK → Restart (Перезапуск Aurora).",
                menu,
            )
        )

    def eventFilter(self, obj, event):
        if obj is self.preview and event.type() == event.Type.Resize:
            self.render()
        return super().eventFilter(obj, event)

    def render(self):
        if self.list.currentRow() < 0:
            return
        if self.backgrounds.isChecked() and not self.pictures.get(
            self.list.currentRow()
        ):
            return
        if self.frames:
            pix = QPixmap()
            pix.loadFromData(self.frames[self.frame - 1], "JPEG")
        else:
            pix = self.previews.get(self.list.currentRow())
        self.draw(pix)

    def draw(self, pix):
        if pix is None or pix.isNull():
            self.preview.setText(
                tr("Загрузка превью…") if pix is None else tr("Превью недоступно")
            )
        else:
            self.preview.setPixmap(
                pix.scaled(
                    self.preview.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def start(self):
        if self.worker:
            if isinstance(self.worker, MotionJob):
                self.worker.cancelled = True
            self.worker.requestInterruption()
            self.install.setEnabled(False)
            self.status.setText(tr("Остановка…"))
            return
        if self.files.worker or not self.files.isEnabled():
            self.status.setText(
                tr("FTP занят. Дождись завершения другой передачи и повтори установку.")
            )
            return
        settings = self.credentials()
        if not settings:
            self.status.setText(
                tr("Нажми «Настроить FTP» и укажи данные для текущей Xbox.")
            )
            return
        row = self.list.currentRow()
        if row < 0:
            return
        if self.skins.isChecked() and self.palettes[row].menu == CHANGEABLE:
            asset = FullBackground()
        elif self.full_mode():
            asset = self.full_selection()
        elif self.live.isChecked():
            asset = self.palettes[row].colors.get("") or self.video_skin
        elif self.backgrounds.isChecked():
            asset = self.pictures.get(row)
        else:
            asset = self.accent.currentData()
        if not asset:
            return
        self.worker = InstallJob(self.root, asset, settings)
        self.files.worker = self.worker
        self.files.controls()
        self.set_editable(False)
        self.worker.changed.connect(self.progress)
        self.worker.finished.connect(self.finished)
        self.install.setText(tr("Отменить"))
        self.bar.show()
        self.progress(tr("Подготовка"), 0)
        self.worker.start()

    def progress(self, stage, percent):
        if self.worker and not self.worker.isInterruptionRequested():
            self.status.setText(f"{self.worker.asset.name}  ·  {stage}  ·  {percent}%")
            self.bar.setValue(percent)

    def finished(self):
        self.status.setText(self.worker.asset.name + "  ·  " + self.worker.message)
        self.files.worker = None
        self.files.controls()
        self.set_editable(True)
        self.worker.deleteLater()
        self.worker = None
        self.bar.hide()
        self.install.setText(
            tr("Отправить фон на Xbox")
            if self.backgrounds.isChecked()
            else tr("Установить на Xbox")
        )
        self.install.setEnabled(True)
