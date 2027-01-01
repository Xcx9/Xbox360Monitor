"""Private LAN catalog of complete local Xbox 360 Games on Demand packages."""

import errno
import hashlib
import ipaddress
import os
import re
import socket
import stat
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from i18n import tr
from XboxTemp import TITLES

PORT = 8765
BLOCK = 256 * 1024
MAX_DATA = 170459136
MAX_TITLES = 500
CONTAINER = re.compile("[a-zA-Z0-9]{20,37}")


@dataclass(frozen=True)
class Part:
    path: Path
    size: int
    identity: tuple

    @classmethod
    def from_path(cls, path, limit=MAX_DATA):
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= limit:
            raise ValueError(tr("Недопустимый файл {0}", path.name))
        return cls(path, st.st_size, (st.st_dev, st.st_ino, st.st_mtime_ns))

    @contextmanager
    def open(self):
        if os.name == "nt":
            if self.path.resolve() != self.path or self.path.is_symlink():
                raise ValueError(tr("Ссылки на файлы запрещены"))
            fd = os.open(self.path, os.O_RDONLY | os.O_BINARY)
        else:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(fd)
            if (
                st.st_dev,
                st.st_ino,
                st.st_mtime_ns,
            ) != self.identity or st.st_size != self.size:
                raise ValueError(tr("Файл изменился. Обнови каталог."))
            yield stream

    def settled(self, cutoff=None):
        # Preallocated torrent files can have their final size before receiving the data.
        if cutoff is None:
            cutoff = time.time_ns() - 45_000_000_000
        if self.identity[2] > cutoff:
            return False
        try:
            with self.open() as stream:
                if os.name == "nt":
                    return (
                        not self.path.stat().st_file_attributes
                        & stat.FILE_ATTRIBUTE_SPARSE_FILE
                    )
                try:
                    return os.lseek(stream.fileno(), 0, os.SEEK_HOLE) >= self.size
                except OSError as exc:
                    return exc.errno in (errno.EINVAL, errno.ENOTSUP)
        except (ValueError, OSError):
            return False

    def checksum(self):
        with self.open() as stream:
            return os.fstat(stream.fileno()).st_ctime_ns, hashlib.file_digest(
                stream, "sha1"
            ).hexdigest()


@dataclass(frozen=True)
class Package:
    title_id: str
    container: str
    name: str
    parts: tuple

    @property
    def size(self):
        return sum(p.size for p in self.parts)

    @property
    def key(self):
        return self.title_id + "_" + self.container

    @property
    def network_compatible(self):
        # Already deployed XMStore v1 clients reject the whole catalog if
        # any container contains non-hex characters such as a language tag.
        return bool(re.fullmatch("[0-9A-F]{20,37}", self.container))

    def readiness(self):
        cutoff = time.time_ns() - 45_000_000_000
        for part in self.parts:
            if part.identity[2] > cutoff:
                return (
                    tr("Ожидание"),
                    tr(
                        "{0} недавно изменён. Повторная проверка через 45 секунд без изменений.",
                        part.path.name,
                    ),
                )
            if not part.settled(cutoff):
                return (
                    tr("Нужна сверка"),
                    tr(
                        "{0}: файл недоступен или есть незаписанные участки. Нажми «Проверить», чтобы сверить с .torrent.",
                        part.path.name,
                    ),
                )
        return (
            tr("Готово"),
            tr("Размеры и состав в порядке. Для сверки по .torrent нажми «Проверить»."),
        )

    def ready_to_serve(self):
        return self.readiness()[0] == tr("Готово")


@dataclass(frozen=True)
class XexPackage(Package):
    media: str

    @property
    def network_compatible(self):
        return False

    def readiness(self, cutoff=None):
        return (
            tr("Нужна сверка"),
            tr(
                "Распакованная игра XEX. Нажми «Проверить», чтобы сверить состав папки с .torrent перед переносом на USB."
            ),
        )


def xex_ids(stream, size):
    """Read the Title ID and Media ID from XEX2 execution metadata."""
    data = stream.read(24)
    limit = int.from_bytes(data[8:12], "big")
    count = int.from_bytes(data[20:24], "big")
    end = 24 + 8 * count
    if data[:4] != b"XEX2" or not 1 <= count <= 1024 or not end <= limit <= size:
        raise ValueError(tr("Некорректный заголовок XEX2"))
    table = stream.read(8 * count)
    if len(table) != 8 * count:
        raise ValueError(tr("Неполная таблица XEX2"))
    offsets = [pos for tag, pos in struct.iter_unpack(">II", table) if tag == 0x40006]
    if len(offsets) != 1 or not end <= offsets[0] <= limit - 24:
        raise ValueError(tr("Нет сведений об игре в XEX2"))
    stream.seek(offsets[0])
    info = stream.read(24)
    title = info[12:16].hex().upper()
    media = info[:4].hex().upper()
    if len(info) != 24 or title in ("00000000", "FFFFFFFF") or title.startswith("FFFE"):
        raise ValueError(tr("Системный или неизвестный Title ID в XEX2"))
    return title, media


def xex_package(header):
    """Read XEX2 execution metadata without loading or running the executable."""
    root = header.parent
    if header.name.casefold() != "default.xex" or header.resolve() != header:
        raise ValueError(tr("Ожидается default.xex в папке игры"))
    launch = Part.from_path(header, 2**32 - 1)
    with launch.open() as stream:
        title, media = xex_ids(stream, launch.size)

    def fail(exc):
        raise exc

    parts = []
    seen = set()
    for folder, dirs, files in os.walk(root, onerror=fail):
        path = Path(folder)
        for name in dirs + files:
            item = path / name
            relative = str(item.relative_to(root)).casefold()
            if (
                relative in seen
                or item.is_symlink()
                or (os.name == "nt" and item.is_junction())
            ):
                raise ValueError(tr("Ссылка или повтор имени в XEX · {0}", name))
            seen.add(relative)
            if len(seen) > 50000:
                raise ValueError(tr("Слишком много файлов XEX"))
        for name in files:
            item = path / name
            if item == header or name.lower().endswith(".torrent"):
                continue
            if name.lower() == "default.xex":
                raise ValueError(tr("Вложенная игра XEX. Выбери отдельную папку."))
            parts.append(Part.from_path(item, 2**32 - 1))
    parts.sort(key=lambda part: part.path)
    return XexPackage(
        title, "XEX" + media, TITLES.get(title, root.name), (*parts, launch), media
    )


def package(header):
    if header.name.casefold() == "default.xex":
        return xex_package(header)
    title = header.parent.parent.name.upper()
    if not re.fullmatch("[0-9A-F]{8}", title) or title in (
        "00000000",
        "FFFFFFFF",
        "FFFE07D1",
    ):
        raise ValueError(tr("Неизвестный Title ID"))
    if not CONTAINER.fullmatch(header.name) or header.parent.name != "00007000":
        raise ValueError(tr("Ожидается контейнер GOD"))
    first = Part.from_path(header)
    with first.open() as f:
        data = f.read(0x410)
    if (
        len(data) < 0x410
        or data[:4] not in (b"LIVE", b"PIRS")
        or data[0x344:0x348] != b"\0\0\x70\0"
        or data[0x360:0x364].hex().upper() != title
    ):
        raise ValueError(tr("{0} · неверный заголовок GOD", title))
    count = int.from_bytes(data[0x39D:0x3A1], "big")
    if not 1 <= count <= 9999:
        raise ValueError(tr("{0} · неверное число частей", title))
    dirs = [
        p
        for p in header.parent.iterdir()
        if p.name.lower() == header.name.lower() + ".data"
        and not p.is_symlink()
        and p.is_dir()
    ]
    if len(dirs) != 1:
        raise ValueError(tr("{0} · нет папки данных", title))
    files = sorted(
        (
            p
            for p in dirs[0].iterdir()
            if re.fullmatch(r"data[0-9]{4}", p.name, re.IGNORECASE)
        ),
        key=lambda p: p.name.lower(),
    )
    if len(files) != count or any(
        p.name.lower() != f"data{i:04d}" for i, p in enumerate(files)
    ):
        raise ValueError(tr("{0} · неполный набор файлов Data", title))
    # Transfer the small launch container last, after all game data.
    parts = tuple(Part.from_path(p) for p in files) + (first,)
    expected = int.from_bytes(data[0x3A1:0x3A9], "big")
    if expected and sum(p.size for p in parts[:-1]) != expected:
        raise ValueError(tr("{0} · загрузка ещё не завершена", title))
    return Package(title, header.name.upper(), TITLES.get(title, title), parts)


def scan(roots):
    items = {}
    warnings = []
    for root in roots:
        root = Path(root).resolve()
        if any(
            re.fullmatch(r"\.xm-(?:[0-9a-f]{40}|[0-9a-f]{64})", part)
            for part in root.parts
        ):
            warnings.append(tr("Используй родительскую папку загрузок монитора"))
            continue
        if not root.is_dir():
            warnings.append(tr("Папка недоступна · {0}", root.name))
            continue

        def error(exc):
            warnings.append(tr("Нет доступа · {0}", Path(exc.filename).name))

        for folder, dirs, files in os.walk(root, onerror=error):
            path = Path(folder)
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith(".")
                and not d.lower().endswith(".data")
                and not (os.name == "nt" and (path / d).is_junction())
            ]
            if len(path.relative_to(root).parts) >= 6:
                dirs.clear()
            launch = next(
                (name for name in files if name.casefold() == "default.xex"), None
            )
            if launch:
                try:
                    game = xex_package(path / launch)
                    items.setdefault(game.key, game)
                    dirs.clear()
                except (ValueError, OSError) as exc:
                    warnings.append(f"{path.name} · {exc}")
                if len(items) > MAX_TITLES:
                    raise ValueError(tr("Более 500 пакетов. Выбери папку поменьше."))
                continue
            if path.name != "00007000":
                continue
            dirs.clear()
            for filename in sorted(files):
                if not CONTAINER.fullmatch(filename):
                    continue
                try:
                    game = package(path / filename)
                    items.setdefault(game.key, game)
                except (ValueError, OSError) as exc:
                    warnings.append(str(exc))
                if len(items) > MAX_TITLES:
                    raise ValueError(tr("Более 500 пакетов. Выбери папку поменьше."))
    return sorted(items.values(), key=lambda g: g.name.casefold()), warnings


def route_ip(xbox):
    addr = ipaddress.IPv4Address(xbox)
    if not any(
        addr in ipaddress.ip_network(n)
        for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
    ):
        raise ValueError(tr("Для магазина нужен локальный IPv4."))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((str(addr), PORT))
        return sock.getsockname()[0]


def listing(games):
    lines = ["XMSTORE1"]
    for game in games:
        name = " ".join(game.name.replace("|", " ").split())[:100]
        lines.append(
            f"{game.key}|{len(game.parts)}|{game.size}|{max(p.size for p in game.parts)}|{name}"
        )
    return ("\n".join(lines) + "\nEND\n").encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_info(self, size):
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_GET(self):
        server = self.server
        blob, routes = server.catalog
        if self.path == "/games.txt":
            self.send_info(len(blob))
            self.wfile.write(blob)
            server.catalog_request = time.monotonic()
            server.notify(tr("Xbox запросила каталог"))
            return
        if self.path not in routes:
            self.send_error(404)
            return
        game, index, metadata = routes[self.path]
        part = game.parts[index]
        started = False
        try:
            with part.open() as f:
                # A transfer checksum for detecting incomplete or damaged downloads.
                if metadata:
                    digest = server.checksum(game, index, f)
                    blob = f"{part.size} {digest}\n".encode("ascii")
                    started = True
                    self.send_info(len(blob))
                    self.wfile.write(blob)
                    return
                started = True
                self.send_info(part.size)
                tag = tr("{0} · файл {1}/{2}", game.name, index + 1, len(game.parts))
                server.notify(tag)
                header = hashlib.sha256() if index == len(game.parts) - 1 else None
                sent = 0
                since = last_update = time.monotonic()
                while sent < part.size and not server.stopping.is_set():
                    data = f.read(min(BLOCK, part.size - sent))
                    if not data:
                        raise OSError(tr("Короткое чтение"))
                    self.wfile.write(data)
                    if header:
                        header.update(data)
                    sent += len(data)
                    now = time.monotonic()
                    if now - last_update >= 1 or sent == part.size:
                        last_update = now
                        speed = (
                            tr(" · {0} МБ/с", f"{sent / (now - since) / 1000000:.2f}")
                            if now - since >= 0.5
                            else ""
                        )
                        server.notify(f"{tag} · {sent * 100 // part.size}%{speed}")
                if header and sent == part.size:
                    server.delivered(game.key, header.hexdigest())
        except (OSError, ValueError):
            if not started:
                self.send_error(409)
            server.notify(tr("Передача прервана. Проверь подключение и файлы игры."))


class StoreServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, xbox, games, notify=lambda message: None, port=PORT):
        if not games:
            raise ValueError(tr("Нет готовых пакетов GOD."))
        self.xbox = xbox
        self.catalog_request = None
        self.stopping = threading.Event()
        self.notify = notify
        self.delivered = lambda key, digest: None
        self.publish(games)
        super().__init__((route_ip(xbox), port), Handler)
        self.hash_worker = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="xm-sha1"
        )
        self.hash_lock = threading.Lock()
        self.prefetched = None
        self.thread = threading.Thread(
            target=self.serve_forever, args=(0.1,), daemon=True
        )

    def publish(self, games):
        games = [g for g in games if g.network_compatible]
        routes = {}
        for game in games:
            for i, _ in enumerate(game.parts):
                for kind in ("file", "size"):
                    routes[f"/{kind}/{game.key}/{i}"] = (game, i, kind == "size")
        self.catalog = listing(games), routes

    def checksum(self, game, index, stream):
        # Aurora requests metadata one part at a time. Overlap the next
        # checksum with its HTTP download and USB copy of the current part.
        if os.name == "nt":
            # st_ctime on Windows denotes creation, not the last metadata change.
            return hashlib.file_digest(stream, "sha1").hexdigest()
        part = game.parts[index]
        with self.hash_lock:
            cached = self.prefetched
        changed = None
        if cached and cached[0] == part:
            try:
                changed, digest = cached[1].result()
            except (OSError, ValueError):
                pass  # The speculative read failed. Retry on the live file.
        if os.fstat(stream.fileno()).st_ctime_ns != changed:
            changed = os.fstat(stream.fileno()).st_ctime_ns
            digest = hashlib.file_digest(stream, "sha1").hexdigest()
        if os.fstat(stream.fileno()).st_ctime_ns != changed:
            raise ValueError(tr("Файл изменился. Обнови каталог."))
        if index + 1 < len(game.parts):
            following = game.parts[index + 1]
            with self.hash_lock:
                if not self.stopping.is_set() and (
                    not self.prefetched
                    or (self.prefetched[0] != following and self.prefetched[1].done())
                ):
                    self.prefetched = (
                        following,
                        self.hash_worker.submit(following.checksum),
                    )
        return digest

    def verify_request(self, request, client_address):
        request.settimeout(30)
        return client_address[0] == self.xbox and not self.stopping.is_set()

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopping.set()
        with self.hash_lock:
            self.hash_worker.shutdown(wait=False)
        if self.thread.is_alive():
            self.shutdown()
            self.thread.join()
        self.server_close()
