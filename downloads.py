"""Embedded BitTorrent tasks. Incomplete files stay outside the normal store scan."""

import base64
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import libtorrent as lt

from i18n import tr
from store import CONTAINER, MAX_DATA, MAX_TITLES, package
from store_art import save
from XboxTemp import TITLES

MAX_META = 8 * 1024 * 1024
RESERVE = 256 * 1024 * 1024
ERRORS = (OSError, RuntimeError, ValueError, TypeError, OverflowError)
FLAGS = lt.torrent_flags
CHECKING = (lt.torrent_status.checking_files, lt.torrent_status.checking_resume_data)
SESSION = {
    "enable_upnp": False,
    "enable_natpmp": False,
    "enable_lsd": False,
    "listen_interfaces": "0.0.0.0:0",
    "ssrf_mitigation": True,
    "alert_mask": lt.alert.category_t.status_notification
    | lt.alert.category_t.error_notification,
}


def gib(size):
    return tr("{0} ГиБ", f"{size / 1024**3:.2f}")


def identity(hashes):
    if hashes.has_v1():
        return str(hashes.v1)
    if hashes.has_v2():
        return str(hashes.v2)
    raise ValueError(tr("Нет идентификатора раздачи"))


@dataclass(frozen=True)
class Choice:
    path: str
    indices: tuple
    size: int
    extras: tuple = ()

    @property
    def title(self):
        return Path(self.path).parts[-3].upper()

    @property
    def name(self):
        return TITLES.get(self.title, self.title)


def choices(info):
    files = info.files()
    if not 1 <= files.num_files() <= 50000:
        raise ValueError(tr("Слишком много файлов"))
    headers = {}
    parts = {}
    addons = {}
    for i in range(files.num_files()):
        path = Path(files.file_path(i))
        if (
            path.anchor
            or any(":" in part for part in path.parts)
            or ".." in path.parts
            or files.file_flags(i) & files.flag_symlink
        ):
            raise ValueError(tr("Ссылки и внешние пути запрещены"))
        if files.file_flags(i) & files.flag_pad_file:
            continue
        if (
            0 < files.file_size(i) < 2**32
            and path.parent.name.upper() in ("00000002", "000B0000")
            and not path.name.startswith(".")
            and not path.name.upper().startswith("TU_")
        ):
            addons.setdefault(str(path.parent.parent).casefold(), []).append(
                (i, files.file_size(i))
            )
        if not 0 < files.file_size(i) <= MAX_DATA:
            continue
        if (
            CONTAINER.fullmatch(path.name)
            and path.parent.name == "00007000"
            and re.fullmatch(r"[a-fA-F0-9]{8}", path.parent.parent.name)
        ):
            headers[str(path).casefold()] = i
        if path.parent.name.lower().endswith(".data") and re.fullmatch(
            "data[0-9]{4}", path.name, re.IGNORECASE
        ):
            parts.setdefault(str(path.parent)[:-5].casefold(), []).append(
                (int(path.name[-4:]), i)
            )
    result = []
    for path, index in headers.items():
        data = sorted(parts.get(path, []))
        if not data or any(n != k for k, (n, _) in enumerate(data)):
            continue
        indices = (index, *(i for _, i in data))
        result.append(
            Choice(
                files.file_path(index),
                indices,
                sum(files.file_size(i) for i in indices),
                tuple(addons.get(str(Path(path).parents[1]), ())),
            )
        )
    if not 1 <= len(result) <= MAX_TITLES:
        raise ValueError(tr("Нет комплектов GOD с контейнером и файлами Data0000…"))
    return result


def selection(options, selected, with_extras):
    indices = set()
    extra = {}
    size = 0
    for opt in options:
        if opt.path in selected:
            size += opt.size
            indices.update(opt.indices)
            if with_extras:
                extra.update(opt.extras)
    return indices.union(extra), size + sum(extra.values())


def signature(game):
    return [[p.size, *p.identity] for p in game.parts]


def check_space(folder, need):
    if shutil.disk_usage(folder).free < need + RESERVE:
        raise ValueError(
            tr("Недостаточно места. Нужно {0} с запасом.", gib(need + RESERVE))
        )


@dataclass
class Task:
    key: str
    root: Path
    name: str
    source: bytes
    selected: list = field(default_factory=list)
    verified: dict = field(default_factory=dict)
    total: int = 0
    done: int = 0
    speed: int = 0
    state: str = tr("Пауза")
    handle: object = None
    checking: bool = False
    paused: bool = False
    with_extras: bool = False

    @property
    def folder(self):
        return self.root / (".xm-" + self.key)

    @property
    def magnet(self):
        return self.source.startswith(b"magnet:?")

    def options(self):
        return choices(lt.torrent_info(self.source))

    def extra_paths(self, header):
        if not self.with_extras:
            return []
        info = lt.torrent_info(self.source)
        files = info.files()
        return [
            self.folder / files.file_path(i)
            for opt in choices(info)
            if opt.path in self.selected and self.folder / opt.path == header
            for i, _ in opt.extras
        ]

    def games(self):
        if not self.verified or self.folder.is_symlink():
            return []
        result = []
        for path, stamp in self.verified.items():
            header = self.folder / path
            if header.resolve() != header:
                raise ValueError(tr("Путь к игре изменился"))
            game = package(header)
            if signature(game) != stamp:
                raise ValueError(tr("Файлы изменились. Проверь загрузку."))
            result.append(game)
        return result

    def snapshot(self):
        return json.dumps(
            {
                "root": str(self.root),
                "name": self.name,
                "source": base64.b64encode(self.source).decode("ascii"),
                "selected": self.selected,
                "with_extras": self.with_extras,
                "verified": self.verified,
                "total": self.total,
                "done": self.done,
            },
            ensure_ascii=False,
        ).encode()


class Downloads:
    def __init__(self, directory, session_settings=None):
        self.directory = Path(directory)
        self.settings = (
            SESSION if session_settings is None else SESSION | session_settings
        )
        self.session = None
        self.tasks = {}
        self.warning = ""
        for path in self.directory.glob("*.json"):
            try:
                if path.stat().st_size > MAX_META * 2:
                    raise ValueError()
                data = json.loads(path.read_bytes())
                task = self.parse(
                    base64.b64decode(data["source"], validate=True), Path(data["root"])
                )
                if task.key != path.stem or not isinstance(data["selected"], list):
                    raise ValueError()
                if not task.magnet:
                    options = {c.path: c for c in task.options()}
                    task.selected = data["selected"]
                    if any(k not in options for k in task.selected):
                        raise ValueError()
                    task.with_extras = data.get("with_extras") is True
                    _, task.total = selection(
                        options.values(), task.selected, task.with_extras
                    )
                    task.done = min(task.total, max(0, int(data["done"])))
                    if data["verified"] and set(data["verified"]) == set(task.selected):
                        task.verified = data["verified"]
                        task.state = tr("Проверено")
                    elif not task.selected:
                        task.state = tr("Выбери игры")
                self.tasks[task.key] = task
            except ERRORS + (KeyError,):
                self.warning = tr("Не удалось восстановить часть очереди.")

    def parse(self, raw, root):
        if not 0 < len(raw) <= MAX_META:
            raise ValueError(tr("Пустой файл или размер больше 8 МиБ"))
        if raw.startswith(b"magnet:?"):
            if len(raw) > 16384:
                raise ValueError(tr("Слишком длинная magnet-ссылка"))
            params = lt.parse_magnet_uri(raw.decode())
            key = identity(params.info_hashes)
            name = params.name or "Magnet · " + key[:10]
        else:
            info = lt.torrent_info(raw)
            key = identity(info.info_hashes())
            name = info.name()
            choices(info)
        if key in self.tasks:
            raise ValueError(tr("Раздача уже есть в очереди"))
        return Task(key, Path(root).resolve(), name[:200], raw)

    def persist(self, t):
        save(self.directory / (t.key + ".json"), t.snapshot())

    def add(self, t, selected, with_extras=False):
        if t.key in self.tasks and self.tasks[t.key] is not t:
            raise ValueError(tr("Раздача уже добавлена"))
        if not t.magnet:
            options = [c for c in t.options() if c.path in selected]
            if not options:
                raise ValueError(tr("Выбери игру"))
            t.selected = [c.path for c in options]
            t.with_extras = with_extras
            _, t.total = selection(options, t.selected, with_extras)
            # Do not promise the same free space to several simultaneous jobs.
            reserved = sum(
                max(0, other.total - other.done)
                for other in self.tasks.values()
                if other is not t
                and other.handle
                and other.root.stat().st_dev == t.root.stat().st_dev
            )
            check_space(t.root, t.total + reserved)
        self.persist(t)
        self.tasks[t.key] = t
        self.start(t)

    def start(self, t):
        if t.handle is not None:
            if t.paused:
                t.handle.resume()
                t.paused = False
                t.state = tr("Запуск…")
            return
        if t.folder.is_symlink() or not t.root.is_dir() or t.root.resolve() != t.root:
            raise ValueError(tr("Проверь папку загрузки"))
        t.folder.mkdir(mode=0o700, exist_ok=True)
        if any(p.is_symlink() for p in t.folder.rglob("*")):
            raise ValueError(tr("В папке загрузки обнаружены символические ссылки"))
        if t.magnet:
            params = lt.parse_magnet_uri(t.source.decode())
            params.flags |= FLAGS.upload_mode | FLAGS.default_dont_download
        else:
            params = lt.add_torrent_params()
            params.ti = lt.torrent_info(t.source)
            indices, _ = selection(choices(params.ti), t.selected, t.with_extras)
            if not indices:
                raise ValueError(tr("Выбери игры для загрузки"))
            params.file_priorities = [
                4 if i in indices else 0 for i in range(params.ti.num_files())
            ]
        params.save_path = str(t.folder)
        params.flags &= ~(FLAGS.auto_managed | FLAGS.paused)
        params.flags |= FLAGS.override_web_seeds
        params.url_seeds = []
        params.http_seeds = []
        if self.session is None:
            self.session = lt.session(self.settings)
        t.verified = {}
        self.persist(t)
        t.handle = self.session.add_torrent(params)
        t.checking = t.paused = False
        t.state = tr("Получаю список…") if t.magnet else tr("Запуск…")

    def pause(self, t):
        if t.handle is not None:
            t.handle.pause()
            t.paused = True
            t.speed = 0
            t.state = tr("Пауза")
            self.persist(t)

    def stop(self, t):
        if t.handle is not None:
            self.session.remove_torrent(t.handle)
            t.handle = None
        t.paused = t.checking = False
        t.speed = 0

    def forget(self, t):
        self.stop(t)
        (self.directory / (t.key + ".json")).unlink(missing_ok=True)
        del self.tasks[t.key]

    def close(self):
        for t in self.tasks.values():
            if t.handle is not None:
                self.stop(t)
                try:
                    self.persist(t)
                except OSError:
                    # The task and selection were saved before the first byte.
                    # Existing data will be rechecked even if this progress update fails.
                    continue
        self.session = None

    def poll(self):
        if self.session is None:
            return False
        checked = [
            a.handle
            for a in self.session.pop_alerts()
            if isinstance(a, lt.torrent_checked_alert)
        ]
        changed = False
        for t in self.tasks.values():
            if t.handle is None or t.paused:
                continue
            try:
                self.update(t, checked)
            except ERRORS as exc:
                self.stop(t)
                t.state = tr("Ошибка · ") + str(exc)[:160]
            if t.handle is None:
                changed = True
        if not any(t.handle is not None for t in self.tasks.values()):
            self.session = None
        return changed

    def update(self, t, checked):
        h = t.handle
        s = h.status()
        if s.errc.value():
            raise ValueError(s.errc.message())
        if t.magnet:
            if s.has_metadata:
                h.pause()
                info = h.torrent_file()
                choices(info)
                meta = lt.create_torrent(info)
                for tracker in h.trackers():
                    meta.add_tracker(tracker["url"], tracker["tier"])
                raw = lt.bencode(meta.generate())
                if (
                    len(raw) > MAX_META
                    or identity(lt.torrent_info(raw).info_hashes()) != t.key
                ):
                    raise ValueError(tr("Неверные метаданные magnet"))
                self.stop(t)
                t.source = raw
                t.name = info.name()[:200]
                t.state = tr("Выбери игры")
                self.persist(t)
            return
        t.speed = s.download_payload_rate
        t.done = (
            min(t.total, s.total_wanted_done)
            if s.is_finished
            else min(t.total - 1, s.total_wanted_done)
        )
        if t.checking or s.state in CHECKING:
            t.state = tr("Сверка · {0} %", f"{s.progress * 100:.0f}")
            if not t.checking or h not in checked:
                return
            t.checking = False
            if not s.is_finished:
                t.state = tr("Дозагрузка…")
                return
            # BitTorrent hashes whole pieces. The last piece may include bytes
            # of an unselected file, so total_wanted can exceed the selected size.
            files = h.torrent_file().files()
            progress = h.file_progress()
            indices, _ = selection(t.options(), t.selected, t.with_extras)
            if any(progress[i] != files.file_size(i) for i in indices):
                raise ValueError(tr("Не все файлы выбраны"))
            h.pause()
            stamps = {}
            for path in t.selected:
                header = t.folder / path
                if header.resolve() != header:
                    raise ValueError(tr("Путь к игре изменился"))
                stamps[path] = signature(package(header))
            self.stop(t)
            t.done = t.total
            t.verified = stamps
            self.persist(t)
            t.state = tr("Проверено")
        elif (
            s.is_finished
            and s.total_wanted_done == s.total_wanted
            and s.total_wanted >= t.total
        ):
            t.state = tr("Сверка файлов…")
            t.checking = True
            h.force_recheck()
        else:
            t.state = (
                tr("Загрузка · {0} пиров", s.num_peers)
                if s.num_peers
                else tr("Поиск пиров…")
            )
