"""XMBridge v1 disk snapshots. No external ports, paths or executable commands."""

import ftplib
import secrets
import struct
import time
from dataclasses import dataclass
from io import BytesIO

from console_scan import absolute, listing, nothing
from i18n import tr
from Xbox360 import connection

FOLDER = ("Hdd1", "XMBridge")
DRIVES = ("Hdd1", "Usb0", "Usb1", "Usb2")
REQUEST = struct.Struct(">4s16s")
HEADER = struct.Struct(">4s16sI")
VOLUME = struct.Struct(">IIQQ")
SIZE = HEADER.size + VOLUME.size * len(DRIVES) + 16


@dataclass(frozen=True)
class Snapshot:
    sequence: int
    disks: dict[str, tuple[int, int]]
    errors: dict[str, str]

    def capacity(self, drive):
        name = next((n for n in DRIVES if n.lower() == drive.lower()), None)
        if name not in self.disks:
            raise ValueError(self.errors.get(name, tr("Нет данных для ") + drive))
        return self.disks[name]


def decode(data, token):
    if len(data) != SIZE:
        raise ValueError(tr("Неполный ответ XMBridge."))
    tag, echoed, sequence = HEADER.unpack_from(data)
    if tag != b"XMR1":
        raise ValueError(tr("Неизвестный формат ответа XMBridge."))
    # A previous request or a concurrent write must never authorize a transfer.
    if token != echoed or token != data[-16:]:
        return None
    disks, errors = {}, {}
    for i, name in enumerate(DRIVES):
        code, unit, total, free = VOLUME.unpack_from(
            data, HEADER.size + i * VOLUME.size
        )
        if code:
            errors[name] = tr("Статус диска 0x{0}", f"{code:08X}")
        elif (
            unit < 512
            or unit > 2**24
            or unit & (unit - 1)
            or total == 0
            or free > total
            or total * unit >= 2**63
        ):
            errors[name] = tr("Некорректный объём диска")
        else:
            disks[name] = total * unit, free * unit
    return Snapshot(sequence, disks, errors)


def read_file(ftp, name, size):
    data = bytearray()

    def block(chunk):
        if len(data) + len(chunk) > size:
            raise ValueError(tr("Неверный размер файла XMBridge."))
        data.extend(chunk)

    ftp.retrbinary("RETR " + absolute((*FOLDER, name)), block, blocksize=512)
    if len(data) != size:
        raise ValueError(tr("Неполный файл XMBridge."))
    return bytes(data)


def query(ftp, check=nothing, *, timeout=6.0):
    check()
    try:
        rows = listing(ftp, FOLDER)
    except ftplib.error_perm as exc:
        raise ValueError(
            tr("Папка Hdd1/XMBridge недоступна. Проверь установку плагина.")
        ) from exc
    if (
        rows.get("request.bin") != ("request.bin", REQUEST.size)
        or rows.get("status.bin") != ("status.bin", SIZE)
        or read_file(ftp, "request.bin", REQUEST.size)[:4] != b"XMQ1"
        or read_file(ftp, "status.bin", SIZE)[:4] != b"XMR1"
    ):
        raise ValueError(tr("Нужны служебные файлы XMBridge v1. Запрос не записан."))
    token = secrets.token_bytes(16)
    check()
    ftp.storbinary(
        "STOR " + absolute((*FOLDER, "request.bin")),
        BytesIO(REQUEST.pack(b"XMQ1", token)),
    )
    deadline = time.monotonic() + timeout
    while True:
        check()
        result = decode(read_file(ftp, "status.bin", SIZE), token)
        if result is not None:
            return result
        if time.monotonic() >= deadline:
            raise ValueError(
                tr(
                    "Нет свежего ответа XMBridge. Проверь загрузку плагина в DashLaunch."
                )
            )
        time.sleep(0.25)


def probe(settings, progress=nothing, check=nothing):
    progress(tr("Ожидание ответа XMBridge…"))
    with connection(settings) as ftp:
        return query(ftp, check)
