"""Read-only inventory of standard Xbox game locations over Aurora FTP."""

import ftplib
import hashlib
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from io import BytesIO

from aurora_info import read_limited
from catalog import MAX_DB, catalog_db
from i18n import tr
from store import CONTAINER, XexPackage, xex_ids
from usb_install import BAD_TITLES, validate_size
from Xbox360 import connection, validate_parts
from XboxTemp import TITLES

DRIVE = re.compile(r"(Hdd1|Usb[0-2])", re.IGNORECASE)
ID = re.compile("[0-9a-fA-F]{8}")
DATA = re.compile(r"Data[0-9]{4}", re.IGNORECASE)
TAG = re.compile(r".+ \[([a-fA-F0-9]{8})\]")
TYPES = {"00007000": "GOD", "00000002": "DLC", "000B0000": "TU", "000D0000": "XBLA"}
PUBLIC = "0" * 16
LIMIT = 50000
MAX_GAME_DEPTH = 6
SKIP_FOLDERS = {"xmtrash", "xmtransfer", "profiles", "saves", "00000001"}
CHANGED = tr("Состав изменился. Повтори сканирование.")
UNKNOWN = {"00000000", "FFFFFFFF", ""}


def good_id(value):
    return bool(
        ID.fullmatch(value)
        and value.upper() not in BAD_TITLES
        and not value.upper().startswith("FFFE")
    )


def safe(name):
    validate_parts((name,))
    if (
        not name.isprintable()
        or name.strip() != name
        or name.endswith(".")
        or any(c in name for c in ':*?"<>|')
        or len(name) > 255
    ):
        raise ValueError(tr("Недопустимое имя FTP."))
    return name


def absolute(parts):
    return "/" + "/".join(safe(p) for p in parts)


def listing(ftp, parts):
    """Reject ambiguous LIST lines, aliases and symbolic links. -1 denotes a directory."""
    ftp.cwd(absolute(parts))
    rows = {}

    def add(line):
        if line.startswith("total "):
            return
        unix = line.split(None, 8)
        if len(unix) == 9 and line[0] in "d-" and unix[4].isdecimal():
            name, size = unix[8], -1 if line[0] == "d" else int(unix[4])
        else:
            dos = re.fullmatch(
                r"\d+[-/]\d+[-/]\d+\s+\S+\s+(<DIR>|\d+)\s+(.+)", line, re.IGNORECASE
            )
            if not dos:
                raise ValueError(tr("Неизвестный формат LIST или ссылка."))
            name, size = dos[2], -1 if dos[1].upper() == "<DIR>" else int(dos[1])
        if name in (".", ".."):
            return
        if not parts:
            name = name.rstrip(":")
            if not DRIVE.fullmatch(name):
                return
        key = safe(name).casefold()
        if key in rows or len(rows) >= LIMIT:
            raise ValueError(tr("Слишком большой каталог или неоднозначное имя FTP."))
        rows[key] = (name, size)

    ftp.retrlines("LIST", add)
    return rows


@dataclass(frozen=True)
class Item:
    title: str
    kind: str
    folder: tuple
    # Paths relative to folder, including each directory. No globbing on removal.
    tree: tuple
    launch: str = ""
    media: str = ""
    issue: str = ""
    note: str = ""
    caption: str = ""
    stamp: str = ""
    disc: int = 0
    discs: int = 0

    @property
    def name(self):
        return TITLES.get(self.title, self.title or self.folder[-1])

    @property
    def roots(self):
        return tuple(n for n, _ in self.tree if "/" not in n)

    @property
    def size(self):
        return sum(max(0, size) for _, size in self.tree)

    @property
    def location(self):
        return absolute(self.folder) + "/" + (self.launch or (self.roots or ("",))[0])


def nothing(*args):
    pass


def snapshot(ftp, folder, names, check=nothing, initial=None):
    tree = []

    def walk(base, selected=None):
        check()
        rows = (
            initial if not base and initial is not None else listing(ftp, folder + base)
        )
        for key in sorted(rows if selected is None else selected):
            if key not in rows:
                raise ValueError(CHANGED)
            name, size = rows[key]
            path = (*base, name)
            if len(tree) >= LIMIT or len(path) > 24:
                raise ValueError(tr("Слишком большая папка игры."))
            tree.append(("/".join(path), size))
            if size < 0:
                walk(path)

    walk((), [name.casefold() for name in names])
    return tuple(tree)


def prefix(ftp, settings, parts, size, cap=0x600):
    """Large DLC can span gigabytes. Close an isolated data session after the header."""
    if not size:
        return b""
    path = absolute(parts)
    if size > 1024**2:
        with connection(settings) as temporary:
            temporary.voidcmd("TYPE I")
            with (
                temporary.transfercmd("RETR " + path) as sock,
                sock.makefile("rb") as stream,
            ):
                data = stream.read(cap)
            temporary.close()
    else:
        buf = bytearray()

        def receive(block):
            buf.extend(block)
            if len(buf) > size:
                raise ValueError(CHANGED)

        ftp.retrbinary("RETR " + path, receive, 65536)
        data = bytes(buf)
    if len(data) != min(size, cap if size > 1024**2 else size):
        raise ValueError(tr("FTP вернул неполный заголовок."))
    return data


def inspect(ftp, settings, item):
    if not item.launch:
        return replace(
            item,
            issue=tr("Нет default.xex")
            if item.kind == "XEX"
            else tr("Нет контейнера GOD"),
        )
    size = dict(item.tree).get(item.launch, -1)
    if size < 0:
        raise ValueError(CHANGED)
    raw = prefix(
        ftp,
        settings,
        (*item.folder, *item.launch.split("/")),
        size,
        1024**2 if item.kind == "XEX" else 0x600,
    )
    item = replace(item, stamp=hashlib.sha256(raw).hexdigest())
    try:
        if not size:
            raise ValueError(tr("Файл нулевой длины"))
        if item.kind == "XEX":
            title, media = xex_ids(BytesIO(raw), size)
            if not good_id(title) or item.title and title != item.title:
                raise ValueError(tr("Не совпадает Title ID"))
            return replace(item, title=title, media=media)
        if not any(raw):
            raise ValueError(tr("Заголовок заполнен нулями"))
        if (
            len(raw) < 0x410
            or raw[:4] not in (b"LIVE", b"PIRS")
            or TYPES.get(raw[0x344:0x348].hex().upper()) != item.kind
            or raw[0x360:0x364].hex().upper() != item.title
        ):
            raise ValueError(tr("Проверь тип, заголовок и Title ID"))
        media = raw[0x354:0x358].hex().upper()
        caption = raw[0x411:0x511].decode("utf-16-be", "replace").split("\0")[0]
        item = replace(item, media=media, caption=" ".join(caption.split())[:90])
        if item.kind != "GOD":
            validate_size(raw, size)
            return item
        count = int.from_bytes(raw[0x39D:0x3A1], "big")
        expected = int.from_bytes(raw[0x3A1:0x3A9], "big")
        if not 1 <= count <= 9999:
            raise ValueError(tr("Неверное число частей GOD"))
        if any(
            "/" in n
            and (n.count("/") != 1 or not DATA.fullmatch(n.split("/")[1]) or s < 0)
            for n, s in item.tree
        ):
            raise ValueError(tr("Посторонние объекты в папке Data"))
        files = {n.split("/")[1].lower(): s for n, s in item.tree if "/" in n}
        for i in range(count):
            key = f"data{i:04d}"
            if key not in files:
                raise ValueError(
                    tr(
                        "Нет Data{0} · найдено {1} из {2}",
                        f"{i:04d}",
                        len(files),
                        count,
                    )
                )
            if not files[key]:
                raise ValueError(tr("Data{0} пуст", f"{i:04d}"))
        if len(files) != count or expected and sum(files.values()) != expected:
            raise ValueError(tr("Не совпадает число или размер Data"))
        return replace(item, disc=raw[0x366], discs=raw[0x367])
    except ValueError as exc:
        return replace(item, issue=str(exc))


def annotate(items, catalog):
    games = [x for x in items if x.kind in ("GOD", "XEX", "XBLA") and not x.issue]
    copies = Counter(
        (x.title, x.kind, x.launch.casefold() if x.kind != "XEX" else x.media)
        for x in games
    )
    updates = Counter((x.title, x.media) for x in items if x.kind == "TU")
    media = defaultdict(set)
    discs = defaultdict(set)
    for x in games:
        if x.media not in UNKNOWN:
            media[x.title].add(x.media)
        discs[x.title].add(x.disc)
    for x in items:
        notes = []
        if x.kind == "TU":
            if x.media in UNKNOWN or not media[x.title]:
                notes.append(tr("Media ID не проверен"))
            elif x.media in media[x.title]:
                notes.append(tr("Media ID совпадает"))
            else:
                notes.append(tr("Другой Media ID"))
            if updates[x.title, x.media] > 1:
                notes.append(tr("Несколько TU"))
        if x.kind in ("TU", "DLC") and x.title not in discs:
            notes.append(tr("Игра не найдена на доступных дисках"))
        if (
            copies[x.title, x.kind, x.launch.casefold() if x.kind != "XEX" else x.media]
            > 1
        ):
            notes.append(tr("Возможный дубликат"))
        if 1 < x.discs <= 32 and 1 <= x.disc <= x.discs:
            missing = sorted(set(range(1, x.discs + 1)) - discs[x.title])
            if missing:
                notes.append(tr("Не видны диски ") + ", ".join(map(str, missing)))
        yield replace(x, note=" · ".join(notes))
    paths = {
        (x.title, ("/".join((*x.folder[1:], x.launch))).casefold())
        for x in items
        if x.launch
    }
    for title, path, name in catalog:
        if (title, path.casefold()) not in paths:
            yield Item(
                title,
                "Aurora",
                ("Aurora",),
                (),
                note=tr("Путь не найден · проверь подключение диска"),
                caption=f"{name} · {path}",
            )


def catalog_paths(ftp):
    raw = read_limited(ftp, "/Game/Data/Databases", "content.db", MAX_DB)
    entries = []
    if not raw:
        raise ValueError(tr("Нет content.db"))
    with catalog_db(raw) as db:
        for tid, path, exe, name in db.execute(
            "SELECT TitleId,Directory,Executable,TitleName FROM ContentItems LIMIT 10000"
        ):
            if (
                not isinstance(tid, int)
                or not isinstance(path, str)
                or not isinstance(exe, str)
            ):
                continue
            title = f"{tid & 0xFFFFFFFF:08X}"
            if good_id(title) and (
                exe.lower() == "default.xex" or CONTAINER.fullmatch(exe)
            ):
                rel = path.replace(chr(92), "/").strip("/") + "/" + exe
                entries.append((title, rel, str(name)[:80]))
    return entries


def scan(settings, progress=nothing, check=nothing):
    items, errors = [], []

    def report(path, exc):
        errors.append(absolute(path) + " · " + str(exc))

    with connection(settings) as ftp:

        def read(path):
            check()
            try:
                return listing(ftp, path)
            except (ftplib.error_perm, ValueError) as exc:
                report(path, exc)
                return {}

        def collect(title, kind, parent, names, launch, initial=None):
            check()
            progress(
                tr(
                    "{0} · {1} · найдено {2}",
                    kind,
                    TITLES.get(title, title or names[0]),
                    len(items),
                )
            )
            try:
                tree = snapshot(ftp, parent, names, check, initial)
                row = Item(title, kind, parent, tree, launch)
                items.append(inspect(ftp, settings, row))
            except (ftplib.error_perm, ValueError) as exc:
                report((*parent, names[0]), exc)

        def discover(parent, name, title="", depth=1, *, required=False, public=False):
            # A category or a disc may sit between Games and the launch folder.
            if name.casefold() in SKIP_FOLDERS:
                return False
            path = (*parent, name)
            rows = read(path)
            launch = rows.get("default.xex")
            package_id = name.upper() if good_id(name) else title
            # A title directory may also contain DLC or TU. Never claim these
            # as part of a loose XEX tree or count their sizes twice.
            mixed = package_id and any(
                key.upper() in TYPES and size == -1 for key, (_, size) in rows.items()
            )
            if launch and launch[1] >= 0 and not mixed:
                collect(title, "XEX", parent, [name], name + "/" + launch[0])
                return True

            found = False
            for key, (child, size) in rows.items():
                if size != -1:
                    continue
                kind = TYPES.get(key.upper())
                if kind and package_id:
                    packages((*path, child), package_id, kind)
                    found = True
                    continue
                if public and key != "xex":
                    continue
                if depth >= MAX_GAME_DEPTH or key.endswith(".data"):
                    continue
                managed = (
                    key == "xex"
                    and len(path) == 4
                    and path[2].upper() == "GAMES_FREEBOT"
                    and good_id(name)
                )
                if discover(path, child, title, depth + 1, required=managed):
                    found = True
            if required and not found:
                collect(title, "XEX", parent, [name], "")
            return found

        def packages(parent, title, kind):
            rows = read(parent)
            if kind != "GOD":
                for name, size in rows.values():
                    if size >= 0:
                        collect(title, kind, parent, [name], name, rows)
                return
            keys = {
                k.removesuffix(".data")
                for k in rows
                if CONTAINER.fullmatch(k.removesuffix(".data"))
            }
            for key in sorted(keys):
                launch = rows.get(key)
                names = [rows[k][0] for k in (key, key + ".data") if k in rows]
                if (launch and launch[1] < 0) or rows.get(key + ".data", ("", -1))[
                    1
                ] >= 0:
                    report(parent, tr("Неизвестная структура GOD"))
                    continue
                collect(title, kind, parent, names, launch[0] if launch else "", rows)

        drives = read(())
        if not drives:
            raise ValueError(tr("Не обнаружены Hdd1 или Usb0–2. Проверь FTP и диски."))
        for drive, isdir in drives.values():
            if isdir != -1:
                continue
            progress(tr("Сканирование ") + drive)
            for top, size in read((drive,)).values():
                if size != -1:
                    continue
                if top.lower() in (
                    "games",
                    "games_freebot",
                    "xbox360 games",
                    "xbox 360 games",
                ):
                    for name, s in read((drive, top)).values():
                        if s == -1:
                            discover((drive, top), name)
                if top.lower() != "content":
                    continue
                for base, s in read((drive, top)).values():
                    if s != -1 or base.upper() not in (PUBLIC, "GAMES_FREEBOT"):
                        continue
                    parent = (drive, top, base)
                    for entry, s in read(parent).values():
                        if s != -1:
                            continue
                        if good_id(entry):
                            discover(
                                parent, entry, entry.upper(), public=base == PUBLIC
                            )
                        elif base != PUBLIC:
                            tagged = TAG.fullmatch(entry)
                            discover(
                                parent,
                                entry,
                                tagged[1].upper() if tagged else "",
                                required=bool(tagged),
                            )
        check()
        try:
            catalog = catalog_paths(ftp)
        except (ftplib.error_perm, ValueError, sqlite3.Error) as exc:
            errors.append(tr("Каталог Aurora не сверен · ") + str(exc))
            catalog = []
    return list(annotate(items, catalog)), errors


def verify(settings, item, local, progress=nothing, check=nothing, plans=None):
    """Read all bytes, optionally comparing the matching local store package."""
    candidates = [
        g
        for g in local
        if g.title_id == item.title
        and (
            (item.kind == "XEX" and isinstance(g, XexPackage) and g.media == item.media)
            or (item.kind == "GOD" and g.container.casefold() == item.launch.casefold())
        )
    ]
    expected = {}
    if len(candidates) == 1:
        g = candidates[0]
        for p in g.parts:
            key = p.path.relative_to(g.parts[-1].path.parent).as_posix()
            if item.kind == "XEX":
                key = item.roots[0] + "/" + key
            expected[key.casefold()] = p
    changes = []
    mismatches = []
    done = 0
    with connection(settings) as ftp:
        if snapshot(ftp, item.folder, item.roots, check) != item.tree:
            raise ValueError(CHANGED)
        for name, size in item.tree:
            if size < 0:
                continue
            check()
            progress(
                tr(
                    "Чтение {0} / {1} МиБ · {2}",
                    f"{done / 2**20:.0f}",
                    f"{item.size / 2**20:.0f}",
                    name,
                )
            )
            digest = hashlib.sha256()
            received = 0
            nonzero = False

            def block(data, size=size, digest=digest):
                nonlocal received, nonzero
                check()
                received += len(data)
                if received > size:
                    raise ValueError(CHANGED)
                digest.update(data)
                nonzero = nonzero or any(data)

            ftp.retrbinary(
                "RETR " + absolute((*item.folder, *name.split("/"))), block, 256 * 1024
            )
            if received != size:
                raise ValueError(tr("FTP прочитал не весь файл · ") + name)
            done += size
            part = expected.pop(name.casefold(), None)
            if part:
                with part.open() as stream:
                    if (
                        hashlib.file_digest(stream, "sha256").digest()
                        != digest.digest()
                    ):
                        changes.append((part, digest.digest()))
                        mismatches.append(tr("Отличается от ПК · ") + name)
            elif candidates and len(candidates) == 1:
                mismatches.append(tr("Только на Xbox · ") + name)
            elif not nonzero and item.kind != "XEX":
                mismatches.append(tr("Пустой или заполнен нулями · ") + name)
    mismatches.extend(tr("Нет на Xbox · ") + name for name in expected)
    changes.extend((part, None) for part in expected.values())
    if (
        plans is not None
        and item.kind == "GOD"
        and len(candidates) == 1
        and changes
        and len(mismatches) == len(changes)
        and all(DATA.fullmatch(p.path.name) for p, _ in changes)
    ):
        plans[item.location] = (candidates[0], changes)
    if mismatches:
        return "\n".join(mismatches)
    return (
        tr("Совпадает с ПК по SHA-256")
        if len(candidates) == 1
        else tr("Все файлы читаются · без сравнения с ПК")
    )
