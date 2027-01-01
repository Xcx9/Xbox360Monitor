"""Install only the two monitor components over Aurora FTP."""

import re
import secrets
import struct
import sys
from io import BytesIO
from pathlib import Path

import bridge_client
from console_scan import DRIVE, absolute, listing, safe
from i18n import tr
from Xbox360 import connection
from xmbridge.package import validate

LIMIT = 1024 * 1024


def bundled():
    root = (
        Path(sys.executable).parent
        if getattr(sys, "frozen", False)
        else Path(__file__).parent / "aurora"
    )
    return {
        name: (root / "XMStore" / name).read_bytes()
        for name in ("Main.lua", "icon.png")
    }


def bridge_files(path):
    with open(path, "rb") as stream:
        data = stream.read(LIMIT + 1)
    try:
        if len(data) > LIMIT:
            raise ValueError()
        validate(data, 0x91500000)
    except (ValueError, KeyError, struct.error) as error:
        raise ValueError(tr("Неверный формат XMBridge или адрес загрузки.")) from error
    return {
        "XMBridge.xex": data,
        "request.bin": b"XMQ1" + bytes(16),
        "status.bin": b"XMR1" + bytes(132),
    }


def location(root):
    parts = tuple(safe(p) for p in root.strip().strip("/").split("/"))
    if len(parts) < 2 or not DRIVE.fullmatch(parts[0]):
        raise ValueError(tr("Укажи папку Aurora, например /Hdd1/Aurora."))
    return parts + ("User", "Scripts", "Utility", "XMStore")


def read(ftp, path, size):
    buf = bytearray()

    def append(block):
        if len(buf) + len(block) > size:
            raise ValueError(tr("Размер файла изменился."))
        buf.extend(block)

    if not 0 <= size <= LIMIT:
        raise ValueError(tr("Недопустимый размер файла плагина."))
    ftp.retrbinary("RETR " + absolute(path), append)
    if len(buf) != size:
        raise ValueError(tr("Размер файла изменился."))
    return bytes(buf)


def version(data):
    match = re.search(rb"(?m)^scriptVersion\s*=\s*(\d{1,8})\s*$", data)
    return int(match[1]) if match else None


def inspect_store(ftp, dest, files):
    rows = listing(ftp, dest)
    if rows.keys() - {"main.lua", "icon.png"}:
        raise ValueError(
            tr("В XMStore есть дополнительные файлы. Проверь папку вручную.")
        )
    current = {
        key: read(ftp, dest + (name,), size) for key, (name, size) in rows.items()
    }
    old = version(current.get("main.lua", b""))
    new = version(files["Main.lua"])
    if all(current.get(k.lower()) == v for k, v in files.items()):
        return tr("Установлен XMStore v{0}. Файлы совпадают с комплектом.", new), False
    if old and old > new:
        return tr(
            "На Xbox версия {0}, в комплекте {1}. Понижение отключено.", old, new
        ), False
    if old and old < new:
        return tr("На Xbox версия {0}. Доступна версия {1}.", old, new), True
    return tr("Файлы отличаются или неполны. Можно восстановить v{0}.", new), True


def deploy(ftp, dest, files, replace=False):
    # Stage outside Utility so Aurora does not list backups as duplicate scripts.
    parent = dest[:-1] if dest == bridge_client.FOLDER else dest[:-3]
    suffix = secrets.token_hex(5)
    temp = parent + ("XM-new-" + suffix,)
    backup = parent + ("XM-old-" + suffix,)
    rows = listing(ftp, parent)
    if any(p[-1].casefold() in rows for p in (temp, backup)):
        raise ValueError(tr("Временная папка уже существует."))
    ftp.mkd(absolute(temp))
    for name, data in files.items():
        path = temp + (name,)
        ftp.storbinary("STOR " + absolute(path), BytesIO(data))
        if read(ftp, path, len(data)) != data:
            raise ValueError(tr("Проверка копии не прошла. Исходная папка сохранена."))
    ftp.cwd("/")
    if replace:
        if not inspect_store(ftp, dest, files)[1]:
            raise ValueError(tr("Состав изменился. Повтори сканирование."))
        ftp.cwd("/")
        ftp.rename(absolute(dest), absolute(backup))
    try:
        if dest[-1].casefold() in listing(ftp, dest[:-1]):
            raise ValueError(tr("Папка уже существует. Перезапись отменена."))
        ftp.cwd("/")
        ftp.rename(absolute(temp), absolute(dest))
    except Exception:
        if replace:
            try:
                if dest[-1].casefold() not in listing(ftp, dest[:-1]):
                    ftp.cwd("/")
                    ftp.rename(absolute(backup), absolute(dest))
            finally:
                if backup[-1].casefold() in listing(ftp, parent):
                    raise ValueError(
                        tr("Восстанови старую папку из {0}.", absolute(backup))
                    )
        raise
    return tr("Копия прежней версии в {0}.", absolute(backup)) if replace else ""


def operate(settings, dest, install=False, reference=None):
    bridge = dest == bridge_client.FOLDER
    files = reference if bridge else bundled()
    with connection(settings) as ftp:
        if not bridge:
            root = dest[:-4]
            if listing(ftp, root).get("aurora.xex", ("", -1))[1] < 0:
                raise ValueError(tr("В выбранной папке нет Aurora.xex."))
            for end in range(len(root), len(dest) - 1):
                if dest[end].casefold() not in listing(ftp, dest[:end]):
                    if not install:
                        return tr("Не установлен.")
                    ftp.mkd(absolute(dest[: end + 1]))
        exists = dest[-1].casefold() in listing(ftp, dest[:-1])
        if exists and bridge:
            if install:
                return tr("XMBridge уже существует. Автоматическая замена отключена.")
            row = listing(ftp, dest).get("xmbridge.xex")
            status = tr("Файл XMBridge.xex отсутствует.")
            if row:
                status = tr(
                    "Версия сборки неизвестна. Выбери эталонный XEX для сравнения."
                )
                if files:
                    same = read(ftp, dest + (row[0],), row[1]) == files["XMBridge.xex"]
                    status = (
                        tr("XEX совпадает с выбранным файлом.")
                        if same
                        else tr("XEX отличается от выбранного файла.")
                    )
            try:
                reply = bridge_client.query(ftp)
                return tr(
                    "Работает · протокол 1 · ответ №{0}. {1}", reply.sequence, status
                )
            except ValueError as exc:
                return f"{status} {exc}"
        if exists:
            result, allowed = inspect_store(ftp, dest, files)
            if not install or not allowed:
                return result
        if not install:
            return tr("Не установлен.")
        if not files:
            raise ValueError(tr("Выбери собранный XMBridge.xex."))
        backup = deploy(ftp, dest, files, exists)
        if bridge:
            return tr("Файлы проверены. Модуль ещё нужно подключить в DashLaunch.")
        return tr(
            "XMStore v{0} установлен. Перезапусти Aurora. {1}",
            version(files["Main.lua"]),
            backup,
        )
