"""Full Background with a native Aurora wallpaper picker or embedded frames."""

import hashlib
import json
import struct
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps

from i18n import tr
from live_themes import (
    COUNT,
    LAYER,
    MAX_PACKAGE,
    LiveSkin,
    directory,
    layer_frames,
    validate,
)
from themes import (
    SKINS,
    Background,
    Palette,
    _transfer,
    download,
    media_catalog,
    prepare_background,
)

FULL_FILE = "Full background.xzp"
CHANGEABLE = "Full Background XM"
NATIVE_PATH = r"Images\Background\Aurora.Background.jpg"
FALLBACK_SOURCE = r"images\wp2721334-xbox-360-backgrounds.png"
MAIN = "aurora_main.xur"
# The scene layout below is specific to the pinned release by Edu Dicas e Gameplay.
SCENE_HASH = "81afd2d78286b813e24a37a9f18b6f4d62beb62f4e9c6bf0c0681ad97af16d37"
WALLPAPER, FIRST_IMAGE, WRAPPER, COVERFLOW = 0x53, 0x72, 0xE4, 0x283


@dataclass(frozen=True)
class FullBackground:
    source: Background | LiveSkin | Palette | None = None

    @property
    def menu(self):
        if self.source is None:
            return CHANGEABLE
        if isinstance(self.source, Background):
            key = hashlib.sha256(self.source.data).hexdigest()
        elif isinstance(self.source, LiveSkin):
            key = self.source.menu.rsplit(" ", 1)[-1]
        else:
            key = self.source.colors[""].sha
        return "XM Full " + key[:10]

    @property
    def name(self):
        return self.menu + ".xzp"


def _png(image):
    buf = BytesIO()
    image.convert("RGB").save(buf, "PNG", compress_level=2)
    return buf.getvalue()


def _frames(root, source, progress):
    if isinstance(source, Background):
        with Image.open(BytesIO(source.data), formats=("JPEG",)) as im:
            if im.size != (1280, 720):
                raise ValueError(tr("Ожидается фон 1280 × 720."))
            yield _png(im)
    elif isinstance(source, LiveSkin):
        validate(source)
        index = directory(source.data, len(source.data))
        for i in range(1, COUNT + 1):
            _, offset, size = index[f"{LAYER}{i}.png"]
            yield source.data[offset : offset + size]
    else:
        for im in layer_frames(root, source, progress):
            # Keep the texture budget below that of the original Matrix skin.
            size = (768, 432) if im.width > 768 else (480, 270)
            yield _png(ImageOps.fit(im.convert("RGB"), size, Image.Resampling.LANCZOS))


def _split_scene(original):
    if hashlib.sha256(original).hexdigest() != SCENE_HASH:
        raise ValueError(tr("Неподдерживаемая версия главного экрана Full Background."))
    head = bytearray(original[:120])
    sections = []
    for pos in range(60, 120, 12):
        start, length = struct.unpack_from(">II", original, pos + 4)
        sections.append(bytearray(original[start : start + length]))
    return head, sections


def _picker_scene(original):
    """Keep ScnWallpaper's single BackgroundImage child identical to Default."""
    head, sections = _split_scene(original)
    strings, data = sections[0], sections[-1]
    # Replace the missing resource at STRN index 11 without renumbering IDs.
    old = r"Images\Fondo.png"

    def entry(text):
        return struct.pack(">H", len(text)) + text.encode("utf-16be")

    if strings.count(entry(old)) != 1:
        raise ValueError(tr("Не найден ресурс фона Full Background."))
    sections[0] = strings.replace(entry(old), entry(NATIVE_PATH))

    # Move the dark BG figure out of ScnWallpaper, ahead of the wallpaper.
    # Preserve every object, all existing IDs and the entire cover flow.
    figure_start = FIRST_IMAGE + 32
    wallpaper = data[WALLPAPER:figure_start]
    struct.pack_into(">I", wallpaper, FIRST_IMAGE - WALLPAPER - 4, 1)
    parent = data[:WALLPAPER]
    children = struct.unpack_from(">I", parent, WALLPAPER - 4)[0]
    struct.pack_into(">I", parent, WALLPAPER - 4, children + 1)
    sections[-1] = (
        parent
        + data[WRAPPER:COVERFLOW]
        + data[figure_start:WRAPPER]
        + wallpaper
        + data[COVERFLOW:]
    )
    return _join_scene(head, sections)


def _scene(original, paths):
    """Move ScnWallpaper in front of game art, directly behind CoverflowWrapper."""
    if not 1 <= len(paths) <= 105:
        raise ValueError(tr("Проверь количество кадров фона."))
    head, sections = _split_scene(original)
    strings, data = sections[0], sections[-1]
    # The pinned STRN has 219 one-based UTF-16BE entries. Keep every old index.
    last = 219

    def add(text):
        nonlocal last
        last += 1
        strings.extend(struct.pack(">H", len(text)) + text.encode("utf-16be"))
        return last

    wallpaper = data[WALLPAPER:WRAPPER]
    struct.pack_into(">I", wallpaper, FIRST_IMAGE - WALLPAPER - 4, 2 + len(paths))
    # Reuse the original 1280x720 XuiImage. New elements have their own IDs
    # so Aurora's BackgroundImage binding cannot replace the selected frames.
    image = data[FIRST_IMAGE : FIRST_IMAGE + 32]
    tracks = bytearray()
    interval = 15 if len(paths) <= 8 else 5
    for i, path in enumerate(paths):
        name = add(f"XMFrame{i}")
        node = image.copy()
        struct.pack_into(">H", node, 10, name)
        struct.pack_into(">H", node, 30, add(path))
        if i:
            # XuiElement.Show starts false. Each frame appears above the
            # preceding one, then hides on the next tick to avoid overdraw.
            struct.pack_into(">HBI", node, 3, 7, 0x24, 0x227)
            node.insert(24, 0)
            tracks.extend(struct.pack(">HIBBBI", name, 1, 1, 1, 9, 3))
            for tick, visible in [
                (0, 0),
                (i * interval, 1),
                ((i + 1) * interval, 0),
            ]:
                tracks.extend(struct.pack(">IBBBBB", tick, 0, 0, 0, 50, visible))
        wallpaper.extend(node)
    n = len(paths)
    animated = n - 1
    if animated:
        wallpaper[2] |= 4
        wallpaper.extend(struct.pack(">II", 0, animated) + tracks)
    sections[-1] = (
        data[:WALLPAPER] + data[WRAPPER:COVERFLOW] + wallpaper + data[COVERFLOW:]
    )
    # XUIB v5 count header: objects, properties, arrays, key properties,
    # definition depth, definitions, keys, timelines, named keys, parents.
    delta = (
        n,
        6 * n + animated,
        n,
        3 * animated,
        animated,
        animated,
        3 * animated,
        animated,
        0,
        0,
    )
    counts = struct.unpack_from(">10I", head, 20)
    struct.pack_into(
        ">10I", head, 20, *(c + d for c, d in zip(counts, delta, strict=True))
    )
    return _join_scene(head, sections)


def _join_scene(head, sections):
    offset = len(head)
    for i, section in enumerate(sections):
        struct.pack_into(">II", head, 64 + 12 * i, offset, len(section))
        offset += len(section)
    struct.pack_into(">I", head, 14, offset)
    return bytes(head) + b"".join(sections)


def _pack(files):
    table = bytearray()
    body = bytearray()
    for path in sorted(files, key=lambda k: (k.lower().rpartition("\\")[0], k.lower())):
        data = files[path]
        table.extend(struct.pack(">IIB", len(data), len(body), len(path)))
        table.extend(path.encode("utf-16be"))
        body.extend(data)
    size = 22 + len(table) + len(body)
    if size > MAX_PACKAGE:
        raise ValueError(tr("Скин слишком большой. Попробуй другую картинку."))
    header = struct.pack(">4sIIIIH", b"XUIZ", 1, size, 0, len(table), len(files))
    package = b"".join((header, table, body))
    index = directory(package, size)
    for path, expected in files.items():
        _, offset, n = index[path.lower()]
        if memoryview(package)[offset : offset + n] != expected:
            raise ValueError(tr("Не удалось сверить собранный скин."))
    return package


def build_full(root, choice, progress):
    asset = next(
        p.colors[""] for p in media_catalog() if p.colors[""].name == FULL_FILE
    )
    progress(tr("Открываю Full Background"), 0, 1)
    original = download(root, asset, progress)
    entries = directory(original, len(original))
    files = {}
    for key, (pos, offset, length) in entries.items():
        # Two nested copies of authoring archives are unused by the skin.
        if key.endswith(".xzp"):
            continue
        path = original[pos + 9 : pos + 9 + 2 * original[pos + 8]].decode("utf-16be")
        files[path] = original[offset : offset + length]
    names = {k.lower(): k for k in files}
    if choice.source is None:
        progress(tr("Подключаю смену фона через Aurora"), 0, 1)
        if NATIVE_PATH.encode() not in files[names["skin.xml"]]:
            raise ValueError(tr("Не найден путь к фону Aurora."))
        files[names[MAIN]] = _picker_scene(files[names[MAIN]])
        files[NATIVE_PATH] = prepare_background(
            files[names[FALLBACK_SOURCE]], "Xbox"
        ).data
        preview_path = NATIVE_PATH
    else:
        paths = []
        for i, frame in enumerate(_frames(root, choice.source, progress)):
            path = r"Images\Fondo.png" if i == 0 else f"Images\\XM\\{i:03}.png"
            files[path] = frame
            paths.append(path)
        files[names[MAIN]] = _scene(files[names[MAIN]], paths)
        xml = names["skin.xml"]
        files[xml] = files[xml].replace(NATIVE_PATH.encode(), paths[0].encode())
        preview_path = paths[0]
    progress(tr("Сборка Full Background"), 0, 1)
    # This release has extra bytes following the first JSON object.
    meta_path = names["skin.meta"]
    meta, _ = json.JSONDecoder().raw_decode(files[meta_path].decode("utf-8-sig"))
    meta.update(
        skinname=choice.menu,
        description="Change wallpaper via B > Theme > Background"
        if choice.source is None
        else "Full Background / Xbox360Monitor",
        updateid="",
    )
    files[meta_path] = json.dumps(meta).encode()
    with Image.open(BytesIO(files[preview_path]), formats=("JPEG", "PNG")) as im:
        preview = BytesIO()
        im.convert("RGB").resize((256, 144), Image.Resampling.LANCZOS).save(
            preview, "DDS", pixel_format="DXT1"
        )
        files[names["preview.dds"]] = preview.getvalue()
    package = _pack(files)
    progress(tr("Скин проверен"), 1, 1)
    return package


def deliver_full(root, settings, choice, progress):
    package = build_full(root, choice, progress)
    return _transfer(settings, SKINS, choice.name, package, progress)
