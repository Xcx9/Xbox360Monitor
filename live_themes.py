"""Frame layers in Aurora skins and local, silent MP4 to XUIZ conversion."""

import hashlib
import json
import re
import struct
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from urllib.request import Request, build_opener

from PIL import Image, ImageOps

from i18n import tr
from store_art import NoRedirect, save
from themes import SKINS, _transfer, asset_url, media_catalog

CATALOG = Path(__file__).with_name("ui") / "live.catalog"
BASE = "MatrixCodeNoMusic"
COUNT = 51
FPS = 12
MAX_PACKAGE = 60 * 1024**2
LAYER = "images\\videolayers\\"
AUDIO = "sounds\\mainsound.xma"


def manifest():
    return json.loads(CATALOG.read_text("utf-8"))


def live_catalog():
    skins = {p.menu: p for p in media_catalog()}
    return [skins[row["menu"]] for row in manifest()["layers"]]


def get_part(root, asset, part, progress):
    start, size, digest = part
    if not (
        0 <= start < start + size <= asset.size and re.fullmatch("[0-9a-f]{64}", digest)
    ):
        raise ValueError(tr("Неверное описание фрагмента скина."))
    cache = root / "live" / (digest + ".bin")
    if cache.is_file() and cache.stat().st_size == size:
        data = cache.read_bytes()
        if hashlib.sha256(data).hexdigest() == digest:
            return data
    end = start + size - 1
    request = Request(
        asset_url(asset),
        headers={"Range": f"bytes={start}-{end}", "User-Agent": "Xbox360Monitor/1.0"},
    )
    data = bytearray()
    progress(tr("Загрузка на ПК"), 0, size)
    with build_opener(NoRedirect).open(request, timeout=12) as response:
        if (
            response.status != 206
            or response.headers.get("Content-Range")
            != f"bytes {start}-{end}/{asset.size}"
        ):
            raise ValueError(tr("Сервер не отдал фрагмент скина."))
        while block := response.read(131072):
            data.extend(block)
            if len(data) > size:
                raise ValueError(tr("Размер фрагмента скина превышен."))
            progress(tr("Загрузка на ПК"), len(data), size)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(tr("Фрагмент скина повреждён."))
    save(cache, data)
    return bytes(data)


def thumbnail(im):
    frame = im.convert("RGB")
    frame.thumbnail((512, 288), Image.Resampling.BILINEAR)
    output = BytesIO()
    frame.save(output, "JPEG", quality=88)
    return output.getvalue()


def layer_frames(root, palette, progress):
    row = next(row for row in manifest()["layers"] if row["menu"] == palette.menu)
    asset = palette.colors[""]
    start, size, digest = row["part"]
    path = root / asset.name
    data = None
    if path.is_file() and path.stat().st_size == asset.size:
        with path.open("rb") as f:
            f.seek(start)
            section = f.read(size)
        if hashlib.sha256(section).hexdigest() == digest:
            data = section
    if data is None:
        data = get_part(root, asset, row["part"], progress)
    offset = 0
    frames = {}
    count = len(row["frames"])
    for order, length in zip(row["order"], row["frames"], strict=True):
        frames[order] = offset, length
        offset += length
    if offset != len(data) or len(frames) != count:
        raise ValueError(tr("Неполная анимация."))
    for i, (_, (offset, length)) in enumerate(sorted(frames.items())):
        progress(tr("Подготовка кадров"), i + 1, count)
        with Image.open(
            BytesIO(data[offset : offset + length]), formats=("JPEG", "PNG")
        ) as im:
            if max(im.size) > 2048:
                raise ValueError(tr("Слишком большой кадр."))
            yield im


def layer_preview(root, palette, progress):
    return [thumbnail(im) for im in layer_frames(root, palette, progress)]


def directory(head, total):
    """Parse the contiguous file table of the pinned XUIZ v1 template."""
    error = ValueError(tr("Повреждена таблица файлов скина."))
    if (
        len(head) < 22
        or head[:8] != b"XUIZ\0\0\0\1"
        or int.from_bytes(head[8:12], "big") != total
    ):
        raise error
    length, count = struct.unpack_from(">IH", head, 16)
    pos, base = 22, length + 22
    if not count or base > len(head) or len(head) > total:
        raise error
    entries = {}
    expected = 0
    for _ in range(count):
        if pos + 9 > base:
            raise error
        size, offset, chars = struct.unpack_from(">IIB", head, pos)
        pos += 9
        if not chars or pos + chars * 2 > base or offset != expected:
            raise error
        name = head[pos : pos + chars * 2].decode("utf-16be").lower()
        # Full Background ships with one empty sound placeholder.
        if name in entries or (not size and name != r"sounds\loop.wav"):
            raise error
        entries[name] = (pos - 9, base + offset, size)
        pos += chars * 2
        expected += size
    if pos != base or base + expected != total:
        raise error
    return entries


def load_template(root, progress):
    info = manifest()
    base = next(p for p in live_catalog() if p.menu == BASE)
    asset = base.colors[""]
    sections = []
    for i, part in enumerate(info["template"]):

        def step(stage, done, total, i=i):
            progress(
                tr("Загрузка шаблона"),
                (i * total) + done,
                len(info["template"]) * total,
            )

        step("", 0, 1)
        sections.append((part[0], get_part(root, asset, part, step)))
    head = sections[0][1]
    entries = directory(head, asset.size)
    contents = {}
    for name, (_, offset, length) in entries.items():
        if name.startswith(LAYER) or name in (AUDIO, "project.json"):
            continue
        for start, data in sections:
            if start <= offset and offset + length <= start + len(data):
                contents[name] = data[offset - start : offset - start + length]
                break
        else:
            raise ValueError(tr("Шаблон скина неполный."))
    return head, entries, contents


@dataclass(frozen=True)
class LiveSkin:
    menu: str
    data: bytes

    @property
    def name(self):
        return self.menu + ".xzp"


def build_skin(template, frames, progress):
    head, entries, files = template
    files = files.copy()
    if len(frames) != COUNT:
        raise ValueError(tr("Не хватает кадров для анимации."))
    digest = hashlib.sha256()
    for i, frame in enumerate(frames, 1):
        digest.update(frame)
        files[f"{LAYER}{i}.png"] = frame
    menu = "XM Live " + digest.hexdigest()[:10]
    meta = json.loads(files["skin.meta"])
    meta.update(
        skinname=menu,
        description="Local video loop / MatrixCodeNoMusic by Neo",
        updateid="",
    )
    files["skin.meta"] = json.dumps(meta).encode()
    with Image.open(BytesIO(frames[0]), formats=("PNG",)) as first:
        out = BytesIO()
        first.convert("RGB").resize((256, 144), Image.Resampling.LANCZOS).save(
            out, "DDS", pixel_format="DXT1"
        )
        files["preview.dds"] = out.getvalue()
    # Keep the original table order and exact UTF-16 names. Omit the audio
    # and authoring project. Neither is used by this silent dashboard scene.
    table = bytearray()
    body = bytearray()
    for name, (pos, _, _) in entries.items():
        if name in (AUDIO, "project.json"):
            continue
        data = files[name]
        table.extend(struct.pack(">II", len(data), len(body)))
        table.extend(head[pos + 8 : pos + 9 + 2 * head[pos + 8]])
        body.extend(data)
    if len(body) + len(table) + 22 > MAX_PACKAGE or len(files) != len(entries) - 2:
        raise ValueError(tr("Проверь размер и состав скина."))
    header = bytearray(head[:22])
    struct.pack_into(">I", header, 8, 22 + len(table) + len(body))
    struct.pack_into(">IH", header, 16, len(table), len(files))
    result = LiveSkin(menu, bytes(header + table + body))
    validate(result)
    progress(tr("Скин собран"), 1, 1)
    return result


def validate(skin):
    if (
        not re.fullmatch("XM Live [a-f0-9]{10}", skin.menu)
        or len(skin.data) > MAX_PACKAGE
    ):
        raise ValueError(tr("Неверный скин для видео."))
    index = directory(skin.data, len(skin.data))

    def read(name):
        if name not in index:
            raise ValueError(tr("Неполный скин."))
        _, start, n = index[name]
        return skin.data[start : start + n]

    if (
        AUDIO in index
        or "project.json" in index
        or not read("aurora_main.xur").startswith(b"XUIB")
        or json.loads(read("skin.meta")).get("skinname") != skin.menu
    ):
        raise ValueError(tr("Не удалось проверить скин."))
    digest = hashlib.sha256()
    for i in range(1, COUNT + 1):
        digest.update(read(f"{LAYER}{i}.png"))
    if skin.menu != "XM Live " + digest.hexdigest()[:10]:
        raise ValueError(tr("Кадры изменились."))


def deliver_live(settings, skin, progress):
    validate(skin)
    return _transfer(settings, SKINS, skin.name, skin.data, progress)


def encode_frame(frame):
    # Bound console texture memory and package size even on noisy clips.
    im = frame.reformat(
        width=frame.width, height=frame.height, format="rgb24"
    ).to_image()
    rotation = getattr(frame, "rotation", 0)
    if rotation in (90, -90, 180, -180, 270, -270):
        im = im.rotate(rotation, expand=True)
    im = ImageOps.fit(im, (768, 432), Image.Resampling.LANCZOS)
    buf = BytesIO()
    im.save(buf, "PNG", compress_level=2)
    return buf.getvalue(), thumbnail(im)


def sample_video(path, start, progress):
    try:
        import av
    except ImportError as exc:
        raise ValueError(
            tr("Для импорта MP4 нужен PyAV. Обнови зависимости монитора.")
        ) from exc
    if not path.is_file() or path.suffix.casefold() != ".mp4" or start < 0:
        raise ValueError(tr("Выбери локальный MP4."))
    frames = []
    previews = []
    progress(tr("Открываю MP4"), 0, COUNT)
    try:
        with (
            path.open("rb") as stream,
            av.open(
                stream,
                format="mov",
                options={"enable_drefs": "0", "use_absolute_path": "0"},
            ) as video,
        ):
            if not video.streams.video:
                raise ValueError(tr("В MP4 нет видеодорожки."))
            track = video.streams.video[0]
            if not (
                0 < track.width <= 4096
                and 0 < track.height <= 4096
                and track.width * track.height <= 4096 * 2160
            ):
                raise ValueError(tr("Нужен ролик с разрешением до 4K."))
            origin = track.start_time or 0
            if start:
                video.seek(origin + int(start / track.time_base), stream=track)
            for i, frame in enumerate(video.decode(track)):
                if i >= 2400 or frame.width * frame.height > 4096 * 2160:
                    raise ValueError(
                        tr("Слишком сложное видео. Выбери короткий MP4 до 4K.")
                    )
                if frame.pts is None:
                    continue
                t = float((frame.pts - origin) * track.time_base) - start
                if i % 10 == 0:
                    progress(tr("Читаю MP4"), len(frames), COUNT)
                if t + 0.001 < len(frames) / FPS:
                    continue
                if t > COUNT / FPS + 0.25:
                    break
                encoded, preview = encode_frame(frame)
                while len(frames) < COUNT and len(frames) / FPS <= t + 0.001:
                    frames.append(encoded)
                    previews.append(preview)
                progress(tr("Подготовка кадров"), len(frames), COUNT)
                if len(frames) == COUNT:
                    break
    except InterruptedError:
        raise
    except av.error.FFmpegError as exc:
        raise ValueError(
            tr("Не удалось прочитать MP4. Проверь файл и начало фрагмента.")
        ) from exc
    if len(frames) < 2:
        raise ValueError(
            tr("Недостаточно кадров. Выбери более раннее начало фрагмента.")
        )
    times = (COUNT + len(frames) - 1) // len(frames)
    return (frames * times)[:COUNT], (previews * times)[:COUNT]


def convert(root, path, start, progress):
    frames, previews = sample_video(path, start, progress)
    template = load_template(root, progress)
    progress(tr("Сборка скина"), 0, 1)
    return build_skin(template, frames, progress), previews
