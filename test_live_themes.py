"""Small synthetic XUIZ and MP4 fixtures. No network or Xbox required."""

import hashlib
import json
import struct
import tempfile
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import av
from PIL import Image

from live_themes import (
    AUDIO,
    BASE,
    COUNT,
    LAYER,
    build_skin,
    directory,
    get_part,
    live_catalog,
    manifest,
    sample_video,
    thumbnail,
    validate,
)


def skip(*_):
    pass


def video_file(path):
    with av.open(str(path), "w") as out:
        track = out.add_stream("mpeg4", rate=12)
        track.width, track.height = 128, 72
        track.pix_fmt = "yuv420p"
        for i in range(12):
            frame = Image.new("RGB", (128, 72), (20 * i, 25, 200))
            out.mux(track.encode(av.VideoFrame.from_image(frame)))
        out.mux(track.encode())
    return path


def template():
    contents = {
        "aurora_main.xur": b"XUIB-test",
        "skin.meta": b'{"author":"author"}',
        "preview.dds": b"placeholder",
        "skin.ver": b"test",
        "project.json": b"project",
        AUDIO: b"unused",
    }
    contents.update({f"{LAYER}{i}.png": b"original" for i in range(1, COUNT + 1)})
    table = bytearray()
    payload = bytearray()
    for name, value in contents.items():
        table.extend(struct.pack(">IIB", len(value), len(payload), len(name)))
        table.extend(name.encode("utf-16be"))
        payload.extend(value)
    header = struct.pack(
        ">4sIIIIH",
        b"XUIZ",
        1,
        22 + len(table) + len(payload),
        0,
        len(table),
        len(contents),
    )
    data = header + table + payload
    del contents[AUDIO], contents["project.json"]
    return data, directory(data, len(data)), contents


class LiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_catalog_ranges(self):
        rows = manifest()["layers"]
        self.assertEqual(len(rows), 5)
        for palette, row in zip(live_catalog(), rows, strict=True):
            offset, length, _ = row["part"]
            self.assertEqual(sum(row["frames"]), length)
            self.assertEqual(len(set(row["order"])), len(row["frames"]))
            self.assertLessEqual(offset + length, palette.colors[""].size)
        self.assertEqual(rows[0]["menu"], BASE)
        self.assertEqual(rows[0]["part"][2], rows[1]["part"][2])

    def test_range_validation_and_cache(self):
        asset = live_catalog()[0].colors[""]
        digest = hashlib.sha256(b"test").hexdigest()
        with patch("live_themes.build_opener") as opener:
            reply = opener.return_value.open.return_value.__enter__.return_value
            reply.status = 206
            reply.headers = {"Content-Range": f"bytes 8-11/{asset.size}"}
            reply.read.side_effect = [b"fake", b"", b"test", b""]
            args = (self.root, asset, (8, 4, digest), skip)
            with self.assertRaises(ValueError):
                get_part(*args)
            self.assertEqual(get_part(*args), b"test")
            self.assertEqual(get_part(*args), b"test")
            self.assertEqual(opener.call_count, 2)

    def test_video_to_skin(self):
        path = video_file(self.root / "private.mp4")
        frames, previews = sample_video(path, 0.5, skip)
        self.assertEqual(len(frames), COUNT)
        self.assertEqual(len(previews), COUNT)
        self.assertEqual(len(set(previews)), 6)
        skin = build_skin(template(), frames, skip)
        validate(skin)
        self.assertNotIn(b"private", skin.data)
        files = directory(skin.data, len(skin.data))
        self.assertNotIn(AUDIO, files)
        self.assertNotIn("project.json", files)

        def read(name):
            _, offset, size = files[name]
            return skin.data[offset : offset + size]

        self.assertEqual(json.loads(read("skin.meta"))["skinname"], skin.menu)
        self.assertEqual(Image.open(BytesIO(read("preview.dds"))).size, (256, 144))
        image = Image.open(BytesIO(read(LAYER + "1.png")))
        self.assertEqual(image.size, (768, 432))
        self.assertEqual(thumbnail(image), previews[0])
        self.assertEqual(read(LAYER + "51.png"), frames[-1])
        self.assertEqual(read("skin.ver"), b"test")
        with self.assertRaises(ValueError):
            validate(replace(skin, data=skin.data[:-1]))
        with self.assertRaises(ValueError):
            validate(replace(skin, menu="../other"))
        with self.assertRaises(ValueError):
            validate(replace(skin, data=skin.data[:-1] + b"0"))
        with self.assertRaises(ValueError):
            sample_video(path, 30, skip)

    def test_invalid_video_and_cancel(self):
        path = self.root / "invalid.mp4"
        path.write_bytes(b"not a video")
        with self.assertRaises(ValueError):
            sample_video(path, 0, skip)

        def cancel(stage, done, total):
            if done >= 2:
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            sample_video(video_file(path), 0, cancel)

    def test_bad_directory(self):
        data, _, _ = template()
        for bad in (b"", data[:21], data[:22] + bytes(9) + data[31:], data[:-3]):
            with self.assertRaises(ValueError):
                directory(bad, len(bad))
