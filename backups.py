"""Read only standard profile save directories. Publish only verified ZIP snapshots."""

import hashlib
import json
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from i18n import tr
from Xbox360 import connection, parse, validate_parts

DRIVE = re.compile(
    r"(?:hdd\d*|usb(?:mu)?\d*|onboardmu|intmu|mu\d*|mmcmu):?", re.IGNORECASE
)
PROFILE = re.compile(r"[a-f0-9]{16}", re.IGNORECASE)
TITLE = re.compile(r"[a-f0-9]{8}", re.IGNORECASE)
MANIFEST = "manifest.json"


def list_items(ftp):
    lines = []
    ftp.retrlines("LIST", lines.append)
    if any(line.startswith("l") and " -> " in line for line in lines):
        raise ValueError(tr("Символическая ссылка в каталоге сохранений."))
    rows = parse(lines)
    for name, _, _ in rows:
        validate_parts((name,))
        if any(ord(c) < 32 for c in name):
            raise ValueError(tr("Некорректное имя FTP."))
    return rows


def saves(ftp, check):
    """Descend only drive/Content/profile/title/00000001. Keep CWD for RETR."""

    def walk(parts):
        check()
        for name, folder, size in list_items(ftp):
            check()
            level = len(parts)
            if level < 5:
                if not folder:
                    continue
                if level == 0 and not DRIVE.fullmatch(name):
                    continue
                if level == 1 and name.lower() != "content":
                    continue
                if level == 2 and (not PROFILE.fullmatch(name) or name == "0" * 16):
                    continue
                if level == 3 and (
                    not TITLE.fullmatch(name) or name.upper() == "FFFE07D1"
                ):
                    continue
                if level == 4 and name != "00000001":
                    continue
            if folder:
                if level >= 16:
                    raise ValueError(tr("Слишком глубокий каталог сохранений."))
                ftp.cwd(name)
                yield from walk((*parts, name))
                ftp.cwd("..")
            else:
                if not size.isdecimal():
                    raise ValueError(tr("Неизвестный размер сохранения."))
                yield "/".join((*parts, name)), name, int(size)

    yield from walk(())


def verify(path, check=lambda: None):
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read(MANIFEST))
        if (
            not isinstance(manifest, dict)
            or not manifest
            or sorted(archive.namelist()) != sorted([*manifest, MANIFEST])
        ):
            raise ValueError(tr("Неполная опись архива."))
        for name, expected in manifest.items():
            checksum = hashlib.sha256()
            with archive.open(name) as stream:
                while block := stream.read(256 * 1024):
                    check()
                    checksum.update(block)
            if checksum.hexdigest() != expected:
                raise ValueError(tr("Не совпала контрольная сумма сохранения."))
        return manifest


def copy_file(ftp, archive, remote, name, size, check):
    checksum = hashlib.sha256()
    received = 0
    with archive.open(remote, "w", force_zip64=True) as out:

        def write(chunk):
            nonlocal received
            check()
            received += len(chunk)
            if received > size:
                raise ValueError(tr("Размер сохранения изменился в процессе чтения."))
            out.write(chunk)
            checksum.update(chunk)

        ftp.retrbinary("RETR " + name, write, blocksize=65536)
    if received != size:
        raise ValueError(tr("Передано не всё сохранение."))
    return checksum.hexdigest()


def backup(settings, folder, progress=lambda _: None, cancelled=lambda: False):
    def check():
        if cancelled():
            raise InterruptedError(tr("Копирование остановлено."))

    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    previous = max(folder.glob("saves-*.zip"), default=None)
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        path = Path(temp) / "saves.zip"
        hashes = {}
        with connection(settings) as ftp, ZipFile(path, "x") as archive:
            progress(tr("Поиск сохранений в Content…"))
            for remote, name, size in saves(ftp, check):
                check()
                if remote in hashes:
                    raise ValueError(tr("Повторяющийся путь в каталоге FTP."))
                if size + 64 * 1024**2 > shutil.disk_usage(temp).free:
                    raise ValueError(
                        tr("Недостаточно места для резервной копии на ПК.")
                    )
                progress(
                    tr(
                        "Чтение файла {0}   •   {1} МБ",
                        len(hashes) + 1,
                        f"{size / 1024**2:.2f}",
                    )
                )
                hashes[remote] = copy_file(ftp, archive, remote, name, size, check)
            if not hashes:
                raise ValueError(
                    tr("В доступных каталогах профилей сохранения не найдены.")
                )
            archive.writestr(
                MANIFEST, json.dumps(hashes, sort_keys=True, ensure_ascii=False)
            )
        progress(tr("Проверка SHA-256…"))
        if verify(path, check) != hashes:
            raise ValueError(tr("Ошибка проверки новой копии."))
        if previous:
            try:
                with ZipFile(previous) as old:
                    same = json.loads(old.read(MANIFEST)) == hashes
                if same and verify(previous, check) == hashes:
                    return previous, False, len(hashes)
            except (BadZipFile, ValueError, KeyError):
                pass
        check()
        final = folder / datetime.now().strftime("saves-%Y%m%d-%H%M%S-%f.zip")
        path.rename(final)
        return final, True, len(hashes)
