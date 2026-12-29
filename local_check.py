"""Offline BitTorrent v1 piece verification for externally downloaded games."""

import hashlib
import json
import os
import time
from pathlib import Path

import libtorrent as lt

from downloads import ERRORS, MAX_META, choices
from store import Part
from store_art import save


def fingerprint(part):
    st = part.path.lstat()
    if (
        st.st_dev,
        st.st_ino,
        st.st_mtime_ns,
    ) != part.identity or st.st_size != part.size:
        raise ValueError("Файл изменился. Обнови список.")
    return [part.size, *part.identity, st.st_ctime_ns]


def key(path):
    return hashlib.sha256(os.fsencode(os.path.normcase(path))).hexdigest()


class Checks:
    """Store only fingerprints and counts. Never copy tracker URLs or torrent data."""

    def __init__(self, root):
        self.path = Path(root) / "local-checks.json"
        self.records = {}
        if self.path.exists():
            records = json.loads(self.path.read_bytes())
            if not isinstance(records, dict):
                raise ValueError("Повреждён журнал проверки.")
            self.records = records

    def result(self, part):
        record = self.records.get(key(part.path))
        if record is None:
            return None
        if record["stamp"] != fingerprint(part):
            return "Изменён"
        return "Ошибка" if record["bad"] else "Проверено"

    def status(self, game):
        header = game.parts[-1]
        record = self.records.get(key(header.path))
        if not record or "base" not in record:
            return None
        states = [self.result(p) for p in game.parts]
        if not all(state in ("Проверено", "Ошибка") for state in states):
            return "Повторить", "Файлы изменились после сверки. Нажми «Проверить»."
        bad, total = record["base"]
        failed = [
            p.path.name for p, state in zip(game.parts, states) if state == "Ошибка"
        ]
        combined, checked = record.get("combined", (bad, total))
        summary = (
            f" Игра и дополнения: несовпадений {combined} из {checked}."
            if checked > total
            else ""
        )
        if failed or bad:
            names = ", ".join(failed[:3]) + (" и другие" if len(failed) > 3 else "")
            return (
                f"Ошибок · {bad}",
                f"В игре не совпало блоков {bad} из {total} ({names}).{summary} Перепроверь раздачу в торрент-клиенте, докачай файлы и повтори сверку.",
            )
        return "Проверено", f"Все блоки игры совпали ({total}).{summary}"


def locations(game):
    header = game.parts[-1].path
    # Bound discovery to nearby directories and the client's local metadata.
    yield from list(header.parents)[:4]
    if os.name == "nt":
        app = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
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


def match(game, path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_META:
        return None
    with path.open("rb") as stream:
        raw = stream.read(MAX_META + 1)
    if len(raw) > MAX_META:
        return None
    info = lt.torrent_info(raw)
    if not info.info_hashes().has_v1():
        return None
    files = info.files()
    header = game.parts[-1].path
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


def find_manifest(game, selected=None, cancelled=lambda: False):
    if selected:
        return match(game, selected)
    for folder in locations(game):
        for path in folder.glob("*.torrent"):
            if cancelled():
                raise InterruptedError("Сверка остановлена.")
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
    selected = {}
    stamps = {}
    pieces = set()
    for i in indices | extras:
        path = root / files.file_path(i)
        if (
            not path.is_relative_to(game.parts[-1].path.parents[1])
            or path.resolve() != path
        ):
            raise ValueError("Недопустимый путь в комплекте.")
        if i in extras and not path.is_file():
            continue
        part = parts.get(path) or Part.from_path(path, 2**32 - 1)
        if part.size != files.file_size(i):
            raise ValueError(f"{path.name}: неверный размер.")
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
                    f"Для проверки блока {piece + 1} нужен соседний файл {Path(files.file_path(i)).name}. Проверь раздачу в клиенте."
                )
            with selected[i].open() as source:
                source.seek(span.offset)
                while left:
                    if cancelled():
                        raise InterruptedError("Сверка остановлена.")
                    block = source.read(min(left, 1024 * 1024))
                    if not block:
                        raise ValueError("Файл оборвался при проверке.")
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
            raise ValueError("Файл изменился во время сверки.")
        records[key(part.path)] = {"stamp": stamps[i], "bad": failed[i]}
    records[key(game.parts[-1].path)]["base"] = [len(bad & base), len(base)]
    records[key(game.parts[-1].path)]["combined"] = [len(bad), len(pieces)]
    if cancelled():
        raise InterruptedError("Сверка остановлена.")
    save(checks.path, json.dumps(records).encode())
    checks.records = records
    return len(bad), len(pieces)
