"""Plan Xbox 360 USB layouts from package headers. Never overwrite a destination."""

import ctypes
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4

from i18n import tr
from store import CONTAINER, Package, Part, XexPackage, package, xex_package
from XboxTemp import TITLES

CONTENT = Path("Content/0000000000000000")
GAMES = Path("Content/GAMES_FREEBOT")
FAT_LIMIT = 2**32 - 1
BLOCK = 2 * 1024 * 1024
RESERVE = 64 * 1024 * 1024
KINDS = {0x00000002: "DLC", 0x000B0000: tr("Обновление"), 0x000D0000: tr("Аркада XBLA")}
BAD_TITLES = {"00000000", "FFFFFFFF", "FFFE07D1"}


@dataclass(frozen=True)
class Volume:
    root: Path
    device: int
    uuid: str
    model: str
    # Creating Content during the first install must not change drive identity.
    prepared: bool = field(default=True, compare=False)

    def check(self):
        if (
            not self.root.is_mount()
            or self.root.resolve() != self.root
            or self.root.stat().st_dev != self.device
            or (os.name != "nt" and os.statvfs(self.root).f_flag & os.ST_RDONLY)
        ):
            raise ValueError(tr("USB-диск отключён, сменился или защищён от записи."))

        if os.name == "nt":
            from win_usb import serial

            if serial(self.root) != self.uuid:
                raise ValueError(tr("Диск сменился."))


def volumes():
    if os.name == "nt":
        from win_usb import disks

        # disks() already filters for writable USB FAT32. Existing Xbox
        # folders only determine whether the UI may preselect a sole target.
        found = []
        for root, device, uuid, model in disks():
            try:
                prepared = any((root / p).is_dir() for p in (GAMES, CONTENT))
            except OSError:
                continue
            found.append(Volume(root, device, uuid, model, prepared))
        return found

    data = json.loads(
        subprocess.check_output(
            [
                "lsblk",
                "--json",
                "-o",
                "NAME,TRAN,MODEL,UUID,FSTYPE,FSVER,RO,MAJ:MIN,MOUNTPOINT",
            ],
            timeout=5,
            text=True,
        )
    )
    found = []
    for disk in data["blockdevices"]:
        if disk["tran"] != "usb" or disk["ro"]:
            continue
        for item in [disk, *disk.get("children", [])]:
            if (
                item["fstype"] != "vfat"
                or item["fsver"] != "FAT32"
                or item["ro"]
                or not item["mountpoint"]
                or not item["uuid"]
            ):
                continue
            root = Path(item["mountpoint"])
            major, minor = map(int, item["maj:min"].split(":"))
            vol = Volume(
                root,
                os.makedev(major, minor),
                item["uuid"],
                disk["model"] or disk["name"],
            )
            try:
                vol.check()
                if any((root / p).is_dir() for p in (GAMES, CONTENT)) and os.access(
                    root, os.W_OK
                ):
                    found.append(vol)
            except (OSError, ValueError):
                continue
    return found


@dataclass(frozen=True)
class Entry:
    part: Part
    target: Path


@dataclass(frozen=True)
class Group:
    title: str
    kind: str
    files: tuple
    key: str = ""
    media: str = ""
    caption: str = ""

    @property
    def size(self):
        return sum(f.part.size for f in self.files)

    @property
    def name(self):
        return TITLES.get(self.title, self.title)


def stfs_size(blocks, copies):
    """Physical bytes after the header, including each level of STFS hash tables."""
    tables = 0
    level = blocks
    while level:
        level = (level + 169) // 170
        tables += level
        if level == 1:
            break
    return (blocks + tables * copies) * 4096


def validate_size(raw, size):
    header = int.from_bytes(raw[0x340:0x344], "big")
    payload = int.from_bytes(raw[0x34C:0x354], "big")
    if header < 0x410 or not payload:
        raise ValueError(tr("некорректный размер в заголовке"))
    expected = payload
    # Some STFS packages report only occupied blocks in ContentSize. The
    # physical file also contains free blocks and their hash table entries.
    if raw[0x379] == 0x24 and raw[0x3A9:0x3AD] == bytes(4):
        total = int.from_bytes(raw[0x395:0x399], "big")
        free = int.from_bytes(raw[0x399:0x39D], "big")
        copies = 1 if raw[0x37B] & 1 else 2
        if free:
            if free >= total:
                raise ValueError(tr("некорректное число свободных блоков STFS"))
            expected = stfs_size(total, copies)
            if payload not in (expected, stfs_size(total - free, copies)):
                raise ValueError(tr("размер содержимого не совпадает с разметкой STFS"))
    if ((header + 4095) // 4096) * 4096 + expected != size:
        raise ValueError(tr("размер не совпадает с заголовком"))


def metadata(part):
    with part.open() as stream:
        raw = stream.read(0x410)
    if len(raw) < 0x410 or raw[:4] not in (b"LIVE", b"PIRS"):
        raise ValueError(tr("нет заголовка Xbox LIVE/PIRS"))
    title = raw[0x360:0x364].hex().upper()
    if title in BAD_TITLES or title.startswith("FFFE"):
        raise ValueError(tr("системный или неизвестный Title ID"))
    kind = int.from_bytes(raw[0x344:0x348], "big")
    media = raw[0x354:0x358].hex().upper()
    if kind in KINDS:
        validate_size(raw, part.size)
    return title, kind, media


def game_group(game):
    header = game.parts[-1]
    title, kind, media = metadata(header)
    if kind != 0x7000 or title != game.title_id or package(header.path) != game:
        raise ValueError(tr("комплект игры изменился"))
    folder = GAMES / title / "00007000"
    data = folder / (game.container + ".data")
    files = [Entry(p, data / f"Data{i:04d}") for i, p in enumerate(game.parts[:-1])]
    files.append(Entry(header, folder / game.container))
    return Group(title, tr("Игра GOD"), tuple(files), game.key, media)


def safe_name(name):
    if (
        not 1 <= len(name) <= 42
        or (os.name == "nt" and os.path.isreserved(name))
        or name.endswith((".", " "))
        or name.startswith(".")
        or re.search(r'[\x00-\x1f<>:"/\\|?*]', name)
    ):
        raise ValueError(tr("неподходящее имя файла"))


def xex_folder(name, title):
    # Reserve 11 characters for the ID so truncated titles stay distinct.
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', " ", name)
    name = " ".join(name.split()).strip(" .")[:31].rstrip(" .")
    return f"{name or 'Game'} [{title}]"


def xex_group(game, checks):
    header = game.parts[-1].path
    if xex_package(header) != game:
        raise ValueError(tr("Папка XEX изменилась. Обнови список и повтори сверку."))
    status = (checks.status(game) if checks else None) or game.readiness()
    if status[0] != tr("Проверено"):
        raise ValueError(status[1])
    folder = GAMES / xex_folder(game.name, game.title_id)
    files = []
    for part in game.parts:
        relative = part.path.relative_to(header.parent)
        for component in relative.parts:
            safe_name(component)
        files.append(Entry(part, folder / relative))
    return Group(game.title_id, tr("Игра XEX"), tuple(files), game.key, game.media)


def content_group(part, title, kind, media, known):
    name = part.path.name
    safe_name(name)
    if kind == 0xB0000:
        if name.upper().startswith("TU_"):
            raise ValueError(tr("старый TU для Hdd1/Cache, на USB не устанавливается"))
        if not re.fullmatch("tu[0-9a-f]{8}_[0-9a-f]{8}", name, re.IGNORECASE):
            raise ValueError(tr("неизвестное имя обновления"))
        if media in ("00000000", "FFFFFFFF") or (
            known.get(title) and media not in known[title]
        ):
            raise ValueError(tr("Media ID {0} не совпадает с игрой", media))
    target = CONTENT / title / f"{kind:08X}" / name
    with part.open() as stream:
        stream.seek(0x411)
        caption = (
            stream.read(0x100).decode("utf-16-be", errors="replace").split("\0")[0]
        )
    return Group(
        title,
        KINDS[kind],
        (Entry(part, target),),
        media=media,
        caption=" ".join(caption.split()),
    )


def candidates(root):
    count = 0
    for folder, dirs, files in os.walk(root):
        path = Path(folder)
        launch = next(
            (name for name in files if name.casefold() == "default.xex"), None
        )
        if launch:
            dirs.clear()
            yield path / launch
            continue
        dirs[:] = [
            d for d in dirs if not d.startswith(".") and not d.lower().endswith(".data")
        ]
        if len(path.relative_to(root).parts) >= 7:
            dirs.clear()
        for name in sorted(files):
            if name.startswith("."):
                continue
            count += 1
            if count > 5000:
                raise ValueError(tr("Много файлов. Выбери папку конкретной игры."))
            yield path / name


def plan(source, extras=None, checks=None):
    """Use a selected catalog entry or a user-selected folder; never infer type from an extension."""
    if isinstance(source, XexPackage):
        return [xex_group(source, checks)], []
    groups = []
    skipped = []
    media = {}
    others = []
    chosen = source if isinstance(source, Package) else None
    if chosen:
        folder = chosen.parts[-1].path.parents[1]
        roots = [folder]
        if extras is None:
            for d in folder.parent.iterdir():
                if (
                    d.is_dir()
                    and not d.is_symlink()
                    and d.name.casefold()
                    in (
                        "title update",
                        "title updates",
                        "tu",
                        "updates",
                        "dlc",
                        "00000002",
                        "000b0000",
                    )
                ):
                    roots.append(d)
        files = (
            extras if extras is not None else (p for d in roots for p in candidates(d))
        )
        result = checks.status(chosen) if checks else None
        if result and result[0] != tr("Проверено"):
            raise ValueError(result[1])
        base = game_group(chosen)
        groups.append(base)
        media[base.title] = {base.media}
    else:
        folder = Path(source).resolve()
        if not folder.is_dir() or any(
            re.fullmatch(r"\.xm-[a-f0-9]{40,64}", s) for s in folder.parts
        ):
            raise ValueError(tr("Выбери папку готовой игры или игру из магазина."))
        files = candidates(folder)
    for path in files:
        if (
            chosen
            and path.parent == chosen.parts[-1].path.parent
            and path == chosen.parts[-1].path
        ):
            continue
        try:
            if path.resolve() != path:
                raise ValueError(tr("ссылка"))
            if path.name.casefold() == "default.xex" and not chosen:
                group = xex_group(xex_package(path), checks)
                groups.append(group)
                media.setdefault(group.title, set()).add(group.media)
                continue
            part = Part.from_path(path, FAT_LIMIT)
            title, kind, mid = metadata(part)
            if chosen and title != chosen.title_id:
                raise ValueError(tr("другой Title ID"))
            if kind == 0x7000 and not chosen:
                g = package(path)
                result = (checks.status(g) if checks else None) or g.readiness()
                if result[0] not in (tr("Готово"), tr("Проверено")):
                    raise ValueError(result[1])
                group = game_group(g)
                groups.append(group)
                media.setdefault(title, set()).add(mid)
            elif kind in KINDS:
                state = checks.result(part) if checks else None
                if state and state != tr("Проверено"):
                    raise ValueError(tr("файл изменился или не прошёл сверку"))
                if extras is None and state is None and not part.settled():
                    raise ValueError(tr("нужна сверка файла"))
                others.append((part, title, kind, mid))
                if kind == 0xD0000:
                    media.setdefault(title, set()).add(mid)
            else:
                raise ValueError(tr("тип {0} пропущен", f"{kind:08X}"))
        except (ValueError, OSError) as exc:
            skipped.append(f"{path.name} — {exc}")
    for part, title, kind, mid in others:
        try:
            groups.append(content_group(part, title, kind, mid, media))
        except ValueError as exc:
            skipped.append(f"{part.path.name} — {exc}")
    return sorted(
        groups,
        key=lambda g: (
            g.name,
            g.kind != tr("Игра GOD"),
            g.kind,
            str(g.files[-1].target),
        ),
    ), skipped


def check_path(volume, target, *, game_root=None):
    # Paths must be derived exclusively from allowed Xbox content types.
    actual = target
    if game_root is not None:
        target = GAMES / target.relative_to(game_root)
    base, folder, kind, *tail = target.parts[1:]
    named = base == "GAMES_FREEBOT" and re.fullmatch(r".+ \[([0-9A-F]{8})\]", folder)
    title = named[1] if named else folder
    if (
        target.parts[0] != "Content"
        or not re.fullmatch("[0-9A-F]{8}", title)
        or title in BAD_TITLES
        or title.startswith("FFFE")
    ):
        raise ValueError(tr("Недопустимый путь на USB"))
    if named:
        safe_name(folder)
        valid = True
        for component in (kind, *tail):
            safe_name(component)
    elif base == "GAMES_FREEBOT" and kind == "XEX":
        valid = bool(tail)
        for component in tail:
            safe_name(component)
    elif base == "GAMES_FREEBOT" and kind == "00007000":
        valid = (len(tail) == 1 and CONTAINER.fullmatch(tail[0])) or (
            len(tail) == 2
            and tail[0].endswith(".data")
            and CONTAINER.fullmatch(tail[0][:-5])
            and re.fullmatch("Data[0-9]{4}", tail[1])
        )
    else:
        valid = (
            base == "0000000000000000"
            and kind in ("00000002", "000B0000", "000D0000")
            and len(tail) == 1
        )
    if not valid:
        raise ValueError(tr("Недопустимая папка Xbox"))
    safe_name(target.name)
    path = volume.root
    for component in actual.parts:
        path = path / component
        try:
            st = path.lstat()
        except FileNotFoundError:
            return False
        if (
            st.st_dev != volume.device
            or stat.S_ISLNK(st.st_mode)
            or (os.name == "nt" and path.is_junction())
        ):
            raise ValueError(tr("Ссылка или другая файловая система · {0}", path.name))
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(tr("Необычный тип файла · {0}", path.name))
    return True


def installed_media(volume, title):
    """A standalone TU must match a game already on this disk."""
    for base, kind in ((GAMES, 0x7000), (CONTENT, 0x7000), (CONTENT, 0xD0000)):
        folder = volume.root / base / title / f"{kind:08X}"
        if (
            not folder.is_dir()
            or folder.resolve() != folder
            or folder.stat().st_dev != volume.device
        ):
            continue
        for path in folder.iterdir():
            if not path.is_file() or path.is_symlink():
                continue
            try:
                game_id, game_kind, mid = metadata(Part.from_path(path, FAT_LIMIT))
                if game_id == title and game_kind == kind:
                    yield mid
            except ValueError:
                continue


def disk_space(root):
    if os.name == "nt":
        from win_usb import space

        return space(root), shutil.disk_usage(root).free
    fs = os.statvfs(root)
    return fs.f_frsize, fs.f_bavail * fs.f_frsize


def game_directory(volume, text):
    """Normalize absolute or relative input without ever writing outside this USB."""
    if not text.strip():
        return None
    path = Path(text.replace(chr(92), "/"))
    if path.is_absolute():
        try:
            path = path.relative_to(volume.root)
        except ValueError as exc:
            raise ValueError(tr("Выбери папку на выбранном USB-диске.")) from exc
    if path.anchor:
        raise ValueError(tr("Недопустимый путь на USB"))
    validate_game_folder(path.parts)
    return None if path == GAMES else path


def validate_game_folder(parts):
    if ".." in parts:
        raise ValueError(tr("Недопустимый путь на USB"))
    for part in parts:
        safe_name(part)
    if parts:
        first = parts[0].casefold()
        if first in (
            "xmtrash",
            "xmtransfer",
            "profiles",
            "saves",
            "system volume information",
            "$recycle.bin",
        ) or (
            first == "content"
            and (
                len(parts) < 2
                or parts[1].casefold() not in ("games_freebot", "0000000000000000")
            )
        ):
            raise ValueError(tr("Недопустимая папка Xbox"))


def destination(volume, group, game_root=None):
    if game_root is not None and group.key:
        return game_root / group.files[-1].target.parent.relative_to(GAMES)
    # Resume older XEX installations in place, including interrupted copies.
    if volume and group.kind == tr("Игра XEX"):
        legacy = GAMES / group.title / "XEX"
        if (volume.root / legacy).is_dir():
            return legacy
    return group.files[-1].target.parent


def inspect(volume, groups, *, game_root=None):
    volume.check()
    if game_root is not None:
        game_root = game_directory(volume, str(game_root))
    seen = set()
    existing = []
    missing = []
    cluster, free = disk_space(volume.root)
    required = 0
    bases = {(g.title, g.media) for g in groups if g.key or g.kind == KINDS[0xD0000]}
    for group in groups:
        if (
            group.kind == KINDS[0xB0000]
            and (group.title, group.media) not in bases
            and group.media not in installed_media(volume, group.title)
        ):
            raise ValueError(
                tr(
                    "Для обновления нужна игра {0} с Media ID {1} на диске или в выборе.",
                    group.title,
                    group.media,
                )
            )
        folder = destination(volume, group, game_root)
        for entry in group.files:
            if folder != group.files[-1].target.parent:
                relative = entry.target.relative_to(group.files[-1].target.parent)
                entry = replace(entry, target=folder / relative)
            key = str(entry.target).casefold()
            if key in seen:
                raise ValueError(tr("Повтор пути · {0}", entry.target))
            seen.add(key)
            if not 0 < entry.part.size <= FAT_LIMIT:
                raise ValueError(tr("Превышен размер файла FAT32"))
            if entry.part.path.is_relative_to(volume.root):
                raise ValueError(tr("Источник находится на целевом USB"))
            if check_path(
                volume, entry.target, game_root=game_root if group.key else None
            ):
                if (volume.root / entry.target).stat().st_size != entry.part.size:
                    raise ValueError(
                        tr("Другой размер · {0}. Замена запрещена.", entry.target)
                    )
                existing.append(entry)
            else:
                missing.append(entry)
                required += ((entry.part.size + cluster - 1) // cluster) * cluster
    if required and required + RESERVE > free:
        raise ValueError(tr("Недостаточно места с запасом 64 МиБ."))
    return existing, missing, required


def publish(folder_fd, temp, name):
    if os.name == "nt":
        # Windows rename fails when the destination already exists.
        (folder_fd / temp).rename(folder_fd / name)
        return
    # FAT32 has no hard links. Linux renameat2 with RENAME_NOREPLACE
    # publishes the verified temporary file without replacing a racing writer.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(folder_fd, os.fsencode(temp), folder_fd, os.fsencode(name), 1) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), name)
    os.fsync(folder_fd)


def destination_dir(volume, entry):
    if os.name == "nt":
        parent = volume.root
        for part in entry.target.parent.parts:
            parent /= part
            parent.mkdir(exist_ok=True)
            if (
                parent.is_symlink()
                or parent.is_junction()
                or parent.stat().st_dev != volume.device
            ):
                raise ValueError(tr("Диск или путь изменился"))
        return parent
    fd = os.open(volume.root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in entry.target.parent.parts:
            if os.fstat(fd).st_dev != volume.device:
                raise ValueError(tr("Диск сменился"))
            try:
                os.mkdir(name, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        if os.fstat(fd).st_dev != volume.device:
            raise ValueError(tr("Диск сменился"))
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_in(folder, name, writing=False):
    if os.name == "nt":
        path = folder / name
        if path.is_symlink() or path.is_junction():
            raise ValueError(tr("Ссылка на USB"))
        return path.open("xb" if writing else "rb")
    flags = (
        os.O_WRONLY | os.O_CREAT | os.O_EXCL if writing else os.O_RDONLY | os.O_NONBLOCK
    )
    fd = os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    return os.fdopen(fd, "wb" if writing else "rb")


def install(
    volume,
    groups,
    progress=lambda *args: None,
    cancelled=lambda: False,
    *,
    game_root=None,
):
    if volume not in volumes():
        raise ValueError(tr("Переподключи выбранный USB-диск и обнови список."))
    if game_root is not None:
        game_root = game_directory(volume, str(game_root))
    existing, missing, _ = inspect(volume, groups, game_root=game_root)
    covers = {}
    done = 0
    total = 2 * sum(e.part.size for e in existing + missing)
    last = 0

    def check():
        if cancelled():
            raise InterruptedError(
                tr("Копирование остановлено. Проверенные файлы сохранены.")
            )

    def digest(stream, label, dest=None):
        nonlocal done, last
        sha = hashlib.sha256()
        while True:
            check()
            chunk = stream.read(BLOCK)
            if not chunk:
                break
            if dest is not None and dest.write(chunk) != len(chunk):
                raise OSError(tr("Неполная запись"))
            sha.update(chunk)
            done += len(chunk)
            now = time.monotonic()
            if now - last >= 0.2 or done == total:
                progress(done, total, label)
                last = now
        return sha.hexdigest()

    def transfer(e, copy):
        check()
        volume.check()
        if (
            Part.from_path(e.part.path, FAT_LIMIT) != e.part
            or e.part.path.resolve() != e.part.path
        ):
            raise ValueError(tr("Источник изменился · {0}", e.part.path.name))
        fd = destination_dir(volume, e)
        tmp = None
        name = e.target.name
        try:
            with e.part.open() as src:
                if copy:
                    temp = ".xm-" + uuid4().hex + ".tmp"
                    with open_in(fd, temp, writing=True) as out:
                        tmp = temp
                        expected = digest(src, tr("Запись · ") + name, out)
                        out.flush()
                        os.fsync(out.fileno())
                        if os.name != "nt":
                            os.posix_fadvise(out.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                else:
                    expected = digest(src, tr("Сверка с ПК · ") + name)
            volume.check()
            with open_in(fd, tmp or name) as stream:
                st = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(st.st_mode)
                    or st.st_size != e.part.size
                    or digest(stream, tr("Проверка USB · ") + name) != expected
                ):
                    raise ValueError(
                        tr("Файлы отличаются · {0}. Замена запрещена.", e.target)
                    )
            if Part.from_path(e.part.path, FAT_LIMIT) != e.part:
                raise ValueError(tr("Источник изменился во время копирования"))
            check()
            if copy:
                volume.check()
                publish(fd, tmp, name)
                tmp = None
            return expected
        finally:
            try:
                if tmp:
                    if os.name == "nt":
                        volume.check()
                        (fd / tmp).unlink()
                    else:
                        os.unlink(tmp, dir_fd=fd)
            finally:
                if os.name != "nt":
                    os.close(fd)

    # Check every collision before writing anything. Leave launch headers last.
    headers = {
        destination(volume, g, game_root) / g.files[-1].target.name: g.key
        for g in groups
        if g.key
    }
    for copy, entries in (
        (False, existing),
        (True, sorted(missing, key=lambda e: e.target in headers)),
    ):
        for entry in entries:
            result = transfer(entry, copy)
            if entry.target in headers and game_root is None:
                covers[headers[entry.target]] = result
    volume.check()
    return len(missing), len(existing), covers
