"""XboxUnity box art, Aurora RXEA encoding and delivery to a verified USB install."""

import hashlib
import json
import re
import struct
from array import array
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image

from aurora_info import read_limited
from catalog import MAX_DB, MAX_ROWS, catalog_db
from Xbox360 import connection, parse

EMPTY = b"RXEA" + struct.pack(">I", 1) + bytes(2040)
# A locally copied GOD container may have a language tag such as RUS.
# Keep the title hexadecimal and the filename a single ASCII component.
PACKAGE = re.compile(r"([0-9A-F]{8})_([0-9A-Z]{20,37})")
IMAGE_LIMIT = 5 * 1024 * 1024


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            name.replace(path)
        finally:
            name.unlink(missing_ok=True)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url, limit):
    req = Request(
        url,
        headers={"User-Agent": "Xbox360Monitor/1.0 (Linux; personal cover library)"},
    )
    with build_opener(NoRedirect).open(req, timeout=8) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Слишком большой ответ XboxUnity")
    return data


def candidates(title):
    rows = json.loads(fetch(f"https://xboxunity.net/api/Covers/{title}", 1024 * 1024))
    if not isinstance(rows, list):
        raise TypeError("Неверный ответ XboxUnity")
    choices = []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("titleid")).upper() != title:
            continue
        match = re.fullmatch(
            r"https?://assets\.xboxunity\.net/api/boxart/([0-9]{1,10})",
            str(row.get("url")),
        )
        if match:
            rating = str(row.get("rating"))
            choices.append(
                (
                    row.get("official") is True,
                    int(rating) if re.fullmatch("[0-9]{1,6}", rating) else 0,
                    match[1],
                )
            )
    choices.sort(key=lambda item: item[:2], reverse=True)
    return [
        f"https://assets.xboxunity.net/api/boxart/{item[2]}" for item in choices[:3]
    ]


def header():
    # Aurora GameCover slot, 900x600 DXT5 with a 1024x640 aligned surface.
    buf = bytearray(2048)
    struct.pack_into(">4s4I", buf, 0, b"RXEA", 1, 655360, 4, 0)
    struct.pack_into(">3I", buf, 148, 0, 655360, 0)
    struct.pack_into(
        ">13I",
        buf,
        160,
        3,
        1,
        0,
        0,
        0,
        0xFFFF0000,
        0xFFFF0000,
        (32 << 22) | 2,
        0x54,
        (599 << 13) | 899,
        0xD10,
        0,
        0xA00,
    )
    return bytes(buf)


HEADER = header()


def encode(image):
    stream = BytesIO()
    image.convert("RGBA").save(stream, format="DDS", pixel_format="DXT5")
    dds = stream.getvalue()
    if dds[84:88] != b"DXT5" or len(dds) != 128 + 900 * 600:
        raise ValueError("Не удалось создать DXT5")
    pixels = array("H", dds[128:])
    pixels.byteswap()
    blocks = pixels.tobytes()
    payload = bytearray(655360)
    for row in range(150):
        payload[row * 4096 : row * 4096 + 3600] = blocks[row * 3600 : (row + 1) * 3600]
    return HEADER + payload


def read_asset(path):
    with path.open("rb") as stream:
        data = stream.read(657409)
    if len(data) != 657408 or not data.startswith(HEADER) or not any(data[2048:]):
        raise ValueError("Ошибка формата обложки Aurora")
    return data


def check_covers(root, settings, titles, cancelled):
    """Compare local art to Aurora by title, independently of the USB outbox."""
    entries = {}
    with connection(settings) as ftp:
        data = read_limited(ftp, "/Game/Data/Databases", "content.db", MAX_DB)
        with catalog_db(data) as db:
            for n, (idx, value) in enumerate(
                db.execute(
                    "SELECT Id,TitleId FROM ContentItems LIMIT ?", (MAX_ROWS + 1,)
                )
            ):
                if n >= MAX_ROWS:
                    raise ValueError("Слишком много записей в каталоге Aurora.")
                if (
                    isinstance(value, int)
                    and isinstance(idx, int)
                    and 0 < idx <= 0xFFFFFFFF
                ):
                    title = f"{value & 0xFFFFFFFF:08X}"
                    entries.setdefault(title, []).append(idx)
        for title in titles:
            if cancelled():
                return
            if title not in entries:
                yield title, "Нет в каталоге"
                continue
            if len(entries[title]) != 1:
                yield title, "Несколько записей"
                continue
            idx = entries[title][0]
            folder = f"/Game/Data/GameData/{title}_{idx:08X}"
            data = read_limited(ftp, folder, f"GC{title}.asset", 4 * 1024 * 1024)
            if data == EMPTY:
                state = "Пустая обложка"
            elif not data:
                state = "Файл не прочитан"
            else:
                try:
                    local = read_asset(root / "covers" / "aurora" / (title + ".asset"))
                except (ValueError, OSError):
                    state = "Нет копии для сверки"
                else:
                    state = "Совпадает с ПК" if data == local else "Файл отличается"
            yield title, state


def prepare(root, title, online):
    if not re.fullmatch("[0-9A-F]{8}", title):
        raise ValueError("Неверный Title ID")
    asset = root / "aurora" / (title + ".asset")
    front = root / (title + ".jpg")
    png = root / (title + ".png")
    if asset.is_file() and (front.is_file() or png.is_file()):
        try:
            read_asset(asset)
            return "Готова"
        except ValueError:
            pass
    local = next(
        (
            p
            for p in (root / (title + "-full.png"), root / (title + "-full.jpg"))
            if p.is_file()
        ),
        None,
    )
    if not local and not online:
        return "Сеть отключена"
    sources = [local] if local else candidates(title)
    for source in sources:
        if not local and (root / "offline").exists():
            return "Сеть отключена"
        try:
            if local:
                with local.open("rb") as f:
                    raw = f.read(IMAGE_LIMIT + 1)
            else:
                raw = fetch(source, IMAGE_LIMIT)
            if len(raw) > IMAGE_LIMIT:
                continue
            with Image.open(BytesIO(raw), formats=("PNG", "JPEG")) as img:
                if (
                    max(img.size) > 4096
                    or img.height < 300
                    or not 1.4 <= img.width / img.height <= 1.6
                ):
                    continue
                image = img.convert("RGB").resize((900, 600), Image.Resampling.LANCZOS)
            break
        except (OSError, ValueError, Image.DecompressionBombError, HTTPException):
            continue
    else:
        return "Нет обложки" if not sources else "Ошибка обложки"
    save(asset, encode(image))
    if not front.exists() and not png.exists():
        stream = BytesIO()
        image.crop((465, 0, 900, 600)).save(stream, format="JPEG", quality=94)
        save(front, stream.getvalue())
    return "Готова"


def installation(data, title, container):
    target = f"/content/games_freebot/{title}/00007000".casefold()
    with catalog_db(data) as db:
        rows = db.execute(
            """SELECT Id,Directory FROM ContentItems
            WHERE (TitleId & 4294967295)=? AND Executable=? COLLATE NOCASE LIMIT 100""",
            (int(title, 16), container),
        ).fetchall()
    ids = [
        i
        for i, path in rows
        if isinstance(i, int)
        and 0 < i <= 0xFFFFFFFF
        and isinstance(path, str)
        and path.replace(chr(92), "/").rstrip("/").casefold() == target
    ]
    if len(rows) < 100 and len(ids) == 1:
        return f"{title}_{ids[0]:08X}"


def current(ftp, name):
    lines = []
    ftp.retrlines("LIST", lines.append)
    entries = parse(lines)
    # Unknown or truncated directory listings cannot establish absence.
    if (
        not entries
        or any(not size.isdecimal() for _, is_dir, size in entries if not is_dir)
        or any(
            not line.startswith(("-", "d")) or len(line.split(None, 8)) != 9
            for line in lines
        )
    ):
        raise ValueError("Не удалось проверить папку обложки")
    names = [(n, s) for n, _, s in entries if n.casefold() == name.casefold()]
    if not names:
        if not any(
            not folder and n.upper().endswith(name[2:].upper())
            for n, folder, _ in entries
        ):
            raise ValueError("Нет файлов игры в GameData")
        return None
    if names != [(name, "2048")]:
        return "exists"
    stream = BytesIO()

    def append(block):
        if stream.tell() + len(block) > 2048:
            raise ValueError("Размер обложки изменился")
        stream.write(block)

    ftp.retrbinary("RETR " + name, append)
    return EMPTY if stream.getvalue() == EMPTY else "exists"


def deliver(root, settings, key, digest):
    match = PACKAGE.fullmatch(key)
    if not match or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Неверный контейнер")
    title, container = match.groups()
    payload = read_asset(root / "covers" / "aurora" / (title + ".asset"))
    with connection(settings) as ftp:
        data = read_limited(ftp, "/Game/Data/Databases", "content.db", MAX_DB)
        folder = installation(data, title, container)
        if not folder:
            return "Жду сканирования Aurora", False
        usb = f"/Usb0/Content/GAMES_FREEBOT/{title}/00007000"
        game = read_limited(ftp, usb, container, 1024 * 1024)
        if not game or hashlib.sha256(game).hexdigest() != digest:
            return "Жду игру на USB", False
        path = "/Game/Data/GameData/" + folder
        name = "GC" + title + ".asset"
        ftp.cwd(path)
        old = current(ftp, name)
        if old == "exists":
            return "Уже есть на Xbox", True
        if old == EMPTY:
            backup = root / "cover-backups" / settings[0] / (folder + ".asset")
            if not backup.exists():
                save(backup, EMPTY)
            if backup.read_bytes() != EMPTY:
                raise ValueError("Проверь резервную копию")
        if current(ftp, name) != old:
            return "Обложка изменилась", False
        ftp.storbinary("STOR " + name, BytesIO(payload), blocksize=32768)
        if read_limited(ftp, path, name, len(payload)) != payload:
            raise ValueError("Не удалось подтвердить запись обложки")
    return "Передана на Xbox", True
