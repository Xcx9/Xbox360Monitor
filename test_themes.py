"""Offline catalog and cache checks. FTP and GUI coverage is in test_monitor."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from themes import RAW, catalog, download, parse_catalog


def sample(data=None):
    if data is None:
        body = "Aurora_Main.xur".encode("utf-16le") + bytes(123456)
        data = b"XUIZ\0\0\0\1" + (len(body) + 12).to_bytes(4, "big") + body
    blob = hashlib.sha1(
        f"blob {len(data)}\0".encode() + data, usedforsecurity=False
    ).hexdigest()
    item = {
        "path": "themes/Catppuccin-Mocha-Blue.xzp",
        "size": len(data),
        "sha": blob,
        "mode": "100644",
        "type": "blob",
    }
    return json.dumps({"tree": [item], "sha": "a" * 40}).encode(), data


class ThemesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_community_index_and_preview_integrity(self):
        from dataclasses import replace
        from unittest.mock import MagicMock

        from themes import asset_url, media_catalog, media_preview

        items = media_catalog()
        self.assertEqual(len(items), 35)
        self.assertEqual(len({x.colors[""].sha for x in items}), 35)
        item = items[0]
        self.assertIn("Black Flag", item.menu)
        asset = item.colors[""]
        self.assertIn("Assassin_s%20Creed%20Black%20Flag.xzp", asset_url(asset))
        data = b"preview"
        item = replace(item, thumbnail=(10, 7, hashlib.sha256(data).hexdigest()))
        with patch("themes.build_opener") as opener:
            response = MagicMock()
            opener.return_value.open.return_value.__enter__.return_value = response
            response.status = 206
            response.headers = {"Content-Range": f"bytes 10-16/{asset.size}"}
            response.read.return_value = b"invalid"
            with self.assertRaises(ValueError):
                media_preview(self.root, item)
            response.read.return_value = data
            self.assertEqual(media_preview(self.root, item), data)
            self.assertEqual(media_preview(self.root, item), data)
            self.assertEqual(opener.call_count, 2)

    def test_strict_catalog(self):
        doc = json.loads(sample()[0])
        entry = doc["tree"][0]
        for change in (
            {"path": "themes/../bad.xzp"},
            {"path": "themes/Catppuccin-Blue-Red.xex"},
            {"mode": "120000"},
            {"size": 2**32},
            {"sha": "../bad"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_catalog(json.dumps(dict(doc, tree=[entry | change])))
        with self.assertRaises(ValueError):
            parse_catalog(json.dumps(dict(doc, truncated=True)))

    def test_fallback(self):
        with patch("themes.fetch", side_effect=OSError):
            palettes, source = catalog(self.root)
            self.assertTrue(source)
            self.assertEqual(len(palettes), 4)
            self.assertTrue(all(p.preview and len(p.colors) == 15 for p in palettes))
        with patch("themes.fetch", return_value=sample()[0]):
            live, source = catalog(self.root)
            self.assertFalse(source)
        with patch("themes.fetch", side_effect=OSError):
            cached, source = catalog(self.root)
            self.assertEqual(cached, live)
            self.assertTrue(source)

    def test_corrupt_download_and_cache(self):
        doc, data = sample()
        asset = parse_catalog(doc)[0].colors["Blue"]
        path = self.root / asset.name
        with (
            patch("themes.fetch", return_value=data[:-1] + b"X"),
            self.assertRaises(ValueError),
        ):
            download(self.root, asset)
        self.assertFalse(path.exists())
        path.write_bytes(bytes(len(data)))
        with patch("themes.fetch", return_value=data) as fetch:
            self.assertEqual(download(self.root, asset), data)
            self.assertEqual(download(self.root, asset), data)
            fetch.assert_called_once_with(
                f"{RAW}/{asset.revision}/{asset.path}", len(data), None
            )
        self.assertEqual(path.read_bytes(), data)

    def test_non_skin_rejected_even_with_matching_digest(self):
        doc, data = sample(b"<html>not an Aurora skin</html>")
        asset = parse_catalog(doc)[0].colors["Blue"]
        with patch("themes.fetch", return_value=data), self.assertRaises(ValueError):
            download(self.root, asset)

    def test_background_index(self):
        from themes import MEDIA_RAW, asset_url, background_catalog

        items = background_catalog()
        self.assertEqual(len(items), 32)
        self.assertEqual(len({p.preview.sha for p in items}), 32)
        asset = next(p.preview for p in items if "Rogue" in p.name)
        self.assertEqual(
            asset_url(asset),
            f"{MEDIA_RAW}/{asset.revision}/repo/Backgrounds/Assassins%20Creed%20Rogue.jpg",
        )
        with (
            patch("themes.fetch", return_value=bytes(asset.size)),
            self.assertRaises(ValueError),
        ):
            download(self.root, asset)
        self.assertFalse((self.root / asset.name).exists())

    def test_background_conversion(self):
        from io import BytesIO

        from PIL import Image

        from themes import Background, deliver_background, prepare_background

        image = Image.new("RGBA", (110, 240), "red")
        image.paste("blue", (0, 80, 110, 160))
        file = BytesIO()
        image.save(file, "PNG")
        picture = prepare_background(file.getvalue(), "../" + "T" * 90)
        self.assertLessEqual(len(picture.name), 42)
        self.assertNotIn("/", picture.name)
        with Image.open(BytesIO(picture.data)) as result:
            self.assertEqual(
                (result.size, result.format, result.mode), ((1280, 720), "JPEG", "RGB")
            )
            self.assertGreater(result.getpixel((0, 0))[2], 245)
        with self.assertRaises(ValueError):
            prepare_background(b"bad", "bad")
        with self.assertRaises(ValueError):
            deliver_background(
                None, Background("../" + picture.name, picture.data), None
            )
