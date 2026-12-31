"""Aurora skin and background catalogs, local cache and verified Aurora FTP delivery."""

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from ftplib import error_perm
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, build_opener

from PIL import Image, ImageOps

from i18n import tr
from store_art import NoRedirect, save
from Xbox360 import FTP_ERRORS, connection, parse

TREE = "https://api.github.com/repos/catppuccin/aurora/git/trees/main?recursive=1"
RAW = "https://raw.githubusercontent.com/catppuccin/aurora"
MEDIA_RAW = "https://raw.githubusercontent.com/LxcyBear/AuroraMediaBrowser"
MEDIA_SKIN = re.compile(r"repo/Skins/[A-Za-z0-9][A-Za-z0-9 ._+-]*\.xzp")
BACKGROUND = re.compile(r"repo/Backgrounds/[A-Za-z0-9][A-Za-z0-9 _-]{0,36}\.jpg")
BACKGROUNDS = "/Game/User/Backgrounds"
SKINS = "/Game/Skins"
SKIN = re.compile(r"themes/Catppuccin-([A-Za-z]+)-([A-Za-z]+)\.xzp")
PREVIEW = re.compile(r"assets/[a-z]+\.webp")
SHA = re.compile("[0-9a-f]{40}")
CATALOG_LIMIT = 512 * 1024
WEB_ERRORS = (OSError, ValueError, HTTPException, RecursionError)


@dataclass(frozen=True)
class Asset:
    path: str
    revision: str
    sha: str
    size: int

    @property
    def name(self):
        return self.path.split("/")[-1]


@dataclass(frozen=True)
class Palette:
    name: str
    preview: Asset | None
    colors: dict[str, Asset]
    menu: str = ""
    # Community previews are embedded in the XZP at a known byte range.
    thumbnail: tuple[int, int, str] | None = None


def media_catalog():
    source = Path(__file__).with_name("ui") / "media.catalog"
    doc = json.loads(source.read_text("utf-8"))
    result = []
    for row in doc["skins"]:
        asset = Asset(
            "repo/Skins/" + row["file"], doc["revision"], row["sha"], row["size"]
        )
        if (
            not MEDIA_SKIN.fullmatch(asset.path)
            or not SHA.fullmatch(asset.sha)
            or not SHA.fullmatch(asset.revision)
            or len(asset.name) > 42
            or asset.name.lower() == "default.xzp"
            or not 0 < asset.size <= 64 * 1024**2
            or not 0 < row["length"] <= 2 * 1024**2
            or row["offset"] < 0
            or row["offset"] + row["length"] > asset.size
            or row["rev"] != 1595
        ):
            raise ValueError(tr("Неверная запись каталога Aurora."))
        result.append(
            Palette(
                row["title"],
                None,
                {"": asset},
                row["menu"],
                (row["offset"], row["length"], row["preview"]),
            )
        )
    return result


def background_catalog():
    source = Path(__file__).with_name("ui") / "backgrounds.catalog"
    doc = json.loads(source.read_text("utf-8"))
    result = []
    for row in doc["images"]:
        asset = Asset(
            "repo/Backgrounds/" + row["file"], doc["revision"], row["sha"], row["size"]
        )
        if (
            not BACKGROUND.fullmatch(asset.path)
            or not SHA.fullmatch(asset.sha)
            or not SHA.fullmatch(asset.revision)
            or not 0 < asset.size <= 8 * 1024**2
        ):
            raise ValueError(tr("Неверная запись каталога фонов."))
        title = asset.name[:-4].replace("Assassins", "Assassin’s")
        result.append(Palette(title, asset, {}))
    return result


@dataclass(frozen=True)
class Background:
    name: str
    data: bytes


def prepare_background(data, title):
    """Render a fixed 16:9 JPEG without embedded metadata or the original filename."""
    if len(data) > 32 * 1024**2:
        raise ValueError(tr("Выбери файл до 32 МиБ."))
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP", "BMP")) as im:
            if im.width * im.height > 32_000_000 or max(im.size) > 16384:
                raise ValueError(
                    tr(
                        "Размер изображения превышает 32 Мп или 16 384 пикселя по стороне."
                    )
                )
            if getattr(im, "is_animated", False):
                raise ValueError(tr("Выбери статичную картинку."))
            im.draft("RGB", (1280, 720))
            image = ImageOps.exif_transpose(im)
            if "A" in image.getbands() or "transparency" in image.info:
                layer = image.convert("RGBA")
                image = Image.new("RGB", layer.size, "#10141c")
                image.paste(layer, mask=layer.getchannel("A"))
            frame = ImageOps.fit(
                image.convert("RGB"), (1280, 720), Image.Resampling.LANCZOS
            )
            output = BytesIO()
            frame.save(output, "JPEG", quality=92)
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError(
            tr("Не удалось прочитать картинку. Выбери JPG, PNG, WebP или BMP.")
        ) from exc
    payload = output.getvalue()
    slug = re.sub("[^A-Za-z0-9]+", " ", title).strip()[:26].rstrip() or "Wallpaper"
    suffix = hashlib.sha256(payload).hexdigest()[:8]
    return Background(f"{slug} - {suffix}.jpg", payload)


def asset_url(asset):
    base = (
        MEDIA_RAW
        if MEDIA_SKIN.fullmatch(asset.path) or BACKGROUND.fullmatch(asset.path)
        else RAW
    )
    return f"{base}/{asset.revision}/{quote(asset.path)}"


def media_preview(root, palette):
    asset = palette.colors[""]
    start, size, digest = palette.thumbnail
    cache = root / "previews" / (asset.sha + ".img")
    if cache.is_file() and cache.stat().st_size == size:
        data = cache.read_bytes()
        if hashlib.sha256(data).hexdigest() == digest:
            return data
    end = start + size - 1
    request = Request(
        asset_url(asset),
        headers={"Range": f"bytes={start}-{end}", "User-Agent": "Xbox360Monitor/1.0"},
    )
    with build_opener(NoRedirect).open(request, timeout=8) as response:
        if (
            response.status != 206
            or response.headers.get("Content-Range")
            != f"bytes {start}-{end}/{asset.size}"
        ):
            raise ValueError(tr("Нет частичного доступа к превью."))
        data = response.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(tr("Превью повреждено."))
    save(cache, data)
    return data


def parse_catalog(data):
    doc = json.loads(data)
    if (
        not isinstance(doc, dict)
        or doc.get("truncated")
        or not isinstance(doc.get("sha"), str)
        or not SHA.fullmatch(doc["sha"])
        or not isinstance(doc.get("tree"), list)
    ):
        raise ValueError(tr("Неполный каталог тем."))
    colors, images = {}, {}
    for item in doc["tree"]:
        if (
            not isinstance(item, dict)
            or item.get("type") != "blob"
            or item.get("mode") != "100644"
        ):
            continue
        path, size = str(item.get("path")), item.get("size")
        skin = SKIN.fullmatch(path)
        if not skin and not PREVIEW.fullmatch(path):
            continue
        if (
            len(path.split("/")[-1]) > 42
            or not isinstance(item.get("sha"), str)
            or not SHA.fullmatch(item["sha"])
            or type(size) is not int
            or not 0 < size <= (32 if skin else 5) * 1024**2
        ):
            continue
        asset = Asset(path, doc["sha"], item["sha"], size)
        if skin:
            palette, accent = skin.groups()
            colors.setdefault(palette, {})[accent] = asset
        else:
            images[path] = asset
    if not colors:
        raise ValueError(tr("Нет совместимых тем Aurora."))
    return [
        Palette(name, images.get(f"assets/{name.lower()}.webp"), colors[name])
        for name in sorted(colors)
    ]


def fetch(url, limit, progress=None):
    req = Request(url, headers={"User-Agent": "Xbox360Monitor/1.0"})
    data = bytearray()
    with build_opener(NoRedirect).open(req, timeout=12) as response:
        while block := response.read(65536):
            data.extend(block)
            if len(data) > limit:
                raise ValueError(tr("Превышен допустимый размер файла."))
            if progress:
                progress(tr("Загрузка на ПК"), len(data), limit)
    return bytes(data)


def catalog(root):
    cache = root / "catalog.json"
    try:
        data = fetch(TREE, CATALOG_LIMIT)
        palettes = parse_catalog(data)
    except WEB_ERRORS:
        try:
            if cache.is_file() and cache.stat().st_size <= CATALOG_LIMIT:
                return parse_catalog(cache.read_bytes()), tr("из кэша")
        except WEB_ERRORS:
            pass
        bundled = Path(__file__).with_name("ui") / "aurora.catalog"
        return parse_catalog(bundled.read_bytes()), tr("встроенный каталог")
    save(cache, data)
    return palettes, ""


def valid(asset, data):
    if len(data) != asset.size:
        return False
    # Git blob ID includes the object type and byte count.
    digest = hashlib.sha1(f"blob {len(data)}\0".encode(), usedforsecurity=False)
    digest.update(data)
    if digest.hexdigest() != asset.sha:
        return False
    if BACKGROUND.fullmatch(asset.path):
        return data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")
    if asset.name.endswith(".xzp"):
        return (
            data[:8] == b"XUIZ\0\0\0\1"
            and int.from_bytes(data[8:12], "big") == len(data)
            and "Aurora_Main.xur".encode("utf-16le") in data[: 256 * 1024]
        )
    return data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def download(root, asset, progress=None):
    path = root / asset.name
    if path.is_file() and path.stat().st_size == asset.size:
        data = path.read_bytes()
        if valid(asset, data):
            return data
    data = fetch(asset_url(asset), asset.size, progress)
    if not valid(asset, data):
        raise ValueError(tr("Формат, размер или контрольная сумма файла не совпадают."))
    save(path, data)
    return data


def existing(ftp, name):
    lines = []
    ftp.retrlines("LIST", lines.append)
    for entry, folder, _ in parse(lines):
        if entry.casefold() == name.casefold():
            if folder:
                raise ValueError(tr("На Xbox уже есть папка с таким именем."))
            return entry
    return None


def verify(ftp, name, data, progress):
    offset = 0

    def compare(block):
        nonlocal offset
        if data[offset : offset + len(block)] != block:
            raise ValueError(tr("Файл на Xbox отличается от копии на ПК."))
        offset += len(block)
        progress(tr("Сверка с Xbox"), offset, len(data))

    ftp.retrbinary("RETR " + name, compare, blocksize=65536)
    if offset != len(data):
        raise ValueError(tr("Файл на Xbox неполный."))


def deliver(settings, asset, data, progress):
    if (
        (
            not SKIN.fullmatch(asset.path)
            and not any(p.colors[""] == asset for p in media_catalog())
        )
        or len(asset.name) > 42
        or not valid(asset, data)
    ):
        raise ValueError(tr("Неверный пакет темы Aurora."))
    return _transfer(settings, SKINS, asset.name, data, progress)


def deliver_background(settings, picture, progress):
    if (
        not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9 ]{0,25} - [a-f0-9]{8}\.jpg", picture.name
        )
        or not picture.name.endswith(
            " - " + hashlib.sha256(picture.data).hexdigest()[:8] + ".jpg"
        )
        or len(picture.data) > 4 * 1024**2
    ):
        raise ValueError(tr("Неверный файл фона."))
    with Image.open(BytesIO(picture.data), formats=("JPEG",)) as image:
        if image.size != (1280, 720) or image.mode != "RGB":
            raise ValueError(tr("Нужен фон 1280 × 720."))
        image.load()
    return _transfer(settings, BACKGROUNDS, picture.name, picture.data, progress)


def _transfer(settings, directory, name, data, progress):
    temp = "xm-" + secrets.token_hex(12) + ".part"
    sent = 0

    def uploaded(block):
        nonlocal sent
        sent += len(block)
        progress(tr("Передача на Xbox"), sent, len(data))

    progress(tr("Подключение к Aurora"), 0, len(data))
    with connection(settings) as ftp:
        try:
            ftp.cwd(directory)
        except error_perm as exc:
            if directory != BACKGROUNDS or not str(exc).startswith("550"):
                raise
            ftp.cwd("/Game/User")
            ftp.mkd("Backgrounds")
            ftp.cwd(directory)
        current = existing(ftp, name)
        if current:
            verify(ftp, current, data, progress)
            return False
        if existing(ftp, temp):
            raise ValueError(tr("Занято временное имя. Повтори установку."))
        try:
            ftp.storbinary(
                "STOR " + temp, BytesIO(data), blocksize=65536, callback=uploaded
            )
            verify(ftp, temp, data, progress)
            if existing(ftp, name):
                raise ValueError(tr("Файл появился на Xbox во время передачи."))
            progress(tr("Завершение установки"), len(data), len(data))
            ftp.rename(temp, name)
        except FTP_ERRORS as error:
            # An interrupted data transfer can leave a pending reply on the control socket.
            ftp.close()
            try:
                with connection(settings) as cleanup:
                    cleanup.cwd(directory)
                    if existing(cleanup, temp):
                        cleanup.delete(temp)
            except FTP_ERRORS:
                raise ValueError(
                    tr("Проверь временный файл {0}/{1} на Xbox.", directory, temp)
                ) from error
            raise
    return True
