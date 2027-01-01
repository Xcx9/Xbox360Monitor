"""XboxUnity art, Aurora RXEA encoding, console inventory and USB delivery."""

import ftplib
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
from uuid import uuid4

from PIL import Image

from aurora_info import read_limited
from catalog import MAX_DB, MAX_ROWS, catalog_db
from i18n import tr
from store import xex_ids
from Xbox360 import connection, parse

EMPTY = b"RXEA" + struct.pack(">I", 1) + bytes(2040)
# A locally copied GOD container may have a language tag such as RUS.
# Keep the title hexadecimal and the filename a single ASCII component.
# XEX jobs use the Media ID instead of a GOD container filename.
PACKAGE = re.compile(r"([0-9A-F]{8})_([0-9A-Z]{20,37}|XEX[0-9A-F]{8})")
XEX_KEY = re.compile(r"[0-9A-F]{8}_XEX[0-9A-F]{8}")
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
        raise ValueError(tr("Слишком большой ответ XboxUnity"))
    return data


def candidates(title):
    rows = json.loads(fetch(f"https://xboxunity.net/api/Covers/{title}", 1024 * 1024))
    if not isinstance(rows, list):
        raise TypeError(tr("Неверный ответ XboxUnity"))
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

# A partially downloaded JPEG in Aurora can leave the rest of the DXT5
# surface filled with this exact 4x4 pattern. Never infer damage from colour
# alone. Compare only the visible 225 blocks per row, excluding GPU padding.
GRAY_ROW = bytes.fromhex("ffff00000000000084107befbaaaaeaa") * 225


def known_header(data):
    if data.startswith(HEADER):
        return True
    if len(data) < len(HEADER) or not data.startswith(HEADER[:28]):
        return False
    # Native Aurora can leave a consecutive table of 25 addresses in
    # otherwise empty descriptor fields. Require the exact 64-byte stride.
    h = bytearray(data[:2048])
    start = struct.unpack_from(">I", h, 28)[0]
    if not start or start % 4:
        return False
    for i in range(25):
        offset = 28 + i * 64
        if struct.unpack_from(">I", h, offset)[0] != start + i * 64:
            return False
        struct.pack_into(">I", h, offset, 0)
    return h == HEADER


def damaged_surface(data):
    # Require at least half the image to end in identical filler rows.
    # A legitimate blank margin, black background or a grey design is not
    # enough. Zero-filled blocks also occur after an interrupted transfer.
    last = 2048 + 149 * 4096
    row = data[last : last + 3600]
    return row in (GRAY_ROW, bytes(3600)) and all(
        data[i : i + 3600] == row for i in range(2048 + 75 * 4096, last, 4096)
    )


def encode(image):
    stream = BytesIO()
    image.convert("RGBA").save(stream, format="DDS", pixel_format="DXT5")
    dds = stream.getvalue()
    if dds[84:88] != b"DXT5" or len(dds) != 128 + 900 * 600:
        raise ValueError(tr("Не удалось создать DXT5"))
    pixels = array("H", dds[128:])
    pixels.byteswap()
    blocks = pixels.tobytes()
    payload = bytearray(655360)
    for row in range(150):
        payload[row * 4096 : row * 4096 + 3600] = blocks[row * 3600 : (row + 1) * 3600]
    return HEADER + payload


def valid_asset(data):
    # Exclude row padding and the ten unused GPU rows.
    return (
        len(data) == 657408
        and data.startswith(HEADER)
        and not damaged_surface(data)
        and any(
            any(data[2048 + row * 4096 : 2048 + row * 4096 + 3600])
            for row in range(150)
        )
    )


def read_asset(path):
    with path.open("rb") as stream:
        data = stream.read(657409)
    if not valid_asset(data):
        raise ValueError(tr("Ошибка формата обложки Aurora"))
    return data


def cover_state(data):
    """Only recognize damaged layouts whose expected size is known."""
    if data is None or data == EMPTY:
        return tr("Пустая обложка")
    if data == b"" or (
        len(data) >= 12 and len(data) < 2048 and HEADER.startswith(data)
    ):
        return tr("Неполная обложка")
    if len(data) <= 657408 and known_header(data):
        if len(data) == 657408 and not damaged_surface(data):
            return tr("Уже есть на Xbox")
        return tr("Неполная обложка")
    return tr("Другой формат · пропущено")


def inspect_cover(ftp, name):
    """A failed or short read is not evidence that the file itself is truncated."""
    lines = []
    ftp.retrlines("LIST", lines.append)
    if not lines or any(
        not line.startswith(("-", "d"))
        or len(line.split(None, 8)) != 9
        or not line.split(None, 8)[4].isdecimal()
        for line in lines
    ):
        raise ValueError(tr("Не удалось проверить папку обложки"))
    entries = [
        (line.split(None, 8)[8], line[0], int(line.split(None, 8)[4])) for line in lines
    ]
    matches = [row for row in entries if row[0].casefold() == name.casefold()]
    if not matches:
        if not any(
            k == "-" and n.upper().endswith(name[2:].upper()) for n, k, _ in entries
        ):
            raise ValueError(tr("Нет файлов игры в GameData"))
        return None
    if len(matches) != 1 or matches[0][:2] != (name, "-"):
        raise ValueError(tr("Не удалось проверить папку обложки"))
    size = matches[0][2]
    if size > 4 * 1024**2:
        raise ValueError(tr("Не удалось проверить папку обложки"))
    data = bytearray()

    def append(block):
        if len(data) + len(block) > size:
            raise ValueError(tr("Размер обложки изменился"))
        data.extend(block)

    ftp.retrbinary("RETR " + name, append)
    if len(data) != size:
        raise ValueError(tr("Размер обложки изменился"))
    return bytes(data)


def sync_cover(
    ftp,
    root,
    ip,
    title,
    idx,
    repair,
    online,
    cancelled,
    *,
    damaged_only=False,
    replace=False,
):
    folder = f"{title}_{idx:08X}"
    path = "/Game/Data/GameData/" + folder
    name = f"GC{title}.asset"
    ftp.cwd(path)
    old = inspect_cover(ftp, name)
    state = cover_state(old)
    if damaged_only and state != tr("Неполная обложка"):
        return state
    if not repair or (
        not replace and state not in (tr("Пустая обложка"), tr("Неполная обложка"))
    ):
        return state
    if cancelled():
        return state
    try:
        result = prepare(root / "covers", title, online)
        if result != tr("Готова"):
            return result
        payload = read_asset(root / "covers" / "aurora" / (title + ".asset"))
    except (
        OSError,
        ValueError,
        HTTPException,
        Image.DecompressionBombError,
        TypeError,
        RecursionError,
    ):
        return tr("Ошибка обложки")
    if cancelled():
        return state
    if old is not None:
        key = hashlib.sha256(old).hexdigest()
        backup = root / "cover-backups" / ip / f"{folder}-{key}.asset"
        if not backup.exists():
            save(backup, old)
        if backup.read_bytes() != old:
            raise ValueError(tr("Проверь резервную копию"))

    # Verify a temporary upload first. Do not truncate the active file on STOR.
    token = uuid4().hex[:16]
    temp, previous = f"xm-{token}.tmp", f"xm-{token}.bak"
    ftp.cwd(path)
    try:
        ftp.storbinary("STOR " + temp, BytesIO(payload), blocksize=32768)
        if read_limited(ftp, path, temp, len(payload)) != payload:
            raise ValueError(tr("Не удалось подтвердить запись обложки"))
        if cancelled():
            return state
        if inspect_cover(ftp, name) != old:
            return tr("Обложка изменилась")
        if cancelled():
            return state
        if old is not None:
            ftp.rename(name, previous)
        try:
            ftp.rename(temp, name)
            temp = None
        except ftplib.all_errors:
            if old is not None:
                ftp.rename(previous, name)
            raise
        if read_limited(ftp, path, name, len(payload)) != payload:
            # Keep the new and previous copies until their state can be
            # confirmed. Never remove an unrecognized file on a failed read.
            raise ValueError(tr("Не удалось подтвердить запись обложки"))
        if old is not None:
            ftp.delete(previous)
        return tr("Передана на Xbox")
    finally:
        if temp:
            try:
                ftp.delete(temp)
            except ftplib.error_perm:
                pass


def check_covers(
    root,
    settings,
    titles,
    cancelled,
    xex=None,
    *,
    repair=False,
    online=False,
    names=None,
    damaged_only=False,
    replacement=None,
):
    """None selects Aurora inventory. Explicit title lists retain legacy read-only checks."""
    if replacement is not None and (
        damaged_only
        or not repair
        or titles is not None
        or not re.fullmatch(r"[0-9A-F]{8}", replacement)
        or replacement in ("00000000", "FFFFFFFF")
        or replacement.startswith("FFFE")
    ):
        raise ValueError(tr("Неверный Title ID"))
    console = titles is None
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
                    raise ValueError(tr("Слишком много записей в каталоге Aurora."))
                if (
                    isinstance(value, int)
                    and -2147483648 <= value <= 0xFFFFFFFF
                    and isinstance(idx, int)
                    and 0 < idx <= 0xFFFFFFFF
                ):
                    title = f"{value & 0xFFFFFFFF:08X}"
                    entries.setdefault(title, []).append(idx)
            if xex is not None:
                columns = {
                    r[1].lower() for r in db.execute("PRAGMA table_info(ContentItems)")
                }
                if {"mediaid", "executable", "directory"} <= columns:
                    for value, media, path in db.execute(
                        "SELECT TitleId,MediaId,Directory FROM ContentItems WHERE Executable='default.xex' COLLATE NOCASE"
                    ):
                        if not isinstance(value, int) or not isinstance(media, int):
                            continue
                        title = f"{value & 0xFFFFFFFF:08X}"
                        if len(entries.get(title, ())) == 1 and xex_folder_matches(
                            path, title
                        ):
                            xex[title] = f"{title}_XEX{media & 0xFFFFFFFF:08X}"
                if not console:
                    titles = list(dict.fromkeys([*titles, *xex]))
            if console:
                titles = [
                    t
                    for t in entries
                    if t not in ("00000000", "FFFFFFFF") and not t.startswith("FFFE")
                ]
                if names is not None and any(
                    row[1].lower() == "titlename"
                    for row in db.execute("PRAGMA table_info(ContentItems)")
                ):
                    for tid, label in db.execute(
                        "SELECT TitleId,TitleName FROM ContentItems LIMIT ?",
                        (MAX_ROWS,),
                    ):
                        if (
                            isinstance(tid, int)
                            and isinstance(label, str)
                            and label.strip()
                        ):
                            names[f"{tid & 0xFFFFFFFF:08X}"] = label.strip()[:180]
        if replacement is not None:
            titles = [replacement]
        for title in titles:
            if cancelled():
                return
            if title not in entries:
                yield title, tr("Нет в каталоге")
                continue
            if len(entries[title]) != 1:
                yield title, tr("Несколько записей")
                continue
            idx = entries[title][0]
            if console:
                try:
                    state = sync_cover(
                        ftp,
                        root,
                        settings[0],
                        title,
                        idx,
                        repair,
                        online,
                        cancelled,
                        damaged_only=damaged_only,
                        replace=title == replacement,
                    )
                except (ValueError, ftplib.error_perm):
                    state = tr("Файл не прочитан")
                if cancelled():
                    return
                yield title, state
                continue
            folder = f"/Game/Data/GameData/{title}_{idx:08X}"
            data = read_limited(ftp, folder, f"GC{title}.asset", 4 * 1024 * 1024)
            if data == EMPTY:
                state = tr("Пустая обложка")
            elif not data:
                state = tr("Файл не прочитан")
            else:
                try:
                    local = read_asset(root / "covers" / "aurora" / (title + ".asset"))
                except (ValueError, OSError):
                    state = tr("Нет копии для сверки")
                else:
                    state = (
                        tr("Совпадает с ПК") if data == local else tr("Файл отличается")
                    )
            yield title, state


def prepare(root, title, online, progress=None):
    if not re.fullmatch("[0-9A-F]{8}", title):
        raise ValueError(tr("Неверный Title ID"))
    asset = root / "aurora" / (title + ".asset")
    front = root / (title + ".jpg")
    png = root / (title + ".png")
    if asset.is_file() and (front.is_file() or png.is_file()):
        try:
            read_asset(asset)
            return tr("Готова")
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
        return tr("Сеть отключена")
    if progress:
        progress(tr("Читаю разворот") if local else tr("Поиск в XboxUnity"))
    sources = [local] if local else candidates(title)
    for source in sources:
        if not local and (root / "offline").exists():
            return tr("Сеть отключена")
        try:
            if local:
                with local.open("rb") as f:
                    raw = f.read(IMAGE_LIMIT + 1)
            else:
                if progress:
                    progress(tr("Скачиваю на ПК"))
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
        return tr("Нет обложки") if not sources else tr("Ошибка обложки")
    if progress:
        progress(tr("Создаю файл Aurora"))
    payload = encode(image)
    if not valid_asset(payload):
        return tr("Ошибка обложки")
    save(asset, payload)
    if not front.exists() and not png.exists():
        stream = BytesIO()
        image.crop((465, 0, 900, 600)).save(stream, format="JPEG", quality=94)
        save(front, stream.getvalue())
    return tr("Готова")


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


def xex_folder_matches(path, title):
    if not isinstance(path, str):
        return False
    path = path.replace(chr(92), "/").rstrip("/")
    root = "/Content/GAMES_FREEBOT/"
    if not path.casefold().startswith(root.casefold()):
        return False
    suffix = path[len(root) :]
    if suffix.casefold() == f"{title}/XEX".casefold():
        return True
    if (
        not re.fullmatch(r"[^/\\:\x00-\x1f]{1,42}", suffix)
        or suffix in (".", "..")
        or suffix.endswith((".", " "))
    ):
        return False
    # Also accept an older single game folder without a title suffix.
    tagged = re.search(r"\[([a-fA-F0-9]{8})\]$", suffix)
    return not tagged or tagged[1].upper() == title


def xex_location(data, title, media):
    """Match the particular edition, never a GOD entry with the same title."""
    with catalog_db(data) as db:
        rows = db.execute(
            """SELECT Id,Directory,Executable FROM ContentItems
            WHERE (TitleId & 4294967295)=? AND (MediaId & 4294967295)=?
              AND Executable='default.xex' COLLATE NOCASE LIMIT 2""",
            (int(title, 16), int(media, 16)),
        ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError(tr("Несколько записей XEX"))
    idx, path, exe = rows[0]
    if not isinstance(idx, int) or not 0 < idx <= 0xFFFFFFFF:
        raise ValueError(tr("Неверная запись XEX"))
    if not xex_folder_matches(path, title):
        raise ValueError(tr("Другой путь XEX"))
    return f"{title}_{idx:08X}", "/Usb0" + path.replace(chr(92), "/").rstrip("/"), exe


def remote_xex_digest(ftp, location, key, progress):
    """Hash the launch file as it arrives, retaining only a bounded header."""
    _, directory, executable = location
    sha = hashlib.sha256()
    header = bytearray()
    count = 0

    def block(chunk):
        nonlocal count
        old = count
        count += len(chunk)
        if count > 0xFFFFFFFF:
            raise ValueError(tr("Превышен размер файла XEX"))
        if len(header) < 1024**2:
            header.extend(chunk[: 1024**2 - len(header)])
        sha.update(chunk)
        if progress and count // (2**20) != old // (2**20):
            progress(tr("Сверяю XEX · {0} МиБ", count // 2**20))

    try:
        ftp.cwd(directory)
        ftp.retrbinary("RETR " + executable, block, blocksize=65536)
    except ftplib.error_perm:
        return None
    title, media = xex_ids(BytesIO(header), count)
    if f"{title}_XEX{media}" != key:
        raise ValueError(tr("Другое издание XEX"))
    return sha.hexdigest()


def installed_xex_digest(settings, key, progress):
    """Read-only baseline for a manually selected Xbox-only installation."""
    with connection(settings) as ftp:
        data = read_limited(ftp, "/Game/Data/Databases", "content.db", MAX_DB)
        location = xex_location(data, key[:8], key[12:])
        if not location:
            raise ValueError(tr("Обнови список игр в Aurora и повтори сверку."))
        digest = remote_xex_digest(ftp, location, key, progress)
        if not digest:
            raise ValueError(tr("Не удалось прочитать default.xex на Usb0."))
        return digest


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
        raise ValueError(tr("Не удалось проверить папку обложки"))
    names = [(n, s) for n, _, s in entries if n.casefold() == name.casefold()]
    if not names:
        if not any(
            not folder and n.upper().endswith(name[2:].upper())
            for n, folder, _ in entries
        ):
            raise ValueError(tr("Нет файлов игры в GameData"))
        return None
    if names != [(name, "2048")]:
        return "exists"
    stream = BytesIO()

    def append(block):
        if stream.tell() + len(block) > 2048:
            raise ValueError(tr("Размер обложки изменился"))
        stream.write(block)

    ftp.retrbinary("RETR " + name, append)
    return EMPTY if stream.getvalue() == EMPTY else "exists"


def deliver(root, settings, key, digest, progress=None):
    match = PACKAGE.fullmatch(key)
    if not match or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError(tr("Неверный контейнер"))
    title, container = match.groups()
    payload = read_asset(root / "covers" / "aurora" / (title + ".asset"))
    with connection(settings) as ftp:
        data = read_limited(ftp, "/Game/Data/Databases", "content.db", MAX_DB)
        if progress:
            progress(tr("Проверяю каталог Aurora"))
        if XEX_KEY.fullmatch(key):
            location = xex_location(data, title, container[3:])
            if not location:
                return tr("Жду сканирования Aurora"), False
            folder = location[0]
            if progress:
                progress(tr("Проверяю default.xex"))
            actual = remote_xex_digest(ftp, location, key, progress)
            if actual is None:
                return tr("Жду XEX на USB"), False
            if actual != digest:
                raise ValueError(tr("Копия XEX отличается"))
        else:
            folder = installation(data, title, container)
            if not folder:
                return tr("Жду сканирования Aurora"), False
            usb = f"/Usb0/Content/GAMES_FREEBOT/{title}/00007000"
            if progress:
                progress(tr("Проверяю игру на USB"))
            game = read_limited(ftp, usb, container, 1024 * 1024)
            if not game or hashlib.sha256(game).hexdigest() != digest:
                return tr("Жду игру на USB"), False
        path = "/Game/Data/GameData/" + folder
        name = "GC" + title + ".asset"
        ftp.cwd(path)
        old = current(ftp, name)
        if old == "exists":
            return tr("Уже есть на Xbox"), True
        if old == EMPTY:
            backup = root / "cover-backups" / settings[0] / (folder + ".asset")
            if not backup.exists():
                save(backup, EMPTY)
            if backup.read_bytes() != EMPTY:
                raise ValueError(tr("Проверь резервную копию"))
        if current(ftp, name) != old:
            return tr("Обложка изменилась"), False
        sent = 0

        def uploaded(block):
            nonlocal sent
            sent += len(block)
            if progress:
                progress(tr("Отправляю на Xbox · {0}%", sent * 100 // len(payload)))

        if progress:
            progress(tr("Отправляю на Xbox · 0%"))
        ftp.storbinary(
            "STOR " + name, BytesIO(payload), blocksize=32768, callback=uploaded
        )
        if progress:
            progress(tr("Проверяю запись на Xbox"))
        if read_limited(ftp, path, name, len(payload)) != payload:
            raise ValueError(tr("Не удалось подтвердить запись обложки"))
    return tr("Передана на Xbox"), True
