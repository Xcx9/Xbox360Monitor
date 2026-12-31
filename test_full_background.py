"""Full Background layout and package checks using a small offline template."""

import hashlib
import json
import struct
import unittest
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from full_background import (
    CHANGEABLE,
    COVERFLOW,
    FALLBACK_SOURCE,
    FIRST_IMAGE,
    MAIN,
    NATIVE_PATH,
    WALLPAPER,
    WRAPPER,
    FullBackground,
    _pack,
    _scene,
    build_full,
)
from live_themes import directory, live_catalog
from themes import prepare_background


def example():
    body = bytearray(COVERFLOW)
    body[WALLPAPER + 2] = 3
    body[FIRST_IMAGE : FIRST_IMAGE + 2] = b"\x00\x09"
    body[WRAPPER : WRAPPER + 7] = b"overlay"
    body.extend(b"covers and controls")
    header = bytearray(120)
    header[:4] = b"XUIB"
    struct.pack_into(">10I", header, 20, *range(10))
    old = r"Images\Fondo.png"
    strings = (
        b"\x00\x01\x00a" * 10
        + struct.pack(">H", len(old))
        + old.encode("utf-16be")
        + b"\x00\x01\x00a" * 208
    )
    struct.pack_into(">I", body, WALLPAPER - 4, 16)
    struct.pack_into(">I", body, FIRST_IMAGE - 4, 2)
    body[FIRST_IMAGE + 32 : FIRST_IMAGE + 38] = b"figure"
    start = 120 + len(strings)
    for i, tag in enumerate((b"STRN", b"VECT", b"QUAT", b"CUST", b"DATA")):
        struct.pack_into(
            ">4sII",
            header,
            60 + 12 * i,
            tag,
            start if i else 120,
            len(strings) if not i else len(body) if i == 4 else 0,
        )
    return bytes(header + strings + body)


def unpack(blob):
    return {
        name: blob[start : start + n]
        for name, (_, start, n) in directory(blob, len(blob)).items()
    }


class FullTests(unittest.TestCase):
    def test_scene_specific_to_the_pinned_release(self):
        with self.assertRaises(ValueError):
            _scene(example(), ["frame.png"])

    def test_layers_and_timelines(self):
        original = example()
        for n in (1, 8, 51, 105):
            names = [f"frame{i}.png" for i in range(n)]
            with (
                self.subTest(n=n),
                patch(
                    "full_background.SCENE_HASH", hashlib.sha256(original).hexdigest()
                ),
            ):
                scene = _scene(original, names)
                self.assertEqual(struct.unpack_from(">I", scene, 14)[0], len(scene))
                start, size = struct.unpack_from(">II", scene, 112)
                self.assertEqual(start + size, len(scene))
                self.assertIn(names[-1].encode("utf-16be"), scene[:start])
                body = scene[start:]
                self.assertEqual(body.index(b"overlay"), WALLPAPER)
                moved = WALLPAPER + COVERFLOW - WRAPPER
                first = moved + WRAPPER - WALLPAPER
                self.assertEqual(struct.unpack_from(">I", body, moved + 27)[0], n + 2)
                self.assertEqual(struct.unpack_from(">H", body, first + 10)[0], 220)
                cursor = first + 32 + 33 * (n - 1)
                if n > 1:
                    self.assertEqual(
                        struct.unpack_from(">II", body, cursor), (0, n - 1)
                    )
                    cursor += 8
                    for frame in range(1, n):
                        self.assertEqual(
                            struct.unpack_from(">HIBBBI", body, cursor),
                            (220 + 2 * frame, 1, 1, 1, 9, 3),
                        )
                        cursor += 13
                        self.assertEqual(
                            [body[cursor + k * 9 + 8] for k in range(3)], [0, 1, 0]
                        )
                        cursor += 27
                self.assertEqual(body[cursor:], b"covers and controls")
                self.assertEqual(struct.unpack_from(">I", scene, 20)[0], n)
                self.assertEqual(struct.unpack_from(">I", scene, 48)[0], 7 + n - 1)

    def test_package_keeps_original_layout(self):
        scene = example()
        files = {
            MAIN: scene,
            "skin.meta": b'{"author":"Test"}trailing data',
            "skin.xml": rb"Images\Background\Aurora.Background.jpg",
            "skin.ver": b"unchanged",
            "nested.xzp": b"not used",
            "preview.dds": b"old",
            r"Sounds\loop.wav": b"",
            r"Shaders\Dash.cfljson": b"original layout",
        }
        template = _pack(files)
        image = BytesIO()
        Image.new("RGB", (240, 140), "purple").save(image, "PNG")
        choice = FullBackground(prepare_background(image.getvalue(), "test"))
        with (
            patch("full_background.download", return_value=template),
            patch("full_background.SCENE_HASH", hashlib.sha256(scene).hexdigest()),
        ):
            package = build_full(None, choice, lambda *_: None)
        contents = unpack(package)
        self.assertEqual(unpack(template)[MAIN], scene)
        self.assertEqual(contents["skin.ver"], files["skin.ver"])
        self.assertEqual(contents[r"shaders\dash.cfljson"], b"original layout")
        self.assertEqual(json.loads(contents["skin.meta"])["skinname"], choice.menu)
        self.assertEqual(contents["skin.xml"], rb"Images\Fondo.png")
        self.assertEqual(
            Image.open(BytesIO(contents[r"images\fondo.png"])).size, (1280, 720)
        )
        self.assertEqual(Image.open(BytesIO(contents["preview.dds"])).size, (256, 144))
        self.assertNotIn("nested.xzp", contents)
        self.assertNotEqual(choice.name, FullBackground(live_catalog()[0]).name)

    def test_native_background_keeps_only_the_bound_image(self):
        scene = example()
        source = BytesIO()
        Image.new("RGB", (340, 230), "navy").save(source, "PNG")
        template = _pack(
            {
                MAIN: scene,
                "skin.meta": b'{"author":"test"}',
                "skin.xml": NATIVE_PATH.encode(),
                "preview.dds": b"old",
                FALLBACK_SOURCE: source.getvalue(),
            }
        )
        with (
            patch("full_background.download", return_value=template),
            patch("full_background.SCENE_HASH", hashlib.sha256(scene).hexdigest()),
        ):
            package = build_full(None, FullBackground(), lambda *_: None)
        contents = unpack(package)
        self.assertEqual(json.loads(contents["skin.meta"])["skinname"], CHANGEABLE)
        self.assertEqual(contents["skin.xml"], NATIVE_PATH.encode())
        self.assertEqual(
            Image.open(BytesIO(contents[NATIVE_PATH.lower()])).size, (1280, 720)
        )
        new = contents[MAIN]
        self.assertIn(NATIVE_PATH.encode("utf-16be"), new)
        self.assertNotIn("XMFrame".encode("utf-16be"), new)
        self.assertEqual(new[20:60], scene[20:60])
        start, size = struct.unpack_from(">II", new, 112)
        self.assertEqual(start + size, len(new))
        data = new[start:]
        self.assertEqual(struct.unpack_from(">I", data, WALLPAPER - 4)[0], 17)
        image = COVERFLOW - 32
        self.assertEqual(struct.unpack_from(">I", data, image - 4)[0], 1)
        self.assertLess(data.index(b"overlay"), data.index(b"figure"))
        self.assertLess(data.index(b"figure"), image)
        self.assertEqual(
            data[image:COVERFLOW], scene[-size + FIRST_IMAGE : -size + FIRST_IMAGE + 32]
        )
        self.assertEqual(data[COVERFLOW:], b"covers and controls")
