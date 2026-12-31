"""Repair only GOD DataNNNN parts listed by a completed SHA-256 comparison."""

import hashlib
from uuid import uuid4

from console_scan import CHANGED, DATA, absolute, listing, nothing
from console_trash import recheck
from i18n import tr
from local_check import Checks
from Xbox360 import connection


def checksum(ftp, path):
    digest = hashlib.sha256()
    ftp.retrbinary("RETR " + absolute(path), digest.update, 256 * 1024)
    return digest.digest()


def repair(settings, item, plan, root, progress=nothing):
    game, changes = plan
    if (
        item.kind != "GOD"
        or not item.launch
        or game.title_id != item.title
        or game.container.casefold() != item.launch.casefold()
        or not changes
    ):
        raise ValueError(tr("Нужна точная копия GOD."))
    checked = Checks(root).status(game)
    if not checked or checked[0] != tr("Проверено"):
        raise ValueError(tr("Сначала сверь эту игру по .torrent в магазине."))
    folder = next(
        (n for n in item.roots if n.lower().endswith(".data")), item.launch + ".data"
    )
    target = (*item.folder, folder)
    temp = (item.folder[0], "XMRepair", uuid4().hex)
    with connection(settings) as ftp:
        recheck(ftp, settings, item)
        with game.parts[-1].open() as stream:
            if (
                checksum(ftp, (*item.folder, item.launch))
                != hashlib.file_digest(stream, "sha256").digest()
            ):
                raise ValueError(tr("Разные контейнеры GOD."))
        if folder not in item.roots:
            ftp.mkd(absolute(target))
        if "xmrepair" not in listing(ftp, temp[:1]):
            ftp.mkd(absolute(temp[:2]))
        ftp.mkd(absolute(temp))
        for i, (part, previous) in enumerate(changes, 1):
            name = part.path.name
            if not DATA.fullmatch(name) or part not in game.parts[:-1]:
                raise ValueError(tr("Ожидается файл Data."))
            progress(f"{i} / {len(changes)} · {name} · " + absolute(temp))
            stage = (*temp, name + ".new")
            original = (*temp, name + ".old")
            if listing(ftp, temp).get(stage[-1].lower()) or listing(ftp, temp).get(
                original[-1].lower()
            ):
                raise ValueError(CHANGED)
            with part.open() as stream:
                digest = hashlib.file_digest(stream, "sha256").digest()
            with part.open() as stream:
                ftp.storbinary("STOR " + absolute(stage), stream, 256 * 1024)
            if checksum(ftp, stage) != digest or Checks(root).result(part) != tr(
                "Проверено"
            ):
                raise ValueError(tr("Сверка новой части не прошла."))
            current = listing(ftp, target).get(name.lower())
            dest = (*target, current[0] if current else name)
            if previous is None:
                if current:
                    raise ValueError(CHANGED)
            else:
                if not current or checksum(ftp, dest) != previous:
                    raise ValueError(CHANGED)
                ftp.rename(absolute(dest), absolute(original))
            if name.lower() in listing(ftp, target):
                raise ValueError(CHANGED)
            ftp.rename(absolute(stage), absolute(dest))
            if checksum(ftp, dest) != digest:
                raise ValueError(tr("Проверь записанный файл ") + name)
    return tr(
        "Восстановлено частей · {0}. Папка резервных копий · ", len(changes)
    ) + absolute(temp)
