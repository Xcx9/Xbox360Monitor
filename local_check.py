"""Offline BitTorrent v1 piece verification for externally downloaded games."""

import hashlib
import json
import os
import time
from pathlib import Path

import libtorrent as lt

from downloads import ERRORS, MAX_META, Choice, choices
from i18n import tr
from store import Part, XexPackage
from store_art import save


def fingerprint(part):
    st = part.path.lstat()
    if (
        st.st_dev,
        st.st_ino,
        st.st_mtime_ns,
    ) != part.identity or st.st_size != part.size:
        raise ValueError(tr("Файл изменился. Обнови список."))
    return [part.size, *part.identity, st.st_ctime_ns]


def key(path):
    return hashlib.sha256(os.fsencode(os.path.normcase(path))).hexdigest()


def inventory(game):
    # Per-file stamps alone cannot detect a removed file in an unpacked game.
    paths = sorted(key(p.path) for p in game.parts)
    return hashlib.sha256("".join(paths).encode("ascii")).hexdigest()


class Checks:
    """Store only fingerprints and counts. Never copy tracker URLs or torrent data."""

    def __init__(self, root):
        self.path = Path(root) / "local-checks.json"
        self.records = {}
        if self.path.exists():
            records = json.loads(self.path.read_bytes())
            if not isinstance(records, dict):
                raise ValueError(tr("Повреждён журнал проверки."))
            self.records = records

    def result(self, part):
        record = self.records.get(key(part.path))
        if record is None:
            return None
        if record["stamp"] != fingerprint(part):
            return tr("Изменён")
        return tr("Ошибка") if record["bad"] else tr("Проверено")

    def status(self, game):
        header = game.parts[-1]
        record = self.records.get(key(header.path))
        if not record or "base" not in record:
            return None
        if isinstance(game, XexPackage) and record.get("inventory") != inventory(game):
            return tr("Повторить"), tr("Состав папки XEX изменился. Нажми «Проверить».")
        states = [self.result(p) for p in game.parts]
        if not all(state in (tr("Проверено"), tr("Ошибка")) for state in states):
            return tr("Повторить"), tr(
                "Файлы изменились после сверки. Нажми «Проверить»."
            )
        bad, total = record["base"]
        failed = [
            p.path.name for p, state in zip(game.parts, states) if state == tr("Ошибка")
        ]
        combined, checked = record.get("combined", (bad, total))
        summary = (
            tr(" Игра и дополнения: несовпадений {0} из {1}.", combined, checked)
            if checked > total
            else ""
        )
        if failed or bad:
            names = ", ".join(failed[:3]) + (tr(" и другие") if len(failed) > 3 else "")
            return (
                tr("Ошибок · {0}", bad),
                tr(
                    "В игре не совпало блоков {0} из {1} ({2}).{3} Перепроверь раздачу в торрент-клиенте, докачай файлы и повтори сверку.",
                    bad,
                    total,
                    names,
                    summary,
                ),
            )
        return tr("Проверено"), tr("Все блоки игры совпали ({0}).{1}", total, summary)


def locations(game):
    header = game.parts[-1].path
    # Bound discovery to nearby directories and the client's local metadata.
    yield from list(header.parents)[:4]
    if os.name == "nt":
        app = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        roaming = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
        yield roaming / "uTorrent"
        yield roaming / "BitTorrent"
        yield app / "transmission/torrents"
        yield app / "qBittorrent/BT_backup"
    else:
        yield (
            Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
            / "transmission/torrents"
        )
        yield (
            Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
            / "qBittorrent/BT_backup"
        )
    yield Path.home() / "Downloads"


def metadata(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_META:
        return None
    with path.open("rb") as stream:
        raw = stream.read(MAX_META + 1)
    if len(raw) > MAX_META:
        return None
    info = lt.torrent_info(raw)
    if not info.info_hashes().has_v1():
        return None
    return info


def match(game, path):
    info = metadata(path)
    if info is None:
        return None
    files = info.files()
    header = game.parts[-1].path
    if isinstance(game, XexPackage):
        if not 1 <= files.num_files() <= 50000:
            return None
        root = header.parent.parent
        expected = {p.path for p in game.parts}
        indices = []
        for i in range(files.num_files()):
            flags = files.file_flags(i)
            if flags & files.flag_pad_file:
                continue
            path = Path(files.file_path(i))
            if (
                path.anchor
                or ".." in path.parts
                or flags & files.flag_symlink
                or root / path not in expected
            ):
                return None
            expected.remove(root / path)
            indices.append(i)
        if not expected:
            return (
                info,
                root,
                Choice(str(header.relative_to(root)), tuple(indices), game.size),
            )
        return None
    for option in choices(info):
        if option.title != game.title_id or Path(option.path).name != header.name:
            continue
        depth = len(Path(option.path).parts)
        if depth > len(header.parents):
            continue
        root = header.parents[depth - 1]
        paths = {i: root / files.file_path(i) for i in option.indices}
        if set(paths.values()) == {p.path for p in game.parts} and len(paths) == len(
            game.parts
        ):
            return info, root, option
    return None


class ManifestIndex:
    """Keep only candidate file names in memory between catalog scans."""

    def __init__(self):
        self.cache = {}

    def candidates(self, folder, cancelled):
        result = {}
        if folder.is_symlink() or folder.is_junction():
            return result
        for path in folder.glob("*.torrent"):
            if cancelled():
                raise InterruptedError(tr("Сверка остановлена."))
            try:
                st = path.lstat()
                stamp = (st.st_size, st.st_mtime_ns, st.st_ino)
                previous, names = self.cache.get(path, (None, ()))
                if previous != stamp:
                    info = metadata(path)
                    names = set()
                    if info and 0 < info.num_files() <= 50000:
                        files = info.files()
                        for i in range(files.num_files()):
                            name = Path(files.file_path(i))
                            if (
                                name.name.casefold() == "default.xex"
                                or name.parent.name == "00007000"
                            ):
                                names.add(name.name.casefold())
                    self.cache[path] = stamp, names
                for name in names:
                    result.setdefault(name, []).append(path)
            except ERRORS + (IndexError,):
                continue
        return result

    def lookup(self, game, roots, folders, cancelled):
        header = game.parts[-1].path.name.casefold()
        for folder in dict.fromkeys((*locations(game), *roots)):
            if cancelled():
                raise InterruptedError(tr("Сверка остановлена."))
            if folder not in folders:
                try:
                    folders[folder] = self.candidates(folder, cancelled)
                except InterruptedError:
                    raise
                except OSError:
                    folders[folder] = {}
            for path in folders[folder].get(header, ()):
                try:
                    found = match(game, path)
                    if found and found[2].size == game.size:
                        return path
                except ERRORS + (IndexError,):
                    continue
        return None


def find_manifest(game, selected=None, cancelled=lambda: False):
    if selected:
        return match(game, selected)
    for folder in locations(game):
        for path in folder.glob("*.torrent"):
            if cancelled():
                raise InterruptedError(tr("Сверка остановлена."))
            try:
                result = match(game, path)
                if result:
                    return result
            except ERRORS + (IndexError,):
                continue
    return None


def verify(game, manifest, checks, progress=lambda *_: None, cancelled=lambda: False):
    """Hash each relevant piece once, including bytes across two file boundaries."""
    info, root, option = manifest
    files = info.files()
    parts = {p.path: p for p in game.parts}
    indices = set(option.indices)
    extras = {i for i, _ in option.extras}
    header = game.parts[-1].path
    folder = header.parent if isinstance(game, XexPackage) else header.parents[1]
    selected = {}
    stamps = {}
    pieces = set()
    for i in indices | extras:
        path = root / files.file_path(i)
        if not path.is_relative_to(folder) or path.resolve() != path:
            raise ValueError(tr("Недопустимый путь в комплекте."))
        if i in extras and not path.is_file():
            continue
        part = parts.get(path) or Part.from_path(path, 2**32 - 1)
        if part.size != files.file_size(i):
            raise ValueError(tr("{0}: неверный размер.", path.name))
        selected[i] = part
        stamps[i] = fingerprint(part)
        offset = files.file_offset(i)
        pieces.update(
            range(
                offset // info.piece_length(),
                (offset + part.size - 1) // info.piece_length() + 1,
            )
        )

    bad = set()
    base = set()
    failed = {i: 0 for i in selected}
    last = 0
    for count, piece in enumerate(sorted(pieces), 1):
        spans = info.map_block(piece, 0, info.piece_size(piece))
        digest = hashlib.sha1()
        if any(s.file_index in indices for s in spans):
            base.add(piece)
        for span in spans:
            i = span.file_index
            left = span.size
            if files.file_flags(i) & files.flag_pad_file:
                while left:
                    length = min(left, 1024 * 1024)
                    digest.update(bytes(length))
                    left -= length
                continue
            if i not in selected:
                raise ValueError(
                    tr(
                        "Для проверки блока {0} нужен соседний файл {1}. Проверь раздачу в клиенте.",
                        piece + 1,
                        Path(files.file_path(i)).name,
                    )
                )
            with selected[i].open() as source:
                source.seek(span.offset)
                while left:
                    if cancelled():
                        raise InterruptedError(tr("Сверка остановлена."))
                    block = source.read(min(left, 1024 * 1024))
                    if not block:
                        raise ValueError(tr("Файл оборвался при проверке."))
                    digest.update(block)
                    left -= len(block)
        if digest.digest() != info.hash_for_piece(piece):
            bad.add(piece)
            for span in spans:
                if span.file_index in failed:
                    failed[span.file_index] += 1
        now = time.monotonic()
        if now - last >= 0.25 or count == len(pieces):
            progress(count, len(pieces), len(bad))
            last = now

    records = checks.records.copy()
    for i, part in selected.items():
        if fingerprint(part) != stamps[i] or part.path.resolve() != part.path:
            raise ValueError(tr("Файл изменился во время сверки."))
        records[key(part.path)] = {"stamp": stamps[i], "bad": failed[i]}
    records[key(game.parts[-1].path)]["base"] = [len(bad & base), len(base)]
    records[key(game.parts[-1].path)]["combined"] = [len(bad), len(pieces)]
    if isinstance(game, XexPackage):
        records[key(header)]["inventory"] = inventory(game)
    if cancelled():
        raise InterruptedError(tr("Сверка остановлена."))
    save(checks.path, json.dumps(records).encode())
    checks.records = records
    return len(bad), len(pieces)
