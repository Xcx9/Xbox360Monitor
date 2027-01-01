"""Reversible, scoped moves on the same Xbox drive. Only purge may delete files."""

import json
import re
from dataclasses import asdict, dataclass
from uuid import uuid4

from console_scan import (
    CHANGED,
    DATA,
    DRIVE,
    PUBLIC,
    TAG,
    TYPES,
    Item,
    absolute,
    good_id,
    inspect,
    listing,
    nothing,
    snapshot,
)
from i18n import tr
from store import CONTAINER
from store_art import save
from Xbox360 import connection


def allowed(item):
    """Narrower than discovery. Never accept a general FTP directory as a target."""
    folder = tuple(p.upper() for p in item.folder)
    if (
        not item.tree
        or not folder
        or not DRIVE.fullmatch(folder[0])
        or not good_id(item.title)
        or not item.roots
    ):
        return False
    try:
        absolute(item.folder)
        for name, size in item.tree:
            absolute(name.split("/"))
            if not isinstance(size, int) or size < -1:
                return False
    except ValueError:
        return False
    files = dict(item.tree)
    if len(files) != len(item.tree):
        return False
    if item.kind == "XEX":
        root = item.roots[0]
        if len(item.roots) != 1 or files[root] != -1:
            return False
        tagged = TAG.fullmatch(root)
        managed = (
            folder[1:] == ("CONTENT", "GAMES_FREEBOT", item.title)
            and root.upper() == "XEX"
            or folder[1:] == ("CONTENT", "GAMES_FREEBOT")
            and tagged
            and tagged[1].upper() == item.title
        )
        ordinary = folder[1:] in (("GAMES",), ("CONTENT", "GAMES_FREEBOT"))
        if not (managed or ordinary and not item.issue and item.stamp):
            return False
        for path, size in item.tree:
            parts = path.upper().split("/")
            if parts[0] != root.upper() or any(
                p
                in (
                    "CONTENT",
                    "00000001",
                    "PROFILES",
                    "SAVES",
                    "SAVE",
                    "GAMES",
                    "XMTRASH",
                )
                or re.fullmatch("[A-F0-9]{16}", p)
                for p in parts
                if size < 0
            ):
                return False
            if parts[-1] == "DEFAULT.XEX" and len(parts) != 2:
                return False
        return (
            not item.launch
            or item.launch.casefold() == root.casefold() + "/default.xex"
        )
    if (
        len(folder) != 5
        or folder[1] != "CONTENT"
        or folder[2] not in (PUBLIC, "GAMES_FREEBOT")
        or folder[3] != item.title
        or TYPES.get(folder[4]) != item.kind
    ):
        return False
    if item.kind != "GOD":
        if len(files) != 1 or files.get(item.launch, -1) < 0:
            return False
        if item.kind == "TU":
            return bool(
                re.fullmatch(r"tu[0-9a-f]{8}_[0-9a-f]{8}", item.launch, re.IGNORECASE)
            )
        return bool(
            re.fullmatch(r"[\w.-]{1,42}", item.launch)
            and not item.launch.lower().endswith(
                (".bak", ".tmp", ".ini", ".xex", ".txt", ".zip", ".json")
            )
        )
    key = item.roots[0].lower().removesuffix(".data")
    if not CONTAINER.fullmatch(key):
        return False
    for path, size in item.tree:
        parts = path.lower().split("/")
        if len(parts) == 1 and parts[0] == key and size >= 0 and path == item.launch:
            continue
        if parts[0] != key + ".data":
            return False
        if not (
            len(parts) == 1
            and size == -1
            or len(parts) == 2
            and DATA.fullmatch(parts[1])
            and size >= 0
        ):
            return False
    return True


def recheck(ftp, settings, item, check=nothing):
    if not allowed(item):
        raise ValueError(tr("Этот путь доступен только для проверки."))
    verify_contents(ftp, settings, item, check)


def verify_contents(ftp, settings, item, check=nothing):
    """Read-only comparison, including copies outside managed trash locations."""
    if item.kind == "GOD":
        key = item.roots[0].lower().removesuffix(".data")
        rows = listing(ftp, item.folder)
        if {n for n in rows if n in (key, key + ".data")} != {
            n.lower() for n in item.roots
        }:
            raise ValueError(CHANGED)
    if snapshot(ftp, item.folder, item.roots, check) != item.tree:
        raise ValueError(CHANGED)
    if inspect(ftp, settings, item).stamp != item.stamp:
        raise ValueError(CHANGED)


@dataclass(frozen=True)
class Receipt:
    key: str
    item: Item

    @property
    def folder(self):
        if not re.fullmatch("[a-f0-9]{32}", self.key) or not allowed(self.item):
            raise ValueError(tr("Некорректная запись корзины."))
        return (self.item.folder[0], "XMTrash", self.key)


def receipts(root):
    records = []
    for file in sorted(
        root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    ):
        try:
            data = json.loads(file.read_bytes())
            data["folder"] = tuple(data["folder"])
            data["tree"] = tuple(tuple(row) for row in data["tree"])
            r = Receipt(file.stem, Item(**data))
            absolute(r.folder)
            records.append(r)
        except (
            AttributeError,
            IndexError,
            KeyError,
            TypeError,
            ValueError,
            OSError,
            RecursionError,
        ):
            raise ValueError(tr("Повреждена опись корзины · ") + file.name) from None
    return records


def stage(ftp, root, item):
    r = Receipt(uuid4().hex, item)
    dest = r.folder
    drive = dest[:1]
    dirs = listing(ftp, drive)
    if "xmtrash" not in dirs:
        ftp.mkd(absolute(dest[:2]))
    elif dirs["xmtrash"] != ("XMTrash", -1):
        raise ValueError(tr("На диске уже есть другой объект XMTrash."))
    if r.key in listing(ftp, dest[:2]):
        raise ValueError(tr("Конфликт имён в корзине."))
    ftp.mkd(absolute(dest))
    # Persist before RNFR/RNTO so a lost connection can never orphan a moved root.
    save(
        root / (r.key + ".json"), json.dumps(asdict(item), ensure_ascii=False).encode()
    )
    for name in item.roots:
        if listing(ftp, dest).get(name.casefold()):
            raise ValueError(CHANGED)
        ftp.rename(absolute((*item.folder, name)), absolute((*dest, name)))
    if trash_tree(ftp, r) != item.tree:
        raise ValueError(CHANGED)
    return r


def trash_tree(ftp, r):
    rows = listing(ftp, r.folder)
    names = [n for n in r.item.roots if n.casefold() in rows]
    if len(rows) != len(names):
        raise ValueError(tr("В корзине есть посторонние файлы. Операция отменена."))
    tree = snapshot(ftp, r.folder, names)
    expected = dict(r.item.tree)
    if any(expected.get(n) != s for n, s in tree):
        raise ValueError(CHANGED)
    return tree


def finish(ftp, root, r, purge):
    tree = trash_tree(ftp, r)
    ftp.cwd("/")
    if purge:
        # Only paths from the previewed receipt, under the unique trash directory.
        # An interrupted purge can be resumed without walking any new files.
        for name, size in reversed(tree):
            path = absolute((*r.folder, *name.split("/")))
            if size < 0:
                ftp.rmd(path)
            else:
                ftp.delete(path)
    else:
        original = listing(ftp, r.item.folder)
        present = dict(tree)
        moved = []
        for name in r.item.roots:
            if name in present:
                if name.casefold() in original:
                    raise ValueError(
                        tr("Путь занят. Восстановление без перезаписи невозможно.")
                    )
                moved.append(name)
            else:
                present.update(snapshot(ftp, r.item.folder, [name]))
        if present != dict(r.item.tree):
            raise ValueError(tr("Неполная корзина. Проверь файлы вручную."))
        for name in reversed(moved):
            if name.casefold() in listing(ftp, r.item.folder):
                raise ValueError(CHANGED)
            ftp.rename(absolute((*r.folder, name)), absolute((*r.item.folder, name)))
        if snapshot(ftp, r.item.folder, r.item.roots) != r.item.tree:
            raise ValueError(CHANGED)
    ftp.rmd(absolute(r.folder))
    (root / (r.key + ".json")).unlink()


def change(settings, root, action, selected, keep=None, progress=nothing):
    if action not in ("trash", "restore", "purge") or not selected:
        raise ValueError(tr("Не выбраны объекты."))
    with connection(settings) as ftp:
        if keep:
            if (
                action != "trash"
                or keep in selected
                or keep.kind != "TU"
                or keep.issue
                or any(
                    t.kind != "TU" or t.title != keep.title or t.media != keep.media
                    for t in selected
                )
            ):
                raise ValueError(tr("Другой набор TU."))
            recheck(ftp, settings, keep)
        for i, target in enumerate(selected, 1):
            progress(tr("Объект {0} из {1}", i, len(selected)))
            if action == "trash":
                recheck(ftp, settings, target)
                stage(ftp, root, target)
            else:
                if target not in receipts(root):
                    raise ValueError(tr("Опись корзины изменилась."))
                finish(ftp, root, target, action == "purge")
    return {
        "trash": tr("Перемещено в корзину"),
        "restore": tr("Восстановлено"),
        "purge": tr("Удалено из корзины"),
    }[action] + f" · {len(selected)}"
