"""Drive accounting and verified Xbox-to-Xbox transfers via the PC's FTP client."""

import ftplib
import hashlib
import re
import shutil
import socket
import tempfile
import time
from dataclasses import dataclass, replace
from uuid import uuid4

import bridge_client
from console_config import address
from console_scan import (
    CHANGED,
    DRIVE,
    PUBLIC,
    Item,
    absolute,
    listing,
    nothing,
    scan,
    snapshot,
)
from console_trash import allowed, recheck, stage, verify_contents
from i18n import tr
from usb_install import safe_name, validate_game_folder
from Xbox360 import FTP_ERRORS, connection

GAMES = tr("Игры")
SAVES = tr("Сохранения")
TRASH = tr("Корзина")
TEMP = tr("Временные")
OTHER = tr("Прочее")
FREE = tr("Свободно")


def category(item):
    return item.kind if item.kind in ("DLC", "TU") else GAMES


@dataclass
class Disk:
    name: str
    items: list[Item]
    extra: dict[str, int]
    capacity: tuple[int, int] | None = None
    provider: str = ""

    def usage(self):
        sizes = dict.fromkeys((GAMES, "DLC", "TU", SAVES, TRASH, TEMP), 0)
        sizes.update(self.extra)
        for item in self.items:
            sizes[category(item)] += item.size
        if self.capacity:
            total, free = self.capacity
            sizes[OTHER] = max(0, total - free - sum(sizes.values()))
            sizes[FREE] = free
        return sizes


def space(ip, drive):
    """XBDM drivefreespace returns pairs of unsigned DWORDs."""
    if not DRIVE.fullmatch(drive):
        raise ValueError(tr("Неизвестный диск."))
    with (
        socket.create_connection((address(ip), 730), timeout=2) as sock,
        sock.makefile("rb") as stream,
    ):
        if not stream.readline(1024).startswith(b"201-"):
            raise ValueError(tr("Нет приветствия XBDM."))
        sock.sendall(f'drivefreespace name="{drive}:\\"\r\n'.encode("ascii"))
        reply = stream.readline(1024)
        if reply.startswith(b"202-"):
            lines = []
            for _ in range(12):
                line = stream.readline(1024)
                if line.strip() == b".":
                    break
                lines.append(line)
            else:
                raise ValueError(tr("Неполный ответ XBDM."))
            reply = b" ".join(lines)
        elif not reply.startswith(b"200-"):
            raise ValueError(tr("XBDM не поддерживает drivefreespace для ") + drive)
    fields = {}
    for key, raw in re.findall(
        r"\b(\w+)\s*=\s*(0x[0-9a-f]+|\d+)\b", reply.decode("ascii").lower()
    ):
        if key in fields:
            raise ValueError(tr("Повтор поля XBDM."))
        fields[key] = int(raw, 16 if raw.startswith("0x") else 10)

    def number(key):
        high, low = (fields.get(key + part, -1) for part in ("hi", "lo"))
        if not (0 <= high < 2**32 and 0 <= low < 2**32):
            raise ValueError(tr("Неизвестный формат ответа XBDM."))
        return (high << 32) + low

    total = number("totalbytes")
    free = number("freetocaller" if "freetocallerhi" in fields else "totalfreebytes")
    if total == 0 or free > total:
        raise ValueError(tr("Некорректный объём диска."))
    return total, free


def inventory(settings, xbdm=False, progress=nothing, check=nothing, *, bridge=False):
    items, errors = scan(settings, progress, check)
    disks = {}
    snapshot_data = None
    if bridge:
        try:
            snapshot_data = bridge_client.probe(settings, progress, check)
        except InterruptedError:
            raise
        except FTP_ERRORS as exc:
            errors.append(f"XMBridge · {exc}")
    with connection(settings) as ftp:
        for name, size in listing(ftp, ()).values():
            if size != -1:
                continue
            check()
            progress(tr("{0} · подсчёт корзины и сохранений", name))
            disk = disks[name] = Disk(
                name, [i for i in items if i.tree and i.folder[0] == name], {}
            )
            if snapshot_data is not None or (xbdm and not bridge):
                disk.provider = "XMBridge" if snapshot_data is not None else "XBDM"
                try:
                    disk.capacity = (
                        snapshot_data.capacity(name)
                        if snapshot_data is not None
                        else space(settings[0], name)
                    )
                except (ValueError, OSError) as exc:
                    errors.append(f"{name} · {disk.provider} · {exc}")

            def folders(path):
                check()
                try:
                    return [n for n, s in listing(ftp, path).values() if s == -1]
                except (ValueError, ftplib.error_perm) as exc:
                    errors.append(f"{absolute(path)} · {exc}")
                    return []

            def count(path, group, disk=disk):
                try:
                    tree = snapshot(ftp, path[:-1], [path[-1]], check)
                except (ValueError, ftplib.error_perm) as exc:
                    errors.append(f"{absolute(path)} · {exc}")
                    return
                disk.extra[group] = disk.extra.get(group, 0) + sum(
                    s for _, s in tree if s > 0
                )

            for top in folders((name,)):
                if top.lower() in ("xmtrash", "xmrepair", "xmtransfer"):
                    count((name, top), TRASH if top.lower() == "xmtrash" else TEMP)
                elif top.lower() == "content":
                    for profile in folders((name, top)):
                        if (
                            not re.fullmatch("[a-fA-F0-9]{16}", profile)
                            or profile == PUBLIC
                        ):
                            continue
                        parent = (name, top, profile)
                        for title in folders(parent):
                            if re.fullmatch(
                                "[a-fA-F0-9]{8}", title
                            ) and "00000001" in folders((*parent, title)):
                                count((*parent, title, "00000001"), SAVES)
            if disk.capacity and sum(disk.usage().values()) > disk.capacity[0]:
                disk.capacity = None
                errors.append(
                    tr(
                        "{0} · Объём по FTP превышает показания {1}.",
                        name,
                        disk.provider,
                    )
                )
    if not disks:
        raise ValueError(tr("Диски отключены. Повтори сканирование."))
    return disks, errors


def game_folder(drive, text):
    path = text.strip().replace(chr(92), "/")
    if ":" in path:
        prefix, _, path = path.partition(":")
        if prefix.casefold() != drive.casefold() or not path.startswith("/"):
            raise ValueError(tr("Путь должен быть на выбранном диске Xbox."))
    parts = path.strip("/").split("/") if path.strip("/") else []
    if (
        parts
        and DRIVE.fullmatch(parts[0])
        and parts.pop(0).casefold() != drive.casefold()
    ):
        raise ValueError(tr("Путь должен быть на выбранном диске Xbox."))
    validate_game_folder(parts)
    return (drive, *parts)


def target(item, drive, game_path=""):
    if (
        not DRIVE.fullmatch(drive)
        or not allowed(item)
        or item.issue
        or not item.stamp
        or not item.launch
    ):
        raise ValueError(tr("Выбери исправную игру или пакет."))
    if drive.lower() == item.folder[0].lower():
        raise ValueError(tr("Выбери другой диск."))
    base = PUBLIC if drive.lower() == "hdd1" else "GAMES_FREEBOT"
    if item.kind == "XEX":
        # Preserve the game directory name. Managed XEX folders may all be named XEX.
        if len(item.folder) == 4:
            folder = (drive, *item.folder[1:])
        elif drive.lower() == "hdd1" or re.fullmatch("[a-fA-F0-9]{8}", item.roots[0]):
            folder = (drive, "Games")
        else:
            folder = (drive, "Content", base)
    else:
        folder = (
            drive,
            "Content",
            base if item.kind == "GOD" else PUBLIC,
            *item.folder[3:],
        )
    for name, _ in item.tree:
        for part in name.split("/"):
            safe_name(part)
    result = replace(item, folder=folder)
    if not allowed(result):
        raise ValueError(tr("Неподдерживаемая структура на целевом диске."))
    if game_path.strip() and item.kind in ("XEX", "GOD"):
        base = game_folder(drive, game_path)
        if item.kind == "GOD":
            base += (item.title, "00007000")
        elif len(item.folder) == 4:
            base += (item.title,)
        result = replace(item, folder=base)
        absolute(result.folder)
    return result


def ensure_folder(ftp, parts):
    path = parts[:1]
    for part in parts[1:]:
        entry = listing(ftp, path).get(part.casefold())
        if entry is None:
            path += (part,)
            ftp.mkd(absolute(path))
        elif entry[1] == -1:
            path += (entry[0],)
        else:
            raise ValueError(tr("Путь занят файлом · ") + part)
    return path


def vacant(ftp, folder, roots):
    rows = listing(ftp, folder)
    if any(n.casefold() in rows for n in roots):
        raise ValueError(tr("Путь уже занят. Перезапись запрещена."))


def copy_file(ftp, src, dest, size, advance):
    def read(path, output=None):
        digest = hashlib.sha256()
        received = 0

        def block(data):
            nonlocal received
            received += len(data)
            if received > size:
                raise ValueError(CHANGED)
            advance(len(data), tr("Чтение") if output else tr("Сверка"))
            if output:
                output.write(data)
            digest.update(data)

        ftp.retrbinary("RETR " + absolute(path), block, 256 * 1024)
        if received != size:
            raise ValueError(CHANGED)
        return digest.digest()

    with tempfile.TemporaryFile() as temp:
        expected = read(src, temp)
        temp.seek(0)
        ftp.storbinary(
            "STOR " + absolute(dest),
            temp,
            256 * 1024,
            callback=lambda data: advance(len(data), tr("Запись")),
        )
    if expected != read(dest):
        raise ValueError(tr("Копия не совпала по SHA-256 · ") + src[-1])


def discard(settings, temp, tree):
    """Only clean up this job's unique scratch directory, never a published root."""
    with connection(settings) as ftp:
        actual = snapshot(ftp, temp[:-1], [temp[-1]])
        expected = {temp[-1] + "/" + name: size for name, size in tree}
        expected[temp[-1]] = -1
        for path, size in actual:
            if (
                path not in expected
                or (size < 0) != (expected[path] < 0)
                or size > expected[path]
            ):
                raise ValueError(CHANGED)
        ftp.cwd("/")
        for path, size in reversed(actual):
            (ftp.rmd if size < 0 else ftp.delete)(
                absolute((*temp[:-1], *path.split("/")))
            )


def transfer(
    settings,
    root,
    item,
    drive,
    move=False,
    xbdm=False,
    progress=nothing,
    check=nothing,
    *,
    bridge=False,
    game_path="",
):
    dest = target(item, drive, game_path)
    check()
    largest = max(s for _, s in item.tree)
    if largest > shutil.disk_usage(tempfile.gettempdir()).free:
        raise ValueError(tr("На ПК мало места для временного файла."))
    done = 0
    last = 0

    def advance(amount, action):
        nonlocal done, last
        check()
        done += amount
        if time.monotonic() - last >= 0.2:
            last = time.monotonic()
            progress(f"{done * 100 // max(1, item.size * 3)}% · {action} · {name}")

    temp = None
    published = []
    try:
        with connection(settings) as ftp:
            if listing(ftp, ()).get(drive.casefold()) != (drive, -1):
                raise ValueError(CHANGED)
            recheck(ftp, settings, item, check)
            if bridge or xbdm:
                _, free = (
                    bridge_client.query(ftp, check).capacity(drive)
                    if bridge
                    else space(settings[0], drive)
                )
                if free < item.size:
                    raise ValueError(tr("На целевом диске не хватает места."))
            dest = replace(dest, folder=ensure_folder(ftp, dest.folder))
            vacant(ftp, dest.folder, item.roots)
            staging = ensure_folder(ftp, (drive, "XMTransfer"))
            key = uuid4().hex
            vacant(ftp, staging, [key])
            ftp.mkd(absolute((*staging, key)))
            temp = (*staging, key)
            for name, size in item.tree:
                check()
                path = tuple(name.split("/"))
                if size < 0:
                    ftp.mkd(absolute(temp + path))
                else:
                    copy_file(ftp, item.folder + path, temp + path, size, advance)
            if snapshot(ftp, temp, item.roots, check) != item.tree:
                raise ValueError(CHANGED)
            recheck(ftp, settings, item, check)
            check()
            progress(tr("Завершение · проверка структуры на ") + drive)
            # Publish the GOD header last. No cancellation during a multi-root rename.
            for name in sorted(item.roots, key=lambda n: n == item.launch):
                try:
                    vacant(ftp, dest.folder, [name])
                    ftp.rename(absolute((*temp, name)), absolute((*dest.folder, name)))
                except (ftplib.error_perm, ValueError):
                    # An explicit rejection of the GOD header leaves a .data directory.
                    # Roll it back only while the same session and tree are intact.
                    if published:
                        expected = tuple(
                            row
                            for row in item.tree
                            if row[0].split("/")[0] in published
                        )
                        if snapshot(ftp, dest.folder, published) == expected:
                            part = published[0]
                            vacant(ftp, temp, [part])
                            ftp.rename(
                                absolute((*dest.folder, part)), absolute((*temp, part))
                            )
                            published.clear()
                    raise
                published.append(name)
            verify_contents(ftp, settings, dest)
            ftp.cwd("/")
            ftp.rmd(absolute(temp))
            temp = None
            if move:
                recheck(ftp, settings, item)
                check()
                stage(ftp, root, item)
    except FTP_ERRORS as exc:
        if temp and not published:
            try:
                discard(settings, temp, item.tree)
            except FTP_ERRORS:
                raise ValueError(
                    tr("{0} · Проверь временную папку {1}.", exc, absolute(temp))
                ) from exc
        elif temp:
            raise ValueError(
                tr(
                    "{0} · Проверь {1} и {2}. Исходник сохранён.",
                    exc,
                    absolute(temp),
                    absolute(dest.folder),
                )
            ) from exc
        elif published:
            raise ValueError(
                tr("Копия проверена. Проверь исходник и корзину. {0}", exc)
            ) from exc
        raise
    return dest
